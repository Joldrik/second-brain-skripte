#!/usr/bin/env python3
"""Gate test for Phase 5a: deterministic Leitstand + Kennzahlen + Daily note.

Runs entirely in a temporary fixture vault and never touches the real vault.

Usage:
    python Tools/vault_leitstand_test.py

Gate per specification: the Leitstand is fully generated and every number is
traceable to a file/count; Top-3 priorities come with next step and sources;
the approval queue lists open items; idempotent second run changes nothing.
"""
from __future__ import annotations

import os
import re
import subprocess
import sys
import tempfile
from pathlib import Path

sys.stdout.reconfigure(encoding="utf-8", errors="replace")
sys.path.insert(0, str(Path(__file__).resolve().parent))
import vault_lint as vl  # noqa: E402

TODAY = "2026-12-25"


def note(frontmatter: str, body: str) -> str:
    return f"---\n{frontmatter.strip()}\n---\n\n{body.strip()}\n"


def write(path: Path, text: str) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(text, encoding="utf-8", newline="\n")


def project_fm(status: str, updated: str, extra: str = "") -> str:
    return (
        "tags: [projekt, test]\ncreated: 2026-12-01\n"
        f"updated: {updated}\nstatus: {status}\ntyp: projekt\npara: projekt\n"
        "source: Quellen/raw/artikel/testquelle.md\nagent_generated: false\n"
        f"last_reviewed: {updated}\n{extra}"
    )


def project_body(title: str, next_step: str, done: bool = False) -> str:
    done_line = "- [x] Erledigter Schritt\n" if done else ""
    return (
        f"# {title}\n\n"
        "Projektnotiz für den Leitstand-Test mit ausreichend Inhalt und einer Quelle, "
        "damit sie weder als Stub noch als Waise zählt. Verwandt: [[Gueltig]].\n\n"
        "## Nächste Schritte\n\n"
        f"{done_line}- [ ] {next_step}\n- [ ] Zweiter Schritt (nicht Top-3-relevant)\n"
    )


def make_fixture(vault: Path) -> None:
    valid_fm = (
        "tags: [test]\ncreated: 2026-12-20\nupdated: 2026-12-20\n"
        "status: aktiv\ntyp: wissen\npara: ressource\n"
        "source: Quellen/raw/artikel/testquelle.md\nagent_generated: false\n"
        "last_reviewed: 2026-12-20"
    )
    write(vault / "Projekte" / "Projekt-Alpha.md",
          note(project_fm("aktiv", "2026-12-24"), project_body("Projekt Alpha", "Alpha-Schritt umsetzen")))
    write(vault / "Projekte" / "Projekt-Beta.md",
          note(project_fm("aktiv", "2026-12-20", "prioritaet: 1\n"),
               project_body("Projekt Beta", "Beta-Schritt umsetzen")))
    write(vault / "Projekte" / "Projekt-Gamma.md",
          note(project_fm("aktiv", "2026-12-25"), project_body("Projekt Gamma", "Gamma-Schritt umsetzen")))
    write(vault / "Projekte" / "Projekt-Delta.md",
          note(project_fm("abgeschlossen", "2026-12-25"),
               project_body("Projekt Delta", "Delta-Schritt umsetzen")))
    write(vault / "Wissen" / "Gueltig.md", note(valid_fm, (
        "# Gültige Notiz\n\n"
        "Diese Notiz beschreibt ein vollständiges Beispiel mit genügend Wörtern, einer "
        "Quelle und einem Link auf das Projekt Alpha, damit sie im Lint weder als Stub "
        "noch als Waise oder Ghost-Link auffällt. Verwandt: [[Projekt-Alpha]].\n"
    )))
    write(vault / "Wissen" / "Widerspruch.md", note(valid_fm, (
        "# Widerspruch\n\n"
        "Diese Notiz enthält absichtlich zwei sich widersprechende Aussagen, damit der "
        "Leitstand den Widerspruch in der Freigaben-Queue zeigt und genügend Text für "
        "den Lint vorhanden ist. Verwandt: [[Gueltig]].\n\n"
        "## Widerspruch / zu klären\n\n"
        "- Aussage A: Wert 10.\n- Aussage B: Wert 20.\n"
    )))
    write(vault / "Wissen" / "Ghost-Quelle.md", note(valid_fm, (
        "# Ghost-Quelle\n\n"
        "Diese Notiz verweist absichtlich auf eine fehlende Seite, damit der Leitstand "
        "den Ghost-Link in der Freigaben-Queue auflistet. Außerdem enthält sie genügend "
        "Wörter und eine Quelle. Fehlt: [[Fehlt-Notiz]].\n"
    )))
    write(vault / "Wissen" / "Second-Brain-Benchmark.md", note(valid_fm, (
        "# Benchmark\n\n"
        "| Kriterium | Ziel | Ergebnis | Bewertung |\n"
        "|---|---|---|---|\n"
        "| Top-3-Treffer Q1–Q5 | ≥ 4/5 | **4/5** (Q1, Q2, Q4, Q5) | erreicht |\n\n"
        "Verwandt: [[Gueltig]].\n"
    )))
    write(vault / "Ergebnisse" / "Regel-Diff-AGENTS.md", note(
        "tags: [regel-diff]\nstatus: entwurf\ntyp: regel-diff\n",
        "# Regel-Diff\n\nVorschlag für AGENTS.md als Diff (Test-Freigabe).\n",
    ))
    write(vault / "Ergebnisse" / "Ingest-Batch.md", note(
        "tags: [ingest]\nstatus: entwurf\n",
        "# Ingest-Batch\n\nEntwurf für einen Ingest-Batch (Test-Freigabe).\n",
    ))
    write(vault / "Ergebnisse" / "Notiz-Entwurf.md", note(
        "tags: [entwurf]\nstatus: entwurf\n",
        "# Notiz-Entwurf\n\nAllgemeiner Entwurf in Ergebnisse/ (Test-Freigabe).\n",
    ))
    write(vault / "Inbox" / "Alt.md", note(
        "tags: [inbox]\nstatus: aktiv\n",
        "# Altbestand\n\nUnsortierter Eingang im Inbox-Ordner für den Test.\n",
    ))


def table_rows(lines: list[str], first_cell: str | None = None) -> list[list[str]]:
    rows = []
    for line in lines:
        s = line.strip()
        if not s.startswith("|") or s.startswith("|---"):
            continue
        cells = [c.strip() for c in re.split(r"(?<!\\)\|", s.strip("|"))]
        if first_cell is not None and (not cells or cells[0] != first_cell):
            continue
        rows.append(cells)
    return rows


def section_lines(text: str, heading: str) -> list[str]:
    lines = text.splitlines()
    out: list[str] = []
    active = False
    for line in lines:
        if line.startswith("## "):
            if active:
                break
            active = (line.strip() == heading)
            continue
        if active:
            out.append(line)
    return out


def main() -> int:
    script = Path(__file__).resolve().parent / "vault_leitstand.py"
    env = dict(os.environ, PYTHONIOENCODING="utf-8")
    checks: list[tuple[str, bool]] = []

    def run(vault: Path, *extra: str) -> subprocess.CompletedProcess:
        cmd = [sys.executable, "-X", "utf8", str(script), "--vault", str(vault),
               "--today", TODAY, *extra]
        return subprocess.run(cmd, capture_output=True, text=True, encoding="utf-8",
                              errors="replace", env=env)

    with tempfile.TemporaryDirectory(prefix="vault_leitstand_test_") as td:
        vault = Path(td)
        make_fixture(vault)

        # 1. dry-run writes nothing
        dry = run(vault)
        checks.append((
            "Dry-Run schreibt nichts",
            dry.returncode == 0 and "DRY-RUN" in dry.stdout
            and not (vault / "Leitstand.md").exists()
            and not (vault / "Kennzahlen.md").exists()
            and not (vault / "Daily" / f"{TODAY}.md").exists(),
        ))

        # 2. first --write
        r1 = run(vault, "--write")
        leit_path = vault / "Leitstand.md"
        leit = leit_path.read_text(encoding="utf-8") if leit_path.exists() else ""
        checks.append(("Leitstand geschrieben (Marker)", r1.returncode == 0
                       and leit.startswith("<!-- generated by Tools/vault_leitstand.py")))

        headings = ["## Heute", "## Freigaben nötig", "## Agentenaktivität",
                    "## Zahlen", "## Wiederlesen", "## Systemzustand"]
        checks.append(("Alle 6 Pflichtabschnitte vorhanden",
                       all(h in leit for h in headings)))

        # 3. Top-3: manual priority first, then aktiv + updated desc, Delta excluded
        today_sec = section_lines(leit, "## Heute")
        prio_rows = [r for r in table_rows(today_sec) if r and r[0] in {"1", "2", "3"}]
        order = [r[1] for r in prio_rows]
        checks.append(("Top-3-Reihenfolge (prioritaet, aktiv, updated)",
                       len(prio_rows) == 3
                       and "Projekt Beta (Priorität 1)" in order[0]
                       and order[1] == "Projekt Gamma" and order[2] == "Projekt Alpha"))
        checks.append(("Top-3 mit Nächstem Schritt und Quellen",
                       all(len(r) >= 4 and "Projekt-" in r[3] and r[2] for r in prio_rows)
                       and "Beta-Schritt umsetzen" in prio_rows[0][2]
                       and "Gamma-Schritt umsetzen" in prio_rows[1][2]
                       and "Alpha-Schritt umsetzen" in prio_rows[2][2]))
        checks.append(("Abgeschlossenes Projekt nicht in Top-3",
                       "Delta" not in " ".join(today_sec)))
        checks.append(("Link zur Tagesnotiz im Heute-Abschnitt",
                       f"[[{TODAY}]]" in " ".join(today_sec)))

        # 4. Daily note created, links back, Top-3 listed
        daily = vault / "Daily" / f"{TODAY}.md"
        daily_text = daily.read_text(encoding="utf-8") if daily.exists() else ""
        checks.append(("Tagesnotiz angelegt mit Links",
                       daily.exists() and "[[Leitstand]]" in daily_text
                       and "[[Projekt-Beta]]" in daily_text
                       and "Beta-Schritt umsetzen" in daily_text))

        # 5. approval queue
        appr = section_lines(leit, "## Freigaben nötig")
        appr_text = "\n".join(appr)
        expected = [
            "Regel-Diff: `Ergebnisse/Regel-Diff-AGENTS.md`",
            "Ingest-Batch: `Ergebnisse/Ingest-Batch.md`",
            "Entwurf: `Ergebnisse/Notiz-Entwurf.md`",
            "Widerspruch in `Wissen/Widerspruch.md`",
            "Ghost-Link `Fehlt-Notiz`",
        ]
        checks.append(("Approval-Queue enthält alle Kategorien",
                       all(e in appr_text for e in expected)
                       and len(table_rows(appr)) >= 5))
        queues = [r for r in table_rows(appr) if r[0] != "Was"]
        checks.append(("Approval-Queue je Zeile was/warum/Dateien/Status",
                       bool(queues) and all(len(r) >= 4 and r[1] and r[2] and r[3] == "offen"
                                            for r in queues)))

        # 6. Kennzahlen: header, one row per day, values match fresh lint
        kenn_path = vault / "Kennzahlen.md"
        kenn = kenn_path.read_text(encoding="utf-8") if kenn_path.exists() else ""
        kenn_lines = kenn.splitlines()
        kenn_rows = [r for r in table_rows(kenn_lines) if re.match(r"^\d{4}-\d{2}-\d{2}$", r[0])]
        res = vl.lint_vault(vault)
        m = res["metrics"]
        checks.append(("Kennzahlen: genau eine Tageszeile", len(kenn_rows) == 1
                       and kenn_rows[0][0] == TODAY and "<!-- generated" in kenn))
        if kenn_rows:
            kr = kenn_rows[0]
            expected_lint_errors = (m["contradictions"] + m["ghost_targets"] + m["orphans"]
                                    + m["stubs"] + m["agent_missing"]
                                    + m["duplicate_exact"] + m["duplicate_near"])
            expected_cols = {
                "Notizen gesamt": m["total_md"], "Aktiv": m["active"],
                "Archiv": m["archive"], "Inbox-Altbestand": 1,
                "Waisen": m["orphans"], "Stubs": m["stubs"],
                "Ohne Quelle": m["without_source"], "Ghost-Ziele": m["ghost_targets"],
                "Dubletten": m["duplicate_exact"] + m["duplicate_near"],
                "Veraltet": m["stale"], "Lint-Fehler": expected_lint_errors,
                "Benchmark Q1–Q5": "4/5", "Geändert 7d": m["changed"],
                "Isoliert": m["isolated"],
            }
            header_line = [l for l in kenn_lines if l.startswith("| Datum ")][0]
            kenn_map = {c.strip(): v.strip() for c, v in zip(header_line.strip("|").split("|"), kr)}
            mismatches = [k for k, v in expected_cols.items()
                          if str(kenn_map.get(k, "")).strip() != str(v)]
            checks.append((
                "Kennzahlen-Spalten stimmen mit Lint-Zählung überein"
                + (f" (Abweichung: {', '.join(mismatches)})" if mismatches else ""),
                not mismatches and "Lint-Fehler" in kenn_map,
            ))
        else:
            checks.append(("Kennzahlen-Spalten stimmen mit Lint-Zählung überein", False))

        # 7. Leitstand "Zahlen" traceability: Herkunft column filled, values match
        zahlen = section_lines(leit, "## Zahlen")
        z_rows = table_rows(zahlen)
        z_data = [r for r in z_rows if len(r) >= 3 and r[0] not in {"Kennzahl"}]
        all_have_source = bool(z_data) and all(r[2].strip() for r in z_data)
        z_text = "\n".join(zahlen)

        def z_value(label: str) -> str:
            for r in z_data:
                if r[0].strip("* ") == label:
                    return r[1].strip("* ")
            return ""

        lint_errors = (m["contradictions"] + m["ghost_targets"] + m["orphans"] + m["stubs"]
                       + m["agent_missing"] + m["duplicate_exact"] + m["duplicate_near"])
        checks.append(("Zahlen: jede Zeile mit Herkunft", all_have_source))
        checks.append((
            "Zahlen: Werte stimmen mit Lint/Kennzahlen überein",
            z_value("Lint-Fehler") == str(lint_errors)
            and z_value("Notizen gesamt") == str(m["total_md"])
            and z_value("Aktive Notizen").startswith(str(m["active"]))
            and z_value("Waisen").startswith(str(m["orphans"]))
            and z_value("Stubs") == str(m["stubs"])
            and z_value("Ohne Quelle").startswith(f"{m['without_source']} von {m['nonempty_active']}")
            and z_value("Benchmark Q1–Q5 (Top-3)") == "4/5"
            and "vault_lint.py" in z_text and "Tools/vault_lint.py" in z_text
            and "Second-Brain-Benchmark.md" in z_text,
        ))
        checks.append(("Zahlen: Lint-Fehler = Summe der Fehlerprüfungen",
                       lint_errors == (m["contradictions"] + m["ghost_targets"] + m["orphans"]
                                       + m["stubs"] + m["agent_missing"]
                                       + m["duplicate_exact"] + m["duplicate_near"])))
        checks.append(("Tagesnotiz nicht als Waise/Agent-Lücke gewertet",
                       f"Daily/{TODAY}.md" not in res["orphans"]
                       and not any(a["file"] == f"Daily/{TODAY}.md"
                                   for a in res["agent_missing"])))

        # 8. Protokoll row
        proto = (vault / "Protokoll.md").read_text(encoding="utf-8")
        leit_rows = [l for l in proto.splitlines() if "| vault_leitstand.py |" in l]
        checks.append(("Protokoll: eine Zeile für den Leitstand-Lauf",
                       len(leit_rows) == 1 and "Leitstand.md" in leit_rows[0]
                       and "Kennzahlen.md" in leit_rows[0]))

        # 9. idempotent second run
        leit_before = leit_path.read_text(encoding="utf-8")
        kenn_before = kenn_path.read_text(encoding="utf-8")
        r2 = run(vault, "--write")
        leit_after = leit_path.read_text(encoding="utf-8")
        kenn_after = kenn_path.read_text(encoding="utf-8")
        proto2 = (vault / "Protokoll.md").read_text(encoding="utf-8")
        leit_rows2 = [l for l in proto2.splitlines() if "| vault_leitstand.py |" in l]
        checks.append(("Idempotent: 2. Lauf keine Änderung, keine neue Protokollzeile",
                       r2.returncode == 0 and "KEINE ÄNDERUNG" in r2.stdout
                       and leit_before == leit_after and kenn_before == kenn_after
                       and len(leit_rows2) == 1))

        # 10. existing Daily note is never overwritten
        with daily.open("a", encoding="utf-8", newline="\n") as f:
            f.write("\n- Nutzer-Notiz bleibt erhalten\n")
        r3 = run(vault, "--write")
        daily_after = daily.read_text(encoding="utf-8")
        checks.append(("Bestehende Tagesnotiz wird nicht überschrieben",
                       r3.returncode == 0 and "Nutzer-Notiz bleibt erhalten" in daily_after
                       and daily_after.startswith("---\ntags: [daily, tagesnotiz]")))

        # 11. next day: new Daily note is created, previous Daily stays linked
        # from Leitstand (no orphan / missing inbound link for older days)
        cmd4 = [sys.executable, "-X", "utf8", str(script), "--vault", str(vault),
                "--today", "2026-12-26", "--write"]
        r4 = subprocess.run(cmd4, capture_output=True, text=True, encoding="utf-8",
                            errors="replace", env=env)
        leit_next = leit_path.read_text(encoding="utf-8")
        res_next = vl.lint_vault(vault)
        checks.append((
            "Folgetag: neue Tagesnotiz, frühere bleibt über Leitstand verlinkt",
            r4.returncode == 0 and (vault / "Daily" / "2026-12-26.md").exists()
            and "[[2026-12-25]]" in leit_next
            and "Daily/2026-12-25.md" not in res_next["orphans"]
            and not any(a["file"] == "Daily/2026-12-25.md"
                        for a in res_next["agent_missing"])
            and "Nutzer-Notiz bleibt erhalten" in daily.read_text(encoding="utf-8"),
        ))

    for label, ok in checks:
        print(("[PASS] " if ok else "[FAIL] ") + label)
    passed = sum(1 for _, ok in checks if ok)
    print(f"ERGEBNIS: {'Gate Phase 5a bestanden' if passed == len(checks) else 'FEHLGESCHLAGEN'} "
          f"({passed}/{len(checks)})")
    return 0 if passed == len(checks) else 1


if __name__ == "__main__":
    raise SystemExit(main())
