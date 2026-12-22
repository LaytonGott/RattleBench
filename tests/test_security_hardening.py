#!/usr/bin/env python3
"""Offline security-hardening regression tests for RattleBench v1.0.1."""
from __future__ import annotations

import csv
import hashlib
import json
import os
import re
import shutil
import stat
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(REPO_ROOT / "scripts"))
sys.path.insert(0, str(REPO_ROOT))
sys.path.insert(0, str(REPO_ROOT / "compile_latency" / "scripts"))

import path_guards as pg  # noqa: E402
import render_hero as rh  # noqa: E402
import gen_source as gs  # noqa: E402
import run_p1 as p1  # noqa: E402
import run_benchmarks as rb  # noqa: E402


class TestStaticSupplyChainAndDocs(unittest.TestCase):
    def test_setup_script_static_hardening(self):
        src = (REPO_ROOT / "scripts" / "setup_wsl.sh").read_text(encoding="utf-8")
        # No curl-pipe-shell, no /latest/, no floating VERSION?m=text, no unused SHA256SUMS download
        self.assertIsNone(re.search(r"\|\s*(ba)?sh\b", src))
        self.assertNotIn("/latest/", src)
        self.assertNotIn("VERSION?m=text", src)
        self.assertNotIn("SHA256SUMS", src)
        self.assertIn("BAZELISK_VERIFY_SHA256=", src)
        self.assertIn("--allow-unofficial-rattle-binaries", src)
        self.assertIn("--skip-rattle-binaries", src)
        self.assertIn("--replace-binaries", src)
        self.assertIn("--proto '=https' --proto-redir '=https' --tlsv1.2", src)
        # Only one curl invocation, inside download_verified()
        curl_lines = [
            ln.strip() for ln in src.splitlines()
            if re.search(r"(?<![#\w])curl\s", ln)
            and not ln.strip().startswith("#")
            and not ln.strip().startswith("for cmd in ")
        ]
        self.assertEqual(len(curl_lines), 1, msg=f"Unexpected curl calls: {curl_lines}")
        self.assertIn("--proto-redir '=https'", curl_lines[0])

    def test_ci_workflow_pinned_and_hardened(self):
        wf = (REPO_ROOT / ".github" / "workflows" / "ci.yml").read_text(encoding="utf-8")
        self.assertNotIn("pull_request_target", wf)
        self.assertIn("permissions:\n  contents: read", wf)
        self.assertIn("timeout-minutes:", wf)
        self.assertIn("persist-credentials: false", wf)
        self.assertIn("ubuntu-24.04", wf)
        uses_lines = re.findall(r"uses:\s*(\S+)", wf)
        self.assertGreaterEqual(len(uses_lines), 2)
        for u in uses_lines:
            self.assertRegex(u, r"^[A-Za-z0-9_.-]+/[A-Za-z0-9_.-]+@[0-9a-f]{40}$")
        self.assertTrue((REPO_ROOT / "SECURITY.md").is_file())
        self.assertTrue((REPO_ROOT / ".github" / "dependabot.yml").is_file())

    def test_docs_warnings_and_no_stale_bazelisk_version(self):
        readme = (REPO_ROOT / "README.md").read_text(encoding="utf-8")
        repro = (REPO_ROOT / "REPRODUCIBILITY.md").read_text(encoding="utf-8")
        hw = (REPO_ROOT / "HARDWARE.md").read_text(encoding="utf-8")
        status = (REPO_ROOT / "STATUS.md").read_text(encoding="utf-8")
        contrib = (REPO_ROOT / "CONTRIBUTING.md").read_text(encoding="utf-8")

        for name, txt in (("README.md", readme), ("REPRODUCIBILITY.md", repro)):
            warn_pos = txt.lower().find("security warning")
            cmd_pos = txt.find("bash scripts/setup_wsl.sh")
            self.assertGreaterEqual(warn_pos, 0, msg=f"Missing warning in {name}")
            self.assertGreater(cmd_pos, warn_pos, msg=f"Warning must precede setup command in {name}")
            self.assertIn("not a security sandbox", txt.lower())
            self.assertIn("--allow-unofficial-rattle-binaries", txt)

        self.assertIn("SECURITY.md", readme)
        self.assertNotIn("Bazelisk launcher `9.4.0`", hw)
        self.assertNotIn("Bazelisk 9.4.0", status)
        self.assertIn("compile_latency/scripts/analyze_p1.py --check", contrib)
        self.assertIn("compile_latency/scripts/analyze_p1.py --check", readme)
        self.assertIn("no sandbox", contrib.lower())

    def test_render_hero_no_external_urls_and_safe_under_opt(self):
        svg = '<svg xmlns="http://www.w3.org/2000/svg" width="10" height="10"></svg>'
        html_doc = rh.build_html_wrapper(svg)
        self.assertIn("Content-Security-Policy", html_doc)
        self.assertIn("default-src 'none'", html_doc)
        # No external http(s) URLs outside the SVG namespace attribute
        stripped = html_doc.replace('xmlns="http://www.w3.org/2000/svg"', "")
        self.assertNotIn("http://", stripped)
        self.assertNotIn("https://", stripped)

        bad_summary = {
            "env": {
                "cpu_model": "Intel i9-12900K",
                "kernel": "Linux",
                "compilers": {"cpp": "g++", "rust": "rustc", "go": "go", "rattle_commit": "abc"},
                "flags": {"cpp": "x86-64-v3"},
                "runner_args": {"reps": 1},
            },
            "validation": {"01_matmul": {"ok": False}},
            "workloads": {"core": ["01_matmul"]},
        }
        with self.assertRaises(ValueError):
            rh.extract_metadata(bad_summary)

    def test_path_guards_protect_all_tracked_trees(self):
        for tree in ("results", "archive", "validation", "compile_latency", "charts", "workloads", "extras", "scripts", "tests"):
            with self.assertRaises(SystemExit):
                pg.ensure_unprotected_output(REPO_ROOT / tree / "probe", REPO_ROOT)

    def test_gen_source_refuses_non_empty_out_dir_without_force(self):
        with tempfile.TemporaryDirectory() as td:
            out = Path(td) / "existing"
            out.mkdir()
            sentinel = out / "keep.txt"
            sentinel.write_text("keep", encoding="utf-8")
            with self.assertRaises(ValueError):
                gs.generate(out, 1000, 123, "single", "rb_test")
            self.assertEqual(sentinel.read_text(encoding="utf-8"), "keep")

    def test_analyze_rejects_tampered_checksums_and_internal_gt_wall(self):
        with tempfile.TemporaryDirectory() as td:
            copy_dir = Path(td) / "results_copy"
            shutil.copytree(REPO_ROOT / "results", copy_dir)
            runs_csv = copy_dir / "raw" / "runs.csv"
            with runs_csv.open(encoding="utf-8") as f:
                rdr = csv.DictReader(f)
                fields = list(rdr.fieldnames)
                orig_rows = list(rdr)

            # Case 1: tamper ALL rattle_o3 checksums on 03_intsort while leaving validation.json ok=true
            rows1 = [dict(r) for r in orig_rows]
            for r in rows1:
                if r["workload"] == "03_intsort" and r["lang"] == "rattle_o3":
                    r["checksum"] = "deadbeef"
            with runs_csv.open("w", newline="", encoding="utf-8") as f:
                w = csv.DictWriter(f, fieldnames=fields)
                w.writeheader()
                w.writerows(rows1)
            proc1 = subprocess.run(
                [sys.executable, str(REPO_ROOT / "analyze.py"), "--results-dir", str(copy_dir), "--check"],
                stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True,
            )
            self.assertNotEqual(proc1.returncode, 0)
            self.assertIn("checksum mismatch", proc1.stderr.lower())

            # Case 2: internal_ns > wall_ns must fail
            rows2 = [dict(r) for r in orig_rows]
            rows2[0]["internal_ns"] = str(int(rows2[0]["wall_ns"]) + 1000)
            with runs_csv.open("w", newline="", encoding="utf-8") as f:
                w = csv.DictWriter(f, fieldnames=fields)
                w.writeheader()
                w.writerows(rows2)
            proc2 = subprocess.run(
                [sys.executable, str(REPO_ROOT / "analyze.py"), "--results-dir", str(copy_dir), "--check"],
                stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True,
            )
            self.assertNotEqual(proc2.returncode, 0)
            self.assertIn("internal_ns", proc2.stderr)

    def test_runner_guards_and_home_redaction(self):
        proc = subprocess.run(
            [sys.executable, str(REPO_ROOT / "run_benchmarks.py"), "--cpu", "-1"],
            stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True,
        )
        self.assertNotEqual(proc.returncode, 0)
        self.assertIn("--cpu must be >= 0", proc.stderr)

        home_sample = f"failed at {Path.home()}/secret/file"
        self.assertNotIn(str(Path.home()), rb._redact_home(home_sample))
        self.assertNotIn(str(Path.home()), p1._redact_home(home_sample))
        self.assertIsNone(p1.DEFAULT_SCRATCH)

        with tempfile.TemporaryDirectory() as td:
            fake_root = Path(td) / "rattle"
            (fake_root / "build").mkdir(parents=True)
            (fake_root / "build" / "rattle").write_bytes(b"not-the-real-binary")
            with self.assertRaises(SystemExit):
                rb.verify_rattle_provenance(fake_root, allow_custom=False)
            info = rb.verify_rattle_provenance(fake_root, allow_custom=True)
            self.assertFalse(info["rattle_is_known_release"])

    def test_orchestrate_uses_wsl_exec_and_terminates_cleanly(self):
        src = (REPO_ROOT / "validation" / "scripts" / "orchestrate_validation.py").read_text(encoding="utf-8")
        self.assertIn('"wsl", "--exec", "python3"', src)
        self.assertNotIn('"wsl", "--", "python3"', src)
        self.assertIn("proc.terminate()", src)
        self.assertIn("proc.kill()", src)
        base_src = (REPO_ROOT / "validation" / "scripts" / "run_baseline.py").read_text(encoding="utf-8")
        self.assertIn('"wsl", "--exec", "python3"', base_src)

    @unittest.skipUnless(os.name == "posix", "POSIX permissions and bash tests require Linux/WSL2")
    def test_p1_scratch_dir_rejects_world_writable_and_symlink(self):
        with tempfile.TemporaryDirectory() as td:
            td_p = Path(td)
            ww = td_p / "ww_dir"
            ww.mkdir()
            os.chmod(ww, 0o777)
            with self.assertRaisesRegex(ValueError, "writable"):
                p1.validate_scratch_dir(ww)

            target = td_p / "real_dir"
            target.mkdir(mode=0o700)
            link = td_p / "link_dir"
            link.symlink_to(target)
            with self.assertRaisesRegex(ValueError, "symlink"):
                p1.validate_scratch_dir(link)

            good = td_p / "good_dir"
            good.mkdir(mode=0o700)
            self.assertEqual(p1.validate_scratch_dir(good), good.resolve())

    @unittest.skipUnless(os.name == "posix", "bash tests require Linux/WSL2")
    def test_collect_env_handles_shell_metacharacters_and_rejects_unknown_flag(self):
        with tempfile.TemporaryDirectory() as td:
            evil = Path(td) / "dir ' $(touch PWNED) ; name"
            (evil / "build").mkdir(parents=True)
            (evil / "build" / "rattle").write_bytes(b"fake")
            proc = subprocess.run(
                ["bash", str(REPO_ROOT / "scripts" / "collect_env.sh"), "--rattle-root", str(evil)],
                stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True,
            )
            self.assertEqual(proc.returncode, 0, msg=proc.stderr)
            self.assertFalse((Path(td) / "PWNED").exists())
            data = json.loads(proc.stdout)
            exp = hashlib.sha256(b"fake").hexdigest()
            self.assertEqual(data["compilers"]["rattle_sha256"], exp)

            bad = subprocess.run(
                ["bash", str(REPO_ROOT / "scripts" / "collect_env.sh"), "--unknown-flag"],
                stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True,
            )
            self.assertNotEqual(bad.returncode, 0)

    @unittest.skipUnless(os.name == "posix", "bash tests require Linux/WSL2")
    def test_setup_wsl_offline_guards(self):
        setup = str(REPO_ROOT / "scripts" / "setup_wsl.sh")
        with tempfile.TemporaryDirectory() as td:
            td_p = Path(td)
            home = td_p / "home"
            home.mkdir()
            tools = td_p / "tools"
            iso = td_p / "iso"
            stub_bin = td_p / "stub_bin"
            stub_bin.mkdir()
            log_file = td_p / "curl.log"

            # Stub curl logs invocations and returns tampered bytes
            fake_curl = stub_bin / "curl"
            fake_curl.write_text(
                f"""#!/usr/bin/env bash
echo "$@" >> "{log_file}"
out=""
while [ $# -gt 0 ]; do
  if [ "$1" = "-o" ]; then out="$2"; shift 2; else shift; fi
done
printf 'tampered' > "$out"
""",
                encoding="utf-8",
            )
            os.chmod(fake_curl, 0o755)

            base_env = {
                "PATH": f"{stub_bin}:/usr/bin:/bin",
                "HOME": str(home),
                "RATTLEBENCH_TOOLS_DIR": str(tools),
                "RATTLEBENCH_RATTLE_DIR": str(iso),
            }

            # 1. Default run without opt-in flag fails before any curl call
            r1 = subprocess.run(
                ["bash", setup, "--skip-preflight", "--yes"],
                env=base_env, stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True,
            )
            self.assertNotEqual(r1.returncode, 0)
            self.assertIn("allow-unofficial-rattle-binaries", r1.stderr)
            self.assertFalse(log_file.exists())

            # 2. Non-interactive opt-in without --yes fails before any curl call
            r2 = subprocess.run(
                ["bash", setup, "--skip-preflight", "--allow-unofficial-rattle-binaries"],
                env=base_env, stdin=subprocess.DEVNULL, stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True,
            )
            self.assertNotEqual(r2.returncode, 0)
            self.assertIn("--yes", r2.stderr)
            self.assertFalse(log_file.exists())

            # 3. Altered rustup download fails SHA-256 and leaves no partial file
            r3 = subprocess.run(
                ["bash", setup, "--skip-preflight", "--allow-unofficial-rattle-binaries", "--yes"],
                env=base_env, stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True,
            )
            self.assertNotEqual(r3.returncode, 0)
            self.assertIn("SHA-256 mismatch", r3.stderr)
            self.assertTrue(log_file.exists())
            self.assertFalse((home / ".cargo" / "bin" / "rustc").exists())

            # 4. Existing go with wrong version is refused without --allow-version-mismatch
            fake_rustc = stub_bin / "rustc"
            fake_rustc.write_text("#!/usr/bin/env bash\necho 'rustc 1.100.1 (stub)'\n", encoding="utf-8")
            os.chmod(fake_rustc, 0o755)
            fake_go = stub_bin / "go"
            fake_go.write_text("#!/usr/bin/env bash\necho 'go version go1.20.0 linux/amd64'\n", encoding="utf-8")
            os.chmod(fake_go, 0o755)
            r4 = subprocess.run(
                ["bash", setup, "--skip-preflight", "--skip-rattle-binaries", "--yes"],
                env=base_env, stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True,
            )
            self.assertNotEqual(r4.returncode, 0)
            self.assertIn("does not match pinned", r4.stderr)

            # 5. Dirty / wrong-origin checkout is refused
            fake_go.write_text("#!/usr/bin/env bash\necho 'go version go1.27.5 linux/amd64'\n", encoding="utf-8")
            os.chmod(fake_go, 0o755)
            fake_bazel = stub_bin / "bazel"
            fake_bazel.write_text("#!/usr/bin/env bash\necho 'bazel 9.3.1'\n", encoding="utf-8")
            os.chmod(fake_bazel, 0o755)

            checkout = iso / "rattle"
            checkout.mkdir(parents=True)
            subprocess.check_call(["git", "-C", str(checkout), "init", "-q"])
            subprocess.check_call(["git", "-C", str(checkout), "remote", "add", "origin", "https://example.invalid/evil.git"])
            r5 = subprocess.run(
                ["bash", setup, "--skip-preflight", "--skip-rattle-binaries", "--yes"],
                env=base_env, stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True,
            )
            self.assertNotEqual(r5.returncode, 0)
            self.assertIn("origin is", r5.stderr)

            # 6. Existing custom compiler sentinel file is protected by SHA-256 check
            subprocess.check_call(["git", "-C", str(checkout), "remote", "set-url", "origin", "https://github.com/anthropics/rattle.git"])
            (checkout / "rattle" / "build").mkdir(parents=True)
            sentinel = checkout / "rattle" / "build" / "rattle"
            sentinel.write_bytes(b"my-source-built-rattle")
            r6 = subprocess.run(
                ["bash", setup, "--skip-preflight", "--skip-rattle-binaries", "--yes"],
                env=base_env, stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True,
            )
            self.assertNotEqual(r6.returncode, 0)
            self.assertEqual(sentinel.read_bytes(), b"my-source-built-rattle")

            # 7. Direct install_binary_safe test: refuse overwrite without --replace-binaries,
            #    back up and replace with --replace-binaries, skip when SHA matches.
            src_bin = td_p / "new_rattle"
            src_bin.write_bytes(b"official-bytes")
            exp_sha = hashlib.sha256(b"official-bytes").hexdigest()
            dest_bin = td_p / "target_rattle"
            dest_bin.write_bytes(b"custom-source-bytes")
            setup_txt = Path(setup).read_text(encoding="utf-8")
            fn_start = setup_txt.index("verify_sha256() {")
            fn_end = setup_txt.index("check_version_match() {")
            fn_block = setup_txt[fn_start:fn_end]
            ib_start = setup_txt.index("install_binary_safe() {")
            ib_end = setup_txt.index("# Preflight checks")
            ib_block = setup_txt[ib_start:ib_end]
            helper_script = f"set -euo pipefail\n{fn_block}\n{ib_block}\n"

            r_refuse = subprocess.run(
                ["bash", "-c", helper_script + f'REPLACE_BINARIES=0; install_binary_safe "{src_bin}" "{dest_bin}" "{exp_sha}"'],
                stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True,
            )
            self.assertNotEqual(r_refuse.returncode, 0)
            self.assertIn("Refusing to overwrite", r_refuse.stderr)
            self.assertEqual(dest_bin.read_bytes(), b"custom-source-bytes")

            r_replace = subprocess.run(
                ["bash", "-c", helper_script + f'REPLACE_BINARIES=1; install_binary_safe "{src_bin}" "{dest_bin}" "{exp_sha}"'],
                stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True,
            )
            self.assertEqual(r_replace.returncode, 0, msg=r_replace.stderr)
            self.assertEqual(dest_bin.read_bytes(), b"official-bytes")
            backups = list(td_p.glob("target_rattle.bak.*"))
            self.assertEqual(len(backups), 1)
            self.assertEqual(backups[0].read_bytes(), b"custom-source-bytes")

            r_skip = subprocess.run(
                ["bash", "-c", helper_script + f'REPLACE_BINARIES=0; install_binary_safe "{src_bin}" "{dest_bin}" "{exp_sha}"'],
                stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True,
            )
            self.assertEqual(r_skip.returncode, 0, msg=r_skip.stderr)
            self.assertIn("skipping", r_skip.stdout)

    def test_audit_fma_and_compare_binaries_refuse_overwrite_without_force(self):
        with tempfile.TemporaryDirectory() as td:
            td_p = Path(td)
            existing = td_p / "out.json"
            existing.write_text('{"keep": true}\n', encoding="utf-8")
            empty_bins = td_p / "bins"
            empty_bins.mkdir()
            for script, extra in [
                (REPO_ROOT / "scripts" / "audit_fma.py", ["--bin-dir", str(empty_bins)]),
                (REPO_ROOT / "validation" / "scripts" / "compare_binaries.py", ["--ref-bin", str(empty_bins), "--val-bin", str(empty_bins)]),
            ]:
                p = subprocess.run(
                    [sys.executable, str(script), *extra, "--out-json", str(existing)],
                    stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True,
                )
                self.assertNotEqual(p.returncode, 0)
                self.assertIn("Refusing to overwrite", p.stderr)
                self.assertEqual(existing.read_text(encoding="utf-8"), '{"keep": true}\n')

    def test_validation_session_rehashes_manifest_and_refuses_overwrite(self):
        with tempfile.TemporaryDirectory() as td:
            td_p = Path(td)
            work = td_p / "work"
            (work / "bin").mkdir(parents=True)
            wrap = work / "bin" / "measure_rss"
            wrap.write_bytes(b"wrapper")
            bfile = work / "bin" / "01_matmul_cpp"
            bfile.write_bytes(b"binary-orig")
            manifest = td_p / "manifest.json"
            manifest.write_text(
                json.dumps({
                    "work_dir": str(work),
                    "wrap_bin": str(wrap),
                    "wrap_sha256": hashlib.sha256(b"wrapper").hexdigest(),
                    "binaries": {
                        "01_matmul": {
                            "suite": "core",
                            "langs": {"cpp": str(bfile)},
                            "sha256": {"cpp": hashlib.sha256(b"binary-orig").hexdigest()},
                        }
                    },
                }),
                encoding="utf-8",
            )
            val_script = str(REPO_ROOT / "validation" / "scripts" / "run_validation_session.py")

            # Build mode refuses overwriting existing manifest
            r_build = subprocess.run(
                [sys.executable, val_script, "--mode", "build", "--manifest", str(manifest)],
                stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True,
            )
            self.assertNotEqual(r_build.returncode, 0)
            self.assertIn("already exists", r_build.stderr)

            # Tamper binary -> session mode refuses before executing anything
            bfile.write_bytes(b"binary-tampered")
            r_sess = subprocess.run(
                [
                    sys.executable, val_script, "--mode", "session",
                    "--manifest", str(manifest),
                    "--protocol", str(REPO_ROOT / "validation" / "protocol.json"),
                    "--session-name", "session_a",
                    "--out-dir", str(td_p / "sess_out"),
                    "--seed", "1",
                    "--win-csv", str(td_p / "w.csv"),
                    "--wsl-csv", str(td_p / "l.csv"),
                ],
                stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True,
            )
            self.assertNotEqual(r_sess.returncode, 0)
            self.assertIn("SHA-256 mismatch", r_sess.stderr)


if __name__ == "__main__":
    unittest.main()
