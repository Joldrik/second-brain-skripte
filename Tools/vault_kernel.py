#!/usr/bin/env python3
"""Separate worker process for risky input: fetch a URL, read PDF/Office/HTML.

The parent starts this file with ``python -I`` in an empty temp folder, with a
minimal environment and a time limit.  The worker gets no vault path.  This
limits damage from broken files; it is not a full operating-system sandbox.

    python Tools/vault_kernel.py text <datei>
    python Tools/vault_kernel.py abruf <url> <zielordner>
"""
from __future__ import annotations

import html
import ipaddress
import json
import os
import re
import socket
import subprocess
import sys
import tempfile
import urllib.error
import urllib.parse
import urllib.request
from html.parser import HTMLParser
from pathlib import Path

MAX_BYTES = 25 * 1024 * 1024
TYPES = {"text/html": ".html", "application/xhtml+xml": ".html", "application/pdf": ".pdf",
         "text/plain": ".txt", "text/markdown": ".md"}
BLOCK = {"p", "div", "li", "br", "tr", "section", "article", "blockquote", "pre",
         "h1", "h2", "h3", "h4", "h5", "h6", "td", "th", "dd", "dt"}
SKIP = {"script", "style", "noscript", "template", "svg", "nav", "footer", "head"}


class TextParser(HTMLParser):
    def __init__(self) -> None:
        super().__init__(convert_charrefs=True)
        self.out: list[str] = []
        self.stack: list[str] = []

    def handle_starttag(self, tag, attrs):
        if tag in SKIP:
            self.stack.append(tag)
        elif tag in BLOCK:
            self.out.append("\n")

    def handle_endtag(self, tag):
        if tag in self.stack:
            while self.stack and self.stack.pop() != tag:
                pass
        elif tag in BLOCK:
            self.out.append("\n")

    def handle_data(self, data):
        if not self.stack:
            self.out.append(re.sub(r"\s+", " ", data))


def tidy(text: str) -> str:
    lines = [re.sub(r"[ \t\u00a0]+", " ", x).strip() for x in text.splitlines()]
    return re.sub(r"\n{3,}", "\n\n", "\n".join(lines)).strip()


def reflow(text: str) -> str:
    """PDF lines end at the page margin: join lines that stop in mid-sentence."""
    out: list[str] = []
    for line in text.splitlines():
        prev = out[-1] if out else ""
        if line and len(prev) >= 40 and prev[-1] not in ".!?:;":
            hyphen = prev[-1] == "-" and prev[-2].isalpha() and line[0].islower()
            out[-1] = prev[:-1] + line if hyphen else f"{prev} {line}"
        else:
            out.append(line)
    return "\n".join(out)


def decode(data: bytes) -> str:
    for enc in ("utf-8-sig", "cp1252"):
        try:
            return data.decode(enc)
        except UnicodeDecodeError:
            continue
    return data.decode("latin-1")


def extract(path: Path) -> list[str]:
    """Text as list of pages/slides/sheets; plain documents have one entry."""
    suf = path.suffix.lower()
    if path.stat().st_size > MAX_BYTES:
        raise ValueError("Datei ist größer als 25 MB")
    if suf == ".pdf":
        import pymupdf
        with pymupdf.open(path) as doc:
            if doc.needs_pass:
                raise ValueError("PDF ist passwortgeschützt")
            pages = [reflow(tidy(p.get_text())) for p in doc]
        if not any(pages):
            raise ValueError("PDF enthält keinen Text (Scan ohne OCR)")
        return pages
    if suf == ".docx":
        import docx
        d = docx.Document(str(path))
        rows = [" | ".join(c.text for c in r.cells) for t in d.tables for r in t.rows]
        return [tidy("\n".join([p.text for p in d.paragraphs] + rows))]
    if suf == ".pptx":
        import pptx
        return [tidy("\n".join(s.text_frame.text for s in sl.shapes if s.has_text_frame))
                for sl in pptx.Presentation(str(path)).slides]
    if suf == ".xlsx":
        import openpyxl
        wb = openpyxl.load_workbook(str(path), read_only=True, data_only=True)
        return [tidy("\n".join(" | ".join("" if v is None else str(v) for v in r)
                               for r in ws.iter_rows(values_only=True))) for ws in wb.worksheets]
    data = path.read_bytes()
    if b"\x00" in data[:4096]:
        raise ValueError(f"Format {suf or '(ohne Endung)'} wird nicht unterstützt")
    text = decode(data)
    if suf in {".html", ".htm"}:
        p = TextParser()
        p.feed(text)
        return [tidy("".join(p.out))]
    if suf in {".srt", ".vtt"}:
        text = "\n".join(x for x in text.splitlines()
                         if x.strip() and "-->" not in x and not x.strip().isdigit() and x.strip() != "WEBVTT")
        return [tidy(html.unescape(re.sub(r"<[^>]+>", "", text)))]
    return [tidy(text)]


def check_url(url: str) -> None:
    """Only public web addresses: no local files, no own network, no credentials."""
    u = urllib.parse.urlsplit(url)
    if u.scheme not in {"http", "https"} or not u.hostname:
        raise ValueError("Nur http- und https-Adressen sind erlaubt")
    if u.username or u.password:
        raise ValueError("Adressen mit Zugangsdaten sind nicht erlaubt")
    for info in socket.getaddrinfo(u.hostname, u.port or 443, type=socket.SOCK_STREAM):
        if not ipaddress.ip_address(info[4][0].split("%")[0]).is_global:
            raise ValueError("Adresse liegt im eigenen Netz und wird nicht abgerufen")


class SafeRedirect(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, req, fp, code, msg, headers, newurl):
        check_url(newurl)
        return super().redirect_request(req, fp, code, msg, headers, newurl)


def source_date(text: str) -> str:
    """Publication or change date a web page states about itself, else empty."""
    for key in ("article:modified_time", "dateModified", "article:published_time", "datePublished"):
        k = re.escape(key)
        m = re.search(rf'{k}\\?["\']\s*(?:content\s*=|:)\s*\\?["\'](\d{{4}}-\d{{2}}-\d{{2}})', text) \
            or re.search(rf'content\s*=\s*["\'](\d{{4}}-\d{{2}}-\d{{2}})[^"\']*["\'][^>]*{k}', text)
        if m:
            return m[1]
    return ""


def fetch(url: str, out_dir: Path) -> dict:
    check_url(url)
    opener = urllib.request.build_opener(urllib.request.ProxyHandler({}), SafeRedirect())
    req = urllib.request.Request(url, headers={"User-Agent": "Mozilla/5.0 (compatible; SecondBrainIngest/1.0)"})
    with opener.open(req, timeout=20) as r:
        ctype = r.headers.get_content_type()
        if ctype not in TYPES:
            raise ValueError(f"Inhaltstyp {ctype} wird nicht übernommen")
        data = r.read(MAX_BYTES + 1)
        final = r.geturl()
    if len(data) > MAX_BYTES:
        raise ValueError("Antwort ist größer als 25 MB")
    target = out_dir / ("quelle" + TYPES[ctype])
    target.write_bytes(data)
    m = re.search(rb"<title[^>]*>(.*?)</title>", data[:200000], re.I | re.S)
    title = html.unescape(re.sub(r"\s+", " ", decode(m.group(1)))).strip() if m else ""
    return {"datei": str(target), "url": final, "titel": title, "typ": ctype,
            "stand": source_date(decode(data)) if ctype in {"text/html", "application/xhtml+xml"} else ""}


def run(command: str, *args: str, timeout: int = 90) -> dict:
    """Parent side: start the worker isolated and return its JSON result."""
    keep = ("SYSTEMROOT", "WINDIR", "PATH", "TEMP", "TMP", "LANG", "APPDATA", "LOCALAPPDATA")
    env = {k: os.environ[k] for k in keep if k in os.environ}
    with tempfile.TemporaryDirectory(prefix="vault_kernel_") as cwd:
        try:
            r = subprocess.run([sys.executable, "-I", "-X", "utf8", str(Path(__file__).resolve()), command, *args],
                               cwd=cwd, env=env, capture_output=True, text=True, encoding="utf-8", errors="replace",
                               stdin=subprocess.DEVNULL, timeout=timeout,
                               creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))
        except subprocess.TimeoutExpired:
            return {"fehler": f"Zeitlimit von {timeout} s überschritten"}
    try:
        return json.loads(r.stdout)
    except ValueError:
        last = (r.stderr.strip().splitlines() or ["keine Ausgabe"])[-1]
        return {"fehler": f"Arbeitsprozess beendet (Exit {r.returncode}): {last[:200]}"}


def main() -> int:
    sys.stdout.reconfigure(encoding="utf-8")
    real, sys.stdout = sys.stdout, sys.stderr  # libraries must not mix into the JSON
    try:
        if len(sys.argv) == 3 and sys.argv[1] == "text":
            res = {"seiten": extract(Path(sys.argv[2]))}
        elif len(sys.argv) == 4 and sys.argv[1] == "abruf":
            res = fetch(sys.argv[2], Path(sys.argv[3]))
        else:
            res = {"fehler": "Aufruf: text <datei> | abruf <url> <zielordner>"}
    except ModuleNotFoundError as exc:
        res = {"fehler": f"Python-Paket fehlt: {exc.name}"}
    except Exception as exc:  # noqa: BLE001 - every failure must reach the parent as JSON
        res = {"fehler": f"{type(exc).__name__}: {exc}"[:300]}
    real.write(json.dumps(res, ensure_ascii=False))
    return 1 if "fehler" in res else 0


if __name__ == "__main__":
    raise SystemExit(main())
