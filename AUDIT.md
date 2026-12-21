# Technical Audit Log

This document records the methodology, correctness, and statistical findings identified during adversarial review of RattleBench and how each was resolved in the reference dataset.

## Findings and Resolutions

| ID | Severity | Finding | Resolution |
|---|---|---|---|
| H1 | High | `02_raytracer` FMA and `pow` asymmetry: recorded disassembly (`validation/fma_audit.json`) counts 166 whole-binary FMAs in Rattle (157 under `--whole-program`, including 23 in `trace_ray` and 72 in `any_power`; static counts, and a later check found that the sites in `tan` and `exp_far` execute, so they are not uncalled helpers as first stated), 106 in `cpp`, 83 in `go`, and 0 in `rustc`/`cpp_nofma`. An 8-bit RGB checksum cannot detect `f64` differences. | Disclosed FMA counts and `libm` differences in `METHODOLOGY.md` and `README.md`, recorded `scripts/audit_fma.py` and `validation/fma_audit.json` (correcting earlier `105`/`82` manual counts), added raw `f64` `LINEAR_SUM` to `02_raytracer` (`results/raw/validation.json`), and added a 5-workload geometric mean excluding `02_raytracer`. |
| H2 | High | `extra_hashmap_stdlib` uses different default hashers (Rattle unseeded `FoldState` vs. Rust keyed SipHash-1-3 `RandomState`), and the initial SipHash follow-up was not wired into `run_benchmarks.py`. | Added `extra_hashmap_siphash` directly to `EXTRA_WORKLOADS` in `run_benchmarks.py` so results are recorded in `results/raw/runs.csv` and `results/summary.json`. With SipHash-1-3 on both, Rust runs in 98.82 ms and Rattle in 124.22 ms (1.257x [1.169, 1.308]); using `RandomState` on both reversed the ranking, though table layout and runtime differences remain. |
| M1 | Medium | Running `measure_rss` via `taskset` inherited `taskset`'s 1,920 KiB RSS floor. On non-growth workloads, the RSS gap between Rattle and Rust is a constant 2,112 KiB baseline. | Moved `sched_setaffinity(0)` into statically linked `scripts/measure_rss.c` and dropped `taskset`. Recorded `/bin/true` RSS (1,344 KiB) as `rss_floor_kb` and flagged values under twice that reference. Noted no static-Rust control was run. |
| M2 | Medium | An earlier `runs.csv` used Python `os.wait4` while a later runner hardcoded `user_s`/`sys_s` to `0.0`. | Updated `measure_rss.c` to print `RB_USER_S`, `RB_SYS_S`, `RB_MINFLT`, `RB_MAJFLT`, `RB_WALL_NS`, and `RB_PEAK_RSS_KB`, deleted the ad-hoc RSS script, and re-ran the full suite. |
| M3 | Medium | Rattle `.rs` panics on integer overflow even with `--no-debug-assertions`, whereas release `rustc` wraps. Speculative claims that proved `.rt` code would be faster were unsupported. | Added `rust_oc` (`-C overflow-checks=on`). It adds +0.6% geomean (+2.1% on `06_imageproc`, +2.0% on `03_intsort`). Because Rattle's own checks, stack-limit checks, and runtime were not isolated on `06_imageproc`, the remaining ~11% difference is not attributed exclusively to codegen. Removed the proved-`.rt` speed claim. |
| M4 | Medium | Point ratios lacked confidence intervals. | Added paired bootstrap 95% CIs (2,000 resamples over interleaved repetition indices) in `analyze.py` for every ratio and for both 6- and 5-workload geometric means. |
| M5 | Medium | Lazy zero-page faulting (`vec![0; n]`) differs from C++ eager memset, and `04_hashmap` allocates inside the timed region. | Disclosed in `METHODOLOGY.md` and recorded `minflt` per run in `results/raw/runs.csv`. |
| L1 to L7 | Low | Go build-cache reuse on reps 1 to 4; salted `hash(wname)` seed; last-rep-only validation; pixel diff omitted `rattle_o3_wp` and `cpp_nofma`; WSL2 vCPU 0 and `GOMAXPROCS=1` limits; Bazel 9.3.1 vs. Bazelisk 9.4.0 mismatch; hostname/path leaks; Rattle `sort_unstable` origin. | Switched seeding to `zlib.crc32`, validated every warmup and measured repetition, pixel-diffed all built variants, redacted hostname and local paths, clarified Bazel 9.3.1 vs. Bazelisk 9.4.0, documented Go cache/GC and Rattle's `unstable.rt` port of Rust's sort. |

## Verification Summary

All items above were re-verified against `results/summary.json`, `results/raw/runs.csv` (864 rows), `results/raw/validation.json`, build logs, and `objdump` output.

Additional release checks added after the audit:

- Local `run_benchmarks.py` runs default to `runs/local_<UTC_timestamp>/` and refuse to write inside `results/`, `archive/`, or `validation/` (explicit staging directories and diagnostic `--out-json` paths are guarded identically).
- `analyze.py` supports read-only `--check` and refuses to overwrite `results/` without `--update-reference`.
- `tests/test_suite.py` covers percentiles, paired bootstrap CIs, exact/FP/PPM validation (including deliberately corrupted fixtures), raw-to-summary integrity, and overwrite guards.
- `.github/workflows/ci.yml` runs the regression tests and `analyze.py --check` on pushes and pull requests.
- Three-session replication (`validation/`): added two gated sessions (`session_a` seed `20261220`, `session_b` seed `20261221`) with sanitized 1 Hz Windows/WSL2 telemetry, confirmed 49/49 compiled binaries have zero machine-code logic differences vs. the reference build directory (14 byte-identical; 15 Rattle and 8 Go have byte-identical `.text` with embedded build-path differences only; 12 Rust show only constant-offset RIP-relative `.rodata` shifts), promoted workload-stratified paired bootstrap to the canonical geomean CI method in `analyze.py` (archived previous outputs in `archive/shared_index_bootstrap/`), and ran a 3-rep block-resampling sensitivity analysis (max core-6 geomean width diff `0.0074`, zero crossing changes).
- Visualization pipeline: retired the 6 legacy Matplotlib figures (`charts/01..06*.{png,svg}`) and `visualize.py`; promoted `charts/performance_index.{png,svg}` rendered directly from full-precision canonical `results/summary.json` fields via `scripts/render_hero.py` and tracked SVG marks in `scripts/logos/`.

## Claims Requiring Qualification

- `02_raytracer` Rattle vs. Rust: FMA instructions and `pow` libraries differ, yet Rattle's raw `f64` `LINEAR_SUM` equals `rustc`'s (`381540.879313976737`). The sum does not detect small per-pixel differences, and a follow-up bitwise hash of the full `f64` framebuffer (not included in this release) found that the framebuffers differ. Speed attribution among FMA, `powf`, and other backend differences was not established; a follow-up experiment that removed `pow` calls also changed the image's gamma curve and output, so it cannot isolate the math library's cost.
- `extra_hashmap_stdlib`: Strongly confounded by hasher choice (`FoldState` unseeded vs. SipHash-1-3), along with table layout and runtime differences. With `RandomState` (SipHash-1-3) on both, Rust runs in 98.82 ms and Rattle in 124.22 ms (1.257x [1.169, 1.308]).
- `06_imageproc` (+13.3% vs. Rust): Rust `-C overflow-checks=on` adds +2.1%, but Rattle's own checks, stack-limit checks, and runtime behavior were not isolated; the remaining ~11% difference is not attributed exclusively to codegen.
- Peak RSS: Rattle is 2,112 KiB lower than Rust on the four non-growth workloads (consistent with a smaller runtime/library baseline; no static-Rust control was run) and 16.6% higher on `04_hashmap`. The 1,344 KiB `rss_floor_kb` value is dynamic `/bin/true`'s RSS; Rattle's `02_raytracer` RSS (0.94 MiB) is below it.
- Go comparison: `GOMAXPROCS` was not set explicitly in the runner; `sched_setaffinity(0)` constrains Go to 1 vCPU (effective `GOMAXPROCS` was not logged directly). Rattle is faster on 4 of 6 core workloads and within 1.3% on `03_intsort` and `04_hashmap` (below the ~3% within-session noise threshold).
- Verified `.rt` performance: Not measured.

## Remaining Items

- Dedicated bare-metal Linux validation remains recommended for resolving sub-2% differences and absolute timings on memory-sensitive workloads (`01_matmul`, HashMap).
