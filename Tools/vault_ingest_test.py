#!/usr/bin/env python3
"""Gate test for Phase 4 (ingest + evidence loop) in a temporary fixture vault.

Never touches the real vault; source files live outside the fixture vault.

Usage:
    python Tools/vault_ingest_test.py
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

TODAY = "2026-12-26"
SOURCE_TEXT = """# Testquelle Ingest

Diese frei erfundene Testquelle dient ausschließlich dem Gate-Test des Ingest-Workflows.
Sie beschreibt eine fiktive Wartungsroutine für ein lokales Archivsystem ohne Geheimnisse.
Die Routine prüft zuerst die Vollständigkeit der Ablage, danach die Lesbarkeit der Metadaten.
Anschließend werden offene Prüfpunkte gesammelt und in einer Liste dokumentiert.
Jede Aussage dieser Testquelle ist erfunden und darf nicht als technisches Wissen übernommen werden.
Der Zweck ist die reproduzierbare Prüfung von Datenschutzmuster, Duplikat-Check, Rohkopie und Entwurf.
"""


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
    write(vault / "Wissen" / "Gueltig.md", note(
        fm,
        "# Gültige Notiz\n\n"
        "Diese bestehende Notiz beschreibt ein vollständiges Beispiel mit genügend Wörtern, "
        "einer Quelle und einem Link auf das Projekt, damit sie im Lint weder als Stub noch "
        "als Waise auffällt. Sie dient zugleich als Vergleichsseite für den Duplikat-Check "
        "des Ingest-Werkzeugs. Verwandt: [[Projekt-Alpha]].\n",
    ))
    write(vault / "Projekte" / "Projekt-Alpha.md", note(
        "tags: [projekt, test]\ncreated: 2026-12-01\nupdated: 2026-12-24\n"
        "status: aktiv\ntyp: projekt\npara: projekt\n"
        "source: Quellen/raw/artikel/testquelle.md\nagent_generated: false\n"
        "last_reviewed: 2026-12-24",
        "# Projekt Alpha\n\n"
        "Projektnotiz für den Ingest-Test mit ausreichend Inhalt und einer Quelle, damit "
        "sie weder als Stub noch als Waise zählt. Verwandt: [[Gueltig]].\n\n"
        "## Nächste Schritte\n\n- [ ] Testschritt\n",
    ))


def main() -> int:
    script = Path(__file__).resolve().parent / "vault_ingest.py"
    env = dict(os.environ, PYTHONIOENCODING="utf-8")
    checks: list[tuple[str, bool]] = []

    def run(vault: Path, src: Path, *extra: str) -> subprocess.CompletedProcess:
        cmd = [sys.executable, "-X", "utf8", str(script), "--vault", str(vault),
               "--today", TODAY, "--source", str(src), *extra]
        return subprocess.run(cmd, capture_output=True, text=True, encoding="utf-8",
                              errors="replace", env=env)

    def tree_files(root: Path) -> set[str]:
        return {p.relative_to(root).as_posix() for p in root.rglob("*") if p.is_file()}

    with tempfile.TemporaryDirectory(prefix="vault_ingest_test_") as td:
        root = Path(td)
        vault = root / "vault"
        srcdir = root / "src"
        srcdir.mkdir(parents=True)
        make_fixture(vault)
        good_src = srcdir / "Quelltext.md"
        write(good_src, SOURCE_TEXT)
        good_bytes = good_src.read_bytes()
        secret_src = srcdir / "Geheim.md"
        write(secret_src, "# Geheim\n\nDieser Text enthält absichtlich ein Muster: "
                          "password = \"SuperSecret123!\"\n")
        near_src = srcdir / "Kopie.md"
        near_src.write_text((vault / "Wissen" / "Gueltig.md").read_text(encoding="utf-8"),
                            encoding="utf-8", newline="\n")

        # 1. dry-run writes nothing
        before = tree_files(vault)
        dry = run(vault, good_src, "--klasse", "freigegeben")
        checks.append((
            "Dry-Run schreibt nichts (keine Rohkopie/Entwurf/Index/Protokoll)",
            dry.returncode == 0 and "DRY-RUN" in dry.stdout
            and tree_files(vault) == before,
        ))

        # 2. secret pattern blocks and does not echo the secret value
        sec = run(vault, secret_src, "--klasse", "freigegeben", "--write")
        checks.append((
            "Datenschutz: Secret-Muster blockiert, Wert wird nicht ausgegeben",
            sec.returncode != 0 and "Secret-Muster" in sec.stdout
            and "SuperSecret123" not in sec.stdout and "SuperSecret123" not in sec.stderr
            and tree_files(vault) == before,
        ))

        # 3. path guards
        e_path = run(vault, Path("E:/private/finanzen.md"), "--klasse", "freigegeben", "--write")
        inside = run(vault, vault / "Wissen" / "Gueltig.md",
                     "--klasse", "freigegeben", "--write")
        checks.append((
            "Pfadschutz: E:\\ und Vault-interne Quelle abgelehnt",
            e_path.returncode != 0 and "E:\\" in e_path.stdout
            and inside.returncode != 0 and "innerhalb des Vaults" in inside.stdout
            and tree_files(vault) == before,
        ))

        # 4. class guards
        no_class = run(vault, good_src, "--write")
        nie = run(vault, good_src, "--klasse", "nie", "--write")
        einzeln_no = run(vault, good_src, "--klasse", "nur-einzeln", "--write")
        checks.append((
            "Klassenregeln: ohne Klasse, `nie`, `nur-einzeln` ohne Einzelfreigabe blockiert",
            no_class.returncode != 0 and "erforderlich" in no_class.stdout
            and nie.returncode != 0 and "nie" in nie.stdout
            and einzeln_no.returncode != 0 and "--einzelfreigabe" in einzeln_no.stdout
            and tree_files(vault) == before,
        ))

        # 5. write success
        w1 = run(vault, good_src, "--klasse", "freigegeben",
                 "--geprueft-von", "Test", "--write")
        raw_rel = "Quellen/raw/artikel/Quelltext.md"
        draft_rel = "Ergebnisse/Ingest-Quelltext.md"
        raw = vault / raw_rel
        draft = vault / draft_rel
        draft_text = draft.read_text(encoding="utf-8") if draft.exists() else ""
        index_text = (vault / "Index.md").read_text(encoding="utf-8") if (vault / "Index.md").exists() else ""
        proto = (vault / "Protokoll.md").read_text(encoding="utf-8") if (vault / "Protokoll.md").exists() else ""
        ingest_rows = [l for l in proto.splitlines() if "| vault_ingest.py |" in l]
        checks.append((
            "Ingest: Rohkopie byte-identisch + Entwurf mit Quelle/Hash/Klasse/Marker",
            w1.returncode == 0 and raw.exists() and draft.exists()
            and raw.read_bytes() == good_bytes
            and draft_text.startswith("---\n")
            and "<!-- generated by Tools/vault_ingest.py" in draft_text[:600]
            and f"source: {raw_rel}" in draft_text
            and "SHA-256" in draft_text and "`freigegeben`" in draft_text
            and "geprüft von / am | Test / 2026-12-26" in draft_text
            and "Kernaussagen" in draft_text and "Evidence-Loop" in draft_text,
        ))
        checks.append((
            "Ingest: Protokollzeile, Index enthält Rohkopie und Entwurf",
            len(ingest_rows) == 1 and "Erfolg: Klasse freigegeben" in ingest_rows[0]
            and raw_rel in index_text and draft_rel in index_text,
        ))

        # 6. approval queue classifies draft as Ingest-Batch
        res = vl.lint_vault(vault)
        approval = le.collect_approval(vault, res)
        checks.append((
            "Ingest-Batch erscheint in der Freigaben-Queue (was/warum/Dateien/Status)",
            any(a["what"] == f"Ingest-Batch: `{draft_rel}`" and a["files"] == f"`{draft_rel}`"
                and a["status"] == "offen" for a in approval),
        ))

        # 7. raw and draft are not linted as active notes
        active = set(res["scope"]["active"])
        checks.append((
            "Lint: Rohquelle und Entwurf sind keine aktiven Notizen (keine Waise/Stub/Quelle)",
            raw_rel not in active and draft_rel not in active
            and "Quelltext" in " ".join(a["what"] for a in approval if "Ingest-Batch" in a["what"])
            and raw_rel not in res["orphans"] and draft_rel not in res["orphans"]
            and not any(s["file"] in {raw_rel, draft_rel} for s in res["stubs"])
            and not any(a["file"] in {raw_rel, draft_rel} for a in res["agent_missing"]),
        ))

        # 8. duplicate raw hash is blocked even with a different title
        files_after_first = tree_files(vault)
        dup_hash = run(vault, good_src, "--klasse", "freigegeben",
                       "--titel", "Anderer Titel", "--write")
        proto2 = (vault / "Protokoll.md").read_text(encoding="utf-8")
        checks.append((
            "Duplikat: gleicher SHA-256 blockiert auch unter anderem Titel",
            dup_hash.returncode != 0 and "Exaktes Duplikat" in dup_hash.stdout
            and tree_files(vault) == files_after_first
            and len([l for l in proto2.splitlines() if "| vault_ingest.py |" in l]) == 1,
        ))

        # 9. near duplicate against an existing note blocked
        near = run(vault, near_src, "--klasse", "freigegeben", "--titel", "Kopiepruefung", "--write")
        checks.append((
            "Duplikat: ähnlicher Text wird gegen aktive Notizen erkannt",
            near.returncode != 0 and "Ähnliches Duplikat" in near.stdout
            and "Wissen/Gueltig.md" in near.stdout
            and tree_files(vault) == files_after_first,
        ))

        # 10. target collision is blocked without overwriting
        # (new source with same title/slug as existing raw/draft)
        coll_src = srcdir / "NeueQuelle.md"
        write(coll_src, SOURCE_TEXT.replace("Testquelle Ingest", "Testquelle Ingest Geändert"))
        coll = run(vault, coll_src, "--klasse", "freigegeben",
                   "--titel", "Quelltext", "--write")
        checks.append((
            "Zielkonflikt: vorhandene Rohkopie/Entwurf werden nie überschrieben",
            coll.returncode != 0 and ("ziel existiert bereits" in coll.stdout.casefold()
                                      or "zielkonflikt" in coll.stdout.casefold())
            and raw.read_bytes() == good_bytes
            and draft.read_text(encoding="utf-8") == draft_text,
        ))

        # 11. single approval (`nur-einzeln` + --einzelfreigabe) allowed
        one_src = srcdir / "Einzelquelle.md"
        write(one_src, "# Einzelquelle\n\n"
                       "Diese zweite erfundene Testquelle wird mit ausdrücklicher "
                       "Einzelfreigabe importiert und enthält genügend eigene Wörter, "
                       "damit sie nicht als Dublette der ersten Quelle gilt. "
                       "Sie beschreibt einen anderen fiktiven Ablauf mit anderen Begriffen: "
                       "Prüfung der Ordnerstruktur, Ablage einer Notiz, Kontrolle der Verweise, "
                       "Dokumentation der Freigabe und abschließende Sichtprüfung durch den Nutzer.\n")
        one = run(vault, one_src, "--klasse", "nur-einzeln", "--einzelfreigabe",
                  "--geprueft-von", "Test", "--write")
        one_draft = vault / "Ergebnisse" / "Ingest-Einzelquelle.md"
        proto3 = (vault / "Protokoll.md").read_text(encoding="utf-8")
        checks.append((
            "Klasse `nur-einzeln` mit Einzelfreigabe wird importiert und vermerkt",
            one.returncode == 0 and (vault / "Quellen/raw/artikel/Einzelquelle.md").exists()
            and one_draft.exists() and "`nur-einzeln`" in one_draft.read_text(encoding="utf-8")
            and any("Klasse nur-einzeln" in l for l in proto3.splitlines()
                    if "| vault_ingest.py |" in l),
        ))

    for label, ok in checks:
        print(("[PASS] " if ok else "[FAIL] ") + label)
    passed = sum(1 for _, ok in checks if ok)
    print(f"ERGEBNIS: {'Gate Phase 4 bestanden' if passed == len(checks) else 'FEHLGESCHLAGEN'} "
          f"({passed}/{len(checks)})")
    return 0 if passed == len(checks) else 1


if __name__ == "__main__":
    raise SystemExit(main())
