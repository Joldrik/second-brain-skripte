#!/usr/bin/env python3
"""Daily local backup: one ZIP per day next to the vault, only after changes.

Never deletes old backups and never uploads anything.

    python Tools/vault_sicherung.py [--vault <Pfad>] [--today JJJJ-MM-TT] [--write]
"""
from __future__ import annotations

import argparse
import hashlib
import os
import sys
import zipfile
from datetime import date
from pathlib import Path

SKIP_NAMES = {".vault_runner.lock"}


def files_of(vault: Path) -> list[Path]:
    return sorted((p for p in vault.rglob("*") if p.is_file() and p.name not in SKIP_NAMES
                   and "__pycache__" not in p.parts and not p.name.endswith(".tmp")),
                  key=lambda p: p.relative_to(vault).as_posix().casefold())


def content_hash(vault: Path, files: list[Path]) -> str:
    """Hash of the knowledge itself; daily reports alone do not trigger a backup."""
    generated = {"Protokoll.md", "Kennzahlen.md", "Leitstand.md"}
    h = hashlib.sha256()
    for p in files:
        rel = p.relative_to(vault).as_posix()
        if p.suffix.lower() == ".md" and rel not in generated:
            h.update(rel.encode("utf-8") + b"\0" + hashlib.sha256(p.read_bytes()).digest())
    return h.hexdigest()


def main() -> int:
    sys.stdout.reconfigure(encoding="utf-8", errors="replace")
    ap = argparse.ArgumentParser(description="Lokale Tagessicherung")
    ap.add_argument("--vault")
    ap.add_argument("--today", default=date.today().isoformat())
    ap.add_argument("--write", action="store_true")
    a = ap.parse_args()
    date.fromisoformat(a.today)
    vault = (Path(a.vault) if a.vault else Path(__file__).resolve().parent.parent).resolve()
    folder = vault.parent / f"{vault.name}-Backups"
    target = folder / f"{vault.name}-{a.today}-taeglich.zip"
    files = files_of(vault)
    digest = content_hash(vault, files)
    last = sorted(folder.glob(f"{vault.name}-*-taeglich.zip")) if folder.is_dir() else []
    if target.exists():
        print(f"KEINE ÄNDERUNG: Sicherung für {a.today} ist schon vorhanden.")
        return 0
    if last:
        with zipfile.ZipFile(last[-1]) as z:
            if z.comment.decode("ascii", "replace") == digest:
                print(f"KEINE ÄNDERUNG seit {last[-1].name}.")
                return 0
    if not a.write:
        print(f"DRY-RUN: {len(files)} Dateien würden nach {target.name} gesichert.")
        return 0
    folder.mkdir(exist_ok=True)
    tmp = target.with_suffix(".tmp")
    try:
        with zipfile.ZipFile(tmp, "w", zipfile.ZIP_DEFLATED) as z:
            for p in files:
                z.write(p, f"{vault.name}/{p.relative_to(vault).as_posix()}")
            z.comment = digest.encode("ascii")
        with zipfile.ZipFile(tmp) as z:
            if z.testzip() is not None or len(z.namelist()) != len(files):
                raise OSError("Prüfung der Sicherung fehlgeschlagen")
        os.replace(tmp, target)
    finally:
        tmp.unlink(missing_ok=True)
    print(f"GESCHRIEBEN: {target.name} mit {len(files)} Dateien ({target.stat().st_size / 1e6:.1f} MB), geprüft.")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
