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
    def test_classify_telemetry_join_distinguishes_observed_low_high_and_unknown(self):
        high = [{"epoch_ms": 1000.0, "cpu": 40.0}]
        low = [{"epoch_ms": 1000.0, "cpu": 18.0}]

        # Strictly inside [950, 1050] with cpu > 30 -> observed_high_gt_30
        r_high = ap.classify_telemetry_join(high, 950.0, 1050.0, "cpu")
        self.assertEqual(r_high["load_state"], "observed_high_gt_30")
        self.assertEqual(r_high["category"], "observed_high_strict_overlap")
        self.assertTrue(r_high["strict_flag"])
        self.assertTrue(r_high["padded_flag"])

        # Strictly inside [950, 1050] with cpu <= 30 -> observed_low_le_30
        r_low = ap.classify_telemetry_join(low, 950.0, 1050.0, "cpu")
        self.assertEqual(r_low["load_state"], "observed_low_le_30")
        self.assertEqual(r_low["category"], "observed_low_strict_overlap")
        self.assertFalse(r_low["strict_flag"])
        self.assertFalse(r_low["padded_flag"])

        # Only in +/-1000 ms halo (even when <= 30%) -> unknown_no_internal_sample (never clean!)
        r_prox_low = ap.classify_telemetry_join(low, 1500.0, 1550.0, "cpu")
        self.assertEqual(r_prox_low["load_state"], "unknown_no_internal_sample")
        self.assertEqual(r_prox_low["category"], "unknown_internal_padded_le_30")
        self.assertFalse(r_prox_low["strict_flag"])
        self.assertFalse(r_prox_low["padded_flag"])

        # Only in +/-1000 ms halo with cpu > 30 -> unknown internal, proximity flagged
        r_prox_hi = ap.classify_telemetry_join(high, 1500.0, 1550.0, "cpu")
        self.assertEqual(r_prox_hi["load_state"], "unknown_no_internal_sample")
        self.assertEqual(r_prox_hi["category"], "unknown_internal_proximity_gt_30")
        self.assertFalse(r_prox_hi["strict_flag"])
        self.assertTrue(r_prox_hi["padded_flag"])

        # Outside +/-1000 ms but within 5000 ms -> unknown internal, nearest_5s fallback
        r_near = ap.classify_telemetry_join(high, 3000.0, 3050.0, "cpu")
        self.assertEqual(r_near["load_state"], "unknown_no_internal_sample")
        self.assertEqual(r_near["category"], "unknown_internal_nearest_5s_gt_30")
        self.assertFalse(r_near["strict_flag"])
        self.assertTrue(r_near["padded_flag"])

        # Beyond 5000 ms -> unknown internal, gap
        r_gap = ap.classify_telemetry_join(high, 10000.0, 10050.0, "cpu")
        self.assertEqual(r_gap["load_state"], "unknown_no_internal_sample")
        self.assertEqual(r_gap["category"], "unknown_internal_gap")
        self.assertFalse(r_gap["strict_flag"])
        self.assertFalse(r_gap["padded_flag"])

    def test_observed_low_only_is_descriptive_only_without_ci_or_verdict(self):
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            make_synthetic_dataset(root)
            _, analysis, md_txt = ap.analyze(root, n_boot=100, boot_seed=7)

            # In synthetic fixture: rep=0 rustc_debug_g has observed_high (cpu=45),
            # rep=1 has unknown internal (cpu=42 in +/-1000ms halo), rep=2 has observed_low (cpu=10),
            # rep=3 has unknown internal. rattle_debug_cold has 0 observed_low rows.
            eh_o1 = analysis["telemetry_sensitivity_excluding_confirmed_high_o1"][0]
            ol_o1 = analysis["telemetry_sensitivity_observed_low_only_o1"][0]
            ol_o2 = analysis["telemetry_sensitivity_observed_low_only_o2"][0]

            self.assertEqual(eh_o1["n_rust_unknown_retained"], 2)
            self.assertEqual(eh_o1["n_rattle_unknown_retained"], 4)
            self.assertEqual(eh_o1["n_rust_retained"], 3)

            self.assertEqual(ol_o1["n_rust_observed_low"], 1)
            self.assertEqual(ol_o1["n_rattle_observed_low"], 0)
            self.assertFalse(ol_o1["point_estimate_available"])
            self.assertIsNone(ol_o1["ratio_observed_low"])
            self.assertEqual(ol_o1["reporting_scope"], "descriptive_only_no_ci_or_verdict")
            self.assertNotIn("ci95_observed_low", ol_o1)
            self.assertNotIn("verdict_observed_low", ol_o1)

            self.assertEqual(ol_o2["n_observed_low"], 0)
            self.assertFalse(ol_o2["point_estimate_available"])
            self.assertIsNone(ol_o2["median_observed_low_ms"])
            self.assertEqual(ol_o2["reporting_scope"], "descriptive_only_no_ci_or_verdict")
            self.assertNotIn("ci95_observed_low", ol_o2)
            self.assertNotIn("verdict_observed_low", ol_o2)
            self.assertIn("unknown_no_internal_sample", md_txt)
            self.assertIn("no CI/verdict", md_txt)

    def test_fresh_run_roundtrip_without_telemetry_and_no_reference_substitution(self):
        with tempfile.TemporaryDirectory() as td:
            root = Path(td) / "local_run"
            out_dir = Path(td) / "local_analysis"
            make_synthetic_dataset(root, label="fresh_local_no_tel", source_commit="1111222233334444")
            # Remove telemetry directory completely to simulate a run without telemetry capture
            for p in (root / "telemetry").glob("*"):
                p.unlink()
            (root / "telemetry").rmdir()

            # Write summary.json just as run_p1.py writes into raw/
            (root / "raw" / "summary.json").write_text(
                json.dumps({"label": "fresh_local_no_tel", "summary": []}) + "\n", encoding="utf-8"
            )

            proc = subprocess.run(
                [
                    sys.executable, str(HERE / "analyze_p1.py"),
                    "--data-dir", str(root),
                    "--out-dir", str(out_dir),
                    "--n-boot", "80",
                ],
                stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True,
            )
            self.assertEqual(proc.returncode, 0, msg=proc.stderr + proc.stdout)
            analysis = json.loads((out_dir / "analysis.json").read_text(encoding="utf-8"))
            self.assertFalse(analysis["telemetry_available"])
            self.assertEqual(analysis["telemetry_run_span"]["status"], "unavailable")
            self.assertIsNone(analysis["telemetry_sensitivity_padded_o1"])
            self.assertIsNone(analysis["telemetry_sensitivity_excluding_confirmed_high_o1"])
            self.assertIsNone(analysis["telemetry_sensitivity_observed_low_only_o1"])
            md = (out_dir / "ANALYSIS.md").read_text(encoding="utf-8")
            self.assertIn("unavailable", md)
            self.assertIn("Reference telemetry is never substituted", md)
            self.assertNotIn("1619.7", md)  # Never substitutes reference run duration

            # Re-running without --update refuses to overwrite existing output files
            proc_ow = subprocess.run(
                [
                    sys.executable, str(HERE / "analyze_p1.py"),
                    "--data-dir", str(root),
                    "--out-dir", str(out_dir),
                    "--n-boot", "80",
                ],
                stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True,
            )
            self.assertNotEqual(proc_ow.returncode, 0)
            self.assertIn("Refusing to overwrite existing output file", proc_ow.stderr)

            # --require-telemetry fails when telemetry is absent
            proc_req = subprocess.run(
                [
                    sys.executable, str(HERE / "analyze_p1.py"),
                    "--data-dir", str(root),
                    "--out-dir", str(Path(td) / "should_not_exist"),
                    "--require-telemetry",
                ],
                stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True,
            )
            self.assertNotEqual(proc_req.returncode, 0)
            self.assertIn("Required telemetry files not found", proc_req.stderr)

    def test_rejects_incomplete_and_malformed_telemetry(self):
        # 1. Partial telemetry (only run_win.csv present)
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            make_synthetic_dataset(root)
            (root / "telemetry" / "run_wsl.csv").unlink()
            with self.assertRaisesRegex(ValueError, "Incomplete telemetry"):
                ap.analyze(root, n_boot=50)

        # 2. Empty telemetry file (header only)
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            make_synthetic_dataset(root)
            (root / "telemetry" / "run_win.csv").write_text(
                "epoch_ms,cpu_total_pct,cpu_perf_pct,proc_queue_len,avail_mem_mb\n",
                encoding="utf-8",
            )
            with self.assertRaisesRegex(ValueError, "zero data rows"):
                ap.analyze(root, n_boot=50)

        # 3. Malformed / non-finite metric cell
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            make_synthetic_dataset(root)
            p = root / "telemetry" / "run_win.csv"
            txt = p.read_text(encoding="utf-8").replace("45.0", "NaN", 1)
            p.write_text(txt, encoding="utf-8")
            with self.assertRaisesRegex(ValueError, "non-finite"):
                ap.analyze(root, n_boot=50)

    def test_enforces_integrity_before_analysis(self):
        def mutate_csv(root: Path, fn):
            p = root / "raw" / "results.csv"
            with p.open(encoding="utf-8") as f:
                rdr = csv.DictReader(f)
                fields = list(rdr.fieldnames)
                rows = list(rdr)
            fn(rows)
            write_csv(p, fields, rows)

        cases = [
            ("non-zero exit_code", lambda rs: rs[0].__setitem__("exit_code", "1"), "exit_code"),
            ("failed run_check", lambda rs: rs[0].__setitem__("run_check", "FAIL"), "run_check"),
            ("missing checksum", lambda rs: rs[0].__setitem__("actual_checksum", ""), "missing checksum"),
            ("mismatched checksum", lambda rs: rs[0].__setitem__("actual_checksum", "dead"), "checksum mismatch"),
            ("wrong cpu_list", lambda rs: rs[0].__setitem__("cpu_list", "9"), "CPU mapping mismatch"),
            ("zero wall_ns", lambda rs: rs[0].__setitem__("wall_ns", "0"), "Invalid timing"),
            ("negative fsync_ns", lambda rs: rs[0].__setitem__("fsync_ns", "-1"), "Invalid negative timing"),
            ("e2b < fsync", lambda rs: rs[0].__setitem__("fsync_ns", "999999999999"), "Inconsistent timing"),
            ("unexpected mode", lambda rs: rs[0].__setitem__("mode", "bogus_mode"), "Unexpected mode"),
            ("wrong rep id", lambda rs: rs[0].__setitem__("rep", "9"), "Invalid measured rep IDs"),
            ("bad epoch order", lambda rs: rs[0].__setitem__("start_epoch_ms", str(int(rs[0]["end_epoch_ms"]) + 10)), "Invalid epoch window"),
        ]
        for label, mutator, regex in cases:
            with self.subTest(case=label):
                with tempfile.TemporaryDirectory() as td:
                    root = Path(td)
                    make_synthetic_dataset(root)
                    mutate_csv(root, mutator)
                    with self.assertRaisesRegex(ValueError, regex):
                        ap.analyze(root, n_boot=50)

        # Incomplete configuration (drop one row, update expected_total_rows doesn't match matrix)
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            make_synthetic_dataset(root)
            meta_path = root / "raw" / "env_meta.json"
            meta = json.loads(meta_path.read_text(encoding="utf-8"))
            meta["expected_total_rows"] = meta["expected_total_rows"] - 1
            meta_path.write_text(json.dumps(meta), encoding="utf-8")
            with self.assertRaisesRegex(ValueError, "does not match matrix total"):
                ap.analyze(root, n_boot=50)

    def test_unrounded_borderline_verdict_distinguished_from_rounding(self):
        # Unrounded upper bound 9.999545 is strictly < 10.0 (not_met), though 2dp/3dp round to 10.00/10.000
        self.assertEqual(ap.verdict_o1(9.232485, 9.999545), "not_met")
        self.assertEqual(ap.verdict_o1(round(9.232485, 2), round(9.999545, 2)), "inconclusive")
        self.assertEqual(ap.verdict_o1(round(9.232485, 3), round(9.999545, 3)), "inconclusive")

    def test_terminology_does_not_claim_padding_or_independence_preregistered(self):
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            make_synthetic_dataset(root)
            _, analysis, md_txt = ap.analyze(root, n_boot=100, boot_seed=7)
            lower_md = md_txt.lower()
            self.assertNotIn("preregistered +/-1000", lower_md)
            self.assertNotIn("preregistered padded", lower_md)
            self.assertNotIn("preregistered independent", lower_md)
            self.assertIn("does not explicitly prescribe", lower_md)
            self.assertIn("analysis choices", lower_md)
            self.assertIn("protocol_note", analysis["bootstrap"])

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

            # Confirm rep=0 rustc_debug_g is observed_high, rep=1 is unknown (proximity >30%),
            # rep=2 is observed_low (cpu=10 at t_base+100000), remaining 37 are unknown.
            states = analysis["telemetry_run_span"]["narrow_load_states_measured"]
            self.assertEqual(states.get("observed_high_gt_30"), 1)
            self.assertEqual(states.get("observed_low_le_30"), 1)
            self.assertEqual(states.get("unknown_no_internal_sample"), 38)
            cats = analysis["telemetry_run_span"]["narrow_join_categories_measured"]
            self.assertEqual(cats.get("observed_high_strict_overlap"), 1)
            self.assertEqual(cats.get("observed_low_strict_overlap"), 1)
            self.assertEqual(cats.get("unknown_internal_proximity_gt_30"), 1)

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
