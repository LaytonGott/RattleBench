# P1 Compile-Latency Amendments and Harness Audit

> Note: This pre-run audit document is preserved as part of the historical record from before the official P1 measurement. See [README.md](README.md) and [ANALYSIS.md](ANALYSIS.md) for the completed official run and post-run analysis updates.

Frozen protocol: `PREREG.md` (unchanged). This document records the bug fix and audit findings for `run_p1.py` prior to any official P1 measurement. No official P1 run or S2 trial has been launched.

## Amendment 1: Unambiguous `--cpu-spec` Parsing (2026-12-21)

- **Defect found:** `resolve_cpu_specs` split `--cpu-spec` on `,`, so the documented eight-core argument `--cpu-spec 1:0,8:0,2,4,6,8,10,12,14` split into `["1:0", "8:0", "2", "4", "6", "8", "10", "12", "14"]`. Tokens without `:` were silently skipped, reducing the eight-core mapping to CPU `0` only.
- **Fix applied:** `parse_cpu_list` and `resolve_cpu_specs` now require `;` between multiple `cores:cpulist` entries inside one `--cpu-spec` string (or repeatable `--cpu-spec` flags). Example: `--cpu-spec "1:0;8:0,2,4,6,8,10,12,14"`.
- **Strict validation:** rejects ambiguous `:` inside a cpulist, empty entries/tokens, non-integer or negative CPU IDs, reversed ranges, duplicate CPUs, duplicate or non-positive core counts, core counts absent from `--cores`, CPU IDs outside `os.sched_getaffinity(0)`, and any mismatch where `len(cpus) != cores`.
- **Prior smoke checks:** `smoke_results/` used `--cpu-spec 1:12,8:12-19` (a hyphen range without commas), which did not trigger the comma-splitting defect. Those files remain non-reportable smoke checks.
- **Documented command updated:** `README.md` now uses `--cpu-spec "1:0;8:0,2,4,6,8,10,12,14"`, matching `PREREG.md` (1 vCPU = vCPU 0; 8 vCPUs = even vCPUs 0 to 14).

## Timing Boundary Audit (`run_p1.py` and `measure_rss.c`)

1. **Wrapped cold/cargo modes (`run_wrapped`):**
   - `measure_rss.c` records `CLOCK_MONOTONIC` from before `fork()` to after `wait4()`, wrapping `execvp()` of the compiler while excluding `taskset` and Python subprocess startup.
   - **Hardened:** if `exit_code == 0` and `RB_WALL_NS=` is absent, `run_wrapped` now raises `RuntimeError` instead of silently falling back to outer `subprocess.run` wall time.
   - `verify_binary` runs outside `measure_rss` and is excluded from `wall_ns`.
2. **Cargo incremental modes (`cargo_dev_inc_body`, `cargo_dev_inc_dep`):**
   - Initial warm build runs unmeasured; `time.sleep(0.05)` and `write_fsync` run before the measured `run_wrapped` rebuild. Clean.
3. **Rattle `--incremental` modes (`rattle_inc_noop_overhead`, `rattle_inc_body`, `rattle_inc_dep`):**
   - `time.sleep(0.05)` and `write_fsync` complete before `t0`. `t0..t1` (`time.perf_counter_ns()`) spans `os.write("\n")` through unbuffered `select` + `os.read` of `"ok\n"`.
   - **Boundary asymmetry vs. `--watch`:** `rattle_inc_*` excludes the `fsync` file write, whereas `rattle_watch_body` starts `t0` before `write_fsync` and therefore includes `fsync` plus watch polling latency. Keep this distinction explicit when reporting O2 secondary metrics.
   - `user_s`/`sys_s` are `/proc/<pid>/stat` deltas for the persistent compiler PID only (excluding any reaped children; Rattle links internally). `max_rss_kb` is session `VmHWM`, which includes the initial unmeasured build.
   - **Pipe deadlock risk (unfixed, low-risk for small outputs):** `proc.stderr` is piped and only read after `proc.wait()`; if Rattle emits more than 64 KiB of warnings/errors on stderr during an incremental or watch session, the child can block.
4. **Telemetry join window (`start_epoch_ms`, `end_epoch_ms`):**
   - Uses wall-clock UTC `time.time_ns() // 1_000_000` (distinct from monotonic `wall_ns`), wrapping the entire `run_one(...)` call including `copy_crate`, unmeasured initial warm builds (for incremental/watch modes), `verify_binary`, and `shutil.rmtree`. Therefore the telemetry window is strictly wider than the timed compile window and is conservative for host-CPU flagging.

## Measurement-Lock and Output-Collision Audit

1. **TOCTOU / polling-only lock:** `wait_for_lock` only checks `lock_path.exists()` and sleeps; it never acquires or holds `MEASUREMENT_LOCK` atomically (`O_CREAT | O_EXCL` or `flock`). Two processes starting when the lock is absent can run concurrently, and a lock created mid-`run_one` is not detected until the next mode starts.
2. **Pre-generation unchecked:** base crate generation (`gs.generate`) runs after the initial lock wait, without holding a lock.
3. **Unlogged bypass:** passing `--wait-lock ""` disables polling even when `--label official` is set, and `env_meta.json` does not record `--wait-lock` or lock ownership.
4. **Output collision risk:** `args.out_dir.mkdir(parents=True, exist_ok=True)` overwrites existing `results.csv`, `env_meta.json`, and `summary.json` if `--out-dir` is reused.
5. **Pre-launch requirement (resolved by Amendment 2 below):** replaced with atomic exclusive lock acquisition, staged atomic output promotion, and failed-run evidence preservation.

## Amendment 2: Measurement Hardening (2026-12-21)

Resolves all harness blockers identified in Amendment 1 prior to any official P1 measurement. `PREREG.md` remains untouched.

- **Atomic exclusive measurement lock (`MeasurementLock`):** acquires `MEASUREMENT_LOCK` via `os.open(O_CREAT | O_EXCL | O_WRONLY)` with JSON owner metadata (`pid`, `token`, `host`, `platform`, `label`, `out_dir`, `started_utc`, `started_epoch_ms`, `cmdline`). Held continuously from before base crate generation through atomic output promotion (or failure-evidence saving), with ownership checks before each mode and token-verified release inside `finally`. Handles `SIGTERM`/`SIGINT` cleanly. `--label official` rejects empty `--wait-lock ""`.
- **Safe crash recovery (`--recover-stale-lock`):** default behavior never removes an existing lock. Opt-in recovery requires valid metadata, matching `socket.gethostname()`, and a confirmed-dead PID (`pid_is_alive(pid) is False`), then atomically renames the lock aside and re-verifies token/PID before deletion (refusing corrupt, live, or cross-host locks).
- **Collision-proof output promotion and failure preservation:** refuses any existing non-empty `--out-dir` or regular file before acquiring the lock, and re-checks under the lock. Stages `env_meta.json`, `results.csv`, and `summary.json` in a unique sibling `.<name>.stage_*` directory, verifies row count completeness, and promotes via `os.replace()`. On any exception or signal, preserves partial artifacts plus `failure.json` in a unique `<name>.failed_<timestamp>_*` sibling directory without creating a partial `--out-dir`.
- **Concurrent stderr draining (`StderrDrainer`):** drains child `stderr` continuously on a daemon thread (capturing up to `256 KiB` in memory while counting total bytes and flagging `stderr_truncated=true`) in both `run_rattle_incremental` and `run_rattle_watch`, eliminating pipe-buffer deadlocks.
- **Separated timing boundaries and telemetry windows:** `results.csv` now records:
  - `wall_ns`: primary per-mode latency matching `PREREG.md` (`measure_rss` `RB_WALL_NS` for cold/cargo modes; trigger-to-`ok\n` for `rattle_inc_*`; `fsync`-start-to-`ok\n` for `rattle_watch_body`).
  - `compiler_wall_ns`: compiler-only / trigger-to-`ok\n` latency excluding `fsync` (for `rattle_watch_body`, post-`fsync` wait lower bound since rebuilding can start during `write_fsync`).
  - `fsync_ns`: `write_fsync` duration (`0` for non-edit modes).
  - `edit_to_bin_ns`: complete edit-to-binary latency including `fsync` for edit modes.
  - `timing_boundary` and `resource_scope`: explicit per-row descriptors (`wait4_rusage` vs. `proc_pid_stat_plus_session_vmhwm`).
  - `start_epoch_ms`/`end_epoch_ms`: narrow timed-region UTC epoch window; `outer_start_epoch_ms`/`outer_end_epoch_ms`: full `run_one()` UTC epoch window.
- **Summary and metadata:** `summary.json` reports medians for `wall_ms`, `compiler_wall_ms`, `fsync_ms`, and `edit_to_bin_ms`. `env_meta.json` records `expected_total_rows`, `lock_info`, `timing_boundaries`, and `resource_accounting_limitations`.
- **Remaining non-harness blockers before official P1 execution:** quiet-host power plan / host activity gating (owner decision), and physical WSL2 topology limits (vCPU pinning hides P/E-core placement, `cpufreq`, and PMU counters). Also note: `rattle_phase_profile.py` is a diagnostic script and was not modified in this pass.
