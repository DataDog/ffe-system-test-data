//! The libdd-rc adapter: JSON lines in (`oracle::Input`), JSON lines out
//! (`oracle::Outcome`). Other adapters use the same protocol.

use std::io::{BufRead, Write};

use rcvectors::oracle::{self, Input};

fn main() {
    let stdin = std::io::stdin();
    let mut out = std::io::stdout().lock();
    for line in stdin.lock().lines() {
        let line = line.unwrap();
        if line.trim().is_empty() {
            continue;
        }
        let input: Input = serde_json::from_str(&line).unwrap();
        let o = oracle::run(&input);
        writeln!(out, "{}", serde_json::to_string(&o).unwrap()).unwrap();
        out.flush().unwrap();
    }
}
