"""G5 (optional): chunk vector search with the permission filter.
  neo-ann-k{K}: Neo4j vector index (HNSW, Lucene) top-K, then the permission rule on each hit's document, top 10
  neo-exact   : Neo4j filter-first: readable chunks, vector.similarity.cosine on each, top 10 (brute force)
  hybrid-*    : Neo4j G1 returns readable document ids -> Postgres V3 step 2 (document_id = ANY(ids)) vector search;
                timed end to end, both network round trips included.
Recall@10 against the numpy exact answer (same as recall.py). 10 warm-up + 50 timed queries per cell
(20 for neo-exact). Run `python g5.py load` once first (adds embeddings + vector index to Neo4j)."""
import json, os, sys, time
import numpy as np, psycopg
from neo4j import GraphDatabase
from pgvector.psycopg import register_vector
from common import *
from variants import statement
from bench_graph import CY_G1_LIST

NQ, WARM = 50, 10

CY_ANN = """MATCH (u:User {id: $uid})
WITH u, [(u)-[:REPORTS_TO*0..]->(m:User) | m] AS chain, [(u)-[:MEMBER_OF|EMPLOYED_BY*0..1]->(s) | s] AS scopes
CALL db.index.vector.queryNodes('chunk_emb', $k, $q) YIELD node, score
MATCH (node)-[:PART_OF]->(d:Document)
WHERE EXISTS { MATCH (d)-[:READABLE_BY]->(s) WHERE s IN scopes }
  AND NOT EXISTS { MATCH (d)-[:BLOCKED_FOR]->(b:User) WHERE b IN chain }
RETURN node.id AS id ORDER BY score DESC LIMIT 10"""

CY_EXACT = """MATCH (u:User {id: $uid})
WITH u, [(u)-[:REPORTS_TO*0..]->(m:User) | m] AS chain
MATCH (u)-[:MEMBER_OF|EMPLOYED_BY*0..1]->(s)<-[:READABLE_BY]-(d:Document)
WITH DISTINCT d, chain
WHERE NOT EXISTS { MATCH (d)-[:BLOCKED_FOR]->(b:User) WHERE b IN chain }
MATCH (c:Chunk)-[:PART_OF]->(d)
RETURN c.id AS id ORDER BY vector.similarity.cosine(c.embedding, $q) DESC LIMIT 10"""


def load_vectors():
    _, _, emb = load()
    drv = GraphDatabase.driver(NEO_URI, auth=NEO_AUTH)
    out = {}
    with drv.session() as s:
        t = time.perf_counter()
        for i in range(0, N_CHUNKS, 200):
            rows = [{"id": c, "e": emb[c].tolist()} for c in range(i, min(i + 200, N_CHUNKS))]
            s.run("UNWIND $rows AS r MATCH (c:Chunk {id: r.id}) CALL db.create.setNodeVectorProperty(c, 'embedding', r.e)", rows=rows).consume()
        out["set_embeddings_s"] = time.perf_counter() - t
        t = time.perf_counter()
        s.run("""CREATE VECTOR INDEX chunk_emb IF NOT EXISTS FOR (c:Chunk) ON c.embedding
                 OPTIONS {indexConfig: {`vector.dimensions`: 384, `vector.similarity_function`: 'cosine'}}""").consume()
        s.run("CALL db.awaitIndex('chunk_emb', 3600)").consume()
        out["vector_index_build_s"] = time.perf_counter() - t
        out["index"] = s.run("SHOW VECTOR INDEXES YIELD name, state, populationPercent, options RETURN *").data()
    print(out)
    json.dump(out, open(os.path.join(RESULTS, "g5_load.json"), "w"), indent=1, default=str)


def main():
    meta, _, emb = load()
    qs = query_vectors(NQ + WARM, seed=2024)  # same first 50 queries as recall.py (warm-ups use the tail)
    qs = np.concatenate([qs[NQ:], qs[:NQ]])
    exact = {}
    for frac, uid in TEST_USERS.items():
        ids = np.array(sorted(readable_chunks(meta, uid)))
        sub = emb[ids]  # one query at a time: the host is short of memory
        exact[frac] = [set(int(x) for x in ids[np.argsort(-(sub @ q), kind="stable")[:10]]) for q in qs[WARM:]]
        del sub
    drv = GraphDatabase.driver(NEO_URI, auth=NEO_AUTH, notifications_min_severity="OFF")
    s = drv.session()
    conn = psycopg.connect(PG_DSN, autocommit=True); register_vector(conn)
    conn.execute("SET plan_cache_mode = force_custom_plan")
    cur = conn.cursor()
    pg_stmt = statement("V3", "vector")

    def hybrid(uid, q):
        ids = s.run(CY_G1_LIST, uid=uid).single()[0]
        return [r[0] for r in cur.execute(pg_stmt, {"ids": ids, "v": q}, prepare=True).fetchall()]

    methods = {f"neo-ann-k{k}": (lambda uid, q, k=k: [r[0] for r in s.run(CY_ANN, uid=uid, k=k, q=q.tolist()).values()])
               for k in (10, 100, 1000)}
    methods["neo-exact"] = lambda uid, q: [r[0] for r in s.run(CY_EXACT, uid=uid, q=q.tolist()).values()]
    methods["hybrid neo4j ids -> pg V3 (ef40)"] = hybrid
    methods["hybrid neo4j ids -> pg V3 (ef40+relaxed)"] = hybrid
    out = {"nq": NQ, "warm": WARM, "cells": []}
    for name, fn in methods.items():
        conn.execute("SET hnsw.iterative_scan = %s" % ("'relaxed_order'" if "relaxed" in name else "'off'"))
        for frac, uid in TEST_USERS.items():
            nq = 20 if name == "neo-exact" else NQ
            lat, rec, rows = [], [], []
            for i in range(WARM + nq):
                t = time.perf_counter(); got = fn(uid, qs[i]); el = (time.perf_counter() - t) * 1000
                if i >= WARM:
                    lat.append(el); rows.append(len(got)); rec.append(len(set(got) & exact[frac][i - WARM]) / 10)
            cell = {"method": name, "fraction": frac, "n": nq, "median_ms": pct(lat, 50), "p95_ms": pct(lat, 95),
                    "mean_rows": float(np.mean(rows)), "mean_recall": float(np.mean(rec)), "lat": lat}
            out["cells"].append(cell)
            print(name, frac, "med %.1f p95 %.1f rows %.1f recall %.3f" % (cell["median_ms"], cell["p95_ms"], cell["mean_rows"], cell["mean_recall"]), flush=True)
    json.dump(out, open(os.path.join(RESULTS, "g5.json"), "w"), indent=1)


if __name__ == "__main__":
    load_vectors() if sys.argv[1:] == ["load"] else main()
