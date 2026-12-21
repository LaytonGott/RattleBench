#!/usr/bin/env python3
"""Generate or verify SENSITIVITY.md (leave-one-workload-out sensitivity check).

Reads core measured rows from results/, validation/session_a/, and
validation/session_b/ strictly read-only, reusing analyze.py's geometric mean
and workload-stratified paired bootstrap implementation directly.

Modes:
  --write  Write SENSITIVITY.md at the repository root (no alternate path).
  --check  Regenerate in memory and exit non-zero if SENSITIVITY.md differs byte-for-byte.
"""
from __future__ import annotations

import argparse
import csv
import inspect
import sys
from collections import defaultdict
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(REPO_ROOT))
sys.path.insert(0, str(REPO_ROOT / "scripts"))

import analyze  # noqa: E402
from path_guards import atomic_write_bytes  # noqa: E402

BASELINE_LANG = "rust"
OUTPUT_FILENAME = "SENSITIVITY.md"
OUTPUT_PATH = (REPO_ROOT / OUTPUT_FILENAME).resolve()

DATASETS = (
    ("reference", "Reference (`results/`)", Path("results")),
    ("session_a", "Validation session A (`validation/session_a/`)", Path("validation") / "session_a"),
    ("session_b", "Validation session B (`validation/session_b/`)", Path("validation") / "session_b"),
)

_BOOT_PARAMS = inspect.signature(analyze.paired_bootstrap_geomean_ci).parameters
BOOT_N = _BOOT_PARAMS["n_boot"].default
BOOT_ALPHA = _BOOT_PARAMS["alpha"].default
BOOT_SEED = _BOOT_PARAMS["seed"].default


def _format_rel_posix(path: Path) -> str:
    return path.as_posix()


def load_core_runs(runs_csv: Path) -> tuple[list[str], list[str], dict[tuple[str, str], dict[int, float]]]:
    """Load measured core internal_ns values (converted via / 1e6 as in analyze.py)."""
    if not runs_csv.is_file():
        raise SystemExit(f"Missing input CSV: {runs_csv}")

    by_wl_rep_ms: dict[tuple[str, str], dict[int, float]] = defaultdict(dict)
    seen_keys: set[tuple[str, str, int]] = set()
    with runs_csv.open(encoding="utf-8") as f:
        for row in csv.DictReader(f):
            if row.get("suite") != "core" or row.get("phase") != "measure":
                continue
            wl = row["workload"]
            lang = row["lang"]
            rep_i = int(row["rep"])
            int_ns = int(row["internal_ns"])
            if int_ns <= 0:
                raise SystemExit(f"Non-positive internal_ns in {runs_csv} for {wl}/{lang} rep {rep_i}")
            uniq = (wl, lang, rep_i)
            if uniq in seen_keys:
                raise SystemExit(f"Duplicate measured core row in {runs_csv}: {uniq}")
            seen_keys.add(uniq)
            by_wl_rep_ms[(wl, lang)][rep_i] = float(int_ns) / 1e6

    core_wls = sorted({wl for wl, _ in by_wl_rep_ms})
    expected = sorted(analyze.EXPECTED_CORE_WORKLOADS)
    if core_wls != expected:
        raise SystemExit(f"Unexpected core workload set in {runs_csv}: got {core_wls}, expected {expected}")

    wl_lang_sets = [{lang for wl, lang in by_wl_rep_ms if wl == w} for w in core_wls]
    common_langs = set.intersection(*wl_lang_sets)
    if BASELINE_LANG not in common_langs:
        raise SystemExit(f"Baseline variant '{BASELINE_LANG}' missing from one or more core workloads in {runs_csv}")

    ordered_langs = [lang for lang in analyze.CORE_PRIMARY_LANGS if lang in common_langs]
    ordered_langs.extend(sorted(common_langs - set(ordered_langs)))
    return core_wls, ordered_langs, by_wl_rep_ms


def _compute_subset(
    by_wl_rep_ms: dict[tuple[str, str], dict[int, float]],
    workloads: list[str],
    lang: str,
    subset_label: str,
    dropped: str | None,
) -> dict[str, object]:
    pairs = [(by_wl_rep_ms[(w, lang)], by_wl_rep_ms[(w, BASELINE_LANG)]) for w in workloads]
    pt, lo, hi = analyze.paired_bootstrap_geomean_ci(pairs)
    if pt is None or lo is None or hi is None:
        raise SystemExit(f"Failed to compute paired bootstrap geomean for {lang} ({subset_label})")
    return {
        "subset": subset_label,
        "dropped": dropped,
        "ratio": pt,
        "ci_lo": lo,
        "ci_hi": hi,
        "index": 100.0 / pt,
    }


def compute_dataset_loo(dataset_key: str, heading: str, rel_dir: Path) -> dict[str, object]:
    runs_csv = (REPO_ROOT / rel_dir / "raw" / "runs.csv").resolve()
    core_wls, variants, by_wl_rep_ms = load_core_runs(runs_csv)

    variant_results = []
    for lang in variants:
        all_six = _compute_subset(by_wl_rep_ms, core_wls, lang, "all 6", None)
        loo_rows = []
        for drop_wl in core_wls:
            kept = [w for w in core_wls if w != drop_wl]
            loo_rows.append(_compute_subset(by_wl_rep_ms, kept, lang, f"drop {drop_wl}", drop_wl))

        min_idx = min(row["index"] for row in loo_rows)
        max_idx = max(row["index"] for row in loo_rows)
        min_drops = [row["dropped"] for row in loo_rows if row["index"] == min_idx]
        max_drops = [row["dropped"] for row in loo_rows if row["index"] == max_idx]
        variant_results.append(
            {
                "lang": lang,
                "all_six": all_six,
                "loo": loo_rows,
                "min_index": min_idx,
                "min_drops": min_drops,
                "max_index": max_idx,
                "max_drops": max_drops,
            }
        )

    return {
        "key": dataset_key,
        "heading": heading,
        "runs_csv_rel": _format_rel_posix(rel_dir / "raw" / "runs.csv"),
        "core_wls": core_wls,
        "variants": variants,
        "results": variant_results,
    }


def compute_all_datasets() -> list[dict[str, object]]:
    return [compute_dataset_loo(key, heading, rel_dir) for key, heading, rel_dir in DATASETS]


def _format_drops(drops: list[str], n_total: int) -> str:
    if len(drops) == n_total:
        return "all tied"
    return ", ".join(drops)


def render_markdown(datasets: list[dict[str, object]]) -> str:
    lines: list[str] = [
        "# Leave-One-Workload-Out Sensitivity Check",
        "",
        "This document is a read-only sensitivity check generated by `scripts/loo_sensitivity.py`.",
        "The six-workload result in [README.md](README.md) remains the reference result.",
        "The bootstrap intervals reported here describe within-session repetition noise only,",
        "not cross-session drift, compiler changes, or hardware variance.",
        "No compiler winner is implied.",
        "",
        "## Method",
        "",
        "- Inputs (read-only): "
        + ", ".join(f"`{ds['runs_csv_rel']}`" for ds in datasets)
        + ".",
        "- Metric: for each `(workload, variant)`, the median of measured (`phase == \"measure\"`) `internal_ns`"
        " converted to milliseconds via `float(internal_ns) / 1e6`, divided by the `rust` median for the same"
        " workload, combined by geometric mean across the included core workloads (sorted lexicographically).",
        "  Speed index is `100 / ratio` computed from the full-precision geometric mean ratio (higher means lower runtime).",
        "- Reused `analyze.py` functions: `analyze.paired_bootstrap_geomean_ci` (which calls `analyze.percentile`),"
        " `analyze.EXPECTED_CORE_WORKLOADS`, and `analyze.CORE_PRIMARY_LANGS`.",
        f"- Bootstrap parameters: workload-stratified paired bootstrap with `n_boot={BOOT_N}`,"
        f" `alpha={BOOT_ALPHA}` (95% CI), and `seed={BOOT_SEED}` (defaults from `analyze.paired_bootstrap_geomean_ci`).",
        "- Core workloads (6): " + ", ".join(f"`{w}`" for w in analyze.EXPECTED_CORE_WORKLOADS) + ".",
        "- Variants included per dataset: every core variant present in all six core workloads, determined directly from `runs.csv`.",
        "- Regenerate: `python scripts/loo_sensitivity.py --write`.",
        "- Verify byte-for-byte: `python scripts/loo_sensitivity.py --check`.",
    ]

    for ds in datasets:
        variants_str = ", ".join(f"`{v}`" for v in ds["variants"])
        n_wls = len(ds["core_wls"])
        lines.extend(
            [
                "",
                f"## {ds['heading']}",
                "",
                f"Input: `{ds['runs_csv_rel']}`.",
                "",
                f"Core variants present in all six core workloads: {variants_str}.",
                "",
                "### Summary",
                "",
                "| Variant | All-6 ratio | All-6 95% CI | All-6 index | Min LOO index (dropped) | Max LOO index (dropped) |",
                "| --- | ---: | ---: | ---: | --- | --- |",
            ]
        )
        for vr in ds["results"]:
            a6 = vr["all_six"]
            min_label = f"{vr['min_index']:.2f} ({_format_drops(vr['min_drops'], n_wls)})"
            max_label = f"{vr['max_index']:.2f} ({_format_drops(vr['max_drops'], n_wls)})"
            lines.append(
                f"| `{vr['lang']}` | {a6['ratio']:.4f} | [{a6['ci_lo']:.4f}, {a6['ci_hi']:.4f}]"
                f" | {a6['index']:.2f} | {min_label} | {max_label} |"
            )

        for vr in ds["results"]:
            lines.extend(
                [
                    "",
                    f"### `{vr['lang']}`",
                    "",
                    "| Subset | Ratio vs rust | 95% CI | Index |",
                    "| --- | ---: | ---: | ---: |",
                ]
            )
            for row in [vr["all_six"], *vr["loo"]]:
                lines.append(
                    f"| {row['subset']} | {row['ratio']:.4f} | [{row['ci_lo']:.4f}, {row['ci_hi']:.4f}]"
                    f" | {row['index']:.2f} |"
                )

    return "\n".join(lines) + "\n"


def generate_bytes() -> bytes:
    return render_markdown(compute_all_datasets()).encode("utf-8")


def _ensure_repo_root_output() -> Path:
    dest = OUTPUT_PATH.resolve()
    expected = (REPO_ROOT.resolve() / OUTPUT_FILENAME).resolve()
    if dest != expected:
        raise SystemExit(f"Refusing to write outside repository root SENSITIVITY.md: {dest}")
    return dest


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(
        description="Generate or verify SENSITIVITY.md (leave-one-workload-out sensitivity check)."
    )
    mode = parser.add_mutually_exclusive_group(required=True)
    mode.add_argument("--write", action="store_true", help="Write SENSITIVITY.md at the repository root.")
    mode.add_argument(
        "--check",
        action="store_true",
        help="Regenerate in memory and exit non-zero if SENSITIVITY.md differs byte-for-byte.",
    )
    args = parser.parse_args(argv)

    payload = generate_bytes()
    dest = _ensure_repo_root_output()

    if args.write:
        atomic_write_bytes(dest, payload)
        print(f"Wrote {dest} ({len(payload)} bytes).")
        return 0

    if not dest.exists():
        raise SystemExit(f"MISSING: {dest}")
    actual = dest.read_bytes()
    if actual != payload:
        raise SystemExit(f"DIFFERS: {dest} does not match regenerated leave-one-workload-out report.")
    print(f"OK: {dest} matches regenerated leave-one-workload-out report byte-for-byte.")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
