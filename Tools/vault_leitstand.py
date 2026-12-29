#!/usr/bin/env python3
"""Deterministic control panel (Leitstand) and daily metrics (Kennzahlen).

Reads Markdown notes, ``Protokoll.md`` and the local backup folder only (no AI,
no network).  With ``--write`` it writes/refreshes ``Leitstand.md``, maintains
``Kennzahlen.md`` (one row per day) and creates today's ``Daily/YYYY-MM-DD.md``
if missing (never overwrites an existing daily note).  A line is appended to
``Protokoll.md`` only when something actually changed.

Usage:
    python Tools/vault_leitstand.py                 # dry-run, print summary
    python Tools/vault_leitstand.py --write         # write Leitstand/Kennzahlen/Daily
    python Tools/vault_leitstand.py --today 2026-12-25 --stale-days 180 --recent-days 7
"""
from __future__ import annotations

import hashlib
import re
import sys
import time
from datetime import date, datetime
from pathlib import Path

sys.stdout.reconfigure(encoding="utf-8", errors="replace")

import vault_index as vi
import vault_lint as vl

REPORT_NAME = "Leitstand.md"
METRICS_NAME = "Kennzahlen.md"
JOB_NAME = "vault_leitstand.py"
NEXT_HEADING_RE = re.compile(r"^##\s+N(?:ä|ae)chste Schritte\b", re.I)
UNCHECKED_RE = re.compile(r"^\s*[-*]\s*\[\s\]\s+(.+)$")
DATE_ROW_RE = re.compile(r"^\|\s*(\d{4}-\d{2}-\d{2})\s*\|")
MANUAL_PRIO_RE = re.compile(r"^\s*(\d+)")
STEP_MAX = 170

METRIC_COLUMNS = [
    "Datum", "Notizen gesamt", "Aktiv", "Archiv", "Inbox-Altbestand",
    "Waisen", "Waisenquote %", "Stubs", "Ohne Quelle", "Ohne Quelle %",
    "Ghost-Ziele", "Dubletten", "Veraltet", "Lint-Fehler",
    "Benchmark Q1–Q5", "Geändert 7d", "Isoliert",
]

KENNZAHLEN_DEFS = """## Definitionen

Alle Werte stammen aus deterministischen Skripten (keine KI-Schätzung); eine
Zeile pro Tag, erzeugt von `Tools/vault_leitstand.py` gemeinsam mit
`Leitstand.md`.

- `Notizen gesamt`: Markdown-Dateien ohne ausgeschlossene Bereiche und ohne
  Steuerdateien inkl. generiertem Eskalationsbericht (gleiche Zählung wie
  `Index.md`).
- `Aktiv`: aktive Notizen laut `Tools/vault_lint.py` (ohne Archiv
  `OpenCode-Verlaeufe/`, Vorlagen, Steuerdateien, unveränderliche Rohquellen
  `Quellen/raw/` und Arbeitsentwürfe `Ergebnisse/`).
- `Archiv`: Notizen in `OpenCode-Verlaeufe/`.
- `Inbox-Altbestand`: Markdown-Dateien in `Inbox/` (ohne generierten
  Eskalationsbericht `Inbox/Eskalation.md`).
- `Waisen` / `Waisenquote %`: aktive Notizen ohne eingehenden Wikilink
  (Leitstand-Navigation zählt als eingehender Link) / Anteil an allen aktiven.
- `Stubs`: 0 Wörter oder < 30 Wörter ohne Quelle bzw. ohne ausgehenden Link.
- `Ohne Quelle` / `Ohne Quelle %`: nichtleere aktive Notizen ohne
  `source`/`quelle`, `[[Quellen…]]` oder `Quellen/raw` / Anteil an nichtleeren
  aktiven Notizen.
- `Ghost-Ziele`: nicht auflösbare Wikilinks in aktiven Notizen.
- `Dubletten`: exakte + ähnliche Dubletten (3-Wort-Shingle-Jaccard ≥ 0,80).
- `Veraltet`: älter als `--stale-days` (Standard 180) laut
  `last_reviewed`/`updated`/`created`/`stand` oder Status veraltet/überholt.
- `Lint-Fehler`: Widersprüche + Ghost-Ziele + Waisen + Stubs + fehlende
  Agent-Pflichtfelder + Dubletten (exakt/ähnlich).
- `Benchmark Q1–Q5`: Top-3-Treffer aus `Wissen/Second-Brain-Benchmark.md`.
- `Geändert 7d`: aktive Notizen der letzten `--recent-days` laut Datum.
- `Isoliert`: inhaltliche Seiten ≥ 150 Wörter ohne inhaltlichen Backlink.

Die heutige Zeile wird bei erneutem Lauf mit gleichen Werten nicht verändert;
abweichende Tageswerte ersetzen die heutige Zeile (einzige Ausnahme von
append-only, damit genau eine Zeile pro Tag gilt).
"""


def esc(value: str) -> str:
    return str(value).replace("|", "\\|").replace("\n", " ").strip()


def fm_str(fm: dict, key: str) -> str:
    value = fm.get(key)
    if isinstance(value, list):
        return ", ".join(str(v) for v in value)
    return str(value or "").strip()


def looks_failed(result: str) -> bool:
    low = result.casefold()
    if "0 fehler" in low or "ohne fehler" in low:
        return False
    return any(word in low for word in ("fehlgeschlagen", "traceback", "error", "abbruch"))


# --- Protokoll ----------------------------------------------------------------

def read_protokoll(vault: Path) -> list[dict]:
    path = vault / "Protokoll.md"
    if not path.is_file():
        return []
    rows: list[dict] = []
    for line in path.read_text(encoding="utf-8", errors="replace").splitlines():
        line = line.strip()
        if not line.startswith("|") or line.startswith("|---") or line.startswith("| Datum "):
            continue
        cells = [c.strip() for c in re.split(r"(?<!\\)\|", line.strip("|"))]
        if len(cells) < 6 or not cells[0]:
            continue
        rows.append({
            "datum": cells[0], "job": cells[1], "aktion": cells[2],
            "dateien": cells[3], "ergebnis": cells[4], "dauer": cells[5],
        })
    return rows


def append_protokoll(vault: Path, files: str, result: str, duration: float) -> None:
    path = vault / "Protokoll.md"
    header = (
        "<!-- append-only; generated entries by Tools/vault_index.py -->\n"
        "# Protokoll\n\n"
        "Format: `Datum | Job/Agent | Aktion | Betroffene Dateien | Ergebnis | Dauer`\n\n"
        "| Datum | Job/Agent | Aktion | Betroffene Dateien | Ergebnis | Dauer |\n"
        "|---|---|---|---|---|---|\n"
    )
    if not path.exists():
        path.write_text(header, encoding="utf-8", newline="\n")
    row = (
        f"| {datetime.now().strftime('%Y-%m-%d %H:%M')} | {JOB_NAME} | "
        f"Leitstand + Kennzahlen erzeugt/aktualisiert | {files} | {result} | "
        f"{duration:.2f} s |\n"
    )
    with path.open("a", encoding="utf-8", newline="\n") as f:
        f.write(row)


# --- external deterministic sources -------------------------------------------

def qmd_info() -> dict:
    path = Path.home() / ".cache" / "qmd" / "index.sqlite"
    if not path.is_file():
        return {"exists": False}
    st = path.stat()
    return {
        "exists": True,
        "date": datetime.fromtimestamp(st.st_mtime).strftime("%Y-%m-%d %H:%M"),
        "mb": st.st_size / (1024 * 1024),
    }


def backup_info(vault: Path) -> dict:
    folder = vault.parent / f"{vault.name}-Backups"
    if not folder.is_dir():
        return {"exists": False, "folder": str(folder)}
    zips = sorted((p for p in folder.glob("*.zip") if p.is_file()),
                  key=lambda p: (p.stat().st_mtime, p.name))
    if not zips:
        return {"exists": True, "folder": str(folder), "count": 0}
    newest = zips[-1]
    st = newest.stat()
    return {
        "exists": True, "folder": str(folder), "count": len(zips),
        "name": newest.name,
        "date": datetime.fromtimestamp(st.st_mtime).strftime("%Y-%m-%d"),
        "mb": st.st_size / (1024 * 1024),
    }


def benchmark_score(vault: Path) -> tuple[str, str]:
    path = vault / "Wissen" / "Second-Brain-Benchmark.md"
    if not path.is_file():
        return "n/v", ""
    match: str | None = None
    for line in path.read_text(encoding="utf-8", errors="replace").splitlines():
        s = line.strip()
        if not s.startswith("|") or "Top-3-Treffer" not in s:
            continue
        cells = [c.strip() for c in s.strip("|").split("|")]
        if len(cells) < 3:
            continue
        m = re.search(r"(\d+)\s*/\s*5", cells[2])
        if m:
            # last matching row wins (current/latest control in the note)
            match = f"{m.group(1)}/5"
    if match:
        return match, path.relative_to(vault).as_posix()
    return "n/v", path.relative_to(vault).as_posix()


def inbox_altbestand(vault: Path) -> int:
    folder = vault / "Inbox"
    if not folder.is_dir():
        return 0
    count = 0
    for p in folder.rglob("*.md"):
        if not p.is_file():
            continue
        rel = p.relative_to(vault)
        if vi.is_excluded(rel):
            continue
        # Generated weekly escalation report (Phase 5) is not old inbox stock.
        if p.name == "Eskalation.md":
            try:
                head = p.read_text(encoding="utf-8", errors="replace")[:300]
            except OSError:
                head = ""
            if "generated by Tools/vault_runner.py" in head:
                continue
        count += 1
    return count


# --- priorities ("Heute") -------------------------------------------------------

def extract_next_step(body: str) -> str:
    in_section = False
    parts: list[str] = []
    for line in body.splitlines():
        if re.match(r"^##\s+", line):
            if in_section:
                break
            in_section = bool(NEXT_HEADING_RE.match(line))
            continue
        if not in_section:
            continue
        m = UNCHECKED_RE.match(line)
        if m:
            if parts:
                break
            parts.append(m.group(1).strip())
        elif parts and line.strip() and line[:1].isspace():
            parts.append(line.strip())
        elif parts:
            break
    text = re.sub(r"\s+", " ", " ".join(parts)).strip()
    if len(text) > STEP_MAX:
        text = text[:STEP_MAX].rstrip() + " …"
    return text


def collect_priorities(res: dict, limit: int = 3) -> list[dict]:
    candidates = []
    for rel in res["active_projects"]:
        note = res["notes"][rel]
        fm = note["fm"]
        step = extract_next_step(note["body"])
        manual = None
        raw_prio = fm_str(fm, "prioritaet")
        m = MANUAL_PRIO_RE.match(raw_prio)
        if m:
            manual = int(m.group(1))
        source_val = fm_str(fm, "source") or fm_str(fm, "quelle")
        candidates.append({
            "rel": rel, "stem": Path(rel).stem, "title": note["title"],
            "status": note["status"] or "-", "next_step": step,
            "manual": manual, "updated": note["review_date"].isoformat(),
            "source_val": source_val,
            "ordinal": note["review_date"].toordinal(),
        })
    candidates.sort(key=lambda c: (
        0 if c["manual"] is not None else 1,
        c["manual"] if c["manual"] is not None else 99,
        -(1 if c["next_step"] else 0),
        -(1 if c["status"] == "aktiv" else 0),
        -c["ordinal"],
        c["rel"].casefold(),
    ))
    return candidates[:limit]


def daily_note_text(today: str, priorities: list[dict]) -> str:
    lines = [
        "---",
        "tags: [daily, tagesnotiz]",
        f"created: {today}",
        f"updated: {today}",
        "status: aktiv",
        "typ: moc",
        "para: archiv",
        "source: Leitstand.md",
        "agent_generated: true",
        f"last_reviewed: {today}",
        "---",
        "",
        f"# {today}",
        "",
        "Tagesnotiz als Navigation für den Tag: Einstieg über [[Leitstand]], "
        "generiert aus dem Leitstand und bei Bedarf von Hand ergänzbar. "
        "Bestehende Tagesnotizen werden von `Tools/vault_leitstand.py` nie überschrieben.",
        "",
        "## Fokus / Top-3 (aus Leitstand)",
        "",
    ]
    if priorities:
        for i, p in enumerate(priorities, 1):
            step = p["next_step"] or "Nächsten Schritt in der Projektnotiz ergänzen"
            lines.append(f"{i}. [[{p['stem']}]] – {esc(step)}")
    else:
        lines.append("- Keine aktiven Projektkandidaten mit Nächste-Schritte-Abschnitt gefunden.")
    lines += [
        "",
        "## Notizen",
        "",
        "- (frei ergänzbar)",
        "",
    ]
    return "\n".join(lines)


# --- approval queue -------------------------------------------------------------

APPROVAL_STATUS_FILE = Path("Tools") / "freigaben_status.tsv"
APPROVAL_DECISIONS = ("freigegeben", "abgelehnt", "zurueckgestellt")


def approval_id(what: str, files: str) -> str:
    """Stable short id for an approval-queue item (used by the web app)."""
    return hashlib.sha1(f"{what}|{files}".encode("utf-8")).hexdigest()[:12]


def read_approval_decisions(vault: Path) -> dict[str, str]:
    """Last recorded user decision per approval id (append-only TSV status file)."""
    path = vault / APPROVAL_STATUS_FILE
    if not path.is_file():
        return {}
    decisions: dict[str, str] = {}
    for line in path.read_text(encoding="utf-8", errors="replace").splitlines():
        parts = line.split("\t")
        if len(parts) >= 3 and re.fullmatch(r"[0-9a-f]{12}", parts[1]):
            if parts[2] in APPROVAL_DECISIONS:
                decisions[parts[1]] = parts[2]
    return decisions


def collect_approval(vault: Path, res: dict) -> list[dict]:
    items: list[dict] = []
    ergebnisse = vault / "Ergebnisse"
    if ergebnisse.is_dir():
        for p in sorted((x for x in ergebnisse.rglob("*") if x.is_file()),
                        key=lambda x: x.relative_to(vault).as_posix().casefold()):
            rel = p.relative_to(vault)
            if any(part.startswith(".") for part in rel.parts):
                continue
            if ".bak" in p.name or p.name.startswith("~$"):
                continue
            fm: dict = {}
            if p.suffix.lower() == ".md":
                try:
                    fm, _ = vi.parse_frontmatter(p.read_text(encoding="utf-8", errors="replace"))
                except OSError:
                    fm = {}
            name_cf = p.name.casefold()
            typ = fm_str(fm, "typ").casefold()
            tags = fm_str(fm, "tags").casefold()
            if "regel" in name_cf or typ in {"regel-diff", "regeldiff"} or p.suffix.lower() in {".diff", ".patch"}:
                kind, why = "Regel-Diff", "Regelvorschlag als Diff – Freigabe für AGENTS.md ausstehend"
            elif "ingest" in name_cf or "ingest" in typ or "ingest" in tags:
                kind, why = "Ingest-Batch", "Ingest-Batch als Entwurf – Freigabe nach Datenschutzprüfung ausstehend"
            else:
                kind, why = "Entwurf", "Entwurf in Ergebnisse/ – Freigabe ausstehend"
            status = fm_str(fm, "status").casefold()
            if not status or status in {"entwurf", "draft"}:
                status = "offen"
            items.append({
                "what": f"{kind}: `{rel.as_posix()}`", "why": why,
                "files": f"`{rel.as_posix()}`", "status": status,
            })

    for c in res["contradictions"]:
        items.append({
            "what": f"Widerspruch in `{c['file']}`",
            "why": f"{c['heading']} (Zeile {c['line']}) – Entscheidung nötig",
            "files": f"`{c['file']}`", "status": "offen",
        })

    for g in res["ghosts"]:
        refs = g["refs"]
        file_list = ", ".join(f"`{r}`" for r in refs[:4]) + (" …" if len(refs) > 4 else "")
        if g["recurring"]:
            what = f"Fehlende Seite (wiederkehrender Begriff) `{g['target']}`"
            why = (f"{g['occurrences']} Vorkommen in {len(refs)} Notizen – Seite anlegen "
                   "oder Links entfernen")
        else:
            what = f"Ghost-Link `{g['target']}`"
            why = f"{g['occurrences']} Vorkommen in {len(refs)} Notiz(en) – evtl. Tippfehler/Link korrigieren"
        items.append({"what": what, "why": why, "files": file_list, "status": "offen"})

    for rel in res["orphans"]:
        items.append({
            "what": f"Waise `{rel}`",
            "why": "kein eingehender Wikilink – verlinken, ergänzen oder Status klären",
            "files": f"`{rel}`", "status": "offen",
        })
    for s in res["stubs"]:
        items.append({
            "what": f"Stub `{s['file']}`",
            "why": f"{s['words']} Wörter, Quelle: {'ja' if s['has_source'] else 'nein'}, "
                   f"ausgehende Links: {s['links']} – Inhalt/Quelle ergänzen",
            "files": f"`{s['file']}`", "status": "offen",
        })
    for a in res["agent_missing"]:
        items.append({
            "what": f"Agent-Pflichtfelder fehlen in `{a['file']}`",
            "why": "fehlt: " + ", ".join(a["missing"]),
            "files": f"`{a['file']}`", "status": "offen",
        })
    for d in res["exact_dups"]:
        files = ", ".join(f"`{f}`" for f in d["files"])
        items.append({
            "what": "Exaktes Duplikat", "why": f"{d['words']} Wörter, identischer Text",
            "files": files, "status": "offen",
        })
    for d in res["near_dups"]:
        items.append({
            "what": f"Ähnliches Duplikat ({d['similarity']:.2f})",
            "why": "3-Wort-Shingle-Jaccard über Schwelle – zusammenführen oder trennen",
            "files": f"`{d['a']}`, `{d['b']}`", "status": "offen",
        })
    for d in res["same_title"]:
        items.append({
            "what": f"Gleicher Titel „{esc(d['title'])}“",
            "why": "gleicher H1 wie andere Notiz – Titel/Abgrenzung prüfen",
            "files": f"`{d['a']}`, `{d['b']}`", "status": "offen",
        })
    decisions = read_approval_decisions(vault)
    for item in items:
        item["id"] = approval_id(item["what"], item["files"])
        if item["id"] in decisions:
            item["status"] = decisions[item["id"]]
    return items


# --- numbers --------------------------------------------------------------------

def compute_numbers(vault: Path, res: dict, today: str,
                    stale_days: int, recent_days: int) -> dict:
    m = res["metrics"]
    inbox = inbox_altbestand(vault)
    score, score_file = benchmark_score(vault)
    lint_errors = (m["contradictions"] + m["ghost_targets"] + m["orphans"] + m["stubs"]
                   + m["agent_missing"] + m["duplicate_exact"] + m["duplicate_near"])
    row = [
        today,
        str(m["total_md"]), str(m["active"]), str(m["archive"]), str(inbox),
        str(m["orphans"]), f"{m['orphan_share'] * 100:.1f}",
        str(m["stubs"]),
        str(m["without_source"]), f"{m['without_source_share'] * 100:.1f}",
        str(m["ghost_targets"]), str(m["duplicate_exact"] + m["duplicate_near"]),
        str(m["stale"]), str(lint_errors), score,
        str(m["changed"]), str(m["isolated"]),
    ]
    return {
        "today": today, "stale_days": stale_days, "recent_days": recent_days,
        "row": row, "inbox": inbox, "benchmark": score, "benchmark_file": score_file,
        "lint_errors": lint_errors, "metrics": m,
    }


def build_kennzahlen(numbers: dict, existing: str | None) -> tuple[str, bool, str]:
    row = "| " + " | ".join(numbers["row"]) + " |"
    if existing is None:
        header = (
            "<!-- generated by Tools/vault_leitstand.py; do not edit by hand -->\n\n"
            "# Kennzahlen\n\n"
            "Eine Zeile pro Tag, nur aus deterministischen Skripten (keine KI-Schätzung). "
            "Erzeugen: `python Tools/vault_leitstand.py --write`.\n\n"
            "| " + " | ".join(METRIC_COLUMNS) + " |\n"
            "|" + "---|" + "---:|" * (len(METRIC_COLUMNS) - 2) + "---:|\n"
            f"{row}\n\n"
            + KENNZAHLEN_DEFS
        )
        return header, True, "created"
    lines = existing.splitlines()
    today = numbers["today"]
    row_indices = [i for i, l in enumerate(lines) if DATE_ROW_RE.match(l.strip())]
    for i in row_indices:
        m = DATE_ROW_RE.match(lines[i].strip())
        if m and m.group(1) == today:
            if lines[i].strip() == row:
                return existing, False, "unchanged"
            lines[i] = row
            return "\n".join(lines) + "\n", True, "updated"
    if row_indices:
        lines.insert(row_indices[-1] + 1, row)
    else:
        sep = next((i for i, l in enumerate(lines) if l.startswith("|---")), None)
        if sep is None:
            return existing, False, "unchanged"
        lines.insert(sep + 1, row)
    return "\n".join(lines) + "\n", True, "appended"


# --- Leitstand ------------------------------------------------------------------

def build_leitstand(res: dict, numbers: dict, priorities: list[dict],
                    approval: list[dict], proto_rows: list[dict],
                    qmd: dict, backups: dict, today: str,
                    weekly_report: bool = False,
                    daily_notes: list[str] | None = None) -> str:
    m = res["metrics"]
    nums = numbers

    def section(title: str, body: list[str]) -> None:
        lines.append(f"## {title}")
        lines.append("")
        lines.extend(body)
        lines.append("")

    lines: list[str] = [
        "<!-- generated by Tools/vault_leitstand.py; do not edit by hand -->",
        "",
        "# Leitstand",
        "",
        f"Stand: {today} · Regenerieren: `python Tools/vault_leitstand.py --write` · "
        "deterministisch, ohne KI · Regeln: [[AGENTS]] · Projekt: [[Lokales-Second-Brain]]",
        "",
        "Alle Zahlen sind aus Dateien/Zählungen berechnet; Herkunft siehe Abschnitt "
        "„Zahlen“ und [[Kennzahlen]]. Freigaben werden hier nur vorgeschlagen – "
        "handgeschriebene Notizen ändert der Agent nur nach Freigabe.",
        "",
    ]

    # 1. Heute
    lines.append("## Heute")
    lines.append("")
    lines.append(f"Tagesnotiz: [[{today}]] (`Daily/{today}.md`) · Einstieg: [[Gedaechtnis]] · "
                 "Index: [[Index]] · Lint: [[Lint-Bericht]]")
    if daily_notes:
        lines.append("")
        lines.append("Frühere Tagesnotizen: " + ", ".join(f"[[{d}]]" for d in daily_notes))
    lines.append("")
    lines.append("**Top-3-Prioritäten** (deterministische Regel: aktive Projekte ohne "
                 "Endstatus; optional `prioritaet:` im Frontmatter zuerst, dann offener "
                 "nächster Schritt, Status `aktiv`, jüngstes `updated`, Name):")
    lines.append("")
    lines.append("| # | Priorität | Nächster Schritt | Quellen (Vault-Dateien) | Projektstatus |")
    lines.append("|---|---|---|---|---|")
    if priorities:
        for i, p in enumerate(priorities, 1):
            step = p["next_step"] or "Nächsten Schritt in der Projektnotiz ergänzen (fehlt)"
            sources = f"[[{p['stem']}]] (`{p['rel']}`)"
            if p["source_val"]:
                sources += f" · Quelle: {esc(p['source_val'])}"
            prio_label = p["title"]
            if p["manual"] is not None:
                prio_label += f" (Priorität {p['manual']})"
            lines.append(f"| {i} | {esc(prio_label)} | {esc(step)} | {esc(sources)} "
                         f"| {esc(p['status'])} (updated {p['updated']}) |")
    else:
        lines.append("| – | Keine Kandidaten | – | – | – |")
    lines.append("")

    # 2. Freigaben nötig
    lines.append("## Freigaben nötig")
    lines.append("")
    lines.append("Approval-Queue (was / warum / Dateien / Status): Regel-Diffs und Entwürfe "
                 "in `Ergebnisse/`, Widersprüche und Lint-Befunde. Ein Eintrag verschwindet, "
                 "sobald die Ursache behoben oder freigegeben und umgesetzt ist.")
    lines.append("")
    if approval:
        lines.append("| Was | Warum | Dateien | Status |")
        lines.append("|---|---|---|---|")
        for item in approval:
            lines.append(f"| {esc(item['what'])} | {esc(item['why'])} | {esc(item['files'])} "
                         f"| {esc(item['status'])} |")
    else:
        lines.append("Keine Freigaben offen.")
    lines.append("")

    # 3. Agentenaktivität
    rows_wo_self = [r for r in proto_rows if r["job"] != JOB_NAME]
    lines.append("## Agentenaktivität")
    lines.append("")
    lines.append(f"Letzte Einträge aus [[Protokoll]] (ohne eigene Leitstand-Zeilen), "
                 f"insgesamt {len(rows_wo_self)} protokollierte Läufe:")
    lines.append("")
    if rows_wo_self:
        lines.append("| Datum | Job/Agent | Aktion | Dateien | Ergebnis | Dauer |")
        lines.append("|---|---|---|---|---|---|")
        for r in rows_wo_self[-8:][::-1]:
            lines.append(f"| {esc(r['datum'])} | {esc(r['job'])} | {esc(r['aktion'])} | "
                         f"{esc(r['dateien'])} | {esc(r['ergebnis'])} | {esc(r['dauer'])} |")
    else:
        lines.append("Noch keine Protokoll-Einträge.")
    lines.append("")

    def last_of(job: str) -> dict | None:
        found = [r for r in rows_wo_self if r["job"] == job]
        return found[-1] if found else None

    lines.append("| Job | Letzter Lauf | Erfolg/Fehler | Nächster Lauf |")
    lines.append("|---|---|---|---|")
    for job in ("vault_index.py", "vault_lint.py"):
        last = last_of(job)
        if last:
            state = "Fehler" if looks_failed(last["ergebnis"]) else "Erfolg"
            lines.append(f"| `{job}` | {esc(last['datum'])} | {state} | manuell "
                         "(`--write`; Always-on Phase 5 offen) |")
        else:
            lines.append(f"| `{job}` | noch kein Lauf protokolliert | – | manuell |")
    if qmd.get("exists"):
        lines.append(f"| `qmd`-Index (`index.sqlite`) | {qmd['date']} | Erfolg (Datei vorhanden, "
                     f"{qmd['mb']:.1f} MB) | manuell (`qmd update`, `qmd embed`; Phase 5 offen) |")
    else:
        lines.append("| `qmd`-Index (`index.sqlite`) | nicht gefunden | – | manuell |")
    lines.append(f"| `{JOB_NAME}` | {today} (dieser Lauf) | Erfolg (Erzeugung) | manuell "
                 "(`--write`) |")
    lines.append("")

    # 4. Zahlen
    lines.append("## Zahlen")
    lines.append("")
    lines.append(f"Tageswerte werden in [[Kennzahlen]] fortgeschrieben (Zeile {today}). "
                 "Jede Zahl mit Herkunft:")
    lines.append("")
    lines.append("| Kennzahl | Wert | Herkunft / Regel |")
    lines.append("|---|---:|---|")
    lines.append(f"| Notizen gesamt | {m['total_md']} | `**/*.md` ohne ausgeschlossene Bereiche "
                 "und Steuerdateien (Indexer-Zählung, [[Index]]) |")
    lines.append(f"| Aktive Notizen | {m['active']} ({m['nonempty_active']} nicht leer) | "
                 "`Tools/vault_lint.py`: aktive Notizen ohne Archiv/Vorlagen/Steuerdateien/"
                 "Rohquellen `Quellen/raw/`/Entwürfe `Ergebnisse/` |")
    lines.append(f"| Archiv `OpenCode-Verlaeufe/` | {m['archive']} | Zählung `*.md` im Archiv |")
    lines.append(f"| Inbox-Altbestand | {nums['inbox']} | Zählung `Inbox/**/*.md` |")
    lines.append(f"| Waisen | {m['orphans']} ({m['orphan_share'] * 100:.1f} %) | "
                 "`Tools/vault_lint.py` – ohne eingehenden Link |")
    lines.append(f"| Stubs | {m['stubs']} | `Tools/vault_lint.py` – 0 Wörter oder < 30 Wörter "
                 "ohne Quelle/Link |")
    lines.append(f"| Ohne Quelle | {m['without_source']} von {m['nonempty_active']} "
                 f"({m['without_source_share'] * 100:.1f} %) | `Tools/vault_lint.py` |")
    lines.append(f"| Ghost-Ziele | {m['ghost_targets']} Ziele / {m['ghost_occurrences']} Vorkommen | "
                 "`Tools/vault_lint.py` |")
    lines.append(f"| Dubletten | {m['duplicate_exact'] + m['duplicate_near']} "
                 f"(exakt {m['duplicate_exact']} / ähnlich {m['duplicate_near']}) | "
                 "`Tools/vault_lint.py` |")
    lines.append(f"| Veraltete Fakten | {m['stale']} | `Tools/vault_lint.py`, Schwelle "
                 f"{nums['stale_days']} Tage |")
    lines.append(f"| **Lint-Fehler** | **{nums['lint_errors']}** | Summe Widersprüche + Ghost-Ziele "
                 "+ Waisen + Stubs + fehlende Agent-Pflichtfelder + Dubletten (exakt/ähnlich) |")
    bench_src = f"`{nums['benchmark_file']}`" if nums["benchmark_file"] else "Benchmark-Notiz"
    lines.append(f"| Benchmark Q1–Q5 (Top-3) | {nums['benchmark']} | {bench_src} |")
    lines.append(f"| Geändert (letzte {nums['recent_days']} Tage) | {m['changed']} | "
                 "`Tools/vault_lint.py` |")
    lines.append(f"| Isolierte wichtige Seiten | {m['isolated']} | `Tools/vault_lint.py` – "
                 "≥ 150 Wörter ohne inhaltlichen Backlink |")
    lines.append("")

    # 5. Wiederlesen
    lines.append("## Wiederlesen")
    lines.append("")
    lines.append(f"Liste aus Phase 4b (`Tools/vault_lint.py`, letzte {nums['recent_days']} Tage); "
                 "vollständig in [[Lint-Bericht]].")
    lines.append("")
    changed = res["reread"]["changed"]
    lines.append(f"### Geänderte Notizen ({len(changed)})")
    lines.append("")
    if changed:
        for c in changed[:15]:
            lines.append(f"- `{c['file']}` – {c['date']} ({c['key']}), {c['words']} Wörter")
        if len(changed) > 15:
            lines.append(f"- … und {len(changed) - 15} weitere – siehe [[Lint-Bericht]] "
                         "(`Lint-Bericht.md`)")
    else:
        lines.append("Keine.")
    lines.append("")
    isolated = res["reread"]["isolated"]
    lines.append(f"### Isolierte wichtige Seiten ({len(isolated)})")
    lines.append("")
    if isolated:
        for i in isolated:
            lines.append(f"- `{i['file']}` – {i['words']} Wörter, eingehende Links gesamt: "
                         f"{i['inbound_total']}")
    else:
        lines.append("Keine.")
    lines.append("")
    old = res["project_old"]
    lines.append(f"### Mit aktiven Projekten verlinkte Alt-Notizen ({len(old)})")
    lines.append("")
    if old:
        for p in old:
            lines.append(f"- `{p['target']}` (von `{p['project']}`) – {p['date']} "
                         f"({p['days']} Tage)")
    else:
        lines.append(f"Keine (Schwelle {nums['stale_days']} Tage).")
    lines.append("")

    # 6. Systemzustand
    lines.append("## Systemzustand")
    lines.append("")
    failures = [r for r in rows_wo_self if looks_failed(r["ergebnis"])]
    if failures:
        last_fail = failures[-1]
        err_text = (f"{len(failures)} Fehler protokolliert; zuletzt {last_fail['datum']} "
                    f"({last_fail['job']}: {last_fail['ergebnis']})")
    else:
        err_text = "Keine Fehler protokolliert (0 Einträge mit Fehlerkennzeichnung in [[Protokoll]])."
    esc_count = sum(1 for a in approval if a["status"] == "offen")
    if backups.get("exists") and backups.get("count", 0) > 0:
        backup_text = (f"{backups['date']} – `{backups['name']}` "
                       f"({backups['mb']:.1f} MB; {backups['count']} ZIPs in "
                       f"`{backups['folder']}`)")
    elif backups.get("exists"):
        backup_text = f"Keine ZIP-Datei in `{backups['folder']}` gefunden."
    else:
        backup_text = f"Nicht gefunden (Backup-Ordner `{backups['folder']}` fehlt)."
    lines.append(f"- **Letzte Fehler:** {err_text}")
    lines.append(f"- **Eskalationen:** {esc_count} offene Freigaben, "
                 f"{m['contradictions']} Widersprüche, {m['agent_missing']} Agent-Notizen mit "
                 "fehlenden Pflichtfeldern")
    lines.append(f"- **Letzte Sicherung:** {backup_text}")
    if weekly_report:
        lines.append("- **Wochenbericht:** [[Eskalation]] (`Inbox/Eskalation.md`; "
                     "erzeugt von `Tools/vault_runner.py --job weekly`, Phase 5)")
    lines.append(f"- **Vault:** `{res['vault']}` · Skripte: `Tools/vault_index.py`, "
                 "`Tools/vault_lint.py`, `Tools/vault_leitstand.py`, "
                 "`Tools/vault_runner.py`")
    lines.append("- **Datenschutz:** Index/Suche lokal; `E:\\` (private Finanzdaten) "
                 "dauerhaft ausgeschlossen.")
    lines.append("")
    return "\n".join(lines)


# --- main -----------------------------------------------------------------------

def main() -> int:
    start = time.perf_counter()
    args = sys.argv[1:]
    write = "--write" in args
    vault = Path(__file__).resolve().parent.parent
    if "--vault" in args:
        vault = Path(args[args.index("--vault") + 1]).resolve()
    stale_days = int(args[args.index("--stale-days") + 1]) if "--stale-days" in args else 180
    recent_days = int(args[args.index("--recent-days") + 1]) if "--recent-days" in args else 7
    dup_threshold = float(args[args.index("--dup-threshold") + 1]) if "--dup-threshold" in args else 0.8
    min_isolated = int(args[args.index("--min-isolated-words") + 1]) if "--min-isolated-words" in args else 150
    if "--today" in args:
        today = args[args.index("--today") + 1]
        date.fromisoformat(today)
    else:
        today = date.today().isoformat()

    def run_lint() -> dict:
        return vl.lint_vault(vault, stale_days=stale_days, recent_days=recent_days,
                             dup_threshold=dup_threshold, min_isolated_words=min_isolated)

    daily_rel = f"Daily/{today}.md"
    daily_path = vault / daily_rel
    leitstand_path = vault / REPORT_NAME
    daily_created = False
    res = run_lint()
    if not daily_path.exists():
        if write:
            daily_path.parent.mkdir(parents=True, exist_ok=True)
            daily_path.write_text(daily_note_text(today, collect_priorities(res)),
                                  encoding="utf-8", newline="\n")
            daily_created = True
        else:
            print(f"Hinweis: {daily_rel} fehlt (würde mit --write angelegt).")
    if write and (daily_created or not leitstand_path.exists()):
        # Provisional navigation so the final lint run already counts the
        # generated Leitstand links (the full version overwrites this below).
        stems = sorted((p.stem for p in daily_path.parent.glob("*.md") if p.is_file()),
                       reverse=True)
        earlier = [s for s in stems if s != today]
        nav = f"Tagesnotiz: [[{today}]]"
        if earlier:
            nav += " · Frühere Tagesnotizen: " + ", ".join(f"[[{s}]]" for s in earlier)
        leitstand_path.write_text(
            "<!-- generated by Tools/vault_leitstand.py; do not edit by hand -->\n\n"
            f"# Leitstand\n\n{nav}\n",
            encoding="utf-8", newline="\n",
        )
        res = run_lint()

    priorities = collect_priorities(res)
    numbers = compute_numbers(vault, res, today, stale_days, recent_days)
    approval = collect_approval(vault, res)
    proto_rows = read_protokoll(vault)
    qmd = qmd_info()
    backups = backup_info(vault)

    kennzahlen_path = vault / METRICS_NAME
    old_metrics = kennzahlen_path.read_text(encoding="utf-8", errors="replace") if kennzahlen_path.exists() else None
    kennzahlen_text, k_changed, k_state = build_kennzahlen(numbers, old_metrics)

    weekly_report = (vault / "Inbox" / "Eskalation.md").is_file()
    daily_notes = sorted(
        (p.stem for p in (vault / "Daily").glob("*.md")
         if p.is_file() and p.stem != today),
        reverse=True,
    ) if (vault / "Daily").is_dir() else []
    leitstand_text = build_leitstand(res, numbers, priorities, approval, proto_rows,
                                     qmd, backups, today, weekly_report, daily_notes)
    old_leit = leitstand_path.read_text(encoding="utf-8", errors="replace") if leitstand_path.exists() else None
    l_changed = old_leit != leitstand_text
    duration = time.perf_counter() - start

    m = res["metrics"]
    print(f"Vault: {vault} · Datum: {today}")
    print(f"Top-3-Prioritäten: " + ", ".join(p["title"] for p in priorities) if priorities
          else "Top-3-Prioritäten: keine Kandidaten")
    print(f"Aktive Notizen: {m['active']} | Notizen gesamt: {m['total_md']} | "
          f"Archiv: {m['archive']} | Inbox-Altbestand: {numbers['inbox']}")
    print(f"Freigaben offen: {sum(1 for a in approval if a['status'] == 'offen')} "
          f"(gesamt {len(approval)}) | Lint-Fehler: {numbers['lint_errors']} | "
          f"Benchmark Q1–Q5: {numbers['benchmark']}")
    print(f"{REPORT_NAME}: {'würde erstellt/aktualisiert' if l_changed else 'unverändert'} "
          f"({len(leitstand_text)} Zeichen)")
    print(f"{METRICS_NAME}: {k_state} ({len(kennzahlen_text)} Zeichen)")
    if not daily_path.exists():
        print(f"{daily_rel}: fehlt")
    elif daily_created:
        print(f"{daily_rel}: neu angelegt")
    else:
        print(f"{daily_rel}: vorhanden (unverändert)")

    if not write:
        print("DRY-RUN: keine Dateien geschrieben. Mit --write anwenden.")
        return 0

    any_change = l_changed or k_changed or daily_created
    if not any_change:
        print(f"KEINE ÄNDERUNG: {REPORT_NAME}, {METRICS_NAME}, {daily_rel} unverändert; "
              "Protokoll.md nicht ergänzt.")
        return 0
    if k_changed:
        kennzahlen_path.write_text(kennzahlen_text, encoding="utf-8", newline="\n")
    if l_changed:
        leitstand_path.write_text(leitstand_text, encoding="utf-8", newline="\n")
    files = [METRICS_NAME, REPORT_NAME]
    if daily_created:
        files.insert(0, daily_rel)
    result = (f"{len(priorities)} Top-3-Prioritäten, "
              f"{sum(1 for a in approval if a['status'] == 'offen')} Freigaben offen, "
              f"{m['active']} aktive Notizen, {m['orphans']} Waisen, "
              f"{numbers['lint_errors']} Lint-Fehler")
    append_protokoll(vault, ", ".join(files), result, duration)
    print(f"GESCHRIEBEN: {REPORT_NAME} {'aktualisiert' if l_changed else 'unverändert'}, "
          f"{METRICS_NAME} {k_state}, {daily_rel} {'angelegt' if daily_created else 'unverändert'}; "
          "Protokoll.md um eine Zeile ergänzt.")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
