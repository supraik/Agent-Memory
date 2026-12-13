"""Part 1 latency: variant x search type x readable fraction. One client, prepared statements,
20 warm-up + 200 timed requests per cell; time = whole request (chain CTE + tokens + search, both round trips for V3).
Also: the chain CTE alone for one user at each depth 1..8 of the main tree.
Writes results/bench_pg.json (every per-request latency is kept)."""
import json, os, subprocess, sys, time
import numpy as np, psycopg
from pgvector.psycopg import register_vector
from common import *
from variants import *

WARM, TIMED = 20, 200


def keyword_queries(word_idx, words, n):
    """Single-word queries in three document-frequency bands (share of chunks containing the word)."""
    present = np.zeros(VOCAB, np.int64)
    for start in range(0, N_CHUNKS, 20000):
        blk = word_idx[start:start + 20000]
        for row in blk:
            present[np.unique(row)] += 1
    frac = present / N_CHUNKS
    rng = np.random.default_rng(7)
    bands = {"common(8-12%)": (0.08, 0.12), "mid(0.8-1.2%)": (0.008, 0.012), "rare(0.08-0.12%)": (0.0008, 0.0012)}
    picked = {}
    for b, (lo, hi) in bands.items():
        cand = np.where((frac >= lo) & (frac <= hi))[0]
        k = n // 3 + 1
        picked[b] = [(words[i], int(i) + 1, float(frac[i])) for i in rng.choice(cand, size=k, replace=len(cand) < k)]
        print(b, "candidate words:", len(cand))
    order = []
    names = list(bands)
    for i in range(n):
        b = names[i % 3]
        order.append((b,) + picked[b][i // 3])
    return order  # (band, word, zipf rank, share of chunks)


def docker_mem():
    r = subprocess.run(["docker", "stats", "--no-stream", "--format", "{{.Name}} {{.MemUsage}} {{.CPUPerc}}"],
                       capture_output=True, text=True)
    return r.stdout.strip()


def main():
    meta, word_idx, _ = load()
    kq = keyword_queries(word_idx, meta["words"], WARM + TIMED)
    vq = query_vectors(WARM + TIMED)
    out = {"warm": WARM, "timed": TIMED, "keyword_queries": kq, "cells": [], "docker": []}
    only = sys.argv[1:]  # optional filter: kinds
    with psycopg.connect(PG_DSN, autocommit=True) as conn:
        register_vector(conn)
        cur = conn.cursor()
        conn.execute("CREATE EXTENSION IF NOT EXISTS pg_prewarm")
        for rel in ("chunks", "chunks_hnsw", "chunks_tsv_gin", "chunks_scopes_gin", "chunks_document_id", "documents",
                    "document_access", "document_blocked", "users", "memberships"):
            conn.execute("SELECT pg_prewarm(%s)", (rel,))
        conn.execute("SET plan_cache_mode = force_custom_plan")
        out["settings"] = dict(conn.execute("""SELECT name, setting FROM pg_settings WHERE name IN
            ('shared_buffers','work_mem','maintenance_work_mem','effective_cache_size','max_parallel_workers_per_gather',
             'random_page_cost','jit','plan_cache_mode')""").fetchall())
        out["settings"]["hnsw.ef_search"] = conn.execute("SHOW hnsw.ef_search").fetchone()[0]
        out["settings"]["hnsw.iterative_scan"] = conn.execute("SHOW hnsw.iterative_scan").fetchone()[0]
        out["docker"].append(("after_prewarm", docker_mem()))
        # ---- chain CTE alone, main tree, one user per depth
        out["cte_alone"] = {}
        for d in range(1, 9):
            u = min(i for i, dd in meta["depth"].items() if dd == d)
            lat = []
            for i in range(WARM + TIMED):
                t = time.perf_counter(); cur.execute(CHAIN_ONLY, {"uid": u}, prepare=True).fetchall()
                if i >= WARM: lat.append((time.perf_counter() - t) * 1000)
            out["cte_alone"][d] = {"user": u, "median": pct(lat, 50), "p95": pct(lat, 95), "n": len(lat), "lat": lat}
            print("cte depth", d, round(pct(lat, 50), 3), round(pct(lat, 95), 3), flush=True)
        # ---- main grid
        for kind in ("keyword", "vector"):
            if only and kind not in only: continue
            for frac, uid in TEST_USERS.items():
                for v in VARIANTS:
                    lat, rows, bands = [], [], []
                    for i in range(WARM + TIMED):
                        p = {"uid": uid}
                        if kind == "keyword": p["q"] = kq[i][1]
                        else: p["v"] = vq[i]
                        t = time.perf_counter(); r = run(cur, v, kind, p); el = (time.perf_counter() - t) * 1000
                        if i >= WARM:
                            lat.append(el); rows.append(len(r)); bands.append(kq[i][0] if kind == "keyword" else "")
                    cell = {"kind": kind, "fraction": frac, "user": uid, "variant": v, "n": len(lat),
                            "median": pct(lat, 50), "p95": pct(lat, 95), "mean_rows": float(np.mean(rows)),
                            "min_rows": min(rows), "lat": lat, "rows": rows}
                    if kind == "keyword":
                        cell["per_band_median"] = {b: pct([l for l, bb in zip(lat, bands) if bb == b], 50) for b in set(bands)}
                        cell["per_band_mean_rows"] = {b: float(np.mean([r for r, bb in zip(rows, bands) if bb == b])) for b in set(bands)}
                    out["cells"].append(cell)
                    print(kind, frac, v, "median %.2f p95 %.2f rows %.1f" % (cell["median"], cell["p95"], cell["mean_rows"]), flush=True)
                out["docker"].append((f"after {kind} {frac}", docker_mem()))
    json.dump(out, open(os.path.join(RESULTS, "bench_pg%s.json" % os.environ.get("E06_OUT", "")), "w"))


if __name__ == "__main__":
    main()
