//! The libdd-rc oracle.
//!
//! [`run`] gives one input to the real libdd-rc code at commit `15f78ce4`, in
//! the order of `rc-x509-client` `Active::handle_dispatch`
//! (`connection/handler/delegate/fsm/active/active.rs`):
//!
//! 1. Decode `rc.x509.signature.v1.DetachedSignature` with the generated prost
//!    type of `rc-x509-proto`.
//! 2. An empty `signature` is `MissingSignature`.
//! 3. `rc_crypto::Signature::try_from` (at most 120 bytes).
//! 4. `rc_crypto::CertId::try_from` (16 to 64 bytes).
//! 5. `rc_x509_trust::TrustStore::verify`.
//!
//! The clock is fixed to the case verification time with the patched
//! `rustls-pki-types` in `vendor/`.

use rc_crypto::{
    Signature,
    certificate::{Certificate, id::CertId},
};
use rc_x509_proto::{Serialisable, signature::v1::DetachedSignature};
use rc_x509_roots::RootCertificate;
use rc_x509_trust::{
    EndpointHostname,
    cert::UntrustedCert,
    trust_store::{MemoryCertCache, TrustStore, VerificationError},
};
use serde::{Deserialize, Serialize};

/// One verification. The adapter protocol uses the same JSON shape, with
/// every byte field in base64.
#[derive(Clone, Debug, Serialize, Deserialize)]
pub struct Input {
    #[serde(default)]
    pub id: String,
    #[serde(with = "b64_list")]
    pub trusted_roots: Vec<Vec<u8>>,
    #[serde(with = "b64_list")]
    pub certs: Vec<Vec<u8>>,
    pub endpoint_hostname: String,
    pub verification_time_unix: u64,
    #[serde(with = "b64")]
    pub payload: Vec<u8>,
    #[serde(with = "b64")]
    pub detached_signature: Vec<u8>,
}

/// The result of one verification, as every adapter reports it.
#[derive(Clone, Debug, PartialEq, Serialize, Deserialize)]
pub struct Outcome {
    #[serde(default)]
    pub id: String,
    /// `accept` or `reject`.
    pub verdict: String,
    /// The libdd-rc error kind, or the kind that the verifier maps to it.
    /// `None` if accepted.
    pub error: Option<String>,
    #[serde(default)]
    pub detail: String,
}

impl Outcome {
    pub fn accept() -> Self {
        Outcome { id: String::new(), verdict: "accept".into(), error: None, detail: String::new() }
    }
    pub fn reject(kind: impl Into<String>, detail: impl Into<String>) -> Self {
        Outcome {
            id: String::new(),
            verdict: "reject".into(),
            error: Some(kind.into()),
            detail: detail.into(),
        }
    }
}

/// The error kind format of `vectors.json`.
pub fn error_kind(e: &VerificationError) -> String {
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

/// Runs `input` through libdd-rc.
pub fn run(input: &Input) -> Outcome {
    let mut out = run_inner(input);
    out.id = input.id.clone();
    out
}

fn run_inner(input: &Input) -> Outcome {
    let mut roots = Vec::new();
    for (i, der) in input.trusted_roots.iter().enumerate() {
        match catch(|| Certificate::from_der(der.clone())) {
            Ok(Ok(c)) => roots.push(RootCertificate::from_trusted_cert(c)),
            Ok(Err(e)) => return Outcome::reject("Setup:RootRejected", format!("root {i}: {e}")),
            Err(msg) => return Outcome::reject("Panic:Certificate::from_der", format!("root {i}: {msg}")),
        }
    }
    let endpoint = match EndpointHostname::try_from(input.endpoint_hostname.clone()) {
        Ok(v) => v,
        Err(e) => return Outcome::reject("Setup:Hostname", e.to_string()),
    };

    let env = match <DetachedSignature as Serialisable>::decode(input.detached_signature.as_slice())
    {
        Ok(v) => v,
        Err(e) => return Outcome::reject("Envelope:Decode", e.to_string()),
    };
    if env.signature.is_empty() {
        return Outcome::reject("Envelope:MissingSignature", "no signature in envelope");
    }
    let signature = match Signature::try_from(env.signature.as_ref()) {
        Ok(v) => v,
        Err(e) => return Outcome::reject("Envelope:MalformedSignature", e.to_string()),
    };
    let cert_id = match CertId::try_from(env.cert_id.to_vec()) {
        Ok(v) => v,
        Err(e) => return Outcome::reject("Envelope:CertIdInvalidLength", e.to_string()),
    };

    macro_rules! dispatch {
        ($($n:literal)*) => {
            match roots.len() {
                $($n => verify::<$n>(roots.try_into().unwrap(), input, &cert_id, &signature, &endpoint),)*
                n => Outcome::reject("Setup:TooManyRoots", format!("{n} roots")),
            }
        };
    }
    dispatch!(1 2 3 4 5 6 7 8)
}

fn verify<const N: usize>(
    roots: [RootCertificate; N],
    input: &Input,
    cert_id: &CertId,
    signature: &Signature,
    endpoint: &EndpointHostname,
) -> Outcome {
    let store = TrustStore::new(roots, MemoryCertCache::new(1 << 20));
    // A certificate that libdd-rc cannot parse never enters the cache. A
    // panic in the parser is recorded as the outcome.
    let mut parsed = vec![];
    for (i, d) in input.certs.iter().enumerate() {
        match catch(|| UntrustedCert::from_der(d.clone())) {
            Ok(Ok(c)) => parsed.push(c),
            Ok(Err(_)) => {}
            Err(msg) => return Outcome::reject("Panic:UntrustedCert::from_der", format!("cert {i}: {msg}")),
        }
    }
    store.add(parsed.into_iter());
    rustls_pki_types::set_fixed_now_for_vectors(Some(input.verification_time_unix));
    let r = catch(|| store.verify(cert_id, signature, &input.payload, endpoint));
    rustls_pki_types::set_fixed_now_for_vectors(None);
    match r {
        Ok(Ok(())) => Outcome::accept(),
        Ok(Err(e)) => Outcome::reject(error_kind(&e), e.to_string()),
        Err(msg) => Outcome::reject("Panic:TrustStore::verify", msg),
    }
}

/// Runs `f` and turns a panic into its message. The panic hook is silenced
/// while `f` runs.
fn catch<T>(f: impl FnOnce() -> T) -> Result<T, String> {
    let hook = std::panic::take_hook();
    std::panic::set_hook(Box::new(|_| {}));
    let r = std::panic::catch_unwind(std::panic::AssertUnwindSafe(f));
    std::panic::set_hook(hook);
    r.map_err(|p| {
        p.downcast_ref::<String>()
            .cloned()
            .or_else(|| p.downcast_ref::<&str>().map(|s| s.to_string()))
            .unwrap_or_else(|| "panic".into())
    })
}

/// True if libdd-rc can load `der` into its certificate cache.
pub fn libdd_rc_parses(der: &[u8]) -> bool {
    UntrustedCert::from_der(der.to_vec()).is_ok()
}

/// The error class that the differential harness compares. The envelope
/// sub-kinds of libdd-rc are one class, because the native verifiers report
/// one envelope kind. Setup errors are one class.
pub fn error_class(kind: &str) -> String {
    for p in ["Envelope", "Setup"] {
        if kind.starts_with(p) {
            return p.into();
        }
    }
    kind.into()
}

pub mod b64 {
    use base64::{Engine, engine::general_purpose::STANDARD};
    use serde::{Deserialize, Deserializer, Serializer};
    pub fn serialize<S: Serializer>(v: &[u8], s: S) -> Result<S::Ok, S::Error> {
        s.serialize_str(&STANDARD.encode(v))
    }
    pub fn deserialize<'de, D: Deserializer<'de>>(d: D) -> Result<Vec<u8>, D::Error> {
        let s = String::deserialize(d)?;
        STANDARD.decode(s).map_err(serde::de::Error::custom)
    }
}

pub mod b64_list {
    use base64::{Engine, engine::general_purpose::STANDARD};
    use serde::{Deserialize, Deserializer, Serializer, ser::SerializeSeq};
    pub fn serialize<S: Serializer>(v: &[Vec<u8>], s: S) -> Result<S::Ok, S::Error> {
        let mut seq = s.serialize_seq(Some(v.len()))?;
        for x in v {
            seq.serialize_element(&STANDARD.encode(x))?;
        }
        seq.end()
    }
    pub fn deserialize<'de, D: Deserializer<'de>>(d: D) -> Result<Vec<Vec<u8>>, D::Error> {
        let v = Vec::<String>::deserialize(d)?;
        v.into_iter().map(|s| STANDARD.decode(s).map_err(serde::de::Error::custom)).collect()
    }
}
