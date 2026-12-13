"""Recall check for vector search. For every variant x readable fraction x setting, 50 queries:
rows returned and recall@10 against the exact filtered top-10.

Exact answer: brute force in numpy over the chunks the pure-Python reference says the user may read
(cosine distance = 1 - dot, vectors are unit length). Cross-checked against Postgres itself with index
scans disabled (SET enable_indexscan = off, so HNSW cannot be used) for 5 queries per fraction.
Writes results/recall.json."""
import json, os, re, time
import numpy as np, psycopg
from pgvector.psycopg import register_vector
from common import *
from variants import *

NQ = 50
SETTINGS = {
    "ef40": {"hnsw.ef_search": "40", "hnsw.iterative_scan": "off"},
    "ef200": {"hnsw.ef_search": "200", "hnsw.iterative_scan": "off"},
    "ef40+relaxed": {"hnsw.ef_search": "40", "hnsw.iterative_scan": "relaxed_order", "hnsw.max_scan_tuples": "20000"},
    "ef40+relaxed+max_scan_200k": {"hnsw.ef_search": "40", "hnsw.iterative_scan": "relaxed_order", "hnsw.max_scan_tuples": "200000"},
}


def main():
    meta, _, emb = load()
    emb = np.asarray(emb)
    qs = query_vectors(NQ, seed=2024)
    exact = {}
    for frac, uid in TEST_USERS.items():
        ids = np.array(sorted(readable_chunks(meta, uid)))
        sims = qs @ emb[ids].T
        exact[frac] = [list(ids[np.argsort(-s, kind="stable")[:10]]) for s in sims]
    out = {"nq": NQ, "settings": SETTINGS, "cells": [], "exact_crosscheck": []}
    with psycopg.connect(PG_DSN, autocommit=True) as conn:
        register_vector(conn)
        conn.execute("SET plan_cache_mode = force_custom_plan")
        cur = conn.cursor()
        conn.execute("LOAD 'vector'")  # registers the hnsw.* settings in this session
        out["pgvector_version"] = conn.execute("SELECT extversion FROM pg_extension WHERE extname='vector'").fetchone()[0]
        out["defaults"] = {k: conn.execute(f"SHOW {k}").fetchone()[0] for k in
                           ("hnsw.ef_search", "hnsw.iterative_scan", "hnsw.max_scan_tuples", "hnsw.scan_mem_multiplier")}
        # cross-check numpy ground truth against Postgres exact search
        conn.execute("SET enable_indexscan = off")
        for frac, uid in TEST_USERS.items():
            for i in range(5):
                got = [r[0] for r in run(cur, "V1", "vector", {"uid": uid, "v": qs[i]})]
                out["exact_crosscheck"].append({"fraction": frac, "q": i, "match": got == [int(x) for x in exact[frac][i]]})
        conn.execute("RESET enable_indexscan")
        print("exact crosscheck all match:", all(x["match"] for x in out["exact_crosscheck"]), flush=True)
        for sname, st in SETTINGS.items():
            for k, val in st.items():
                conn.execute(f"SET {k} = '{val}'")
            for frac, uid in TEST_USERS.items():
                for v in VARIANTS:
                    p0 = {"uid": uid, "v": qs[0]}
                    if v == "V3":
                        p0["ids"] = cur.execute(V3_STEP1, {"uid": uid}).fetchone()[0]
                    if v in ("V1p", "V2p"):
                        p0["toks"], p0["names"] = cur.execute(ME_STEP1, {"uid": uid}).fetchone()
                    plan = "\n".join(r[0] for r in cur.execute("EXPLAIN " + statement(v, "vector"), p0).fetchall())
                    rec, rows, lat = [], [], []
                    for i in range(NQ):
                        t = time.perf_counter()
                        got = [r[0] for r in run(cur, v, "vector", {"uid": uid, "v": qs[i]})]
                        lat.append((time.perf_counter() - t) * 1000)
                        rows.append(len(got))
                        rec.append(len(set(got) & set(int(x) for x in exact[frac][i])) / 10)
                    cell = {"setting": sname, "fraction": frac, "variant": v, "n": NQ,
                            "hnsw_in_plan": "chunks_hnsw" in plan,
                            "mean_rows": float(np.mean(rows)), "min_rows": min(rows), "queries_with_10_rows": sum(r == 10 for r in rows),
                            "mean_recall": float(np.mean(rec)), "min_recall": min(rec),
                            "median_ms": pct(lat, 50), "p95_ms": pct(lat, 95), "rows": rows, "recall": rec}
                    out["cells"].append(cell)
                    print(sname, frac, v, "hnsw" if cell["hnsw_in_plan"] else "exact-plan",
                          "rows %.1f recall %.3f med %.1fms" % (cell["mean_rows"], cell["mean_recall"], cell["median_ms"]), flush=True)
            for k in st:
                conn.execute(f"RESET {k}")
    json.dump(out, open(os.path.join(RESULTS, "recall.json"), "w"), indent=1)


if __name__ == "__main__":
    main()
