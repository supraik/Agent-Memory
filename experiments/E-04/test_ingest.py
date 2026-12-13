import pytest
from cases import CASES, BASES, BOM
from ingest import naive_ingest, normalized_ingest, splitlines_ingest

# Filled from the first report run; strict xfail means: if naive unexpectedly passes, the suite fails.
NAIVE_FAILS = {
    "lf", "hindi", "emoji", "crlf", "lone_cr", "bom_lf", "bom_crlf", "bom_only", "trailing_lf", "trailing_crlf",
    "empty", "only_lf", "only_crlf", "only_cr", "single_lf", "blank_mid_and_end", "mixed_endings",
    "cr_cr_lf", "no_trailing_crlf", "long_line", "hindi_crlf_bom", "hindi_nukta_decomposed",
    "hindi_nukta_precomposed", "decomposed_accent",
}
SPLITLINES_FAILS = {"decomposed_accent", "hindi_nukta_precomposed", "vt_ff_inside", "fs_gs_rs_inside", "nel_inside", "ls_ps_inside"}


@pytest.mark.parametrize("name", CASES)
def test_normalized(name):
    data, expected = CASES[name]
    assert normalized_ingest(data) == expected


@pytest.mark.parametrize("name", [
    pytest.param(n, marks=pytest.mark.xfail(strict=True, reason="naive split wrong")) if n in NAIVE_FAILS else n
    for n in CASES])
def test_naive(name):
    data, expected = CASES[name]
    assert naive_ingest(data) == expected


@pytest.mark.parametrize("name", [
    pytest.param(n, marks=pytest.mark.xfail(strict=True, reason="splitlines over-splits")) if n in SPLITLINES_FAILS else n
    for n in CASES])
def test_splitlines(name):
    data, expected = CASES[name]
    assert splitlines_ingest(data) == expected


# ---- citation stability: same logical file, different encodings of line endings ----
def variants(lines):
    """Yield (label, bytes) of the same logical document with different framings."""
    body = "\n".join(lines)
    for eol_name, eol in [("lf", "\n"), ("crlf", "\r\n"), ("cr", "\r")]:
        for trail in (True, False):
            for bom in (False, True):
                text = eol.join(lines) + (eol if trail else "")
                # a doc whose last line is "" and has no trailing eol is indistinguishable; skip
                if not trail and lines and lines[-1] == "":
                    continue
                yield f"{eol_name}-trail{int(trail)}-bom{int(bom)}", (BOM if bom else b"") + text.encode()


@pytest.mark.parametrize("base", BASES)
def test_citation_stability_normalized(base):
    lines = BASES[base]
    ref = list(enumerate(lines, 1))
    for label, data in variants(lines):
        assert normalized_ingest(data) == ref, label


@pytest.mark.parametrize("base", BASES)
def test_citation_stability_naive_breaks(base):
    """Harness check: naive must NOT be stable for at least one variant."""
    lines = BASES[base]
    ref = list(enumerate(lines, 1))
    assert any(naive_ingest(d) != ref for _, d in variants(lines))


# ---- harness sanity: a deliberately broken ingest must be caught ----
def crlf_only_ingest(data):
    return list(enumerate(data.decode("utf-8-sig").replace("\r\n", "\n").split("\n"), 1))


def test_harness_catches_broken_impl():
    assert crlf_only_ingest(CASES["lone_cr"][0]) != CASES["lone_cr"][1]
    assert crlf_only_ingest(CASES["trailing_lf"][0]) != CASES["trailing_lf"][1]


def test_crlf_equals_lf_for_every_fixture():
    for base, lines in BASES.items():
        lf = normalized_ingest(("\n".join(lines) + "\n").encode())
        crlf = normalized_ingest(("\r\n".join(lines) + "\r\n").encode())
        assert lf == crlf and len(lf) == len(lines), base
