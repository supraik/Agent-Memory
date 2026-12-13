"""E-04: ingest = bytes -> [(line_no starting at 1, text)]."""
import unicodedata


def naive_ingest(data: bytes) -> list[tuple[int, str]]:
    return list(enumerate(data.decode("utf-8").split("\n"), start=1))


def splitlines_ingest(data: bytes) -> list[tuple[int, str]]:
    """Tempting alternative: utf-8-sig + str.splitlines()."""
    return list(enumerate(data.decode("utf-8-sig").splitlines(), start=1))


def normalized_ingest(data: bytes) -> list[tuple[int, str]]:
    text = data.decode("utf-8-sig")                      # rule 1: strip BOM (strict on bad UTF-8)
    text = text.replace("\r\n", "\n").replace("\r", "\n")  # rule 2: CRLF, then lone CR -> LF
    lines = text.split("\n")                              # rule 3a: split on LF ONLY
    if lines[-1] == "":                                   # rule 3b: final terminator is not a line;
        lines.pop()                                       #   ""->0 lines, "\n"->1, "\n\n"->2
    lines = [unicodedata.normalize("NFC", l) for l in lines]  # rule 4: NFC
    return list(enumerate(lines, start=1))
