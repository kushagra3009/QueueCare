#!/usr/bin/env python3
"""Automated QueueCare SQLite backup & integrity-check script (stdlib only)."""

from __future__ import annotations

import argparse
from datetime import datetime
from pathlib import Path
import shutil
import sqlite3
import sys


def backup_sqlite(src_path: Path, dst_path: Path) -> None:
    dst_path.parent.mkdir(parents=True, exist_ok=True)
    src = sqlite3.connect(f"file:{src_path}?mode=ro", uri=True)
    try:
        dst = sqlite3.connect(dst_path)
        try:
            src.backup(dst)
        finally:
            dst.close()
    finally:
        src.close()

    check = sqlite3.connect(f"file:{dst_path}?mode=ro", uri=True)
    try:
        row = check.execute("PRAGMA integrity_check").fetchone()
        if not row or row[0] != "ok":
            raise RuntimeError(f"Integrity check failed for {dst_path}: {row}")
    finally:
        check.close()


def run_backup(data_dir: Path, backups_dir: Path, keep: int) -> Path:
    stamp = datetime.now().strftime("%Y%m%d-%H%M%S")
    target = backups_dir / stamp
    target.mkdir(parents=True, exist_ok=True)

    registry = data_dir / "registry.sqlite3"
    if registry.is_file():
        backup_sqlite(registry, target / "registry.sqlite3")

    clinics_dir = data_dir / "clinics"
    if clinics_dir.is_dir():
        for db_file in sorted(clinics_dir.glob("*.sqlite3")):
            backup_sqlite(db_file, target / "clinics" / db_file.name)

    if keep > 0:
        existing = sorted([d for d in backups_dir.iterdir() if d.is_dir()], key=lambda p: p.name)
        for old in existing[: max(0, len(existing) - keep)]:
            shutil.rmtree(old, ignore_errors=True)

    return target


def main() -> None:
    root = Path(__file__).resolve().parent.parent
    parser = argparse.ArgumentParser(description="Back up QueueCare registry and clinic SQLite databases.")
    parser.add_argument("--data-dir", type=Path, default=root / "data")
    parser.add_argument("--out-dir", type=Path, default=root / "backups" / "scheduled")
    parser.add_argument("--keep", type=int, default=14, help="Number of snapshots to retain (0 = unlimited)")
    args = parser.parse_args()

    out = run_backup(args.data_dir.resolve(), args.out_dir.resolve(), args.keep)
    files = list(out.rglob("*.sqlite3"))
    print(f"Backup complete: {out} ({len(files)} database file(s) verified)")


if __name__ == "__main__":
    try:
        main()
    except Exception as exc:
        print(f"Backup failed: {exc}", file=sys.stderr)
        sys.exit(1)
