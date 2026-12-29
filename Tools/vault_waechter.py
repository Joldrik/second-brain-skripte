#!/usr/bin/env python3
"""File watcher: refresh index, graph and search soon after a note changed.

One short check per call; the Windows task starts it every few minutes, so no
process stays in memory.  Notes edited within the last ``--ruhe`` seconds are
left for the next check.  Notes are only read.

    python Tools/vault_waechter.py [--vault <Pfad>] [--ruhe 60] [--dry-run]
"""
from __future__ import annotations

import argparse
import json
import os
import subprocess
import sys
import time
from pathlib import Path

if sys.stdout is None:  # pythonw (Windows task) has no console
    sys.stdout = sys.stderr = open(os.devnull, "w", encoding="utf-8")

sys.path.insert(0, str(Path(__file__).resolve().parent))
import vault_index as vi  # noqa: E402
import vault_module as vm  # noqa: E402
import vault_runner as vr  # noqa: E402

STATE = "Tools/.waechter.json"


def snapshot(vault: Path) -> dict[str, list[int]]:
    out = {}
    for p in vault.rglob("*.md"):
        rel = p.relative_to(vault)
        if p.is_file() and not vi.is_excluded(rel):
            st = p.stat()
            out[rel.as_posix()] = [st.st_mtime_ns, st.st_size]
    return out


def main() -> int:
    ap = argparse.ArgumentParser(description="Dateiwächter (ein Prüflauf)")
    ap.add_argument("--vault")
    ap.add_argument("--ruhe", type=int, default=60)
    ap.add_argument("--dry-run", action="store_true")
    a = ap.parse_args()
    vault = (Path(a.vault) if a.vault else Path(__file__).resolve().parent.parent).resolve()
    cfg = vm.load(vault)
    if not cfg["waechter"]:
        print("Dateiwächter ist ausgeschaltet (Tools/module.json).")
        return 0
    state = vault / STATE
    old = json.loads(state.read_text(encoding="utf-8")) if state.is_file() else {}
    now = snapshot(vault)
    changed = sorted(k for k in old.keys() | now.keys() if old.get(k) != now.get(k))
    if not changed:
        print("KEINE ÄNDERUNG im Vault.")
        return 0
    if any(time.time() - now[k][0] / 1e9 < a.ruhe for k in changed if k in now):
        print(f"{len(changed)} geänderte Notizen, Bearbeitung läuft noch – nächster Prüflauf übernimmt.")
        return 0
    print(f"{len(changed)} Änderungen: " + ", ".join(changed[:5]) + (" …" if len(changed) > 5 else ""))
    if a.dry_run:
        print("DRY-RUN: nichts ausgeführt.")
        return 0
    lock = vr.acquire_lock(vault, "waechter")
    if lock is None:
        return 2
    try:
        here = Path(__file__).resolve().parent
        steps = [("Index", [sys.executable, "-X", "utf8", str(here / "vault_index.py"), "--vault", str(vault), "--write"])]
        if cfg["graph"]:
            steps.append(("Graph", [sys.executable, "-X", "utf8", str(here / "vault_graph.py"), "--vault", str(vault), "--write"]))
        qmd = vm.qmd_command() if cfg["suche_qmd"] else None
        if qmd and vm.disturbed(vault, "suche_qmd"):
            print("Suche: gestört, wird ausgelassen (vault_module.py zuruecksetzen --modul suche_qmd)")
        elif qmd:
            steps.append(("Suche", [*qmd, "update"]))
        for name, cmd in steps:
            r = subprocess.run(cmd, cwd=vault, capture_output=True, text=True, encoding="utf-8", errors="replace",
                               stdin=subprocess.DEVNULL, timeout=900, creationflags=vm.NO_WINDOW)
            if name == "Suche":
                vm.record(vault, "suche_qmd", r.returncode == 0)
            if r.returncode:
                detail = vr.tail(r.stderr) or vr.tail(r.stdout)
                vr.append_protokoll(vault, "Dateiwächter", "Index.md, Tools/graph.json",
                                    f"FEHLER: {name} (Exit {r.returncode}): {detail}", 0.0)
                print(f"FEHLER: {name}: {detail}")
                return 1
            print(f"{name}: aktualisiert")
        vm.write_if_changed(state, json.dumps(now, ensure_ascii=False, sort_keys=True))
        return 0
    finally:
        vr.release_lock(lock)


if __name__ == "__main__":
    raise SystemExit(main())
