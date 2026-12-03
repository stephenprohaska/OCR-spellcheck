# PDF Spellcheck: cross-reference typos across two tools, with page locations

Point a script at a big PDF and get a report of candidate spelling errors,
**cross-referenced across two independent spellcheckers**, with the **page and
line** of every hit so you can jump straight to it in the document.

Built for large, often image-based PDFs (scans, photo books, exported
documents) where you want a fast, reproducible first pass before reading
anything by hand.

## How it works

```
                 ┌─────────────────────────────────────────────┐
   big PDF  ──▶  │ 1. OCR (ocrmypdf), only if no text layer    │
                 │ 2. Extract text page-by-page (pdftotext)    │
                 │ 3a. pyspellchecker  (dictionary)            │
                 │ 3b. codespell       (known-typo map)        │
                 │ 4. Cross-reference the two                  │
                 │ 5. Report: page + line + word + tools       │
                 └─────────────────────────────────────────────┘
                              │
                              ▼
              spellcheck_report.txt   (grouped by page)
              spellcheck_report.csv   (page,line,word,tools,suggestion,context)
```

The two tools catch different things, so cross-referencing them is the point:

| Tool | What it flags | Character |
|------|---------------|-----------|
| **pyspellchecker** | any word not in a large English dictionary | broad recall, more false positives (proper nouns, jargon) |
| **codespell** | words matching a curated list of common misspellings | narrow, high precision |

A word flagged by **BOTH** is a much stronger candidate than one flagged by a
single tool. The report sorts BOTH-tool hits to the top and labels each row.

## Install

```bash
./install_tools.sh
```

Installs, per platform:

| Platform | System packages | Python packages |
|----------|-----------------|-----------------|
| macOS (Homebrew) | `poppler tesseract ocrmypdf codespell` | `pyspellchecker ocrmypdf` |
| Debian/Ubuntu (apt) | `poppler-utils tesseract-ocr ocrmypdf codespell` | `pyspellchecker ocrmypdf` |

A virtualenv is recommended for the Python side:

```bash
python3 -m venv .venv && source .venv/bin/activate
python3 -m pip install -r requirements.txt
```

## Quick start

```bash
# The whole thing in one command:
python3 pdf_spellcheck.py check "My Big Document.pdf"

# ...or with a custom dictionary and a working directory:
python3 pdf_spellcheck.py check "My Big Document.pdf" \
    --dict data/custom_words.txt \
    --workdir work
```

Open `work/spellcheck_report.txt`. The **SUMMARY** table lists every flagged
word with the pages it appears on and which tool(s) caught it; the **DETAIL**
section is grouped by page with the surrounding line, so you can open that page
in your PDF viewer and find the word.

## Subcommands

| Command | What it does |
|---------|--------------|
| `check <pdf>` | Full pipeline: OCR (if needed) → extract → both spellcheckers → cross-reference → report. |
| `ocr <pdf>` | Just produce a searchable OCR'd copy (`work/<name>_ocr.pdf`). |
| `verify <pdf> --pages 3,7,12` | Re-render those pages at 300 DPI + a fresh tesseract pass, to adjudicate ambiguous flags. |

### `check` options

| Flag | Default | Meaning |
|------|---------|---------|
| `--ocr {auto,always,never}` | `auto` | `auto` OCRs only if the PDF has no usable text layer; `always` forces a re-OCR; `never` uses the PDF as-is. |
| `--lang` | `eng` | OCR language code. |
| `--dict` | `data/custom_words.txt` | Custom dictionary (one word per line) to whitelist proper nouns / jargon. |
| `--min-len` | `2` | Ignore flagged words shorter than this many characters. |
| `--pages` | none | Only report words on these pages (e.g. `3,7,12` or `3-9`). |
| `--workdir` | `work/` | Where intermediate files and reports are written. |

## Adjudicating ambiguous flags (`verify`)

The spellcheck pass can't tell a **real typo** from an **OCR misread**. Both
look like a "wrong" word in the extracted text. `verify` re-renders specific
pages from the **original** PDF at high DPI and runs a *fresh* tesseract pass,
alongside the `pdftotext` extraction the spellcheck used:

```bash
python3 pdf_spellcheck.py verify "My Big Document.pdf" --pages 8,69,72
```

This writes, per page `p`, into `work/verify/`:

| File | Source |
|------|--------|
| `orig_<p>.png` | 300 DPI render of the original page |
| `tess_<p>.txt` | fresh tesseract read of that render |
| `ocr_<p>.txt` | pdftotext from the searchable PDF (the pass the spellcheck used) |

Decision rule:

- **Both passes read the "wrong" form** → the original genuinely contains the
  error → **real typo** (fix it).
- **Fresh 300 DPI tesseract reads it correctly, the other pass reads it wrong**
  → that pass misread it → **false positive** (original is fine, leave alone).
- **Both read the same non-standard form** → **style / as-written** (author's
  choice, not an error).

The high-DPI tesseract render is the more trustworthy of the two. When in
doubt, trust it. For the last genuinely-ambiguous glyphs (e/c, o/d, l/I), see
`docs/llm_verification_prompt.md` for an optional vision-LLM tiebreaker.

## Custom dictionary

`data/custom_words.txt` is empty by default. Add words you know are correct
(proper nouns, brand names, domain terms) so pyspellchecker stops flagging
them. One word per line; `#` starts a comment; matching is case-insensitive.

A real-world example (438 food/recipe terms) lives at
`data/examples/cookbook_words.txt`. Point `--dict` at any file you like.

## Output format

`spellcheck_report.csv` columns:

| Column | Meaning |
|--------|---------|
| `page` | PDF page number (1-based), where to look |
| `line` | line number within that page's extracted text |
| `word` | the flagged word (lowercased) |
| `tools` | `pyspellchecker`, `codespell`, or `codespell+pyspellchecker` |
| `suggestion` | candidate correction(s) |
| `context` | the surrounding line, to help you locate it visually |

## Files

| File | What |
|------|------|
| `pdf_spellcheck.py` | the whole tool (subcommands: `check`, `ocr`, `verify`) |
| `install_tools.sh` | installs system + Python dependencies (apt or Homebrew) |
| `requirements.txt` | Python dependencies |
| `data/custom_words.txt` | your custom dictionary (empty template) |
| `data/examples/cookbook_words.txt` | example dictionary (438 food terms) |
| `docs/llm_verification_prompt.md` | optional vision-LLM tiebreaker prompt |
| `.gitignore` | excludes PDFs and generated `work/` artifacts |

## Notes

- Large binaries (the input PDF, the OCR'd copy) and everything under `work/`
  are git-ignored. Regenerate them with the pipeline.
- Page numbers in the report are the **original PDF's** page numbers, so they
  map 1:1 to what you see in a PDF viewer.
- The pipeline is fully deterministic: same PDF + same tools → same report.
  Only the optional LLM tiebreaker is non-deterministic.
