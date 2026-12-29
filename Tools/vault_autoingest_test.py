#!/usr/bin/env python3
"""Gate test for Phase 5 stage 3: opt-in automatic ingest job (disabled by default).

Runs in a temporary fixture vault with an external temp drop folder; the real
vault, its autoingest config and its schedules are never touched.

Usage:
    python Tools/vault_autoingest_test.py
"""
from __future__ import annotations

import json
import os
import subprocess
import sys
import tempfile
from pathlib import Path

sys.stdout.reconfigure(encoding="utf-8", errors="replace")

TODAY = "2026-12-26"
SOURCE_TEXT = (
    "# Automatische Testquelle\n\n"
    "Diese frei erfundene Testquelle prüft den automatischen Ingest der Stufe 3. "
    "Sie enthält ausreichend eigene Wörter ohne Geheimnisse und ohne Dublette zu "
    "bestehenden Notizen. Die Aussagen sind beliebig und nur für den Test bestimmt. "
    "Der Eingangsordner bleibt nach dem Lauf unverändert; der Entwurf landet in Ergebnisse.\n"
)


def note(fm: str, body: str) -> str:
    return f"---\n{fm.strip()}\n---\n\n{body.strip()}\n"


def write(path: Path, text: str) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(text, encoding="utf-8", newline="\n")


def make_fixture(vault: Path) -> None:
    fm = ("tags: [test]\ncreated: 2026-12-20\nupdated: 2026-12-26\n"
          "status: aktiv\ntyp: wissen\npara: ressource\n"
          "source: Quellen/raw/artikel/test.md\nagent_generated: false\n"
          "last_reviewed: 2026-12-26")
    write(vault / "Wissen" / "Gueltig.md", note(
        fm, "# Gültige Notiz\n\nDiese gültige Beispielnotiz für den Auto-Ingest-Test "
        "enthält genügend eigene Wörter, eine Quelle und einen Link auf [[Projekt-Demo]], "
        "damit Lint und Duplikat-Check sinnvoll arbeiten.\n"))
    write(vault / "Projekte" / "Projekt-Demo.md", note(
        "tags: [projekt, test]\ncreated: 2026-12-20\nupdated: 2026-12-26\n"
        "status: aktiv\ntyp: projekt\npara: projekt\nsource: Quellen/raw/artikel/test.md\n"
        "agent_generated: false\nlast_reviewed: 2026-12-26",
        "# Projekt Demo\n\nProjektnotiz mit genügend Wörtern und Quelle für den Test. "
        "Verwandt: [[Gueltig]].\n\n## Nächste Schritte\n\n- [ ] Testschritt\n"))


def main() -> int:
    script = Path(__file__).resolve().parent / "vault_runner.py"
    env = dict(os.environ, PYTHONIOENCODING="utf-8")
    checks: list[tuple[str, bool]] = []

    def run(vault: Path, *extra: str) -> subprocess.CompletedProcess:
        return subprocess.run(
            [sys.executable, "-X", "utf8", str(script), "--vault", str(vault),
             "--today", TODAY, "--job", "ingest", *extra],
            capture_output=True, text=True, encoding="utf-8", errors="replace", env=env)

    with tempfile.TemporaryDirectory(prefix="vault_autoingest_test_") as td:
        root = Path(td)
        vault = root / "vault"
        incoming = root / "eingang"
        make_fixture(vault)
        incoming.mkdir()
        f1 = incoming / "01-Artikel.md"
        f2 = incoming / "02-Artikel.md"
        secret = incoming / "Geheim.md"
        write(f1, SOURCE_TEXT)
        write(f2, SOURCE_TEXT.replace("automatischen Ingest", "zweiten automatischen Ingest"))
        write(secret, "# Geheim\n\npassword = \"SuperSecret123!\"\n")
        raw1 = vault / "Quellen/raw/artikel/01-Artikel.md"
        draft1 = vault / "Ergebnisse/Ingest-01-Artikel.md"
        raw2 = vault / "Quellen/raw/artikel/02-Artikel.md"
        draft2 = vault / "Ergebnisse/Ingest-02-Artikel.md"
        raw_sec = vault / "Quellen/raw/artikel/Geheim.md"
        draft_sec = vault / "Ergebnisse/Ingest-Geheim.md"
        state = vault / "Tools/autoingest_state.tsv"

        def state_lines() -> list[str]:
            return state.read_text(encoding="utf-8").splitlines() if state.is_file() else []

        def proto_text() -> str:
            p = vault / "Protokoll.md"
            return p.read_text(encoding="utf-8") if p.is_file() else ""

        # 1. default disabled (no config)
        r0 = run(vault)
        checks.append((
            "Ohne autoingest.json: deaktiviert, kein Batch, kein State",
            r0.returncode == 0 and "deaktiviert" in r0.stdout
            and not raw1.exists() and not draft1.exists() and not state.exists(),
        ))

        # helper to write config
        def config(data: dict) -> None:
            write(vault / "Tools/autoingest.json", json.dumps(data, ensure_ascii=False))

        # 2. invalid class refused
        config({"aktiv": True, "eingang": str(incoming), "klasse": "nur-einzeln",
                "kategorien": ["artikel"]})
        r_bad = run(vault)
        checks.append((
            "Klasse nur-einzeln wird abgelehnt (nur freigegeben erlaubt)",
            r_bad.returncode == 1 and "FEHLER" in r_bad.stdout
            and not raw1.exists() and not state.exists(),
        ))

        # 3. first run processes exactly one file and preserves input
        config({"aktiv": True, "eingang": str(incoming), "klasse": "freigegeben",
                "kategorien": ["artikel"], "geprueft_von": "Test"})
        r1 = run(vault)
        ptext = proto_text()
        checks.append((
            "Lauf 1: genau 1 Batch (01), Rohkopie byte-identisch, Entwurf, Eingang unverändert",
            r1.returncode == 0 and raw1.is_file() and draft1.is_file()
            and raw1.read_bytes() == f1.read_bytes() and f1.is_file()
            and not raw2.exists() and not draft2.exists()
            and not raw_sec.exists() and len(state_lines()) == 1
            and state_lines()[0].split("\t")[1] == "01-Artikel.md"
            and state_lines()[0].split("\t")[2] == "erfolg",
        ))
        checks.append((
            "Protokoll: Erfolgszeile des Auto-Ingests vorhanden",
            "Auto-Ingest (Stufe 3)" in ptext and "1 Batch automatisch ingestiert" in ptext,
        ))

        # 4. second run processes 02 only
        r2 = run(vault)
        checks.append((
            "Lauf 2: nur 02 wird verarbeitet (kein Duplikat von 01)",
            r2.returncode == 0 and raw2.is_file() and draft2.is_file()
            and not draft_sec.exists() and len(state_lines()) == 2
            and state_lines()[1].split("\t")[1] == "02-Artikel.md",
        ))

        # 5. blocked secret: error logged, masked, input preserved, state blocked
        r3 = run(vault)
        ptext3 = proto_text()
        checks.append((
            "Lauf 3: Secret blockiert, keine Rohkopie, kein Wert im Protokoll",
            r3.returncode == 1 and not raw_sec.exists() and not draft_sec.exists()
            and secret.is_file() and len(state_lines()) == 3
            and state_lines()[2].split("\t")[2] == "blockiert"
            and "FEHLER: Auto-Ingest blockiert" in ptext3
            and "SuperSecret123" not in ptext3 and "SuperSecret123" not in r3.stdout,
        ))

        # 6. repeat run: nothing new, blocked hash remembered
        r4 = run(vault)
        checks.append((
            "Lauf 4: keine neuen Dateien, State unverändert, Erfolg",
            r4.returncode == 0 and "keine neuen passenden Dateien" in r4.stdout
            and len(state_lines()) == 3,
        ))
        copy1 = incoming / "03-Kopie.md"
        write(copy1, SOURCE_TEXT)  # same hash as 01
        r4b = run(vault)
        checks.append((
            "Gleicher Hash unter neuem Namen wird übersprungen",
            r4b.returncode == 0 and len(state_lines()) == 3
            and not (vault / "Ergebnisse/Ingest-03-Kopie.md").exists()
            and not (vault / "Quellen/raw/artikel/03-Kopie.md").exists(),
        ))

        # 7. config guards
        config({"aktiv": False, "eingang": str(incoming), "klasse": "freigegeben"})
        r_off = run(vault)
        config({"aktiv": True, "eingang": str(vault / "Inbox"), "klasse": "freigegeben"})
        (vault / "Inbox").mkdir(exist_ok=True)
        r_in = run(vault)
        config({"aktiv": True, "eingang": "E:\\private\\eingang", "klasse": "freigegeben"})
        r_e = run(vault)
        checks.append((
            "Konfigschutz: aktiv=false, Vault-interner Eingang, E:\\ abgelehnt",
            r_off.returncode == 0 and "deaktiviert" in r_off.stdout
            and r_in.returncode == 1 and "innerhalb des Vaults" in r_in.stdout
            and r_e.returncode == 1 and "E:" in r_e.stdout
            and len(state_lines()) == 3,
        ))

        # 8. dry-run does not process
        config({"aktiv": True, "eingang": str(incoming), "klasse": "freigegeben",
                "kategorien": ["artikel"]})
        dry = run(vault, "--dry-run")
        checks.append((
            "Dry-Run schreibt nichts und verarbeitet keinen Batch",
            dry.returncode == 0 and "DRY-RUN ingest" in dry.stdout
            and len(state_lines()) == 3 and not draft_sec.exists(),
        ))

    for label, ok in checks:
        print(("[PASS] " if ok else "[FAIL] ") + label)
    passed = sum(1 for _, ok in checks if ok)
    print(f"ERGEBNIS: {'Gate Phase 5 Stufe 3 bestanden' if passed == len(checks) else 'FEHLGESCHLAGEN'} "
          f"({passed}/{len(checks)})")
    return 0 if passed == len(checks) else 1


if __name__ == "__main__":
    raise SystemExit(main())
