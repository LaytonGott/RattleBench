# Three-Session Validation Study

This directory holds a non-disruptive replication study executed on the same host without closing background applications or modifying global system settings. The original run in [`results/`](../results/) remains the primary reference dataset; `session_a` and `session_b` evaluate cross-session repeatability, execution-order balance, binary equivalence, and sensitivity to live host activity.

## Contents

- `protocol.json`: Pre-registered stability gate thresholds, block layout, seeds (`20261219`, `20261220`, `20261221`), and sensitivity filter definitions locked before running `session_a` or `session_b`.
- `binary_comparison.json`: Toolchain-by-toolchain ELF section and `.text` disassembly comparison across all 49 compiled binaries (`~/rattlebench-run/bin` vs. `~/rattlebench-val/bin`).
- `comparison_report.json`: Reproducible three-session comparison, telemetry summaries, drift/order diagnostics, paired and workload-stratified bootstrap intervals, and predefined sensitivity analyses.
- `baseline/`: 60-second host Windows and WSL2 baseline capture taken prior to benchmarking (`win_telemetry.csv`, `wsl_telemetry.csv`, `baseline_summary.json`). Host process names are intentionally omitted.
- `telemetry/`: Continuous 1 Hz Windows (`Get-Counter`) and WSL2 (`/proc/stat`, `/proc/loadavg`, `/proc/meminfo`) counters recorded across the build, `session_a`, 30 s cooldown, and `session_b`.
- `session_a/`, `session_b/`: Full raw measurements (`raw/`), `summary.csv`, `summary.json`, and `siphash_followup.json` (each referencing its own `raw/runs.csv` path).
- `scripts/`: Standalone scripts to reproduce telemetry capture, gated sessions, binary comparison, and analysis.

## WSL2 CPU Topology and Isolation

Read-only inspection confirms that `sched_setaffinity(cpu=0)` inside WSL2 pins guest vCPU migration only and does not isolate a physical CPU core on the host:

- Host CPU is a hybrid 12th Gen Intel Core i9-12900K (8 P-cores with HT + 8 E-cores, 24 logical processors).
- WSL2 (`6.6.114.1-microsoft-standard-WSL2`, Microsoft Hyper-V) exposes a uniform virtualized 12-core x 2-thread topology (`L1d 48 KiB x 12`, `L1i 32 KiB x 12`, `L2 1.3 MiB x 12`, `L3 30 MiB x 1`). `/sys/devices/cpu_core` and `/sys/devices/cpu_atom` do not exist.
- `cpufreq`, `perf`, `turbostat`, and `/sys/devices/system/cpu/isolated` are absent or empty. `dmesg` reports `no PMU driver, software events only`.
- Guest steal time (`wsl_steal_pct`) read `0.0%` on every sample across baseline and both validation sessions, including during host CPU bursts above `40%`.
- Hyper-V retains control over physical P-core vs. E-core placement, SMT sibling co-scheduling, and shared L3/DRAM contention with host applications.

## Binary Equivalence (49 Binaries)

Both `session_a` and `session_b` reused one shared build compiled with identical `run_benchmarks.py` commands. Comparing the 49 binaries against the reference build directory found 14 byte-for-byte SHA-256 matches and 35 mismatches, with zero stripped-size mismatches and zero machine-code logic differences:

| Toolchain | Matched | Mismatched | `.text` Status | Evidence |
|---|---:|---:|---|---|
| C++ (`g++ 15.2.0`) | 11 | 0 | 11/11 identical binary | Full SHA-256 match |
| Rattle (`3237c1496`) | 0 | 15 | 15/15 byte-identical `.text` | `.rodata` differs solely in embedded build path (`rattlebench-run` vs. `rattlebench-val`); 13/15 also differ in `.note.gnu.build-id` |
| Go (`go1.27.5`) | 0 | 8 | 8/8 byte-identical `.text` | `.gopclntab` differs solely in embedded build path; remaining diffs in `.debug_line`, `.note.gnu.build-id`, and `.note.go.buildid` |
| Rust (`rustc 1.100.1`) | 3 | 12 | 12/12 RIP-only `.text` shifts | `.rodata` embeds panic source path with changed string-merge order, shifting string addresses by a constant `-60` to `+60` bytes per binary; 1 to 42 `lea` instructions update RIP displacements only, with 0 non-RIP diffs across all 12 disassemblies |

## Three-Session Core Results (All 2,160 Measured Rows)

Core 6-workload geometric mean vs. Rust (canonical within-session workload-stratified paired 95% CI from `analyze.py`):

| Variant | Reference (`20261219`) | Session A (`20261220`) | Session B (`20261221`) | Cross-Session Span |
|---|---:|---:|---:|---:|
| `cpp` | `0.9183 [0.9083, 0.9282]` | `0.9396 [0.9252, 0.9467]` | `0.9279 [0.9201, 0.9404]` | `0.0213` (`2.32%`) |
| `rust_oc` | `1.0060 [0.9940, 1.0162]` | `1.0075 [0.9959, 1.0138]` | `1.0062 [0.9911, 1.0161]` | `0.0015` (`0.15%`) |
| `rattle_o3` | `1.0076 [0.9978, 1.0190]` | `0.9991 [0.9919, 1.0060]` | `0.9960 [0.9856, 1.0034]` | `0.0117` (`1.16%`) |
| `rattle_o3_wp` | `0.9963 [0.9839, 1.0105]` | `0.9893 [0.9823, 0.9991]` | `0.9943 [0.9850, 1.0009]` | `0.0070` (`0.70%`) |
| `go` | `1.3429 [1.3248, 1.3595]` | `1.3622 [1.3527, 1.3691]` | `1.3713 [1.3561, 1.3810]` | `0.0285` (`2.12%`) |

Spans are computed from unrounded geometric means and given as a percentage of the reference-session value. `validation/scripts/analyze_validation.py` subtracts the 4-decimal values, so its JSON output can differ in the last digit (`0.0116` and `0.0284` there).

Excluding `02_raytracer` (5-workload geometric mean vs. Rust): `rattle_o3` measured `1.0249 [1.0125, 1.0374]` (ref), `1.0112 [1.0029, 1.0205]` (A), and `1.0101 [0.9969, 1.0180]` (B); `rattle_o3_wp` measured `1.0111 [0.9956, 1.0285]` (ref), `1.0009 [0.9926, 1.0140]` (A), and `1.0087 [0.9977, 1.0166]` (B).

## Canonical Bootstrap and Block-Resampling Sensitivity

`analyze.py` uses workload-stratified paired bootstrap resampling as the canonical method for aggregate geometric mean CIs: repetitions are resampled independently within each workload while preserving `(numerator, denominator)` pairing. The previous shared-index outputs are archived under [`archive/shared_index_bootstrap/`](../archive/shared_index_bootstrap/). Switching methods left all point estimates and per-workload tables identical and caused one `1.000`-crossing change across all 30 geomean CIs: `session_b` core-6 `rattle_o3_wp` moved from `[0.9861, 0.9999]` to `[0.9850, 1.0009]`.

Because `session_a` and `session_b` scheduled 5 blocks of 3 repetitions per workload, `validation/scripts/analyze_validation.py` also runs a block-resampling sensitivity analysis (resampling the 5 complete blocks with replacement per workload while preserving pairing). On aggregate geomeans, block resampling had minor impact:

- `session_a` core-6 width diff vs. canonical rep-level CI: `-0.0035` to `+0.0026` (zero `1.000`-crossing changes).
- `session_b` core-6 width diff vs. canonical rep-level CI: `-0.0031` to `+0.0074` (zero `1.000`-crossing changes).
- `session_a` / `session_b` core-5 excl. `02_raytracer` width diff: `-0.0056` to `+0.0103` (zero `1.000`-crossing changes).
- Per-workload block intervals differed most on high-variance workloads with only 5 blocks (`extra_hashmap_stdlib` `cpp`: width diff `-0.0699` in A and `-0.0941` in B; `extra_hashmap_siphash` `rattle_o3` in B: `rep=[1.1446, 1.2463]` vs. `block=[1.1571, 1.1977]`), with two borderline `1.000`-crossing changes in `session_a` (`04_hashmap` `rattle_o3` `[1.0006, 1.0221]` vs. `[0.9993, 1.0221]`; `06_imageproc` `rust_oc` `[0.9983, 1.0263]` vs. `[1.0082, 1.0285]`). Because resampling 5 blocks is coarse, block CIs are reported as a sensitivity check rather than replacing the rep-level stratified bootstrap.

Within-session bootstrap CIs capture repetition-to-repetition noise inside a single session; they do not capture cross-session host state shifts.

## Gate Execution, Telemetry, and Sensitivity Analyses

- Baseline (60 s): Windows CPU median `18.16%` (p75 `22.31%`, p90 `27.88%`, max `44.98%`); WSL2 guest CPU median `0.00%`, max `0.29%`.
- Pre-block gate: `45/45` blocks passed in `session_a` (total wait `72.3 s`, max `3.05 s`) and `45/45` in `session_b` (total wait `72.38 s`, max `4.07 s`).
- Mid-block bursts still occurred: Windows CPU peaked at `31.65%` in `session_a` and `41.73%` in `session_b`.
- Predefined per-rep telemetry filter (`win_cpu <= 27.9%`, `queue <= 8`, `perf >= 120.0%`) kept `468/720` (`65.0%`) rows in `session_a` and `483/720` (`67.1%`) in `session_b`. Computed over matched repetition IDs within each workload, `rattle_o3` core-6 point estimates stayed nearly unchanged (`0.9991` to `0.9975` in A; `0.9960` to `0.9965` in B).
- Major page faults were `0` across all 2,160 measured rows.
- Memory-sensitive workloads showed large cross-session absolute shifts (span as a percentage of the reference-session median; `01_matmul`: `6.6%` (`go`) to `20.7%`; `extra_hashmap_stdlib`: `22.0%` to `31.9%`; `extra_hashmap_siphash`: `34.2%` to `40.9%`), whereas compute/sort workloads stayed within `1.1%` to `6.4%`. Interleaving cancelled most, though not all, of those shifts in ratios vs. Rust (`01_matmul` `rattle_o3`: `1.0221`, `0.9578`, `0.9785`; `extra_hashmap_siphash` `rattle_o3`: `1.2571`, `1.2670`, `1.1805`).

## Reproducing Checks and New Validation Runs

Read-only verification (Windows PowerShell or Linux/WSL2):

```bash
python3 analyze.py --results-dir validation/session_a --check
python3 analyze.py --results-dir validation/session_b --check
python3 validation/scripts/analyze_validation.py --check
```

Collecting a new validation pair (run from **Windows PowerShell**; it launches Windows 1 Hz `Get-Counter` telemetry and invokes the WSL2 runner internally, writing a self-contained directory under `runs/validation_local/` with `protocol.json`, `telemetry/`, `session_a/`, and `session_b/`):

```powershell
python validation/scripts/run_baseline.py
python validation/scripts/orchestrate_validation.py
python validation/scripts/analyze_validation.py --validation-dir runs/validation_local
```

Optional binary comparison (run inside **WSL2 / Linux**, passing the printed staging `bin/` paths):

```bash
python3 validation/scripts/compare_binaries.py --ref-bin <ref_staging>/bin --val-bin <val_staging>/bin
```
