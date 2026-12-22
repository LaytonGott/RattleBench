#!/usr/bin/env python3
"""Unit and integration tests for P1 CPU specs, locking, collisions, stderr draining, and timing boundaries."""
import json
import os
import re
import subprocess
import sys
import tempfile
import threading
import unittest
from pathlib import Path
from unittest.mock import patch

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))
import gen_source as gs  # noqa: E402
import run_p1 as p1  # noqa: E402


class TestCpuSpecParsing(unittest.TestCase):
    def test_unambiguous_semicolon_and_repeated_flags(self):
        expected = {1: "0", 8: "0,2,4,6,8,10,12,14"}
        self.assertEqual(
            p1.resolve_cpu_specs([1, 8], "12-23", "1:0;8:0,2,4,6,8,10,12,14"),
            expected,
        )
        self.assertEqual(
            p1.resolve_cpu_specs([1, 8], "12-23", ["1:0", "8:0,2,4,6,8,10,12,14"]),
            expected,
        )
        self.assertEqual(
            p1.resolve_cpu_specs([1, 8], "12-23", "1:12;8:12-19"),
            {1: "12", 8: "12,13,14,15,16,17,18,19"},
        )

    def test_documented_readme_command_parses_exact_affinity(self):
        readme = (HERE.parent / "README.md").read_text(encoding="utf-8")
        m = re.search(r'--cpu-spec\s+"([^"]+)"', readme)
        self.assertIsNotNone(m, "Documented --cpu-spec flag not found in README.md")
        spec = m.group(1)
        mapping = p1.resolve_cpu_specs([1, 8], "12-23", spec)
        self.assertEqual(mapping, {1: "0", 8: "0,2,4,6,8,10,12,14"})
        self.assertEqual(len(p1.parse_cpu_list(mapping[1])), 1)
        self.assertEqual(len(p1.parse_cpu_list(mapping[8])), 8)

    def test_rejects_ambiguous_malformed_and_mismatched_specs(self):
        bad_cases = [
            # Old buggy comma-separated multi-entry command must be rejected
            ([1, 8], "1:0,8:0,2,4,6,8,10,12,14", None),
            # Mismatched counts
            ([1, 8], "1:0;8:0", None),
            ([1, 8], "1:0;8:0,2", None),
            ([1, 8], "1:0,2;8:0-7", None),
            # Duplicate CPUs or keys
            ([1, 8], "1:0;8:0,0,2,4,6,8,10,12", None),
            ([1, 8], "1:0;1:2;8:0-7", None),
            # Empty / malformed / reversed
            ([1, 8], "", None),
            ([1, 8], "1:0;;8:0-7", None),
            ([1, 8], "1:0;8:0,,2", None),
            ([1, 8], "1:0;8:14-0", None),
            ([1, 8], "1:abc", None),
            ([1, 8], "0:0", None),
            ([1, 8], "1:-1", None),
            ([1, 8], "1:0;4:0,2,4,6", None),
            # Unavailable CPU
            ([1, 8], "1:0;8:0,2,4,6,8,10,12,14", {0, 2, 4, 6, 8, 10, 12}),
        ]
        for cores, spec, allowed in bad_cases:
            with self.subTest(cores=cores, spec=spec, allowed=allowed):
                with self.assertRaises(ValueError):
                    p1.resolve_cpu_specs(cores, "12-23", spec, allowed_cpus=allowed)

        # Duplicate / non-positive --cores rejected
        with self.assertRaises(ValueError):
            p1.resolve_cpu_specs([1, 1], "12-23", None)
        with self.assertRaises(ValueError):
            p1.resolve_cpu_specs([0], "12-23", None)

    def test_pool_fallback_and_insufficient_pool(self):
        self.assertEqual(
            p1.resolve_cpu_specs([1, 8], "12-23", None),
            {1: "12", 8: "12,13,14,15,16,17,18,19"},
        )
        with self.assertRaises(ValueError):
            p1.resolve_cpu_specs([8], "12-15", None)

    def test_cli_rejects_old_comma_spec_before_running(self):
        proc = subprocess.run(
            [
                sys.executable, str(HERE / "run_p1.py"),
                "--cores", "1,8",
                "--cpu-spec", "1:0,8:0,2,4,6,8,10,12,14",
                "--wait-lock", "",
                "--out-dir", str(HERE / "_should_not_exist"),
            ],
            stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True,
        )
        self.assertNotEqual(proc.returncode, 0)
        self.assertIn("Invalid CPU specification", proc.stderr)
        self.assertFalse((HERE / "_should_not_exist").exists())

    def test_run_wrapped_requires_rb_wall_ns_on_success(self):
        class FakeProc:
            returncode = 0
            stdout = ""
            stderr = ""

        with patch.object(p1.subprocess, "run", return_value=FakeProc()):
            with self.assertRaises(RuntimeError):
                p1.run_wrapped(Path("/bin/true"), "0", ["echo"])

    def test_ensure_measure_rss_rebuilds_fresh_and_uses_run_scratch(self):
        with tempfile.TemporaryDirectory() as td:
            td_p = Path(td)
            src = td_p / "measure_rss.c"
            src.write_text("int main(void) { return 0; }\n", encoding="utf-8")
            run_scratch = td_p / "run_unique_123"
            stale = run_scratch / "bin" / "measure_rss"
            stale.parent.mkdir(parents=True, exist_ok=True)
            stale.write_bytes(b"stale")
            calls = []

            def fake_run(cmd, check=False):
                calls.append(cmd)
                Path(cmd[cmd.index("-o") + 1]).write_bytes(b"fresh")

            with patch.object(p1.subprocess, "run", side_effect=fake_run):
                out = p1.ensure_measure_rss(run_scratch, src)
            self.assertEqual(out, stale)
            self.assertEqual(len(calls), 1)
            self.assertEqual(calls[0][:2], ["gcc", "-O2"])
            self.assertEqual(stale.read_bytes(), b"fresh")

            # Confirm main() passes run_scratch (not shared args.scratch_dir) to ensure_measure_rss
            runner_src = (HERE / "run_p1.py").read_text(encoding="utf-8")
            self.assertIn("ensure_measure_rss(run_scratch, args.measure_rss_src)", runner_src)
            self.assertNotIn("ensure_measure_rss(args.scratch_dir, args.measure_rss_src)", runner_src)

            # Missing source fails explicitly
            with self.assertRaises(FileNotFoundError):
                p1.ensure_measure_rss(td_p / "other", td_p / "does_not_exist.c")


class TestMeasurementLockAndCollisions(unittest.TestCase):
    def test_atomic_lock_exclusivity_under_thread_and_process_contention(self):
        with tempfile.TemporaryDirectory() as td:
            lock_path = Path(td) / "MEASUREMENT_LOCK"
            winners = []
            errors = []
            barrier = threading.Barrier(8)

            def worker(idx: int):
                lk = p1.MeasurementLock(lock_path, label=f"t{idx}", out_dir=Path(td) / f"o{idx}", poll_s=0.02, timeout_s=0.15)
                barrier.wait()
                try:
                    lk.acquire()
                    winners.append(lk)
                except TimeoutError:
                    errors.append(idx)

            threads = [threading.Thread(target=worker, args=(i,)) for i in range(8)]
            for t in threads:
                t.start()
            for t in threads:
                t.join()
            self.assertEqual(len(winners), 1)
            self.assertEqual(len(errors), 7)
            self.assertTrue(winners[0].verify_ownership())
            self.assertTrue(winners[0].release())
            self.assertFalse(lock_path.exists())

            # Subprocess contention: hold lock in parent, child must time out without removing lock
            parent_lk = p1.MeasurementLock(lock_path, label="parent", out_dir=Path(td) / "p", poll_s=0.02, timeout_s=0.5)
            parent_lk.acquire()
            try:
                child_code = (
                    f"import sys; from pathlib import Path; sys.path.insert(0, {str(HERE)!r}); "
                    f"import run_p1 as p1; "
                    f"lk = p1.MeasurementLock(Path({str(lock_path)!r}), label='child', out_dir=Path({str(td)!r}), poll_s=0.02, timeout_s=0.1); "
                    f"lk.acquire()"
                )
                proc = subprocess.run([sys.executable, "-c", child_code], stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True)
                self.assertNotEqual(proc.returncode, 0)
                self.assertIn("TimeoutError", proc.stderr)
                self.assertTrue(parent_lk.verify_ownership())
            finally:
                parent_lk.release()

    def test_ownership_verification_refuses_foreign_lock_release(self):
        with tempfile.TemporaryDirectory() as td:
            lock_path = Path(td) / "MEASUREMENT_LOCK"
            lk = p1.MeasurementLock(lock_path, label="orig", out_dir=Path(td) / "o", poll_s=0.02, timeout_s=0.1)
            lk.acquire()
            # Simulate replacement by another owner
            foreign = {"pid": os.getpid(), "token": "foreign-token-1234", "host": "other", "label": "foreign"}
            lock_path.write_text(json.dumps(foreign), encoding="utf-8")
            self.assertFalse(lk.verify_ownership())
            self.assertFalse(lk.release())
            self.assertTrue(lock_path.exists())
            self.assertEqual(json.loads(lock_path.read_text(encoding="utf-8"))["token"], "foreign-token-1234")

    def test_stale_lock_recovery_safety(self):
        import socket

        with tempfile.TemporaryDirectory() as td:
            lock_path = Path(td) / "MEASUREMENT_LOCK"
            # Launch and wait for a short subprocess so we have a guaranteed-dead PID
            dead_proc = subprocess.Popen([sys.executable, "-c", "pass"])
            dead_proc.wait()
            dead_pid = dead_proc.pid

            # 1. Dead same-host lock is NOT removed unless recover_stale=True
            lock_path.write_text(json.dumps({
                "pid": dead_pid, "token": "deadtok1", "host": socket.gethostname(), "label": "crashed",
            }), encoding="utf-8")
            lk_no = p1.MeasurementLock(lock_path, label="new", out_dir=Path(td) / "o", poll_s=0.02, timeout_s=0.08, recover_stale=False)
            with self.assertRaises(TimeoutError):
                lk_no.acquire()
            self.assertTrue(lock_path.exists())

            # 2. With recover_stale=True, confirmed-dead same-host lock is safely recovered
            lk_yes = p1.MeasurementLock(lock_path, label="new", out_dir=Path(td) / "o", poll_s=0.02, timeout_s=0.5, recover_stale=True)
            lk_yes.acquire()
            self.assertTrue(lk_yes.verify_ownership())
            self.assertIn("Recovered stale lock", lk_yes.recovered_note)
            lk_yes.release()

            # 3. Cross-host lock is NEVER auto-recovered
            lock_path.write_text(json.dumps({
                "pid": dead_pid, "token": "crosstok", "host": "some-other-host-xyz", "label": "remote",
            }), encoding="utf-8")
            lk_cross = p1.MeasurementLock(lock_path, label="new", out_dir=Path(td) / "o", poll_s=0.02, timeout_s=0.08, recover_stale=True)
            with self.assertRaises(TimeoutError):
                lk_cross.acquire()
            self.assertTrue(lock_path.exists())

            # 4. Corrupt lock is NEVER auto-recovered
            lock_path.write_text("{not valid json", encoding="utf-8")
            lk_corrupt = p1.MeasurementLock(lock_path, label="new", out_dir=Path(td) / "o", poll_s=0.02, timeout_s=0.08, recover_stale=True)
            with self.assertRaises(TimeoutError):
                lk_corrupt.acquire()
            self.assertTrue(lock_path.exists())

            # 5. Live same-host PID is NEVER auto-recovered
            lock_path.write_text(json.dumps({
                "pid": os.getpid(), "token": "livetok", "host": socket.gethostname(), "label": "live",
            }), encoding="utf-8")
            lk_live = p1.MeasurementLock(lock_path, label="new", out_dir=Path(td) / "o", poll_s=0.02, timeout_s=0.08, recover_stale=True)
            with self.assertRaises(TimeoutError):
                lk_live.acquire()
            self.assertTrue(lock_path.exists())

    def test_output_collision_refused_and_official_unlocked_refused(self):
        with tempfile.TemporaryDirectory() as td:
            out_dir = Path(td) / "existing_out"
            out_dir.mkdir()
            sentinel = out_dir / "results.csv"
            sentinel.write_text("do-not-overwrite\n", encoding="utf-8")
            lock_path = Path(td) / "MEASUREMENT_LOCK"

            proc = subprocess.run(
                [
                    sys.executable, str(HERE / "run_p1.py"),
                    "--sizes", "1000", "--cores", "1", "--cpu-spec", "1:0",
                    "--wait-lock", str(lock_path), "--out-dir", str(out_dir),
                ],
                stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True,
            )
            self.assertNotEqual(proc.returncode, 0)
            self.assertIn("not empty", proc.stderr)
            self.assertEqual(sentinel.read_text(encoding="utf-8"), "do-not-overwrite\n")
            self.assertFalse(lock_path.exists())

            # Existing file at --out-dir refused
            out_file = Path(td) / "out_is_file"
            out_file.write_text("file\n", encoding="utf-8")
            pf = subprocess.run(
                [
                    sys.executable, str(HERE / "run_p1.py"),
                    "--sizes", "1000", "--cores", "1", "--cpu-spec", "1:0",
                    "--wait-lock", str(lock_path), "--out-dir", str(out_file),
                ],
                stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True,
            )
            self.assertNotEqual(pf.returncode, 0)

            # Official unlocked run refused
            p_off = subprocess.run(
                [
                    sys.executable, str(HERE / "run_p1.py"),
                    "--sizes", "1000", "--cores", "1", "--cpu-spec", "1:0",
                    "--label", "official", "--wait-lock", "",
                    "--out-dir", str(Path(td) / "new_off"),
                ],
                stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True,
            )
            self.assertNotEqual(p_off.returncode, 0)
            self.assertIn("Refusing unlocked official run", p_off.stderr)

    def test_failed_run_preserves_evidence_and_releases_lock(self):
        with tempfile.TemporaryDirectory() as td:
            out_dir = Path(td) / "failing_run"
            lock_path = Path(td) / "MEASUREMENT_LOCK"
            # Missing measure_rss source guarantees failure after lock acquisition & staging
            proc = subprocess.run(
                [
                    sys.executable, str(HERE / "run_p1.py"),
                    "--sizes", "1000", "--cores", "1", "--cpu-spec", "1:0",
                    "--reps", "1", "--warmups", "0",
                    "--measure-rss-src", str(Path(td) / "nonexistent_measure_rss.c"),
                    "--scratch-dir", str(Path(td) / "scratch"),
                    "--wait-lock", str(lock_path),
                    "--out-dir", str(out_dir),
                ],
                stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True,
            )
            self.assertNotEqual(proc.returncode, 0)
            self.assertFalse(out_dir.exists(), "Failed run must not promote out_dir")
            self.assertFalse(lock_path.exists(), "Failed run must release its own lock")
            failed_dirs = list(Path(td).glob("failing_run.failed_*"))
            self.assertEqual(len(failed_dirs), 1)
            finfo = json.loads((failed_dirs[0] / "failure.json").read_text(encoding="utf-8"))
            self.assertEqual(finfo["expected_rows"], len(p1.ALL_MODES))
            self.assertEqual(finfo["completed_rows"], 0)


class TestStderrDrainerAndTimingBoundaries(unittest.TestCase):
    def test_stderr_drainer_handles_large_stderr_without_deadlock(self):
        # Emit 512 KiB to stderr (8x Linux 64 KiB pipe buffer) before writing ok to stdout
        script = (
            "import sys; "
            "sys.stderr.write('X' * (512 * 1024)); sys.stderr.flush(); "
            "sys.stdout.write('ok\\n'); sys.stdout.flush()"
        )
        proc = subprocess.Popen(
            [sys.executable, "-c", script],
            stdout=subprocess.PIPE, stderr=subprocess.PIPE, bufsize=0,
        )
        drainer = p1.StderrDrainer(proc.stderr).start()
        out = proc.stdout.readline()
        proc.wait(timeout=15)
        captured = drainer.join(timeout=10)
        self.assertEqual(out.strip(), b"ok")
        self.assertGreaterEqual(drainer.total_bytes, 512 * 1024)
        self.assertTrue(drainer.truncated)
        self.assertTrue(len(captured) <= 256 * 1024)
        proc.stdout.close()
        proc.stderr.close()

    @unittest.skipUnless(os.name == "posix", "taskset + shell mock require POSIX/WSL2")
    def test_incremental_and_watch_timing_boundaries_with_large_stderr(self):
        with tempfile.TemporaryDirectory() as td:
            td_p = Path(td)
            cdir = td_p / "crate"
            meta = gs.generate(cdir, 1000, 123, "single", "rb_mock")
            # Mock compiler supporting both --incremental and --watch, writing 512 KiB to stderr per build
            mock = td_p / "mock_rattle.py"
            mock.write_text(
                f"""#!/usr/bin/env python3
import os, stat, sys, time
args = sys.argv[1:]
mode = "watch" if "--watch" in args else "inc"
out_bin = args[args.index("--output") + 1]
src_arg = args[-1].split("=", 1)[1].split(",", 1)[0]
def emit(chk):
    sys.stderr.write("W" * (512 * 1024) + "\\n")
    sys.stderr.flush()
    with open(out_bin, "w") as f:
        f.write(f"#!/bin/sh\\necho {{chk}}\\n")
    os.chmod(out_bin, 0o755)
    sys.stdout.write("ok\\n")
    sys.stdout.flush()
orig = open(src_arg, "rb").read()
emit({meta["checksum_base"]!r})
if mode == "inc":
    line = sys.stdin.readline()
    if line:
        time.sleep(0.02)
        changed = open(src_arg, "rb").read() != orig
        emit({meta["checksum_body_edit"]!r} if changed else {meta["checksum_base"]!r})
    sys.stdin.readline()
else:
    while True:
        time.sleep(0.005)
        if open(src_arg, "rb").read() != orig:
            time.sleep(0.02)
            emit({meta["checksum_body_edit"]!r})
            break
""",
                encoding="utf-8",
            )
            os.chmod(mock, 0o755)

            # Incremental body edit
            w_inc = p1.copy_crate(cdir, td_p / "w_inc")
            r_inc = p1.run_rattle_incremental(
                td_p, "0", 1, w_inc, meta, "body", "mock_inc",
                rattle_bin_override=mock, extra_lib_args=[],
            )
            self.assertEqual(r_inc["timing_boundary"], "fsync_plus_trigger_to_ok")
            self.assertEqual(r_inc["resource_scope"], "proc_pid_stat_plus_session_vmhwm")
            self.assertGreater(r_inc["fsync_ns"], 0)
            self.assertEqual(r_inc["wall_ns"], r_inc["compiler_wall_ns"])
            self.assertGreaterEqual(r_inc["edit_to_bin_ns"], r_inc["fsync_ns"] + r_inc["compiler_wall_ns"])
            self.assertLessEqual(r_inc["start_epoch_ms"], r_inc["end_epoch_ms"])
            self.assertIn("stderr_truncated=true", r_inc["notes"])

            # Watch body edit
            w_watch = p1.copy_crate(cdir, td_p / "w_watch")
            r_watch = p1.run_rattle_watch(
                td_p, "0", 1, w_watch, meta, "mock_watch",
                rattle_bin_override=mock, extra_lib_args=[],
            )
            self.assertEqual(r_watch["timing_boundary"], "fsync_to_ok_incl_poll")
            self.assertEqual(r_watch["resource_scope"], "proc_pid_stat_plus_session_vmhwm")
            self.assertGreater(r_watch["fsync_ns"], 0)
            self.assertEqual(r_watch["wall_ns"], r_watch["edit_to_bin_ns"])
            self.assertGreaterEqual(r_watch["edit_to_bin_ns"], r_watch["compiler_wall_ns"])
            self.assertLessEqual(r_watch["start_epoch_ms"], r_watch["end_epoch_ms"])
            self.assertIn("stderr_truncated=true", r_watch["notes"])

            # Incremental noop overhead
            w_noop = p1.copy_crate(cdir, td_p / "w_noop")
            r_noop = p1.run_rattle_incremental(
                td_p, "0", 1, w_noop, meta, "noop", "mock_noop",
                rattle_bin_override=mock, extra_lib_args=[],
            )
            self.assertEqual(r_noop["timing_boundary"], "trigger_to_ok")
            self.assertEqual(r_noop["fsync_ns"], 0)
            self.assertEqual(r_noop["edit_to_bin_ns"], r_noop["compiler_wall_ns"])


if __name__ == "__main__":
    unittest.main()
