#!/usr/bin/env python3
"""Deterministic indexer for the Second Brain vault.

Reads Markdown notes (no AI, no network), extracts frontmatter metadata and
writes ``Index.md`` plus an append-only line in ``Protokoll.md``.

Usage:
    python Tools/vault_index.py            # dry-run (default)
    python Tools/vault_index.py --write    # write Index.md and append log line

Idempotent: a second --write run without content changes does not modify
Index.md and does not append a new log line.
"""
from __future__ import annotations

import hashlib
import re
import sys
import time
from datetime import datetime
from pathlib import Path

sys.stdout.reconfigure(encoding="utf-8", errors="replace")

GENERATED_FILES = {"Index.md", "Protokoll.md", "Kennzahlen.md", "Leitstand.md",
                   "Lint-Bericht.md", "Inbox/Eskalation.md"}
EXCLUDED_DIRS = {".obsidian", "Anhänge", "Tools"}
AREA_ORDER = [
    "(Root)", "Projekte", "Wissen", "Vorlagen", "Quellen", "Ergebnisse",
    "Inbox", "Daily", "OpenCode-Verlaeufe",
]
LINK_RE = re.compile(r"\[\[([^\]\|#]+)")
H1_RE = re.compile(r"^#\s+(.+?)\s*#*\s*$")


def clean(value: str) -> str:
    return value.strip().strip('"').strip("'")


def parse_frontmatter(text: str):
    """Return (frontmatter dict, body text). Handles simple YAML only."""
    if text.startswith("\ufeff"):
        text = text[1:]
    lines = text.splitlines()
    if not lines or lines[0].strip() != "---":
        return {}, text
    end = None
    for i in range(1, len(lines)):
        if lines[i].strip() in ("---", "..."):
            end = i
            break
    if end is None:
        return {}, text
    fm: dict[str, object] = {}
    key = None
    for line in lines[1:end]:
        if not line.strip() or line.lstrip().startswith("#"):
            continue
        stripped = line.strip()
        if stripped.startswith("- ") and key:
            item = clean(stripped[2:])
            current = fm.get(key)
            if not isinstance(current, list):
                current = [] if current in (None, "") else [str(current)]
            if item:
                current.append(item)
            fm[key] = current
            continue
        if line[:1].isspace():
            continue
        if ":" in line:
            k, v = line.split(":", 1)
            key = k.strip()
            fm[key] = clean(v)
    for k, v in list(fm.items()):
        if isinstance(v, str) and v.startswith("[") and v.endswith("]"):
            inner = v[1:-1].strip()
            fm[k] = [clean(x) for x in inner.split(",") if x.strip()] if inner else []
        elif isinstance(v, str) and v == "":
            fm[k] = ""
    body = "\n".join(lines[end + 1:])
    return fm, body


def infer_type(rel: Path, fm: dict) -> str:
    typ = fm.get("typ")
    if isinstance(typ, str) and typ.strip():
        return typ.strip()
    parts = rel.parts
    if len(parts) == 1:
        return "moc"
    top = parts[0]
    mapping = {
        "Projekte": "projekt", "Wissen": "wissen", "Vorlagen": "vorlage",
        "Quellen": "quelle", "Ergebnisse": "ergebnis", "Inbox": "inbox",
        "Daily": "daily", "OpenCode-Verlaeufe": "verlauf",
    }
    return mapping.get(top, "notiz")


def tags_text(fm: dict) -> str:
    tags = fm.get("tags")
    if isinstance(tags, list):
        return ", ".join(str(t) for t in tags if str(t).strip()) or "-"
    if isinstance(tags, str) and tags.strip():
        return tags.strip()
    return "-"


def escape_cell(value: str) -> str:
    return str(value).replace("|", "\\|").replace("\n", " ").strip()


def is_generated(rel: Path) -> bool:
    return rel.as_posix() in GENERATED_FILES


def is_excluded(rel: Path) -> bool:
    if is_generated(rel):
        return True
    if any(part in EXCLUDED_DIRS or part.startswith(".") for part in rel.parts[:-1]):
        return True
    name = rel.name
    if name.startswith("~$") or name.startswith("."):
        return True
    if ".bak" in name:
        return True
    return False


def build_entry(path: Path, vault: Path) -> dict:
    rel = path.relative_to(vault)
    text = path.read_text(encoding="utf-8", errors="replace")
    fm, body = parse_frontmatter(text)
    title = fm.get("title") if isinstance(fm.get("title"), str) else ""
    title = title.strip()
    if not title:
        for line in body.splitlines():
            m = H1_RE.match(line.strip())
            if m:
                title = m.group(1).strip()
                break
    if not title:
        title = path.stem
    links = len(LINK_RE.findall(body))
    updated = fm.get("updated") or fm.get("created") or "-"
    if isinstance(updated, list):
        updated = ", ".join(updated)
    return {
        "title": str(title),
        "path": rel.as_posix(),
        "typ": infer_type(rel, fm),
        "status": str(fm.get("status") or "-"),
        "tags": tags_text(fm),
        "updated": str(updated),
        "words": len(body.split()),
        "links": links,
        "area": rel.parts[0] if len(rel.parts) > 1 else "(Root)",
    }


def build_index(entries: list[dict], excluded: list[Path]) -> tuple[str, str]:
    by_area: dict[str, list[dict]] = {}
    for e in entries:
        by_area.setdefault(e["area"], []).append(e)

    areas = [a for a in AREA_ORDER if a in by_area]
    areas += sorted((a for a in by_area if a not in AREA_ORDER), key=str.casefold)

    overview = [
        "## Übersicht",
        "",
        "| Bereich | Dateien | Wörter |",
        "|---|---:|---:|",
    ]
    total_words = 0
    for area in areas:
        items = by_area[area]
        words = sum(i["words"] for i in items)
        total_words += words
        overview.append(f"| {escape_cell(area)} | {len(items)} | {words} |")
    overview.append(f"| **Gesamt** | **{len(entries)}** | **{total_words}** |")

    sections = []
    for area in areas:
        lines = [
            f"## {area}",
            "",
            "| Titel | Pfad | Typ | Status | Tags | Aktualisiert | Wörter | Links |",
            "|---|---|---|---|---|---|---:|---:|",
        ]
        for e in sorted(by_area[area], key=lambda x: x["path"].casefold()):
            lines.append(
                "| {title} | `{path}` | {typ} | {status} | {tags} | {updated} | {words} | {links} |".format(
                    title=escape_cell(e["title"]), path=escape_cell(e["path"]),
                    typ=escape_cell(e["typ"]), status=escape_cell(e["status"]),
                    tags=escape_cell(e["tags"]), updated=escape_cell(e["updated"]),
                    words=e["words"], links=e["links"],
                )
            )
        sections.append("\n".join(lines))

    core = "\n".join(overview) + "\n\n" + "\n\n".join(sections) + "\n"
    digest = hashlib.sha256(core.encode("utf-8")).hexdigest()[:12]
    header = (
        "<!-- generated by Tools/vault_index.py; do not edit by hand -->\n\n"
        "# Index\n\n"
        f"Erzeugt aus **{len(entries)}** indexierten Markdown-Dateien "
        f"({len(excluded)} ausgeschlossen). Version `{digest}`. "
        "Regenerieren mit `python Tools/vault_index.py --write`.\n\n"
    )
    return header + core, digest


def append_protokoll(vault: Path, entries_count: int, excluded_count: int,
                     digest: str, duration: float) -> None:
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
        f"| {datetime.now().strftime('%Y-%m-%d %H:%M')} | vault_index.py | "
        f"Index erzeugt/aktualisiert | Index.md, Protokoll.md | "
        f"{entries_count} Einträge, {excluded_count} ausgeschlossen, Version {digest} | "
        f"{duration:.2f} s |\n"
    )
    with path.open("a", encoding="utf-8", newline="\n") as f:
        f.write(row)


def main() -> int:
    start = time.perf_counter()
    args = sys.argv[1:]
    write = "--write" in args
    vault = Path(__file__).resolve().parent.parent
    if "--vault" in args:
        vault = Path(args[args.index("--vault") + 1]).resolve()

    all_md = sorted(
        (p for p in vault.rglob("*.md") if p.is_file()),
        key=lambda p: p.relative_to(vault).as_posix().casefold(),
    )
    rels = [(p, p.relative_to(vault)) for p in all_md]
    control = [rel for _, rel in rels if is_generated(rel)]
    excluded = [rel for _, rel in rels if is_excluded(rel) and not is_generated(rel)]
    indexed = [p for p, rel in rels if not is_excluded(rel)]
    entries = [build_entry(p, vault) for p in indexed]

    content, digest = build_index(entries, excluded)
    index_path = vault / "Index.md"
    old = index_path.read_text(encoding="utf-8", errors="replace") if index_path.exists() else None
    changed = old != content
    duration = time.perf_counter() - start

    print(f"Vault: {vault}")
    print(f"Markdown gesamt: {len(all_md)} | indexiert: {len(indexed)} | ausgeschlossen: {len(excluded)}")
    if excluded:
        print("Ausgeschlossen: " + ", ".join(p.as_posix() for p in excluded))
    if control:
        print("Steuerdateien (nicht indexiert): " + ", ".join(p.as_posix() for p in control))
    print(f"Index.md: {'würde erstellt/aktualisiert' if changed else 'unverändert'} (Version {digest}, {len(content)} Zeichen)")

    if not write:
        print("DRY-RUN: keine Dateien geschrieben. Mit --write anwenden.")
        return 0

    if changed:
        index_path.write_text(content, encoding="utf-8", newline="\n")
        append_protokoll(vault, len(entries), len(excluded), digest, duration)
        print("GESCHRIEBEN: Index.md aktualisiert, Protokoll.md um eine Zeile ergänzt.")
    else:
        print("KEINE ÄNDERUNG: Index.md unverändert, Protokoll.md nicht ergänzt.")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
