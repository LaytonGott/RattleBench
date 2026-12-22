# Security Policy

## Reporting a Vulnerability

Do not open a public GitHub issue for security vulnerabilities.

Use GitHub Private Vulnerability Reporting on `LaytonGott/RattleBench` (Repository -> **Security** -> **Report a vulnerability**) to submit reports privately to the maintainers. If Private Vulnerability Reporting is not yet visible, contact the repository owner directly before disclosing details publicly.

Include a minimal reproduction, affected commit or tag, and expected vs. observed behavior.

## Supported Versions

| Version | Status |
|---|---|
| `>= v1.0.1` | Supported for security and integrity fixes |
| `v1.0.0` | Unsupported (shipped unhardened installer; upgrade to `v1.0.1+`) |
| `< v1.0.0` | Unsupported |

## Trust Model and Provenance Limitations

RattleBench ships read-only Python analysis scripts and benchmark sources. Verifying the published results requires only the Python 3 standard library and performs no network requests.

Running the optional toolchain installer (`scripts/setup_wsl.sh`) involves important trust boundaries:

- **Not a security sandbox:** Placing Rattle in `~/rattle-isolated` uses a separate directory only. Everything executed by the installer or benchmark runners runs with your full user-account access. Use a disposable VM or unprivileged container without credentials or mounted personal files.
- **Unofficial Rattle binaries (opt-in only):** Starting in v1.0.1, `scripts/setup_wsl.sh` refuses to download prebuilt binaries from `suryarajendhran/rattle-builds` unless `--allow-unofficial-rattle-binaries` is passed explicitly. Those binaries are described by the builder as unmodified and reproducible, have no GitHub/SLSA attestations, and have not been independently verified by RattleBench.
- **Source build alternative:** Use `bash scripts/setup_wsl.sh --skip-rattle-binaries --yes` to install pinned official toolchains (including direct SHA-256-verified Bazel `9.3.1`) and the pinned `anthropics/rattle` source checkout, install the musl target under `antt/` for its pinned `nightly-2026-08-15` toolchain (`cd ~/rattle-isolated/rattle/antt && rustup target add x86_64-unknown-linux-musl`), build from source in `~/rattle-isolated/rattle/rattle/` via `./bootstrap.sh` (4 to 6 hours on 12 cores, 32 GiB RAM), build the stdlib with `~/.rattlebench-tools/bazel/9.3.1/bazel` (defaults to `--define checked=off`), and run benchmarks with `--allow-custom-rattle`. See [REPRODUCIBILITY.md](REPRODUCIBILITY.md).
- **Upstream Rattle:** Upstream describes Rattle as an unaudited research preview not intended for untrusted or malicious code.
- **Pinned official downloads:** `rustup-init`, Go, and Bazel (direct download, verified before every run and executed by absolute path; Bazelisk removed in v1.0.1) are pinned by version and SHA-256 hash verified from official vendor endpoints. Note that `rustup` fetches both the `1.100.1` benchmark Rust toolchain and AnTT's `nightly-2026-08-15` toolchain using rustup's own verification rather than hashes embedded in this repository. These pins protect against subsequent tampering, not against compromise of the upstream vendor itself.
- **Workloads and contributions:** Compiled workloads run without a sandbox, network isolation, or cgroup limits. Maintainers and users should review workload source code before building and run unreviewed contributions only inside a disposable VM or container.
