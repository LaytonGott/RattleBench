# P1 Compile-Latency Study (Rust vs Rattle)

This directory contains the sanitized data, deterministic source generator, benchmark harness, preregistration, telemetry logs, and metadata-driven analysis for the P1 compile-latency study comparing Rattle (`--unproved`, Rust dialect) against `rustc` and `cargo` (`1.100.1`).

The original runtime benchmark study in the repository root (`results/`, `validation/`, `workloads/`, `extras/`, `charts/`) is separate and unchanged.

## Objectives Tested

From the upstream Rattle README, quoted in [PREREG.md](PREREG.md):

- O1: "Rattle aims for 10x faster debug builds than Rust"
- O2: "... less than 100ms from an edit to a binary in incremental mode"

Each `(size, layout, cores)` configuration is evaluated separately. Configurations are not pooled into a single pass/fail verdict.

## Directory Layout

| Path | Description |
|---|---|
| `PREREG.md` | Frozen preregistration written prior to the official run. |
| `AMENDMENTS.md` | Historical pre-run harness audit and hardening record (CPU-spec parsing, atomic locking, timing boundaries, stderr draining). |
| `raw/results.csv` | All 2,496 observations (2,080 measured, 416 warmup; 208/208 configurations complete; 0 failed checks). |
| `raw/env_meta.json` | Sanitized run metadata (toolchain versions, CPU mapping, modes, timing boundaries, resource-accounting notes). |
| `raw/summary.json` | Per-configuration medians written by `run_p1.py`. |
| `telemetry/` | Continuous Windows and WSL2 telemetry CSVs (`baseline_*`, `run_*`) and `baseline_summary.json`. |
| `logs/` | Sanitized `preflight.json` and `run_p1_official.log`. |
| `scripts/gen_source.py` | Deterministic stdlib-only generator emitting matched single-crate `.rs` projects. |
| `scripts/run_p1.py` | Interleaved runner with atomic `O_CREAT | O_EXCL` locking, staged output promotion, and checksum gates. |
| `scripts/analyze_p1.py` | Metadata-driven analyzer reading `raw/`, supporting read-only `--check`. |
| `scripts/test_run_p1.py` | Unit and integration tests for `run_p1.py` (CPU-spec parsing, locking, collisions, stderr draining, timing boundaries). |
| `scripts/test_analyze_p1.py` | Unit tests for `analyze_p1.py` (strict overlap vs padded proximity, paired resampling, metadata validation, `--check` protection). |
| `results_with_telemetry.csv` | Generated annotated dataset joining `raw/results.csv` with Windows and WSL2 telemetry. |
| `analysis.json` | Generated structured results, threshold summaries, and sensitivity tables. |
| `ANALYSIS.md` | Generated human-readable report. |

## Verification (Read-Only)

These checks read committed files and run tests in temporary directories without modifying the repository:

```bash
python3 compile_latency/scripts/analyze_p1.py --check
python3 -m unittest discover -s compile_latency/scripts -p 'test_*.py' -v
python3 -O -m unittest discover -s compile_latency/scripts -p 'test_*.py' -v
```

To regenerate analysis outputs into a separate directory without altering reference files:

```bash
python3 compile_latency/scripts/analyze_p1.py --out-dir /tmp/p1_repro_check
```

## Exact Programs and Edits (`scripts/gen_source.py`)

Programs are deterministic, synthetic, single-crate Rust 2024 sources accepted identically by both `rustc 1.100.1` and `rattle build --unproved --edition <crate>/2024`. Every generated unit executes and mixes into a single printed 64-bit hex checksum using wrapping integer arithmetic.

- Each unit (~59 lines) contains a struct, `impl` block, `Mixer` and `Reducer` trait impls (default method and associated type), leaf function `f_<i>_leaf`, `for` and `while` loops, `enum Op` with `match`, generic calls (`apply_generic`, `combine_generic`), and a closure (`apply_closure`).
- Sizes measured: `1000`, `5000`, `20000`, and `50000` target lines in `single` (`src/main.rs`) and `multi` (`src/common.rs`, `src/u000.rs`..., `src/main.rs`, 8 units per file) layouts:
  - `1000`: 15 units (`1,014` lines single; `1,017` lines, 4 files multi)
  - `5000`: 83 units (`5,230` lines single; `5,242` lines, 13 files multi)
  - `20000`: 337 units (`20,978` lines single; `21,022` lines, 45 files multi)
  - `50000`: 846 units (`52,536` lines single; `52,643` lines, 108 files multi)
- **Body edit (`apply_body_edit_text`, used by `rattle_inc_body`, `rattle_watch_body`, `cargo_dev_inc_body`):** inside unit 0 leaf function `f_0_leaf` (`src/main.rs` for `single`, `src/u000.rs` for `multi`), located via `// EDIT_BODY_MARKER`, adds `0x12345` (mod `2^64`) to the hex `u64` multiplier constant in `x.wrapping_mul(0x<hex>u64).rotate_left(<r1>u32)`. No signature, struct layout, or other unit changes.
- **Shared-structure edit (`apply_dep_edit_text`, used by `rattle_inc_dep`, `cargo_dev_inc_dep`):** replaces the `// EDIT_DEP_STATE_BEGIN` to `// EDIT_DEP_STATE_END` block (`src/main.rs` for `single`, `src/common.rs` for `multi`) to add field `pub e: u64` to `pub struct State`, initialize it in `State::new`, and fold it into `State::mix` and `State::finalize`. Every generated unit references `State`.

## Key Distinctions and Limitations

- **Synthetic programs:** timings apply to `gen_source.py`'s feature mix, not arbitrary production codebases.
- **`--unproved` builds:** every Rattle build passes `--unproved` in the Rust dialect (`.rs`), skipping AnTT proof checking and providing no formal verification guarantees.
- **Debug-information differences:** Rattle executables emit function names without line or unwind tables. `rustc_debug_g` compiles with `-C opt-level=0 -g` (primary O1 comparator per `PREREG.md`); `rustc_debug_nog` compiles with `-C opt-level=0` without `-g` to isolate debuginfo cost.
- **Persistent compiler sessions:** `rattle_inc_noop_overhead`, `rattle_inc_body`, `rattle_inc_dep`, and `rattle_watch_body` keep a single Rattle compiler process alive across the edit. Cold modes spawn a new process per build.
- **Cargo invocation overhead:** `cargo_dev_cold`, `cargo_dev_inc_body`, `cargo_dev_inc_dep`, and `cargo_release_cold` invoke `cargo build --offline` per measurement and therefore include Cargo driver overhead absent from direct `rustc` and persistent Rattle sessions.
- **Timing boundaries:** `rattle_inc_*` measures trigger (`\n` write) to unbuffered `ok\n` (`wall_ns == compiler_wall_ns`), excluding edit `fsync`; `edit_to_bin_ns` adds `fsync`. `rattle_watch_body` starts timing before `write_fsync` (`wall_ns == edit_to_bin_ns`) and includes watch polling delay.
- **Telemetry join window and load states:** Windows CPU telemetry samples roughly once per second, so short compiles usually fall between samples. Every observation is classified strictly by internal samples inside `[start_epoch_ms, end_epoch_ms]` as `observed_low_le_30`, `observed_high_gt_30`, or `unknown_no_internal_sample`; missing internal telemetry is never classified as confirmed clean. `PREREG.md` specifies flagging rows overlapping host CPU above 30% without dropping observations, but does not prescribe `+/-1,000 ms` padding or a `5,000 ms` fallback; those are documented as analysis choices. [ANALYSIS.md](ANALYSIS.md) reports three distinct sensitivity views: padded neighborhood `<= 30%` (retains unknown rows), excluding confirmed `observed_high_gt_30` only (retains unknown rows), and descriptive `observed_low_only` (sample counts and point estimates where available; inferential CIs and verdicts are suppressed). When both telemetry CSVs are absent for a local run, `analyze_p1.py` marks telemetry unavailable and omits dependent sensitivity sections; reference telemetry is never substituted. Incomplete or malformed telemetry is rejected.
- **`measure_rss` build isolation:** `run_p1.py` compiles `scripts/measure_rss.c` fresh inside each unique run scratch directory so stale compiled wrappers are never reused.
- **Paired vs independent bootstrap:** `PREREG.md` specifies 5,000-resample 95% bootstrap CIs without prescribing independent vs. paired resampling; both are reported in [ANALYSIS.md](ANALYSIS.md) as analysis choices, with borderline intervals verified on unrounded floats.
- **Virtualization and resource accounting:** executed under WSL2 (Ubuntu on i9-12900K), hiding physical P/E-core placement, `cpufreq`, and hardware PMU counters. `wait4` `rusage` covers child processes of `measure_rss`; persistent sessions report PID-only `/proc/<pid>/stat` CPU deltas and session-wide `VmHWM`.

## Reproducing the Official Matrix

No additional timed runs are performed by CI. On Linux/WSL2 with Rattle and Rust `1.100.1` installed, write `run_p1.py` directly into `runs/p1_local/raw` so its output matches `analyze_p1.py`'s canonical `--data-dir` input layout:

```bash
python3 compile_latency/scripts/run_p1.py \
  --sizes 1000,5000,20000,50000 \
  --layouts single,multi \
  --cores 1,8 \
  --cpu-spec "1:0;8:0,2,4,6,8,10,12,14" \
  --warmups 2 \
  --reps 10 \
  --seed 20261220 \
  --include-watch \
  --label official \
  --out-dir runs/p1_local/raw

# Analyze without telemetry (marks telemetry unavailable; omits dependent sensitivity):
python3 compile_latency/scripts/analyze_p1.py \
  --data-dir runs/p1_local \
  --out-dir runs/p1_local_analysis
```

If you collected matching telemetry during the run, place both `run_win.csv` and `run_wsl.csv` under `runs/p1_local/telemetry/` before running `analyze_p1.py` (never copy reference telemetry from `compile_latency/telemetry/`). Pass `--require-telemetry` to fail if telemetry files are absent.

Use `;` to separate multiple `cores:cpulist` entries in `--cpu-spec` (or repeat `--cpu-spec`). `run_p1.py` refuses non-empty `--out-dir` targets and requires a `--wait-lock` path when `--label official` is set (default: `runs/MEASUREMENT_LOCK`). `analyze_p1.py` refuses to overwrite existing output files in `--out-dir` unless `--update` is passed.
