#!/usr/bin/env python3
"""
Render the canonical RattleBench Performance Index graphic (Rust = 100, higher is better)
directly from full-precision statistics in results/summary.json:

  - charts/performance_index.svg  Standalone vector graphic (embedded SVG logos)
  - charts/performance_index.png  2x DPR (2400x1350) rasterized via headless Edge/Chrome

Reads zero raw CSVs and executes no bootstrap logic. Uses strictly inverted CI bounds:
  index = 100 / ratio
  index_ci_lo = 100 / ratio_ci_hi
  index_ci_hi = 100 / ratio_ci_lo
"""
from __future__ import annotations

import base64
import html
import json
import re
import shutil
import subprocess
import sys
import tempfile
from pathlib import Path
from typing import Any

ROOT = Path(__file__).resolve().parent.parent
SUMMARY_PATH = ROOT / "results" / "summary.json"
LOGOS_DIR = ROOT / "scripts" / "logos"
OUT_DIR = ROOT / "charts"

CANVAS_W = 1200
CANVAS_H = 675


def find_browser() -> Path | None:
    candidates = [
        Path(r"C:\Program Files (x86)\Microsoft\Edge\Application\msedge.exe"),
        Path(r"C:\Program Files\Microsoft\Edge\Application\msedge.exe"),
        Path(r"C:\Program Files\Google\Chrome\Application\chrome.exe"),
        Path(r"C:\Program Files (x86)\Google\Chrome\Application\chrome.exe"),
    ]
    for p in candidates:
        if p.exists():
            return p
    for name in ("google-chrome", "chromium", "chromium-browser", "microsoft-edge"):
        found = shutil.which(name)
        if found:
            return Path(found)
    return None


def parse_major_minor(version_str: str) -> str:
    match = re.search(r"(\d+\.\d+)", version_str)
    return match.group(1) if match else version_str.strip()


def load_logo_data_uri(key: str) -> str:
    fname = {
        "cpp": "cpp.svg",
        "rust": "rust.svg",
        "rattle_o3": "anthropic.svg",
        "go": "go.svg",
    }[key]
    svg_path = LOGOS_DIR / fname
    if not svg_path.exists():
        raise FileNotFoundError(f"Missing SVG logo: {svg_path}")
    raw = svg_path.read_text(encoding="utf-8").strip()
    if key == "rust" and "viewBox" not in raw:
        raw = re.sub(
            r'<svg\s+height="144"\s+width="144"',
            '<svg viewBox="16 16 110 110" width="110" height="110"',
            raw,
            count=1,
        )
    return "data:image/svg+xml;base64," + base64.b64encode(raw.encode("utf-8")).decode("ascii")


def extract_metadata(summary: dict[str, Any]) -> dict[str, Any]:
    env = summary["env"]
    compilers = env["compilers"]
    flags = env["flags"]
    runner_args = env["runner_args"]
    validation = summary["validation"]
    core_workloads = summary["workloads"]["core"]

    cpu_raw = env["cpu_model"]
    cpu_match = re.search(r"i\d-\d+[A-Z]*", cpu_raw)
    cpu_short = f"Intel {cpu_match.group(0)}" if cpu_match else cpu_raw
    wsl_tag = " (WSL2)" if "WSL2" in env.get("kernel", "") else ""

    isa_match = re.search(r"x86-64-v\d+", flags.get("cpp", ""))
    isa = isa_match.group(0) if isa_match else "x86-64-v3"

    n_workloads = len(core_workloads)
    n_runs = int(runner_args["reps"])

    bit_exact_count = 0
    max_fp_rel_err = 0.0
    for wk_name in core_workloads:
        wk_val = validation[wk_name]
        assert wk_val.get("ok") is True, f"Workload {wk_name} failed validation!"
        details = wk_val["details"]
        has_fp_metric = any(
            isinstance(d, dict) and ("frob_rel_err" in d or "trace_rel_err" in d)
            for d in details.values()
        )
        has_linear_sum = "linear_sum_f64" in wk_val
        if has_fp_metric or has_linear_sum:
            for d in details.values():
                if isinstance(d, dict):
                    max_fp_rel_err = max(
                        max_fp_rel_err,
                        float(d.get("frob_rel_err", 0.0)),
                        float(d.get("trace_rel_err", 0.0)),
                    )
            if has_linear_sum:
                for d in wk_val["linear_sum_f64"].values():
                    max_fp_rel_err = max(
                        max_fp_rel_err, float(d.get("rel_diff_vs_cpp_nofma", 0.0))
                    )
        else:
            bit_exact_count += 1

    rattle_flag = "--unproved" if "--unproved" in flags.get("rattle_o3", "") else ""
    gcc_ver = parse_major_minor(compilers["gcc"])
    rustc_ver = parse_major_minor(compilers["rustc"])
    go_ver = parse_major_minor(compilers["go"])
    go_arch_match = re.search(r"GOAMD64=(v\d+)", flags.get("go", ""))
    go_arch = go_arch_match.group(1) if go_arch_match else "v3"

    footer_left = (
        f"{cpu_short}{wsl_tag} \u00b7 {isa} \u00b7 {n_workloads} core workloads \u00b7 "
        f"n={n_runs} interleaved \u00b7 stratified paired 95% CI \u00b7 "
        f"{bit_exact_count} bit-exact, FP ~{max_fp_rel_err:.1e} rel. err"
    )
    footer_right = f"Rattle {rattle_flag} (Rust dialect)".strip()

    return {
        "n_workloads": n_workloads,
        "gcc_ver": gcc_ver,
        "rustc_ver": rustc_ver,
        "go_ver": go_ver,
        "go_arch": go_arch,
        "rattle_flag": rattle_flag,
        "footer_left": footer_left,
        "footer_right": footer_right,
    }


def load_series(summary: dict[str, Any], meta: dict[str, Any]) -> list[dict[str, Any]]:
    gm_full = summary["geomean_time_vs_rust_full"]
    ci_full = summary["geomean_time_vs_rust_ci95_full"]

    specs = [
        {"key": "cpp", "name": "C++", "spec": f"g++ {meta['gcc_ver']} -O3", "color": "#255B99", "is_baseline": False, "logo_w": 28.4, "logo_h": 32.0, "logo_dx": 0.0},
        {"key": "rust", "name": "Rust", "spec": f"rustc {meta['rustc_ver']} opt-level=3", "color": "#2D3748", "is_baseline": True, "logo_w": 31.0, "logo_h": 31.0, "logo_dx": 0.0},
        {"key": "rattle_o3", "name": "Rattle", "spec": f"-O3 \u00b7 {meta['rattle_flag']}", "color": "#D95F36", "is_baseline": False, "logo_w": 30.0, "logo_h": 30.0, "logo_dx": 0.0},
        {"key": "go", "name": "Go", "spec": f"go {meta['go_ver']} {meta['go_arch']}", "color": "#0E9AB8", "is_baseline": False, "logo_w": 56.0, "logo_h": 21.0, "logo_dx": -4.0},
    ]
    out = []
    for item in specs:
        key = item["key"]
        pt = float(gm_full[key])
        lo, hi = float(ci_full[key][0]), float(ci_full[key][1])
        entry = dict(item)
        entry.update({
            "index_pt": 100.0 / pt,
            "index_ci_lo": 100.0 / hi,
            "index_ci_hi": 100.0 / lo,
            "has_whisker": not item["is_baseline"],
            "logo_uri": load_logo_data_uri(key),
        })
        out.append(entry)
    return sorted(out, key=lambda d: d["index_pt"], reverse=True)


def rounded_top_rect_path(x: float, y: float, w: float, h: float, r: float) -> str:
    r = min(r, w / 2.0, h)
    yb = y + h
    return (
        f"M {x:.2f},{yb:.2f} "
        f"L {x:.2f},{y + r:.2f} "
        f"Q {x:.2f},{y:.2f} {x + r:.2f},{y:.2f} "
        f"L {x + w - r:.2f},{y:.2f} "
        f"Q {x + w:.2f},{y:.2f} {x + w:.2f},{y + r:.2f} "
        f"L {x + w:.2f},{yb:.2f} Z"
    )


def build_chart_svg_inner(series: list[dict[str, Any]], meta: dict[str, Any]) -> tuple[str, float, float]:
    svg_w, svg_h = 1088.0, 494.0
    plot_left, plot_right = 58.0, 1088.0
    plot_top, plot_bottom = 12.0, 398.0
    plot_h = plot_bottom - plot_top
    y_max = 125.0
    ref_val = 100.0

    def y_of(v: float) -> float:
        return plot_bottom - (v / y_max) * plot_h

    parts: list[str] = []
    for tick in (25.0, 50.0, 75.0, 125.0):
        ty = y_of(tick)
        parts.append(f'<line x1="{plot_left:.1f}" y1="{ty:.2f}" x2="{plot_right:.1f}" y2="{ty:.2f}" stroke="#EAEFF5" stroke-width="1"/>')
        parts.append(f'<text x="{plot_left - 12:.1f}" y="{ty + 4:.2f}" text-anchor="end" class="y-tick">{int(tick)}</text>')
    parts.append(f'<text x="{plot_left - 12:.1f}" y="{plot_bottom + 4:.2f}" text-anchor="end" class="y-tick">0</text>')

    y_ref = y_of(ref_val)
    parts.append(f'<line x1="{plot_left:.1f}" y1="{y_ref:.2f}" x2="{plot_right:.1f}" y2="{y_ref:.2f}" stroke="#94A3B8" stroke-width="1.25" stroke-dasharray="5 5"/>')
    parts.append(f'<text x="{plot_left - 12:.1f}" y="{y_ref + 4:.2f}" text-anchor="end" class="y-tick y-tick-ref">100</text>')
    parts.append(f'<text x="{plot_right:.1f}" y="{y_ref - 7:.2f}" text-anchor="end" class="ref-label">Rust = 100</text>')

    col_w, gap, x_start = 178.0, 64.0, plot_left + 48.0
    bars, annos, labels = [], [], []
    for idx, item in enumerate(series):
        val, ci_lo, ci_hi = item["index_pt"], item["index_ci_lo"], item["index_ci_hi"]
        x = x_start + idx * (col_w + gap)
        cx = x + col_w / 2.0
        y_top = y_of(val)
        bars.append(f'<path d="{rounded_top_rect_path(x, y_top, col_w, plot_bottom - y_top, 6.0)}" fill="{item["color"]}"/>')
        if item["has_whisker"]:
            y_lo, y_hi, cap = y_of(ci_lo), y_of(ci_hi), 6.5
            annos.append(
                f'<g>'
                f'<line x1="{cx:.2f}" y1="{y_hi:.2f}" x2="{cx:.2f}" y2="{y_lo:.2f}" stroke="#FFFFFF" stroke-opacity="0.88" stroke-width="3.8" stroke-linecap="round"/>'
                f'<line x1="{cx-cap:.2f}" y1="{y_hi:.2f}" x2="{cx+cap:.2f}" y2="{y_hi:.2f}" stroke="#FFFFFF" stroke-opacity="0.88" stroke-width="3.8" stroke-linecap="round"/>'
                f'<line x1="{cx-cap:.2f}" y1="{y_lo:.2f}" x2="{cx+cap:.2f}" y2="{y_lo:.2f}" stroke="#FFFFFF" stroke-opacity="0.88" stroke-width="3.8" stroke-linecap="round"/>'
                f'<line x1="{cx:.2f}" y1="{y_hi:.2f}" x2="{cx:.2f}" y2="{y_lo:.2f}" stroke="#0F172A" stroke-width="1.65" stroke-linecap="round"/>'
                f'<line x1="{cx-cap:.2f}" y1="{y_hi:.2f}" x2="{cx+cap:.2f}" y2="{y_hi:.2f}" stroke="#0F172A" stroke-width="1.65" stroke-linecap="round"/>'
                f'<line x1="{cx-cap:.2f}" y1="{y_lo:.2f}" x2="{cx+cap:.2f}" y2="{y_lo:.2f}" stroke="#0F172A" stroke-width="1.65" stroke-linecap="round"/>'
                f'</g>'
            )
            num_y = y_hi - 9.0
        else:
            num_y = y_top - 10.5
        annos.append(f'<text x="{cx:.2f}" y="{num_y:.2f}" text-anchor="middle" class="bar-num">{val:.1f}</text>')
        labels.append(f'<text x="{cx:.2f}" y="{plot_bottom + 29:.1f}" text-anchor="middle" class="x-lang">{html.escape(item["name"])}</text>')
        labels.append(f'<text x="{cx:.2f}" y="{plot_bottom + 48:.1f}" text-anchor="middle" class="x-spec">{html.escape(item["spec"])}</text>')
        lw, lh = item["logo_w"], item["logo_h"]
        lx = cx - lw / 2.0 + item["logo_dx"]
        ly = (plot_bottom + 75.0) - lh / 2.0
        labels.append(f'<image href="{item["logo_uri"]}" x="{lx:.2f}" y="{ly:.2f}" width="{lw:.2f}" height="{lh:.2f}" preserveAspectRatio="xMidYMid meet"/>')

    baseline = f'<line x1="{plot_left:.1f}" y1="{plot_bottom:.2f}" x2="{plot_right:.1f}" y2="{plot_bottom:.2f}" stroke="#1E293B" stroke-width="1.5"/>'
    return "".join(parts + bars + [baseline] + annos + labels), svg_w, svg_h


def build_standalone_svg(series: list[dict[str, Any]], meta: dict[str, Any]) -> str:
    subtitle = f"Execution speed index across {meta['n_workloads']} core workloads \u00b7 Reference session \u00b7 Rust = 100 \u00b7 higher is better"
    inner, _, _ = build_chart_svg_inner(series, meta)
    return f"""<?xml version="1.0" encoding="UTF-8"?>
<svg xmlns="http://www.w3.org/2000/svg" width="{CANVAS_W}" height="{CANVAS_H}" viewBox="0 0 {CANVAS_W} {CANVAS_H}">
  <title>RattleBench: Execution Speed Index (Reference session, Rust = 100)</title>
  <style>
    .font {{ font-family: 'Inter', -apple-system, BlinkMacSystemFont, 'Segoe UI', sans-serif; }}
    .title {{ font-size: 34px; font-weight: 700; letter-spacing: -1.0px; fill: #0F172A; }}
    .subtitle {{ font-size: 15.5px; font-weight: 400; fill: #475569; }}
    .brand {{ font-size: 12px; font-weight: 600; letter-spacing: 1.7px; fill: #64748B; }}
    .y-tick {{ font-size: 12.5px; font-weight: 400; fill: #94A3B8; font-variant-numeric: tabular-nums; }}
    .y-tick-ref {{ font-size: 12.5px; font-weight: 600; fill: #475569; }}
    .ref-label {{ font-size: 12px; font-weight: 500; fill: #64748B; }}
    .bar-num {{ font-size: 35px; font-weight: 700; letter-spacing: -1.1px; fill: #0F172A; font-variant-numeric: tabular-nums; paint-order: stroke; stroke: #FFFFFF; stroke-width: 11px; stroke-linejoin: round; }}
    .x-lang {{ font-size: 20px; font-weight: 700; letter-spacing: -0.4px; fill: #0F172A; }}
    .x-spec {{ font-size: 12.5px; font-weight: 400; fill: #64748B; }}
    .footer-left {{ font-size: 11px; font-weight: 400; fill: #64748B; }}
    .footer-right {{ font-size: 11px; font-weight: 500; fill: #475569; }}
  </style>
  <rect x="0" y="0" width="{CANVAS_W}" height="{CANVAS_H}" fill="#FFFFFF"/>
  <g class="font">
    <text x="56" y="64" class="title">Rattle vs. Rust, C++, and Go</text>
    <text x="56" y="92" class="subtitle">{html.escape(subtitle)}</text>
    <text x="1144" y="54" text-anchor="end" class="brand">RATTLEBENCH</text>
    <g transform="translate(56, 114)">{inner}</g>
    <line x1="56" y1="622" x2="1144" y2="622" stroke="#E2E8F0" stroke-width="1"/>
    <text x="56" y="646" class="footer-left">{html.escape(meta['footer_left'])}</text>
    <text x="1144" y="646" text-anchor="end" class="footer-right">{html.escape(meta['footer_right'])}</text>
  </g>
</svg>
"""


def build_html_wrapper(svg_text: str) -> str:
    # Strip XML prolog for inline HTML5 embedding
    svg_inline = re.sub(r"<\?xml[^?]*\?>\s*", "", svg_text)
    return f"""<!DOCTYPE html>
<html lang="en">
<head>
<meta charset="UTF-8">
<title>RattleBench: Overall Performance Index</title>
<link rel="preconnect" href="https://fonts.googleapis.com">
<link rel="preconnect" href="https://fonts.gstatic.com" crossorigin>
<link href="https://fonts.googleapis.com/css2?family=Inter:wght@400;500;600;700&display=swap" rel="stylesheet">
<style>
  * {{ box-sizing: border-box; margin: 0; padding: 0; }}
  html, body {{ width: {CANVAS_W}px; height: {CANVAS_H}px; background: #FFFFFF; overflow: hidden; -webkit-font-smoothing: antialiased; }}
  svg {{ display: block; width: {CANVAS_W}px; height: {CANVAS_H}px; }}
</style>
</head>
<body>{svg_inline}</body>
</html>
"""


def render_png(browser: Path, html_path: Path, png_path: Path) -> None:
    with tempfile.TemporaryDirectory(prefix="rattlebench_hero_") as user_data_dir:
        cmd = [
            str(browser),
            "--headless=new",
            "--disable-gpu",
            "--hide-scrollbars",
            "--no-first-run",
            "--no-default-browser-check",
            f"--user-data-dir={user_data_dir}",
            "--force-device-scale-factor=2",
            f"--window-size={CANVAS_W},{CANVAS_H}",
            "--virtual-time-budget=6000",
            "--run-all-compositor-stages-before-draw",
            f"--screenshot={png_path.resolve()}",
            html_path.resolve().as_uri(),
        ]
        result = subprocess.run(cmd, capture_output=True, text=True, timeout=45, check=False)
    if result.returncode != 0 or not png_path.exists():
        raise RuntimeError(f"Browser screenshot failed (rc={result.returncode}): {result.stderr}")


def main() -> int:
    svg_only = "--svg-only" in sys.argv
    OUT_DIR.mkdir(parents=True, exist_ok=True)
    summary = json.loads(SUMMARY_PATH.read_text(encoding="utf-8"))
    meta = extract_metadata(summary)
    series = load_series(summary, meta)

    svg_text = build_standalone_svg(series, meta)
    svg_path = OUT_DIR / "performance_index.svg"
    png_path = OUT_DIR / "performance_index.png"
    svg_path.write_text(svg_text, encoding="utf-8", newline="\n")
    print(f"Wrote {svg_path}")

    for item in series:
        if item["has_whisker"]:
            print(f"  {item['name']:<7}: {item['index_pt']:.2f} [{item['index_ci_lo']:.2f}, {item['index_ci_hi']:.2f}]")
        else:
            print(f"  {item['name']:<7}: {item['index_pt']:.2f} (baseline)")

    if not svg_only:
        browser = find_browser()
        if browser is None:
            print("No headless Chromium/Edge found; skipping PNG rasterization (SVG written).")
            return 0
        with tempfile.TemporaryDirectory(prefix="rattlebench_html_") as td:
            html_path = Path(td) / "performance_index.html"
            html_path.write_text(build_html_wrapper(svg_text), encoding="utf-8", newline="\n")
            render_png(browser, html_path, png_path)
        print(f"Wrote {png_path}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
