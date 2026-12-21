# Compile latency: preregistration

Registered 2026-12-20 by the research lead, before the official run. The harness was built and smoke-tested by a delegated worker (see README.md). The smoke results are non-reportable and play no part in the decisions below.

## Objectives under test (upstream README, quoted)

- O1: "Rattle aims for 10x faster debug builds than Rust".
- O2: "... less than 100ms from an edit to a binary in incremental mode".

## Comparisons

All programs are matched single-crate sources that both rustc 1.100.1 and Rattle's Rust dialect accept and that print the same checksum, from `gen_source.py`. Sizes are about 1k, 5k, 20k and 50k lines, in single-file and multi-file layouts. Core budgets are 1 vCPU (vCPU 0) and 8 vCPUs (even vCPUs 0 to 14), applied identically to both tools.

- O1 primary: `rattle_debug_cold` (`rattle build --unproved`, no `-O3`) against `rustc_debug_g` (`rustc -C opt-level=0 -g`). Secondary: against `cargo_dev_cold` (cargo dev profile, fresh target) and `rustc_debug_nog`.
- O2 primary: `rattle_inc_body` (one-function body edit in an `--incremental` session). Secondary: `rattle_inc_dep` (an edit to a struct that every unit uses) and `rattle_watch_body`. Rust reference points: `cargo_dev_inc_body` and `cargo_dev_inc_dep`.

## Decision rules (per size, layout and core budget)

Use medians over 10 measured repetitions, with 2 warmups, and a 95% bootstrap CI (5,000 resamples).

- O1 is **met** at a configuration if the CI of the ratio of medians (Rust over Rattle) lies entirely at or above 10.
- O1 is **not met** if the CI lies entirely below 10.
- Otherwise O1 is **inconclusive** at that configuration.
- O2 is **met** if the CI of the `rattle_inc_body` median lies entirely below 100 ms.
- O2 is **not met** if the CI lies entirely above 100 ms.
- Otherwise O2 is **inconclusive**.

Each configuration is reported separately. No overall verdict is formed by pooling sizes, since the objectives do not state a program size.

## Controls and caveats recorded in advance

- Host: the measurement lock is held during the run. The Windows CPU telemetry logger keeps running, and rows are joined to it by `start_epoch_ms` and `end_epoch_ms`. Rows that overlap host CPU above 30% are flagged, never dropped.
- Prebuilt libraries: Rattle uses prebuilt `.rti` interfaces of its standard library, and rustc uses its prebuilt `std` rlibs. Neither rebuilds its standard library. Before the run, I check whether `rattle build --unproved` reads or writes any persistent cache outside its output path, which would make "cold" warm.
- Linking: rustc links through the system linker (`cc`); Rattle links internally. Both are measured end to end, as a user experiences them.
- A generated program is not a real codebase. The results apply to this generator's mix of features.

## Pre-run check: persistent cache (done 2026-12-20 00:46 CST)
- No ~/.cache/rattle, ~/.rattle* or ~/.config/rattle* exists.
- The compiler binary (static-pie, 111,869,920 bytes, BuildID a50cdbd3...) contains no strings matching ^/tmp, TMPDIR or HOME, and none matching XDG_CACHE, .cache/, RATTLE_CACHE or cache_dir.
- strace is not installed, so file writes at run time were not traced. Conclusion: no evidence of a cross-invocation cache; cold runs are treated as cold. Residual risk: OS page cache (warm file reads), which the warmups make uniform across tools.
