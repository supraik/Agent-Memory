## E-04: Line normalization and citation stability
Hypothesis: (written before any code)
A naive `body.decode("utf-8").split("\n")` breaks citation stability in these cases: CRLF (stray "\r" left in text, so text differs from the LF upload), lone CR (whole file becomes 1 line), UTF-8 BOM (U+FEFF glued to line 1), trailing newline (phantom empty last line), empty file (1 line instead of 0), only-newlines files (n+1 lines instead of n), mixed endings. It gets long lines, tabs, Hindi and emoji right (line numbers do not depend on them). Four rules fix everything: (1) decode with utf-8-sig, (2) replace "\r\n" then lone "\r" with "\n", (3) split on "\n" only and drop the single empty element produced by a final terminator, (4) NFC-normalize text. I expect str.splitlines() to over-split on \x0b \x0c \x1c-\x1e \x85     and so be wrong for text containing those. I expect NFC to be irrelevant to line numbers but relevant to text equality of composed vs decomposed input.

(Hypothesis outcome: mostly confirmed. Corrections to my prediction: naive is wrong on EVERY file with a trailing newline, including plain LF and Hindi/emoji files, because of the phantom last line, not because of the script. Also splitlines() is wrong on NFC cases, which I had not predicted; and "long line" only fails via the trailing newline.)

Setup: Windows 11 Home, 12 logical CPUs (no timings reported), Python 3.12 venv (note: this machine's `python` is the msys64 build, venv layout is `.venv/bin`), pytest. No DB. Files: `ingest.py` (naive_ingest, splitlines_ingest, normalized_ingest), `cases.py` (33 byte-level cases + 4 base documents; longest line 1,000,000 chars), `test_ingest.py`, `report.py`. Input is raw bytes; output is list of (line_no from 1, text).

Sanity check: PASS. Final run: 109 tests, **79 passed, 30 xfailed (strict), 0 failed**. Verified: (a) normalized_ingest passes all 33 cases; (b) the 24 naive failures and 6 splitlines failures are strict xfails, so the suite would fail if either unexpectedly passed (this caught my own first wrong guess: naive "lf"/hindi/emoji also fail); (c) naive passes 9 cases, so the harness does distinguish pass from fail; (d) a deliberately broken ingest (CRLF-only fix) is detected as wrong on lone CR and trailing LF; (e) for every base document, LF and CRLF versions give identical lists under normalized_ingest, and so do all 12 variants (LF/CRLF/CR x trailing/no trailing x BOM/no BOM), while naive is unstable for every base; (f) the line-number-vs-NFC claim was checked by the nukta cases (both forms are 1 line under every implementation).

Results (ok = equals the expected list; naive = utf-8 + split("\n"); splitlines = utf-8-sig + splitlines()):

| case | naive | splitlines | normalized | why naive is wrong |
|---|---|---|---|---|
| lf ("a\nb\nc\n") | WRONG | ok | ok | phantom empty line 4 |
| crlf | WRONG | ok | ok | "\r" stays in text; plus phantom line |
| lone_cr | WRONG | ok | ok | whole file = 1 line |
| bom_lf / bom_crlf | WRONG | ok | ok | U+FEFF glued to line 1 text |
| bom_only | WRONG | ok | ok | 1 line "﻿" instead of 0 |
| trailing_lf, trailing_crlf | WRONG | ok | ok | phantom last line (+ "\r") |
| no_trailing_nl | ok | ok | ok | |
| no_trailing_crlf | WRONG | ok | ok | "\r" in text |
| empty | WRONG | ok | ok | 1 line "" instead of 0 |
| only_lf "\n\n" | WRONG | ok | ok | 3 lines instead of 2 |
| only_crlf / only_cr | WRONG | ok | ok | "\r" text / 1 line |
| single_lf | WRONG | ok | ok | 2 lines instead of 1 |
| blank_mid_and_end | WRONG | ok | ok | phantom line |
| mixed_endings, cr_cr_lf | WRONG | ok | ok | "\r" in text, lone CR not a break |
| long_line (1M chars, trailing nl) | WRONG | ok | ok | phantom line only |
| long_line_no_trailing | ok | ok | ok | length is not a problem |
| tabs | ok | ok | ok | tabs untouched |
| hindi, emoji (trailing nl) | WRONG | ok | ok | phantom line only |
| hindi_no_trailing, emoji_no_trailing | ok | ok | ok | script/emoji irrelevant to lines |
| hindi_crlf_bom | WRONG | ok | ok | BOM + "\r" + phantom |
| decomposed_accent (e + U+0301) | WRONG | WRONG | ok | phantom line; text not NFC |
| hindi_nukta_decomposed (U+0915 U+093C) | WRONG | ok | ok | phantom line |
| hindi_nukta_precomposed (U+0958) | WRONG | WRONG | ok | phantom line; text differs from decomposed form unless NFC |
| vt_ff_inside (\x0b, \x0c) | ok | WRONG | ok | splitlines() splits inside a line |
| fs_gs_rs_inside (\x1c-\x1e) | ok | WRONG | ok | same |
| nel_inside (U+0085) | ok | WRONG | ok | same |
| ls_ps_inside (U+2028, U+2029) | ok | WRONG | ok | same |

Naive wrong: 24 of 33. Splitlines wrong: 6 of 33 (4 extra-separator cases, 2 NFC-only cases). Normalized wrong: 0 of 33.

Explicit rules chosen (normalized_ingest):
1. Decode with `utf-8-sig` (strict; strips a leading BOM; invalid UTF-8 raises, so reject the upload rather than guess).
2. Replace "\r\n" -> "\n", then lone "\r" -> "\n" (order matters; "\r\r\n" = 2 breaks).
3. Split on "\n" ONLY (never str.splitlines()). A final terminator is not a line: drop one trailing empty element. Consequences: empty file = 0 lines; "\n" = 1 empty line; "\n\n" = 2 empty lines; "a" and "a\n" are identical; "a\n\n" = 2 lines.
4. NFC-normalize each line's text. Tabs preserved verbatim (no expansion). No trimming of spaces. Control chars (\x0b, \x0c, \x1c-\x1e, \x85, U+2028/9) kept inside the line.

Conclusion: The hypothesis held: naive split("\n") breaks citations on 24 of 33 cases, chiefly from the phantom last line after a trailing newline, stray "\r" from CRLF, lone CR, and BOM; the four rules above make LF/CRLF/CR/BOM/trailing-newline variants of the same document yield identical (line_no, text) lists. str.splitlines() is a real problem (it splits on 6+ extra characters that occur in pasted or extracted text such as form feeds from PDFs and U+2028 from web copy, shifting every later line number), so it was rejected. NFC does not affect line numbers at all; it only makes text equal across composed/decomposed input (matters for quote matching and for citing the same text from differently-produced files), so I chose to apply it; the cost is that stored text may differ from the uploaded bytes (e.g. U+0958 becomes U+0915 U+093C), so keep the original bytes if byte-exact display is needed. Confidence medium-high for the line-numbering rules, medium for the NFC choice.

Limitations: Fixtures are hand-built; no real-world corpus (PDF/Word extraction, real Hindi documents) was tried. Only UTF-8 input is handled; UTF-16 (BOM FF FE), Latin-1/cp1252 uploads would raise or mis-decode and need a separate decision. Citation stability is only across re-ingest of the same logical content; edits to a file shift lines by design. Treating lone CR as a line break is a choice: a file containing a stray CR inside a line (e.g. overstrike or progress-bar output) would split. Naive "WRONG" is judged against my own expected values (the rules above), so ambiguous cases (empty = 0 lines, trailing newline not a line) are policy, not fact. No timing was measured; the 1M-char line test checks only correctness.

Would change the decision if: Users need to cite empty trailing lines or distinguish "a" from "a\n" (rule 3 would change); the product must display text byte-exactly (drop NFC or store raw); a downstream viewer or editor numbers lines using splitlines-style or lone-CR-is-not-a-break semantics (the citation convention must match that viewer, then change rules 2/3); or non-UTF-8 uploads turn out to be common.
