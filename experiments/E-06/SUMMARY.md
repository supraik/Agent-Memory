# E-06 summary: where to put permissions on the chunk-search path, and whether to add a graph database

Run 2026-12-12 on one Windows 11 host. Postgres 16.16 + pgvector 0.8.7 and Neo4j 5.26.35 community ran in Docker (12 CPUs, 7.6 GiB VM). The client was CPython 3.12.16 with psycopg 3.3.10 (binary) and the neo4j driver 6.4.1. Data: 1,000 users, 10,000 documents, 200,000 chunks (full size), and test users who can read 100%, 10%, 1% and 0.1% of chunks. Benchmarks ran one at a time. Every sanity check passed: all 7 Postgres variants and Neo4j G1/G2 agree with a pure-Python reference on 54 users, including 20 in blocked branches. Details are in `RESULT.md`.

## Decision table

Latencies are medians (ms) per request, including the management-chain CTE, from 200 timed requests. Recall is mean recall@10 from 50 queries.

| option | keyword search (100% / 1% / 0.1% readable) | vector search, default ef_search=40 | other costs | confidence | verdict |
|---|---|---|---|---|---|
| **V1 copied** scopes on chunks | 32 / 2.1 / 2.1 | Fast (3-7 ms), but the planner always uses HNSW, so results come back short: **10% users get 3.1 of 10 rows (recall 0.23), 1% users get 0.3 rows (0.03), 0.1% users get 0 rows (0.002)**. | Revoking 500 docs = **6.2 s** (10,000 chunk rows, each re-inserted into HNSW and two GIN indexes) vs 4-10 ms for V2/V4. | High for recall and revoke; medium for latency | Reject |
| **V2 join** to documents, chain + tokens computed inside SQL | 127 / 2.8 / 2.0 | Always exact (no HNSW), so recall is 1.0, but **627 ms at 100%** and 67 ms at 10%. The planner can't see the tokens and assumes ~1% readable. | Revoke 10 ms | High | Right placement, wrong query shape |
| **V2p join, tokens passed as parameters** (one extra round trip) | 16 / 4.5 / 3.8 | 5.2 / 5.1 / 12.3 / 3.9 ms at 100/10/1/0.1%. The plan adapts per user: HNSW for broad users, exact for narrow ones. **With `iterative_scan=relaxed_order`: recall 0.81 / 0.84 / 1.0 / 1.0 at 4-11 ms.** | Same as V2. Measured in a separate, later run. | Medium | **Recommended** |
| **V3 two-step** (`document_id = ANY(ids)`) | 85 / 3.9 / 3.3 | 81 ms at 100% (shipping and planning ~10,000 ids), 8.6 ms at 10% (HNSW, 3.7 rows), 11.5 ms at 1% (exact) | Same as V2 | Medium | Acceptable for narrow users; worst for broad ones. The one-statement form (V3b) behaves like V2 (582 ms vector at 100%). |
| **V4 join tables** (EXISTS / NOT EXISTS) | 157 / 3.2 / 4.8 | Always HNSW. Same short results as V1 (1%: 0.4 rows; 0.1%: 0.1 rows). | Cheapest revoke (4.1 ms) | Medium | Fine for writes, but needs the same parameter trick as V2p for search. Not tested as V4p. |
| **Neo4j** (graph) | n/a | Vector index + permission filter has the same post-filter problem (1%: recall 0.008 with k=10, 0.45 with k=1000, at 45 ms). Filter-first exact search: 1.5 s at 100%. | G1 list readable docs 2.1-6.2x slower than Postgres V2 (53 vs 8.5 ms at 10,000 docs). G2 point check 7.1 vs 5.3 ms. Changes and subtree moves are cheap in both (6 vs 2.8 ms) and both stay correct. 2.5-2.9 GiB RAM (heap reserved) vs 1.2 GiB for Postgres. A second system, with no transaction spanning both databases. | Medium-high that it adds nothing for these rules; low for exact latency ratios | Reject for now |

Hierarchy (G4): at depths 3, 6, 10 and 20, and with wide or narrow trees, the recursive CTE took 0.8-3.5 ms and Cypher variable-length paths took 3-11 ms. Both are mostly round trip; the CTE costs 0.13-0.28 ms on the server. Depth is not a reason to choose a graph database at this scale.

## What to do

1. Keep `reader_scopes` and `blocked` on **documents only** (as E-02 also decided). Never copy them onto chunks.
2. Compute the management chain and tokens in a small first query, and pass them into the search as **parameters**, not as a CTE or subquery inside the search statement. Without this, the planner picks a single plan for every user. That plan is either catastrophically slow for broad users or returns empty or short results for narrow users, depending on how the SQL is written.
3. Turn on `SET hnsw.iterative_scan = relaxed_order`. Check that the number of rows returned is 10, and alert when it falls short.
4. Don't add Neo4j for permissions. If a graph-shaped rule ever appears, such as groups nested in groups, re-test then.

## Inconclusive or unreliable

- **Everything ran on one host that was short of memory** (about 1 GB free, and two client MemoryErrors during G5). Differences under ~1.5x are noise.
- **V1p and V2p were added after seeing the plans** and measured in a second run. Only one test user per readable fraction was measured, all at depth 1.
- **Recall at 0.1% with HNSW is unresolved.** `relaxed_order` reached only 0.56-0.61, even with `max_scan_tuples` at 200,000. I did not test `scan_mem_multiplier`. V2p avoids the problem only because the planner chose exact search there. That depends on statistics and could change.
- **Synthetic clustered vectors are hard** (unfiltered HNSW recall 0.81 at ef_search 40), so absolute recall will differ on real embeddings.
- **The Neo4j side was not tuned** (pure-Python driver, default vector quantization). The first G1 timings (~1 s) measured the driver decoding rows one record at a time. I re-ran G1 returning one list, and that is the fair figure.
- **The V1 revoke figure rests on 5 repeats.** G3 ran last because it bloats the chunks table.
- **Incident:** the first G3 attempt left 500 documents revoked after a crash. They were restored by hand and the sanity check was re-run (PASS) before G3. All Part 1 numbers were measured before this.
- **Not done:** wide vs narrow trees inside the main 1,000-user tree (only the separate G4 trees were tested), V4 with parameters, `strict_order`, and `neo4j-admin import`.

---
*Written by the coordinating session from the experiment agent's draft (the agent's own write of this file was blocked). Key figures cross-checked against `RESULT.md`.*
