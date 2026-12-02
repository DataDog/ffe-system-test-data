//! Generates `groups/alg-mixed.json`: 49 chains, one for each pair of root
//! and intermediate signature algorithm (P-256, P-384, P-521, Ed25519 and
//! RSA-2048 with SHA-256, SHA-384 and SHA-512). The leaf key is the core
//! `leaf_valid` P-256 key. The case set is the one of the thin Rust reference
//! tool `thin-rust/reference/algtest` (libdd-rc-mobile-spike). The keys are
//! new and stay in `keys/alg/`.
//!
//! `expected` is the libdd-rc result. `profiles` holds the `mobile-p256`
//! result (see `profile.rs`).
//!
//! ```text
//! cargo run --bin alg-gen -- response-signing/rc-detached
//! ```

use std::{fs, path::PathBuf};

use rcgen::{
    BasicConstraints, CertificateParams, DnType, ExtendedKeyUsagePurpose, IsCa, Issuer, KeyIdMethod, KeyPair,
    KeyUsagePurpose, PKCS_ECDSA_P256_SHA256, PKCS_ECDSA_P384_SHA384, PKCS_ECDSA_P521_SHA512, PKCS_ED25519,
    PKCS_RSA_SHA256, PKCS_RSA_SHA384, PKCS_RSA_SHA512, SignatureAlgorithm,
};
use rcvectors::{
    case::{Defaults, GroupCase, GroupFile, b64, envelope, input_of, record, record_profiles, write_group},
    der, oracle,
    pki::Key,
};

const ENDPOINT: &str = "config.datadoghq.com";
const PAYLOAD: &str = "payloads/ffe_precomputed.json";

fn ymd(unix: i64) -> time::OffsetDateTime {
    time::OffsetDateTime::from_unix_timestamp(unix).unwrap()
}

fn params(cn: &str, ca: bool) -> CertificateParams {
    let sans = if ca { vec![] } else { vec![ENDPOINT.to_string()] };
    let mut p = CertificateParams::new(sans).unwrap();
    p.distinguished_name.remove(DnType::CommonName);
    p.distinguished_name.push(DnType::OrganizationName, "libdd-rc mobile spike (TEST ONLY)");
    p.distinguished_name.push(DnType::CommonName, cn);
    p.not_before = ymd(1735689600);
    p.not_after = ymd(2019686400);
    p.use_authority_key_identifier_extension = true;
    p.key_identifier_method = KeyIdMethod::Sha256;
    if ca {
        p.is_ca = IsCa::Ca(BasicConstraints::Unconstrained);
        p.key_usages = vec![KeyUsagePurpose::KeyCertSign, KeyUsagePurpose::CrlSign];
    } else {
        p.is_ca = IsCa::ExplicitNoCa;
        p.key_usages = vec![KeyUsagePurpose::DigitalSignature];
        p.extended_key_usages = vec![ExtendedKeyUsagePurpose::CodeSigning];
    }
    p
}

/// Loads `keys/alg/<name>.key.pem`, or makes a new key and saves it.
fn key(dir: &std::path::Path, name: &str, alg: &'static SignatureAlgorithm) -> KeyPair {
    let path = dir.join(format!("keys/alg/{name}.key.pem"));
    match fs::read_to_string(&path) {
        Ok(pem) => KeyPair::from_pem_and_sign_algo(&pem, alg).unwrap(),
        Err(_) => {
            let k = KeyPair::generate_for(alg).unwrap_or_else(|e| panic!("{name}: {e}"));
            fs::create_dir_all(path.parent().unwrap()).unwrap();
            fs::write(&path, k.serialize_pem()).unwrap();
            k
        }
    }
}

fn main() {
    let dir: PathBuf = std::env::args().nth(1).unwrap_or_else(|| "response-signing/rc-detached".into()).into();
    let algs: &[(&str, &'static SignatureAlgorithm)] = &[
        ("p256-sha256", &PKCS_ECDSA_P256_SHA256),
        ("p384-sha384", &PKCS_ECDSA_P384_SHA384),
        ("p521-sha512", &PKCS_ECDSA_P521_SHA512),
        ("ed25519", &PKCS_ED25519),
        ("rsa2048-sha256", &PKCS_RSA_SHA256),
        ("rsa2048-sha384", &PKCS_RSA_SHA384),
        ("rsa2048-sha512", &PKCS_RSA_SHA512),
    ];
    let leaf_pem = fs::read_to_string(dir.join("keys/leaf_valid.key.pem")).unwrap();
    let leaf_key = KeyPair::from_pem(&leaf_pem).unwrap();
    let signer = Key::from_rcgen(&leaf_key);
    let payload = fs::read(dir.join(PAYLOAD)).unwrap();

    let mut g = GroupFile {
        group: "alg-mixed".into(),
        description: "Root x intermediate certificate signature algorithms (P-256, P-384, P-521, Ed25519, RSA-2048 with SHA-256/384/512), 49 chains with a P-256 leaf. libdd-rc accepts all of them. The mobile-p256 profile rejects every chain that is not ECDSA P-256 from the leaf to the root.".into(),
        source: Some(serde_json::json!({
            "case_set": "libdd-rc-mobile-spike thin-rust/reference/algtest",
            "note": "Same 7 x 7 algorithm pairs. The keys and certificates are new (keys/alg/)."
        })),
        mode: "verify".into(),
        defaults: Defaults { trusted_roots: vec![], endpoint_hostname: ENDPOINT.into(), verification_time_unix: 1796083200 },
        cases: vec![],
    };
    for (rname, ralg) in algs {
        let rk = key(&dir, &format!("root_{rname}"), ralg);
        let rp = params(&format!("Spike Alg Root ({rname})"), true);
        let root = rp.self_signed(&rk).unwrap();
        let root_issuer = Issuer::from_params(&rp, &rk);
        for (iname, ialg) in algs {
            let ik = key(&dir, &format!("intermediate_{iname}"), ialg);
            let ip = params(&format!("Spike Alg Intermediate ({iname})"), true);
            let int = ip.signed_by(&ik, &root_issuer).unwrap();
            let int_issuer = Issuer::from_params(&ip, &ik);
            let leaf = params("FFE signer (alg)", false).signed_by(&leaf_key, &int_issuer).unwrap();
            let cert_id = der::ski(leaf.der()).unwrap();
            let mut c = GroupCase {
                name: format!("root_{rname}__intermediate_{iname}").replace('-', "_"),
                description: format!("Root key and signature {rname}, intermediate key and signature {iname}, P-256 leaf."),
                certs_b64: vec![b64(leaf.der()), b64(int.der())],
                trusted_roots_b64: Some(vec![b64(root.der())]),
                payload_file: Some(PAYLOAD.into()),
                detached_signature_b64: b64(&envelope(&cert_id, &signer.sign(&payload))),
                ..Default::default()
            };
            c.info.insert("root_algorithm".into(), (*rname).into());
            c.info.insert("intermediate_algorithm".into(), (*iname).into());
            let input = input_of(&dir, &g, &c);
            let o = oracle::run(&input);
            record(&mut c, &o);
            record_profiles(&mut c, &input, &o);
            g.cases.push(c);
        }
    }
    let acc = g.cases.iter().filter(|c| c.expected == "accept").count();
    let mob = g.cases.iter().filter(|c| c.profiles.contains_key("mobile-p256")).count();
    println!("alg-mixed.json: {} cases, libdd-rc accepts {acc}, mobile-p256 differs on {mob}", g.cases.len());
    for c in g.cases.iter().filter(|c| c.expected != "accept") {
        println!("  libdd-rc rejects {}: {:?}", c.name, c.libdd_rc_error);
    }
    write_group(&dir, "alg-mixed.json", &g);
}
