//! Writes the `profiles` field of every case in `groups/*.json` from the
//! libdd-rc result and the profile rules in `profile.rs`. It does not change
//! any other field.
//!
//! ```text
//! cargo run --bin profile-sync -- response-signing/rc-detached
//! ```

use std::path::PathBuf;

use rcvectors::{case, oracle};

fn main() {
    let dir: PathBuf = std::env::args().nth(1).unwrap_or_else(|| "response-signing/rc-detached".into()).into();
    for (file, mut g) in case::group_files(&dir) {
        let mut n = 0;
        for i in 0..g.cases.len() {
            let input = case::input_of(&dir, &g, &g.cases[i]);
            let o = oracle::run(&input);
            let p = case::profile_results(&input, &o);
            if p != g.cases[i].profiles {
                n += 1;
            }
            g.cases[i].profiles = p;
        }
        if n > 0 {
            case::write_group(&dir, &file, &g);
        }
        let with = g.cases.iter().filter(|c| !c.profiles.is_empty()).count();
        println!("{file}: {with} case(s) with a profile result, {n} changed");
    }
}
