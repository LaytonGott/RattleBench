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
      CPU_ARG="$2"
      shift 2
      ;;
    --wrapper-link)
      WRAPPER_LINK="$2"
      shift 2
      ;;
    --rattle-root)
      RATTLE_ROOT_ARG="$2"
      shift 2
      ;;
    *)
      shift
      ;;
  esac
done

export RB_CPU_ARG="$CPU_ARG"
export RB_WRAPPER_LINK="$WRAPPER_LINK"
export RB_RATTLE_ROOT="$RATTLE_ROOT_ARG"

python3 - <<'PY'
import datetime
import json
import os
import subprocess
from pathlib import Path

KNOWN_RATTLE_SHA256 = "f33002fbf311d44a0c1d4df229dbcbed5bdb06e401a992fb12f615fdc35747e0"


def run(cmd):
    try:
        return subprocess.check_output(cmd, shell=True, stderr=subprocess.STDOUT, text=True).strip()
    except Exception as e:
        return f"ERROR: {e}"


uname_r = run("uname -r")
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

rattle_commit = run(f"git -C '{rattle_repo}' rev-parse HEAD") if (rattle_repo / ".git").exists() else "unavailable"
rattle_sha = run(f"sha256sum '{rattle_bin}' | awk '{{print $1}}'") if rattle_bin.exists() else "unavailable"
if rattle_sha == KNOWN_RATTLE_SHA256:
    rattle_source = (
        "https://github.com/suryarajendhran/rattle-builds (release rattle-3237c1496, "
        "unofficial unmodified build of anthropics/rattle@3237c1496bb7566637d2bacf51c67d8c984d4e56)"
    )
elif rattle_sha == "unavailable":
    rattle_source = "unavailable"
else:
    rattle_source = "local or custom rattle binary (sha256 differs from release rattle-3237c1496)"

bazel_ver = run(f"cd '{rattle_root}' && bazel --version") if rattle_root.exists() else run("bazel --version")
virt_note = "; WSL2 P/E placement not directly observable" if is_wsl else ""
aff_desc = f"sched_setaffinity(cpu={cpu_arg}) inside {wrapper_link} C measure_rss wrapper (single CPU{virt_note})"

info = {
    "timestamp_utc": datetime.datetime.now(datetime.timezone.utc).isoformat(),
    "hostname": "redacted",
    "platform": plat,
    "kernel": f"{uname_r} x86_64 GNU/Linux ({plat})",
    "os_release": run("grep '^PRETTY_NAME=' /etc/os-release | cut -d= -f2-"),
    "cpu_model": run("lscpu | awk -F: '/Model name/{print $2; exit}' | xargs"),
    "cpu_logical": run("nproc"),
    "cpu_lscpu": run("lscpu | grep -E 'Architecture|Model name|CPU\\(s\\)|Thread|Core|Socket|L1|L2|L3|Flags'"),
    "memory_human": run("free -h"),
    "disk": run("df -h /"),
    "compilers": {
        "gcc": run("g++ --version | head -n 1"),
        "rustc": run("rustc --version"),
        "cargo": run("cargo --version"),
        "go": run("go version"),
        "bazel": bazel_ver,
        "rattle_commit": rattle_commit,
        "rattle_sha256": rattle_sha,
        "rattle_source": rattle_source,
        "python": run("python3 --version"),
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
