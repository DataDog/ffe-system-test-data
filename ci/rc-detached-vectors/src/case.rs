//! The case files: `vectors.json` (the core group) and `groups/*.json`.

use std::{collections::BTreeMap, fs, path::Path};

use base64::{Engine, engine::general_purpose::STANDARD as B64};
use serde::{Deserialize, Serialize};
use serde_json::{Map, Value};

use crate::oracle::{Input, Outcome};

/// A group file in `groups/`.
#[derive(Serialize, Deserialize)]
pub struct GroupFile {
    pub group: String,
    pub description: String,
    /// The source of copied test data (repository, commit, license).
    #[serde(default, skip_serializing_if = "Option::is_none")]
    pub source: Option<Value>,
    /// `verify` (default): a real payload signature. `chain`: the payload
    /// signature is a placeholder, so `Signature` means "chain accepted".
    #[serde(default = "default_mode")]
    pub mode: String,
    pub defaults: Defaults,
    pub cases: Vec<GroupCase>,
}

fn default_mode() -> String {
    "verify".into()
}

#[derive(Clone, Serialize, Deserialize)]
pub struct Defaults {
    /// Paths relative to the `rc-detached` folder.
    pub trusted_roots: Vec<String>,
    pub endpoint_hostname: String,
    pub verification_time_unix: u64,
}

/// One case in a group file. Exactly one of the `payload_*` fields is set.
#[derive(Clone, Default, Serialize, Deserialize)]
pub struct GroupCase {
    pub name: String,
    pub description: String,
    /// Untrusted certificates as paths relative to the `rc-detached` folder.
    #[serde(default, skip_serializing_if = "Vec::is_empty")]
    pub certs: Vec<String>,
    /// Untrusted certificates as base64 DER. They come after `certs`.
    #[serde(default, skip_serializing_if = "Vec::is_empty")]
    pub certs_b64: Vec<String>,
    /// Replaces `defaults.trusted_roots`.
    #[serde(default, skip_serializing_if = "Option::is_none")]
    pub trusted_roots: Option<Vec<String>>,
    /// Replaces `defaults.trusted_roots` (base64 DER).
    #[serde(default, skip_serializing_if = "Option::is_none")]
    pub trusted_roots_b64: Option<Vec<String>>,
    #[serde(default, skip_serializing_if = "Option::is_none")]
    pub endpoint_hostname: Option<String>,
    #[serde(default, skip_serializing_if = "Option::is_none")]
    pub verification_time_unix: Option<u64>,
    #[serde(default, skip_serializing_if = "Option::is_none")]
    pub payload_file: Option<String>,
    #[serde(default, skip_serializing_if = "Option::is_none")]
    pub payload_b64: Option<String>,
    /// `{"byte_hex": "61", "count": 65537}`: `count` copies of one byte.
    #[serde(default, skip_serializing_if = "Option::is_none")]
    pub payload_repeat: Option<PayloadRepeat>,
    /// The serialized `DetachedSignature` that the verifier receives.
    pub detached_signature_b64: String,
    pub expected: String,
    pub libdd_rc_error: Option<String>,
    /// Profile results that differ from `expected` (see `profile.rs`). A
    /// profile that is not here has the result `expected`.
    #[serde(default, skip_serializing_if = "BTreeMap::is_empty")]
    pub profiles: BTreeMap<String, ProfileResult>,
    /// Informative fields (for example the limbo or Wycheproof verdict).
    #[serde(flatten)]
    pub info: Map<String, Value>,
}

#[derive(Clone, Debug, PartialEq, Serialize, Deserialize)]
pub struct ProfileResult {
    pub expected: String,
    pub error: Option<String>,
    /// True if only `expected` (the verdict) is normative. `error` is then
    /// the intended error kind, but a verifier can report another kind.
    #[serde(default, skip_serializing_if = "std::ops::Not::not")]
    pub rule_code_informative: bool,
}

#[derive(Clone, Serialize, Deserialize)]
pub struct PayloadRepeat {
    pub byte_hex: String,
    pub count: usize,
}

/// A loaded case, ready to run.
pub struct Loaded {
    pub group: String,
    pub name: String,
    pub input: Input,
    pub expected: Outcome,
    /// The stored profile results (only the ones that differ from `expected`).
    pub profiles: BTreeMap<String, Outcome>,
    /// The profiles whose stored error kind is informative.
    pub informative: std::collections::BTreeSet<String>,
    /// Only for the core group: the input with `cert_id_hex` and
    /// `signature_b64`, which the first `vector-check` used.
    pub legacy: Option<(Vec<u8>, Vec<u8>)>,
}

fn read(dir: &Path, rel: &str) -> Vec<u8> {
    fs::read(dir.join(rel)).unwrap_or_else(|e| panic!("{rel}: {e}"))
}

pub fn expected_outcome(expected: &str, err: &Option<String>) -> Outcome {
    match err {
        None => {
            assert_eq!(expected, "accept");
            Outcome::accept()
        }
        Some(e) => {
            assert_eq!(expected, "reject");
            Outcome::reject(e.clone(), "")
        }
    }
}

pub fn payload_of(dir: &Path, c: &GroupCase) -> Vec<u8> {
    if let Some(f) = &c.payload_file {
        return read(dir, f);
    }
    if let Some(b) = &c.payload_b64 {
        return B64.decode(b).unwrap();
    }
    let r = c.payload_repeat.as_ref().expect("no payload");
    vec![u8::from_str_radix(&r.byte_hex, 16).unwrap(); r.count]
}

/// Loads `vectors.json`.
pub fn load_core(dir: &Path) -> Vec<Loaded> {
    let v: Value = serde_json::from_slice(&read(dir, "vectors.json")).unwrap();
    let roots: Vec<Vec<u8>> =
        v["trusted_roots"].as_array().unwrap().iter().map(|r| read(dir, r.as_str().unwrap())).collect();
    let time = v["verification_time_unix"].as_u64().unwrap();
    v["cases"]
        .as_array()
        .unwrap()
        .iter()
        .map(|c| {
            let env = &c["envelope"];
            let s = |k: &str| c[k].as_str().unwrap().to_string();
            let input = Input {
                id: s("name"),
                trusted_roots: roots.clone(),
                certs: c["certs"].as_array().unwrap().iter().map(|f| read(dir, f.as_str().unwrap())).collect(),
                endpoint_hostname: s("endpoint_hostname"),
                verification_time_unix: time,
                payload: read(dir, c["payload_file"].as_str().unwrap()),
                detached_signature: B64
                    .decode(env["detached_signature_proto_b64"].as_str().unwrap())
                    .unwrap(),
            };
            let err = c["libdd_rc_error"].as_str().map(str::to_string);
            Loaded {
                group: "core".into(),
                name: s("name"),
                expected: expected_outcome(c["expected"].as_str().unwrap(), &err),
                profiles: BTreeMap::new(),
                informative: Default::default(),
                legacy: Some((
                    hex::decode(env["cert_id_hex"].as_str().unwrap()).unwrap(),
                    B64.decode(env["signature_b64"].as_str().unwrap()).unwrap(),
                )),
                input,
            }
        })
        .collect()
}

/// The input of one group case.
pub fn input_of(dir: &Path, g: &GroupFile, c: &GroupCase) -> Input {
    let roots = match (&c.trusted_roots_b64, &c.trusted_roots) {
        (Some(b), _) => b.iter().map(|x| B64.decode(x).unwrap()).collect(),
        (None, Some(p)) => p.iter().map(|x| read(dir, x)).collect(),
        (None, None) => g.defaults.trusted_roots.iter().map(|x| read(dir, x)).collect(),
    };
    let mut certs: Vec<Vec<u8>> = c.certs.iter().map(|f| read(dir, f)).collect();
    certs.extend(c.certs_b64.iter().map(|x| B64.decode(x).unwrap()));
    Input {
        id: format!("{}/{}", g.group, c.name),
        trusted_roots: roots,
        certs,
        endpoint_hostname: c.endpoint_hostname.clone().unwrap_or_else(|| g.defaults.endpoint_hostname.clone()),
        verification_time_unix: c.verification_time_unix.unwrap_or(g.defaults.verification_time_unix),
        payload: payload_of(dir, c),
        detached_signature: B64.decode(&c.detached_signature_b64).unwrap(),
    }
}

pub fn group_files(dir: &Path) -> Vec<(String, GroupFile)> {
    let gdir = dir.join("groups");
    let mut names: Vec<_> = match fs::read_dir(&gdir) {
        Ok(r) => r.filter_map(|e| e.ok()).map(|e| e.file_name().to_string_lossy().to_string()).collect(),
        Err(_) => vec![],
    };
    names.retain(|n| n.ends_with(".json"));
    names.sort();
    names
        .into_iter()
        .map(|n| {
            let g: GroupFile = serde_json::from_slice(&fs::read(gdir.join(&n)).unwrap())
                .unwrap_or_else(|e| panic!("groups/{n}: {e}"));
            (n, g)
        })
        .collect()
}

/// Loads every group file in `groups/`.
pub fn load_groups(dir: &Path) -> Vec<Loaded> {
    let mut out = vec![];
    for (_, g) in group_files(dir) {
        for c in &g.cases {
            out.push(Loaded {
                group: g.group.clone(),
                name: c.name.clone(),
                input: input_of(dir, &g, c),
                expected: expected_outcome(&c.expected, &c.libdd_rc_error),
                profiles: c.profiles.iter().map(|(k, v)| (k.clone(), expected_outcome(&v.expected, &v.error))).collect(),
                informative: c.profiles.iter().filter(|(_, v)| v.rule_code_informative).map(|(k, _)| k.clone()).collect(),
                legacy: None,
            });
        }
    }
    out
}

pub fn write_group(dir: &Path, file: &str, g: &GroupFile) {
    let gdir = dir.join("groups");
    fs::create_dir_all(&gdir).unwrap();
    fs::write(gdir.join(file), serde_json::to_string_pretty(g).unwrap() + "\n").unwrap();
}

impl Loaded {
    /// The expected result for `profile`.
    pub fn expected_for(&self, profile: &str) -> &Outcome {
        self.profiles.get(profile).unwrap_or(&self.expected)
    }

    /// True if only the verdict of the `profile` result is normative.
    pub fn error_informative(&self, profile: &str) -> bool {
        self.informative.contains(profile)
    }
}

/// Sets `expected` and `libdd_rc_error` from a libdd-rc outcome. Call
/// [`record_profiles`] after it.
pub fn record(c: &mut GroupCase, o: &Outcome) {
    c.expected = o.verdict.clone();
    c.libdd_rc_error = o.error.clone();
}

/// The profile results of `input` that differ from the libdd-rc result `o`.
pub fn profile_results(input: &Input, o: &Outcome) -> BTreeMap<String, ProfileResult> {
    let mut m = BTreeMap::new();
    for p in crate::profile::PROFILES {
        let r = crate::profile::expected_for(p, input, o);
        if r.verdict != o.verdict || r.error != o.error {
            let rule_code_informative = crate::profile::error_informative(p, input, o);
            m.insert(p.to_string(), ProfileResult { expected: r.verdict, error: r.error, rule_code_informative });
        }
    }
    m
}

/// Sets `profiles` from the libdd-rc outcome `o` of `input`.
pub fn record_profiles(c: &mut GroupCase, input: &Input, o: &Outcome) {
    c.profiles = profile_results(input, o);
}

/// Encodes `DetachedSignature { cert_id = 1; signature = 2; }` (canonical).
pub fn envelope(cert_id: &[u8], sig: &[u8]) -> Vec<u8> {
    let mut out = vec![];
    pb_bytes(&mut out, 1, cert_id);
    pb_bytes(&mut out, 2, sig);
    out
}

pub fn pb_varint(out: &mut Vec<u8>, mut n: u64) {
    loop {
        let b = (n & 0x7f) as u8;
        n >>= 7;
        if n == 0 {
            out.push(b);
            return;
        }
        out.push(b | 0x80);
    }
}

pub fn pb_bytes(out: &mut Vec<u8>, field: u64, v: &[u8]) {
    pb_varint(out, field << 3 | 2);
    pb_varint(out, v.len() as u64);
    out.extend_from_slice(v);
}

pub fn b64(v: &[u8]) -> String {
    B64.encode(v)
}
