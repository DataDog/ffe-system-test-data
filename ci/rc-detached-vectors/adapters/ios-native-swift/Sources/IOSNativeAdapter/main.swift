import FFESignedPayload
import Foundation

// JSON-lines adapter. Each input line is one case (see
// `ci/rc-detached-vectors/src/oracle.rs` `Input`). Each output line is
// `{"id", "verdict", "error", "detail"}`. `error` is the `libdd_rc_error`
// string that the verifier maps its reject kind to.

// The verifier maps its reject kind to the libdd-rc error kind itself
// (`RejectKind.libddRcError`).
func libddRcError(_ kind: RejectKind) -> String { kind.libddRcError }

func bytes(_ v: Any?) -> Data { Data(base64Encoded: v as? String ?? "") ?? Data() }

func handle(_ line: String) -> [String: Any] {
    guard let obj = try? JSONSerialization.jsonObject(with: Data(line.utf8)) as? [String: Any] else {
        return ["id": "", "verdict": "reject", "error": "Crash", "detail": "bad input line"]
    }
    var out: [String: Any] = ["id": obj["id"] as? String ?? ""]
    let roots = (obj["trusted_roots"] as? [Any] ?? []).map(bytes)
    let certs = (obj["certs"] as? [Any] ?? []).map(bytes)
    let seconds = (obj["verification_time_unix"] as? NSNumber)?.doubleValue ?? 0
    let host = obj["endpoint_hostname"] as? String ?? ""
    do {
        let verifier = try SignedPayloadVerifier(
            trustedRootsDER: roots,
            endpointHostname: host,
            clock: { Date(timeIntervalSince1970: seconds) }
        )
        verifier.addCertificates(certs)
        switch verifier.verify(payload: bytes(obj["payload"]), detachedSignature: bytes(obj["detached_signature"])) {
        case .accepted:
            out["verdict"] = "accept"
            out["error"] = NSNull()
        case let .rejected(kind, message):
            out["verdict"] = "reject"
            out["error"] = libddRcError(kind)
            out["detail"] = message
        }
    } catch {
        out["verdict"] = "reject"
        out["error"] = "Setup"
        out["detail"] = "\(error)"
    }
    return out
}

setvbuf(stdout, nil, _IOLBF, 0)
while let line = readLine(strippingNewline: true) {
    if line.isEmpty { continue }
    let result = handle(line)
    let data = try! JSONSerialization.data(withJSONObject: result)
    print(String(decoding: data, as: UTF8.self))
}
