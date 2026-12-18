//! Runs one verification of the libdd-rc chain verifier that Remote Config uses
//! (`rc_x509_trust::TrustStore::verify`, which calls `verify_chain`) for each
//! JSON line on stdin, and prints one JSON line of the result.
//!
//! Input: the `Input` fields below, every byte field in base64. Output:
//! `{"id", "verdict", "error", "detail"}`. The steps follow `rc-x509-client`
//! `Active::handle_dispatch`: decode the `DetachedSignature` envelope, read the
//! signature and the cert ID, parse every sent certificate (a parse error
//! rejects the cert push, as in `VerifierState::add_certs`), then
//! `TrustStore::verify`. `verify` checks the
//! chain before the payload signature, so a placeholder signature gives
//! `Signature` exactly when libdd-rc accepts the chain.
//!
//! `verify_chain` is not public, and `TrustStore::verify` reads the current
//! time, so the patched `rustls-pki-types` sets the clock to the case time.

use std::io::{BufRead, Write};

use base64::{Engine, engine::general_purpose::STANDARD};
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
use serde::Deserialize;

#[derive(Deserialize)]
struct Input {
    #[serde(default)]
    id: String,
    trusted_roots: Vec<String>,
    certs: Vec<String>,
    endpoint_hostname: String,
    verification_time_unix: u64,
    payload: String,
    detached_signature: String,
}

struct Outcome {
    error: Option<String>,
    detail: String,
}

fn reject(kind: &str, detail: impl Into<String>) -> Outcome {
    Outcome { error: Some(kind.into()), detail: detail.into() }
}

fn decode(value: &str) -> Vec<u8> {
    STANDARD.decode(value).expect("base64")
}

fn run(input: &Input) -> Outcome {
    let mut roots = Vec::new();
    for (i, der) in input.trusted_roots.iter().enumerate() {
        match catch(|| Certificate::from_der(decode(der))) {
            Ok(Ok(c)) => roots.push(RootCertificate::from_trusted_cert(c)),
            Ok(Err(e)) => return reject("Setup:RootRejected", format!("root {i}: {e}")),
            Err(msg) => return reject("Panic:Certificate::from_der", format!("root {i}: {msg}")),
        }
    }
    let endpoint = match EndpointHostname::try_from(input.endpoint_hostname.clone()) {
        Ok(v) => v,
        Err(e) => return reject("Setup:Hostname", e.to_string()),
    };
    let envelope = decode(&input.detached_signature);
    let env = match <DetachedSignature as Serialisable>::decode(envelope.as_slice()) {
        Ok(v) => v,
        Err(e) => return reject("Envelope:Decode", e.to_string()),
    };
    if env.signature.is_empty() {
        return reject("Envelope:MissingSignature", "no signature in envelope");
    }
    let signature = match Signature::try_from(env.signature.as_ref()) {
        Ok(v) => v,
        Err(e) => return reject("Envelope:MalformedSignature", e.to_string()),
    };
    let cert_id = match CertId::try_from(env.cert_id.to_vec()) {
        Ok(v) => v,
        Err(e) => return reject("Envelope:CertIdInvalidLength", e.to_string()),
    };
    match roots.len() {
        1 => verify::<1>(roots.try_into().ok().unwrap(), input, &cert_id, &signature, &endpoint),
        n => reject("Setup:RootCount", format!("{n} roots")),
    }
}

fn verify<const N: usize>(
    roots: [RootCertificate; N],
    input: &Input,
    cert_id: &CertId,
    signature: &Signature,
    endpoint: &EndpointHostname,
) -> Outcome {
    let store = TrustStore::new(roots, MemoryCertCache::new(1 << 20));
    // As in `rc-x509-client` `VerifierState::add_certs`, a sent certificate that
    // libdd-rc cannot parse rejects the whole cert push (`CertPushViolation::InvalidDer`),
    // so `verify` does not run.
    let mut parsed = vec![];
    for (i, der) in input.certs.iter().enumerate() {
        match catch(|| UntrustedCert::from_der(decode(der))) {
            Ok(Ok(c)) => parsed.push(c),
            Ok(Err(e)) => return reject(&format!("InvalidDer:{}", variant(&e)), format!("cert {i}: {e}")),
            Err(msg) => return reject("Panic:UntrustedCert::from_der", format!("cert {i}: {msg}")),
        }
    }
    store.add_certs(parsed.into_iter());
    let payload = decode(&input.payload);
    rustls_pki_types::set_fixed_now_for_vectors(Some(input.verification_time_unix));
    let r = catch(|| store.verify(cert_id, signature, &payload, endpoint));
    rustls_pki_types::set_fixed_now_for_vectors(None);
    match r {
        Ok(Ok(())) => Outcome { error: None, detail: String::new() },
        Ok(Err(e)) => reject(&error_kind(&e), e.to_string()),
        Err(msg) => reject("Panic:TrustStore::verify", msg),
    }
}

/// The error kind of the report: the libdd-rc error type and variant.
fn error_kind(e: &VerificationError) -> String {
    match e {
        VerificationError::MissingLeafCert(_) => "MissingLeafCert".into(),
        VerificationError::ChainBuild(_) => "ChainBuild".into(),
        VerificationError::Signature(_) => "Signature".into(),
        VerificationError::ChainVerify { error, .. } => format!("ChainVerify:{}", variant(error)),
    }
}

/// The enum variant name of `e`, from its `Debug` form.
fn variant(e: &impl std::fmt::Debug) -> String {
    let dbg = format!("{e:?}");
    dbg.split(|c: char| !c.is_alphanumeric()).next().unwrap_or("").into()
}

/// Runs `f` and turns a panic into its message, with the panic hook silenced.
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

fn main() {
    let mut out = std::io::stdout().lock();
    for line in std::io::stdin().lock().lines() {
        let line = line.unwrap();
        if line.trim().is_empty() {
            continue;
        }
        let input: Input = serde_json::from_str(&line).unwrap();
        let o = run(&input);
        let row = serde_json::json!({
            "id": input.id,
            "verdict": if o.error.is_none() { "accept" } else { "reject" },
            "error": o.error,
            "detail": o.detail,
        });
        writeln!(out, "{row}").unwrap();
        out.flush().unwrap();
    }
}
