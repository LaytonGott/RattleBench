# Reproducibility Guide

## Prerequisites

- x86-64 Linux (or Windows 11 with WSL2 Ubuntu) with AVX2 (`x86-64-v3`)
- `gcc`, `g++`, `git`, `curl`, `tar`, `python3`, `strip`, `file`, `ldd`, `objdump` (`scripts/audit_fma.py`), `readelf` (`validation/scripts/compare_binaries.py`), `sha256sum`, `awk`, `lscpu`, `nproc`, `free`, and `df` (`scripts/setup_wsl.sh`, `scripts/collect_env.sh`)
- ~3 GB free disk for the isolated Rattle toolchain and pre-verified stdlib bundle

## 1. Set Up Toolchains (One-Time)

```bash
bash scripts/setup_wsl.sh
```

This script:

1. Installs stable Rust (`rustup`, if not already installed), Go (into a versioned project-owned directory under `~/.rattlebench-tools/go/`), and Bazelisk into `~/.rattlebench-tools/bin` without deleting any existing local Go directory. These three downloads are the latest releases at install time (`linux-amd64` for Go and Bazelisk); the script neither pins their versions nor checks their SHA-256 digests. The versions used for the reference data are in `HARDWARE.md` and `results/raw/env.json`.
2. Shallow-clones `anthropics/rattle` at commit `3237c1496bb7566637d2bacf51c67d8c984d4e56` into `~/rattle-isolated/rattle` (verifying `HEAD` matches if it already exists).
3. Downloads prebuilt `rattle`, `antt`, `antt-core`, and `checked.tar.gz` from `suryarajendhran/rattle-builds` (`rattle-3237c1496`) and verifies SHA-256 checksums:
   - `rattle-x86_64-unknown-linux-musl.tar.gz`: `509ed75e6e466a3a7220822d75ddd119bac5bd3feea1ca69dd84c620b00d9859`
   - `checked.tar.gz`: `5e7eba556b6e8ea40790132df99c77328b25a58ea0beb02f2bbf1f9613d0f785`
   - `rattle` binary: `f33002fbf311d44a0c1d4df229dbcbed5bdb06e401a992fb12f615fdc35747e0`
   - `antt` binary: `d0c5009a2caf3a12c0257a93821281ee17e197efe77560d6b2658cbfbcccb6fe`
   - `antt-core` binary: `7709d3742e266f46716e9cf932f2281bdfcc743c7c82d41d82c4ab55b2328a17`

   The script checks these digests, which are embedded in it. It also downloads the release's `SHA256SUMS` file but does not read it.
4. Builds Rattle's standard library code artifacts (`.rti`/`.rts`/`.rtb`) once with `bazel build --define checked=take --output_groups=code //library/{core,os,access,heap,global,alloc,std}`.

Verification note: Release verification exercised end-to-end smoke execution in WSL2 using custom toolchain overrides (`RATTLEBENCH_TOOLS_DIR` and `--rattle-root`) plus non-destructive guard tests for `scripts/setup_wsl.sh`. A full clean-machine download and Bazel bootstrap via `scripts/setup_wsl.sh` was not re-run after initial environment setup.

Provenance note: `suryarajendhran/rattle-builds` ships unofficial, unmodified reproducible builds without GitHub Actions SLSA attestations. Both upstream Rattle and this build are unaudited research previews and are isolated in `~/rattle-isolated/`. To bootstrap from source (4 to 6 hours, 32 GiB RAM), follow `./bootstrap.sh` in `anthropics/rattle`.

## 2. Run the Benchmark Suite

Local runs stage builds in a unique run-owned temporary directory (never deleting pre-existing folders), write outputs to `runs/local_<UTC_timestamp>/` via atomic promotion after analysis succeeds, and refuse to write inside `results/`, `archive/`, or `validation/`.

From WSL2 / Linux in the repository root:

```bash
python3 run_benchmarks.py --reps 15 --warmups 3 --compile-reps 5 --cpu 0
```

Smoke mode (1 measured run, 0 warmups, 1 build):

```bash
python3 run_benchmarks.py --reps 1 --warmups 0 --compile-reps 1 --cpu 0
```

To inspect FMA counts on a new run, pass the binary directory printed at the end of the run (the printed path already ends in `/bin`):

```bash
python3 scripts/audit_fma.py --bin-dir <printed_bin_dir> --out-json runs/<timestamp>/fma_audit.json
```

From Windows PowerShell (runs the suite inside WSL2):

```powershell
wsl -d Ubuntu -- bash -lc "cd /mnt/c/<path-to-clone> && python3 run_benchmarks.py --reps 15 --warmups 3 --compile-reps 5 --cpu 0"
```

Generated layout under `<output-dir>`:

- `raw/runs.csv`: all warmup and measured runs (`internal_ns`, `wall_ns`, `peak_rss_kb`, `user_s`, `sys_s`, `minflt`, `majflt`, throughput, checksum)
- `raw/compile_times.csv`: build timings per workload and variant
- `raw/binary_sizes.csv`: raw and stripped ELF sizes, link mode, and `file` output
- `raw/validation.json`: consistency checks, FP errors, `02_raytracer` `LINEAR_SUM`, and PPM pixel diffs
- `raw/env.json`: hardware, kernel, compiler versions, flags, and `/bin/true` RSS reference (`rss_floor_kb`)
- `summary.csv`, `summary.json`: medians, IQRs, MADs, CVs, paired bootstrap 95% CIs, and geometric means
- `siphash_followup.json`: summary extracted from `extra_hashmap_siphash`, attributing `<relative_output_dir>/raw/runs.csv` (or `<output_dir_name>/raw/runs.csv` outside the repository)
- `images/`: rendered ray tracer and image-processing PNGs

## 3. Verification and Tests

```bash
python3 analyze.py --check                         # read-only check of results/
python3 -m unittest discover -s tests -v           # regression tests (stdlib only)
python3 -O -m unittest discover -s tests -v        # the same tests with assertions stripped
python3 analyze.py --results-dir runs/<timestamp>  # re-analyze a local run (writes into that run directory)
```

The full read-only check list, as run by CI, is in the README Quickstart. Writing directly to `results/` via `analyze.py` requires `--update-reference`. `scripts/render_hero.py` is not a check: it overwrites `charts/performance_index.svg` and, if a headless Chromium or Edge is found, `charts/performance_index.png`.
