"""Count lines of query text: non-blank lines that are not pure comments (-- or //), of the exact statement
strings the benchmarks run. Writes results/loc.json."""
import json, os
from common import RESULTS
from variants import statement, V3_STEP1, ME_STEP1, PREFIX
import bench_graph as g
import g5


def n(sql):
    return sum(1 for l in sql.splitlines() if l.strip() and not l.strip().startswith(("--", "//")))


out = {"prefix_chain_and_tokens (shared by all PG variants)": n(PREFIX)}
for v in ("V1", "V2", "V3", "V3b", "V4", "V1p", "V2p"):
    for kind in ("keyword", "vector"):
        extra = n(V3_STEP1) if v == "V3" else (n(ME_STEP1) if v.endswith("p") else 0)
        out[f"{v} {kind} (whole request)"] = n(statement(v, kind)) + extra
out["PG list readable docs (V2, G1)"] = n(g.PG_G1)
out["PG point check (V2, G2)"] = n(g.PG_G2)
out["Cypher G1 list readable docs"] = n(g.CY_G1)
out["Cypher G2 point check"] = n(g.CY_G2)
out["Cypher G5 ANN + permission filter"] = n(g5.CY_ANN)
out["PG G3c move subtree"] = n(g.PG_G3C)
out["Cypher G3c move subtree"] = n(g.CY_G3C)
print(json.dumps(out, indent=1))
json.dump(out, open(os.path.join(RESULTS, "loc.json"), "w"), indent=1)
