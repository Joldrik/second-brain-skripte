#!/usr/bin/env python3
"""Knowledge intake in eight steps, on top of vault_ingest.py.

1 Abruf · 2 Aufbereitung · 3 Kernaussagen · 4 Zitatprüfung · 5 Abgleich ·
6 Widerspruchsprüfung · 7 Freigabe · 8 Quellenseite und Wiki-Zeilen

    python Tools/vault_aufnahme.py neu --quelle <Datei|URL> --klasse freigegeben --geprueft-von <Name> [--titel T] [--write]
    python Tools/vault_aufnahme.py pruefen --entwurf Ergebnisse/Ingest-X.md [--write]
    python Tools/vault_aufnahme.py uebernehmen --entwurf Ergebnisse/Ingest-X.md [--write]
    python Tools/vault_aufnahme.py wache            # compare web sources with their originals
    python Tools/vault_aufnahme.py originale [--write]   # compare originals with their SHA-256, set read-only
    python Tools/vault_aufnahme.py datenbank        # rebuild Tools/aufnahme.sqlite

Deterministic, no language model.  Step 3 only proposes sentences from the
source; you or your agent word the statements.  Steps 5 and 6 compare words,
numbers and negations: they find candidates, they do not understand meaning.
With the local search module, notes on the same topic are proposed as well.
Wiki lines are only appended where you ticked them in the approved draft.
The database is derived and can be deleted at any time.
"""
from __future__ import annotations

import argparse
import math
import os
import re
import sqlite3
import stat
import subprocess
import sys
import tempfile
import time
from collections import Counter
from contextlib import closing
from datetime import date
from pathlib import Path
from urllib.parse import urlsplit

sys.path.insert(0, str(Path(__file__).resolve().parent))
import vault_ansichten as va  # noqa: E402
import vault_index as vi  # noqa: E402
import vault_ingest as ing  # noqa: E402
import vault_kernel as vk  # noqa: E402
import vault_leitstand as le  # noqa: E402
import vault_lint as vl  # noqa: E402
import vault_module as vm  # noqa: E402

DB_NAME = "Tools/aufnahme.sqlite"
CLAIMS = "## Kernaussagen"
CHECK = "## Automatische Prüfung"
WIKI = "## Wiki-Zeilen"
WIKI_HOME = "## Aus Quellen"
WIKI_AREAS = ("Wissen", "Projekte")
WORD = re.compile(r"[a-zäöüß][a-zäöüß0-9\-]{3,}")
NUMBER = re.compile(r"\d+(?:[.,'’]\d+)*")
NEGATION = re.compile(r"\b(?:nicht|kein|keine|keinen|keinem|keiner|nie|niemals|ohne)\b", re.I)
STOP = set("aber alle allem allen aller alles also andere auch beim bereits bitte damit dann dass dein deine denn "
           "dies diese diesem diesen dieser dieses doch dort durch eine einem einen einer eines etwa etwas haben "
           "hier ihre ihren immer jede jeden jeder jedes kann keine können mehr mein muss nach nicht noch nur oder "
           "ohne schon sein seine sich sind soll sowie über unter vom von wenn werden wird wurde zum zur zwischen "
           "that this with from have will your which their there".split())
SCHEMA = """
CREATE TABLE quellen(original TEXT PRIMARY KEY, sha256 TEXT, url TEXT, entwurf TEXT);
CREATE TABLE texte(original TEXT, seite INTEGER, text TEXT, PRIMARY KEY(original, seite));
CREATE TABLE aussagen(entwurf TEXT, nr INTEGER, aussage TEXT, zitat TEXT, stelle TEXT, zitat_ok INTEGER);
CREATE TABLE befunde(entwurf TEXT, nr INTEGER, art TEXT, notiz TEXT, zeile INTEGER, wert REAL, text TEXT);
"""


def norm(text: str) -> str:
    """Ignore line breaks, soft hyphens and quote/dash styles, but no words."""
    text = text.replace("\u00ad", "")
    text = re.sub(r"(?<=[a-zäöüß])-\s*\n\s*(?=[a-zäöüß])", "", text)
    text = re.sub("[„“”«»\"]", '"', text)
    text = re.sub("[‚‘’']", "'", text)
    text = re.sub("[–—−]", "-", text)
    return re.sub(r"\s+", " ", text).strip()


def find_quote(quote: str, pages: list[str]) -> str | None:
    q = norm(quote)
    if len(q) < 15:
        return None
    for i, page in enumerate(pages, 1):
        if q in norm(page):
            return f"Seite {i}" if len(pages) > 1 else "im Text"
    return "Seitenübergang" if len(pages) > 1 and q in norm("\n".join(pages)) else None


def numbers(text: str) -> set[str]:
    """Numbers independent of notation: 10.000 = 10,000 = 10'000 and 98,7 = 98.7."""
    out = set()
    for n in NUMBER.findall(text):
        parts = re.split(r"[.,'’]", n)
        thousands = len(parts) > 1 and len(parts[0]) <= 3 and parts[0] != "0" and all(len(p) == 3 for p in parts[1:])
        out.add("".join(parts) if thousands else ".".join(parts))
    return out


def words(text: str) -> set[str]:
    return {w for w in WORD.findall(text.casefold()) if w not in STOP}


def proposals(pages: list[str], limit: int = 5) -> list[tuple[str, str]]:
    """Step 3: most typical sentences of the source, as literal quotes."""
    sents = []
    for page in pages:
        for block in page.split("\n"):
            for s in re.split(r"(?<=[.!?])\s+(?=[A-ZÄÖÜ])", block.strip()):
                if 8 <= len(s.split()) <= 40 and s.endswith("."):
                    sents.append(s)
    freq = Counter(w for s in sents for w in words(s))
    scored = sorted(((sum(math.log1p(freq[w]) for w in words(s)) / math.sqrt(len(s.split())), -i, s)
                     for i, s in enumerate(dict.fromkeys(sents))), reverse=True)[:limit]
    return [(s, find_quote(s, pages) or "?") for _, _, s in sorted(scored, key=lambda x: -x[1])]


def section(text: str, heading: str) -> tuple[int, int]:
    """Start and end of a section body, (-1, -1) if missing."""
    m = re.search(rf"^{re.escape(heading)}[^\n]*\n", text, re.M)
    if not m:
        return -1, -1
    n = re.search(r"^## ", text[m.end():], re.M)
    return m.end(), m.end() + n.start() if n else len(text)


def parse_claims(text: str) -> list[dict]:
    a, b = section(text, CLAIMS)
    out: list[dict] = []
    for line in text[a:b].splitlines() if a >= 0 else []:
        m = re.match(r"- \[([ xX])\]\s*(.*)", line)
        if m:
            if m[2].strip():
                out.append({"ja": m[1] != " ", "aussage": m[2].strip(), "zitat": "", "stelle": ""})
            continue
        m = re.match(r"\s+- (Zitat|Stelle):\s*(.+)", line)
        if m and out:
            value = m[2].strip()
            if m[1] == "Zitat" and len(value) > 1 and value[0] in "\"„“" and value[-1] in "\"“”":
                value = value[1:-1]
            out[-1][m[1].lower()] = value
    return out


def note_lines(vault: Path) -> list[tuple[str, int, str]]:
    out = []
    for p in sorted(vault.rglob("*.md")):
        rel = p.relative_to(vault)
        if vi.is_excluded(rel) or rel.parts[0] not in {*WIKI_AREAS, "Quellen"} or rel.as_posix().startswith("Quellen/raw/"):
            continue
        fence = False
        for no, line in enumerate(p.read_text(encoding="utf-8", errors="replace").splitlines(), 1):
            if line.lstrip().startswith(("```", "~~~")):
                fence = not fence
            elif not fence and len(line.split()) >= 4 and not re.match(r"\|[\s:|-]+$", line):
                out.append((rel.as_posix(), no, line.strip()))
    return out


def compare(claims: list[dict], lines: list[tuple[str, int, str]], limit: int = 3) -> list[dict]:
    """Steps 5 and 6: similar lines in existing notes, flagged when they may conflict."""
    sets = [words(t) for _, _, t in lines]
    df = Counter(w for s in sets for w in s)
    idf = lambda w: math.log(1 + len(lines) / (1 + df[w]))  # noqa: E731
    found = []
    for nr, c in enumerate(claims, 1):
        cw = words(c["aussage"])
        if len(cw) < 3:
            continue
        total = sum(map(idf, cw))
        hits: dict[str, tuple[float, int, str]] = {}
        for (rel, no, text), s in zip(lines, sets):
            common = cw & s
            if len(common) < 3:
                continue
            score = sum(map(idf, common)) / total
            if score >= 0.5 and score > hits.get(rel, (0,))[0]:
                hits[rel] = (score, no, text)
        for rel, (score, no, text) in sorted(hits.items(), key=lambda x: (-x[1][0], x[0]))[:limit]:
            na, nb = numbers(c["aussage"]), numbers(text)
            conflict = bool(na and nb and not na & nb) or bool(NEGATION.search(c["aussage"])) != bool(NEGATION.search(text))
            art = "Widerspruch möglich" if conflict else "gleich" if score >= 0.85 else "Ergänzung"
            found.append({"nr": nr, "art": art, "notiz": rel, "zeile": no, "wert": round(score, 2), "text": text[:200]})
    return found


def related(vault: Path, claims: list[dict], known: set[str], limit: int = 2) -> list[dict]:
    """Notes on the same topic from the local meaning search; hints only, never a verdict."""
    if not vm.load(vault)["suche_qmd"] or vm.disturbed(vault, "suche_qmd"):
        return []
    found = []
    for nr, c in enumerate(claims, 1):
        rows = va.qmd_search(vault, c["aussage"][:200].lstrip("- "), "bedeutung", 20)
        if vm.record(vault, "suche_qmd", rows is not None) >= vm.FAULT_LIMIT:
            break
        best: dict[str, dict] = {}
        for r in rows or []:
            if r["datei"].split("/")[0] in WIKI_AREAS and r["datei"] not in best:
                best[r["datei"]] = r
        for r in list(best.values())[:limit]:
            if (nr, r["datei"]) not in known:
                found.append({"nr": nr, "art": "Thema ähnlich", "notiz": r["datei"], "zeile": r["zeile"],
                              "wert": round(r["wert"], 2), "text": ""})
    return found


def source_text(vault: Path, raw_rel: str) -> list[str]:
    raw = (vault / raw_rel).resolve()
    if not raw.is_relative_to((vault / "Quellen" / "raw").resolve()) or not raw.is_file():
        raise ValueError(f"Original nicht gefunden: {raw_rel}")
    res = vk.run("text", str(raw))
    if "fehler" in res:
        raise ValueError(res["fehler"])
    return res["seiten"]


def draft_path(vault: Path, value: str) -> Path:
    p = (vault / value).resolve()
    if not p.is_relative_to((vault / "Ergebnisse").resolve()) or p.suffix != ".md" or not p.is_file():
        raise ValueError("Entwurf muss eine vorhandene Datei in Ergebnisse/ sein")
    return p


def evaluate(vault: Path, draft: Path, semantic: bool = False) -> dict:
    text = draft.read_text(encoding="utf-8")
    fm, _ = vi.parse_frontmatter(text)
    raw_rel = str(fm.get("source") or "")
    pages = source_text(vault, raw_rel)
    claims = parse_claims(text)
    for c in claims:
        c["fund"] = find_quote(c["zitat"], pages) if c["zitat"] else None
        c["zahlen"] = sorted(numbers(c["aussage"]) - numbers(c["zitat"]))
    own = f"Quellen/{draft.stem.removeprefix('Ingest-')}.md"
    lines = [x for x in note_lines(vault) if x[0] != own]
    hits = compare(claims, lines)
    if semantic:
        hits += related(vault, claims, {(b["nr"], b["notiz"]) for b in hits})
    return {"text": text, "fm": fm, "raw": raw_rel, "seiten": pages, "aussagen": claims, "befunde": hits}


def wiki_lines(text: str) -> list[tuple[bool, str, str]]:
    """(ticked, note, statement) from the draft section ``## Wiki-Zeilen``."""
    a, b = section(text, WIKI)
    found = re.findall(r"^- \[([ xX])\] \[\[([^\]|#]+)\]\]: (.+)$", text[a:b], re.M) if a >= 0 else []
    return [(x != " ", note.strip(), claim.strip()) for x, note, claim in found]


def wiki_section(ev: dict) -> str:
    """Proposed lines; ticks survive as long as the statement keeps its wording."""
    claims = {c["aussage"] for c in ev["aussagen"]}
    ticked = [(n, c) for on, n, c in wiki_lines(ev["text"]) if on and c in claims]
    rows = dict.fromkeys(ticked)
    for b in ev["befunde"]:
        if b["notiz"].split("/")[0] in WIKI_AREAS:
            rows.setdefault((b["notiz"][:-3], ev["aussagen"][b["nr"] - 1]["aussage"]))
    out = [WIKI + " (nur angekreuzte werden nach der Freigabe angehängt)", ""]
    out += [f"- [{'x' if r in ticked else ' '}] [[{r[0]}]]: {r[1]}" for r in rows] or ["- keine passende Notiz gefunden"]
    return "\n".join(out) + "\n\n"


def wiki_changes(vault: Path, ev: dict, slug: str, info: str) -> tuple[list[tuple[Path, str, bytes]], list[str]]:
    """New content per ticked note; only appends, never touches existing lines."""
    chosen = {c["aussage"] for c in ev["aussagen"] if c["ja"]}
    per: dict[Path, list[str]] = {}
    problems = []
    for on, name, claim in wiki_lines(ev["text"]):
        if not on:
            continue
        p = (vault / f"{name}.md").resolve()
        if not any(p.is_relative_to((vault / a).resolve()) for a in WIKI_AREAS) or not p.is_file():
            problems.append(f"Wiki-Zeile: {name} ist keine vorhandene Notiz in {' oder '.join(WIKI_AREAS)}")
        elif claim not in chosen:
            problems.append(f"Wiki-Zeile zu {name}: gehört zu keiner angekreuzten Aussage")
        else:
            per.setdefault(p, []).append(f"- {claim} – [[{slug}]] ({info})")
    out = []
    for p, rows in per.items():
        data = p.read_bytes()
        nl = "\r\n" if b"\r\n" in data else "\n"
        text = data.decode("utf-8").replace("\r\n", "\n")
        rows = [r for r in dict.fromkeys(rows) if r not in text]
        if not rows:
            continue
        _, end = section(text, WIKI_HOME)
        block = "\n".join(rows)
        if end < 0:
            new = f"{text.rstrip()}\n\n{WIKI_HOME}\n\n{block}\n"
        else:
            rest = text[end:]
            new = f"{text[:end].rstrip()}\n{block}\n" + (f"\n{rest}" if rest else "")
        out.append((p, block, new.replace("\n", nl).encode("utf-8")))
    return out, problems


def report(ev: dict) -> str:
    out = [CHECK + " (Code, ohne Sprachmodell)", ""]
    if not ev["aussagen"]:
        out.append("- Noch keine Kernaussagen eingetragen.")
    for nr, c in enumerate(ev["aussagen"], 1):
        ok = f"Zitat gefunden ({c['fund']})" if c["fund"] else "**Zitat nicht im Original gefunden**" if c["zitat"] else "**Zitat fehlt**"
        if c["fund"] and c["zahlen"]:
            ok += f", aber **Zahl {', '.join(c['zahlen'])} steht nicht im Zitat**"
        out.append(f"- Aussage {nr}: {ok}")
    out += ["", "| Aussage | Befund | Notiz | Zeile | Ähnlichkeit |", "|---:|---|---|---:|---:|"] if ev["befunde"] else \
        ["", "- Abgleich: keine ähnliche Stelle in vorhandenen Notizen."]
    for b in ev["befunde"]:
        out.append(f"| {b['nr']} | {b['art']} | [[{b['notiz'][:-3]}]] | {b['zeile']} | {b['wert']:.2f} |")
    return "\n".join(out) + "\n\n"


def with_report(text: str, rep: str, heading: str = CHECK) -> str:
    m = re.search(rf"^{re.escape(heading)}", text, re.M)
    if m:
        n = re.search(r"^## ", text[m.end():], re.M)
        return text[:m.start()] + rep + (text[m.end() + n.start():] if n else "")
    m = re.search(r"^## Vorgeschlagene Wiki-Übernahme", text, re.M)
    pos = m.start() if m else len(text)
    return text[:pos] + rep + text[pos:]


def open_conflicts(text: str, ev: dict) -> str:
    """Replace the empty placeholder by one undecided line per possible conflict; decisions stay untouched."""
    a, b = section(text, "## Widerspruch / zu klären")
    rows = [f"- [ ] Aussage {x['nr']}: Entscheidung eintragen (möglicher Widerspruch zu [[{x['notiz'][:-3]}]], Zeile {x['zeile']})"
            for x in ev["befunde"] if x["art"] == "Widerspruch möglich"]
    if a < 0 or not rows:
        return text
    return text[:a] + re.sub(r"^- keiner bekannt$", lambda _: "\n".join(rows), text[a:b], count=1, flags=re.M) + text[b:]


def store(vault: Path, draft: Path, ev: dict) -> None:
    path = vault / DB_NAME
    path.parent.mkdir(parents=True, exist_ok=True)
    rel = draft.relative_to(vault).as_posix()
    with closing(sqlite3.connect(path)) as db, db:
        if not db.execute("SELECT 1 FROM sqlite_master WHERE name='quellen'").fetchone():
            db.executescript(SCHEMA)
        for t in ("aussagen", "befunde"):
            db.execute(f"DELETE FROM {t} WHERE entwurf=?", (rel,))
        db.execute("DELETE FROM texte WHERE original=?", (ev["raw"],))
        db.execute("INSERT OR REPLACE INTO quellen VALUES(?,?,?,?)",
                   (ev["raw"], ing.sha256_file(vault / ev["raw"]), str(ev["fm"].get("url") or ""), rel))
        db.executemany("INSERT INTO texte VALUES(?,?,?)", [(ev["raw"], i, t) for i, t in enumerate(ev["seiten"], 1)])
        db.executemany("INSERT INTO aussagen VALUES(?,?,?,?,?,?)", [
            (rel, i, c["aussage"], c["zitat"], c["fund"] or "", int(bool(c["fund"]) and not c["zahlen"])) for i, c in enumerate(ev["aussagen"], 1)])
        db.executemany("INSERT INTO befunde VALUES(?,?,?,?,?,?,?)", [
            (rel, b["nr"], b["art"], b["notiz"], b["zeile"], b["wert"], b["text"]) for b in ev["befunde"]])


def check(vault: Path, draft: Path, write: bool) -> int:
    ev = evaluate(vault, draft, semantic=True)
    rep, wiki = report(ev), wiki_section(ev)
    print(rep + wiki.strip())
    if not write:
        print("DRY-RUN: Entwurf und Datenbank unverändert.")
        return 0
    changed = vm.write_if_changed(draft, open_conflicts(with_report(with_report(ev["text"], rep), wiki, WIKI), ev))
    store(vault, draft, ev)
    print("GESCHRIEBEN: Prüfergebnis im Entwurf." if changed else "KEINE ÄNDERUNG: Prüfergebnis unverändert.")
    return 0


def clean(value: str) -> str:
    """One harmless line for the note header."""
    return re.sub(r"[\x00-\x1f:#\[\]{}\"']+", " ", value).strip()[:80]


def outage(res: dict) -> bool:
    """Network trouble counts as a module failure; a wrong address or a missing page does not."""
    return res.get("fehler", "").startswith(("URLError", "TimeoutError", "Zeitlimit", "Connection", "gaierror"))


def new(vault: Path, a) -> int:
    url = a.quelle if re.match(r"https?://", a.quelle, re.I) else ""
    stand, host = a.stand or "", ""
    with tempfile.TemporaryDirectory(prefix="vault_aufnahme_") as td:
        src, title = Path(a.quelle), a.titel
        if url:
            if not vm.load(vault)["abruf"]:
                print("ABGELEHNT: Web-Abruf ist ausgeschaltet (Tools/module.json, abruf).")
                return 1
            if vm.disturbed(vault, "abruf"):
                print("ABGELEHNT: Web-Abruf ist gestört (drei Fehler in Folge). Netz prüfen, dann: "
                      "python Tools/vault_module.py zuruecksetzen --modul abruf")
                return 1
            res = vk.run("abruf", url, td)
            if a.write:
                vm.record(vault, "abruf", not outage(res))
            if "fehler" in res:
                print(f"FEHLER beim Abruf: {res['fehler']}")
                return 1
            title = title or res["titel"] or url.rstrip("/").rsplit("/", 1)[-1]
            src, url = Path(res["datei"]), res["url"]
            stand, host = stand or res.get("stand", ""), urlsplit(url).hostname or ""
            print(f"1 Abruf: {url} ({src.stat().st_size} Bytes)")
        else:
            blocked = ing.check_path(src, vault)  # before opening the file
            if blocked or a.klasse == "nie":
                print(f"ABGELEHNT: {blocked or 'Datenklasse `nie` darf nie importiert werden.'}")
                return 1
            if not src.is_file():
                print(f"FEHLER: Quelldatei nicht gefunden: {src}")
                return 1
        res = vk.run("text", str(src))
        if "fehler" in res:
            print(f"FEHLER bei der Aufbereitung: {res['fehler']}")
            return 1
        pages = res["seiten"]
        findings = ing.scan_secrets("\n".join(pages), False)
        if findings:
            print(f"DATENSCHUTZ: {len(findings)} Secret-Muster im Text ({', '.join(sorted({f['pattern'] for f in findings}))}) – blockiert.")
            return 1
        print(f"2 Aufbereitung: {len(pages)} Abschnitt(e), {sum(len(p.split()) for p in pages)} Wörter, 0 Secret-Muster")
        title = (title or ing.default_title(src)).strip()[:120]
        cmd = [sys.executable, "-X", "utf8", str(Path(__file__).with_name("vault_ingest.py")), "--vault", str(vault),
               "--source", str(src), "--titel", title, "--geprueft-von", a.geprueft_von, "--today", a.today]
        cmd += ["--klasse", a.klasse] if a.klasse else []
        cmd += ["--einzelfreigabe"] if a.einzelfreigabe else []
        cmd += ["--write"] if a.write else []
        r = subprocess.run(cmd, capture_output=True, text=True, encoding="utf-8", errors="replace", creationflags=vm.NO_WINDOW)
        print(r.stdout.strip())
        if r.returncode:
            return r.returncode
    props = proposals(pages)
    print(f"3 Kernaussagen: {len(props)} wörtliche Vorschläge aus der Quelle")
    if not a.write:
        for s, where in props:
            print(f"  - {s} [{where}]")
        return 0
    draft = vault / "Ergebnisse" / f"Ingest-{ing.slugify(title)}.md"
    text = draft.read_text(encoding="utf-8")
    publisher, klasse = vm.trust(vault, host) if host else ("", "offen")
    head = [f"url: {url}"] if url else []
    head += [f"herausgeber: {clean(a.herausgeber or publisher) or 'unbekannt'}", f"vertrauen: {a.vertrauen or klasse}",
             f"stand: {stand or 'unbekannt'}"]
    text = text.replace("agent_generated: true\n", "\n".join(head) + "\nagent_generated: true\n", 1)
    if props:
        s, e = section(text, CLAIMS)
        block = "\n" + "".join(f"- [ ] {x}\n  - Zitat: \"{x}\"\n  - Stelle: {w}\n" for x, w in props) + "\n"
        text = text[:s] + block + text[e:]
    vm.write_if_changed(draft, text)
    rc = check(vault, draft, True)
    print("7 Freigabe: Aussagen im Entwurf umformulieren und ankreuzen, dann in der Freigaben-Queue freigeben.")
    return rc


def adopt(vault: Path, draft: Path, write: bool, today: str) -> int:
    """Steps 7 and 8: write the source page, only after approval and valid quotes."""
    start = time.perf_counter()
    ev = evaluate(vault, draft)
    rel = draft.relative_to(vault).as_posix()
    decision = le.read_approval_decisions(vault).get(le.approval_id(f"Ingest-Batch: `{rel}`", f"`{rel}`"))
    chosen = [(i, c) for i, c in enumerate(ev["aussagen"], 1) if c["ja"]]
    problems = []
    if decision != "freigegeben":
        problems.append("Entwurf ist in der Freigaben-Queue nicht freigegeben")
    if not chosen:
        problems.append("keine Aussage angekreuzt")
    problems += [f"Aussage {i}: Zitat fehlt oder steht nicht im Original" for i, c in chosen if not c["fund"]]
    problems += [f"Aussage {i}: Zahl {', '.join(c['zahlen'])} steht nicht im Zitat" for i, c in chosen if c["fund"] and c["zahlen"]]
    nrs = {i for i, _ in chosen}
    conflicts = [b for b in ev["befunde"] if b["nr"] in nrs and b["art"] == "Widerspruch möglich"]
    s, e = section(ev["text"], "## Widerspruch / zu klären")
    clarified = ev["text"][s:e] if s >= 0 else ""
    problems += [f"Aussage {b['nr']}: möglicher Widerspruch zu {b['notiz']} Zeile {b['zeile']} – im Abschnitt "
                 f"„Widerspruch / zu klären“ mit `- [x] Aussage {b['nr']}: …` entscheiden"
                 for b in conflicts if not re.search(rf"^- \[[xX]\] Aussage {b['nr']}\b", clarified, re.M)]
    raw = vault / ev["raw"]
    noted = re.search(r"\| SHA-256 \| `([0-9a-f]{64})`", ev["text"])
    if not noted or noted[1] != ing.sha256_file(raw):
        problems.append("Original stimmt nicht mit dem SHA-256 im Entwurf überein")
    slug = draft.stem.removeprefix("Ingest-")
    target = vault / "Quellen" / f"{slug}.md"
    if target.exists():
        problems.append(f"Quellenseite {target.name} existiert schon und wird nicht überschrieben")
    fm = ev["fm"]
    origin = {k: str(fm.get(k) or d) for k, d in (("herausgeber", "unbekannt"), ("vertrauen", "offen"), ("stand", "unbekannt"))}
    changes, wiki_problems = wiki_changes(vault, ev, slug, f"Vertrauen {origin['vertrauen']}, Stand {origin['stand']}")
    problems += wiki_problems
    if problems:
        print("ANGEHALTEN:\n" + "\n".join(f"- {p}" for p in dict.fromkeys(problems)))
        return 1
    m = re.search(r"^# Ingest-Batch: (.+)$", ev["text"], re.M)
    title = m[1].strip() if m else slug
    url = str(ev["fm"].get("url") or "")
    out = ["---", "tags: [quelle]", f"created: {today}", f"updated: {today}", "status: aktiv", "typ: quelle", "para: quelle",
           f"source: {url or ev['raw']}", *(f"{k}: {v}" for k, v in origin.items()), "agent_generated: true", f"last_reviewed: {today}", "---", "", f"# {title}", "",
           "## Herkunft", "", f"- Original: `{ev['raw']}`", f"- SHA-256: `{noted[1]}`"]
    out += [f"- Adresse: {url}"] if url else []
    out += [f"- Herausgeber: {origin['herausgeber']} · Vertrauensklasse: {origin['vertrauen']}", f"- Stand der Quelle: {origin['stand']}"]
    out += [f"- Entwurf und Prüfung: [[{draft.stem}]]", "", "## Aussagen mit Zitat", ""]
    for i, c in chosen:
        out += [f"- {c['aussage']}", f"  - Zitat: „{c['zitat']}“ ({c['fund']})"]
        out += [f"  - Siehe auch: [[{b['notiz'][:-3]}]] ({b['art']})" for b in ev["befunde"] if b["nr"] == i]
    page = "\n".join(out) + "\n"
    print(page)
    for p, block, _ in changes:
        print(f"Wiki-Zeile für {p.relative_to(vault).as_posix()}:\n" + "\n".join("  + " + x for x in block.splitlines()))
    if not changes:
        print("Keine Wiki-Zeile angekreuzt. Bitte selbst von einer passenden Notiz verlinken: "
              f"[[{slug}]] (Übersicht: Wissen/Wissen.md)")
    if not write:
        print("DRY-RUN: keine Quellenseite geschrieben.")
        return 0
    vm.write_if_changed(target, page)
    for p, _, data in changes:
        tmp = p.with_name(p.name + ".tmp")
        tmp.write_bytes(data)
        os.replace(tmp, p)
    vm.write_if_changed(draft, re.sub(r"^status: .*$", "status: umgesetzt", ev["text"], count=1, flags=re.M))
    store(vault, draft, ev)
    ing.append_protokoll(vault, f"Quellenseite {title}",
                         ", ".join([f"Quellen/{slug}.md", rel, *(p.relative_to(vault).as_posix() for p, _, _ in changes)]),
                         f"Erfolg: {len(chosen)} Aussagen, alle Zitate geprüft, {len(changes)} Wiki-Seite(n) ergänzt, Freigabe vorhanden", time.perf_counter() - start)
    print(f"GESCHRIEBEN: Quellen/{slug}.md")
    return 0


def drafts(vault: Path) -> list[Path]:
    return sorted((vault / "Ergebnisse").glob("Ingest-*.md"))


def rebuild(vault: Path) -> int:
    path = vault / DB_NAME
    path.unlink(missing_ok=True)
    n = 0
    for d in drafts(vault):
        try:
            store(vault, d, evaluate(vault, d))
            n += 1
        except ValueError as exc:
            print(f"Übersprungen: {d.name}: {exc}")
    print(f"Datenbank neu aufgebaut: {n} Quelle(n).")
    return 0


def originals(vault: Path, write: bool) -> int:
    """Compare every original with the SHA-256 in its draft; --write sets it read-only."""
    bad = n = 0
    for d in drafts(vault):
        text = d.read_text(encoding="utf-8")
        fm, _ = vi.parse_frontmatter(text)
        noted = re.search(r"\| SHA-256 \| `([0-9a-f]{64})`", text)
        raw = (vault / str(fm.get("source") or "")).resolve()
        if not noted or not raw.is_relative_to((vault / "Quellen" / "raw").resolve()):
            continue
        n += 1
        good = raw.is_file() and ing.sha256_file(raw) == noted[1]
        bad += not good
        if good and write:
            raw.chmod(stat.S_IREAD)
        locked = raw.is_file() and not os.access(raw, os.W_OK)
        print(f"{'UNVERÄNDERT' if good else 'VERÄNDERT ODER FEHLT'}: {raw.name} · {'schreibgeschützt' if locked else 'nicht schreibgeschützt'}")
    print(f"{n} Original(e) geprüft, {bad} Abweichung(en).")
    return 1 if bad else 0


def watch(vault: Path) -> int:
    """Quellenwache: fetch again and compare the text; changes nothing."""
    if not vm.load(vault)["abruf"]:
        print("Web-Abruf ist ausgeschaltet (Tools/module.json, abruf).")
        return 0
    n = 0
    for d in drafts(vault):
        fm, _ = vi.parse_frontmatter(d.read_text(encoding="utf-8"))
        if not fm.get("url"):
            continue
        n += 1
        with tempfile.TemporaryDirectory(prefix="vault_wache_") as td:
            res = vk.run("abruf", str(fm["url"]), td)
            new_text = vk.run("text", res["datei"]) if "datei" in res else res
        if "fehler" in new_text:
            print(f"NICHT ERREICHBAR: {d.stem}: {new_text['fehler']}")
        elif norm("\n".join(new_text["seiten"])) == norm("\n".join(source_text(vault, str(fm["source"])))):
            print(f"UNVERÄNDERT: {d.stem}")
        else:
            print(f"GEÄNDERT: {d.stem} – Quelle neu prüfen: {fm['url']}")
    print(f"{n} Web-Quelle(n) geprüft.")
    return 0


def main() -> int:
    sys.stdout.reconfigure(encoding="utf-8", errors="replace")
    ap = argparse.ArgumentParser(description="Wissensaufnahme in acht Schritten")
    ap.add_argument("befehl", choices=["neu", "pruefen", "uebernehmen", "wache", "datenbank", "originale"])
    ap.add_argument("--vault")
    ap.add_argument("--quelle")
    ap.add_argument("--entwurf")
    ap.add_argument("--titel")
    ap.add_argument("--klasse", choices=["freigegeben", "nur-einzeln", "nie"])
    ap.add_argument("--einzelfreigabe", action="store_true")
    ap.add_argument("--herausgeber", help="Wer steht hinter der Quelle?")
    ap.add_argument("--vertrauen", choices=["A", "B", "C"], help="A Hersteller, B Fachquelle, C Meinung/Eigenes")
    ap.add_argument("--stand", type=lambda x: date.fromisoformat(x).isoformat(), help="Datum der Quelle JJJJ-MM-TT")
    ap.add_argument("--geprueft-von", default="Nutzer (manuell)")
    ap.add_argument("--today", default=date.today().isoformat())
    ap.add_argument("--write", action="store_true")
    a = ap.parse_args()
    date.fromisoformat(a.today)
    vault = (Path(a.vault) if a.vault else Path(__file__).resolve().parent.parent).resolve()
    try:
        if a.befehl == "neu":
            if not a.quelle:
                ap.error("--quelle fehlt")
            return new(vault, a)
        if a.befehl in {"pruefen", "uebernehmen"}:
            if not a.entwurf:
                ap.error("--entwurf fehlt")
            d = draft_path(vault, a.entwurf)
            return check(vault, d, a.write) if a.befehl == "pruefen" else adopt(vault, d, a.write, a.today)
        if a.befehl == "originale":
            return originals(vault, a.write)
        return watch(vault) if a.befehl == "wache" else rebuild(vault)
    except ValueError as exc:
        print(f"FEHLER: {exc}")
        return 1


if __name__ == "__main__":
    raise SystemExit(main())
