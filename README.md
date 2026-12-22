# RattleBench

RattleBench compares execution time, memory usage, stripped binary size, and single-file build latency across Anthropic's [Rattle](https://github.com/anthropics/rattle) (`3237c1496`), Rust (`1.100.1`), C++ (`g++ 15.2.0`), and Go (`1.27.5`) on x86-64-v3 Linux.

![Rattle vs. Rust, C++, and Go execution speed index (Reference session, Rust = 100)](charts/performance_index.png)

## Key Findings

1. **Core runtime close to Rust on these workloads:** Across six self-contained workloads, Rattle (`-O3`, `--unproved`) achieved a geometric mean runtime ratio of `1.008x` vs. Rust (index `99.2`, stratified paired 95% CI `[98.1, 100.2]`). The six-workload geometric mean was within 1% of Rust's in each of three sessions (`1.0076`, `0.9991`, `0.9960`). These intervals describe run-to-run variation within each session on one machine; they do not establish equivalent performance on other machines or programs. The result depends on the workload set: leaving out one workload at a time moves Rattle's reference index between `97.57` (without `02_raytracer`) and `101.60` (without `06_imageproc`). All six leave-one-out results for every variant and session are in [SENSITIVITY.md](SENSITIVITY.md).
2. **Smaller static binaries and faster single-file rebuilds:** Rattle static-PIE binaries range from `154.4` to `247.0 KiB` stripped (vs. `359.5 KiB` dynamic Rust and `1,491.9 KiB` static Go on `01_matmul`). With prebuilt standard libraries, the median optimized build time of one single-file workload (median across the six core workloads of each workload's median) was `108.6 ms` for Rattle (`rattle_o3`) vs. `222.6 ms` for Rust and `830.4 ms` for C++.
3. **Container results depend on standard library defaults:** Rattle's default `HashMap` ran in `39.37 ms` vs. `100.41 ms` for Rust; Rattle defaults to unseeded `FoldState` whereas Rust defaults to keyed SipHash-1-3 (`RandomState`). With `RandomState` (SipHash-1-3) on both, the ranking reversed (`124.22 ms` vs. `98.82 ms`; ratio `1.257x [1.169, 1.308]`). Changing the hasher can also change table behavior, key distribution across buckets and generated code, so the size of the hasher's own contribution was not isolated.

## Scope

- All Rattle builds use `--unproved` in the Rust dialect (`.rs`), skipping AnTT proof checking and providing no formal verification guarantees. Verified plain-Rattle (`.rt`) code was not measured.
- Rattle and Rust compile the same unmodified `main.rs` per workload. In `.rs` files, Rattle checks integer overflow even with `--no-debug-assertions`, whereas release `rustc` wraps.
- Rattle binaries are unofficial builds from [`suryarajendhran/rattle-builds`](https://github.com/suryarajendhran/rattle-builds/releases/tag/rattle-3237c1496) without GitHub/SLSA attestations; they are described by the builder as unmodified and reproducible, and have not been independently verified by RattleBench. Upstream Rattle is an unaudited research preview. See [SECURITY.md](SECURITY.md) for the trust model and reporting policy.
- Runs executed inside WSL2 (Ubuntu 26.04 LTS) on an Intel Core i9-12900K (~`19 GiB` visible to WSL2), pinned to vCPU 0 via `sched_setaffinity(0)`. `GOMAXPROCS` was not set explicitly in the runner; single-vCPU affinity constrains Go to one vCPU, though Go's effective `GOMAXPROCS` value was not logged directly. WSL2 hides `cpufreq` governors, PMU counters, and physical P/E-core placement.
- Default linking differs: C++ and Rust link dynamically against glibc; Go and Rattle link statically.

## Reference Results (`results/`)

Six single-threaded workloads use identical algorithms, deterministic SplitMix64 inputs, 3 warmups (recorded in `raw/runs.csv` and excluded from timing estimates), and 15 shuffled interleaved repetitions per variant. Full compiler flags and commands are in [METHODOLOGY.md](METHODOLOGY.md) and [`results/raw/env.json`](results/raw/env.json).

| Workload | C++ | Rattle | Rust | Go | Rattle vs. Rust [95% CI] | Validation |
|---|---:|---:|---:|---:|---:|---|
| `01_matmul` (896x896 `f64`) | 86.00 ms | 115.66 ms | 113.16 ms | 233.18 ms | 1.022x [0.989, 1.040] | FP (`cpp` FMA ~3.7e-16) |
| `02_raytracer` (640x360, 4 spp) | 167.38 ms | 174.63 ms | 188.67 ms | 299.58 ms | 0.926x [0.918, 0.941] | RGB diff 0; `f64` ~6.1e-16 |
| `03_intsort` (3M `u64` introsort) | 125.57 ms | 126.49 ms | 124.35 ms | 127.35 ms | 1.017x [1.010, 1.030] | Bit-exact FNV-1a |
| `04_hashmap` (4.8M ops, open-addr) | 99.56 ms | 102.98 ms | 102.75 ms | 104.28 ms | 1.002x [0.959, 1.045] | Bit-exact checksum |
| `05_textproc` (36 MiB corpus) | 90.86 ms | 92.46 ms | 96.56 ms | 111.82 ms | 0.958x [0.937, 0.986] | Bit-exact top-10 |
| `06_imageproc` (1024x1024, 6 passes) | 105.91 ms | 124.28 ms | 109.65 ms | 163.26 ms | 1.133x [1.121, 1.150] | Bit-exact (RGB diff 0) |
| Geomean vs. Rust (all 6) | 0.918x | 1.008x | 1.000x | 1.343x | [0.9978, 1.0190] | 6/6 pass |
| Sensitivity: geomean excl. `02_raytracer` | 0.925x | 1.025x | 1.000x | 1.299x | [1.0125, 1.0374] | One of six leave-one-out checks ([SENSITIVITY.md](SENSITIVITY.md)) |

## Quickstart

Verify the bundled reference data (cross-platform; requires only the Python 3 standard library; use `python` instead of `python3` on Windows if `python3` is not aliased). These checks run offline and do not modify tracked files. `--check` verifies internal derivation and raw checksum agreement; it does not cryptographically authenticate original hardware timings.

```bash
python3 -m unittest discover -s tests -v
python3 -O -m unittest discover -s tests -v
python3 analyze.py --check
python3 analyze.py --results-dir validation/session_a --check
python3 analyze.py --results-dir validation/session_b --check
python3 validation/scripts/analyze_validation.py --check
python3 scripts/loo_sensitivity.py --check
python3 -m unittest discover -s compile_latency/scripts -p 'test_*.py' -v
python3 -O -m unittest discover -s compile_latency/scripts -p 'test_*.py' -v
python3 compile_latency/scripts/analyze_p1.py --check
```

Shell syntax checks (Bash only; Linux, WSL2, macOS, or Git Bash):

```bash
bash -n scripts/setup_wsl.sh
bash -n scripts/collect_env.sh
```

Regenerate the chart (this overwrites tracked files in `charts/`, so it is not a verification step):

```bash
python3 scripts/render_hero.py --svg-only   # rewrites charts/performance_index.svg
python3 scripts/render_hero.py              # also rewrites charts/performance_index.png with a headless Chromium or Edge, if one is found
```

On this release, `--svg-only` reproduces the committed SVG byte for byte; `git diff charts/` should then be empty. The PNG depends on the installed browser and system fonts (no external web requests) and is not checked.

Run a new local benchmark (Linux/WSL2, x86-64-v3):

> **Security warning:** `scripts/setup_wsl.sh` downloads and runs third-party software, including (only when you opt in) an unofficial Rattle compiler that RattleBench has not independently verified. It keeps Rattle in a separate directory (not a security sandbox) with your full user-account access. Use a disposable VM without credentials or personal files. You do not need this step to check the published results.

Choose **exactly one** installation option below (interactive confirmation is required by default).

Option A: build Rattle from source (pinned official toolchains + pinned `anthropics/rattle` checkout; 4 to 6 hours on 12 cores, 32 GiB RAM; see [REPRODUCIBILITY.md](REPRODUCIBILITY.md) for prerequisites and toolchain details):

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

Option B: explicit opt-in to unofficial prebuilt Rattle binaries (see [SECURITY.md](SECURITY.md)):

```bash
bash scripts/setup_wsl.sh --allow-unofficial-rattle-binaries
python3 run_benchmarks.py --reps 15 --warmups 3 --compile-reps 5 --cpu 0
# Replace <printed_output_dir> with the runs/local_<UTC_timestamp> path printed above:
python3 analyze.py --results-dir <printed_output_dir> --check
```

For intentional unattended or non-interactive runs after reviewing the security notice, append `--yes` to the `bash scripts/setup_wsl.sh` command in your chosen option.

Custom toolchain locations can be supplied via `RATTLEBENCH_TOOLS_DIR` and `--rattle-root` (tested end-to-end in WSL2; see [REPRODUCIBILITY.md](REPRODUCIBILITY.md) for the distinction between custom-toolchain smoke verification and clean-machine `setup_wsl.sh` installation). Local benchmark runs stage builds in a unique temporary directory, write outputs to `runs/local_<UTC_timestamp>/`, and refuse to write inside `results/`, `archive/`, or `validation/`.

## Visual Examples

Direct binary outputs rendered by Rattle `-O3` (`max_abs_diff = 0` across all variants for 8-bit RGB pixels):

| `02_raytracer` output (640x360, 4 spp) | `06_imageproc` input (1024x1024) | `06_imageproc` output (6 passes) |
|---|---|---|
| ![Rattle raytracer render](results/images/raytracer_rattle.png) | ![Image processing input](results/images/imageproc_input.png) | ![Rattle image processing output](results/images/imageproc_output.png) |

## Three-Session Validation

The original reference run (`results/`) remains the primary dataset. Two additional sessions under live host load (`validation/`) test repeatability across distinct interleaving seeds with continuous Windows and WSL2 telemetry:

| Metric (ratio vs. Rust) | Reference (seed `20261219`) | Session A (seed `20261220`) | Session B (seed `20261221`) | Cross-Session Span |
|---|---:|---:|---:|---:|
| Core 6 geomean, `cpp` | 0.9183 [0.9083, 0.9282] | 0.9396 [0.9252, 0.9467] | 0.9279 [0.9201, 0.9404] | 0.0213 (2.32%) |
| Core 6 geomean, `rattle_o3` | 1.0076 [0.9978, 1.0190] | 0.9991 [0.9919, 1.0060] | 0.9960 [0.9856, 1.0034] | 0.0117 (1.16%) |
| Core 6 geomean, `rattle_o3_wp` | 0.9963 [0.9839, 1.0105] | 0.9893 [0.9823, 0.9991] | 0.9943 [0.9850, 1.0009] | 0.0070 (0.70%) |
| Core 6 geomean, `go` | 1.3429 [1.3248, 1.3595] | 1.3622 [1.3527, 1.3691] | 1.3713 [1.3561, 1.3810] | 0.0285 (2.12%) |
| Sensitivity: core 5 excl. `02_raytracer`, `rattle_o3` | 1.0249 [1.0125, 1.0374] | 1.0112 [1.0029, 1.0205] | 1.0101 [0.9969, 1.0180] | 0.0148 (1.44%) |

Bracketed ranges are within-session workload-stratified paired bootstrap 95% CIs (distinct from the cross-session span). Memory-sensitive workloads (`01_matmul`, `04_hashmap`, `extra_hashmap_stdlib`, `extra_hashmap_siphash`) shifted substantially in absolute runtime across sessions (`6.6%` to `40.9%` of the reference-session median). In the archived runs, warmups were recorded and excluded from timing estimates; repeated checksums were checked across all warmups and measured runs, detailed floating-point metrics on `01_matmul` were checked on the last measured repetition, and pixel diffs were checked on separate reference renders (`session_a` and `session_b` store checksums without pixel dumps). See [`validation/README.md`](validation/README.md) for telemetry, binary ELF comparisons, block-resampling sensitivity checks, and per-workload spans.

## Documentation & Data

- [METHODOLOGY.md](METHODOLOGY.md): Compiler flags, FMA disassembly audit, stdlib extras, peak RSS table, bootstrap method, and limitations.
- [HARDWARE.md](HARDWARE.md): Host/WSL2 specifications and toolchain provenance.
- [REPRODUCIBILITY.md](REPRODUCIBILITY.md): Setup, SHA-256 checksums, smoke mode, and verification commands.
- [AUDIT.md](AUDIT.md): Technical review findings and resolutions.
- [CONTRIBUTING.md](CONTRIBUTING.md): Fairness rules, contributor security, and submission requirements.
- [SECURITY.md](SECURITY.md): Private vulnerability reporting, supply-chain trust model, and provenance limitations.
- [SENSITIVITY.md](SENSITIVITY.md): Leave-one-workload-out geometric means for every core variant in all three sessions.
- [validation/README.md](validation/README.md): Three-session replication, binary comparison, and FMA audit artifact ([`validation/fma_audit.json`](validation/fma_audit.json)).
- [compile_latency/README.md](compile_latency/README.md): Separate P1 compile-latency and incremental-build study (Rust vs Rattle `--unproved`; results in [`compile_latency/ANALYSIS.md`](compile_latency/ANALYSIS.md)).
- Raw data: [`results/raw/`](results/raw/), [`results/summary.json`](results/summary.json), [`results/summary.csv`](results/summary.csv), and archived pre-stratified summaries in [`archive/shared_index_bootstrap/`](archive/shared_index_bootstrap/).

## Acknowledgments

Parts of this benchmark suite, its analysis scripts, documentation, and technical audit passes were developed with AI assistance. All benchmark measurements were executed on the documented hardware, validated against deterministic outputs, and preserved verbatim in [`results/raw/`](results/raw/). Language and organization SVG marks in [`scripts/logos/`](scripts/logos/README.md) remain the trademarks of their respective owners; Anthropic's mark is used under Rattle because no separate official Rattle logo exists.

## License

Benchmark code and documentation are licensed under the [MIT License](LICENSE).
