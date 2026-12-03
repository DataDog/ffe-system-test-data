//! Verifier profiles.
//!
//! - `libdd-rc`: the real libdd-rc result. This is the `expected` value of
//!   every case.
//! - `mobile-p256`: the mobile verifiers accept only ECDSA P-256 with SHA-256
//!   for every certificate signature on the path (the leaf and each
//!   intermediate; the root self-signature is not checked). So each of these
//!   certificates must have the signature algorithm `ecdsa-with-SHA256`, and
//!   its issuer key must be an EC P-256 key. The leaf key is not checked: as
//!   in libdd-rc, the verifier uses only the leaf key bits as a P-256 point.
//!   Where libdd-rc accepts the chain and the path breaks this rule, the
//!   profile result is `reject` with `ChainVerify:Unsupported`. The verdict
//!   is normative. The error kind is informative (`rule_code_informative`).
//!   Where libdd-rc rejects, the profile result is the libdd-rc result.
//!
//! A case stores a profile result only when it differs from `expected`.

use crate::{
    der::{self, El},
    oracle::{Input, Outcome},
};

pub const LIBDD_RC: &str = "libdd-rc";
pub const MOBILE_P256: &str = "mobile-p256";
pub const PROFILES: &[&str] = &[LIBDD_RC, MOBILE_P256];

const OID_EC_PUBLIC_KEY: &[u8] = &[0x2a, 0x86, 0x48, 0xce, 0x3d, 0x02, 0x01];
const OID_P256: &[u8] = &[0x2a, 0x86, 0x48, 0xce, 0x3d, 0x03, 0x01, 0x07];
const OID_ECDSA_SHA256: &[u8] = &[0x2a, 0x86, 0x48, 0xce, 0x3d, 0x04, 0x03, 0x02];
const OID_AKI: &[u8] = &[0x55, 0x1d, 0x23];

/// True if libdd-rc accepted the chain: `accept`, or `Signature` (the payload
/// signature step comes after the chain checks).
fn chain_accepted(o: &Outcome) -> bool {
    o.error.is_none() || o.error.as_deref() == Some("Signature")
}

fn is_p256_spki(spki: &El) -> bool {
    let c = spki.children();
    let Some(alg) = c.first() else { return false };
    let a = alg.children();
    a.len() == 2 && a[0].tag == 0x06 && a[0].content == OID_EC_PUBLIC_KEY && a[1].tag == 0x06 && a[1].content == OID_P256
}

fn sig_alg_is_ecdsa_sha256(cert: &[u8]) -> bool {
    let Some(c) = El::parse(cert) else { return false };
    let ch = c.children();
    let Some(alg) = ch.get(1) else { return false };
    let a = alg.children();
    a.len() == 1 && a[0].tag == 0x06 && a[0].content == OID_ECDSA_SHA256
}

fn aki(cert: &[u8]) -> Option<Vec<u8>> {
    let p = der::cert_parts(cert)?;
    let (_, v) = p.extensions.iter().find(|(o, _)| o == OID_AKI)?;
    let seq = El::parse(v.content)?;
    seq.children().into_iter().find(|e| e.tag == 0x80).map(|e| e.content.to_vec())
}

fn cert_id(input: &Input) -> Option<Vec<u8>> {
    // The envelope is protobuf: read it with the libdd-rc prost type.
    use rc_x509_proto::{Serialisable, signature::v1::DetachedSignature};
    <DetachedSignature as Serialisable>::decode(input.detached_signature.as_slice()).ok().map(|d| d.cert_id.to_vec())
}

/// The path from the leaf to the root, as libdd-rc builds it (AKI to SKI,
/// roots first). `None` if no path reaches a root.
pub fn path(input: &Input) -> Option<Vec<Vec<u8>>> {
    let id = cert_id(input)?;
    // The cache keeps the last certificate for each SKI.
    let find = |list: &[Vec<u8>], id: &[u8]| list.iter().rev().find(|c| der::ski(c).as_deref() == Some(id)).cloned();
    let mut out = vec![find(&input.certs, &id)?];
    for _ in 0..8 {
        let next = aki(out.last().unwrap())?;
        if let Some(r) = find(&input.trusted_roots, &next) {
            out.push(r);
            return Some(out);
        }
        out.push(find(&input.certs, &next)?);
    }
    None
}

/// The first rule break of `mobile-p256` on the path, if any.
pub fn p256_break(input: &Input) -> Option<String> {
    let p = path(input)?;
    // The root self-signature is not checked, so the root is only an issuer.
    for i in 0..p.len() - 1 {
        let what = if i == 0 { "leaf".to_string() } else { format!("intermediate {i}") };
        if !sig_alg_is_ecdsa_sha256(&p[i]) {
            return Some(format!("{what} signature algorithm is not ecdsa-with-SHA256"));
        }
        let issuer = der::cert_parts(&p[i + 1])?;
        if !is_p256_spki(&issuer.spki) {
            return Some(format!("{what} issuer key is not EC P-256"));
        }
    }
    None
}

/// True if only the verdict of the `profile` result is normative.
pub fn error_informative(profile: &str, input: &Input, libdd: &Outcome) -> bool {
    profile == MOBILE_P256 && chain_accepted(libdd) && p256_break(input).is_some()
}

/// The result of `profile` for an input whose libdd-rc result is `libdd`.
pub fn expected_for(profile: &str, input: &Input, libdd: &Outcome) -> Outcome {
    if profile == MOBILE_P256 && chain_accepted(libdd) {
        if let Some(why) = p256_break(input) {
            return Outcome::reject("ChainVerify:Unsupported", format!("mobile-p256: {why}"));
        }
    }
    libdd.clone()
}
