# P1 Compile-Latency Analysis

Run label `official`, timestamp `2026-12-21T17:45:49.259526+00:00`, harness commit `371974f` (`371974ff0b5548d4a8e905d13cfae3e849bf5b56`), run seed `20261220`, power plan: `Power Scheme GUID: 8c5e7fda-e8bf-4a96-9a85-a6e23a8c635c  (High performance)`. Total rows: 2496 (2080 measured, 416 warmup; 0 failed checks; 208/208 configurations complete; affinity matches metadata: `True`). Toolchains: `rustc 1.100.1 (20ddd0171 2026-11-25)`, `cargo 1.100.1 (3acc79c0c 2026-11-05)`, Rattle SHA-256 `f33002fbf311d44a...`. Bootstrap: 5,000 resamples, 95% percentile CI, seed `20261221`.

## Protocol vs. Analysis Choices

PREREG.md specifies flagging rows that overlap host CPU above 30% (never dropping observations) and using 5,000-resample 95% bootstrap CIs. PREREG.md does not explicitly prescribe +/-1000 ms telemetry padding, the 5000 ms nearest-sample fallback, or independent vs. paired resampling. Those parameters are treated here as analysis choices and checked via sensitivity tables below.

## Summary Verdicts (16 Configurations: 4 Sizes x 2 Layouts x 2 Core Budgets)

- O1 primary (`rustc_debug_g / rattle_debug_cold >= 10x`): {'inconclusive': 4, 'met': 4, 'not_met': 8}
- O1 secondary (`rustc_debug_nog / rattle_debug_cold >= 10x`): {'met': 4, 'not_met': 12}
- O1 secondary (`cargo_dev_cold / rattle_debug_cold >= 10x`): {'inconclusive': 3, 'met': 11, 'not_met': 2}
- O2 primary (`rattle_inc_body` trigger-to-`ok` < 100 ms): {'met': 16}
- O2 complete edit-to-binary (`rattle_inc_body` incl. `fsync` < 100 ms): {'met': 16}
- `rattle_inc_body` individual runs (n=160): compiler trigger-to-`ok` 160/160 under 100 ms, 158/160 under 50 ms (max 59.79 ms); complete edit-to-binary 160/160 under 100 ms, 156/160 under 50 ms (max 67.78 ms).
- `rattle_watch_body` individual runs (n=160): edit-to-binary 160/160 under 100 ms, 158/160 under 50 ms (max 59.66 ms).
- `rattle_inc_dep` configurations with median > 100 ms: 3/16 ((50000, multi, 1c): 151.79 ms, (50000, single, 1c): 220.54 ms, (50000, single, 8c): 115.44 ms).
- Internal-window Windows CPU load states (narrow, measured n=2080): observed_low_le_30=514, observed_high_gt_30=110, unknown_no_internal_sample=1456. Missing internal telemetry is never classified as confirmed clean.
- Padded-window analysis choice (>30% Windows CPU, +/-1000 ms): 636/2496 total rows (572/2080 measured) flagged. Zero observations dropped.
- Sensitivity verdict changes vs. all-rows independent estimates: padded <=30% (retains unknown) O1=0/16, O2=0/16; excluding confirmed high only (retains unknown) O1=0/16, O2=0/16; paired resampling O1 primary=0/16, `rustc_debug_nog`=0/16, `cargo_dev_cold`=2/16.
- Genuine strict-sample-only coverage (`observed_low_le_30` only, excluding unknown rows): O1 sufficient in 6/16 configs; O2 sufficient in 1/16 configs.

## O1: Cold Debug Build Ratios (Rust / Rattle)

Independent 5,000-resample 95% percentile bootstrap CIs (analysis choice; paired sensitivity follows below). All Rattle builds use `--unproved`. Verdicts are evaluated from unrounded CI bounds.

| Size | Layout | Cores | `rattle_debug_cold` (ms) | `rustc_debug_g` (ms) | Primary Ratio [95% CI] | Verdict | `rustc_debug_nog` Ratio [95% CI] | `cargo_dev_cold` Ratio [95% CI] |
|---:|---|---:|---:|---:|---:|---|---:|---:|
| 1000 | multi | 1 | 11.73 | 75.17 | 6.41x [6.15, 6.76] | not_met | 5.75x [5.38, 6.00] | 9.51x [9.11, 10.11] |
| 1000 | multi | 8 | 11.59 | 68.09 | 5.88x [5.62, 6.16] | not_met | 5.47x [5.27, 5.75] | 8.99x [8.75, 9.42] |
| 1000 | single | 1 | 11.47 | 75.74 | 6.60x [6.13, 7.02] | not_met | 5.84x [5.46, 6.11] | 9.73x [9.13, 10.15] |
| 1000 | single | 8 | 12.71 | 73.48 | 5.78x [5.35, 6.25] | not_met | 5.38x [5.06, 5.55] | 8.64x [8.15, 9.10] |
| 5000 | multi | 1 | 24.89 | 211.39 | 8.49x [8.17, 8.86] | not_met | 6.89x [6.69, 7.20] | 11.47x [10.91, 12.04] |
| 5000 | multi | 8 | 21.35 | 170.21 | 7.97x [7.68, 8.47] | not_met | 7.41x [7.08, 7.85] | 11.03x [10.51, 11.90] |
| 5000 | single | 1 | 24.58 | 200.95 | 8.18x [7.95, 8.68] | not_met | 6.86x [6.71, 7.25] | 10.85x [10.58, 11.60] |
| 5000 | single | 8 | 24.93 | 217.10 | 8.71x [8.20, 9.15] | not_met | 7.14x [6.68, 7.49] | 10.61x [9.94, 11.20] |
| 20000 | multi | 1 | 78.78 | 772.48 | 9.81x [9.15, 10.26] | inconclusive | 7.75x [7.27, 8.16] | 12.11x [11.22, 12.64] |
| 20000 | multi | 8 | 41.77 | 571.79 | 13.69x [12.96, 14.54] | met | 12.44x [11.57, 13.40] | 17.98x [17.00, 18.99] |
| 20000 | single | 1 | 74.77 | 732.50 | 9.80x [9.56, 10.24] | inconclusive | 7.87x [7.67, 8.25] | 12.37x [11.99, 12.92] |
| 20000 | single | 8 | 45.28 | 767.53 | 16.95x [16.33, 17.64] | met | 13.36x [12.77, 13.98] | 19.42x [18.59, 20.66] |
| 50000 | multi | 1 | 179.78 | 1870.04 | 10.40x [9.77, 11.40] | inconclusive | 8.21x [7.68, 8.62] | 12.51x [11.97, 13.42] |
| 50000 | multi | 8 | 80.35 | 1433.32 | 17.84x [16.85, 18.52] | met | 16.22x [15.30, 16.89] | 23.06x [21.77, 23.92] |
| 50000 | single | 1 | 177.63 | 1835.33 | 10.33x [9.90, 10.84] | inconclusive | 8.27x [7.75, 8.63] | 13.30x [12.53, 13.98] |
| 50000 | single | 8 | 87.53 | 1907.49 | 21.79x [20.61, 22.86] | met | 17.10x [16.12, 17.79] | 24.11x [22.61, 25.31] |

## Debug-Information Difference (`rustc_debug_g` vs `rustc_debug_nog`)

Rattle executables include function names without line or unwind tables. This isolates the cost of `-g` in `rustc 1.100.1 (20ddd0171 2026-11-25)` (independent bootstrap; paired sensitivity follows below):

| Size | Layout | Cores | `-g` (ms) | no `-g` (ms) | Diff (ms) [95% CI] | Ratio [95% CI] |
|---:|---|---:|---:|---:|---:|---:|
| 1000 | multi | 1 | 75.17 | 67.46 | +7.71 [+5.92, +12.01] | 1.114x [1.086, 1.184] |
| 1000 | multi | 8 | 68.09 | 63.34 | +4.75 [+2.40, +6.73] | 1.075x [1.035, 1.108] |
| 1000 | single | 1 | 75.74 | 67.04 | +8.70 [+4.72, +13.52] | 1.130x [1.068, 1.203] |
| 1000 | single | 8 | 73.48 | 68.39 | +5.09 [+1.50, +11.11] | 1.075x [1.020, 1.172] |
| 5000 | multi | 1 | 211.39 | 171.66 | +39.73 [+33.01, +43.42] | 1.232x [1.190, 1.254] |
| 5000 | multi | 8 | 170.21 | 158.15 | +12.07 [+5.52, +21.66] | 1.076x [1.034, 1.143] |
| 5000 | single | 1 | 200.95 | 168.57 | +32.38 [+27.62, +37.12] | 1.192x [1.164, 1.222] |
| 5000 | single | 8 | 217.10 | 178.00 | +39.10 [+34.71, +45.16] | 1.220x [1.193, 1.260] |
| 20000 | multi | 1 | 772.48 | 610.72 | +161.77 [+126.37, +178.90] | 1.265x [1.200, 1.298] |
| 20000 | multi | 8 | 571.79 | 519.57 | +52.22 [+10.02, +76.16] | 1.101x [1.018, 1.147] |
| 20000 | single | 1 | 732.50 | 588.26 | +144.23 [+125.76, +156.68] | 1.245x [1.210, 1.269] |
| 20000 | single | 8 | 767.53 | 604.83 | +162.70 [+131.85, +199.96] | 1.269x [1.210, 1.337] |
| 50000 | multi | 1 | 1870.04 | 1475.36 | +394.68 [+283.35, +580.33] | 1.268x [1.188, 1.403] |
| 50000 | multi | 8 | 1433.32 | 1303.25 | +130.07 [+85.68, +176.66] | 1.100x [1.068, 1.136] |
| 50000 | single | 1 | 1835.33 | 1468.72 | +366.61 [+323.43, +468.44] | 1.250x [1.217, 1.331] |
| 50000 | single | 8 | 1907.49 | 1496.69 | +410.80 [+360.57, +477.27] | 1.274x [1.238, 1.326] |

## O2: Incremental and Watch Latencies (ms)

Reports compiler trigger-to-`ok` (`rattle_inc_body` primary) separately from complete edit-to-binary latency including `fsync` (`e2b`). For `rattle_watch_body`, `wall_ns == edit_to_bin_ns` and `compiler_wall_ns` is a post-`fsync` lower bound. `rattle_inc_*` and `rattle_watch_body` run in persistent compiler sessions; `cargo_dev_inc_*` includes Cargo invocation overhead.

| Size | Layout | Cores | `rattle_inc_body` comp [95% CI] | Verdict | `rattle_inc_body` e2b [95% CI] | `rattle_inc_dep` comp | `rattle_watch_body` e2b | `noop` | `cargo_inc_body` | `cargo_inc_dep` |
|---:|---|---:|---:|---|---:|---:|---:|---:|---:|---:|
| 1000 | multi | 1 | 1.48 [1.44, 1.54] | met | 5.58 [5.13, 5.94] | 3.08 | 3.75 | 0.32 | 71.06 | 78.90 |
| 1000 | multi | 8 | 1.66 [1.57, 1.81] | met | 6.21 [5.76, 6.42] | 2.73 | 4.10 | 0.37 | 56.91 | 68.99 |
| 1000 | single | 1 | 1.58 [1.52, 1.66] | met | 6.16 [5.43, 6.49] | 4.75 | 3.94 | 0.25 | 69.40 | 88.77 |
| 1000 | single | 8 | 1.80 [1.73, 1.92] | met | 6.17 [5.65, 6.63] | 4.11 | 4.24 | 0.31 | 64.23 | 82.22 |
| 5000 | multi | 1 | 3.47 [3.37, 3.58] | met | 7.66 [7.36, 8.33] | 14.45 | 6.28 | 0.42 | 152.51 | 192.58 |
| 5000 | multi | 8 | 4.01 [3.55, 4.22] | met | 8.32 [7.76, 8.88] | 7.75 | 6.81 | 0.49 | 89.12 | 152.89 |
| 5000 | single | 1 | 4.46 [4.34, 4.69] | met | 8.74 [8.43, 9.10] | 19.47 | 6.47 | 0.30 | 147.81 | 233.41 |
| 5000 | single | 8 | 4.94 [4.79, 5.15] | met | 9.71 [9.18, 9.97] | 14.75 | 7.56 | 0.42 | 139.74 | 224.84 |
| 20000 | multi | 1 | 11.35 [11.28, 11.92] | met | 15.52 [15.03, 15.93] | 61.76 | 16.25 | 0.79 | 520.52 | 682.01 |
| 20000 | multi | 8 | 11.37 [11.16, 11.57] | met | 15.89 [14.96, 16.79] | 26.30 | 16.07 | 0.77 | 224.59 | 492.06 |
| 20000 | single | 1 | 15.10 [14.93, 15.68] | met | 19.82 [19.23, 20.67] | 85.05 | 17.83 | 0.47 | 504.74 | 853.31 |
| 20000 | single | 8 | 16.89 [16.52, 17.35] | met | 21.61 [21.50, 22.20] | 48.56 | 19.69 | 0.49 | 437.38 | 773.69 |
| 50000 | multi | 1 | 28.04 [27.12, 30.72] | met | 32.20 [31.22, 34.85] | 151.79 | 36.57 | 1.60 | 1227.64 | 1708.28 |
| 50000 | multi | 8 | 27.91 [26.35, 28.71] | met | 32.04 [30.78, 33.15] | 59.93 | 37.96 | 1.26 | 516.81 | 1205.09 |
| 50000 | single | 1 | 38.60 [37.66, 42.59] | met | 45.49 [43.94, 49.01] | 220.54 | 41.74 | 0.77 | 1278.23 | 2138.51 |
| 50000 | single | 8 | 42.73 [40.09, 44.03] | met | 49.26 [46.83, 50.35] | 115.44 | 45.18 | 0.81 | 1068.95 | 1962.83 |

### Observed `rattle_inc_body` Runs at or Above 50 ms

| Size | Layout | Cores | Rep | Compiler trigger-to-`ok` (ms) | `fsync` (ms) | Complete edit-to-binary (ms) |
|---:|---|---:|---:|---:|---:|---:|
| 50000 | single | 1 | 6 | 59.790 | 7.842 | 67.780 |
| 50000 | single | 8 | 4 | 50.325 | 6.473 | 56.935 |
| 50000 | single | 8 | 9 | 44.841 | 6.118 | 51.102 |
| 50000 | single | 8 | 8 | 43.945 | 6.263 | 50.346 |

### `rattle_inc_dep` Configurations Exceeding 100 ms Median

| Size | Layout | Cores | Compiler Median (ms) | Compiler Min-Max (ms) | Edit-to-Binary Median (ms) | Edit-to-Binary Max (ms) |
|---:|---|---:|---:|---:|---:|---:|
| 50000 | multi | 1 | 151.792 | 141.275-157.768 | 156.514 | 162.433 |
| 50000 | single | 1 | 220.545 | 210.284-249.581 | 226.513 | 257.848 |
| 50000 | single | 8 | 115.442 | 107.155-131.032 | 122.109 | 137.342 |

## Telemetry Coverage, Load States, and Sensitivity Checks

Run span: 1619.7 s. Windows telemetry sampling gap: {'n_intervals': 1567, 'min_ms': 1019.0, 'median_ms': 1042.0, 'p90_ms': 1046.0, 'max_ms': 1139.0}. WSL2 telemetry sampling gap: {'n_intervals': 1626, 'min_ms': 1000.0, 'median_ms': 1001.0, 'p90_ms': 1004.0, 'max_ms': 1025.0}. Because Windows telemetry samples roughly once per second, short compiles usually fall between samples. Every row is classified strictly by internal samples inside `[t0, t1]` into three mutually exclusive states: `observed_low_le_30` (>=1 internal sample, max <= 30%), `observed_high_gt_30` (>=1 internal sample, max > 30%), and `unknown_no_internal_sample` (0 internal samples). Unknown observations are never treated as confirmed clean.

### Internal-Window Load States

| Window | State | All Rows | Measured Rows |
|---|---|---:|---:|
| narrow | `observed_low_le_30` | 624 | 514 |
| narrow | `observed_high_gt_30` | 122 | 110 |
| narrow | `unknown_no_internal_sample` | 1750 | 1456 |
| outer | `observed_low_le_30` | 832 | 686 |
| outer | `observed_high_gt_30` | 181 | 162 |
| outer | `unknown_no_internal_sample` | 1483 | 1232 |

### Key-Mode Narrow Internal Load States (Measured Rows)

| Mode | `observed_low_le_30` | `observed_high_gt_30` | `unknown_no_internal_sample` |
|---|---:|---:|---:|
| `rattle_debug_cold` | 9 | 0 | 151 |
| `rattle_inc_body` | 2 | 0 | 158 |
| `rattle_inc_dep` | 3 | 1 | 156 |
| `rattle_watch_body` | 1 | 1 | 158 |
| `rustc_debug_g` | 68 | 15 | 77 |

### Detailed Join Categories (Combining Internal State with Padded Analysis Choice)

| Window | Category | All Rows | Measured Rows |
|---|---|---:|---:|
| narrow | `observed_high_strict_overlap` | 122 | 110 |
| narrow | `observed_low_strict_overlap` | 624 | 514 |
| narrow | `unknown_internal_padded_le_30` | 1341 | 1087 |
| narrow | `unknown_internal_proximity_gt_30` | 409 | 369 |
| outer | `observed_high_strict_overlap` | 181 | 162 |
| outer | `observed_low_strict_overlap` | 832 | 686 |
| outer | `unknown_internal_padded_le_30` | 1144 | 926 |
| outer | `unknown_internal_proximity_gt_30` | 339 | 306 |

- Windows CPU total (%): {'n': 1558, 'min': 4.802, 'median': 21.459, 'mean': 21.849, 'p90': 31.408, 'max': 62.243}
- Windows CPU perf (%): {'n': 1558, 'min': 122.387, 'median': 139.096, 'mean': 139.388, 'p90': 146.748, 'max': 151.647}
- Windows queue len: {'n': 1558, 'min': 0.0, 'median': 2.0, 'mean': 3.517, 'p90': 9.0, 'max': 23.0}
- WSL2 CPU total (%): {'n': 1616, 'min': 2.991, 'median': 4.203, 'mean': 4.81, 'p90': 6.367, 'max': 15.98}
- WSL2 steal (%): {'n': 1616, 'min': 0.0, 'median': 0.0, 'mean': 0.0, 'p90': 0.0, 'max': 0.0}

### O1 Sensitivity: Three Telemetry Filtering Definitions

Distinguishes (1) padded +/-1000 ms neighborhood <= 30% (retains unknown rows with quiet neighborhood), (2) excluding confirmed `observed_high_gt_30` only (explicitly retains unknown/unsampled rows), and (3) genuine strict-sample-only (`observed_low_le_30` only, marking n=0 configurations `insufficient_data`).

| Size | Layout | Cores | Padded n (R/Rt, unk R/Rt) | Padded [95% CI] (Verdict) | Excl. High n (R/Rt, unk R/Rt) | Excl. High [95% CI] (Verdict) | Obs. Low Only n (R/Rt) | Obs. Low Only [95% CI] (Verdict) |
|---:|---|---:|---:|---:|---:|---:|---:|---:|
| 1000 | multi | 1 | 10/10 (10/10) | 6.41x [6.15, 6.79] (not_met) | 10/10 (10/10) | 6.41x [6.14, 6.77] (not_met) | 0/0 | insufficient_data |
| 1000 | multi | 8 | 10/10 (9/10) | 5.88x [5.64, 6.16] (not_met) | 10/10 (9/10) | 5.88x [5.65, 6.16] (not_met) | 1/0 | insufficient_data |
| 1000 | single | 1 | 8/8 (7/8) | 6.62x [6.02, 6.86] (not_met) | 9/10 (8/10) | 6.54x [6.08, 6.91] (not_met) | 1/0 | insufficient_data |
| 1000 | single | 8 | 8/8 (8/8) | 5.66x [5.30, 6.12] (not_met) | 10/10 (10/10) | 5.78x [5.35, 6.27] (not_met) | 0/0 | insufficient_data |
| 5000 | multi | 1 | 5/6 (3/6) | 8.60x [8.20, 8.94] (not_met) | 10/10 (7/10) | 8.49x [8.18, 8.89] (not_met) | 3/0 | insufficient_data |
| 5000 | multi | 8 | 7/7 (5/7) | 7.89x [7.42, 8.50] (not_met) | 10/10 (7/10) | 7.97x [7.70, 8.50] (not_met) | 3/0 | insufficient_data |
| 5000 | single | 1 | 6/7 (4/7) | 8.14x [7.91, 8.83] (not_met) | 10/10 (7/10) | 8.18x [7.95, 8.68] (not_met) | 3/0 | insufficient_data |
| 5000 | single | 8 | 2/5 (1/4) | 8.73x [8.25, 9.15] (not_met) | 8/10 (7/9) | 8.63x [8.15, 9.18] (not_met) | 1/1 | 8.22x [8.22, 8.22] (not_met) |
| 20000 | multi | 1 | 9/10 (2/10) | 9.75x [9.12, 10.21] (inconclusive) | 10/10 (3/10) | 9.81x [9.12, 10.27] (inconclusive) | 7/0 | insufficient_data |
| 20000 | multi | 8 | 10/10 (4/10) | 13.69x [12.83, 14.55] (met) | 10/10 (4/10) | 13.69x [12.96, 14.55] (met) | 6/0 | insufficient_data |
| 20000 | single | 1 | 6/9 (4/9) | 9.78x [9.40, 10.55] (inconclusive) | 9/10 (5/10) | 9.80x [9.57, 10.23] (inconclusive) | 4/0 | insufficient_data |
| 20000 | single | 8 | 5/2 (0/1) | 17.25x [16.58, 17.97] (met) | 6/10 (0/9) | 16.95x [16.32, 17.48] (met) | 6/1 | 17.17x [16.77, 17.71] (met) |
| 50000 | multi | 1 | 9/10 (0/8) | 10.13x [9.70, 11.30] (inconclusive) | 9/10 (0/8) | 10.13x [9.70, 11.35] (inconclusive) | 9/2 | 9.45x [8.69, 11.05] (inconclusive) |
| 50000 | multi | 8 | 3/6 (0/6) | 17.24x [16.24, 18.10] (met) | 6/10 (0/9) | 17.84x [16.82, 18.48] (met) | 6/1 | 14.59x [14.13, 14.88] (met) |
| 50000 | single | 1 | 10/10 (0/8) | 10.33x [9.88, 10.85] (inconclusive) | 10/10 (0/8) | 10.33x [9.88, 10.84] (inconclusive) | 10/2 | 10.04x [9.52, 10.81] (inconclusive) |
| 50000 | single | 8 | 3/7 (0/5) | 22.14x [20.50, 22.97] (met) | 8/10 (0/8) | 21.79x [20.50, 22.80] (met) | 8/2 | 21.86x [20.86, 23.10] (met) |

### O2 Sensitivity (`rattle_inc_body`): Three Telemetry Filtering Definitions

| Size | Layout | Cores | Padded n (unk) | Padded [95% CI] (Verdict) | Excl. High n (unk) | Excl. High [95% CI] (Verdict) | Obs. Low Only n | Obs. Low Only [95% CI] (Verdict) |
|---:|---|---:|---:|---:|---:|---:|---:|---:|
| 1000 | multi | 1 | 8 (8) | 1.46 ms [1.44, 1.56] (met) | 10 (10) | 1.48 ms [1.44, 1.54] (met) | 0 | insufficient_data |
| 1000 | multi | 8 | 10 (10) | 1.66 ms [1.57, 1.81] (met) | 10 (10) | 1.66 ms [1.57, 1.81] (met) | 0 | insufficient_data |
| 1000 | single | 1 | 8 (8) | 1.60 ms [1.52, 1.66] (met) | 10 (10) | 1.58 ms [1.52, 1.66] (met) | 0 | insufficient_data |
| 1000 | single | 8 | 9 (9) | 1.79 ms [1.66, 1.99] (met) | 10 (10) | 1.80 ms [1.73, 1.92] (met) | 0 | insufficient_data |
| 5000 | multi | 1 | 4 (4) | 3.47 ms [3.31, 3.62] (met) | 10 (10) | 3.47 ms [3.37, 3.58] (met) | 0 | insufficient_data |
| 5000 | multi | 8 | 6 (6) | 3.81 ms [3.54, 4.41] (met) | 10 (10) | 4.01 ms [3.55, 4.22] (met) | 0 | insufficient_data |
| 5000 | single | 1 | 8 (8) | 4.53 ms [4.42, 4.81] (met) | 10 (10) | 4.46 ms [4.34, 4.69] (met) | 0 | insufficient_data |
| 5000 | single | 8 | 5 (5) | 4.92 ms [4.73, 5.15] (met) | 10 (10) | 4.94 ms [4.79, 5.15] (met) | 0 | insufficient_data |
| 20000 | multi | 1 | 10 (10) | 11.35 ms [11.28, 11.92] (met) | 10 (10) | 11.35 ms [11.28, 11.92] (met) | 0 | insufficient_data |
| 20000 | multi | 8 | 10 (10) | 11.37 ms [11.16, 11.57] (met) | 10 (10) | 11.37 ms [11.16, 11.57] (met) | 0 | insufficient_data |
| 20000 | single | 1 | 9 (9) | 15.10 ms [14.83, 15.87] (met) | 10 (10) | 15.10 ms [14.93, 15.50] (met) | 0 | insufficient_data |
| 20000 | single | 8 | 5 (5) | 16.52 ms [15.97, 17.74] (met) | 10 (10) | 16.89 ms [16.52, 17.40] (met) | 0 | insufficient_data |
| 50000 | multi | 1 | 8 (8) | 27.73 ms [26.93, 29.05] (met) | 10 (10) | 28.04 ms [27.12, 30.72] (met) | 0 | insufficient_data |
| 50000 | multi | 8 | 4 (4) | 27.68 ms [26.35, 28.75] (met) | 10 (10) | 27.91 ms [26.35, 28.71] (met) | 0 | insufficient_data |
| 50000 | single | 1 | 10 (10) | 38.60 ms [37.66, 42.59] (met) | 10 (10) | 38.60 ms [37.66, 42.59] (met) | 0 | insufficient_data |
| 50000 | single | 8 | 4 (2) | 44.03 ms [42.66, 50.33] (met) | 10 (8) | 42.73 ms [40.09, 43.95] (met) | 2 | 46.49 ms [42.66, 50.33] (met) |

## Paired-Resampling Bootstrap Sensitivity

Because modes execute in shuffled order within each `(size, layout, cores, rep)` round, this sensitivity check resamples repetition index `rep` jointly across numerator and denominator (5,000 resamples, seed `20261223`). Independent vs. paired resampling is an analysis choice; PREREG.md specifies 5,000-resample 95% bootstrap CIs without prescribing one scheme over the other.

| Size | Layout | Cores | Indep Primary [95% CI] | Paired Primary [95% CI] | Changed | Indep `no -g` [95% CI] | Paired `no -g` [95% CI] | Paired `cargo` [95% CI] | Paired `-g` minus `no -g` (ms) |
|---:|---|---:|---:|---:|---|---:|---:|---:|---:|
| 1000 | multi | 1 | 6.41x [6.15, 6.76] | 6.41x [6.19, 6.87] | False | 5.75x [5.38, 6.00] | 5.75x [5.44, 5.91] | 9.51x [9.27, 9.89] | +7.71 [+5.97, +11.29] |
| 1000 | multi | 8 | 5.88x [5.62, 6.16] | 5.88x [5.66, 6.15] | False | 5.47x [5.27, 5.75] | 5.47x [5.30, 5.72] | 8.99x [8.74, 9.41] | +4.75 [+2.40, +6.54] |
| 1000 | single | 1 | 6.60x [6.13, 7.02] | 6.60x [6.14, 6.88] | False | 5.84x [5.46, 6.11] | 5.84x [5.49, 6.08] | 9.73x [9.23, 10.00] | +8.70 [+5.16, +13.35] |
| 1000 | single | 8 | 5.78x [5.35, 6.25] | 5.78x [5.36, 6.28] | False | 5.38x [5.06, 5.55] | 5.38x [5.04, 5.60] | 8.64x [8.22, 8.98] | +5.09 [+1.71, +11.84] |
| 5000 | multi | 1 | 8.49x [8.17, 8.86] | 8.49x [8.18, 8.85] | False | 6.89x [6.69, 7.20] | 6.89x [6.71, 7.15] | 11.47x [10.92, 11.98] | +39.73 [+33.06, +43.24] |
| 5000 | multi | 8 | 7.97x [7.68, 8.47] | 7.97x [7.73, 8.59] | False | 7.41x [7.08, 7.85] | 7.41x [7.10, 7.93] | 11.03x [10.57, 12.07] | +12.07 [+7.11, +17.85] |
| 5000 | single | 1 | 8.18x [7.95, 8.68] | 8.18x [8.01, 8.73] | False | 6.86x [6.71, 7.25] | 6.86x [6.70, 7.18] | 10.85x [10.63, 11.74] | +32.38 [+28.04, +37.12] |
| 5000 | single | 8 | 8.71x [8.20, 9.15] | 8.71x [8.15, 9.15] | False | 7.14x [6.68, 7.49] | 7.14x [6.74, 7.45] | 10.61x [9.93, 11.14] | +39.10 [+35.25, +43.08] |
| 20000 | multi | 1 | 9.81x [9.15, 10.26] | 9.81x [9.04, 10.23] | False | 7.75x [7.27, 8.16] | 7.75x [7.23, 8.15] | 12.11x [11.34, 12.60] | +161.77 [+130.94, +175.80] |
| 20000 | multi | 8 | 13.69x [12.96, 14.54] | 13.69x [13.00, 14.54] | False | 12.44x [11.57, 13.40] | 12.44x [12.20, 13.35] | 17.98x [17.32, 18.90] | +52.22 [+18.51, +73.98] |
| 20000 | single | 1 | 9.80x [9.56, 10.24] | 9.80x [9.58, 10.21] | False | 7.87x [7.67, 8.25] | 7.87x [7.67, 8.16] | 12.37x [12.15, 12.80] | +144.23 [+133.09, +155.41] |
| 20000 | single | 8 | 16.95x [16.33, 17.64] | 16.95x [16.36, 17.68] | False | 13.36x [12.77, 13.98] | 13.36x [12.80, 13.95] | 19.42x [18.72, 20.03] | +162.70 [+131.80, +196.06] |
| 50000 | multi | 1 | 10.40x [9.77, 11.40] | 10.40x [9.88, 11.35] | False | 8.21x [7.68, 8.62] | 8.21x [7.78, 8.54] | 12.51x [12.04, 13.44] | +394.68 [+297.26, +559.83] |
| 50000 | multi | 8 | 17.84x [16.85, 18.52] | 17.84x [16.87, 18.73] | False | 16.22x [15.30, 16.89] | 16.22x [15.32, 16.95] | 23.06x [21.61, 23.92] | +130.07 [+88.56, +170.01] |
| 50000 | single | 1 | 10.33x [9.90, 10.84] | 10.33x [9.75, 10.91] | False | 8.27x [7.75, 8.63] | 8.27x [7.57, 8.69] | 13.30x [12.60, 13.82] | +366.61 [+341.36, +421.62] |
| 50000 | single | 8 | 21.79x [20.61, 22.86] | 21.79x [20.74, 22.30] | False | 17.10x [16.12, 17.79] | 17.10x [16.12, 17.88] | 24.11x [22.84, 25.21] | +410.80 [+346.33, +462.29] |

## Borderline Unrounded CI Verification

Lists every O1 CI bound within 0.25 of 10.0 and every O2 CI bound within 10 ms of 100.0 ms, evaluated strictly on unrounded floats (display rounding can mask which side of a decision boundary a bound falls on).

| Objective | Size | Layout | Cores | Series | Point (6dp) | CI Lower (6dp) | CI Upper (6dp) | Unrounded Verdict | 2dp Rounded Verdict | Rounding Differs |
|---|---:|---|---:|---|---:|---:|---:|---|---|---|
| O1 | 1000 | multi | 1 | `indep_cargo_dev_cold` | 9.512776 | 9.111635 | 10.105054 | inconclusive | inconclusive | False |
| O1 | 1000 | multi | 1 | `paired_cargo_dev_cold` | 9.512776 | 9.271058 | 9.894039 | not_met | not_met | False |
| O1 | 1000 | single | 1 | `indep_cargo_dev_cold` | 9.733773 | 9.126487 | 10.147370 | inconclusive | inconclusive | False |
| O1 | 1000 | single | 1 | `paired_cargo_dev_cold` | 9.733773 | 9.232485 | 9.999545 | not_met | inconclusive | True |
| O1 | 5000 | single | 8 | `indep_cargo_dev_cold` | 10.613903 | 9.939478 | 11.201099 | inconclusive | inconclusive | False |
| O1 | 5000 | single | 8 | `paired_cargo_dev_cold` | 10.613903 | 9.926574 | 11.138178 | inconclusive | inconclusive | False |
| O1 | 20000 | multi | 1 | `paired_rustc_debug_g` | 9.806152 | 9.043706 | 10.227132 | inconclusive | inconclusive | False |
| O1 | 20000 | single | 1 | `indep_rustc_debug_g` | 9.796663 | 9.555794 | 10.241075 | inconclusive | inconclusive | False |
| O1 | 20000 | single | 1 | `paired_rustc_debug_g` | 9.796663 | 9.577132 | 10.211029 | inconclusive | inconclusive | False |
| O1 | 50000 | multi | 1 | `indep_rustc_debug_g` | 10.401922 | 9.767985 | 11.405433 | inconclusive | inconclusive | False |
| O1 | 50000 | multi | 1 | `paired_rustc_debug_g` | 10.401922 | 9.882343 | 11.348482 | inconclusive | inconclusive | False |
| O1 | 50000 | single | 1 | `indep_rustc_debug_g` | 10.332198 | 9.900656 | 10.841408 | inconclusive | inconclusive | False |
| O1 | 50000 | single | 1 | `paired_rustc_debug_g` | 10.332198 | 9.750253 | 10.907770 | inconclusive | inconclusive | False |

## Scope, Edit Definitions, and Resource-Accounting Notes

- Synthetic programs: generated deterministically by `scripts/gen_source.py` (each ~59-line unit contains a struct, `impl`, `Mixer`/`Reducer` trait impls, leaf function, `for`/`while` loops, `enum Op`/`match`, generic calls, and a closure). Results apply to this feature mix, not arbitrary production codebases.
- Exact body edit (`rattle_inc_body`, `rattle_watch_body`, `cargo_dev_inc_body`): inside `f_0_leaf` (`src/main.rs` for `single`, `src/u000.rs` for `multi`) at `// EDIT_BODY_MARKER`, adds `0x12345` (mod `2^64`) to the hex `u64` multiplier constant in `x.wrapping_mul(0x<hex>u64).rotate_left(<r1>u32)` without altering signatures or struct layouts.
- Exact shared-structure edit (`rattle_inc_dep`, `cargo_dev_inc_dep`): replaces the `// EDIT_DEP_STATE_BEGIN` to `// EDIT_DEP_STATE_END` block (`src/main.rs` for `single`, `src/common.rs` for `multi`) to add field `pub e: u64` to `pub struct State`, initialize it in `State::new`, and fold it into `State::mix` and `State::finalize`. Every generated unit references `State`.
- `--unproved` builds: all Rattle compilations pass `--unproved` in the Rust dialect (`.rs`), skipping AnTT proof checking.
- Debug-information differences: Rattle emits function names without line or unwind tables; `rustc_debug_g` passes `-g` while `rustc_debug_nog` omits `-g`.
- Persistent sessions vs Cargo overhead: `rattle_inc_*` and `rattle_watch_body` reuse a persistent compiler process, whereas `cargo_dev_cold` and `cargo_dev_inc_*` invoke `cargo build --offline` per measurement.
- Pinning: CPU mapping from metadata `{'1': '0', '8': '0,2,4,6,8,10,12,14'}` (observed `[('1', '0'), ('8', '0,2,4,6,8,10,12,14')]`).
- Locking: `atomic_o_creat_excl` held from before crate generation through atomic output promotion.
- Resource accounting (`wait4_rusage`): wait4() rusage over the measure_rss child tree; ru_maxrss retains the wrapper's pre-exec RSS high-water mark if the child uses less.
- Resource accounting (`proc_pid_stat_plus_session_vmhwm`): /proc/<pid>/stat utime+stime deltas cover the persistent compiler PID only (excluding reaped children; Rattle links internally). VmHWM is the session-wide peak RSS including the unmeasured initial build.
- Virtualization (`wsl2`): WSL2 virtualizes topology and hides physical P/E-core placement, cpufreq governors, and hardware PMU counters.
