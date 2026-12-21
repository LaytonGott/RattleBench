#!/usr/bin/env python3
"""Reproducible three-session comparison and sensitivity analysis.

Reads results/ (reference) plus validation/session_{a,b}/ and sanitized 1 Hz
telemetry CSVs under validation/telemetry/. Supports --check for read-only
verification that validation/comparison_report.json matches raw inputs.
"""
import argparse
import csv
import json
import math
import random
import statistics
import sys
from collections import defaultdict
from pathlib import Path

SCRIPT_DIR = Path(__file__).resolve().parent
VAL_DIR = SCRIPT_DIR.parent
REPO_ROOT = VAL_DIR.parent
sys.path.insert(0, str(REPO_ROOT))
sys.path.insert(0, str(REPO_ROOT / "scripts"))
import analyze as az  # noqa: E402
from path_guards import atomic_write_bytes, ensure_unprotected_output  # noqa: E402


def to_float(x):
    try:
        return float(x)
    except (TypeError, ValueError):
        return None


def pct(vals, p):
    if not vals:
        return None
    return az.percentile(sorted(vals), p)


def pearson(xs, ys):
    if len(xs) < 3 or len(xs) != len(ys):
        return None
    mx = statistics.mean(xs)
    my = statistics.mean(ys)
    num = sum((x - mx) * (y - my) for x, y in zip(xs, ys))
    dx = math.sqrt(sum((x - mx) ** 2 for x in xs))
    dy = math.sqrt(sum((y - my) ** 2 for y in ys))
    if dx == 0 or dy == 0:
        return None
    return num / (dx * dy)


def block_bootstrap_ratio_ci(num_by_rep, den_by_rep, rep_to_block, n_boot=2000, alpha=0.05, seed=901):
    """Block-level paired bootstrap: resamples entire 3-rep blocks with replacement."""
    common = sorted(set(num_by_rep.keys()) & set(den_by_rep.keys()))
    blocks = defaultdict(list)
    for rep in common:
        if rep in rep_to_block:
            blocks[rep_to_block[rep]].append(rep)
    bkeys = sorted(blocks.keys())
    if not bkeys:
        return None, None
    rng = random.Random(seed)
    nb = len(bkeys)
    ratios = []
    for _ in range(n_boot):
        chosen = []
        for _ in range(nb):
            chosen.extend(blocks[bkeys[rng.randrange(nb)]])
        nm = az.percentile(sorted(num_by_rep[i] for i in chosen), 0.5)
        dm = az.percentile(sorted(den_by_rep[i] for i in chosen), 0.5)
        ratios.append(nm / dm)
    ratios.sort()
    return az.percentile(ratios, alpha / 2), az.percentile(ratios, 1.0 - alpha / 2)


def block_bootstrap_geomean_ci(wl_pairs, wl_rep_to_block, n_boot=2000, alpha=0.05, seed=902):
    """Workload-stratified block bootstrap preserving 3-rep block structure and pairing."""
    if not wl_pairs:
        return None, None, None
    wl_blocks = []
    point_ratios = []
    for (a, b), r2b in zip(wl_pairs, wl_rep_to_block):
        common = sorted(rep for rep in (set(a.keys()) & set(b.keys())) if rep in r2b)
        bmap = defaultdict(list)
        for rep in common:
            bmap[r2b[rep]].append(rep)
        if not bmap:
            return None, None, None
        wl_blocks.append([bmap[k] for k in sorted(bmap.keys())])
        nm = az.percentile(sorted(a[i] for i in common), 0.5)
        dm = az.percentile(sorted(b[i] for i in common), 0.5)
        point_ratios.append(nm / dm)
    point = math.exp(sum(math.log(x) for x in point_ratios) / len(point_ratios))
    rng = random.Random(seed)
    gms = []
    for _ in range(n_boot):
        rs = []
        for (a, b), blist in zip(wl_pairs, wl_blocks):
            nb = len(blist)
            chosen = []
            for _ in range(nb):
                chosen.extend(blist[rng.randrange(nb)])
            nm = az.percentile(sorted(a[i] for i in chosen), 0.5)
            dm = az.percentile(sorted(b[i] for i in chosen), 0.5)
            rs.append(nm / dm)
        gms.append(math.exp(sum(math.log(x) for x in rs) / len(rs)))
    gms.sort()
    return point, az.percentile(gms, alpha / 2), az.percentile(gms, 1.0 - alpha / 2)


def load_telemetry_csv(path: Path, col_map):
    rows = []
    with path.open(encoding="utf-8-sig") as f:
        for r in csv.DictReader(f):
            em = to_float(r.get("epoch_ms"))
            if em is None:
                continue
            item = {"epoch_ms": em}
            for dst, src in col_map.items():
                item[dst] = to_float(r.get(src))
            rows.append(item)
    rows.sort(key=lambda d: d["epoch_ms"])
    return rows


def window_samples(samples, t0, t1, pad_ms=1000):
    hits = [s for s in samples if (t0 - pad_ms) <= s["epoch_ms"] <= (t1 + pad_ms)]
    if hits:
        return hits
    if not samples:
        return []
    mid = 0.5 * (t0 + t1)
    nearest = min(samples, key=lambda s: abs(s["epoch_ms"] - mid))
    if abs(nearest["epoch_ms"] - mid) <= 5000:
        return [nearest]
    return []


def summarize_series(vals):
    vals = [v for v in vals if v is not None]
    if not vals:
        return None
    return {
        "n": len(vals),
        "min": round(min(vals), 3),
        "median": round(pct(vals, 0.5), 3),
        "mean": round(statistics.mean(vals), 3),
        "stdev": round(statistics.stdev(vals), 3) if len(vals) > 1 else 0.0,
        "p75": round(pct(vals, 0.75), 3),
        "p90": round(pct(vals, 0.90), 3),
        "max": round(max(vals), 3),
    }


def compute_core_geomeans(runs_rows, exclude_wls=()):
    expected_wls = [w for w in az.EXPECTED_CORE_WORKLOADS if w not in exclude_wls]
    by_wl_rep = defaultdict(dict)
    for r in runs_rows:
        if r["phase"] == "measure" and r["suite"] == "core" and r["workload"] not in exclude_wls:
            by_wl_rep[(r["workload"], r["lang"])][int(r["rep"])] = float(r["internal_ns"]) / 1e6
    out = {}
    for lang in ["cpp", "rust", "rust_oc", "rattle_o3", "rattle_o3_wp", "go"]:
        pairs = []
        missing_wls = []
        for w in expected_wls:
            if (w, lang) in by_wl_rep and (w, "rust") in by_wl_rep and (set(by_wl_rep[(w, lang)]) & set(by_wl_rep[(w, "rust")])):
                pairs.append((by_wl_rep[(w, lang)], by_wl_rep[(w, "rust")]))
            else:
                missing_wls.append(w)
        if missing_wls:
            out[lang] = {
                "geomean": None,
                "ci_low": None,
                "ci_high": None,
                "n_wls": len(pairs),
                "expected_wls": len(expected_wls),
                "status": "insufficient_coverage",
                "missing_workloads": missing_wls,
            }
            continue
        gm, lo, hi = az.paired_bootstrap_geomean_ci(pairs)
        out[lang] = {
            "geomean": round(gm, 4) if gm is not None else None,
            "ci_low": round(lo, 4) if lo is not None else None,
            "ci_high": round(hi, 4) if hi is not None else None,
            "n_wls": len(pairs),
        }
    return out


def compute_half_splits(runs_rows):
    h1 = [r for r in runs_rows if r["phase"] == "measure" and 0 <= int(r["rep"]) <= 6]
    h2 = [r for r in runs_rows if r["phase"] == "measure" and 8 <= int(r["rep"]) <= 14]
    return {
        "h1_reps_0_6": compute_core_geomeans(h1),
        "h2_reps_8_14": compute_core_geomeans(h2),
    }


def compute_per_wl_stats(runs_rows):
    by_wl_lang = defaultdict(list)
    by_wl_rep = defaultdict(dict)
    for r in runs_rows:
        if r["phase"] == "measure":
            ms = float(r["internal_ns"]) / 1e6
            by_wl_lang[(r["suite"], r["workload"], r["lang"])].append(r)
            by_wl_rep[(r["suite"], r["workload"], r["lang"])][int(r["rep"])] = ms

    out = {}
    for (suite, wl, lang), rs in sorted(by_wl_lang.items()):
        vals = [float(r["internal_ns"]) / 1e6 for r in rs]
        svals = sorted(vals)
        med = pct(svals, 0.5)
        iqr = pct(svals, 0.75) - pct(svals, 0.25)
        mean = statistics.mean(vals)
        stdev = statistics.stdev(vals) if len(vals) > 1 else 0.0
        cv_pct = 100.0 * stdev / mean if mean > 0 else 0.0
        iqr_pct = 100.0 * iqr / med if med > 0 else 0.0
        ratio, rlo, rhi = None, None, None
        if (suite, wl, "rust") in by_wl_rep:
            num_d = by_wl_rep[(suite, wl, lang)]
            den_d = by_wl_rep[(suite, wl, "rust")]
            common = sorted(set(num_d.keys()) & set(den_d.keys()))
            if common:
                num_med = pct(sorted(num_d[i] for i in common), 0.5)
                rust_med = pct(sorted(den_d[i] for i in common), 0.5)
                ratio = num_med / rust_med if rust_med else None
                rlo, rhi = az.paired_bootstrap_ratio_ci(num_d, den_d)
        cw_ratios = []
        majflt = 0
        minflts = []
        for r in rs:
            wall_s = float(r["wall_ns"]) / 1e9
            cpu_s = float(r["user_s"]) + float(r["sys_s"])
            if wall_s > 0:
                cw_ratios.append(cpu_s / wall_s)
            majflt += int(r["majflt"])
            minflts.append(int(r["minflt"]))
        reps_sorted = sorted(rs, key=lambda x: int(x["rep"]))
        drift_r = pearson([int(x["rep"]) for x in reps_sorted], [float(x["internal_ns"]) / 1e6 for x in reps_sorted])
        h1_vals = [float(x["internal_ns"]) / 1e6 for x in reps_sorted if int(x["rep"]) <= 6]
        h2_vals = [float(x["internal_ns"]) / 1e6 for x in reps_sorted if int(x["rep"]) >= 8]
        h_drift_pct = (100.0 * (pct(h2_vals, 0.5) - pct(h1_vals, 0.5)) / pct(h1_vals, 0.5)) if (h1_vals and h2_vals) else None
        out.setdefault(wl, {})[lang] = {
            "suite": suite,
            "n": len(vals),
            "median_ms": round(med, 3),
            "mean_ms": round(mean, 3),
            "min_ms": round(min(vals), 3),
            "max_ms": round(max(vals), 3),
            "cv_pct": round(cv_pct, 3),
            "iqr_pct": round(iqr_pct, 3),
            "ratio_vs_rust": round(ratio, 4) if ratio is not None else None,
            "ratio_ci_low": round(rlo, 4) if rlo is not None else None,
            "ratio_ci_high": round(rhi, 4) if rhi is not None else None,
            "cpu_wall_median": round(pct(cw_ratios, 0.5), 4) if cw_ratios else None,
            "cpu_wall_min": round(min(cw_ratios), 4) if cw_ratios else None,
            "n_cpu_wall_lt_95": sum(1 for x in cw_ratios if x < 0.95),
            "n_cpu_wall_lt_92": sum(1 for x in cw_ratios if x < 0.92),
            "n_gt_110pct_med": sum(1 for v in vals if v > 1.10 * med),
            "n_gt_125pct_med": sum(1 for v in vals if v > 1.25 * med),
            "majflt_total": majflt,
            "minflt_min": min(minflts) if minflts else 0,
            "minflt_max": max(minflts) if minflts else 0,
            "rep_drift_r": round(drift_r, 3) if drift_r is not None else None,
            "h2_vs_h1_pct": round(h_drift_pct, 2) if h_drift_pct is not None else None,
        }
    return out


def order_balance(runs_rows):
    by_wl_lang = defaultdict(list)
    slots_by_lang = defaultdict(list)
    norm_by_slot = defaultdict(list)
    for r in runs_rows:
        if r["phase"] == "measure" and r["suite"] == "core":
            by_wl_lang[(r["workload"], r["lang"])].append(float(r["internal_ns"]) / 1e6)
            slots_by_lang[r["lang"]].append(int(r["order_idx"]))
    meds = {k: pct(v, 0.5) for k, v in by_wl_lang.items()}
    for r in runs_rows:
        if r["phase"] == "measure" and r["suite"] == "core":
            m = meds[(r["workload"], r["lang"])]
            if m > 0:
                norm_by_slot[int(r["order_idx"])].append((float(r["internal_ns"]) / 1e6) / m)
    return {
        "mean_slot_by_lang": {k: round(statistics.mean(v), 3) for k, v in sorted(slots_by_lang.items())},
        "norm_median_by_slot": {str(k): round(pct(v, 0.5), 4) for k, v in sorted(norm_by_slot.items())},
    }


def build_report(val_dir: Path, ref_dir: Path):
    protocol = json.loads((val_dir / "protocol.json").read_text(encoding="utf-8"))
    flt = protocol["sensitivity_filters_predefined"]["rep_telemetry_stable"]

    win_tel = load_telemetry_csv(
        val_dir / "telemetry" / "win_telemetry.csv",
        {
            "cpu": "cpu_total_pct",
            "intr": "cpu_interrupt_pct",
            "dpc": "cpu_dpc_pct",
            "perf": "cpu_perf_pct",
            "ctxt": "ctx_switches_sec",
            "queue": "proc_queue_len",
            "mem": "avail_mem_mb",
        },
    )
    wsl_tel = load_telemetry_csv(
        val_dir / "telemetry" / "wsl_telemetry.csv",
        {
            "cpu": "wsl_cpu_total_pct",
            "cpu0": "wsl_cpu0_pct",
            "iowait": "wsl_iowait_pct",
            "steal": "wsl_steal_pct",
            "ctxt": "wsl_ctxt_per_s",
            "intr": "wsl_intr_per_s",
            "load1": "wsl_load1",
            "mem": "wsl_mem_avail_mb",
        },
    )

    sessions = {
        "reference": ref_dir,
        "session_a": val_dir / "session_a",
        "session_b": val_dir / "session_b",
    }

    report = {
        "bootstrap_method": "workload_stratified_paired_bootstrap",
        "sessions": {},
        "cross_session_telemetry": {},
        "sensitivity_analyses": {},
        "block_bootstrap_sensitivity": {},
        "cross_session_comparison": {},
    }

    session_spans = {}
    for sname, sdir in sessions.items():
        with (sdir / "raw" / "runs.csv").open(encoding="utf-8") as f:
            runs = list(csv.DictReader(f))
        env = json.loads((sdir / "raw" / "env.json").read_text(encoding="utf-8"))
        val = json.loads((sdir / "raw" / "validation.json").read_text(encoding="utf-8"))
        meas = [r for r in runs if r["phase"] == "measure"]

        s_entry = {
            "seed": env["runner_args"]["seed"],
            "timestamp_utc": env["timestamp_utc"],
            "rss_floor_kb": env.get("rss_floor_kb"),
            "n_measured_rows": len(meas),
            "validation_all_ok": all(v.get("ok", True) for v in val.values() if isinstance(v, dict) and "ok" in v),
            "core_6_geomean": compute_core_geomeans(runs),
            "core_5_geomean_excl_raytracer": compute_core_geomeans(runs, exclude_wls=("02_raytracer",)),
            "half_splits": compute_half_splits(runs),
            "order_balance": order_balance(runs),
            "per_workload": compute_per_wl_stats(runs),
            "total_majflt": sum(int(r["majflt"]) for r in meas),
            "total_cpu_wall_lt_95": sum(
                1 for r in meas
                if float(r["wall_ns"]) > 0 and (float(r["user_s"]) + float(r["sys_s"])) / (float(r["wall_ns"]) / 1e9) < 0.95
            ),
            "total_cpu_wall_lt_92": sum(
                1 for r in meas
                if float(r["wall_ns"]) > 0 and (float(r["user_s"]) + float(r["sys_s"])) / (float(r["wall_ns"]) / 1e9) < 0.92
            ),
        }

        meta_path = sdir / "raw" / "rep_telemetry_meta.csv"
        blocks_path = sdir / "raw" / "blocks.json"
        if meta_path.exists() and blocks_path.exists():
            with meta_path.open(encoding="utf-8") as f:
                meta_rows = list(csv.DictReader(f))
            blocks = json.loads(blocks_path.read_text(encoding="utf-8"))
            meas_meta = [m for m in meta_rows if m["phase"] == "measure"]
            t_min = min(float(m["start_epoch_ms"]) for m in meas_meta)
            t_max = max(float(m["end_epoch_ms"]) for m in meas_meta)
            session_spans[sname] = (t_min, t_max)

            waits = [b["gate_wait_s"] for b in blocks]
            win_ages = [b["gate_info"].get("win_age_ms") for b in blocks if b["gate_info"].get("win_age_ms") is not None]
            wsl_ages = [b["gate_info"].get("wsl_age_ms") for b in blocks if b["gate_info"].get("wsl_age_ms") is not None]
            s_entry["gate_summary"] = {
                "n_blocks": len(blocks),
                "n_pass": sum(1 for b in blocks if b["gate_status"] == "pass"),
                "n_timeout": sum(1 for b in blocks if b["gate_status"] == "timeout"),
                "wait_s_total": round(sum(waits), 2),
                "wait_s_median": round(pct(waits, 0.5), 2),
                "wait_s_max": round(max(waits), 2),
                "win_age_ms_median": round(pct(win_ages, 0.5), 0) if win_ages else None,
                "wsl_age_ms_median": round(pct(wsl_ages, 0.5), 0) if wsl_ages else None,
            }

            meta_idx = {(m["workload"], m["lang"], int(m["rep"])): m for m in meas_meta}
            stable_rows = []
            gate_pass_rows = []
            cpu95_rows = []
            corr_rows = defaultdict(lambda: {"ms": [], "win_cpu": [], "win_perf": [], "win_q": [], "wsl_cpu": []})

            core_meds = {}
            tmp_vals = defaultdict(list)
            for r in meas:
                if r["suite"] == "core":
                    tmp_vals[(r["workload"], r["lang"])].append(float(r["internal_ns"]) / 1e6)
            for k, vs in tmp_vals.items():
                core_meds[k] = pct(vs, 0.5)

            all_norm_ms, all_wc, all_wp, all_wq = [], [], [], []
            n_flagged = 0
            for r in meas:
                m = meta_idx[(r["workload"], r["lang"], int(r["rep"]))]
                t0, t1 = float(m["start_epoch_ms"]), float(m["end_epoch_ms"])
                ws = window_samples(win_tel, t0, t1, pad_ms=1000)
                ls = window_samples(wsl_tel, t0, t1, pad_ms=1000)
                max_wc = max((x["cpu"] for x in ws if x["cpu"] is not None), default=None)
                max_wq = max((x["queue"] for x in ws if x["queue"] is not None), default=None)
                min_wp = min((x["perf"] for x in ws if x["perf"] is not None), default=None)
                mean_wc = statistics.mean([x["cpu"] for x in ws if x["cpu"] is not None]) if ws else None
                mean_wp = statistics.mean([x["perf"] for x in ws if x["perf"] is not None]) if ws else None
                mean_wq = statistics.mean([x["queue"] for x in ws if x["queue"] is not None]) if ws else None
                mean_lc = statistics.mean([x["cpu"] for x in ls if x["cpu"] is not None]) if ls else None

                is_stable = (
                    max_wc is not None and max_wc <= flt["win_cpu_total_max_pct"]
                    and max_wq is not None and max_wq <= flt["win_proc_queue_max"]
                    and min_wp is not None and min_wp >= flt["win_cpu_perf_min_pct"]
                )
                if is_stable:
                    stable_rows.append(r)
                else:
                    n_flagged += 1
                if m["gate_status"] == "pass":
                    gate_pass_rows.append(r)
                if float(r["wall_ns"]) > 0 and (float(r["user_s"]) + float(r["sys_s"])) / (float(r["wall_ns"]) / 1e9) >= 0.95:
                    cpu95_rows.append(r)

                ms = float(r["internal_ns"]) / 1e6
                if mean_wc is not None:
                    corr_rows[r["workload"]]["ms"].append(ms)
                    corr_rows[r["workload"]]["win_cpu"].append(mean_wc)
                    corr_rows[r["workload"]]["win_perf"].append(mean_wp)
                    corr_rows[r["workload"]]["win_q"].append(mean_wq)
                    corr_rows[r["workload"]]["wsl_cpu"].append(mean_lc or 0.0)
                    if r["suite"] == "core" and core_meds[(r["workload"], r["lang"])] > 0:
                        all_norm_ms.append(ms / core_meds[(r["workload"], r["lang"])])
                        all_wc.append(mean_wc)
                        all_wp.append(mean_wp)
                        all_wq.append(mean_wq)

            w_slice = [x for x in win_tel if t_min <= x["epoch_ms"] <= t_max]
            l_slice = [x for x in wsl_tel if t_min <= x["epoch_ms"] <= t_max]
            report["cross_session_telemetry"][sname] = {
                "duration_s": round((t_max - t_min) / 1000.0, 1),
                "win_cpu_total_pct": summarize_series([x["cpu"] for x in w_slice]),
                "win_cpu_perf_pct": summarize_series([x["perf"] for x in w_slice]),
                "win_proc_queue_len": summarize_series([x["queue"] for x in w_slice]),
                "win_ctx_switches_sec": summarize_series([x["ctxt"] for x in w_slice]),
                "wsl_cpu_total_pct": summarize_series([x["cpu"] for x in l_slice]),
                "wsl_cpu0_pct": summarize_series([x["cpu0"] for x in l_slice]),
                "wsl_steal_pct": summarize_series([x["steal"] for x in l_slice]),
                "wsl_ctxt_per_s": summarize_series([x["ctxt"] for x in l_slice]),
            }
            s_entry["telemetry_correlations"] = {
                "core_norm_time_vs_win_cpu_r": round(pearson(all_norm_ms, all_wc), 3) if pearson(all_norm_ms, all_wc) is not None else None,
                "core_norm_time_vs_win_perf_r": round(pearson(all_norm_ms, all_wp), 3) if pearson(all_norm_ms, all_wp) is not None else None,
                "core_norm_time_vs_win_queue_r": round(pearson(all_norm_ms, all_wq), 3) if pearson(all_norm_ms, all_wq) is not None else None,
                "by_workload_win_cpu_r": {
                    w: round(pearson(d["ms"], d["win_cpu"]), 3) if pearson(d["ms"], d["win_cpu"]) is not None else None
                    for w, d in sorted(corr_rows.items())
                },
            }
            report["sensitivity_analyses"][sname] = {
                "all_reps": {
                    "n_rows": len(meas),
                    "core_6_geomean": s_entry["core_6_geomean"],
                    "core_5_geomean": s_entry["core_5_geomean_excl_raytracer"],
                },
                "rep_telemetry_stable": {
                    "n_rows_kept": len(stable_rows),
                    "n_rows_flagged": n_flagged,
                    "pct_kept": round(100.0 * len(stable_rows) / len(meas), 1),
                    "core_6_geomean": compute_core_geomeans(stable_rows),
                    "core_5_geomean": compute_core_geomeans(stable_rows, exclude_wls=("02_raytracer",)),
                },
                "block_gate_pass": {
                    "n_rows_kept": len(gate_pass_rows),
                    "pct_kept": round(100.0 * len(gate_pass_rows) / len(meas), 1),
                    "core_6_geomean": compute_core_geomeans(gate_pass_rows),
                    "core_5_geomean": compute_core_geomeans(gate_pass_rows, exclude_wls=("02_raytracer",)),
                },
                "cpu_wall_ge_95": {
                    "n_rows_kept": len(cpu95_rows),
                    "pct_kept": round(100.0 * len(cpu95_rows) / len(meas), 1),
                    "core_6_geomean": compute_core_geomeans(cpu95_rows),
                    "core_5_geomean": compute_core_geomeans(cpu95_rows, exclude_wls=("02_raytracer",)),
                },
            }

            # Block-resampling sensitivity analysis (5 blocks of 3 reps per workload)
            by_wl_rep_ms = defaultdict(dict)
            for r in meas:
                by_wl_rep_ms[(r["suite"], r["workload"], r["lang"])][int(r["rep"])] = float(r["internal_ns"]) / 1e6
            wl_r2b = defaultdict(dict)
            for m in meas_meta:
                wl_r2b[m["workload"]][int(m["rep"])] = int(m["block_id"])
            core_wls = sorted({w for su, w, _ in by_wl_rep_ms if su == "core"})
            core_wls_no_rt = [w for w in core_wls if w != "02_raytracer"]
            blk_c6 = {}
            blk_c5 = {}
            for lang in ["cpp", "rust_oc", "rattle_o3", "rattle_o3_wp", "go"]:
                p6 = [(by_wl_rep_ms[("core", w, lang)], by_wl_rep_ms[("core", w, "rust")]) for w in core_wls]
                r6 = [wl_r2b[w] for w in core_wls]
                rep6 = s_entry["core_6_geomean"][lang]
                if len(core_wls) == len(az.EXPECTED_CORE_WORKLOADS):
                    pt6, b6_lo, b6_hi = block_bootstrap_geomean_ci(p6, r6)
                else:
                    pt6, b6_lo, b6_hi = None, None, None
                if pt6 is None or b6_lo is None or b6_hi is None:
                    blk_c6[lang] = {
                        "geomean": None,
                        "rep_ci95": [rep6["ci_low"], rep6["ci_high"]],
                        "block_ci95": [None, None],
                        "width_diff": None,
                        "status": "insufficient_coverage",
                    }
                else:
                    blk_c6[lang] = {
                        "geomean": round(pt6, 4),
                        "rep_ci95": [rep6["ci_low"], rep6["ci_high"]],
                        "block_ci95": [round(b6_lo, 4), round(b6_hi, 4)],
                        "width_diff": round((b6_hi - b6_lo) - (rep6["ci_high"] - rep6["ci_low"]), 4),
                    }
                p5 = [(by_wl_rep_ms[("core", w, lang)], by_wl_rep_ms[("core", w, "rust")]) for w in core_wls_no_rt]
                r5 = [wl_r2b[w] for w in core_wls_no_rt]
                rep5 = s_entry["core_5_geomean_excl_raytracer"][lang]
                if len(core_wls_no_rt) == len(az.EXPECTED_CORE_WORKLOADS) - 1:
                    pt5, b5_lo, b5_hi = block_bootstrap_geomean_ci(p5, r5)
                else:
                    pt5, b5_lo, b5_hi = None, None, None
                if pt5 is None or b5_lo is None or b5_hi is None:
                    blk_c5[lang] = {
                        "geomean": None,
                        "rep_ci95": [rep5["ci_low"], rep5["ci_high"]],
                        "block_ci95": [None, None],
                        "width_diff": None,
                        "status": "insufficient_coverage",
                    }
                else:
                    blk_c5[lang] = {
                        "geomean": round(pt5, 4),
                        "rep_ci95": [rep5["ci_low"], rep5["ci_high"]],
                        "block_ci95": [round(b5_lo, 4), round(b5_hi, 4)],
                        "width_diff": round((b5_hi - b5_lo) - (rep5["ci_high"] - rep5["ci_low"]), 4),
                    }
            blk_wl = {}
            for su, w, lang in sorted(by_wl_rep_ms.keys()):
                if lang == "rust" or (su, w, "rust") not in by_wl_rep_ms:
                    continue
                if lang not in ("cpp", "rattle_o3", "rattle_o3_wp", "go", "rust_oc"):
                    continue
                blo, bhi = block_bootstrap_ratio_ci(by_wl_rep_ms[(su, w, lang)], by_wl_rep_ms[(su, w, "rust")], wl_r2b[w])
                wst = s_entry["per_workload"][w][lang]
                blk_wl.setdefault(w, {})[lang] = {
                    "ratio": wst["ratio_vs_rust"],
                    "rep_ci95": [wst["ratio_ci_low"], wst["ratio_ci_high"]],
                    "block_ci95": [round(blo, 4), round(bhi, 4)],
                    "width_diff": round((bhi - blo) - (wst["ratio_ci_high"] - wst["ratio_ci_low"]), 4),
                }
            report["block_bootstrap_sensitivity"][sname] = {
                "n_blocks_per_workload": 5,
                "block_size_reps": 3,
                "core_6_geomean": blk_c6,
                "core_5_geomean_excl_raytracer": blk_c5,
                "per_workload": blk_wl,
            }
        else:
            cpu95_rows = [
                r for r in meas
                if float(r["wall_ns"]) > 0 and (float(r["user_s"]) + float(r["sys_s"])) / (float(r["wall_ns"]) / 1e9) >= 0.95
            ]
            report["sensitivity_analyses"][sname] = {
                "all_reps": {
                    "n_rows": len(meas),
                    "core_6_geomean": s_entry["core_6_geomean"],
                    "core_5_geomean": s_entry["core_5_geomean_excl_raytracer"],
                },
                "cpu_wall_ge_95": {
                    "n_rows_kept": len(cpu95_rows),
                    "pct_kept": round(100.0 * len(cpu95_rows) / len(meas), 1),
                    "core_6_geomean": compute_core_geomeans(cpu95_rows),
                    "core_5_geomean": compute_core_geomeans(cpu95_rows, exclude_wls=("02_raytracer",)),
                },
            }
        report["sessions"][sname] = s_entry

    if "session_a" in session_spans and "session_b" in session_spans:
        cd0, cd1 = session_spans["session_a"][1], session_spans["session_b"][0]
        w_cd = [x for x in win_tel if cd0 < x["epoch_ms"] < cd1]
        l_cd = [x for x in wsl_tel if cd0 < x["epoch_ms"] < cd1]
        report["cross_session_telemetry"]["cooldown_between_a_and_b"] = {
            "duration_s": round((cd1 - cd0) / 1000.0, 1),
            "win_cpu_total_pct": summarize_series([x["cpu"] for x in w_cd]),
            "win_cpu_perf_pct": summarize_series([x["perf"] for x in w_cd]),
            "win_proc_queue_len": summarize_series([x["queue"] for x in w_cd]),
            "wsl_cpu_total_pct": summarize_series([x["cpu"] for x in l_cd]),
        }

    gm_swings = {}
    gm5_swings = {}
    for lang in ["cpp", "rust_oc", "rattle_o3", "rattle_o3_wp", "go"]:
        vals = [report["sessions"][s]["core_6_geomean"][lang]["geomean"] for s in ("reference", "session_a", "session_b")]
        gm_swings[lang] = {
            "reference": vals[0], "session_a": vals[1], "session_b": vals[2],
            "span": round(max(vals) - min(vals), 4),
            "pct_span_vs_ref": round(100.0 * (max(vals) - min(vals)) / vals[0], 2),
        }
        v5 = [report["sessions"][s]["core_5_geomean_excl_raytracer"][lang]["geomean"] for s in ("reference", "session_a", "session_b")]
        gm5_swings[lang] = {
            "reference": v5[0], "session_a": v5[1], "session_b": v5[2],
            "span": round(max(v5) - min(v5), 4),
            "pct_span_vs_ref": round(100.0 * (max(v5) - min(v5)) / v5[0], 2),
        }

    wl_swings = {}
    for wl in sorted(report["sessions"]["reference"]["per_workload"].keys()):
        wl_swings[wl] = {}
        for lang in sorted(report["sessions"]["reference"]["per_workload"][wl].keys()):
            ms_list = [report["sessions"][s]["per_workload"][wl][lang]["median_ms"] for s in ("reference", "session_a", "session_b")]
            rt_list = [report["sessions"][s]["per_workload"][wl][lang]["ratio_vs_rust"] for s in ("reference", "session_a", "session_b")]
            wl_swings[wl][lang] = {
                "ms": {"ref": ms_list[0], "a": ms_list[1], "b": ms_list[2], "pct_span": round(100.0 * (max(ms_list) - min(ms_list)) / ms_list[0], 2)},
                "ratio": {"ref": rt_list[0], "a": rt_list[1], "b": rt_list[2], "span": round(max(rt_list) - min(rt_list), 4) if all(x is not None for x in rt_list) else None},
            }

    report["cross_session_comparison"] = {
        "core_6_geomean_swings": gm_swings,
        "core_5_geomean_swings": gm5_swings,
        "per_workload_swings": wl_swings,
    }
    return report


def main():
    p = argparse.ArgumentParser()
    p.add_argument("--validation-dir", type=Path, default=VAL_DIR)
    p.add_argument("--reference-dir", type=Path, default=REPO_ROOT / "results")
    p.add_argument("--check", action="store_true", help="Read-only: verify comparison_report.json matches inputs byte-for-byte")
    args = p.parse_args()

    out_path = args.validation_dir.resolve() / "comparison_report.json"
    if not args.check:
        ensure_unprotected_output(out_path, REPO_ROOT, allow_validation_file=(out_path == (VAL_DIR / "comparison_report.json").resolve()))
    expected = (json.dumps(build_report(args.validation_dir, args.reference_dir), indent=2) + "\n").encode("utf-8")
    if args.check:
        if not out_path.exists():
            raise SystemExit(f"MISSING: {out_path}")
        if out_path.read_bytes() != expected:
            raise SystemExit(f"DIFFERS: {out_path}")
        print(f"OK: {out_path} matches raw three-session inputs byte-for-byte.")
        return
    atomic_write_bytes(out_path, expected)
    print(f"Wrote {out_path}")


if __name__ == "__main__":
    main()
