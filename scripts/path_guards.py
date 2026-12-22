#!/usr/bin/env python3
"""Shared path-protection and non-destructive staging helpers (stdlib only)."""
from __future__ import annotations

import os
import tempfile
from pathlib import Path

PROTECTED_TREES = (
    "results",
    "archive",
    "validation",
    "compile_latency",
    "charts",
    "workloads",
    "extras",
    "scripts",
    "tests",
)


def is_within(path: Path, parent: Path) -> bool:
    p = path.resolve()
    par = parent.resolve()
    return p == par or par in p.parents


def ensure_unprotected_output(
    out_dir: Path,
    repo_root: Path,
    *,
    allow_reference: bool = False,
    allow_validation_file: bool = False,
) -> Path:
    """Refuse writes targeting results/, archive/, or validation/ unless explicitly allowed."""
    resolved = out_dir.resolve()
    root = repo_root.resolve()
    for tree in PROTECTED_TREES:
        tpath = (root / tree).resolve()
        if tree == "results" and allow_reference and resolved == tpath:
            continue
        if tree == "validation" and allow_validation_file and resolved == (tpath / "comparison_report.json").resolve():
            continue
        if is_within(resolved, tpath):
            extra = " (or pass --update-reference to analyze.py)" if tree == "results" else ""
            raise SystemExit(
                f"Refusing to write inside protected directory '{tree}/' ({resolved}){extra}. "
                f"Write new runs to runs/<name>/ instead."
            )
    return resolved


def create_unique_staging_dir(prefix: str, base_dir: Path | None = None) -> Path:
    """Create a brand-new run-owned directory without touching any existing folder."""
    if base_dir is not None:
        base_dir.mkdir(parents=True, exist_ok=True)
        return Path(tempfile.mkdtemp(prefix=prefix, dir=str(base_dir))).resolve()
    return Path(tempfile.mkdtemp(prefix=prefix)).resolve()


def atomic_write_bytes(dest: Path, data: bytes) -> None:
    """Write via a sibling temp file and os.replace() so partial writes never corrupt dest."""
    dest.parent.mkdir(parents=True, exist_ok=True)
    fd, tmp_name = tempfile.mkstemp(prefix=f".{dest.name}.", dir=str(dest.parent))
    tmp_path = Path(tmp_name)
    try:
        with os.fdopen(fd, "wb") as f:
            f.write(data)
            f.flush()
            os.fsync(f.fileno())
        os.replace(tmp_path, dest)
    except Exception:
        tmp_path.unlink(missing_ok=True)
        raise
