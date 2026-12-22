#!/usr/bin/env python3
"""
Non-disruptive validation session runner executed inside Linux/WSL2.

Reuses workload sources, compiler flags, static/dynamic measure_rss wrapper, and
strict correctness validation from run_benchmarks.py. Uses a unique run-owned
staging directory (never deletes pre-existing directories), enforces all checks
with explicit exceptions (active under python -O), protects results/, archive/,
and validation/, and promotes outputs only after analysis succeeds.
"""
import argparse
import csv
import datetime
import hashlib
import json
import math
import os
import random
import shutil
import statistics
import subprocess
import sys
import time
import zlib
from datetime import datetime as dt_cls, timezone
from pathlib import Path

SCRIPT_DIR = Path(__file__).resolve().parent
REPO_ROOT = SCRIPT_DIR.parent.parent

sys.path.insert(0, str(REPO_ROOT))
sys.path.insert(0, str(REPO_ROOT / "scripts"))
sys.path.insert(0, str(REPO_ROOT / "tests"))

import run_benchmarks as rb  # noqa: E402
from path_guards import create_unique_staging_dir, ensure_unprotected_output  # noqa: E402
import validate as val_mod  # noqa: E402


def sha256_file(path: Path) -> str:
    h = hashlib.sha256()
    with path.open("rb") as f:
        for chunk in iter(lambda: f.read(1 << 20), b""):
            h.update(chunk)
    return h.hexdigest()


def now_utc_ms():
    now = dt_cls.now(timezone.utc)
    return now.strftime("%Y-%m-%dT%H:%M:%S.%f")[:-3] + "Z", int(now.timestamp() * 1000)


def read_tail_rows(csv_path: Path, max_rows: int = 8):
    if not csv_path.exists():
        return []
    try:
        text = csv_path.read_text(encoding="utf-8-sig", errors="replace")
    except OSError:
        return []
    lines = [ln for ln in text.splitlines() if ln.strip()]
    if len(lines) < 2:
        return []
    header = lines[0].split(",")
    rows = []
    for ln in lines[1:][-max_rows:]:
        parts = ln.split(",")
        if len(parts) != len(header):
            continue
        rows.append(dict(zip(header, parts)))
    return rows


def to_float(val):
    try:
        return float(val)
    except (TypeError, ValueError):
        return None


def eval_stability_gate(win_csv: Path, wsl_csv: Path, gate_cfg: dict):
    win_rows = read_tail_rows(win_csv, max_rows=6)
    wsl_rows = read_tail_rows(wsl_csv, max_rows=6)
    now_ms = int(time.time() * 1000)

    win_cpus = []
    latest_win = None
    for r in win_rows:
        c = to_float(r.get("cpu_total_pct"))
        q = to_float(r.get("proc_queue_len"))
        em = to_float(r.get("epoch_ms"))
        if c is not None and q is not None and em is not None:
            win_cpus.append(c)
            latest_win = (c, q, to_float(r.get("cpu_perf_pct")), now_ms - em)

    latest_wsl = None
    for r in wsl_rows:
        c = to_float(r.get("wsl_cpu_total_pct"))
        em = to_float(r.get("epoch_ms"))
        if c is not None and em is not None:
            latest_wsl = (c, to_float(r.get("wsl_cpu0_pct")), now_ms - em)

    if len(win_cpus) < 3 or latest_win is None or latest_wsl is None:
        return False, {"reason": "insufficient_samples", "n_win": len(win_cpus), "has_wsl": latest_wsl is not None}

    med3 = statistics.median(win_cpus[-3:])
    win_c_last, win_q_last, win_perf_last, win_age_ms = latest_win
    wsl_c_last, wsl_c0_last, wsl_age_ms = latest_wsl

    ok = (
        med3 <= gate_cfg["win_cpu_med3_max_pct"]
        and win_c_last <= gate_cfg["win_cpu_latest_max_pct"]
        and win_q_last <= gate_cfg["win_proc_queue_latest_max"]
        and wsl_c_last <= gate_cfg["wsl_cpu_latest_max_pct"]
    )
    info = {
        "win_cpu_med3": round(med3, 3),
        "win_cpu_last": round(win_c_last, 3),
        "win_queue_last": int(win_q_last),
        "win_perf_last": round(win_perf_last, 3) if win_perf_last is not None else None,
        "win_age_ms": int(win_age_ms),
        "wsl_cpu_last": round(wsl_c_last, 3),
        "wsl_cpu0_last": round(wsl_c0_last, 3) if wsl_c0_last is not None else None,
        "wsl_age_ms": int(wsl_age_ms),
    }
    return ok, info


def wait_for_gate(win_csv: Path, wsl_csv: Path, gate_cfg: dict):
    t0 = time.monotonic()
    max_wait = gate_cfg["max_wait_sec_per_block"]
    poll = gate_cfg["poll_interval_sec"]
    attempts = 0
    last_info = {}
    while True:
        attempts += 1
        ok, info = eval_stability_gate(win_csv, wsl_csv, gate_cfg)
        last_info = info
        elapsed = time.monotonic() - t0
        if ok:
            return "pass", round(elapsed, 3), attempts, last_info
        if elapsed >= max_wait:
            return "timeout", round(elapsed, 3), attempts, last_info
        time.sleep(poll)


def make_balanced_orders(langs, n_reps: int, seed: int):
    """Shuffled cyclic Latin blocks for balanced first/middle/last slots."""
    rng = random.Random(seed)
    k = len(langs)
    base = langs[:]
    rng.shuffle(base)
    orders = []
    while len(orders) < n_reps:
        shifts = list(range(k))
        rng.shuffle(shifts)
        for s in shifts:
            if len(orders) >= n_reps:
                break
            orders.append(base[s:] + base[:s])
    return orders


def build_all_once(base_env, manifest_path: Path, staging_dir: Path | None, ref_bin_dir: Path | None, rattle_root: Path, allow_custom_rattle: bool = False):
    rattle_prov = rb.verify_rattle_provenance(rattle_root, allow_custom=allow_custom_rattle)
    harness_commit, harness_dirty = rb._harness_git_info(REPO_ROOT)
    if staging_dir is not None:
        staging_resolved = ensure_unprotected_output(staging_dir, REPO_ROOT)
        if staging_resolved.exists():
            raise SystemExit(f"Staging directory already exists: {staging_resolved}. Refusing to overwrite or delete it.")
        work_dir = staging_resolved
        work_dir.mkdir(parents=True, exist_ok=False)
    else:
        work_dir = create_unique_staging_dir("rattlebench_val_")

    (work_dir / "bin").mkdir(parents=True, exist_ok=True)
    (work_dir / "ppm").mkdir(parents=True, exist_ok=True)
    shutil.copytree(REPO_ROOT / "workloads", work_dir / "workloads")
    shutil.copytree(REPO_ROOT / "extras", work_dir / "extras")

    wrap_bin_out, wrapper_link = rb.build_rss_wrapper(work_dir)

    compile_rows = []
    size_rows = []
    binaries = {}
    ref_compare = {}

    def build_entry(suite, wname, crate, src_dir, langs):
        entry = {}
        hashes = {}
        for lang in langs:
            out_bin = work_dir / "bin" / f"{wname}_{lang}"
            cmd, extra_env = rb.build_cmd(lang, src_dir, crate, out_bin, rattle_root=rattle_root)
            c_env = base_env.copy()
            c_env.update(extra_env)
            t0 = time.perf_counter_ns()
            try:
                p = subprocess.run(cmd, env=c_env, stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True)
            except FileNotFoundError as exc:
                raise RuntimeError(f"Missing compiler for {wname}/{lang}: {exc}") from exc
            t1 = time.perf_counter_ns()
            if p.returncode != 0:
                raise RuntimeError(f"Build failed {wname}/{lang} (rc={p.returncode}):\n{p.stderr[:1000]}")
            compile_rows.append({
                "suite": suite, "workload": wname, "lang": lang, "rep": 0,
                "compile_ns": t1 - t0, "compile_ms": (t1 - t0) / 1e6,
            })
            sz = rb.measure_binary_size(out_bin)
            size_rows.append({
                "suite": suite, "workload": wname, "lang": lang,
                "raw_bytes": sz["raw_bytes"],
                "stripped_bytes": sz["stripped_bytes"],
                "link_mode": sz["link_mode"],
                "file_info": sz["file_info"],
            })
            h = sha256_file(out_bin)
            ref_match = None
            ref_sha = None
            if ref_bin_dir is not None:
                ref_bin = ref_bin_dir / f"{wname}_{lang}"
                if ref_bin.exists():
                    ref_sha = sha256_file(ref_bin)
                    ref_match = (ref_sha == h)
            ref_compare[f"{wname}_{lang}"] = {
                "val_sha256": h,
                "ref_sha256": ref_sha,
                "matches_ref_bin": ref_match,
                "stripped_bytes": sz["stripped_bytes"],
                "link_mode": sz["link_mode"],
            }
            entry[lang] = str(out_bin)
            hashes[lang] = h
        return entry, hashes

    for wname, crate in rb.CORE_WORKLOADS:
        langs = ["cpp", "rust", "rust_oc", "go", "rattle_o3", "rattle_o3_wp"]
        if wname in ("01_matmul", "02_raytracer"):
            langs.append("cpp_nofma")
        if wname == "01_matmul":
            langs.append("cpp_static")
        b_langs, b_hashes = build_entry("core", wname, crate, work_dir / "workloads" / wname, langs)
        binaries[wname] = {
            "suite": "core",
            "langs": b_langs,
            "sha256": b_hashes,
        }

    for wname, crate, rel_dir, langs in rb.EXTRA_WORKLOADS:
        b_langs, b_hashes = build_entry("extra_stdlib", wname, crate, work_dir / rel_dir, langs)
        binaries[wname] = {
            "suite": "extra_stdlib",
            "langs": b_langs,
            "sha256": b_hashes,
        }

    manifest = {
        "built_utc": now_utc_ms()[0],
        "work_dir": str(work_dir),
        "wrap_bin": str(wrap_bin_out),
        "wrapper_link_mode": wrapper_link,
        "wrap_sha256": sha256_file(wrap_bin_out),
        "harness_commit": harness_commit,
        "harness_dirty": harness_dirty,
        "rattle_sha256": rattle_prov["rattle_sha256"],
        "rattle_is_known_release": rattle_prov["rattle_is_known_release"],
        "stdlib_rti_sha256": rattle_prov["stdlib_rti_sha256"],
        "binaries": binaries,
        "ref_compare": ref_compare,
        "compile_rows": compile_rows,
        "size_rows": size_rows,
    }
    manifest_path.parent.mkdir(parents=True, exist_ok=True)
    manifest_path.write_text(json.dumps(manifest, indent=2) + "\n", encoding="utf-8")
    print(f"==> Built shared validation binaries in: {work_dir / 'bin'}")
    return manifest


def write_csv(path: Path, rows):
    if not rows:
        return
    with path.open("w", newline="", encoding="utf-8") as f:
        writer = csv.DictWriter(f, fieldnames=list(rows[0].keys()))
        writer.writeheader()
        writer.writerows(rows)


def _save_failure(
    out_dir: Path,
    run_rows,
    compile_rows,
    size_rows,
    rep_meta_rows,
    block_log,
    validation_report,
    error_msg: str,
    env_source: Path | None = None,
) -> Path:
    stamp = datetime.datetime.now(datetime.timezone.utc).strftime("%Y%m%d_%H%M%S_%f")
    fail_dir = out_dir.parent / f"{out_dir.name}.failed_{stamp}"
    raw = fail_dir / "raw"
    raw.mkdir(parents=True, exist_ok=True)
    write_csv(raw / "runs.csv", run_rows)
    write_csv(raw / "compile_times.csv", compile_rows)
    write_csv(raw / "binary_sizes.csv", size_rows)
    write_csv(raw / "rep_telemetry_meta.csv", rep_meta_rows)
    if env_source is not None and env_source.exists():
        shutil.copy2(env_source, raw / "env.json")
    (raw / "blocks.json").write_text(json.dumps(block_log, indent=2) + "\n", encoding="utf-8")
    (raw / "validation.json").write_text(json.dumps(validation_report, indent=2) + "\n", encoding="utf-8")
    (fail_dir / "failure.json").write_text(json.dumps({"error": error_msg, "timestamp_utc": stamp}, indent=2) + "\n", encoding="utf-8")
    return fail_dir


def main():
    p = argparse.ArgumentParser()
    p.add_argument("--mode", choices=["build", "session"], required=True)
    p.add_argument("--manifest", required=True)
    p.add_argument("--protocol", default=str(REPO_ROOT / "validation" / "protocol.json"))
    p.add_argument("--session-name", default="")
    p.add_argument("--out-dir", default="")
    p.add_argument("--seed", type=int, default=0)
    p.add_argument("--win-csv", default="")
    p.add_argument("--wsl-csv", default="")
    p.add_argument("--cpu", type=int, default=0)
    p.add_argument("--staging-dir", type=Path, default=None)
    p.add_argument("--ref-bin", type=Path, default=None, help="Optional reference bin/ dir for SHA-256 comparison")
    p.add_argument("--rattle-root", type=Path, default=rb.DEFAULT_RATTLE_ROOT)
    p.add_argument("--allow-custom-rattle", action="store_true", help="Allow a Rattle binary whose SHA-256 differs from release rattle-3237c1496")
    args = p.parse_args()

    if args.cpu < 0:
        raise SystemExit(f"--cpu must be >= 0, got {args.cpu}.")
    if hasattr(os, "sched_getaffinity"):
        allowed_cpus = os.sched_getaffinity(0)
        if args.cpu not in allowed_cpus:
            raise SystemExit(f"--cpu {args.cpu} is not in available CPUs {sorted(allowed_cpus)}.")

    base_env = rb.env_with_toolchains()
    manifest_path = Path(args.manifest)

    if args.mode == "build":
        ensure_unprotected_output(manifest_path, REPO_ROOT)
        if manifest_path.exists():
            raise SystemExit(
                f"Manifest file already exists: {manifest_path}. Refusing to overwrite existing manifest."
            )
        build_all_once(base_env, manifest_path, args.staging_dir, args.ref_bin, args.rattle_root, allow_custom_rattle=args.allow_custom_rattle)
        return

    out_dir = ensure_unprotected_output(Path(args.out_dir), REPO_ROOT)
    if out_dir.exists():
        if not out_dir.is_dir():
            raise SystemExit(f"Output path exists and is not a directory: {out_dir}. Refusing to overwrite existing data.")
        if any(out_dir.iterdir()):
            raise SystemExit(f"Output directory is not empty: {out_dir}. Refusing to overwrite existing data.")

    out_dir.parent.mkdir(parents=True, exist_ok=True)
    stage_out = create_unique_staging_dir(f".{out_dir.name}.stage_", base_dir=out_dir.parent)
    raw_dir = stage_out / "raw"
    raw_dir.mkdir(parents=True, exist_ok=True)

    protocol = json.loads(Path(args.protocol).read_text(encoding="utf-8"))
    gate_cfg = protocol["stability_gate"]
    manifest = json.loads(manifest_path.read_text(encoding="utf-8"))
    work_dir = Path(manifest["work_dir"]).resolve()
    wrap_bin = Path(manifest["wrap_bin"]).resolve()
    if work_dir not in wrap_bin.parents:
        raise SystemExit(
            f"Refusing manifest wrap_bin outside work_dir ({work_dir}): {wrap_bin}"
        )
    expected_wrap_sha = manifest.get("wrap_sha256")
    if not expected_wrap_sha or not wrap_bin.is_file() or sha256_file(wrap_bin) != expected_wrap_sha:
        raise SystemExit(
            f"Manifest wrap_bin SHA-256 mismatch or missing file: {wrap_bin}"
        )
    for wname, wentry in manifest.get("binaries", {}).items():
        bin_hashes = wentry.get("sha256", {}) if isinstance(wentry, dict) else {}
        for lang, bpath_str in wentry.get("langs", {}).items():
            bpath = Path(bpath_str).resolve()
            if work_dir not in bpath.parents:
                raise SystemExit(
                    f"Refusing manifest binary outside work_dir ({work_dir}) for {wname}/{lang}: {bpath}"
                )
            exp_sha = bin_hashes.get(lang)
            if not exp_sha or not bpath.is_file() or sha256_file(bpath) != exp_sha:
                raise SystemExit(
                    f"Manifest binary SHA-256 mismatch or missing file for {wname}/{lang}: {bpath}"
                )
    wrapper_link = manifest.get("wrapper_link_mode", "unknown")
    win_csv = Path(args.win_csv)
    wsl_csv = Path(args.wsl_csv)

    s_cfg = protocol["sessions"][args.session_name]
    n_reps = s_cfg["reps"]
    n_warmups = s_cfg["warmups"]
    block_size = s_cfg["block_size_reps"]

    run_rows = []
    rep_meta_rows = []
    block_log = []
    validation_report = {"schema_version": 2}

    try:
        rss_floor_kb = rb.measure_rss_floor(wrap_bin, args.cpu)
        env_json = json.loads(
            subprocess.check_output(
                [
                    "bash", str(REPO_ROOT / "scripts" / "collect_env.sh"),
                    "--cpu", str(args.cpu),
                    "--wrapper-link", wrapper_link,
                    "--rattle-root", str(args.rattle_root),
                ],
                text=True,
                env=base_env,
            )
        )
        env_json["rss_floor_kb"] = rss_floor_kb
        env_json["validation_schema_version"] = 2
        harness_commit, harness_dirty = rb._harness_git_info(REPO_ROOT)
        env_json["harness_commit"] = harness_commit
        env_json["harness_dirty"] = harness_dirty
        env_json["build_harness_commit"] = manifest.get("harness_commit", "unavailable")
        env_json["build_harness_dirty"] = manifest.get("harness_dirty")
        env_json["rattle_sha256"] = manifest.get("rattle_sha256", "unavailable")
        env_json["rattle_is_known_release"] = manifest.get("rattle_is_known_release")
        env_json["stdlib_rti_sha256"] = manifest.get("stdlib_rti_sha256", {})
        env_json["runner_args"] = {
            "reps": n_reps,
            "warmups": n_warmups,
            "compile_reps": 1,
            "cpu": args.cpu,
            "seed": args.seed,
            "skip_extras": False,
            "block_size_reps": block_size,
            "ordering": "shuffled_cyclic_latin_blocks",
            "validation_session": args.session_name,
            "binaries_reused_from_shared_build": True,
        }
        (raw_dir / "env.json").write_text(json.dumps(env_json, indent=2) + "\n", encoding="utf-8")

        workload_order = [w for w, _ in rb.CORE_WORKLOADS] + [w for w, _, _, _ in rb.EXTRA_WORKLOADS]
        for wname in workload_order:
            wentry = manifest["binaries"][wname]
            suite = wentry["suite"]
            built = {k: Path(v) for k, v in wentry["langs"].items() if k != "cpp_static"}
            langs = list(built.keys())

            orders = make_balanced_orders(langs, n_reps, args.seed + zlib.crc32(wname.encode("utf-8")))
            warmup_kv_by_lang = {lang: [] for lang in langs}
            warmup_checksums = {lang: set() for lang in langs}

            for wrep in range(n_warmups):
                for lang in langs:
                    ts_s, em_s = now_utc_ms()
                    res = rb.run_with_wrapper(wrap_bin, [str(built[lang])], args.cpu)
                    ts_e, em_e = now_utc_ms()
                    if res["exit_code"] != 0:
                        raise RuntimeError(f"Warmup failed {wname}/{lang}: {res['stderr']}")
                    kv = rb.parse_kv(res["stdout"])
                    for req in ("TIME_NS", "THROUGHPUT", "THROUGHPUT_UNIT", "CHECKSUM"):
                        if req not in kv:
                            raise RuntimeError(f"Missing {req} in warmup output {wname}/{lang}")
                    warmup_kv_by_lang[lang].append(kv)
                    warmup_checksums[lang].add(kv["CHECKSUM"])
                    run_rows.append({
                        "suite": suite, "workload": wname, "lang": lang,
                        "phase": "warmup", "rep": wrep, "order_idx": -1,
                        "internal_ns": int(kv["TIME_NS"]),
                        "wall_ns": res["wall_ns"],
                        "peak_rss_kb": res["peak_rss_kb"],
                        "user_s": res["user_s"],
                        "sys_s": res["sys_s"],
                        "minflt": res["minflt"],
                        "majflt": res["majflt"],
                        "throughput": float(kv["THROUGHPUT"]),
                        "throughput_unit": kv["THROUGHPUT_UNIT"],
                        "checksum": kv["CHECKSUM"],
                    })
                    rep_meta_rows.append({
                        "suite": suite, "workload": wname, "lang": lang,
                        "phase": "warmup", "rep": wrep, "order_idx": -1, "block_id": -1,
                        "gate_status": "warmup", "start_epoch_ms": em_s, "end_epoch_ms": em_e,
                        "start_utc": ts_s, "end_utc": ts_e,
                    })

            all_kv_by_lang = {lang: [] for lang in langs}
            for b_start in range(0, n_reps, block_size):
                b_idx = b_start // block_size
                b_end = min(n_reps, b_start + block_size)
                gate_status, wait_s, attempts, gate_info = wait_for_gate(win_csv, wsl_csv, gate_cfg)
                b_ts_s, b_em_s = now_utc_ms()
                for rep in range(b_start, b_end):
                    order = orders[rep]
                    for oidx, lang in enumerate(order):
                        ts_s, em_s = now_utc_ms()
                        res = rb.run_with_wrapper(wrap_bin, [str(built[lang])], args.cpu)
                        ts_e, em_e = now_utc_ms()
                        if res["exit_code"] != 0:
                            raise RuntimeError(f"Run failed {wname}/{lang} rep {rep}: {res['stderr']}")
                        kv = rb.parse_kv(res["stdout"])
                        for req in ("TIME_NS", "THROUGHPUT", "THROUGHPUT_UNIT", "CHECKSUM"):
                            if req not in kv:
                                raise RuntimeError(f"Missing {req} in output {wname}/{lang} rep {rep}")
                        all_kv_by_lang[lang].append(kv)
                        run_rows.append({
                            "suite": suite, "workload": wname, "lang": lang,
                            "phase": "measure", "rep": rep, "order_idx": oidx,
                            "internal_ns": int(kv["TIME_NS"]),
                            "wall_ns": res["wall_ns"],
                            "peak_rss_kb": res["peak_rss_kb"],
                            "user_s": res["user_s"],
                            "sys_s": res["sys_s"],
                            "minflt": res["minflt"],
                            "majflt": res["majflt"],
                            "throughput": float(kv["THROUGHPUT"]),
                            "throughput_unit": kv["THROUGHPUT_UNIT"],
                            "checksum": kv["CHECKSUM"],
                        })
                        rep_meta_rows.append({
                            "suite": suite, "workload": wname, "lang": lang,
                            "phase": "measure", "rep": rep, "order_idx": oidx, "block_id": b_idx,
                            "gate_status": gate_status, "start_epoch_ms": em_s, "end_epoch_ms": em_e,
                            "start_utc": ts_s, "end_utc": ts_e,
                        })
                b_ts_e, b_em_e = now_utc_ms()
                block_log.append({
                    "suite": suite, "workload": wname, "block_id": b_idx,
                    "reps": [b_start, b_end - 1],
                    "gate_status": gate_status,
                    "gate_wait_s": wait_s,
                    "gate_attempts": attempts,
                    "gate_info": gate_info,
                    "start_epoch_ms": b_em_s, "end_epoch_ms": b_em_e,
                    "start_utc": b_ts_s, "end_utc": b_ts_e,
                    "duration_s": round((b_em_e - b_em_s) / 1000.0, 3),
                })

            consistency_ok = True
            inconsistency_notes = {}
            last_kv = {}
            for lang, kvs in all_kv_by_lang.items():
                last_kv[lang] = kvs[-1]
                uniq_all = {k["CHECKSUM"] for k in kvs} | warmup_checksums.get(lang, set())
                if len(uniq_all) != 1:
                    consistency_ok = False
                    inconsistency_notes[lang] = sorted(uniq_all)

            sorted_ok = True
            sorted_failures = []
            if wname in rb.SORT_WORKLOADS:
                sorted_ok, sorted_failures = val_mod.validate_sorted_flag(all_kv_by_lang, warmup_kv_by_lang)

            if wname == "01_matmul":
                ok, rep_d = val_mod.validate_matmul_all_runs(
                    all_kv_by_lang, warmup_kv_by_lang,
                    ref_lang="cpp_nofma" if "cpp_nofma" in all_kv_by_lang else "rust",
                )
            else:
                ok, rep_d = val_mod.validate_exact(last_kv, ref_lang="rust")

            extra_fp = {}
            if wname == "02_raytracer" and "cpp_nofma" in last_kv and "LINEAR_SUM" in last_kv["cpp_nofma"]:
                ref_lin = float(last_kv["cpp_nofma"]["LINEAR_SUM"])
                for lang, kv in last_kv.items():
                    if "LINEAR_SUM" in kv:
                        lv = float(kv["LINEAR_SUM"])
                        if not math.isfinite(lv):
                            raise RuntimeError(f"Non-finite LINEAR_SUM in {wname}/{lang}")
                        extra_fp[lang] = {
                            "linear_sum": kv["LINEAR_SUM"],
                            "rel_diff_vs_cpp_nofma": abs(lv - ref_lin) / max(1.0, abs(ref_lin)),
                        }

            overall_ok = ok and consistency_ok and sorted_ok
            entry = {
                "ok": overall_ok,
                "all_reps_consistent": consistency_ok,
                "inconsistencies": inconsistency_notes,
                "details": rep_d,
            }
            if wname in rb.SORT_WORKLOADS:
                entry["sorted_flag_ok"] = sorted_ok
                if sorted_failures:
                    entry["sorted_flag_failures"] = sorted_failures[:20]
            if extra_fp:
                entry["linear_sum_f64"] = extra_fp
            validation_report[wname] = entry
            if not overall_ok:
                raise RuntimeError(f"Validation FAILED for {wname}: {json.dumps(entry)}")

        write_csv(raw_dir / "runs.csv", run_rows)
        write_csv(raw_dir / "compile_times.csv", manifest["compile_rows"])
        write_csv(raw_dir / "binary_sizes.csv", manifest["size_rows"])
        write_csv(raw_dir / "rep_telemetry_meta.csv", rep_meta_rows)
        (raw_dir / "blocks.json").write_text(json.dumps(block_log, indent=2) + "\n", encoding="utf-8")
        (raw_dir / "validation.json").write_text(json.dumps(validation_report, indent=2) + "\n", encoding="utf-8")

        subprocess.run(
            [sys.executable, str(REPO_ROOT / "analyze.py"), "--results-dir", str(stage_out), "--source-dir", str(out_dir)],
            check=True,
        )
        if out_dir.exists():
            out_dir.rmdir()
        os.replace(stage_out, out_dir)
    except (Exception, KeyboardInterrupt) as exc:
        interrupted = isinstance(exc, KeyboardInterrupt)
        err_msg = "Interrupted by SIGINT (KeyboardInterrupt)" if interrupted else str(exc)
        fail_dir = _save_failure(
            out_dir, run_rows, manifest["compile_rows"], manifest["size_rows"],
            rep_meta_rows, block_log, validation_report, err_msg,
            env_source=raw_dir / "env.json",
        )
        shutil.rmtree(stage_out, ignore_errors=True)
        print(f"ERROR: {err_msg}", file=sys.stderr)
        print(f"Failed raw evidence saved separately to: {fail_dir}", file=sys.stderr)
        raise SystemExit(130 if interrupted else 1)


if __name__ == "__main__":
    main()
