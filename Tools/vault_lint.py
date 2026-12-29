#!/usr/bin/env python3
"""Deterministic lint and weekly re-read list for the Second Brain vault.

Reads Markdown notes only (no AI, no network, no file changes except with
``--write``).  Checks contradictions (marked sections), ghost links, orphans,
stubs, required fields of agent-generated notes, missing sources, duplicates,
stale facts and builds the weekly re-read list plus junk metrics.

Usage:
    python Tools/vault_lint.py                  # dry-run, print summary
    python Tools/vault_lint.py --write          # write Lint-Bericht.md + Protokoll line
    python Tools/vault_lint.py --stale-days 180 --recent-days 7 --dup-threshold 0.8

Idempotent: a second --write run without changes leaves Lint-Bericht.md
unchanged and does not append a new line to Protokoll.md.
"""
from __future__ import annotations

import hashlib
import re
import sys
import time
from collections import defaultdict
from datetime import date, datetime, timedelta
from itertools import combinations
from pathlib import Path

sys.stdout.reconfigure(encoding="utf-8", errors="replace")

import vault_index as vi

REPORT_NAME = "Lint-Bericht.md"
ROOT_META = {"Willkommen.md", "Gedaechtnis.md", "AGENTS.md"}
MOC_NAMES = {"Projekte.md", "Wissen.md", "Programmierung-CSharp.md"}
INACTIVE_PROJECT_STATUS = {"abgeschlossen", "archiviert", "umgesetzt", "inaktiv", "veraltet"}
FENCE_RE = re.compile(r"```.*?```|~~~.*?~~~", re.S)
INLINE_CODE_RE = re.compile(r"`[^`\n]*`")
COMMENT_RE = re.compile(r"<!--.*?-->", re.S)
WIKILINK_RE = re.compile(r"!?\[\[([^\[\]\n]+?)\]\]")
H1_RE = vi.H1_RE
DATE_RE = re.compile(r"(\d{4})-(\d{2})-(\d{2})")
WORD_RE = re.compile(r"[a-z0-9äöüß]+")
WIDERSPRUCH_RE = re.compile(r"^##\s+.*widerspruch", re.I | re.M)
WHITESPACE_RE = re.compile(r"\s+")


def is_ignored_dir(rel: Path) -> bool:
    return any(p in vi.EXCLUDED_DIRS or p.startswith(".") for p in rel.parts[:-1])


def parse_date(value) -> date | None:
    if isinstance(value, list):
        value = value[0] if value else ""
    if not value:
        return None
    m = DATE_RE.search(str(value))
    if not m:
        return None
    try:
        return date(int(m.group(1)), int(m.group(2)), int(m.group(3)))
    except ValueError:
        return None


def fm_value(fm: dict, key: str) -> str:
    value = fm.get(key)
    if isinstance(value, list):
        return ", ".join(str(v) for v in value)
    return str(value or "").strip()


def clean_body(text: str) -> str:
    if text.startswith("\ufeff"):
        text = text[1:]
    return text


def strip_code(text: str) -> str:
    text = FENCE_RE.sub("", text)
    text = COMMENT_RE.sub("", text)
    text = INLINE_CODE_RE.sub("", text)
    return text


def resolve_link(raw: str, files_cf: set[str], dirs_cf: set[str],
                md_stems: dict[str, list[str]], md_paths: dict[str, str]) -> list[str] | None:
    """Return matching note paths, or None when the target exists as attachment/dir.

    Returns an empty list for an unresolved target (ghost link).
    """
    target = re.split(r"\\?\|", raw, maxsplit=1)[0]
    target = target.split("#", 1)[0].strip().replace("\\", "/")
    target = target.lstrip("./")
    if not target.strip("/"):
        return None
    trailing_slash = target.endswith("/")
    target = target.strip("/")
    cf = target.casefold()
    # Obsidian resolves note links before attachments/directories.
    md_cf = cf[:-3] if cf.endswith(".md") else cf
    if "/" in md_cf:
        if md_cf in md_paths:
            return [md_paths[md_cf]]
        suffix = "/" + md_cf
        matches = sorted(p for p, rel in md_paths.items() if p.endswith(suffix))
        if matches:
            return matches
    else:
        matches = sorted(md_stems.get(md_cf, []))
        if matches:
            return matches
    if trailing_slash or cf in dirs_cf:
        return None
    if cf in files_cf:
        return None
    return []


def shingles(body: str, n: int = 3) -> set[str]:
    words = WORD_RE.findall(body.lower())
    if len(words) < n:
        return set()
    return {" ".join(words[i:i + n]) for i in range(len(words) - n + 1)}


def is_index_like(rel: str) -> bool:
    if rel in ROOT_META:
        return True
    # Daily notes are day navigation/logs, not content backlinks (Phase 5a).
    if rel.startswith("Daily/"):
        return True
    name = rel.rsplit("/", 1)[-1]
    return name in MOC_NAMES and rel.count("/") <= 1


def lint_vault(vault: Path, stale_days: int = 180, recent_days: int = 7,
               dup_threshold: float = 0.8, min_isolated_words: int = 150) -> dict:
    vault = vault.resolve()
    today = date.today()

    # --- file inventory -----------------------------------------------------
    all_md: list[str] = []
    for p in vault.rglob("*.md"):
        if p.is_file():
            all_md.append(p.relative_to(vault).as_posix())
    all_md.sort(key=str.casefold)

    # Generated weekly escalation report (Phase 5) is a control/report file, not
    # a knowledge note; keep it resolvable as link target but out of the counts.
    extra_generated: set[str] = set()
    if "Inbox/Eskalation.md" in all_md:
        try:
            head = (vault / "Inbox" / "Eskalation.md").read_text(
                encoding="utf-8", errors="replace")[:700]
        except OSError:
            head = ""
        if "generated by Tools/vault_runner.py" in head:
            extra_generated.add("Inbox/Eskalation.md")
    generated = [r for r in all_md if r in vi.GENERATED_FILES or r in extra_generated]
    content = [r for r in all_md if not vi.is_excluded(Path(r)) and r not in extra_generated]
    archive = [r for r in content if r.startswith("OpenCode-Verlaeufe/")]
    templates = [r for r in content if r.startswith("Vorlagen/")]
    # Phase 4: immutable raw sources (Quellen/raw/) and working drafts
    # (Ergebnisse/) stay indexable/link-resolvable but are not maintained notes;
    # drafts are reviewed via the approval queue, not linted as knowledge.
    raw_sources = [r for r in content if r.startswith("Quellen/raw/")]
    drafts = [r for r in content if r.startswith("Ergebnisse/")]
    excluded_from_active = set(raw_sources) | set(drafts)
    active = [r for r in content if r not in archive and r not in templates
              and r not in excluded_from_active]
    active_set = set(active)

    # targets for wikilink resolution (includes templates and generated files)
    md_stems: dict[str, list[str]] = defaultdict(list)
    md_paths: dict[str, str] = {}
    for r in all_md:
        if vi.is_excluded(Path(r)) and r not in vi.GENERATED_FILES:
            continue
        no_ext = r[:-3].casefold()
        md_paths[no_ext] = r
        md_stems[Path(r).stem.casefold()].append(r)
    files_cf: set[str] = set()
    dirs_cf: set[str] = set()
    for dp, dn, fn in os_walk(vault):
        rel_dir = Path(dp).relative_to(vault)
        if rel_dir.parts and (rel_dir.parts[0] in {".obsidian", "Tools"}):
            continue
        for d in dn:
            if d in {".obsidian", "Tools"}:
                continue
            dirs_cf.add((rel_dir / d).as_posix().casefold())
        for f in fn:
            rp = (rel_dir / f).as_posix() if rel_dir.parts else f
            files_cf.add(rp.casefold())
            files_cf.add(f.casefold())

    # --- parse notes --------------------------------------------------------
    notes: dict[str, dict] = {}
    for rel in content:
        p = vault / rel
        raw = p.read_text(encoding="utf-8", errors="replace")
        raw = clean_body(raw)
        fm, body = vi.parse_frontmatter(raw)
        title = fm_value(fm, "title")
        if not title:
            for line in body.splitlines():
                m = H1_RE.match(line.strip())
                if m:
                    title = m.group(1).strip()
                    break
        if not title:
            title = Path(rel).stem
        source_val = fm_value(fm, "source") or fm_value(fm, "quelle")
        has_source = bool(source_val) or "[[Quellen" in body or bool(
            re.search(r"Quellen[/\\]raw", body))
        agent = fm_value(fm, "agent_generated").casefold() == "true"
        review_date = None
        review_key = ""
        for key in ("last_reviewed", "updated", "created", "stand"):
            d = parse_date(fm.get(key))
            if d:
                review_date, review_key = d, key
                break
        if review_date is None:
            review_date, review_key = date.fromtimestamp(p.stat().st_mtime), "mtime"
        status = fm_value(fm, "status").casefold()
        words = len(body.split())
        notes[rel] = {
            "rel": rel, "fm": fm, "body": body, "raw": raw, "title": title,
            "words": words, "has_source": has_source, "agent": agent,
            "review_date": review_date, "review_key": review_key,
            "date_missing": not any(fm.get(k) for k in (
                "last_reviewed", "updated", "created", "stand")),
            "status": status, "outlinks": [], "out_raw": 0,
        }

    # --- links --------------------------------------------------------------
    inbound_active: dict[str, set[str]] = defaultdict(set)
    inbound_content: dict[str, set[str]] = defaultdict(set)
    ghost_active: dict[str, dict] = defaultdict(lambda: {"count": 0, "refs": set()})
    ghost_archive: dict[str, int] = defaultdict(int)
    ghost_archive_refs: dict[str, set[str]] = defaultdict(set)

    for rel in content:
        note = notes[rel]
        scan = strip_code(note["body"])
        for m in WIKILINK_RE.finditer(scan):
            raw_link = m.group(1)
            note["out_raw"] += 1
            resolved = resolve_link(raw_link, files_cf, dirs_cf, md_stems, md_paths)
            target = re.split(r"\\?\|", raw_link, maxsplit=1)[0]
            target = target.split("#", 1)[0].strip().replace("\\", "/").lstrip("./").strip("/")
            if resolved:
                for tgt in resolved:
                    note["outlinks"].append(tgt)
                    if tgt in notes and tgt != rel:
                        if rel in active_set:
                            inbound_active[tgt].add(rel)
                            inbound_content[tgt].add(rel)
            elif resolved == [] and target:
                if rel in active_set:
                    entry = ghost_active[target]
                    entry["count"] += 1
                    entry["refs"].add(rel)
                elif rel.startswith("OpenCode-Verlaeufe/"):
                    ghost_archive[target] += 1
                    ghost_archive_refs[target].add(rel)

    # Generated navigation (Leitstand.md, Phase 5a) counts as an inbound link
    # for orphan and agent-note checks, but not as a content backlink for the
    # "isolated important pages" list.
    leitstand_path = vault / "Leitstand.md"
    if leitstand_path.is_file():
        lscan = strip_code(clean_body(leitstand_path.read_text(encoding="utf-8", errors="replace")))
        for m in WIKILINK_RE.finditer(lscan):
            resolved = resolve_link(m.group(1), files_cf, dirs_cf, md_stems, md_paths)
            if resolved:
                for tgt in resolved:
                    if tgt in notes:
                        inbound_active[tgt].add("Leitstand.md")

    # --- checks -------------------------------------------------------------
    contradictions = []
    for rel in active:
        text = notes[rel]["raw"]
        for m in WIDERSPRUCH_RE.finditer(text):
            line_no = text.count("\n", 0, m.start()) + 1
            contradictions.append({"file": rel, "line": line_no, "heading": m.group(0).strip()})

    ghosts = []
    for target in sorted(ghost_active, key=str.casefold):
        entry = ghost_active[target]
        refs = sorted(entry["refs"], key=str.casefold)
        ghosts.append({
            "target": target, "occurrences": entry["count"], "refs": refs,
            "recurring": len(refs) >= 2,
        })

    orphans = sorted(
        (r for r in active if not inbound_active.get(r)),
        key=str.casefold,
    )

    stubs = []
    for rel in sorted(active, key=str.casefold):
        note = notes[rel]
        if note["words"] == 0 or (note["words"] < 30 and (
                not note["has_source"] or note["out_raw"] == 0)):
            stubs.append({
                "file": rel, "words": note["words"],
                "has_source": note["has_source"], "links": note["out_raw"],
            })

    agent_missing = []
    for rel in sorted(active, key=str.casefold):
        note = notes[rel]
        if not note["agent"]:
            continue
        fm = note["fm"]
        missing = []
        if not fm_value(fm, "source") and not fm_value(fm, "quelle"):
            missing.append("source")
        if not fm_value(fm, "created"):
            missing.append("created")
        tags = fm.get("tags")
        if not tags or (isinstance(tags, list) and not any(str(t).strip() for t in tags)):
            missing.append("tags")
        if not inbound_active.get(rel):
            missing.append("eingehender Link")
        if missing:
            agent_missing.append({"file": rel, "missing": missing})

    without_source = sorted(
        (r for r in active if not notes[r]["has_source"] and notes[r]["words"] > 0),
        key=str.casefold,
    )
    # content notes = active notes without meta/root files and MOCs
    content_notes = [
        r for r in active
        if r not in ROOT_META and not is_index_like(r) and notes[r]["words"] > 0
    ]

    # duplicates
    exact_groups: dict[str, list[str]] = defaultdict(list)
    for rel in active:
        if notes[rel]["words"] == 0:
            continue
        norm = WHITESPACE_RE.sub(" ", notes[rel]["body"].strip().casefold())
        if norm:
            exact_groups[hashlib.sha256(norm.encode("utf-8")).hexdigest()].append(rel)
    exact_dups = []
    exact_pairs: set[tuple[str, str]] = set()
    for files in exact_groups.values():
        if len(files) > 1:
            files = sorted(files, key=str.casefold)
            exact_dups.append({"files": files, "words": notes[files[0]]["words"]})
            for a, b in combinations(files, 2):
                exact_pairs.add((a, b))

    near_dups = []
    shingle_sets = {}
    for rel in active:
        if notes[rel]["words"] >= 30:
            shingle_sets[rel] = shingles(notes[rel]["body"])
    candidates = sorted(shingle_sets, key=str.casefold)
    for a, b in combinations(candidates, 2):
        if (a, b) in exact_pairs:
            continue
        A, B = shingle_sets[a], shingle_sets[b]
        if not A or not B:
            continue
        if min(len(A), len(B)) / max(len(A), len(B)) < dup_threshold:
            continue
        inter = len(A & B)
        if not inter:
            continue
        sim = inter / len(A | B)
        if sim >= dup_threshold:
            near_dups.append({"a": a, "b": b, "similarity": sim})
    near_dups.sort(key=lambda x: (-x["similarity"], x["a"].casefold(), x["b"].casefold()))

    title_groups: dict[str, list[str]] = defaultdict(list)
    for rel in active:
        if notes[rel]["words"] == 0:
            continue
        title_groups[WHITESPACE_RE.sub(" ", notes[rel]["title"].strip().casefold())].append(rel)
    same_title = []
    for files in title_groups.values():
        if len(files) > 1:
            files = sorted(files, key=str.casefold)
            for a, b in combinations(files, 2):
                if (a, b) in exact_pairs:
                    continue
                if any((a == n["a"] and b == n["b"]) for n in near_dups):
                    continue
                same_title.append({"a": a, "b": b, "title": notes[a]["title"]})
    same_title.sort(key=lambda x: (x["title"].casefold(), x["a"].casefold(), x["b"].casefold()))

    # stale facts
    cutoff = today - timedelta(days=stale_days)
    stale = []
    for rel in sorted(active, key=str.casefold):
        note = notes[rel]
        if note["review_date"] < cutoff or note["status"] in {"veraltet", "überholt"}:
            stale.append({
                "file": rel, "date": note["review_date"].isoformat(),
                "days": (today - note["review_date"]).days,
                "key": note["review_key"], "status": note["status"] or "-",
            })

    # active projects and their linked old notes
    active_projects = []
    for rel in sorted(active, key=str.casefold):
        if not rel.startswith("Projekte/") or Path(rel).name == "Projekte.md":
            continue
        status = notes[rel]["status"]
        if status not in INACTIVE_PROJECT_STATUS:
            active_projects.append(rel)
    project_old = {}
    for proj in active_projects:
        for tgt in sorted(set(notes[proj]["outlinks"]), key=str.casefold):
            if tgt not in active_set or tgt == proj or is_index_like(tgt):
                continue
            tnote = notes[tgt]
            if tnote["review_date"] < cutoff:
                project_old[(proj, tgt)] = {
                    "project": proj, "target": tgt,
                    "date": tnote["review_date"].isoformat(),
                    "days": (today - tnote["review_date"]).days,
                }
    project_old_list = sorted(project_old.values(), key=lambda x: (x["project"].casefold(), x["target"].casefold()))

    # re-read list
    recent_cutoff = today - timedelta(days=recent_days)
    changed = []
    for rel in active:
        note = notes[rel]
        if note["words"] == 0:
            continue
        if note["review_date"] >= recent_cutoff:
            changed.append({
                "file": rel, "date": note["review_date"].isoformat(),
                "key": note["review_key"], "words": note["words"],
                "title": note["title"],
            })
    changed.sort(key=lambda x: (x["date"], x["file"]), reverse=True)

    isolated = []
    for rel in content_notes:
        if is_index_like(rel):
            continue
        if notes[rel]["words"] < min_isolated_words:
            continue
        own_inbound = len(inbound_content.get(rel, set()))
        content_inbound = len({s for s in inbound_content.get(rel, set()) if not is_index_like(s)})
        if content_inbound == 0:
            isolated.append({
                "file": rel, "words": notes[rel]["words"],
                "inbound_total": own_inbound,
            })
    isolated.sort(key=lambda x: (-x["words"], x["file"].casefold()))

    active_count = len(active)
    nonempty_active = sum(1 for r in active if notes[r]["words"] > 0)
    metrics = {
        "active": active_count,
        "nonempty_active": nonempty_active,
        "archive": len(archive),
        "templates": len(templates),
        "raw_sources": len(raw_sources),
        "drafts": len(drafts),
        "generated": len(generated),
        "total_md": len(content),
        "orphans": len(orphans),
        "orphan_share": len(orphans) / active_count if active_count else 0.0,
        "stubs": len(stubs),
        "without_source": len(without_source),
        "without_source_share": len(without_source) / nonempty_active if nonempty_active else 0.0,
        "duplicate_exact": len(exact_dups),
        "duplicate_near": len(near_dups),
        "duplicate_title": len(same_title),
        "contradictions": len(contradictions),
        "ghost_targets": len(ghosts),
        "ghost_occurrences": sum(g["occurrences"] for g in ghosts),
        "ghost_recurring": sum(1 for g in ghosts if g["recurring"]),
        "archive_ghost_targets": len(ghost_archive),
        "agent_missing": len(agent_missing),
        "stale": len(stale),
        "project_old": len(project_old_list),
        "isolated": len(isolated),
        "changed": len(changed),
    }
    return {
        "vault": str(vault), "today": today.isoformat(),
        "stale_days": stale_days, "recent_days": recent_days,
        "dup_threshold": dup_threshold, "min_isolated_words": min_isolated_words,
        "scope": {
            "active": active, "archive": len(archive), "templates": len(templates),
            "generated": generated, "total_md": len(all_md),
        },
        "notes": notes,
        "contradictions": contradictions,
        "ghosts": ghosts,
        "ghost_archive": {
            "targets": len(ghost_archive),
            "occurrences": sum(ghost_archive.values()),
            "top": sorted(
                ({"target": t, "count": c, "refs": len(ghost_archive_refs[t])}
                 for t, c in ghost_archive.items()),
                key=lambda x: (-x["count"], x["target"].casefold()))[:5],
        },
        "orphans": orphans,
        "stubs": stubs,
        "agent_missing": agent_missing,
        "without_source": without_source,
        "exact_dups": exact_dups,
        "near_dups": near_dups,
        "same_title": same_title,
        "stale": stale,
        "active_projects": active_projects,
        "project_old": project_old_list,
        "reread": {"changed": changed, "isolated": isolated},
        "metrics": metrics,
        "inbound": {k: sorted(v, key=str.casefold) for k, v in inbound_active.items()},
    }


def os_walk(vault: Path):
    import os
    return os.walk(vault)


def esc(value: str) -> str:
    return str(value).replace("|", "\\|").replace("\n", " ").strip()


def build_report(res: dict) -> str:
    m = res["metrics"]
    lines: list[str] = [
        "<!-- generated by Tools/vault_lint.py; do not edit by hand -->",
        "",
        "# Lint-Bericht (Woche / Wiederlesen)",
        "",
        f"Stand: {res['today']} · Regenerieren: `python Tools/vault_lint.py --write` · "
        "deterministisch, ohne KI.",
        "",
        f"Geprüft: **{m['active']} aktive Notizen** ({m['nonempty_active']} nicht leer) · "
        f"Archiv `OpenCode-Verlaeufe/`: {m['archive']} (separat, nicht gewertet) · "
        f"Vorlagen: {m['templates']} · Rohquellen `Quellen/raw/`: {m['raw_sources']} · "
        f"Entwürfe `Ergebnisse/`: {m['drafts']} · "
        f"Markdown gesamt ohne Steuerdateien: {m['total_md']}.",
        "",
        "## Kurzstatus",
        "",
        "| Prüfung | Anzahl | Bewertung |",
        "|---|---:|---|",
        f"| Widersprüche (markierter Abschnitt) | {m['contradictions']} | {'offen' if m['contradictions'] else 'ok'} |",
        f"| Ghost-Links (aktive Notizen) | {m['ghost_targets']} Ziele / {m['ghost_occurrences']} Vorkommen | {'offen' if m['ghost_targets'] else 'ok'} |",
        f"| Waisen (ohne eingehenden Link) | {m['orphans']} | {'offen' if m['orphans'] else 'ok'} |",
        f"| Stubs | {m['stubs']} | {'offen' if m['stubs'] else 'ok'} |",
        f"| Agent-Notizen mit fehlendem Pflichtfeld | {m['agent_missing']} | {'offen' if m['agent_missing'] else 'ok'} |",
        f"| Notizen ohne Quelle | {m['without_source']} | Kennzahl |",
        f"| Dubletten (exakt / ähnlich / gleicher Titel) | {m['duplicate_exact']} / {m['duplicate_near']} / {m['duplicate_title']} | {'offen' if (m['duplicate_exact'] or m['duplicate_near']) else 'ok'} |",
        f"| Veraltete Fakten (älter als {res['stale_days']} Tage) | {m['stale']} | {'offen' if m['stale'] else 'ok'} |",
        f"| Mit aktiven Projekten verlinkte Alt-Notizen | {m['project_old']} | {'offen' if m['project_old'] else 'ok'} |",
        "",
        "Hinweis: Ghost-Links im Archiv `OpenCode-Verlaeufe/` werden separat gezählt "
        f"({res['ghost_archive']['targets']} Ziele / {res['ghost_archive']['occurrences']} Vorkommen) "
        "und nicht als Fehler gewertet (Chat-Rauschen, nur nachrangige Fundstelle).",
        "",
        "## Junk-Kennzahlen",
        "",
        "| Kennzahl | Wert | Definition |",
        "|---|---:|---|",
        f"| Waisenanteil | {m['orphan_share'] * 100:.1f} % ({m['orphans']}/{m['active']}) | aktive Notizen ohne eingehenden Wikilink aus aktiven Notizen |",
        f"| Stub-Anzahl | {m['stubs']} | 0 Wörter oder < 30 Wörter ohne Quelle bzw. ohne ausgehenden Link |",
        f"| Anteil ohne Quelle | {m['without_source_share'] * 100:.1f} % ({m['without_source']}/{m['nonempty_active']}) | nichtleere aktive Notizen ohne `source`/`quelle`, `[[Quellen…]]` oder `Quellen/raw` |",
        f"| Dublettenverdacht | {m['duplicate_exact'] + m['duplicate_near']} Paare (+ {m['duplicate_title']} gleicher Titel) | exakte normalisierte Gleichheit bzw. 3-Wort-Shingle-Jaccard ≥ {res['dup_threshold']:.2f} |",
        f"| Alte ungelesene Notizen mit aktivem Projektbezug | {m['project_old']} | von aktiven Projektnotizen verlinkte Notizen, älter als {res['stale_days']} Tage |",
        f"| Geänderte Notizen (letzte {res['recent_days']} Tage) | {m['changed']} | Wiederlese-Kandidaten (Datum `updated`/`created`/`stand`) |",
        f"| Isolierte wichtige Seiten | {m['isolated']} | inhaltlich nicht von MOC-Notizen verlinkt, ≥ {res['min_isolated_words']} Wörter |",
        "",
    ]

    def section(title: str, items: list[str], empty: str = "Keine.") -> None:
        lines.append(f"## {title}")
        lines.append("")
        if items:
            lines.extend(items)
        else:
            lines.append(empty)
        lines.append("")

    section("Widersprüche (markierte Abschnitte)", [
        f"- `{c['file']}` Zeile {c['line']}: {c['heading']}" for c in res["contradictions"]
    ])
    section("Ghost-Links (aktive Notizen)", [
        f"- `{g['target']}` – {g['occurrences']} Vorkommen in {len(g['refs'])} Notiz(en)"
        + (" **(wiederkehrender Begriff → fehlende Seite?)**" if g["recurring"] else "")
        + ": " + ", ".join(f"`{r}`" for r in g["refs"][:5])
        + (" …" if len(g["refs"]) > 5 else "")
        for g in res["ghosts"]
    ])
    section("Waisen (ohne eingehenden Link)", [
        f"- `{r}`" for r in res["orphans"]
    ])
    section("Stubs", [
        f"- `{s['file']}` – {s['words']} Wörter, Quelle: {'ja' if s['has_source'] else 'nein'}, ausgehende Links: {s['links']}"
        for s in res["stubs"]
    ])
    section("Agent-Notizen mit fehlendem Pflichtfeld", [
        f"- `{a['file']}` – fehlt: {', '.join(a['missing'])}" for a in res["agent_missing"]
    ])
    section("Dubletten", (
        [f"- **exakt**: " + ", ".join(f"`{f}`" for f in d["files"]) + f" ({d['words']} Wörter)" for d in res["exact_dups"]]
        + [f"- **ähnlich** ({d['similarity']:.2f}): `{d['a']}` ↔ `{d['b']}`" for d in res["near_dups"]]
        + [f"- **gleicher Titel** „{esc(d['title'])}“: `{d['a']}` ↔ `{d['b']}`" for d in res["same_title"]]
    ))
    section("Veraltete Fakten", [
        f"- `{s['file']}` – {s['date']} ({s['days']} Tage, {s['key']}), Status: {s['status']}" for s in res["stale"]
    ])
    section("Mit aktiven Projekten verlinkte Alt-Notizen", [
        f"- `{p['target']}` (verlinkt von `{p['project']}`) – {p['date']} ({p['days']} Tage)"
        for p in res["project_old"]
    ])
    lines.append("## Wiederlese-Liste")
    lines.append("")
    lines.append("### Geänderte Notizen (letzte Tage)")
    lines.append("")
    if res["reread"]["changed"]:
        for c in res["reread"]["changed"]:
            lines.append(f"- `{c['file']}` – {c['date']} ({c['key']}), {c['words']} Wörter")
    else:
        lines.append("Keine.")
    lines.append("")
    lines.append("### Isolierte wichtige Seiten (kein inhaltlicher Backlink)")
    lines.append("")
    if res["reread"]["isolated"]:
        for i in res["reread"]["isolated"]:
            lines.append(
                f"- `{i['file']}` – {i['words']} Wörter, eingehende Links gesamt: {i['inbound_total']}")
    else:
        lines.append("Keine.")
    lines.append("")
    lines.append("### Mit aktiven Projekten verlinkte Alt-Notizen")
    lines.append("")
    if res["project_old"]:
        for p in res["project_old"]:
            lines.append(f"- `{p['target']}` (von `{p['project']}`) – {p['date']}")
    else:
        lines.append(f"Keine (Schwelle {res['stale_days']} Tage).")
    lines.append("")
    lines.append("## Seiten ohne Quelle")
    lines.append("")
    if res["without_source"]:
        lines.append(", ".join(f"`{r}`" for r in res["without_source"]))
    else:
        lines.append("Keine.")
    lines.append("")
    lines.append("## Nächste Schritte")
    lines.append("")
    lines.append("- Geänderte und isolierte Notizen lesen, danach `last_reviewed` setzen (nach Freigabe) "
                 "und Verlinkung/Aktualisierung vorschlagen.")
    lines.append("- Widersprüche, Ghost-Links und Dubletten als Vorschlag/Regel-Diff in `Inbox/` oder "
                 "`Ergebnisse/` vorbereiten; keine handgeschriebenen Notizen ohne Freigabe ändern.")
    lines.append("- Nach Korrekturen: `python Tools/vault_index.py --write`, "
                 "`qmd update`, `qmd embed`, Lint erneut laufen lassen.")
    lines.append("")
    return "\n".join(lines)


def append_protokoll(vault: Path, res: dict, duration: float) -> None:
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
    m = res["metrics"]
    row = (
        f"| {datetime.now().strftime('%Y-%m-%d %H:%M')} | vault_lint.py | "
        f"Lint + Wiederlese-Liste erzeugt | Lint-Bericht.md, Protokoll.md | "
        f"{m['contradictions']} Widersprüche, {m['ghost_targets']} Ghost-Ziele, "
        f"{m['orphans']} Waisen, {m['stubs']} Stubs, {m['without_source']} ohne Quelle, "
        f"{m['duplicate_exact'] + m['duplicate_near']} Dubletten, {m['stale']} veraltet | "
        f"{duration:.2f} s |\n"
    )
    with path.open("a", encoding="utf-8", newline="\n") as f:
        f.write(row)


def print_summary(res: dict) -> None:
    m = res["metrics"]
    print(f"Vault: {res['vault']}")
    print(f"Aktive Notizen: {m['active']} ({m['nonempty_active']} nicht leer) | "
          f"Archiv: {m['archive']} | Vorlagen: {m['templates']} | "
          f"Steuerdateien (nicht geprüft): {m['generated']} | "
          f"Markdown gesamt ohne Steuerdateien: {m['total_md']}")
    print(f"Widersprüche: {m['contradictions']} | Ghost-Ziele: {m['ghost_targets']} "
          f"({m['ghost_occurrences']} Vorkommen, davon {m['ghost_recurring']} wiederkehrend) | "
          f"Archiv-Ghosts: {res['ghost_archive']['targets']} Ziele")
    print(f"Waisen: {m['orphans']} | Stubs: {m['stubs']} | Agent-Pflichtfelder fehlen: {m['agent_missing']}")
    print(f"Ohne Quelle: {m['without_source']}/{m['nonempty_active']} "
          f"({m['without_source_share'] * 100:.1f} %) | "
          f"Dubletten exakt/ähnlich/Titel: {m['duplicate_exact']}/{m['duplicate_near']}/{m['duplicate_title']}")
    print(f"Veraltet (>{res['stale_days']} Tage): {m['stale']} | "
          f"Projekt-Alt-Notizen: {m['project_old']} | "
          f"Geändert (letzte {res['recent_days']} Tage): {m['changed']} | "
          f"Isoliert: {m['isolated']}")
    if res["contradictions"]:
        print("  Widersprüche: " + ", ".join(c["file"] for c in res["contradictions"]))
    if res["ghosts"]:
        print("  Ghost-Ziele: " + ", ".join(f"{g['target']} ({len(g['refs'])})" for g in res["ghosts"][:12])
              + (" …" if len(res["ghosts"]) > 12 else ""))
    if res["orphans"]:
        print("  Waisen: " + ", ".join(res["orphans"]))
    if res["stubs"]:
        print("  Stubs: " + ", ".join(s["file"] for s in res["stubs"]))
    if res["agent_missing"]:
        print("  Agent-Pflichtfelder: " + ", ".join(
            f"{a['file']} ({', '.join(a['missing'])})" for a in res["agent_missing"]))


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

    res = lint_vault(vault, stale_days=stale_days, recent_days=recent_days,
                     dup_threshold=dup_threshold, min_isolated_words=min_isolated)
    report = build_report(res)
    report_path = vault / REPORT_NAME
    old = report_path.read_text(encoding="utf-8", errors="replace") if report_path.exists() else None
    changed = old != report
    duration = time.perf_counter() - start

    print_summary(res)
    print(f"{REPORT_NAME}: {'würde erstellt/aktualisiert' if changed else 'unverändert'} "
          f"({len(report)} Zeichen)")
    if not write:
        print("DRY-RUN: keine Dateien geschrieben. Mit --write anwenden.")
        return 0
    if changed:
        report_path.write_text(report, encoding="utf-8", newline="\n")
        append_protokoll(vault, res, duration)
        print(f"GESCHRIEBEN: {REPORT_NAME} aktualisiert, Protokoll.md um eine Zeile ergänzt.")
    else:
        print(f"KEINE ÄNDERUNG: {REPORT_NAME} unverändert, Protokoll.md nicht ergänzt.")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
