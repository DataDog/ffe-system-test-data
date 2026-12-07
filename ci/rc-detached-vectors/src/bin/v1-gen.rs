//! Generates the chain-only feature-flags-v1 groups in `feature-flags-v1/`.
//!
//! A chain-only case is a leaf, 1 to 3 ordered intermediates (index 0 issued
//! the leaf), a pinned root and a clock (`now`, `created`, `expires`). A case
//! can also hold a leaf signature (`leaf_signature`: a message and a 64-byte
//! r || s value). Any v1 chain verifier can run these cases without the RC
//! detached envelope and without a certificate pool.
//!
//! The base chain follows the v1 profile (response-signing/v1/PROFILE.md of
//! DataDog/ffe-system-test-data#91, "Chain and certificate rules"). Each edge
//! case changes one thing on that base. The `feature-flags-v1` expected result comes
//! from the reference verifier `ci/feature-flags-v1-reference/run.py`, which this tool
//! runs as an adapter. The `libdd-rc` result is informative.
//!
//! ```text
//! cargo run --release --bin v1-gen -- response-signing/rc-detached <wycheproof-checkout>
//! ```

use std::{
    collections::BTreeMap,
    fs,
    io::{BufRead, BufReader, Write},
    path::{Path, PathBuf},
    process::{Command, Stdio},
};

use p256::{
    ecdsa::{Signature as P256Signature, SigningKey, signature::hazmat::PrehashSigner},
    pkcs8::DecodePrivateKey,
};
use rcgen::{
    BasicConstraints, CertificateParams, DnType, ExtendedKeyUsagePurpose, IsCa, Issuer as RcIssuer, KeyIdMethod,
    KeyPair, KeyUsagePurpose, PKCS_ECDSA_P256_SHA256, PKCS_ECDSA_P384_SHA384, PKCS_ECDSA_P521_SHA512,
    PKCS_ED25519, PKCS_RSA_SHA256, PKCS_RSA_SHA384, PKCS_RSA_SHA512, SignatureAlgorithm,
};
use rcvectors::{
    case::{self, b64, envelope},
    der::{self, El, Len, Tlv, integer_raw, uint_content},
    oracle::{self, Input},
    pki::{self, Ext, Issuer, Key, Spec, ext_aki, ext_basic_constraints, ext_eku, ext_ski, gen_time, utc_time},
};
use serde_json::{Map, Value, json};
use sha2::{Digest, Sha384, Sha512};

/// The leaf SAN host: `ff-cdn.` + the configured site (PROFILE.md "Expected host").
const ENDPOINT: &str = "ff-cdn.datad0g.com";
/// The configured site of every case (the staging entry of the expected-host table).
const SITE: &str = "datad0g.com";
/// The placeholder FFE assignment-signing EKU of the v1 fixtures.
const FFE_EKU: &str = "1.3.6.1.4.1.99999.1.1";
const ANY_EKU: &str = "2.5.29.37.0";
/// 2026-12-01T00:00:00Z.
const NOW: i64 = 1796083200;
/// The largest v1 leaf lifetime (120 days and 5 minutes, until the leaf rotator ships).
const MAX_LIFETIME: i64 = 120 * 86400 + 300;
/// The leaf lifetime of the base chain (72 hours).
const BASE_LIFETIME: i64 = 259200;
const P256_N: [u8; 32] = [
    0xff, 0xff, 0xff, 0xff, 0x00, 0x00, 0x00, 0x00, 0xff, 0xff, 0xff, 0xff, 0xff, 0xff, 0xff, 0xff, 0xbc, 0xe6,
    0xfa, 0xad, 0xa7, 0x17, 0x9e, 0x84, 0xf3, 0xb9, 0xca, 0xc2, 0xfc, 0x63, 0x25, 0x51,
];

/// One chain-only case before the reference runs.
struct V1 {
    name: String,
    description: String,
    leaf: Vec<u8>,
    inters: Vec<Vec<u8>>,
    root: Vec<u8>,
    now: i64,
    created: i64,
    expires: i64,
    leaf_sig: Option<(Vec<u8>, Vec<u8>)>,
    info: Map<String, Value>,
}

impl V1 {
    fn new(name: impl Into<String>, desc: impl Into<String>, leaf: Vec<u8>, inters: Vec<Vec<u8>>, root: &[u8], now: i64) -> Self {
        V1 {
            name: name.into(),
            description: desc.into(),
            leaf,
            inters,
            root: root.to_vec(),
            now,
            created: now,
            expires: now,
            leaf_sig: None,
            info: Map::new(),
        }
    }
    fn info(mut self, k: &str, v: impl Into<Value>) -> Self {
        self.info.insert(k.into(), v.into());
        self
    }
}

struct Ctx {
    dir: PathBuf,
    root_der: Vec<u8>,
    root: Issuer,
    root_long_der: Vec<u8>,
    root_long: Issuer,
    leaf_key: Key,
    int_key: Key,
    other_keys: Vec<Key>,
}

fn clone_key(k: &Key) -> Key {
    Key::from_rcgen(&KeyPair::from_pem(&k.pkcs8_pem).unwrap())
}

impl Ctx {
    fn new(dir: &Path) -> Self {
        let read = |p: &str| fs::read(dir.join(p)).unwrap_or_else(|e| panic!("{p}: {e}"));
        let key = |n: &str| Key::load_or_create(&dir.join("keys"), n);
        let root_der = read("certs/root.der");
        let root_long_der = read("certs/edge/root_long_validity.der");
        Ctx {
            root: Issuer::from_cert(&root_der, key("root")),
            root_long: Issuer::from_cert(&root_long_der, key("root")),
            root_der,
            root_long_der,
            leaf_key: key("leaf_valid"),
            int_key: Key::load_or_create(&dir.join("keys/edge"), "edge_ca_6"),
            other_keys: (1..=5).map(|i| Key::load_or_create(&dir.join("keys/edge"), &format!("edge_ca_{i}"))).collect(),
            dir: dir.to_path_buf(),
        }
    }

    fn int_ski(&self) -> Vec<u8> {
        pki::key_id(&self.int_key.spki)
    }

    /// The v1 intermediate: critical basicConstraints cA TRUE with pathLen 0,
    /// critical keyUsage keyCertSign and cRLSign, SKI and AKI, no EKU.
    fn int_spec(&self, issuer: &Issuer, nb: i64, na: i64) -> Spec {
        let mut s = Spec::ca("unused", self.int_key.spki.clone(), &self.int_ski(), issuer);
        s.subject = pki::name("Spike v1 Intermediate");
        s.set_ext(ext_basic_constraints(true, Some(integer_raw(&[0]))));
        s.not_before = pki::time(nb);
        s.not_after = pki::time(na);
        s
    }

    fn int_issuer(&self) -> Issuer {
        Issuer { subject: pki::name("Spike v1 Intermediate").encode(), ski: self.int_ski(), key: clone_key(&self.int_key) }
    }

    /// The v1 leaf: critical basicConstraints cA FALSE, critical keyUsage
    /// digitalSignature, EKU {FFE, codeSigning}, DNS SAN, SKI, AKI.
    fn leaf_spec(&self, issuer: &Issuer, nb: i64, na: i64) -> Spec {
        let mut s = Spec::leaf("FFE signer (v1)", ENDPOINT, self.leaf_key.spki.clone(), &pki::key_id(&self.leaf_key.spki), issuer);
        s.set_ext(ext_eku(&[FFE_EKU, pki::OID_EKU_CODE_SIGNING]));
        s.not_before = pki::time(nb);
        s.not_after = pki::time(na);
        s
    }

    /// The base window: the leaf is valid from NOW - 1 h for BASE_LIFETIME.
    fn base_leaf(&self) -> Spec {
        self.leaf_spec(&self.int_issuer(), NOW - 3600, NOW - 3600 + BASE_LIFETIME)
    }

    fn base_int(&self) -> Spec {
        // Inside the core root window (2025-01-01 to 2034-01-01).
        self.int_spec(&self.root, 1748736000, 1985472000)
    }

    fn base_int_der(&self) -> Vec<u8> {
        pki::issue(&self.base_int(), &self.root)
    }

    /// A case with the base intermediate and root and this leaf.
    fn with_leaf(&self, name: &str, desc: &str, leaf: Vec<u8>) -> V1 {
        V1::new(name, desc, leaf, vec![self.base_int_der()], &self.root_der, NOW)
    }

    fn with_leaf_spec(&self, name: &str, desc: &str, s: &Spec) -> V1 {
        self.with_leaf(name, desc, pki::issue(s, &self.int_issuer()))
    }
}

// --- writing ------------------------------------------------------------------

/// Runs the reference verifier on `cases` and returns (verdict, rule code).
fn reference(cases: &[Value]) -> Vec<(String, Option<String>)> {
    let script = Path::new(env!("CARGO_MANIFEST_DIR")).join("../feature-flags-v1-reference/run.py");
    let mut child = Command::new("python3")
        .arg(&script)
        .arg("adapter")
        .stdin(Stdio::piped())
        .stdout(Stdio::piped())
        .spawn()
        .expect("python3");
    let mut stdin = child.stdin.take().unwrap();
    let lines: Vec<String> = cases.iter().map(|c| c.to_string()).collect();
    let writer = std::thread::spawn(move || {
        for l in lines {
            writeln!(stdin, "{l}").unwrap();
        }
    });
    let out: Vec<(String, Option<String>)> = BufReader::new(child.stdout.take().unwrap())
        .lines()
        .map(|l| {
            let v: Value = serde_json::from_str(&l.unwrap()).unwrap();
            (v["verdict"].as_str().unwrap().to_string(), v["rule_code"].as_str().map(String::from))
        })
        .collect();
    writer.join().unwrap();
    assert!(child.wait().unwrap().success());
    assert_eq!(out.len(), cases.len());
    out
}

/// The informative libdd-rc result for a chain-only case.
fn libdd_rc(c: &V1) -> Value {
    let cert_id = der::ski(&c.leaf).unwrap_or_else(|| vec![0; 20]);
    let mut certs = vec![c.leaf.clone()];
    certs.extend(c.inters.iter().cloned());
    let (payload, sig, mode) = match &c.leaf_sig {
        Some((m, s)) if s.len() == 64 => {
            let der = Tlv::seq(vec![integer_raw(&uint_content(&s[..32])), integer_raw(&uint_content(&s[32..]))]).encode();
            (m.clone(), der, "verify")
        }
        _ => (b"ffe-v1 chain-only".to_vec(), vec![0x30, 0x06, 0x02, 0x01, 0x01, 0x02, 0x01, 0x01], "chain"),
    };
    let o = oracle::run(&Input {
        id: String::new(),
        trusted_roots: vec![c.root.clone()],
        certs,
        endpoint_hostname: ENDPOINT.into(),
        verification_time_unix: c.now.max(0) as u64,
        payload,
        detached_signature: envelope(&cert_id, &sig),
    });
    json!({ "verdict": o.verdict, "error": o.error, "mode": mode, "informative": true })
}

fn to_json(c: &V1) -> Value {
    let mut v = json!({
        "name": c.name,
        "description": c.description,
        "leaf_b64": b64(&c.leaf),
        "intermediates_b64": c.inters.iter().map(|x| b64(x)).collect::<Vec<_>>(),
        "root_b64": b64(&c.root),
        "now": c.now,
        "created": c.created,
        "expires": c.expires,
        "site": SITE,
    });
    if let Some((m, s)) = &c.leaf_sig {
        v["leaf_signature"] = json!({ "message_b64": b64(m), "signature_b64": b64(s) });
    }
    v
}

fn write_group(dir: &Path, name: &str, description: &str, source: Option<Value>, cases: Vec<V1>) -> (usize, usize) {
    let inputs: Vec<Value> = cases.iter().map(to_json).collect();
    let results = reference(&inputs);
    let mut out = vec![];
    let mut accept = 0;
    for ((c, mut v), (verdict, code)) in cases.iter().zip(inputs).zip(results) {
        if verdict == "accept" {
            accept += 1;
        }
        v["expected"] = json!({
            "feature-flags-v1": { "verdict": verdict, "rule_code": code },
            "libdd-rc": libdd_rc(c),
        });
        for (k, x) in &c.info {
            v[k] = x.clone();
        }
        out.push(v);
    }
    let mut g = json!({
        "group": name,
        "profile": "feature-flags-v1",
        "description": description,
        "format": "chain-only: leaf_b64, intermediates_b64 (index 0 issued the leaf), root_b64 (pinned), now, created, expires, site, optional leaf_signature",
        "cases": out,
    });
    if let Some(s) = source {
        g["source"] = s;
    }
    let path = dir.join("feature-flags-v1").join(format!("{name}.json"));
    fs::create_dir_all(path.parent().unwrap()).unwrap();
    fs::write(&path, serde_json::to_string_pretty(&g).unwrap() + "\n").unwrap();
    let n = g["cases"].as_array().unwrap().len();
    println!("feature-flags-v1/{name}.json: {n} cases ({accept} accept)");
    (n, accept)
}

// --- v1 rule coverage -----------------------------------------------------------

fn base_group(cx: &Ctx) -> Vec<V1> {
    let mut out = vec![];
    let iss = cx.int_issuer();
    out.push(cx.with_leaf_spec("v1_valid", "The v1 base chain: leaf, one intermediate (pathLen 0), the pinned core root.", &cx.base_leaf()));

    let mut s = cx.base_leaf();
    s.set_ext(Ext { critical: false, ..ext_basic_constraints(false, None) });
    out.push(cx.with_leaf_spec("leaf_basic_constraints_not_critical", "The leaf basicConstraints is not critical.", &s));
    let mut s = cx.base_leaf();
    s.remove_ext("2.5.29.19");
    out.push(cx.with_leaf_spec("leaf_basic_constraints_missing", "The leaf has no basicConstraints.", &s));
    let mut s = cx.base_leaf();
    s.set_ext(ext_basic_constraints(false, Some(integer_raw(&[0]))));
    out.push(cx.with_leaf_spec("leaf_basic_constraints_path_length", "The leaf basicConstraints has cA FALSE (default) and a pathLen 0.", &s));
    let mut s = cx.base_leaf();
    s.set_ext(ext_basic_constraints(true, None));
    out.push(cx.with_leaf_spec("leaf_is_ca", "The leaf has cA TRUE.", &s));
    for (name, byte, unused, desc) in [
        ("leaf_key_usage_not_critical", 0x80u8, 7u8, "The leaf keyUsage is digitalSignature, not critical."),
        ("leaf_key_usage_digital_signature_and_key_encipherment", 0xa0, 5, "The leaf keyUsage is digitalSignature and keyEncipherment."),
        ("leaf_key_usage_key_cert_sign", 0x04, 2, "The leaf keyUsage is keyCertSign."),
    ] {
        let mut s = cx.base_leaf();
        let mut e = pki::ext_key_usage(byte, unused);
        if name.ends_with("not_critical") {
            e.critical = false;
        }
        s.set_ext(e);
        out.push(cx.with_leaf_spec(name, desc, &s));
    }
    let mut s = cx.base_leaf();
    s.remove_ext("2.5.29.15");
    out.push(cx.with_leaf_spec("leaf_key_usage_missing", "The leaf has no keyUsage.", &s));
    for (name, ekus, desc) in [
        ("leaf_eku_ffe_only", vec![FFE_EKU], "The leaf EKU is the FFE EKU only."),
        ("leaf_eku_code_signing_only", vec![pki::OID_EKU_CODE_SIGNING], "The leaf EKU is codeSigning only (no FFE EKU)."),
        ("leaf_eku_code_signing_and_any", vec![pki::OID_EKU_CODE_SIGNING, ANY_EKU], "The leaf EKU has codeSigning and anyExtendedKeyUsage."),
        ("leaf_eku_code_signing_and_server_auth", vec![pki::OID_EKU_CODE_SIGNING, pki::OID_EKU_SERVER_AUTH], "The leaf EKU has codeSigning and serverAuth."),
        ("leaf_eku_any", vec![ANY_EKU], "The leaf EKU is anyExtendedKeyUsage only."),
        ("leaf_eku_ffe_and_any", vec![FFE_EKU, ANY_EKU], "The leaf EKU has the FFE EKU and anyExtendedKeyUsage."),
        ("leaf_eku_ffe_and_server_auth", vec![FFE_EKU, pki::OID_EKU_SERVER_AUTH], "The leaf EKU has the FFE EKU and serverAuth."),
        ("leaf_eku_empty", vec![], "The leaf EKU is an empty SEQUENCE."),
    ] {
        let mut s = cx.base_leaf();
        s.set_ext(ext_eku(&ekus));
        out.push(cx.with_leaf_spec(name, desc, &s));
    }
    let mut s = cx.base_leaf();
    s.remove_ext("2.5.29.37");
    out.push(cx.with_leaf_spec("leaf_eku_missing", "The leaf has no EKU.", &s));
    for (name, life) in [("leaf_lifetime_10368300", MAX_LIFETIME), ("leaf_lifetime_10368301", MAX_LIFETIME + 1), ("leaf_lifetime_1_second", 1)] {
        let s = cx.leaf_spec(&iss, NOW, NOW + life);
        out.push(cx.with_leaf_spec(name, &format!("The leaf lifetime is {life} s (the v1 limit is {MAX_LIFETIME} s)."), &s));
    }
    // Forbidden and unknown extensions, on the leaf and on the intermediate.
    let forbidden = [
        ("name_constraints", pki::ext_name_constraints_dns("datadoghq.com")),
        ("policy_mappings", Ext { oid: "2.5.29.33".into(), critical: false, value: Tlv::seq(vec![Tlv::seq(vec![der::oid("2.5.29.32.0"), der::oid("2.5.29.32.0")])]) }),
        ("policy_constraints", Ext { oid: "2.5.29.36".into(), critical: false, value: Tlv::seq(vec![Tlv::raw(0x80, vec![0])]) }),
        ("inhibit_any_policy", Ext { oid: "2.5.29.54".into(), critical: false, value: integer_raw(&[0]) }),
    ];
    for (n, e) in &forbidden {
        let mut s = cx.base_leaf();
        s.extensions.push(Ext { critical: false, ..e.clone() });
        out.push(cx.with_leaf_spec(&format!("leaf_{n}_not_critical"), &format!("The leaf has a non-critical {} extension.", n.replace('_', " ")), &s));
        let mut i = cx.base_int();
        i.extensions.push(e.clone());
        out.push(V1::new(format!("intermediate_{n}"), format!("The intermediate has a {} extension.", n.replace('_', " ")), pki::issue(&cx.base_leaf(), &iss), vec![pki::issue(&i, &cx.root)], &cx.root_der, NOW));
    }
    let mut s = cx.base_leaf();
    s.extensions.push(Ext { oid: "1.3.6.1.4.1.99999.9".into(), critical: true, value: Tlv::raw(0x05, vec![]) });
    out.push(cx.with_leaf_spec("leaf_unknown_critical_extension", "The leaf has an unknown critical extension.", &s));
    let mut s = cx.base_leaf();
    s.extensions.push(Ext { oid: "1.3.6.1.4.1.99999.9".into(), critical: false, value: Tlv::raw(0x05, vec![]) });
    out.push(cx.with_leaf_spec("leaf_unknown_extension_not_critical", "The leaf has an unknown non-critical extension.", &s));
    let mut s = cx.base_leaf();
    s.extensions.push(ext_eku(&[FFE_EKU]));
    out.push(cx.with_leaf_spec("leaf_duplicate_eku", "The leaf has two EKU extensions.", &s));
    let mut s = cx.base_leaf();
    s.extensions.push(ext_ski(&[0xee; 20]));
    out.push(cx.with_leaf_spec("leaf_duplicate_ski", "The leaf has two SKI extensions.", &s));
    let mut s = cx.base_leaf();
    s.extensions.push(Ext { oid: "1.3.6.1.4.1.99999.9".into(), critical: false, value: Tlv::raw(0x04, vec![0x41; 4200]) });
    out.push(cx.with_leaf_spec("leaf_larger_than_4096_bytes", "The leaf is larger than 4096 bytes (a large unknown extension).", &s));

    // Intermediate rules.
    let int_case = |name: &str, desc: &str, i: Spec| -> V1 {
        V1::new(name, desc, pki::issue(&cx.base_leaf(), &cx.int_issuer()), vec![pki::issue(&i, &cx.root)], &cx.root_der, NOW)
    };
    let mut i = cx.base_int();
    i.set_ext(ext_basic_constraints(true, None));
    out.push(int_case("intermediate_no_path_length", "The intermediate has no pathLen (v1 requires a pathLen of at least its index).", i));
    let mut i = cx.base_int();
    i.set_ext(Ext { critical: false, ..ext_basic_constraints(true, Some(integer_raw(&[0]))) });
    out.push(int_case("intermediate_basic_constraints_not_critical", "The intermediate basicConstraints is not critical.", i));
    let mut i = cx.base_int();
    i.set_ext(ext_basic_constraints(false, None));
    out.push(int_case("intermediate_not_ca", "The intermediate has cA FALSE.", i));
    for (n, b, u, desc) in [
        ("intermediate_key_usage_key_cert_sign_only", 0x04u8, 2u8, "The intermediate keyUsage is keyCertSign only."),
        ("intermediate_key_usage_with_digital_signature", 0x86, 1, "The intermediate keyUsage is digitalSignature, keyCertSign and cRLSign."),
    ] {
        let mut i = cx.base_int();
        i.set_ext(pki::ext_key_usage(b, u));
        out.push(int_case(n, desc, i));
    }
    for (n, e, desc) in [
        ("intermediate_eku_ffe", vec![FFE_EKU], "The intermediate EKU is the FFE EKU only (an issuer EKU must have codeSigning)."),
        ("intermediate_eku_any", vec![ANY_EKU], "The intermediate EKU is anyExtendedKeyUsage only (an issuer EKU must have codeSigning)."),
        ("intermediate_eku_server_auth", vec![pki::OID_EKU_SERVER_AUTH], "The intermediate EKU is serverAuth only."),
        ("intermediate_eku_code_signing", vec![pki::OID_EKU_CODE_SIGNING], "The intermediate EKU is codeSigning only."),
        ("intermediate_eku_code_signing_and_ffe", vec![pki::OID_EKU_CODE_SIGNING, FFE_EKU], "The intermediate EKU has codeSigning and the FFE EKU."),
        ("intermediate_eku_code_signing_and_any", vec![pki::OID_EKU_CODE_SIGNING, ANY_EKU], "The intermediate EKU has codeSigning and anyExtendedKeyUsage."),
    ] {
        let mut i = cx.base_int();
        i.set_ext(ext_eku(&e));
        out.push(int_case(n, desc, i));
    }
    // Validity containment and names.
    let i = cx.int_spec(&cx.root, NOW - 1800, 1985472000);
    out.push(int_case("intermediate_starts_after_leaf", "The intermediate notBefore (now - 1800 s) is after the leaf notBefore (now - 3600 s).", i));
    let i = cx.int_spec(&cx.root, 1748736000, NOW + 3600);
    out.push(int_case("intermediate_ends_before_leaf", "The intermediate notAfter is before the leaf notAfter.", i));
    let i = cx.int_spec(&cx.root, 1735689599, 1985472000);
    out.push(int_case("intermediate_starts_before_root", "The intermediate notBefore is one second before the root notBefore.", i));
    let mut s = cx.base_leaf();
    s.issuer = pki::name("Spike v1 Intermediate (other name)");
    out.push(cx.with_leaf_spec("leaf_issuer_name_mismatch", "The leaf issuer name is not the intermediate subject.", &s));
    let mut s = cx.base_leaf();
    s.set_ext(ext_aki(&[0xab; 20]));
    out.push(cx.with_leaf_spec("leaf_aki_mismatch", "The leaf AKI is not the intermediate SKI.", &s));
    let mut s = cx.base_leaf();
    s.remove_ext("2.5.29.35");
    out.push(cx.with_leaf_spec("leaf_aki_missing", "The leaf has no AKI (the leaf and each intermediate need an SKI and an AKI).", &s));
    let mut s = cx.base_leaf();
    s.set_ext(ext_ski(&[]));
    out.push(cx.with_leaf_spec("leaf_ski_empty", "The leaf SKI is empty.", &s));
    let mut s = cx.base_leaf();
    s.set_ext(ext_ski(&cx.int_ski()));
    out.push(cx.with_leaf_spec("leaf_ski_equals_intermediate_ski", "The leaf SKI is the intermediate SKI (libdd-rc selects the leaf by its SKI).", &s));
    let mut s = cx.base_leaf();
    s.set_ext(ext_ski(&cx.root.ski));
    out.push(cx.with_leaf_spec("leaf_ski_equals_root_ski", "The leaf SKI is the pinned root SKI.", &s));
    let mut i = cx.base_int();
    i.remove_ext("2.5.29.14");
    out.push(int_case("intermediate_ski_missing", "The intermediate has no SKI.", i));
    let mut i = cx.base_int();
    i.remove_ext("2.5.29.35");
    out.push(int_case("intermediate_aki_missing", "The intermediate has no AKI.", i));
    let mut i = cx.base_int();
    i.set_ext(ext_aki(&[0xab; 20]));
    out.push(int_case("intermediate_aki_mismatch", "The intermediate AKI is not the pinned root SKI.", i));

    // Chain count and order.
    let leaf = pki::issue(&cx.base_leaf(), &iss);
    out.push(V1::new("chain_no_intermediate", "The chain has no intermediate (v1 needs 1 to 6).", leaf.clone(), vec![], &cx.root_der, NOW));
    out.push(V1::new("chain_root_in_chain", "The chain holds the intermediate and the root. libdd-rc stops at the pinned root SKI, so the root copy is not used.", leaf.clone(), vec![cx.base_int_der(), cx.root_der.clone()], &cx.root_der, NOW));
    // libdd-rc caches the sent certificates by SKI (a later one replaces an earlier one) and builds the path by AKI.
    let mut r = Spec::ca("unused", cx.root.key.spki.clone(), &cx.root.ski, &cx.root);
    r.subject = Tlv::verbatim(cx.root.subject.clone());
    r.not_before = pki::time(1735689600);
    r.not_after = pki::time(2019686400);
    r.extensions = vec![pki::ext_key_usage(0x06, 1), ext_ski(&cx.root.ski), ext_aki(&cx.root.ski), ext_basic_constraints(true, Some(integer_raw(&[2])))];
    let path_root = pki::issue(&r, &cx.root);
    out.push(V1::new("chain_root_with_path_length_in_chain", "The pinned root has pathLen 2, and the chain holds the intermediate and that root. libdd-rc does not use the root copy.", leaf.clone(), vec![cx.base_int_der(), path_root.clone()], &path_root, NOW));
    let other_ca = |key: &Key, ski: &[u8], cn: &str| {
        let mut s = cx.int_spec(&cx.root, 1748736000, 1985472000);
        s.spki = key.spki.clone();
        s.set_ext(ext_ski(ski));
        s.subject = pki::name(cn);
        pki::issue(&s, &cx.root)
    };
    let unused = other_ca(&cx.other_keys[0], &pki::key_id(&cx.other_keys[0].spki), "Spike v1 Unused Intermediate");
    out.push(V1::new("chain_unused_certificate", "The chain holds the intermediate and an unrelated CA under the root. libdd-rc does not use the unrelated CA.", leaf.clone(), vec![cx.base_int_der(), unused.clone()], &cx.root_der, NOW));
    out.push(V1::new("chain_unused_certificate_first", "The chain holds an unrelated CA under the root, then the intermediate.", leaf.clone(), vec![unused, cx.base_int_der()], &cx.root_der, NOW));
    let twin = other_ca(&cx.other_keys[1], &cx.int_ski(), "Spike v1 Intermediate");
    out.push(V1::new("chain_duplicate_ski_later_replaces", "A second CA with the intermediate SKI and another key comes after the intermediate. libdd-rc keeps the later one, so the leaf signature does not verify.", leaf.clone(), vec![cx.base_int_der(), twin.clone()], &cx.root_der, NOW));
    out.push(V1::new("chain_duplicate_ski_earlier_replaced", "A CA with the intermediate SKI and another key comes before the intermediate. libdd-rc keeps the intermediate.", leaf.clone(), vec![twin, cx.base_int_der()], &cx.root_der, NOW));
    out.extend(chain_depth(cx));

    // Root rules.
    let root_with = |n: &str, desc: &str, exts: Vec<Ext>| -> V1 {
        let mut r = Spec::ca("unused", cx.root.key.spki.clone(), &cx.root.ski, &cx.root);
        r.subject = Tlv::verbatim(cx.root.subject.clone());
        r.not_before = pki::time(1735689600);
        r.not_after = pki::time(2019686400);
        r.extensions = exts;
        let root = pki::issue(&r, &cx.root);
        V1::new(n, desc, leaf.clone(), vec![cx.base_int_der()], &root, NOW)
    };
    let std_exts = || vec![pki::ext_key_usage(0x06, 1), ext_ski(&cx.root.ski), ext_aki(&cx.root.ski)];
    out.push(root_with("root_eku_server_auth", "The pinned root has an EKU with serverAuth only.", [std_exts(), vec![ext_basic_constraints(true, None), ext_eku(&[pki::OID_EKU_SERVER_AUTH])]].concat()));
    out.push(root_with("root_eku_any", "The pinned root has an EKU with anyExtendedKeyUsage.", [std_exts(), vec![ext_basic_constraints(true, None), ext_eku(&[ANY_EKU])]].concat()));
    out.push(root_with("root_path_length_0", "The pinned root has pathLen 0 above one intermediate.", [std_exts(), vec![ext_basic_constraints(true, Some(integer_raw(&[0])))]].concat()));
    out.push(root_with("root_path_length_1", "The pinned root has pathLen 1 above one intermediate.", [std_exts(), vec![ext_basic_constraints(true, Some(integer_raw(&[1])))]].concat()));
    out.push(root_with("root_path_length_255", "The pinned root has pathLen 255, the largest allowed value.", [std_exts(), vec![ext_basic_constraints(true, Some(integer_raw(&[0x00, 0xff])))]].concat()));
    out.push(root_with("root_path_length_256", "The pinned root has pathLen 256 (above 255).", [std_exts(), vec![ext_basic_constraints(true, Some(integer_raw(&[0x01, 0x00])))]].concat()));
    let ku_bc = || vec![pki::ext_key_usage(0x06, 1), ext_basic_constraints(true, None)];
    out.push(root_with("root_aki_missing", "The pinned root has an SKI and no AKI (the AKI of a root is optional).", [ku_bc(), vec![ext_ski(&cx.root.ski)]].concat()));
    out.push(root_with("root_ski_missing", "The pinned root has no SKI (the root needs an SKI).", [ku_bc(), vec![ext_aki(&cx.root.ski)]].concat()));
    out.push(root_with("root_eku_ffe", "The pinned root EKU is the FFE EKU only (webpki does not check the EKU of a trust anchor).", [std_exts(), vec![ext_basic_constraints(true, None), ext_eku(&[FFE_EKU])]].concat()));
    out.push(root_with("root_eku_code_signing", "The pinned root EKU is codeSigning.", [std_exts(), vec![ext_basic_constraints(true, None), ext_eku(&[pki::OID_EKU_CODE_SIGNING])]].concat()));
    // A pinned root that is expired at `now` cannot be tested alone: the
    // containment rule then fails first for the intermediate.
    // created and expires.
    let mut c = cx.with_leaf("created_before_leaf_not_before", "created is one second before the leaf notBefore.", leaf.clone());
    c.created = NOW - 3601;
    out.push(c);
    let mut c = cx.with_leaf("expires_after_leaf_not_after", "expires is one second after the leaf notAfter.", leaf.clone());
    c.expires = NOW - 3600 + BASE_LIFETIME + 1;
    out.push(c);
    let mut c = cx.with_leaf("now_equals_leaf_not_after", "now is the leaf notAfter (v1: now < notAfter).", leaf.clone());
    c.now = NOW - 3600 + BASE_LIFETIME;
    c.created = NOW;
    c.expires = c.now;
    out.push(c);
    let mut c = cx.with_leaf("now_equals_leaf_not_before", "now is the leaf notBefore (v1: notBefore <= now).", leaf);
    c.now = NOW - 3600;
    c.created = c.now;
    c.expires = c.now;
    out.push(c);
    out
}

/// 1 to 4 intermediates. Intermediate i has pathLen i.
fn chain_depth(cx: &Ctx) -> Vec<V1> {
    let mut out = vec![];
    for n in 1..=6usize {
        for bad_path_len in [false, true] {
            if bad_path_len && n == 1 {
                continue;
            }
            // Build from the root down: CA(n-1) is under the root, CA(0) issued the leaf.
            let mut issuer = Issuer { subject: cx.root.subject.clone(), ski: cx.root.ski.clone(), key: clone_key(&cx.root.key) };
            let mut ders = vec![];
            for level in (0..n).rev() {
                let key = if level == 0 { &cx.int_key } else { &cx.other_keys[level - 1] };
                let ski = pki::key_id(&key.spki);
                let subject = pki::name(&format!("Spike v1 Intermediate {level}"));
                let mut s = Spec::ca("unused", key.spki.clone(), &ski, &issuer);
                s.subject = subject.clone();
                let pl = if bad_path_len && level == n - 1 { 0 } else { level as u8 };
                s.set_ext(ext_basic_constraints(true, Some(integer_raw(&[pl]))));
                s.not_before = pki::time(1748736000 + (n - level) as i64);
                s.not_after = pki::time(1985472000 - (n - level) as i64);
                ders.insert(0, pki::issue(&s, &issuer));
                issuer = Issuer { subject: subject.encode(), ski, key: clone_key(key) };
            }
            let leaf = pki::issue(&cx.leaf_spec(&issuer, NOW - 3600, NOW - 3600 + BASE_LIFETIME), &issuer);
            let (name, desc) = if bad_path_len {
                (format!("chain_{n}_intermediates_top_path_length_0"), format!("{n} intermediates. The top intermediate has pathLen 0 (v1 needs at least {}).", n - 1))
            } else {
                (format!("chain_{n}_intermediates"), format!("{n} intermediates. Intermediate i has pathLen i."))
            };
            out.push(V1::new(name.clone(), desc, leaf.clone(), ders.clone(), &cx.root_der, NOW));
            if n == 6 && !bad_path_len {
                let mut seven = ders.clone();
                seven.push(ders[0].clone());
                out.push(V1::new("chain_7_entries", "6 intermediates and a repeat of the first: 7 entries (the chain has at most 6).", leaf.clone(), seven, &cx.root_der, NOW));
            }
            if n >= 2 && !bad_path_len {
                let mut rev = ders.clone();
                rev.reverse();
                out.push(V1::new(format!("{name}_reversed"), format!("{n} intermediates in the wrong order (root side first)."), leaf, rev, &cx.root_der, NOW));
            }
        }
    }
    out
}

// --- ports of the hardened groups -------------------------------------------------

fn der_group(cx: &Ctx) -> Vec<V1> {
    let encs: Vec<(&str, Len)> = vec![
        ("long_form_1", Len::LongForm(1)),
        ("long_form_2", Len::LongForm(2)),
        ("long_form_3", Len::LongForm(3)),
        ("long_form_4", Len::LongForm(4)),
        ("long_form_5", Len::LongForm(5)),
        ("long_form_8", Len::LongForm(8)),
        ("long_form_9", Len::LongForm(9)),
        ("long_form_0", Len::Raw(vec![0x80 | 0x7f])),
        ("indefinite", Len::Indefinite),
        ("indefinite_no_eoc", Len::IndefiniteNoEoc),
        ("past_end", Len::Delta(1)),
        ("short_by_one", Len::Delta(-1)),
    ];
    let paths: Vec<(&str, Vec<usize>)> = vec![
        ("tbs", vec![]),
        ("serial", vec![1]),
        ("validity", vec![4]),
        ("subject", vec![5]),
        ("extensions", vec![7]),
        ("san_extension", vec![7, 0, 3]),
    ];
    let iss = cx.int_issuer();
    let mut out = vec![];
    for (pname, path) in &paths {
        for (ename, enc) in &encs {
            let mut tbs = cx.base_leaf().tbs();
            pki::set_len(&mut tbs, path, enc.clone());
            out.push(cx.with_leaf(&format!("leaf_{pname}_length_{ename}"), &format!("The leaf {pname} uses a {} length. The intermediate signs the changed TBS.", ename.replace('_', " ")), pki::sign_tbs(&tbs, &iss.key)));
        }
    }
    for (ename, enc) in &encs {
        let tbs = cx.base_leaf().tbs().encode();
        let sig = iss.key.sign(&tbs);
        let cert = pki::cert_from_parts(Tlv::verbatim(tbs), pki::alg(pki::OID_ECDSA_SHA256), &sig).with_len(enc.clone()).encode();
        out.push(cx.with_leaf(&format!("leaf_outer_length_{ename}"), &format!("The outer leaf SEQUENCE uses a {} length.", ename.replace('_', " ")), cert));
        let mut tbs = cx.base_int().tbs();
        pki::set_len(&mut tbs, &[7], enc.clone());
        let int = pki::sign_tbs(&tbs, &cx.root.key);
        out.push(V1::new(format!("intermediate_extensions_length_{ename}"), format!("The intermediate extensions use a {} length.", ename.replace('_', " ")), pki::issue(&cx.base_leaf(), &iss), vec![int], &cx.root_der, NOW));
    }
    let mut t = pki::issue(&cx.base_leaf(), &iss);
    t.push(0);
    out.push(cx.with_leaf("leaf_trailing_zero_byte", "One 0x00 byte after the leaf certificate.", t));
    out
}

fn integer_group(cx: &Ctx) -> Vec<V1> {
    let ints: Vec<(&str, Vec<u8>)> = vec![
        ("0", vec![0]), ("1", vec![1]), ("127", vec![0x7f]), ("128", vec![0x00, 0x80]), ("255", vec![0x00, 0xff]),
        ("256", vec![0x01, 0x00]), ("2_31_minus_1", vec![0x7f, 0xff, 0xff, 0xff]), ("2_31", vec![0x00, 0x80, 0, 0, 0]),
        ("2_32", vec![0x01, 0, 0, 0, 0]), ("2_32_plus_1", vec![0x01, 0, 0, 0, 1]), ("2_63", vec![0x00, 0x80, 0, 0, 0, 0, 0, 0, 0]),
        ("2_64", vec![0x01, 0, 0, 0, 0, 0, 0, 0, 0]), ("2_64_plus_1", vec![0x01, 0, 0, 0, 0, 0, 0, 0, 1]),
        ("minus_1", vec![0xff]), ("minus_128", vec![0x80]), ("minus_2_31", vec![0x80, 0, 0, 0]),
        ("non_minimal_1", vec![0x00, 0x01]), ("non_minimal_0_5_bytes", vec![0, 0, 0, 0, 0]), ("empty", vec![]),
    ];
    let iss = cx.int_issuer();
    let mut out = vec![];
    for (n, v) in &ints {
        let mut i = cx.base_int();
        i.set_ext(ext_basic_constraints(true, Some(integer_raw(v))));
        out.push(V1::new(format!("intermediate_path_length_{n}"), format!("The intermediate pathLenConstraint is INTEGER {}.", hex::encode(v)), pki::issue(&cx.base_leaf(), &iss), vec![pki::issue(&i, &cx.root)], &cx.root_der, NOW).info("integer_hex", hex::encode(v)));
    }
    let serials: Vec<(&str, Vec<u8>)> = vec![
        ("0", vec![0]), ("1", vec![1]), ("minus_1", vec![0xff]),
        ("minus_2_159", { let mut v = vec![0x80]; v.extend([0u8; 19]); v }),
        ("20_bytes", { let mut v = vec![0x7f]; v.extend([0x11u8; 19]); v }),
        ("20_bytes_value_21_bytes_der", { let mut v = vec![0x00, 0x80]; v.extend([0x11u8; 19]); v }),
        ("21_bytes", { let mut v = vec![0x01]; v.extend([0x11u8; 20]); v }),
        ("32_bytes", { let mut v = vec![0x01]; v.extend([0x11u8; 31]); v }),
        ("non_minimal", vec![0x00, 0x01]), ("empty", vec![]),
    ];
    for (n, v) in &serials {
        let mut s = cx.base_leaf();
        s.serial = integer_raw(v);
        out.push(cx.with_leaf_spec(&format!("leaf_serial_{n}"), &format!("The leaf serial is INTEGER {}.", hex::encode(v)), &s).info("integer_hex", hex::encode(v)));
    }
    // Intermediate and pinned root serials (the feature-flags-v1 serial rule covers every certificate).
    let leaf = pki::issue(&cx.base_leaf(), &iss);
    for (n, v) in serials.iter().filter(|(n, _)| ["0", "1", "minus_1", "20_bytes", "20_bytes_value_21_bytes_der", "21_bytes"].contains(n)) {
        let mut i = cx.base_int();
        i.serial = integer_raw(v);
        out.push(V1::new(format!("intermediate_serial_{n}"), format!("The intermediate serial is INTEGER {}.", hex::encode(v)), leaf.clone(), vec![pki::issue(&i, &cx.root)], &cx.root_der, NOW).info("integer_hex", hex::encode(v)));
        let mut r = Spec::ca("unused", cx.root.key.spki.clone(), &cx.root.ski, &cx.root);
        r.subject = Tlv::verbatim(cx.root.subject.clone());
        r.serial = integer_raw(v);
        r.not_before = pki::time(1735689600);
        r.not_after = pki::time(2019686400);
        let root = pki::issue(&r, &cx.root);
        out.push(V1::new(format!("root_serial_{n}"), format!("The pinned root serial is INTEGER {} (same key, name and SKI as the core root).", hex::encode(v)), leaf.clone(), vec![cx.base_int_der()], &root, NOW).info("integer_hex", hex::encode(v)));
    }
    for n in [1usize, 15, 16, 20, 32, 64, 65] {
        let id: Vec<u8> = (0..n).map(|i| (i as u8).wrapping_mul(7).wrapping_add(0x21)).collect();
        let mut s = cx.base_leaf();
        s.set_ext(ext_ski(&id));
        out.push(cx.with_leaf_spec(&format!("leaf_ski_{n}_bytes"), &format!("The leaf SKI has {n} bytes."), &s));
        // The intermediate SKI and the leaf AKI with n bytes.
        let mut i = cx.base_int();
        i.set_ext(ext_ski(&id));
        let iss2 = Issuer { subject: pki::name("Spike v1 Intermediate").encode(), ski: id.clone(), key: clone_key(&cx.int_key) };
        out.push(V1::new(format!("intermediate_ski_and_leaf_aki_{n}_bytes"), format!("The intermediate SKI and the leaf AKI have {n} bytes."), pki::issue(&cx.leaf_spec(&iss2, NOW - 3600, NOW - 3600 + BASE_LIFETIME), &iss2), vec![pki::issue(&i, &cx.root)], &cx.root_der, NOW));
    }
    let mut s = cx.base_leaf();
    s.remove_ext("2.5.29.14");
    out.push(cx.with_leaf_spec("leaf_ski_missing", "The leaf has no SKI.", &s));
    let mut s = cx.base_leaf();
    s.set_ext(Ext { oid: "2.5.29.35".into(), critical: false, value: Tlv::seq(vec![]) });
    out.push(cx.with_leaf_spec("leaf_aki_empty_sequence", "The leaf AKI is an empty SEQUENCE.", &s));
    let mut s = cx.base_leaf();
    s.set_ext(Ext { oid: "2.5.29.35".into(), critical: false, value: Tlv::seq(vec![Tlv::raw(0x80, cx.int_ski()), Tlv::raw(0x82, vec![1])]) });
    out.push(cx.with_leaf_spec("leaf_aki_with_serial", "The leaf AKI has keyIdentifier and authorityCertSerialNumber.", &s));
    // libdd-rc (x509-parser) reads the [0] keyIdentifier at the start of the AKI SEQUENCE and ignores what follows.
    let aki = |before: Vec<Tlv>, after: Vec<Tlv>, trailing: &[u8]| {
        let mut items = before;
        items.push(Tlv::raw(0x80, cx.int_ski()));
        items.extend(after);
        let mut bytes = Tlv::seq(items).encode();
        bytes.extend_from_slice(trailing);
        let mut s = cx.base_leaf();
        s.set_ext(Ext { oid: "2.5.29.35".into(), critical: false, value: Tlv::verbatim(bytes) });
        s
    };
    let ip = |octets: &[u8]| Tlv::cons(0xa1, vec![Tlv::raw(0x87, octets.to_vec())]);
    out.push(cx.with_leaf_spec("leaf_aki_issuer_ip_7_bytes", "The leaf AKI has keyIdentifier and an authorityCertIssuer iPAddress of 7 bytes.", &aki(vec![], vec![ip(&[1, 2, 3, 4, 5, 6, 7])], &[])));
    out.push(cx.with_leaf_spec("leaf_aki_issuer_without_serial", "The leaf AKI has keyIdentifier and authorityCertIssuer, and no authorityCertSerialNumber.", &aki(vec![], vec![ip(&[1, 2, 3, 4])], &[])));
    out.push(cx.with_leaf_spec("leaf_aki_issuer_not_der", "The leaf AKI has keyIdentifier and an authorityCertIssuer whose content is not DER.", &aki(vec![], vec![Tlv::raw(0xa1, vec![0xff, 0x05, 0x00])], &[])));
    out.push(cx.with_leaf_spec("leaf_aki_trailing_bytes", "The leaf AKI value has a NULL after the SEQUENCE.", &aki(vec![], vec![], &[0x05, 0x00])));
    out.push(cx.with_leaf_spec("leaf_aki_issuer_before_key_identifier", "The leaf AKI has authorityCertIssuer before keyIdentifier.", &aki(vec![ip(&[1, 2, 3, 4])], vec![], &[])));
    out
}

fn validity_group(cx: &Ctx) -> Vec<V1> {
    // root_long (1970 to 9998) -> intermediate (1970 to 9998) -> leaf.
    let wide_int = |cx: &Ctx| {
        let mut i = cx.int_spec(&cx.root_long, 0, 0);
        i.not_before = utc_time("700101000000Z");
        i.not_after = gen_time("99981231235959Z");
        pki::issue(&i, &cx.root_long)
    };
    let int = wide_int(cx);
    let iss = cx.int_issuer();
    let mut out = vec![];
    let mut add = |name: &str, desc: &str, nb: Tlv, na: Tlv, now: i64| {
        let mut s = cx.leaf_spec(&iss, 0, 1);
        s.not_before = nb.clone();
        s.not_after = na.clone();
        let mut c = V1::new(name, desc, pki::issue(&s, &iss), vec![int.clone()], &cx.root_long_der, now);
        c.info.insert("not_before_der_hex".into(), hex::encode(nb.encode()).into());
        c.info.insert("not_after_der_hex".into(), hex::encode(na.encode()).into());
        out.push(c);
    };
    let t = pki::time;
    let w = |at: i64| (t(at - 3600), t(at - 3600 + BASE_LIFETIME));
    // Windows around the 32-bit and RFC 5280 boundaries.
    for (name, at, desc) in [
        ("window_at_2_31_minus_1", (1i64 << 31) - 1, "now is 2^31-1 (2038-01-19T03:14:07Z)."),
        ("window_at_2_31", 1 << 31, "now is 2^31."),
        ("window_at_2_32", 1 << 32, "now is 2^32 (2106-02-07T06:28:16Z)."),
        ("window_at_2049_end", 2524607999, "now is 2049-12-31T23:59:59Z (the last UTCTime second)."),
        ("window_at_2050_start", 2524608000, "now is 2050-01-01T00:00:00Z (the first GeneralizedTime second)."),
        ("window_at_9998_end", 253370764799 - BASE_LIFETIME + 3599, "The leaf notAfter is near 9998-12-31."),
    ] {
        let (nb, na) = w(at);
        add(&format!("leaf_{name}"), &format!("A {}-second leaf window around the clock. {desc}", BASE_LIFETIME), nb, na, at);
    }
    add("leaf_not_after_2_31_minus_1_at_end", "The leaf notAfter is 2^31-1 and now is the same second (v1: now < notAfter).", t((1 << 31) - 1 - BASE_LIFETIME), t((1 << 31) - 1), (1 << 31) - 1);
    add("leaf_not_after_2_31_minus_1_now_before", "The leaf notAfter is 2^31-1 and now is one second before it.", t((1 << 31) - 1 - BASE_LIFETIME), t((1 << 31) - 1), (1 << 31) - 2);
    add("leaf_not_after_2_32_now_2_32_minus_1", "The leaf notAfter is 2^32 and now is 2^32-1.", t((1 << 32) - BASE_LIFETIME), t(1 << 32), (1 << 32) - 1);
    add("leaf_not_before_2_32_at_start", "The leaf notBefore is 2^32 and now is the same second.", t(1 << 32), t((1 << 32) + BASE_LIFETIME), 1 << 32);
    add("leaf_not_before_2_32_before_start", "The leaf notBefore is 2^32 and now is one second before it.", t(1 << 32), t((1 << 32) + BASE_LIFETIME), (1 << 32) - 1);
    add("leaf_2049_generalized_time", "The leaf notAfter 2049-12-31T23:59:59Z is GeneralizedTime (RFC 5280 requires UTCTime).", t(2524607999 - BASE_LIFETIME), gen_time("20491231235959Z"), 2524607999 - 10);
    add("leaf_2050_utc_time_is_1950", "The leaf notAfter is UTCTime 500101000000Z, which is 1950.", t(2524608000 - BASE_LIFETIME), utc_time("500101000000Z"), 2524608000 - 10);
    add("leaf_not_before_1969_utc", "The leaf notBefore is UTCTime 691231235959Z, before the Unix epoch.", utc_time("691231235959Z"), t(BASE_LIFETIME - 1), 3600);
    add("leaf_not_before_1970_epoch", "The leaf notBefore is 1970-01-01T00:00:00Z.", utc_time("700101000000Z"), t(BASE_LIFETIME), 3600);
    add("leaf_not_after_99991231235959z", "The leaf notAfter is 99991231235959Z (the RFC 5280 no-expiry value).", t(253402300799 - BASE_LIFETIME), gen_time("99991231235959Z"), 253402300799 - 10);
    add("leaf_not_before_after_not_after", "The leaf notBefore is after its notAfter.", t(NOW + 10), t(NOW - 10), NOW);
    add("leaf_zero_length_window", "The leaf notBefore equals its notAfter.", t(NOW), t(NOW), NOW);
    let bad: Vec<(&str, &str, Tlv)> = vec![
        ("utc_no_seconds", "UTCTime without seconds.", utc_time("2611301200Z")),
        ("utc_fraction", "UTCTime with a fraction.", utc_time("261130120000.5Z")),
        ("utc_offset", "UTCTime with a +0000 offset.", utc_time("261130120000+0000")),
        ("utc_no_z", "UTCTime without Z.", utc_time("261130120000")),
        ("generalized_fraction", "GeneralizedTime with a fraction.", gen_time("20261130120000.5Z")),
        ("month_13", "UTCTime month 13.", utc_time("261330120000Z")),
        ("day_00", "UTCTime day 00.", utc_time("261100120000Z")),
        ("feb_29_2027", "UTCTime 2027-02-29.", utc_time("270229000000Z")),
        ("hour_24", "UTCTime hour 24.", utc_time("261130240000Z")),
        ("second_60", "UTCTime second 60.", utc_time("261130235960Z")),
        ("non_digit", "UTCTime with a letter.", utc_time("2a1130120000Z")),
    ];
    for (n, d, tm) in bad {
        add(&format!("leaf_not_before_{n}"), &format!("The leaf notBefore is {d}"), tm, t(NOW + 300000), NOW);
    }
    // Clock edges outside the certificate windows.
    for (name, now) in [("clock_0", 0i64), ("clock_2_53_div_1000", 9007199254740), ("clock_i64_max_millis", 9223372036854775)] {
        let (nb, na) = w(NOW);
        add(&format!("{name}"), &format!("The base leaf window; now is {now}."), nb, na, now);
    }
    out
}

fn split_sig(sig: &[u8]) -> (Vec<u8>, Vec<u8>) {
    let c = El::parse(sig).unwrap().children();
    (c[0].content.to_vec(), c[1].content.to_vec())
}

fn be32(content: &[u8]) -> [u8; 32] {
    let v: Vec<u8> = content.iter().copied().skip_while(|&b| b == 0).collect();
    let mut out = [0u8; 32];
    out[32 - v.len()..].copy_from_slice(&v);
    out
}

fn sub(a: &[u8; 32], b: &[u8; 32]) -> [u8; 32] {
    let mut out = [0u8; 32];
    let mut borrow = 0i16;
    for i in (0..32).rev() {
        let mut d = a[i] as i16 - b[i] as i16 - borrow;
        borrow = if d < 0 { d += 256; 1 } else { 0 };
        out[i] = d as u8;
    }
    out
}

/// Certificate signature edges: the intermediate signature on the leaf.
fn ecdsa_group(cx: &Ctx) -> Vec<V1> {
    let tbs = cx.base_leaf().tbs().encode();
    let iss = cx.int_issuer();
    let sig = iss.key.sign(&tbs);
    let (r, s) = split_sig(&sig);
    let s32 = be32(&s);
    let enc = |rc: &[u8], sc: &[u8]| Tlv::seq(vec![integer_raw(rc), integer_raw(sc)]).encode();
    let cert = |sig: &[u8]| pki::cert_from_parts(Tlv::verbatim(tbs.clone()), pki::alg(pki::OID_ECDSA_SHA256), sig).encode();
    let mut out = vec![];
    let mut add = |n: &str, d: &str, sig: Vec<u8>| out.push(cx.with_leaf(n, d, cert(&sig)).info("signature_hex", hex::encode(&sig)));
    add("cert_sig_valid", "A valid intermediate signature on the leaf.", sig.clone());
    add("cert_sig_high_s", "s is n - s (still mathematically valid).", enc(&r, &uint_content(&sub(&P256_N, &s32))));
    add("cert_sig_r_zero", "r = 0.", enc(&[0], &s));
    add("cert_sig_s_zero", "s = 0.", enc(&r, &[0]));
    add("cert_sig_r_n", "r = n.", enc(&uint_content(&P256_N), &s));
    add("cert_sig_s_n", "s = n.", enc(&r, &uint_content(&P256_N)));
    add("cert_sig_r_extra_leading_zero", "r has an extra 0x00 byte.", enc(&[&[0u8][..], &r].concat(), &s));
    add("cert_sig_r_empty", "r has no content bytes.", enc(&[], &s));
    add("cert_sig_trailing_byte", "One 0x00 byte after the signature SEQUENCE.", [&sig[..], &[0]].concat());
    add("cert_sig_raw_p1363", "The certificate signature is r || s (64 bytes), not DER.", [&be32(&r)[..], &s32[..]].concat());
    add("cert_sig_r_s_swapped", "r and s are swapped.", enc(&s, &r));
    out
}

// --- algorithm chains ------------------------------------------------------------

type P256Hash = (&'static str, fn(&[u8]) -> Vec<u8>);
const P256_SHA384: P256Hash = ("1.2.840.10045.4.3.3", |m| Sha384::digest(m).to_vec());
const P256_SHA512: P256Hash = ("1.2.840.10045.4.3.4", |m| Sha512::digest(m).to_vec());

fn resign(cert: &[u8], issuer: &KeyPair, hash: P256Hash) -> Vec<u8> {
    let outer = El::parse(cert).unwrap().children();
    let fields: Vec<Tlv> = outer[0]
        .children()
        .iter()
        .enumerate()
        .map(|(i, f)| if i == 2 { pki::alg(hash.0) } else { Tlv::verbatim(f.full.to_vec()) })
        .collect();
    let tbs = Tlv::seq(fields).encode();
    let sk = SigningKey::from_pkcs8_der(&issuer.serialize_der()).unwrap();
    let sig: P256Signature = sk.sign_prehash(&(hash.1)(&tbs)).unwrap();
    pki::cert_from_parts(Tlv::verbatim(tbs), pki::alg(hash.0), sig.to_der().as_bytes()).encode()
}

fn rc_params(cn: &str, role: &str, nb: i64, na: i64) -> CertificateParams {
    let sans = if role == "leaf" { vec![ENDPOINT.to_string()] } else { vec![] };
    let mut p = CertificateParams::new(sans).unwrap();
    p.distinguished_name.remove(DnType::CommonName);
    p.distinguished_name.push(DnType::OrganizationName, "libdd-rc mobile spike (TEST ONLY)");
    p.distinguished_name.push(DnType::CommonName, cn);
    p.not_before = time::OffsetDateTime::from_unix_timestamp(nb).unwrap();
    p.not_after = time::OffsetDateTime::from_unix_timestamp(na).unwrap();
    p.use_authority_key_identifier_extension = true;
    p.key_identifier_method = KeyIdMethod::Sha256;
    match role {
        "root" => {
            p.is_ca = IsCa::Ca(BasicConstraints::Unconstrained);
            p.key_usages = vec![KeyUsagePurpose::KeyCertSign, KeyUsagePurpose::CrlSign];
        }
        "intermediate" => {
            p.is_ca = IsCa::Ca(BasicConstraints::Constrained(0));
            p.key_usages = vec![KeyUsagePurpose::KeyCertSign, KeyUsagePurpose::CrlSign];
        }
        _ => {
            p.is_ca = IsCa::ExplicitNoCa;
            p.key_usages = vec![KeyUsagePurpose::DigitalSignature];
            p.extended_key_usages = vec![
                ExtendedKeyUsagePurpose::Other(vec![1, 3, 6, 1, 4, 1, 99999, 1, 1]),
                ExtendedKeyUsagePurpose::CodeSigning,
            ];
        }
    }
    p
}

fn alg_group(cx: &Ctx) -> Vec<V1> {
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
    let key = |name: &str, alg: &'static SignatureAlgorithm| {
        let pem = fs::read_to_string(cx.dir.join(format!("keys/alg/{name}.key.pem"))).expect("run alg-gen first");
        KeyPair::from_pem_and_sign_algo(&pem, alg).unwrap()
    };
    let leaf_key = KeyPair::from_pem(&fs::read_to_string(cx.dir.join("keys/leaf_valid.key.pem")).unwrap()).unwrap();
    let mut out = vec![];
    for (rname, ralg, rhash) in algs {
        let rk = key(&format!("root_{rname}"), ralg);
        let rp = rc_params(&format!("Spike v1 Alg Root ({rname})"), "root", 1735689600, 2019686400);
        let mut root = rp.self_signed(&rk).unwrap().der().to_vec();
        if let Some(h) = rhash {
            root = resign(&root, &rk, *h);
        }
        let root_issuer = RcIssuer::from_params(&rp, &rk);
        for (iname, ialg, ihash) in algs {
            let ik = key(&format!("intermediate_{iname}"), ialg);
            let ip = rc_params(&format!("Spike v1 Alg Intermediate ({iname})"), "intermediate", 1748736000, 1985472000);
            let mut int = ip.signed_by(&ik, &root_issuer).unwrap().der().to_vec();
            if let Some(h) = rhash {
                int = resign(&int, &rk, *h);
            }
            let int_issuer = RcIssuer::from_params(&ip, &ik);
            let mut leaf = rc_params("FFE signer (v1 alg)", "leaf", NOW - 3600, NOW - 3600 + BASE_LIFETIME).signed_by(&leaf_key, &int_issuer).unwrap().der().to_vec();
            if let Some(h) = ihash {
                leaf = resign(&leaf, &ik, *h);
            }
            out.push(
                V1::new(
                    format!("root_{rname}__intermediate_{iname}").replace('-', "_"),
                    format!("Root key and signature {rname}, intermediate key and signature {iname}, P-256 leaf."),
                    leaf,
                    vec![int],
                    &root,
                    NOW,
                )
                .info("root_algorithm", *rname)
                .info("intermediate_algorithm", *iname),
            );
        }
    }
    out
}

// --- Wycheproof P1363 leaf signatures -----------------------------------------------

fn wycheproof_group(cx: &Ctx, file: &Path) -> Vec<V1> {
    let src: Value = serde_json::from_slice(&fs::read(file).unwrap()).unwrap();
    let iss = cx.int_issuer();
    let int = cx.base_int_der();
    let mut out = vec![];
    for (gi, tg) in src["testGroups"].as_array().unwrap().iter().enumerate() {
        let spki = hex::decode(tg["publicKeyDer"].as_str().unwrap()).unwrap();
        let mut s = cx.base_leaf();
        s.spki = spki.clone();
        s.set_ext(ext_ski(&pki::key_id(&spki)));
        let leaf = pki::issue(&s, &iss);
        for t in tg["tests"].as_array().unwrap() {
            let id = t["tcId"].as_u64().unwrap();
            let mut c = V1::new(format!("tc{id:03}"), format!("Wycheproof P1363 tcId {id}: {}.", t["comment"].as_str().unwrap()), leaf.clone(), vec![int.clone()], &cx.root_der, NOW)
                .info("wycheproof_tc_id", id)
                .info("wycheproof_group", gi)
                .info("wycheproof_result", t["result"].clone())
                .info("wycheproof_flags", t["flags"].clone());
            c.leaf_sig = Some((hex::decode(t["msg"].as_str().unwrap()).unwrap(), hex::decode(t["sig"].as_str().unwrap()).unwrap()));
            out.push(c);
        }
    }
    out
}

// --- RC certificate profile ---------------------------------------------------------

/// The RC-profile cases. `response-signing/v1_certificates.py rc-variants` builds
/// the chains (root R1, S1, name-constrained A1, leaf with SAN and codeSigning).
fn rc_profile_group() -> Vec<V1> {
    let script = Path::new(env!("CARGO_MANIFEST_DIR")).join("../../response-signing/v1_certificates.py");
    let out = Command::new("python3").arg(&script).arg("rc-variants").output().expect("python3");
    assert!(out.status.success(), "{}", String::from_utf8_lossy(&out.stderr));
    let d = |v: &Value| base64::Engine::decode(&base64::engine::general_purpose::STANDARD, v.as_str().unwrap()).unwrap();
    String::from_utf8(out.stdout)
        .unwrap()
        .lines()
        .map(|l| {
            let v: Value = serde_json::from_str(l).unwrap();
            let inters = v["intermediates_b64"].as_array().unwrap().iter().map(d).collect();
            V1::new(v["name"].as_str().unwrap(), v["description"].as_str().unwrap(), d(&v["leaf_b64"]), inters, &d(&v["root_b64"]), v["now"].as_i64().unwrap())
        })
        .collect()
}

// --- raw ports: limbo and fuzz regressions ------------------------------------------

/// Orders a pool into a path from the leaf: by AKI to SKI, else by issuer
/// name to subject name. Returns the intermediates, or `None`.
fn order(leaf: &[u8], pool: &[Vec<u8>], root: &[u8]) -> Option<Vec<Vec<u8>>> {
    let issuer_of = |c: &[u8]| der::cert_parts(c).map(|p| p.issuer.full.to_vec());
    let subject_of = |c: &[u8]| der::cert_parts(c).map(|p| p.subject.full.to_vec());
    let mut out: Vec<Vec<u8>> = vec![];
    let mut cur = leaf.to_vec();
    for _ in 0..4 {
        let want = issuer_of(&cur)?;
        if subject_of(root).as_deref() == Some(&want[..]) && !out.is_empty() {
            return Some(out);
        }
        let next = pool.iter().find(|c| subject_of(c).as_deref() == Some(&want[..]) && **c != cur && !out.contains(c))?;
        out.push(next.clone());
        cur = next.clone();
    }
    None
}

fn limbo_group(dir: &Path) -> (Vec<V1>, usize) {
    let mut out = vec![];
    let mut skipped = 0;
    for file in ["limbo.json", "limbo-chain.json"] {
        let g: case::GroupFile = serde_json::from_slice(&fs::read(dir.join("groups").join(file)).unwrap()).unwrap();
        for c in &g.cases {
            let input = case::input_of(dir, &g, c);
            let leaf = input.certs[0].clone();
            let root = input.trusted_roots[0].clone();
            let Some(inters) = order(&leaf, &input.certs[1..], &root) else {
                skipped += 1;
                continue;
            };
            let mut v = V1::new(c.name.clone(), c.description.chars().take(400).collect::<String>(), leaf, inters, &root, input.verification_time_unix as i64);
            for k in ["limbo_id", "limbo_expected_result", "limbo_root_adapted"] {
                if let Some(x) = c.info.get(k) {
                    v.info.insert(k.into(), x.clone());
                }
            }
            v.info.insert("source_group".into(), g.group.clone().into());
            out.push(v);
        }
    }
    (out, skipped)
}

fn fuzz_group(dir: &Path) -> (Vec<V1>, usize) {
    let g: case::GroupFile = serde_json::from_slice(&fs::read(dir.join("groups/fuzz-regressions.json")).unwrap()).unwrap();
    let mut out = vec![];
    let mut skipped = 0;
    for c in &g.cases {
        let input = case::input_of(dir, &g, c);
        // Only certificate mutations are chain cases.
        let m = c.info.get("fuzz_mutation").and_then(|v| v.as_str()).unwrap_or("");
        if !(m.starts_with("cert_tree") || m.starts_with("leaf_spec") || m.starts_with("ca_spec") || m.starts_with("clock")) {
            skipped += 1;
            continue;
        }
        let Some(p) = rcvectors::profile::path(&input) else {
            skipped += 1;
            continue;
        };
        let n = p.len();
        let mut v = V1::new(c.name.clone(), c.description.clone(), p[0].clone(), p[1..n - 1].to_vec(), &p[n - 1], input.verification_time_unix as i64);
        v.info.insert("fuzz_mutation".into(), m.into());
        out.push(v);
    }
    (out, skipped)
}

fn main() {
    let a: Vec<String> = std::env::args().collect();
    let dir = PathBuf::from(&a[1]);
    let wycheproof = PathBuf::from(&a[2]).join("testvectors_v1/ecdsa_secp256r1_sha256_p1363_test.json");
    let cx = Ctx::new(&dir);
    // `--only <group>` writes one group and keeps the bytes of the others.
    let only = a.iter().position(|x| x == "--only").map(|i| a[i + 1].clone());
    let mut counts: BTreeMap<String, (usize, usize)> = BTreeMap::new();
    let mut w = |name: &str, desc: &str, src: Option<Value>, cases: Vec<V1>| {
        if only.as_deref().is_none_or(|o| o == name) {
            counts.insert(name.into(), write_group(&dir, name, desc, src, cases));
        }
    };
    w("v1-rules", "The v1 chain and certificate rules on the v1 base chain: leaf, intermediate and root rules, forbidden and duplicate extensions, size, validity containment, names, key identifiers, chain count and order, and the time rules.", None, base_group(&cx));
    w("v1-der", "Port of edge-der: DER length forms in the leaf TBS, the outer leaf and the intermediate extensions.", None, der_group(&cx));
    w("v1-integers", "Port of edge-integers: pathLenConstraint and serial INTEGER values (leaf, intermediate and root), SKI and AKI lengths.", None, integer_group(&cx));
    w("v1-validity", "Port of edge-validity: time encodings and clocks at 32-bit, 2049/2050 and 9999 edges, with 72-hour leaf windows.", None, validity_group(&cx));
    w("v1-cert-ecdsa", "Port of edge-ecdsa as certificate signatures: r and s edges in the intermediate signature on the leaf.", None, ecdsa_group(&cx));
    w("v1-alg-mixed", "Port of alg-mixed: 81 root x intermediate signature algorithms on v1-profile certificates.", None, alg_group(&cx));
    w(
        "v1-wycheproof-p1363",
        "Wycheproof ECDSA P-256 SHA-256 P1363 (r || s) tests as leaf signatures. Each test group key is the leaf key.",
        Some(json!({"repository": "https://github.com/C2SP/wycheproof", "commit": "c0cfeee0654850a5f407628a00381e6e685227cd", "path": "testvectors_v1/ecdsa_secp256r1_sha256_p1363_test.json", "license": "Apache-2.0", "license_file": "third_party/wycheproof/LICENSE"})),
        wycheproof_group(&cx, &wycheproof),
    );
    w(
        "v1-rc-profile",
        "The RC certificate profile on an RC-shaped chain: chain depth, nameConstraints, the leaf SAN and the site host, DNS name syntax, a SAN on a CA, the leaf basicConstraints and EKU, the issuer EKU, strict DER and time forms for each certificate, and the 4096-byte limit for a CA.",
        None,
        rc_profile_group(),
    );
    let (limbo, ls) = limbo_group(&dir);
    w(
        "v1-limbo",
        "Port of limbo and limbo-chain: the limbo certificates as an ordered chain (pool order by issuer name). The limbo certificates do not follow the v1 profile, so most cases are rejects.",
        Some(json!({"repository": "https://github.com/C2SP/x509-limbo", "commit": "b12423782a88abead01141fa6582254e3eb49e74", "license": "Apache-2.0", "license_file": "third_party/x509-limbo/LICENSE", "skipped_no_ordered_chain": ls})),
        limbo,
    );
    let (fuzz, fs_) = fuzz_group(&dir);
    w(
        "v1-fuzz-regressions",
        "Port of fuzz-regressions: the certificate mutations as an ordered chain on the core PKI. The core PKI does not follow the v1 profile (codeSigning EKU, 9-year leaf, name constraints), so these cases are rejects.",
        Some(json!({"skipped_not_a_chain_case": fs_})),
        fuzz,
    );
    let total: usize = counts.values().map(|c| c.0).sum();
    println!("total {total} feature-flags-v1 cases; limbo skipped {ls}, fuzz skipped {fs_}");
}
