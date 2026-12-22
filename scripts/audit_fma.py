#!/usr/bin/env python3
"""Record FMA instruction counts from compiled binary disassembly (objdump)."""
import argparse
import json
import re
import subprocess
import sys
from collections import Counter
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(REPO_ROOT / "scripts"))
from path_guards import ensure_unprotected_output  # noqa: E402

FMA_RE = re.compile(r"\bv?fn?(?:madd|msub|maddsub|msubadd)[0-9]*[ps][sd]\b")
FUNC_RE = re.compile(r"^[0-9a-f]+\s+<([^>]+)>:$")


def audit_binary(path: Path):
    out = subprocess.check_output(["objdump", "-d", "--no-show-raw-insn", str(path)], text=True)
    total = 0
    by_func = Counter()
    by_mnem = Counter()
    cur = "<unknown>"
    for line in out.splitlines():
        m = FUNC_RE.match(line)
        if m:
            cur = m.group(1)
            continue
        fm = FMA_RE.search(line)
        if fm:
            total += 1
            by_func[cur] += 1
            by_mnem[fm.group(0)] += 1
    return {
        "binary": path.name,
        "total_fma_instructions": total,
        "mnemonics": dict(sorted(by_mnem.items())),
        "by_function_top12": dict(by_func.most_common(12)),
    }


def main():
    p = argparse.ArgumentParser()
    p.add_argument("--bin-dir", type=Path, default=Path.home() / "rattlebench-run" / "bin")
    p.add_argument("--out-json", type=Path, default=None)
    p.add_argument("--force", action="store_true", help="Allow overwriting an existing --out-json file")
    args = p.parse_args()
    out_json = ensure_unprotected_output(args.out_json, REPO_ROOT) if args.out_json else None
    if out_json and out_json.exists() and not args.force:
        raise SystemExit(
            f"Refusing to overwrite existing file {out_json}. Pass --force to overwrite."
        )

    report = {
        "method": "objdump -d --no-show-raw-insn matching x86 FMA mnemonics (vfmadd/vfmsub/vfnmadd/vfnmsub/vfmaddsub/vfmsubadd)",
        "workloads": {},
    }
    for wl in ("01_matmul", "02_raytracer"):
        report["workloads"][wl] = {}
        for bp in sorted(args.bin_dir.glob(f"{wl}_*")):
            if bp.name.endswith("_static"):
                continue
            report["workloads"][wl][bp.name] = audit_binary(bp)

    text = json.dumps(report, indent=2) + "\n"
    if out_json:
        out_json.parent.mkdir(parents=True, exist_ok=True)
        out_json.write_text(text, encoding="utf-8", newline="\n")
    else:
        print(text)


if __name__ == "__main__":
    main()
