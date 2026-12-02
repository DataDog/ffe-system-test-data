//! Generates `groups/alg-mixed.json`: 81 chains, one for each pair of root
//! and intermediate signature algorithm. The 9 algorithms are P-256 with
//! SHA-256, SHA-384 and SHA-512, P-384 with SHA-384, P-521 with SHA-512,
//! Ed25519, and RSA-2048 with SHA-256, SHA-384 and SHA-512. The leaf key is
//! the core `leaf_valid` P-256 key. The 49 pairs without P-256 SHA-384 or
//! SHA-512 are the case set of the thin Rust reference tool
//! `thin-rust/reference/algtest` (libdd-rc-mobile-spike). The keys are new and
//! stay in `keys/alg/`.
//!
//! rcgen has no P-256 with SHA-384 or SHA-512. For these, rcgen makes the
//! certificate and [`resign`] changes the signature algorithm and signs the
//! TBS again with aws-lc.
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
use p256::{
    ecdsa::{Signature, SigningKey, signature::hazmat::PrehashSigner},
    pkcs8::DecodePrivateKey,
};
use sha2::{Digest, Sha384, Sha512};
use rcvectors::{
    case::{Defaults, GroupCase, GroupFile, b64, envelope, input_of, record, record_profiles, write_group},
    der::{self, El, Tlv},
    oracle,
    pki::{self, Key},
};

/// A P-256 signature with another hash: the AlgorithmIdentifier OID and the
/// digest function.
type P256Hash = (&'static str, fn(&[u8]) -> Vec<u8>);
const P256_SHA384: P256Hash = ("1.2.840.10045.4.3.3", |m| Sha384::digest(m).to_vec());
const P256_SHA512: P256Hash = ("1.2.840.10045.4.3.4", |m| Sha512::digest(m).to_vec());

/// Signs the TBS of `cert` again with the P-256 key `issuer` and `hash`. The
/// TBS signature field and the outer AlgorithmIdentifier get the new OID.
/// The `p256` crate truncates the digest to 256 bits (FIPS 186-4).
fn resign(cert: &[u8], issuer: &KeyPair, hash: P256Hash) -> Vec<u8> {
    let outer = El::parse(cert).unwrap().children();
    let tbs = outer[0];
    let fields: Vec<Tlv> = tbs
        .children()
        .iter()
        .enumerate()
        .map(|(i, f)| if i == 2 { pki::alg(hash.0) } else { Tlv::verbatim(f.full.to_vec()) })
        .collect();
    let tbs = Tlv::seq(fields).encode();
    let sk = SigningKey::from_pkcs8_der(&issuer.serialize_der()).unwrap();
    let sig: Signature = sk.sign_prehash(&(hash.1)(&tbs)).unwrap();
    pki::cert_from_parts(Tlv::verbatim(tbs), pki::alg(hash.0), sig.to_der().as_bytes()).encode()
}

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
    // (name, rcgen key and signature algorithm, P-256 hash change).
    let algs: &[(&str, &'static SignatureAlgorithm, Option<P256Hash>)] = &[
        ("p256-sha256", &PKCS_ECDSA_P256_SHA256, None),
        ("p256-sha384", &PKCS_ECDSA_P256_SHA256, Some(P256_SHA384)),
        ("p256-sha512", &PKCS_ECDSA_P256_SHA256, Some(P256_SHA512)),
        ("p384-sha384", &PKCS_ECDSA_P384_SHA384, None),
        ("p521-sha512", &PKCS_ECDSA_P521_SHA512, None),
        ("ed25519", &PKCS_ED25519, None),
        ("rsa2048-sha256", &PKCS_RSA_SHA256, None),
        ("rsa2048-sha384", &PKCS_RSA_SHA384, None),
        ("rsa2048-sha512", &PKCS_RSA_SHA512, None),
    ];
    let leaf_pem = fs::read_to_string(dir.join("keys/leaf_valid.key.pem")).unwrap();
    let leaf_key = KeyPair::from_pem(&leaf_pem).unwrap();
    let signer = Key::from_rcgen(&leaf_key);
    let payload = fs::read(dir.join(PAYLOAD)).unwrap();

    let mut g = GroupFile {
        group: "alg-mixed".into(),
        description: "Root x intermediate certificate signature algorithms (P-256 with SHA-256/384/512, P-384 SHA-384, P-521 SHA-512, Ed25519, RSA-2048 with SHA-256/384/512), 81 chains with a P-256 leaf. The mobile-p256 profile rejects every chain with a certificate signature that is not ECDSA P-256 with SHA-256.".into(),
        source: Some(serde_json::json!({
            "case_set": "libdd-rc-mobile-spike thin-rust/reference/algtest",
            "note": "The 7 x 7 algtest pairs, plus P-256 with SHA-384 and SHA-512 (9 x 9). The keys and certificates are new (keys/alg/)."
        })),
        mode: "verify".into(),
        defaults: Defaults { trusted_roots: vec![], endpoint_hostname: ENDPOINT.into(), verification_time_unix: 1796083200 },
        cases: vec![],
    };
    for (rname, ralg, rhash) in algs {
        let rk = key(&dir, &format!("root_{rname}"), ralg);
        let rp = params(&format!("Spike Alg Root ({rname})"), true);
        let mut root = rp.self_signed(&rk).unwrap().der().to_vec();
        if let Some(h) = rhash {
            root = resign(&root, &rk, *h);
        }
        let root_issuer = Issuer::from_params(&rp, &rk);
        for (iname, ialg, ihash) in algs {
            let ik = key(&dir, &format!("intermediate_{iname}"), ialg);
            let ip = params(&format!("Spike Alg Intermediate ({iname})"), true);
            let mut int = ip.signed_by(&ik, &root_issuer).unwrap().der().to_vec();
            if let Some(h) = rhash {
                int = resign(&int, &rk, *h);
            }
            let int_issuer = Issuer::from_params(&ip, &ik);
            let mut leaf = params("FFE signer (alg)", false).signed_by(&leaf_key, &int_issuer).unwrap().der().to_vec();
            if let Some(h) = ihash {
                leaf = resign(&leaf, &ik, *h);
            }
            let cert_id = der::ski(&leaf).unwrap();
            let mut c = GroupCase {
                name: format!("root_{rname}__intermediate_{iname}").replace('-', "_"),
                description: format!("Root key and signature {rname}, intermediate key and signature {iname}, P-256 leaf."),
                certs_b64: vec![b64(&leaf), b64(&int)],
                trusted_roots_b64: Some(vec![b64(&root)]),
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
