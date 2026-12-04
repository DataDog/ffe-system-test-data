//! Converts x509-limbo test cases into `groups/limbo.json` (verify mode) and
//! `groups/limbo-chain.json` (chain mode).
//!
//! Selection: `validation_kind` SERVER, and not the `crl::`, `online::` or
//! `rfc9881::` (ML-DSA) cases or a case with the `has-crl` feature. The
//! `bettertls::` cases are sampled: every 40th case in id order.
//!
//! - A case whose peer key is an EC P-256 key goes to `limbo.json`. The leaf
//!   key signs `payloads/ffe_precomputed.json`.
//! - Every other case goes to `limbo-chain.json`. The payload signature is a
//!   placeholder, so libdd-rc `Signature` means "chain accepted".
//!
//! libdd-rc cannot load a root without an AKI keyIdentifier. Most limbo roots
//! have none, so the importer adds one (`limbo_root_adapted`). See
//! `adapt_root`.
//!
//! `expected` is the libdd-rc result. `limbo_expected_result` is informative.
//! The importer also writes `third_party/x509-limbo/DISAGREEMENTS.md`.
//!
//! ```text
//! cargo run --bin import-limbo -- response-signing/rc-detached <limbo>/limbo.json <commit>
//! ```

use std::{collections::BTreeMap, fmt::Write as _, fs, path::PathBuf};

use aws_lc_rs::{
    rand::SystemRandom,
    signature::{ECDSA_P256_SHA256_ASN1_SIGNING, EcdsaKeyPair},
};
use base64::{Engine, engine::general_purpose::STANDARD as B64};
use rcvectors::{
    case::{Defaults, GroupCase, GroupFile, b64, envelope, input_of, record, write_group},
    der, oracle,
};
use serde_json::{Value, json};

const PAYLOAD: &str = "payloads/ffe_precomputed.json";
const DEFAULT_TIME: u64 = 1796083200;
/// A DER ECDSA value (r = 1, s = 1) that never verifies.
const PLACEHOLDER_SIG: &[u8] = &[0x30, 0x06, 0x02, 0x01, 0x01, 0x02, 0x01, 0x01];
const BETTERTLS_SAMPLE: usize = 40;

fn pem_blocks(s: &str) -> Vec<(String, Vec<u8>)> {
    let mut out = vec![];
    let mut label = String::new();
    let mut body = String::new();
    for line in s.lines() {
        let l = line.trim();
        if let Some(rest) = l.strip_prefix("-----BEGIN ") {
            label = rest.trim_end_matches('-').to_string();
            body.clear();
        } else if l.starts_with("-----END ") {
            out.push((label.clone(), B64.decode(&body).unwrap()));
        } else {
            body.push_str(l);
        }
    }
    out
}

fn pem_list(v: &Value) -> Vec<Vec<u8>> {
    match v {
        Value::Array(a) => a.iter().flat_map(|x| pem_blocks(x.as_str().unwrap())).map(|(_, d)| d).collect(),
        Value::String(s) => pem_blocks(s).into_iter().map(|(_, d)| d).collect(),
        _ => vec![],
    }
}

fn p256_key(v: &Value) -> Option<EcdsaKeyPair> {
    let (label, der) = pem_blocks(v.as_str()?).into_iter().next()?;
    match label.as_str() {
        "EC PRIVATE KEY" => EcdsaKeyPair::from_private_key_der(&ECDSA_P256_SHA256_ASN1_SIGNING, &der).ok(),
        "PRIVATE KEY" => EcdsaKeyPair::from_pkcs8(&ECDSA_P256_SHA256_ASN1_SIGNING, &der).ok(),
        _ => None,
    }
}

/// Adds an AKI keyIdentifier (and an SKI if it is missing) to a v3 root that
/// has no AKI. libdd-rc cannot load a root without an AKI. A trust anchor
/// signature is never checked, so the old signature stays. Returns `None` if
/// the root already has an AKI or is not v3.
fn adapt_root(cert: &[u8]) -> Option<Vec<u8>> {
    use rcvectors::der::{El, Tlv};
    let parts = der::cert_parts(cert)?;
    if parts.extensions.iter().any(|(o, _)| o == &[0x55, 0x1d, 0x23]) {
        return None;
    }
    let ski = der::ski(cert).unwrap_or_else(|| rcvectors::pki::key_id(parts.spki.full));
    let outer = El::parse(cert)?.children();
    let mut fields: Vec<Tlv> = vec![];
    let mut done = false;
    for f in parts.tbs.children() {
        if f.tag == 0xa3 {
            let mut exts: Vec<Tlv> = f.children().first()?.children().iter().map(|e| Tlv::verbatim(e.full.to_vec())).collect();
            if der::ski(cert).is_none() {
                exts.push(rcvectors::pki::ext_ski(&ski).tlv());
            }
            exts.push(rcvectors::pki::ext_aki(&ski).tlv());
            fields.push(Tlv::cons(0xa3, vec![Tlv::seq(exts)]));
            done = true;
        } else {
            fields.push(Tlv::verbatim(f.full.to_vec()));
        }
    }
    if !done {
        return None;
    }
    Some(Tlv::seq(vec![Tlv::seq(fields), Tlv::verbatim(outer.get(1)?.full.to_vec()), Tlv::verbatim(outer.get(2)?.full.to_vec())]).encode())
}

fn unix(s: &str) -> u64 {
    time::OffsetDateTime::parse(s, &time::format_description::well_known::Rfc3339)
        .unwrap()
        .unix_timestamp() as u64
}

fn new_group(name: &str, mode: &str, desc: &str, commit: &str) -> GroupFile {
    GroupFile {
        group: name.into(),
        description: desc.into(),
        source: Some(json!({
            "repository": "https://github.com/C2SP/x509-limbo",
            "commit": commit,
            "path": "limbo.json",
            "license": "Apache-2.0",
            "license_file": "third_party/x509-limbo/LICENSE",
            "selection": format!("validation_kind SERVER; not crl::, online::, rfc9881:: or has-crl; every {BETTERTLS_SAMPLE}th bettertls:: case in id order"),
        })),
        mode: mode.into(),
        defaults: Defaults {
            trusted_roots: vec![],
            endpoint_hostname: "config.datadoghq.com".into(),
            verification_time_unix: DEFAULT_TIME,
        },
        cases: vec![],
    }
}

fn main() {
    let a: Vec<String> = std::env::args().collect();
    let dir = PathBuf::from(&a[1]);
    let src: Value = serde_json::from_slice(&fs::read(&a[2]).unwrap()).unwrap();
    let commit = a[3].clone();
    let payload = fs::read(dir.join(PAYLOAD)).unwrap();

    let mut tcs: Vec<&Value> = src["testcases"].as_array().unwrap().iter().collect();
    tcs.sort_by(|x, y| x["id"].as_str().cmp(&y["id"].as_str()));
    let mut bettertls = 0usize;
    let mut verify = new_group("limbo", "verify", "x509-limbo cases with an EC P-256 leaf key. The leaf key signs payloads/ffe_precomputed.json. The endpoint hostname is the limbo expected peer name.", &commit);
    let mut chain = new_group("limbo-chain", "chain", "x509-limbo cases without a usable P-256 leaf key. The payload signature is a placeholder (r = 1, s = 1), so a libdd-rc Signature error means the chain is accepted.", &commit);
    // (case, limbo expected, libdd-rc chain verdict, libdd-rc error)
    let mut rows: Vec<(String, String, String, String, String)> = vec![];

    for tc in tcs {
        let id = tc["id"].as_str().unwrap();
        let feats: Vec<&str> = tc["features"].as_array().map(|f| f.iter().filter_map(|x| x.as_str()).collect()).unwrap_or_default();
        if tc["validation_kind"] != "SERVER"
            || ["crl::", "online::", "rfc9881::"].iter().any(|p| id.starts_with(p))
            || feats.contains(&"has-crl")
        {
            continue;
        }
        if id.starts_with("bettertls::") {
            bettertls += 1;
            if bettertls % BETTERTLS_SAMPLE != 1 {
                continue;
            }
        }
        let mut roots = pem_list(&tc["trusted_certs"]);
        let mut adapted = false;
        for r in roots.iter_mut() {
            if let Some(n) = adapt_root(r) {
                *r = n;
                adapted = true;
            }
        }
        let inters = pem_list(&tc["untrusted_intermediates"]);
        let peer = pem_list(&tc["peer_certificate"]).into_iter().next().unwrap();
        let host = tc["expected_peer_name"]["value"].as_str().unwrap_or("config.datadoghq.com").to_string();
        let t = tc["validation_time"].as_str().map(unix);
        let cert_id = der::ski(&peer).unwrap_or_else(|| vec![0; 20]);
        let key = p256_key(&tc["peer_certificate_key"]);
        let is_verify = key.is_some();
        let sig = match &key {
            Some(k) => k.sign(&SystemRandom::new(), &payload).unwrap().as_ref().to_vec(),
            None => PLACEHOLDER_SIG.to_vec(),
        };
        let mut certs = vec![b64(&peer)];
        certs.extend(inters.iter().map(|d| b64(d)));
        let limbo_expected = tc["expected_result"].as_str().unwrap().to_string();
        let mut c = GroupCase {
            name: id.replace("::", "__"),
            description: tc["description"].as_str().unwrap_or("").trim().to_string(),
            certs_b64: certs,
            trusted_roots_b64: Some(roots.iter().map(|d| b64(d)).collect()),
            endpoint_hostname: Some(host),
            verification_time_unix: t,
            payload_file: Some(PAYLOAD.into()),
            detached_signature_b64: b64(&envelope(&cert_id, &sig)),
            ..Default::default()
        };
        c.info.insert("limbo_id".into(), id.into());
        c.info.insert("limbo_expected_result".into(), limbo_expected.clone().into());
        c.info.insert("limbo_features".into(), json!(feats));
        if adapted {
            c.info.insert("limbo_root_adapted".into(), true.into());
        }
        if let Some(e) = tc["extended_key_usage"].as_array().filter(|e| !e.is_empty()) {
            c.info.insert("limbo_extended_key_usage".into(), json!(e));
        }
        if !tc["max_chain_depth"].is_null() {
            c.info.insert("limbo_max_chain_depth".into(), tc["max_chain_depth"].clone());
        }
        let g = if is_verify { &mut verify } else { &mut chain };
        let out = oracle::run(&input_of(&dir, g, &c));
        record(&mut c, &out);
        let chain_ok = if is_verify { out.error.is_none() } else { out.error.as_deref() == Some("Signature") };
        let limbo_ok = limbo_expected == "SUCCESS";
        if chain_ok != limbo_ok {
            rows.push((
                g.group.clone(),
                id.into(),
                limbo_expected,
                if chain_ok { "accept" } else { "reject" }.into(),
                out.error.clone().unwrap_or_else(|| "-".into()),
            ));
        }
        g.cases.push(c);
    }

    for g in [&verify, &chain] {
        println!("{}: {} cases", g.group, g.cases.len());
        write_group(&dir, &format!("{}.json", g.group), g);
    }

    // The disagreement list, grouped by the libdd-rc error.
    let mut by_err: BTreeMap<String, Vec<&(String, String, String, String, String)>> = BTreeMap::new();
    for r in &rows {
        by_err.entry(r.4.clone()).or_default().push(r);
    }
    let mut md = String::new();
    writeln!(md, "# libdd-rc and x509-limbo disagreements\n").unwrap();
    writeln!(md, "Generated by `import-limbo` from x509-limbo commit `{commit}`. Do not edit.\n").unwrap();
    writeln!(md, "A row is a case where the libdd-rc chain verdict is not the limbo `expected_result`. In chain mode, libdd-rc `Signature` means the chain is accepted.\n").unwrap();
    writeln!(md, "Total: {} of {} cases.\n", rows.len(), verify.cases.len() + chain.cases.len()).unwrap();
    writeln!(md, "| libdd-rc error | Cases |\n| --- | --- |").unwrap();
    for (e, v) in &by_err {
        writeln!(md, "| `{e}` | {} |", v.len()).unwrap();
    }
    writeln!(md, "\n| Group | limbo id | limbo | libdd-rc chain | libdd-rc error |\n| --- | --- | --- | --- | --- |").unwrap();
    for r in &rows {
        writeln!(md, "| {} | `{}` | {} | {} | `{}` |", r.0, r.1, r.2, r.3, r.4).unwrap();
    }
    fs::write(dir.join("third_party/x509-limbo/DISAGREEMENTS.md"), md).unwrap();
    println!("{} disagreements", rows.len());
    for (e, v) in &by_err {
        println!("  {e}: {}", v.len());
    }
}
