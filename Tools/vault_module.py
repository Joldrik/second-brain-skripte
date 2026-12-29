#!/usr/bin/env python3
"""Shared helpers: module switches, qmd lookup without a shell, atomic writes.

``Tools/module.json`` switches the optional modules on or off, e.g.
``{"graph": true, "waechter": true, "sicherung": true, "suche_qmd": true, "abruf": false}``.
Missing file or key: only ``graph`` is active.

After three failures in a row a module counts as "gestört" and is skipped until you reset it:

    python Tools/vault_module.py status
    python Tools/vault_module.py zuruecksetzen --modul abruf

``Tools/vertrauen.json`` (optional) names your trusted publishers, e.g.
``{"anthropic.com": {"herausgeber": "Anthropic", "klasse": "A"}}``.
"""
from __future__ import annotations

import argparse
import json
import os
import shutil
import subprocess
import sys
from pathlib import Path

DEFAULTS = {"graph": True, "waechter": False, "sicherung": False,
            "suche_qmd": False, "abruf": False}
FAULTS = "Tools/.stoerungen.json"
FAULT_LIMIT = 3
NO_WINDOW = getattr(subprocess, "CREATE_NO_WINDOW", 0)


def load(vault: Path) -> dict[str, bool]:
    cfg = dict(DEFAULTS)
    path = vault / "Tools" / "module.json"
    if path.is_file():
        data = json.loads(path.read_text(encoding="utf-8-sig"))
        if not isinstance(data, dict):
            raise ValueError("Tools/module.json muss ein JSON-Objekt sein")
        cfg.update({k: v is True for k, v in data.items() if k in DEFAULTS})
    return cfg


def faults(vault: Path) -> dict[str, int]:
    path = vault / FAULTS
    try:
        data = json.loads(path.read_text(encoding="utf-8")) if path.is_file() else {}
    except ValueError:
        data = {}
    return {k: v for k, v in data.items() if k in DEFAULTS and isinstance(v, int)} if isinstance(data, dict) else {}


def disturbed(vault: Path, module: str) -> bool:
    return faults(vault).get(module, 0) >= FAULT_LIMIT


def record(vault: Path, module: str, ok: bool) -> int:
    """Count failures in a row; one success clears the counter."""
    old = faults(vault)
    new = {k: v for k, v in old.items() if k != module}
    if not ok:
        new[module] = old.get(module, 0) + 1
    if new != old:
        write_if_changed(vault / FAULTS, json.dumps(new, sort_keys=True))
    return new.get(module, 0)


def trust(vault: Path, host: str) -> tuple[str, str]:
    """Publisher and trust class of a web host; unknown hosts are "offen"."""
    path = vault / "Tools" / "vertrauen.json"
    data = json.loads(path.read_text(encoding="utf-8-sig")) if path.is_file() else {}
    host = host.casefold().removeprefix("www.")
    for name, entry in data.items() if isinstance(data, dict) else []:
        if isinstance(entry, dict) and (host == name.casefold() or host.endswith("." + name.casefold())):
            klasse = str(entry.get("klasse") or "")
            return str(entry.get("herausgeber") or host), klasse if klasse in {"A", "B", "C"} else "offen"
    return host, "offen"


def qmd_command() -> list[str] | None:
    """qmd as argument list. Runs node directly, so no shell parses the query."""
    shim = shutil.which("qmd.cmd") or shutil.which("qmd")
    if not shim:
        return None
    base = Path(shim).resolve().parent
    script = base / "node_modules" / "@tobilu" / "qmd" / "bin" / "qmd"
    node = base / "node.exe"
    node_cmd = str(node) if node.is_file() else shutil.which("node")
    if script.is_file() and node_cmd:
        return [node_cmd, str(script)]
    return None if shim.lower().endswith((".cmd", ".bat")) else [shim]


def write_if_changed(path: Path, text: str) -> bool:
    if path.is_file() and path.read_text(encoding="utf-8", errors="replace") == text:
        return False
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_name(path.name + ".tmp")
    tmp.write_text(text, encoding="utf-8", newline="\n")
    os.replace(tmp, path)
    return True


def main() -> int:
    sys.stdout.reconfigure(encoding="utf-8", errors="replace")
    ap = argparse.ArgumentParser(description="Module: Status und Störungen")
    ap.add_argument("befehl", choices=["status", "zuruecksetzen"])
    ap.add_argument("--modul", choices=sorted(DEFAULTS))
    ap.add_argument("--vault")
    a = ap.parse_args()
    vault = (Path(a.vault) if a.vault else Path(__file__).resolve().parent.parent).resolve()
    if a.befehl == "zuruecksetzen":
        if not a.modul:
            ap.error("--modul fehlt")
        record(vault, a.modul, True)
    count = faults(vault)
    for name, on in load(vault).items():
        state = "gestört" if disturbed(vault, name) else "ein" if on else "aus"
        print(f"{name:10} {state}" + (f" ({count[name]} Fehler in Folge)" if name in count else ""))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
