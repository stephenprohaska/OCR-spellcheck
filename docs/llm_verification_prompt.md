# Optional LLM Tiebreaker — Ambiguous Glyph Verification

The deterministic pipeline (`pdf_spellcheck.py check`) flags candidate typos and
tells you the page/line of each. Most flags are obvious. A small set are
**genuinely ambiguous** because the document's font makes certain letters look
like other letters (e.g. **e vs c**, **o vs d**, **l vs I vs 1**, **s vs f**,
**rn vs m**). For those, a native-vision LLM can look at the actual rendered
pixels and act as a tiebreaker.

> This step is **not deterministic** — it is a judgment aid, not part of the
> reproducible pipeline. Use it only on the handful of words where the two OCR
> passes disagree or the glyph is unclear.

## How to use it

1. Run `pdf_spellcheck.py check <pdf>` and note the ambiguous words (usually the
   ones where `verify/tess_<p>.txt` and `verify/ocr_<p>.txt` disagree, or where
   the suggestion is a one-letter change).
2. Render the relevant pages at high DPI:
   `pdf_spellcheck.py verify <pdf> --pages 8,69,72`
3. Feed each rendered page image (or a tight crop of just the word) plus the
   prompt below to a vision model.
4. Read back the determination table.

## The prompt

```
You are verifying ambiguous OCR readings by looking at the actual rendered page
images. Two OCR engines already produced text; some readings are questionable
because the document's font makes certain letters look like other letters. You
can see the real glyph shapes, so you are the tiebreaker.

## How to work — do this for EACH target word
1. LOCATE the target word in the image. If a crop of just the word is provided, use it.
2. BLIND READ FIRST. Transcribe the word exactly as the glyphs appear, letter by
   letter. Do NOT use the "candidate" word yet. This is your honest read of the shapes.
3. FLAG AMBIGUOUS LETTERS. For any letter that could be two different letters, name
   both candidates and say which the shape favors, with the visual reason. Examples:
   - "open on the left side -> c; closed loop with a crossbar -> e"
   - "tall closed oval -> o; oval with a vertical stem on the right -> d"
4. CONTEXT CHECK. Look at other instances of the same word on the page and the
   surrounding words. If the word appears elsewhere and is legible there, compare the glyph.
5. COMPARE your blind read to the candidate word below.
6. DETERMINE exactly one of:
   - ORIGINAL CORRECT — the page really says the correct word; the OCR misread it. (Do NOT fix.)
   - REAL TYPO — the page genuinely contains the misspelling. (Fix it.)
   - AMBIGUOUS — the glyph is genuinely unclear. Give your best guess but mark it AMBIGUOUS. (Needs a human.)
7. CONFIDENCE: high / medium / low.

## Rules (important)
- Look at the glyph; do not answer from memory. Do not output the candidate word
  just because it is a real word. If the shape reads as the other letter, say so —
  even if that makes the word nonsensical.
- Report what you see, not what you expect. A "wrong" reading you are confident in
  is more useful than a "correct" reading you assumed.
- If it is truly ambiguous, say AMBIGUOUS. Do not guess between two letters you
  cannot distinguish.
- One word at a time. Keep each determination independent.
- You are transcribing, not proofreading. Do not "fix" the word in your blind read.

## Output format
Return a Markdown table, one row per target word:

| Page | Word | Blind read | Ambiguous letter(s) | Determination | Confidence | Note |
|------|------|-----------|---------------------|---------------|------------|------|

After the table, add a short Summary listing only the words you marked REAL TYPO
(to fix) and any AMBIGUOUS words (need a human).

## Target words to verify
The "Candidate" column is the likely-correct spelling for context only — blind read first.

| Page | OCR read | Candidate | Why flagged |
|------|----------|-----------|-------------|
| <p>  | <word>   | <word>    | <e/c, o/d, ...> |
```

Fill in the last table with the specific words/pages you want adjudicated, then
send the rendered page image(s) along with the prompt.
