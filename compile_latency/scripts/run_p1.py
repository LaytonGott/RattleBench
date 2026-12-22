#!/usr/bin/env python3
"""
P1 Compile-Time & Incremental Benchmark Harness (Rust vs Rattle).

Tests two Rattle design goals against Rust (rustc/cargo 1.100.1):
  1. "10x faster debug builds than Rust"
  2. "fast incremental builds, with less than 100ms from an edit to a binary
      in incremental mode"

Uses:
  - gen_source.py for deterministic matched .rs crates (single-file & multi-file)
  - Read-only copy of scripts/measure_rss.c compiled into scratch dir
  - taskset -c <cpulist> for identical CPU pinning across both tools
  - Strict correctness gate: every built binary must run and print the exact
    expected hex checksum (pre-edit or post-edit). Any mismatch is a hard error.
  - Randomized interleaved execution order per (size, layout, cores, rep) with
    fixed seed.
"""
import argparse
import csv
import datetime
import hashlib
import json
import os
import random
import select
import shutil
import signal
import socket
import subprocess
import sys
import tempfile
import threading
import time
import traceback
import uuid
from pathlib import Path

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))
import gen_source as gs  # noqa: E402

REPO_ROOT = HERE.parent.parent
DEFAULT_RATTLE_ROOT = Path.home() / "rattle-isolated" / "rattle" / "rattle"
DEFAULT_MEASURE_RSS_SRC = REPO_ROOT / "scripts" / "measure_rss.c"
DEFAULT_SCRATCH: Path | None = None
DEFAULT_LOCK = REPO_ROOT / "runs" / "MEASUREMENT_LOCK"
KNOWN_RATTLE_SHA256 = "f33002fbf311d44a0c1d4df229dbcbed5bdb06e401a992fb12f615fdc35747e0"
RATTLE_STDLIB_CRATES = ("core", "os", "access", "heap", "global", "alloc", "std")


def _redact_home(text: str) -> str:
    home = str(Path.home())
    if home and len(home) > 1:
        text = text.replace(home, "~")
    return text


def validate_scratch_dir(path: Path) -> Path:
    """Validate a user-supplied scratch parent on POSIX (no symlinks, foreign owner, or group/world write)."""
    import stat as _stat

    if path.is_symlink():
        raise ValueError(f"Refusing symlinked --scratch-dir: {path}")
    if path.exists():
        if not path.is_dir():
            raise ValueError(f"--scratch-dir exists and is not a directory: {path}")
        if os.name == "posix":
            st = os.lstat(path)
            if _stat.S_ISLNK(st.st_mode):
                raise ValueError(f"Refusing symlinked --scratch-dir: {path}")
            if st.st_uid != os.getuid():
                raise ValueError(
                    f"Refusing --scratch-dir owned by uid {st.st_uid} (expected {os.getuid()}): {path}"
                )
            if st.st_mode & 0o022:
                raise ValueError(
                    f"Refusing group- or world-writable --scratch-dir (mode {oct(st.st_mode & 0o777)}): {path}"
                )
    else:
        path.mkdir(parents=True, mode=0o700, exist_ok=True)
    return path.resolve()


def _harness_git_info(repo_root: Path) -> tuple[str, bool | None]:
    try:
        commit = subprocess.check_output(
            ["git", "-C", str(repo_root), "rev-parse", "HEAD"],
            stderr=subprocess.DEVNULL,
            text=True,
        ).strip()
        dirty = bool(
            subprocess.check_output(
                ["git", "-C", str(repo_root), "status", "--porcelain"],
                stderr=subprocess.DEVNULL,
                text=True,
            ).strip()
        )
        return commit, dirty
    except Exception:
        return "unavailable", None


def verify_rattle_provenance(rattle_root: Path, allow_custom: bool) -> dict:
    rattle_bin = rattle_root / "build" / "rattle"
    if not rattle_bin.is_file():
        raise SystemExit(f"Rattle binary not found: {rattle_bin}")
    rattle_sha = sha256_file(rattle_bin)
    is_known = rattle_sha == KNOWN_RATTLE_SHA256
    if not is_known and not allow_custom:
        raise SystemExit(
            f"Rattle binary SHA-256 ({rattle_sha}) does not match pinned release "
            f"({KNOWN_RATTLE_SHA256}). Refusing unverified binary; pass --allow-custom-rattle "
            "to run and record it as custom."
        )
    rti_hashes = {}
    missing_rtis = []
    for crate in RATTLE_STDLIB_CRATES:
        rti = rattle_root / "bazel-bin" / "library" / crate / f"{crate}.rti"
        if not rti.is_file():
            missing_rtis.append(str(rti))
        else:
            rti_hashes[crate] = sha256_file(rti)
    if missing_rtis:
        raise SystemExit(
            "Missing Rattle stdlib .rti file(s):\n  "
            + "\n  ".join(missing_rtis)
            + "\nBuild the stdlib first with Bazel (see REPRODUCIBILITY.md)."
        )
    return {
        "rattle_sha256": rattle_sha,
        "rattle_is_known_release": is_known,
        "stdlib_rti_sha256": rti_hashes,
    }

ALL_MODES = [
    ("rust", "rustc_debug_g"),
    ("rust", "rustc_debug_nog"),
    ("rust", "cargo_dev_cold"),
    ("rust", "cargo_dev_inc_body"),
    ("rust", "cargo_dev_inc_dep"),
    ("rust", "rustc_opt"),
    ("rust", "cargo_release_cold"),
    ("rattle", "rattle_debug_cold"),
    ("rattle", "rattle_o3_cold"),
    ("rattle", "rattle_inc_noop_overhead"),
    ("rattle", "rattle_inc_body"),
    ("rattle", "rattle_inc_dep"),
]

WATCH_MODES = [
    ("rattle", "rattle_watch_body"),
]

CSV_FIELDS = [
    "start_epoch_ms",
    "end_epoch_ms",
    "outer_start_epoch_ms",
    "outer_end_epoch_ms",
    "tool",
    "mode",
    "size",
    "layout",
    "rep",
    "is_warmup",
    "cores",
    "cpu_list",
    "threads_cfg",
    "rustc_cgu",
    "wall_ns",
    "compiler_wall_ns",
    "fsync_ns",
    "edit_to_bin_ns",
    "timing_boundary",
    "resource_scope",
    "user_s",
    "sys_s",
    "max_rss_kb",
    "exit_code",
    "bin_sha256",
    "run_check",
    "expected_checksum",
    "actual_checksum",
    "actual_lines",
    "notes",
]

RESOURCE_ACCOUNTING_NOTES = {
    "wait4_rusage": (
        "wait4() rusage over the measure_rss child tree; ru_maxrss retains "
        "the wrapper's pre-exec RSS high-water mark if the child uses less."
    ),
    "proc_pid_stat_plus_session_vmhwm": (
        "/proc/<pid>/stat utime+stime deltas cover the persistent compiler PID only "
        "(excluding reaped children; Rattle links internally). VmHWM is the "
        "session-wide peak RSS including the unmeasured initial build."
    ),
    "wsl2": (
        "WSL2 virtualizes topology and hides physical P/E-core placement, "
        "cpufreq governors, and hardware PMU counters."
    ),
}


def pid_is_alive(pid: int) -> bool | None:
    """Return True/False if same-host PID liveness is determinable, else None."""
    if pid <= 0:
        return False
    if os.name == "posix":
        try:
            os.kill(pid, 0)
            return True
        except ProcessLookupError:
            return False
        except PermissionError:
            return True
        except OSError:
            return None
    if os.name == "nt":
        try:
            import ctypes
            PROCESS_QUERY_LIMITED_INFORMATION = 0x1000
            STILL_ACTIVE = 259
            k32 = ctypes.windll.kernel32
            h = k32.OpenProcess(PROCESS_QUERY_LIMITED_INFORMATION, False, pid)
            if not h:
                err = k32.GetLastError()
                # ERROR_ACCESS_DENIED (5) means process exists
                if err == 5:
                    return True
                return False
            try:
                code = ctypes.c_ulong(0)
                if k32.GetExitCodeProcess(h, ctypes.byref(code)):
                    return code.value == STILL_ACTIVE
                return None
            finally:
                k32.CloseHandle(h)
        except Exception:
            return None
    return None


def inspect_lock_file(lock_path: Path) -> dict:
    try:
        raw = lock_path.read_text(encoding="utf-8")
    except OSError as exc:
        return {"corrupt": True, "error": str(exc)}
    try:
        data = json.loads(raw)
        if not isinstance(data, dict):
            return {"corrupt": True, "raw": raw[:200]}
        return data
    except json.JSONDecodeError:
        return {"corrupt": True, "raw": raw[:200]}


def try_recover_stale_lock(lock_path: Path) -> tuple[bool, str]:
    """Safely remove a confirmed-dead same-host lock without racing live owners."""
    info = inspect_lock_file(lock_path)
    if info.get("corrupt"):
        return False, f"Lock file is corrupt/unparseable; refusing automatic recovery: {info}"
    pid = info.get("pid")
    token = info.get("token")
    host = info.get("host")
    if not (isinstance(pid, int) and pid > 0 and isinstance(token, str) and token and isinstance(host, str) and host):
        return False, f"Lock metadata incomplete; refusing automatic recovery: {info}"
    my_host = socket.gethostname()
    if host != my_host:
        return False, f"Lock host {host!r} != local host {my_host!r}; refusing cross-host recovery"
    alive = pid_is_alive(pid)
    if alive is not False:
        return False, f"Lock PID {pid} alive={alive}; refusing recovery"

    # Atomically move aside so only one recoverer handles this lock file.
    trash = lock_path.with_name(f".{lock_path.name}.stale.{uuid.uuid4().hex}")
    try:
        os.rename(lock_path, trash)
    except FileNotFoundError:
        return True, "Lock disappeared before recovery rename"
    except OSError as exc:
        return False, f"Could not rename stale lock: {exc}"

    rechecked = inspect_lock_file(trash)
    if rechecked.get("token") != token or rechecked.get("pid") != pid:
        # Restore without overwriting any newly acquired lock.
        try:
            os.link(trash, lock_path)
            trash.unlink(missing_ok=True)
        except OSError:
            pass
        return False, "Lock token changed during recovery; refused deletion"

    trash.unlink(missing_ok=True)
    return True, f"Recovered stale lock from dead same-host PID {pid} (token={token[:8]}...)"


class MeasurementLock:
    """Atomic exclusive O_CREAT|O_EXCL lock with token-verified release."""

    def __init__(
        self,
        lock_path: Path,
        *,
        label: str,
        out_dir: Path,
        poll_s: float = 15.0,
        timeout_s: float | None = None,
        recover_stale: bool = False,
    ):
        self.lock_path = lock_path
        self.label = label
        self.out_dir = out_dir
        self.poll_s = poll_s
        self.timeout_s = timeout_s
        self.recover_stale = recover_stale
        self.pid = os.getpid()
        self.host = socket.gethostname()
        self.token = uuid.uuid4().hex
        self.acquired = False
        self.acquired_utc = ""
        self.recovered_note = ""

    def acquire(self) -> dict:
        self.lock_path.parent.mkdir(parents=True, exist_ok=True)
        deadline = (time.monotonic() + self.timeout_s) if self.timeout_s is not None else None
        attempted_recover = False
        while True:
            self.acquired_utc = datetime.datetime.now(datetime.timezone.utc).isoformat()
            payload = {
                "pid": self.pid,
                "token": self.token,
                "host": self.host,
                "platform": sys.platform,
                "label": self.label,
                "out_dir": str(self.out_dir),
                "started_utc": self.acquired_utc,
                "started_epoch_ms": time.time_ns() // 1_000_000,
                "cmdline": sys.argv,
            }
            data = (json.dumps(payload, indent=2) + "\n").encode("utf-8")
            try:
                fd = os.open(str(self.lock_path), os.O_CREAT | os.O_EXCL | os.O_WRONLY, 0o644)
                try:
                    os.write(fd, data)
                    os.fsync(fd)
                finally:
                    os.close(fd)
                self.acquired = True
                return payload
            except FileExistsError:
                if self.recover_stale and not attempted_recover:
                    attempted_recover = True
                    ok, note = try_recover_stale_lock(self.lock_path)
                    print(f"[lock] recovery attempt: {note}", flush=True)
                    if ok:
                        self.recovered_note = note
                        continue
                info = inspect_lock_file(self.lock_path)
                if deadline is not None and time.monotonic() >= deadline:
                    raise TimeoutError(
                        f"Timed out acquiring measurement lock {self.lock_path}; current owner={info}"
                    )
                print(
                    f"[lock] {self.lock_path} held by pid={info.get('pid')} "
                    f"host={info.get('host')} label={info.get('label')} "
                    f"started={info.get('started_utc')}; sleeping {self.poll_s}s...",
                    flush=True,
                )
                time.sleep(self.poll_s)

    def verify_ownership(self) -> bool:
        if not self.acquired or not self.lock_path.exists():
            return False
        info = inspect_lock_file(self.lock_path)
        return info.get("token") == self.token and info.get("pid") == self.pid

    def release(self) -> bool:
        if not self.acquired:
            return False
        self.acquired = False
        if not self.lock_path.exists():
            print(f"[lock] warning: lock file {self.lock_path} disappeared before release", file=sys.stderr, flush=True)
            return False
        info = inspect_lock_file(self.lock_path)
        if info.get("token") != self.token or info.get("pid") != self.pid:
            print(
                f"[lock] warning: refusing to release foreign lock {self.lock_path} "
                f"(expected token={self.token[:8]}..., found={str(info.get('token'))[:8]}...)",
                file=sys.stderr,
                flush=True,
            )
            return False
        self.lock_path.unlink(missing_ok=True)
        return True

    def __enter__(self) -> "MeasurementLock":
        self.acquire()
        return self

    def __exit__(self, exc_type, exc, tb) -> None:
        self.release()


class StderrDrainer:
    """Drain a subprocess stderr pipe concurrently on a daemon thread."""

    def __init__(self, stream, max_capture_bytes: int = 256 * 1024):
        self._stream = stream
        self._max_capture = max_capture_bytes
        self._buf = bytearray()
        self.total_bytes = 0
        self.truncated = False
        self._thread = threading.Thread(target=self._run, daemon=True)

    def start(self) -> "StderrDrainer":
        self._thread.start()
        return self

    def _run(self) -> None:
        try:
            while True:
                chunk = self._stream.read(8192)
                if not chunk:
                    break
                self.total_bytes += len(chunk)
                rem = self._max_capture - len(self._buf)
                if rem > 0:
                    self._buf.extend(chunk[:rem])
                if len(chunk) > rem:
                    self.truncated = True
        except Exception:
            pass

    def join(self, timeout: float = 10.0) -> str:
        self._thread.join(timeout=timeout)
        return self._buf.decode("utf-8", errors="replace")


def ensure_new_output_dir(out_dir: Path) -> Path:
    resolved = out_dir.resolve()
    if resolved.exists():
        if not resolved.is_dir():
            raise SystemExit(f"Output path exists and is not a directory: {resolved}")
        if any(resolved.iterdir()):
            raise SystemExit(
                f"Output directory already exists and is not empty: {resolved}. "
                "Refusing to overwrite existing data."
            )
    return resolved


def save_failed_evidence(
    out_dir: Path,
    stage_out: Path | None,
    *,
    error: BaseException,
    label: str,
    completed_rows: int,
    expected_rows: int,
    lock_meta: dict,
) -> Path:
    stamp = datetime.datetime.now(datetime.timezone.utc).strftime("%Y%m%d_%H%M%S_%f")
    out_dir.parent.mkdir(parents=True, exist_ok=True)
    fail_dir = Path(tempfile.mkdtemp(prefix=f"{out_dir.name}.failed_{stamp}_", dir=str(out_dir.parent)))
    if stage_out is not None and stage_out.exists():
        for fname in ("results.csv", "env_meta.json", "summary.json"):
            src = stage_out / fname
            if src.exists():
                shutil.copy2(src, fail_dir / fname)
    failure_info = {
        "label": label,
        "timestamp_utc": datetime.datetime.now(datetime.timezone.utc).isoformat(),
        "error_type": type(error).__name__,
        "error": _redact_home(str(error)),
        "traceback": _redact_home("".join(traceback.format_exception(type(error), error, error.__traceback__))),
        "completed_rows": completed_rows,
        "expected_rows": expected_rows,
        "lock_meta": lock_meta,
    }
    (fail_dir / "failure.json").write_text(json.dumps(failure_info, indent=2) + "\n", encoding="utf-8")
    return fail_dir


def env_with_toolchains(extra: dict | None = None) -> dict:
    env = os.environ.copy()
    home = Path.home()
    env["PATH"] = f"{home}/.cargo/bin:{home}/.local/bin:/usr/local/bin:/usr/bin:/bin"
    env["CARGO_TERM_COLOR"] = "never"
    if extra:
        env.update(extra)
    return env


def sha256_file(path: Path) -> str:
    if not path.exists():
        return ""
    h = hashlib.sha256()
    with path.open("rb") as f:
        while True:
            chunk = f.read(1 << 20)
            if not chunk:
                break
            h.update(chunk)
    return h.hexdigest()


def ensure_measure_rss(run_scratch: Path, src_path: Path) -> Path:
    if not src_path.is_file():
        raise FileNotFoundError(f"measure_rss source not found: {src_path}")
    bin_dir = run_scratch / "bin"
    bin_dir.mkdir(parents=True, exist_ok=True)
    wrap_bin = bin_dir / "measure_rss"
    # Always compile fresh inside the unique run scratch directory to avoid stale wrappers.
    subprocess.run(["gcc", "-O2", str(src_path), "-o", str(wrap_bin)], check=True)
    return wrap_bin


def parse_cpu_list(spec: str) -> list[int]:
    """Parse a Linux CPU list (e.g. '0,2,4,6,8,10,12,14' or '12-19') strictly.

    Rejects empty tokens, negative IDs, reversed ranges, duplicate CPUs, and
    non-integer tokens. Preserves no hidden fallback.
    """
    if not spec or not spec.strip():
        raise ValueError("CPU list cannot be empty")
    if ":" in spec:
        raise ValueError(
            f"Unexpected ':' inside CPU list {spec!r}. Separate multiple core:cpulist "
            "entries with ';' (e.g. '1:0;8:0,2,4,6,8,10,12,14') or repeat --cpu-spec."
        )
    cpus: list[int] = []
    seen: set[int] = set()
    for raw_part in spec.split(","):
        part = raw_part.strip()
        if not part:
            raise ValueError(f"Empty token in CPU list {spec!r}")
        if "-" in part:
            pieces = part.split("-")
            if len(pieces) != 2 or not pieces[0].strip().isdigit() or not pieces[1].strip().isdigit():
                raise ValueError(f"Invalid CPU range {part!r} in {spec!r}")
            a, b = int(pieces[0].strip()), int(pieces[1].strip())
            if b < a:
                raise ValueError(f"Reversed CPU range {part!r} in {spec!r}")
            items = range(a, b + 1)
        else:
            if not part.isdigit():
                raise ValueError(f"Invalid CPU id {part!r} in {spec!r}")
            items = (int(part),)
        for c in items:
            if c in seen:
                raise ValueError(f"Duplicate CPU id {c} in CPU list {spec!r}")
            seen.add(c)
            cpus.append(c)
    if not cpus:
        raise ValueError(f"CPU list {spec!r} resolved to zero CPUs")
    return cpus


def parse_cpu_pool(spec: str) -> list[int]:
    return parse_cpu_list(spec)


def _validate_allowed_cpus(cpus: list[int], allowed_cpus: set[int] | None, label: str) -> None:
    if allowed_cpus is None:
        return
    missing = [c for c in cpus if c not in allowed_cpus]
    if missing:
        raise ValueError(
            f"{label} references CPUs not available to this process: {missing} "
            f"(available: {sorted(allowed_cpus)})"
        )


def resolve_cpu_specs(
    cores_list: list[int],
    cpu_pool_str: str,
    cpu_spec_input: str | list[str] | None,
    *,
    allowed_cpus: set[int] | None = None,
) -> dict[int, str]:
    """Resolve core-budget -> cpulist mappings unambiguously.

    Multiple entries in a single --cpu-spec string must be separated with ';'
    (e.g. '1:0;8:0,2,4,6,8,10,12,14'), or passed via repeated --cpu-spec flags.
    Ambiguous comma-separated multi-entry strings, malformed tokens, duplicate
    keys or CPUs, unavailable CPUs, and mismatched CPU counts are rejected.
    """
    if not cores_list:
        raise ValueError("--cores must specify at least one positive core count")
    if any(k <= 0 for k in cores_list):
        raise ValueError(f"All core counts must be positive integers, got {cores_list}")
    if len(set(cores_list)) != len(cores_list):
        raise ValueError(f"Duplicate core counts in --cores: {cores_list}")

    wanted = set(cores_list)
    mapping: dict[int, str] = {}
    if cpu_spec_input is not None:
        raw_specs = [cpu_spec_input] if isinstance(cpu_spec_input, str) else list(cpu_spec_input)
        for spec_chunk in raw_specs:
            if not spec_chunk or not spec_chunk.strip():
                raise ValueError("--cpu-spec cannot be empty")
            for raw_item in spec_chunk.split(";"):
                item = raw_item.strip()
                if not item:
                    raise ValueError(
                        f"Empty entry in --cpu-spec {spec_chunk!r}. "
                        "Use 'cores:cpulist' entries separated by ';'."
                    )
                if ":" not in item:
                    raise ValueError(
                        f"Malformed --cpu-spec entry {item!r}: expected 'cores:cpulist'"
                    )
                k_s, v_s = item.split(":", 1)
                k_s = k_s.strip()
                v_s = v_s.strip()
                if not k_s.isdigit():
                    raise ValueError(f"Invalid core count {k_s!r} in --cpu-spec entry {item!r}")
                k = int(k_s)
                if k <= 0:
                    raise ValueError(f"Core count must be positive in --cpu-spec entry {item!r}")
                if k in mapping:
                    raise ValueError(f"Duplicate core count {k} in --cpu-spec")
                if k not in wanted:
                    raise ValueError(
                        f"--cpu-spec specifies core count {k}, which is not in --cores {cores_list}"
                    )
                cpus = parse_cpu_list(v_s)
                if len(cpus) != k:
                    raise ValueError(
                        f"CPU count mismatch for {k} cores: cpulist {v_s!r} resolves to "
                        f"{len(cpus)} CPUs ({cpus})"
                    )
                _validate_allowed_cpus(cpus, allowed_cpus, f"--cpu-spec entry {item!r}")
                mapping[k] = ",".join(str(c) for c in sorted(cpus))

    missing_keys = [k for k in cores_list if k not in mapping]
    if missing_keys:
        pool = parse_cpu_pool(cpu_pool_str)
        _validate_allowed_cpus(pool, allowed_cpus, f"--cpu-pool {cpu_pool_str!r}")
        for k in missing_keys:
            if k > len(pool):
                raise ValueError(
                    f"Requested {k} cores, but cpu pool {cpu_pool_str!r} only has {len(pool)} CPUs"
                )
            chosen = sorted(pool[:k])
            mapping[k] = ",".join(str(c) for c in chosen)
    return mapping


def rattle_lib_args(rr: Path) -> list[str]:
    bb = rr / "bazel-bin" / "library"
    return [
        "--library-crates", "core,os,access,heap,global,alloc,std",
        f"core={bb}/core/core.rti",
        f"os={bb}/os/os.rti",
        f"access={bb}/access/access.rti",
        f"heap={bb}/heap/heap.rti",
        f"global={bb}/global/global.rti",
        f"alloc={bb}/alloc/alloc.rti",
        f"std={bb}/std/std.rti",
    ]


def run_wrapped(wrap_bin: Path, cpu_list: str, cmd: list[str], cwd: Path | None = None, env: dict | None = None):
    full_cmd = ["taskset", "-c", cpu_list, str(wrap_bin)] + cmd
    t0 = time.perf_counter_ns()
    proc = subprocess.run(
        full_cmd,
        cwd=str(cwd) if cwd else None,
        env=env,
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
        text=True,
    )
    t1 = time.perf_counter_ns()
    wall_ns = None
    peak_rss_kb = 0
    user_s = 0.0
    sys_s = 0.0
    clean_stderr = []
    for line in proc.stderr.splitlines():
        if line.startswith("RB_WALL_NS="):
            wall_ns = int(line.split("=", 1)[1])
        elif line.startswith("RB_PEAK_RSS_KB="):
            peak_rss_kb = int(line.split("=", 1)[1])
        elif line.startswith("RB_USER_S="):
            user_s = float(line.split("=", 1)[1])
        elif line.startswith("RB_SYS_S="):
            sys_s = float(line.split("=", 1)[1])
        elif line.startswith("RB_MINFLT=") or line.startswith("RB_MAJFLT="):
            continue
        else:
            clean_stderr.append(line)
    if proc.returncode == 0 and wall_ns is None:
        raise RuntimeError(
            f"measure_rss did not emit RB_WALL_NS for command {cmd!r}; refusing outer wall-time fallback"
        )
    return {
        "exit_code": proc.returncode,
        "wall_ns": (t1 - t0) if wall_ns is None else wall_ns,
        "max_rss_kb": peak_rss_kb,
        "user_s": user_s,
        "sys_s": sys_s,
        "stdout": proc.stdout,
        "stderr": "\n".join(clean_stderr),
    }


def verify_binary(bin_path: Path, expected: str, label: str) -> str:
    if not bin_path.exists():
        raise RuntimeError(f"[{label}] Missing built binary: {bin_path}")
    proc = subprocess.run([str(bin_path)], stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True, timeout=60)
    if proc.returncode != 0:
        raise RuntimeError(f"[{label}] Binary exited {proc.returncode}: stderr={proc.stderr!r}")
    actual = proc.stdout.strip()
    if actual != expected:
        raise RuntimeError(f"[{label}] Checksum mismatch: got {actual!r}, expected {expected!r}")
    return actual


def read_proc_times_and_rss(pid: int):
    """Read (user_s, sys_s, vm_hwm_kb) from /proc/<pid>."""
    clk_tck = os.sysconf("SC_CLK_TCK")
    user_s = 0.0
    sys_s = 0.0
    vm_hwm_kb = 0
    try:
        stat_txt = Path(f"/proc/{pid}/stat").read_text(encoding="utf-8")
        # comm may contain spaces inside parens
        rparen = stat_txt.rfind(")")
        fields = stat_txt[rparen + 2:].split()
        utime = int(fields[11])
        stime = int(fields[12])
        user_s = utime / clk_tck
        sys_s = stime / clk_tck
    except Exception:
        pass
    try:
        for line in Path(f"/proc/{pid}/status").read_text(encoding="utf-8").splitlines():
            if line.startswith("VmHWM:"):
                vm_hwm_kb = int(line.split()[1])
                break
    except Exception:
        pass
    return user_s, sys_s, vm_hwm_kb


def read_line_fd(fd: int, timeout_s: float = 120.0) -> str:
    """Read one line byte-by-byte with select() for minimal IPC latency."""
    buf = bytearray()
    deadline = time.monotonic() + timeout_s
    while True:
        rem = deadline - time.monotonic()
        if rem <= 0:
            raise TimeoutError(f"Timed out waiting for line from incremental process; partial={bytes(buf)!r}")
        r, _, _ = select.select([fd], [], [], rem)
        if not r:
            continue
        ch = os.read(fd, 1)
        if not ch:
            raise EOFError(f"Unexpected EOF from incremental process; partial={bytes(buf)!r}")
        if ch == b"\n":
            return buf.decode("utf-8", errors="replace")
        buf.extend(ch)


def write_fsync(path: Path, text: str):
    data = text.encode("utf-8")
    with open(path, "wb") as f:
        f.write(data)
        f.flush()
        os.fsync(f.fileno())


def copy_crate(base_dir: Path, dst_dir: Path) -> Path:
    dst_dir.parent.mkdir(parents=True, exist_ok=True)
    unique_dst = Path(tempfile.mkdtemp(prefix=f"{dst_dir.name}.", dir=dst_dir.parent))
    print(f"[copy_crate] using {unique_dst}", flush=True)
    try:
        shutil.copytree(base_dir, unique_dst, dirs_exist_ok=True)
    except Exception:
        shutil.rmtree(unique_dst, ignore_errors=True)
        raise
    return unique_dst


def run_rattle_incremental(
    rr: Path,
    cpu_list: str,
    cores: int,
    work_dir: Path,
    meta: dict,
    edit_kind: str,  # "noop" | "body" | "dep"
    label: str,
    *,
    rattle_bin_override: Path | None = None,
    extra_lib_args: list[str] | None = None,
):
    """Drive `rattle build --unproved --incremental` over pipes and time one rebuild."""
    rattle_bin = rattle_bin_override if rattle_bin_override is not None else (rr / "build" / "rattle")
    lib_args = extra_lib_args if extra_lib_args is not None else rattle_lib_args(rr)
    crate = meta["crate_name"]
    out_bin = work_dir / f"bin_{crate}_inc"
    cmd = [
        "taskset", "-c", cpu_list,
        str(rattle_bin), "build", "--unproved", "--incremental",
        "--edition", f"{crate}/2024",
        "--threads", str(cores),
        "--crate-name", crate,
        "--output", str(out_bin),
        *lib_args,
        f"{crate}={work_dir}/src/main.rs,core,std",
    ]
    proc = subprocess.Popen(
        cmd,
        stdin=subprocess.PIPE,
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
        bufsize=0,
        env=env_with_toolchains(),
    )
    drainer = StderrDrainer(proc.stderr).start()
    try:
        stdout_fd = proc.stdout.fileno()
        # Initial build
        init_line = read_line_fd(stdout_fd, timeout_s=300.0)
        if init_line.strip() != "ok":
            proc.wait(timeout=10)
            err = drainer.join()
            raise RuntimeError(f"[{label}] Initial incremental build failed: {init_line!r} stderr={err!r}")
        base_out = verify_binary(out_bin, meta["checksum_base"], f"{label}:init")

        # Small pause strictly BEFORE t_edit0 so mtime/ctime ticks advance cleanly
        time.sleep(0.05)

        fsync_ns = 0
        start_epoch_ms = time.time_ns() // 1_000_000
        t_edit0 = time.perf_counter_ns()
        if edit_kind == "body":
            target_file = work_dir / meta["body_edit_file"]
            new_text = gs.apply_body_edit_text(target_file.read_text(encoding="utf-8"))
            write_fsync(target_file, new_text)
            fsync_ns = time.perf_counter_ns() - t_edit0
            expected = meta["checksum_body_edit"]
        elif edit_kind == "dep":
            target_file = work_dir / meta["dep_edit_file"]
            new_text = gs.apply_dep_edit_text(target_file.read_text(encoding="utf-8"))
            write_fsync(target_file, new_text)
            fsync_ns = time.perf_counter_ns() - t_edit0
            expected = meta["checksum_dep_edit"]
        elif edit_kind == "noop":
            expected = meta["checksum_base"]
        else:
            raise ValueError(f"Unknown edit_kind: {edit_kind}")

        u0, s0, _ = read_proc_times_and_rss(proc.pid)
        if edit_kind == "noop":
            start_epoch_ms = time.time_ns() // 1_000_000
        t_trigger = time.perf_counter_ns()
        os.write(proc.stdin.fileno(), b"\n")
        resp = read_line_fd(stdout_fd, timeout_s=300.0)
        t_ok = time.perf_counter_ns()
        end_epoch_ms = time.time_ns() // 1_000_000
        u1, s1, hwm_kb = read_proc_times_and_rss(proc.pid)

        compiler_wall_ns = t_ok - t_trigger
        edit_to_bin_ns = compiler_wall_ns if edit_kind == "noop" else (t_ok - t_edit0)
        if resp.strip() != "ok":
            raise RuntimeError(f"[{label}] Incremental rebuild failed: {resp!r}")

        # Verify binary reflects edit (or remains valid on noop)
        actual = verify_binary(out_bin, expected, f"{label}:after_{edit_kind}")
        if edit_kind != "noop" and actual == base_out:
            raise RuntimeError(f"[{label}] Checksum did not change after {edit_kind} edit")
        bin_sha = sha256_file(out_bin)

        # Clean shutdown by closing stdin
        proc.stdin.close()
        proc.wait(timeout=30)
        stderr_txt = drainer.join()
        note_parts = [f"session_exit={proc.returncode}", f"marker={resp.strip()}", "patched_exe=true"]
        if drainer.total_bytes > 0:
            note_parts.append(f"stderr_bytes={drainer.total_bytes}")
            if drainer.truncated:
                note_parts.append("stderr_truncated=true")
            note_parts.append(f"stderr_lines={len(stderr_txt.splitlines())}")
        return {
            "start_epoch_ms": start_epoch_ms,
            "end_epoch_ms": end_epoch_ms,
            "wall_ns": compiler_wall_ns,
            "compiler_wall_ns": compiler_wall_ns,
            "fsync_ns": fsync_ns,
            "edit_to_bin_ns": edit_to_bin_ns,
            "timing_boundary": "trigger_to_ok" if edit_kind == "noop" else "fsync_plus_trigger_to_ok",
            "resource_scope": "proc_pid_stat_plus_session_vmhwm",
            "user_s": max(0.0, u1 - u0),
            "sys_s": max(0.0, s1 - s0),
            "max_rss_kb": hwm_kb,
            "exit_code": 0,
            "bin_sha256": bin_sha,
            "actual_checksum": actual,
            "expected_checksum": expected,
            "notes": ";".join(note_parts),
        }
    finally:
        if proc.poll() is None:
            proc.kill()
            proc.wait(timeout=10)
        drainer.join(timeout=5.0)
        for st in (proc.stdin, proc.stdout, proc.stderr):
            if st is not None:
                try:
                    st.close()
                except OSError:
                    pass


def run_rattle_watch(
    rr: Path,
    cpu_list: str,
    cores: int,
    work_dir: Path,
    meta: dict,
    label: str,
    *,
    rattle_bin_override: Path | None = None,
    extra_lib_args: list[str] | None = None,
):
    """Drive `rattle build --unproved --watch` and measure edit-to-ok latency."""
    rattle_bin = rattle_bin_override if rattle_bin_override is not None else (rr / "build" / "rattle")
    lib_args = extra_lib_args if extra_lib_args is not None else rattle_lib_args(rr)
    crate = meta["crate_name"]
    out_bin = work_dir / f"bin_{crate}_watch"
    cmd = [
        "taskset", "-c", cpu_list,
        str(rattle_bin), "build", "--unproved", "--watch",
        "--edition", f"{crate}/2024",
        "--threads", str(cores),
        "--crate-name", crate,
        "--output", str(out_bin),
        *lib_args,
        f"{crate}={work_dir}/src/main.rs,core,std",
    ]
    proc = subprocess.Popen(
        cmd,
        stdin=subprocess.DEVNULL,
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
        bufsize=0,
        env=env_with_toolchains(),
    )
    drainer = StderrDrainer(proc.stderr).start()
    try:
        stdout_fd = proc.stdout.fileno()
        init_line = read_line_fd(stdout_fd, timeout_s=300.0)
        if init_line.strip() != "ok":
            proc.wait(timeout=10)
            err = drainer.join()
            raise RuntimeError(f"[{label}] Initial watch build failed: {init_line!r} stderr={err!r}")
        verify_binary(out_bin, meta["checksum_base"], f"{label}:init")

        time.sleep(0.1)
        target_file = work_dir / meta["body_edit_file"]
        new_text = gs.apply_body_edit_text(target_file.read_text(encoding="utf-8"))
        expected = meta["checksum_body_edit"]

        u0, s0, _ = read_proc_times_and_rss(proc.pid)
        start_epoch_ms = time.time_ns() // 1_000_000
        t_edit0 = time.perf_counter_ns()
        write_fsync(target_file, new_text)
        t_edit1 = time.perf_counter_ns()
        resp = read_line_fd(stdout_fd, timeout_s=300.0)
        t_ok = time.perf_counter_ns()
        end_epoch_ms = time.time_ns() // 1_000_000
        u1, s1, hwm_kb = read_proc_times_and_rss(proc.pid)

        fsync_ns = t_edit1 - t_edit0
        edit_to_bin_ns = t_ok - t_edit0
        compiler_wall_ns = max(0, t_ok - t_edit1)
        if resp.strip() != "ok":
            raise RuntimeError(f"[{label}] Watch rebuild failed: {resp!r}")
        actual = verify_binary(out_bin, expected, f"{label}:after_body")
        bin_sha = sha256_file(out_bin)
        note_parts = [f"marker={resp.strip()}", "watch_poll_included=true", "compiler_wall_is_post_fsync_lower_bound=true"]
        if drainer.total_bytes > 0:
            note_parts.append(f"stderr_bytes={drainer.total_bytes}")
            if drainer.truncated:
                note_parts.append("stderr_truncated=true")
        return {
            "start_epoch_ms": start_epoch_ms,
            "end_epoch_ms": end_epoch_ms,
            "wall_ns": edit_to_bin_ns,
            "compiler_wall_ns": compiler_wall_ns,
            "fsync_ns": fsync_ns,
            "edit_to_bin_ns": edit_to_bin_ns,
            "timing_boundary": "fsync_to_ok_incl_poll",
            "resource_scope": "proc_pid_stat_plus_session_vmhwm",
            "user_s": max(0.0, u1 - u0),
            "sys_s": max(0.0, s1 - s0),
            "max_rss_kb": hwm_kb,
            "exit_code": 0,
            "bin_sha256": bin_sha,
            "actual_checksum": actual,
            "expected_checksum": expected,
            "notes": ";".join(note_parts),
        }
    finally:
        if proc.poll() is None:
            proc.terminate()
            try:
                proc.wait(timeout=5)
            except subprocess.TimeoutExpired:
                proc.kill()
                proc.wait(timeout=5)
        drainer.join(timeout=5.0)
        for st in (proc.stdout, proc.stderr):
            if st is not None:
                try:
                    st.close()
                except OSError:
                    pass


def run_one(
    tool: str,
    mode: str,
    base_crate: Path,
    meta: dict,
    run_scratch: Path,
    wrap_bin: Path,
    rr: Path,
    cpu_list: str,
    cores: int,
    rep: int,
    is_warmup: bool,
) -> dict:
    crate = meta["crate_name"]
    label = f"{mode}/sz{meta['target_lines']}/{meta['layout']}/c{cores}/r{rep}"
    work_dir_template = run_scratch / f"{mode}_{meta['target_lines']}_{meta['layout']}_c{cores}_w{int(is_warmup)}_r{rep}"
    work_dir = copy_crate(base_crate, work_dir_template)
    main_rs = work_dir / "src" / "main.rs"
    rattle_bin = rr / "build" / "rattle"

    row = {
        "start_epoch_ms": 0,
        "end_epoch_ms": 0,
        "outer_start_epoch_ms": 0,
        "outer_end_epoch_ms": 0,
        "tool": tool,
        "mode": mode,
        "size": meta["target_lines"],
        "layout": meta["layout"],
        "rep": rep,
        "is_warmup": int(is_warmup),
        "cores": cores,
        "cpu_list": cpu_list,
        "threads_cfg": f"rattle_threads={cores}" if tool == "rattle" else f"cargo_jobs={cores};rustc_par_fe=unavailable_stable",
        "rustc_cgu": cores if tool == "rust" else "",
        "wall_ns": 0,
        "compiler_wall_ns": 0,
        "fsync_ns": 0,
        "edit_to_bin_ns": 0,
        "timing_boundary": "measure_rss_exec",
        "resource_scope": "wait4_rusage",
        "user_s": 0.0,
        "sys_s": 0.0,
        "max_rss_kb": 0,
        "exit_code": -1,
        "bin_sha256": "",
        "run_check": "FAIL",
        "expected_checksum": meta["checksum_base"],
        "actual_checksum": "",
        "actual_lines": meta["actual_lines"],
        "notes": "",
    }

    try:
        if mode == "rustc_debug_g":
            out_bin = work_dir / "bin_rustc_dbg_g"
            cmd = ["rustc", "--edition", "2024", "-C", "opt-level=0", "-g", "-C", f"codegen-units={cores}", str(main_rs), "-o", str(out_bin)]
            s_ms = time.time_ns() // 1_000_000
            res = run_wrapped(wrap_bin, cpu_list, cmd, env=env_with_toolchains())
            e_ms = time.time_ns() // 1_000_000
            if res["exit_code"] != 0:
                raise RuntimeError(f"[{label}] build failed ({res['exit_code']}): {res['stderr']}")
            actual = verify_binary(out_bin, meta["checksum_base"], label)
            row.update(start_epoch_ms=s_ms, end_epoch_ms=e_ms, wall_ns=res["wall_ns"], compiler_wall_ns=res["wall_ns"], edit_to_bin_ns=res["wall_ns"], user_s=res["user_s"], sys_s=res["sys_s"], max_rss_kb=res["max_rss_kb"], exit_code=res["exit_code"], bin_sha256=sha256_file(out_bin), actual_checksum=actual, run_check="PASS")

        elif mode == "rustc_debug_nog":
            out_bin = work_dir / "bin_rustc_dbg_nog"
            cmd = ["rustc", "--edition", "2024", "-C", "opt-level=0", "-C", f"codegen-units={cores}", str(main_rs), "-o", str(out_bin)]
            s_ms = time.time_ns() // 1_000_000
            res = run_wrapped(wrap_bin, cpu_list, cmd, env=env_with_toolchains())
            e_ms = time.time_ns() // 1_000_000
            if res["exit_code"] != 0:
                raise RuntimeError(f"[{label}] build failed ({res['exit_code']}): {res['stderr']}")
            actual = verify_binary(out_bin, meta["checksum_base"], label)
            row.update(start_epoch_ms=s_ms, end_epoch_ms=e_ms, wall_ns=res["wall_ns"], compiler_wall_ns=res["wall_ns"], edit_to_bin_ns=res["wall_ns"], user_s=res["user_s"], sys_s=res["sys_s"], max_rss_kb=res["max_rss_kb"], exit_code=res["exit_code"], bin_sha256=sha256_file(out_bin), actual_checksum=actual, run_check="PASS", notes="no_debuginfo_matches_rattle")

        elif mode == "rustc_opt":
            out_bin = work_dir / "bin_rustc_opt"
            cmd = ["rustc", "--edition", "2024", "-O", "-C", f"codegen-units={cores}", str(main_rs), "-o", str(out_bin)]
            s_ms = time.time_ns() // 1_000_000
            res = run_wrapped(wrap_bin, cpu_list, cmd, env=env_with_toolchains())
            e_ms = time.time_ns() // 1_000_000
            if res["exit_code"] != 0:
                raise RuntimeError(f"[{label}] build failed ({res['exit_code']}): {res['stderr']}")
            actual = verify_binary(out_bin, meta["checksum_base"], label)
            row.update(start_epoch_ms=s_ms, end_epoch_ms=e_ms, wall_ns=res["wall_ns"], compiler_wall_ns=res["wall_ns"], edit_to_bin_ns=res["wall_ns"], user_s=res["user_s"], sys_s=res["sys_s"], max_rss_kb=res["max_rss_kb"], exit_code=res["exit_code"], bin_sha256=sha256_file(out_bin), actual_checksum=actual, run_check="PASS")

        elif mode == "cargo_dev_cold":
            target_dir = work_dir / "target_cold"
            env = env_with_toolchains({"CARGO_TARGET_DIR": str(target_dir), "RUSTFLAGS": f"-C codegen-units={cores}"})
            cmd = ["cargo", "build", "--offline", "--jobs", str(cores)]
            s_ms = time.time_ns() // 1_000_000
            res = run_wrapped(wrap_bin, cpu_list, cmd, cwd=work_dir, env=env)
            e_ms = time.time_ns() // 1_000_000
            if res["exit_code"] != 0:
                raise RuntimeError(f"[{label}] build failed ({res['exit_code']}): {res['stderr']}")
            out_bin = target_dir / "debug" / crate
            actual = verify_binary(out_bin, meta["checksum_base"], label)
            row.update(start_epoch_ms=s_ms, end_epoch_ms=e_ms, wall_ns=res["wall_ns"], compiler_wall_ns=res["wall_ns"], edit_to_bin_ns=res["wall_ns"], user_s=res["user_s"], sys_s=res["sys_s"], max_rss_kb=res["max_rss_kb"], exit_code=res["exit_code"], bin_sha256=sha256_file(out_bin), actual_checksum=actual, run_check="PASS")

        elif mode == "cargo_release_cold":
            target_dir = work_dir / "target_rel"
            env = env_with_toolchains({"CARGO_TARGET_DIR": str(target_dir), "RUSTFLAGS": f"-C codegen-units={cores}"})
            cmd = ["cargo", "build", "--offline", "--release", "--jobs", str(cores)]
            s_ms = time.time_ns() // 1_000_000
            res = run_wrapped(wrap_bin, cpu_list, cmd, cwd=work_dir, env=env)
            e_ms = time.time_ns() // 1_000_000
            if res["exit_code"] != 0:
                raise RuntimeError(f"[{label}] build failed ({res['exit_code']}): {res['stderr']}")
            out_bin = target_dir / "release" / crate
            actual = verify_binary(out_bin, meta["checksum_base"], label)
            row.update(start_epoch_ms=s_ms, end_epoch_ms=e_ms, wall_ns=res["wall_ns"], compiler_wall_ns=res["wall_ns"], edit_to_bin_ns=res["wall_ns"], user_s=res["user_s"], sys_s=res["sys_s"], max_rss_kb=res["max_rss_kb"], exit_code=res["exit_code"], bin_sha256=sha256_file(out_bin), actual_checksum=actual, run_check="PASS")

        elif mode in ("cargo_dev_inc_body", "cargo_dev_inc_dep"):
            target_dir = work_dir / "target_inc"
            env = env_with_toolchains({
                "CARGO_TARGET_DIR": str(target_dir),
                "CARGO_INCREMENTAL": "1",
                "RUSTFLAGS": f"-C codegen-units={cores}",
            })
            cmd = ["cargo", "build", "--offline", "--jobs", str(cores)]
            # Initial warm build (unmeasured)
            init = run_wrapped(wrap_bin, cpu_list, cmd, cwd=work_dir, env=env)
            if init["exit_code"] != 0:
                raise RuntimeError(f"[{label}] initial build failed ({init['exit_code']}): {init['stderr']}")
            out_bin = target_dir / "debug" / crate
            verify_binary(out_bin, meta["checksum_base"], f"{label}:init")

            time.sleep(0.05)
            s_ms = time.time_ns() // 1_000_000
            t_edit0 = time.perf_counter_ns()
            if mode == "cargo_dev_inc_body":
                tf = work_dir / meta["body_edit_file"]
                write_fsync(tf, gs.apply_body_edit_text(tf.read_text(encoding="utf-8")))
                exp = meta["checksum_body_edit"]
            else:
                tf = work_dir / meta["dep_edit_file"]
                write_fsync(tf, gs.apply_dep_edit_text(tf.read_text(encoding="utf-8")))
                exp = meta["checksum_dep_edit"]
            fsync_ns = time.perf_counter_ns() - t_edit0

            res = run_wrapped(wrap_bin, cpu_list, cmd, cwd=work_dir, env=env)
            e_ms = time.time_ns() // 1_000_000
            if res["exit_code"] != 0:
                raise RuntimeError(f"[{label}] inc rebuild failed ({res['exit_code']}): {res['stderr']}")
            actual = verify_binary(out_bin, exp, f"{label}:after")
            row.update(
                start_epoch_ms=s_ms,
                end_epoch_ms=e_ms,
                wall_ns=res["wall_ns"],
                compiler_wall_ns=res["wall_ns"],
                fsync_ns=fsync_ns,
                edit_to_bin_ns=fsync_ns + res["wall_ns"],
                timing_boundary="fsync_plus_measure_rss",
                resource_scope="wait4_rusage",
                user_s=res["user_s"],
                sys_s=res["sys_s"],
                max_rss_kb=res["max_rss_kb"],
                exit_code=res["exit_code"],
                bin_sha256=sha256_file(out_bin),
                expected_checksum=exp,
                actual_checksum=actual,
                run_check="PASS",
                notes="CARGO_INCREMENTAL=1",
            )

        elif mode == "rattle_debug_cold":
            out_bin = work_dir / "bin_rattle_dbg"
            cmd = [
                str(rattle_bin), "build", "--unproved",
                "--edition", f"{crate}/2024",
                "--threads", str(cores),
                "--crate-name", crate,
                "--output", str(out_bin),
                *rattle_lib_args(rr),
                f"{crate}={main_rs},core,std",
            ]
            s_ms = time.time_ns() // 1_000_000
            res = run_wrapped(wrap_bin, cpu_list, cmd, env=env_with_toolchains())
            e_ms = time.time_ns() // 1_000_000
            if res["exit_code"] != 0:
                raise RuntimeError(f"[{label}] build failed ({res['exit_code']}): {res['stderr']}")
            actual = verify_binary(out_bin, meta["checksum_base"], label)
            row.update(start_epoch_ms=s_ms, end_epoch_ms=e_ms, wall_ns=res["wall_ns"], compiler_wall_ns=res["wall_ns"], edit_to_bin_ns=res["wall_ns"], user_s=res["user_s"], sys_s=res["sys_s"], max_rss_kb=res["max_rss_kb"], exit_code=res["exit_code"], bin_sha256=sha256_file(out_bin), actual_checksum=actual, run_check="PASS", notes="no_line_unwind_tables")

        elif mode == "rattle_o3_cold":
            out_bin = work_dir / "bin_rattle_o3"
            cmd = [
                str(rattle_bin), "build", "--unproved", "-O3",
                "--no-debug-assertions", crate,
                "--edition", f"{crate}/2024",
                "--threads", str(cores),
                "--crate-name", crate,
                "--output", str(out_bin),
                *rattle_lib_args(rr),
                f"{crate}={main_rs},core,std",
            ]
            s_ms = time.time_ns() // 1_000_000
            res = run_wrapped(wrap_bin, cpu_list, cmd, env=env_with_toolchains())
            e_ms = time.time_ns() // 1_000_000
            if res["exit_code"] != 0:
                raise RuntimeError(f"[{label}] build failed ({res['exit_code']}): {res['stderr']}")
            actual = verify_binary(out_bin, meta["checksum_base"], label)
            row.update(start_epoch_ms=s_ms, end_epoch_ms=e_ms, wall_ns=res["wall_ns"], compiler_wall_ns=res["wall_ns"], edit_to_bin_ns=res["wall_ns"], user_s=res["user_s"], sys_s=res["sys_s"], max_rss_kb=res["max_rss_kb"], exit_code=res["exit_code"], bin_sha256=sha256_file(out_bin), actual_checksum=actual, run_check="PASS")

        elif mode in ("rattle_inc_noop_overhead", "rattle_inc_body", "rattle_inc_dep"):
            kind = {"rattle_inc_noop_overhead": "noop", "rattle_inc_body": "body", "rattle_inc_dep": "dep"}[mode]
            res = run_rattle_incremental(rr, cpu_list, cores, work_dir, meta, kind, label)
            row.update(
                start_epoch_ms=res["start_epoch_ms"],
                end_epoch_ms=res["end_epoch_ms"],
                wall_ns=res["wall_ns"],
                compiler_wall_ns=res["compiler_wall_ns"],
                fsync_ns=res["fsync_ns"],
                edit_to_bin_ns=res["edit_to_bin_ns"],
                timing_boundary=res["timing_boundary"],
                resource_scope=res["resource_scope"],
                user_s=res["user_s"],
                sys_s=res["sys_s"],
                max_rss_kb=res["max_rss_kb"],
                exit_code=res["exit_code"],
                bin_sha256=res["bin_sha256"],
                expected_checksum=res["expected_checksum"],
                actual_checksum=res["actual_checksum"],
                run_check="PASS",
                notes=res["notes"],
            )

        elif mode == "rattle_watch_body":
            res = run_rattle_watch(rr, cpu_list, cores, work_dir, meta, label)
            row.update(
                start_epoch_ms=res["start_epoch_ms"],
                end_epoch_ms=res["end_epoch_ms"],
                wall_ns=res["wall_ns"],
                compiler_wall_ns=res["compiler_wall_ns"],
                fsync_ns=res["fsync_ns"],
                edit_to_bin_ns=res["edit_to_bin_ns"],
                timing_boundary=res["timing_boundary"],
                resource_scope=res["resource_scope"],
                user_s=res["user_s"],
                sys_s=res["sys_s"],
                max_rss_kb=res["max_rss_kb"],
                exit_code=res["exit_code"],
                bin_sha256=res["bin_sha256"],
                expected_checksum=res["expected_checksum"],
                actual_checksum=res["actual_checksum"],
                run_check="PASS",
                notes=res["notes"],
            )
        else:
            raise ValueError(f"Unknown mode: {mode}")
    finally:
        shutil.rmtree(work_dir, ignore_errors=True)

    return row


def median(xs: list[float]) -> float:
    s = sorted(xs)
    n = len(s)
    if n == 0:
        return 0.0
    if n % 2 == 1:
        return s[n // 2]
    return 0.5 * (s[n // 2 - 1] + s[n // 2])


def main():
    ap = argparse.ArgumentParser(description="P1 Rust vs Rattle compile-time & incremental benchmark runner")
    ap.add_argument("--sizes", default="1000,5000,20000,50000", help="Comma-separated target line counts")
    ap.add_argument("--layouts", default="single", help="Comma-separated layouts: single,multi")
    ap.add_argument("--cores", default="1,8", help="Comma-separated core counts")
    ap.add_argument("--cpu-pool", default="12-23", help="CPU pool list (default: 12-23)")
    ap.add_argument(
        "--cpu-spec",
        action="append",
        default=None,
        help="Explicit core:cpulist map; separate entries with ';' (e.g. '1:0;8:0,2,4,6,8,10,12,14') or repeat --cpu-spec",
    )
    ap.add_argument("--reps", type=int, default=5, help="Measured repetitions per configuration")
    ap.add_argument("--warmups", type=int, default=1, help="Warmup repetitions per configuration")
    ap.add_argument("--seed", type=int, default=20261220, help="Fixed seed for generation & interleaving")
    ap.add_argument("--modes", default=None, help="Optional comma-separated subset of modes")
    ap.add_argument("--include-watch", action="store_true", help="Also benchmark rattle --watch body edit")
    ap.add_argument("--rattle-root", type=Path, default=DEFAULT_RATTLE_ROOT)
    ap.add_argument("--allow-custom-rattle", action="store_true", help="Allow a Rattle binary whose SHA-256 differs from release rattle-3237c1496")
    ap.add_argument("--measure-rss-src", type=Path, default=DEFAULT_MEASURE_RSS_SRC)
    ap.add_argument("--scratch-dir", type=Path, default=DEFAULT_SCRATCH, help="Optional private scratch parent (default: new private mkdtemp directory)")
    ap.add_argument("--out-dir", type=Path, required=True, help="New non-existing output directory for CSV/JSON results")
    ap.add_argument("--wait-lock", type=str, default=str(DEFAULT_LOCK), help="Atomic exclusive lock file path (empty disables locking; disallowed for --label official)")
    ap.add_argument("--lock-timeout", type=float, default=None, help="Optional max seconds to wait for the measurement lock")
    ap.add_argument("--lock-poll", type=float, default=15.0, help="Seconds between lock acquisition retries")
    ap.add_argument("--recover-stale-lock", action="store_true", help="Allow safe recovery of a confirmed-dead same-host lock file")
    ap.add_argument("--label", default="smoke_non_reportable", help="Run label stored in metadata (e.g. official or smoke_non_reportable)")
    args = ap.parse_args()

    out_dir = ensure_new_output_dir(args.out_dir)

    sizes = [int(x.strip()) for x in args.sizes.split(",") if x.strip()]
    layouts = [x.strip() for x in args.layouts.split(",") if x.strip()]
    cores_list = [int(x.strip()) for x in args.cores.split(",") if x.strip()]
    if args.reps < 1 or args.warmups < 0:
        raise SystemExit("--reps must be >= 1 and --warmups must be >= 0")

    try:
        allowed_cpus = set(os.sched_getaffinity(0)) if hasattr(os, "sched_getaffinity") else None
        cpu_map = resolve_cpu_specs(cores_list, args.cpu_pool, args.cpu_spec, allowed_cpus=allowed_cpus)
    except ValueError as exc:
        raise SystemExit(f"Invalid CPU specification: {exc}") from exc

    available_modes = list(ALL_MODES) + (list(WATCH_MODES) if args.include_watch else [])
    if args.modes:
        wanted = {m.strip() for m in args.modes.split(",") if m.strip()}
        selected_modes = [(t, m) for (t, m) in available_modes if m in wanted]
        if len(selected_modes) != len(wanted):
            found = {m for _, m in selected_modes}
            missing = wanted - found
            raise SystemExit(f"Unknown modes requested: {sorted(missing)}")
    else:
        selected_modes = available_modes

    if args.label == "official" and not args.wait_lock:
        raise SystemExit("Refusing unlocked official run: provide a valid --wait-lock path.")

    lock_path = Path(args.wait_lock) if args.wait_lock else None
    lock_obj = (
        MeasurementLock(
            lock_path,
            label=args.label,
            out_dir=out_dir,
            poll_s=args.lock_poll,
            timeout_s=args.lock_timeout,
            recover_stale=args.recover_stale_lock,
        )
        if lock_path is not None
        else None
    )

    def _raise_signal(signum, _frame):
        raise KeyboardInterrupt(f"Received signal {signum}")

    old_sigterm = signal.signal(signal.SIGTERM, _raise_signal) if hasattr(signal, "SIGTERM") else None
    expected_total_rows = len(sizes) * len(layouts) * len(cores_list) * (args.warmups + args.reps) * len(selected_modes)

    stage_out: Path | None = None
    run_scratch: Path | None = None
    rows: list[dict] = []
    lock_meta: dict = {"lock_mode": "disabled"}

    try:
        if lock_obj is not None:
            print(f"[lock] acquiring exclusive lock {lock_path}...", flush=True)
            acquired = lock_obj.acquire()
            lock_meta = {
                "lock_mode": "atomic_o_creat_excl",
                "lock_path": str(lock_path),
                "lock_owner_token": acquired["token"],
                "lock_acquired_utc": acquired["started_utc"],
                "recover_stale_enabled": args.recover_stale_lock,
                "recovered_note": lock_obj.recovered_note,
            }
            print(f"[lock] acquired pid={acquired['pid']} token={acquired['token'][:8]}...", flush=True)

        # Re-check output directory under the lock before creating any staging folder
        ensure_new_output_dir(out_dir)
        out_dir.parent.mkdir(parents=True, exist_ok=True)
        stage_out = Path(tempfile.mkdtemp(prefix=f".{out_dir.name}.stage_", dir=str(out_dir.parent)))
        if args.scratch_dir is not None:
            safe_scratch = validate_scratch_dir(args.scratch_dir)
            run_scratch = Path(tempfile.mkdtemp(
                prefix=f"run_{datetime.datetime.now(datetime.timezone.utc).strftime('%Y%m%d_%H%M%S_%f')}_",
                dir=str(safe_scratch),
            ))
        else:
            run_scratch = Path(tempfile.mkdtemp(prefix="rattlebench_p1_"))
        print(f"[scratch] using {run_scratch}", flush=True)
        print(f"[stage] outputs staged in {stage_out} -> {out_dir}", flush=True)

        uses_rattle = any(t == "rattle" for t, _ in selected_modes)
        rattle_prov = (
            verify_rattle_provenance(args.rattle_root, allow_custom=args.allow_custom_rattle)
            if uses_rattle
            else {"rattle_sha256": "unused", "rattle_is_known_release": None, "stdlib_rti_sha256": {}}
        )
        harness_commit, harness_dirty = _harness_git_info(REPO_ROOT)

        wrap_bin = ensure_measure_rss(run_scratch, args.measure_rss_src)

        rustc_ver = subprocess.check_output(["rustc", "--version"], env=env_with_toolchains(), text=True).strip()
        cargo_ver = subprocess.check_output(["cargo", "--version"], env=env_with_toolchains(), text=True).strip()

        meta_out = {
            "label": args.label,
            "timestamp_utc": datetime.datetime.now(datetime.timezone.utc).isoformat(),
            "harness_commit": harness_commit,
            "harness_dirty": harness_dirty,
            "rustc_version": rustc_ver,
            "cargo_version": cargo_ver,
            "rattle_bin": str(args.rattle_root / "build" / "rattle"),
            "rattle_sha256": rattle_prov["rattle_sha256"],
            "rattle_is_known_release": rattle_prov["rattle_is_known_release"],
            "stdlib_rti_sha256": rattle_prov["stdlib_rti_sha256"],
            "rustc_parallel_frontend": "unavailable on stable 1.100.1 (-Z threads is nightly-only)",
            "rustc_default_cgu": "16 (non-incremental) / 256 (incremental dev); overridden explicitly via -C codegen-units=<cores>",
            "rattle_threads_default": "available_parallelism(); overridden explicitly via --threads <cores>",
            "rattle_profile_flag": "PGO profile input for -O3, NOT a compile-time phase timer",
            "cpu_map": {str(k): v for k, v in cpu_map.items()},
            "sizes": sizes,
            "layouts": layouts,
            "cores": cores_list,
            "reps": args.reps,
            "warmups": args.warmups,
            "seed": args.seed,
            "modes": [m for _, m in selected_modes],
            "expected_total_rows": expected_total_rows,
            "lock_info": lock_meta,
            "timing_boundaries": {
                "measure_rss_exec": "CLOCK_MONOTONIC inside measure_rss wrapping fork/execvp/wait4 (excludes taskset, Python startup, verify_binary).",
                "fsync_plus_measure_rss": "edit_to_bin_ns = fsync_ns + measure_rss RB_WALL_NS; wall_ns = compiler_wall_ns = RB_WALL_NS.",
                "trigger_to_ok": "rattle_inc_noop_overhead: perf_counter_ns from stdin '\\n' write to unbuffered 'ok\\n'.",
                "fsync_plus_trigger_to_ok": "rattle_inc_{body,dep}: wall_ns = compiler_wall_ns (trigger->ok); edit_to_bin_ns = edit fsync start->ok.",
                "fsync_to_ok_incl_poll": "rattle_watch_body: wall_ns = edit_to_bin_ns (fsync start->ok incl. poll); compiler_wall_ns is post-fsync lower bound.",
                "telemetry_windows": "start_epoch_ms/end_epoch_ms bound the narrow timed window; outer_start_epoch_ms/outer_end_epoch_ms bound full run_one().",
            },
            "resource_accounting_limitations": RESOURCE_ACCOUNTING_NOTES,
        }
        (stage_out / "env_meta.json").write_text(json.dumps(meta_out, indent=2) + "\n", encoding="utf-8")

        csv_path = stage_out / "results.csv"
        rng = random.Random(args.seed)

        # Pre-generate base crates under the held lock for each (size, layout)
        crates_dir = run_scratch / "crates"
        base_crates = {}
        for sz in sizes:
            for lay in layouts:
                cdir = crates_dir / f"c_{sz}_{lay}"
                cname = f"rb_{sz}_{lay}"
                m = gs.generate(cdir, sz, args.seed + sz, lay, cname)
                base_crates[(sz, lay)] = (cdir, m)
                print(f"[gen] size={sz} layout={lay} actual_lines={m['actual_lines']} units={m['n_units']} files={m['n_files']} base={m['checksum_base']}", flush=True)

        with csv_path.open("w", newline="", encoding="utf-8") as f:
            writer = csv.DictWriter(f, fieldnames=CSV_FIELDS)
            writer.writeheader()
            f.flush()

            for sz in sizes:
                for lay in layouts:
                    cdir, m = base_crates[(sz, lay)]
                    for cores in cores_list:
                        cpu_list = cpu_map[cores]
                        total_rounds = args.warmups + args.reps
                        for r_idx in range(total_rounds):
                            is_warmup = r_idx < args.warmups
                            rep_num = r_idx if is_warmup else (r_idx - args.warmups)
                            order = list(selected_modes)
                            rng.shuffle(order)
                            for tool, mode in order:
                                if lock_obj is not None and not lock_obj.verify_ownership():
                                    raise RuntimeError(f"Lost ownership of measurement lock {lock_path}; aborting run")
                                t_outer_start_ms = time.time_ns() // 1_000_000
                                row = run_one(tool, mode, cdir, m, run_scratch, wrap_bin, args.rattle_root, cpu_list, cores, rep_num, is_warmup)
                                row["outer_start_epoch_ms"] = t_outer_start_ms
                                row["outer_end_epoch_ms"] = time.time_ns() // 1_000_000
                                writer.writerow(row)
                                f.flush()
                                rows.append(row)
                                tag = "W" if is_warmup else "M"
                                print(
                                    f"[{tag}] {mode:24s} sz={sz:<5d} {lay:6s} c={cores} r={rep_num} "
                                    f"comp={row['compiler_wall_ns']/1e6:8.2f}ms e2b={row['edit_to_bin_ns']/1e6:8.2f}ms "
                                    f"rss={row['max_rss_kb']//1024:4d}MB chk={row['run_check']}",
                                    flush=True,
                                )

        if len(rows) != expected_total_rows:
            raise RuntimeError(f"Incomplete row count: got {len(rows)}, expected {expected_total_rows}")

        # Summary (measured rows only)
        grouped: dict[tuple, list[dict]] = {}
        for r in rows:
            if r["is_warmup"] == 1:
                continue
            key = (r["size"], r["layout"], r["cores"], r["tool"], r["mode"])
            grouped.setdefault(key, []).append(r)

        summary = []
        for (sz, lay, cores, tool, mode), items in sorted(grouped.items()):
            walls_ms = [x["wall_ns"] / 1e6 for x in items]
            comp_ms = [x["compiler_wall_ns"] / 1e6 for x in items]
            fsync_ms = [x["fsync_ns"] / 1e6 for x in items]
            e2b_ms = [x["edit_to_bin_ns"] / 1e6 for x in items]
            rss_kb = [x["max_rss_kb"] for x in items]
            summary.append({
                "size": sz,
                "layout": lay,
                "cores": cores,
                "tool": tool,
                "mode": mode,
                "n": len(items),
                "timing_boundary": items[0]["timing_boundary"],
                "resource_scope": items[0]["resource_scope"],
                "median_wall_ms": round(median(walls_ms), 3),
                "median_compiler_wall_ms": round(median(comp_ms), 3),
                "median_fsync_ms": round(median(fsync_ms), 3),
                "median_edit_to_bin_ms": round(median(e2b_ms), 3),
                "min_wall_ms": round(min(walls_ms), 3),
                "max_wall_ms": round(max(walls_ms), 3),
                "median_rss_kb": int(median(rss_kb)),
            })
        (stage_out / "summary.json").write_text(
            json.dumps({"label": args.label, "summary": summary}, indent=2) + "\n",
            encoding="utf-8",
        )

        # Atomic promotion only after complete success
        if out_dir.exists():
            out_dir.rmdir()
        os.replace(stage_out, out_dir)
        stage_out = None
        print(f"DONE. Promoted {out_dir} ({len(rows)} rows).", flush=True)
    except BaseException as exc:
        fail_dir = save_failed_evidence(
            out_dir,
            stage_out,
            error=exc,
            label=args.label,
            completed_rows=len(rows),
            expected_rows=expected_total_rows,
            lock_meta=lock_meta,
        )
        if stage_out is not None:
            shutil.rmtree(stage_out, ignore_errors=True)
        print(f"ERROR: {type(exc).__name__}: {exc}", file=sys.stderr, flush=True)
        print(f"Failed run evidence preserved in: {fail_dir}", file=sys.stderr, flush=True)
        raise SystemExit(130 if isinstance(exc, KeyboardInterrupt) else 1)
    finally:
        if old_sigterm is not None:
            signal.signal(signal.SIGTERM, old_sigterm)
        if run_scratch is not None:
            shutil.rmtree(run_scratch, ignore_errors=True)
        if lock_obj is not None:
            lock_obj.release()


if __name__ == "__main__":
    main()
