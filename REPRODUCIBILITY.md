# Reproducibility Guide

## Prerequisites

- x86-64 Linux (or Windows 11 with WSL2 Ubuntu) with AVX2 (`x86-64-v3`)
- `gcc`, `g++`, `git`, `curl`, `tar`, `python3`, `strip`, `file`, `ldd`, `objdump` (`scripts/audit_fma.py`), `readelf` (`validation/scripts/compare_binaries.py`), `sha256sum`, `awk`, `lscpu`, `nproc`, `free`, and `df` (`scripts/setup_wsl.sh`, `scripts/collect_env.sh`)
- ~3 GB free disk for the separate-directory Rattle toolchain and pre-verified stdlib bundle

## 1. Set Up Toolchains (One-Time)

> **Security warning:** `scripts/setup_wsl.sh` downloads and runs third-party software, including (only with explicit opt-in) an unofficial Rattle compiler that RattleBench has not independently verified. It places Rattle in `~/rattle-isolated/` as a separate directory (not a security sandbox) with your full user-account access. Use a disposable VM without credentials or personal files. You do not need this step to check the published results. See [SECURITY.md](SECURITY.md).

Choose **exactly one** installation option below. Both options prompt for confirmation interactively before downloading or writing files. For intentional unattended or non-interactive runs after reviewing the security notice, append `--yes` to your chosen `bash scripts/setup_wsl.sh` command.

### Option A: Build Rattle from Source (No Third-Party Compiler Binaries)

Follow the upstream `anthropics/rattle@3237c1496` source-build sequence (requires x86-64 Linux with AVX2, Bash >= 4.4, GNU coreutils >= 8.31, `gcc`, `rustup`, network access, `../x86-model` which is included in the clone, 12 cores, 32 GiB RAM, and ~10 GB free disk; ~4 to 6 hours for bootstrap, ~5 minutes on 12 cores for stdlib proofs, ~100 GB if running upstream tests):

```bash
bash scripts/setup_wsl.sh --skip-rattle-binaries
(cd ~/rattle-isolated/rattle/antt && rustup target add x86_64-unknown-linux-musl)
(cd ~/rattle-isolated/rattle/rattle && ./bootstrap.sh)
(cd ~/rattle-isolated/rattle/rattle && ~/.rattlebench-tools/bazel/9.3.1/bazel build --output_groups=code //library/{core,os,access,heap,global,alloc,std})
~/.rattlebench-tools/bazel/9.3.1/bazel shutdown || true
python3 run_benchmarks.py --allow-custom-rattle --reps 15 --warmups 3 --compile-reps 5 --cpu 0
# Replace <printed_output_dir> with the runs/local_<UTC_timestamp> path printed above:
python3 analyze.py --results-dir <printed_output_dir> --check
```

Notes on the upstream sequence:

- `antt/rust-toolchain.toml` pins `channel = "nightly-2026-08-15"` (`profile = "minimal"`, components `clippy` and `rustfmt`). Running `rustup target add x86_64-unknown-linux-musl` inside `antt/` installs the musl target on `nightly-2026-08-15`, not on the default `1.100.1` benchmark toolchain; `rattle/bootstrap/steps.sh` invokes `cargo` via `env -C ../antt` for both `build_antt` and `build_image`.
- `rustup` fetches `nightly-2026-08-15` (and its musl target) using `rustup`'s own verification, not a hash embedded in RattleBench. Upstream `rattle/MODULE.bazel` separately pins `2026-08-15` hashes for Bazel's `rules_rust`, which does not cover `rustup` or `musl`.
- `rattle/bazel/checked.bzl` defaults `checked` to `off` (and `rattle/.bazelrc` does not override it), so omitting `--define checked=take` checks the logic and stdlib proofs without `checked.tar.gz`.
- An unmatched SHA-256 is expected when a source build is not bit-identical to the unofficial release; `--allow-custom-rattle` records the actual hash and labels it custom. `run_benchmarks.py`, `compile_latency/scripts/run_p1.py`, and `validation/scripts/run_validation_session.py --mode build` all accept `--allow-custom-rattle` and fail early if any of the seven stdlib `.rti` files is missing.

### Option B: Unofficial Prebuilt Rattle Binaries (Explicit Opt-In)

```bash
bash scripts/setup_wsl.sh --allow-unofficial-rattle-binaries
python3 run_benchmarks.py --reps 15 --warmups 3 --compile-reps 5 --cpu 0
# Replace <printed_output_dir> with the runs/local_<UTC_timestamp> path printed above:
python3 analyze.py --results-dir <printed_output_dir> --check
```

### What `scripts/setup_wsl.sh` Does

This script:

1. Runs preflight checks (`x86_64`, AVX2, >= 3 GiB free disk, required commands) and requires confirmation (or `--yes`) before downloading or writing files.
2. Installs pinned, SHA-256-verified official toolchains (verified 2026-12-22 against official vendor endpoints; downloads go to `.partial` files over HTTPS-only redirects and are renamed only after SHA-256 passes):
   - `rustup-init` `1.29.4` (`x86_64-unknown-linux-gnu`): `dd881cd289f588cae10e098b675fe77e2dc66cba7246a2ef2381f33a0f363c13` (installs Rust `1.100.1`; the toolchain archive itself is fetched and verified by `rustup`, not against a hash embedded in this repo)
   - Go `go1.27.5` (`linux-amd64`): `174b28eaedab04ef98bf14ee72d24122d14f66fcde618c76028b61d9f88fff91`
   - Bazel `9.3.1` (`linux-x86_64`, downloaded directly without Bazelisk, SHA-256 verified before every execution, invoked by absolute path): `7f775b54bbec487efaf0f49ccda1d2ed02cd34f582edfdd6aeeec76e39ef585c`

   Reused `rustc`/`go` binaries on `PATH` must match the exact pinned version (boundary-matched, so `1.100.10` is rejected) unless `--allow-version-mismatch` is passed. Existing `bazel` on `PATH` or in a Bazelisk cache is never used.
3. Shallow-clones `anthropics/rattle` at commit `3237c1496bb7566637d2bacf51c67d8c984d4e56` into `~/rattle-isolated/rattle` (verifying origin URL, `HEAD`, absence of `user.bazelrc`, and clean `git status --porcelain -uall` apart from the two known installer binaries `antt/bin/antt` and `antt/bin/antt-core`, supporting safe repeat runs and `v1.0.0` upgrades).
4. **Only when `--allow-unofficial-rattle-binaries` is passed**, downloads prebuilt `rattle`, `antt`, `antt-core`, and `checked.tar.gz` from `suryarajendhran/rattle-builds` (`rattle-3237c1496`) and verifies embedded SHA-256 checksums:
   - `rattle-x86_64-unknown-linux-musl.tar.gz`: `509ed75e6e466a3a7220822d75ddd119bac5bd3feea1ca69dd84c620b00d9859`
   - `checked.tar.gz`: `5e7eba556b6e8ea40790132df99c77328b25a58ea0beb02f2bbf1f9613d0f785`
   - `rattle` binary: `f33002fbf311d44a0c1d4df229dbcbed5bdb06e401a992fb12f615fdc35747e0`
   - `antt` binary: `d0c5009a2caf3a12c0257a93821281ee17e197efe77560d6b2658cbfbcccb6fe`
   - `antt-core` binary: `7709d3742e266f46716e9cf932f2281bdfcc743c7c82d41d82c4ab55b2328a17`

   All three binary targets are preflighted before any target is modified (preventing mixed sets). Existing binaries with a different SHA-256 are never overwritten unless `--replace-binaries` is passed (which saves a timestamped `.bak` copy under `~/rattle-isolated/backups/` first, keeping the Git checkout clean). Extracted `notices` and `checked` directories carry hash stamps so partial extractions are rejected.
5. Builds Rattle's standard library code artifacts (`.rti`/`.rts`/`.rtb`) once with the verified Bazel binary by absolute path (`$TOOLS_DIR/bazel/9.3.1/bazel build --define checked=take --output_groups=code //library/{core,os,access,heap,global,alloc,std}`), then calls `shutdown`.

Verification note: Installer guard behavior, full offline install, repeat install, v1.0.0 upgrade, and failure recovery are covered offline by `tests/test_security_hardening.py` (using stubbed `curl`/`rustc`/`go`/fake `bazel`, synthetic tarballs, and a local Git repo in a temporary `HOME`). The `--skip-rattle-binaries` path (official `rustup-init`, Rust `1.100.1`, Go `1.27.5`, Bazel `9.3.1`, and pinned Rattle clone, plus repeat install, tampered-cache refusal, and stale `.partial` recovery) was also exercised online inside an isolated temporary `HOME` on WSL2. A full clean-VM install including the Bazel stdlib build has not yet been executed.

Provenance note: `suryarajendhran/rattle-builds` binaries are described by the builder as unmodified and reproducible, have no GitHub/SLSA attestations, and have not been independently verified by RattleBench. Both upstream Rattle and this build are unaudited research previews placed in `~/rattle-isolated/` (a separate directory, not a security sandbox).

Harness metadata note: The archived reference dataset (`results/raw/env.json`) was captured with an earlier version of the harness prior to v1.0.1 and therefore omits newer provenance fields (`harness_commit`, `harness_dirty`, `rattle_is_known_release`, `stdlib_rti_sha256`).

### Uninstalling

Stop any remaining Bazel server and remove only the directories created by the installer. Note that `~/.cache/bazel` is shared across Bazel projects; inspect or remove it only if nothing else on the machine uses Bazel. Users upgrading from v1.0.0 may also have `~/.cache/bazelisk` created by the old Bazelisk launcher.

```bash
~/.rattlebench-tools/bazel/9.3.1/bazel shutdown || true
rm -rf ~/.rattlebench-tools ~/rattle-isolated
# Optional (shared Bazel cache; only remove if no other Bazel project uses it):
# rm -rf ~/.cache/bazel ~/.cache/bazelisk
# Remove ~/.cargo and ~/.rustup only if installed exclusively for RattleBench
```

## 2. Run the Benchmark Suite

Local runs stage builds in a unique run-owned temporary directory (never deleting pre-existing folders), write outputs to `runs/local_<UTC_timestamp>/` via atomic promotion after analysis succeeds, and refuse to write inside protected repository trees (`results/`, `archive/`, `validation/`, `compile_latency/`, `charts/`, `workloads/`, `extras/`, `scripts/`, `tests/`).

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
