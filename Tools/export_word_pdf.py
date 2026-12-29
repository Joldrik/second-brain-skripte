#!/usr/bin/env python3
"""Create Word (.docx) documents from Markdown and export PDF via Microsoft Word.

Requires python-docx and pywin32 (Word COM). Output goes to
``Anhänge/Second-Brain/`` (excluded from index/qmd). Source Markdown is not changed.

Usage:
    python Tools/export_word_pdf.py
    python Tools/export_word_pdf.py --source Wissen/Second-Brain-Handbuch.md
"""
from __future__ import annotations

import argparse
import re
import sys
from pathlib import Path

sys.stdout.reconfigure(encoding="utf-8", errors="replace")

from docx import Document  # type: ignore
from docx.shared import Pt, RGBColor, Cm  # type: ignore
from docx.enum.text import WD_ALIGN_PARAGRAPH  # type: ignore

DEFAULT_SOURCES = [
    "Wissen/Second-Brain-Handbuch.md",
    "Wissen/Second-Brain-Installationsanleitung.md",
]
INLINE_RE = re.compile(r"(\*\*.+?\*\*|`[^`]+`)")
TABLE_SPLIT_RE = re.compile(r"(?<!\\)\|")


def strip_md_links(text: str) -> str:
    text = re.sub(r"\[\[([^\]|]+)\|([^\]]+)\]\]", r"\2", text)
    text = re.sub(r"\[\[([^\]]+)\]\]", r"\1", text)
    text = re.sub(r"\[([^\]]+)\]\(([^)]+)\)", r"\1 (\2)", text)
    text = text.replace("\\|", "|")
    return text


def add_inline(paragraph, text: str, size: Pt | None = None) -> None:
    text = strip_md_links(text)
    pos = 0
    for m in INLINE_RE.finditer(text):
        if m.start() > pos:
            run = paragraph.add_run(text[pos:m.start()])
            if size:
                run.font.size = size
        token = m.group(0)
        if token.startswith("**"):
            run = paragraph.add_run(token[2:-2])
            run.bold = True
            if size:
                run.font.size = size
        else:
            run = paragraph.add_run(token[1:-1])
            run.font.name = "Consolas"
            run.font.size = size or Pt(8.5)
            run.font.color.rgb = RGBColor(0x33, 0x33, 0x33)
        pos = m.end()
    if pos < len(text):
        run = paragraph.add_run(text[pos:])
        if size:
            run.font.size = size


def split_table_row(line: str) -> list[str]:
    raw = line.strip()
    if raw.startswith("|"):
        raw = raw[1:]
    if raw.endswith("|"):
        raw = raw[:-1]
    return [c.strip() for c in TABLE_SPLIT_RE.split(raw)]


def is_separator(cells: list[str]) -> bool:
    return bool(cells) and all(re.fullmatch(r":?-{2,}:?", c.strip()) for c in cells)


def convert(md_path: Path, out_dir: Path) -> tuple[Path, Path]:
    text = md_path.read_text(encoding="utf-8", errors="replace")
    lines = text.splitlines()
    if lines and lines[0].startswith("<!--"):
        lines = lines[1:]
    if lines and lines[0].strip() == "---":
        for i in range(1, len(lines)):
            if lines[i].strip() in ("---", "..."):
                lines = lines[i + 1:]
                break

    doc = Document()
    style = doc.styles["Normal"]
    style.font.name = "Calibri"
    style.font.size = Pt(10.5)
    for section in doc.sections:
        section.top_margin = Cm(1.8)
        section.bottom_margin = Cm(1.8)
        section.left_margin = Cm(1.9)
        section.right_margin = Cm(1.9)
    doc.core_properties.title = md_path.stem.replace("-", " ")
    doc.core_properties.author = "SecondBrain"

    i = 0
    in_code = False
    code_buf: list[str] = []
    para_buf: list[str] = []

    def flush_paragraph() -> None:
        nonlocal para_buf
        if para_buf:
            p = doc.add_paragraph()
            p.paragraph_format.space_after = Pt(4)
            add_inline(p, " ".join(s.strip() for s in para_buf))
            para_buf = []

    def flush_code() -> None:
        nonlocal code_buf
        if not code_buf:
            return
        p = doc.add_paragraph()
        p.paragraph_format.left_indent = Cm(0.5)
        p.paragraph_format.space_after = Pt(6)
        run = p.add_run("\n".join(code_buf))
        run.font.name = "Consolas"
        run.font.size = Pt(8)
        code_buf = []

    while i < len(lines):
        line = lines[i]
        stripped = line.strip()
        if stripped.startswith("```"):
            if in_code:
                flush_code()
                in_code = False
            else:
                flush_paragraph()
                in_code = True
            i += 1
            continue
        if in_code:
            code_buf.append(line)
            i += 1
            continue
        if not stripped:
            flush_paragraph()
            i += 1
            continue
        if stripped.startswith("## "):
            flush_paragraph()
            h = doc.add_heading(level=1)
            add_inline(h, stripped[3:].strip())
            i += 1
            continue
        if stripped.startswith("### "):
            flush_paragraph()
            h = doc.add_heading(level=2)
            add_inline(h, stripped[4:].strip())
            i += 1
            continue
        if stripped.startswith("# "):
            flush_paragraph()
            h = doc.add_heading(level=0)
            add_inline(h, stripped[2:].strip())
            i += 1
            continue
        if stripped.startswith("|") and i + 1 < len(lines) and lines[i + 1].strip().startswith("|"):
            flush_paragraph()
            rows: list[list[str]] = []
            j = i
            while j < len(lines) and lines[j].strip().startswith("|"):
                cells = split_table_row(lines[j])
                if not is_separator(cells):
                    rows.append(cells)
                j += 1
            if rows:
                ncols = max(len(r) for r in rows)
                table = doc.add_table(rows=len(rows), cols=ncols)
                table.style = "Table Grid"
                table.autofit = True
                for r_idx, row in enumerate(rows):
                    for c_idx in range(ncols):
                        cell = table.cell(r_idx, c_idx)
                        cell.text = ""
                        p = cell.paragraphs[0]
                        val = row[c_idx] if c_idx < len(row) else ""
                        add_inline(p, val, size=Pt(8.5))
                        if r_idx == 0:
                            for run in p.runs:
                                run.bold = True
                doc.add_paragraph()
            i = j
            continue
        if stripped == "---":
            flush_paragraph()
            i += 1
            continue
        m_bullet = re.match(r"^(\s*)-\s+(.*)$", line)
        m_num = re.match(r"^(\s*)(\d+)\.\s+(.*)$", line)
        if m_bullet:
            flush_paragraph()
            content = m_bullet.group(2)
            if content.startswith("[x] "):
                content = "☑ " + content[4:]
                style_name = "Normal"
            elif content.startswith("[ ] "):
                content = "☐ " + content[4:]
                style_name = "Normal"
            else:
                style_name = "List Bullet"
            p = doc.add_paragraph(style=style_name)
            p.paragraph_format.space_after = Pt(2)
            if m_bullet.group(1):
                p.paragraph_format.left_indent = Cm(0.6 + 0.4 * (len(m_bullet.group(1)) // 2))
            add_inline(p, content)
            i += 1
            continue
        if m_num:
            flush_paragraph()
            p = doc.add_paragraph()
            p.paragraph_format.left_indent = Cm(0.6)
            p.paragraph_format.space_after = Pt(2)
            add_inline(p, f"{m_num.group(2)}. {m_num.group(3)}")
            i += 1
            continue
        if line[:1].isspace() and para_buf:
            para_buf.append(line)
            i += 1
            continue
        if stripped.startswith("> "):
            flush_paragraph()
            p = doc.add_paragraph()
            p.paragraph_format.left_indent = Cm(0.6)
            add_inline(p, stripped[2:])
            i += 1
            continue
        flush_paragraph()
        para_buf.append(line)
        i += 1

    flush_paragraph()
    if in_code:
        flush_code()

    out_dir.mkdir(parents=True, exist_ok=True)
    docx_path = out_dir / (md_path.stem + ".docx")
    pdf_path = out_dir / (md_path.stem + ".pdf")
    doc.save(str(docx_path))
    export_pdf(docx_path, pdf_path)
    return docx_path, pdf_path


def export_pdf(docx_path: Path, pdf_path: Path) -> None:
    import win32com.client  # type: ignore

    word = None
    doc = None
    try:
        word = win32com.client.DispatchEx("Word.Application")
        word.Visible = False
        word.DisplayAlerts = 0
        doc = word.Documents.Open(str(docx_path.resolve()), ReadOnly=False)
        doc.ExportAsFixedFormat(str(pdf_path.resolve()), 17)  # wdFormatPDF
    finally:
        if doc is not None:
            try:
                doc.Close(False)
            except Exception:
                pass
        if word is not None:
            try:
                word.Quit()
            except Exception:
                pass


def main() -> int:
    ap = argparse.ArgumentParser(description="Markdown -> Word DOCX -> PDF (Microsoft Word)")
    ap.add_argument("--vault")
    ap.add_argument("--source", action="append", help="Markdown-Datei relativ zum Vault")
    ap.add_argument("--outdir", default="Anhänge/Second-Brain")
    args = ap.parse_args()
    vault = (Path(args.vault) if args.vault
             else Path(__file__).resolve().parent.parent).resolve()
    sources = args.source or DEFAULT_SOURCES
    outdir = vault / args.outdir
    for rel in sources:
        src = vault / rel
        if not src.is_file():
            print(f"FEHLER: Quelle fehlt: {src}")
            return 1
        docx_path, pdf_path = convert(src, outdir)
        ok = docx_path.is_file() and pdf_path.is_file() and pdf_path.stat().st_size > 1000
        print(f"{'OK' if ok else 'FEHLER'}: {docx_path.relative_to(vault).as_posix()} "
              f"({docx_path.stat().st_size} Bytes) -> {pdf_path.relative_to(vault).as_posix()} "
              f"({pdf_path.stat().st_size} Bytes)")
        if not ok:
            return 1
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
