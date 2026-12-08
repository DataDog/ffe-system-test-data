//! Generates the shared test PKI and golden signature vectors.
//!
//! Output goes to `fixtures/` (or the directory given as the first argument).
//! Every prototype (libdd-rc on Android/iOS, native Kotlin and Swift
//! verifiers) must produce the `expected` outcome for every case in
//! `fixtures/vectors.json`. `vector-check` confirms the expectations against
//! the real libdd-rc verifier.

use std::{fs, path::PathBuf, sync::OnceLock};

use aws_lc_rs::{
    rand::SystemRandom,
    signature::{ECDSA_P256_SHA256_ASN1_SIGNING, EcdsaKeyPair},
};
use base64::{Engine, engine::general_purpose::STANDARD as B64};
use rcgen::{
    BasicConstraints, CertificateParams, DnType, ExtendedKeyUsagePurpose, GeneralSubtree, IsCa,
    Issuer, KeyIdMethod, KeyPair, KeyUsagePurpose, NameConstraints, PKCS_ECDSA_P256_SHA256,
};
use serde::Serialize;
use time::{Date, Month, OffsetDateTime, PrimitiveDateTime, Time};

const ENDPOINT: &str = "config.datadoghq.com";
const ENDPOINT_EU: &str = "config.datadoghq.eu";

/// The fixed clock that native verifiers use for the vectors. libdd-rc uses
/// the real clock, so all "valid" windows also contain the real date until
/// 2034.
const VERIFICATION_TIME: (i32, Month, u8) = (2026, Month::December, 1);

fn ymd(y: i32, m: Month, d: u8) -> OffsetDateTime {
    PrimitiveDateTime::new(Date::from_calendar_date(y, m, d).unwrap(), Time::MIDNIGHT).assume_utc()
}

/// A generated certificate with its key.
struct Node {
    name: &'static str,
    params: CertificateParams,
    key: KeyPair,
    der: Vec<u8>,
    ski: Vec<u8>,
}

impl Node {
    fn issuer(&self) -> Issuer<'_, &KeyPair> {
        Issuer::from_params(&self.params, &self.key)
    }
}

fn base_params(cn: &str, sans: &[&str]) -> CertificateParams {
    let mut p =
        CertificateParams::new(sans.iter().map(|s| s.to_string()).collect::<Vec<_>>()).unwrap();
    p.distinguished_name.remove(DnType::CommonName);
    p.distinguished_name.push(DnType::OrganizationName, "libdd-rc mobile spike (TEST ONLY)");
    p.distinguished_name.push(DnType::CommonName, cn);
    p.not_before = ymd(2025, Month::January, 1);
    p.not_after = ymd(2034, Month::January, 1);
    p.use_authority_key_identifier_extension = true;
    p.key_identifier_method = KeyIdMethod::Sha256;
    p
}

fn ca_params(cn: &str, pathlen: Option<u8>, permitted_dns: Option<&str>) -> CertificateParams {
    let mut p = base_params(cn, &[]);
    p.is_ca = IsCa::Ca(match pathlen {
        Some(n) => BasicConstraints::Constrained(n),
        None => BasicConstraints::Unconstrained,
    });
    p.key_usages = vec![KeyUsagePurpose::KeyCertSign, KeyUsagePurpose::CrlSign];
    p.name_constraints = permitted_dns.map(|d| NameConstraints {
        permitted_subtrees: vec![GeneralSubtree::DnsName(d.to_string())],
        excluded_subtrees: vec![],
    });
    p
}

fn leaf_params(cn: &str, san: &str) -> CertificateParams {
    let mut p = base_params(cn, &[san]);
    p.is_ca = IsCa::ExplicitNoCa;
    p.key_usages = vec![KeyUsagePurpose::DigitalSignature];
    p.extended_key_usages = vec![ExtendedKeyUsagePurpose::CodeSigning];
    p
}

fn new_key() -> KeyPair {
    KeyPair::generate_for(&PKCS_ECDSA_P256_SHA256).unwrap()
}

/// The output `keys/` folder. A key that is already there is reused, so the
/// SKIs (and the `cert_id` values) stay the same when the fixtures change.
static KEYS_DIR: OnceLock<PathBuf> = OnceLock::new();

fn key_for(name: &str) -> KeyPair {
    let path = KEYS_DIR.get().unwrap().join(format!("{name}.key.pem"));
    match fs::read_to_string(&path) {
        Ok(pem) => KeyPair::from_pem(&pem).unwrap(),
        Err(_) => new_key(),
    }
}

fn self_signed(name: &'static str, params: CertificateParams) -> Node {
    let key = key_for(name);
    let cert = params.self_signed(&key).unwrap();
    let ski = params.key_identifier(&key);
    Node { name, der: cert.der().to_vec(), ski, params, key }
}

fn signed(name: &'static str, params: CertificateParams, issuer: &Node) -> Node {
    let key = key_for(name);
    let cert = params.signed_by(&key, &issuer.issuer()).unwrap();
    let ski = params.key_identifier(&key);
    Node { name, der: cert.der().to_vec(), ski, params, key }
}

fn sign(key: &KeyPair, payload: &[u8]) -> Vec<u8> {
    let kp =
        EcdsaKeyPair::from_pkcs8(&ECDSA_P256_SHA256_ASN1_SIGNING, &key.serialize_der()).unwrap();
    kp.sign(&SystemRandom::new(), payload).unwrap().as_ref().to_vec()
}

/// Encodes `rc.x509.signature.v1.DetachedSignature { cert_id = 1; signature = 2; }`.
fn detached_signature_proto(cert_id: &[u8], signature: &[u8]) -> Vec<u8> {
    fn field(out: &mut Vec<u8>, tag: u8, v: &[u8]) {
        out.push(tag);
        let mut n = v.len();
        loop {
            let b = (n & 0x7f) as u8;
            n >>= 7;
            if n == 0 {
                out.push(b);
                break;
            }
            out.push(b | 0x80);
        }
        out.extend_from_slice(v);
    }
    let mut out = Vec::new();
    field(&mut out, 0x0a, cert_id);
    field(&mut out, 0x12, signature);
    out
}

#[derive(Serialize)]
struct CertFile {
    name: String,
    file: String,
    subject_key_id_hex: String,
    is_ca: bool,
}

#[derive(Serialize)]
struct Envelope {
    cert_id_hex: String,
    signature_b64: String,
    /// Protobuf `DetachedSignature` bytes (base64).
    detached_signature_proto_b64: String,
}

#[derive(Serialize)]
struct Case {
    name: String,
    description: String,
    /// Untrusted certificates the verifier receives (leaf first, then
    /// intermediates). The verifier finds the leaf by `envelope.cert_id_hex`.
    certs: Vec<String>,
    endpoint_hostname: String,
    payload_file: String,
    envelope: Envelope,
    expected: &'static str,
    /// The `rc_x509_trust` error the real libdd-rc returns (`None` if accepted).
    libdd_rc_error: Option<&'static str>,
}

#[derive(Serialize)]
struct Vectors {
    version: u32,
    warning: &'static str,
    trusted_roots: Vec<String>,
    verification_time_unix: i64,
    verification_time_note: &'static str,
    signature_algorithm: &'static str,
    certificates: Vec<CertFile>,
    cases: Vec<Case>,
}

fn main() {
    let out: PathBuf = std::env::args().nth(1).unwrap_or_else(|| "fixtures".into()).into();
    let certs_dir = out.join("certs");
    let keys_dir = out.join("keys");
    let payload_dir = out.join("payloads");
    for d in [&certs_dir, &keys_dir, &payload_dir] {
        fs::create_dir_all(d).unwrap();
    }
    KEYS_DIR.set(keys_dir.clone()).unwrap();

    // --- PKI ---------------------------------------------------------------
    let root = self_signed("root", ca_params("Spike Test Root R1", None, None));
    let int_us1 = signed(
        "intermediate_us1",
        ca_params("Spike Test Intermediate (datadoghq.com)", Some(0), Some("datadoghq.com")),
        &root,
    );
    let int_eu = signed(
        "intermediate_eu",
        ca_params("Spike Test Intermediate (datadoghq.eu)", Some(0), Some("datadoghq.eu")),
        &root,
    );
    let mut not_ca = base_params("Spike Test Non-CA Intermediate", &[]);
    not_ca.is_ca = IsCa::ExplicitNoCa;
    let int_not_ca = signed("intermediate_not_ca", not_ca, &root);

    let other_root = self_signed("untrusted_root", ca_params("Spike Untrusted Root", None, None));
    let other_int = signed(
        "untrusted_intermediate",
        ca_params("Spike Untrusted Intermediate", Some(0), Some("datadoghq.com")),
        &other_root,
    );

    let leaf_valid = signed("leaf_valid", leaf_params("FFE signer (valid)", ENDPOINT), &int_us1);

    let mut p = leaf_params("FFE signer (expired)", ENDPOINT);
    p.not_before = ymd(2025, Month::January, 1);
    p.not_after = ymd(2026, Month::January, 1);
    let leaf_expired = signed("leaf_expired", p, &int_us1);

    let mut p = leaf_params("FFE signer (not yet valid)", ENDPOINT);
    p.not_before = ymd(2034, Month::June, 1);
    p.not_after = ymd(2035, Month::January, 1);
    let leaf_future = signed("leaf_not_yet_valid", p, &int_us1);

    let mut p = leaf_params("FFE signer (serverAuth EKU)", ENDPOINT);
    p.extended_key_usages = vec![ExtendedKeyUsagePurpose::ServerAuth];
    let leaf_server_auth = signed("leaf_eku_server_auth", p, &int_us1);

    let mut p = leaf_params("FFE signer (no EKU)", ENDPOINT);
    p.extended_key_usages = vec![];
    let leaf_no_eku = signed("leaf_no_eku", p, &int_us1);

    let mut p = leaf_params("FFE signer (CA:TRUE)", ENDPOINT);
    p.is_ca = IsCa::Ca(BasicConstraints::Constrained(0));
    let leaf_is_ca = signed("leaf_is_ca", p, &int_us1);

    let leaf_eu = signed("leaf_eu", leaf_params("FFE signer (EU)", ENDPOINT_EU), &int_eu);
    let leaf_outside_nc = signed(
        "leaf_outside_name_constraint",
        leaf_params("FFE signer (EU SAN under US1 intermediate)", ENDPOINT_EU),
        &int_us1,
    );
    let leaf_untrusted =
        signed("leaf_untrusted_root", leaf_params("FFE signer (untrusted)", ENDPOINT), &other_int);
    let leaf_bad_int = signed(
        "leaf_under_non_ca_intermediate",
        leaf_params("FFE signer (non-CA issuer)", ENDPOINT),
        &int_not_ca,
    );

    // A leaf that claims `intermediate_us1` as issuer (same name and AKI) but
    // is signed by an attacker key.
    let attacker_key = new_key();
    let mut forged_issuer_params = int_us1.params.clone();
    forged_issuer_params.key_identifier_method = KeyIdMethod::PreSpecified(int_us1.ski.clone());
    let forged_issuer = Issuer::from_params(&forged_issuer_params, &attacker_key);
    let forged_params = leaf_params("FFE signer (forged)", ENDPOINT);
    let forged_key = key_for("leaf_forged_issuer_signature");
    let forged_der = forged_params.signed_by(&forged_key, &forged_issuer).unwrap().der().to_vec();
    let leaf_forged = Node {
        name: "leaf_forged_issuer_signature",
        ski: forged_params.key_identifier(&forged_key),
        params: forged_params,
        key: forged_key,
        der: forged_der,
    };

    let nodes: Vec<&Node> = vec![
        &root, &int_us1, &int_eu, &int_not_ca, &other_root, &other_int, &leaf_valid,
        &leaf_expired, &leaf_future, &leaf_server_auth, &leaf_no_eku, &leaf_is_ca, &leaf_eu,
        &leaf_outside_nc, &leaf_untrusted, &leaf_bad_int, &leaf_forged,
    ];
    let mut cert_files = Vec::new();
    for n in &nodes {
        fs::write(certs_dir.join(format!("{}.der", n.name)), &n.der).unwrap();
        let pem = pem_encode("CERTIFICATE", &n.der);
        fs::write(certs_dir.join(format!("{}.pem", n.name)), pem).unwrap();
        fs::write(keys_dir.join(format!("{}.key.pem", n.name)), n.key.serialize_pem()).unwrap();
        cert_files.push(CertFile {
            name: n.name.to_string(),
            file: format!("certs/{}.der", n.name),
            subject_key_id_hex: hex::encode(&n.ski),
            is_ca: matches!(n.params.is_ca, IsCa::Ca(_)),
        });
    }
    // A bundle of the trusted chain, for convenience.
    let bundle = [&leaf_valid, &int_us1, &root]
        .iter()
        .map(|n| pem_encode("CERTIFICATE", &n.der))
        .collect::<String>();
    fs::write(certs_dir.join("chain_valid.pem"), bundle).unwrap();

    // --- Payloads ----------------------------------------------------------
    let payload = br#"{"data":{"type":"precomputed-assignments","id":"spike","attributes":{"createdAt":"2026-12-01T00:00:00Z","environment":{"name":"staging"},"flags":{"checkout-redesign":{"allocationKey":"rollout-50","variationKey":"on","variationType":"boolean","variationValue":true,"extraLogging":{},"doLog":true,"reason":"TARGETING_MATCH"},"paywall-copy":{"allocationKey":"default","variationKey":"b","variationType":"string","variationValue":"Try 7 days free","extraLogging":{},"doLog":false,"reason":"STATIC"}}}}}"#.to_vec();
    fs::write(payload_dir.join("ffe_precomputed.json"), &payload).unwrap();
    // The tampered payload is still valid JSON, so a client reaches the
    // signature check instead of failing in its JSON decoder.
    let mut tampered = payload.clone();
    let from = br#""variationValue":true"#;
    let pos = tampered.windows(from.len()).position(|w| w == from).unwrap();
    tampered.splice(pos..pos + from.len(), br#""variationValue":false"#.iter().copied());
    fs::write(payload_dir.join("ffe_precomputed_tampered.json"), &tampered).unwrap();
    fs::write(payload_dir.join("empty.bin"), b"").unwrap();

    // --- Cases -------------------------------------------------------------
    let file = |n: &Node| format!("certs/{}.der", n.name);
    let mut cases = Vec::new();
    let mut add = |name: &str,
                   desc: &str,
                   certs: Vec<String>,
                   endpoint: &str,
                   payload_file: &str,
                   cert_id: &[u8],
                   sig: Vec<u8>,
                   libdd_rc_error: Option<&'static str>| {
        cases.push(Case {
            name: name.into(),
            description: desc.into(),
            certs,
            endpoint_hostname: endpoint.into(),
            payload_file: format!("payloads/{payload_file}"),
            envelope: Envelope {
                cert_id_hex: hex::encode(cert_id),
                signature_b64: B64.encode(&sig),
                detached_signature_proto_b64: B64.encode(detached_signature_proto(cert_id, &sig)),
            },
            expected: if libdd_rc_error.is_none() { "accept" } else { "reject" },
            libdd_rc_error,
        });
    };
    let pl = "ffe_precomputed.json";
    let chain = |leaf: &Node, int: &Node| vec![file(leaf), file(int)];

    add("valid", "Valid leaf, chain and signature.", chain(&leaf_valid, &int_us1), ENDPOINT, pl,
        &leaf_valid.ski, sign(&leaf_valid.key, &payload), None);
    add("valid_empty_payload", "Valid signature over an empty payload.",
        chain(&leaf_valid, &int_us1), ENDPOINT, "empty.bin", &leaf_valid.ski,
        sign(&leaf_valid.key, b""), None);
    add("valid_extra_unrelated_certs", "Valid case with unrelated certificates in the cache.",
        vec![file(&leaf_valid), file(&int_us1), file(&int_eu), file(&leaf_eu), file(&other_int)],
        ENDPOINT, pl, &leaf_valid.ski, sign(&leaf_valid.key, &payload), None);
    add("valid_no_eku", "Leaf has no EKU extension. libdd-rc accepts this (EKU is required only if present).",
        chain(&leaf_no_eku, &int_us1), ENDPOINT, pl, &leaf_no_eku.ski,
        sign(&leaf_no_eku.key, &payload), None);
    add("valid_eu", "Valid EU chain verified for the EU endpoint.", chain(&leaf_eu, &int_eu),
        ENDPOINT_EU, pl, &leaf_eu.ski, sign(&leaf_eu.key, &payload), None);

    add("tampered_payload", "Payload changed after signing. It is still valid JSON.", chain(&leaf_valid, &int_us1),
        ENDPOINT, "ffe_precomputed_tampered.json", &leaf_valid.ski,
        sign(&leaf_valid.key, &payload), Some("Signature"));
    add("signature_from_other_key", "cert_id names the valid leaf, but another key signed.",
        chain(&leaf_valid, &int_us1), ENDPOINT, pl, &leaf_valid.ski,
        sign(&leaf_eu.key, &payload), Some("Signature"));
    let mut garbage = sign(&leaf_valid.key, &payload);
    let last = garbage.len() - 1;
    garbage[last] ^= 0x01;
    add("signature_bit_flip", "One bit of the DER signature is flipped.",
        chain(&leaf_valid, &int_us1), ENDPOINT, pl, &leaf_valid.ski, garbage, Some("Signature"));
    add("signature_not_der", "Signature bytes are not a DER ECDSA value.",
        chain(&leaf_valid, &int_us1), ENDPOINT, pl, &leaf_valid.ski, vec![0x42; 64],
        Some("Signature"));
    add("unknown_cert_id", "cert_id does not match any certificate the client has.",
        chain(&leaf_valid, &int_us1), ENDPOINT, pl, &[0xAB; 20],
        sign(&leaf_valid.key, &payload), Some("MissingLeafCert"));
    add("missing_intermediate", "The intermediate is not supplied.", vec![file(&leaf_valid)],
        ENDPOINT, pl, &leaf_valid.ski, sign(&leaf_valid.key, &payload), Some("ChainBuild"));

    add("leaf_expired", "Leaf notAfter is in the past.", chain(&leaf_expired, &int_us1), ENDPOINT,
        pl, &leaf_expired.ski, sign(&leaf_expired.key, &payload), Some("ChainVerify:CertExpired"));
    add("leaf_not_yet_valid", "Leaf notBefore is in the future.", chain(&leaf_future, &int_us1),
        ENDPOINT, pl, &leaf_future.ski, sign(&leaf_future.key, &payload),
        Some("ChainVerify:CertFutureValidity"));
    add("leaf_eku_server_auth", "Leaf EKU is serverAuth, not codeSigning.",
        chain(&leaf_server_auth, &int_us1), ENDPOINT, pl, &leaf_server_auth.ski,
        sign(&leaf_server_auth.key, &payload), Some("ChainVerify:RequiredEKU"));
    add("leaf_is_ca", "Leaf has CA:TRUE.", chain(&leaf_is_ca, &int_us1), ENDPOINT, pl,
        &leaf_is_ca.ski, sign(&leaf_is_ca.key, &payload), Some("ChainVerify:SignerIsCa"));
    add("eu_leaf_for_us1_endpoint", "Valid EU chain, but the client expects the US1 endpoint (DC pin).",
        chain(&leaf_eu, &int_eu), ENDPOINT, pl, &leaf_eu.ski, sign(&leaf_eu.key, &payload),
        Some("ChainVerify:LeafNameMismatch"));
    add("leaf_outside_name_constraint", "Leaf SAN is outside the intermediate name constraint.",
        chain(&leaf_outside_nc, &int_us1), ENDPOINT_EU, pl, &leaf_outside_nc.ski,
        sign(&leaf_outside_nc.key, &payload), Some("ChainVerify:ChainNameConstraint"));
    add("untrusted_root", "Chain goes to a root the client does not trust.",
        chain(&leaf_untrusted, &other_int), ENDPOINT, pl, &leaf_untrusted.ski,
        sign(&leaf_untrusted.key, &payload), Some("ChainBuild"));
    add("issuer_not_ca", "Leaf issuer does not have CA:TRUE.", chain(&leaf_bad_int, &int_not_ca),
        ENDPOINT, pl, &leaf_bad_int.ski, sign(&leaf_bad_int.key, &payload),
        Some("ChainVerify:IntermediateNotCa"));
    add("forged_issuer_signature", "Leaf names the real intermediate, but an attacker key signed it.",
        chain(&leaf_forged, &int_us1), ENDPOINT, pl, &leaf_forged.ski,
        sign(&leaf_forged.key, &payload), Some("ChainVerify:CertSignatureInvalid"));

    let (y, m, d) = VERIFICATION_TIME;
    let vectors = Vectors {
        version: 1,
        warning: "TEST ONLY. Private keys are committed. Never trust these roots in production.",
        trusted_roots: vec![file(&root)],
        verification_time_unix: ymd(y, m, d).unix_timestamp(),
        verification_time_note: "Native verifiers must use this clock. libdd-rc uses the real clock; the valid windows run 2025-01-01 to 2034-01-01.",
        signature_algorithm: "ECDSA P-256 with SHA-256, ASN.1 DER signature (RFC 3279 section 2.2.3)",
        certificates: cert_files,
        cases,
    };
    fs::write(out.join("vectors.json"), serde_json::to_string_pretty(&vectors).unwrap() + "\n")
        .unwrap();
    println!("wrote {} cases to {}", vectors.cases.len(), out.display());
}

fn pem_encode(label: &str, der: &[u8]) -> String {
    let b64 = B64.encode(der);
    let mut s = format!("-----BEGIN {label}-----\n");
    for chunk in b64.as_bytes().chunks(64) {
        s.push_str(std::str::from_utf8(chunk).unwrap());
        s.push('\n');
    }
    s.push_str(&format!("-----END {label}-----\n"));
    s
}
