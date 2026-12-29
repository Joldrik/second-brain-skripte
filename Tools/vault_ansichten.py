#!/usr/bin/env python3
"""Search and graph pages for the local web app (no JavaScript, read-only)."""
from __future__ import annotations

import html
import json
import math
import re
import subprocess
import sys
import threading
from collections import Counter, defaultdict
from pathlib import Path
from urllib.parse import quote, unquote, urlencode

sys.path.insert(0, str(Path(__file__).resolve().parent))
import vault_details as vd  # noqa: E402
import vault_graph as vg  # noqa: E402
import vault_index as vi  # noqa: E402
import vault_module as vm  # noqa: E402

COLORS = {"Projekte": "#c2571a", "Wissen": "#1f5f8b", "Quellen": "#1c6b3a", "Daily": "#7a5ea8", "Ergebnisse": "#8a5a00",
          "Inbox": "#9b2226", "Vorlagen": "#5b6770", "OpenCode-Verlaeufe": "#8b98a3", "(Root)": "#16324a"}
VIEWS = (("netz", "Netz"), ("bereiche", "Bereiche"), ("nachbarn", "Nachbarschaft"), ("lose", "Ohne Verbindung"))
LOCK = threading.Lock()
LAYOUT: dict[tuple, dict] = {}


def esc(value) -> str:
    return html.escape(str(value), quote=True)


# --- search -------------------------------------------------------------------
def text_search(vault: Path, query: str, limit: int) -> list[dict]:
    terms = [t for t in re.findall(r"\w+", query.casefold()) if len(t) > 1]
    hits = []
    for p in vault.rglob("*.md") if terms else []:
        rel = p.relative_to(vault)
        if vi.is_excluded(rel):
            continue
        lines = p.read_text(encoding="utf-8", errors="replace").splitlines()
        low = "\n".join(lines).casefold()
        if not all(t in low or t in rel.as_posix().casefold() for t in terms):
            continue
        best = max(range(len(lines)), key=lambda i: (sum(t in lines[i].casefold() for t in terms), -i), default=0)
        score = sum(math.log1p(low.count(t)) + 3 * (t in p.stem.casefold()) for t in terms)
        hits.append({"datei": rel.as_posix(), "zeile": best + 1, "wert": score})
    top = max((h["wert"] for h in hits), default=1) or 1
    for h in hits:
        h["wert"] /= top
    return sorted(hits, key=lambda h: (-h["wert"], h["datei"]))[:limit]


def qmd_search(vault: Path, query: str, mode: str, limit: int) -> list[dict] | None:
    cmd = vm.qmd_command()
    if not cmd:
        return None
    sub = "vsearch" if mode == "bedeutung" else "search"
    try:
        r = subprocess.run([*cmd, sub, query, "--json", "-n", str(limit * 2)], cwd=vault, capture_output=True, text=True,
                           encoding="utf-8", errors="replace", stdin=subprocess.DEVNULL, timeout=60, creationflags=vm.NO_WINDOW)
        rows = json.loads(r.stdout[r.stdout.index("["):])
    except (OSError, ValueError, subprocess.TimeoutExpired):
        return None
    out = []
    for x in rows:
        rel = unquote(str(x.get("file", ""))).removeprefix("qmd://").partition("/")[2]
        p = (vault / rel).resolve()
        # the search index may belong to another vault: show only own, allowed notes
        if rel and p.is_relative_to(vault.resolve()) and p.is_file() and not vi.is_excluded(Path(rel)):
            out.append({"datei": rel, "zeile": max(1, int(x.get("line") or 1)), "wert": float(x.get("score") or 0)})
    return out


def search(vault: Path, query: str, mode: str, limit: int = 8) -> tuple[list[dict], str]:
    query = re.sub(r"[\x00-\x1f]", " ", query).strip().lstrip("-").strip()[:200]
    if not query:
        return [], ""
    hits, engine = None, "Textsuche"
    if vm.load(vault)["suche_qmd"]:
        with LOCK:  # one model run at a time
            hits = qmd_search(vault, query, mode, limit)
        if hits is not None:
            engine = "Bedeutungssuche (qmd, lokal)" if mode == "bedeutung" else "Stichwortsuche (qmd, lokal)"
        else:
            engine = "Textsuche (qmd nicht erreichbar)"
    if hits is None:
        hits = text_search(vault, query, limit)
    hits.sort(key=lambda h: h["datei"].startswith("OpenCode-Verlaeufe/"))  # stable: archive last
    for h in hits[:limit]:
        text = (vault / h["datei"]).read_text(encoding="utf-8", errors="replace")
        fm, body = vi.parse_frontmatter(text)
        lines = text.splitlines()
        first = len(lines) - len(body.splitlines())
        i = max(h["zeile"] - 1, first)
        part = [x.strip() for x in lines[i:i + 8] if x.strip() and not re.match(r"[|\s:-]+$|<!--", x.strip())][:4]
        h["stelle"] = re.sub(r"\s+", " ", re.sub(r"[|`*]|\[\[|\]\]|\\(?=[|_])", " ", " ".join(part))).strip()[:420]
        h["titel"] = vi.build_entry(vault / h["datei"], vault)["title"]
        src = fm.get("source") or fm.get("quelle") or ""
        h["quelle"] = ", ".join(src) if isinstance(src, list) else str(src)
    return hits[:limit], engine


def search_page(vault: Path, query: str, mode: str) -> str:
    mode = mode if mode in {"wort", "bedeutung"} else "wort"
    hits, engine = search(vault, query, mode)
    opts = "".join(f"<label><input type='radio' name='art' value='{v}'{' checked' if v == mode else ''}> {t}</label> "
                   for v, t in (("wort", "Stichwort"), ("bedeutung", "Bedeutung (einige Sekunden)")))
    out = ["<h1>Suche</h1><form class='suche' method='get' action='/suche'>"
           f"<input type='search' name='q' maxlength='200' value='{esc(query)}' aria-label='Suchbegriff' autofocus> "
           f"<button>Suchen</button><div>{opts}</div></form>"]
    if query.strip():
        out.append(f"<p class='muted'>{len(hits)} Treffer · {esc(engine)} · Antwort ohne Sprachmodell: gezeigt wird die Stelle aus der Notiz.</p>")
    for h in hits:
        out.append(f"<div class='card'><b>{vd.note_link(h['datei'], h['titel'])}</b> <span class='chip'>{h['wert']:.2f}</span><p>{esc(h['stelle'])}</p>"
                   f"<span class='muted'><code>{esc(h['datei'])}</code>, Zeile {h['zeile']}"
                   + (f" · Quelle: {esc(h['quelle'][:160])}" if h["quelle"] else "")
                   + f" · <a href='/graph?{esc(urlencode({'ansicht': 'nachbarn', 'n': h['datei']}))}'>Verbindungen</a></span></div>")
    return "".join(out)


# --- graph --------------------------------------------------------------------
def read_graph(vault: Path) -> dict:
    p = vault / vg.GRAPH_NAME
    if p.is_file():
        try:
            return json.loads(p.read_text(encoding="utf-8"))
        except ValueError:
            pass
    return {"version": "", "knoten": [], "kanten": []}


def spring(ids: list[str], edges: list[tuple[str, str]], w: float, h: float) -> dict[str, tuple[float, float]]:
    """Small deterministic force layout."""
    n = len(ids)
    pos = {k: [math.cos(i * 2.39996) * math.sqrt((i + 1) / n), math.sin(i * 2.39996) * math.sqrt((i + 1) / n)] for i, k in enumerate(ids)}
    k0 = 1.1 / math.sqrt(n)
    for step in range(110):
        d = {k: [0.0, 0.0] for k in ids}
        for i, a in enumerate(ids):
            ax, ay = pos[a]
            for b in ids[i + 1:]:
                dx, dy = ax - pos[b][0], ay - pos[b][1]
                f = k0 * k0 / max(dx * dx + dy * dy, 1e-4)
                d[a][0] += dx * f; d[a][1] += dy * f  # noqa: E702
                d[b][0] -= dx * f; d[b][1] -= dy * f  # noqa: E702
        for a, b in edges:
            dx, dy = pos[a][0] - pos[b][0], pos[a][1] - pos[b][1]
            f = math.hypot(dx, dy) / k0 * 0.35
            d[a][0] -= dx * f; d[a][1] -= dy * f  # noqa: E702
            d[b][0] += dx * f; d[b][1] += dy * f  # noqa: E702
        t = 0.12 * (1 - step / 110)
        for k in ids:
            fx, fy = d[k][0] - pos[k][0] * 0.35, d[k][1] - pos[k][1] * 0.35
            m = max(math.hypot(fx, fy), 1e-9)
            pos[k][0] += fx / m * min(m, t); pos[k][1] += fy / m * min(m, t)  # noqa: E702
    xs, ys = [p[0] for p in pos.values()], [p[1] for p in pos.values()]
    sx, sy = (w - 260) / max(max(xs) - min(xs), 1e-6), (h - 70) / max(max(ys) - min(ys), 1e-6)
    return {k: (70 + (x - min(xs)) * sx, 30 + (y - min(ys)) * sy) for k, (x, y) in pos.items()}


def dot(node: dict, x: float, y: float, r: float, label: bool = True) -> str:
    href = "/graph?" + urlencode({"ansicht": "nachbarn", "n": node["id"]}, quote_via=quote)
    t = node["titel"] if len(node["titel"]) <= 26 else node["titel"][:25] + "…"
    return (f"<a href='{esc(href)}'><title>{esc(node['titel'])} – {esc(node['id'])}</title>"
            f"<circle cx='{x:.1f}' cy='{y:.1f}' r='{r:.1f}' fill='{COLORS.get(node['bereich'], '#5b6770')}'/>"
            + (f"<text x='{x + r + 3:.1f}' y='{y + 4:.1f}'>{esc(t)}</text>" if label else "") + "</a>")


def line(a, b, width: float = 1) -> str:
    return f"<line x1='{a[0]:.1f}' y1='{a[1]:.1f}' x2='{b[0]:.1f}' y2='{b[1]:.1f}' stroke-width='{width:.1f}'/>"


def svg(parts: list[str], w: int, h: int) -> str:
    return f"<div class='graph'><svg viewBox='0 0 {w} {h}' role='group' aria-label='Graph der Notizen'>{''.join(parts)}</svg></div>"


def graph_page(vault: Path, view: str, focus: str) -> str:
    g = read_graph(vault)
    view = view if view in dict(VIEWS) else "netz"
    nodes = {n["id"]: n for n in g["knoten"]}
    edges = [(a, b) for a, b in g["kanten"] if a in nodes and b in nodes]
    near: dict[str, set[str]] = defaultdict(set)
    for a, b in edges:
        near[a].add(b)
        near[b].add(a)
    nav = "".join(f"<a class='chip{' ok' if k == view else ''}' href='/graph?ansicht={k}'{" aria-current='page'" if k == view else ""}>{t}</a> " for k, t in VIEWS)
    out = [f"<h1>Graph</h1><p>{nav}</p>"]
    if not nodes:
        return "".join(out) + "<div class='card'>Noch kein Graph vorhanden: <code>python Tools/vault_graph.py --write</code></div>"
    w, h = 1200, 720
    if view == "netz":
        pool = [k for k in nodes if near[k] and nodes[k]["bereich"] != "OpenCode-Verlaeufe"]
        ids = sorted(pool, key=lambda k: (-len(near[k]), k))[:70]
        sub = [(a, b) for a, b in edges if a in ids and b in ids]
        key = (str(vault), g["version"])
        if ids and key not in LAYOUT:
            LAYOUT.clear()
            LAYOUT[key] = spring(ids, sub, w, h)
        pos = LAYOUT.get(key, {})
        out.append(f"<p class='muted'>Die {len(ids)} am stärksten vernetzten Notizen (ohne Chatarchiv). Ein Klick zeigt die Nachbarschaft.</p>")
        out.append(svg([line(pos[a], pos[b]) for a, b in sub] + [dot(nodes[k], *pos[k], 4 + 1.6 * math.sqrt(len(near[k])), i < 28)
                                                                for i, k in enumerate(ids)], w, h))
    elif view == "bereiche":
        count = Counter(n["bereich"] for n in nodes.values())
        links = Counter(tuple(sorted((nodes[a]["bereich"], nodes[b]["bereich"]))) for a, b in edges if nodes[a]["bereich"] != nodes[b]["bereich"])
        areas = sorted(count)
        pos = {a: (w / 2 + 390 * math.cos(2 * math.pi * i / len(areas) - 1.57), h / 2 + 265 * math.sin(2 * math.pi * i / len(areas) - 1.57))
               for i, a in enumerate(areas)}
        parts = [line(pos[a], pos[b], 1 + math.log2(1 + c)) for (a, b), c in sorted(links.items())]
        for a in areas:
            x, y = pos[a]
            r = 14 + 3.2 * math.sqrt(count[a])
            parts.append(f"<circle cx='{x:.0f}' cy='{y:.0f}' r='{r:.0f}' fill='{COLORS.get(a, '#5b6770')}'/>"
                         f"<text class='gross' x='{x:.0f}' y='{y + r + 18:.0f}'>{esc(a)} ({count[a]})</text>")
        out.append("<p class='muted'>Kreisgröße: Anzahl Notizen. Linienstärke: Links zwischen den Bereichen.</p>" + svg(parts, w, h))
    elif view == "nachbarn":
        if focus not in nodes:
            focus = max(nodes, key=lambda k: (len(near[k]), k))
        ring = sorted(near[focus], key=lambda k: (-len(near[k]), k))[:36]
        pos = {k: (w / 2 - 60 + (390 if i % 2 else 270) * math.cos(2 * math.pi * i / max(len(ring), 1)),
                   h / 2 + (310 if i % 2 else 205) * math.sin(2 * math.pi * i / max(len(ring), 1))) for i, k in enumerate(ring)}
        c = (w / 2 - 60, h / 2)
        out.append(f"<p><b>{vd.note_link(focus, nodes[focus]['titel'])}</b> <code>{esc(focus)}</code> – {len(near[focus])} verbundene Notizen"
                   + (f", gezeigt werden {len(ring)}" if len(ring) < len(near[focus]) else "") + "</p>")
        out.append(svg([line(c, pos[k]) for k in ring] + [dot(nodes[k], *pos[k], 7) for k in ring] + [dot(nodes[focus], *c, 13)], w, h))
    else:
        lose = [n for k, n in nodes.items() if not near[k]]
        out.append(f"<p class='muted'>{len(lose)} von {len(nodes)} Notizen haben keine Verbindung.</p>")
        rows = "".join(f"<tr><td>{vd.note_link(n['id'], n['titel'])}</td><td><code>{esc(n['id'])}</code></td><td>{n['woerter']}</td></tr>" for n in lose[:200])
        out.append(f"<div class='wrap'><table><tr><th>Titel</th><th>Datei</th><th>Wörter</th></tr>{rows}</table></div>")
    out.append(f"<p class='muted'>{len(nodes)} Notizen · {len(edges)} Verbindungen · Version {esc(g['version'])}</p>")
    return "".join(out)
