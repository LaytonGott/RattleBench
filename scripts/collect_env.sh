#!/usr/bin/env bash
set -euo pipefail
TOOLS_DIR="${RATTLEBENCH_TOOLS_DIR:-$HOME/.rattlebench-tools}"
export PATH="$TOOLS_DIR/bin:$HOME/.cargo/bin:$HOME/.local/bin:$PATH"

CPU_ARG="0"
WRAPPER_LINK="unknown"
RATTLE_ROOT_ARG="${RATTLEBENCH_RATTLE_ROOT:-$HOME/rattle-isolated/rattle/rattle}"

while [ $# -gt 0 ]; do
  case "$1" in
    --cpu)
      if [ $# -lt 2 ]; then
        echo "ERROR: --cpu requires a value" >&2
        exit 2
      fi
      CPU_ARG="$2"
      shift 2
      ;;
    --wrapper-link)
      if [ $# -lt 2 ]; then
        echo "ERROR: --wrapper-link requires a value" >&2
        exit 2
      fi
      WRAPPER_LINK="$2"
      shift 2
      ;;
    --rattle-root)
      if [ $# -lt 2 ]; then
        echo "ERROR: --rattle-root requires a value" >&2
        exit 2
      fi
      RATTLE_ROOT_ARG="$2"
      shift 2
      ;;
    *)
      echo "ERROR: Unknown argument: $1" >&2
      exit 2
      ;;
  esac
done

export RB_CPU_ARG="$CPU_ARG"
export RB_WRAPPER_LINK="$WRAPPER_LINK"
export RB_RATTLE_ROOT="$RATTLE_ROOT_ARG"

python3 - <<'PY'
import datetime
import hashlib
import json
import os
import re
import subprocess
from pathlib import Path

KNOWN_RATTLE_SHA256 = "f33002fbf311d44a0c1d4df229dbcbed5bdb06e401a992fb12f615fdc35747e0"


def run_args(cmd, cwd=None):
    try:
        return subprocess.check_output(
            cmd, cwd=cwd, stderr=subprocess.STDOUT, text=True
        ).strip()
    except Exception as exc:
        return f"ERROR: {exc}"


def sha256_file(path: Path) -> str:
    h = hashlib.sha256()
    with path.open("rb") as f:
        while True:
            chunk = f.read(1 << 20)
            if not chunk:
                break
            h.update(chunk)
    return h.hexdigest()


uname_r = run_args(["uname", "-r"])
proc_ver = ""
if Path("/proc/version").exists():
    proc_ver = Path("/proc/version").read_text(encoding="utf-8", errors="replace").lower()
is_wsl2 = ("wsl2" in uname_r.lower()) or ("microsoft-standard-wsl2" in proc_ver)
is_wsl = is_wsl2 or ("microsoft" in uname_r.lower()) or ("wsl" in proc_ver)
if is_wsl2:
    plat = "WSL2"
elif is_wsl:
    plat = "WSL"
else:
    plat = "Linux"

cpu_arg = os.environ.get("RB_CPU_ARG", "0")
wrapper_link = os.environ.get("RB_WRAPPER_LINK", "unknown")
rattle_root = Path(os.environ.get("RB_RATTLE_ROOT", ""))
rattle_repo = rattle_root.parent
rattle_bin = rattle_root / "build" / "rattle"

rattle_commit = (
    run_args(["git", "-C", str(rattle_repo), "rev-parse", "HEAD"])
    if (rattle_repo / ".git").exists()
    else "unavailable"
)
rattle_sha = sha256_file(rattle_bin) if rattle_bin.is_file() else "unavailable"
if rattle_sha == KNOWN_RATTLE_SHA256:
    rattle_source = (
        "https://github.com/suryarajendhran/rattle-builds (release rattle-3237c1496, "
        "described by the builder as unmodified and reproducible; not independently verified by RattleBench)"
    )
elif rattle_sha == "unavailable":
    rattle_source = "unavailable"
else:
    rattle_source = "local or custom rattle binary (sha256 differs from release rattle-3237c1496)"

bazel_ver = (
    run_args(["bazel", "--version"], cwd=str(rattle_root))
    if rattle_root.is_dir()
    else run_args(["bazel", "--version"])
)
virt_note = "; WSL2 P/E placement not directly observable" if is_wsl else ""
aff_desc = f"sched_setaffinity(cpu={cpu_arg}) inside {wrapper_link} C measure_rss wrapper (single CPU{virt_note})"

os_release = "unavailable"
os_rel_path = Path("/etc/os-release")
if os_rel_path.is_file():
    for line in os_rel_path.read_text(encoding="utf-8", errors="replace").splitlines():
        if line.startswith("PRETTY_NAME="):
            os_release = line.split("=", 1)[1]
            break

lscpu_full = run_args(["lscpu"])
cpu_model = "unavailable"
lscpu_lines = []
filter_re = re.compile(r"Architecture|Model name|CPU\(s\)|Thread|Core|Socket|L1|L2|L3|Flags")
for line in lscpu_full.splitlines():
    if cpu_model == "unavailable" and line.startswith("Model name:"):
        cpu_model = line.split(":", 1)[1].strip()
    if filter_re.search(line):
        lscpu_lines.append(line)

gcc_first = run_args(["g++", "--version"]).splitlines()[0] if run_args(["g++", "--version"]) else "unavailable"

info = {
    "timestamp_utc": datetime.datetime.now(datetime.timezone.utc).isoformat(),
    "hostname": "redacted",
    "platform": plat,
    "kernel": f"{uname_r} x86_64 GNU/Linux ({plat})",
    "os_release": os_release,
    "cpu_model": cpu_model,
    "cpu_logical": run_args(["nproc"]),
    "cpu_lscpu": "\n".join(lscpu_lines),
    "memory_human": run_args(["free", "-h"]),
    "disk": run_args(["df", "-h", "/"]),
    "compilers": {
        "gcc": gcc_first,
        "rustc": run_args(["rustc", "--version"]),
        "cargo": run_args(["cargo", "--version"]),
        "go": run_args(["go", "version"]),
        "bazel": bazel_ver,
        "rattle_commit": rattle_commit,
        "rattle_sha256": rattle_sha,
        "rattle_source": rattle_source,
        "python": run_args(["python3", "--version"]),
    },
    "flags": {
        "cpp": "g++ -std=c++20 -O3 -DNDEBUG -march=x86-64-v3",
        "cpp_nofma": "g++ -std=c++20 -O3 -DNDEBUG -march=x86-64-v3 -ffp-contract=off",
        "rust": "rustc --edition 2024 -C opt-level=3 -C target-cpu=x86-64-v3 -C debug-assertions=no",
        "rust_oc": "rustc --edition 2024 -C opt-level=3 -C target-cpu=x86-64-v3 -C debug-assertions=no -C overflow-checks=on",
        "go": "GOAMD64=v3 go build",
        "rattle_o3": "rattle build --unproved -O3 --no-debug-assertions <crate>",
        "rattle_o3_wp": "rattle build --unproved -O3 --whole-program --no-debug-assertions <crate>",
    },
    "cpu_affinity": aff_desc,
    "wrapper_link_mode": wrapper_link,
    "rattle_build_note": "Prebuilt stdlib .rti/.rts/.rtb artifacts reused from Bazel --define checked=take; workload builds run with --unproved.",
}
print(json.dumps(info, indent=2))
PY
