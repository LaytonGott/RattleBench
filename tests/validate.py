#!/usr/bin/env python3
"""Strict correctness validator for RattleBench outputs and rendered PPM images.

Uses explicit exceptions (never assert) so all checks remain active under python -O.
"""
import math
import sys
from pathlib import Path


def parse_ppm(path: Path):
    data = path.read_bytes()
    idx = 0
    tokens = []
    while len(tokens) < 4:
        while idx < len(data) and data[idx] in b" \t\r\n":
            idx += 1
        if idx >= len(data):
            raise ValueError(f"Unexpected EOF while parsing PPM header: {path}")
        if data[idx:idx + 1] == b"#":
            while idx < len(data) and data[idx] != ord("\n"):
                idx += 1
            continue
        start = idx
        while idx < len(data) and data[idx] not in b" \t\r\n":
            idx += 1
        tokens.append(data[start:idx].decode("ascii"))
    # Skip single whitespace byte after maxval
    idx += 1
    if tokens[0] != "P6":
        raise ValueError(f"Unsupported PPM magic: {tokens[0]}")
    w, h, maxv = int(tokens[1]), int(tokens[2]), int(tokens[3])
    if maxv != 255:
        raise ValueError(f"Unsupported PPM maxval: {maxv}")
    pixels = data[idx:]
    if len(pixels) != w * h * 3:
        raise ValueError(f"Expected {w * h * 3} bytes, got {len(pixels)}")
    return w, h, pixels


def compare_ppm(ref_path: Path, other_path: Path):
    w1, h1, p1 = parse_ppm(ref_path)
    w2, h2, p2 = parse_ppm(other_path)
    if (w1, h1) != (w2, h2):
        raise ValueError(f"Image size mismatch: {(w1, h1)} vs {(w2, h2)}")
    diffs = [abs(a - b) for a, b in zip(p1, p2)]
    max_diff = max(diffs) if diffs else 0
    mean_diff = sum(diffs) / len(diffs) if diffs else 0.0
    nonzero = sum(1 for d in diffs if d > 0)
    return {
        "width": w1,
        "height": h1,
        "max_abs_diff": max_diff,
        "mean_abs_diff": mean_diff,
        "differing_channels": nonzero,
        "total_channels": len(diffs),
        "exact_match": nonzero == 0,
    }


def write_png_from_ppm(ppm_path: Path, png_path: Path):
    """Write PNG using Pillow if available, else pure-Python zlib fallback."""
    w, h, pixels = parse_ppm(ppm_path)
    try:
        from PIL import Image
        img = Image.frombytes("RGB", (w, h), pixels)
        png_path.parent.mkdir(parents=True, exist_ok=True)
        img.save(png_path, optimize=True)
        return
    except ImportError:
        pass

    import struct
    import zlib

    def chunk(ctype: bytes, data: bytes) -> bytes:
        c = ctype + data
        return struct.pack(">I", len(data)) + c + struct.pack(">I", zlib.crc32(c) & 0xFFFFFFFF)

    raw = bytearray()
    stride = w * 3
    for y in range(h):
        raw.append(0)
        raw.extend(pixels[y * stride:(y + 1) * stride])
    ihdr = struct.pack(">IIBBBBB", w, h, 8, 2, 0, 0, 0)
    png = b"\x89PNG\r\n\x1a\n" + chunk(b"IHDR", ihdr) + chunk(b"IDAT", zlib.compress(bytes(raw), 9)) + chunk(b"IEND", b"")
    png_path.parent.mkdir(parents=True, exist_ok=True)
    png_path.write_bytes(png)


def validate_matmul(vals_by_lang: dict, ref_lang="cpp_nofma", tol: float = 1e-11):
    if ref_lang not in vals_by_lang:
        ref_lang = "rust"
    ref_kv = vals_by_lang[ref_lang]
    if "TRACE" not in ref_kv or "FROB_SQ" not in ref_kv:
        return False, {ref_lang: {"ok": False, "error": "missing TRACE or FROB_SQ"}}
    ref_trace = float(ref_kv["TRACE"])
    ref_frob = float(ref_kv["FROB_SQ"])
    report = {}
    all_ok = True
    for lang, kv in vals_by_lang.items():
        if "TRACE" not in kv or "FROB_SQ" not in kv:
            all_ok = False
            report[lang] = {"ok": False, "error": "missing TRACE or FROB_SQ"}
            continue
        tr = float(kv["TRACE"])
        fr = float(kv["FROB_SQ"])
        if not (math.isfinite(tr) and math.isfinite(fr)):
            all_ok = False
            report[lang] = {"ok": False, "error": "non-finite TRACE or FROB_SQ"}
            continue
        tr_rel = abs(tr - ref_trace) / max(1.0, abs(ref_trace))
        fr_rel = abs(fr - ref_frob) / max(1.0, abs(ref_frob))
        ok = tr_rel < tol and fr_rel < tol
        all_ok = all_ok and ok
        report[lang] = {
            "ok": ok,
            "trace_rel_err": tr_rel,
            "frob_rel_err": fr_rel,
            "exact_str_match": kv["TRACE"] == ref_kv["TRACE"] and kv["FROB_SQ"] == ref_kv["FROB_SQ"],
        }
    return all_ok, report


def validate_matmul_all_runs(all_kv_by_lang: dict, warmup_kv_by_lang: dict | None = None, ref_lang="cpp_nofma", tol: float = 1e-11):
    """Validate TRACE and FROB_SQ on EVERY warmup and measured run, not just the last rep."""
    if ref_lang not in all_kv_by_lang or not all_kv_by_lang[ref_lang]:
        ref_lang = "rust"
    ref_kv = all_kv_by_lang[ref_lang][0]
    if "TRACE" not in ref_kv or "FROB_SQ" not in ref_kv:
        return False, {"error": f"reference {ref_lang} missing TRACE/FROB_SQ"}
    ref_trace = float(ref_kv["TRACE"])
    ref_frob = float(ref_kv["FROB_SQ"])
    failures = []
    for phase_name, src in (("warmup", warmup_kv_by_lang or {}), ("measure", all_kv_by_lang)):
        for lang, kvs in src.items():
            for idx, kv in enumerate(kvs):
                if "TRACE" not in kv or "FROB_SQ" not in kv:
                    failures.append({"phase": phase_name, "lang": lang, "idx": idx, "error": "missing TRACE/FROB_SQ"})
                    continue
                tr, fr = float(kv["TRACE"]), float(kv["FROB_SQ"])
                if not (math.isfinite(tr) and math.isfinite(fr)):
                    failures.append({"phase": phase_name, "lang": lang, "idx": idx, "error": "non-finite TRACE/FROB_SQ"})
                    continue
                tr_rel = abs(tr - ref_trace) / max(1.0, abs(ref_trace))
                fr_rel = abs(fr - ref_frob) / max(1.0, abs(ref_frob))
                if not (tr_rel < tol and fr_rel < tol):
                    failures.append({
                        "phase": phase_name, "lang": lang, "idx": idx,
                        "trace_rel_err": tr_rel, "frob_rel_err": fr_rel,
                    })
    last_kv = {lang: kvs[-1] for lang, kvs in all_kv_by_lang.items() if kvs}
    ok_last, details = validate_matmul(last_kv, ref_lang=ref_lang, tol=tol)
    if failures:
        details["_all_runs_failures"] = failures[:20]
    return ok_last and not failures, details


def validate_sorted_flag(all_kv_by_lang: dict, warmup_kv_by_lang: dict | None = None):
    """Independently require SORTED_OK=1 and CHECKSUM ending in ':1' on every sort run."""
    failures = []
    for phase_name, src in (("warmup", warmup_kv_by_lang or {}), ("measure", all_kv_by_lang)):
        for lang, kvs in src.items():
            for idx, kv in enumerate(kvs):
                s_ok = kv.get("SORTED_OK")
                chk = kv.get("CHECKSUM", "")
                if s_ok != "1" or not chk.endswith(":1"):
                    failures.append({"phase": phase_name, "lang": lang, "idx": idx, "SORTED_OK": s_ok, "CHECKSUM": chk})
    return len(failures) == 0, failures


def validate_exact(vals_by_lang: dict, ref_lang="rust"):
    ref = vals_by_lang[ref_lang]["CHECKSUM"]
    report = {}
    all_ok = True
    for lang, kv in vals_by_lang.items():
        ok = kv["CHECKSUM"] == ref
        all_ok = all_ok and ok
        report[lang] = {"ok": ok, "checksum": kv["CHECKSUM"], "ref": ref}
    return all_ok, report


def validate_pixels_exact(cmp_map: dict):
    """Require exact 8-bit RGB parity across every compared variant."""
    bad = {}
    for lang, info in cmp_map.items():
        if not info.get("exact_match", False) or int(info.get("max_abs_diff", 1)) != 0:
            bad[lang] = info
    return len(bad) == 0, bad


if __name__ == "__main__":
    if len(sys.argv) == 4 and sys.argv[1] == "--ppm2png":
        write_png_from_ppm(Path(sys.argv[2]), Path(sys.argv[3]))
    else:
        print("Usage: validate.py --ppm2png input.ppm output.png")
