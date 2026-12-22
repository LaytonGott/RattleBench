#!/usr/bin/env python3
"""Orchestrate two gated validation sessions with continuous Windows + WSL2 telemetry.

Produces a self-contained directory layout matching analyze_validation.py directly:
  <out-dir>/protocol.json
  <out-dir>/telemetry/win_telemetry.csv
  <out-dir>/telemetry/wsl_telemetry.csv
  <out-dir>/binaries_manifest.json
  <out-dir>/session_a/
  <out-dir>/session_b/

Writes to runs/validation_local/ by default and refuses to write inside results/,
archive/, or validation/.
"""
import argparse
import json
import shutil
import subprocess
import sys
import time
from pathlib import Path

SCRIPT_DIR = Path(__file__).resolve().parent
REPO_ROOT = SCRIPT_DIR.parent.parent
sys.path.insert(0, str(REPO_ROOT / "scripts"))
from path_guards import ensure_unprotected_output  # noqa: E402


def to_wsl(p: Path) -> str:
    s = str(p.resolve()).replace("\\", "/")
    if len(s) >= 2 and s[1] == ":":
        return "/mnt/" + s[0].lower() + s[2:]
    return s


def find_study_conflicts(study_dir: Path) -> list[str]:
    """Return existing study outputs that would be clobbered, allowing a sibling baseline/ folder."""
    tel_dir = study_dir / "telemetry"
    conflicts = []
    for path in (
        study_dir / "protocol.json",
        study_dir / "binaries_manifest.json",
        study_dir / "STOP_TELEMETRY",
        study_dir / "comparison_report.json",
        tel_dir / "win_telemetry.csv",
        tel_dir / "wsl_telemetry.csv",
    ):
        if path.exists():
            conflicts.append(str(path))
    for dpath in (tel_dir, study_dir / "session_a", study_dir / "session_b"):
        if dpath.exists() and any(dpath.iterdir()):
            conflicts.append(str(dpath))
    return conflicts


def main():
    p = argparse.ArgumentParser()
    p.add_argument("--protocol", type=Path, default=REPO_ROOT / "validation" / "protocol.json")
    p.add_argument("--out-dir", type=Path, default=REPO_ROOT / "runs" / "validation_local")
    args = p.parse_args()

    study_dir = ensure_unprotected_output(args.out_dir, REPO_ROOT)
    tel_dir = study_dir / "telemetry"
    win_csv = tel_dir / "win_telemetry.csv"
    wsl_csv = tel_dir / "wsl_telemetry.csv"
    stop_file = study_dir / "STOP_TELEMETRY"
    local_protocol = study_dir / "protocol.json"
    manifest = study_dir / "binaries_manifest.json"

    # Refuse existing study outputs while permitting a sibling baseline/ folder
    # produced by run_baseline.py in the same study root.
    conflicts = find_study_conflicts(study_dir)
    if conflicts:
        raise SystemExit(
            "Refusing to overwrite existing validation study outputs:\n  "
            + "\n  ".join(conflicts)
            + "\nChoose a new --out-dir so existing telemetry, manifests, protocol files, and sessions are preserved."
        )

    tel_dir.mkdir(parents=True, exist_ok=True)
    stop_file.unlink(missing_ok=True)

    # Copy protocol into output directory so analyze_validation.py needs no manual copying
    if args.protocol.resolve() != local_protocol.resolve():
        shutil.copy2(args.protocol, local_protocol)

    prot = json.loads(local_protocol.read_text(encoding="utf-8"))

    p_win = subprocess.Popen(
        [
            "powershell", "-NoProfile", "-ExecutionPolicy", "Bypass",
            "-File", str(SCRIPT_DIR / "win_telemetry.ps1"),
            "-OutCsv", str(win_csv),
            "-StopFile", str(stop_file),
        ]
    )
    p_wsl = subprocess.Popen(
        [
            "wsl", "--exec", "python3", to_wsl(SCRIPT_DIR / "wsl_telemetry.py"),
            "--out-csv", to_wsl(wsl_csv),
            "--stop-file", to_wsl(stop_file),
            "--interval", "1.0",
        ]
    )

    try:
        time.sleep(5)
        subprocess.run(
            [
                "wsl", "--exec", "python3", to_wsl(SCRIPT_DIR / "run_validation_session.py"),
                "--mode", "build",
                "--manifest", to_wsl(manifest),
                "--protocol", to_wsl(local_protocol),
            ],
            check=True,
        )

        for idx, sname in enumerate(("session_a", "session_b")):
            if idx > 0:
                time.sleep(prot["cooldown_between_sessions_sec"])
            subprocess.run(
                [
                    "wsl", "--exec", "python3", to_wsl(SCRIPT_DIR / "run_validation_session.py"),
                    "--mode", "session",
                    "--manifest", to_wsl(manifest),
                    "--protocol", to_wsl(local_protocol),
                    "--session-name", sname,
                    "--out-dir", to_wsl(study_dir / sname),
                    "--seed", str(prot["sessions"][sname]["seed"]),
                    "--win-csv", to_wsl(win_csv),
                    "--wsl-csv", to_wsl(wsl_csv),
                    "--cpu", "0",
                ],
                check=True,
            )
        time.sleep(3)
    finally:
        try:
            stop_file.write_text("stop\n", encoding="utf-8")
            for proc in (p_win, p_wsl):
                try:
                    proc.wait(timeout=15)
                except subprocess.TimeoutExpired:
                    proc.terminate()
                    try:
                        proc.wait(timeout=5)
                    except subprocess.TimeoutExpired:
                        proc.kill()
                        proc.wait(timeout=5)
        finally:
            stop_file.unlink(missing_ok=True)


if __name__ == "__main__":
    main()
