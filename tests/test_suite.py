#!/usr/bin/env python3
"""Lightweight regression tests for RattleBench stats, validation, and reference data.

Uses only the Python standard library so it runs anywhere with zero setup:
    python3 -m unittest discover -s tests -v
"""
import csv
import json
import math
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(REPO_ROOT))
sys.path.insert(0, str(REPO_ROOT / "tests"))

import analyze  # noqa: E402
import validate  # noqa: E402


def _write_test_ppm(path: Path, width: int, height: int, pixels: bytes, magic: bytes = b"P6"):
    header = magic + f"\n{width} {height}\n255\n".encode("ascii")
    path.write_bytes(header + pixels)


class TestStatistics(unittest.TestCase):
    def test_percentile_exact_and_interpolated(self):
        vals = [10.0, 20.0, 30.0, 40.0, 50.0]
        self.assertEqual(analyze.percentile(vals, 0.0), 10.0)
        self.assertEqual(analyze.percentile(vals, 0.5), 30.0)
        self.assertEqual(analyze.percentile(vals, 1.0), 50.0)
        self.assertEqual(analyze.percentile(vals, 0.25), 20.0)
        self.assertAlmostEqual(analyze.percentile([1.0, 2.0, 3.0, 4.0], 0.5), 2.5)
        self.assertEqual(analyze.percentile([], 0.5), 0.0)

    def test_bootstrap_median_ci_deterministic_and_bounded(self):
        vals = [100.0, 101.0, 102.0, 103.0, 104.0, 105.0, 106.0]
        lo1, hi1 = analyze.bootstrap_median_ci(vals, n_boot=500, seed=7)
        lo2, hi2 = analyze.bootstrap_median_ci(vals, n_boot=500, seed=7)
        self.assertEqual((lo1, hi1), (lo2, hi2))
        self.assertGreaterEqual(lo1, min(vals))
        self.assertLessEqual(hi1, max(vals))
        self.assertLessEqual(lo1, 103.0)
        self.assertGreaterEqual(hi1, 103.0)

    def test_paired_bootstrap_ratio_self_is_exact_one(self):
        series = {i: 50.0 + i * 2.5 for i in range(15)}
        lo, hi = analyze.paired_bootstrap_ratio_ci(series, series, n_boot=500, seed=99)
        self.assertAlmostEqual(lo, 1.0, places=12)
        self.assertAlmostEqual(hi, 1.0, places=12)

    def test_paired_bootstrap_cancels_common_drift(self):
        # Identical 1.10x ratio across reps despite huge shared drift (10x range!)
        base = {i: 100.0 + (400.0 if i in (2, 3) else i * 3.0) for i in range(15)}
        scaled = {i: v * 1.10 for i, v in base.items()}
        lo, hi = analyze.paired_bootstrap_ratio_ci(scaled, base, n_boot=500, seed=11)
        self.assertAlmostEqual(lo, 1.10, places=12)
        self.assertAlmostEqual(hi, 1.10, places=12)

    def test_paired_bootstrap_ratio_missing_overlap(self):
        lo, hi = analyze.paired_bootstrap_ratio_ci({0: 1.0}, {1: 2.0})
        self.assertIsNone(lo)
        self.assertIsNone(hi)

    def test_paired_bootstrap_geomean_known_value(self):
        # Ratios: 0.5x on workload A, 2.0x on workload B -> exact geomean 1.0x
        ref = {i: 100.0 + i for i in range(10)}
        a = {i: v * 0.5 for i, v in ref.items()}
        b = {i: v * 2.0 for i, v in ref.items()}
        pt, lo, hi = analyze.paired_bootstrap_geomean_ci([(a, ref), (b, ref)], n_boot=500, seed=5)
        self.assertAlmostEqual(pt, 1.0, places=12)
        self.assertAlmostEqual(lo, 1.0, places=12)
        self.assertAlmostEqual(hi, 1.0, places=12)

        # Constant 1.25x across all workloads -> exact geomean 1.25x
        c = {i: v * 1.25 for i, v in ref.items()}
        pt2, lo2, hi2 = analyze.paired_bootstrap_geomean_ci([(c, ref), (c, ref)], n_boot=500, seed=5)
        self.assertAlmostEqual(pt2, 1.25, places=12)
        self.assertAlmostEqual(lo2, 1.25, places=12)
        self.assertAlmostEqual(hi2, 1.25, places=12)

    def test_paired_bootstrap_geomean_resamples_workloads_independently(self):
        # Anti-correlated across workloads at the same rep index:
        # shared-index resampling cancels perfectly to exact 1.0x, whereas
        # workload-stratified resampling preserves true cross-workload variance.
        den = {i: 100.0 for i in range(12)}
        num_a = {i: (80.0 if i < 6 else 125.0) for i in range(12)}
        num_b = {i: (125.0 if i < 6 else 80.0) for i in range(12)}
        pt, lo, hi = analyze.paired_bootstrap_geomean_ci([(num_a, den), (num_b, den)], n_boot=1000, seed=17)
        self.assertAlmostEqual(pt, 1.025, places=6)
        self.assertLess(lo, 0.90)
        self.assertGreater(hi, 1.15)

    def test_render_hero_consumes_canonical_full_precision_summary(self):
        hero_src = (REPO_ROOT / "scripts" / "render_hero.py").read_text(encoding="utf-8")
        self.assertIn("geomean_time_vs_rust_full", hero_src)
        self.assertIn("geomean_time_vs_rust_ci95_full", hero_src)
        self.assertIn("100.0 / hi", hero_src)
        self.assertIn("100.0 / lo", hero_src)
        self.assertNotIn("paired_bootstrap", hero_src)
        self.assertNotIn("runs.csv", hero_src)
        self.assertNotIn("concepts/", hero_src)
        self.assertTrue((REPO_ROOT / "charts" / "performance_index.svg").exists())
        self.assertTrue((REPO_ROOT / "charts" / "performance_index.png").exists())
        self.assertFalse((REPO_ROOT / "visualize.py").exists())
        self.assertFalse((REPO_ROOT / "charts" / "01_runtime_normalized.png").exists())

        # Verify summary.json carries full-precision fields matching rounded ones
        summary = json.loads((REPO_ROOT / "results" / "summary.json").read_text(encoding="utf-8"))
        for lang, rounded in summary["geomean_time_vs_rust"].items():
            self.assertAlmostEqual(round(summary["geomean_time_vs_rust_full"][lang], 4), rounded, places=4)
            r_ci = summary["geomean_time_vs_rust_ci95"][lang]
            f_ci = summary["geomean_time_vs_rust_ci95_full"][lang]
            self.assertEqual([round(f_ci[0], 4), round(f_ci[1], 4)], r_ci)

        # Verify recorded FMA audit artifact matches documented counts
        fma = json.loads((REPO_ROOT / "validation" / "fma_audit.json").read_text(encoding="utf-8"))
        rt = fma["workloads"]["02_raytracer"]
        self.assertEqual(rt["02_raytracer_rattle_o3"]["total_fma_instructions"], 166)
        self.assertEqual(rt["02_raytracer_rattle_o3_wp"]["total_fma_instructions"], 157)
        self.assertEqual(rt["02_raytracer_cpp"]["total_fma_instructions"], 106)
        self.assertEqual(rt["02_raytracer_go"]["total_fma_instructions"], 83)
        self.assertEqual(rt["02_raytracer_rust"]["total_fma_instructions"], 0)
        self.assertEqual(rt["02_raytracer_cpp_nofma"]["total_fma_instructions"], 0)


class TestValidation(unittest.TestCase):
    def test_validate_exact_passes_and_rejects_mismatch(self):
        good = {
            "rust": {"CHECKSUM": "abcd1234:1"},
            "rattle_o3": {"CHECKSUM": "abcd1234:1"},
            "cpp": {"CHECKSUM": "abcd1234:1"},
        }
        ok, rep = validate.validate_exact(good, ref_lang="rust")
        self.assertTrue(ok)
        self.assertTrue(all(v["ok"] for v in rep.values()))

        bad = dict(good)
        bad["rattle_o3"] = {"CHECKSUM": "deadbeef:1"}
        ok_bad, rep_bad = validate.validate_exact(bad, ref_lang="rust")
        self.assertFalse(ok_bad)
        self.assertFalse(rep_bad["rattle_o3"]["ok"])
        self.assertTrue(rep_bad["rust"]["ok"])

    def test_validate_matmul_accepts_tiny_fma_error_and_rejects_bad_values(self):
        ref_trace = "-27.771895894131"
        ref_frob = "50516025.715065680444"
        good = {
            "cpp_nofma": {"TRACE": ref_trace, "FROB_SQ": ref_frob},
            "cpp": {"TRACE": ref_trace, "FROB_SQ": "50516025.715065661621"},  # ~3.7e-16 rel err
            "rust": {"TRACE": ref_trace, "FROB_SQ": ref_frob},
        }
        ok, rep = validate.validate_matmul(good, ref_lang="cpp_nofma")
        self.assertTrue(ok)
        self.assertTrue(rep["rust"]["exact_str_match"])
        self.assertFalse(rep["cpp"]["exact_str_match"])
        self.assertLess(rep["cpp"]["frob_rel_err"], 1e-11)

        bad_trace = dict(good)
        bad_trace["rattle_o3"] = {"TRACE": "-27.771800000000", "FROB_SQ": ref_frob}
        ok_t, rep_t = validate.validate_matmul(bad_trace, ref_lang="cpp_nofma")
        self.assertFalse(ok_t)
        self.assertFalse(rep_t["rattle_o3"]["ok"])

        bad_frob = dict(good)
        bad_frob["go"] = {"TRACE": ref_trace, "FROB_SQ": "50516099.0"}
        ok_f, rep_f = validate.validate_matmul(bad_frob, ref_lang="cpp_nofma")
        self.assertFalse(ok_f)
        self.assertFalse(rep_f["go"]["ok"])

    def test_ppm_compare_exact_and_rejects_corrupt_or_changed(self):
        with tempfile.TemporaryDirectory() as td:
            d = Path(td)
            p1 = d / "ref.ppm"
            p2 = d / "same.ppm"
            p3 = d / "diff.ppm"
            p4 = d / "bad_magic.ppm"
            p5 = d / "wrong_size.ppm"

            px = bytes([10, 20, 30, 40, 50, 60, 70, 80, 90, 100, 110, 120])
            px_diff = bytearray(px)
            px_diff[5] = 63  # +3 diff on one channel

            _write_test_ppm(p1, 2, 2, px)
            _write_test_ppm(p2, 2, 2, px)
            _write_test_ppm(p3, 2, 2, bytes(px_diff))
            _write_test_ppm(p4, 2, 2, px, magic=b"P3")
            _write_test_ppm(p5, 2, 2, px[:6])

            same = validate.compare_ppm(p1, p2)
            self.assertTrue(same["exact_match"])
            self.assertEqual(same["max_abs_diff"], 0)

            diff = validate.compare_ppm(p1, p3)
            self.assertFalse(diff["exact_match"])
            self.assertEqual(diff["max_abs_diff"], 3)
            self.assertEqual(diff["differing_channels"], 1)

            with self.assertRaises(ValueError):
                validate.parse_ppm(p4)
            with self.assertRaises(ValueError):
                validate.parse_ppm(p5)


class TestReferenceDataIntegrity(unittest.TestCase):
    def test_summary_matches_raw_runs_geomean_and_ratios(self):
        results_dir = REPO_ROOT / "results"
        with (results_dir / "raw" / "runs.csv").open(encoding="utf-8") as f:
            raw_runs = list(csv.DictReader(f))
        summary = json.loads((results_dir / "summary.json").read_text(encoding="utf-8"))

        # Check expected workload counts
        core = summary["workloads"]["core"]
        self.assertEqual(len(core), 6)
        self.assertEqual(summary["env"]["cpu_model"], "12th Gen Intel(R) Core(TM) i9-12900K")

        # Independently recompute medians, normalized ratios, and geomeans from raw CSV
        by_key = {}
        for r in raw_runs:
            if r["suite"] == "core" and r["phase"] == "measure":
                by_key.setdefault((r["workload"], r["lang"]), []).append(float(r["internal_ns"]) / 1e6)

        for lang in ["cpp", "rattle_o3", "rattle_o3_wp", "rust", "rust_oc", "go"]:
            ratios = []
            ratios_no_rt = []
            for wl in sorted(core.keys()):
                med_l = analyze.percentile(sorted(by_key[(wl, lang)]), 0.5)
                med_r = analyze.percentile(sorted(by_key[(wl, "rust")]), 0.5)
                self.assertAlmostEqual(core[wl][lang]["median_ms"], round(med_l, 3), places=3)
                ratio = med_l / med_r
                self.assertAlmostEqual(core[wl][lang]["vs_rust_ratio"], round(ratio, 4), places=2)
                ratios.append(ratio)
                if wl != "02_raytracer":
                    ratios_no_rt.append(ratio)

            gm = math.exp(sum(math.log(x) for x in ratios) / len(ratios))
            self.assertAlmostEqual(summary["geomean_time_vs_rust"][lang], round(gm, 4), places=3)
            gm_nort = math.exp(sum(math.log(x) for x in ratios_no_rt) / len(ratios_no_rt))
            self.assertAlmostEqual(
                summary["geomean_time_vs_rust_excluding_raytracer"][lang]["point"],
                round(gm_nort, 4),
                places=3,
            )

        # Rust baseline paired CI must be exactly [1.0, 1.0]
        self.assertEqual(summary["geomean_time_vs_rust_ci95"]["rust"], [1.0, 1.0])
        for wl in core:
            self.assertEqual(core[wl]["rust"]["vs_rust_ci95_lo"], 1.0)
            self.assertEqual(core[wl]["rust"]["vs_rust_ci95_hi"], 1.0)


class TestReferenceProtection(unittest.TestCase):
    def test_run_benchmarks_refuses_to_overwrite_reference_dir(self):
        proc = subprocess.run(
            [sys.executable, str(REPO_ROOT / "run_benchmarks.py"), "--output-dir", str(REPO_ROOT / "results")],
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            text=True,
        )
        self.assertNotEqual(proc.returncode, 0)
        self.assertIn("update-reference", proc.stderr)

    def test_analyze_refuses_overwrite_without_flag_and_check_passes(self):
        refuse = subprocess.run(
            [sys.executable, str(REPO_ROOT / "analyze.py")],
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            text=True,
        )
        self.assertNotEqual(refuse.returncode, 0)
        self.assertIn("update-reference", refuse.stderr)

        chk = subprocess.run(
            [sys.executable, str(REPO_ROOT / "analyze.py"), "--check"],
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            text=True,
        )
        self.assertEqual(chk.returncode, 0, msg=chk.stderr)


class TestThreeSessionValidation(unittest.TestCase):
    def test_validation_summaries_and_cross_session_report(self):
        val_dir = REPO_ROOT / "validation"
        protocol = json.loads((val_dir / "protocol.json").read_text(encoding="utf-8"))
        report = json.loads((val_dir / "comparison_report.json").read_text(encoding="utf-8"))
        bin_cmp = json.loads((val_dir / "binary_comparison.json").read_text(encoding="utf-8"))

        # Distinct seeds and full 2,160 measured rows across the 3 sessions
        seeds = {s: report["sessions"][s]["seed"] for s in ("reference", "session_a", "session_b")}
        self.assertEqual(seeds, {"reference": 20261219, "session_a": 20261220, "session_b": 20261221})
        self.assertEqual(len(set(seeds.values())), 3)
        for s in ("reference", "session_a", "session_b"):
            self.assertEqual(report["sessions"][s]["n_measured_rows"], 720)
            self.assertTrue(report["sessions"][s]["validation_all_ok"])

        # Protocol seed consistency
        for s in ("reference", "session_a", "session_b"):
            self.assertEqual(protocol["sessions"][s]["seed"], seeds[s])

        # Independently check core-6 geomean spans match per-session summary.json files
        session_dirs = {
            "reference": REPO_ROOT / "results",
            "session_a": val_dir / "session_a",
            "session_b": val_dir / "session_b",
        }
        summaries = {s: json.loads((d / "summary.json").read_text(encoding="utf-8")) for s, d in session_dirs.items()}
        for lang in ("cpp", "rust_oc", "rattle_o3", "rattle_o3_wp", "go"):
            vals = [summaries[s]["geomean_time_vs_rust"][lang] for s in ("reference", "session_a", "session_b")]
            swing = report["cross_session_comparison"]["core_6_geomean_swings"][lang]
            self.assertEqual(swing["reference"], vals[0])
            self.assertEqual(swing["session_a"], vals[1])
            self.assertEqual(swing["session_b"], vals[2])
            self.assertAlmostEqual(swing["span"], round(max(vals) - min(vals), 4), places=4)

        # Canonical bootstrap method and archive traceability
        self.assertEqual(report["bootstrap_method"], "workload_stratified_paired_bootstrap")
        arch_dir = REPO_ROOT / "archive" / "shared_index_bootstrap"
        for s, d in (
            ("reference", REPO_ROOT / "results"),
            ("session_a", val_dir / "session_a"),
            ("session_b", val_dir / "session_b"),
        ):
            arch_path = arch_dir / ("results" if s == "reference" else f"validation/{s}") / "summary.json"
            self.assertTrue(arch_path.exists())
            arch = json.loads(arch_path.read_text(encoding="utf-8"))
            curr = json.loads((d / "summary.json").read_text(encoding="utf-8"))
            self.assertEqual(arch["geomean_time_vs_rust"], curr["geomean_time_vs_rust"])
            self.assertEqual(arch["workloads"], curr["workloads"])

        # Block-resampling sensitivity analysis present with 5x3 blocks and zero geomean crossings
        for s in ("session_a", "session_b"):
            bs = report["block_bootstrap_sensitivity"][s]
            self.assertEqual(bs["n_blocks_per_workload"], 5)
            self.assertEqual(bs["block_size_reps"], 3)
            for key in ("core_6_geomean", "core_5_geomean_excl_raytracer"):
                for lang, d in bs[key].items():
                    rc = d["rep_ci95"]
                    bc = d["block_ci95"]
                    self.assertEqual(rc[0] <= 1.0 <= rc[1], bc[0] <= 1.0 <= bc[1], msg=f"{s} {key} {lang}")

        # Binary comparison accounts for all 49 binaries with zero logic diffs
        self.assertEqual(bin_cmp["total_compared"], 49)
        self.assertEqual(bin_cmp["total_matched"] + bin_cmp["total_mismatched"], 49)
        for tc, info in bin_cmp["toolchains"].items():
            self.assertEqual(info["text_other_diff"], 0, msg=f"Unexpected .text diff in {tc}")

        # Sanitization: hostnames redacted and no process dump included
        for s in ("session_a", "session_b"):
            env = json.loads((val_dir / s / "raw" / "env.json").read_text(encoding="utf-8"))
            self.assertEqual(env["hostname"], "redacted")
            self.assertNotIn("binaries_manifest", env.get("runner_args", {}))
        self.assertFalse((val_dir / "baseline" / "top_processes_snapshot.json").exists())

    def test_validation_read_only_check_scripts_pass(self):
        for s in ("session_a", "session_b"):
            proc = subprocess.run(
                [sys.executable, str(REPO_ROOT / "analyze.py"), "--results-dir", str(REPO_ROOT / "validation" / s), "--check"],
                stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True,
            )
            self.assertEqual(proc.returncode, 0, msg=proc.stderr)
        vproc = subprocess.run(
            [sys.executable, str(REPO_ROOT / "validation" / "scripts" / "analyze_validation.py"), "--check"],
            stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True,
        )
        self.assertEqual(vproc.returncode, 0, msg=vproc.stderr)

    def test_balanced_latin_block_orders_are_deterministic_and_balanced(self):
        sys.path.insert(0, str(REPO_ROOT / "validation" / "scripts"))
        import run_validation_session as rvs  # noqa: E402

        langs = ["cpp", "rust", "rust_oc", "go", "rattle_o3", "rattle_o3_wp"]
        o1 = rvs.make_balanced_orders(langs, 15, seed=20261220)
        o2 = rvs.make_balanced_orders(langs, 15, seed=20261220)
        self.assertEqual(o1, o2)
        self.assertEqual(len(o1), 15)
        for slot in range(len(langs)):
            counts = {l: sum(1 for row in o1 if row[slot] == l) for l in langs}
            self.assertLessEqual(max(counts.values()) - min(counts.values()), 1)


def _write_synthetic_run(
    base_dir: Path,
    *,
    reps: int = 1,
    warmups: int = 0,
    include_extras: bool = False,
    drop_row: bool = False,
    dup_row: bool = False,
    val_ok: bool = True,
    consistent: bool = True,
    sorted_flag_ok: bool = True,
    pixel_exact: bool = True,
    seed: int = 20261219,
):
    raw = base_dir / "raw"
    raw.mkdir(parents=True, exist_ok=True)
    core_wls = ["01_matmul", "02_raytracer", "03_intsort", "04_hashmap", "05_textproc", "06_imageproc"]
    langs = ["cpp", "rust", "rust_oc", "go", "rattle_o3", "rattle_o3_wp"]
    runs = []
    compiles = []
    sizes = []
    val = {}
    for w in core_wls:
        wl_langs = langs + (["cpp_nofma"] if w in ("01_matmul", "02_raytracer") else [])
        for l in wl_langs:
            compiles.append({"suite": "core", "workload": w, "lang": l, "rep": 0, "compile_ns": 1000000, "compile_ms": 1.0})
            sizes.append({"suite": "core", "workload": w, "lang": l, "raw_bytes": 10000, "stripped_bytes": 8000, "link_mode": "static", "file_info": "ELF"})
            for r in range(warmups):
                runs.append({
                    "suite": "core", "workload": w, "lang": l, "phase": "warmup", "rep": r, "order_idx": -1,
                    "internal_ns": 10000000, "wall_ns": 11000000, "peak_rss_kb": 4096,
                    "user_s": 0.01, "sys_s": 0.0, "minflt": 10, "majflt": 0,
                    "throughput": 10.0, "throughput_unit": "ops/s", "checksum": "1.000000:2.000000",
                })
            for r in range(reps):
                runs.append({
                    "suite": "core", "workload": w, "lang": l, "phase": "measure", "rep": r, "order_idx": 0,
                    "internal_ns": 10000000, "wall_ns": 11000000, "peak_rss_kb": 4096,
                    "user_s": 0.01, "sys_s": 0.0, "minflt": 10, "majflt": 0,
                    "throughput": 10.0, "throughput_unit": "ops/s", "checksum": "1.000000:2.000000",
                })
        details = {l: {"ok": True} for l in wl_langs} if w == "01_matmul" else {}
        entry = {"ok": val_ok, "all_reps_consistent": consistent, "inconsistencies": {}, "details": details}
        if w == "03_intsort":
            entry["sorted_flag_ok"] = sorted_flag_ok
        val[w] = entry
    if include_extras:
        for l in ("rust", "rattle_o3"):
            compiles.append({"suite": "extra_stdlib", "workload": "extra_hashmap_siphash", "lang": l, "rep": 0, "compile_ns": 1000000, "compile_ms": 1.0})
            sizes.append({"suite": "extra_stdlib", "workload": "extra_hashmap_siphash", "lang": l, "raw_bytes": 10000, "stripped_bytes": 8000, "link_mode": "static", "file_info": "ELF"})
            for r in range(reps):
                runs.append({
                    "suite": "extra_stdlib", "workload": "extra_hashmap_siphash", "lang": l, "phase": "measure", "rep": r, "order_idx": 0,
                    "internal_ns": 10000000, "wall_ns": 11000000, "peak_rss_kb": 4096,
                    "user_s": 0.01, "sys_s": 0.0, "minflt": 10, "majflt": 0,
                    "throughput": 10.0, "throughput_unit": "Mops/s", "checksum": "1.000000:2.000000",
                })
        val["extra_hashmap_siphash"] = {"ok": True, "all_reps_consistent": True, "inconsistencies": {}, "details": {}}
    if not pixel_exact:
        val["02_raytracer_pixels"] = {"rust": {"exact_match": True, "max_abs_diff": 0}, "go": {"exact_match": False, "max_abs_diff": 1}}
    if drop_row:
        runs.pop()
    if dup_row:
        runs.append(dict(runs[-1]))

    def wcsv(p: Path, rows):
        with p.open("w", newline="", encoding="utf-8") as f:
            wr = csv.DictWriter(f, fieldnames=list(rows[0].keys()))
            wr.writeheader()
            wr.writerows(rows)

    wcsv(raw / "runs.csv", runs)
    wcsv(raw / "compile_times.csv", compiles)
    wcsv(raw / "binary_sizes.csv", sizes)
    (raw / "validation.json").write_text(json.dumps(val, indent=2) + "\n", encoding="utf-8")
    env = {"timestamp_utc": "2026-12-20T00:00:00Z", "hostname": "redacted", "rss_floor_kb": 1024, "runner_args": {"reps": reps, "warmups": warmups, "seed": seed}}
    (raw / "env.json").write_text(json.dumps(env, indent=2) + "\n", encoding="utf-8")


class TestReleaseReviewFixes(unittest.TestCase):
    def test_sentinels_preserved_and_missing_compiler_exits_nonzero(self):
        import os

        with tempfile.TemporaryDirectory() as td:
            fake_home = Path(td) / "home"
            sentinels = [
                fake_home / "rattlebench-run" / "sentinel.txt",
                fake_home / "rattlebench-val" / "sentinel.txt",
                fake_home / ".local" / "go" / "sentinel.txt",
            ]
            for s in sentinels:
                s.parent.mkdir(parents=True, exist_ok=True)
                s.write_text("do-not-delete\n", encoding="utf-8")

            env = os.environ.copy()
            env["HOME"] = str(fake_home)
            env["USERPROFILE"] = str(fake_home)
            env["PATH"] = ""  # guarantees missing compiler

            for attempt in (1, 2):
                out_dir = Path(td) / f"run_{attempt}"
                proc = subprocess.run(
                    [sys.executable, str(REPO_ROOT / "run_benchmarks.py"), "--reps", "1", "--warmups", "0", "--compile-reps", "1", "--output-dir", str(out_dir)],
                    env=env, stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True,
                )
                self.assertNotEqual(proc.returncode, 0)
                self.assertFalse((out_dir / "summary.json").exists())
                for s in sentinels:
                    self.assertTrue(s.exists(), msg=f"Sentinel deleted on attempt {attempt}: {s}")
                    self.assertEqual(s.read_text(encoding="utf-8"), "do-not-delete\n")

            # Existing staging dir must be refused
            existing_stage = Path(td) / "existing_stage"
            existing_stage.mkdir()
            (existing_stage / "keep.txt").write_text("keep\n", encoding="utf-8")
            refuse = subprocess.run(
                [sys.executable, str(REPO_ROOT / "run_benchmarks.py"), "--staging-dir", str(existing_stage), "--output-dir", str(Path(td) / "out_x")],
                env=env, stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True,
            )
            self.assertNotEqual(refuse.returncode, 0)
            self.assertTrue((existing_stage / "keep.txt").exists())

    def test_analyze_rejects_invalid_and_accepts_valid_minimal_and_no_extras(self):
        with tempfile.TemporaryDirectory() as td:
            d_ok1 = Path(td) / "valid_1rep_no_extras"
            _write_synthetic_run(d_ok1, reps=1, warmups=0, include_extras=False)
            p1 = subprocess.run([sys.executable, str(REPO_ROOT / "analyze.py"), "--results-dir", str(d_ok1)], stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True)
            self.assertEqual(p1.returncode, 0, msg=p1.stderr)
            self.assertTrue((d_ok1 / "summary.json").exists())

            for label, kw in (
                ("missing_row", {"reps": 2, "drop_row": True}),
                ("dup_row", {"reps": 2, "dup_row": True}),
                ("val_fail", {"val_ok": False}),
                ("wrong_warmup", {"warmups": 1, "consistent": False}),
                ("sorted_false", {"sorted_flag_ok": False}),
                ("altered_pixel", {"pixel_exact": False}),
            ):
                d_bad = Path(td) / label
                _write_synthetic_run(d_bad, **kw)
                pb = subprocess.run([sys.executable, str(REPO_ROOT / "analyze.py"), "--results-dir", str(d_bad)], stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True)
                self.assertNotEqual(pb.returncode, 0, msg=f"analyze.py should reject {label}")
                self.assertFalse((d_bad / "summary.json").exists())

    def test_matmul_all_runs_and_sorted_flag_and_pixels_validators(self):
        # Early matrix error that passes on the last rep must still fail
        all_kv = {
            "cpp_nofma": [{"TRACE": "10.0", "FROB_SQ": "100.0"}, {"TRACE": "10.0", "FROB_SQ": "100.0"}],
            "rust": [{"TRACE": "10.5", "FROB_SQ": "100.0"}, {"TRACE": "10.0", "FROB_SQ": "100.0"}],
        }
        ok, _ = validate.validate_matmul_all_runs(all_kv, ref_lang="cpp_nofma")
        self.assertFalse(ok)

        # False sorted flag across ALL variants must fail even though checksums agree
        bad_sort = {
            "rust": [{"SORTED_OK": "0", "CHECKSUM": "deadbeef:0"}],
            "rattle_o3": [{"SORTED_OK": "0", "CHECKSUM": "deadbeef:0"}],
        }
        sok, sfail = validate.validate_sorted_flag(bad_sort)
        self.assertFalse(sok)
        self.assertEqual(len(sfail), 2)

        # One altered pixel must fail
        pok, pbad = validate.validate_pixels_exact({"rust": {"exact_match": True, "max_abs_diff": 0}, "cpp": {"exact_match": False, "max_abs_diff": 1}})
        self.assertFalse(pok)
        self.assertIn("cpp", pbad)

    def test_protected_trees_blocked_across_writers(self):
        for tree in ("results", "archive", "validation"):
            target = str(REPO_ROOT / tree)
            p_rb = subprocess.run([sys.executable, str(REPO_ROOT / "run_benchmarks.py"), "--output-dir", target], stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True)
            self.assertNotEqual(p_rb.returncode, 0, msg=f"run_benchmarks allowed {tree}")
            p_az = subprocess.run([sys.executable, str(REPO_ROOT / "analyze.py"), "--results-dir", target], stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True)
            self.assertNotEqual(p_az.returncode, 0, msg=f"analyze allowed {tree}")
            p_bl = subprocess.run([sys.executable, str(REPO_ROOT / "validation" / "scripts" / "run_baseline.py"), "--out-dir", target], stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True)
            self.assertNotEqual(p_bl.returncode, 0, msg=f"run_baseline allowed {tree}")
            p_or = subprocess.run([sys.executable, str(REPO_ROOT / "validation" / "scripts" / "orchestrate_validation.py"), "--out-dir", target], stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True)
            self.assertNotEqual(p_or.returncode, 0, msg=f"orchestrate_validation allowed {tree}")

    def test_analyze_validation_reads_fresh_layout_directly(self):
        with tempfile.TemporaryDirectory() as td:
            vdir = Path(td) / "fresh_val"
            (vdir / "telemetry").mkdir(parents=True)
            (vdir / "protocol.json").write_text((REPO_ROOT / "validation" / "protocol.json").read_text(encoding="utf-8"), encoding="utf-8")
            # Copy minimal valid telemetry + real session_a/session_b into fresh layout (no manual fixups)
            import shutil

            shutil.copy2(REPO_ROOT / "validation" / "telemetry" / "win_telemetry.csv", vdir / "telemetry" / "win_telemetry.csv")
            shutil.copy2(REPO_ROOT / "validation" / "telemetry" / "wsl_telemetry.csv", vdir / "telemetry" / "wsl_telemetry.csv")
            shutil.copytree(REPO_ROOT / "validation" / "session_a", vdir / "session_a")
            shutil.copytree(REPO_ROOT / "validation" / "session_b", vdir / "session_b")
            proc = subprocess.run(
                [sys.executable, str(REPO_ROOT / "validation" / "scripts" / "analyze_validation.py"), "--validation-dir", str(vdir)],
                stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True,
            )
            self.assertEqual(proc.returncode, 0, msg=proc.stderr)
            self.assertTrue((vdir / "comparison_report.json").exists())

    def test_analyze_schema_v2_rejects_missing_required_fields(self):
        with tempfile.TemporaryDirectory() as td:
            def make_v2(name: str, mutate_val=None, mutate_env=None, include_extras: bool = True):
                d = Path(td) / name
                _write_synthetic_run(d, reps=1, warmups=0, include_extras=include_extras)
                raw = d / "raw"
                val = json.loads((raw / "validation.json").read_text(encoding="utf-8"))
                env = json.loads((raw / "env.json").read_text(encoding="utf-8"))
                val["schema_version"] = 2
                env["validation_schema_version"] = 2
                val["02_raytracer_pixels"] = {
                    l: {"exact_match": True, "max_abs_diff": 0}
                    for l in ("cpp", "cpp_nofma", "rust", "rust_oc", "go", "rattle_o3", "rattle_o3_wp")
                }
                val["06_imageproc_pixels"] = {
                    l: {"exact_match": True, "max_abs_diff": 0}
                    for l in ("cpp", "rust", "rust_oc", "go", "rattle_o3", "rattle_o3_wp")
                }
                if include_extras:
                    # Include extra_sort_stdlib in runs, compiles, sizes, and validation
                    with (raw / "runs.csv").open("a", newline="", encoding="utf-8") as f:
                        wr = csv.writer(f)
                        for l in ("cpp", "rust", "go", "rattle_o3"):
                            wr.writerow([
                                "extra_stdlib", "extra_sort_stdlib", l, "measure", 0, 0,
                                10000000, 11000000, 4096, 0.01, 0.0, 10, 0, 10.0, "ops/s", "1.000000:2.000000",
                            ])
                    with (raw / "compile_times.csv").open("a", newline="", encoding="utf-8") as f:
                        wr = csv.writer(f)
                        for l in ("cpp", "rust", "go", "rattle_o3"):
                            wr.writerow(["extra_stdlib", "extra_sort_stdlib", l, 0, 1000000, 1.0])
                    with (raw / "binary_sizes.csv").open("a", newline="", encoding="utf-8") as f:
                        wr = csv.writer(f)
                        for l in ("cpp", "rust", "go", "rattle_o3"):
                            wr.writerow(["extra_stdlib", "extra_sort_stdlib", l, 10000, 8000, "static", "ELF"])
                    val["extra_sort_stdlib"] = {
                        "ok": True, "all_reps_consistent": True, "inconsistencies": {}, "details": {},
                        "sorted_flag_ok": True,
                    }
                if mutate_val:
                    mutate_val(val)
                if mutate_env:
                    mutate_env(env)
                (raw / "validation.json").write_text(json.dumps(val, indent=2) + "\n", encoding="utf-8")
                (raw / "env.json").write_text(json.dumps(env, indent=2) + "\n", encoding="utf-8")
                return d

            # Valid v2 run must pass
            d_ok = make_v2("v2_ok")
            p_ok = subprocess.run([sys.executable, str(REPO_ROOT / "analyze.py"), "--results-dir", str(d_ok)], stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True)
            self.assertEqual(p_ok.returncode, 0, msg=p_ok.stderr)

            cases = [
                ("missing_intsort_flag", lambda v: v["03_intsort"].pop("sorted_flag_ok"), None),
                ("missing_extra_sort_flag", lambda v: v["extra_sort_stdlib"].pop("sorted_flag_ok"), None),
                ("missing_extra_entry", lambda v: v.pop("extra_hashmap_siphash"), None),
                ("missing_rt_pixels", lambda v: v.pop("02_raytracer_pixels"), None),
                ("missing_ip_pixels", lambda v: v.pop("06_imageproc_pixels"), None),
                ("missing_rt_pixel_lang", lambda v: v["02_raytracer_pixels"].pop("go"), None),
                ("missing_ok_field", lambda v: v["04_hashmap"].pop("ok"), None),
                ("missing_consistency_field", lambda v: v["05_textproc"].pop("all_reps_consistent"), None),
                ("missing_matmul_detail_lang", lambda v: v["01_matmul"]["details"].pop("rattle_o3"), None),
                # Even if schema_version is stripped, platform/wrapper_link_mode keeps strict mode active
                (
                    "stripped_schema_but_new_env",
                    lambda v: (v.pop("schema_version"), v["03_intsort"].pop("sorted_flag_ok")),
                    lambda e: (e.pop("validation_schema_version"), e.__setitem__("platform", "WSL2")),
                ),
            ]
            for label, mv, me in cases:
                d_bad = make_v2(label, mutate_val=mv, mutate_env=me)
                pb = subprocess.run([sys.executable, str(REPO_ROOT / "analyze.py"), "--results-dir", str(d_bad)], stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True)
                self.assertNotEqual(pb.returncode, 0, msg=f"analyze.py v2 should reject {label}")
                self.assertFalse((d_bad / "summary.json").exists())

            # Validation session v2 intentionally omits pixel dumps, but still enforces sorted_flag_ok
            d_vs_ok = make_v2(
                "v2_vs_ok",
                mutate_val=lambda v: (v.pop("02_raytracer_pixels"), v.pop("06_imageproc_pixels")),
                mutate_env=lambda e: e["runner_args"].__setitem__("validation_session", "session_a"),
            )
            p_vs_ok = subprocess.run([sys.executable, str(REPO_ROOT / "analyze.py"), "--results-dir", str(d_vs_ok)], stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True)
            self.assertEqual(p_vs_ok.returncode, 0, msg=p_vs_ok.stderr)

            d_vs_bad = make_v2(
                "v2_vs_bad",
                mutate_val=lambda v: (v.pop("02_raytracer_pixels"), v.pop("06_imageproc_pixels"), v["03_intsort"].pop("sorted_flag_ok")),
                mutate_env=lambda e: e["runner_args"].__setitem__("validation_session", "session_a"),
            )
            p_vs_bad = subprocess.run([sys.executable, str(REPO_ROOT / "analyze.py"), "--results-dir", str(d_vs_bad)], stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True)
            self.assertNotEqual(p_vs_bad.returncode, 0, msg="validation session v2 must still require sorted_flag_ok")

            # Valid v2 --skip-extras run must still pass
            d_skip = make_v2("v2_skip_extras", include_extras=False)
            p_skip = subprocess.run([sys.executable, str(REPO_ROOT / "analyze.py"), "--results-dir", str(d_skip)], stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True)
            self.assertEqual(p_skip.returncode, 0, msg=p_skip.stderr)

            # Local siphash_followup.json attribution must reference the local run, not results/
            sip_local = json.loads((d_ok / "siphash_followup.json").read_text(encoding="utf-8"))
            self.assertEqual(sip_local["source"], "v2_ok/raw/runs.csv (extra_hashmap_siphash, interleaved)")

    def test_analyze_rejects_missing_workload_missing_nofma_and_incomplete_warmups(self):
        with tempfile.TemporaryDirectory() as td:
            # 1. Entirely missing core workload (06_imageproc)
            d_miss_wl = Path(td) / "miss_wl"
            _write_synthetic_run(d_miss_wl, reps=1, warmups=0)
            rpath = d_miss_wl / "raw" / "runs.csv"
            with rpath.open(encoding="utf-8") as f:
                rows = list(csv.DictReader(f))
            kept = [r for r in rows if r["workload"] != "06_imageproc"]
            with rpath.open("w", newline="", encoding="utf-8") as f:
                wr = csv.DictWriter(f, fieldnames=list(kept[0].keys()))
                wr.writeheader()
                wr.writerows(kept)
            p1 = subprocess.run([sys.executable, str(REPO_ROOT / "analyze.py"), "--results-dir", str(d_miss_wl)], stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True)
            self.assertNotEqual(p1.returncode, 0)
            self.assertIn("06_imageproc", p1.stderr)

            # 2. Missing required cpp_nofma variant on 02_raytracer
            d_miss_v = Path(td) / "miss_nofma"
            _write_synthetic_run(d_miss_v, reps=1, warmups=0)
            rpath = d_miss_v / "raw" / "runs.csv"
            with rpath.open(encoding="utf-8") as f:
                rows = list(csv.DictReader(f))
            kept = [r for r in rows if not (r["workload"] == "02_raytracer" and r["lang"] == "cpp_nofma")]
            with rpath.open("w", newline="", encoding="utf-8") as f:
                wr = csv.DictWriter(f, fieldnames=list(kept[0].keys()))
                wr.writeheader()
                wr.writerows(kept)
            p2 = subprocess.run([sys.executable, str(REPO_ROOT / "analyze.py"), "--results-dir", str(d_miss_v)], stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True)
            self.assertNotEqual(p2.returncode, 0)
            self.assertIn("cpp_nofma", p2.stderr)

            # 3. Incomplete warmup IDs (expected 2, dropped warmup rep 1 on one variant)
            d_bad_warm = Path(td) / "bad_warmup"
            _write_synthetic_run(d_bad_warm, reps=1, warmups=2)
            rpath = d_bad_warm / "raw" / "runs.csv"
            with rpath.open(encoding="utf-8") as f:
                rows = list(csv.DictReader(f))
            kept = [r for r in rows if not (r["workload"] == "01_matmul" and r["lang"] == "rust" and r["phase"] == "warmup" and r["rep"] == "1")]
            with rpath.open("w", newline="", encoding="utf-8") as f:
                wr = csv.DictWriter(f, fieldnames=list(kept[0].keys()))
                wr.writeheader()
                wr.writerows(kept)
            p3 = subprocess.run([sys.executable, str(REPO_ROOT / "analyze.py"), "--results-dir", str(d_bad_warm)], stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True)
            self.assertNotEqual(p3.returncode, 0)
            self.assertIn("warmup", p3.stderr.lower())

            # 4. Missing SORTED_OK key must fail even when CHECKSUM ends in ':1'
            sok, sfail = validate.validate_sorted_flag(
                {"rust": [{"CHECKSUM": "abcd:1"}]},
                {"rust": [{"SORTED_OK": "1", "CHECKSUM": "abcd:1"}]},
            )
            self.assertFalse(sok)
            self.assertEqual(len(sfail), 1)
            sok_w, sfail_w = validate.validate_sorted_flag(
                {"rust": [{"SORTED_OK": "1", "CHECKSUM": "abcd:1"}]},
                {"rust": [{"CHECKSUM": "abcd:1"}]},
            )
            self.assertFalse(sok_w)
            self.assertEqual(len(sfail_w), 1)

    def test_filtered_geomeans_use_matched_repetition_ids(self):
        sys.path.insert(0, str(REPO_ROOT / "validation" / "scripts"))
        import analyze_validation as av  # noqa: E402

        # Unmatched outlier reps (rep 99 in num, rep 88 in den) must be excluded from point AND CI
        num = {0: 100.0, 1: 100.0, 2: 100.0, 99: 10000.0}
        den = {0: 100.0, 1: 100.0, 2: 100.0, 88: 1.0}
        pt, lo, hi = analyze.paired_bootstrap_geomean_ci([(num, den)], n_boot=200, seed=1)
        self.assertAlmostEqual(pt, 1.0, places=12)
        self.assertAlmostEqual(lo, 1.0, places=12)
        self.assertAlmostEqual(hi, 1.0, places=12)

        # Same invariant for block bootstrap geomean (rep 99 in block 1 excluded if unmatched)
        r2b = {0: 0, 1: 0, 2: 0, 99: 1, 88: 1}
        bpt, blo, bhi = av.block_bootstrap_geomean_ci([(num, den)], [r2b], n_boot=200, seed=1)
        self.assertAlmostEqual(bpt, 1.0, places=12)
        self.assertAlmostEqual(blo, 1.0, places=12)
        self.assertAlmostEqual(bhi, 1.0, places=12)

        # Verify committed comparison_report.json matches independent matched telemetry-stable values
        rep = json.loads((REPO_ROOT / "validation" / "comparison_report.json").read_text(encoding="utf-8"))
        sa = rep["sensitivity_analyses"]["session_a"]["rep_telemetry_stable"]["core_6_geomean"]["rattle_o3"]
        sb = rep["sensitivity_analyses"]["session_b"]["rep_telemetry_stable"]["core_6_geomean"]["rattle_o3"]
        self.assertEqual(sa["geomean"], 0.9975)
        self.assertEqual(sb["geomean"], 0.9965)

    def test_validation_output_collisions_and_protected_diag_paths(self):
        sys.path.insert(0, str(REPO_ROOT / "validation" / "scripts"))
        import orchestrate_validation as ov  # noqa: E402

        with tempfile.TemporaryDirectory() as td:
            # run_baseline refuses non-empty out-dir and preserves sentinel
            bdir = Path(td) / "baseline"
            bdir.mkdir()
            bsent = bdir / "baseline_summary.json"
            bsent.write_text('{"sentinel": true}\n', encoding="utf-8")
            pb = subprocess.run(
                [sys.executable, str(REPO_ROOT / "validation" / "scripts" / "run_baseline.py"), "--out-dir", str(bdir), "--duration", "1"],
                stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True,
            )
            self.assertNotEqual(pb.returncode, 0)
            self.assertEqual(bsent.read_text(encoding="utf-8"), '{"sentinel": true}\n')

            # orchestrate_validation accepts a study root containing ONLY baseline/
            s_ok = Path(td) / "study_with_baseline_only"
            (s_ok / "baseline").mkdir(parents=True)
            (s_ok / "baseline" / "baseline_summary.json").write_text("{}\n", encoding="utf-8")
            self.assertEqual(ov.find_study_conflicts(s_ok), [])

            # orchestrate_validation refuses existing protocol, manifest, telemetry, stop file, or sessions
            for rel in (
                "protocol.json",
                "binaries_manifest.json",
                "STOP_TELEMETRY",
                "telemetry/win_telemetry.csv",
                "session_a/summary.json",
                "session_b/summary.json",
            ):
                s_bad = Path(td) / ("bad_" + rel.replace("/", "_").replace(".", "_"))
                target = s_bad / rel
                target.parent.mkdir(parents=True, exist_ok=True)
                target.write_text("keep-me\n", encoding="utf-8")
                po = subprocess.run(
                    [sys.executable, str(REPO_ROOT / "validation" / "scripts" / "orchestrate_validation.py"), "--out-dir", str(s_bad)],
                    stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True,
                )
                self.assertNotEqual(po.returncode, 0, msg=f"orchestrate_validation allowed existing {rel}")
                self.assertEqual(target.read_text(encoding="utf-8"), "keep-me\n")

        # Explicit --staging-dir and diagnostic --out-json cannot target protected trees
        for tree in ("results", "archive", "validation"):
            stage_bad = str(REPO_ROOT / tree / "should_not_exist_stage")
            p_rb = subprocess.run([sys.executable, str(REPO_ROOT / "run_benchmarks.py"), "--staging-dir", stage_bad], stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True)
            self.assertNotEqual(p_rb.returncode, 0)
            p_rvs = subprocess.run(
                [sys.executable, str(REPO_ROOT / "validation" / "scripts" / "run_validation_session.py"), "--mode", "build", "--manifest", str(Path(tempfile.gettempdir()) / "unused_m.json"), "--staging-dir", stage_bad],
                stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True,
            )
            self.assertNotEqual(p_rvs.returncode, 0)
            json_bad = str(REPO_ROOT / tree / "should_not_exist.json")
            p_fma = subprocess.run([sys.executable, str(REPO_ROOT / "scripts" / "audit_fma.py"), "--out-json", json_bad], stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True)
            self.assertNotEqual(p_fma.returncode, 0)
            p_cmp = subprocess.run([sys.executable, str(REPO_ROOT / "validation" / "scripts" / "compare_binaries.py"), "--out-json", json_bad], stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True)
            self.assertNotEqual(p_cmp.returncode, 0)

    def test_siphash_source_attribution_uses_promoted_dir(self):
        import os

        with tempfile.TemporaryDirectory() as td:
            out_dir = Path(td) / "custom_run"
            stage_out = Path(td) / ".custom_run.stage_xyz123"
            _write_synthetic_run(stage_out, reps=1, warmups=0, include_extras=True)
            p_az = subprocess.run(
                [sys.executable, str(REPO_ROOT / "analyze.py"), "--results-dir", str(stage_out), "--source-dir", str(out_dir)],
                stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True,
            )
            self.assertEqual(p_az.returncode, 0, msg=p_az.stderr)
            os.replace(stage_out, out_dir)
            sip = json.loads((out_dir / "siphash_followup.json").read_text(encoding="utf-8"))
            self.assertNotIn(".stage_", sip["source"])
            self.assertEqual(sip["source"], "custom_run/raw/runs.csv (extra_hashmap_siphash, interleaved)")
            p_chk = subprocess.run(
                [sys.executable, str(REPO_ROOT / "analyze.py"), "--results-dir", str(out_dir), "--check"],
                stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True,
            )
            self.assertEqual(p_chk.returncode, 0, msg=p_chk.stderr)

            # Inside-repo promoted path emits repo-relative attribution
            stage_rel = Path(td) / ".local_rel.stage_abc"
            _write_synthetic_run(stage_rel, reps=1, warmups=0, include_extras=True)
            fake_promoted = REPO_ROOT / "runs" / "mock_promoted_test"
            p_rel = subprocess.run(
                [sys.executable, str(REPO_ROOT / "analyze.py"), "--results-dir", str(stage_rel), "--source-dir", str(fake_promoted)],
                stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True,
            )
            self.assertEqual(p_rel.returncode, 0, msg=p_rel.stderr)
            sip_rel = json.loads((stage_rel / "siphash_followup.json").read_text(encoding="utf-8"))
            self.assertEqual(sip_rel["source"], "runs/mock_promoted_test/raw/runs.csv (extra_hashmap_siphash, interleaved)")

        self.assertIn('"--source-dir"', (REPO_ROOT / "run_benchmarks.py").read_text(encoding="utf-8"))
        self.assertIn('"--source-dir"', (REPO_ROOT / "validation" / "scripts" / "run_validation_session.py").read_text(encoding="utf-8"))

    def test_filtered_core_geomean_reports_insufficient_coverage(self):
        sys.path.insert(0, str(REPO_ROOT / "validation" / "scripts"))
        import analyze_validation as av  # noqa: E402

        with tempfile.TemporaryDirectory() as td:
            d = Path(td) / "syn"
            _write_synthetic_run(d, reps=2, warmups=0)
            with (d / "raw" / "runs.csv").open(encoding="utf-8") as f:
                rows = list(csv.DictReader(f))
            # Drop 06_imageproc entirely from filtered rows
            reduced = [r for r in rows if r["workload"] != "06_imageproc"]
            g6 = av.compute_core_geomeans(reduced)
            self.assertEqual(g6["rattle_o3"]["status"], "insufficient_coverage")
            self.assertIsNone(g6["rattle_o3"]["geomean"])
            self.assertIsNone(g6["rattle_o3"]["ci_low"])
            self.assertIsNone(g6["rattle_o3"]["ci_high"])
            self.assertEqual(g6["rattle_o3"]["n_wls"], 5)
            self.assertEqual(g6["rattle_o3"]["expected_wls"], 6)
            self.assertEqual(g6["rattle_o3"]["missing_workloads"], ["06_imageproc"])

            g5 = av.compute_core_geomeans(reduced, exclude_wls=("02_raytracer",))
            self.assertEqual(g5["rattle_o3"]["status"], "insufficient_coverage")
            self.assertIsNone(g5["rattle_o3"]["geomean"])
            self.assertEqual(g5["rattle_o3"]["n_wls"], 4)
            self.assertEqual(g5["rattle_o3"]["expected_wls"], 5)
            self.assertEqual(g5["rattle_o3"]["missing_workloads"], ["06_imageproc"])

            # Disjoint repetition IDs (rep 0 only in rust, rep 1 only in rattle_o3) -> insufficient_coverage
            disjoint = [
                r for r in rows
                if not (r["workload"] == "06_imageproc" and r["lang"] == "rattle_o3" and r["rep"] == "0")
                and not (r["workload"] == "06_imageproc" and r["lang"] == "rust" and r["rep"] == "1")
            ]
            gd = av.compute_core_geomeans(disjoint)
            self.assertEqual(gd["rattle_o3"]["status"], "insufficient_coverage")
            self.assertEqual(gd["rattle_o3"]["missing_workloads"], ["06_imageproc"])
            self.assertIsNone(gd["rattle_o3"]["geomean"])

            # block_bootstrap_geomean_ci returns (None, None, None) on empty in-block overlap
            bpt, blo, bhi = av.block_bootstrap_geomean_ci([({0: 100.0}, {1: 100.0})], [{0: 0, 1: 0}])
            self.assertEqual((bpt, blo, bhi), (None, None, None))

    def test_compare_binaries_path_only_equal_supports_unique_staging_dirs(self):
        sys.path.insert(0, str(REPO_ROOT / "validation" / "scripts"))
        import compare_binaries as cb  # noqa: E402

        ref_s = Path("/tmp/rattlebench_run_abc123")
        val_s = Path("/tmp/rattlebench_val_xyz789")
        a = b"prefix /tmp/rattlebench_run_abc123/workloads/01_matmul/main.rs suffix"
        b = b"prefix /tmp/rattlebench_val_xyz789/workloads/01_matmul/main.rs suffix"
        c = b"prefix /tmp/rattlebench_val_xyz789/workloads/01_matmul/diff.rs suffix"
        self.assertTrue(cb._path_only_equal(a, b, ref_s, val_s))
        self.assertFalse(cb._path_only_equal(a, c, ref_s, val_s))
        # Legacy staging names still work
        self.assertTrue(
            cb._path_only_equal(
                b"rattlebench-run/x",
                b"rattlebench-val/x",
                Path("/home/user/rattlebench-run"),
                Path("/home/user/rattlebench-val"),
            )
        )


class TestReproAuditFixes(unittest.TestCase):
    def test_file_as_output_dir_refused_cleanly(self):
        with tempfile.TemporaryDirectory() as td:
            f_out = Path(td) / "existing_file.txt"
            f_out.write_text("do-not-clobber\n", encoding="utf-8")

            p_rb = subprocess.run(
                [sys.executable, str(REPO_ROOT / "run_benchmarks.py"), "--output-dir", str(f_out)],
                stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True,
            )
            self.assertNotEqual(p_rb.returncode, 0)
            self.assertNotIn("Traceback", p_rb.stderr)
            self.assertIn("not a directory", p_rb.stderr.lower())
            self.assertEqual(f_out.read_text(encoding="utf-8"), "do-not-clobber\n")

            p_bl = subprocess.run(
                [sys.executable, str(REPO_ROOT / "validation" / "scripts" / "run_baseline.py"), "--out-dir", str(f_out)],
                stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True,
            )
            self.assertNotEqual(p_bl.returncode, 0)
            self.assertNotIn("Traceback", p_bl.stderr)
            self.assertIn("not a directory", p_bl.stderr.lower())
            self.assertEqual(f_out.read_text(encoding="utf-8"), "do-not-clobber\n")

            m_path = Path(td) / "unused_manifest.json"
            m_path.write_text("{}", encoding="utf-8")
            p_vs = subprocess.run(
                [
                    sys.executable, str(REPO_ROOT / "validation" / "scripts" / "run_validation_session.py"),
                    "--mode", "session", "--manifest", str(m_path), "--out-dir", str(f_out),
                ],
                stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True,
            )
            self.assertNotEqual(p_vs.returncode, 0)
            self.assertNotIn("Traceback", p_vs.stderr)
            self.assertIn("not a directory", p_vs.stderr.lower())
            self.assertEqual(f_out.read_text(encoding="utf-8"), "do-not-clobber\n")

    def test_analyze_rejects_nonfinite_and_incomplete_metadata(self):
        def _read_csv(p: Path):
            with p.open(encoding="utf-8") as f:
                return list(csv.DictReader(f))

        def _write_csv(p: Path, rows):
            with p.open("w", newline="", encoding="utf-8") as f:
                wr = csv.DictWriter(f, fieldnames=list(rows[0].keys()))
                wr.writeheader()
                wr.writerows(rows)

        with tempfile.TemporaryDirectory() as td:
            # 1. NaN / inf / negative metrics in runs.csv
            for label, field, bad_val in (
                ("nan_throughput", "throughput", "NaN"),
                ("inf_throughput", "throughput", "inf"),
                ("nan_rss", "peak_rss_kb", "NaN"),
                ("neg_rss", "peak_rss_kb", "-1"),
                ("nan_minflt", "minflt", "NaN"),
            ):
                d = Path(td) / label
                _write_synthetic_run(d, reps=2, warmups=0)
                rows = _read_csv(d / "raw" / "runs.csv")
                rows[0][field] = bad_val
                _write_csv(d / "raw" / "runs.csv", rows)
                p = subprocess.run(
                    [sys.executable, str(REPO_ROOT / "analyze.py"), "--results-dir", str(d)],
                    stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True,
                )
                self.assertNotEqual(p.returncode, 0, msg=f"analyze.py should reject {label}")
                self.assertNotIn("Traceback", p.stderr)
                self.assertFalse((d / "summary.json").exists())

            # 2. NaN compile_ms in compile_times.csv
            d_cm = Path(td) / "nan_compile_ms"
            _write_synthetic_run(d_cm, reps=2, warmups=0)
            crows = _read_csv(d_cm / "raw" / "compile_times.csv")
            crows[0]["compile_ms"] = "NaN"
            _write_csv(d_cm / "raw" / "compile_times.csv", crows)
            p_cm = subprocess.run(
                [sys.executable, str(REPO_ROOT / "analyze.py"), "--results-dir", str(d_cm)],
                stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True,
            )
            self.assertNotEqual(p_cm.returncode, 0)
            self.assertNotIn("Traceback", p_cm.stderr)

            # 3. Missing compile_times.csv and binary_sizes.csv rows
            d_mc = Path(td) / "missing_compile"
            _write_synthetic_run(d_mc, reps=2, warmups=0)
            crows = _read_csv(d_mc / "raw" / "compile_times.csv")
            _write_csv(d_mc / "raw" / "compile_times.csv", crows[:-1])
            p_mc = subprocess.run(
                [sys.executable, str(REPO_ROOT / "analyze.py"), "--results-dir", str(d_mc)],
                stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True,
            )
            self.assertNotEqual(p_mc.returncode, 0)
            self.assertIn("compile_times.csv", p_mc.stderr)

            d_ms = Path(td) / "missing_size"
            _write_synthetic_run(d_ms, reps=2, warmups=0)
            srows = _read_csv(d_ms / "raw" / "binary_sizes.csv")
            _write_csv(d_ms / "raw" / "binary_sizes.csv", srows[:-1])
            p_ms = subprocess.run(
                [sys.executable, str(REPO_ROOT / "analyze.py"), "--results-dir", str(d_ms)],
                stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True,
            )
            self.assertNotEqual(p_ms.returncode, 0)
            self.assertIn("binary_sizes.csv", p_ms.stderr)

            # 4. Mismatched rep IDs when runner_args.reps is absent
            d_mr = Path(td) / "mismatched_reps_no_meta"
            _write_synthetic_run(d_mr, reps=3, warmups=0)
            rows = _read_csv(d_mr / "raw" / "runs.csv")
            rows = [r for r in rows if not (r["workload"] == "01_matmul" and r["lang"] == "rust" and r["rep"] == "2")]
            _write_csv(d_mr / "raw" / "runs.csv", rows)
            env = json.loads((d_mr / "raw" / "env.json").read_text(encoding="utf-8"))
            env["runner_args"].pop("reps")
            (d_mr / "raw" / "env.json").write_text(json.dumps(env), encoding="utf-8")
            p_mr = subprocess.run(
                [sys.executable, str(REPO_ROOT / "analyze.py"), "--results-dir", str(d_mr)],
                stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True,
            )
            self.assertNotEqual(p_mr.returncode, 0)
            self.assertIn("Mismatched repetition IDs", p_mr.stderr)

            # 5. extra_hashmap_siphash missing rattle_o3 exits cleanly (no KeyError traceback)
            d_sh = Path(td) / "siphash_missing_rattle"
            _write_synthetic_run(d_sh, reps=2, warmups=0, include_extras=True)
            rows = _read_csv(d_sh / "raw" / "runs.csv")
            rows = [r for r in rows if not (r["workload"] == "extra_hashmap_siphash" and r["lang"] == "rattle_o3")]
            _write_csv(d_sh / "raw" / "runs.csv", rows)
            p_sh = subprocess.run(
                [sys.executable, str(REPO_ROOT / "analyze.py"), "--results-dir", str(d_sh)],
                stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True,
            )
            self.assertNotEqual(p_sh.returncode, 0)
            self.assertNotIn("Traceback", p_sh.stderr)
            self.assertIn("extra_hashmap_siphash", p_sh.stderr)

    def test_analyze_summary_header_uses_actual_rep_count(self):
        with tempfile.TemporaryDirectory() as td:
            d = Path(td) / "one_rep"
            _write_synthetic_run(d, reps=1, warmups=0)
            p = subprocess.run(
                [sys.executable, str(REPO_ROOT / "analyze.py"), "--results-dir", str(d)],
                stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True,
            )
            self.assertEqual(p.returncode, 0, msg=p.stderr)
            self.assertIn("MEDIAN OF 1 REPS", p.stdout)
            self.assertNotIn("MEDIAN OF 15 REPS", p.stdout)

    def test_run_benchmarks_keyboard_interrupt_saves_failure_and_cleans_stage(self):
        import unittest.mock as mock
        import run_benchmarks as rb  # noqa: E402

        with tempfile.TemporaryDirectory() as td:
            out_dir = Path(td) / "int_run"
            stage_dir = Path(td) / "int_stage"
            argv = [
                "run_benchmarks.py",
                "--reps", "1",
                "--warmups", "0",
                "--compile-reps", "1",
                "--output-dir", str(out_dir),
                "--staging-dir", str(stage_dir),
            ]
            with mock.patch.object(sys, "argv", argv), mock.patch.object(
                rb,
                "verify_rattle_provenance",
                return_value={
                    "rattle_sha256": rb.KNOWN_RATTLE_SHA256,
                    "rattle_is_known_release": True,
                    "stdlib_rti_sha256": {},
                },
            ), mock.patch.object(
                rb, "build_rss_wrapper", side_effect=KeyboardInterrupt("sigint")
            ):
                with self.assertRaises(SystemExit) as cm:
                    rb.main()
            self.assertEqual(cm.exception.code, 130)
            self.assertFalse(out_dir.exists())
            leftover_stage = list(Path(td).glob(".int_run.stage_*"))
            self.assertEqual(leftover_stage, [])
            failed = list(Path(td).glob("int_run.failed_*"))
            self.assertEqual(len(failed), 1)
            fj = json.loads((failed[0] / "failure.json").read_text(encoding="utf-8"))
            self.assertIn("SIGINT", fj["error"])

    def test_save_failure_preserves_env_json(self):
        import run_benchmarks as rb  # noqa: E402

        with tempfile.TemporaryDirectory() as td:
            out_dir = Path(td) / "ev_run"
            env_src = Path(td) / "env.json"
            env_src.write_text('{"hostname": "redacted"}\n', encoding="utf-8")
            fail_dir = rb._save_failure(out_dir, [], [], [], {"schema_version": 2}, "boom", env_source=env_src)
            self.assertTrue((fail_dir / "raw" / "env.json").exists())
            self.assertEqual((fail_dir / "raw" / "env.json").read_text(encoding="utf-8"), '{"hostname": "redacted"}\n')

    def test_path_guards_traversal_and_case_variants(self):
        import os
        sys.path.insert(0, str(REPO_ROOT / "scripts"))
        import path_guards  # noqa: E402

        for rel in ("runs/../results/sub", "runs/../archive/sub", "runs/../validation/sub"):
            with self.assertRaises(SystemExit):
                path_guards.ensure_unprotected_output(REPO_ROOT / rel, REPO_ROOT)
        if os.name == "nt":
            for rel in ("RESULTS/sub", "Archive/sub", "VALIDATION/sub"):
                with self.assertRaises(SystemExit):
                    path_guards.ensure_unprotected_output(REPO_ROOT / rel, REPO_ROOT)

    def test_analyze_check_detects_tampered_copy(self):
        import shutil
        with tempfile.TemporaryDirectory() as td:
            d = Path(td) / "copy_res"
            shutil.copytree(REPO_ROOT / "results", d)
            # Untampered relocated copy matches when original --source-dir is supplied
            p_ok = subprocess.run(
                [
                    sys.executable, str(REPO_ROOT / "analyze.py"),
                    "--results-dir", str(d),
                    "--source-dir", str(REPO_ROOT / "results"),
                    "--check",
                ],
                stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True,
            )
            self.assertEqual(p_ok.returncode, 0, msg=p_ok.stderr)

            # Tampered summary.json is detected
            s_path = d / "summary.json"
            orig_s = s_path.read_bytes()
            s_data = json.loads(orig_s.decode("utf-8"))
            s_data["geomean_time_vs_rust"]["rattle_o3"] = 0.5
            s_path.write_text(json.dumps(s_data, indent=2), encoding="utf-8")
            p_bad_s = subprocess.run(
                [
                    sys.executable, str(REPO_ROOT / "analyze.py"),
                    "--results-dir", str(d),
                    "--source-dir", str(REPO_ROOT / "results"),
                    "--check",
                ],
                stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True,
            )
            self.assertNotEqual(p_bad_s.returncode, 0)
            self.assertIn("summary.json", p_bad_s.stderr)
            s_path.write_bytes(orig_s)

            # Tampered measured row in raw/runs.csv is detected
            r_path = d / "raw" / "runs.csv"
            with r_path.open(encoding="utf-8") as f:
                rows = list(csv.DictReader(f))
            meas_row = next(r for r in rows if r["phase"] == "measure")
            meas_row["internal_ns"] = str(int(meas_row["internal_ns"]) + 1000000)
            with r_path.open("w", newline="", encoding="utf-8") as f:
                wr = csv.DictWriter(f, fieldnames=list(rows[0].keys()))
                wr.writeheader()
                wr.writerows(rows)
            p_bad_r = subprocess.run(
                [
                    sys.executable, str(REPO_ROOT / "analyze.py"),
                    "--results-dir", str(d),
                    "--source-dir", str(REPO_ROOT / "results"),
                    "--check",
                ],
                stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True,
            )
            self.assertNotEqual(p_bad_r.returncode, 0)
            self.assertIn("DIFFERS", p_bad_r.stderr)


class TestReleaseCandidateValidation(unittest.TestCase):
    @staticmethod
    def _read_csv(p: Path):
        with p.open(encoding="utf-8") as f:
            return list(csv.DictReader(f))

    @staticmethod
    def _write_csv(p: Path, rows):
        with p.open("w", newline="", encoding="utf-8") as f:
            wr = csv.DictWriter(f, fieldnames=list(rows[0].keys()))
            wr.writeheader()
            wr.writerows(rows)

    def _run_analyze(self, d: Path):
        return subprocess.run(
            [sys.executable, str(REPO_ROOT / "analyze.py"), "--results-dir", str(d)],
            stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True,
        )

    def _make_compile_reps_run(self, d: Path, compile_reps: int | None, include_cpp_static: bool = False):
        _write_synthetic_run(d, reps=2, warmups=0)
        raw = d / "raw"
        crows = self._read_csv(raw / "compile_times.csv")
        n_reps = compile_reps if compile_reps is not None else 2
        expanded = []
        for row in crows:
            for r in range(n_reps):
                nr = dict(row)
                nr["rep"] = str(r)
                expanded.append(nr)
        if include_cpp_static:
            expanded.append({
                "suite": "core", "workload": "01_matmul", "lang": "cpp_static",
                "rep": "0", "compile_ns": "1000000", "compile_ms": "1.0",
            })
            srows = self._read_csv(raw / "binary_sizes.csv")
            srows.append({
                "suite": "core", "workload": "01_matmul", "lang": "cpp_static",
                "raw_bytes": "10000", "stripped_bytes": "8000",
                "link_mode": "static", "file_info": "ELF",
            })
            self._write_csv(raw / "binary_sizes.csv", srows)
        self._write_csv(raw / "compile_times.csv", expanded)
        env = json.loads((raw / "env.json").read_text(encoding="utf-8"))
        if compile_reps is not None:
            env["runner_args"]["compile_reps"] = compile_reps
        else:
            env["runner_args"].pop("compile_reps", None)
        (raw / "env.json").write_text(json.dumps(env, indent=2) + "\n", encoding="utf-8")

    def test_analyze_rejects_unexpected_seventh_core_workload(self):
        with tempfile.TemporaryDirectory() as td:
            d = Path(td) / "seventh_core"
            _write_synthetic_run(d, reps=2, warmups=0)
            raw = d / "raw"
            runs = self._read_csv(raw / "runs.csv")
            compiles = self._read_csv(raw / "compile_times.csv")
            sizes = self._read_csv(raw / "binary_sizes.csv")
            val = json.loads((raw / "validation.json").read_text(encoding="utf-8"))
            for lg in analyze.CORE_PRIMARY_LANGS:
                for rep in range(2):
                    runs.append({
                        "suite": "core", "workload": "07_unexpected", "lang": lg,
                        "phase": "measure", "rep": str(rep), "order_idx": "0",
                        "internal_ns": "10000000", "wall_ns": "11000000", "peak_rss_kb": "4096",
                        "user_s": "0.01", "sys_s": "0.0", "minflt": "10", "majflt": "0",
                        "throughput": "10.0", "throughput_unit": "ops/s", "checksum": "1.000000:2.000000",
                    })
                compiles.append({
                    "suite": "core", "workload": "07_unexpected", "lang": lg,
                    "rep": "0", "compile_ns": "1000000", "compile_ms": "1.0",
                })
                sizes.append({
                    "suite": "core", "workload": "07_unexpected", "lang": lg,
                    "raw_bytes": "10000", "stripped_bytes": "8000",
                    "link_mode": "static", "file_info": "ELF",
                })
            val["07_unexpected"] = {"ok": True, "all_reps_consistent": True, "inconsistencies": {}, "details": {}}
            self._write_csv(raw / "runs.csv", runs)
            self._write_csv(raw / "compile_times.csv", compiles)
            self._write_csv(raw / "binary_sizes.csv", sizes)
            (raw / "validation.json").write_text(json.dumps(val, indent=2) + "\n", encoding="utf-8")

            p = self._run_analyze(d)
            self.assertNotEqual(p.returncode, 0)
            self.assertNotIn("Traceback", p.stderr)
            self.assertIn("07_unexpected", p.stderr)
            self.assertFalse((d / "summary.json").exists())

    def test_analyze_rejects_duplicate_binary_size_row(self):
        with tempfile.TemporaryDirectory() as td:
            d = Path(td) / "dup_size"
            _write_synthetic_run(d, reps=2, warmups=0)
            srows = self._read_csv(d / "raw" / "binary_sizes.csv")
            srows.append(dict(srows[0]))
            self._write_csv(d / "raw" / "binary_sizes.csv", srows)

            p = self._run_analyze(d)
            self.assertNotEqual(p.returncode, 0)
            self.assertNotIn("Traceback", p.stderr)
            self.assertIn("Duplicate row", p.stderr)
            self.assertIn("binary_sizes.csv", p.stderr)
            self.assertFalse((d / "summary.json").exists())

    def test_analyze_rejects_missing_compile_rep(self):
        with tempfile.TemporaryDirectory() as td:
            d = Path(td) / "missing_compile_rep"
            self._make_compile_reps_run(d, compile_reps=5)
            crows = self._read_csv(d / "raw" / "compile_times.csv")
            crows = [
                r for r in crows
                if not (r["workload"] == "01_matmul" and r["lang"] == "rust" and r["rep"] == "3")
            ]
            self._write_csv(d / "raw" / "compile_times.csv", crows)

            p = self._run_analyze(d)
            self.assertNotEqual(p.returncode, 0)
            self.assertNotIn("Traceback", p.stderr)
            self.assertIn("compile repetition", p.stderr.lower())
            self.assertFalse((d / "summary.json").exists())

    def test_analyze_rejects_duplicate_compile_rep(self):
        with tempfile.TemporaryDirectory() as td:
            d = Path(td) / "dup_compile_rep"
            self._make_compile_reps_run(d, compile_reps=5)
            crows = self._read_csv(d / "raw" / "compile_times.csv")
            dup = next(r for r in crows if r["workload"] == "01_matmul" and r["lang"] == "rust" and r["rep"] == "1")
            crows.append(dict(dup))
            self._write_csv(d / "raw" / "compile_times.csv", crows)

            p = self._run_analyze(d)
            self.assertNotEqual(p.returncode, 0)
            self.assertNotIn("Traceback", p.stderr)
            self.assertIn("Duplicate compile repetition", p.stderr)
            self.assertFalse((d / "summary.json").exists())

    def test_analyze_rejects_extra_compile_rep(self):
        with tempfile.TemporaryDirectory() as td:
            d = Path(td) / "extra_compile_rep"
            self._make_compile_reps_run(d, compile_reps=5)
            crows = self._read_csv(d / "raw" / "compile_times.csv")
            extra = dict(next(r for r in crows if r["workload"] == "01_matmul" and r["lang"] == "rust"))
            extra["rep"] = "5"
            crows.append(extra)
            self._write_csv(d / "raw" / "compile_times.csv", crows)

            p = self._run_analyze(d)
            self.assertNotEqual(p.returncode, 0)
            self.assertNotIn("Traceback", p.stderr)
            self.assertIn("compile repetition", p.stderr.lower())
            self.assertFalse((d / "summary.json").exists())

    def test_analyze_accepts_cpp_static_single_compile_rep_with_five(self):
        with tempfile.TemporaryDirectory() as td:
            d = Path(td) / "cpp_static_one_of_five"
            self._make_compile_reps_run(d, compile_reps=5, include_cpp_static=True)

            p = self._run_analyze(d)
            self.assertEqual(p.returncode, 0, msg=p.stderr)
            self.assertTrue((d / "summary.json").exists())

    def test_analyze_compile_reps_without_runner_arg_metadata(self):
        with tempfile.TemporaryDirectory() as td:
            # Matching non-cpp_static rep sets ({0, 1}) with cpp_static at {0} -> accepted
            d_ok = Path(td) / "no_meta_ok"
            self._make_compile_reps_run(d_ok, compile_reps=None, include_cpp_static=True)
            p_ok = self._run_analyze(d_ok)
            self.assertEqual(p_ok.returncode, 0, msg=p_ok.stderr)

            # Mismatched rep sets across non-cpp_static variants -> rejected
            d_mismatch = Path(td) / "no_meta_mismatch"
            self._make_compile_reps_run(d_mismatch, compile_reps=None, include_cpp_static=True)
            crows = self._read_csv(d_mismatch / "raw" / "compile_times.csv")
            crows = [
                r for r in crows
                if not (r["workload"] == "01_matmul" and r["lang"] == "rust" and r["rep"] == "1")
            ]
            self._write_csv(d_mismatch / "raw" / "compile_times.csv", crows)
            p_mm = self._run_analyze(d_mismatch)
            self.assertNotEqual(p_mm.returncode, 0)
            self.assertNotIn("Traceback", p_mm.stderr)
            self.assertIn("Mismatched compile repetition IDs", p_mm.stderr)
            self.assertFalse((d_mismatch / "summary.json").exists())

            # Duplicate compile rep without compile_reps metadata -> rejected
            d_dup = Path(td) / "no_meta_dup"
            self._make_compile_reps_run(d_dup, compile_reps=None, include_cpp_static=True)
            crows = self._read_csv(d_dup / "raw" / "compile_times.csv")
            crows.append(dict(crows[0]))
            self._write_csv(d_dup / "raw" / "compile_times.csv", crows)
            p_dup = self._run_analyze(d_dup)
            self.assertNotEqual(p_dup.returncode, 0)
            self.assertNotIn("Traceback", p_dup.stderr)
            self.assertIn("Duplicate compile repetition", p_dup.stderr)
            self.assertFalse((d_dup / "summary.json").exists())


class TestLooSensitivity(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        sys.path.insert(0, str(REPO_ROOT / "scripts"))
        import loo_sensitivity  # noqa: E402

        cls.loo_mod = loo_sensitivity
        cls.ref_loo = loo_sensitivity.compute_dataset_loo(
            "reference", "Reference (`results/`)", Path("results")
        )
        cls.ref_rattle = next(vr for vr in cls.ref_loo["results"] if vr["lang"] == "rattle_o3")
        cls.summary = json.loads((REPO_ROOT / "results" / "summary.json").read_text(encoding="utf-8"))
        cls.doc_bytes = (REPO_ROOT / "SENSITIVITY.md").read_bytes()

    def test_reference_rattle_o3_all_six_matches_summary_json(self):
        a6 = self.ref_rattle["all_six"]
        expected_ratio = self.summary["geomean_time_vs_rust"]["rattle_o3"]
        expected_ci = self.summary["geomean_time_vs_rust_ci95"]["rattle_o3"]

        self.assertEqual(round(a6["ratio"], 4), expected_ratio)
        self.assertEqual([round(a6["ci_lo"], 4), round(a6["ci_hi"], 4)], expected_ci)

        doc_text = self.doc_bytes.decode("utf-8")
        self.assertNotIn(b"\r\n", self.doc_bytes)
        expected_row = (
            f"| all 6 | {expected_ratio:.4f} | [{expected_ci[0]:.4f}, {expected_ci[1]:.4f}]"
            f" | {a6['index']:.2f} |"
        )
        self.assertIn(expected_row, doc_text)

    def test_reference_rattle_o3_anchor_indices(self):
        by_drop = {row["dropped"]: row for row in self.ref_rattle["loo"]}
        self.assertAlmostEqual(by_drop["02_raytracer"]["index"], 97.57, places=2)
        self.assertAlmostEqual(by_drop["06_imageproc"]["index"], 101.60, places=2)
        self.assertEqual(f"{by_drop['02_raytracer']['index']:.2f}", "97.57")
        self.assertEqual(f"{by_drop['06_imageproc']['index']:.2f}", "101.60")

        doc_text = self.doc_bytes.decode("utf-8")
        self.assertIn("97.57 (02_raytracer)", doc_text)
        self.assertIn("101.60 (06_imageproc)", doc_text)

    def test_check_passes_on_committed_doc_and_fails_on_altered_temp_copy(self):
        import shutil

        ok_proc = subprocess.run(
            [sys.executable, str(REPO_ROOT / "scripts" / "loo_sensitivity.py"), "--check"],
            stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True,
        )
        self.assertEqual(ok_proc.returncode, 0, msg=ok_proc.stderr)

        with tempfile.TemporaryDirectory() as td:
            tmp_repo = Path(td) / "repo"
            for rel in (
                "analyze.py",
                "scripts/path_guards.py",
                "scripts/loo_sensitivity.py",
                "results/raw/runs.csv",
                "validation/session_a/raw/runs.csv",
                "validation/session_b/raw/runs.csv",
                "SENSITIVITY.md",
            ):
                dst = tmp_repo / rel
                dst.parent.mkdir(parents=True, exist_ok=True)
                shutil.copy2(REPO_ROOT / rel, dst)

            doc_path = tmp_repo / "SENSITIVITY.md"
            text = doc_path.read_text(encoding="utf-8")
            self.assertIn("97.57", text)
            altered = text.replace("97.57", "97.58", 1)
            self.assertNotEqual(altered, text)
            doc_path.write_bytes(altered.encode("utf-8"))

            bad_proc = subprocess.run(
                [sys.executable, str(tmp_repo / "scripts" / "loo_sensitivity.py"), "--check"],
                stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True,
            )
            self.assertNotEqual(bad_proc.returncode, 0)
            self.assertNotIn("Traceback", bad_proc.stderr)
            self.assertIn("DIFFERS", bad_proc.stderr)

    def test_write_has_no_output_path_option(self):
        with tempfile.TemporaryDirectory() as td:
            outside = Path(td) / "outside_sensitivity.md"
            proc = subprocess.run(
                [
                    sys.executable,
                    str(REPO_ROOT / "scripts" / "loo_sensitivity.py"),
                    "--write",
                    "--output",
                    str(outside),
                ],
                stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True,
            )
            self.assertNotEqual(proc.returncode, 0)
            self.assertFalse(outside.exists())


if __name__ == "__main__":
    unittest.main()
