#!/usr/bin/env python3
"""
pdf_spellcheck.py — Cross-reference spelling errors in a PDF across two tools
and report exactly WHERE (page + line) each candidate appears.

Point it at a big PDF:

    python3 pdf_spellcheck.py check "My Big Document.pdf"

Pipeline
--------
  1. If the PDF has no usable text layer, OCR it first (ocrmypdf).
  2. Extract text page-by-page (pdftotext), preserving page numbers.
  3. Run TWO independent spellcheckers over every page:
       - pyspellchecker  (dictionary: flags words not in a large English dict)
       - codespell       (curated map of common misspellings -> corrections)
  4. Cross-reference the two: a word flagged by BOTH is a stronger candidate
     than one flagged by only one.
  5. Write a page-annotated report so you can jump straight to the page:
       - spellcheck_report.txt  (human-readable, grouped by page)
       - spellcheck_report.csv  (page,line,word,tools,suggestion,context)

Subcommands
-----------
  check   <pdf>   Run the full pipeline (the default).
  ocr     <pdf>   Just OCR the PDF into a searchable copy.
  verify  <pdf>   Re-render given pages at high DPI + a fresh tesseract pass,
                  to adjudicate whether a flag is a real typo or an OCR misread.

See README.md for the full workflow, the decision rule, and options.
"""

from __future__ import annotations

import argparse
import csv
import os
import re
import shutil
import subprocess
import sys
import tempfile
from collections import defaultdict
from dataclasses import dataclass, field
from pathlib import Path

HERE = Path(__file__).resolve().parent
DEFAULT_DICT = HERE / "data" / "custom_words.txt"
DEFAULT_WORKDIR = HERE / "work"

# A word must be at least this many characters to be reported (skip "a", "i", ...).
MIN_WORD_LEN = 2


# --------------------------------------------------------------------------- #
# Data model
# --------------------------------------------------------------------------- #
@dataclass
class Finding:
    """One unique flagged word and every place it appears in the PDF."""

    word: str
    tools: set = field(default_factory=set)          # {"pyspellchecker", "codespell"}
    suggestions: set = field(default_factory=set)    # candidate corrections
    # page -> list of (line_number, context_line)
    occurrences: dict = field(default_factory=lambda: defaultdict(list))
    count: int = 0

    @property
    def pages(self) -> list:
        return sorted(self.occurrences)

    @property
    def tool_label(self) -> str:
        if self.tools == {"pyspellchecker", "codespell"}:
            return "BOTH"
        return next(iter(self.tools)) if self.tools else "?"


# --------------------------------------------------------------------------- #
# PDF helpers (poppler-utils: pdftotext, pdfinfo, pdftoppm)
# --------------------------------------------------------------------------- #
def _run(cmd: list, **kw) -> subprocess.CompletedProcess:
    return subprocess.run(cmd, capture_output=True, text=True, **kw)


def require_tool(name: str) -> None:
    """Exit with a friendly message if a required CLI tool is missing."""
    if shutil.which(name) is None:
        sys.exit(f"ERROR: '{name}' not found on PATH. Run ./install_tools.sh first.")


def get_page_count(pdf: Path) -> int | None:
    out = _run(["pdfinfo", str(pdf)]).stdout
    m = re.search(r"Pages:\s+(\d+)", out)
    return int(m.group(1)) if m else None


def has_text_layer(pdf: Path, sample_pages: int = 5) -> bool:
    """Heuristic: does the PDF already carry a usable text layer?"""
    out = _run(["pdftotext", "-f", "1", "-l", str(sample_pages), str(pdf), "-"])
    words = re.findall(r"[A-Za-z]{2,}", out.stdout)
    return len(words) > 10


def extract_pages(pdf: Path) -> list:
    """Return a list of (page_number, text) tuples, one per PDF page.

    pdftotext separates pages with a form-feed (\\f). We split on that and
    align the result to the real page count so empty pages keep their number.
    """
    out = _run(["pdftotext", str(pdf), "-"])
    parts = out.stdout.split("\f")
    n = get_page_count(pdf)
    if n is not None:
        # Drop trailing empty chunks (pdftotext may emit a final \f).
        while len(parts) > n and parts and not parts[-1].strip():
            parts.pop()
        while len(parts) < n:
            parts.append("")
    return [(i + 1, p) for i, p in enumerate(parts)]


def ocr_pdf(src: Path, dst: Path, lang: str = "eng", force: bool = False) -> Path:
    """OCR a PDF into a searchable copy using ocrmypdf."""
    require_tool("ocrmypdf")
    cmd = ["ocrmypdf", "--language", lang]
    if force:
        cmd.append("--force-ocr")
    cmd += [str(src), str(dst)]
    print(f"==> OCR: {src.name} -> {dst.name}")
    subprocess.run(cmd, check=True)
    return dst


# --------------------------------------------------------------------------- #
# Spellcheckers
# --------------------------------------------------------------------------- #
def load_custom_words(path: Path) -> set:
    words = set()
    if path and Path(path).exists():
        for line in Path(path).read_text(encoding="utf-8", errors="replace").splitlines():
            w = line.strip()
            if w and not w.startswith("#"):
                words.add(w.lower())
    return words


def _tokenize(line: str) -> list:
    """Words as [A-Za-z']+ runs (apostrophes kept, e.g. "don't")."""
    return re.findall(r"[A-Za-z']+", line)


def spellcheck_pyspellchecker(pages: list, custom: set, min_len: int) -> dict:
    """Dictionary check. Returns {word: Finding} for words not in the dict."""
    from spellchecker import SpellChecker

    spell = SpellChecker()
    if custom:
        spell.word_frequency.load_words(custom)

    findings: dict = {}
    for page, text in pages:
        for lineno, line in enumerate(text.split("\n"), start=1):
            context = line.strip()
            for tok in _tokenize(line):
                w = tok.lower().strip("'")
                if len(w) < min_len or not w.isalpha():
                    continue
                if w in custom or w in spell:
                    continue
                f = findings.setdefault(w, Finding(word=w))
                f.tools.add("pyspellchecker")
                f.occurrences[page].append((lineno, context))
                f.count += 1
                f.suggestions.update(spell.candidates(w))
    return findings


def spellcheck_codespell(pages: list, min_len: int) -> dict:
    """Known-typo check via the codespell CLI. Returns {word: Finding}."""
    # Build one combined file and remember, for each global line, both its PDF
    # page and its per-page line number, so codespell's (global) line numbers
    # map back to the same (page, line) convention pyspellchecker uses.
    lines: list = []
    line_info: list = []  # global line index -> (page, per-page line number)
    for page, text in pages:
        for page_lineno, ln in enumerate(text.split("\n"), start=1):
            lines.append(ln)
            line_info.append((page, page_lineno))
    combined = "\n".join(lines)

    fd, tmp = tempfile.mkstemp(suffix=".txt", text=True)
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as tf:
            tf.write(combined)
        res = _run(["codespell", tmp])
    finally:
        os.unlink(tmp)

    findings: dict = {}
    # codespell line format:  <file>:<line>: <word> ==> <correction>
    for raw in res.stdout.splitlines():
        m = re.match(r"^.+?:(\d+): (\S+) ==> (.+)$", raw)
        if not m:
            continue
        lineno = int(m.group(1))
        word = m.group(2).lower()
        corr = m.group(3).strip()
        if len(word) < min_len or lineno - 1 >= len(line_info):
            continue
        page, page_lineno = line_info[lineno - 1]
        context = lines[lineno - 1].strip()
        f = findings.setdefault(word, Finding(word=word))
        f.tools.add("codespell")
        f.occurrences[page].append((page_lineno, context))
        f.count += 1
        f.suggestions.add(corr)
    return findings


def merge_findings(*dicts: dict) -> dict:
    """Merge several {word: Finding} maps into one, unioning tools/occurrences.

    Both tools report the same (page, line) for a shared hit, so occurrences are
    de-duplicated by (page, line) and the count is the number of unique locations.
    """
    merged: dict = {}
    for d in dicts:
        for word, f in d.items():
            m = merged.setdefault(word, Finding(word=word))
            m.tools |= f.tools
            m.suggestions |= f.suggestions
            for page, occs in f.occurrences.items():
                m.occurrences[page].extend(occs)
    for m in merged.values():
        for page in list(m.occurrences):
            seen: set = set()
            uniq = []
            for lineno, ctx in m.occurrences[page]:
                if lineno not in seen:
                    seen.add(lineno)
                    uniq.append((lineno, ctx))
            m.occurrences[page] = uniq
        m.count = sum(len(v) for v in m.occurrences.values())
    return merged


# --------------------------------------------------------------------------- #
# Reporting
# --------------------------------------------------------------------------- #
def _suggestion_str(f: Finding) -> str:
    return ", ".join(sorted(f.suggestions)) if f.suggestions else "no suggestions"


def write_report_txt(findings: dict, meta: dict, path: Path) -> None:
    both = [w for w, f in findings.items() if f.tools == {"pyspellchecker", "codespell"}]
    lines = [
        "PDF SPELLCHECK REPORT",
        "=" * 70,
        f"PDF:            {meta['pdf']}",
        f"Pages:          {meta['pages']}",
        f"Tools:          pyspellchecker, codespell",
        f"Custom words:   {meta['custom']}",
        f"Unique flagged: {len(findings)}   (flagged by BOTH tools: {len(both)})",
        "",
        "SUMMARY (by confidence, then page)",
        "-" * 70,
        f"{'WORD':<20}{'PAGES':<24}{'TOOLS':<16}SUGGESTION",
        "-" * 70,
    ]
    # Sort: BOTH first, then by first page, then word.
    order = sorted(
        findings.values(),
        key=lambda f: (0 if f.tool_label == "BOTH" else 1, f.pages[0] if f.pages else 0, f.word),
    )
    for f in order:
        pages = ",".join(str(p) for p in f.pages)
        lines.append(f"{f.word:<20}{pages:<24}{f.tool_label:<16}{_suggestion_str(f)}")

    lines += ["", "DETAIL (grouped by page — jump to these pages in the PDF)", "-" * 70]
    by_page: dict = defaultdict(list)
    for f in findings.values():
        for page, occs in f.occurrences.items():
            by_page[page].append((f, occs))
    for page in sorted(by_page):
        lines.append(f"\nPAGE {page}")
        for f, occs in sorted(by_page[page], key=lambda x: x[0].word):
            for lineno, context in occs:
                ctx = context if len(context) <= 90 else context[:87] + "..."
                lines.append(f"  line {lineno:<4} {f.word}  [{f.tool_label}]  -> {_suggestion_str(f)}")
                if ctx:
                    lines.append(f"           | {ctx}")

    path.write_text("\n".join(lines) + "\n", encoding="utf-8")
    print(f"[report] wrote {path}")


def write_report_csv(findings: dict, meta: dict, path: Path) -> None:
    with path.open("w", newline="", encoding="utf-8") as fh:
        w = csv.writer(fh)
        w.writerow(["page", "line", "word", "tools", "suggestion", "context"])
        for f in sorted(findings.values(), key=lambda x: (x.pages[0] if x.pages else 0, x.word)):
            for page in f.pages:
                for lineno, context in f.occurrences[page]:
                    w.writerow([
                        page,
                        lineno,
                        f.word,
                        "+".join(sorted(f.tools)),
                        _suggestion_str(f),
                        context,
                    ])
    print(f"[report] wrote {path}")


# --------------------------------------------------------------------------- #
# Subcommands
# --------------------------------------------------------------------------- #
def _resolve_searchable_pdf(pdf: Path, args, workdir: Path) -> Path:
    """Return the PDF to extract text from, OCRing first if needed."""
    mode = args.ocr
    if mode == "never":
        return pdf
    if mode == "always":
        dst = workdir / (pdf.stem + "_ocr.pdf")
        return ocr_pdf(pdf, dst, lang=args.lang, force=True)
    # auto
    if has_text_layer(pdf):
        print(f"==> '{pdf.name}' has a text layer; skipping OCR")
        return pdf
    dst = workdir / (pdf.stem + "_ocr.pdf")
    return ocr_pdf(pdf, dst, lang=args.lang, force=False)


def cmd_check(args) -> int:
    for t in ("pdftotext", "pdfinfo", "codespell"):
        require_tool(t)
    pdf = Path(args.pdf).expanduser().resolve()
    if not pdf.exists():
        sys.exit(f"ERROR: PDF '{pdf}' not found")
    workdir = Path(args.workdir).expanduser().resolve()
    workdir.mkdir(parents=True, exist_ok=True)

    target = _resolve_searchable_pdf(pdf, args, workdir)

    print(f"==> Extracting text from {target.name}")
    pages = extract_pages(target)
    n_pages = get_page_count(target) or len(pages)
    total_words = sum(len(_tokenize(t)) for _, t in pages)
    print(f"    {n_pages} pages, ~{total_words} words")

    custom = load_custom_words(Path(args.dict).expanduser())
    print(f"==> Spellchecking with pyspellchecker + codespell "
          f"({len(custom)} custom words)")
    findings = merge_findings(
        spellcheck_pyspellchecker(pages, custom, args.min_len),
        spellcheck_codespell(pages, args.min_len),
    )

    # Optional: restrict to specific pages (prune occurrences to those pages).
    if args.pages:
        keep = _parse_page_list(args.pages)
        pruned: dict = {}
        for w, f in findings.items():
            nf = Finding(word=w)
            nf.tools = f.tools
            nf.suggestions = f.suggestions
            for page, occs in f.occurrences.items():
                if page in keep:
                    nf.occurrences[page] = occs
            if nf.occurrences:
                nf.count = sum(len(v) for v in nf.occurrences.values())
                pruned[w] = nf
        findings = pruned

    meta = {
        "pdf": pdf.name,
        "pages": n_pages,
        "custom": len(custom),
    }
    write_report_txt(findings, meta, workdir / "spellcheck_report.txt")
    write_report_csv(findings, meta, workdir / "spellcheck_report.csv")

    both = sum(1 for f in findings.values() if f.tool_label == "BOTH")
    print(f"\nDONE: {len(findings)} unique flagged words "
          f"({both} flagged by BOTH tools). See {workdir / 'spellcheck_report.txt'}")
    return 0


def cmd_ocr(args) -> int:
    require_tool("ocrmypdf")
    pdf = Path(args.pdf).expanduser().resolve()
    if not pdf.exists():
        sys.exit(f"ERROR: PDF '{pdf}' not found")
    workdir = Path(args.workdir).expanduser().resolve()
    workdir.mkdir(parents=True, exist_ok=True)
    dst = workdir / (pdf.stem + "_ocr.pdf")
    ocr_pdf(pdf, dst, lang=args.lang, force=args.force)
    print(f"DONE: {dst}")
    return 0


def cmd_verify(args) -> int:
    """Re-render pages at high DPI + fresh tesseract, to adjudicate flags.

    For each requested page we produce:
      work/verify/orig_<p>.png   the 300 DPI render of the ORIGINAL page
      work/verify/tess_<p>.txt   a fresh tesseract read of that render
      work/verify/ocr_<p>.txt    pdftotext from the searchable PDF (the pass
                                 the spellcheck used)
    Compare tess_<p>.txt vs ocr_<p>.txt: if the fresh 300 DPI read is correct
    and the ocrmypdf pass is wrong, the flag is an OCR artifact (false
    positive); if both read the 'wrong' form, it is a real typo.
    """
    pdf = Path(args.pdf).expanduser().resolve()
    for t in ("pdftoppm", "tesseract", "pdftotext"):
        require_tool(t)
    if not pdf.exists():
        sys.exit(f"ERROR: PDF '{pdf}' not found")
    workdir = Path(args.workdir).expanduser().resolve()
    vdir = workdir / "verify"
    vdir.mkdir(parents=True, exist_ok=True)

    # The searchable PDF (OCR'd copy if present, else the original).
    ocr_pdf_path = workdir / (pdf.stem + "_ocr.pdf")
    text_src = ocr_pdf_path if ocr_pdf_path.exists() else pdf

    pages = _parse_page_list(args.pages)
    if not pages:
        sys.exit("ERROR: no pages given (e.g. --pages 3,7,12 or --pages 3-9)")

    for p in pages:
        _run(["pdftoppm", "-f", str(p), "-l", str(p), "-r", str(args.dpi),
              "-png", str(pdf), str(vdir / f"orig_{p}")])
        pngs = sorted(vdir.glob(f"orig_{p}-*.png"))
        if pngs:
            _run(["tesseract", str(pngs[0]), str(vdir / f"tess_{p}"), "-l", args.lang])
        _run(["pdftotext", "-f", str(p), "-l", str(p), str(text_src),
              str(vdir / f"ocr_{p}.txt")])
        print(f"  page {p}: render + tesseract + pdftotext done")
    print(f"DONE: {len(pages)} pages -> {vdir}")
    print("Compare verify/tess_<p>.txt (fresh 300 DPI) vs verify/ocr_<p>.txt (ocrmypdf).")
    return 0


def _parse_page_list(spec: str) -> set:
    """Parse '3,7,12' and/or '3-9' into a set of ints."""
    out = set()
    for part in spec.split(","):
        part = part.strip()
        if not part:
            continue
        if "-" in part:
            a, b = part.split("-", 1)
            out.update(range(int(a), int(b) + 1))
        else:
            out.add(int(part))
    return out


# --------------------------------------------------------------------------- #
# CLI
# --------------------------------------------------------------------------- #
def build_parser() -> argparse.ArgumentParser:
    p = argparse.ArgumentParser(
        prog="pdf_spellcheck.py",
        description="Cross-reference spelling errors in a PDF across two tools "
                    "and report the page/line of each.",
    )
    sub = p.add_subparsers(dest="cmd")

    def add_common(sp):
        sp.add_argument("--ocr", choices=["auto", "always", "never"], default="auto",
                        help="OCR policy: auto (only if no text layer), always, "
                             "or never (use the PDF as-is). Default: auto.")
        sp.add_argument("--lang", default="eng", help="OCR language code (default: eng)")
        sp.add_argument("--workdir", default=str(DEFAULT_WORKDIR),
                        help="Where to write intermediate files + reports.")

    c = sub.add_parser("check", help="Run the full pipeline (default).")
    c.add_argument("pdf", help="Path to the PDF to check.")
    c.add_argument("--dict", default=str(DEFAULT_DICT),
                   help="Optional custom dictionary (one word per line).")
    c.add_argument("--min-len", type=int, default=MIN_WORD_LEN,
                   help="Ignore flagged words shorter than this (default: 2).")
    c.add_argument("--pages", default=None,
                   help="Only report words on these pages (e.g. '3,7,12' or '3-9').")
    add_common(c)
    c.set_defaults(func=cmd_check)

    o = sub.add_parser("ocr", help="Just OCR the PDF into a searchable copy.")
    o.add_argument("pdf", help="Path to the PDF to OCR.")
    o.add_argument("--force", action="store_true",
                   help="Re-OCR even pages that already have a text layer.")
    add_common(o)
    o.set_defaults(func=cmd_ocr)

    v = sub.add_parser("verify",
                       help="Re-render pages at high DPI + fresh tesseract to "
                            "adjudicate ambiguous flags.")
    v.add_argument("pdf", help="Path to the ORIGINAL PDF.")
    v.add_argument("--pages", required=True,
                   help="Pages to verify (e.g. '3,7,12' or '3-9').")
    v.add_argument("--dpi", type=int, default=300, help="Render DPI (default: 300).")
    add_common(v)
    v.set_defaults(func=cmd_verify)

    return p


def main(argv=None) -> int:
    if argv is None:
        argv = sys.argv[1:]
    # Convenience: `pdf_spellcheck.py file.pdf` == `pdf_spellcheck.py check file.pdf`.
    known = {"check", "ocr", "verify"}
    if argv and argv[0] not in known and not argv[0].startswith("-"):
        argv = ["check", *argv]
    args = build_parser().parse_args(argv)
    if not getattr(args, "func", None):
        build_parser().print_help()
        return 1
    return args.func(args)


if __name__ == "__main__":
    raise SystemExit(main())
