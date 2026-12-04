package com.datadog.ffeverifier.adapter

import com.datadog.ffeverifier.SignedPayloadVerifier
import com.datadog.ffeverifier.VerifyResult
import org.json.JSONArray
import org.json.JSONObject
import java.util.Base64

/**
 * JSON-lines adapter. Each input line is one case (see `ci/rc-detached-vectors/src/oracle.rs`
 * `Input`). Each output line is `{"id", "verdict", "error", "detail"}`. `error` is the
 * `libdd_rc_error` string that the verifier maps its reject kind to.
 *
 * Argument `--no-pkix` turns off the platform `CertPathValidator` gate.
 */
fun main(args: Array<String>) {
    val usePkix = "--no-pkix" !in args
    val b64 = Base64.getDecoder()
    val out = System.out.bufferedWriter()
    System.`in`.bufferedReader().forEachLine { line ->
        if (line.isBlank()) return@forEachLine
        val input = JSONObject(line)
        val id = input.optString("id")
        val result = JSONObject().put("id", id)
        try {
            val roots = input.getJSONArray("trusted_roots").bytesList(b64)
            val seconds = input.getLong("verification_time_unix")
            val verifier = SignedPayloadVerifier(roots, input.getString("endpoint_hostname"), { seconds * 1000L }, usePkix)
            verifier.addCertificates(input.getJSONArray("certs").bytesList(b64))
            when (val r = verifier.verify(b64.decode(input.getString("payload")), b64.decode(input.getString("detached_signature")))) {
                is VerifyResult.Accepted -> result.put("verdict", "accept").put("error", JSONObject.NULL)
                is VerifyResult.Rejected -> result.put("verdict", "reject")
                    .put("error", r.kind.libddRcError ?: "Stricter:${r.kind.name}")
                    .put("detail", r.message)
            }
        } catch (e: IllegalArgumentException) {
            result.put("verdict", "reject").put("error", "Setup").put("detail", e.toString())
        } catch (e: Throwable) {
            result.put("verdict", "reject").put("error", "Crash").put("detail", e.toString())
        }
        out.write(result.toString())
        out.newLine()
        out.flush()
    }
}

private fun JSONArray.bytesList(b64: Base64.Decoder): List<ByteArray> =
    (0 until length()).map { b64.decode(getString(it)) }
