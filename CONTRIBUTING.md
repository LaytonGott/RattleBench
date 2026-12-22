# Contributing to RattleBench

RattleBench keeps comparisons small, auditable, and reproducible. Changes should improve fairness, correctness checking, or clarity rather than tuning one language in isolation.

## Fairness Rules

1. Use the exact same algorithm, data structures, deterministic PRNG seeds, constants, floating-point precision, and loop ordering across languages.
2. Keep core workloads (`workloads/`) free of hand-tuned SIMD intrinsics and external dependencies. Use standard library primitives only. Library-specific benchmarks belong in `extras/` and must be labeled accordingly.
3. Target `x86-64-v3` with standard release flags. Do not use PGO, unsafe/unchecked bypasses, or benchmark-specific flags. If a compiler enables an optimization by default (such as GCC's `-ffp-contract=fast`), document it and add a diagnostic variant when practical.
4. Compute and print a deterministic checksum derived from the full output to prevent dead-code elimination.
5. Keep core workloads single-threaded and pinned to one vCPU (`sched_setaffinity(0)`). Multi-threaded workloads belong in a separate suite.

## Adding a Workload

1. Add `workloads/<NN>_<name>/` containing:
   - `main.rs`: Rust 2024 source that compiles unmodified on both `rustc` and Rattle's `.rs` dialect.
   - `main.cpp`: matching C++20 port.
   - `main.go`: matching Go port.
2. Generate deterministic input before starting the internal timer. Print `WORKLOAD`, `TIME_NS`, `THROUGHPUT`, `THROUGHPUT_UNIT`, and `CHECKSUM` after stopping it.
3. Size the workload so the fastest language finishes in roughly 80 to 200 ms on a modern desktop core.
4. Register the workload in `CORE_WORKLOADS` in `run_benchmarks.py`, update `EXPECTED_CORE_WORKLOADS` (and `CORE_EXTRA_VARIANTS`, `SORT_WORKLOADS` or `PIXEL_WORKLOADS` where they apply) in `analyze.py`, and add validation rules in `tests/validate.py` and `tests/test_suite.py`.

## Adding a Language

- Implement all six core workloads (`01_matmul` through `06_imageproc`) with identical algorithms, seeds, and validated checksums.
- Record compiler version and flags in `scripts/collect_env.sh` and build rules in `run_benchmarks.py`.
- Document linking mode, overflow/bounds-check semantics, FP contraction defaults, and build-cache behavior.

## Correctness Requirements

- Integer and byte workloads must match checksums bit-for-bit across every warmup and measured repetition.
- Floating-point workloads must stay within documented tolerances (`rel_err < 1e-11` for `01_matmul`) and print raw `f64` diagnostics alongside quantized outputs.
- Visual workloads must write PPM files under `--dump`, `--dump-in`, and `--dump-out` for pixel-by-pixel comparison.
- Before opening a pull request, run every check that CI runs (see `.github/workflows/ci.yml`):
  - `test -f SECURITY.md`
  - `bash -n scripts/setup_wsl.sh`
  - `bash -n scripts/collect_env.sh`
  - `shellcheck -S warning scripts/setup_wsl.sh scripts/collect_env.sh` (if installed)
  - `python3 -m unittest discover -s tests -v`
  - `python3 -O -m unittest discover -s tests -v`
  - `python3 analyze.py --check`
  - `python3 analyze.py --results-dir validation/session_a --check`
  - `python3 analyze.py --results-dir validation/session_b --check`
  - `python3 validation/scripts/analyze_validation.py --check`
  - `python3 scripts/loo_sensitivity.py --check`
  - `python3 -m unittest discover -s compile_latency/scripts -p 'test_*.py' -v`
  - `python3 -O -m unittest discover -s compile_latency/scripts -p 'test_*.py' -v`
  - `python3 compile_latency/scripts/analyze_p1.py --check`

## Security When Reviewing or Running Workloads

Compiled workloads execute with no sandbox, network isolation, or cgroup limits. Before building or running any contributed or modified workload:

1. Read the full source code (including build inputs such as `#include`, `include_str!`, `env!`, and Go `//go:embed`).
2. Run unreviewed contributions only inside a disposable VM or unprivileged container without credentials or mounted personal files.
3. Report security issues privately as described in [SECURITY.md](SECURITY.md).

## Submitting Hardware Results

Local runs write to `runs/local_<UTC_timestamp>/` and do not modify `results/`. For hardware submissions from other systems:

- Include `env.json` (with hostname and username redacted), `runs.csv`, `compile_times.csv`, `binary_sizes.csv`, `validation.json`, and `summary.json`.
- If attaching failure diagnostics or lock files (`failure.json`, `MEASUREMENT_LOCK`) to an issue, redact usernames, hostnames, absolute home paths, and command-line arguments first.
- Note bare metal vs. virtualization, exact compiler versions or commit hashes, CPU governor/power mode, and any observed inter-session drift.
- Preserve every warmup and measured sample without removing outliers.
