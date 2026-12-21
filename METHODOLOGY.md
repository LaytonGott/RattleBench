# Methodology

RattleBench measures Anthropic's Rattle (`3237c1496`) against Rust (`rustc 1.100.1`), C++ (`g++ 15.2.0`), and Go (`go1.27.5`) on x86-64-v3 Linux (WSL2). Known deviations from strict parity (floating-point contraction, math libraries, overflow semantics, linking, caching, and allocator behavior) are documented below.

## 1. Compiler Flags and Target ISA

Rattle's backend defaults to `--processor x86-64-v3` (AVX2, FMA, BMI1, BMI2, POPCNT). All toolchains target `x86-64-v3` at release optimization:

| Variant | Command | Notes |
|---|---|---|
| `cpp` | `g++ -std=c++20 -O3 -DNDEBUG -march=x86-64-v3` | Default `-ffp-contract=fast` (FMA enabled) |
| `cpp_nofma` | `g++ -std=c++20 -O3 -DNDEBUG -march=x86-64-v3 -ffp-contract=off` | Non-contracted FP (`01_matmul`, `02_raytracer`) |
| `cpp_static` | `g++ -std=c++20 -O3 -DNDEBUG -march=x86-64-v3 -static` | Static binary-size reference (`01_matmul`) |
| `rust` | `rustc --edition 2024 -C opt-level=3 -C target-cpu=x86-64-v3 -C debug-assertions=no` | Dynamic glibc; wraps integer overflow |
| `rust_oc` | `rustc ... -C overflow-checks=on` | Checks integer overflow like Rattle `.rs` |
| `go` | `GOAMD64=v3 go build` | Static linking; `sched_setaffinity(0)` constrains Go to 1 vCPU (`GOMAXPROCS` not explicitly set or logged) |
| `rattle_o3` | `rattle build --unproved -O3 --no-debug-assertions <crate>` | Static-PIE; prebuilt O3 stdlib `.rts`/`.rto` |
| `rattle_o3_wp` | `rattle build --unproved -O3 --whole-program --no-debug-assertions <crate>` | Whole-program O3 (no LTO added to Rust) |

No PGO or manual SIMD intrinsics are used.

## 2. Source Parity, Floating-Point Contraction, and Math Libraries

- Rattle and Rust compile the same `main.rs` file for every workload via Rattle's Rust dialect. C++ and Go are line-for-line algorithmic ports using the same SplitMix64 seeds, constants, data layouts, and loop orders.
- Floating-point contraction differs by toolchain (verified via `objdump`):
  - On `01_matmul`, `cpp` emits FMA (`vfmadd`); `cpp_nofma`, `rust`, and `rattle_o3` emit 0 FMA instructions.
  - On `02_raytracer`, recorded disassembly ([`validation/fma_audit.json`](validation/fma_audit.json), produced by [`scripts/audit_fma.py`](scripts/audit_fma.py)) counts 106 FMA instructions in `cpp`, 166 in `rattle_o3` (157 under `--whole-program`, including 23 in `trace_ray` and 72 in `any_power`), and 83 in `go`; the `rustc` and `cpp_nofma` binaries contain 0 FMAs (shared `libm` is not audited). These are static instruction counts; the audit does not show which sites execute. (An earlier version of this document called `tan` and `exp_far` uncalled helpers. A follow-up breakpoint count, not included in this release, found that both execute.) Rattle's raw `f64` `LINEAR_SUM` equals `rustc`'s (`381540.879313976737`). That sum of about one million values cannot detect small per-pixel differences, so it does not show that the full `f64` framebuffers are identical; a follow-up bitwise hash of the full framebuffer, also not included in this release, found that they differ. Speed attribution among FMA, statically linked `powf`, and other backend differences was not established by the archived data; the 5-workload geometric mean excluding `02_raytracer` is reported as one of six leave-one-out sensitivity checks ([SENSITIVITY.md](SENSITIVITY.md)).
- Transcendental math libraries differ: C++ and Rust call glibc's dynamic `pow@GLIBC_2.29`; Go calls `math.Pow`; Rattle statically links `core::num::elementary::power::any_power`.
- Standard library separation: core workloads (`01` to `06`) use self-contained algorithms. Three `extras/` workloads measure standard library behavior (reference session medians):
  - `extra_hashmap_stdlib` (default hashers and layouts): Rattle (`FoldState`, unseeded) `39.37 ms` (`121.9 Mops/s`), Rust (`RandomState`, SipHash-1-3) `100.41 ms` (`47.8 Mops/s`), Go `map` `125.71 ms` (`38.2 Mops/s`), C++ `std::unordered_map` `201.10 ms` (`23.9 Mops/s`).
  - `extra_hashmap_siphash` (`RandomState` SipHash-1-3 on both): Rust `98.82 ms` (`48.6 Mops/s`), Rattle `124.22 ms` (`38.6 Mops/s`; ratio `1.257x [1.169, 1.308]`). Using `RandomState` (SipHash-1-3) on both reversed the ranking relative to default `HashMap`; table layout and runtime differences remain.
  - `extra_sort_stdlib` (50% random, 25% nearly sorted, 25% 8-bit duplicates): Rust `34.15 ms` (`87.9 Melem/s`), Rattle `34.82 ms` (`86.1 Melem/s`, `+2.0%`; port of Rust's `core/src/slice/sort/unstable.rt`), C++ `std::sort` `115.02 ms` (`26.1 Melem/s`), Go `slices.Sort` `137.75 ms` (`21.8 Melem/s`). On identical self-contained introsort (`03_intsort`), all four sit within `2.4%`.

## 3. Verification and Overflow Semantics

- All core Rattle builds use `--unproved`, skipping AnTT proof checking to measure backend execution speed only. `--unproved` provides no formal verification guarantees.
- Rattle's `.rs` dialect checks integer overflow, shift bounds, division by zero, and slice bounds even with `--no-debug-assertions` (verified: `255u8 + 1` panics with `"attempt to add with overflow"`). Release `rustc` wraps on integer overflow. The `rust_oc` (`-C overflow-checks=on`) variant measures the cost of enabling overflow checks in `rustc`.
- Verified plain-Rattle (`.rt`) code was not measured.

## 4. Timing, CPU Pinning, Memory, and Statistics

- All builds and benchmark runs execute inside a unique run-owned staging directory (`mkdtemp`, never deleting pre-existing directories). Benchmark runs (not builds) are pinned to a single CPU via `sched_setaffinity(cpu)` inside a C wrapper (`scripts/measure_rss.c`; static linkage when available, otherwise dynamic, recorded in `env.json`).
- Per-run metrics: monotonic `internal_ns` (compute kernel only), external `wall_ns`, `peak_rss_kb` (`ru_maxrss`), `user_s`, `sys_s`, `minflt`, and `majflt`.
- `ru_maxrss` retains the wrapper's pre-exec high-water mark. The reference value `rss_floor_kb = 1,344 KiB` is the RSS of dynamically linked `/bin/true` under `measure_rss --cpu 0`. Statically linked Rattle binaries can measure below `/bin/true` (`0.94 MiB` on `02_raytracer`). Values below `2 * rss_floor_kb` are flagged (`rss_near_floor = true`). Peak RSS across the core suite (reference session, `ru_maxrss / 1024`):
  - `01_matmul`: C++ `22.12 MiB`, Rattle `18.38 MiB`, Rust `20.44 MiB`, Go `20.44 MiB`.
  - `02_raytracer`: C++ `4.50 MiB`, Rattle `0.94 MiB*`, Rust `3.56 MiB`, Go `2.44 MiB*`.
  - `03_intsort`: C++ `26.62 MiB`, Rattle `22.88 MiB`, Rust `24.94 MiB`, Go `24.94 MiB`.
  - `04_hashmap`: C++ `84.99 MiB`, Rattle `97.69 MiB`, Rust `83.78 MiB`, Go `99.94 MiB`.
  - `05_textproc`: C++ `40.12 MiB`, Rattle `36.38 MiB`, Rust `38.44 MiB`, Go `38.25 MiB`.
  - `06_imageproc`: C++ `19.69 MiB`, Rattle `16.12 MiB`, Rust `18.19 MiB`, Go `18.19 MiB`.
  - On the four non-growth workloads, Rattle's peak RSS is exactly `2,112 KiB` lower than Rust's (consistent with not mapping dynamic glibc, though no static-Rust control was run). On `04_hashmap`, Rattle uses `16.6%` more RSS than Rust.
- Each `(workload, variant)` executes 3 warmups (recorded as `phase=warmup` and excluded from timing estimates) followed by 15 measured repetitions in freshly shuffled round-robin order per repetition, seeded with `seed + zlib.crc32(workload)`.
- Statistics: median, 95% bootstrap CI of the median (2,000 resamples), IQR, MAD, min/max, CV%, and paired bootstrap 95% CIs for per-workload ratios and both 6-workload and 5-workload (excluding `02_raytracer`) geometric means. Per-workload ratio intervals pair numerator and denominator by interleaved repetition index. For aggregate geometric means, `analyze.py` uses a workload-stratified paired bootstrap (resampling repetition indices independently within each workload while preserving `(numerator, denominator)` pairing). Previous shared-index bootstrap summaries are archived under `archive/shared_index_bootstrap/`. A 3-repetition block-resampling sensitivity check on `session_a` and `session_b` (5 blocks of 3 reps per workload) changed core-6 geomean CI widths by at most `0.0074` with zero `1.000`-crossing changes. Within-session bootstrap CIs reflect only repetition-to-repetition noise inside one run and do not capture cross-session drift; see [`validation/README.md`](validation/README.md).

## 5. Correctness Checks

Warmups are recorded (`phase=warmup`) and excluded from timing estimates. For the archived sessions:
- Repeated checksums were checked across every warmup and measured repetition (`all_reps_consistent` in `validation.json`).
- `01_matmul`: detailed `TRACE` and `FROB_SQ` comparison (`rel_err < 1e-11` vs. `cpp_nofma`) was recorded on the last measured repetition in archived sessions.
- `02_raytracer` and `06_imageproc`: RGB pixel diffs (`max_abs_diff = 0`) were checked on separate renders in `results/` (`session_a` and `session_b` contain checksums without pixel dumps).

In the current runner (`run_benchmarks.py` and `validation/scripts/run_validation_session.py`), checks use explicit exceptions active under `python -O` and stop execution before analysis on any failure:
- `01_matmul` (enforced): `TRACE` and `FROB_SQ` checked on every warmup and measured repetition (`rel_err < 1e-11` vs. `cpp_nofma`).
- `02_raytracer` (enforced vs. diagnostic): exact ray count and 8-bit RGB checksum are enforced in both runners; pixel-by-pixel PPM diff (`max_abs_diff = 0`) is enforced in the main runner (`run_benchmarks.py`), whereas validation sessions (`run_validation_session.py`) verify checksums without pixel dumps. Raw `f64` `LINEAR_SUM` is a diagnostic metric (measured max relative diff vs. `cpp_nofma`: `6.102377e-16`, approx. `6.1e-16`).
- `03_intsort` and `extra_sort_stdlib` (enforced): `SORTED_OK=1` and `CHECKSUM` ending in `:1` are required explicitly on every warmup and measured run, in addition to cross-variant checksum equality.
- `04_hashmap`: final table length and order-independent wrapping sum over lookup and delete hits.
- `05_textproc`: token count, unique word count, and FNV-1a of the top-10 frequency entries.
- `06_imageproc`: edge magnitude sum and full FNV-1a checksum are enforced in both runners; exact pixel-by-pixel PPM diff across all built variants is enforced in the main runner (`run_benchmarks.py`), whereas validation sessions verify checksums without pixel dumps.

## 6. Build Time, Binary Size, and Allocator Behavior

- Build times reflect 5 rebuilds of each single-file workload against prebuilt or cached standard libraries. Rattle's one-time Bazel stdlib build took ~29 s with `--define checked=take`. Go reps 1 through 4 hit Go's build cache. C++ times (0.68 to 0.91 s) are dominated by header parsing. Rattle `--unproved` omits proof checking.
- Binary sizes use stripped ELF executables (`stripped_bytes / 1024` in KiB; unstripped Rust binaries include ~`4.5 MiB` of debug symbols). Linking modes differ (`cpp` and `rust` dynamic glibc; `go` and `rattle` static; `cpp_static` included for reference). On `01_matmul`, stripped sizes are `14.2 KiB` (C++ dynamic), `154.4 KiB` (Rattle static-PIE), `359.5 KiB` (Rust dynamic), `798.5 KiB` (C++ `-static`), and `1,491.9 KiB` (Go static).
- Note on `rust_oc` (`06_imageproc`): adding `-C overflow-checks=on` to Rust adds `2.1%` (`111.99 ms` vs. `109.65 ms`). Rattle's own overflow, bounds, division, and stack-limit checks were not isolated, so the remaining ~`11%` difference vs. Rust cannot be attributed solely to code generation.
- Rust and Rattle `vec![0; n]` may defer zero-page faulting into the timed region, whereas C++ `std::vector(n, 0.0)` eagerly memsets before `t0` (`minflt` recorded per run). `04_hashmap` grows from 16 slots to ~2M slots inside the timer, mixing map code and allocator behavior.

## 7. Limitations

1. WSL2 hides `cpufreq` governors, PMU counters (`perf`), and physical P/E-core placement, and exposes a uniform virtual 12-core x 2-thread topology instead of the i9-12900K's 8P+8E layout; `sched_setaffinity(0)` pins guest vCPU migration only, and vCPU 0 also services guest interrupts.
2. Core workloads are single-threaded. `GOMAXPROCS` was not set explicitly in the runner; `sched_setaffinity(0)` constrains Go to 1 vCPU, though Go's effective `GOMAXPROCS` value was not logged directly.
3. Rattle commit `3237c1496` is an unaudited research preview; prebuilt binaries are unofficial (see [REPRODUCIBILITY.md](REPRODUCIBILITY.md)).
4. Development, analysis, and audit workflows used AI assistance; all measurements come from executed binaries preserved in `results/raw/`.
