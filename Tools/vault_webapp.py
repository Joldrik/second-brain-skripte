#!/usr/bin/env python3
"""Local-only web app for the Second Brain (Phase 6b).

Binds only to 127.0.0.1, uses Python stdlib only, serves a self-contained HTML
page (no external scripts, fonts or requests) and reads the generated files
(Index.md, Kennzahlen.md, Protokoll.md, Leitstand.md, Lint-Bericht.md) as well as
single notes for reading (``/notiz``, excluded areas stay hidden).
The only write action is recording an approval-queue decision in
``Tools/freigaben_status.tsv`` (append-only status file). It never edits
knowledge notes, never deletes anything and never sends anything externally.

Usage:
    python Tools/vault_webapp.py                 # http://127.0.0.1:8765/
    python Tools/vault_webapp.py --port 8765
    python Tools/vault_webapp_test.py            # gate test in temp vault
"""
from __future__ import annotations

import argparse
import html
import re
import sys
import time
from datetime import datetime
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from urllib.parse import parse_qs, urlparse

sys.stdout.reconfigure(encoding="utf-8", errors="replace")
sys.path.insert(0, str(Path(__file__).resolve().parent))
import vault_ansichten as va  # noqa: E402
import vault_details as vd  # noqa: E402
import vault_leitstand as le  # noqa: E402

DATE_RE = re.compile(r"^\d{4}-\d{2}-\d{2}$")
ID_RE = re.compile(r"^[0-9a-f]{12}$")


def esc(value: str) -> str:
    return html.escape(str(value), quote=True)


def parse_table(lines: list[str]) -> list[list[str]]:
    rows: list[list[str]] = []
    for line in lines:
        s = line.strip()
        if not s.startswith("|"):
            continue
        if s.startswith("|---") or s.startswith("| ---"):
            continue
        cells = [c.strip().replace("\\|", "|")
                 for c in re.split(r"(?<!\\)\|", s.strip("|"))]
        rows.append(cells)
    return rows


def section_lines(text: str, heading: str) -> list[str]:
    out: list[str] = []
    active = False
    for line in text.splitlines():
        if line.startswith("## "):
            if active:
                break
            active = line.strip() == heading
            continue
        if active:
            out.append(line)
    return out


def read_index(vault: Path) -> dict:
    p = vault / "Index.md"
    data = {"exists": p.is_file(), "total": "", "version": "", "overview": []}
    if not p.is_file():
        return data
    text = p.read_text(encoding="utf-8", errors="replace")
    m = re.search(r"Erzeugt aus \*\*(\d+)\*\*.*?Version `([^`]+)`", text)
    if m:
        data["total"], data["version"] = m.group(1), m.group(2)
    rows = parse_table(section_lines(text, "## Übersicht"))
    if rows:
        data["overview"] = rows[1:]
    return data


def read_kennzahlen(vault: Path) -> dict:
    p = vault / "Kennzahlen.md"
    data = {"exists": p.is_file(), "headers": [], "values": {}, "date": ""}
    if not p.is_file():
        return data
    lines = p.read_text(encoding="utf-8", errors="replace").splitlines()
    header = next((l for l in lines if l.strip().startswith("| Datum ")), None)
    if not header:
        return data
    headers = [c.strip() for c in parse_table([header])[0]]
    data["headers"] = headers
    last: list[str] = []
    for line in lines:
        rows = parse_table([line])
        if rows and DATE_RE.match(rows[0][0]):
            last = rows[0]
    if last:
        data["date"] = last[0]
        data["values"] = {h: (last[i] if i < len(last) else "") for i, h in enumerate(headers)}
    return data


def read_protokoll(vault: Path) -> dict:
    p = vault / "Protokoll.md"
    data = {"exists": p.is_file(), "rows": [], "total": 0}
    if not p.is_file():
        return data
    rows = parse_table(p.read_text(encoding="utf-8", errors="replace").splitlines())
    rows = [r for r in rows if r and r[0] not in {"Datum"}]
    data["total"] = len(rows)
    data["rows"] = list(reversed(rows[-10:]))
    return data


def read_leitstand(vault: Path) -> dict:
    p = vault / "Leitstand.md"
    data = {"exists": p.is_file(), "top3": [], "approvals": []}
    if not p.is_file():
        return data
    text = p.read_text(encoding="utf-8", errors="replace")
    for row in parse_table(section_lines(text, "## Heute")):
        if len(row) >= 5 and row[0] in {"1", "2", "3"}:
            data["top3"].append({"rank": row[0], "title": row[1], "next": row[2],
                                 "sources": row[3], "status": row[4]})
    decisions = le.read_approval_decisions(vault)
    for row in parse_table(section_lines(text, "## Freigaben nötig")):
        if len(row) < 4 or row[0] in {"Was"}:
            continue
        what, why, files, status = row[0], row[1], row[2], row[3]
        item_id = le.approval_id(what, files)
        if item_id in decisions:
            status = decisions[item_id]
        data["approvals"].append({"id": item_id, "what": what, "why": why,
                                  "files": files, "status": status})
    return data


def collect_data(vault: Path) -> dict:
    return {
        "index": read_index(vault),
        "kennzahlen": read_kennzahlen(vault),
        "protokoll": read_protokoll(vault),
        "leitstand": read_leitstand(vault),
    }


CSS = """
:root{color-scheme:light dark;--bg:#f4f6f8;--card:#fff;--ink:#17242e;--muted:#4d5f6c;--line:#cfd8de;--rand:#71838f;
--accent:#175d8d;--kopf:#16324a;--ok:#17653a;--okbg:#daf1e3;--warn:#7a4b00;--warnbg:#fff0c9;--bad:#98211f;--badbg:#fadfdd;--chip:#e6ecf0}
@media(prefers-color-scheme:dark){:root{--bg:#0f1a22;--card:#172630;--ink:#edf3f7;--muted:#b0c1cd;--line:#304553;--rand:#8198a6;
--accent:#7cc4f2;--kopf:#0a141b;--ok:#8fe0ae;--okbg:#173d29;--warn:#ffd67d;--warnbg:#463508;--bad:#ffaaa3;--badbg:#4d1d1b;--chip:#263a47}}
*{box-sizing:border-box}html{scroll-padding-top:1rem}
body{margin:0;font:1rem/1.6 "Segoe UI",system-ui,sans-serif;background:var(--bg);color:var(--ink);overflow-wrap:break-word}
a{color:var(--accent);text-underline-offset:.16em}:focus-visible{outline:3px solid var(--accent);outline-offset:2px;border-radius:3px}
h1,h2,h3,h4,h5,h6{line-height:1.25;margin:1.6em 0 .5em}h1{font-size:1.9rem;margin-top:0}h2{font-size:1.4rem}h3{font-size:1.12rem}h4,h5,h6{font-size:1rem}
p,ul,ol,dl,pre,blockquote{margin:0 0 .9rem}ul,ol{padding-left:1.4rem}li{margin-bottom:.3rem}
code{font-family:"Cascadia Mono",Consolas,monospace;font-size:.92em;overflow-wrap:anywhere}
pre{background:var(--chip);padding:.8rem 1rem;border-radius:6px;white-space:pre-wrap;overflow-wrap:anywhere}
.sprung{position:absolute;left:1rem;top:-5rem;background:var(--card);padding:.6rem 1rem;z-index:2}.sprung:focus{top:0}
header{background:var(--kopf);color:#fff}header div{max-width:84rem;margin:0 auto;padding:.4rem 1.5rem;display:flex;flex-wrap:wrap;align-items:center;gap:0 2rem}
header a{color:#fff;text-decoration:none;display:inline-flex;align-items:center;min-height:2.75rem;border-block:3px solid transparent}
header .marke{font-size:1.15rem;font-weight:700}header nav{display:flex;flex-wrap:wrap;gap:0 1.5rem}
header nav a:hover{border-bottom-color:#8ba5b7}header nav a[aria-current]{border-bottom-color:#7cc4f2;font-weight:600}
header :focus-visible{outline-color:#7cc4f2}
main{max-width:84rem;margin:0 auto;padding:1.75rem 1.5rem 3rem}main:focus{outline:none}
footer{max-width:84rem;margin:0 auto;padding:1rem 1.5rem 2rem;color:var(--muted);font-size:.9rem}
.muted{color:var(--muted);font-size:.94rem}
.titelzeile{display:flex;flex-wrap:wrap;align-items:baseline;justify-content:space-between;gap:0 2rem}.titelzeile h1{margin-bottom:.4rem}
.hinweis{background:var(--okbg);color:var(--ok);padding:.7rem 1rem;border-radius:6px;font-weight:600}.hinweis.schlecht{background:var(--badbg);color:var(--bad)}
.kacheln{list-style:none;padding:0;display:grid;grid-template-columns:repeat(auto-fit,minmax(10.5rem,1fr));gap:.75rem;margin:.5rem 0 2rem}.kacheln li{margin:0}
.kachel{display:block;height:100%;background:var(--card);border:1px solid var(--line);border-radius:8px;padding:.8rem 1rem;color:var(--ink);text-decoration:none}
.kachel:hover{border-color:var(--accent)}.kachel b{display:block;font-size:1.8rem;line-height:1.2;font-variant-numeric:tabular-nums}
.kachel.achtung{background:var(--warnbg);color:var(--warn);border-color:currentColor}.kachel.schlecht{background:var(--badbg);color:var(--bad);border-color:currentColor}
.spalten{display:grid;grid-template-columns:12rem minmax(0,1fr);gap:0 3rem}.inhalt{position:sticky;top:1rem;align-self:start}
.inhalt ul{list-style:none;padding:0}.inhalt li{margin:0}.inhalt a{display:block;padding:.45rem 0;color:var(--muted);text-decoration:none}.inhalt a:hover{color:var(--ink);text-decoration:underline}
section{margin-bottom:2.75rem}section>h2{margin-top:0;padding-bottom:.4rem;border-bottom:1px solid var(--line)}
.heute{list-style:none;counter-reset:n;padding:0}.heute>li{counter-increment:n;position:relative;padding:.4rem 0 1rem 2.75rem;border-bottom:1px solid var(--line);margin-bottom:.8rem}
.heute>li:last-child{border:0}.heute>li::before{content:counter(n);position:absolute;left:0;top:.2rem;font-size:1.6rem;font-weight:600;line-height:1.3;color:var(--accent)}
.heute h3{margin:0 0 .3rem}.schritt{max-width:48rem;margin-bottom:.5rem}.heute .muted{margin:0}
.freigaben{list-style:none;padding:0}.freigabe{background:var(--card);border:1px solid var(--line);border-radius:8px;padding:1.1rem 1.25rem;margin-bottom:1rem}.freigabe h3{margin:0 0 .5rem}
.fakten>div{display:grid;grid-template-columns:8.5rem minmax(0,1fr);gap:0 1rem;padding:.3rem 0}.fakten dt{color:var(--muted)}.fakten dd{margin:0}
details{margin:0 0 1rem}summary{cursor:pointer;font-weight:600;padding:.5rem 0;color:var(--accent)}details[open]>summary{margin-bottom:.4rem}
.vergleich{display:grid;grid-template-columns:repeat(auto-fit,minmax(min(100%,22rem),1fr));gap:1rem}
.vorschau{border:1px solid var(--line);border-radius:6px;padding:1rem;background:var(--bg);min-width:0}.vorschau h4,.vorschau h5,.vorschau h6{margin:1rem 0 .4rem}
.entscheiden{display:flex;flex-wrap:wrap;gap:.6rem;margin-top:.5rem}
button{font:inherit;font-weight:600;line-height:1.2;min-height:2.75rem;padding:.5rem 1.1rem;border:2px solid var(--rand);border-radius:6px;background:var(--card);color:var(--ink);cursor:pointer}
button:hover{background:var(--chip)}button.ok{border-color:var(--ok);color:var(--ok)}button.bad{border-color:var(--bad);color:var(--bad)}
.chip{display:inline-block;padding:.1rem .6rem;border-radius:6px;background:var(--chip);color:var(--ink);font-size:.9rem;font-weight:600;white-space:nowrap}
.chip.open{background:var(--warnbg);color:var(--warn)}.chip.ok{background:var(--okbg);color:var(--ok)}.chip.bad{background:var(--badbg);color:var(--bad)}
.wrap{overflow-x:auto;margin-bottom:1rem}table{border-collapse:collapse;width:100%;font-size:.97rem}
th,td{padding:.55rem .9rem .55rem 0;border-bottom:1px solid var(--line);vertical-align:top;text-align:left}th{font-weight:600}tr:first-child>th[scope=col]{border-bottom:2px solid var(--rand)}
.zeit,.zahl{white-space:nowrap;font-variant-numeric:tabular-nums}.zahl{text-align:right;color:var(--muted);padding-right:1.4rem}.zahl.neu{color:var(--ink);font-weight:700}.zahlen th[scope=row]{white-space:nowrap}
.fehlt{color:var(--bad);text-decoration:underline dotted}.haken{list-style:none}.box{display:inline-block;font-size:.85rem;font-weight:600;padding:0 .45rem;border-radius:4px;background:var(--warnbg);color:var(--warn)}.box.an{background:var(--okbg);color:var(--ok)}
.notiz{max-width:52rem}.notiz .fakten{border-block:1px solid var(--line);padding:.5rem 0;margin-bottom:1.5rem}.zusatz{max-width:52rem;margin-top:2.5rem}
blockquote{border-left:4px solid var(--rand);padding-left:1rem;margin-left:0}
input[type=search],select{font:inherit;min-height:2.75rem;padding:.4rem .75rem;border:2px solid var(--rand);border-radius:6px;background:var(--card);color:var(--ink);max-width:100%}
.suche input[type=search]{width:min(38rem,100%)}.suche div{margin:.6rem 0 1.2rem;display:flex;flex-wrap:wrap;gap:.3rem 1.5rem}
.filter{display:flex;flex-wrap:wrap;gap:1rem;align-items:end;margin-bottom:1rem}.filter label{display:block;font-weight:600;margin-bottom:.2rem}
.card{background:var(--card);border:1px solid var(--line);border-radius:8px;padding:1rem 1.25rem;margin:0 0 .9rem}.card p{margin:.4rem 0}
.graph{--ink:#17242e;background:#fff;border:1px solid var(--line);border-radius:8px;margin-bottom:1rem;overflow-x:auto}.graph svg{display:block;width:100%;min-width:52rem;height:auto}
.graph line{stroke:#b9c4cd}.graph text{font-size:13px;fill:var(--ink)}.graph text.gross{font-size:17px;text-anchor:middle}
@media(max-width:60rem){.spalten{grid-template-columns:minmax(0,1fr)}.inhalt{position:static;margin-bottom:1.5rem}.inhalt ul{display:flex;flex-wrap:wrap;gap:0 1.25rem}.inhalt a{min-height:2.75rem;color:var(--accent)}}
@media(max-width:36rem){main,header div,footer{padding-inline:1rem}.fakten>div{grid-template-columns:1fr}.heute>li{padding-left:2.1rem}
.kacheln{grid-template-columns:1fr 1fr}.zahlen,.protokoll{min-width:46rem}}
"""


NAV = (("/", "Leitstand"), ("/suche", "Suche"), ("/graph", "Graph"), ("/protokoll", "Protokoll"))


def page(title: str, body: str, active: str = "") -> str:
    nav = "".join(f"<a href='{h}'{' aria-current=' + chr(39) + 'page' + chr(39) if h == active else ''}>{t}</a>" for h, t in NAV)
    return ("<!DOCTYPE html><html lang='de'><head><meta charset='utf-8'>"
            "<meta name='viewport' content='width=device-width,initial-scale=1'>"
            f"<title>Second Brain – {esc(title)}</title><style>{CSS}</style></head><body>"
            "<a class='sprung' href='#inhalt'>Zum Inhalt springen</a>"
            f"<header><div><a class='marke' href='/'>Second Brain</a><nav aria-label='Hauptmenü'>{nav}</nav></div></header>"
            f"<main id='inhalt' tabindex='-1'>{body}</main>"
            "<footer>Läuft nur auf diesem Rechner (127.0.0.1). Gespeichert werden nur deine Entscheidungen in "
            "<code>Tools/freigaben_status.tsv</code>. Kein JavaScript, nichts wird gesendet.</footer></body></html>")


def render_html(data: dict, vault: Path, saved: str = "") -> str:
    return page("Leitstand", vd.control_page(vault, data, saved), "/")


class VaultHandler(BaseHTTPRequestHandler):
    server_version = "VaultWebApp/1.0"

    def log_message(self, fmt: str, *args) -> None:
        # keep console quiet; errors still go to stderr via handle_error
        return

    @property
    def vault(self) -> Path:
        return self.server.vault  # type: ignore[attr-defined]

    def _send(self, code: int, body: str, content_type: str = "text/html; charset=utf-8",
              extra_headers: dict[str, str] | None = None) -> None:
        raw = body.encode("utf-8")
        self.send_response(code)
        self.send_header("Content-Type", content_type)
        self.send_header("Content-Length", str(len(raw)))
        self.send_header("Cache-Control", "no-store")
        self.send_header("X-Content-Type-Options", "nosniff")
        self.send_header("Referrer-Policy", "same-origin")  # keeps a real Origin on own forms
        self.send_header("Content-Security-Policy",
                         "default-src 'none'; style-src 'unsafe-inline'; "
                         "form-action 'self'; base-uri 'none'; frame-ancestors 'none'")
        for k, v in (extra_headers or {}).items():
            self.send_header(k, v)
        self.end_headers()
        self.wfile.write(raw)

    def _host_ok(self) -> bool:
        host = (self.headers.get("Host") or "").split(":")[0].strip().casefold()
        return host in {"127.0.0.1", "localhost"}

    def _own_form(self) -> bool:
        """Reject decisions that another website submits through the browser."""
        origin, site = self.headers.get("Origin"), self.headers.get("Sec-Fetch-Site")
        return (origin is None or origin == f"http://{self.headers.get('Host')}") and site in {None, "same-origin"}

    def do_GET(self) -> None:
        if not self._host_ok():
            self._send(403, "Forbidden")
            return
        path = urlparse(self.path).path
        query = {k: v[0] for k, v in parse_qs(urlparse(self.path).query).items()}
        if path == "/suche":
            self._send(200, page("Suche", va.search_page(self.vault, query.get("q", ""), query.get("art", "wort")), "/suche"))
            return
        if path == "/graph":
            self._send(200, page("Graph", va.graph_page(self.vault, query.get("ansicht", "netz"), query.get("n", "")), "/graph"))
            return
        if path == "/protokoll":
            self._send(200, page("Protokoll", vd.log_page(self.vault, query.get("job", ""), query.get("text", "")), "/protokoll"))
            return
        if path == "/notiz":
            code, title, body = vd.note_page(self.vault, query.get("n", ""))
            self._send(code, page(title, body))
            return
        if path not in {"/", "/index.html"}:
            self._send(404, page("Nicht gefunden", "<h1>Seite nicht gefunden</h1><p><a href='/'>Zum Leitstand</a></p>"))
            return
        data = collect_data(self.vault)
        self._send(200, render_html(data, self.vault, query.get("gespeichert", "")))

    def do_POST(self) -> None:
        if not self._host_ok() or not self._own_form():
            self._send(403, "Forbidden")
            return
        path = urlparse(self.path).path
        if path != "/decide":
            self._send(404, "Not found")
            return
        try:
            length = int(self.headers.get("Content-Length") or "0")
        except ValueError:
            length = -1
        if length <= 0 or length > 8192:
            self._send(400, "Ungültige Anfrage")
            return
        raw = self.rfile.read(length).decode("utf-8", errors="replace")
        params = parse_qs(raw)
        item_id = (params.get("id") or [""])[0].strip()
        decision = (params.get("decision") or [""])[0].strip()
        if not ID_RE.fullmatch(item_id) or decision not in le.APPROVAL_DECISIONS:
            self._send(400, "Ungültige Entscheidung oder ID")
            return
        data = collect_data(self.vault)
        match = next((a for a in data["leitstand"]["approvals"] if a["id"] == item_id), None)
        if match is None:
            self._send(404, "Eintrag nicht in der Freigaben-Queue")
            return
        status_path = self.vault / le.APPROVAL_STATUS_FILE
        status_path.parent.mkdir(parents=True, exist_ok=True)
        what = match["what"].replace("\t", " ").replace("\n", " ")
        files = match["files"].replace("\t", " ").replace("\n", " ")
        line = (f"{datetime.now().strftime('%Y-%m-%d %H:%M:%S')}\t{item_id}\t"
                f"{decision}\t{what}\t{files}\n")
        with status_path.open("a", encoding="utf-8", newline="\n") as f:
            f.write(line)
        self.send_response(303)
        self.send_header("Location", f"/?gespeichert={decision}#freigaben")
        self.send_header("Content-Length", "0")
        self.end_headers()


def make_server(vault: Path, port: int = 8765) -> ThreadingHTTPServer:
    vault = vault.resolve()
    server = ThreadingHTTPServer(("127.0.0.1", port), VaultHandler)
    server.vault = vault  # type: ignore[attr-defined]
    return server


def main() -> int:
    ap = argparse.ArgumentParser(description="Lokale Second-Brain Web-App (nur 127.0.0.1)")
    ap.add_argument("--vault")
    ap.add_argument("--port", type=int, default=8765)
    args = ap.parse_args()
    vault = (Path(args.vault) if args.vault
             else Path(__file__).resolve().parent.parent).resolve()
    server = make_server(vault, args.port)
    print(f"Second Brain Web-App: http://127.0.0.1:{args.port}/  (Vault: {vault})")
    print("Nur lokal; beenden mit Strg+C.")
    try:
        server.serve_forever()
    except KeyboardInterrupt:
        print("\nBeendet.")
    finally:
        server.server_close()
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
