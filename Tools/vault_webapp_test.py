#!/usr/bin/env python3
"""Gate test for Phase 6b: local-only web app in a temporary fixture vault.

Starts the stdlib server on 127.0.0.1 with an ephemeral port; never touches the
real vault or the network outside loopback.

Usage:
    python Tools/vault_webapp_test.py
"""
from __future__ import annotations

import os
import subprocess
import sys
import tempfile
import threading
import urllib.error
import urllib.parse
import urllib.request
from pathlib import Path

sys.stdout.reconfigure(encoding="utf-8", errors="replace")
sys.path.insert(0, str(Path(__file__).resolve().parent))
import vault_leitstand as le  # noqa: E402
import vault_lint as vl  # noqa: E402
import vault_webapp as wa  # noqa: E402

TODAY = "2026-12-26"


def note(frontmatter: str, body: str) -> str:
    return f"---\n{frontmatter.strip()}\n---\n\n{body.strip()}\n"


def write(path: Path, text: str) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(text, encoding="utf-8", newline="\n")


def make_fixture(vault: Path) -> None:
    fm = (
        "tags: [test]\ncreated: 2026-12-20\nupdated: 2026-12-26\n"
        "status: aktiv\ntyp: wissen\npara: ressource\n"
        "source: Quellen/raw/artikel/testquelle.md\nagent_generated: false\n"
        "last_reviewed: 2026-12-26"
    )
    write(vault / "Projekte" / "Projekt-Alpha.md", note(
        "tags: [projekt, test]\ncreated: 2026-12-01\nupdated: 2026-12-26\n"
        "status: aktiv\ntyp: projekt\npara: projekt\n"
        "source: Quellen/raw/artikel/testquelle.md\nagent_generated: false\n"
        "last_reviewed: 2026-12-26",
        "# Projekt Alpha\n\n"
        "Projektnotiz für den Web-App-Test mit ausreichend Inhalt und Quelle, damit sie "
        "weder als Stub noch als Waise zählt. Verwandt: [[Gueltig]], [[Widerspruch]].\n\n"
        "## Nächste Schritte\n\n"
        "- [ ] Web-App lokal im Browser prüfen\n- [ ] Zweiter Testschritt\n",
    ))
    write(vault / "Wissen" / "Gueltig.md", note(
        fm, "# Gültige Notiz\n\n"
        "Diese Notiz beschreibt ein vollständiges Beispiel mit genügend Wörtern, einer "
        "Quelle und einem Link auf das Projekt, damit sie im Lint weder als Stub noch "
        "als Waise auffällt. Verwandt: [[Projekt-Alpha]].\n",
    ))
    write(vault / "Wissen" / "Widerspruch.md", note(
        fm, "# Widerspruch\n\n"
        "Diese Notiz enthält absichtlich zwei sich widersprechende Aussagen für die "
        "Freigaben-Queue der Web-App. Verwandt: [[Gueltig]].\n\n"
        "## Widerspruch / zu klären\n\n"
        "- Aussage A: Wert 10.\n- Aussage B: Wert 20.\n",
    ))
    write(vault / "Ergebnisse" / "Ingest-Test.md", note(
        "tags: [ingest, quelle, entwurf]\ncreated: 2026-12-26\nupdated: 2026-12-26\n"
        "status: entwurf\ntyp: quelle\npara: quelle\n"
        "source: Quellen/raw/artikel/test.md\nagent_generated: true\n"
        "last_reviewed: 2026-12-26",
        "# Ingest-Batch: Test\n\nEntwurf für die Freigaben-Queue der Web-App.\n",
    ))


def main() -> int:
    script_dir = Path(__file__).resolve().parent
    env = dict(os.environ, PYTHONIOENCODING="utf-8")
    checks: list[tuple[str, bool]] = []
    with tempfile.TemporaryDirectory(prefix="vault_webapp_test_") as td:
        vault = Path(td)
        make_fixture(vault)
        for script, extra in (("vault_index.py", ["--write"]),
                              ("vault_leitstand.py", ["--today", TODAY, "--write"])):
            subprocess.run([sys.executable, "-X", "utf8", str(script_dir / script),
                            "--vault", str(vault), *extra], capture_output=True,
                           text=True, encoding="utf-8", errors="replace", env=env, check=True)
        server = wa.make_server(vault, 0)
        thread = threading.Thread(target=server.serve_forever, daemon=True)
        thread.start()
        port = server.server_address[1]
        base = f"http://127.0.0.1:{port}"
        try:
            def get(path: str = "/") -> tuple[int, str, dict]:
                with urllib.request.urlopen(base + path, timeout=10) as r:
                    return r.status, r.read().decode("utf-8"), dict(r.headers)

            st, body, hdr = get("/")
            checks.append((
                "Nur 127.0.0.1 gebunden, GET / liefert lokale HTML-Seite",
                server.server_address[0] == "127.0.0.1" and st == 200
                and "<title>Second Brain" in body,
            ))
            checks.append((
                "Selbstständig: kein JavaScript, keine externen Ressourcen",
                "<script" not in body.lower() and "https://" not in body
                and "http://" not in body and "default-src 'none'" in hdr.get("Content-Security-Policy", ""),
            ))
            checks.append((
                "Liest Index/Kennzahlen/Protokoll/Leitstand (Inhalte sichtbar)",
                "Index-Dateien" in body and TODAY in body
                and "Projekt Alpha" in body and "Web-App lokal im Browser prüfen" in body
                and "Ingest-Batch: <a href='/notiz?n=Ergebnisse/Ingest-Test.md'>" in body.replace("%2F", "/")
                and "vault_leitstand.py" in body,
            ))
            checks.append((
                "Freigaben-Queue enthält Buttons (nur dort)",
                body.count("action='/decide'") >= 2
                and ">Freigeben<" in body and ">Ablehnen<" in body
                and ">Zurückstellen<" in body,
            ))
            try:
                get("/nicht-da")
                checks.append(("Unbekannte Route liefert 404", False))
            except urllib.error.HTTPError as exc:
                checks.append(("Unbekannte Route liefert 404", exc.code == 404))

            res = vl.lint_vault(vault)
            items = le.collect_approval(vault, res)
            target = next(a for a in items if "Ingest-Test.md" in a["what"])
            target_id = target["id"]
            open_before = sum(1 for a in items if a["status"] == "offen")
            before_hashes = {
                p.relative_to(vault).as_posix(): p.stat().st_size
                for p in vault.rglob("*") if p.is_file()
            }
            note_before = (vault / "Wissen" / "Gueltig.md").read_bytes()

            def post(fields: dict) -> tuple[int, str]:
                data = urllib.parse.urlencode(fields).encode("utf-8")
                req = urllib.request.Request(base + "/decide", data=data, method="POST")
                try:
                    with urllib.request.urlopen(req, timeout=10) as r:
                        return r.status, r.read().decode("utf-8")
                except urllib.error.HTTPError as exc:
                    return exc.code, exc.read().decode("utf-8", errors="replace")

            pst, pbody = post({"id": target_id, "decision": "freigegeben"})
            status_path = vault / le.APPROVAL_STATUS_FILE
            lines = status_path.read_text(encoding="utf-8").splitlines() if status_path.exists() else []
            items_after = le.collect_approval(vault, vl.lint_vault(vault))
            after_status = next(a for a in items_after if a["id"] == target_id)["status"]
            open_after = sum(1 for a in items_after if a["status"] == "offen")
            checks.append((
                "POST /decide schreibt Statuszeile (Freigabe) und aktualisiert Queue",
                pst == 200 and len(lines) == 1 and lines[0].split("\t")[1] == target_id
                and lines[0].split("\t")[2] == "freigegeben"
                and after_status == "freigegeben" and open_after == open_before - 1
                and "freigegeben" in pbody and "Freigaben nötig" in pbody,
            ))
            st2, body2, _ = get("/")
            checks.append((
                "GET / zeigt neuen Status und reduziert offene Anzahl",
                st2 == 200 and f"{open_after} offen" in body2 and "freigegeben" in body2,
            ))
            after_hashes = {
                p.relative_to(vault).as_posix(): p.stat().st_size
                for p in vault.rglob("*") if p.is_file()
            }
            changed = {k for k in set(before_hashes) | set(after_hashes)
                       if before_hashes.get(k) != after_hashes.get(k)}
            checks.append((
                "Einzige Schreibwirkung: Tools/freigaben_status.tsv; Notizen unverändert",
                changed == {"Tools/freigaben_status.tsv"}
                and (vault / "Wissen" / "Gueltig.md").read_bytes() == note_before,
            ))

            def fetch(path: str, headers: dict | None = None, data: bytes | None = None) -> tuple[int, str]:
                try:
                    with urllib.request.urlopen(urllib.request.Request(base + path, headers=headers or {}, data=data), timeout=10) as r:
                        return r.status, r.read().decode("utf-8")
                except urllib.error.HTTPError as exc:
                    return exc.code, exc.read().decode("utf-8", errors="replace")

            write(vault / "Wissen" / "Boese.md", "# <script>alert(1)</script>\n\n[[Gueltig|<b>x</b>]] [y](https://example.org/'onclick='z) `<i>`\n\n"
                  "| a | b |\n|---|---|\n| <img src=x> | [[Gibt-es-nicht]] |\n")
            write(vault / "Tools" / "geheim.md", "GEHEIM")
            write(vault / ".obsidian" / "x.md", "GEHEIM")
            write(vault.parent / f"{vault.name}_aussen.md", "GEHEIM")
            note = fetch("/notiz?n=Projekte/Projekt-Alpha.md")
            evil = fetch("/notiz?n=Wissen/Boese.md")
            checks.append((
                "Notizansicht zeigt ganzen Text, Verweise führen zu Notizen, HTML bleibt Text",
                note[0] == 200 and "Zweiter Testschritt" in note[1] and "/notiz?n=Wissen" in note[1] and evil[0] == 200
                and not any(x in evil[1] for x in ("<script", "<img", "<b>x", "<i>", "'onclick=")) and "class='fehlt'" in evil[1],
            ))
            blocked = [fetch("/notiz?n=" + urllib.parse.quote(n)) for n in (
                "Tools/geheim.md", ".obsidian/x.md", f"../{vault.name}_aussen.md", str(vault.parent / f"{vault.name}_aussen.md"),
                "Tools/freigaben_status.tsv", "Wissen", "", "a\0b.md", "Fehlt.md")]
            (vault.parent / f"{vault.name}_aussen.md").unlink()
            checks.append((
                "Notizansicht sperrt Tools, .obsidian, Pfade außerhalb und andere Dateiarten",
                all(c == 404 and "GEHEIM" not in b for c, b in blocked),
            ))
            log = fetch("/protokoll?job=vault_index.py")
            checks.append((
                "Protokollseite filtert nach Skript",
                log[0] == 200 and "Index erzeugt" in log[1] and "Leitstand + Kennzahlen" not in log[1],
            ))
            form = urllib.parse.urlencode({"id": target_id, "decision": "abgelehnt"}).encode()
            foreign = [fetch("/decide", h, form)[0] for h in (
                {"Origin": "https://example.org"}, {"Origin": "null"}, {"Sec-Fetch-Site": "cross-site"}, {"Host": "example.org"})]
            checks.append((
                "Entscheidungen fremder Webseiten werden abgewiesen (403)",
                foreign == [403] * 4 and len(status_path.read_text(encoding="utf-8").splitlines()) == len(lines),
            ))
            for extra in ("Wissen/Boese.md", "Tools/geheim.md", ".obsidian/x.md"):
                (vault / extra).unlink()

            n_lines = len(lines)
            bad = post({"id": target_id, "decision": "vielleicht"})
            unknown = post({"id": "abcdefabcdef", "decision": "freigegeben"})
            lines_after_bad = status_path.read_text(encoding="utf-8").splitlines()
            checks.append((
                "Ungültige Entscheidung (400) und unbekannte ID (404) schreiben nichts",
                bad[0] == 400 and unknown[0] == 404 and len(lines_after_bad) == n_lines,
            ))
            pst2, _ = post({"id": target_id, "decision": "abgelehnt"})
            lines2 = status_path.read_text(encoding="utf-8").splitlines()
            final_status = next(a for a in le.collect_approval(vault, vl.lint_vault(vault))
                                if a["id"] == target_id)["status"]
            checks.append((
                "Entscheidung änderbar: letzte Statuszeile gewinnt (abgelehnt)",
                pst2 == 200 and len(lines2) == n_lines + 1
                and lines2[-1].split("\t")[2] == "abgelehnt" and final_status == "abgelehnt",
            ))
        finally:
            server.shutdown()
            server.server_close()
            thread.join(timeout=5)

    for label, ok in checks:
        print(("[PASS] " if ok else "[FAIL] ") + label)
    passed = sum(1 for _, ok in checks if ok)
    print(f"ERGEBNIS: {'Gate Phase 6b bestanden' if passed == len(checks) else 'FEHLGESCHLAGEN'} "
          f"({passed}/{len(checks)})")
    return 0 if passed == len(checks) else 1


if __name__ == "__main__":
    raise SystemExit(main())
