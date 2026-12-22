# Status

## Completed

- Environment inspection (Windows 11 + WSL2 Ubuntu 26.04 LTS, Intel Core i9-12900K, 32 GB host RAM)
- Toolchain setup: Rust 1.100.1, Go 1.27.5, GCC 15.2.0, Bazelisk 1.x launcher (pinned to `v1.31.0` in v1.0.1; Bazel `9.3.1` pinned), separate-directory Rattle `3237c1496` (not a security sandbox)
- Six core workloads (`01_matmul` through `06_imageproc`) and three standard library extras (`extra_hashmap_stdlib`, `extra_hashmap_siphash`, `extra_sort_stdlib`)
- Reference benchmark run (864 rows, all warmups and measured runs validated, pixel `max_abs_diff = 0`)
- Overwrite protection in `run_benchmarks.py` and `analyze.py` (`--check` and `--update-reference`)
- Regression tests (`tests/test_suite.py`), `.gitattributes`, and `.github/workflows/ci.yml`
- Technical audit resolutions documented in [AUDIT.md](AUDIT.md)
- Three-session validation study (`validation/`), binary ELF comparison (49/49 zero logic diffs), and canonical workload-stratified paired bootstrap in `analyze.py` (previous outputs archived in `archive/shared_index_bootstrap/`)
- Block-resampling sensitivity analysis for 3-rep blocks in `validation/scripts/analyze_validation.py`
- Retired legacy Matplotlib charts and `visualize.py`; promoted `charts/performance_index.{png,svg}` generated from full-precision `results/summary.json` via `scripts/render_hero.py`
- Added reproducible disassembly FMA audit (`scripts/audit_fma.py`, `validation/fma_audit.json`)
- Simplified `README.md` with embedded hero graphic and visual examples (`results/images/`)
- Published publicly on GitHub at `LaytonGott/RattleBench` and tagged `v1.0.0` (`02cdfb6c8b802e92c04ea9ec14c93a3094240a03`)
- Security hardening branch (`v1.0.1` candidate): opt-in third-party binaries, pinned official toolchain hashes, `SECURITY.md`, offline installer tests, independent raw checksum validation, SHA-pinned CI actions, and hardened helper scripts

## Open

- Applying GitHub repository protections (private vulnerability reporting, `main` and `v*` rulesets) and publishing `v1.0.1` after review
- Independent rebuild and attestation of `anthropics/rattle@3237c1496`
