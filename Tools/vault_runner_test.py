#!/usr/bin/env python3
"""Gate test for Phase 5 (staged always-on runner) in a temporary fixture vault.

Never touches the real vault or the real qmd index (a fake qmd.cmd is used).

Usage:
    python Tools/vault_runner_test.py
"""
from __future__ import annotations

import os
import subprocess
import sys
import tempfile
from pathlib import Path

sys.stdout.reconfigure(encoding="utf-8", errors="replace")
sys.path.insert(0, str(Path(__file__).resolve().parent))
import vault_leitstand as le  # noqa: E402
import vault_lint as vl  # noqa: E402

TODAY = "2026-12-25"


def note(frontmatter: str, body: str) -> str:
    return f"---\n{frontmatter.strip()}\n---\n\n{body.strip()}\n"


def write(path: Path, text: str) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(text, encoding="utf-8", newline="\n")


def make_fixture(vault: Path) -> None:
    fm = (
        "tags: [test]\ncreated: 2026-12-20\nupdated: 2026-12-20\n"
        "status: aktiv\ntyp: wissen\npara: ressource\n"
        "source: Quellen/raw/artikel/testquelle.md\nagent_generated: false\n"
        "last_reviewed: 2026-12-20"
    )
    write(vault / "Projekte" / "Projekt-Alpha.md", note(
        "tags: [projekt, test]\ncreated: 2026-12-01\nupdated: 2026-12-24\n"
        "status: aktiv\ntyp: projekt\npara: projekt\n"
        "source: Quellen/raw/artikel/testquelle.md\nagent_generated: false\n"
        "last_reviewed: 2026-12-24",
        "# Projekt Alpha\n\n"
        "Projektnotiz für den Runner-Test mit ausreichend Inhalt und Quellenangabe, "
        "damit sie weder als Stub noch als Waise zählt. Verwandt: [[Gueltig]], "
        "[[Widerspruch]], [[Alt]].\n\n"
        "## Nächste Schritte\n\n"
        "- [ ] Alpha-Schritt umsetzen\n- [ ] Zweiter Schritt\n",
    ))
    write(vault / "Wissen" / "Gueltig.md", note(
        fm, "# Gültige Notiz\n\n"
        "Diese Notiz beschreibt ein vollständiges Beispiel mit genügend Wörtern, einer "
        "Quelle und einem Link auf das Projekt, damit sie im Lint weder als Stub noch "
        "als Waise auffällt. Verwandt: [[Projekt-Alpha]].\n",
    ))
    write(vault / "Wissen" / "Widerspruch.md", note(
        fm, "# Widerspruch\n\n"
        "Diese Notiz enthält absichtlich zwei sich widersprechende Aussagen, damit "
        "Lint und Eskalationsbericht den Widerspruch auflisten. Verwandt: [[Gueltig]].\n\n"
        "## Widerspruch / zu klären\n\n"
        "- Aussage A: Wert 10.\n- Aussage B: Wert 20.\n",
    ))
    write(vault / "Inbox" / "Alt.md", note(
        "tags: [inbox, test]\ncreated: 2026-12-20\nupdated: 2026-12-20\n"
        "status: aktiv\ntyp: wissen\npara: ressource\n"
        "source: Quellen/raw/artikel/testquelle.md\nagent_generated: false\n"
        "last_reviewed: 2026-12-20",
        "# Altbestand\n\nUnsortierter Eingang im Inbox-Ordner für den Runner-Test, "
        "mit Quelle und Verweis [[Projekt-Alpha]].\n",
    ))


def fake_qmd(path: Path, calls: Path, fail_on: str = "") -> None:
    fail = f'if "%~1"=="{fail_on}" exit /b 1\r\n' if fail_on else ""
    path.write_text(
        "@echo off\r\n"
        f'echo %*>> "{calls}"\r\n'
        + fail +
        "exit /b 0\r\n",
        encoding="utf-8", newline="",
    )


def main() -> int:
    script = Path(__file__).resolve().parent / "vault_runner.py"
    env = dict(os.environ, PYTHONIOENCODING="utf-8")
    checks: list[tuple[str, bool]] = []

    def run(vault: Path, *extra: str) -> subprocess.CompletedProcess:
        cmd = [sys.executable, "-X", "utf8", str(script), "--vault", str(vault),
               "--today", TODAY, *extra]
        return subprocess.run(cmd, capture_output=True, text=True, encoding="utf-8",
                              errors="replace", env=env)

    def proto(vault: Path) -> str:
        p = vault / "Protokoll.md"
        return p.read_text(encoding="utf-8") if p.exists() else ""

    def runner_rows(text: str) -> list[str]:
        return [l for l in text.splitlines() if "| vault_runner.py |" in l]

    with tempfile.TemporaryDirectory(prefix="vault_runner_test_") as td:
        vault = Path(td)
        make_fixture(vault)
        calls = vault / "qmd_calls.txt"
        good_qmd = vault / "fake_qmd.cmd"
        fake_qmd(good_qmd, calls)

        # 1. dry-run writes nothing, creates no lock, fair qmd not called
        dry = run(vault, "--job", "nightly", "--dry-run", "--qmd-cmd", str(good_qmd))
        checks.append((
            "Dry-Run schreibt nichts und legt keine Sperre an",
            dry.returncode == 0 and "DRY-RUN" in dry.stdout
            and not (vault / "Index.md").exists()
            and not (vault / "Leitstand.md").exists()
            and not (vault / "Tools" / ".vault_runner.lock").exists()
            and not calls.exists(),
        ))

        # 2. nightly success
        n1 = run(vault, "--job", "nightly", "--qmd-cmd", str(good_qmd))
        p1 = proto(vault)
        leit1 = (vault / "Leitstand.md").read_text(encoding="utf-8") if (vault / "Leitstand.md").exists() else ""
        calls1 = calls.read_text(encoding="utf-8") if calls.exists() else ""
        checks.append((
            "Nachtlauf: Erfolg, Index/Leitstand/Daily erzeugt, qmd update+embed",
            n1.returncode == 0 and (vault / "Index.md").exists()
            and (vault / "Leitstand.md").exists()
            and (vault / "Daily" / f"{TODAY}.md").exists()
            and "update" in calls1 and "embed" in calls1
            and len(runner_rows(p1)) == 1
            and "Erfolg:" in runner_rows(p1)[0]
            and not (vault / "Tools" / ".vault_runner.lock").exists(),
        ))
        checks.append((
            "Nachtlauf: Runner-Eintrag sichtbar in Leitstand-Agentenaktivität",
            "vault_runner.py" in leit1 and "Nachtlauf (Indexer + qmd)" in leit1,
        ))

        # 3. lock blocks parallel run
        lock = vault / "Tools" / ".vault_runner.lock"
        write(lock, "pid=99999\njob=nightly\n")
        p_before = proto(vault)
        blocked = run(vault, "--job", "nightly", "--qmd-cmd", str(good_qmd))
        checks.append((
            "Sperrdatei blockiert Parallellauf (keine Änderung/Logzeile)",
            blocked.returncode == 2 and "GESPERRT" in blocked.stdout
            and proto(vault) == p_before and lock.exists(),
        ))
        lock.unlink()

        # 4. second nightly picks up the newly created Daily note; third is stable
        kenn_before = (vault / "Kennzahlen.md").read_text(encoding="utf-8")
        n2 = run(vault, "--job", "nightly", "--qmd-cmd", str(good_qmd))
        p2 = proto(vault)
        idx_after2 = (vault / "Index.md").read_text(encoding="utf-8")
        n3 = run(vault, "--job", "nightly", "--qmd-cmd", str(good_qmd))
        checks.append((
            "2./3. Nachtlauf: Daily im Index, danach Index/Kennzahlen stabil, je 1 Runner-Zeile",
            n2.returncode == 0 and n3.returncode == 0
            and "Daily/2026-12-25.md" in idx_after2
            and (vault / "Index.md").read_text(encoding="utf-8") == idx_after2
            and (vault / "Kennzahlen.md").read_text(encoding="utf-8") == kenn_before
            and len(runner_rows(p2)) == 2 and len(runner_rows(proto(vault))) == 3
            and not (vault / "Tools" / ".vault_runner.lock").exists(),
        ))

        # 5. weekly success: lint + escalation report + Leitstand link
        w1 = run(vault, "--job", "weekly", "--qmd-cmd", str(good_qmd))
        report = vault / "Inbox" / "Eskalation.md"
        rtext = report.read_text(encoding="utf-8") if report.exists() else ""
        leit2 = (vault / "Leitstand.md").read_text(encoding="utf-8") if (vault / "Leitstand.md").exists() else ""
        checks.append((
            "Wochenlauf: Lint-Bericht + Eskalationsbericht erzeugt",
            w1.returncode == 0 and (vault / "Lint-Bericht.md").exists()
            and report.exists()
            and rtext.startswith("---\n")
            and "<!-- generated by Tools/vault_runner.py" in rtext[:700]
            and "[[Leitstand]]" in rtext and "[[Lint-Bericht]]" in rtext
            and "[[Kennzahlen]]" in rtext,
        ))
        checks.append((
            "Wochenlauf: Eskalationsliste enthält offene Widersprüche",
            "Widerspruch in `Wissen/Widerspruch.md`" in rtext
            and "Offene Freigaben" in rtext,
        ))
        checks.append((
            "Wochenlauf: Leitstand verlinkt Eskalationsbericht",
            "[[Eskalation]]" in leit2 and "Wochenbericht" in leit2,
        ))
        res = vl.lint_vault(vault)
        checks.append((
            "Eskalationsbericht ist kein Lint-Fehler (Steuerdatei, kein Inbox-Altbestand)",
            "Inbox/Eskalation.md" not in res["notes"]
            and "Inbox/Eskalation.md" not in res["orphans"]
            and le.inbox_altbestand(vault) == 1,
        ))

        # 6. weekly repeat same day: report identical, one more runner row, no lint error
        w2 = run(vault, "--job", "weekly", "--qmd-cmd", str(good_qmd))
        p3 = proto(vault)
        lint_mtime = (vault / "Lint-Bericht.md").stat().st_mtime_ns
        w3 = run(vault, "--job", "weekly", "--qmd-cmd", str(good_qmd))
        checks.append((
            "Wochenlauf wiederholbar: Bericht stabil, keine Lint-Änderung, Log wächst",
            w2.returncode == 0 and w3.returncode == 0
            and report.read_text(encoding="utf-8") == rtext
            and (vault / "Lint-Bericht.md").stat().st_mtime_ns == lint_mtime
            and len(runner_rows(proto(vault))) == len(runner_rows(p3)) + 1,
        ))

        # 7. failure stops and is logged + visible in Leitstand
        bad_calls = vault / "bad_calls.txt"
        bad_qmd = vault / "bad_qmd.cmd"
        fake_qmd(bad_qmd, bad_calls, fail_on="update")
        # remove a note so that the nightly index step would change something
        (vault / "Inbox" / "Alt.md").unlink()
        f1 = run(vault, "--job", "nightly", "--qmd-cmd", str(bad_qmd))
        pf = proto(vault)
        bad_calls_text = bad_calls.read_text(encoding="utf-8") if bad_calls.exists() else ""
        leitf = (vault / "Leitstand.md").read_text(encoding="utf-8")
        checks.append((
            "Fehlerstopp: qmd-Fehler beendet Lauf, kein embed, FEHLER im Log/Leitstand",
            f1.returncode != 0
            and [l.strip() for l in bad_calls_text.splitlines() if l.strip()] == ["update"]
            and any("FEHLER: qmd update" in r for r in runner_rows(pf))
            and "FEHLER" in leitf
            and not (vault / "Tools" / ".vault_runner.lock").exists(),
        ))

    for label, ok in checks:
        print(("[PASS] " if ok else "[FAIL] ") + label)
    passed = sum(1 for _, ok in checks if ok)
    print(f"ERGEBNIS: {'Gate Phase 5 bestanden' if passed == len(checks) else 'FEHLGESCHLAGEN'} "
          f"({passed}/{len(checks)})")
    return 0 if passed == len(checks) else 1


if __name__ == "__main__":
    raise SystemExit(main())
