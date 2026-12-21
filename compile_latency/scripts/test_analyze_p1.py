#!/usr/bin/env python3
"""Regression tests for compile_latency/scripts/analyze_p1.py."""
from __future__ import annotations

import csv
import json
import random
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

HERE = Path(__file__).resolve().parent
DATA_DIR = HERE.parent
sys.path.insert(0, str(HERE))
import analyze_p1 as ap  # noqa: E402


def write_csv(path: Path, fieldnames: list[str], rows: list[dict]) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    with path.open("w", newline="", encoding="utf-8") as f:
        w = csv.DictWriter(f, fieldnames=fieldnames, lineterminator="\r\n")
        w.writeheader()
        w.writerows(rows)


def make_synthetic_dataset(root: Path, label: str = "synthetic_test", source_commit: str = "abcdef1234567890") -> None:
    modes = [
        "rustc_debug_g",
        "rustc_debug_nog",
        "cargo_dev_cold",
        "cargo_dev_inc_body",
        "cargo_dev_inc_dep",
        "rattle_debug_cold",
        "rattle_inc_body",
        "rattle_inc_dep",
        "rattle_watch_body",
        "rattle_inc_noop_overhead",
    ]
    rows = []
    t_base = 1700000000000
    idx = 0
    for rep in range(4):
        for m in modes:
            t0 = t_base + idx * 5000
            t1 = t0 + 100
            if m == "rattle_debug_cold":
                wall_ns = (10 + rep) * 1_000_000
            elif m == "rustc_debug_g":
                wall_ns = (120 + rep * 10) * 1_000_000
            elif m == "rustc_debug_nog":
                wall_ns = (100 + rep * 8) * 1_000_000
            elif m == "cargo_dev_cold":
                wall_ns = (150 + rep * 10) * 1_000_000
            elif m == "rattle_inc_body":
                wall_ns = (20 + rep) * 1_000_000
            elif m == "rattle_inc_dep":
                wall_ns = (120 + rep) * 1_000_000
            elif m == "rattle_watch_body":
                wall_ns = (25 + rep) * 1_000_000
            else:
                wall_ns = (5 + rep) * 1_000_000
            fsync_ns = 2_000_000 if m in ("rattle_inc_body", "rattle_inc_dep", "rattle_watch_body") else 0
            e2b_ns = wall_ns + fsync_ns if m != "rattle_watch_body" else wall_ns
            rows.append({
                "start_epoch_ms": t0,
                "end_epoch_ms": t1,
                "outer_start_epoch_ms": t0 - 50,
                "outer_end_epoch_ms": t1 + 50,
                "tool": "rattle" if m.startswith("rattle") else "rust",
                "mode": m,
                "size": 1000,
                "layout": "single",
                "rep": rep,
                "is_warmup": 0,
                "cores": 1,
                "cpu_list": "0",
                "threads_cfg": "1",
                "rustc_cgu": "1",
                "wall_ns": wall_ns,
                "compiler_wall_ns": wall_ns,
                "fsync_ns": fsync_ns,
                "edit_to_bin_ns": e2b_ns,
                "timing_boundary": "test_boundary",
                "resource_scope": "test_scope",
                "user_s": "0.01",
                "sys_s": "0.01",
                "max_rss_kb": 10240,
                "exit_code": 0,
                "bin_sha256": "0" * 64,
                "run_check": "PASS",
                "expected_checksum": "abcd",
                "actual_checksum": "abcd",
                "actual_lines": 1014,
                "notes": "",
            })
            idx += 1

    env_meta = {
        "label": label,
        "timestamp_utc": "2026-01-01T00:00:00+00:00",
        "rustc_version": "rustc 1.99.0-synthetic",
        "cargo_version": "cargo 1.99.0-synthetic",
        "cpu_map": {"1": "0"},
        "sizes": [1000],
        "layouts": ["single"],
        "cores": [1],
        "reps": 4,
        "warmups": 0,
        "seed": 42,
        "modes": modes,
        "expected_total_rows": len(rows),
        "lock_info": {"lock_mode": "atomic_o_creat_excl"},
        "timing_boundaries": {"test": "synthetic"},
        "resource_accounting_limitations": {
            "wait4_rusage": "synthetic",
            "proc_pid_stat_plus_session_vmhwm": "synthetic",
            "wsl2": "synthetic",
        },
    }
    (root / "raw").mkdir(parents=True, exist_ok=True)
    (root / "raw" / "env_meta.json").write_text(json.dumps(env_meta, indent=2) + "\n", encoding="utf-8")
    write_csv(root / "raw" / "results.csv", list(rows[0].keys()), rows)

    # Telemetry: spike STRICTLY inside rep=0 rustc_debug_g, and spike ONLY in +/-1000ms halo for rep=1 rustc_debug_g
    win_rows = [
        {"epoch_ms": t_base + 50, "cpu_total_pct": 45.0, "cpu_perf_pct": 120.0, "proc_queue_len": 1, "avail_mem_mb": 10000},
        {"epoch_ms": t_base + 50000 + 500, "cpu_total_pct": 42.0, "cpu_perf_pct": 120.0, "proc_queue_len": 1, "avail_mem_mb": 10000},
        {"epoch_ms": t_base + 100000, "cpu_total_pct": 10.0, "cpu_perf_pct": 110.0, "proc_queue_len": 0, "avail_mem_mb": 10000},
    ]
    wsl_rows = [
        {"epoch_ms": t_base + 50, "wsl_cpu_total_pct": 5.0, "wsl_steal_pct": 0.0, "wsl_load1": 0.1, "wsl_mem_avail_mb": 15000},
    ]
    write_csv(root / "telemetry" / "run_win.csv", list(win_rows[0].keys()), win_rows)
    write_csv(root / "telemetry" / "run_wsl.csv", list(wsl_rows[0].keys()), wsl_rows)

    (root / "logs").mkdir(parents=True, exist_ok=True)
    (root / "logs" / "preflight.json").write_text(
        json.dumps({
            "agentlang_commit": source_commit,
            "power_scheme": "Synthetic Test Plan",
            "affinity_and_rattle_probe": ["rattle_sha256=" + "a" * 64],
        }, indent=2) + "\n",
        encoding="utf-8",
    )


class TestAnalyzeP1(unittest.TestCase):
    def test_classify_telemetry_join_distinguishes_strict_overlap_from_proximity(self):
        samples = [{"epoch_ms": 1000.0, "cpu": 40.0}]
        # Strictly inside [950, 1050] -> confirmed overlap
        r_strict = ap.classify_telemetry_join(samples, 950.0, 1050.0, "cpu")
        self.assertEqual(r_strict["category"], "confirmed_overlap_gt_30")
        self.assertTrue(r_strict["strict_flag"])
        self.assertTrue(r_strict["padded_flag"])

        # Only in +/-1000 ms halo around [1500, 1550] -> proximity only
        r_prox = ap.classify_telemetry_join(samples, 1500.0, 1550.0, "cpu")
        self.assertEqual(r_prox["category"], "proximity_only_gt_30")
        self.assertFalse(r_prox["strict_flag"])
        self.assertTrue(r_prox["padded_flag"])

        # Outside +/-1000 ms but within 5000 ms -> nearest_5s fallback
        r_near = ap.classify_telemetry_join(samples, 3000.0, 3050.0, "cpu")
        self.assertEqual(r_near["category"], "nearest_5s_gt_30")
        self.assertFalse(r_near["strict_flag"])
        self.assertTrue(r_near["padded_flag"])

        # Beyond 5000 ms -> gap
        r_gap = ap.classify_telemetry_join(samples, 10000.0, 10050.0, "cpu")
        self.assertEqual(r_gap["category"], "gap")
        self.assertFalse(r_gap["strict_flag"])
        self.assertFalse(r_gap["padded_flag"])

    def test_paired_bootstrap_preserves_rep_pairing(self):
        # Perfectly correlated pairs: ratio is 2.0 on every single rep
        num = {0: 20.0, 1: 40.0, 2: 200.0, 3: 400.0}
        den = {0: 10.0, 1: 20.0, 2: 100.0, 3: 200.0}
        pt, lo, hi, n = ap.boot_paired_ratio_of_medians_ci(num, den, random.Random(1), n_boot=500)
        self.assertEqual(n, 4)
        self.assertAlmostEqual(pt, 2.0)
        self.assertAlmostEqual(lo, 2.0)
        self.assertAlmostEqual(hi, 2.0)

    def test_metadata_driven_analysis_no_hardcoded_values(self):
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            make_synthetic_dataset(root, label="custom_run_xyz", source_commit="deadbeef01234567")
            csv_txt, analysis, md_txt = ap.analyze(root, n_boot=200, boot_seed=99)

            self.assertEqual(analysis["label"], "custom_run_xyz")
            self.assertEqual(analysis["source_commit"], "deadbeef01234567")
            self.assertEqual(analysis["power_scheme"], "Synthetic Test Plan")
            self.assertEqual(analysis["integrity"]["total_rows"], 40)
            self.assertIn("custom_run_xyz", md_txt)
            self.assertIn("deadbeef", md_txt)
            self.assertNotIn("371974f", md_txt)
            self.assertNotIn("\u2014", md_txt)
            self.assertNotIn("\u2014", csv_txt)

            # Confirm rep=0 rustc_debug_g is strict-overlap >30% and rep=1 rustc_debug_g is proximity-only >30%
            cats = analysis["telemetry_run_span"]["narrow_join_categories_measured"]
            self.assertEqual(cats.get("confirmed_overlap_gt_30"), 1)
            self.assertEqual(cats.get("proximity_only_gt_30"), 1)

            # Confirm dynamic rattle_inc_dep > 100 ms reporting
            dep_gt = analysis["incremental_thresholds"]["rattle_inc_dep_configs_median_gt_100ms"]
            self.assertEqual(len(dep_gt), 1)
            self.assertEqual(dep_gt[0]["size"], 1000)

    def test_rejects_missing_required_metadata_and_row_count_mismatch(self):
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            make_synthetic_dataset(root)
            meta_path = root / "raw" / "env_meta.json"
            meta = json.loads(meta_path.read_text(encoding="utf-8"))
            del meta["cpu_map"]
            meta_path.write_text(json.dumps(meta), encoding="utf-8")
            with self.assertRaises(ValueError):
                ap.analyze(root, n_boot=50)

        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            make_synthetic_dataset(root)
            meta_path = root / "raw" / "env_meta.json"
            meta = json.loads(meta_path.read_text(encoding="utf-8"))
            meta["expected_total_rows"] = 999
            meta_path.write_text(json.dumps(meta), encoding="utf-8")
            with self.assertRaises(ValueError):
                ap.analyze(root, n_boot=50)

    def test_refuses_overwrite_without_update_flag(self):
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            make_synthetic_dataset(root)
            proc = subprocess.run(
                [sys.executable, str(HERE / "analyze_p1.py"), "--data-dir", str(root), "--out-dir", str(root), "--n-boot", "50"],
                stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True,
            )
            self.assertNotEqual(proc.returncode, 0)
            self.assertIn("Refusing to overwrite", proc.stderr)
            self.assertFalse((root / "analysis.json").exists())

    def test_check_reads_canonical_raw_layout(self):
        proc = subprocess.run(
            [sys.executable, str(HERE / "analyze_p1.py"), "--data-dir", str(DATA_DIR), "--check"],
            stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True,
        )
        self.assertEqual(proc.returncode, 0, msg=proc.stderr + proc.stdout)
        self.assertIn("0 mismatches", proc.stdout)


if __name__ == "__main__":
    unittest.main()
