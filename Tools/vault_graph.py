#!/usr/bin/env python3
"""Deterministic link graph: ``Tools/graph.json`` from all indexed notes.

No AI, no network.  A second run without changes writes nothing.

    python Tools/vault_graph.py [--vault <Pfad>] [--write]
"""
from __future__ import annotations

import argparse
import hashlib
import json
import sys
from collections import defaultdict
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
import vault_index as vi  # noqa: E402
import vault_lint as vl  # noqa: E402
import vault_module as vm  # noqa: E402

GRAPH_NAME = "Tools/graph.json"


def build_graph(vault: Path) -> dict:
    files = sorted((p for p in vault.rglob("*.md") if p.is_file()
                    and not vi.is_excluded(p.relative_to(vault))),
                   key=lambda p: p.relative_to(vault).as_posix().casefold())
    stems: dict[str, list[str]] = defaultdict(list)
    paths: dict[str, str] = {}
    for p in files:
        rel = p.relative_to(vault).as_posix()
        paths[rel[:-3].casefold()] = rel
        stems[p.stem.casefold()].append(rel)
    nodes, edges = [], set()
    for p in files:
        rel = p.relative_to(vault).as_posix()
        entry = vi.build_entry(p, vault)
        _, body = vi.parse_frontmatter(p.read_text(encoding="utf-8", errors="replace"))
        for raw in vl.WIKILINK_RE.findall(vl.strip_code(body)):
            hits = vl.resolve_link(raw, set(), set(), stems, paths) or []
            if hits and hits[0] != rel:
                edges.add((rel, hits[0]))
        nodes.append({"id": rel, "titel": entry["title"], "bereich": entry["area"],
                      "typ": entry["typ"], "status": entry["status"], "woerter": entry["words"]})
    core = {"knoten": nodes, "kanten": [list(e) for e in sorted(edges)]}
    digest = hashlib.sha256(json.dumps(core, ensure_ascii=False, sort_keys=True).encode("utf-8")).hexdigest()[:12]
    return {"version": digest, **core}


def dump(graph: dict) -> str:
    rows = lambda items: ",\n".join("  " + json.dumps(i, ensure_ascii=False) for i in items)  # noqa: E731
    return (f'{{"version": "{graph["version"]}",\n"knoten": [\n{rows(graph["knoten"])}\n],\n'
            f'"kanten": [\n{rows(graph["kanten"])}\n]}}\n')


def main() -> int:
    sys.stdout.reconfigure(encoding="utf-8", errors="replace")
    ap = argparse.ArgumentParser(description="Link-Graph des Vaults")
    ap.add_argument("--vault")
    ap.add_argument("--write", action="store_true")
    a = ap.parse_args()
    vault = (Path(a.vault) if a.vault else Path(__file__).resolve().parent.parent).resolve()
    g = build_graph(vault)
    linked = {x for e in g["kanten"] for x in e}
    print(f"Graph: {len(g['knoten'])} Notizen, {len(g['kanten'])} Verbindungen, "
          f"{len(g['knoten']) - len(linked)} ohne Verbindung (Version {g['version']})")
    if not a.write:
        print("DRY-RUN: keine Dateien geschrieben. Mit --write anwenden.")
    elif vm.write_if_changed(vault / GRAPH_NAME, dump(g)):
        print(f"GESCHRIEBEN: {GRAPH_NAME}")
    else:
        print(f"KEINE ÄNDERUNG: {GRAPH_NAME} unverändert.")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
