# Patched copy of rustls-pki-types 1.16.0

Source: crates.io `rustls-pki-types` 1.16.0 (MIT OR Apache-2.0, see `LICENSE-APACHE`
and `LICENSE-MIT`). Upstream: https://github.com/rustls/pki-types.

The vector tools use this copy through `[patch.crates-io]`. The patch changes only
the clock source:

- `set_fixed_now_for_vectors(Option<u64>)` sets a fixed time in seconds.
- `UnixTime::now()` returns that fixed time when it is set.

libdd-rc (`rc_x509_trust::chain::verify_chain`) calls `UnixTime::now()`. With the
patch, `vector-check` runs every case at the case verification time. No other code
changes. The dev-dependencies were removed from `Cargo.toml`.
