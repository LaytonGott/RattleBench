#!/usr/bin/env python3
"""
RattleBench: Single-command reproducible benchmark runner.

Runs inside Linux/WSL2 on a unique run-owned staging directory (never deletes
pre-existing directories), pins execution to a single CPU via sched_setaffinity
inside a minimal C wrapper, performs warmups and shuffled interleaved
repetitions across languages, validates every warmup and measured output with
explicit exceptions (active even under python -O), refuses to skip failed builds
or overwrite protected repository trees, and only promotes outputs after
analysis succeeds.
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
import subprocess
import sys
import time
import zlib
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parent
sys.path.insert(0, str(REPO_ROOT / "scripts"))
sys.path.insert(0, str(REPO_ROOT / "tests"))

from path_guards import create_unique_staging_dir, ensure_unprotected_output  # noqa: E402
import validate as val_mod  # noqa: E402

DEFAULT_RATTLE_ROOT = Path(os.environ.get("RATTLEBENCH_RATTLE_ROOT", str(Path.home() / "rattle-isolated" / "rattle" / "rattle")))
KNOWN_RATTLE_SHA256 = "f33002fbf311d44a0c1d4df229dbcbed5bdb06e401a992fb12f615fdc35747e0"
RATTLE_STDLIB_CRATES = ("core", "os", "access", "heap", "global", "alloc", "std")


def _sha256_file(path: Path) -> str:
    h = hashlib.sha256()
    with path.open("rb") as f:
        while True:
            chunk = f.read(1 << 20)
            if not chunk:
                break
            h.update(chunk)
    return h.hexdigest()


def _redact_home(text: str) -> str:
    home = str(Path.home())
    if home and len(home) > 1:
        text = text.replace(home, "~")
    return text


def _harness_git_info(repo_root: Path) -> tuple[str, bool | None]:
    try:
        commit = subprocess.check_output(
            ["git", "-C", str(repo_root), "rev-parse", "HEAD"],
            stderr=subprocess.DEVNULL,
            text=True,
        ).strip()
        dirty = bool(
            subprocess.check_output(
                ["git", "-C", str(repo_root), "status", "--porcelain"],
                stderr=subprocess.DEVNULL,
                text=True,
            ).strip()
        )
        return commit, dirty
    except Exception:
        return "unavailable", None


def verify_rattle_provenance(rattle_root: Path, allow_custom: bool) -> dict:
    rattle_bin = rattle_root / "build" / "rattle"
    if not rattle_bin.is_file():
        raise SystemExit(f"Rattle binary not found: {rattle_bin}")
    rattle_sha = _sha256_file(rattle_bin)
    is_known = rattle_sha == KNOWN_RATTLE_SHA256
    if not is_known and not allow_custom:
        raise SystemExit(
            f"Rattle binary SHA-256 ({rattle_sha}) does not match pinned release "
            f"({KNOWN_RATTLE_SHA256}). Refusing unverified binary; pass --allow-custom-rattle "
            "to run and record it as custom."
        )
    rti_hashes = {}
    missing_rtis = []
    for crate in RATTLE_STDLIB_CRATES:
        rti = rattle_root / "bazel-bin" / "library" / crate / f"{crate}.rti"
        if not rti.is_file():
            missing_rtis.append(str(rti))
        else:
            rti_hashes[crate] = _sha256_file(rti)
    if missing_rtis:
        raise SystemExit(
            "Missing Rattle stdlib .rti file(s):\n  "
            + "\n  ".join(missing_rtis)
            + "\nBuild the stdlib first with Bazel (see REPRODUCIBILITY.md)."
        )
    return {
        "rattle_sha256": rattle_sha,
        "rattle_is_known_release": is_known,
        "stdlib_rti_sha256": rti_hashes,
    }

CORE_WORKLOADS = [
    ("01_matmul", "bench_matmul"),
    ("02_raytracer", "bench_raytracer"),
    ("03_intsort", "bench_intsort"),
    ("04_hashmap", "bench_hashmap"),
    ("05_textproc", "bench_textproc"),
    ("06_imageproc", "bench_imageproc"),
]

EXTRA_WORKLOADS = [
    ("extra_hashmap_stdlib", "extra_hashmap_stdlib", "extras/hashmap_stdlib", ["cpp", "rust", "go", "rattle_o3"]),
    ("extra_hashmap_siphash", "extra_hashmap_siphash", "extras/hashmap_siphash", ["rust", "rattle_o3"]),
    ("extra_sort_stdlib", "extra_sort_stdlib", "extras/sort_stdlib", ["cpp", "rust", "go", "rattle_o3"]),
]

SORT_WORKLOADS = {"03_intsort", "extra_sort_stdlib"}


def rattle_lib_args(rattle_root: Path):
    return [
        "--library-crates", "core,os,access,heap,global,alloc,std",
        f"core={rattle_root}/bazel-bin/library/core/core.rti",
        f"os={rattle_root}/bazel-bin/library/os/os.rti",
        f"access={rattle_root}/bazel-bin/library/access/access.rti",
        f"heap={rattle_root}/bazel-bin/library/heap/heap.rti",
        f"global={rattle_root}/bazel-bin/library/global/global.rti",
        f"alloc={rattle_root}/bazel-bin/library/alloc/alloc.rti",
        f"std={rattle_root}/bazel-bin/library/std/std.rti",
    ]


def env_with_toolchains():
    env = os.environ.copy()
    tools_bin = Path(os.environ.get("RATTLEBENCH_TOOLS_DIR", str(Path.home() / ".rattlebench-tools"))) / "bin"
    extra = f"{tools_bin}:{Path.home()}/.cargo/bin:{Path.home()}/.local/bin"
    env["PATH"] = f"{extra}:{env.get('PATH', '')}"
    return env


def build_cmd(lang: str, src_dir: Path, crate: str, out_bin: Path, rattle_root: Path | None = None):
    rr = rattle_root or DEFAULT_RATTLE_ROOT
    rattle_bin = rr / "build" / "rattle"
    if lang == "cpp":
        return ["g++", "-std=c++20", "-O3", "-DNDEBUG", "-march=x86-64-v3", str(src_dir / "main.cpp"), "-o", str(out_bin)], {}
    if lang == "cpp_nofma":
        return ["g++", "-std=c++20", "-O3", "-DNDEBUG", "-march=x86-64-v3", "-ffp-contract=off", str(src_dir / "main.cpp"), "-o", str(out_bin)], {}
    if lang == "cpp_static":
        return ["g++", "-std=c++20", "-O3", "-DNDEBUG", "-march=x86-64-v3", "-static", str(src_dir / "main.cpp"), "-o", str(out_bin)], {}
    if lang == "rust":
        return ["rustc", "--edition", "2024", "-C", "opt-level=3", "-C", "target-cpu=x86-64-v3", "-C", "debug-assertions=no", str(src_dir / "main.rs"), "-o", str(out_bin)], {}
    if lang == "rust_oc":
        return ["rustc", "--edition", "2024", "-C", "opt-level=3", "-C", "target-cpu=x86-64-v3", "-C", "debug-assertions=no", "-C", "overflow-checks=on", str(src_dir / "main.rs"), "-o", str(out_bin)], {}
    if lang == "go":
        return ["go", "build", "-o", str(out_bin), str(src_dir / "main.go")], {"GOAMD64": "v3"}
    if lang == "rattle_o3":
        return [
            str(rattle_bin), "build", "--unproved", "-O3", "--no-debug-assertions", crate,
            "--crate-name", crate, "--output", str(out_bin),
            *rattle_lib_args(rr),
            f"{crate}={src_dir}/main.rs,core,std",
        ], {}
    if lang == "rattle_o3_wp":
        return [
            str(rattle_bin), "build", "--unproved", "-O3", "--whole-program", "--no-debug-assertions", crate,
            "--crate-name", crate, "--output", str(out_bin),
            *rattle_lib_args(rr),
            f"{crate}={src_dir}/main.rs,core,std",
        ], {}
    raise ValueError(f"Unknown lang: {lang}")


def parse_kv(text: str):
    kv = {}
    for line in text.splitlines():
        if "=" in line:
            k, v = line.split("=", 1)
            kv[k.strip()] = v.strip()
    return kv


def build_rss_wrapper(work_dir: Path):
    wrap_bin = work_dir / "bin" / "measure_rss"
    wrap_src = REPO_ROOT / "scripts" / "measure_rss.c"
    res = subprocess.run(["gcc", "-O2", "-static", str(wrap_src), "-o", str(wrap_bin)], stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True)
    if res.returncode == 0:
        return wrap_bin, "static"
    subprocess.run(["gcc", "-O2", str(wrap_src), "-o", str(wrap_bin)], check=True)
    return wrap_bin, "dynamic"


def measure_rss_floor(wrap_bin: Path, cpu_core: int):
    vals = []
    for _ in range(5):
        p = subprocess.run([str(wrap_bin), "--cpu", str(cpu_core), "/bin/true"], stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True, check=True)
        kv = parse_kv(p.stderr)
        vals.append(int(kv["RB_PEAK_RSS_KB"]))
    vals.sort()
    return vals[len(vals) // 2]


def run_with_wrapper(wrap_bin: Path, cmd, cpu_core: int):
    full_cmd = [str(wrap_bin), "--cpu", str(cpu_core)] + cmd
    t0 = time.perf_counter_ns()
    proc = subprocess.run(full_cmd, stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True)
    t1 = time.perf_counter_ns()
    wall_ns = t1 - t0
    peak_rss_kb = 0
    user_s = 0.0
    sys_s = 0.0
    minflt = 0
    majflt = 0
    clean_stderr = []
    for line in proc.stderr.splitlines():
        if line.startswith("RB_WALL_NS="):
            wall_ns = int(line.split("=", 1)[1])
        elif line.startswith("RB_PEAK_RSS_KB="):
            peak_rss_kb = int(line.split("=", 1)[1])
        elif line.startswith("RB_USER_S="):
            user_s = float(line.split("=", 1)[1])
        elif line.startswith("RB_SYS_S="):
            sys_s = float(line.split("=", 1)[1])
        elif line.startswith("RB_MINFLT="):
            minflt = int(line.split("=", 1)[1])
        elif line.startswith("RB_MAJFLT="):
            majflt = int(line.split("=", 1)[1])
        else:
            clean_stderr.append(line)
    return {
        "exit_code": proc.returncode,
        "wall_ns": wall_ns,
        "peak_rss_kb": peak_rss_kb,
        "user_s": user_s,
        "sys_s": sys_s,
        "minflt": minflt,
        "majflt": majflt,
        "stdout": proc.stdout,
        "stderr": "\n".join(clean_stderr),
    }


def measure_binary_size(bin_path: Path):
    raw_size = bin_path.stat().st_size
    tmp = bin_path.with_suffix(".stripped_tmp")
    shutil.copy2(bin_path, tmp)
    try:
        subprocess.run(["strip", str(tmp)], check=True, stdout=subprocess.DEVNULL, stderr=subprocess.PIPE, text=True)
        stripped_size = tmp.stat().st_size
    finally:
        tmp.unlink(missing_ok=True)
    file_out = subprocess.check_output(["file", "-b", str(bin_path)], text=True).strip()
    ldd_proc = subprocess.run(["ldd", str(bin_path)], stdout=subprocess.PIPE, stderr=subprocess.STDOUT, text=True)
    ldd_out = ldd_proc.stdout.strip()
    link_mode = "static" if ("statically linked" in ldd_out or "not a dynamic executable" in ldd_out) else "dynamic"
    return {
        "raw_bytes": raw_size,
        "stripped_bytes": stripped_size,
        "link_mode": link_mode,
        "file_info": file_out,
    }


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
    if env_source is not None and env_source.exists():
        shutil.copy2(env_source, raw / "env.json")
    (raw / "validation.json").write_text(json.dumps(validation_report, indent=2) + "\n", encoding="utf-8")
    (fail_dir / "failure.json").write_text(json.dumps({"error": _redact_home(error_msg), "timestamp_utc": stamp}, indent=2) + "\n", encoding="utf-8")
    return fail_dir


def main():
    parser = argparse.ArgumentParser(description="RattleBench runner")
    parser.add_argument("--reps", type=int, default=15, help="Measured repetitions per (workload, lang)")
    parser.add_argument("--warmups", type=int, default=3, help="Warmup runs per (workload, lang)")
    parser.add_argument("--compile-reps", type=int, default=5, help="Compile-time repetitions (cached stdlib)")
    parser.add_argument("--cpu", type=int, default=0, help="CPU index for sched_setaffinity")
    parser.add_argument("--seed", type=int, default=20261219, help="Deterministic seed for interleaving order")
    parser.add_argument("--skip-extras", action="store_true", help="Skip stdlib comparison extras")
    parser.add_argument("--output-dir", type=Path, default=None, help="Directory for new run outputs (default: runs/local_<UTC_timestamp>)")
    parser.add_argument("--staging-dir", type=Path, default=None, help="Optional NEW non-existing directory for build staging")
    parser.add_argument("--rattle-root", type=Path, default=DEFAULT_RATTLE_ROOT, help="Path to rattle/rattle directory")
    parser.add_argument("--allow-custom-rattle", action="store_true", help="Allow a Rattle binary whose SHA-256 differs from release rattle-3237c1496")
    args = parser.parse_args()

    if args.reps < 1:
        raise SystemExit("--reps must be >= 1.")
    if args.warmups < 0:
        raise SystemExit("--warmups must be >= 0.")
    if args.compile_reps < 1:
        raise SystemExit("--compile-reps must be >= 1.")
    if args.cpu < 0:
        raise SystemExit(f"--cpu must be >= 0, got {args.cpu}.")
    if hasattr(os, "sched_getaffinity"):
        allowed_cpus = os.sched_getaffinity(0)
        if args.cpu not in allowed_cpus:
            raise SystemExit(f"--cpu {args.cpu} is not in available CPUs {sorted(allowed_cpus)}.")

    if args.output_dir is not None:
        out_dir = ensure_unprotected_output(args.output_dir, REPO_ROOT)
    else:
        stamp = datetime.datetime.now(datetime.timezone.utc).strftime("%Y%m%d_%H%M%S_%f")
        out_dir = ensure_unprotected_output(REPO_ROOT / "runs" / f"local_{stamp}", REPO_ROOT)

    if out_dir.exists():
        if not out_dir.is_dir():
            raise SystemExit(f"Output path exists and is not a directory: {out_dir}. Choose a new directory so existing files are preserved.")
        if any(out_dir.iterdir()):
            raise SystemExit(f"Output directory is not empty: {out_dir}. Choose a new directory so existing results are preserved.")

    if args.staging_dir is not None:
        staging_resolved = ensure_unprotected_output(args.staging_dir, REPO_ROOT)
        if staging_resolved.exists():
            raise SystemExit(f"Staging directory already exists: {staging_resolved}. Refusing to overwrite or delete it.")

    # Verify compiler binary and stdlib .rti files BEFORE creating any staging/output dirs
    rattle_prov = verify_rattle_provenance(args.rattle_root, allow_custom=args.allow_custom_rattle)
    harness_commit, harness_dirty = _harness_git_info(REPO_ROOT)

    if args.staging_dir is not None:
        work_dir = staging_resolved
        work_dir.mkdir(parents=True, exist_ok=False)
    else:
        work_dir = create_unique_staging_dir("rattlebench_run_")

    out_dir.parent.mkdir(parents=True, exist_ok=True)
    stage_out = create_unique_staging_dir(f".{out_dir.name}.stage_", base_dir=out_dir.parent)
    raw_dir = stage_out / "raw"
    img_dir = stage_out / "images"
    raw_dir.mkdir(parents=True, exist_ok=True)
    img_dir.mkdir(parents=True, exist_ok=True)

    print(f"==> Staging build in run-owned directory: {work_dir}")
    print(f"==> Run outputs will be promoted to: {out_dir}")

    base_env = env_with_toolchains()
    compile_rows = []
    size_rows = []
    run_rows = []
    validation_report = {"schema_version": 2}

    try:
        (work_dir / "bin").mkdir(parents=True, exist_ok=True)
        (work_dir / "ppm").mkdir(parents=True, exist_ok=True)
        shutil.copytree(REPO_ROOT / "workloads", work_dir / "workloads")
        shutil.copytree(REPO_ROOT / "extras", work_dir / "extras")

        print("==> Building minimal C sched_setaffinity + wait4 wrapper...")
        wrap_bin, wrapper_link = build_rss_wrapper(work_dir)
        rss_floor_kb = measure_rss_floor(wrap_bin, args.cpu)
        print(f"    RSS wrapper ({wrapper_link}) floor (/bin/true): {rss_floor_kb} KiB ({rss_floor_kb/1024:.2f} MiB)")

        print("==> Collecting environment metadata...")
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
        env_json["harness_commit"] = harness_commit
        env_json["harness_dirty"] = harness_dirty
        env_json["rattle_sha256"] = rattle_prov["rattle_sha256"]
        env_json["rattle_is_known_release"] = rattle_prov["rattle_is_known_release"]
        env_json["stdlib_rti_sha256"] = rattle_prov["stdlib_rti_sha256"]
        # JSON-safe runner_args (no Path objects or personal absolute paths)
        env_json["runner_args"] = {
            "reps": args.reps,
            "warmups": args.warmups,
            "compile_reps": args.compile_reps,
            "cpu": args.cpu,
            "seed": args.seed,
            "skip_extras": args.skip_extras,
        }
        (raw_dir / "env.json").write_text(json.dumps(env_json, indent=2) + "\n", encoding="utf-8")

        def build_suite_entry(suite, wname, crate, src_dir, langs):
            built = {}
            for lang in langs:
                out_bin = work_dir / "bin" / f"{wname}_{lang}"
                cmd, extra_env = build_cmd(lang, src_dir, crate, out_bin, rattle_root=args.rattle_root)
                c_env = base_env.copy()
                c_env.update(extra_env)

                reps_c = 1 if lang == "cpp_static" else args.compile_reps
                last_ms = 0.0
                for crep in range(reps_c):
                    if out_bin.exists():
                        out_bin.unlink()
                    t0 = time.perf_counter_ns()
                    try:
                        p = subprocess.run(cmd, env=c_env, stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True)
                    except FileNotFoundError as exc:
                        raise RuntimeError(f"Missing compiler for {wname}/{lang}: {exc}") from exc
                    t1 = time.perf_counter_ns()
                    if p.returncode != 0:
                        raise RuntimeError(f"Build failed for {wname}/{lang} (rc={p.returncode}):\n{p.stderr[:1000]}")
                    last_ms = (t1 - t0) / 1e6
                    compile_rows.append({
                        "suite": suite, "workload": wname, "lang": lang, "rep": crep,
                        "compile_ns": t1 - t0, "compile_ms": last_ms,
                    })

                sz = measure_binary_size(out_bin)
                size_rows.append({
                    "suite": suite, "workload": wname, "lang": lang,
                    "raw_bytes": sz["raw_bytes"],
                    "stripped_bytes": sz["stripped_bytes"],
                    "link_mode": sz["link_mode"],
                    "file_info": sz["file_info"],
                })
                built[lang] = out_bin
                print(f"  [OK] {wname}/{lang}: {last_ms:.1f} ms compile | {sz['stripped_bytes']/1024:.1f} KiB stripped ({sz['link_mode']})")
            return built

        def bench_suite_entry(suite, wname, built):
            rng = random.Random(args.seed + zlib.crc32(wname.encode("utf-8")))
            langs = list(built.keys())

            warmup_kv_by_lang = {lang: [] for lang in langs}
            warmup_checksums = {lang: set() for lang in langs}
            for wrep in range(args.warmups):
                for lang in langs:
                    res = run_with_wrapper(wrap_bin, [str(built[lang])], args.cpu)
                    if res["exit_code"] != 0:
                        raise RuntimeError(f"Warmup failed for {wname}/{lang} rep {wrep}: {res['stderr']}")
                    kv = parse_kv(res["stdout"])
                    for req in ("TIME_NS", "THROUGHPUT", "THROUGHPUT_UNIT", "CHECKSUM"):
                        if req not in kv:
                            raise RuntimeError(f"Missing {req} in warmup output for {wname}/{lang} rep {wrep}")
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

            all_kv_by_lang = {lang: [] for lang in langs}
            for rep in range(args.reps):
                order = langs[:]
                rng.shuffle(order)
                for oidx, lang in enumerate(order):
                    res = run_with_wrapper(wrap_bin, [str(built[lang])], args.cpu)
                    if res["exit_code"] != 0:
                        raise RuntimeError(f"Run failed for {wname}/{lang} rep {rep}: {res['stderr']}")
                    kv = parse_kv(res["stdout"])
                    for req in ("TIME_NS", "THROUGHPUT", "THROUGHPUT_UNIT", "CHECKSUM"):
                        if req not in kv:
                            raise RuntimeError(f"Missing {req} in output for {wname}/{lang} rep {rep}")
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

            consistency_ok = True
            inconsistency_notes = {}
            last_kv = {}
            for lang, kvs in all_kv_by_lang.items():
                last_kv[lang] = kvs[-1]
                uniq_meas = {k["CHECKSUM"] for k in kvs}
                uniq_all = uniq_meas | warmup_checksums.get(lang, set())
                if len(uniq_all) != 1:
                    consistency_ok = False
                    inconsistency_notes[lang] = sorted(uniq_all)

            sorted_ok = True
            sorted_failures = []
            if wname in SORT_WORKLOADS:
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
            if wname in SORT_WORKLOADS:
                entry["sorted_flag_ok"] = sorted_ok
                if sorted_failures:
                    entry["sorted_flag_failures"] = sorted_failures[:20]
            if extra_fp:
                entry["linear_sum_f64"] = extra_fp
            validation_report[wname] = entry

            if not overall_ok:
                raise RuntimeError(f"Validation FAILED for {wname}: {json.dumps(entry)}")
            print(f"  [VALIDATE PASS] {wname} ({args.reps} reps x {len(langs)} variants, all warmups & measured reps checked)")

        print("==> Building core workloads...")
        core_built = {}
        for wname, crate in CORE_WORKLOADS:
            langs = ["cpp", "rust", "rust_oc", "go", "rattle_o3", "rattle_o3_wp"]
            if wname in ("01_matmul", "02_raytracer"):
                langs.append("cpp_nofma")
            if wname == "01_matmul":
                langs.append("cpp_static")
            core_built[wname] = build_suite_entry("core", wname, crate, work_dir / "workloads" / wname, langs)

        print("==> Running core benchmarks (interleaved, CPU-pinned via sched_setaffinity)...")
        for wname, _ in CORE_WORKLOADS:
            run_built = {k: v for k, v in core_built[wname].items() if k != "cpp_static"}
            bench_suite_entry("core", wname, run_built)

        print("==> Dumping and verifying rendered visual outputs...")
        ppm_dir = work_dir / "ppm"
        rt_ppms = {}
        for lang, bpath in core_built["02_raytracer"].items():
            if lang == "cpp_static":
                continue
            out_ppm = ppm_dir / f"raytracer_{lang}.ppm"
            subprocess.run([str(bpath), "--dump", str(out_ppm)], check=True, stdout=subprocess.DEVNULL)
            rt_ppms[lang] = out_ppm
        rt_cmp = {lang: val_mod.compare_ppm(rt_ppms["rust"], p) for lang, p in rt_ppms.items()}
        validation_report["02_raytracer_pixels"] = rt_cmp
        rt_px_ok, rt_px_bad = val_mod.validate_pixels_exact(rt_cmp)
        if not rt_px_ok:
            raise RuntimeError(f"02_raytracer pixel mismatch: {rt_px_bad}")
        val_mod.write_png_from_ppm(rt_ppms["rattle_o3"], img_dir / "raytracer_rattle.png")
        val_mod.write_png_from_ppm(rt_ppms["rust"], img_dir / "raytracer_rust.png")
        print("  [PIXELS PASS] raytracer exact match across all variants")

        ip_ppms = {}
        for lang, bpath in core_built["06_imageproc"].items():
            in_ppm = ppm_dir / f"imageproc_in_{lang}.ppm"
            out_ppm = ppm_dir / f"imageproc_out_{lang}.ppm"
            subprocess.run([str(bpath), "--dump-in", str(in_ppm), "--dump-out", str(out_ppm)], check=True, stdout=subprocess.DEVNULL)
            ip_ppms[lang] = (in_ppm, out_ppm)
        ip_cmp = {lang: val_mod.compare_ppm(ip_ppms["rust"][1], op) for lang, (_, op) in ip_ppms.items()}
        validation_report["06_imageproc_pixels"] = ip_cmp
        ip_px_ok, ip_px_bad = val_mod.validate_pixels_exact(ip_cmp)
        if not ip_px_ok:
            raise RuntimeError(f"06_imageproc pixel mismatch: {ip_px_bad}")
        val_mod.write_png_from_ppm(ip_ppms["rattle_o3"][0], img_dir / "imageproc_input.png")
        val_mod.write_png_from_ppm(ip_ppms["rattle_o3"][1], img_dir / "imageproc_output.png")
        print("  [PIXELS PASS] imageproc exact match across all variants")

        if not args.skip_extras:
            print("==> Building & running stdlib comparison extras...")
            for wname, crate, rel_dir, langs in EXTRA_WORKLOADS:
                eb = build_suite_entry("extra_stdlib", wname, crate, work_dir / rel_dir, langs)
                bench_suite_entry("extra_stdlib", wname, eb)

        write_csv(raw_dir / "runs.csv", run_rows)
        write_csv(raw_dir / "compile_times.csv", compile_rows)
        write_csv(raw_dir / "binary_sizes.csv", size_rows)
        (raw_dir / "validation.json").write_text(json.dumps(validation_report, indent=2) + "\n", encoding="utf-8")

        print(f"==> Running analyze.py on staged outputs...")
        subprocess.run(
            [sys.executable, str(REPO_ROOT / "analyze.py"), "--results-dir", str(stage_out), "--source-dir", str(out_dir)],
            check=True,
        )

        if out_dir.exists():
            out_dir.rmdir()
        os.replace(stage_out, out_dir)
        print(f"==> BENCHMARK COMPLETE! Outputs saved under {out_dir}")
        print(f"==> Compiled binaries retained in run-owned staging dir: {work_dir / 'bin'}")
    except (Exception, KeyboardInterrupt) as exc:
        interrupted = isinstance(exc, KeyboardInterrupt)
        err_msg = "Interrupted by SIGINT (KeyboardInterrupt)" if interrupted else str(exc)
        fail_dir = _save_failure(
            out_dir, run_rows, compile_rows, size_rows, validation_report, err_msg,
            env_source=raw_dir / "env.json",
        )
        shutil.rmtree(stage_out, ignore_errors=True)
        print(f"ERROR: {err_msg}", file=sys.stderr)
        print(f"Failed raw evidence saved separately to: {fail_dir}", file=sys.stderr)
        print(f"Staging directory retained for inspection: {work_dir}", file=sys.stderr)
        raise SystemExit(130 if interrupted else 1)


if __name__ == "__main__":
    main()
