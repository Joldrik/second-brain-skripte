#!/usr/bin/env python3
"""Gate test for intake, worker process, graph, watcher, backup, search and graph pages.

Uses temporary vaults only; no internet access.

    python Tools/vault_erweiterung_test.py
"""
from __future__ import annotations

import json
import os
import shutil
import stat
import subprocess
import sys
import tempfile
import threading
import urllib.parse
import urllib.request
import zipfile
from pathlib import Path

sys.stdout.reconfigure(encoding="utf-8", errors="replace")
HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))
import vault_ansichten as va  # noqa: E402
import vault_aufnahme as au  # noqa: E402
import vault_kernel as vk  # noqa: E402
import vault_leitstand as le  # noqa: E402
import vault_module as vm  # noqa: E402
import vault_webapp as wa  # noqa: E402

CHECKS: list[tuple[str, bool]] = []
FM = ("---\ntags: [test]\ncreated: 2026-12-20\nupdated: 2026-12-26\nstatus: aktiv\ntyp: wissen\n"
      "source: Quellen/raw/artikel/x.md\n---\n\n")
SOURCE = """<html><head><title>Pumpenhandbuch</title><script>var boese = "nicht lesen";</script></head><body>
<h1>Pumpenhandbuch</h1>
<p>Die Umwälzpumpe im Heizkreis benötigt einen Betriebsdruck von 3 bar für den sicheren Dauerbetrieb.</p>
<p>Der Wartungsintervall der Umwälzpumpe beträgt zwölf Monate und wird im Serviceheft dokumentiert.</p>
<p>Vor jeder Wartung der Umwälzpumpe wird der Heizkreis vollständig vom Stromnetz getrennt.</p></body></html>"""


def ok(label: str, value) -> None:
    CHECKS.append((label, bool(value)))


def write(path: Path, text: str) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(text, encoding="utf-8", newline="\n")


def tool(name: str, *args: str) -> tuple[int, str]:
    r = subprocess.run([sys.executable, "-X", "utf8", str(HERE / name), *args], capture_output=True, text=True,
                       encoding="utf-8", errors="replace")
    return r.returncode, r.stdout + r.stderr


def hashes(vault: Path) -> dict[str, bytes]:
    return {p.relative_to(vault).as_posix(): p.read_bytes() for p in vault.rglob("*") if p.is_file()}


def intake(vault: Path, ext: Path) -> None:
    v = ["--vault", str(vault), "--today", "2026-12-27"]
    src = ext / "Pumpenhandbuch.html"
    write(src, SOURCE)
    before = hashes(vault)
    rc, out = tool("vault_aufnahme.py", "neu", *v, "--quelle", str(src), "--klasse", "freigegeben")
    ok("Aufnahme: Dry-run schreibt nichts", rc == 0 and "DRY-RUN" in out and hashes(vault) == before)
    secret = ext / "geheim.html"
    write(secret, "<p>Zugang fuer den Test</p><p>pass<b></b>word: abcd1234efgh</p>")
    rc, out = tool("vault_aufnahme.py", "neu", *v, "--quelle", str(secret), "--klasse", "freigegeben", "--write")
    ok("Aufnahme: Geheimnis im gelesenen Text blockiert, Wert nicht ausgegeben",
       rc == 1 and "DATENSCHUTZ" in out and "abcd1234" not in out and hashes(vault) == before)
    rc, out = tool("vault_aufnahme.py", "neu", *v, "--quelle", "https://example.com/", "--klasse", "freigegeben")
    ok("Aufnahme: Web-Abruf ist ohne Freischaltung aus", rc == 1 and "ausgeschaltet" in out)
    rc, out = tool("vault_aufnahme.py", "neu", *v, "--quelle", str(src), "--klasse", "freigegeben",
                   "--herausgeber", "Testverlag", "--vertrauen", "B", "--stand", "2026-11-20", "--write")
    draft = vault / "Ergebnisse" / "Ingest-Pumpenhandbuch.md"
    text = draft.read_text(encoding="utf-8") if draft.is_file() else ""
    raw = vault / "Quellen/raw/artikel/Pumpenhandbuch.html"
    ok("Aufnahme: Original unverändert, Vorschläge mit geprüftem Zitat im Entwurf",
       rc == 0 and raw.read_bytes() == src.read_bytes() and text.count("Zitat gefunden") == 3 and "boese" not in text)
    ok("Abgleich: abweichende Zahl wird als möglicher Widerspruch gemeldet",
       "| Widerspruch möglich | [[Wissen/Heizung]]" in text and "Entscheidung eintragen (möglicher Widerspruch zu [[Wissen/Heizung]]" in text
       and "- keiner bekannt" not in text)
    rel = "Ergebnisse/Ingest-Pumpenhandbuch.md"
    bad = text.replace('Zitat: "Der Wartungsintervall', 'Zitat: "Der frei erfundene Wartungsintervall')
    write(draft, bad)
    rc, out = tool("vault_aufnahme.py", "pruefen", *v, "--entwurf", rel)
    ok("Zitatprüfung: verändertes Zitat fällt auf", "nicht im Original gefunden" in out)
    write(draft, bad.replace("- [ ] D", "- [x] D"))
    page = vault / "Quellen" / "Pumpenhandbuch.md"
    rc, out = tool("vault_aufnahme.py", "uebernehmen", *v, "--entwurf", rel, "--write")
    ok("Regel: ohne Freigabe, mit falschem Zitat und offenem Widerspruch keine Quellenseite",
       rc == 1 and "nicht freigegeben" in out and "steht nicht im Original" in out and "möglicher Widerspruch" in out and not page.exists())
    good = text.replace("- [ ] D", "- [x] D").replace("- [ ] V", "- [x] V")
    nr = next(i for i, c in enumerate(au.parse_claims(good), 1) if "3 bar" in c["aussage"])
    write(draft, good.replace(f"- [ ] Aussage {nr}: Entscheidung eintragen", f"- [x] Aussage {nr}: Handbuch gilt, Notiz wird geprüft"))
    with (vault / le.APPROVAL_STATUS_FILE).open("a", encoding="utf-8") as f:
        f.write(f"2026-12-27 10:00:00\t{le.approval_id(f'Ingest-Batch: `{rel}`', f'`{rel}`')}\tfreigegeben\tx\ty\n")
    satz = au.parse_claims(good)[nr - 1]["aussage"]
    approved = draft.read_text(encoding="utf-8")
    write(draft, approved.replace(f"- [x] {satz}", f"- [x] {satz.replace('3 bar', '3,5 bar')}"))
    rc, out = tool("vault_aufnahme.py", "uebernehmen", *v, "--entwurf", rel, "--write")
    ok("Zitatprüfung: Zahl, die nicht im Zitat steht, hält an", rc == 1 and "Zahl 3.5 steht nicht im Zitat" in out and not page.exists())
    write(draft, approved)
    ok("Zahlen: Schreibweise egal, Zahlwort zählt nicht", au.numbers("10.000 und 98,7") == au.numbers("10,000 and 98.7") == au.numbers("10'000 / 98.7")
       and au.numbers("5 Zeilen") - au.numbers("five rows") == {"5"})
    ok("Vernetzung: berührte Notiz als Wiki-Zeile vorgeschlagen, nicht angekreuzt", f"- [ ] [[Wissen/Heizung]]: {satz}" in approved)
    note = (vault / "Wissen/Heizung.md").read_bytes()
    write(draft, approved.replace(f"- [ ] [[Wissen/Heizung]]: {satz}", f"- [x] [[../extern/Boese]]: {satz}"))
    write(ext / "Boese.md", "x")
    rc, out = tool("vault_aufnahme.py", "uebernehmen", *v, "--entwurf", rel, "--write")
    ok("Wiki-Zeile: Ziel außerhalb von Wissen/Projekte wird abgelehnt", rc == 1 and not page.exists() and (ext / "Boese.md").read_text() == "x")
    write(vault / "Wissen/Haus.md", (vault / "Wissen/Haus.md").read_text(encoding="utf-8"))
    haus = (vault / "Wissen/Haus.md").read_bytes()
    (vault / "Wissen/Haus.md").write_bytes(haus.replace(b"\n", b"\r\n"))
    write(draft, approved.replace(f"- [ ] [[Wissen/Heizung]]: {satz}", f"- [ ] [[Wissen/Heizung]]: {satz}\n- [x] [[Wissen/Haus]]: {satz}"))
    tool("vault_aufnahme.py", "pruefen", *v, "--entwurf", rel, "--write")
    ok("Wiki-Zeile: Haken bleibt bei erneuter Prüfung erhalten", f"- [x] [[Wissen/Haus]]: {satz}" in draft.read_text(encoding="utf-8"))
    rc, out = tool("vault_aufnahme.py", "uebernehmen", *v, "--entwurf", rel, "--write")
    body = page.read_text(encoding="utf-8") if page.exists() else ""
    ok("Schreiben: nach Freigabe Quellenseite mit Zitaten; Wissensnotiz unberührt",
       rc == 0 and body.count("Zitat: „") == 3 and "SHA-256" in body and (vault / "Wissen/Heizung.md").read_bytes() == note)
    after = (vault / "Wissen/Haus.md").read_bytes()
    ok("Wiki-Zeile: nur angehängt, vorhandener Text und Zeilenenden bleiben",
       after.startswith(haus.replace(b"\n", b"\r\n").rstrip()) and after.count(b"[[Pumpenhandbuch]]") == 1 and after.count(b"\n") == after.count(b"\r\n"))
    ok("Herkunft: Herausgeber, Vertrauensklasse und Stand auf der Quellenseite", "herausgeber: Testverlag\nvertrauen: B\nstand: 2026-11-20" in body)
    ok("Original: schreibgeschützt und unverändert", not os.access(raw, os.W_OK) and tool("vault_aufnahme.py", "originale", *v)[0] == 0)
    raw.chmod(stat.S_IWRITE)
    raw.write_text("anders", encoding="utf-8")
    ok("Original: Veränderung fällt auf", tool("vault_aufnahme.py", "originale", *v)[0] == 1)
    raw.write_bytes(src.read_bytes())
    old = page.read_bytes() if page.exists() else b""
    rc, _ = tool("vault_aufnahme.py", "uebernehmen", *v, "--entwurf", rel, "--write")
    ok("Schreiben: vorhandene Quellenseite wird nie überschrieben", rc == 1 and page.read_bytes() == old)
    (vault / au.DB_NAME).unlink()
    rc, out = tool("vault_aufnahme.py", "datenbank", *v)
    ok("Datenbank: vollständig aus dem Vault neu aufgebaut", rc == 0 and "1 Quelle" in out and (vault / au.DB_NAME).is_file())


def faults(root: Path) -> None:
    v = root / "stoerung"
    (v / "Tools").mkdir(parents=True)
    counts = [vm.record(v, "abruf", good) for good in (False, False, True, False, False, False)]
    ok("Störung: erst nach drei Fehlern in Folge, Zurücksetzen hilft", counts == [1, 2, 0, 1, 2, 3] and vm.disturbed(v, "abruf")
       and tool("vault_module.py", "zuruecksetzen", "--modul", "abruf", "--vault", str(v))[0] == 0 and not vm.disturbed(v, "abruf"))
    write(v / "Tools/vertrauen.json", '{"beispiel.de": {"herausgeber": "Beispiel", "klasse": "A"}}')
    ok("Vertrauensliste: nur echte Domain und Unterdomains",
       vm.trust(v, "www.beispiel.de") == ("Beispiel", "A") and vm.trust(v, "docs.beispiel.de")[1] == "A" and vm.trust(v, "boesebeispiel.de")[1] == "offen")
    ok("Stand der Quelle: aus Meta-Angaben oder leer",
       vk.source_date('<meta property="article:published_time" content="2026-11-04T10:00">') == "2026-11-04"
       and vk.source_date('{"datePublished":"2026-11-05"}') == "2026-11-05" and vk.source_date("<p>2026-01-01</p>") == "")


def worker(ext: Path) -> None:
    ok("Abruf: lokale Dateien und eigenes Netz gesperrt",
       all("fehler" in vk.run("abruf", u, str(ext)) for u in
           ("file:///C:/Windows/win.ini", "http://127.0.0.1:8765/", "http://192.168.2.1/", "http://a:b@example.com/", "http://[::1]/")))
    os.environ["VAULT_TEST_SECRET"] = "geheim"
    probe = ext / "probe.txt"
    write(probe, "Ein kurzer Text für den Arbeitsprozess.")
    ok("Arbeitsprozess: liest Text, Fehler kommen als Meldung zurück",
       vk.run("text", str(probe)).get("seiten") == ["Ein kurzer Text für den Arbeitsprozess."]
       and "fehler" in vk.run("text", str(ext / "fehlt.pdf")))
    ok("Arbeitsprozess: Zeitlimit greift", "Zeitlimit" in vk.run("text", str(probe), timeout=0.001).get("fehler", ""))
    try:
        import pymupdf
    except ModuleNotFoundError:
        print("[INFO] pymupdf fehlt: PDF-Prüfung übersprungen")
        return
    doc = pymupdf.open()
    for t in ("Erste Seite ohne Treffer.", "Der Prüfwert im Protokoll beträgt genau 42 Einheiten."):
        doc.new_page().insert_text((72, 72), t)
    long_text = "Die Umwälzpumpe im langen Heizkreis benötigt einen Betriebsdruck von 3 bar für den sicheren Dauerbetrieb im ganzen Haus."
    doc.new_page().insert_textbox(pymupdf.Rect(72, 72, 400, 200), long_text)
    doc.save(ext / "zwei.pdf")
    pages = vk.run("text", str(ext / "zwei.pdf")).get("seiten", [])
    ok("PDF: Text wird gelesen und das Zitat der Seite 2 zugeordnet",
       au.find_quote("Der Prüfwert im Protokoll beträgt genau 42 Einheiten.", pages) == "Seite 2")
    ok("PDF: umgebrochene Zeilen ergeben wieder ganze Sätze", (long_text, "Seite 3") in au.proposals(pages))


def derived(vault: Path, root: Path) -> None:
    v = ["--vault", str(vault)]
    tool("vault_graph.py", *v, "--write")
    g = json.loads((vault / "Tools/graph.json").read_text(encoding="utf-8"))
    ok("Graph: Verbindungen stimmen, zweiter Lauf ändert nichts",
       ["Wissen/Heizung.md", "Wissen/Haus.md"] in g["kanten"] and "KEINE ÄNDERUNG" in tool("vault_graph.py", *v, "--write")[1])
    _, out = tool("vault_waechter.py", *v, "--ruhe", "0")
    ok("Dateiwächter: ohne Freischaltung aus", "ausgeschaltet" in out)
    write(vault / "Tools/module.json", '{"graph": true, "waechter": true, "sicherung": true}')
    first = tool("vault_waechter.py", *v, "--ruhe", "0")[1]
    second = tool("vault_waechter.py", *v, "--ruhe", "0")[1]
    write(vault / "Wissen/Neu.md", FM + "# Neue Notiz\n\nVerweis auf [[Haus]].\n")
    waiting = tool("vault_waechter.py", *v, "--ruhe", "600")[1]
    third = tool("vault_waechter.py", *v, "--ruhe", "0")[1]
    ok("Dateiwächter: erkennt Änderungen, wartet beim Schreiben, bleibt sonst still",
       "Index: aktualisiert" in first and "KEINE ÄNDERUNG" in second and "läuft noch" in waiting
       and "Wissen/Neu.md" in third and "Wissen/Neu.md" in (vault / "Index.md").read_text(encoding="utf-8")
       and "Wissen/Neu.md" in (vault / "Tools/graph.json").read_text(encoding="utf-8"))
    pythonw = Path(sys.executable).with_name("pythonw.exe")
    if pythonw.is_file():
        write(vault / "Wissen/Leise.md", FM + "# Leise\n\nVerweis auf [[Haus]].\n")
        r = subprocess.run([str(pythonw), "-X", "utf8", str(HERE / "vault_waechter.py"), *v, "--ruhe", "0"],
                           creationflags=0x00000008, timeout=120)  # DETACHED_PROCESS, like the task
        ok("Dateiwächter: läuft auch ohne Konsole (pythonw)",
           r.returncode == 0 and "Wissen/Leise.md" in (vault / "Index.md").read_text(encoding="utf-8"))
    one = tool("vault_sicherung.py", *v, "--today", "2026-12-27", "--write")[1]
    two = tool("vault_sicherung.py", *v, "--today", "2026-12-28", "--write")[1]
    zips = list((root / f"{vault.name}-Backups").glob("*.zip"))
    with zipfile.ZipFile(zips[0]) as z:
        same = z.read(f"{vault.name}/Wissen/Haus.md") == (vault / "Wissen/Haus.md").read_bytes()
    ok("Sicherung: geprüftes ZIP, ohne Änderung kein zweites", "GESCHRIEBEN" in one and "KEINE ÄNDERUNG" in two and len(zips) == 1 and same)
    fake = root / "qmd.cmd"
    write(fake, "@exit /b 0\r\n")
    rc, out = tool("vault_runner.py", *v, "--job", "nightly", "--today", "2026-12-27", "--qmd-cmd", str(fake))
    ok("Nachtlauf: enthält Graph und Sicherung", rc == 0 and "vault_graph.py" in out and "vault_sicherung.py" in out)


def web(vault: Path) -> None:
    server = wa.make_server(vault, 0)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    base = f"http://127.0.0.1:{server.server_address[1]}"

    def get(path: str, **q: str) -> str:
        with urllib.request.urlopen(f"{base}{path}?{urllib.parse.urlencode(q)}", timeout=60) as r:
            return r.read().decode("utf-8")
    try:
        before = hashes(vault)
        hit = get("/suche", q="Umwälzpumpe Betriebsdruck")
        ok("Web-App: Suche zeigt Stelle, Datei und Quelle", "Wissen/Heizung.md" in hit and "5 bar" in hit and "Quelle:" in hit)
        evil = get("/suche", q='--help "><script>alert(1)</script> & calc')
        ok("Web-App: Sucheingabe wird nur als Text behandelt", "<script" not in evil and "&lt;script" in evil)
        views = [get("/graph", ansicht=k) for k, _ in va.VIEWS]
        ok("Web-App: vier Graph-Ansichten ohne JavaScript und externe Adressen",
           all("<script" not in x and "http://" not in x and "https://" not in x for x in views)
           and all("<svg" in x for x in views[:3]) and "Einsam" in views[3])
        ok("Web-App: Suche und Graph ändern keine Datei", hashes(vault) == before)
        rows = [{"file": "qmd://vault/Wissen/Fremd.md", "line": 1, "score": 1}, {"file": "qmd://vault/../x.md", "line": 1, "score": 1},
                {"file": "qmd://vault/Wissen/Haus.md", "line": 1, "score": .5}]
        stub = vault.parent / "stub.py"
        write(stub, f"print({json.dumps(rows)!r})")
        orig = va.vm.qmd_command
        va.vm.qmd_command = lambda: [sys.executable, str(stub)]
        try:
            res = va.qmd_search(vault, "x", "wort", 5)
        finally:
            va.vm.qmd_command = orig
        ok("Web-App: Treffer aus fremdem Suchindex werden verworfen", [r["datei"] for r in res] == ["Wissen/Haus.md"])
    finally:
        server.shutdown()
        server.server_close()


def main() -> int:
    root = Path(tempfile.mkdtemp(prefix="vault_erweiterung_test_"))
    try:
        vault, ext = root / "vault", root / "extern"
        ext.mkdir()
        write(vault / "Wissen/Heizung.md", FM + "# Heizung\n\nDie Umwälzpumpe im Heizkreis benötigt einen Betriebsdruck von 5 bar "
              "für den sicheren Dauerbetrieb.\n\nVerwandt: [[Haus]].\n")
        write(vault / "Wissen/Haus.md", FM + "# Haus\n\nÜbersicht der Technik im Haus mit Link auf [[Heizung]].\n")
        write(vault / "Wissen/Einsam.md", FM + "# Einsam\n\nDiese Notiz hat bewusst keine Verbindung.\n")
        (vault / "Tools").mkdir()
        intake(vault, ext)
        worker(ext)
        faults(root)
        derived(vault, root)
        web(vault)
    finally:
        for p in root.rglob("*"):
            if p.is_file():
                p.chmod(stat.S_IWRITE)
        shutil.rmtree(root, ignore_errors=True)
    for label, good in CHECKS:
        print(("[PASS] " if good else "[FAIL] ") + label)
    n = sum(g for _, g in CHECKS)
    print(f"ERGEBNIS: {'Gate Erweiterung bestanden' if n == len(CHECKS) else 'FEHLGESCHLAGEN'} ({n}/{len(CHECKS)})")
    return 0 if n == len(CHECKS) else 1


if __name__ == "__main__":
    raise SystemExit(main())
