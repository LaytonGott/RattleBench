#!/usr/bin/env python3
"""Compare ELF sections and .text disassembly between ~/rattlebench-run/bin and ~/rattlebench-val/bin.

Sanitizes embedded paths in JSON output so no usernames or home directories are written.
"""
import argparse
import hashlib
import json
import re
import subprocess
import sys
from collections import defaultdict
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parent.parent.parent
sys.path.insert(0, str(REPO_ROOT / "scripts"))
from path_guards import ensure_unprotected_output  # noqa: E402

TC_PATTERNS = [
    ("cpp", re.compile(r"_cpp($|_)")),
    ("rust", re.compile(r"_rust($|_)")),
    ("go", re.compile(r"_go$")),
    ("rattle", re.compile(r"_rattle_")),
]


def classify(name: str) -> str:
    for tc, pat in TC_PATTERNS:
        if pat.search(name):
            return tc
    return "other"


def sha256_file(p: Path) -> str:
    return hashlib.sha256(p.read_bytes()).hexdigest()


def list_sections(p: Path):
    out = subprocess.check_output(["readelf", "-SW", str(p)], text=True)
    secs = {}
    for line in out.splitlines():
        m = re.match(r"\s*\[\s*\d+\]\s+(\S+)\s+(\S+)\s+([0-9a-f]+)\s+([0-9a-f]+)\s+([0-9a-f]+)\s+([0-9a-f]+)", line)
        if m:
            name, stype, addr, off, size, _ = m.groups()
            secs[name] = {"type": stype, "addr": int(addr, 16), "off": int(off, 16), "size": int(size, 16)}
    return secs


def section_bytes(p: Path, info: dict) -> bytes:
    if info["type"] == "NOBITS" or info["size"] == 0:
        return b""
    with p.open("rb") as f:
        f.seek(info["off"])
        return f.read(info["size"])


def norm_rip(line: str) -> str:
    line = re.sub(r"-?0x[0-9a-f]+\(%rip\)", "<RIP>", line)
    line = re.sub(r"#\s+[0-9a-f]+\s+<[^>]+>", "# <ADDR>", line)
    return line


def _path_only_equal(a: bytes, b: bytes, ref_root: Path, val_root: Path) -> bool:
    """Return True if section bytes differ only by the staging directory path."""
    ref_full = str(ref_root).encode("utf-8")
    val_full = str(val_root).encode("utf-8")
    if ref_full and val_full and a.replace(ref_full, val_full) == b:
        return True
    ref_name = ref_root.name.encode("utf-8")
    val_name = val_root.name.encode("utf-8")
    if ref_name and val_name and a.replace(ref_name, val_name) == b:
        return True
    return False


def main():
    p = argparse.ArgumentParser()
    p.add_argument("--ref-bin", type=Path, default=Path.home() / "rattlebench-run" / "bin")
    p.add_argument("--val-bin", type=Path, default=Path.home() / "rattlebench-val" / "bin")
    p.add_argument("--out-json", type=Path, default=None)
    p.add_argument("--force", action="store_true", help="Allow overwriting an existing --out-json file")
    args = p.parse_args()
    out_json = ensure_unprotected_output(args.out_json, REPO_ROOT) if args.out_json else None
    if out_json and out_json.exists() and not args.force:
        raise SystemExit(
            f"Refusing to overwrite existing file {out_json}. Pass --force to overwrite."
        )
    ref_stage = args.ref_bin.resolve().parent
    val_stage = args.val_bin.resolve().parent

    ref_files = {x.name: x for x in sorted(args.ref_bin.iterdir()) if x.is_file() and x.name != "measure_rss"}
    val_files = {x.name: x for x in sorted(args.val_bin.iterdir()) if x.is_file() and x.name != "measure_rss"}
    common = sorted(set(ref_files) & set(val_files))

    by_tc = defaultdict(lambda: {
        "matched": 0, "mismatched": 0, "text_byte_identical": 0, "text_rip_only_diff": 0,
        "text_other_diff": 0, "differing_sections": defaultdict(int), "files": [],
    })

    for name in common:
        tc = classify(name)
        rp, vp = ref_files[name], val_files[name]
        if sha256_file(rp) == sha256_file(vp):
            by_tc[tc]["matched"] += 1
            continue
        by_tc[tc]["mismatched"] += 1
        rs, vs = list_sections(rp), list_sections(vp)
        diff_secs = []
        for sec in sorted(set(rs) | set(vs)):
            ri, vi = rs.get(sec), vs.get(sec)
            if ri is None or vi is None or ri["size"] != vi["size"] or section_bytes(rp, ri) != section_bytes(vp, vi):
                diff_secs.append(sec)
                by_tc[tc]["differing_sections"][sec] += 1

        rec = {"binary": name, "differing_sections": diff_secs}
        if ".text" not in diff_secs:
            by_tc[tc]["text_byte_identical"] += 1
            rec["text_status"] = "byte_identical"
        else:
            rt = subprocess.check_output(["objdump", "-d", "-j", ".text", "--no-show-raw-insn", str(rp)], text=True).splitlines()
            vt = subprocess.check_output(["objdump", "-d", "-j", ".text", "--no-show-raw-insn", str(vp)], text=True).splitlines()
            raw_diffs = 0
            non_rip = 0
            shifts = set()
            if len(rt) == len(vt):
                for a, b in zip(rt, vt):
                    if a == b or ("file format elf64-x86-64" in a and "file format elf64-x86-64" in b):
                        continue
                    raw_diffs += 1
                    if norm_rip(a) != norm_rip(b):
                        non_rip += 1
                    else:
                        ma = re.search(r"#\s+([0-9a-f]+)", a)
                        mb = re.search(r"#\s+([0-9a-f]+)", b)
                        if ma and mb:
                            shifts.add(int(mb.group(1), 16) - int(ma.group(1), 16))
            else:
                non_rip = -1
            if non_rip == 0:
                by_tc[tc]["text_rip_only_diff"] += 1
                rec["text_status"] = "rip_relative_displacement_only"
            else:
                by_tc[tc]["text_other_diff"] += 1
                rec["text_status"] = "other_text_diff"
            rec["objdump_lines"] = len(rt)
            rec["raw_diff_insns"] = raw_diffs
            rec["non_rip_diffs"] = non_rip
            rec["rodata_addr_shifts_bytes"] = sorted(shifts)

        if tc == "rattle" and ".rodata" in rs and ".rodata" in vs:
            rec["rodata_path_only"] = _path_only_equal(
                section_bytes(rp, rs[".rodata"]),
                section_bytes(vp, vs[".rodata"]),
                ref_stage,
                val_stage,
            )
        if tc == "go" and ".gopclntab" in rs and ".gopclntab" in vs:
            rec["gopclntab_path_only"] = _path_only_equal(
                section_bytes(rp, rs[".gopclntab"]),
                section_bytes(vp, vs[".gopclntab"]),
                ref_stage,
                val_stage,
            )
        by_tc[tc]["files"].append(rec)

    result = {
        "total_compared": len(common),
        "total_matched": sum(by_tc[tc]["matched"] for tc in by_tc),
        "total_mismatched": sum(by_tc[tc]["mismatched"] for tc in by_tc),
        "toolchains": {
            tc: {
                "matched": by_tc[tc]["matched"],
                "mismatched": by_tc[tc]["mismatched"],
                "text_byte_identical": by_tc[tc]["text_byte_identical"],
                "text_rip_only_diff": by_tc[tc]["text_rip_only_diff"],
                "text_other_diff": by_tc[tc]["text_other_diff"],
                "differing_sections": dict(sorted(by_tc[tc]["differing_sections"].items())),
                "files": by_tc[tc]["files"],
            }
            for tc in ["cpp", "rust", "go", "rattle"]
        },
    }
    text = json.dumps(result, indent=2) + "\n"
    if out_json:
        out_json.parent.mkdir(parents=True, exist_ok=True)
        out_json.write_text(text, encoding="utf-8", newline="\n")
    else:
        print(text)


if __name__ == "__main__":
    main()
