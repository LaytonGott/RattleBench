#!/usr/bin/env python3
"""Statistical analysis of RattleBench raw CSV data (with paired bootstrap CIs)."""
import argparse
import csv
import json
import math
import random
import statistics
import sys
from collections import defaultdict
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parent
sys.path.insert(0, str(REPO_ROOT / "scripts"))
from path_guards import atomic_write_bytes, ensure_unprotected_output  # noqa: E402

RAW_DIR = REPO_ROOT / "results" / "raw"
OUT_DIR = REPO_ROOT / "results"

EXPECTED_CORE_WORKLOADS = ("01_matmul", "02_raytracer", "03_intsort", "04_hashmap", "05_textproc", "06_imageproc")
CORE_PRIMARY_LANGS = ("cpp", "rust", "rust_oc", "rattle_o3", "rattle_o3_wp", "go")
CORE_EXTRA_VARIANTS = {
    "01_matmul": ("cpp_nofma",),
    "02_raytracer": ("cpp_nofma",),
}
SORT_WORKLOADS = ("03_intsort", "extra_sort_stdlib")
PIXEL_WORKLOADS = ("02_raytracer", "06_imageproc")


def percentile(sorted_vals, p: float) -> float:
    if not sorted_vals:
        return 0.0
    k = (len(sorted_vals) - 1) * p
    f = math.floor(k)
    c = math.ceil(k)
    if f == c:
        return sorted_vals[int(k)]
    return sorted_vals[f] * (c - k) + sorted_vals[c] * (k - f)


def bootstrap_median_ci(vals, n_boot=2000, alpha=0.05, seed=42):
    rng = random.Random(seed)
    n = len(vals)
    meds = []
    for _ in range(n_boot):
        sample = sorted(vals[rng.randrange(n)] for _ in range(n))
        meds.append(percentile(sample, 0.5))
    meds.sort()
    return percentile(meds, alpha / 2), percentile(meds, 1.0 - alpha / 2)


def paired_bootstrap_ratio_ci(num_by_rep, den_by_rep, n_boot=2000, alpha=0.05, seed=123):
    reps = sorted(set(num_by_rep.keys()) & set(den_by_rep.keys()))
    if not reps:
        return None, None
    rng = random.Random(seed)
    n = len(reps)
    ratios = []
    for _ in range(n_boot):
        idx = [reps[rng.randrange(n)] for _ in range(n)]
        nm = percentile(sorted(num_by_rep[i] for i in idx), 0.5)
        dm = percentile(sorted(den_by_rep[i] for i in idx), 0.5)
        ratios.append(nm / dm)
    ratios.sort()
    return percentile(ratios, alpha / 2), percentile(ratios, 1.0 - alpha / 2)


def paired_bootstrap_geomean_ci(wl_pairs, n_boot=2000, alpha=0.05, seed=777):
    """Workload-stratified paired bootstrap for geometric mean of median ratios.

    Resamples repetition indices independently within each workload while
    preserving (numerator, denominator) pairing for interleaved runs.
    """
    if not wl_pairs:
        return None, None, None
    rep_lists = [sorted(set(num_d.keys()) & set(den_d.keys())) for num_d, den_d in wl_pairs]
    if any(not reps for reps in rep_lists):
        return None, None, None
    point_ratios = []
    for (num_d, den_d), reps in zip(wl_pairs, rep_lists):
        nm = percentile(sorted(num_d[i] for i in reps), 0.5)
        dm = percentile(sorted(den_d[i] for i in reps), 0.5)
        point_ratios.append(nm / dm)
    point = math.exp(sum(math.log(x) for x in point_ratios) / len(point_ratios))

    rng = random.Random(seed)
    gms = []
    for _ in range(n_boot):
        rs = []
        for (num_d, den_d), reps in zip(wl_pairs, rep_lists):
            n = len(reps)
            idx = [reps[rng.randrange(n)] for _ in range(n)]
            nm = percentile(sorted(num_d[i] for i in idx), 0.5)
            dm = percentile(sorted(den_d[i] for i in idx), 0.5)
            rs.append(nm / dm)
        gms.append(math.exp(sum(math.log(x) for x in rs) / len(rs)))
    gms.sort()
    return point, percentile(gms, alpha / 2), percentile(gms, 1.0 - alpha / 2)


def main():
    parser = argparse.ArgumentParser(description="Analyze RattleBench raw CSV/JSON results")
    parser.add_argument("--results-dir", type=Path, default=OUT_DIR, help="Directory containing raw/ (default: results/)")
    parser.add_argument("--source-dir", type=Path, default=None, help="Promoted output directory recorded in siphash_followup.json (default: --results-dir)")
    parser.add_argument("--check", action="store_true", help="Read-only: verify existing summary files match raw data (1e-14 tol on full-precision libm floats)")
    parser.add_argument("--update-reference", action="store_true", help="Allow overwriting published reference summaries in results/")
    args = parser.parse_args()
    out_dir = args.results_dir.resolve()
    source_dir = args.source_dir.resolve() if args.source_dir is not None else out_dir
    ref_dir = OUT_DIR.resolve()
    raw_dir = out_dir / "raw"

    if not args.check:
        ensure_unprotected_output(out_dir, REPO_ROOT, allow_reference=args.update_reference)

    with (raw_dir / "runs.csv").open(encoding="utf-8") as f:
        runs = list(csv.DictReader(f))
    with (raw_dir / "compile_times.csv").open(encoding="utf-8") as f:
        compiles = list(csv.DictReader(f))
    with (raw_dir / "binary_sizes.csv").open(encoding="utf-8") as f:
        sizes = list(csv.DictReader(f))
    env_info = json.loads((raw_dir / "env.json").read_text(encoding="utf-8"))
    validation = json.loads((raw_dir / "validation.json").read_text(encoding="utf-8"))
    rss_floor_kb = float(env_info.get("rss_floor_kb", 0))

    # Strict validation gate: reject failed validation or incomplete/duplicate rows.
    # Legacy archived runs predate schema_version=2 and omit sorted_flag_ok and
    # (in validation sessions) pixel dumps. Newly generated runs emit schema v2
    # plus platform/wrapper_link_mode in env.json and must include every field.
    is_strict_schema = (
        int(env_info.get("validation_schema_version", 0) or 0) >= 2
        or int(validation.get("schema_version", 0) or 0) >= 2
        or "platform" in env_info
        or "wrapper_link_mode" in env_info
    )
    is_validation_session = bool(env_info.get("runner_args", {}).get("validation_session"))

    val_errors = []
    for k, v in validation.items():
        if not isinstance(v, dict):
            continue
        if k.endswith("_pixels"):
            for lang, pinfo in v.items():
                if not pinfo.get("exact_match", False) or int(pinfo.get("max_abs_diff", 1)) != 0:
                    val_errors.append(f"Pixel check failed for {k}/{lang}: max_abs_diff={pinfo.get('max_abs_diff')}")
        elif "ok" in v:
            if v.get("ok") is not True:
                val_errors.append(f"Validation ok != True for {k}")
            if v.get("all_reps_consistent") is not True:
                val_errors.append(f"Inconsistent checksums across reps for {k}")
            if "sorted_flag_ok" in v and v.get("sorted_flag_ok") is not True:
                val_errors.append(f"Sorted flag check failed for {k}")
    if val_errors:
        raise SystemExit("Refusing to summarize failed validation data:\n  " + "\n  ".join(val_errors))

    seen_keys = set()
    by_wl = defaultdict(list)
    by_wl_rep_ms = defaultdict(dict)
    by_wl_warmup_reps = defaultdict(set)
    checksums_by_wl_lang = defaultdict(set)
    for r in runs:
        try:
            rep_i = int(r["rep"])
            int_ns = int(r["internal_ns"])
            wall_ns = int(r["wall_ns"])
            tput_val = float(r["throughput"])
            rss_val = float(r["peak_rss_kb"])
            minflt_val = float(r.get("minflt", 0) or 0)
        except (KeyError, TypeError, ValueError) as exc:
            raise SystemExit(f"Invalid row in runs.csv: {exc}") from exc
        if not (math.isfinite(tput_val) and math.isfinite(rss_val) and math.isfinite(minflt_val)):
            raise SystemExit(
                f"Non-finite numeric value in runs.csv for {r.get('workload')}/{r.get('lang')} rep {rep_i}"
            )
        if rss_val < 0 or minflt_val < 0:
            raise SystemExit(
                f"Negative resource metric in runs.csv for {r.get('workload')}/{r.get('lang')} rep {rep_i}"
            )
        phase = r.get("phase")
        if phase not in ("warmup", "measure"):
            raise SystemExit(f"Unexpected phase {phase!r} in runs.csv for {r.get('workload')}/{r.get('lang')} rep {rep_i}")
        if int_ns <= 0 or wall_ns <= 0 or not r.get("checksum"):
            raise SystemExit(f"Invalid timing or missing checksum in runs.csv for {r.get('workload')}/{r.get('lang')} rep {rep_i}")
        if int_ns > wall_ns:
            raise SystemExit(
                f"Inconsistent timing in runs.csv for {r.get('workload')}/{r.get('lang')} rep {rep_i}: "
                f"internal_ns ({int_ns}) > wall_ns ({wall_ns})"
            )
        uniq_key = (r["suite"], r["workload"], r["lang"], phase, rep_i)
        if uniq_key in seen_keys:
            raise SystemExit(f"Duplicate row detected in runs.csv: {uniq_key}")
        seen_keys.add(uniq_key)
        k = (r["suite"], r["workload"], r["lang"])
        checksums_by_wl_lang[k].add(r["checksum"].strip())
        if phase == "measure":
            by_wl[k].append(r)
            by_wl_rep_ms[k][rep_i] = float(int_ns) / 1e6
        else:
            by_wl_warmup_reps[k].add(rep_i)

    # Independently recompute checksum consistency from raw runs.csv (do not trust stored flags alone).
    checksums_by_wl = defaultdict(dict)
    for (suite, wl, lg), chks in sorted(checksums_by_wl_lang.items()):
        if len(chks) != 1:
            raise SystemExit(
                f"Inconsistent checksums across reps in runs.csv for {wl}/{lg}: {sorted(chks)}"
            )
        checksums_by_wl[(suite, wl)][lg] = next(iter(chks))

    for (suite, wl), lang_chks in sorted(checksums_by_wl.items()):
        distinct = set(lang_chks.values())
        ventry = validation.get(wl)
        if wl == "01_matmul":
            # 01_matmul checksums are formatted as "<trace>:<frob_sq>" (6 decimal places).
            # Parse every variant numerically, enforce documented 1e-11 relative tolerance
            # plus 1e-6 print-rounding slack, and require exact agreement among exact-match variants.
            details = ventry.get("details", {}) if isinstance(ventry, dict) else {}
            parsed_matmul = {}
            for lg, chk in sorted(lang_chks.items()):
                parts = chk.split(":")
                if len(parts) != 2:
                    raise SystemExit(
                        f"Malformed 01_matmul checksum in runs.csv for {lg}: {chk!r} (expected '<trace>:<frob_sq>')"
                    )
                try:
                    tr_val = float(parts[0])
                    fr_val = float(parts[1])
                except ValueError as exc:
                    raise SystemExit(
                        f"Non-numeric 01_matmul checksum in runs.csv for {lg}: {chk!r}"
                    ) from exc
                if not (math.isfinite(tr_val) and math.isfinite(fr_val)):
                    raise SystemExit(
                        f"Non-finite 01_matmul checksum in runs.csv for {lg}: {chk!r}"
                    )
                parsed_matmul[lg] = (tr_val, fr_val)
                d_info = details.get(lg)
                if not isinstance(d_info, dict) or d_info.get("ok") is not True:
                    raise SystemExit(f"Missing or failed 01_matmul validation details for {lg}")

            ref_lang = "cpp_nofma" if "cpp_nofma" in parsed_matmul else (
                "rust" if "rust" in parsed_matmul else sorted(parsed_matmul)[0]
            )
            ref_tr, ref_fr = parsed_matmul[ref_lang]
            for lg, (tr_val, fr_val) in sorted(parsed_matmul.items()):
                tr_tol = 1e-11 * max(1.0, abs(ref_tr)) + 1e-6
                fr_tol = 1e-11 * max(1.0, abs(ref_fr)) + 1e-6
                if abs(tr_val - ref_tr) > tr_tol or abs(fr_val - ref_fr) > fr_tol:
                    raise SystemExit(
                        f"01_matmul checksum out of FP tolerance in runs.csv for {lg}: "
                        f"{lang_chks[lg]} vs ref {ref_lang}={lang_chks[ref_lang]}"
                    )

            non_fma_chks = {
                chk
                for lg, chk in lang_chks.items()
                if isinstance(details.get(lg), dict) and details[lg].get("exact_str_match") is True
            }
            if len(non_fma_chks) > 1:
                raise SystemExit(
                    f"Exact-match variants disagree on 01_matmul checksums in runs.csv: {lang_chks}"
                )
        elif len(distinct) > 1:
            raise SystemExit(
                f"Cross-language checksum mismatch in runs.csv for {wl}: {lang_chks}"
            )
        # Also cross-check against recorded reference checksums when present in validation.json.
        if isinstance(ventry, dict) and isinstance(ventry.get("details"), dict):
            details = ventry["details"]
            for lg, chk in sorted(lang_chks.items()):
                d_info = details.get(lg)
                if isinstance(d_info, dict):
                    rec_chk = d_info.get("checksum")
                    rec_ref = d_info.get("ref")
                    if rec_chk is not None and str(rec_chk).strip() != chk:
                        raise SystemExit(
                            f"Checksum mismatch between runs.csv ({chk}) and validation.json ({rec_chk}) for {wl}/{lg}"
                        )
                    if rec_ref is not None and str(rec_ref).strip() != chk:
                        raise SystemExit(
                            f"Checksum mismatch between runs.csv ({chk}) and validation.json ref ({rec_ref}) for {wl}/{lg}"
                        )

    if not by_wl:
        raise SystemExit("No measured rows found in runs.csv.")

    runner_args = env_info.get("runner_args", {})
    expected_reps = runner_args.get("reps")
    if expected_reps is not None:
        exp_set = set(range(int(expected_reps)))
        for k, d in by_wl_rep_ms.items():
            if set(d.keys()) != exp_set:
                raise SystemExit(f"Incomplete or unexpected repetition IDs for {k}: got {sorted(d.keys())}, expected {sorted(exp_set)}")
    else:
        wl_rep_sets = defaultdict(dict)
        for (suite, wl, lang), d in by_wl_rep_ms.items():
            wl_rep_sets[(suite, wl)][lang] = frozenset(d.keys())
        for (suite, wl), lang_sets in sorted(wl_rep_sets.items()):
            if len(set(lang_sets.values())) > 1:
                summary_sets = {lg: sorted(s) for lg, s in sorted(lang_sets.items())}
                raise SystemExit(
                    f"Mismatched repetition IDs across variants for ({suite}, {wl}): {summary_sets}"
                )

    expected_warmups = runner_args.get("warmups")
    if expected_warmups is not None:
        exp_wset = set(range(int(expected_warmups)))
        for k in sorted(by_wl.keys()):
            got_w = by_wl_warmup_reps.get(k, set())
            if got_w != exp_wset:
                raise SystemExit(f"Incomplete or unexpected warmup IDs for {k}: got {sorted(got_w)}, expected {sorted(exp_wset)}")
        orphan_warmups = sorted(set(by_wl_warmup_reps.keys()) - set(by_wl.keys()))
        if orphan_warmups:
            raise SystemExit(f"Orphan warmup rows without measured runs: {orphan_warmups}")

    all_core_wls = sorted({r["workload"] for r in runs if r["suite"] == "core"})
    unexpected_core = [w for w in all_core_wls if w not in EXPECTED_CORE_WORKLOADS]
    if unexpected_core:
        raise SystemExit(f"Unexpected core workloads in runs.csv: {unexpected_core}")
    core_wls_present = sorted({w for su, w, _ in by_wl if su == "core"})
    missing_core = [w for w in EXPECTED_CORE_WORKLOADS if w not in core_wls_present]
    if missing_core:
        raise SystemExit(f"Missing required core workloads in runs.csv: {missing_core}")
    for w in core_wls_present:
        langs_present = {lg for su, wl, lg in by_wl if su == "core" and wl == w}
        required_langs = CORE_PRIMARY_LANGS + CORE_EXTRA_VARIANTS.get(w, ())
        missing = [lg for lg in required_langs if lg not in langs_present]
        if missing:
            raise SystemExit(f"Missing required core variants for {w}: {missing}")
        ventry = validation.get(w)
        if not isinstance(ventry, dict):
            raise SystemExit(f"Missing validation entry for core workload {w}")
        if ventry.get("ok") is not True:
            raise SystemExit(f"Missing or failed validation ok for core workload {w}")
        if ventry.get("all_reps_consistent") is not True:
            raise SystemExit(f"Missing or failed all_reps_consistent for core workload {w}")
        if is_strict_schema and w in SORT_WORKLOADS and ventry.get("sorted_flag_ok") is not True:
            raise SystemExit(f"Missing or failed required sorted_flag_ok for {w} under validation schema v2")
        if is_strict_schema and w == "01_matmul":
            details = ventry.get("details")
            if not isinstance(details, dict) or "_all_runs_failures" in details:
                raise SystemExit("Missing or failed 01_matmul details under validation schema v2")
            for lg in sorted(langs_present):
                d_info = details.get(lg)
                if not isinstance(d_info, dict) or d_info.get("ok") is not True:
                    raise SystemExit(f"Missing or failed 01_matmul validation details for {lg} under validation schema v2")

    extra_wls_present = sorted({w for su, w, _ in by_wl if su == "extra_stdlib"})
    for w in extra_wls_present:
        ventry = validation.get(w)
        if not isinstance(ventry, dict):
            raise SystemExit(f"Missing validation entry for extra workload {w}")
        if ventry.get("ok") is not True:
            raise SystemExit(f"Missing or failed validation ok for extra workload {w}")
        if ventry.get("all_reps_consistent") is not True:
            raise SystemExit(f"Missing or failed all_reps_consistent for extra workload {w}")
        if is_strict_schema and w in SORT_WORKLOADS and ventry.get("sorted_flag_ok") is not True:
            raise SystemExit(f"Missing or failed required sorted_flag_ok for {w} under validation schema v2")

    if is_strict_schema and not is_validation_session:
        for w in PIXEL_WORKLOADS:
            pk = f"{w}_pixels"
            pdict = validation.get(pk)
            if not isinstance(pdict, dict) or not pdict:
                raise SystemExit(f"Missing required pixel validation entry {pk} under validation schema v2")
            langs_present = {lg for su, wl, lg in by_wl if su == "core" and wl == w}
            for lg in sorted(langs_present):
                pinfo = pdict.get(lg)
                if not isinstance(pinfo, dict) or pinfo.get("exact_match") is not True or int(pinfo.get("max_abs_diff", 1)) != 0:
                    raise SystemExit(f"Missing or failed required pixel validation for {pk}/{lg} under validation schema v2")

    by_wl_compile = defaultdict(list)
    by_wl_compile_reps = defaultdict(set)
    for c in compiles:
        try:
            key = (c["suite"], c["workload"], c["lang"])
            rep_i = int(c["rep"])
            cms = float(c["compile_ms"])
        except (KeyError, TypeError, ValueError) as exc:
            raise SystemExit(f"Invalid row in compile_times.csv: {exc}") from exc
        if not math.isfinite(cms) or cms < 0:
            raise SystemExit(f"Invalid compile_ms={cms!r} in compile_times.csv for {c.get('workload')}/{c.get('lang')}")
        if rep_i in by_wl_compile_reps[key]:
            raise SystemExit(f"Duplicate compile repetition detected in compile_times.csv: {(*key, rep_i)}")
        by_wl_compile_reps[key].add(rep_i)
        by_wl_compile[key].append(cms)

    expected_compile_reps = runner_args.get("compile_reps")
    if expected_compile_reps is not None:
        try:
            exp_c_val = int(expected_compile_reps)
        except (TypeError, ValueError) as exc:
            raise SystemExit(f"Invalid compile_reps={expected_compile_reps!r} in env.json runner_args") from exc
        if exp_c_val < 1:
            raise SystemExit(f"Invalid compile_reps={expected_compile_reps!r} in env.json runner_args")
        exp_cset = set(range(exp_c_val))
        for k in sorted(by_wl_compile_reps.keys()):
            exp_for_k = {0} if k[2] == "cpp_static" else exp_cset
            got_c = by_wl_compile_reps[k]
            if got_c != exp_for_k:
                raise SystemExit(
                    f"Incomplete or unexpected compile repetition IDs for {k}: got {sorted(got_c)}, expected {sorted(exp_for_k)}"
                )
    else:
        non_static_rep_sets = {
            k: frozenset(reps) for k, reps in by_wl_compile_reps.items() if k[2] != "cpp_static"
        }
        if len(set(non_static_rep_sets.values())) > 1:
            summary_sets = {str(k): sorted(s) for k, s in sorted(non_static_rep_sets.items())}
            raise SystemExit(
                f"Mismatched compile repetition IDs across non-cpp_static variants in compile_times.csv: {summary_sets}"
            )

    size_map = {}
    for s in sizes:
        try:
            key = (s["suite"], s["workload"], s["lang"])
            rb = int(s["raw_bytes"])
            sb = int(s["stripped_bytes"])
        except (KeyError, TypeError, ValueError) as exc:
            raise SystemExit(f"Invalid row in binary_sizes.csv: {exc}") from exc
        if rb < 0 or sb < 0:
            raise SystemExit(f"Negative binary size in binary_sizes.csv for {s.get('workload')}/{s.get('lang')}")
        if key in size_map:
            raise SystemExit(f"Duplicate row detected in binary_sizes.csv: {key}")
        size_map[key] = s

    missing_compile = sorted(set(by_wl.keys()) - set(by_wl_compile.keys()))
    if missing_compile:
        raise SystemExit(f"Missing compile_times.csv entries for measured variants: {missing_compile}")
    missing_sizes = sorted(set(by_wl.keys()) - set(size_map.keys()))
    if missing_sizes:
        raise SystemExit(f"Missing binary_sizes.csv entries for measured variants: {missing_sizes}")

    summary_rows = []
    summary_nested = {}

    for key in sorted(by_wl.keys()):
        suite, wl, lang = key
        items = by_wl[key]
        internal_ms = sorted(float(x["internal_ns"]) / 1e6 for x in items)
        wall_ms = sorted(float(x["wall_ns"]) / 1e6 for x in items)
        rss_kb = sorted(float(x["peak_rss_kb"]) for x in items)
        minflt = sorted(float(x.get("minflt", 0)) for x in items)
        tput = sorted(float(x["throughput"]) for x in items)
        unit = items[0]["throughput_unit"]

        med_int = percentile(internal_ms, 0.5)
        q1_int = percentile(internal_ms, 0.25)
        q3_int = percentile(internal_ms, 0.75)
        iqr_int = q3_int - q1_int
        mad_int = percentile(sorted(abs(v - med_int) for v in internal_ms), 0.5)
        ci_lo, ci_hi = bootstrap_median_ci(internal_ms)
        mean_int = statistics.mean(internal_ms)
        stdev_int = statistics.stdev(internal_ms) if len(internal_ms) > 1 else 0.0
        cv_pct = (stdev_int / mean_int * 100.0) if mean_int > 0 else 0.0
        med_rss_kb = percentile(rss_kb, 0.5)

        c_vals = sorted(by_wl_compile.get(key, [0.0]))
        med_compile_ms = percentile(c_vals, 0.5)
        sz = size_map.get(key, {})

        row = {
            "suite": suite,
            "workload": wl,
            "lang": lang,
            "n": len(items),
            "median_ms": round(med_int, 3),
            "ci95_lo_ms": round(ci_lo, 3),
            "ci95_hi_ms": round(ci_hi, 3),
            "q1_ms": round(q1_int, 3),
            "q3_ms": round(q3_int, 3),
            "iqr_ms": round(iqr_int, 3),
            "mad_ms": round(mad_int, 3),
            "min_ms": round(internal_ms[0], 3),
            "max_ms": round(internal_ms[-1], 3),
            "mean_ms": round(mean_int, 3),
            "stdev_ms": round(stdev_int, 3),
            "cv_pct": round(cv_pct, 2),
            "median_wall_ms": round(percentile(wall_ms, 0.5), 3),
            "median_rss_kb": round(med_rss_kb, 1),
            "median_rss_mb": round(med_rss_kb / 1024.0, 2),
            "rss_near_floor": bool(rss_floor_kb > 0 and med_rss_kb < 2.0 * rss_floor_kb),
            "median_minflt": round(percentile(minflt, 0.5), 0),
            "median_throughput": round(percentile(tput, 0.5), 3),
            "throughput_unit": unit,
            "median_compile_ms": round(med_compile_ms, 2),
            "raw_bytes": int(sz.get("raw_bytes", 0)),
            "stripped_bytes": int(sz.get("stripped_bytes", 0)),
            "stripped_kb": round(int(sz.get("stripped_bytes", 0)) / 1024.0, 2),
            "link_mode": sz.get("link_mode", "unknown"),
        }
        summary_rows.append(row)
        summary_nested.setdefault(suite, {}).setdefault(wl, {})[lang] = row

    # Paired bootstrap ratios vs Rust and C++
    for suite, wls in summary_nested.items():
        for wl, langs in wls.items():
            rust_key = (suite, wl, "rust")
            cpp_key = (suite, wl, "cpp")
            rust_ms = langs["rust"]["median_ms"] if "rust" in langs else None
            cpp_ms = langs["cpp"]["median_ms"] if "cpp" in langs else None
            for lang, row in langs.items():
                lkey = (suite, wl, lang)
                if rust_ms:
                    row["vs_rust_ratio"] = round(row["median_ms"] / rust_ms, 4)
                    lo, hi = paired_bootstrap_ratio_ci(by_wl_rep_ms[lkey], by_wl_rep_ms[rust_key])
                    row["vs_rust_ci95_lo"] = round(lo, 4) if lo is not None else None
                    row["vs_rust_ci95_hi"] = round(hi, 4) if hi is not None else None
                else:
                    row["vs_rust_ratio"] = row["vs_rust_ci95_lo"] = row["vs_rust_ci95_hi"] = None
                if cpp_ms:
                    row["vs_cpp_ratio"] = round(row["median_ms"] / cpp_ms, 4)
                    lo, hi = paired_bootstrap_ratio_ci(by_wl_rep_ms[lkey], by_wl_rep_ms[cpp_key])
                    row["vs_cpp_ci95_lo"] = round(lo, 4) if lo is not None else None
                    row["vs_cpp_ci95_hi"] = round(hi, 4) if hi is not None else None
                else:
                    row["vs_cpp_ratio"] = row["vs_cpp_ci95_lo"] = row["vs_cpp_ci95_hi"] = None

    core_wls = sorted(summary_nested.get("core", {}).keys())
    core_wls_no_rt = [w for w in core_wls if w != "02_raytracer"]
    primary_langs = ["cpp", "rust", "rust_oc", "rattle_o3", "rattle_o3_wp", "go"]

    geomean_vs_rust = {}
    geomean_vs_rust_ci = {}
    geomean_vs_rust_full = {}
    geomean_vs_rust_ci_full = {}
    geomean_vs_rust_no_rt = {}
    geomean_vs_cpp = {}
    geomean_vs_cpp_ci = {}

    for lang in primary_langs:
        pairs_r = [(by_wl_rep_ms[("core", w, lang)], by_wl_rep_ms[("core", w, "rust")])
                   for w in core_wls if lang in summary_nested["core"][w]]
        if len(pairs_r) == len(core_wls):
            pt, lo, hi = paired_bootstrap_geomean_ci(pairs_r)
            geomean_vs_rust[lang] = round(pt, 4)
            geomean_vs_rust_ci[lang] = [round(lo, 4), round(hi, 4)]
            geomean_vs_rust_full[lang] = pt
            geomean_vs_rust_ci_full[lang] = [lo, hi]

        pairs_r_nort = [(by_wl_rep_ms[("core", w, lang)], by_wl_rep_ms[("core", w, "rust")])
                        for w in core_wls_no_rt if lang in summary_nested["core"][w]]
        if len(pairs_r_nort) == len(core_wls_no_rt):
            pt, lo, hi = paired_bootstrap_geomean_ci(pairs_r_nort)
            geomean_vs_rust_no_rt[lang] = {"point": round(pt, 4), "ci95": [round(lo, 4), round(hi, 4)]}

        pairs_c = [(by_wl_rep_ms[("core", w, lang)], by_wl_rep_ms[("core", w, "cpp")])
                   for w in core_wls if lang in summary_nested["core"][w]]
        if len(pairs_c) == len(core_wls):
            pt, lo, hi = paired_bootstrap_geomean_ci(pairs_c)
            geomean_vs_cpp[lang] = round(pt, 4)
            geomean_vs_cpp_ci[lang] = [round(lo, 4), round(hi, 4)]

    cpp_static_sizes = [s for s in sizes if s["lang"] == "cpp_static"]

    # Build serialized payloads first so --check is strictly read-only
    sip_bytes = None
    if "extra_stdlib" in summary_nested and "extra_hashmap_siphash" in summary_nested["extra_stdlib"]:
        sh = summary_nested["extra_stdlib"]["extra_hashmap_siphash"]
        missing_sh = [lg for lg in ("rust", "rattle_o3") if lg not in sh]
        if missing_sh:
            raise SystemExit(f"Missing required variants for extra_hashmap_siphash: {missing_sh}")
        try:
            rel_runs_src = (source_dir / "raw" / "runs.csv").resolve().relative_to(REPO_ROOT.resolve()).as_posix()
        except ValueError:
            rel_runs_src = f"{source_dir.name}/raw/runs.csv"
        sip_payload = {
            "source": f"{rel_runs_src} (extra_hashmap_siphash, interleaved)",
            "rust_siphash_median_ms": sh["rust"]["median_ms"],
            "rattle_siphash_median_ms": sh["rattle_o3"]["median_ms"],
            "rust_siphash_mops": sh["rust"]["median_throughput"],
            "rattle_siphash_mops": sh["rattle_o3"]["median_throughput"],
            "rattle_vs_rust_ratio": sh["rattle_o3"]["vs_rust_ratio"],
            "rattle_vs_rust_ci95": [sh["rattle_o3"]["vs_rust_ci95_lo"], sh["rattle_o3"]["vs_rust_ci95_hi"]],
        }
        sip_bytes = json.dumps(sip_payload, indent=2).encode("utf-8")

    import io
    csv_buf = io.StringIO(newline="")
    writer = csv.DictWriter(csv_buf, fieldnames=list(summary_rows[0].keys()))
    writer.writeheader()
    writer.writerows(summary_rows)
    csv_bytes = csv_buf.getvalue().encode("utf-8")

    summary_json = {
        "env": env_info,
        "validation": validation,
        "rss_floor_kb": rss_floor_kb,
        "geomean_time_vs_rust": geomean_vs_rust,
        "geomean_time_vs_rust_ci95": geomean_vs_rust_ci,
        "geomean_time_vs_rust_full": geomean_vs_rust_full,
        "geomean_time_vs_rust_ci95_full": geomean_vs_rust_ci_full,
        "geomean_time_vs_rust_excluding_raytracer": geomean_vs_rust_no_rt,
        "geomean_time_vs_cpp": geomean_vs_cpp,
        "geomean_time_vs_cpp_ci95": geomean_vs_cpp_ci,
        "cpp_static_reference": cpp_static_sizes,
        "workloads": summary_nested,
    }
    json_bytes = json.dumps(summary_json, indent=2).encode("utf-8")

    targets = [("summary.csv", csv_bytes), ("summary.json", json_bytes)]
    if sip_bytes is not None:
        targets.append(("siphash_followup.json", sip_bytes))

    if args.check:
        def _equal_summary_json(actual_bytes: bytes, expected_bytes: bytes) -> bool:
            if actual_bytes == expected_bytes:
                return True
            try:
                actual = json.loads(actual_bytes.decode("utf-8"))
                expected = json.loads(expected_bytes.decode("utf-8"))
            except (UnicodeDecodeError, json.JSONDecodeError):
                return False
            if set(actual.keys()) != set(expected.keys()):
                return False
            full_keys = {"geomean_time_vs_rust_full", "geomean_time_vs_rust_ci95_full"}
            for k in expected:
                if k in full_keys:
                    if set(actual[k].keys()) != set(expected[k].keys()):
                        return False
                    for lk in expected[k]:
                        av, ev = actual[k][lk], expected[k][lk]
                        if isinstance(ev, list) and isinstance(av, list) and len(ev) == len(av):
                            if not all(math.isclose(a, e, rel_tol=1e-14, abs_tol=1e-15) for a, e in zip(av, ev)):
                                return False
                        elif isinstance(ev, (int, float)) and isinstance(av, (int, float)):
                            if not math.isclose(av, ev, rel_tol=1e-14, abs_tol=1e-15):
                                return False
                        elif av != ev:
                            return False
                elif actual[k] != expected[k]:
                    return False
            return True

        mismatches = []
        used_libm_tol = False
        for fname, expected in targets:
            path = out_dir / fname
            if not path.exists():
                mismatches.append(f"MISSING: {path}")
            elif path.read_bytes() != expected:
                if fname == "summary.json" and _equal_summary_json(path.read_bytes(), expected):
                    used_libm_tol = True
                else:
                    mismatches.append(f"DIFFERS: {path}")
        if mismatches:
            raise SystemExit("Reference check FAILED:\n  " + "\n  ".join(mismatches))
        note = " (within 1e-14 libm float tolerance on *_full fields)" if used_libm_tol else " byte-for-byte"
        print(f"OK: {len(targets)} summary files in {out_dir} match raw/{note}.")
        return

    for fname, payload in targets:
        atomic_write_bytes(out_dir / fname, payload)

    rep_counts = sorted({len(items) for items in by_wl.values()})
    rep_label = str(rep_counts[0]) if len(rep_counts) == 1 else f"{rep_counts[0]}-{rep_counts[-1]}"
    print(f"\n=== RATTLEBENCH SUMMARY (CORE, MEDIAN OF {rep_label} REPS, RSS FLOOR={rss_floor_kb:.0f} KB) ===")
    print(f"{'Workload':<14} {'Lang':<13} {'Med(ms)':>8} {'IQR':>6} {'CV%':>5} {'vs Rust [95% CI]':>24} {'RSS(MB)':>8} {'Size(KB)':>9} {'Build(ms)':>10}")
    for wl in core_wls:
        for lang in ["cpp", "cpp_nofma", "rust", "rust_oc", "rattle_o3", "rattle_o3_wp", "go"]:
            if lang not in summary_nested["core"][wl]:
                continue
            r = summary_nested["core"][wl][lang]
            fl = "*" if r["rss_near_floor"] else " "
            ci = f"{r['vs_rust_ratio']:.3f} [{r['vs_rust_ci95_lo']:.3f},{r['vs_rust_ci95_hi']:.3f}]"
            print(f"{wl:<14} {lang:<13} {r['median_ms']:>8.2f} {r['iqr_ms']:>6.2f} {r['cv_pct']:>5.2f} {ci:>24} {r['median_rss_mb']:>7.2f}{fl} {r['stripped_kb']:>9.1f} {r['median_compile_ms']:>10.1f}")
        print("-" * 116)
    print("Geomean vs Rust (all 6, paired 95% CI):", {k: (v, geomean_vs_rust_ci[k]) for k, v in geomean_vs_rust.items()})
    print("Geomean vs Rust (5 excl. raytracer):  ", geomean_vs_rust_no_rt)
    print("Geomean vs C++  (all 6, paired 95% CI):", {k: (v, geomean_vs_cpp_ci[k]) for k, v in geomean_vs_cpp.items()})

    if "extra_stdlib" in summary_nested:
        print("\n=== EXTRAS: STDLIB COMPARISON (SEPARATE FROM COMPILER CODEGEN) ===")
        for wl in sorted(summary_nested["extra_stdlib"].keys()):
            for lang, r in summary_nested["extra_stdlib"][wl].items():
                print(f"{wl:<24} {lang:<10} {r['median_ms']:>8.2f} ms  ({r['median_throughput']:>8.2f} {r['throughput_unit']})  RSS={r['median_rss_mb']:.2f}MB  Build={r['median_compile_ms']:.1f}ms")


if __name__ == "__main__":
    main()
