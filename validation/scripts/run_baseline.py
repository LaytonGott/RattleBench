#!/usr/bin/env python3
"""Capture a non-disruptive host Windows + WSL2 baseline telemetry window.

Writes outputs under runs/validation_local/baseline/ by default so committed
validation/ data is never overwritten accidentally. Does not record process
names, usernames, or hostnames.
"""
import argparse
import csv
import json
import statistics
import subprocess
import sys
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


def pct(vals, p):
    s = sorted(vals)
    if not s:
        return None
    k = (len(s) - 1) * p
    f = int(k)
    c = min(f + 1, len(s) - 1)
    return s[f] * (c - k) + s[c] * (k - f)


def summarize_csv(path: Path, cols):
    rows = list(csv.DictReader(path.open(encoding="utf-8-sig")))
    out = {"n_samples": len(rows)}
    for col in cols:
        vals = []
        for r in rows:
            try:
                vals.append(float(r[col]))
            except (ValueError, KeyError, TypeError):
                pass
        if vals:
            out[col] = {
                "n": len(vals),
                "min": round(min(vals), 3),
                "median": round(pct(vals, 0.5), 3),
                "mean": round(statistics.mean(vals), 3),
                "stdev": round(statistics.stdev(vals), 3) if len(vals) > 1 else 0.0,
                "p75": round(pct(vals, 0.75), 3),
                "p90": round(pct(vals, 0.90), 3),
                "p95": round(pct(vals, 0.95), 3),
                "max": round(max(vals), 3),
            }
    return out


def main():
    p = argparse.ArgumentParser()
    p.add_argument("--duration", type=int, default=60)
    p.add_argument("--out-dir", type=Path, default=REPO_ROOT / "runs" / "validation_local" / "baseline")
    args = p.parse_args()

    out_dir = ensure_unprotected_output(args.out_dir, REPO_ROOT)
    if out_dir.exists() and not out_dir.is_dir():
        raise SystemExit(
            f"Baseline output path exists and is not a directory: {out_dir}. "
            f"Choose a new directory so existing data is preserved."
        )
    baseline_outputs = ("win_telemetry.csv", "wsl_telemetry.csv", "baseline_summary.json")
    existing = [name for name in baseline_outputs if (out_dir / name).exists()]
    if existing or (out_dir.exists() and any(out_dir.iterdir())):
        raise SystemExit(
            f"Baseline output directory is not empty or contains existing outputs: {out_dir}. "
            f"Choose a new directory so existing baseline data is preserved."
        )
    out_dir.mkdir(parents=True, exist_ok=True)
    win_csv = out_dir / "win_telemetry.csv"
    wsl_csv = out_dir / "wsl_telemetry.csv"

    p_win = subprocess.Popen(
        [
            "powershell", "-NoProfile", "-ExecutionPolicy", "Bypass",
            "-File", str(SCRIPT_DIR / "win_telemetry.ps1"),
            "-OutCsv", str(win_csv),
            "-DurationSec", str(args.duration),
        ]
    )
    p_wsl = subprocess.Popen(
        [
            "wsl", "--exec", "python3", to_wsl(SCRIPT_DIR / "wsl_telemetry.py"),
            "--out-csv", to_wsl(wsl_csv),
            "--duration", str(args.duration),
            "--interval", "1.0",
        ]
    )
    p_win.wait()
    p_wsl.wait()

    summary = {
        "duration_sec": args.duration,
        "windows": summarize_csv(win_csv, [
            "cpu_total_pct", "cpu_interrupt_pct", "cpu_dpc_pct",
            "cpu_perf_pct", "cpu_base_freq_mhz", "ctx_switches_sec",
            "proc_queue_len", "avail_mem_mb",
        ]),
        "wsl2": summarize_csv(wsl_csv, [
            "wsl_cpu_total_pct", "wsl_cpu0_pct", "wsl_iowait_pct", "wsl_steal_pct",
            "wsl_ctxt_per_s", "wsl_intr_per_s", "wsl_procs_running", "wsl_load1", "wsl_mem_avail_mb",
        ]),
    }
    (out_dir / "baseline_summary.json").write_text(json.dumps(summary, indent=2) + "\n", encoding="utf-8")
    print(json.dumps(summary, indent=2))


if __name__ == "__main__":
    main()
