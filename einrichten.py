#!/usr/bin/env python3
"""Second Brain einrichten: Software prüfen, Vault anlegen, lokale Suche verbinden.

    python einrichten.py pruefen
    python einrichten.py anlegen --vault D:\\SecondBrain\\Vault
    python einrichten.py suche   --vault D:\\SecondBrain\\Vault [--schreiben]

``anlegen`` schreibt nur in einen neuen oder leeren Ordner. ``suche`` zeigt die
qmd-Konfiguration und überschreibt nie eine vorhandene Datei. Das Skript lädt
nichts aus dem Internet und installiert keine Software.
"""
from __future__ import annotations

import argparse
import importlib.util
import os
import re
import shutil
import subprocess
import sys
from datetime import date
from pathlib import Path

HIER = Path(__file__).resolve().parent
ORDNER = ("Projekte", "Wissen", "Vorlagen", "Inbox", "Daily", "Ergebnisse", "Anhänge", "Tools",
          "Quellen/raw/artikel", "Quellen/raw/pdfs", "Quellen/raw/transkripte")
SOFTWARE = (  # Befehl, Name, Pflicht, Mindestversion, Installation
    ("python", "Python", True, (3, 10), "winget install Python.Python.3.14"),
    ("opencode", "OpenCode", False, (2, 0), "npm install -g @opencode/cli"),
    ("claude", "Claude Code", False, (2, 1, 248), "winget install Anthropic.ClaudeCode"),
    ("node", "Node.js", False, (22, 0), "winget install OpenJS.NodeJS.LTS"),
    ("qmd", "qmd (lokale Suche)", False, (2, 0), "npm install -g @tobilu/qmd"),
    ("git", "Git", False, (2, 31), "winget install Git.Git"),
)
PAKETE = (("pymupdf", "pymupdf"), ("docx", "python-docx"), ("pptx", "python-pptx"), ("openpyxl", "openpyxl"))
QMD = """collections:
  vault:
    path: '{vault}'
    pattern: "**/*.md"
    ignore:
      - ".obsidian/**"
      - "Anhänge/**"
      - "Tools/**"
      - "**/*.bak"
      - "**/*.bak-*"
      - "**/~$*"
      - "Index.md"
      - "Protokoll.md"
      - "Kennzahlen.md"
      - "Leitstand.md"
      - "Lint-Bericht.md"
      - "Inbox/Eskalation.md"
"""


def lauf(cmd: list[str], cwd: Path | None = None) -> tuple[int, str]:
    try:
        r = subprocess.run(cmd, cwd=cwd, capture_output=True, text=True, encoding="utf-8", errors="replace",
                           stdin=subprocess.DEVNULL, timeout=600, env=dict(os.environ, PYTHONDONTWRITEBYTECODE="1"))
        return r.returncode, (r.stdout + r.stderr).strip()
    except (OSError, subprocess.TimeoutExpired) as exc:
        return 1, str(exc)


def version(befehl: str) -> tuple[int, ...] | None:
    if befehl == "python":
        return sys.version_info[:3]
    pfad = shutil.which(befehl)
    if not pfad:
        return None
    cmd = [os.environ.get("COMSPEC", "cmd"), "/c", pfad] if pfad.lower().endswith((".cmd", ".bat")) else [pfad]
    m = re.search(r"(\d+)\.(\d+)(?:\.(\d+))?", lauf([*cmd, "--version"])[1])
    return tuple(int(x) for x in m.groups(default="0")) if m else ()


def pruefen() -> int:
    fehlt_pflicht = False
    for befehl, name, pflicht, minimum, inst in SOFTWARE:
        v = version(befehl)
        if v is None:
            stand = "FEHLT" if pflicht else "fehlt (optional)"
        elif v < minimum:
            stand = f"{'.'.join(map(str, v)) or 'Version unbekannt'} – mindestens {'.'.join(map(str, minimum))} nötig"
        else:
            stand = "OK " + ".".join(map(str, v))
        gut = v is not None and v >= minimum
        fehlt_pflicht |= pflicht and not gut
        print(f"{name:20} {stand}" + ("" if gut else f"\n{'':20}   -> {inst}"))
    fehlend = [paket for modul, paket in PAKETE if importlib.util.find_spec(modul) is None]
    print(f"{'PDF- und Office-Text':20} " + ("OK" if not fehlend else "fehlt (optional)\n" + " " * 23 + "-> python -m pip install " + " ".join(fehlend)))
    print("\nObsidian ist nur ein Betrachter und wird hier nicht geprüft: winget install Obsidian.Obsidian")
    return 1 if fehlt_pflicht else 0


def anlegen(vault: Path) -> int:
    from einrichten_texte import DATEIEN
    if sys.version_info < (3, 10):
        print("ABGELEHNT: Python 3.10 oder neuer nötig.")
        return 1
    if vault.exists() and (not vault.is_dir() or any(vault.iterdir())):
        print(f"ABGELEHNT: {vault} ist nicht leer. Bitte einen neuen Ordner angeben; vorhandene Dateien werden nie überschrieben.")
        return 1
    for o in ORDNER:
        (vault / o).mkdir(parents=True, exist_ok=True)
    heute = date.today().isoformat()
    for rel, text in DATEIEN.items():
        ziel = vault / rel
        ziel.parent.mkdir(parents=True, exist_ok=True)
        ziel.write_text(text.replace("<Vault-Pfad>", str(vault)).replace("{HEUTE}", heute), encoding="utf-8", newline="\n")
    for p in sorted((HIER / "Tools").iterdir()):
        if p.is_file():
            shutil.copyfile(p, vault / "Tools" / p.name)
    print(f"Angelegt: {vault} ({len(ORDNER)} Ordner, {len(DATEIEN)} Textdateien, Skripte in Tools)")
    py, ok = [sys.executable, "-X", "utf8"], True
    for t in sorted((vault / "Tools").glob("*_test.py")):
        rc, out = lauf([*py, str(t)], vault)
        zeile = next((z for z in reversed(out.splitlines()) if z.startswith("ERGEBNIS")), out[-200:])
        ok &= rc == 0
        print(f"{'OK    ' if rc == 0 else 'FEHLER'} {t.name}: {zeile}")
    for s in ("vault_index.py", "vault_graph.py", "vault_lint.py", "vault_leitstand.py", "vault_index.py"):
        rc, out = lauf([*py, str(vault / "Tools" / s), "--vault", str(vault), "--write"], vault)
        ok &= rc == 0
        if rc:
            print(f"FEHLER {s}: {out[-300:]}")
    print("FERTIG: Alle Prüfungen bestanden." if ok else "NICHT FERTIG: siehe FEHLER oben.")
    if ok:
        print(f"Weiter: Ordner in Obsidian öffnen, Web-App starten (python \"{vault / 'Tools' / 'vault_webapp.py'}\")\n"
              f"oder OpenCode im Vault starten:  cd \"{vault}\"  und dann  opencode")
    return 0 if ok else 1


def suche(vault: Path, schreiben: bool) -> int:
    if not (vault / "AGENTS.md").is_file():
        print(f"FEHLER: {vault} ist kein eingerichteter Vault.")
        return 1
    ordner = Path(os.environ.get("QMD_CONFIG_DIR") or Path.home() / ".config" / "qmd")
    ziel, text = ordner / "index.yml", QMD.format(vault=str(vault).replace("'", "''"))
    print(f"# {ziel}\n{text}")
    if ziel.exists():
        print("NICHT GESCHRIEBEN: Die Datei existiert schon. Bitte den Abschnitt selbst übernehmen und vorher sichern.")
        return 1
    if not schreiben:
        print("PROBELAUF: Mit --schreiben wird die Datei angelegt.")
        return 0
    ordner.mkdir(parents=True, exist_ok=True)
    ziel.write_text(text, encoding="utf-8", newline="\n")
    print("GESCHRIEBEN. Danach: qmd update, dann qmd embed (lädt beim ersten Mal die Modelle), dann qmd status.")
    return 0


def main() -> int:
    sys.stdout.reconfigure(encoding="utf-8", errors="replace")
    ap = argparse.ArgumentParser(description="Second Brain einrichten")
    ap.add_argument("befehl", choices=["pruefen", "anlegen", "suche"])
    ap.add_argument("--vault")
    ap.add_argument("--schreiben", action="store_true")
    a = ap.parse_args()
    if a.befehl == "pruefen":
        return pruefen()
    if not a.vault:
        ap.error("--vault fehlt")
    vault = Path(a.vault).expanduser().resolve()
    return anlegen(vault) if a.befehl == "anlegen" else suche(vault, a.schreiben)


if __name__ == "__main__":
    raise SystemExit(main())
