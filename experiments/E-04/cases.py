# Source is kept ASCII-only (\u escapes) so editors/shells cannot mangle it.
BOM = b"\xef\xbb\xbf"


def L(*texts):  # expected result helper
    return [(i, t) for i, t in enumerate(texts, 1)]


LONG = "x" * 1_000_000
HI1 = "नमस्ते"            # namaste
HI2 = "दुनिया"            # duniya
HI3 = "कंपनी नीति"  # company policy
FAMILY = "\U0001F468‍\U0001F469‍\U0001F467"   # ZWJ sequence
FLAG = "\U0001F1EE\U0001F1F3"
GRIN = "\U0001F600"

# name -> (bytes, expected normalized result)
CASES = {
    "lf":                (b"a\nb\nc\n",              L("a", "b", "c")),
    "crlf":              (b"a\r\nb\r\nc\r\n",        L("a", "b", "c")),
    "lone_cr":           (b"a\rb\rc\r",              L("a", "b", "c")),
    "bom_lf":            (BOM + b"a\nb\n",           L("a", "b")),
    "bom_crlf":          (BOM + b"a\r\nb\r\n",       L("a", "b")),
    "bom_only":          (BOM,                       []),
    "trailing_lf":       (b"a\nb\n",                 L("a", "b")),
    "no_trailing_nl":    (b"a\nb",                   L("a", "b")),
    "trailing_crlf":     (b"a\r\nb\r\n",             L("a", "b")),
    "no_trailing_crlf":  (b"a\r\nb",                 L("a", "b")),
    "empty":             (b"",                       []),
    "only_lf":           (b"\n\n",                   L("", "")),
    "only_crlf":         (b"\r\n\r\n",               L("", "")),
    "only_cr":           (b"\r\r",                   L("", "")),
    "single_lf":         (b"\n",                     L("")),
    "blank_mid_and_end": (b"a\n\nb\n\n",             L("a", "", "b", "")),
    "mixed_endings":     (b"a\r\nb\nc\rd\r\ne",      L("a", "b", "c", "d", "e")),
    "cr_cr_lf":          (b"a\r\r\nb",               L("a", "", "b")),
    "long_line":         (b"s\n" + LONG.encode() + b"\ne\n", L("s", LONG, "e")),
    "tabs":              (b"\ta\tb\t\n\t\tc",        L("\ta\tb\t", "\t\tc")),
    "hindi":             ((HI1 + "\n" + HI3 + "\n").encode(), L(HI1, HI3)),
    "emoji":             (("hi " + GRIN + "\n" + FAMILY + " family " + FLAG + "\n").encode(),
                          L("hi " + GRIN, FAMILY + " family " + FLAG)),
    # same scripts WITHOUT a trailing newline: isolates the script/length effect from the newline effect
    "long_line_no_trailing":  (LONG.encode(), L(LONG)),
    "hindi_no_trailing": ((HI1 + "\n" + HI3).encode(), L(HI1, HI3)),
    "emoji_no_trailing": (("hi " + GRIN + "\n" + FAMILY).encode(), L("hi " + GRIN, FAMILY)),
    "hindi_crlf_bom":    (BOM + (HI1 + "\r\n" + HI2 + "\r\n").encode(), L(HI1, HI2)),
    # same visible text, decomposed input: NFC makes text equal to composed form
    "decomposed_accent": ("café\nok\n".encode(), L("café", "ok")),
    # U+0958 (precomposed KA+NUKTA) is composition-excluded: NFC converges both forms to KA + U+093C
    "hindi_nukta_decomposed":  ("क़\n".encode(), L("क़")),
    "hindi_nukta_precomposed": ("क़\n".encode(),       L("क़")),
    # characters that str.splitlines() splits on but we deliberately do NOT
    "vt_ff_inside":      (b"a\x0bb\x0cc\nd",         L("a\x0bb\x0cc", "d")),
    "fs_gs_rs_inside":   (b"a\x1cb\x1dc\x1ed\ne",    L("a\x1cb\x1dc\x1ed", "e")),
    "nel_inside":        ("a\u0085b\nc".encode(),    L("a\u0085b", "c")),
    "ls_ps_inside":      ("a b c\nd".encode(), L("a b c", "d")),
}

# Base documents (as lists of lines) used for the cross-encoding citation test.
BASES = {
    "ascii":  ["# Title", "", "para one", "para two", ""],  # blank line mid and last
    "hindi":  [HI1, "", HI3 + "\tटैब"],
    "emoji":  [GRIN + " start", "end " + FLAG],
    "single": ["only"],
}
