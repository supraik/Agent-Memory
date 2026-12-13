"""Print the case table: naive vs splitlines vs normalized, with a why-column."""
from cases import CASES
from ingest import naive_ingest, normalized_ingest, splitlines_ingest

def short(r):
    s = repr([t for _, t in r]); return s if len(s) < 40 else f"{len(r)} lines"

print("| case | naive | splitlines | normalized | naive result |")
print("|---|---|---|---|---|")
for n, (data, exp) in CASES.items():
    nv, sl, nm = naive_ingest(data), splitlines_ingest(data), normalized_ingest(data)
    f = lambda r: "ok" if r == exp else "WRONG"
    print(f"| {n} | {f(nv)} | {f(sl)} | {f(nm)} | {short(nv) if nv != exp else ''} |")
