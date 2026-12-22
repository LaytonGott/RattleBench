# Reproducibility Guide

## Prerequisites

- x86-64 Linux (or Windows 11 with WSL2 Ubuntu) with AVX2 (`x86-64-v3`)
- `gcc`, `g++`, `git`, `curl`, `tar`, `python3`, `strip`, `file`, `ldd`, `objdump` (`scripts/audit_fma.py`), `readelf` (`validation/scripts/compare_binaries.py`), `sha256sum`, `awk`, `lscpu`, `nproc`, `free`, and `df` (`scripts/setup_wsl.sh`, `scripts/collect_env.sh`)
- ~3 GB free disk for the separate-directory Rattle toolchain and pre-verified stdlib bundle

## 1. Set Up Toolchains (One-Time)

> **Security warning:** `scripts/setup_wsl.sh` downloads and runs third-party software, including (only with explicit opt-in) an unofficial Rattle compiler that RattleBench has not independently verified. It places Rattle in `~/rattle-isolated/` as a separate directory (not a security sandbox) with your full user-account access. Use a disposable VM without credentials or personal files. You do not need this step to check the published results. See [SECURITY.md](SECURITY.md).

```bash
# Option A: pinned official toolchains + pinned Rattle source checkout (build from source)
bash scripts/setup_wsl.sh --skip-rattle-binaries --yes

# Option B: explicit opt-in to unofficial prebuilt Rattle binaries
bash scripts/setup_wsl.sh --allow-unofficial-rattle-binaries --yes
```

This script:

1. Runs preflight checks (`x86_64`, AVX2, >= 3 GiB free disk, required commands) and requires confirmation (or `--yes`) before downloading or writing files.
2. Installs pinned, SHA-256-verified official toolchains (verified 2026-12-22 against official vendor endpoints; downloads go to `.partial` files over HTTPS-only redirects and are renamed only after SHA-256 passes):
   - `rustup-init` `1.29.4` (`x86_64-unknown-linux-gnu`): `dd881cd289f588cae10e098b675fe77e2dc66cba7246a2ef2381f33a0f363c13` (installs Rust `1.100.1`)
   - Go `go1.27.5` (`linux-amd64`): `174b28eaedab04ef98bf14ee72d24122d14f66fcde618c76028b61d9f88fff91`
   - Bazelisk `v1.31.0` (`linux-amd64`): `37c6c243a5a0d2cb6a16a74012c108c47ae9eb5c0455251881e66e7f393a4ce1`
   - Bazel `9.3.1` (`linux-x86_64`, enforced via `BAZELISK_VERIFY_SHA256`): `7f775b54bbec487efaf0f49ccda1d2ed02cd34f582edfdd6aeeec76e39ef585c`

   Reused tools on `PATH` must match the pinned versions unless `--allow-version-mismatch` is passed.
3. Shallow-clones `anthropics/rattle` at commit `3237c1496bb7566637d2bacf51c67d8c984d4e56` into `~/rattle-isolated/rattle` (verifying origin URL, `HEAD`, clean working tree, and absence of `user.bazelrc` if it already exists).
4. **Only when `--allow-unofficial-rattle-binaries` is passed**, downloads prebuilt `rattle`, `antt`, `antt-core`, and `checked.tar.gz` from `suryarajendhran/rattle-builds` (`rattle-3237c1496`) and verifies embedded SHA-256 checksums:
   - `rattle-x86_64-unknown-linux-musl.tar.gz`: `509ed75e6e466a3a7220822d75ddd119bac5bd3feea1ca69dd84c620b00d9859`
   - `checked.tar.gz`: `5e7eba556b6e8ea40790132df99c77328b25a58ea0beb02f2bbf1f9613d0f785`
   - `rattle` binary: `f33002fbf311d44a0c1d4df229dbcbed5bdb06e401a992fb12f615fdc35747e0`
   - `antt` binary: `d0c5009a2caf3a12c0257a93821281ee17e197efe77560d6b2658cbfbcccb6fe`
   - `antt-core` binary: `7709d3742e266f46716e9cf932f2281bdfcc743c7c82d41d82c4ab55b2328a17`

   Existing binaries with a different SHA-256 are never overwritten unless `--replace-binaries` is passed (which creates a timestamped `.bak` copy first). Extracted `notices` and `checked` directories carry hash stamps so partial extractions are rejected.
5. Builds Rattle's standard library code artifacts (`.rti`/`.rts`/`.rtb`) once with `bazel build --define checked=take --output_groups=code //library/{core,os,access,heap,global,alloc,std}`, then calls `bazel shutdown`.

Verification note: Installer guard behavior is covered offline by `tests/test_security_hardening.py` (stubbed `curl`, `git`, `tar`, `bazel`, and `rustc`/`go` in a temporary `HOME`). A full clean-machine online download and Bazel bootstrap via the hardened v1.0.1 `scripts/setup_wsl.sh` has not yet been re-run on a fresh VM.

Provenance note: `suryarajendhran/rattle-builds` binaries are described by the builder as unmodified and reproducible, have no GitHub/SLSA attestations, and have not been independently verified by RattleBench. Both upstream Rattle and this build are unaudited research previews placed in `~/rattle-isolated/` (a separate directory, not a security sandbox). To bootstrap from source (4 to 6 hours, 32 GiB RAM), use `--skip-rattle-binaries --yes` and follow `./bootstrap.sh` in `anthropics/rattle`.

Harness metadata note: The archived reference dataset (`results/raw/env.json`) was captured with an earlier version of the harness prior to v1.0.1 and therefore omits newer provenance fields (`harness_commit`, `harness_dirty`, `rattle_is_known_release`, `stdlib_rti_sha256`).

### Uninstalling

Stop any remaining Bazel server and remove only the directories created by the installer (be careful if `~/.cargo` or `~/.rustup` hold your own Rust toolchains):

```bash
bazel shutdown || true
rm -rf ~/.rattlebench-tools ~/rattle-isolated ~/.cache/bazel
# Remove ~/.cargo and ~/.rustup only if installed exclusively for RattleBench
```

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
