//! Runs an external verifier adapter (JSON lines on stdin and stdout).

use std::{
    io::{BufRead, BufReader, Write},
    process::{Command, Stdio},
    thread,
};

use crate::oracle::{Input, Outcome};

/// An adapter: a name and a shell command.
#[derive(Clone, Debug)]
pub struct Adapter {
    pub name: String,
    pub command: String,
}

impl Adapter {
    /// Parses `name=command`.
    pub fn parse(s: &str) -> Self {
        let (n, c) = s.split_once('=').expect("--adapter name=command");
        Adapter { name: n.into(), command: c.into() }
    }

    /// Runs every input through one adapter process. The outcomes are in
    /// input order.
    pub fn run(&self, inputs: &[Input]) -> Vec<Outcome> {
        let mut child = Command::new("sh")
            .arg("-c")
            .arg(&self.command)
            .stdin(Stdio::piped())
            .stdout(Stdio::piped())
            .stderr(Stdio::inherit())
            .spawn()
            .unwrap_or_else(|e| panic!("{}: {e}", self.name));
        let mut stdin = child.stdin.take().unwrap();
        let lines: Vec<String> = inputs.iter().map(|i| serde_json::to_string(i).unwrap()).collect();
        let writer = thread::spawn(move || {
            for l in lines {
                if writeln!(stdin, "{l}").is_err() {
                    break;
                }
            }
        });
        let reader = BufReader::new(child.stdout.take().unwrap());
        let mut out = Vec::with_capacity(inputs.len());
        for line in reader.lines() {
            let line = line.unwrap();
            if line.trim().is_empty() {
                continue;
            }
            out.push(serde_json::from_str::<Outcome>(&line).unwrap_or_else(|e| panic!("{}: bad output {line}: {e}", self.name)));
            if out.len() == inputs.len() {
                break;
            }
        }
        writer.join().unwrap();
        let _ = child.wait();
        while out.len() < inputs.len() {
            out.push(Outcome::reject("Crash", format!("{} stopped before this input", self.name)));
        }
        out
    }
}

/// Runs the adapters in parallel.
pub fn run_all(adapters: &[Adapter], inputs: &[Input]) -> Vec<Vec<Outcome>> {
    thread::scope(|s| {
        let hs: Vec<_> = adapters.iter().map(|a| s.spawn(move || a.run(inputs))).collect();
        hs.into_iter().map(|h| h.join().unwrap()).collect()
    })
}
