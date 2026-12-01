//! Runs every case in `vectors.json` through the real libdd-rc verifier
//! (`rc_x509_trust::TrustStore::verify`) and fails if any outcome differs
//! from the recorded expectation.

use std::{fs, path::PathBuf};

use base64::{Engine, engine::general_purpose::STANDARD as B64};
use rc_crypto::{Signature, certificate::Certificate};
use rc_x509_roots::RootCertificate;
use rc_x509_trust::{
    EndpointHostname,
    cert::UntrustedCert,
    trust_store::{MemoryCertCache, TrustStore, VerificationError},
};
use serde_json::Value;

fn error_kind(e: &VerificationError) -> String {
    match e {
        VerificationError::MissingLeafCert(_) => "MissingLeafCert".into(),
        VerificationError::ChainBuild(_) => "ChainBuild".into(),
        VerificationError::Signature(_) => "Signature".into(),
        VerificationError::ChainVerify { error, .. } => {
            let dbg = format!("{error:?}");
            let variant = dbg.split(|c: char| !c.is_alphanumeric()).next().unwrap_or("");
            format!("ChainVerify:{variant}")
        }
    }
}

fn main() {
    let dir: PathBuf = std::env::args().nth(1).unwrap_or_else(|| "fixtures".into()).into();
    let v: Value = serde_json::from_slice(&fs::read(dir.join("vectors.json")).unwrap()).unwrap();
    let root_der = fs::read(dir.join(v["trusted_roots"][0].as_str().unwrap())).unwrap();
    let root = RootCertificate::from_trusted_cert(Certificate::from_der(root_der).unwrap());

    let mut failures = 0;
    for case in v["cases"].as_array().unwrap() {
        let name = case["name"].as_str().unwrap();
        let store = TrustStore::new([root.clone()], MemoryCertCache::new(1 << 20));
        store.add(case["certs"].as_array().unwrap().iter().map(|f| {
            UntrustedCert::from_der(fs::read(dir.join(f.as_str().unwrap())).unwrap()).unwrap()
        }));

        let env = &case["envelope"];
        let cert_id = hex::decode(env["cert_id_hex"].as_str().unwrap()).unwrap();
        let sig = B64.decode(env["signature_b64"].as_str().unwrap()).unwrap();
        let payload = fs::read(dir.join(case["payload_file"].as_str().unwrap())).unwrap();
        let endpoint =
            EndpointHostname::try_from(case["endpoint_hostname"].as_str().unwrap().to_string())
                .unwrap();

        let got = match Signature::try_from(&*sig) {
            Err(_) => Some("Signature".to_string()),
            Ok(sig) => store
                .verify(&cert_id.as_slice().try_into().unwrap(), &sig, &payload, &endpoint)
                .err()
                .map(|e| {
                    eprintln!("  {name}: {e}");
                    error_kind(&e)
                }),
        };
        let want = case["libdd_rc_error"].as_str().map(str::to_string);
        let ok = got == want;
        if !ok {
            failures += 1;
        }
        println!("{} {name}: want={want:?} got={got:?}", if ok { "PASS" } else { "FAIL" });
    }
    if failures > 0 {
        eprintln!("{failures} case(s) differ from libdd-rc");
        std::process::exit(1);
    }
    println!("all cases match libdd-rc");
}
