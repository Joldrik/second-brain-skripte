#!/usr/bin/env python3
"""Detail views for the local web app: notes, control page and log (no JavaScript, read-only)."""
from __future__ import annotations

import html
import re
import sys
from collections import Counter
from datetime import datetime
from pathlib import Path
from urllib.parse import quote, urlencode

sys.path.insert(0, str(Path(__file__).resolve().parent))
import vault_index as vi  # noqa: E402
import vault_leitstand as le  # noqa: E402
import vault_module as vm  # noqa: E402

LINT_NAME = "Lint-Bericht.md"
READABLE = {".md", ".diff", ".patch"}
MAX_BYTES = 3_000_000
PREVIEW_LINES = 160
LOG_LIMIT = 300
DAYS = 5
FILE_RE = re.compile(r"`([^`]+?\.(?:md|diff|patch))`")

MEANING = {
    "Notizen gesamt": "Alle Markdown-Dateien ohne ausgeschlossene Bereiche",
    "Aktiv": "Notizen, mit denen du arbeitest (ohne Archiv, Vorlagen, Rohquellen und Entwürfe)",
    "Archiv": "Gespeicherte Chatverläufe",
    "Inbox-Altbestand": "Eingänge, die noch einsortiert werden müssen",
    "Waisen": "Notizen, auf die keine andere Notiz verweist",
    "Waisenquote %": "Anteil der Waisen an den aktiven Notizen",
    "Stubs": "Leere oder sehr kurze Notizen ohne Quelle oder Verweis",
    "Ohne Quelle": "Notizen ohne Angabe, woher der Inhalt stammt",
    "Ohne Quelle %": "Anteil an den nichtleeren aktiven Notizen",
    "Ghost-Ziele": "Verweise auf Seiten, die es nicht gibt",
    "Dubletten": "Paare mit gleichem oder fast gleichem Text",
    "Veraltet": "Angaben, die lange nicht geprüft wurden",
    "Lint-Fehler": "Summe der Befunde, die du klären solltest",
    "Benchmark Q1–Q5": "Testfragen, deren Antwort die Suche unter den ersten drei Treffern findet",
    "Geändert 7d": "In den letzten sieben Tagen geänderte Notizen",
    "Isoliert": "Längere Notizen, die nur von Übersichtsseiten verlinkt sind",
}
HINTS = (
    ("Ingest-Batch", "Eine neue Quelle wartet auf dich. Lies den Entwurf, kreuze richtige Aussagen an und entscheide dann."),
    ("Regel-Diff", "Ein Vorschlag für geänderte Vault-Regeln."),
    ("Entwurf", "Ein Entwurf wartet auf deine Entscheidung."),
    ("Widerspruch", "Zwei Aussagen passen nicht zusammen. Entscheide, welche gilt."),
    ("Ghost-Link", "Ein Verweis führt ins Leere. Oft ist es nur ein Tippfehler."),
    ("Fehlende Seite", "Mehrere Notizen verweisen auf eine Seite, die es noch nicht gibt."),
    ("Waise", "Keine andere Notiz verweist auf diese Seite. So findest du sie später schlecht wieder."),
    ("Stub", "Die Notiz ist leer oder sehr kurz. Ergänze sie oder entscheide, dass sie so bleibt."),
    ("Agent-Pflichtfelder", "In einer vom Agenten erstellten Notiz fehlen Pflichtangaben."),
    ("Exaktes Duplikat", "Mehrere Notizen haben denselben Text."),
    ("Ähnliches Duplikat", "Zwei Notizen haben fast denselben Text. Vergleiche sie: zusammenlegen oder so lassen?"),
    ("Gleicher Titel", "Zwei Notizen haben denselben Titel und lassen sich leicht verwechseln."),
)
STATUS_CLASS = {"freigegeben": "ok", "umgesetzt": "ok", "abgelehnt": "bad", "zurueckgestellt": "park"}
STATUS_TEXT = {"zurueckgestellt": "zurückgestellt"}


def esc(value) -> str:
    return html.escape(str(value), quote=True)


def note_url(rel: str) -> str:
    return "/notiz?" + urlencode({"n": rel}, quote_via=quote)


def note_link(rel: str, label: str | None = None) -> str:
    return f"<a href='{esc(note_url(rel))}'>{esc(label or rel)}</a>"


def chip(status: str) -> str:
    return f"<span class='chip {STATUS_CLASS.get(status, 'open')}'>{esc(STATUS_TEXT.get(status, status))}</span>"


# --- notes --------------------------------------------------------------------
def allowed(vault: Path, rel: str) -> Path | None:
    """Path of a readable note inside the vault, otherwise None."""
    if not rel or "\x00" in rel or len(rel) > 400:
        return None
    root = vault.resolve()
    try:
        p = (root / rel).resolve()
        if not p.is_relative_to(root) or p.suffix.lower() not in READABLE or not p.is_file():
            return None
        inside = p.relative_to(root)
        if vi.is_excluded(inside) and not vi.is_generated(inside):
            return None
        return p if p.stat().st_size <= MAX_BYTES else None
    except (OSError, ValueError):
        return None


def note_names(vault: Path) -> dict[str, str]:
    """Lower-case file name (and path) without suffix -> relative path."""
    names: dict[str, str] = {}
    for p in sorted(vault.rglob("*.md")):
        rel = p.relative_to(vault)
        if vi.is_excluded(rel) and not vi.is_generated(rel):
            continue
        names.setdefault(p.stem.casefold(), rel.as_posix())
        names[rel.as_posix().casefold().removesuffix(".md")] = rel.as_posix()
    return names


def inline(text: str, names: dict[str, str]) -> str:
    keep: list[str] = []

    def hold(markup: str) -> str:
        keep.append(markup)
        return f"\x01{len(keep) - 1}\x01"

    def code(m: re.Match) -> str:
        rel = names.get(m[1].replace("\\", "/").casefold().removesuffix(".md")) if m[1].casefold().endswith(".md") else None
        body = f"<code>{esc(m[1])}</code>"
        return hold(f"<a href='{esc(note_url(rel))}'>{body}</a>" if rel else body)

    def wiki(m: re.Match) -> str:
        target, _, label = m[1].partition("|")
        rel = names.get(target.partition("#")[0].strip().casefold().removesuffix(".md"))
        label = (label or target).strip()
        return hold(note_link(rel, label) if rel else f"<span class='fehlt' title='Seite nicht gefunden'>{esc(label)}</span>")

    def web(url: str, label: str) -> str:
        return hold(f"<a href='{esc(url)}' rel='noopener noreferrer'>{esc(label)}</a>")

    text = text.replace("\x01", "").replace("\\|", "|")
    text = re.sub(r"`([^`]+)`", code, text)
    text = re.sub(r"\[\[([^\]]+)\]\]", wiki, text)
    text = re.sub(r"\[([^\]]+)\]\((https?://[^\s)]+)\)", lambda m: web(m[2], m[1]), text)
    text = re.sub(r"https?://[^\s<>\"'\x01)]+", lambda m: web(m[0], m[0]), text)
    text = re.sub(r"\*\*(.+?)\*\*", r"<strong>\1</strong>", esc(text))
    for _ in range(3):  # a held part may itself contain held parts
        text = re.sub(r"\x01(\d+)\x01", lambda m: keep[int(m[1])], text)
    return text


def cells(line: str) -> list[str]:
    return [c.strip() for c in re.split(r"(?<!\\)\|", line.strip().removeprefix("|").removesuffix("|"))]


def render(lines: list[str], names: dict[str, str], shift: int = 0) -> str:
    """Small Markdown subset; everything is escaped."""
    out: list[str] = []
    para: list[str] = []
    stack: list[tuple[int, str]] = []
    i = 0

    def flush() -> None:
        if para:
            out.append(f"<p>{inline(' '.join(para), names)}</p>")
            para.clear()

    def close(to: int = -1) -> None:
        while stack and stack[-1][0] > to:
            out.append(f"</li></{stack.pop()[1]}>")

    while i < len(lines):
        raw = lines[i].rstrip()
        s = raw.strip()
        i += 1
        if s.startswith(("```", "~~~")):
            flush(); close()  # noqa: E702
            block = []
            while i < len(lines) and not lines[i].strip().startswith(s[:3]):
                block.append(lines[i])
                i += 1
            i += 1
            out.append(f"<pre><code>{esc(chr(10).join(block))}</code></pre>")
        elif not s or s.startswith("<!--"):
            flush()
            nxt = next((x for x in lines[i:] if x.strip()), "")
            if not re.match(r"\s*([-*+]|\d+[.)]) |\s{2,}\S", nxt):
                close()
        elif m := re.match(r"(#{1,6})\s+(.+)", s):
            flush(); close()  # noqa: E702
            level = min(6, len(m[1]) + shift)
            out.append(f"<h{level}>{inline(m[2].rstrip('# '), names)}</h{level}>")
        elif s.startswith("|"):
            flush(); close()  # noqa: E702
            rows = [cells(s)]
            while i < len(lines) and lines[i].strip().startswith("|"):
                rows.append(cells(lines[i]))
                i += 1
            head = len(rows) > 1 and all(re.fullmatch(r":?-+:?", c) for c in rows[1])
            top = "<tr>" + "".join(f"<th scope='col'>{inline(c, names)}</th>" for c in rows[0]) + "</tr>" if head else ""
            body = "".join("<tr>" + "".join(f"<td>{inline(c, names)}</td>" for c in r) + "</tr>" for r in rows[2 if head else 0:])
            label = f"Tabelle {sum(x.startswith('<div class=' + chr(39) + 'wrap') for x in out) + 1}"
            out.append(f"<div class='wrap' tabindex='0' role='group' aria-label='{label}'><table>{top}{body}</table></div>")
        elif m := re.match(r"(\s*)([-*+]|\d+[.)])\s+(.*)", raw):
            flush()
            depth, tag = len(m[1].expandtabs(4)), "ol" if m[2][0].isdigit() else "ul"
            close(depth)
            if stack and stack[-1] == (depth, tag):
                out.append("</li>")
            else:
                if stack and stack[-1][0] == depth:
                    close(depth - 1)
                out.append(f"<{tag}{f' start={chr(39)}{int(m[2][:-1])}{chr(39)}' if tag == 'ol' else ''}>")
                stack.append((depth, tag))
            body = m[3]
            box = re.match(r"\[([ xX])\]\s+(.*)", body)
            if box:
                done = box[1] != " "
                body = box[2]
                out.append(f"<li class='haken'><span class='box{' an' if done else ''}'>{'erledigt' if done else 'offen'}</span> ")
            else:
                out.append("<li>")
            while i < len(lines) and lines[i][:1].isspace() and lines[i].strip() and not re.match(r"\s*([-*+]|\d+[.)])\s|\s*(\||```)", lines[i]):
                body += " " + lines[i].strip()
                i += 1
            out.append(inline(body, names))
        elif re.fullmatch(r"(-{3,}|\*{3,}|_{3,})", s):
            flush(); close()  # noqa: E702
            out.append("<hr>")
        elif s.startswith(">"):
            flush(); close()  # noqa: E702
            block = [s.lstrip("> ")]
            while i < len(lines) and lines[i].strip() and not re.match(r"\s*[#|]", lines[i]):
                block.append(lines[i].strip().lstrip("> "))
                i += 1
            out.append(f"<blockquote><p>{inline(' '.join(block), names)}</p></blockquote>")
        else:
            if stack and not raw[:1].isspace():
                close()
            para.append(s)
    flush()
    close()
    return "".join(out)


def read_note(p: Path) -> tuple[dict, list[str]]:
    fm, body = vi.parse_frontmatter(p.read_text(encoding="utf-8", errors="replace"))
    return fm, body.splitlines()


def content(p: Path, names: dict[str, str], shift: int = 0, limit: int = 0) -> str:
    fm, lines = read_note(p)
    cut = limit and len(lines) > limit
    if p.suffix.lower() != ".md":
        return f"<pre><code>{esc(chr(10).join(lines[:limit] if cut else lines))}</code></pre>"
    text = render(lines[:limit] if cut else lines, names, shift)
    return text + (f"<p class='muted'>Gekürzt: {limit} von {len(lines)} Zeilen.</p>" if cut else "")


def note_page(vault: Path, rel: str) -> tuple[int, str, str]:
    p = allowed(vault, rel)
    if p is None:
        return 404, "Notiz nicht gefunden", ("<h1>Notiz nicht gefunden</h1><p>Die Datei fehlt, ist zu groß oder gehört zu einem "
                                            "ausgeschlossenen Bereich.</p><p><a href='/'>Zum Leitstand</a></p>")
    rel = p.relative_to(vault.resolve()).as_posix()
    names = note_names(vault)
    fm, lines = read_note(p)
    title = vi.build_entry(p, vault.resolve())["title"] if p.suffix.lower() == ".md" else p.name
    first = next((i for i, x in enumerate(lines) if x.strip()), None)
    if first is not None and (m := re.match(r"#\s+(.+)", lines[first])) and m[1].strip(" #") == title:
        lines = lines[first + 1:]
    body = render(lines, names, 0) if p.suffix.lower() == ".md" else f"<pre><code>{esc(chr(10).join(lines))}</code></pre>"
    labels = {"status": "Status", "typ": "Art", "updated": "Geändert", "created": "Angelegt", "last_reviewed": "Zuletzt geprüft",
              "source": "Quelle", "quelle": "Quelle", "tags": "Schlagwörter", "vertrauen": "Vertrauen", "herausgeber": "Herausgeber"}
    facts = "".join(f"<div><dt>{t}</dt><dd>{inline(', '.join(fm[k]) if isinstance(fm[k], list) else str(fm[k]), names)}</dd></div>"
                    for k, t in labels.items() if fm.get(k))
    from vault_ansichten import read_graph  # late: vault_ansichten imports this module
    g = read_graph(vault)
    known = {n["id"]: n["titel"] for n in g["knoten"]}
    back = sorted({a for a, b in g["kanten"] if b == rel and a in known and a != rel})
    links = ("<section class='zusatz'><h2>Verweise auf diese Notiz</h2><ul>" + "".join(f"<li>{note_link(a, known[a])}</li>" for a in back[:40])
             + "</ul>" + (f"<p class='muted'>und {len(back) - 40} weitere</p>" if len(back) > 40 else "") + "</section>") if back else ""
    graph = f" · <a href='/graph?{esc(urlencode({'ansicht': 'nachbarn', 'n': rel}))}'>Im Graph zeigen</a>" if rel in known else ""
    return 200, title, (f"<article class='notiz'><h1>{esc(title)}</h1><p class='muted'><code>{esc(rel)}</code>{graph}</p>"
                        + (f"<dl class='fakten'>{facts}</dl>" if facts else "") + f"{body}</article>{links}")


# --- log ----------------------------------------------------------------------
def log_rows(vault: Path) -> list[list[str]]:
    p = vault / "Protokoll.md"
    if not p.is_file():
        return []
    rows = [[c.replace("\\|", "|") for c in cells(x)] for x in p.read_text(encoding="utf-8", errors="replace").splitlines()
            if re.match(r"\|\s*\d{4}-\d\d-\d\d", x)]
    return [(r + [""] * 6)[:6] for r in reversed(rows)]


def log_table(rows: list[list[str]], names: dict[str, str]) -> str:
    out = ["<div class='wrap' tabindex='0' role='region' aria-label='Protokoll'><table class='protokoll'><tr><th scope='col'>Zeit</th>"
           "<th scope='col'>Was lief</th><th scope='col'>Ergebnis</th><th scope='col'>Dauer</th></tr>"]
    for when, job, action, files, result, duration in rows:
        bad = le.looks_failed(result)
        linked = ", ".join(note_link(names[k], f.strip()) if (k := f.strip().casefold().removesuffix(".md")) in names else esc(f.strip())
                           for f in re.split(r"[,;]", files) if f.strip())
        out.append(f"<tr{' class=schlecht' if bad else ''}><td class='zeit'>{esc(when)}</td><td><b>{esc(action)}</b><br><code>{esc(job)}</code></td>"
                   f"<td>{'<span class=' + chr(39) + 'chip bad' + chr(39) + '>Fehler</span> ' if bad else ''}{esc(result)}"
                   f"<br><span class='muted'>{linked}</span></td><td class='zeit'>{esc(duration)}</td></tr>")
    return "".join(out) + "</table></div>"


def log_page(vault: Path, job: str, text: str) -> str:
    rows = log_rows(vault)
    jobs = Counter(r[1] for r in rows)
    job = job if job in jobs else ""
    words = text.casefold().split()[:8]
    hits = [r for r in rows if (not job or r[1] == job) and all(w in " ".join(r).casefold() for w in words)]
    options = "<option value=''>Alle</option>" + "".join(
        f"<option value='{esc(j)}'{' selected' if j == job else ''}>{esc(j)} ({n})</option>" for j, n in jobs.most_common())
    shown = f"{len(hits)} von {len(rows)} Einträgen" + (f", gezeigt werden die neuesten {LOG_LIMIT}" if len(hits) > LOG_LIMIT else "")
    return ("<h1>Protokoll</h1><form class='filter' method='get' action='/protokoll'>"
            f"<div><label for='job'>Skript</label><select id='job' name='job'>{options}</select></div>"
            f"<div><label for='text'>Enthält</label><input id='text' type='search' name='text' maxlength='100' value='{esc(text)}'></div>"
            f"<button>Filtern</button></form><p class='muted'>{shown}</p>"
            + (log_table(hits[:LOG_LIMIT], note_names(vault)) if hits else "<p>Keine passenden Einträge.</p>"))


# --- control page -------------------------------------------------------------
def sections(text: str) -> dict[str, list[str]]:
    out: dict[str, list[str]] = {}
    current: list[str] | None = None
    for x in text.splitlines():
        if x.startswith("## "):
            current = out.setdefault(x[3:].strip(), [])
        elif current is not None:
            current.append(x)
    return out


def read_sections(vault: Path, name: str) -> dict[str, list[str]]:
    p = vault / name
    return sections(p.read_text(encoding="utf-8", errors="replace")) if p.is_file() else {}


def open_steps(p: Path) -> list[str]:
    """All unchecked items below 'Nächste Schritte', unshortened."""
    steps: list[str] = []
    active = more = False
    for x in read_note(p)[1]:
        if re.match(r"##\s+", x):
            active, more = bool(le.NEXT_HEADING_RE.match(x)), False
        elif active and (m := le.UNCHECKED_RE.match(x)):
            steps.append(m[1].strip())
            more = True
        elif active and more and x.strip() and x[:1].isspace() and not re.match(r"\s*[-*]\s", x):
            steps[-1] += " " + x.strip()
        else:
            more = False
    return steps


def today_block(vault: Path, top3: list[dict], names: dict[str, str]) -> str:
    if not top3:
        return ("<p>Noch keine Prioritäten. Erneuere den Leitstand: <code>python Tools/vault_leitstand.py --write</code></p>")
    out = ["<ol class='heute'>"]
    for t in top3:
        m = FILE_RE.search(t["sources"])
        p = allowed(vault, m[1]) if m else None
        steps = open_steps(p) if p else []
        step = steps[0] if steps else t["next"]
        out.append(f"<li><h3>{note_link(m[1], t['title']) if p else esc(t['title'])}</h3>"
                   f"<p class='schritt'>{inline(step, names) if step and step != '-' else 'Kein offener Schritt eingetragen.'}</p>")
        if len(steps) > 1:
            out.append(f"<details><summary>Weitere offene Schritte ({len(steps) - 1})</summary><ul>"
                       + "".join(f"<li>{inline(s, names)}</li>" for s in steps[1:]) + "</ul></details>")
        out.append(f"<p class='muted'>{esc(t['status'])}</p></li>")
    return "".join(out) + "</ol>"


def decision_forms(item_id: str) -> str:
    buttons = "".join(f"<button class='{cls}' name='decision' value='{value}'>{label}</button>" for value, label, cls in (
        ("freigegeben", "Freigeben", "ok"), ("abgelehnt", "Ablehnen", "bad"), ("zurueckgestellt", "Zurückstellen", "park")))
    return f"<form method='post' action='/decide' class='entscheiden'><input type='hidden' name='id' value='{esc(item_id)}'>{buttons}</form>"


def approval_block(vault: Path, a: dict, names: dict[str, str], preview: bool) -> str:
    files = FILE_RE.findall(a["files"])
    hint = next((h for k, h in HINTS if a["what"].startswith(k)), "")
    paths = [(f, p) for f in files if (p := allowed(vault, f))]
    linked = ", ".join(note_link(f) if any(f == g for g, _ in paths) else f"<code>{esc(f)}</code>" for f in files) or esc(a["files"])
    out = [f"<li class='freigabe'><h3>{inline(a['what'], names)} {chip(a['status'])}</h3>" + (f"<p>{esc(hint)}</p>" if hint else ""),
           f"<dl class='fakten'><div><dt>Grund</dt><dd>{esc(a['why'])}</dd></div><div><dt>Dateien</dt><dd>{linked}</dd></div></dl>"]
    if preview and paths:
        out.append(f"<details><summary>{'Notizen vergleichen' if len(paths) > 1 else 'Inhalt lesen'}</summary><div class='vergleich'>"
                   + "".join(f"<div class='vorschau'><p class='muted'>{note_link(f)}</p>{content(p, names, 3, PREVIEW_LINES)}</div>" for f, p in paths[:2])
                   + "</div></details>")
    if a["status"] != "umgesetzt":
        out.append(decision_forms(a["id"]))
    return "".join(out) + "</li>"


def approvals_block(vault: Path, approvals: list[dict], names: dict[str, str]) -> str:
    todo = [a for a in approvals if a["status"] == "offen"]
    done = [a for a in approvals if a["status"] != "offen"]
    out = []
    if todo:
        out.append("<p>Freigeben heißt: Der Vorschlag darf umgesetzt werden. Hier wird nur deine Entscheidung gespeichert, keine Notiz geändert.</p>"
                   "<ul class='freigaben'>" + "".join(approval_block(vault, a, names, True) for a in todo) + "</ul>")
    else:
        out.append("<p>Zurzeit wartet nichts auf deine Entscheidung.</p>")
    if done:
        out.append(f"<details><summary>Bereits entschieden ({len(done)})</summary><ul class='freigaben'>"
                   + "".join(approval_block(vault, a, names, False) for a in done) + "</ul></details>")
    return "".join(out)


def history(vault: Path) -> tuple[list[str], list[list[str]]]:
    p = vault / le.METRICS_NAME
    if not p.is_file():
        return [], []
    lines = p.read_text(encoding="utf-8", errors="replace").splitlines()
    head = next((cells(x) for x in lines if x.startswith("| Datum ")), [])
    rows = [cells(x) for x in lines if le.DATE_ROW_RE.match(x)]
    return head, [r + [""] * (len(head) - len(r)) for r in rows[-DAYS:]]


def numbers_block(vault: Path, origin: list[str], names: dict[str, str]) -> str:
    head, rows = history(vault)
    if not rows:
        return "<p>Noch keine Tageswerte in <code>Kennzahlen.md</code>.</p>"
    days = "".join(f"<th scope='col' class='zahl{' neu' if i == len(rows) - 1 else ''}'>{esc(r[0][8:10])}.{esc(r[0][5:7])}.</th>" for i, r in enumerate(rows))
    body = "".join(f"<tr><th scope='row'>{esc(name)}</th>"
                   + "".join(f"<td class='zahl{' neu' if i == len(rows) - 1 else ''}'>{esc(r[c])}</td>" for i, r in enumerate(rows))
                   + f"<td>{esc(MEANING.get(name, ''))}</td></tr>" for c, name in enumerate(head) if c)
    return (f"<div class='wrap' tabindex='0' role='region' aria-label='Kennzahlen'><table class='zahlen'><tr><th scope='col'>Kennzahl</th>{days}"
            f"<th scope='col'>Bedeutung</th></tr>{body}</table></div><p class='muted'>Letzter Tageswert: {esc(rows[-1][0])}</p>"
            + (f"<details><summary>Woher die Zahlen stammen</summary>{render(origin, names, 1)}</details>" if origin else ""))


def findings_block(report: dict[str, list[str]], names: dict[str, str]) -> str:
    if not report:
        return "<p>Noch kein Prüfbericht. Erzeuge ihn mit <code>python Tools/vault_lint.py --write</code></p>"
    skip = {"Kurzstatus", "Junk-Kennzahlen", "Wiederlese-Liste"}
    full, empty = [], []
    for name, lines in report.items():
        text = [x for x in lines if x.strip()]
        if name in skip or not text:
            continue
        if text[0].startswith("Keine"):
            empty.append(name.split(" (")[0])
        else:
            full.append(f"<details open><summary>{esc(name)}</summary>{render(lines, names, 1)}</details>")
    return ("".join(full) or "<p>Keine Befunde.</p>") + (f"<p class='muted'>Ohne Befund: {esc(', '.join(empty))}</p>" if empty else "")


def tile(anchor: str, value: str, label: str, tone: str = "") -> str:
    return f"<li><a class='kachel {tone}' href='{anchor}'><b>{esc(value)}</b><span>{esc(label)}</span></a></li>"


def control_page(vault: Path, data: dict, saved: str = "") -> str:
    names = note_names(vault)
    lead, report = read_sections(vault, le.REPORT_NAME), read_sections(vault, LINT_NAME)
    approvals = data["leitstand"]["approvals"]
    todo = sum(a["status"] == "offen" for a in approvals)
    values, log = data["kennzahlen"]["values"], log_rows(vault)
    errors = sum(le.looks_failed(r[4]) for r in log[:50])
    findings = values.get("Lint-Fehler", "")
    p = vault / le.REPORT_NAME
    stamp = f"Zuletzt erneuert: {datetime.fromtimestamp(p.stat().st_mtime):%d.%m.%Y, %H:%M} Uhr" if p.is_file() else "Leitstand.md fehlt"
    out = ["<div class='titelzeile'><h1>Leitstand</h1>"
           f"<p class='muted'>{stamp}. Neu berechnen: <code>python Tools/vault_leitstand.py --write</code></p></div>"]
    if saved in le.APPROVAL_DECISIONS:
        out.append(f"<p class='hinweis' role='status'>Entscheidung gespeichert: {esc(STATUS_TEXT.get(saved, saved))}</p>")
    for name in sorted(vm.faults(vault)):
        if vm.disturbed(vault, name):
            out.append(f"<p class='hinweis schlecht'>Modul {esc(name)} ist gestört und wird nach drei Fehlern ausgelassen. "
                       f"Nach der Reparatur: <code>python Tools/vault_module.py zuruecksetzen --modul {esc(name)}</code></p>")
    out.append("<ul class='kacheln'>" + tile("#freigaben", str(todo), "Freigabe offen" if todo == 1 else "Freigaben offen", "achtung" if todo else "")
               + tile("#befunde", findings or "–", "Befund" if findings == "1" else "Befunde", "achtung" if findings not in {"", "0"} else "")
               + tile("#laeufe", str(errors), "Fehler in den letzten 50 Läufen", "schlecht" if errors else "")
               + tile("#zahlen", values.get("Aktiv") or "–", "aktive Notizen")
               + tile("#zahlen", data["index"]["total"] or "–", "Index-Dateien") + "</ul>")
    parts = [("heute", "Heute", today_block(vault, data["leitstand"]["top3"], names)),
             ("freigaben", f"Freigaben nötig: {todo} offen", approvals_block(vault, approvals, names)),
             ("befunde", "Befunde der Prüfung", findings_block(report, names)),
             ("zahlen", "Zahlen im Verlauf", numbers_block(vault, lead.get("Zahlen", []), names)),
             ("laeufe", "Letzte Läufe", (log_table(log[:8], names) if log else "<p>Noch keine Einträge.</p>")
              + f"<p><a href='/protokoll'>Ganzes Protokoll ansehen ({len(log)} Einträge)</a></p>")]
    if lead.get("Wiederlesen"):
        parts.append(("wiederlesen", "Wiederlesen", render(lead["Wiederlesen"], names, 0)))
    if lead.get("Systemzustand"):
        parts.append(("system", "Systemzustand", render(lead["Systemzustand"], names, 0)))
    nav = "".join(f"<li><a href='#{k}'>{esc(t.split(':')[0])}</a></li>" for k, t, _ in parts)
    out.append(f"<div class='spalten'><nav class='inhalt' aria-label='Auf dieser Seite'><ul>{nav}</ul></nav><div>"
               + "".join(f"<section id='{k}'><h2>{esc(t)}</h2>{b}</section>" for k, t, b in parts) + "</div></div>")
    return "".join(out)
