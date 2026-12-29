#!/usr/bin/env python3
"""Gate test for Phase 4b: the linter must reliably find an intentionally
inserted contradiction, ghost link and duplicate (exact and near).

Runs entirely in a temporary fixture vault and never touches the real vault.

Usage:
    python Tools/vault_lint_test.py
"""
from __future__ import annotations

import os
import subprocess
import sys
import tempfile
from pathlib import Path

sys.stdout.reconfigure(encoding="utf-8", errors="replace")
sys.path.insert(0, str(Path(__file__).resolve().parent))
import vault_lint as vl  # noqa: E402


VALID_BODY = """# Gültige Notiz

Diese Notiz beschreibt ein kleines, vollständiges Beispiel für den Lint-Test.
Sie enthält genügend Wörter, eine Quelle im Frontmatter, einen Abschnitt und
einen Link auf eine andere vorhandene Notiz. Damit ist sie weder ein Stub noch
eine Waise und dient als Vergleichsbasis für die Dublettenprüfung.

Quelle: Quellen/raw/artikel/testquelle.md

Verwandt: [[Zweite-Notiz]]
"""

VALID_BODY_NEAR = VALID_BODY.replace(
    "kleines, vollständiges Beispiel",
    "kleines, vollständiges Muster",
)

WIDERSPRUCH_BODY = """# Widerspruch

Diese Notiz enthält absichtlich zwei sich widersprechende Aussagen, damit der
Lint den markierten Widerspruchsabschnitt zuverlässig findet. Außerdem zeigt
sie auf eine Seite, die es im Test-Vault nicht gibt: [[Nicht-Vorhandene-Seite]].

## Widerspruch / zu klären

- Aussage A: Der Wert beträgt 10 (Quelle: Testquelle A).
- Aussage B: Der Wert beträgt 20 (Quelle: Testquelle B).
"""

ZWEITE_BODY = """# Zweite Notiz

Die zweite Notiz ist eine normale, kurze Wissensnotiz mit Quelle und genügend
Text, damit sie im Lint nicht als Stub oder Waise auffällt. Sie verlinkt zurück
auf die gültige Notiz und schließt den Testkreis.

Verwandt: [[Gueltige-Notiz]]
"""


def note(frontmatter: str, body: str) -> str:
    return f"---\n{frontmatter.strip()}\n---\n\n{body.strip()}\n"


def write(path: Path, text: str) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(text, encoding="utf-8", newline="\n")


def main() -> int:
    lint_script = Path(__file__).resolve().parent / "vault_lint.py"
    checks: list[tuple[bool, str]] = []

    with tempfile.TemporaryDirectory(prefix="vault_lint_test_") as td:
        vault = Path(td)
        fm = (
            "tags: [test]\ncreated: 2026-12-25\nupdated: 2026-12-25\n"
            "status: aktiv\ntyp: wissen\npara: ressource\n"
            "source: Quellen/raw/artikel/testquelle.md\nagent_generated: false\n"
            "last_reviewed: 2026-12-25"
        )
        fm_w = fm + "\nwiderspruch: ja"
        write(vault / "Wissen" / "Gueltige-Notiz.md", note(fm, VALID_BODY))
        write(vault / "Wissen" / "Zweite-Notiz.md", note(fm, ZWEITE_BODY))
        write(vault / "Wissen" / "Dublette.md", note(fm, VALID_BODY))
        write(vault / "Wissen" / "Dublette-Nah.md", note(fm, VALID_BODY_NEAR))
        write(vault / "Wissen" / "Widerspruch.md", note(fm_w, WIDERSPRUCH_BODY))
        write(vault / "Wissen" / "Verwaist.md", note(fm, (
            "# Verwaiste Notiz\n\nDiese Notiz hat keinen eingehenden Link und ist "
            "ausreichend lang, damit sie nur als Waise und nicht als Stub zählt. "
            "Sie dient der zusätzlichen Prüfung der Waisen-Erkennung im Test-Vault."
        )))

        res = vl.lint_vault(vault)

        contra = {c["file"] for c in res["contradictions"]}
        checks.append(("Widerspruch erkannt", "Wissen/Widerspruch.md" in contra))
        ghost_targets = {g["target"]: g for g in res["ghosts"]}
        checks.append(("Ghost-Link erkannt", "Nicht-Vorhandene-Seite" in ghost_targets))
        exact = {tuple(d["files"]) for d in res["exact_dups"]}
        checks.append((
            "Duplikat (exakt) erkannt",
            ("Wissen/Dublette.md", "Wissen/Gueltige-Notiz.md") in exact
            or ("Wissen/Gueltige-Notiz.md", "Wissen/Dublette.md") in exact,
        ))
        near = {(d["a"], d["b"]) for d in res["near_dups"]}
        checks.append((
            "Duplikat (ähnlich) erkannt",
            any({a, b} == {"Wissen/Gueltige-Notiz.md", "Wissen/Dublette-Nah.md"}
                for a, b in near),
        ))
        checks.append(("Waise erkannt", "Wissen/Verwaist.md" in res["orphans"]))
        checks.append((
            "Gültige Links nicht als Ghost gemeldet",
            "Zweite-Notiz" not in ghost_targets and "Gueltige-Notiz" not in ghost_targets,
        ))

        # --write idempotency (subprocess, twice, same fixture vault)
        env = dict(os.environ, PYTHONIOENCODING="utf-8")
        cmd = [sys.executable, "-X", "utf8", str(lint_script), "--vault", str(vault), "--write"]
        run1 = subprocess.run(cmd, capture_output=True, text=True, encoding="utf-8",
                              errors="replace", env=env)
        run2 = subprocess.run(cmd, capture_output=True, text=True, encoding="utf-8",
                              errors="replace", env=env)
        report = (vault / "Lint-Bericht.md").read_text(encoding="utf-8") if (
            vault / "Lint-Bericht.md").exists() else ""
        checks.append(("Bericht geschrieben", run1.returncode == 0 and
                       "Nicht-Vorhandene-Seite" in report and "Dublette" in report))
        protokoll = (vault / "Protokoll.md").read_text(encoding="utf-8") if (
            vault / "Protokoll.md").exists() else ""
        lint_rows = [l for l in protokoll.splitlines() if "| vault_lint.py |" in l]
        checks.append(("Idempotent (2. Lauf ohne neue Protokollzeile)",
                       run2.returncode == 0 and "KEINE ÄNDERUNG" in run2.stdout
                       and len(lint_rows) == 1))

    for label, ok in checks:
        print(("[PASS] " if ok else "[FAIL] ") + label)
    passed = sum(1 for _, ok in checks if ok)
    print(f"ERGEBNIS: {'Gate Phase 4b bestanden' if passed == len(checks) else 'FEHLGESCHLAGEN'} "
          f"({passed}/{len(checks)})")
    return 0 if passed == len(checks) else 1


if __name__ == "__main__":
    raise SystemExit(main())
