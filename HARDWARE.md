# Hardware & Environment Specifications

All measurements were collected inside WSL2 (Ubuntu 26.04 LTS) on a single workstation, staged on native ext4 (`~/rattlebench-run`) rather than `/mnt/c` (9P) to eliminate host-guest filesystem overhead.

## Host & VM
| Component | Specification |
|---|---|
| Host OS | Microsoft Windows 11 Home (10.0.26300) |
| Virtualization | WSL2 (`6.6.114.1-microsoft-standard-WSL2`, x86_64) |
| CPU | 12th Gen Intel(R) Core(TM) i9-12900K (Alder Lake, 8P + 8E cores, 24 logical processors, base 3.2 GHz) |
| Host RAM | 32 GB DIMMs (`31.75 GiB` usable) |
| WSL2 Visible RAM | ~19 GiB (16 GiB swap) |
| Disk (WSL2 `/`) | 1007 GiB ext4 (~862 GiB free) |
| CPU Affinity | `sched_setaffinity(cpu=0)` inside static C `measure_rss` wrapper |

> **Virtualization caveat:** WSL2 reports `Core(s) per socket: 12, Thread(s) per core: 2` and does not expose `cpufreq` sysfs scaling governors or hardware PMU counters (`perf`). Physical P-core vs. E-core placement of vCPU 0 cannot be directly verified from inside WSL2, and vCPU 0 also services guest interrupts. Sequential shuffled interleaved execution is used to detect and cancel transient drift.

## Toolchains
| Language / Tool | Version | Source / Provenance |
|---|---|---|
| Rattle | commit `3237c1496bb7566637d2bacf51c67d8c984d4e56` | Prebuilt `x86_64-unknown-linux-musl` binary from [`suryarajendhran/rattle-builds`](https://github.com/suryarajendhran/rattle-builds/releases/tag/rattle-3237c1496) (unofficial, SHA-256 matched, not independently rebuilt; stored in separate directory `~/rattle-isolated/`, not a security sandbox) |
| Rust | `rustc 1.100.1 (20ddd0171 2026-11-25)` | Official `rustup` stable (`x86_64-unknown-linux-gnu`) |
| C++ | `g++ (Ubuntu 15.2.0-16ubuntu1) 15.2.0` | Ubuntu system package |
| Go | `go1.27.5 linux/amd64` | Official `go.dev` release tarball |
| Bazel | `9.3.1` (pinned by Rattle's `.bazelversion`; downloaded directly and SHA-256 verified in v1.0.1 setup script, without Bazelisk) | Used once to build Rattle stdlib `.rti`/`.rts`/`.rtb` code artifacts |
| Python | `3.14.4` | Ubuntu system package (benchmark harness & analysis) |

Full machine-readable environment metadata (hostname redacted) is preserved in [`results/raw/env.json`](results/raw/env.json).
