#!/usr/bin/env python3
"""Metadata-driven P1 compile-latency analysis and verification script.

Reads canonical archive layout under <data-dir>:
  - raw/results.csv
  - raw/env_meta.json
  - telemetry/run_win.csv (optional pair with run_wsl.csv)
  - telemetry/run_wsl.csv (optional pair with run_win.csv)
  - logs/preflight.json (optional)

Produces or verifies (read-only with --check):
  - results_with_telemetry.csv
  - analysis.json
  - ANALYSIS.md

Protocol vs. analysis choices:
  PREREG.md specifies (a) flagging rows overlapping host CPU > 30% without
  dropping observations, and (b) 5,000-resample 95% bootstrap CIs. It does not
  explicitly prescribe +/-1,000 ms padding, a 5,000 ms fallback, or independent
  vs. paired resampling; those are documented as analysis choices.

Telemetry handling:
  - When both telemetry CSVs are absent, analysis proceeds with telemetry
    marked unavailable and dependent sensitivity sections omitted. Reference
    telemetry is never substituted.
  - When only one telemetry CSV is present, or when either file is empty,
    missing required columns, or contains malformed/non-finite values, analysis
    fails with ValueError.
  - When telemetry is present, every row is assigned one mutually exclusive
    internal-window state using samples strictly inside
    [start_epoch_ms, end_epoch_ms]:
      * observed_low_le_30: >=1 internal sample, max <= 30%
      * observed_high_gt_30: >=1 internal sample, max > 30%
      * unknown_no_internal_sample: 0 internal samples (never labeled clean)

Telemetry sensitivity views (when telemetry is available):
  1. padded_le_30_or_unknown (+/-1,000 ms padded neighborhood <= 30%; retains
     unknown_no_internal_sample rows whose neighborhood stayed <= 30%)
  2. excluding_confirmed_high_retains_unknown (excludes only
     observed_high_gt_30; retains both observed_low_le_30 and unknown rows)
  3. observed_low_only (descriptive only: reports sample counts and point
     estimates where available; suppresses inferential CIs and verdicts)
"""
from __future__ import annotations

import argparse
import csv
import difflib
import io
import json
import math
import random
import re
import statistics
import sys
from collections import Counter, defaultdict
from pathlib import Path

HERE = Path(__file__).resolve().parent
DEFAULT_DATA_DIR = HERE.parent

N_BOOT = 5000
ALPHA = 0.05
BOOT_SEED = 20261221
HOST_LOAD_THRESHOLD = 30.0
PAD_MS = 1000.0
FALLBACK_MS = 5000.0
O1_BORDERLINE_TOL = 0.25
O2_BORDERLINE_TOL_MS = 10.0
OUTPUT_FILENAMES = ("results_with_telemetry.csv", "analysis.json", "ANALYSIS.md")

REQUIRED_CSV_FIELDS = (
    "start_epoch_ms",
    "end_epoch_ms",
    "outer_start_epoch_ms",
    "outer_end_epoch_ms",
    "tool",
    "mode",
    "size",
    "layout",
    "rep",
    "is_warmup",
    "cores",
    "cpu_list",
    "wall_ns",
    "compiler_wall_ns",
    "fsync_ns",
    "edit_to_bin_ns",
    "timing_boundary",
    "resource_scope",
    "max_rss_kb",
    "exit_code",
    "bin_sha256",
    "run_check",
    "expected_checksum",
    "actual_checksum",
    "actual_lines",
)

REQUIRED_META_FIELDS = (
    "label",
    "timestamp_utc",
    "rustc_version",
    "cargo_version",
    "cpu_map",
    "sizes",
    "layouts",
    "cores",
    "reps",
    "warmups",
    "seed",
    "modes",
    "expected_total_rows",
    "lock_info",
    "timing_boundaries",
    "resource_accounting_limitations",
)


def percentile(sorted_vals: list[float], p: float) -> float:
    if not sorted_vals:
        return 0.0
    k = (len(sorted_vals) - 1) * p
    f = math.floor(k)
    c = math.ceil(k)
    if f == c:
        return sorted_vals[int(k)]
    return sorted_vals[f] * (c - k) + sorted_vals[c] * (k - f)


def boot_median_ci(
    vals: list[float], rng: random.Random, n_boot: int = N_BOOT, alpha: float = ALPHA
) -> tuple[float | None, float | None, float | None]:
    if not vals:
        return None, None, None
    s = sorted(vals)
    med = percentile(s, 0.5)
    n = len(vals)
    if n == 1:
        return med, med, med
    boots = []
    for _ in range(n_boot):
        samp = sorted(vals[rng.randrange(n)] for _ in range(n))
        boots.append(percentile(samp, 0.5))
    boots.sort()
    return med, percentile(boots, alpha / 2), percentile(boots, 1.0 - alpha / 2)


def boot_ratio_of_medians_ci(
    num: list[float],
    den: list[float],
    rng: random.Random,
    n_boot: int = N_BOOT,
    alpha: float = ALPHA,
) -> tuple[float | None, float | None, float | None]:
    if not num or not den:
        return None, None, None
    nm = percentile(sorted(num), 0.5)
    dm = percentile(sorted(den), 0.5)
    if dm == 0:
        return None, None, None
    point = nm / dm
    n1, n2 = len(num), len(den)
    if n1 == 1 and n2 == 1:
        return point, point, point
    boots = []
    for _ in range(n_boot):
        s1 = sorted(num[rng.randrange(n1)] for _ in range(n1))
        s2 = sorted(den[rng.randrange(n2)] for _ in range(n2))
        b_den = percentile(s2, 0.5)
        if b_den > 0:
            boots.append(percentile(s1, 0.5) / b_den)
    boots.sort()
    return point, percentile(boots, alpha / 2), percentile(boots, 1.0 - alpha / 2)


def boot_diff_of_medians_ci(
    a: list[float],
    b: list[float],
    rng: random.Random,
    n_boot: int = N_BOOT,
    alpha: float = ALPHA,
) -> tuple[float | None, float | None, float | None]:
    if not a or not b:
        return None, None, None
    point = percentile(sorted(a), 0.5) - percentile(sorted(b), 0.5)
    n1, n2 = len(a), len(b)
    if n1 == 1 and n2 == 1:
        return point, point, point
    boots = []
    for _ in range(n_boot):
        s1 = sorted(a[rng.randrange(n1)] for _ in range(n1))
        s2 = sorted(b[rng.randrange(n2)] for _ in range(n2))
        boots.append(percentile(s1, 0.5) - percentile(s2, 0.5))
    boots.sort()
    return point, percentile(boots, alpha / 2), percentile(boots, 1.0 - alpha / 2)


def boot_paired_ratio_of_medians_ci(
    num_by_rep: dict[int, float],
    den_by_rep: dict[int, float],
    rng: random.Random,
    n_boot: int = N_BOOT,
    alpha: float = ALPHA,
) -> tuple[float | None, float | None, float | None, int]:
    common = sorted(set(num_by_rep) & set(den_by_rep))
    if not common:
        return None, None, None, 0
    num = [num_by_rep[r] for r in common]
    den = [den_by_rep[r] for r in common]
    nm = percentile(sorted(num), 0.5)
    dm = percentile(sorted(den), 0.5)
    if dm == 0:
        return None, None, None, len(common)
    point = nm / dm
    n = len(common)
    if n == 1:
        return point, point, point, n
    boots = []
    for _ in range(n_boot):
        idxs = [rng.randrange(n) for _ in range(n)]
        s1 = sorted(num[i] for i in idxs)
        s2 = sorted(den[i] for i in idxs)
        b_den = percentile(s2, 0.5)
        if b_den > 0:
            boots.append(percentile(s1, 0.5) / b_den)
    boots.sort()
    return point, percentile(boots, alpha / 2), percentile(boots, 1.0 - alpha / 2), n


def boot_paired_diff_of_medians_ci(
    a_by_rep: dict[int, float],
    b_by_rep: dict[int, float],
    rng: random.Random,
    n_boot: int = N_BOOT,
    alpha: float = ALPHA,
) -> tuple[float | None, float | None, float | None, int]:
    common = sorted(set(a_by_rep) & set(b_by_rep))
    if not common:
        return None, None, None, 0
    a = [a_by_rep[r] for r in common]
    b = [b_by_rep[r] for r in common]
    point = percentile(sorted(a), 0.5) - percentile(sorted(b), 0.5)
    n = len(common)
    if n == 1:
        return point, point, point, n
    boots = []
    for _ in range(n_boot):
        idxs = [rng.randrange(n) for _ in range(n)]
        s1 = sorted(a[i] for i in idxs)
        s2 = sorted(b[i] for i in idxs)
        boots.append(percentile(s1, 0.5) - percentile(s2, 0.5))
    boots.sort()
    return point, percentile(boots, alpha / 2), percentile(boots, 1.0 - alpha / 2), n


def _parse_finite_float(raw: str | None, field: str, path: Path, row_idx: int) -> float:
    if raw is None or raw.strip() == "":
        raise ValueError(f"Telemetry file {path} row {row_idx} missing value for '{field}'")
    try:
        val = float(raw)
    except ValueError as exc:
        raise ValueError(
            f"Telemetry file {path} row {row_idx} has non-numeric value {raw!r} for '{field}'"
        ) from exc
    if not math.isfinite(val):
        raise ValueError(
            f"Telemetry file {path} row {row_idx} has non-finite value {raw!r} for '{field}'"
        )
    return val


def load_telemetry(path: Path, cols: dict[str, str]) -> list[dict]:
    rows = []
    with path.open(encoding="utf-8-sig") as f:
        reader = csv.DictReader(f)
        if reader.fieldnames is None:
            raise ValueError(f"Telemetry file has no header: {path}")
        for col in ["epoch_ms", *cols.values()]:
            if col not in reader.fieldnames:
                raise ValueError(f"Telemetry file {path} missing required column '{col}'")
        for row_idx, r in enumerate(reader, start=1):
            em = _parse_finite_float(r.get("epoch_ms"), "epoch_ms", path, row_idx)
            if em <= 0:
                raise ValueError(
                    f"Telemetry file {path} row {row_idx} has non-positive epoch_ms={em}"
                )
            item: dict[str, float] = {"epoch_ms": em}
            for dst, src in cols.items():
                val = _parse_finite_float(r.get(src), src, path, row_idx)
                if val < 0:
                    raise ValueError(
                        f"Telemetry file {path} row {row_idx} has negative value {val} for '{src}'"
                    )
                item[dst] = val
            rows.append(item)
    if not rows:
        raise ValueError(f"Telemetry file contains zero data rows: {path}")
    rows.sort(key=lambda x: x["epoch_ms"])
    return rows


def window_max(
    samples: list[dict],
    t0: float,
    t1: float,
    key: str,
    pad_ms: float = PAD_MS,
    fallback_ms: float = FALLBACK_MS,
) -> tuple[float | None, int, str]:
    hits = [
        float(s[key])
        for s in samples
        if (t0 - pad_ms) <= float(s["epoch_ms"]) <= (t1 + pad_ms) and s[key] is not None
    ]
    if hits:
        return max(hits), len(hits), "overlap"
    if not samples:
        return None, 0, "no_samples"
    if fallback_ms <= 0:
        return None, 0, "no_strict_overlap"
    mid = 0.5 * (t0 + t1)
    nearest = min(samples, key=lambda s: abs(float(s["epoch_ms"]) - mid))
    if nearest[key] is not None and abs(float(nearest["epoch_ms"]) - mid) <= fallback_ms:
        return float(nearest[key]), 1, "nearest_5s"
    return None, 0, "gap"


def classify_telemetry_join(
    samples: list[dict],
    t0: float,
    t1: float,
    key: str,
    threshold: float = HOST_LOAD_THRESHOLD,
    pad_ms: float = PAD_MS,
    fallback_ms: float = FALLBACK_MS,
) -> dict:
    strict_hits = [
        float(s[key])
        for s in samples
        if t0 <= float(s["epoch_ms"]) <= t1 and s[key] is not None
    ]
    padded_hits = [
        float(s[key])
        for s in samples
        if (t0 - pad_ms) <= float(s["epoch_ms"]) <= (t1 + pad_ms) and s[key] is not None
    ]
    strict_max = max(strict_hits) if strict_hits else None
    padded_max, padded_n, padded_src = window_max(
        samples, t0, t1, key, pad_ms=pad_ms, fallback_ms=fallback_ms
    )

    if not strict_hits:
        load_state = "unknown_no_internal_sample"
        strict_gt = False
    elif strict_max is not None and strict_max > threshold:
        load_state = "observed_high_gt_30"
        strict_gt = True
    else:
        load_state = "observed_low_le_30"
        strict_gt = False

    padded_gt = bool(padded_hits and max(padded_hits) > threshold)
    fallback_gt = bool(
        not padded_hits
        and padded_src == "nearest_5s"
        and padded_max is not None
        and padded_max > threshold
    )

    if strict_gt:
        category = "observed_high_strict_overlap"
    elif strict_hits:
        category = "observed_low_strict_overlap"
    elif padded_gt:
        category = "unknown_internal_proximity_gt_30"
    elif fallback_gt:
        category = "unknown_internal_nearest_5s_gt_30"
    elif padded_hits:
        category = "unknown_internal_padded_le_30"
    elif padded_src == "nearest_5s":
        category = "unknown_internal_nearest_5s_le_30"
    else:
        category = "unknown_internal_gap"

    return {
        "load_state": load_state,
        "padded_max": padded_max,
        "padded_n": padded_n,
        "padded_src": padded_src,
        "padded_flag": bool(padded_max is not None and padded_max > threshold),
        "strict_max": strict_max,
        "strict_n": len(strict_hits),
        "strict_flag": strict_gt,
        "category": category,
    }


def verdict_o1(lo: float | None, hi: float | None) -> str:
    if lo is None or hi is None:
        return "insufficient_data"
    if lo >= 10.0:
        return "met"
    if hi < 10.0:
        return "not_met"
    return "inconclusive"


def verdict_o2(lo: float | None, hi: float | None) -> str:
    if lo is None or hi is None:
        return "insufficient_data"
    if hi < 100.0:
        return "met"
    if lo > 100.0:
        return "not_met"
    return "inconclusive"


def summarize_tel(samples: list[dict], key: str) -> dict | None:
    vals = sorted(float(s[key]) for s in samples if s[key] is not None)
    if not vals:
        return None
    return {
        "n": len(vals),
        "min": round(vals[0], 3),
        "median": round(percentile(vals, 0.5), 3),
        "mean": round(statistics.mean(vals), 3),
        "p90": round(percentile(vals, 0.9), 3),
        "max": round(vals[-1], 3),
    }


def summarize_gaps_ms(samples: list[dict]) -> dict | None:
    if len(samples) < 2:
        return None
    gaps = sorted(
        float(samples[i + 1]["epoch_ms"]) - float(samples[i]["epoch_ms"])
        for i in range(len(samples) - 1)
    )
    return {
        "n_intervals": len(gaps),
        "min_ms": round(gaps[0], 1),
        "median_ms": round(percentile(gaps, 0.5), 1),
        "p90_ms": round(percentile(gaps, 0.9), 1),
        "max_ms": round(gaps[-1], 1),
    }


def _parse_strict_int(raw: str | None, field: str, row_idx: int) -> int:
    if raw is None or raw.strip() == "":
        raise ValueError(f"Row {row_idx} missing integer field '{field}'")
    try:
        return int(raw)
    except ValueError as exc:
        raise ValueError(f"Row {row_idx} has invalid integer {raw!r} for '{field}'") from exc


def load_and_validate_inputs(
    data_dir: Path,
    require_telemetry: bool = False,
) -> tuple[dict, list[dict], list[dict] | None, list[dict] | None, dict]:
    raw_dir = data_dir / "raw"
    tel_dir = data_dir / "telemetry"
    meta_path = raw_dir / "env_meta.json"
    csv_path = raw_dir / "results.csv"
    win_path = tel_dir / "run_win.csv"
    wsl_path = tel_dir / "run_wsl.csv"
    preflight_path = data_dir / "logs" / "preflight.json"

    for req in (meta_path, csv_path):
        if not req.is_file():
            raise ValueError(f"Required input file not found: {req}")

    env_meta = json.loads(meta_path.read_text(encoding="utf-8"))
    if not isinstance(env_meta, dict):
        raise ValueError("env_meta.json must contain a JSON object")
    missing_meta = [k for k in REQUIRED_META_FIELDS if k not in env_meta]
    if missing_meta:
        raise ValueError(f"env_meta.json missing required fields: {missing_meta}")

    expected_reps = int(env_meta["reps"])
    expected_warmups = int(env_meta["warmups"])
    if expected_reps < 1 or expected_warmups < 0:
        raise ValueError(
            f"Invalid env_meta reps/warmups: reps={expected_reps}, warmups={expected_warmups}"
        )
    expected_sizes = sorted(int(s) for s in env_meta["sizes"])
    expected_layouts = sorted(str(x) for x in env_meta["layouts"])
    expected_cores = sorted(int(c) for c in env_meta["cores"])
    expected_modes = sorted(str(m) for m in env_meta["modes"])
    if not (expected_sizes and expected_layouts and expected_cores and expected_modes):
        raise ValueError("env_meta sizes/layouts/cores/modes must all be non-empty")

    cpu_map = env_meta["cpu_map"]
    if not isinstance(cpu_map, dict) or not cpu_map:
        raise ValueError("env_meta cpu_map must be a non-empty object")
    for c in expected_cores:
        if str(c) not in cpu_map or not str(cpu_map[str(c)]).strip():
            raise ValueError(f"env_meta cpu_map missing mapping for core count {c}")
    expected_n_cfg = (
        len(expected_sizes) * len(expected_layouts) * len(expected_cores) * len(expected_modes)
    )
    expected_total = int(env_meta["expected_total_rows"])
    computed_total = expected_n_cfg * (expected_reps + expected_warmups)
    if expected_total != computed_total:
        raise ValueError(
            f"env_meta expected_total_rows ({expected_total}) does not match matrix total ({computed_total})"
        )

    preflight: dict = {}
    if preflight_path.is_file():
        loaded = json.loads(preflight_path.read_text(encoding="utf-8"))
        if isinstance(loaded, dict):
            preflight = loaded

    with csv_path.open(encoding="utf-8") as f:
        reader = csv.DictReader(f)
        if reader.fieldnames is None:
            raise ValueError(f"CSV has no header: {csv_path}")
        missing_cols = [c for c in REQUIRED_CSV_FIELDS if c not in reader.fieldnames]
        if missing_cols:
            raise ValueError(f"results.csv missing required columns: {missing_cols}")
        rows = list(reader)

    if not rows:
        raise ValueError("results.csv contains zero rows")
    if len(rows) != expected_total:
        raise ValueError(
            f"Row count mismatch: got {len(rows)}, env_meta expects {expected_total}"
        )

    size_set = set(expected_sizes)
    layout_set = set(expected_layouts)
    core_set = set(expected_cores)
    mode_set = set(expected_modes)
    seen_keys: set[tuple] = set()
    meas_reps: dict[tuple, set[int]] = defaultdict(set)
    warm_reps: dict[tuple, set[int]] = defaultdict(set)

    for i, r in enumerate(rows):
        if r["exit_code"] != "0":
            raise ValueError(
                f"Integrity failure at row {i}: non-zero exit_code={r['exit_code']!r} (mode={r['mode']})"
            )
        if r["run_check"] != "PASS":
            raise ValueError(
                f"Integrity failure at row {i}: run_check={r['run_check']!r} (mode={r['mode']})"
            )
        exp_chk = (r.get("expected_checksum") or "").strip()
        act_chk = (r.get("actual_checksum") or "").strip()
        if not exp_chk or not act_chk:
            raise ValueError(
                f"Integrity failure at row {i}: missing checksum (expected={exp_chk!r}, actual={act_chk!r})"
            )
        if act_chk != exp_chk:
            raise ValueError(
                f"Integrity failure at row {i}: checksum mismatch (expected={exp_chk!r}, actual={act_chk!r})"
            )

        sz = _parse_strict_int(r.get("size"), "size", i)
        lay = r["layout"]
        c = _parse_strict_int(r.get("cores"), "cores", i)
        mode = r["mode"]
        if sz not in size_set:
            raise ValueError(f"Unexpected size {sz} at row {i}; expected one of {expected_sizes}")
        if lay not in layout_set:
            raise ValueError(f"Unexpected layout {lay!r} at row {i}; expected one of {expected_layouts}")
        if c not in core_set:
            raise ValueError(f"Unexpected core count {c} at row {i}; expected one of {expected_cores}")
        if mode not in mode_set:
            raise ValueError(f"Unexpected mode {mode!r} at row {i}; expected one of {expected_modes}")

        expected_cpulist = str(cpu_map[str(c)])
        if r["cpu_list"] != expected_cpulist:
            raise ValueError(
                f"CPU mapping mismatch at row {i}: cores={c} has cpu_list={r['cpu_list']!r}, "
                f"expected {expected_cpulist!r}"
            )

        is_warmup = _parse_strict_int(r.get("is_warmup"), "is_warmup", i)
        if is_warmup not in (0, 1):
            raise ValueError(f"Invalid is_warmup={is_warmup} at row {i}; expected 0 or 1")
        rep = _parse_strict_int(r.get("rep"), "rep", i)

        wall_ns = _parse_strict_int(r.get("wall_ns"), "wall_ns", i)
        comp_ns = _parse_strict_int(r.get("compiler_wall_ns"), "compiler_wall_ns", i)
        fsync_ns = _parse_strict_int(r.get("fsync_ns"), "fsync_ns", i)
        e2b_ns = _parse_strict_int(r.get("edit_to_bin_ns"), "edit_to_bin_ns", i)
        if wall_ns <= 0 or e2b_ns <= 0:
            raise ValueError(
                f"Invalid timing value at row {i}: wall_ns={wall_ns}, edit_to_bin_ns={e2b_ns} (must be > 0)"
            )
        if comp_ns < 0 or fsync_ns < 0:
            raise ValueError(
                f"Invalid negative timing at row {i}: compiler_wall_ns={comp_ns}, fsync_ns={fsync_ns}"
            )
        if e2b_ns < fsync_ns:
            raise ValueError(
                f"Inconsistent timing at row {i}: edit_to_bin_ns ({e2b_ns}) < fsync_ns ({fsync_ns})"
            )

        t0 = _parse_strict_int(r.get("start_epoch_ms"), "start_epoch_ms", i)
        t1 = _parse_strict_int(r.get("end_epoch_ms"), "end_epoch_ms", i)
        ot0 = _parse_strict_int(r.get("outer_start_epoch_ms"), "outer_start_epoch_ms", i)
        ot1 = _parse_strict_int(r.get("outer_end_epoch_ms"), "outer_end_epoch_ms", i)
        if t0 <= 0 or ot0 <= 0 or t0 > t1 or ot0 > ot1 or ot0 > t0 or ot1 < t1:
            raise ValueError(
                f"Invalid epoch window at row {i}: narrow=[{t0}, {t1}], outer=[{ot0}, {ot1}]"
            )

        _parse_strict_int(r.get("actual_lines"), "actual_lines", i)
        _parse_strict_int(r.get("max_rss_kb"), "max_rss_kb", i)

        key = (sz, lay, c, mode, is_warmup, rep)
        if key in seen_keys:
            raise ValueError(f"Duplicate measurement key at row {i}: {key}")
        seen_keys.add(key)
        cfg_key = (sz, lay, c, mode)
        if is_warmup == 0:
            meas_reps[cfg_key].add(rep)
        else:
            warm_reps[cfg_key].add(rep)

    # Validate exact completeness and exact repetition IDs per configuration
    expected_meas_ids = set(range(expected_reps))
    expected_warm_ids = set(range(expected_warmups))
    expected_cfgs = {
        (sz, lay, c, m)
        for sz in expected_sizes
        for lay in expected_layouts
        for c in expected_cores
        for m in expected_modes
    }
    missing_cfgs = sorted(expected_cfgs - set(meas_reps))
    if missing_cfgs:
        raise ValueError(f"Missing measured configurations: {missing_cfgs[:5]} (total {len(missing_cfgs)})")
    for cfg in sorted(expected_cfgs):
        if meas_reps[cfg] != expected_meas_ids:
            raise ValueError(
                f"Invalid measured rep IDs for {cfg}: got {sorted(meas_reps[cfg])}, "
                f"expected {sorted(expected_meas_ids)}"
            )
        if warm_reps.get(cfg, set()) != expected_warm_ids:
            raise ValueError(
                f"Invalid warmup rep IDs for {cfg}: got {sorted(warm_reps.get(cfg, set()))}, "
                f"expected {sorted(expected_warm_ids)}"
            )

    # Telemetry: both present (strictly validated), both absent (unavailable), or partial (error)
    win_exists = win_path.is_file()
    wsl_exists = wsl_path.is_file()
    if win_exists != wsl_exists:
        missing = wsl_path.name if win_exists else win_path.name
        present = win_path.name if win_exists else wsl_path.name
        raise ValueError(
            f"Incomplete telemetry in {tel_dir}: found {present} without {missing}. "
            "Provide both run_win.csv and run_wsl.csv, or omit both."
        )
    if require_telemetry and not win_exists:
        raise ValueError(f"Required telemetry files not found in {tel_dir}")

    if win_exists and wsl_exists:
        win_tel = load_telemetry(
            win_path,
            {
                "cpu": "cpu_total_pct",
                "perf": "cpu_perf_pct",
                "queue": "proc_queue_len",
                "mem": "avail_mem_mb",
            },
        )
        wsl_tel = load_telemetry(
            wsl_path,
            {
                "cpu": "wsl_cpu_total_pct",
                "steal": "wsl_steal_pct",
                "load1": "wsl_load1",
                "mem": "wsl_mem_avail_mb",
            },
        )
    else:
        win_tel = None
        wsl_tel = None

    return env_meta, rows, win_tel, wsl_tel, preflight


def extract_rattle_sha256(preflight: dict) -> str | None:
    probes = preflight.get("affinity_and_rattle_probe", [])
    if isinstance(probes, list):
        for entry in probes:
            m = re.search(r"rattle_sha256=([0-9a-f]{64})", str(entry))
            if m:
                return m.group(1)
    return None


def analyze(
    data_dir: Path,
    n_boot: int = N_BOOT,
    alpha: float = ALPHA,
    boot_seed: int = BOOT_SEED,
    host_load_threshold: float = HOST_LOAD_THRESHOLD,
    pad_ms: float = PAD_MS,
    require_telemetry: bool = False,
) -> tuple[str, dict, str]:
    env_meta, rows, win_tel, wsl_tel, preflight = load_and_validate_inputs(
        data_dir, require_telemetry=require_telemetry
    )
    telemetry_available = win_tel is not None and wsl_tel is not None

    expected_total = int(env_meta["expected_total_rows"])
    expected_reps = int(env_meta["reps"])
    expected_warmups = int(env_meta["warmups"])
    expected_sizes = sorted(int(s) for s in env_meta["sizes"])
    expected_layouts = sorted(str(x) for x in env_meta["layouts"])
    expected_cores = sorted(int(c) for c in env_meta["cores"])
    expected_modes = sorted(str(m) for m in env_meta["modes"])
    expected_n_cfg = (
        len(expected_sizes) * len(expected_layouts) * len(expected_cores) * len(expected_modes)
    )

    cpus_seen = sorted({(r["cores"], r["cpu_list"]) for r in rows})
    meas = [r for r in rows if r["is_warmup"] == "0"]
    warm = [r for r in rows if r["is_warmup"] == "1"]

    by_cfg = defaultdict(list)
    actual_lines_map: dict[tuple[int, str], set[int]] = defaultdict(set)
    for r in meas:
        by_cfg[(int(r["size"]), r["layout"], int(r["cores"]), r["mode"])].append(r)
        actual_lines_map[(int(r["size"]), r["layout"])].add(int(r["actual_lines"]))

    # Telemetry join (when both telemetry files are supplied)
    annotated: list[dict] = []
    narrow_cats: Counter[str] = Counter()
    narrow_meas_cats: Counter[str] = Counter()
    outer_cats: Counter[str] = Counter()
    outer_meas_cats: Counter[str] = Counter()
    narrow_states_all: Counter[str] = Counter()
    narrow_states_meas: Counter[str] = Counter()
    outer_states_all: Counter[str] = Counter()
    outer_states_meas: Counter[str] = Counter()
    key_mode_states: dict[str, Counter[str]] = defaultdict(Counter)

    n_flagged_narrow = 0
    n_meas_flagged_narrow = 0
    n_flagged_outer = 0
    n_meas_flagged_outer = 0
    n_strict_narrow = 0
    n_meas_strict_narrow = 0
    n_strict_outer = 0
    n_meas_strict_outer = 0

    for r in rows:
        ar = dict(r)
        if telemetry_available:
            assert win_tel is not None and wsl_tel is not None
            t0, t1 = float(r["start_epoch_ms"]), float(r["end_epoch_ms"])
            ot0, ot1 = float(r["outer_start_epoch_ms"]), float(r["outer_end_epoch_ms"])
            jn = classify_telemetry_join(
                win_tel, t0, t1, "cpu", threshold=host_load_threshold, pad_ms=pad_ms
            )
            jo = classify_telemetry_join(
                win_tel, ot0, ot1, "cpu", threshold=host_load_threshold, pad_ms=pad_ms
            )
            max_lc, _, _ = window_max(wsl_tel, t0, t1, "cpu", pad_ms=pad_ms)

            narrow_cats[jn["category"]] += 1
            outer_cats[jo["category"]] += 1
            narrow_states_all[jn["load_state"]] += 1
            outer_states_all[jo["load_state"]] += 1
            if r["is_warmup"] == "0":
                narrow_meas_cats[jn["category"]] += 1
                outer_meas_cats[jo["category"]] += 1
                narrow_states_meas[jn["load_state"]] += 1
                outer_states_meas[jo["load_state"]] += 1
                if r["mode"] in (
                    "rattle_inc_body",
                    "rattle_inc_dep",
                    "rattle_watch_body",
                    "rattle_debug_cold",
                    "rustc_debug_g",
                ):
                    key_mode_states[r["mode"]][jn["load_state"]] += 1

            if jn["padded_flag"]:
                n_flagged_narrow += 1
                if r["is_warmup"] == "0":
                    n_meas_flagged_narrow += 1
            if jo["padded_flag"]:
                n_flagged_outer += 1
                if r["is_warmup"] == "0":
                    n_meas_flagged_outer += 1
            if jn["strict_flag"]:
                n_strict_narrow += 1
                if r["is_warmup"] == "0":
                    n_meas_strict_narrow += 1
            if jo["strict_flag"]:
                n_strict_outer += 1
                if r["is_warmup"] == "0":
                    n_meas_strict_outer += 1

            ar["win_cpu_load_state_narrow"] = jn["load_state"]
            ar["win_cpu_max_narrow"] = f"{jn['padded_max']:.3f}" if jn["padded_max"] is not None else ""
            ar["win_cpu_samples_narrow"] = str(jn["padded_n"])
            ar["win_cpu_match_narrow"] = jn["padded_src"]
            ar["host_cpu_gt_30_narrow"] = "1" if jn["padded_flag"] else "0"
            ar["win_cpu_max_strict_narrow"] = (
                f"{jn['strict_max']:.3f}" if jn["strict_max"] is not None else ""
            )
            ar["win_cpu_samples_strict_narrow"] = str(jn["strict_n"])
            ar["host_cpu_gt_30_strict_narrow"] = "1" if jn["strict_flag"] else "0"
            ar["win_cpu_join_cat_narrow"] = jn["category"]
            ar["win_cpu_load_state_outer"] = jo["load_state"]
            ar["win_cpu_max_outer"] = f"{jo['padded_max']:.3f}" if jo["padded_max"] is not None else ""
            ar["win_cpu_samples_outer"] = str(jo["padded_n"])
            ar["win_cpu_match_outer"] = jo["padded_src"]
            ar["host_cpu_gt_30_outer"] = "1" if jo["padded_flag"] else "0"
            ar["win_cpu_max_strict_outer"] = (
                f"{jo['strict_max']:.3f}" if jo["strict_max"] is not None else ""
            )
            ar["win_cpu_samples_strict_outer"] = str(jo["strict_n"])
            ar["host_cpu_gt_30_strict_outer"] = "1" if jo["strict_flag"] else "0"
            ar["win_cpu_join_cat_outer"] = jo["category"]
            ar["wsl_cpu_max_narrow"] = f"{max_lc:.3f}" if max_lc is not None else ""
        else:
            ar["win_cpu_load_state_narrow"] = "unavailable"
            ar["win_cpu_max_narrow"] = ""
            ar["win_cpu_samples_narrow"] = ""
            ar["win_cpu_match_narrow"] = "unavailable"
            ar["host_cpu_gt_30_narrow"] = ""
            ar["win_cpu_max_strict_narrow"] = ""
            ar["win_cpu_samples_strict_narrow"] = ""
            ar["host_cpu_gt_30_strict_narrow"] = ""
            ar["win_cpu_join_cat_narrow"] = "unavailable"
            ar["win_cpu_load_state_outer"] = "unavailable"
            ar["win_cpu_max_outer"] = ""
            ar["win_cpu_samples_outer"] = ""
            ar["win_cpu_match_outer"] = "unavailable"
            ar["host_cpu_gt_30_outer"] = ""
            ar["win_cpu_max_strict_outer"] = ""
            ar["win_cpu_samples_strict_outer"] = ""
            ar["host_cpu_gt_30_strict_outer"] = ""
            ar["win_cpu_join_cat_outer"] = "unavailable"
            ar["wsl_cpu_max_narrow"] = ""
        annotated.append(ar)

    csv_buf = io.StringIO(newline="")
    writer = csv.DictWriter(csv_buf, fieldnames=list(annotated[0].keys()), lineterminator="\r\n")
    writer.writeheader()
    writer.writerows(annotated)
    annotated_csv_text = csv_buf.getvalue()

    meas_by_cfg = defaultdict(list)
    meas_padded_not_gt30 = defaultdict(list)
    meas_excl_obs_high = defaultdict(list)
    meas_obs_low_only = defaultdict(list)
    for r in annotated:
        if r["is_warmup"] != "0":
            continue
        key = (int(r["size"]), r["layout"], int(r["cores"]), r["mode"])
        meas_by_cfg[key].append(r)
        if telemetry_available:
            if r["host_cpu_gt_30_narrow"] == "0":
                meas_padded_not_gt30[key].append(r)
            if r["win_cpu_load_state_narrow"] != "observed_high_gt_30":
                meas_excl_obs_high[key].append(r)
            if r["win_cpu_load_state_narrow"] == "observed_low_le_30":
                meas_obs_low_only[key].append(r)

    sizes = sorted({k[0] for k in meas_by_cfg})
    layouts = sorted({k[1] for k in meas_by_cfg})
    cores_list = sorted({k[2] for k in meas_by_cfg})
    modes = sorted({k[3] for k in meas_by_cfg})

    # Stream 1: primary independent percentile bootstrap (RNG sequence preserved)
    rng = random.Random(boot_seed)
    # Stream 2: excluding confirmed observed-high (retains unknown/unsampled)
    rng_excl_high = random.Random(boot_seed + 1)
    # Stream 3: paired resampling by repetition index rep within configuration
    rng_paired = random.Random(boot_seed + 2)

    o1_results = []
    o2_results = []
    debuginfo_results = []
    edit_modes_report = []
    all_mode_stats = []
    sens_padded_o1: list[dict] = []
    sens_padded_o2: list[dict] = []
    sens_excl_high_o1: list[dict] = []
    sens_excl_high_o2: list[dict] = []
    sens_obs_low_o1: list[dict] = []
    sens_obs_low_o2: list[dict] = []
    paired_o1 = []
    paired_debuginfo = []
    borderline_checks = []

    def record_o1_borderline(
        sz: int,
        lay: str,
        c: int,
        label: str,
        pt: float | None,
        lo: float | None,
        hi: float | None,
    ) -> None:
        if pt is None or lo is None or hi is None:
            return
        if abs(lo - 10.0) < O1_BORDERLINE_TOL or abs(hi - 10.0) < O1_BORDERLINE_TOL:
            v_exact = verdict_o1(lo, hi)
            v_2dp = verdict_o1(round(lo, 2), round(hi, 2))
            v_3dp = verdict_o1(round(lo, 3), round(hi, 3))
            borderline_checks.append({
                "objective": "O1",
                "threshold": 10.0,
                "size": sz,
                "layout": lay,
                "cores": c,
                "series": label,
                "point_exact": round(pt, 6),
                "lo_exact": round(lo, 6),
                "hi_exact": round(hi, 6),
                "verdict_unrounded": v_exact,
                "verdict_rounded_2dp": v_2dp,
                "verdict_rounded_3dp": v_3dp,
                "rounding_changes_verdict": (v_exact != v_2dp) or (v_exact != v_3dp),
            })

    def record_o2_borderline(
        sz: int,
        lay: str,
        c: int,
        label: str,
        pt: float | None,
        lo: float | None,
        hi: float | None,
    ) -> None:
        if pt is None or lo is None or hi is None:
            return
        if abs(lo - 100.0) < O2_BORDERLINE_TOL_MS or abs(hi - 100.0) < O2_BORDERLINE_TOL_MS:
            v_exact = verdict_o2(lo, hi)
            v_2dp = verdict_o2(round(lo, 2), round(hi, 2))
            v_3dp = verdict_o2(round(lo, 3), round(hi, 3))
            borderline_checks.append({
                "objective": "O2",
                "threshold": 100.0,
                "size": sz,
                "layout": lay,
                "cores": c,
                "series": label,
                "point_exact": round(pt, 6),
                "lo_exact": round(lo, 6),
                "hi_exact": round(hi, 6),
                "verdict_unrounded": v_exact,
                "verdict_rounded_2dp": v_2dp,
                "verdict_rounded_3dp": v_3dp,
                "rounding_changes_verdict": (v_exact != v_2dp) or (v_exact != v_3dp),
            })

    for sz in sizes:
        for lay in layouts:
            for c in cores_list:
                for m in modes:
                    rs = meas_by_cfg[(sz, lay, c, m)]
                    w_ms = [int(x["wall_ns"]) / 1e6 for x in rs]
                    cw_ms = [int(x["compiler_wall_ns"]) / 1e6 for x in rs]
                    fs_ms = [int(x["fsync_ns"]) / 1e6 for x in rs]
                    e2b_ms = [int(x["edit_to_bin_ns"]) / 1e6 for x in rs]
                    rss_mb = [int(x["max_rss_kb"]) / 1024.0 for x in rs]
                    n_fl = (
                        sum(1 for x in rs if x["host_cpu_gt_30_narrow"] == "1")
                        if telemetry_available
                        else None
                    )
                    n_low = (
                        sum(1 for x in rs if x["win_cpu_load_state_narrow"] == "observed_low_le_30")
                        if telemetry_available
                        else None
                    )
                    n_high = (
                        sum(1 for x in rs if x["win_cpu_load_state_narrow"] == "observed_high_gt_30")
                        if telemetry_available
                        else None
                    )
                    n_unk = (
                        sum(
                            1
                            for x in rs
                            if x["win_cpu_load_state_narrow"] == "unknown_no_internal_sample"
                        )
                        if telemetry_available
                        else None
                    )
                    med, lo, hi = boot_median_ci(w_ms, rng, n_boot=n_boot, alpha=alpha)
                    cmed, clo, chi = boot_median_ci(cw_ms, rng, n_boot=n_boot, alpha=alpha)
                    emed, elo, ehi = boot_median_ci(e2b_ms, rng, n_boot=n_boot, alpha=alpha)
                    all_mode_stats.append({
                        "size": sz,
                        "layout": lay,
                        "cores": c,
                        "mode": m,
                        "n": len(rs),
                        "n_flagged_gt_30_padded": n_fl,
                        "n_observed_low": n_low,
                        "n_observed_high": n_high,
                        "n_unknown_no_internal_sample": n_unk,
                        "timing_boundary": rs[0]["timing_boundary"],
                        "resource_scope": rs[0]["resource_scope"],
                        "wall_ms": {
                            "median": round(med, 3),
                            "ci95": [round(lo, 3), round(hi, 3)],
                            "min": round(min(w_ms), 3),
                            "max": round(max(w_ms), 3),
                        },
                        "compiler_wall_ms": {
                            "median": round(cmed, 3),
                            "ci95": [round(clo, 3), round(chi, 3)],
                        },
                        "fsync_ms": {"median": round(percentile(sorted(fs_ms), 0.5), 3)},
                        "edit_to_bin_ms": {
                            "median": round(emed, 3),
                            "ci95": [round(elo, 3), round(ehi, 3)],
                            "min": round(min(e2b_ms), 3),
                            "max": round(max(e2b_ms), 3),
                        },
                        "rss_mb_median": round(percentile(sorted(rss_mb), 0.5), 2),
                    })
                    if m in (
                        "rattle_inc_body",
                        "rattle_inc_dep",
                        "rattle_watch_body",
                        "cargo_dev_inc_body",
                        "cargo_dev_inc_dep",
                    ):
                        edit_modes_report.append({
                            "size": sz,
                            "layout": lay,
                            "cores": c,
                            "mode": m,
                            "n": len(rs),
                            "n_flagged_padded": n_fl,
                            "n_observed_low": n_low,
                            "n_observed_high": n_high,
                            "n_unknown_no_internal_sample": n_unk,
                            "compiler_wall_ms": round(cmed, 3),
                            "compiler_ci95": [round(clo, 3), round(chi, 3)],
                            "fsync_ms": round(percentile(sorted(fs_ms), 0.5), 3),
                            "edit_to_bin_ms": round(emed, 3),
                            "e2b_ci95": [round(elo, 3), round(ehi, 3)],
                            "timing_boundary": rs[0]["timing_boundary"],
                        })

                # O1 comparisons (independent resampling analysis choice)
                r_dbg_rows = meas_by_cfg[(sz, lay, c, "rattle_debug_cold")]
                rs_g_rows = meas_by_cfg[(sz, lay, c, "rustc_debug_g")]
                rs_ng_rows = meas_by_cfg[(sz, lay, c, "rustc_debug_nog")]
                cg_cold_rows = meas_by_cfg[(sz, lay, c, "cargo_dev_cold")]

                r_dbg = [int(x["wall_ns"]) / 1e6 for x in r_dbg_rows]
                rs_g = [int(x["wall_ns"]) / 1e6 for x in rs_g_rows]
                rs_ng = [int(x["wall_ns"]) / 1e6 for x in rs_ng_rows]
                cg_cold = [int(x["wall_ns"]) / 1e6 for x in cg_cold_rows]

                p_g, lo_g, hi_g = boot_ratio_of_medians_ci(rs_g, r_dbg, rng, n_boot=n_boot, alpha=alpha)
                p_ng, lo_ng, hi_ng = boot_ratio_of_medians_ci(
                    rs_ng, r_dbg, rng, n_boot=n_boot, alpha=alpha
                )
                p_cg, lo_cg, hi_cg = boot_ratio_of_medians_ci(
                    cg_cold, r_dbg, rng, n_boot=n_boot, alpha=alpha
                )
                v_all = verdict_o1(lo_g, hi_g)
                v_ng_all = verdict_o1(lo_ng, hi_ng)
                v_cg_all = verdict_o1(lo_cg, hi_cg)
                record_o1_borderline(sz, lay, c, "indep_rustc_debug_g", p_g, lo_g, hi_g)
                record_o1_borderline(sz, lay, c, "indep_rustc_debug_nog", p_ng, lo_ng, hi_ng)
                record_o1_borderline(sz, lay, c, "indep_cargo_dev_cold", p_cg, lo_cg, hi_cg)

                o1_results.append({
                    "size": sz,
                    "layout": lay,
                    "cores": c,
                    "rattle_debug_cold_ms": round(percentile(sorted(r_dbg), 0.5), 3),
                    "rustc_debug_g_ms": round(percentile(sorted(rs_g), 0.5), 3),
                    "rustc_debug_nog_ms": round(percentile(sorted(rs_ng), 0.5), 3),
                    "cargo_dev_cold_ms": round(percentile(sorted(cg_cold), 0.5), 3),
                    "primary_rustc_g_over_rattle": {
                        "ratio": round(p_g, 3),
                        "ci95": [round(lo_g, 3), round(hi_g, 3)],
                        "ci95_exact": [round(lo_g, 6), round(hi_g, 6)],
                        "verdict": v_all,
                    },
                    "secondary_rustc_nog_over_rattle": {
                        "ratio": round(p_ng, 3),
                        "ci95": [round(lo_ng, 3), round(hi_ng, 3)],
                        "ci95_exact": [round(lo_ng, 6), round(hi_ng, 6)],
                        "verdict": v_ng_all,
                    },
                    "secondary_cargo_dev_over_rattle": {
                        "ratio": round(p_cg, 3),
                        "ci95": [round(lo_cg, 3), round(hi_cg, 3)],
                        "ci95_exact": [round(lo_cg, 6), round(hi_cg, 6)],
                        "verdict": v_cg_all,
                    },
                })

                # Debug-info difference (independent)
                dr, dlo, dhi = boot_ratio_of_medians_ci(rs_g, rs_ng, rng, n_boot=n_boot, alpha=alpha)
                dd, ddlo, ddhi = boot_diff_of_medians_ci(rs_g, rs_ng, rng, n_boot=n_boot, alpha=alpha)
                debuginfo_results.append({
                    "size": sz,
                    "layout": lay,
                    "cores": c,
                    "rustc_debug_g_ms": round(percentile(sorted(rs_g), 0.5), 3),
                    "rustc_debug_nog_ms": round(percentile(sorted(rs_ng), 0.5), 3),
                    "diff_ms": round(dd, 3),
                    "diff_ci95_ms": [round(ddlo, 3), round(ddhi, 3)],
                    "ratio_g_over_nog": round(dr, 4),
                    "ratio_ci95": [round(dlo, 4), round(dhi, 4)],
                })

                # O2 primary and secondary (independent)
                ri_b = [int(x["wall_ns"]) / 1e6 for x in meas_by_cfg[(sz, lay, c, "rattle_inc_body")]]
                ri_b_e2b = [
                    int(x["edit_to_bin_ns"]) / 1e6 for x in meas_by_cfg[(sz, lay, c, "rattle_inc_body")]
                ]
                ri_d = [int(x["wall_ns"]) / 1e6 for x in meas_by_cfg[(sz, lay, c, "rattle_inc_dep")]]
                ri_d_e2b = [
                    int(x["edit_to_bin_ns"]) / 1e6 for x in meas_by_cfg[(sz, lay, c, "rattle_inc_dep")]
                ]
                ri_w = [int(x["wall_ns"]) / 1e6 for x in meas_by_cfg[(sz, lay, c, "rattle_watch_body")]]
                ri_n = [
                    int(x["wall_ns"]) / 1e6
                    for x in meas_by_cfg[(sz, lay, c, "rattle_inc_noop_overhead")]
                ]
                cg_ib = [
                    int(x["wall_ns"]) / 1e6 for x in meas_by_cfg[(sz, lay, c, "cargo_dev_inc_body")]
                ]
                cg_id = [
                    int(x["wall_ns"]) / 1e6 for x in meas_by_cfg[(sz, lay, c, "cargo_dev_inc_dep")]
                ]

                bm, blo, bhi = boot_median_ci(ri_b, rng, n_boot=n_boot, alpha=alpha)
                em, elo, ehi = boot_median_ci(ri_b_e2b, rng, n_boot=n_boot, alpha=alpha)
                dm, dlo2, dhi2 = boot_median_ci(ri_d, rng, n_boot=n_boot, alpha=alpha)
                wm, wlo, whi = boot_median_ci(ri_w, rng, n_boot=n_boot, alpha=alpha)
                nm, nlo, nhi = boot_median_ci(ri_n, rng, n_boot=n_boot, alpha=alpha)
                o2_all = verdict_o2(blo, bhi)
                record_o2_borderline(sz, lay, c, "rattle_inc_body_comp", bm, blo, bhi)
                record_o2_borderline(sz, lay, c, "rattle_inc_body_e2b", em, elo, ehi)

                o2_results.append({
                    "size": sz,
                    "layout": lay,
                    "cores": c,
                    "primary_rattle_inc_body": {
                        "median_ms": round(bm, 3),
                        "ci95": [round(blo, 3), round(bhi, 3)],
                        "min_ms": round(min(ri_b), 3),
                        "max_ms": round(max(ri_b), 3),
                        "verdict": o2_all,
                    },
                    "rattle_inc_body_e2b": {
                        "median_ms": round(em, 3),
                        "ci95": [round(elo, 3), round(ehi, 3)],
                        "min_ms": round(min(ri_b_e2b), 3),
                        "max_ms": round(max(ri_b_e2b), 3),
                        "verdict_e2b": verdict_o2(elo, ehi),
                    },
                    "rattle_inc_dep": {
                        "median_ms": round(dm, 3),
                        "ci95": [round(dlo2, 3), round(dhi2, 3)],
                        "min_ms": round(min(ri_d), 3),
                        "max_ms": round(max(ri_d), 3),
                        "e2b_median_ms": round(percentile(sorted(ri_d_e2b), 0.5), 3),
                        "e2b_max_ms": round(max(ri_d_e2b), 3),
                    },
                    "rattle_watch_body_e2b": {
                        "median_ms": round(wm, 3),
                        "ci95": [round(wlo, 3), round(whi, 3)],
                        "min_ms": round(min(ri_w), 3),
                        "max_ms": round(max(ri_w), 3),
                    },
                    "rattle_inc_noop_overhead": {
                        "median_ms": round(nm, 3),
                        "ci95": [round(nlo, 3), round(nhi, 3)],
                    },
                    "cargo_dev_inc_body_ms": round(percentile(sorted(cg_ib), 0.5), 3),
                    "cargo_dev_inc_dep_ms": round(percentile(sorted(cg_id), 0.5), 3),
                })

                if telemetry_available:
                    # Sensitivity 1: +/-1,000 ms padded <= 30% (retains unknown rows with quiet neighborhood)
                    r_dbg_pad = meas_padded_not_gt30[(sz, lay, c, "rattle_debug_cold")]
                    rs_g_pad = meas_padded_not_gt30[(sz, lay, c, "rustc_debug_g")]
                    p_gc, lo_gc, hi_gc = boot_ratio_of_medians_ci(
                        [int(x["wall_ns"]) / 1e6 for x in rs_g_pad],
                        [int(x["wall_ns"]) / 1e6 for x in r_dbg_pad],
                        rng,
                        n_boot=n_boot,
                        alpha=alpha,
                    )
                    v_pad = verdict_o1(lo_gc, hi_gc)
                    sens_padded_o1.append({
                        "size": sz,
                        "layout": lay,
                        "cores": c,
                        "n_rust_retained": len(rs_g_pad),
                        "n_rattle_retained": len(r_dbg_pad),
                        "n_rust_unknown_retained": sum(
                            1
                            for x in rs_g_pad
                            if x["win_cpu_load_state_narrow"] == "unknown_no_internal_sample"
                        ),
                        "n_rattle_unknown_retained": sum(
                            1
                            for x in r_dbg_pad
                            if x["win_cpu_load_state_narrow"] == "unknown_no_internal_sample"
                        ),
                        "ratio_all": round(p_g, 3),
                        "verdict_all": v_all,
                        "ratio_retained": round(p_gc, 3) if p_gc is not None else None,
                        "ci95_retained": (
                            [round(lo_gc, 3), round(hi_gc, 3)] if lo_gc is not None else [None, None]
                        ),
                        "verdict_retained": v_pad,
                        "verdict_changed": (v_all != v_pad),
                    })

                    ri_b_pad = meas_padded_not_gt30[(sz, lay, c, "rattle_inc_body")]
                    bmc, bloc, bhic = boot_median_ci(
                        [int(x["wall_ns"]) / 1e6 for x in ri_b_pad], rng, n_boot=n_boot, alpha=alpha
                    )
                    o2_pad = verdict_o2(bloc, bhic)
                    sens_padded_o2.append({
                        "size": sz,
                        "layout": lay,
                        "cores": c,
                        "n_retained": len(ri_b_pad),
                        "n_unknown_retained": sum(
                            1
                            for x in ri_b_pad
                            if x["win_cpu_load_state_narrow"] == "unknown_no_internal_sample"
                        ),
                        "median_all": round(bm, 3),
                        "verdict_all": o2_all,
                        "median_retained": round(bmc, 3) if bmc is not None else None,
                        "ci95_retained": (
                            [round(bloc, 3), round(bhic, 3)] if bloc is not None else [None, None]
                        ),
                        "verdict_retained": o2_pad,
                        "verdict_changed": (o2_all != o2_pad),
                    })

                    # Sensitivity 2: excluding confirmed observed_high_gt_30 (retains unknown rows)
                    r_dbg_eh = meas_excl_obs_high[(sz, lay, c, "rattle_debug_cold")]
                    rs_g_eh = meas_excl_obs_high[(sz, lay, c, "rustc_debug_g")]
                    p_gs, lo_gs, hi_gs = boot_ratio_of_medians_ci(
                        [int(x["wall_ns"]) / 1e6 for x in rs_g_eh],
                        [int(x["wall_ns"]) / 1e6 for x in r_dbg_eh],
                        rng_excl_high,
                        n_boot=n_boot,
                        alpha=alpha,
                    )
                    v_eh = verdict_o1(lo_gs, hi_gs)
                    sens_excl_high_o1.append({
                        "size": sz,
                        "layout": lay,
                        "cores": c,
                        "n_rust_retained": len(rs_g_eh),
                        "n_rattle_retained": len(r_dbg_eh),
                        "n_rust_unknown_retained": sum(
                            1
                            for x in rs_g_eh
                            if x["win_cpu_load_state_narrow"] == "unknown_no_internal_sample"
                        ),
                        "n_rattle_unknown_retained": sum(
                            1
                            for x in r_dbg_eh
                            if x["win_cpu_load_state_narrow"] == "unknown_no_internal_sample"
                        ),
                        "ratio_all": round(p_g, 3),
                        "verdict_all": v_all,
                        "ratio_retained": round(p_gs, 3) if p_gs is not None else None,
                        "ci95_retained": (
                            [round(lo_gs, 3), round(hi_gs, 3)] if lo_gs is not None else [None, None]
                        ),
                        "verdict_retained": v_eh,
                        "verdict_changed": (v_all != v_eh),
                    })

                    ri_b_eh = meas_excl_obs_high[(sz, lay, c, "rattle_inc_body")]
                    bms, blos, bhis = boot_median_ci(
                        [int(x["wall_ns"]) / 1e6 for x in ri_b_eh],
                        rng_excl_high,
                        n_boot=n_boot,
                        alpha=alpha,
                    )
                    o2_eh = verdict_o2(blos, bhis)
                    sens_excl_high_o2.append({
                        "size": sz,
                        "layout": lay,
                        "cores": c,
                        "n_retained": len(ri_b_eh),
                        "n_unknown_retained": sum(
                            1
                            for x in ri_b_eh
                            if x["win_cpu_load_state_narrow"] == "unknown_no_internal_sample"
                        ),
                        "median_all": round(bm, 3),
                        "verdict_all": o2_all,
                        "median_retained": round(bms, 3) if bms is not None else None,
                        "ci95_retained": (
                            [round(blos, 3), round(bhis, 3)] if blos is not None else [None, None]
                        ),
                        "verdict_retained": o2_eh,
                        "verdict_changed": (o2_all != o2_eh),
                    })

                    # Sensitivity 3: observed_low_only is DESCRIPTIVE ONLY (no inferential CIs or verdicts)
                    r_dbg_ol = [
                        int(x["wall_ns"]) / 1e6
                        for x in meas_obs_low_only[(sz, lay, c, "rattle_debug_cold")]
                    ]
                    rs_g_ol = [
                        int(x["wall_ns"]) / 1e6
                        for x in meas_obs_low_only[(sz, lay, c, "rustc_debug_g")]
                    ]
                    ol_ratio = (
                        percentile(sorted(rs_g_ol), 0.5) / percentile(sorted(r_dbg_ol), 0.5)
                        if rs_g_ol and r_dbg_ol and percentile(sorted(r_dbg_ol), 0.5) > 0
                        else None
                    )
                    sens_obs_low_o1.append({
                        "size": sz,
                        "layout": lay,
                        "cores": c,
                        "n_rust_observed_low": len(rs_g_ol),
                        "n_rattle_observed_low": len(r_dbg_ol),
                        "point_estimate_available": ol_ratio is not None,
                        "ratio_observed_low": round(ol_ratio, 3) if ol_ratio is not None else None,
                        "reporting_scope": "descriptive_only_no_ci_or_verdict",
                    })

                    ri_b_ol = [
                        int(x["wall_ns"]) / 1e6
                        for x in meas_obs_low_only[(sz, lay, c, "rattle_inc_body")]
                    ]
                    ol_med = percentile(sorted(ri_b_ol), 0.5) if ri_b_ol else None
                    sens_obs_low_o2.append({
                        "size": sz,
                        "layout": lay,
                        "cores": c,
                        "n_observed_low": len(ri_b_ol),
                        "point_estimate_available": ol_med is not None,
                        "median_observed_low_ms": round(ol_med, 3) if ol_med is not None else None,
                        "reporting_scope": "descriptive_only_no_ci_or_verdict",
                    })

                # Paired-resampling sensitivity (analysis choice: resample rep jointly)
                r_dbg_rep = {int(x["rep"]): int(x["wall_ns"]) / 1e6 for x in r_dbg_rows}
                rs_g_rep = {int(x["rep"]): int(x["wall_ns"]) / 1e6 for x in rs_g_rows}
                rs_ng_rep = {int(x["rep"]): int(x["wall_ns"]) / 1e6 for x in rs_ng_rows}
                cg_rep = {int(x["rep"]): int(x["wall_ns"]) / 1e6 for x in cg_cold_rows}

                pp_g, plo_g, phi_g, n_pg = boot_paired_ratio_of_medians_ci(
                    rs_g_rep, r_dbg_rep, rng_paired, n_boot=n_boot, alpha=alpha
                )
                pp_ng, plo_ng, phi_ng, n_png = boot_paired_ratio_of_medians_ci(
                    rs_ng_rep, r_dbg_rep, rng_paired, n_boot=n_boot, alpha=alpha
                )
                pp_cg, plo_cg, phi_cg, n_pcg = boot_paired_ratio_of_medians_ci(
                    cg_rep, r_dbg_rep, rng_paired, n_boot=n_boot, alpha=alpha
                )
                pv_g = verdict_o1(plo_g, phi_g)
                pv_ng = verdict_o1(plo_ng, phi_ng)
                pv_cg = verdict_o1(plo_cg, phi_cg)
                record_o1_borderline(sz, lay, c, "paired_rustc_debug_g", pp_g, plo_g, phi_g)
                record_o1_borderline(sz, lay, c, "paired_rustc_debug_nog", pp_ng, plo_ng, phi_ng)
                record_o1_borderline(sz, lay, c, "paired_cargo_dev_cold", pp_cg, plo_cg, phi_cg)

                paired_o1.append({
                    "size": sz,
                    "layout": lay,
                    "cores": c,
                    "n_pairs": n_pg,
                    "primary_rustc_g_over_rattle": {
                        "ratio": round(pp_g, 3),
                        "ci95": [round(plo_g, 3), round(phi_g, 3)],
                        "ci95_exact": [round(plo_g, 6), round(phi_g, 6)],
                        "verdict": pv_g,
                        "verdict_changed_vs_independent": (pv_g != v_all),
                    },
                    "secondary_rustc_nog_over_rattle": {
                        "ratio": round(pp_ng, 3),
                        "ci95": [round(plo_ng, 3), round(phi_ng, 3)],
                        "ci95_exact": [round(plo_ng, 6), round(phi_ng, 6)],
                        "verdict": pv_ng,
                        "verdict_changed_vs_independent": (pv_ng != v_ng_all),
                        "n_pairs": n_png,
                    },
                    "secondary_cargo_dev_over_rattle": {
                        "ratio": round(pp_cg, 3),
                        "ci95": [round(plo_cg, 3), round(phi_cg, 3)],
                        "ci95_exact": [round(plo_cg, 6), round(phi_cg, 6)],
                        "verdict": pv_cg,
                        "verdict_changed_vs_independent": (pv_cg != v_cg_all),
                        "n_pairs": n_pcg,
                    },
                })

                pdr, pdlo, pdhi, _ = boot_paired_ratio_of_medians_ci(
                    rs_g_rep, rs_ng_rep, rng_paired, n_boot=n_boot, alpha=alpha
                )
                pdd, pddlo, pddhi, _ = boot_paired_diff_of_medians_ci(
                    rs_g_rep, rs_ng_rep, rng_paired, n_boot=n_boot, alpha=alpha
                )
                paired_debuginfo.append({
                    "size": sz,
                    "layout": lay,
                    "cores": c,
                    "diff_ms": round(pdd, 3),
                    "diff_ci95_ms": [round(pddlo, 3), round(pddhi, 3)],
                    "ratio_g_over_nog": round(pdr, 4),
                    "ratio_ci95": [round(pdlo, 4), round(pdhi, 4)],
                })

    # Dynamic threshold summaries across measured rattle_inc_body / rattle_watch_body / rattle_inc_dep
    body_rows = [r for r in meas if r["mode"] == "rattle_inc_body"]
    watch_rows = [r for r in meas if r["mode"] == "rattle_watch_body"]
    body_comp_ms = [int(r["wall_ns"]) / 1e6 for r in body_rows]
    body_e2b_ms = [int(r["edit_to_bin_ns"]) / 1e6 for r in body_rows]
    watch_e2b_ms = [int(r["edit_to_bin_ns"]) / 1e6 for r in watch_rows]

    body_ge_50 = [
        {
            "size": int(r["size"]),
            "layout": r["layout"],
            "cores": int(r["cores"]),
            "rep": int(r["rep"]),
            "compiler_wall_ms": round(int(r["wall_ns"]) / 1e6, 3),
            "fsync_ms": round(int(r["fsync_ns"]) / 1e6, 3),
            "edit_to_bin_ms": round(int(r["edit_to_bin_ns"]) / 1e6, 3),
        }
        for r in sorted(body_rows, key=lambda x: int(x["edit_to_bin_ns"]), reverse=True)
        if int(r["edit_to_bin_ns"]) / 1e6 >= 50.0 or int(r["wall_ns"]) / 1e6 >= 50.0
    ]

    dep_over_100 = [
        {
            "size": x["size"],
            "layout": x["layout"],
            "cores": x["cores"],
            "compiler_median_ms": x["rattle_inc_dep"]["median_ms"],
            "compiler_min_ms": x["rattle_inc_dep"]["min_ms"],
            "compiler_max_ms": x["rattle_inc_dep"]["max_ms"],
            "e2b_median_ms": x["rattle_inc_dep"]["e2b_median_ms"],
            "e2b_max_ms": x["rattle_inc_dep"]["e2b_max_ms"],
        }
        for x in o2_results
        if x["rattle_inc_dep"]["median_ms"] > 100.0 or x["rattle_inc_dep"]["e2b_median_ms"] > 100.0
    ]

    incremental_thresholds = {
        "rattle_inc_body": {
            "n_measured": len(body_rows),
            "compiler_wall_lt_100ms": sum(v < 100.0 for v in body_comp_ms),
            "compiler_wall_lt_50ms": sum(v < 50.0 for v in body_comp_ms),
            "compiler_wall_max_ms": round(max(body_comp_ms), 3) if body_comp_ms else None,
            "edit_to_bin_lt_100ms": sum(v < 100.0 for v in body_e2b_ms),
            "edit_to_bin_lt_50ms": sum(v < 50.0 for v in body_e2b_ms),
            "edit_to_bin_max_ms": round(max(body_e2b_ms), 3) if body_e2b_ms else None,
            "runs_ge_50ms": body_ge_50,
        },
        "rattle_watch_body": {
            "n_measured": len(watch_rows),
            "edit_to_bin_lt_100ms": sum(v < 100.0 for v in watch_e2b_ms),
            "edit_to_bin_lt_50ms": sum(v < 50.0 for v in watch_e2b_ms),
            "edit_to_bin_max_ms": round(max(watch_e2b_ms), 3) if watch_e2b_ms else None,
        },
        "rattle_inc_dep_configs_median_gt_100ms": dep_over_100,
    }

    if telemetry_available:
        assert win_tel is not None and wsl_tel is not None
        t_min = min(float(r["outer_start_epoch_ms"]) for r in rows)
        t_max = max(float(r["outer_end_epoch_ms"]) for r in rows)
        w_span = [x for x in win_tel if t_min <= float(x["epoch_ms"]) <= t_max]
        l_span = [x for x in wsl_tel if t_min <= float(x["epoch_ms"]) <= t_max]
        tel_summary: dict | None = {
            "status": "available",
            "duration_s": round((t_max - t_min) / 1000.0, 1),
            "host_load_threshold_pct": host_load_threshold,
            "join_pad_ms": pad_ms,
            "join_fallback_ms": FALLBACK_MS,
            "win_sampling_gap": summarize_gaps_ms(win_tel),
            "wsl_sampling_gap": summarize_gaps_ms(wsl_tel),
            "rows_flagged_gt_30_narrow": n_flagged_narrow,
            "meas_rows_flagged_gt_30_narrow": n_meas_flagged_narrow,
            "rows_strict_overlap_gt_30_narrow": n_strict_narrow,
            "meas_rows_strict_overlap_gt_30_narrow": n_meas_strict_narrow,
            "rows_flagged_gt_30_outer": n_flagged_outer,
            "meas_rows_flagged_gt_30_outer": n_meas_flagged_outer,
            "rows_strict_overlap_gt_30_outer": n_strict_outer,
            "meas_rows_strict_overlap_gt_30_outer": n_meas_strict_outer,
            "narrow_load_states_all": dict(sorted(narrow_states_all.items())),
            "narrow_load_states_measured": dict(sorted(narrow_states_meas.items())),
            "outer_load_states_all": dict(sorted(outer_states_all.items())),
            "outer_load_states_measured": dict(sorted(outer_states_meas.items())),
            "key_mode_load_states_measured": {
                k: dict(sorted(v.items())) for k, v in sorted(key_mode_states.items())
            },
            "narrow_join_categories_all": dict(sorted(narrow_cats.items())),
            "narrow_join_categories_measured": dict(sorted(narrow_meas_cats.items())),
            "outer_join_categories_all": dict(sorted(outer_cats.items())),
            "outer_join_categories_measured": dict(sorted(outer_meas_cats.items())),
            "win_cpu_total_pct": summarize_tel(w_span, "cpu"),
            "win_cpu_perf_pct": summarize_tel(w_span, "perf"),
            "win_proc_queue_len": summarize_tel(w_span, "queue"),
            "win_avail_mem_mb": summarize_tel(w_span, "mem"),
            "wsl_cpu_total_pct": summarize_tel(l_span, "cpu"),
            "wsl_steal_pct": summarize_tel(l_span, "steal"),
            "wsl_load1": summarize_tel(l_span, "load1"),
            "wsl_mem_avail_mb": summarize_tel(l_span, "mem"),
        }
    else:
        tel_summary = {
            "status": "unavailable",
            "note": "Telemetry files (telemetry/run_win.csv, telemetry/run_wsl.csv) were not supplied; dependent sensitivity analyses are omitted. Reference telemetry is never substituted.",
        }

    source_commit = str(preflight.get("agentlang_commit", "unknown"))
    power_scheme = str(preflight.get("power_scheme", "not recorded"))
    rattle_sha256 = extract_rattle_sha256(preflight)
    actual_lines_summary = {
        f"{sz}_{lay}": sorted(vals) for (sz, lay), vals in sorted(actual_lines_map.items())
    }

    analysis = {
        "study": "P1 Compile-Time & Incremental Benchmark",
        "label": env_meta["label"],
        "timestamp_utc": env_meta["timestamp_utc"],
        "source_commit": source_commit,
        "run_seed": env_meta["seed"],
        "power_scheme": power_scheme,
        "telemetry_available": telemetry_available,
        "toolchains": {
            "rustc_version": env_meta["rustc_version"],
            "cargo_version": env_meta["cargo_version"],
            "rattle_sha256": rattle_sha256,
            "rustc_parallel_frontend": env_meta.get("rustc_parallel_frontend"),
            "rustc_default_cgu": env_meta.get("rustc_default_cgu"),
            "rattle_threads_default": env_meta.get("rattle_threads_default"),
        },
        "matrix": {
            "sizes": expected_sizes,
            "layouts": expected_layouts,
            "cores": expected_cores,
            "cpu_map": env_meta["cpu_map"],
            "reps": expected_reps,
            "warmups": expected_warmups,
            "modes": expected_modes,
            "actual_lines_by_size_layout": actual_lines_summary,
        },
        "bootstrap": {
            "n_resamples": n_boot,
            "alpha": alpha,
            "seed": boot_seed,
            "method": "independent percentile bootstrap of medians / ratio of medians",
            "protocol_note": (
                "PREREG.md specifies 5,000-resample 95% bootstrap CIs and flagging rows overlapping "
                "host CPU > 30% without dropping observations. Independent vs. paired resampling, "
                "+/-1,000 ms telemetry padding, and the 5,000 ms nearest-sample fallback are analysis choices."
            ),
            "sensitivity_streams": {
                "excluding_confirmed_high_seed": boot_seed + 1,
                "paired_resampling_seed": boot_seed + 2,
                "observed_low_only_note": "descriptive_only_no_ci_or_verdict",
                "paired_method": "jointly resample repetition index rep within each (size, layout, cores) configuration",
            },
        },
        "integrity": {
            "total_rows": len(rows),
            "expected_total_rows": expected_total,
            "measured_rows": len(meas),
            "warmup_rows": len(warm),
            "n_configs": len(by_cfg),
            "expected_n_configs": expected_n_cfg,
            "cfg_counts_ok": True,
            "warm_counts_ok": True,
            "rep_ids_ok": True,
            "checksums_ok": True,
            "failed_rows": 0,
            "cpus_seen": cpus_seen,
            "affinity_matches_meta": True,
            "lock_info": env_meta["lock_info"],
        },
        "timing_boundaries": env_meta["timing_boundaries"],
        "resource_accounting_limitations": env_meta["resource_accounting_limitations"],
        "telemetry_run_span": tel_summary,
        "incremental_thresholds": incremental_thresholds,
        "borderline_unrounded_checks": borderline_checks,
        "o1_verdicts": o1_results,
        "o2_verdicts": o2_results,
        "debuginfo_diff_rustc_g_vs_nog": debuginfo_results,
        "edit_modes_compiler_vs_e2b": edit_modes_report,
        "telemetry_sensitivity_padded_o1": sens_padded_o1 if telemetry_available else None,
        "telemetry_sensitivity_padded_o2": sens_padded_o2 if telemetry_available else None,
        "telemetry_sensitivity_excluding_confirmed_high_o1": (
            sens_excl_high_o1 if telemetry_available else None
        ),
        "telemetry_sensitivity_excluding_confirmed_high_o2": (
            sens_excl_high_o2 if telemetry_available else None
        ),
        "telemetry_sensitivity_observed_low_only_o1": (
            sens_obs_low_o1 if telemetry_available else None
        ),
        "telemetry_sensitivity_observed_low_only_o2": (
            sens_obs_low_o2 if telemetry_available else None
        ),
        "paired_resampling_sensitivity_o1": paired_o1,
        "paired_resampling_sensitivity_debuginfo": paired_debuginfo,
        "all_mode_stats": all_mode_stats,
    }

    analysis_md_text = render_markdown(analysis)
    return annotated_csv_text, analysis, analysis_md_text


def render_markdown(analysis: dict) -> str:
    integ = analysis["integrity"]
    mat = analysis["matrix"]
    boot = analysis["bootstrap"]
    tc = analysis["toolchains"]
    ts = analysis["telemetry_run_span"]
    inc = analysis["incremental_thresholds"]
    b_checks = analysis["borderline_unrounded_checks"]
    o1_results = analysis["o1_verdicts"]
    o2_results = analysis["o2_verdicts"]
    debuginfo_results = analysis["debuginfo_diff_rustc_g_vs_nog"]
    paired_o1 = analysis["paired_resampling_sensitivity_o1"]
    paired_dbg = analysis["paired_resampling_sensitivity_debuginfo"]
    tel_avail = bool(analysis["telemetry_available"])

    o1_counts: Counter[str] = Counter(x["primary_rustc_g_over_rattle"]["verdict"] for x in o1_results)
    o1_ng_counts: Counter[str] = Counter(
        x["secondary_rustc_nog_over_rattle"]["verdict"] for x in o1_results
    )
    o1_cg_counts: Counter[str] = Counter(
        x["secondary_cargo_dev_over_rattle"]["verdict"] for x in o1_results
    )
    o2_counts: Counter[str] = Counter(x["primary_rattle_inc_body"]["verdict"] for x in o2_results)
    o2_e2b_counts: Counter[str] = Counter(
        x["rattle_inc_body_e2b"]["verdict_e2b"] for x in o2_results
    )

    n_cfg_o1 = len(o1_results)
    p_chg_g = sum(
        1 for x in paired_o1 if x["primary_rustc_g_over_rattle"]["verdict_changed_vs_independent"]
    )
    p_chg_ng = sum(
        1
        for x in paired_o1
        if x["secondary_rustc_nog_over_rattle"]["verdict_changed_vs_independent"]
    )
    p_chg_cg = sum(
        1
        for x in paired_o1
        if x["secondary_cargo_dev_over_rattle"]["verdict_changed_vs_independent"]
    )

    b = inc["rattle_inc_body"]
    w = inc["rattle_watch_body"]
    dep_gt100 = inc["rattle_inc_dep_configs_median_gt_100ms"]

    short_commit = (
        analysis["source_commit"][:7] if analysis["source_commit"] != "unknown" else "unknown"
    )
    rattle_sha = tc["rattle_sha256"][:16] + "..." if tc["rattle_sha256"] else "not recorded"
    ci_pct = int(round((1.0 - boot["alpha"]) * 100))

    dep_summary_text = (
        ", ".join(
            f"({d['size']}, {d['layout']}, {d['cores']}c): {d['compiler_median_ms']:.2f} ms"
            for d in dep_gt100
        )
        if dep_gt100
        else "none"
    )

    lines = [
        "# P1 Compile-Latency Analysis",
        "",
        (
            f"Run label `{analysis['label']}`, timestamp `{analysis['timestamp_utc']}`, "
            f"harness commit `{short_commit}` (`{analysis['source_commit']}`), run seed `{analysis['run_seed']}`, "
            f"power plan: `{analysis['power_scheme']}`. "
            f"Total rows: {integ['total_rows']} ({integ['measured_rows']} measured, {integ['warmup_rows']} warmup; "
            f"{integ['failed_rows']} failed checks; {integ['n_configs']}/{integ['expected_n_configs']} configurations complete; "
            f"affinity matches metadata: `{integ['affinity_matches_meta']}`). "
            f"Toolchains: `{tc['rustc_version']}`, `{tc['cargo_version']}`, Rattle SHA-256 `{rattle_sha}`. "
            f"Bootstrap: {boot['n_resamples']:,} resamples, {ci_pct}% percentile CI, seed `{boot['seed']}`."
        ),
        "",
        "## Protocol vs. Analysis Choices",
        "",
        (
            "PREREG.md specifies flagging rows that overlap host CPU above 30% (never dropping observations) "
            f"and using {boot['n_resamples']:,}-resample {ci_pct}% bootstrap CIs. "
            "PREREG.md does not explicitly prescribe +/-1000 ms telemetry padding, "
            "the 5000 ms nearest-sample fallback, or independent vs. paired resampling. "
            "Those parameters are treated here as analysis choices and checked via sensitivity tables below."
        ),
        "",
        f"## Summary Verdicts ({n_cfg_o1} Configurations: {len(mat['sizes'])} Sizes x {len(mat['layouts'])} Layouts x {len(mat['cores'])} Core Budgets)",
        "",
        f"- O1 primary (`rustc_debug_g / rattle_debug_cold >= 10x`): {dict(sorted(o1_counts.items()))}",
        f"- O1 secondary (`rustc_debug_nog / rattle_debug_cold >= 10x`): {dict(sorted(o1_ng_counts.items()))}",
        f"- O1 secondary (`cargo_dev_cold / rattle_debug_cold >= 10x`): {dict(sorted(o1_cg_counts.items()))}",
        f"- O2 primary (`rattle_inc_body` trigger-to-`ok` < 100 ms): {dict(sorted(o2_counts.items()))}",
        f"- O2 complete edit-to-binary (`rattle_inc_body` incl. `fsync` < 100 ms): {dict(sorted(o2_e2b_counts.items()))}",
        (
            f"- `rattle_inc_body` individual runs (n={b['n_measured']}): "
            f"compiler trigger-to-`ok` {b['compiler_wall_lt_100ms']}/{b['n_measured']} under 100 ms, "
            f"{b['compiler_wall_lt_50ms']}/{b['n_measured']} under 50 ms (max {b['compiler_wall_max_ms']:.2f} ms); "
            f"complete edit-to-binary {b['edit_to_bin_lt_100ms']}/{b['n_measured']} under 100 ms, "
            f"{b['edit_to_bin_lt_50ms']}/{b['n_measured']} under 50 ms (max {b['edit_to_bin_max_ms']:.2f} ms)."
        ),
        (
            f"- `rattle_watch_body` individual runs (n={w['n_measured']}): "
            f"edit-to-binary {w['edit_to_bin_lt_100ms']}/{w['n_measured']} under 100 ms, "
            f"{w['edit_to_bin_lt_50ms']}/{w['n_measured']} under 50 ms (max {w['edit_to_bin_max_ms']:.2f} ms)."
        ),
        (
            f"- `rattle_inc_dep` configurations with median > 100 ms: {len(dep_gt100)}/{n_cfg_o1} "
            f"({dep_summary_text})."
        ),
    ]

    if tel_avail:
        sens_pad_o1 = analysis["telemetry_sensitivity_padded_o1"]
        sens_pad_o2 = analysis["telemetry_sensitivity_padded_o2"]
        sens_eh_o1 = analysis["telemetry_sensitivity_excluding_confirmed_high_o1"]
        sens_eh_o2 = analysis["telemetry_sensitivity_excluding_confirmed_high_o2"]
        sens_ol_o1 = analysis["telemetry_sensitivity_observed_low_only_o1"]
        sens_ol_o2 = analysis["telemetry_sensitivity_observed_low_only_o2"]
        pad1_chg = sum(1 for x in sens_pad_o1 if x["verdict_changed"])
        pad2_chg = sum(1 for x in sens_pad_o2 if x["verdict_changed"])
        eh1_chg = sum(1 for x in sens_eh_o1 if x["verdict_changed"])
        eh2_chg = sum(1 for x in sens_eh_o2 if x["verdict_changed"])
        ol1_avail = sum(1 for x in sens_ol_o1 if x["point_estimate_available"])
        ol2_avail = sum(1 for x in sens_ol_o2 if x["point_estimate_available"])
        ns_meas = ts["narrow_load_states_measured"]
        lines += [
            (
                f"- Internal-window Windows CPU load states (narrow, measured n={integ['measured_rows']}): "
                f"observed_low_le_30={ns_meas.get('observed_low_le_30', 0)}, "
                f"observed_high_gt_30={ns_meas.get('observed_high_gt_30', 0)}, "
                f"unknown_no_internal_sample={ns_meas.get('unknown_no_internal_sample', 0)}. "
                "Missing internal telemetry is never classified as confirmed clean."
            ),
            (
                f"- Padded-window analysis choice (>{ts['host_load_threshold_pct']:.0f}% Windows CPU, +/-{ts['join_pad_ms']:.0f} ms): "
                f"{ts['rows_flagged_gt_30_narrow']}/{integ['total_rows']} total rows "
                f"({ts['meas_rows_flagged_gt_30_narrow']}/{integ['measured_rows']} measured) flagged. Zero observations dropped."
            ),
            (
                f"- Sensitivity verdict changes vs. all-rows independent estimates: "
                f"padded <=30% (retains unknown) O1={pad1_chg}/{n_cfg_o1}, O2={pad2_chg}/{n_cfg_o1}; "
                f"excluding confirmed high only (retains unknown) O1={eh1_chg}/{n_cfg_o1}, O2={eh2_chg}/{n_cfg_o1}; "
                f"paired resampling O1 primary={p_chg_g}/{n_cfg_o1}, "
                f"`rustc_debug_nog`={p_chg_ng}/{n_cfg_o1}, `cargo_dev_cold`={p_chg_cg}/{n_cfg_o1}."
            ),
            (
                f"- Descriptive `observed_low_only` coverage (counts and point estimates only; no CIs or verdicts): "
                f"O1 point estimates available in {ol1_avail}/{n_cfg_o1} configs; "
                f"O2 point estimates available in {ol2_avail}/{n_cfg_o1} configs."
            ),
        ]
    else:
        lines += [
            "- Telemetry: **unavailable** (dependent sensitivity analyses omitted; reference telemetry is never substituted).",
            (
                f"- Paired resampling verdict changes vs. independent estimates: "
                f"O1 primary={p_chg_g}/{n_cfg_o1}, `rustc_debug_nog`={p_chg_ng}/{n_cfg_o1}, `cargo_dev_cold`={p_chg_cg}/{n_cfg_o1}."
            ),
        ]

    lines += [
        "",
        "## O1: Cold Debug Build Ratios (Rust / Rattle)",
        "",
        f"Independent {boot['n_resamples']:,}-resample {ci_pct}% percentile bootstrap CIs (analysis choice; paired sensitivity follows below). All Rattle builds use `--unproved`. Verdicts are evaluated from unrounded CI bounds.",
        "",
        f"| Size | Layout | Cores | `rattle_debug_cold` (ms) | `rustc_debug_g` (ms) | Primary Ratio [{ci_pct}% CI] | Verdict | `rustc_debug_nog` Ratio [{ci_pct}% CI] | `cargo_dev_cold` Ratio [{ci_pct}% CI] |",
        "|---:|---|---:|---:|---:|---:|---|---:|---:|",
    ]
    for x in o1_results:
        pg = x["primary_rustc_g_over_rattle"]
        png = x["secondary_rustc_nog_over_rattle"]
        pcg = x["secondary_cargo_dev_over_rattle"]
        lines.append(
            f"| {x['size']} | {x['layout']} | {x['cores']} | {x['rattle_debug_cold_ms']:.2f} | {x['rustc_debug_g_ms']:.2f} "
            f"| {pg['ratio']:.2f}x [{pg['ci95'][0]:.2f}, {pg['ci95'][1]:.2f}] | {pg['verdict']} "
            f"| {png['ratio']:.2f}x [{png['ci95'][0]:.2f}, {png['ci95'][1]:.2f}] "
            f"| {pcg['ratio']:.2f}x [{pcg['ci95'][0]:.2f}, {pcg['ci95'][1]:.2f}] |"
        )

    lines += [
        "",
        "## Debug-Information Difference (`rustc_debug_g` vs `rustc_debug_nog`)",
        "",
        f"Rattle executables include function names without line or unwind tables. This isolates the cost of `-g` in `{tc['rustc_version']}` (independent bootstrap; paired sensitivity follows below):",
        "",
        f"| Size | Layout | Cores | `-g` (ms) | no `-g` (ms) | Diff (ms) [{ci_pct}% CI] | Ratio [{ci_pct}% CI] |",
        "|---:|---|---:|---:|---:|---:|---:|",
    ]
    for d in debuginfo_results:
        lines.append(
            f"| {d['size']} | {d['layout']} | {d['cores']} | {d['rustc_debug_g_ms']:.2f} | {d['rustc_debug_nog_ms']:.2f} "
            f"| {d['diff_ms']:+.2f} [{d['diff_ci95_ms'][0]:+.2f}, {d['diff_ci95_ms'][1]:+.2f}] "
            f"| {d['ratio_g_over_nog']:.3f}x [{d['ratio_ci95'][0]:.3f}, {d['ratio_ci95'][1]:.3f}] |"
        )

    lines += [
        "",
        "## O2: Incremental and Watch Latencies (ms)",
        "",
        "Reports compiler trigger-to-`ok` (`rattle_inc_body` primary) separately from complete edit-to-binary latency including `fsync` (`e2b`). For `rattle_watch_body`, `wall_ns == edit_to_bin_ns` and `compiler_wall_ns` is a post-`fsync` lower bound. `rattle_inc_*` and `rattle_watch_body` run in persistent compiler sessions; `cargo_dev_inc_*` includes Cargo invocation overhead.",
        "",
        f"| Size | Layout | Cores | `rattle_inc_body` comp [{ci_pct}% CI] | Verdict | `rattle_inc_body` e2b [{ci_pct}% CI] | `rattle_inc_dep` comp | `rattle_watch_body` e2b | `noop` | `cargo_inc_body` | `cargo_inc_dep` |",
        "|---:|---|---:|---:|---|---:|---:|---:|---:|---:|---:|",
    ]
    for x in o2_results:
        p = x["primary_rattle_inc_body"]
        e = x["rattle_inc_body_e2b"]
        d = x["rattle_inc_dep"]
        wt = x["rattle_watch_body_e2b"]
        n = x["rattle_inc_noop_overhead"]
        lines.append(
            f"| {x['size']} | {x['layout']} | {x['cores']} "
            f"| {p['median_ms']:.2f} [{p['ci95'][0]:.2f}, {p['ci95'][1]:.2f}] | {p['verdict']} "
            f"| {e['median_ms']:.2f} [{e['ci95'][0]:.2f}, {e['ci95'][1]:.2f}] "
            f"| {d['median_ms']:.2f} | {wt['median_ms']:.2f} | {n['median_ms']:.2f} "
            f"| {x['cargo_dev_inc_body_ms']:.2f} | {x['cargo_dev_inc_dep_ms']:.2f} |"
        )

    lines += [
        "",
        "### Observed `rattle_inc_body` Runs at or Above 50 ms",
        "",
        "| Size | Layout | Cores | Rep | Compiler trigger-to-`ok` (ms) | `fsync` (ms) | Complete edit-to-binary (ms) |",
        "|---:|---|---:|---:|---:|---:|---:|",
    ]
    if b["runs_ge_50ms"]:
        for r in b["runs_ge_50ms"]:
            lines.append(
                f"| {r['size']} | {r['layout']} | {r['cores']} | {r['rep']} "
                f"| {r['compiler_wall_ms']:.3f} | {r['fsync_ms']:.3f} | {r['edit_to_bin_ms']:.3f} |"
            )
    else:
        lines.append("| none | - | - | - | - | - | - |")

    lines += [
        "",
        "### `rattle_inc_dep` Configurations Exceeding 100 ms Median",
        "",
        "| Size | Layout | Cores | Compiler Median (ms) | Compiler Min-Max (ms) | Edit-to-Binary Median (ms) | Edit-to-Binary Max (ms) |",
        "|---:|---|---:|---:|---:|---:|---:|",
    ]
    if dep_gt100:
        for d in dep_gt100:
            lines.append(
                f"| {d['size']} | {d['layout']} | {d['cores']} | {d['compiler_median_ms']:.3f} "
                f"| {d['compiler_min_ms']:.3f}-{d['compiler_max_ms']:.3f} "
                f"| {d['e2b_median_ms']:.3f} | {d['e2b_max_ms']:.3f} |"
            )
    else:
        lines.append("| none | - | - | - | - | - | - |")

    lines += [
        "",
        "## Telemetry Coverage, Load States, and Sensitivity Checks",
        "",
    ]
    if not tel_avail:
        lines += [
            "Telemetry files (`telemetry/run_win.csv` and `telemetry/run_wsl.csv`) were not supplied for this run. "
            "Telemetry status is **unavailable**, and all telemetry-dependent sensitivity tables are omitted. "
            "Reference telemetry is never substituted.",
        ]
    else:
        ns_all = ts["narrow_load_states_all"]
        ns_meas = ts["narrow_load_states_measured"]
        os_all = ts["outer_load_states_all"]
        os_meas = ts["outer_load_states_measured"]
        km_states = ts["key_mode_load_states_measured"]
        nc_all = ts["narrow_join_categories_all"]
        nc_meas = ts["narrow_join_categories_measured"]
        oc_all = ts["outer_join_categories_all"]
        oc_meas = ts["outer_join_categories_measured"]
        sens_pad_o1 = analysis["telemetry_sensitivity_padded_o1"]
        sens_pad_o2 = analysis["telemetry_sensitivity_padded_o2"]
        sens_eh_o1 = analysis["telemetry_sensitivity_excluding_confirmed_high_o1"]
        sens_eh_o2 = analysis["telemetry_sensitivity_excluding_confirmed_high_o2"]
        sens_ol_o1 = analysis["telemetry_sensitivity_observed_low_only_o1"]
        sens_ol_o2 = analysis["telemetry_sensitivity_observed_low_only_o2"]

        lines += [
            (
                f"Run span: {ts['duration_s']} s. Windows telemetry sampling gap: {ts['win_sampling_gap']}. "
                f"WSL2 telemetry sampling gap: {ts['wsl_sampling_gap']}. "
                "Because Windows telemetry samples roughly once per second, short compiles usually fall between samples. "
                "Every row is classified strictly by internal samples inside `[t0, t1]` into three mutually exclusive states: "
                "`observed_low_le_30` (>=1 internal sample, max <= 30%), `observed_high_gt_30` (>=1 internal sample, max > 30%), "
                "and `unknown_no_internal_sample` (0 internal samples). Unknown observations are never treated as confirmed clean."
            ),
            "",
            "### Internal-Window Load States",
            "",
            "| Window | State | All Rows | Measured Rows |",
            "|---|---|---:|---:|",
        ]
        for win_label, s_all, s_meas in (("narrow", ns_all, ns_meas), ("outer", os_all, os_meas)):
            for st in ("observed_low_le_30", "observed_high_gt_30", "unknown_no_internal_sample"):
                lines.append(f"| {win_label} | `{st}` | {s_all.get(st, 0)} | {s_meas.get(st, 0)} |")

        lines += [
            "",
            "### Key-Mode Narrow Internal Load States (Measured Rows)",
            "",
            "| Mode | `observed_low_le_30` | `observed_high_gt_30` | `unknown_no_internal_sample` |",
            "|---|---:|---:|---:|",
        ]
        for m_name, m_counts in km_states.items():
            lines.append(
                f"| `{m_name}` | {m_counts.get('observed_low_le_30', 0)} "
                f"| {m_counts.get('observed_high_gt_30', 0)} "
                f"| {m_counts.get('unknown_no_internal_sample', 0)} |"
            )

        lines += [
            "",
            "### Detailed Join Categories (Combining Internal State with Padded Analysis Choice)",
            "",
            "| Window | Category | All Rows | Measured Rows |",
            "|---|---|---:|---:|",
        ]
        for win_label, c_all, c_meas in (("narrow", nc_all, nc_meas), ("outer", oc_all, oc_meas)):
            for cat in sorted(set(c_all) | set(c_meas)):
                lines.append(f"| {win_label} | `{cat}` | {c_all.get(cat, 0)} | {c_meas.get(cat, 0)} |")

        lines += [
            "",
            f"- Windows CPU total (%): {ts['win_cpu_total_pct']}",
            f"- Windows CPU perf (%): {ts['win_cpu_perf_pct']}",
            f"- Windows queue len: {ts['win_proc_queue_len']}",
            f"- WSL2 CPU total (%): {ts['wsl_cpu_total_pct']}",
            f"- WSL2 steal (%): {ts['wsl_steal_pct']}",
            "",
            "### O1 Sensitivity: Padded Neighborhood vs. Excluding Confirmed High vs. Descriptive Observed-Low-Only",
            "",
            (
                f"Distinguishes (1) padded +/-{ts['join_pad_ms']:.0f} ms neighborhood <= 30% (retains unknown rows with quiet neighborhood), "
                "(2) excluding confirmed `observed_high_gt_30` only (explicitly retains unknown/unsampled rows), and "
                "(3) `observed_low_only` (descriptive only: sample counts and point estimates where available; inferential CIs and verdicts are suppressed due to sparse samples)."
            ),
            "",
            f"| Size | Layout | Cores | Padded n (R/Rt, unk R/Rt) | Padded [{ci_pct}% CI] (Verdict) | Excl. High n (R/Rt, unk R/Rt) | Excl. High [{ci_pct}% CI] (Verdict) | Obs. Low Only n (R/Rt) | Obs. Low Point Est. (no CI/verdict) |",
            "|---:|---|---:|---:|---:|---:|---:|---:|---:|",
        ]
        for sp, se, so in zip(sens_pad_o1, sens_eh_o1, sens_ol_o1):
            p_txt = (
                f"{sp['ratio_retained']:.2f}x [{sp['ci95_retained'][0]:.2f}, {sp['ci95_retained'][1]:.2f}] ({sp['verdict_retained']})"
                if sp["ratio_retained"] is not None
                else "n/a (insufficient_data)"
            )
            e_txt = (
                f"{se['ratio_retained']:.2f}x [{se['ci95_retained'][0]:.2f}, {se['ci95_retained'][1]:.2f}] ({se['verdict_retained']})"
                if se["ratio_retained"] is not None
                else "n/a (insufficient_data)"
            )
            o_txt = (
                f"{so['ratio_observed_low']:.2f}x"
                if so["ratio_observed_low"] is not None
                else "n/a"
            )
            lines.append(
                f"| {sp['size']} | {sp['layout']} | {sp['cores']} "
                f"| {sp['n_rust_retained']}/{sp['n_rattle_retained']} ({sp['n_rust_unknown_retained']}/{sp['n_rattle_unknown_retained']}) | {p_txt} "
                f"| {se['n_rust_retained']}/{se['n_rattle_retained']} ({se['n_rust_unknown_retained']}/{se['n_rattle_unknown_retained']}) | {e_txt} "
                f"| {so['n_rust_observed_low']}/{so['n_rattle_observed_low']} | {o_txt} |"
            )

        lines += [
            "",
            "### O2 Sensitivity (`rattle_inc_body`): Padded Neighborhood vs. Excluding Confirmed High vs. Descriptive Observed-Low-Only",
            "",
            f"| Size | Layout | Cores | Padded n (unk) | Padded [{ci_pct}% CI] (Verdict) | Excl. High n (unk) | Excl. High [{ci_pct}% CI] (Verdict) | Obs. Low Only n | Obs. Low Point Est. (no CI/verdict) |",
            "|---:|---|---:|---:|---:|---:|---:|---:|---:|",
        ]
        for sp, se, so in zip(sens_pad_o2, sens_eh_o2, sens_ol_o2):
            p_txt = (
                f"{sp['median_retained']:.2f} ms [{sp['ci95_retained'][0]:.2f}, {sp['ci95_retained'][1]:.2f}] ({sp['verdict_retained']})"
                if sp["median_retained"] is not None
                else "n/a (insufficient_data)"
            )
            e_txt = (
                f"{se['median_retained']:.2f} ms [{se['ci95_retained'][0]:.2f}, {se['ci95_retained'][1]:.2f}] ({se['verdict_retained']})"
                if se["median_retained"] is not None
                else "n/a (insufficient_data)"
            )
            o_txt = (
                f"{so['median_observed_low_ms']:.2f} ms"
                if so["median_observed_low_ms"] is not None
                else "n/a"
            )
            lines.append(
                f"| {sp['size']} | {sp['layout']} | {sp['cores']} "
                f"| {sp['n_retained']} ({sp['n_unknown_retained']}) | {p_txt} "
                f"| {se['n_retained']} ({se['n_unknown_retained']}) | {e_txt} "
                f"| {so['n_observed_low']} | {o_txt} |"
            )

    lines += [
        "",
        "## Paired-Resampling Bootstrap Sensitivity",
        "",
        (
            "Because modes execute in shuffled order within each `(size, layout, cores, rep)` round, "
            "this sensitivity check resamples repetition index `rep` jointly across numerator and denominator "
            f"({boot['n_resamples']:,} resamples, seed `{boot['sensitivity_streams']['paired_resampling_seed']}`). "
            "Independent vs. paired resampling is an analysis choice; PREREG.md specifies 5,000-resample 95% bootstrap CIs "
            "without prescribing one scheme over the other."
        ),
        "",
        f"| Size | Layout | Cores | Indep Primary [{ci_pct}% CI] | Paired Primary [{ci_pct}% CI] | Changed | Indep `no -g` [{ci_pct}% CI] | Paired `no -g` [{ci_pct}% CI] | Paired `cargo` [{ci_pct}% CI] | Paired `-g` minus `no -g` (ms) |",
        "|---:|---|---:|---:|---:|---|---:|---:|---:|---:|",
    ]
    for x, p, pd in zip(o1_results, paired_o1, paired_dbg):
        ip = x["primary_rustc_g_over_rattle"]
        pp = p["primary_rustc_g_over_rattle"]
        ing = x["secondary_rustc_nog_over_rattle"]
        png = p["secondary_rustc_nog_over_rattle"]
        pcg = p["secondary_cargo_dev_over_rattle"]
        lines.append(
            f"| {x['size']} | {x['layout']} | {x['cores']} "
            f"| {ip['ratio']:.2f}x [{ip['ci95'][0]:.2f}, {ip['ci95'][1]:.2f}] "
            f"| {pp['ratio']:.2f}x [{pp['ci95'][0]:.2f}, {pp['ci95'][1]:.2f}] "
            f"| {pp['verdict_changed_vs_independent']} "
            f"| {ing['ratio']:.2f}x [{ing['ci95'][0]:.2f}, {ing['ci95'][1]:.2f}] "
            f"| {png['ratio']:.2f}x [{png['ci95'][0]:.2f}, {png['ci95'][1]:.2f}] "
            f"| {pcg['ratio']:.2f}x [{pcg['ci95'][0]:.2f}, {pcg['ci95'][1]:.2f}] "
            f"| {pd['diff_ms']:+.2f} [{pd['diff_ci95_ms'][0]:+.2f}, {pd['diff_ci95_ms'][1]:+.2f}] |"
        )

    lines += [
        "",
        "## Borderline Unrounded CI Verification",
        "",
        (
            f"Lists every O1 CI bound within {O1_BORDERLINE_TOL} of 10.0 and every O2 CI bound within "
            f"{O2_BORDERLINE_TOL_MS:.0f} ms of 100.0 ms, evaluated strictly on unrounded floats "
            "(display rounding can mask which side of a decision boundary a bound falls on)."
        ),
        "",
        "| Objective | Size | Layout | Cores | Series | Point (6dp) | CI Lower (6dp) | CI Upper (6dp) | Unrounded Verdict | 2dp Rounded Verdict | Rounding Differs |",
        "|---|---:|---|---:|---|---:|---:|---:|---|---|---|",
    ]
    if b_checks:
        for bc in b_checks:
            lines.append(
                f"| {bc['objective']} | {bc['size']} | {bc['layout']} | {bc['cores']} | `{bc['series']}` "
                f"| {bc['point_exact']:.6f} | {bc['lo_exact']:.6f} | {bc['hi_exact']:.6f} "
                f"| {bc['verdict_unrounded']} | {bc['verdict_rounded_2dp']} | {bc['rounding_changes_verdict']} |"
            )
    else:
        lines.append("| none | - | - | - | - | - | - | - | - | - | - |")

    lines += [
        "",
        "## Scope, Edit Definitions, and Resource-Accounting Notes",
        "",
        "- Synthetic programs: generated deterministically by `scripts/gen_source.py` (each ~59-line unit contains a struct, `impl`, `Mixer`/`Reducer` trait impls, leaf function, `for`/`while` loops, `enum Op`/`match`, generic calls, and a closure). Results apply to this feature mix, not arbitrary production codebases.",
        "- Exact body edit (`rattle_inc_body`, `rattle_watch_body`, `cargo_dev_inc_body`): inside `f_0_leaf` (`src/main.rs` for `single`, `src/u000.rs` for `multi`) at `// EDIT_BODY_MARKER`, adds `0x12345` (mod `2^64`) to the hex `u64` multiplier constant in `x.wrapping_mul(0x<hex>u64).rotate_left(<r1>u32)` without altering signatures or struct layouts.",
        "- Exact shared-structure edit (`rattle_inc_dep`, `cargo_dev_inc_dep`): replaces the `// EDIT_DEP_STATE_BEGIN` to `// EDIT_DEP_STATE_END` block (`src/main.rs` for `single`, `src/common.rs` for `multi`) to add field `pub e: u64` to `pub struct State`, initialize it in `State::new`, and fold it into `State::mix` and `State::finalize`. Every generated unit references `State`.",
        "- `--unproved` builds: all Rattle compilations pass `--unproved` in the Rust dialect (`.rs`), skipping AnTT proof checking.",
        "- Debug-information differences: Rattle emits function names without line or unwind tables; `rustc_debug_g` passes `-g` while `rustc_debug_nog` omits `-g`.",
        "- Persistent sessions vs Cargo overhead: `rattle_inc_*` and `rattle_watch_body` reuse a persistent compiler process, whereas `cargo_dev_cold` and `cargo_dev_inc_*` invoke `cargo build --offline` per measurement.",
        f"- Pinning: CPU mapping from metadata `{mat['cpu_map']}` (observed `{integ['cpus_seen']}`).",
        f"- Locking: `{integ['lock_info'].get('lock_mode', 'unknown')}` held from before crate generation through atomic output promotion.",
        f"- Resource accounting (`wait4_rusage`): {analysis['resource_accounting_limitations'].get('wait4_rusage', '')}",
        f"- Resource accounting (`proc_pid_stat_plus_session_vmhwm`): {analysis['resource_accounting_limitations'].get('proc_pid_stat_plus_session_vmhwm', '')}",
        f"- Virtualization (`wsl2`): {analysis['resource_accounting_limitations'].get('wsl2', '')}",
        "",
    ]

    return "\n".join(lines)


def diff_summary(name: str, expected: str, actual: str) -> str:
    exp_lines = expected.splitlines()
    act_lines = actual.splitlines()
    diff = list(
        difflib.unified_diff(
            exp_lines,
            act_lines,
            fromfile=f"committed/{name}",
            tofile=f"generated/{name}",
            lineterm="",
            n=2,
        )
    )
    return "\n".join(diff[:30])


def main() -> int:
    ap = argparse.ArgumentParser(
        description="Analyze P1 compile-latency data or verify derived outputs read-only."
    )
    ap.add_argument(
        "--data-dir",
        type=Path,
        default=DEFAULT_DATA_DIR,
        help="Study directory containing raw/, optional telemetry/, and optional logs/preflight.json",
    )
    ap.add_argument(
        "--out-dir",
        type=Path,
        default=None,
        help="Output directory for generated files (defaults to --data-dir only with --update)",
    )
    ap.add_argument(
        "--check",
        action="store_true",
        help="Read-only verification that derived files match regenerated outputs",
    )
    ap.add_argument(
        "--update",
        action="store_true",
        help="Allow overwriting derived output files in --out-dir or --data-dir",
    )
    ap.add_argument(
        "--require-telemetry",
        action="store_true",
        help="Fail if telemetry/run_win.csv and telemetry/run_wsl.csv are absent",
    )
    ap.add_argument("--n-boot", type=int, default=N_BOOT)
    ap.add_argument("--boot-seed", type=int, default=BOOT_SEED)
    args = ap.parse_args()

    data_dir = args.data_dir.resolve()
    annotated_csv, analysis, analysis_md = analyze(
        data_dir,
        n_boot=args.n_boot,
        boot_seed=args.boot_seed,
        require_telemetry=args.require_telemetry,
    )
    analysis_json = json.dumps(analysis, indent=2) + "\n"

    outputs = {
        "results_with_telemetry.csv": annotated_csv,
        "analysis.json": analysis_json,
        "ANALYSIS.md": analysis_md,
    }

    if args.check:
        mismatches = []
        for name, expected_text in outputs.items():
            path = data_dir / name
            if not path.is_file():
                mismatches.append((name, f"missing file: {path}"))
                continue
            actual_bytes = path.read_bytes()
            expected_bytes = expected_text.encode("utf-8")
            if actual_bytes != expected_bytes:
                mismatches.append(
                    (name, diff_summary(name, path.read_text(encoding="utf-8"), expected_text))
                )
        if mismatches:
            for name, msg in mismatches:
                print(f"MISMATCH in {name}:\n{msg}", file=sys.stderr)
            return 1
        integ = analysis["integrity"]
        print(
            f"OK: verified {len(outputs)} derived files in {data_dir} "
            f"({integ['total_rows']} rows, {integ['n_configs']} configs, 0 mismatches)."
        )
        return 0

    if args.out_dir is not None:
        target = args.out_dir.resolve()
        if target.exists() and not target.is_dir():
            raise SystemExit(f"Output path exists and is not a directory: {target}")
        if target == data_dir and not args.update:
            raise SystemExit(
                f"Refusing to overwrite reference outputs in {data_dir} without --update. "
                "Pass a separate --out-dir or use --check."
            )
    elif args.update:
        target = data_dir
    else:
        raise SystemExit("Specify --check (read-only), --out-dir <path>, or --update.")

    existing = [name for name in OUTPUT_FILENAMES if (target / name).exists()]
    if existing and not args.update:
        raise SystemExit(
            f"Refusing to overwrite existing output file(s) in {target}: {', '.join(existing)}. "
            "Pass a fresh --out-dir or specify --update."
        )

    target.mkdir(parents=True, exist_ok=True)
    for name, text in outputs.items():
        (target / name).write_bytes(text.encode("utf-8"))

    ts = analysis["telemetry_run_span"]
    print(f"Wrote {', '.join(outputs)} to {target}")
    if analysis["telemetry_available"]:
        ns = ts["narrow_load_states_measured"]
        ol1 = sum(
            1 for x in analysis["telemetry_sensitivity_observed_low_only_o1"] if x["point_estimate_available"]
        )
        ol2 = sum(
            1 for x in analysis["telemetry_sensitivity_observed_low_only_o2"] if x["point_estimate_available"]
        )
        print(
            f"Narrow measured states: low={ns.get('observed_low_le_30', 0)}, "
            f"high={ns.get('observed_high_gt_30', 0)}, "
            f"unknown={ns.get('unknown_no_internal_sample', 0)}"
        )
        print(f"Descriptive observed_low_only point estimates available: O1={ol1}/16 O2={ol2}/16")
    else:
        print("Telemetry: unavailable (dependent sensitivity analyses omitted)")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
