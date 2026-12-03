//! Converts Wycheproof `ecdsa_secp256r1_sha256_test.json` into
//! `groups/wycheproof-ecdsa-p256.json`.
//!
//! Each Wycheproof test group has one public key. The importer issues one
//! leaf for that key under `intermediate_us1`. Each test becomes a case: the
//! payload is `msg` and the envelope signature is `sig`. `expected` is the
//! libdd-rc result. `wycheproof_result` is informative.
//!
//! ```text
//! cargo run --bin import-wycheproof -- response-signing/rc-detached \
//!     <wycheproof>/testvectors_v1/ecdsa_secp256r1_sha256_test.json <commit>
//! ```

use std::{fs, path::PathBuf};

use rcvectors::{
    case::{Defaults, GroupCase, GroupFile, b64, envelope, input_of, record, write_group},
    oracle,
    pki::{self, Issuer, Key, Spec},
};
use serde_json::{Value, json};

const ENDPOINT: &str = "config.datadoghq.com";

fn main() {
    let a: Vec<String> = std::env::args().collect();
    let dir = PathBuf::from(&a[1]);
    let src: Value = serde_json::from_slice(&fs::read(&a[2]).unwrap()).unwrap();
    let commit = &a[3];
    let us1 = Issuer::from_cert(
        &fs::read(dir.join("certs/intermediate_us1.der")).unwrap(),
        Key::load_or_create(&dir.join("keys"), "intermediate_us1"),
    );

    let mut g = GroupFile {
        group: "wycheproof-ecdsa-p256".into(),
        description: "Wycheproof ECDSA P-256 SHA-256 DER signature tests. Each test group key is the key of one leaf under intermediate_us1. The payload is the test msg. The envelope signature is the test sig.".into(),
        source: Some(json!({
            "repository": "https://github.com/C2SP/wycheproof",
            "commit": commit,
            "path": "testvectors_v1/ecdsa_secp256r1_sha256_test.json",
            "license": "Apache-2.0",
            "license_file": "third_party/wycheproof/LICENSE",
        })),
        mode: "verify".into(),
        defaults: Defaults {
            trusted_roots: vec!["certs/root.der".into()],
            endpoint_hostname: ENDPOINT.into(),
            verification_time_unix: 1796083200,
        },
        cases: vec![],
    };
    let mut disagree = 0;
    for (gi, tg) in src["testGroups"].as_array().unwrap().iter().enumerate() {
        let spki = hex::decode(tg["publicKeyDer"].as_str().unwrap()).unwrap();
        let ski = pki::key_id(&spki);
        let spec = Spec::leaf(&format!("Wycheproof key {gi}"), ENDPOINT, spki, &ski, &us1);
        let leaf = b64(&pki::issue(&spec, &us1));
        for t in tg["tests"].as_array().unwrap() {
            let id = t["tcId"].as_u64().unwrap();
            let sig = hex::decode(t["sig"].as_str().unwrap()).unwrap();
            let wp = t["result"].as_str().unwrap().to_string();
            let mut c = GroupCase {
                name: format!("tc{id:03}"),
                description: format!("Wycheproof tcId {id}: {}.", t["comment"].as_str().unwrap()),
                certs: vec!["certs/intermediate_us1.der".into()],
                certs_b64: vec![leaf.clone()],
                payload_b64: Some(b64(&hex::decode(t["msg"].as_str().unwrap()).unwrap())),
                detached_signature_b64: b64(&envelope(&ski, &sig)),
                ..Default::default()
            };
            c.info.insert("wycheproof_tc_id".into(), id.into());
            c.info.insert("wycheproof_group".into(), gi.into());
            c.info.insert("wycheproof_result".into(), wp.clone().into());
            c.info.insert("wycheproof_flags".into(), t["flags"].clone());
            let out = oracle::run(&input_of(&dir, &g, &c));
            record(&mut c, &out);
            let agrees = match wp.as_str() {
                "valid" => c.expected == "accept",
                "invalid" => c.expected == "reject",
                _ => true,
            };
            if !agrees {
                disagree += 1;
                println!("disagree tc{id}: wycheproof={wp} libdd-rc={:?} ({})", out.error, t["comment"]);
            }
            g.cases.push(c);
        }
    }
    println!("{} cases, {disagree} disagree with the Wycheproof result", g.cases.len());
    write_group(&dir, "wycheproof-ecdsa-p256.json", &g);
}
