#!/usr/bin/env python3
"""Lightweight 1 Hz WSL2 telemetry sampler (minimal overhead, stdlib only)."""
import argparse
import time
from datetime import datetime, timezone
from pathlib import Path


def read_proc_stat():
    lines = Path("/proc/stat").read_text(encoding="utf-8").splitlines()
    out = {}
    ctxt = 0
    intr = 0
    procs_running = 0
    for line in lines:
        if line.startswith("cpu "):
            out["all"] = [int(x) for x in line.split()[1:]]
        elif line.startswith("cpu0 "):
            out["cpu0"] = [int(x) for x in line.split()[1:]]
        elif line.startswith("ctxt "):
            ctxt = int(line.split()[1])
        elif line.startswith("intr "):
            intr = int(line.split()[1])
        elif line.startswith("procs_running "):
            procs_running = int(line.split()[1])
    out["ctxt"] = ctxt
    out["intr"] = intr
    out["procs_running"] = procs_running
    return out


def cpu_busy_pct(prev, curr):
    dp = [c - p for p, c in zip(prev, curr)]
    total = sum(dp)
    if total <= 0:
        return 0.0, 0.0, 0.0
    idle = dp[3] + (dp[4] if len(dp) > 4 else 0)
    iowait = dp[4] if len(dp) > 4 else 0
    steal = dp[7] if len(dp) > 7 else 0
    busy = 100.0 * (total - idle) / total
    return busy, 100.0 * iowait / total, 100.0 * steal / total


def read_mem_avail_mb():
    for line in Path("/proc/meminfo").read_text(encoding="utf-8").splitlines():
        if line.startswith("MemAvailable:"):
            return int(line.split()[1]) / 1024.0
    return 0.0


def main():
    p = argparse.ArgumentParser()
    p.add_argument("--out-csv", required=True)
    p.add_argument("--duration", type=float, default=0.0)
    p.add_argument("--stop-file", default="")
    p.add_argument("--interval", type=float, default=1.0)
    args = p.parse_args()

    out_path = Path(args.out_csv)
    out_path.parent.mkdir(parents=True, exist_ok=True)
    stop_path = Path(args.stop_file) if args.stop_file else None

    header = (
        "ts_utc,epoch_ms,wsl_cpu_total_pct,wsl_cpu0_pct,wsl_iowait_pct,wsl_steal_pct,"
        "wsl_ctxt_per_s,wsl_intr_per_s,wsl_procs_running,wsl_load1,wsl_load5,wsl_mem_avail_mb\n"
    )
    prev = read_proc_stat()
    t_prev = time.monotonic()
    t_start = t_prev

    with out_path.open("w", encoding="utf-8", newline="\n") as f:
        f.write(header)
        f.flush()
        while True:
            if stop_path and stop_path.exists():
                break
            if args.duration > 0 and (time.monotonic() - t_start) >= args.duration:
                break
            time.sleep(args.interval)
            curr = read_proc_stat()
            t_curr = time.monotonic()
            dt = max(1e-6, t_curr - t_prev)
            busy_all, iowait_all, steal_all = cpu_busy_pct(prev["all"], curr["all"])
            busy_0, _, _ = cpu_busy_pct(prev["cpu0"], curr["cpu0"])
            ctxt_s = (curr["ctxt"] - prev["ctxt"]) / dt
            intr_s = (curr["intr"] - prev["intr"]) / dt
            load_parts = Path("/proc/loadavg").read_text(encoding="utf-8").split()
            mem_mb = read_mem_avail_mb()
            now = datetime.now(timezone.utc)
            ts = now.strftime("%Y-%m-%dT%H:%M:%S.%f")[:-3] + "Z"
            epoch_ms = int(now.timestamp() * 1000)
            f.write(
                f"{ts},{epoch_ms},{busy_all:.3f},{busy_0:.3f},{iowait_all:.3f},{steal_all:.3f},"
                f"{ctxt_s:.1f},{intr_s:.1f},{curr['procs_running']},{load_parts[0]},{load_parts[1]},{mem_mb:.1f}\n"
            )
            f.flush()
            prev = curr
            t_prev = t_curr


if __name__ == "__main__":
    main()
