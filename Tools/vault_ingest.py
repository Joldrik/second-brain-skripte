#!/usr/bin/env python3
"""Deterministic Phase 4 ingest helper (privacy check, duplicate check, draft).

One source per run.  The script never updates hand-written notes; it copies the
original unchanged into ``Quellen/raw/<kategorie>/`` and creates an Ingest-Batch
draft in ``Ergebnisse/`` for the approval queue (approval remains with the user).
Every factual wiki update is done separately after approval, with a diff.

Checks before any write:
* path guard: refuses ``E:\\`` (private finances), known secret locations and
  files inside the vault;
* secret pattern scan (passwords/tokens/keys); masked output only, no values;
* duplicate check: SHA-256 against all files in ``Quellen/raw/``, target path
  collision, and 3-word-shingle similarity against active notes.

Usage:
    python Tools/vault_ingest.py --source D:\\path\\doku.md
    python Tools/vault_ingest.py --source D:\\path\\doku.md --klasse freigegeben --geprueft-von Nutzer --write
    python Tools/vault_ingest.py --source D:\\path\\doku.md --klasse nur-einzeln --einzelfreigabe --write
    python Tools/vault_ingest_test.py
"""
from __future__ import annotations

import argparse
import hashlib
import html as html_lib
import re
import shutil
import stat
import subprocess
import sys
import time
import unicodedata
from datetime import date, datetime
from pathlib import Path

sys.stdout.reconfigure(encoding="utf-8", errors="replace")
sys.path.insert(0, str(Path(__file__).resolve().parent))
import vault_index as vi  # noqa: E402
import vault_lint as vl  # noqa: E402

JOB_NAME = "vault_ingest.py"
TEXT_SUFFIXES = {".md", ".txt", ".rst", ".adoc", ".csv", ".json", ".log",
                 ".html", ".htm", ".srt", ".vtt", ".xml", ".yaml", ".yml"}
SECRET_PATTERNS = [
    ("Private-Key-Block", re.compile(r"-----BEGIN [A-Z ]*PRIVATE KEY-----")),
    ("Passwort-Zuweisung", re.compile(
        r"(?i)\b(?:passwort|password|kennwort|pwd)\s*[:=]\s*['\"]?[^\s'\"]{4,}")),
    ("API-Key/Token-Zuweisung", re.compile(
        r"(?i)\b(?:api[_-]?key|access[_-]?key|secret[_-]?key|client[_-]?secret|"
        r"auth[_-]?token|access[_-]?token|token)\s*[:=]\s*['\"]?[A-Za-z0-9_\-\.]{8,}")),
    ("Bearer-Token", re.compile(r"(?i)\bBearer\s+[A-Za-z0-9_\-\.]{8,}")),
    ("AWS-Key", re.compile(r"\bAKIA[0-9A-Z]{16}\b")),
    ("GitHub-Token", re.compile(r"\b(?:ghp|gho|ghu|ghs|ghr)_[A-Za-z0-9]{20,}\b")),
    ("OpenAI/Stripe-Key", re.compile(r"\b(?:sk|pk|rk)-[A-Za-z0-9_\-]{16,}\b")),
    ("Slack-Token", re.compile(r"\bxox[abprs]-[A-Za-z0-9-]{10,}\b")),
]
FORBIDDEN_NAMES = ("2fa code", "wan ip adressen", "geraetenamen", "gerätenamen")


def esc(value: str) -> str:
    return str(value).replace("|", "\\|").replace("\n", " ").strip()


def sha256_bytes(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def sha256_file(path: Path) -> str:
    h = hashlib.sha256()
    with path.open("rb") as f:
        for chunk in iter(lambda: f.read(1024 * 1024), b""):
            h.update(chunk)
    return h.hexdigest()


def slugify(text: str) -> str:
    value = unicodedata.normalize("NFKD", text.strip())
    value = value.encode("ascii", "ignore").decode("ascii")
    value = re.sub(r"[^A-Za-z0-9]+", "-", value).strip("-")
    return value or "Quelle"


def default_title(src: Path) -> str:
    name = src.stem.strip()
    return name if name else "Quelle"


def decode_text(data: bytes, suffix: str) -> str | None:
    if suffix in TEXT_SUFFIXES or b"\x00" not in data[:4096]:
        if b"\x00" in data[:4096]:
            return None
        try:
            return data.decode("utf-8")
        except UnicodeDecodeError:
            try:
                return data.decode("cp1252")
            except UnicodeDecodeError:
                return data.decode("latin-1")
    return None


def scan_secrets(text: str, binary: bool) -> list[dict]:
    findings: list[dict] = []
    if not binary:
        for lineno, line in enumerate(text.splitlines(), 1):
            for name, pattern in SECRET_PATTERNS:
                if pattern.search(line):
                    findings.append({"pattern": name, "line": lineno})
    else:
        for name, pattern in SECRET_PATTERNS:
            m = pattern.search(text)
            if m:
                findings.append({"pattern": name, "line": 0})
    return findings


def check_path(src: Path, vault: Path) -> str | None:
    resolved = src.resolve()
    if resolved.drive.upper() == "E:":
        return "Quelle auf E:\\ liegt in der Nie-Klasse (private Finanzen) – abgelehnt."
    low = resolved.name.casefold()
    if any(bad in low for bad in FORBIDDEN_NAMES):
        return "Quelle ist eine bekannte Geheimnis-/Zugangsdatei – abgelehnt."
    try:
        resolved.relative_to(vault.resolve())
        return "Quelle liegt innerhalb des Vaults – Ingest nur aus externen Dateien."
    except ValueError:
        pass
    return None


def outline(text: str | None, binary: bool, suffix: str = "") -> list[str]:
    if binary or text is None:
        return ["- (Binärdatei: keine automatische Gliederung – Inhalt manuell prüfen)"]
    if suffix in {".html", ".htm"}:
        heads: list[str] = []
        for m in re.finditer(r"<h([1-3])[^>]*>(.*?)</h\1>", text, re.I | re.S):
            clean = re.sub(r"<[^>]+>", " ", m.group(2))
            clean = html_lib.unescape(re.sub(r"\s+", " ", clean)).strip()
            if clean and clean not in heads:
                heads.append(clean)
            if len(heads) >= 10:
                break
        if heads:
            return [f"- {esc(h)}" for h in heads]
    lines = text.splitlines()
    if lines and lines[0].strip() == "---":
        for i in range(1, len(lines)):
            if lines[i].strip() in ("---", "..."):
                lines = lines[i + 1:]
                break
    heads = [l.strip() for l in lines if re.match(r"^#{1,6}\s+\S", l.strip())][:8]
    if heads:
        return [f"- {esc(h)}" for h in heads]
    first = [l.strip() for l in lines if l.strip()][:3]
    if first:
        return [f"- {esc(l[:160])}" for l in first]
    return ["- (keine Gliederung extrahierbar)"]


def find_duplicates(vault: Path, data_hash: str, text: str | None,
                    binary: bool, threshold: float) -> tuple[str | None, list[str]]:
    raw_dir = vault / "Quellen" / "raw"
    if raw_dir.is_dir():
        for p in sorted((x for x in raw_dir.rglob("*") if x.is_file()),
                        key=lambda x: x.relative_to(vault).as_posix().casefold()):
            if sha256_file(p) == data_hash:
                return (f"Exaktes Duplikat des Originals bereits vorhanden: "
                        f"`{p.relative_to(vault).as_posix()}` (SHA-256 identisch)", [])
    warnings: list[str] = []
    if binary or text is None:
        warnings.append("Duplikat-Ähnlichkeitsprüfung für Binärdatei eingeschränkt "
                        "(nur Hash-/Pfadprüfung).")
        return None, warnings
    words = len(text.split())
    if words < 30:
        warnings.append("Quelle hat weniger als 30 Wörter – Inhalt/Quelle prüfen "
                        "(Stub-Gefahr).")
        return None, warnings
    src_sh = vl.shingles(text)
    if not src_sh:
        return None, warnings
    res = vl.lint_vault(vault, dup_threshold=threshold)
    matches: list[tuple[float, str]] = []
    for rel in res["scope"]["active"]:
        note = res["notes"].get(rel)
        if not note or note["words"] < 30:
            continue
        other = vl.shingles(note["body"])
        if not other:
            continue
        if min(len(src_sh), len(other)) / max(len(src_sh), len(other)) < threshold:
            continue
        inter = len(src_sh & other)
        if not inter:
            continue
        sim = inter / len(src_sh | other)
        if sim >= threshold * 0.75:
            matches.append((sim, rel))
    matches.sort(key=lambda x: (-x[0], x[1].casefold()))
    for sim, rel in matches[:3]:
        warnings.append(f"Ähnlichste Notiz: `{rel}` (Jaccard {sim:.2f})")
    if matches and matches[0][0] >= threshold:
        sim, rel = matches[0]
        return (f"Ähnliches Duplikat: `{rel}` (3-Wort-Shingle-Jaccard {sim:.2f} "
                f"≥ {threshold:.2f}) – ergänzen statt neu anlegen", warnings)
    return None, warnings


def append_protokoll(vault: Path, action: str, files: str, result: str,
                     duration: float) -> None:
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
    safe_result = result.replace("|", "/").replace("\n", " ").strip()
    row = (f"| {datetime.now().strftime('%Y-%m-%d %H:%M')} | {JOB_NAME} | {action} | "
           f"{files} | {safe_result} | {duration:.2f} s |\n")
    with path.open("a", encoding="utf-8", newline="\n") as f:
        f.write(row)


def build_draft(today: str, title: str, slug: str, kategorie: str,
                raw_rel: str, data: bytes, data_hash: str,
                text: str | None, binary: bool, klasse: str, checked_by: str,
                threshold: float, warnings: list[str], suffix: str = "") -> str:
    words = len(text.split()) if text is not None else None
    word_cell = str(words) if words is not None else "n/v (Binärdatei)"
    outline_lines = outline(text, binary, suffix)
    warn_lines = [f"- {esc(w)}" for w in warnings] or ["- keine"]
    return "\n".join([
        "---",
        "tags: [ingest, quelle, entwurf]",
        f"created: {today}",
        f"updated: {today}",
        "status: entwurf",
        "typ: quelle",
        "para: quelle",
        f"source: {raw_rel}",
        "agent_generated: true",
        f"last_reviewed: {today}",
        "---",
        "",
        "<!-- generated by Tools/vault_ingest.py; Entwurf zur Freigabe -->",
        "",
        f"# Ingest-Batch: {esc(title)}",
        "",
        "## Quelle (unverändert)",
        "",
        "| Feld | Wert |",
        "|---|---|",
        f"| Original | `{raw_rel}` |",
        f"| Titel | {esc(title)} |",
        f"| Kategorie | `{kategorie}` |",
        f"| Dateigröße | {len(data)} Bytes |",
        f"| SHA-256 | `{data_hash}` |",
        f"| Wörter (Text) | {word_cell} |",
        f"| Datenklasse | `{klasse}` |",
        f"| Datenschutz geprüft von / am | {esc(checked_by)} / {today} |",
        "| Musterprüfung | 0 Treffer (Passwort-/Token-/Key-Muster) |",
        f"| Duplikat-Check | keine Dublette (Hash, Zielpfad, Ähnlichkeit < {threshold:.2f}) |",
        "",
        "## Gliederung (automatisch extrahiert, ohne Bewertung)",
        "",
        *outline_lines,
        "",
        "## Hinweise des Duplikat-Checks",
        "",
        *warn_lines,
        "",
        "## Kernaussagen (zu ergänzen; jede Aussage mit Stelle/`source`)",
        "",
        "- [ ] ",
        "",
        "## Vorgeschlagene Wiki-Übernahme (erst nach Freigabe, mit Diff)",
        "",
        f"- Quellennotiz nach [[Quelle]]-Vorlage: `Quellen/{slug}.md` "
        f"(Rohkopie `{raw_rel}`, Klasse `{klasse}`)",
        "- Betroffene Wissen-/Projektseiten ergänzen oder verlinken; beiläufige "
        "Erwähnungen erzeugen nur einen Link, keine neue Seite.",
        "- Mindestens einen eingehenden Link von MOC/Projekt/Wissen setzen.",
        "- Keine handgeschriebene Notiz ohne Freigabe ändern; Widerspruch als "
        "eigener Abschnitt `## Widerspruch / zu klären` kennzeichnen.",
        "",
        "## Widerspruch / zu klären",
        "",
        "- keiner bekannt",
        "",
        "## Evidence-Loop / Freigabe-Checkliste",
        "",
        f"- [ ] Datenschutzprüfung bestätigt (Klasse `{klasse}`, geprüft von "
        f"{esc(checked_by)} am {today})",
        "- [ ] Duplikat-Check akzeptiert (keine Dublette)",
        "- [ ] Jede neue Aussage mit Quelle/Stelle belegt",
        "- [ ] Wiki-Diff geprüft; Widersprüche markiert statt überschrieben",
        "- [ ] Eingehender Link von MOC/Projekt/Wissen gesetzt",
        "- [ ] Nach Übernahme: `python Tools/vault_index.py --write`, "
        "`qmd update`, `qmd embed`, `python Tools/vault_lint.py --write`, "
        "`python Tools/vault_leitstand.py --write`",
        "",
    ])


def main() -> int:
    start = time.perf_counter()
    parser = argparse.ArgumentParser(description="Phase 4 Ingest (deterministisch)")
    parser.add_argument("--source", required=True, help="Externe Quelldatei")
    parser.add_argument("--kategorie", choices=["artikel", "pdfs", "transkripte"])
    parser.add_argument("--titel")
    parser.add_argument("--klasse", choices=["freigegeben", "nur-einzeln", "nie"])
    parser.add_argument("--einzelfreigabe", action="store_true")
    parser.add_argument("--geprueft-von", default="Nutzer (manuell)")
    parser.add_argument("--vault")
    parser.add_argument("--today")
    parser.add_argument("--similarity", type=float, default=0.8)
    parser.add_argument("--write", action="store_true")
    args = parser.parse_args()

    vault = (Path(args.vault) if args.vault
             else Path(__file__).resolve().parent.parent).resolve()
    today = args.today or date.today().isoformat()
    date.fromisoformat(today)
    src = Path(args.source).expanduser()

    path_error = check_path(src, vault)
    if path_error:
        print(f"ABGELEHNT: {path_error}")
        return 1
    if args.klasse == "nie":
        print("ABGELEHNT: Datenklasse `nie` darf nie importiert werden.")
        return 1
    if args.klasse == "nur-einzeln" and not args.einzelfreigabe:
        print("ABGELEHNT: Klasse `nur-einzeln` erfordert `--einzelfreigabe`.")
        return 1
    if not src.is_file():
        print(f"FEHLER: Quelldatei nicht gefunden: {src}")
        return 1
    suffix = src.suffix.lower() or ".txt"
    inferred = ("pdfs" if suffix == ".pdf"
                else "transkripte" if suffix in {".srt", ".vtt"}
                else "artikel")
    kategorie = args.kategorie or inferred
    if (suffix == ".pdf" and kategorie != "pdfs") or (
            suffix in {".srt", ".vtt"} and kategorie != "transkripte"):
        print(f"FEHLER: Kategorie `{kategorie}` passt nicht zur Dateiendung `{suffix}`.")
        return 1

    data = src.read_bytes()
    data_hash = sha256_bytes(data)
    title = (args.titel or default_title(src)).strip()
    slug = slugify(args.titel or src.stem)
    raw_rel = f"Quellen/raw/{kategorie}/{slug}{suffix}"
    draft_rel = f"Ergebnisse/Ingest-{slug}.md"
    raw_target = vault / raw_rel
    draft_target = vault / draft_rel
    note_suggestion = vault / "Quellen" / f"{slug}.md"

    text = decode_text(data, suffix)
    binary = text is None
    if text is not None and suffix == ".md":
        _, text_body = vi.parse_frontmatter(text)
    else:
        text_body = text
    findings = scan_secrets(text if text is not None else data.decode("latin-1", errors="replace"),
                            binary)
    duplicate_error, warnings = find_duplicates(vault, data_hash, text_body,
                                                 binary, args.similarity)
    collision = None
    for p, label in ((raw_target, "Rohkopie"), (draft_target, "Ingest-Entwurf"),
                     (note_suggestion, "vorgeschlagene Quellennotiz")):
        if p.exists():
            collision = (f"Ziel existiert bereits ({label}): "
                         f"`{p.relative_to(vault).as_posix()}` – nicht überschrieben.")
            break

    print(f"Quelle: {src} · Titel: {title} · Slug: {slug}")
    print(f"Ziel: {raw_rel} · Entwurf: {draft_rel} · Kategorie: {kategorie}")
    print(f"Größe: {len(data)} Bytes · SHA-256: {data_hash} · "
          f"Text: {'ja' if not binary else 'nein (Binärdatei)'}"
          + (f" · Wörter: {len(text_body.split())}" if text_body is not None else ""))
    print(f"Datenklasse: {args.klasse or '(nicht angegeben; für --write erforderlich)'} · "
          f"geprüft von: {args.geprueft_von}")
    if findings:
        masked = ", ".join(
            f"{f['pattern']}" + (f" (Zeile {f['line']})" if f["line"] else "")
            for f in findings[:8]
        )
        print(f"DATENSCHUTZ: {len(findings)} Secret-Muster gefunden: {masked} – "
              "Wert nicht ausgegeben; Import blockiert.")
    else:
        print("Datenschutz-Musterprüfung: 0 Treffer" +
              (" (Binärdatei: nur eingeschränkt prüfbar, manuelle Prüfung nötig)."
               if binary else "."))
    if duplicate_error:
        print(f"DUPLIKAT: {duplicate_error}")
    else:
        print("Duplikat-Check: keine Dublette gefunden.")
    for w in warnings:
        print(f"  Hinweis: {w}")

    blocked = bool(findings) or bool(duplicate_error) or bool(collision)
    if blocked:
        if collision:
            print(f"ZIELKONFLIKT: {collision}")
        print("ERGEBNIS: blockiert – keine Dateien geschrieben.")
        return 1
    if args.klasse is None:
        if args.write:
            print("FEHLER: Für --write ist `--klasse freigegeben` (oder "
                  "`nur-einzeln --einzelfreigabe`) erforderlich.")
            return 1
        print("Hinweis: --klasse nicht angegeben (für --write erforderlich).")

    draft_text = build_draft(today, title, slug, kategorie, raw_rel, data,
                             data_hash, text_body, binary, args.klasse or "(offen)",
                             args.geprueft_von, args.similarity, warnings, suffix)
    if not args.write:
        print(f"Geplanter Entwurf: {draft_rel} ({len(draft_text)} Zeichen)")
        print("DRY-RUN: keine Dateien geschrieben, kein Protokoll, kein Index. "
              "Mit --write und --klasse anwenden.")
        return 0

    raw_target.parent.mkdir(parents=True, exist_ok=True)
    shutil.copyfile(src, raw_target)
    if sha256_file(raw_target) != data_hash:
        raw_target.unlink(missing_ok=True)
        print("FEHLER: Kopie stimmt nicht mit Original-Hash überein – zurückgerollt.")
        return 1
    try:
        draft_target.parent.mkdir(parents=True, exist_ok=True)
        draft_target.write_text(draft_text, encoding="utf-8", newline="\n")
    except OSError as exc:
        raw_target.unlink(missing_ok=True)
        print(f"FEHLER: Entwurf konnte nicht geschrieben werden: {exc} – Rohkopie zurückgerollt.")
        return 1

    raw_target.chmod(stat.S_IREAD)  # the original stays as it is
    index_script = Path(__file__).resolve().parent / "vault_index.py"
    idx = subprocess.run(
        [sys.executable, "-X", "utf8", str(index_script), "--vault", str(vault), "--write"],
        capture_output=True, text=True, encoding="utf-8", errors="replace",
    )
    if idx.returncode != 0:
        detail = (idx.stderr or idx.stdout or "").strip().splitlines()[-1:] or ["unbekannt"]
        append_protokoll(vault, f"Ingest-Batch {title}",
                         f"{raw_rel}, {draft_rel}",
                         f"FEHLER: vault_index.py (Exit {idx.returncode}): {detail[0]}",
                         time.perf_counter() - start)
        print(f"FEHLER: vault_index.py (Exit {idx.returncode}): {detail[0]}")
        return 1
    append_protokoll(
        vault, f"Ingest-Batch {title}", f"{raw_rel}, {draft_rel}, Index.md",
        f"Erfolg: Klasse {args.klasse}, Muster 0, keine Dublette, SHA-256 {data_hash[:12]}…, "
        "Wiki-Übernahme ausstehend (Freigabe nötig)",
        time.perf_counter() - start,
    )
    print(f"GESCHRIEBEN: Rohkopie `{raw_rel}` (unverändert, SHA-256 geprüft), "
          f"Entwurf `{draft_rel}`; Index.md aktualisiert; Protokoll ergänzt.")
    print("Nächster Schritt: Entwurf prüfen/freigeben; handgeschriebene Notizen erst "
          "nach Freigabe mit Diff ändern.")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
