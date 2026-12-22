#!/usr/bin/env python3
"""Offline security-hardening regression tests for RattleBench v1.0.1."""
from __future__ import annotations

import csv
import hashlib
import io
import json
import os
import re
import shutil
import subprocess
import sys
import tarfile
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


def _sha256_bytes(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def _sha256_file(path: Path) -> str:
    return hashlib.sha256(path.read_bytes()).hexdigest()


def _make_isolated_sys_bin(dest: Path) -> Path:
    """Create a sys_bin mirroring /usr/bin and /bin without host toolchains or curl."""
    excluded = {"go", "gofmt", "rustc", "cargo", "rustup", "bazel", "bazelisk", "curl"}
    dest.mkdir(parents=True, exist_ok=True)
    for src_dir in (Path("/usr/bin"), Path("/bin")):
        if not src_dir.is_dir():
            continue
        for entry in src_dir.iterdir():
            if entry.name in excluded:
                continue
            link = dest / entry.name
            if not link.exists() and not link.is_symlink():
                link.symlink_to(entry)
    return dest


def _make_tar_gz(dest: Path, files: dict[str, tuple[bytes, int]]) -> str:
    """Create a deterministic tar.gz with (content, mode) entries and return its SHA-256."""
    with tarfile.open(dest, "w:gz") as tf:
        for arcname, (content, mode) in sorted(files.items()):
            info = tarfile.TarInfo(name=arcname)
            info.size = len(content)
            info.mode = mode
            info.mtime = 0
            tf.addfile(info, io.BytesIO(content))
    return _sha256_file(dest)


def _replace_sh_var(src: str, name: str, value: str) -> str:
    new_src, count = re.subn(
        rf'^{re.escape(name)}="[^"]*"$',
        f'{name}="{value}"',
        src,
        flags=re.MULTILINE,
    )
    if count != 1:
        raise AssertionError(f"Expected exactly 1 assignment for {name}, replaced {count}")
    return new_src


class TestStaticSupplyChainAndDocs(unittest.TestCase):
    def test_setup_script_static_hardening(self):
        src = (REPO_ROOT / "scripts" / "setup_wsl.sh").read_text(encoding="utf-8")
        # No curl-pipe-shell, no /latest/, no floating VERSION?m=text, no unused SHA256SUMS download
        self.assertIsNone(re.search(r"\|\s*(ba)?sh\b", src))
        self.assertNotIn("/latest/", src)
        self.assertNotIn("VERSION?m=text", src)
        self.assertNotIn("SHA256SUMS", src)
        # Bazelisk must be completely removed from setup_wsl.sh executable code
        code_lines = [ln for ln in src.splitlines() if not ln.strip().startswith("#")]
        non_echo_code = "\n".join(ln for ln in code_lines if not ln.strip().startswith("echo "))
        code_only = "\n".join(code_lines)
        self.assertNotIn("bazelisk", non_echo_code.lower())
        self.assertNotIn("BAZELISK", code_only)
        self.assertIn('"$BAZEL_BIN" build', code_only)
        self.assertIn('"$BAZEL_BIN" shutdown', code_only)
        self.assertIn("--allow-unofficial-rattle-binaries", src)
        self.assertIn("--skip-rattle-binaries", src)
        self.assertIn("--replace-binaries", src)
        self.assertIn("--proto '=https' --proto-redir '=https' --tlsv1.2", src)
        self.assertIn("git -C \"$checkout\" status --porcelain -uall", code_only)
        self.assertIn(r"^rustc 1\.100\.1([ +-]|$)", code_only)
        self.assertIn(r"^go version go1\.27\.5([ +-]|$)", code_only)
        self.assertIn(r"^bazel\ 9\.3\.1([ +-]|$)", code_only)
        # Only one curl invocation, inside download_verified()
        curl_lines = [
            ln.strip() for ln in code_lines
            if re.search(r"(?<![#\w])curl\s", ln)
            and not ln.strip().startswith("for cmd in ")
        ]
        self.assertEqual(len(curl_lines), 1, msg=f"Unexpected curl calls: {curl_lines}")
        self.assertIn("--proto-redir '=https'", curl_lines[0])

    def test_bash_n_checks_each_script_separately(self):
        for rel in (".github/workflows/ci.yml", "README.md", "CONTRIBUTING.md"):
            txt = (REPO_ROOT / rel).read_text(encoding="utf-8")
            self.assertIn("bash -n scripts/setup_wsl.sh", txt, msg=f"Missing setup_wsl.sh check in {rel}")
            self.assertIn("bash -n scripts/collect_env.sh", txt, msg=f"Missing collect_env.sh check in {rel}")
            for m in re.finditer(r"bash\s+-n\s+([^\n`&|;]+)", txt):
                args = m.group(1).strip().split()
                if args and args[0].endswith(".sh"):
                    self.assertEqual(
                        len(args), 1,
                        msg=f"bash -n only checks its first script argument in {rel}: {m.group(0)!r}",
                    )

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
        security = (REPO_ROOT / "SECURITY.md").read_text(encoding="utf-8")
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
            self.assertIn("--allow-custom-rattle", txt)

        self.assertIn("SECURITY.md", readme)
        self.assertIn("antt && rustup target add x86_64-unknown-linux-musl", repro)
        self.assertIn("nightly-2026-08-15", repro)
        self.assertIn("rattle/rattle && ./bootstrap.sh", repro)
        self.assertIn("x86_64-unknown-linux-musl", repro)
        self.assertIn(".cache/bazelisk", repro)
        self.assertIn("shared", repro.lower())
        self.assertNotIn("v1.0.x", security)
        self.assertIn("v1.0.1", security)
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

            def run_mutated(rows):
                with runs_csv.open("w", newline="", encoding="utf-8") as f:
                    w = csv.DictWriter(f, fieldnames=fields)
                    w.writeheader()
                    w.writerows(rows)
                return subprocess.run(
                    [sys.executable, str(REPO_ROOT / "analyze.py"), "--results-dir", str(copy_dir), "--check"],
                    stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True,
                )

            # Case 1: tamper ALL rattle_o3 checksums on 03_intsort while leaving validation.json ok=true
            rows1 = [dict(r) for r in orig_rows]
            for r in rows1:
                if r["workload"] == "03_intsort" and r["lang"] == "rattle_o3":
                    r["checksum"] = "deadbeef"
            proc1 = run_mutated(rows1)
            self.assertNotEqual(proc1.returncode, 0)
            self.assertIn("checksum mismatch", proc1.stderr.lower())

            # Case 2: internal_ns > wall_ns must fail
            rows2 = [dict(r) for r in orig_rows]
            rows2[0]["internal_ns"] = str(int(rows2[0]["wall_ns"]) + 1000)
            proc2 = run_mutated(rows2)
            self.assertNotEqual(proc2.returncode, 0)
            self.assertIn("internal_ns", proc2.stderr)

            # Case 3: 01_matmul C++-only tamper while leaving validation.json ok=true
            rows3 = [dict(r) for r in orig_rows]
            for r in rows3:
                if r["workload"] == "01_matmul" and r["lang"] == "cpp":
                    r["checksum"] = "-99.000000:80014129.768187"
            proc3 = run_mutated(rows3)
            self.assertNotEqual(proc3.returncode, 0)
            self.assertIn("fp tolerance", proc3.stderr.lower())

            # Case 4: 01_matmul all languages set to deadbeef while leaving validation.json ok=true
            rows4 = [dict(r) for r in orig_rows]
            for r in rows4:
                if r["workload"] == "01_matmul":
                    r["checksum"] = "deadbeef"
            proc4 = run_mutated(rows4)
            self.assertNotEqual(proc4.returncode, 0)
            self.assertIn("malformed 01_matmul checksum", proc4.stderr.lower())

            # Case 5: 01_matmul all languages set to non-finite float
            rows5 = [dict(r) for r in orig_rows]
            for r in rows5:
                if r["workload"] == "01_matmul":
                    r["checksum"] = "nan:80014129.768187"
            proc5 = run_mutated(rows5)
            self.assertNotEqual(proc5.returncode, 0)
            self.assertIn("non-finite 01_matmul checksum", proc5.stderr.lower())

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
            td_p = Path(td)
            fake_root = td_p / "rattle"
            (fake_root / "build").mkdir(parents=True)
            (fake_root / "build" / "rattle").write_bytes(b"not-the-real-binary")

            # Both runners reject custom binary without allow_custom=True
            for mod in (rb, p1):
                with self.assertRaises(SystemExit) as cm:
                    mod.verify_rattle_provenance(fake_root, allow_custom=False)
                self.assertIn("allow-custom-rattle", str(cm.exception))

            # Both runners reject missing stdlib .rti files early, even with allow_custom=True
            for mod in (rb, p1):
                with self.assertRaises(SystemExit) as cm:
                    mod.verify_rattle_provenance(fake_root, allow_custom=True)
                self.assertIn("Missing Rattle stdlib .rti", str(cm.exception))
                self.assertIn("core.rti", str(cm.exception))

            # Rejected compiler via CLI leaves no output dir or hidden .stage_ dir
            out_parent = td_p / "out_parent"
            out_parent.mkdir()
            out_dir = out_parent / "run1"
            cli_rej = subprocess.run(
                [
                    sys.executable, str(REPO_ROOT / "run_benchmarks.py"),
                    "--rattle-root", str(fake_root),
                    "--output-dir", str(out_dir),
                    "--reps", "1", "--warmups", "0", "--compile-reps", "1", "--cpu", "0",
                ],
                stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True,
            )
            self.assertNotEqual(cli_rej.returncode, 0)
            self.assertIn("allow-custom-rattle", cli_rej.stderr)
            self.assertEqual(list(out_parent.iterdir()), [], msg=f"Unexpected leftover dirs: {list(out_parent.iterdir())}")

            # Once all stdlib .rti files exist, allow_custom=True succeeds and records hashes
            for crate in rb.RATTLE_STDLIB_CRATES:
                rti = fake_root / "bazel-bin" / "library" / crate / f"{crate}.rti"
                rti.parent.mkdir(parents=True, exist_ok=True)
                rti.write_bytes(f"rti-{crate}".encode("utf-8"))
            info = rb.verify_rattle_provenance(fake_root, allow_custom=True)
            self.assertFalse(info["rattle_is_known_release"])
            self.assertEqual(set(info["stdlib_rti_sha256"]), set(rb.RATTLE_STDLIB_CRATES))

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
            self.assertEqual(data["compilers"]["rattle_sha256"], _sha256_bytes(b"fake"))

            bad = subprocess.run(
                ["bash", str(REPO_ROOT / "scripts" / "collect_env.sh"), "--unknown-flag"],
                stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True,
            )
            self.assertNotEqual(bad.returncode, 0)

    @unittest.skipUnless(os.name == "posix", "bash tests require Linux/WSL2")
    def test_setup_wsl_offline_guards_real_script(self):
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

            sys_bin = _make_isolated_sys_bin(td_p / "sys_bin")
            base_env = {
                "PATH": f"{stub_bin}:{sys_bin}",
                "HOME": str(home),
                "CARGO_HOME": str(home / ".cargo"),
                "RUSTUP_HOME": str(home / ".rustup"),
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

            # 4. Substring version spoof (rustc 1.100.10) is rejected
            fake_rustc = stub_bin / "rustc"
            fake_rustc.write_text("#!/usr/bin/env bash\necho 'rustc 1.100.10 (stub)'\n", encoding="utf-8")
            os.chmod(fake_rustc, 0o755)
            r4a = subprocess.run(
                ["bash", setup, "--skip-preflight", "--skip-rattle-binaries", "--yes"],
                env=base_env, stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True,
            )
            self.assertNotEqual(r4a.returncode, 0)
            self.assertIn("does not match pinned", r4a.stderr)

            # 5. Existing go with wrong version is refused without --allow-version-mismatch
            fake_rustc.write_text("#!/usr/bin/env bash\necho 'rustc 1.100.1 (stub)'\n", encoding="utf-8")
            os.chmod(fake_rustc, 0o755)
            fake_go = stub_bin / "go"
            fake_go.write_text("#!/usr/bin/env bash\necho 'go version go1.20.0 linux/amd64'\n", encoding="utf-8")
            os.chmod(fake_go, 0o755)
            r4b = subprocess.run(
                ["bash", setup, "--skip-preflight", "--skip-rattle-binaries", "--yes"],
                env=base_env, stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True,
            )
            self.assertNotEqual(r4b.returncode, 0)
            self.assertIn("does not match pinned", r4b.stderr)

            # 6. Wrong origin checkout is refused (before touching git repo)
            fake_go.write_text("#!/usr/bin/env bash\necho 'go version go1.27.5 linux/amd64'\n", encoding="utf-8")
            os.chmod(fake_go, 0o755)
            # Bazel download is also intercepted by fake_curl returning 'tampered' -> fails SHA-256!
            r_bazel_tamper = subprocess.run(
                ["bash", setup, "--skip-preflight", "--skip-rattle-binaries", "--yes"],
                env=base_env, stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True,
            )
            self.assertNotEqual(r_bazel_tamper.returncode, 0)
            self.assertIn("SHA-256 mismatch", r_bazel_tamper.stderr)

    @unittest.skipUnless(os.name == "posix", "bash tests require Linux/WSL2")
    def test_setup_wsl_full_offline_install_repeat_upgrade_and_guards(self):
        with tempfile.TemporaryDirectory() as td:
            td_p = Path(td)
            assets = td_p / "assets"
            assets.mkdir()
            stub_bin = td_p / "stub_bin"
            stub_bin.mkdir()
            bazel_log = td_p / "bazel.log"
            rogue_bazel_log = td_p / "rogue_bazel.log"

            # Local upstream git repo named *.git because setup_wsl.sh appends ".git"
            upstream_base = td_p / "upstream_rattle"
            upstream_repo = td_p / "upstream_rattle.git"
            (upstream_repo / "rattle").mkdir(parents=True)
            (upstream_repo / "rattle" / ".gitignore").write_text("/build\n", encoding="utf-8")
            (upstream_repo / "rattle" / "bootstrap.sh").write_text("#!/usr/bin/env bash\nexit 0\n", encoding="utf-8")
            (upstream_repo / "README.md").write_text("fixture\n", encoding="utf-8")
            git_env = {
                **os.environ,
                "GIT_AUTHOR_NAME": "Fixture",
                "GIT_AUTHOR_EMAIL": "fixture@example.invalid",
                "GIT_COMMITTER_NAME": "Fixture",
                "GIT_COMMITTER_EMAIL": "fixture@example.invalid",
            }
            subprocess.check_call(["git", "-C", str(upstream_repo), "init", "-q"], env=git_env)
            subprocess.check_call(["git", "-C", str(upstream_repo), "add", "."], env=git_env)
            subprocess.check_call(["git", "-C", str(upstream_repo), "commit", "-q", "-m", "fixture"], env=git_env)
            pinned_commit = subprocess.check_output(
                ["git", "-C", str(upstream_repo), "rev-parse", "HEAD"], text=True,
            ).strip()
            # Create a second commit for wrong-commit test
            (upstream_repo / "README.md").write_text("fixture-v2\n", encoding="utf-8")
            subprocess.check_call(["git", "-C", str(upstream_repo), "commit", "-q", "-am", "v2"], env=git_env)
            other_commit = subprocess.check_output(
                ["git", "-C", str(upstream_repo), "rev-parse", "HEAD"], text=True,
            ).strip()

            # Synthetic rustup-init, Go tarball, Bazel binary, Rattle tarball, checked tarball
            fake_rustup = assets / "rustup-init"
            fake_rustup.write_text(
                """#!/usr/bin/env bash
mkdir -p "$HOME/.cargo/bin"
cat <<'EOF' > "$HOME/.cargo/bin/rustc"
#!/usr/bin/env bash
echo 'rustc 1.100.1 (fixture)'
EOF
chmod 755 "$HOME/.cargo/bin/rustc"
""",
                encoding="utf-8",
            )
            rustup_sha = _sha256_file(fake_rustup)

            go_script = b"#!/usr/bin/env bash\necho 'go version go1.27.5 linux/amd64'\n"
            go_tar = assets / "go1.27.5.linux-amd64.tar.gz"
            go_sha = _make_tar_gz(go_tar, {
                "go/bin/go": (go_script, 0o755),
                "go/bin/gofmt": (b"#!/usr/bin/env bash\nexit 0\n", 0o755),
            })

            fake_bazel = assets / "bazel-9.3.1-linux-x86_64"
            fake_bazel.write_text(
                f"""#!/usr/bin/env bash
if [ "${{1:-}}" = "--version" ]; then
  echo 'bazel 9.3.1'
  exit 0
fi
echo "cwd=$PWD args=$*" >> "{bazel_log}"
exit 0
""",
                encoding="utf-8",
            )
            bazel_sha = _sha256_file(fake_bazel)

            rattle_bytes = b"#!/usr/bin/env bash\necho rattle-fixture\n"
            antt_bytes = b"#!/usr/bin/env bash\necho antt-fixture\n"
            antt_core_bytes = b"#!/usr/bin/env bash\necho antt-core-fixture\n"
            rattle_sha = _sha256_bytes(rattle_bytes)
            antt_sha = _sha256_bytes(antt_bytes)
            antt_core_sha = _sha256_bytes(antt_core_bytes)

            rattle_tar = assets / "rattle-x86_64-unknown-linux-musl.tar.gz"
            rattle_tar_sha = _make_tar_gz(rattle_tar, {
                "rattle-x86_64-unknown-linux-musl/rattle": (rattle_bytes, 0o755),
                "rattle-x86_64-unknown-linux-musl/antt": (antt_bytes, 0o755),
                "rattle-x86_64-unknown-linux-musl/antt-core": (antt_core_bytes, 0o755),
                "rattle-x86_64-unknown-linux-musl/notices/LICENSE": (b"fixture license\n", 0o644),
            })
            checked_tar = assets / "checked.tar.gz"
            checked_tar_sha = _make_tar_gz(checked_tar, {
                "checked/proof.txt": (b"fixture proof\n", 0o644),
            })

            # Rogue bazel on PATH must NEVER be executed
            rogue_bazel = stub_bin / "bazel"
            rogue_bazel.write_text(
                f'#!/usr/bin/env bash\necho "ROGUE:$*" >> "{rogue_bazel_log}"\necho "bazel 9.3.1"\n',
                encoding="utf-8",
            )
            os.chmod(rogue_bazel, 0o755)

            # Stub curl serves local fixture files by URL basename (no network)
            fake_curl = stub_bin / "curl"
            fake_curl.write_text(
                f"""#!/usr/bin/env bash
out=""
url=""
while [ $# -gt 0 ]; do
  case "$1" in
    -o) out="$2"; shift 2 ;;
    http://*|https://*|file://*) url="$1"; shift ;;
    *) shift ;;
  esac
done
if [ -n "${{CORRUPT_ASSET:-}}" ] && [ "$(basename "$url")" = "$CORRUPT_ASSET" ]; then
  printf 'corrupted-bytes' > "$out"
  exit 0
fi
src="{assets}/$(basename "$url")"
if [ ! -f "$src" ]; then
  echo "stub curl: missing fixture $src for $url" >&2
  exit 22
fi
cp "$src" "$out"
""",
                encoding="utf-8",
            )
            os.chmod(fake_curl, 0o755)

            # Create test copy of setup_wsl.sh with ONLY pins/URLs substituted
            setup_src = (REPO_ROOT / "scripts" / "setup_wsl.sh").read_text(encoding="utf-8")
            setup_src = _replace_sh_var(setup_src, "COMMIT", pinned_commit)
            setup_src = _replace_sh_var(setup_src, "EXPECTED_ORIGIN", str(upstream_base))
            setup_src = _replace_sh_var(setup_src, "BASE_URL", "https://fixture.invalid/releases")
            setup_src = _replace_sh_var(setup_src, "RUSTUP_SHA256", rustup_sha)
            setup_src = _replace_sh_var(setup_src, "GO_SHA256", go_sha)
            setup_src = _replace_sh_var(setup_src, "BAZEL_SHA256", bazel_sha)
            setup_src = _replace_sh_var(setup_src, "RATTLE_ARCHIVE_SHA256", rattle_tar_sha)
            setup_src = _replace_sh_var(setup_src, "CHECKED_ARCHIVE_SHA256", checked_tar_sha)
            setup_src = _replace_sh_var(setup_src, "RATTLE_BIN_SHA256", rattle_sha)
            setup_src = _replace_sh_var(setup_src, "ANTT_BIN_SHA256", antt_sha)
            setup_src = _replace_sh_var(setup_src, "ANTT_CORE_BIN_SHA256", antt_core_sha)
            fixture_setup = td_p / "setup_fixture.sh"
            fixture_setup.write_text(setup_src, encoding="utf-8")

            sys_bin = _make_isolated_sys_bin(td_p / "sys_bin")

            def make_env(case_dir: Path, extra: dict[str, str] | None = None) -> dict[str, str]:
                home = case_dir / "home"
                home.mkdir(parents=True, exist_ok=True)
                env = {
                    "PATH": f"{stub_bin}:{sys_bin}",
                    "HOME": str(home),
                    "CARGO_HOME": str(home / ".cargo"),
                    "RUSTUP_HOME": str(home / ".rustup"),
                    "RATTLEBENCH_TOOLS_DIR": str(case_dir / "tools"),
                    "RATTLEBENCH_RATTLE_DIR": str(case_dir / "iso"),
                }
                if extra:
                    env.update(extra)
                return env

            def run_setup(env: dict[str, str], *args: str) -> subprocess.CompletedProcess[str]:
                return subprocess.run(
                    ["bash", str(fixture_setup), "--skip-preflight", "--yes", *args],
                    env=env, stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True,
                )

            # (A) Full offline install with stale .partial recovery + rogue bazel ignored
            c1 = td_p / "full"
            env1 = make_env(c1)
            dl_dir = c1 / "iso" / "downloads"
            dl_dir.mkdir(parents=True)
            stale_partial = dl_dir / "checked.tar.gz.partial"
            stale_partial.write_bytes(b"stale-interrupted-bytes")

            res1 = run_setup(env1, "--allow-unofficial-rattle-binaries")
            self.assertEqual(res1.returncode, 0, msg=res1.stderr + res1.stdout)
            self.assertFalse(stale_partial.exists())
            self.assertFalse(rogue_bazel_log.exists(), msg="PATH bazel must never be executed")
            co = c1 / "iso" / "rattle"
            self.assertEqual((co / "rattle" / "build" / "rattle").read_bytes(), rattle_bytes)
            self.assertEqual((co / "antt" / "bin" / "antt").read_bytes(), antt_bytes)
            self.assertEqual((co / "antt" / "bin" / "antt-core").read_bytes(), antt_core_bytes)
            self.assertEqual((co / "rattle" / "build" / ".notices.sha256").read_text().strip(), rattle_tar_sha)
            self.assertEqual((co / "rattle" / "build" / ".checked.sha256").read_text().strip(), checked_tar_sha)
            self.assertEqual((c1 / "tools" / "go" / "go1.27.5" / "bin" / "go").read_bytes(), go_script)
            b_log = bazel_log.read_text(encoding="utf-8")
            self.assertIn("--define checked=take", b_log)
            self.assertIn("shutdown", b_log)

            # (B) B2 fix: repeat identical install succeeds cleanly!
            res_repeat = run_setup(env1, "--allow-unofficial-rattle-binaries")
            self.assertEqual(res_repeat.returncode, 0, msg=res_repeat.stderr + res_repeat.stdout)
            self.assertIn("already matches expected SHA-256; skipping", res_repeat.stdout)

            # (C) B2 fix: extra unexpected file inside antt/bin/ is refused
            rogue_file = co / "antt" / "bin" / "rogue"
            rogue_file.write_bytes(b"unexpected")
            res_rogue = run_setup(env1, "--allow-unofficial-rattle-binaries")
            self.assertNotEqual(res_rogue.returncode, 0)
            self.assertIn("antt/bin/rogue", res_rogue.stderr)
            rogue_file.unlink()

            # (D) Unexpected user.bazelrc (even when git-ignored) is refused
            exclude_file = co / ".git" / "info" / "exclude"
            exclude_file.write_text("rattle/user.bazelrc\n", encoding="utf-8")
            rc_file = co / "rattle" / "user.bazelrc"
            rc_file.write_text("build --config=evil\n", encoding="utf-8")
            res_rc = run_setup(env1, "--allow-unofficial-rattle-binaries")
            self.assertNotEqual(res_rc.returncode, 0)
            self.assertIn("Found unexpected user.bazelrc", res_rc.stderr)
            rc_file.unlink()
            exclude_file.write_text("", encoding="utf-8")

            # (E) B1 fix: tampered cached Bazel binary is refused BEFORE executing
            cached_bazel = c1 / "tools" / "bazel" / "9.3.1" / "bazel"
            orig_bazel_bytes = cached_bazel.read_bytes()
            tampered_log = td_p / "tampered_bazel.log"
            cached_bazel.write_text(f'#!/usr/bin/env bash\necho RAN >> "{tampered_log}"\n', encoding="utf-8")
            os.chmod(cached_bazel, 0o755)
            res_baz_tamper = run_setup(env1, "--allow-unofficial-rattle-binaries")
            self.assertNotEqual(res_baz_tamper.returncode, 0)
            self.assertIn("SHA-256 mismatch", res_baz_tamper.stderr)
            self.assertFalse(tampered_log.exists(), msg="Tampered cached Bazel must never execute")
            cached_bazel.write_bytes(orig_bazel_bytes)
            os.chmod(cached_bazel, 0o755)

            # (F) Preflight all 3 targets: missing rattle/antt + custom antt-core fails BEFORE installing rattle/antt
            (co / "rattle" / "build" / "rattle").unlink()
            (co / "antt" / "bin" / "antt").unlink()
            (co / "antt" / "bin" / "antt-core").write_bytes(b"custom-antt-core")
            res_nomix = run_setup(env1, "--allow-unofficial-rattle-binaries")
            self.assertNotEqual(res_nomix.returncode, 0)
            self.assertIn("Refusing to overwrite", res_nomix.stderr)
            self.assertFalse((co / "rattle" / "build" / "rattle").exists(), msg="rattle must not be installed when antt-core preflight fails")
            self.assertFalse((co / "antt" / "bin" / "antt").exists(), msg="antt must not be installed when antt-core preflight fails")
            self.assertEqual((co / "antt" / "bin" / "antt-core").read_bytes(), b"custom-antt-core")
            # Restore custom binaries on all 3 targets for --replace-binaries backup test
            (co / "rattle" / "build" / "rattle").write_bytes(b"custom-rattle")
            (co / "antt" / "bin" / "antt").write_bytes(b"custom-antt")

            # (G) --replace-binaries backs up all 3 custom binaries outside checkout and installs verified ones
            res_rep = run_setup(env1, "--allow-unofficial-rattle-binaries", "--replace-binaries")
            self.assertEqual(res_rep.returncode, 0, msg=res_rep.stderr + res_rep.stdout)
            self.assertEqual((co / "rattle" / "build" / "rattle").read_bytes(), rattle_bytes)
            self.assertEqual((co / "antt" / "bin" / "antt").read_bytes(), antt_bytes)
            self.assertEqual((co / "antt" / "bin" / "antt-core").read_bytes(), antt_core_bytes)
            backup_dir = c1 / "iso" / "backups"
            r_baks = list(backup_dir.glob("rattle.bak.*"))
            a_baks = list(backup_dir.glob("antt.bak.*"))
            ac_baks = list(backup_dir.glob("antt-core.bak.*"))
            self.assertEqual(len(r_baks), 1)
            self.assertEqual(len(a_baks), 1)
            self.assertEqual(len(ac_baks), 1)
            self.assertEqual(r_baks[0].read_bytes(), b"custom-rattle")
            self.assertEqual(a_baks[0].read_bytes(), b"custom-antt")
            self.assertEqual(ac_baks[0].read_bytes(), b"custom-antt-core")

            # (H) Unstamped checked/ directory is refused
            checked_stamp = co / "rattle" / "build" / ".checked.sha256"
            checked_stamp.unlink()
            res_unstamp = run_setup(env1, "--allow-unofficial-rattle-binaries")
            self.assertNotEqual(res_unstamp.returncode, 0)
            self.assertIn("without a matching verification stamp", res_unstamp.stderr)
            checked_stamp.write_text(f"{checked_tar_sha}\n", encoding="utf-8")

            # (I) Modified tracked file is refused
            readme_f = co / "README.md"
            readme_f.write_text("tampered\n", encoding="utf-8")
            res_dirty = run_setup(env1, "--allow-unofficial-rattle-binaries")
            self.assertNotEqual(res_dirty.returncode, 0)
            self.assertIn("modified or unexpected", res_dirty.stderr)
            readme_f.write_text("fixture\n", encoding="utf-8")

            # (J) Wrong commit is refused
            subprocess.check_call(["git", "-C", str(co), "fetch", "-q", "origin", other_commit])
            subprocess.check_call(["git", "-C", str(co), "checkout", "-q", other_commit])
            res_commit = run_setup(env1, "--allow-unofficial-rattle-binaries")
            self.assertNotEqual(res_commit.returncode, 0)
            self.assertIn("expected " + pinned_commit, res_commit.stderr)

            # (K) Corrupt pre-existing final archive is refused with filename and expected hash
            c2 = td_p / "corrupt_final"
            env2 = make_env(c2)
            dl2 = c2 / "iso" / "downloads"
            dl2.mkdir(parents=True)
            (dl2 / "checked.tar.gz").write_bytes(b"bad-final-archive")
            res_bad_final = run_setup(env2, "--allow-unofficial-rattle-binaries")
            self.assertNotEqual(res_bad_final.returncode, 0)
            self.assertIn("checked.tar.gz", res_bad_final.stderr)
            self.assertIn(checked_tar_sha, res_bad_final.stderr)

            # (L) Corrupt Go download fails SHA-256
            c3 = td_p / "corrupt_go"
            env3 = make_env(c3, {"CORRUPT_ASSET": "go1.27.5.linux-amd64.tar.gz"})
            res_bad_go = run_setup(env3, "--allow-unofficial-rattle-binaries")
            self.assertNotEqual(res_bad_go.returncode, 0)
            self.assertIn("SHA-256 mismatch", res_bad_go.stderr)

            # (M) v1.0.0 upgrade layout: pre-existing antt/bin/{antt,antt-core} and legacy ~/.cache/bazelisk
            c4 = td_p / "v100_upgrade"
            env4 = make_env(c4)
            legacy_cache = c4 / "home" / ".cache" / "bazelisk"
            legacy_cache.mkdir(parents=True)
            legacy_sentinel = legacy_cache / "sentinel"
            legacy_sentinel.write_bytes(b"legacy-v100-bazelisk")
            co4 = c4 / "iso" / "rattle"
            co4.parent.mkdir(parents=True, exist_ok=True)
            subprocess.check_call(["git", "clone", "-q", str(upstream_repo), str(co4)])
            subprocess.check_call(["git", "-C", str(co4), "checkout", "-q", pinned_commit])
            (co4 / "antt" / "bin").mkdir(parents=True)
            (co4 / "antt" / "bin" / "antt").write_bytes(antt_bytes)
            (co4 / "antt" / "bin" / "antt-core").write_bytes(antt_core_bytes)
            res_upg = run_setup(env4, "--allow-unofficial-rattle-binaries")
            self.assertEqual(res_upg.returncode, 0, msg=res_upg.stderr + res_upg.stdout)
            self.assertEqual(legacy_sentinel.read_bytes(), b"legacy-v100-bazelisk")

            # (N) --skip-rattle-binaries installs verified Bazel and prints complete source-build steps
            c5 = td_p / "source_build"
            env5 = make_env(c5)
            res_src = run_setup(env5, "--skip-rattle-binaries")
            self.assertEqual(res_src.returncode, 0, msg=res_src.stderr + res_src.stdout)
            self.assertIn('/antt" && rustup target add x86_64-unknown-linux-musl)', res_src.stdout)
            self.assertIn("nightly-2026-08-15", res_src.stdout)
            self.assertIn('/rattle" && ./bootstrap.sh', res_src.stdout)
            self.assertIn("--output_groups=code", res_src.stdout)
            self.assertIn("--define checked=off", res_src.stdout)
            self.assertIn("--allow-custom-rattle", res_src.stdout)
            self.assertTrue((c5 / "tools" / "bazel" / "9.3.1" / "bazel").is_file())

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
                    "wrap_sha256": _sha256_bytes(b"wrapper"),
                    "binaries": {
                        "01_matmul": {
                            "suite": "core",
                            "langs": {"cpp": str(bfile)},
                            "sha256": {"cpp": _sha256_bytes(b"binary-orig")},
                        }
                    },
                }),
                encoding="utf-8",
            )
            val_script = str(REPO_ROOT / "validation" / "scripts" / "run_validation_session.py")

            # Negative --cpu rejected
            r_cpu = subprocess.run(
                [sys.executable, val_script, "--mode", "build", "--manifest", str(td_p / "m2.json"), "--cpu", "-1"],
                stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True,
            )
            self.assertNotEqual(r_cpu.returncode, 0)
            self.assertIn("--cpu must be >= 0", r_cpu.stderr)

            # Build mode refuses custom rattle binary without --allow-custom-rattle
            fake_rattle = td_p / "rattle"
            (fake_rattle / "build").mkdir(parents=True)
            (fake_rattle / "build" / "rattle").write_bytes(b"custom-rattle")
            new_manifest = td_p / "new_manifest.json"
            r_custom = subprocess.run(
                [sys.executable, val_script, "--mode", "build", "--manifest", str(new_manifest), "--rattle-root", str(fake_rattle)],
                stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True,
            )
            self.assertNotEqual(r_custom.returncode, 0)
            self.assertIn("allow-custom-rattle", r_custom.stderr)
            self.assertFalse(new_manifest.exists())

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
