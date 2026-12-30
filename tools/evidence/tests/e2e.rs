//! End-to-end flow in a temp repo: validate, run (pass/fail/skip/cannot run), check, report.

use std::path::Path;
use std::process::{Command, Output};

fn evidence(root: &Path, args: &[&str]) -> Output {
    Command::new(env!("CARGO_BIN_EXE_evidence"))
        .arg("--root")
        .arg(root)
        .args(args)
        .env_remove("CARIN_DATASET")
        .output()
        .unwrap()
}

#[test]
fn full_flow() {
    let d = tempfile::tempdir().unwrap();
    let root = d.path();
    std::fs::create_dir_all(root.join("evidence/claims")).unwrap();
    std::fs::create_dir_all(root.join("dataset")).unwrap();
    std::fs::write(root.join("dataset/NAV_DB_21708.ISO"), b"x").unwrap();
    std::fs::write(
        root.join("evidence/claims/_example.toml"),
        "garbage that must be skipped {{",
    )
    .unwrap();
    std::fs::write(
        root.join("evidence/claims/geo.toml"),
        r#"
[[claim]]
id = "GEO-0001"
statement = "passes on 21708"
status = "verified"
scope = { discs = ["21708"] }
[[claim.evidence]]
kind = "check"
cmd = "echo ok"
needs = ["NAV_DB_21708.ISO"]

[[claim]]
id = "GEO-0002"
statement = "fails"
status = "verified"
[[claim.evidence]]
kind = "check"
cmd = "exit 1"

[[claim]]
id = "GEO-0003"
statement = "skipped, disc absent"
status = "verified"
scope = { discs = ["21734"] }
[[claim.evidence]]
kind = "check"
cmd = "echo never"
needs = ["NAV_DB_21734.ISO"]

[[claim]]
id = "GEO-0004"
statement = "just a guess"
status = "hypothesis"

[[claim]]
id = "GEO-0005"
statement = "cannot run on this machine"
status = "verified"
scope = { discs = ["21708"] }
[[claim.evidence]]
kind = "check"
cmd = "echo CANNOT RUN: no compiler&& exit 77"
needs = ["NAV_DB_21708.ISO"]
"#,
    )
    .unwrap();

    assert!(evidence(root, &["validate"]).status.success());

    let r = evidence(root, &["run", "--jobs", "2"]);
    assert!(r.status.success(), "{}", String::from_utf8_lossy(&r.stderr));
    let summary = String::from_utf8_lossy(&r.stdout);
    assert!(summary.contains("1 passed, 1 failed/timeout/error, 2 skipped"), "{summary}");
    // the progress lines say why a check was skipped
    let progress = String::from_utf8_lossy(&r.stderr);
    assert!(progress.contains("exit 77 (CANNOT RUN: no compiler)"), "{progress}");
    assert!(progress.contains("echo never (missing in "), "{progress}");
    let sf: serde_json::Value =
        serde_json::from_str(&std::fs::read_to_string(root.join("evidence/status.json")).unwrap()).unwrap();
    let st = |i: usize| sf["claims"][i]["checks"][0]["status"].as_str().unwrap().to_string();
    assert_eq!(st(0), "passed");
    assert_eq!(st(1), "failed");
    assert_eq!(st(2), "skipped");
    assert!(sf["claims"][2]["checks"][0]["skipped_reason"].as_str().unwrap().contains("NAV_DB_21734.ISO"));
    assert_eq!(st(4), "skipped");
    assert_eq!(sf["claims"][4]["checks"][0]["exit_code"], 77);
    assert_eq!(sf["claims"][4]["checks"][0]["skipped_reason"], "CANNOT RUN: no compiler");

    let c = evidence(root, &["check"]);
    assert_eq!(c.status.code(), Some(1));
    let out = String::from_utf8_lossy(&c.stdout);
    assert!(out.contains("GEO-0002") && out.contains("GEO-0003") && !out.contains("GEO-0001"), "{out}");
    // a check that cannot run is reported like one whose disc is absent, never as a pass
    for id in ["GEO-0003", "GEO-0005"] {
        assert!(out.contains(&format!("{id}  no passing check (all skipped)")), "{out}");
    }

    // --only restricts what runs and keeps the earlier results of the other claims
    assert!(evidence(root, &["run", "--only", "GEO-0001"]).status.success());
    let c = evidence(root, &["check"]);
    assert_eq!(c.status.code(), Some(1), "the other claims keep their earlier results");
    let sf: serde_json::Value =
        serde_json::from_str(&std::fs::read_to_string(root.join("evidence/status.json")).unwrap()).unwrap();
    assert_eq!(sf["claims"].as_array().unwrap().len(), 5);

    let rep = root.join("out");
    assert!(evidence(root, &["report", "--out", rep.to_str().unwrap()]).status.success());
    let m = std::fs::read_to_string(rep.join("status-matrix.md")).unwrap();
    assert!(m.contains("| GEO | 4 | 0 | 1 | 0 | 0 | 5 |"), "{m}");
    assert!(rep.join("matrix.json").exists());
    let w = std::fs::read_to_string(rep.join("claims-without-proof.md")).unwrap();
    assert!(w.contains("GEO-0004") && w.contains("GEO-0005") && !w.contains("GEO-0001"));
}

#[test]
fn validate_reports_file_and_claim() {
    let d = tempfile::tempdir().unwrap();
    std::fs::create_dir_all(d.path().join("evidence/claims")).unwrap();
    std::fs::write(
        d.path().join("evidence/claims/geo.toml"),
        "[[claim]]\nid = \"GEO-0001\"\nstatement = \"s\"\nstatus = \"verified\"\n",
    )
    .unwrap();
    let r = evidence(d.path(), &["validate"]);
    assert_eq!(r.status.code(), Some(1));
    assert!(String::from_utf8_lossy(&r.stderr).contains("geo.toml:GEO-0001"));
}
