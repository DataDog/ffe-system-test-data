//! The differential harness.
//!
//! ```text
//! diff-run corpus <rc-detached dir> --adapter name=cmd ... [--profile name=profile ...]
//!                 [--report out.json] [--fail-on-diff]
//! diff-run fuzz   <rc-detached dir> --adapter name=cmd ... [--profile name=profile ...]
//!                 [--iterations N] [--seed S] [--save] [--report out.json] [--fail-on-diff]
//! ```
//!
//! `--profile name=profile` compares the adapter `name` with the expected
//! result of `profile` (see `profile.rs`): `libdd-rc` (the default) or
//! `mobile-p256`. An adapter named `libdd-rc` is always compared with the
//! `libdd-rc` profile.
//!
//! A profile result marked `rule_code_informative` is compared by verdict
//! only.
//!
//! `--fail-on-diff` exits with status 1 if an adapter differs from its
//! expected result.
//!
//! `corpus` runs every case through each adapter and compares the result with
//! the expected result of the adapter profile.
//!
//! `fuzz` makes mutations of valid cases (see `fuzz.rs`), runs libdd-rc in
//! this process and each adapter, and reports each input where an adapter
//! differs from libdd-rc in verdict or in error class (`oracle::error_class`).
//! With `--save`, it writes one case for each new disagreement signature to
//! `groups/fuzz-regressions.json`, with the libdd-rc result as `expected`.

use std::{collections::BTreeMap, fs, path::PathBuf};

use rcvectors::{
    adapter::{Adapter, run_all},
    case::{self, Defaults, GroupCase, GroupFile, b64},
    fuzz,
    oracle::{self, Input, Outcome, error_class},
    profile,
};
use serde_json::json;

struct Args {
    mode: String,
    dir: PathBuf,
    adapters: Vec<Adapter>,
    iterations: usize,
    seed: u64,
    save: bool,
    report: Option<PathBuf>,
    batch: usize,
    fail_on_diff: bool,
    profiles: BTreeMap<String, String>,
}

impl Args {
    /// The profile that the adapter `name` is compared with.
    fn profile_of(&self, name: &str) -> &str {
        if name == profile::LIBDD_RC {
            return profile::LIBDD_RC;
        }
        self.profiles.get(name).map(String::as_str).unwrap_or(profile::LIBDD_RC)
    }
}

fn args() -> Args {
    let a: Vec<String> = std::env::args().collect();
    let mut r = Args {
        mode: a[1].clone(),
        dir: a[2].clone().into(),
        adapters: vec![],
        iterations: 20000,
        seed: 1,
        save: false,
        report: None,
        batch: 2000,
        fail_on_diff: false,
        profiles: BTreeMap::new(),
    };
    let mut i = 3;
    while i < a.len() {
        match a[i].as_str() {
            "--adapter" => { r.adapters.push(Adapter::parse(&a[i + 1])); i += 1; }
            "--iterations" => { r.iterations = a[i + 1].parse().unwrap(); i += 1; }
            "--seed" => { r.seed = a[i + 1].parse().unwrap(); i += 1; }
            "--batch" => { r.batch = a[i + 1].parse().unwrap(); i += 1; }
            "--report" => { r.report = Some(a[i + 1].clone().into()); i += 1; }
            "--save" => r.save = true,
            "--fail-on-diff" => r.fail_on_diff = true,
            "--profile" => {
                let (n, p) = a[i + 1].split_once('=').expect("--profile name=profile");
                assert!(profile::PROFILES.contains(&p), "unknown profile {p}");
                if n == profile::LIBDD_RC && p != profile::LIBDD_RC {
                    eprintln!("note: the libdd-rc adapter is always compared with the libdd-rc profile");
                }
                r.profiles.insert(n.into(), p.into());
                i += 1;
            }
            x => panic!("unknown argument {x}"),
        }
        i += 1;
    }
    r
}

/// How an adapter result differs from its expected result. If
/// `informative` is true, only the verdict is compared.
fn diff(want: &Outcome, got: &Outcome, informative: bool) -> Option<&'static str> {
    if want.verdict != got.verdict {
        return Some("verdict");
    }
    if informative {
        return None;
    }
    let (w, g) = (want.error.as_deref().map(error_class), got.error.as_deref().map(error_class));
    if w != g { Some("error") } else { None }
}

#[derive(serde::Serialize)]
struct Row {
    adapter: String,
    case: String,
    mutation: String,
    difference: String,
    profile: String,
    expected: Outcome,
    adapter_result: Outcome,
}

fn main() {
    let a = args();
    match a.mode.as_str() {
        "corpus" => corpus(&a),
        "fuzz" => fuzz_mode(&a),
        m => panic!("unknown mode {m}"),
    }
}

fn summarize(rows: &[Row], a: &Args, total: usize) {
    for ad in &a.adapters {
        let mine: Vec<&Row> = rows.iter().filter(|r| r.adapter == ad.name).collect();
        let v = mine.iter().filter(|r| r.difference == "verdict").count();
        println!("{} (profile {}): {} inputs, {} verdict differences, {} error-kind differences", ad.name, a.profile_of(&ad.name), total, v, mine.len() - v);
        let mut sig: BTreeMap<String, (usize, &str)> = BTreeMap::new();
        for r in &mine {
            let k = format!(
                "{:<7} {}={} {}={}",
                r.difference,
                r.profile,
                r.expected.error.as_deref().unwrap_or("accept"),
                ad.name,
                r.adapter_result.error.as_deref().unwrap_or("accept")
            );
            let e = sig.entry(k).or_insert((0, &r.case));
            e.0 += 1;
        }
        for (k, (n, ex)) in sig {
            println!("  {n:>5} x {k}   e.g. {ex}");
        }
    }
}

fn corpus(a: &Args) {
    let mut cases = case::load_core(&a.dir);
    cases.extend(case::load_groups(&a.dir));
    let inputs: Vec<Input> = cases
        .iter()
        .map(|c| Input { id: format!("{}/{}", c.group, c.name), ..c.input.clone() })
        .collect();
    let results = run_all(&a.adapters, &inputs);
    let mut rows = vec![];
    for (ai, ad) in a.adapters.iter().enumerate() {
        let prof = a.profile_of(&ad.name);
        for (c, got) in cases.iter().zip(&results[ai]) {
            let want = c.expected_for(prof);
            if let Some(d) = diff(want, got, c.error_informative(prof)) {
                rows.push(Row {
                    adapter: ad.name.clone(),
                    case: format!("{}/{}", c.group, c.name),
                    mutation: String::new(),
                    difference: d.into(),
                    profile: prof.into(),
                    expected: want.clone(),
                    adapter_result: got.clone(),
                });
            }
        }
    }
    summarize(&rows, a, inputs.len());
    if let Some(p) = &a.report {
        fs::write(p, serde_json::to_string_pretty(&rows).unwrap()).unwrap();
    }
    exit_on_diff(a, rows.len());
}

fn exit_on_diff(a: &Args, n: usize) {
    if a.fail_on_diff && n > 0 {
        eprintln!("{n} difference(s) from libdd-rc");
        std::process::exit(1);
    }
}

fn fuzz_mode(a: &Args) {
    let mut generator = fuzz::Generator::new(&a.dir, a.seed);
    let mut rows = vec![];
    let mut saved: BTreeMap<String, GroupCase> = BTreeMap::new();
    let mut done = 0;
    while done < a.iterations {
        let n = a.batch.min(a.iterations - done);
        let items: Vec<fuzz::Item> = (0..n).map(|k| generator.next(done + k)).collect();
        let inputs: Vec<Input> = items.iter().map(|i| i.input.clone()).collect();
        let oracle_out: Vec<Outcome> = inputs.iter().map(oracle::run).collect();
        let results = run_all(&a.adapters, &inputs);
        for (ai, ad) in a.adapters.iter().enumerate() {
            let prof = a.profile_of(&ad.name);
            for (k, item) in items.iter().enumerate() {
                let libdd = &oracle_out[k];
                let want = &profile::expected_for(prof, &item.input, libdd);
                let got = &results[ai][k];
                if let Some(d) = diff(want, got, profile::error_informative(prof, &item.input, libdd)) {
                    let key = format!(
                        "{}|{}|{}|{}|{}",
                        prof,
                        d,
                        item.mutation.split(':').next().unwrap(),
                        want.error.as_deref().unwrap_or("accept"),
                        got.error.as_deref().unwrap_or("accept")
                    );
                    if a.save {
                        saved.entry(key).or_insert_with(|| to_case(item, libdd, &ad.name, got));
                    }
                    rows.push(Row {
                        adapter: ad.name.clone(),
                        case: item.input.id.clone(),
                        mutation: item.mutation.clone(),
                        difference: d.into(),
                        profile: prof.into(),
                        expected: want.clone(),
                        adapter_result: got.clone(),
                    });
                }
            }
        }
        done += n;
        eprintln!("fuzz: {done}/{} inputs, {} differences", a.iterations, rows.len());
    }
    summarize(&rows, a, a.iterations);
    if let Some(p) = &a.report {
        fs::write(p, serde_json::to_string_pretty(&rows).unwrap()).unwrap();
    }
    if a.save {
        save(&a.dir, saved);
    }
    exit_on_diff(a, rows.len());
}

fn to_case(item: &fuzz::Item, want: &Outcome, adapter: &str, got: &Outcome) -> GroupCase {
    let i = &item.input;
    let mut c = GroupCase {
        name: String::new(),
        description: format!("Fuzz mutation {} of {}.", item.mutation, item.base),
        certs_b64: i.certs.iter().map(|x| b64(x)).collect(),
        trusted_roots_b64: Some(i.trusted_roots.iter().map(|x| b64(x)).collect()),
        endpoint_hostname: Some(i.endpoint_hostname.clone()),
        verification_time_unix: Some(i.verification_time_unix),
        payload_b64: Some(b64(&i.payload)),
        detached_signature_b64: b64(&i.detached_signature),
        ..Default::default()
    };
    case::record(&mut c, want);
    case::record_profiles(&mut c, i, want);
    c.info.insert("fuzz_mutation".into(), item.mutation.clone().into());
    c.info.insert(
        "found_with".into(),
        json!({ "adapter": adapter, "verdict": got.verdict, "error": got.error, "detail": got.detail }),
    );
    c
}

/// Adds new disagreement cases to `groups/fuzz-regressions.json`.
fn save(dir: &std::path::Path, new: BTreeMap<String, GroupCase>) {
    let path = dir.join("groups/fuzz-regressions.json");
    let mut g: GroupFile = match fs::read(&path) {
        Ok(b) => serde_json::from_slice(&b).unwrap(),
        Err(_) => GroupFile {
            group: "fuzz-regressions".into(),
            description: "Inputs where the differential fuzz harness found a native verifier that differs from libdd-rc. expected is the libdd-rc result. found_with is the first verifier result (informative).".into(),
            source: None,
            mode: "verify".into(),
            defaults: Defaults {
                trusted_roots: vec!["certs/root.der".into()],
                endpoint_hostname: "config.datadoghq.com".into(),
                verification_time_unix: 1796083200,
            },
            cases: vec![],
        },
    };
    let known: std::collections::BTreeSet<String> =
        g.cases.iter().filter_map(|c| c.info.get("signature").and_then(|v| v.as_str()).map(String::from)).collect();
    let mut added = 0;
    for (k, mut c) in new {
        if known.contains(&k) {
            continue;
        }
        c.name = format!("fuzz_{:03}", g.cases.len() + 1);
        c.info.insert("signature".into(), k.into());
        g.cases.push(c);
        added += 1;
    }
    case::write_group(dir, "fuzz-regressions.json", &g);
    println!("saved {added} new case(s) to groups/fuzz-regressions.json ({} in all)", g.cases.len());
}
