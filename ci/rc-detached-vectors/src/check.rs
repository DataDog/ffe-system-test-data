//! Runs every case in `vectors.json` and `groups/*.json` through the real
//! libdd-rc verifier and fails if any outcome differs from the recorded
//! expectation.
//!
//! Each case runs through the libdd-rc envelope path (see `oracle.rs`). The
//! core cases also run with `cert_id_hex` and `signature_b64` directly, as the
//! first version of this checker did, and both results must agree.

use std::{collections::BTreeMap, path::PathBuf};

use rcvectors::{
    case::{Loaded, load_core, load_groups},
    oracle::{self, Input},
};

fn main() {
    let dir: PathBuf = std::env::args().nth(1).unwrap_or_else(|| "fixtures".into()).into();
    let quiet = std::env::args().any(|a| a == "--quiet");
    let verbose = std::env::args().any(|a| a == "--verbose");
    let mut cases: Vec<Loaded> = load_core(&dir);
    cases.extend(load_groups(&dir));

    let mut failures = 0;
    let mut counts: BTreeMap<String, (usize, usize)> = BTreeMap::new();
    for c in &cases {
        let got = oracle::run(&c.input);
        let mut ok = got.verdict == c.expected.verdict && got.error == c.expected.error;
        if let Some((cert_id, sig)) = &c.legacy {
            let legacy = Input {
                detached_signature: rcvectors::case::envelope(cert_id, sig),
                ..c.input.clone()
            };
            let l = oracle::run(&legacy);
            if l.error != got.error {
                eprintln!("  {}: envelope path {:?} != cert_id/signature path {:?}", c.name, got.error, l.error);
                ok = false;
            }
        }
        // The stored profile results must be the ones that the profile rule
        // gives for the libdd-rc result.
        let want_profiles = rcvectors::case::profile_results(&c.input, &got);
        let stored: std::collections::BTreeMap<String, (String, Option<String>, bool)> = c
            .profiles
            .iter()
            .map(|(k, v)| (k.clone(), (v.verdict.clone(), v.error.clone(), c.error_informative(k))))
            .collect();
        let derived: std::collections::BTreeMap<String, (String, Option<String>, bool)> = want_profiles
            .iter()
            .map(|(k, v)| (k.clone(), (v.expected.clone(), v.error.clone(), v.rule_code_informative)))
            .collect();
        if stored != derived {
            eprintln!("  {}/{}: stored profiles {stored:?} != profile rule {derived:?}", c.group, c.name);
            ok = false;
        }
        let e = counts.entry(c.group.clone()).or_default();
        e.0 += 1;
        if !ok {
            failures += 1;
            e.1 += 1;
        }
        if !ok || !quiet {
            if (!ok || verbose) && !got.detail.is_empty() {
                eprintln!("  {}/{}: {}", c.group, c.name, got.detail);
            }
            println!(
                "{} {}/{}: want={:?} got={:?}",
                if ok { "PASS" } else { "FAIL" },
                c.group,
                c.name,
                c.expected.error,
                got.error
            );
        }
    }
    for (g, (n, f)) in &counts {
        println!("group {g}: {n} cases, {f} failures");
    }
    if failures > 0 {
        eprintln!("{failures} case(s) differ from libdd-rc");
        std::process::exit(1);
    }
    println!("all {} cases match libdd-rc", cases.len());
}
