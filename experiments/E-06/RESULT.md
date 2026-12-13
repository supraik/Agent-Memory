## E-06: Permission placement on the chunk-search path (Postgres V1-V4) and a graph database (Neo4j)

### Hypothesis (written before any code; outcome in Conclusion)

H1 (keyword, top-10 by ts_rank): every variant has to rank all matching chunks that pass the filter, so latency is driven by how many chunks match the query terms. V1 (copied scopes on chunks) and V2 (join to documents) stay within 2x of each other at every readable fraction. V3 (two-step, `document_id = ANY(ids)`) is slowest at ~100% readable (a ~10,000-element array) and fastest at 0.1%. V4 (EXISTS on join tables) is within 2x of V2.

H2 (vector, HNSW, default ef_search=40): at ~100% and ~10% readable every variant returns 10 rows with recall@10 >= 0.9. At ~1% and ~0.1% readable, whenever the planner uses the HNSW index, it returns fewer than 10 rows and recall@10 falls below 0.5. ef_search=200 helps at 1% but not at 0.1%. `hnsw.iterative_scan = relaxed_order` brings back 10 rows and recall >= 0.9 at 1%, but at 0.1% it may still be short because of `hnsw.max_scan_tuples`.

H3 (planner): for selective users the planner switches some variants to "filter first, then exact sort" (no HNSW). That gives exact results but makes latency grow with the number of readable chunks. Which variants switch will differ, because the planner's row estimates differ (GIN on chunks vs a join vs an id array).

H4: the recursive management-chain CTE costs well under 1 ms of server time at depth 10 (one index lookup per level). It is a small part of every request.

H5 (graph): Neo4j G1 (list readable documents) is no faster than Postgres V2, and it may be slower for the ~100% user. G2 (point check) is about 1 ms in both, dominated by the round trip. G3 changes are cheap in both. Moving a subtree is a single-row or single-relationship change in both. G4: variable-length paths and the recursive CTE are both sub-millisecond up to depth 20, and tree width does not matter for an upward chain walk.

H6 (decision): no option beats V2 or V3 on the search path by enough to justify copying scopes onto chunks (V1, 27x slower revoke in E-02) or running a second database. The recommendation will stay "permissions on the document; filter chunks through the document", with iterative scan turned on for vector search.

### Setup

- **Host:** Windows 11, 12 logical CPUs, 15.6 GB RAM. Docker Desktop 29.1.5, Linux VM with 12 CPUs and 7.575 GiB (8,134,008,832 bytes).
- **Client:** CPython 3.12.16 (uv-managed venv), psycopg 3.3.10 with `pq.__impl__ == "binary"`, pgvector-python 0.5.1, numpy 2.5.5, neo4j Python driver 6.4.1 (pure Python, no Rust extension). Client, both databases and Docker all ran on one machine, and every connection went over localhost.
- **Postgres:** 16.16 (`pgvector/pgvector:pg16`), pgvector **0.8.7**. Container `minimem-e06` on port 5461 with `--shm-size=1g -c shared_buffers=2GB -c maintenance_work_mem=800MB -c max_parallel_maintenance_workers=7 -c max_wal_size=4GB -c effective_cache_size=4GB`. All other settings were left at their defaults: work_mem 4MB, random_page_cost 4, JIT on, max_parallel_workers_per_gather 2. Each session ran `SET plan_cache_mode = force_custom_plan`. Before the latency runs, every table and index was loaded into cache with `pg_prewarm`.
- **Neo4j:** 5.26.35 community (`neo4j:5`). Container `minimem-e06-neo4j` on ports 7471 and 7681, with `NEO4J_server_memory_heap_initial__size=2G`, `heap_max__size=2G` and `pagecache_size=1G`.
- **Data** (seed 6, `common.py`):
  - 1,000 users in a management tree of depth 8, with level sizes 1/5/20/60/150/250/250/164/100. There are 50 teams; each user is in 1-2 of teams 1-46, chosen at random.
  - 10,000 documents. Every document carries `t:0`, an "auditor" team token. 35% are company-wide (`c:1`), 50% belong to 1-2 teams (Zipf-weighted), 15% are private (`u:owner`), and 10% are also shared with 1-3 users.
  - 586 documents (6%) are `blocked` for a manager at depth 1-3 with a subtree of 10 or more users, picked with weight proportional to subtree size. 30% of those also block one random user. There are 782 blocked rows in total.
  - 200,000 chunks (20 per document, **full size, not scaled down**). Each chunk has 60 words drawn from a Zipf distribution (s=1.07) over 30,000 pseudo-words, indexed with the `simple` tsvector config.
  - Embeddings are 384-dimensional: one of 200 random centres, plus document noise, plus chunk noise, normalised. Query vectors are a random centre plus noise. This data is **hard for HNSW even without a filter**: unfiltered recall@10 is 0.81 at ef_search=40 and 0.944 at 200.
  - Typical users can read 36-47% of documents.
- **Engineered test users** (all at depth 1, never blocked):
  - user 1 is in team `t:0` and reads **200,000 / 200,000 = 100%** of chunks
  - user 2 is in team 47, which is on exactly 1,000 documents: **20,000 chunks = 10%**
  - user 3 is in team 48: **2,000 chunks = 1%**
  - user 4 is in team 49: **200 chunks = 0.1%**
  - Users 2-4 are in company `c:2`, which no document lists.
- **Schema:** one `chunks` table serves every variant. It has the `document_id` btree, a GIN index on `tsv`, an HNSW index (m=16, ef_construction=64, cosine), and the copied `reader_scopes`/`blocked` columns with their own GIN indexes, which only V1 reads. `documents` has GIN indexes on `reader_scopes` and `blocked`. `document_access` has PK (document_id, scope) plus an index on (scope, document_id). `document_blocked` has PK (document_id, name) plus an index on (name, document_id).
- **Load:** COPY of the chunks took 22.9 s. Index builds: HNSW 23.5 s (so no scale-down was needed), tsv GIN 4.8 s. Database size 1,015 MB (chunks heap+TOAST 1,003 MB including its indexes, of which the HNSW index is 391 MB). Neo4j load with UNWIND batches over bolt: users, teams and documents 5.1 s, chunk nodes 11.5 s. For G5, setting the embeddings took 480 s (200-row batches) and building the vector index took 43.8 s.
- **Variants.** Every Postgres request computes the management chain (recursive CTE over `users.manager_id`) and the token list (`u:`, `c:`, `t:` from `memberships`) fresh, inside SQL. The text is in `variants.py`.
  - V1: copied `chunks.reader_scopes && toks AND NOT chunks.blocked && chain`
  - V2: `JOIN documents` and filter on the document's columns
  - V3: two round trips. Step 1 returns the readable document ids as `int[]`; step 2 runs `chunks.document_id = ANY($ids)`.
  - V3b: the same as V3 in one statement (InitPlan array). This was added.
  - V4: `EXISTS` on `document_access` and `NOT EXISTS` on `document_blocked`
  - **V1p / V2p were added after the first results.** They are V1 / V2, but chain and tokens come from a first round trip and are passed as parameters, so the planner sees the actual tokens. They were added because of what the EXPLAIN plans showed (see Plans). They were benchmarked in a **separate, later run** with the same harness.
- **Harness:** one client and one connection, prepared statements (psycopg `prepare=True`). Each cell got 20 warm-up and then 200 timed requests. The timing covers the whole request (chain CTE + tokens + search, and both round trips for V3/V1p/V2p) measured on the client with `perf_counter`. Percentiles are nearest-rank. Keyword queries cycle through three bands of single words, by the share of chunks containing the word: common 8-12% (only 22 such words exist, so they repeat), mid 0.8-1.2%, and rare 0.08-0.12% (Zipf ranks are stored in `bench_pg.json`). Vector queries come from the clustered distribution (seed 99).
- **Noise record** (`results/env_before_pg_bench.txt`): before the Postgres runs, `docker ps` showed only `minimem-e06` running (Neo4j stopped). VM loadavg was 0.46. The top host processes by cumulative CPU were VS Code, Chrome, com.docker.backend and PSExpressCore. One host CPU sample read 48%, possibly the measuring PowerShell itself. During Part 2 both containers ran, but only one was being exercised at a time. All benchmarks ran one after another. The host was **short of memory**: about 1 GB free physical memory and 0.6-0.8 GB free commit, with the Docker VM holding 8 GB. This caused two client-side MemoryErrors in G5 (worked around with smaller batches) and may have added noise.
- **Files:** `common.py` (generator and Python reference rule), `variants.py` (all SQL), `load_pg.py`, `sanity.py`, `bench_pg.py`, `explain.py`, `recall.py`, `load_neo4j.py`, `bench_graph.py` (Part 2 sanity and G1-G4), `g5.py`, `loc.py`, `tables.py`. Raw results are in `results/*.json` (every per-request latency is kept), logs in `results/*.log`, and plans in `results/explain.txt`.

### Sanity check

**PASS for everything, run before any timing was reported.**

- **Postgres** (`results/sanity_pg.json`): 54 users = 30 random + 20 users in blocked branches + the 4 test users. The 20 blocked-branch users are those for whom some manager above them, not they themselves, is blocked on a document their scopes would otherwise allow. They lose 4-24 documents each to blocking, at depths 3-8. 958 of the 995 ordinary users qualify, because the blocked managers sit near the top.
  - Each user's exact readable chunk-id set (no ANN, no LIMIT) is **identical in V1, V2, V3, V3b, V4, V1p and V2p** and equal to the pure-Python reference (`common.readable_chunks`). Sets range from 200 to 84,540 chunks per user, and 200,000 for user 1.
  - Keyword top-10 (ties broken by id) is identical across all variants for 18 user×word cases, and every returned chunk is readable according to the reference.
- **Exact vector answer:** the numpy brute-force top-10 over the reference-readable chunks equals Postgres V1 with `enable_indexscan = off`, 20/20 queries.
- **Neo4j** (`results/graph_sanity.json`): G1 (list readable documents) equals the reference for the same 54 users. G2 (point check) equals the reference on 2,130 user×document pairs (20 readable + up to 10 lost-to-blocking + other unreadable documents per user), and so does the Postgres V2 point check. Run twice (before G1 and again before G3): PASS both times.
- **G3(c) move check:**
  - Setup: user 10, whose subtree has 29 users, moved from manager 5 (who is blocked on some documents) to the root.
  - User 41, inside that subtree, gained exactly the 10 documents the reference predicts, in both Postgres and Neo4j.
  - The first 30 users of the moved subtree all match the reference in both databases. After moving back, both are equal to the "before" set again.
- **An incident, fixed:** the first G3 attempt crashed after one committed `array_remove` on 500 documents (the undo statement had a type error). I restored the 500 `t:47` tokens by hand, verified the counts (documents 1,000, chunks 20,000, document_access 1,000 carrying `t:47`), fixed the undo, and re-ran the full Neo4j/Postgres sanity check (PASS) before G3. All Part 1 measurements had already finished before this incident.

### Results (tables)

All times are in ms, measured on the client, 20 warm-up + 200 timed requests per cell. Cells show median / p95, with mean rows returned (out of 10) in parentheses. V1p and V2p come from the separate later run.

**(a) Keyword search** (`websearch_to_tsquery` + `ts_rank`, top 10)

| variant | 100% | 10% | 1% | 0.1% |
|---|---|---|---|---|
| V1 copied | 32.32 / 70.21 (10.0) | 4.01 / 9.63 (10.0) | 2.13 / 4.96 (7.3) | 2.09 / 4.78 (4.1) |
| V2 join | 127.24 / 175.21 (10.0) | 13.68 / 19.46 (10.0) | 2.80 / 3.63 (7.3) | 2.04 / 2.71 (4.1) |
| V3 two-step (2 round trips) | 85.34 / 216.58 (10.0) | 8.07 / 18.86 (10.0) | 3.85 / 4.94 (7.3) | 3.28 / 4.65 (4.1) |
| V3b two-step, one statement | 34.37 / 159.99 (10.0) | 4.91 / 15.81 (10.0) | 2.19 / 3.01 (7.3) | 3.62 / 5.88 (4.1) |
| V4 join tables | 156.58 / 201.41 (10.0) | 14.77 / 21.26 (10.0) | 3.20 / 4.28 (7.3) | 4.78 / 7.06 (4.1) |
| V1p copied, tokens as params | 10.36 / 61.68 (10.0) | 7.23 / 17.27 (10.0) | 4.43 / 9.67 (7.3) | 4.02 / 8.87 (4.1) |
| V2p join, tokens as params | 15.75 / 59.97 (10.0) | 8.02 / 28.54 (10.0) | 4.46 / 5.87 (7.3) | 3.75 / 5.17 (4.1) |

Keyword medians by word band at 100% readable (common / mid / rare): V1 59.8 / 30.2 / 22.9; V2 140.0 / 136.7 / 9.0; V3 203.7 / 84.0 / 82.1; V3b 131.0 / 31.0 / 26.8; V4 170.9 / 167.9 / 6.9. Per-band numbers for every cell are in `bench_pg.json`. At 0.1%, rare words return 0.2 rows on average and mid words 2.0, so fewer than 10 rows is simply how many readable matches exist (the result is exact).

**(b) Vector search** (HNSW available, default `hnsw.ef_search=40`, iterative scan off)

| variant | 100% | 10% | 1% | 0.1% |
|---|---|---|---|---|
| V1 copied | 3.30 / 5.84 (10.0) | 7.39 / 8.95 (**3.7**) | 5.42 / 8.31 (**0.4**) | 2.78 / 4.37 (**0.1**) |
| V2 join | **627.32 / 985.30** (10.0) | 67.17 / 98.93 (10.0) | 13.76 / 23.31 (10.0) | 2.17 / 3.28 (10.0) |
| V3 two-step | 80.82 / 100.11 (10.0) | 8.61 / 15.32 (**3.7**) | 11.46 / 26.00 (10.0) | 3.68 / 5.15 (10.0) |
| V3b | **582.16 / 636.88** (10.0) | 66.20 / 95.13 (10.0) | 8.92 / 20.31 (10.0) | 2.12 / 3.24 (10.0) |
| V4 join tables | 8.03 / 9.61 (10.0) | 2.92 / 3.51 (**3.7**) | 5.87 / 8.67 (**0.4**) | 6.48 / 9.53 (**0.1**) |
| V1p | 5.36 / 8.69 (10.0) | 4.65 / 6.44 (**3.7**) | 4.93 / 7.11 (**0.4**) | 4.91 / 6.78 (10.0) |
| V2p | 5.15 / 7.00 (10.0) | 5.12 / 7.22 (**3.7**) | 12.34 / 18.76 (10.0) | 3.85 / 4.74 (10.0) |

Read speed together with the Recall section: a fast cell that returns 0.4 rows is a wrong answer, not a fast one.

**Recursive chain CTE alone** (one round trip, 200 timed). Main tree, depth 1-8: median 1.12-1.45 ms, p95 1.48-2.27 ms. The floor for `SELECT 1` on the same connection is 1.08 / 2.26 ms, so this is almost all round trip. In EXPLAIN, the Recursive Union node takes 0.13-0.28 ms. Results at depth 3 / 6 / 10 / 20 are in the G4 table: 0.80-3.54 ms median, with no trend by depth.

**Part 2: Neo4j vs Postgres V2** (200 timed requests unless noted)

G1, list readable document ids (whole list returned to the client):

| user | readable docs | Neo4j, one row per id | Neo4j, `collect()` into one list | Neo4j server-reported time (median of 20) | Postgres V2 |
|---|---|---|---|---|---|
| 100% | 10,000 | 1004.74 / 1293.99 | 52.73 / 66.30 | 28 ms | 8.47 / 9.62 |
| 10% | 1,000 | 114.85 / 145.48 | 8.51 / 12.73 | 3 ms | 3.80 / 5.02 |
| 1% | 100 | 20.77 / 29.62 | 8.53 / 13.16 | 2 ms | 2.16 / 3.35 |
| 0.1% | 10 | 4.50 / 9.10 | 3.28 / 4.52 | 0 ms | 1.55 / 1.78 |
| typical, blocked branch (user 32) | 3,862 | 376.67 / 485.72 | 21.29 / 28.18 | 11 ms | 8.04 / 9.61 |

With the row-per-id form, the time goes to the pure-Python Neo4j driver decoding records (about 0.1 ms per record), not to Neo4j. I re-ran G1 with the list form for a fair comparison. Even so, Neo4j takes 2.1-6.2x as long as Postgres V2.

G2, point check, 200 random (user, document) pairs: Neo4j 7.11 / 19.60, Postgres V2 5.29 / 6.67. Round-trip floors: Neo4j `RETURN 1` 3.78 / 6.86, Postgres `SELECT 1` 1.08 / 2.26.

G3, changes. Each repeat times the change plus its commit, then restores it untimed. 2 warm-up + 20 timed, except V1 (5 timed):

| change | Postgres | Neo4j |
|---|---|---|
| (a) team 47 loses 500 docs: V2 `array_remove` on documents | 10.15 / 13.97 | delete 500 READABLE_BY: 14.08 / 16.83 |
| (a) same: V4 `DELETE FROM document_access` | 4.14 / 6.15 | |
| (a) same: **V1 copied, documents + 10,000 chunk rows** | **6223.84 / 6315.02** (n=5) | |
| (b) remove user from one team | 2.34 / 3.41 | 5.51 / 7.24 |
| (c) move a manager (29-user subtree) under another manager | 2.76 / 3.67 (one UPDATE) | 6.01 / 10.17 (delete + create one REPORTS_TO) |

V1's 6.2 s is far worse than E-02's 252 ms, because here every chunk-row update is non-HOT. Each one re-inserts into the HNSW index (384-d), the tsv GIN and the scopes GIN. After G3 the Postgres database had grown from 1,015 MB to 1,226 MB (1,286,454,295 bytes).

G4, hierarchy (1,000-node trees). Upward = chain from the deepest leaf; downward = subtree count from the root. Both databases returned the same chain lengths (D+1) and subtree counts (1,000) for all 8 trees.

| tree | PG up | Neo4j up | PG down | Neo4j down |
|---|---|---|---|---|
| d3 narrow | 3.54 / 4.22 | 11.54 / 27.58 | 4.92 / 6.26 | 8.67 / 12.55 |
| d3 wide | 1.32 / 1.53 | 3.52 / 6.14 | 2.09 / 2.70 | 3.97 / 5.72 |
| d6 narrow | 1.14 / 1.42 | 2.98 / 5.65 | 2.21 / 3.32 | 3.91 / 5.35 |
| d6 wide | 0.94 / 1.38 | 3.53 / 5.05 | 2.13 / 3.28 | 3.99 / 8.60 |
| d10 narrow | 0.80 / 1.98 | 4.35 / 10.05 | 2.55 / 4.34 | 4.04 / 5.98 |
| d10 wide | 1.36 / 2.01 | 3.29 / 6.36 | 1.88 / 2.81 | 3.97 / 5.71 |
| d20 narrow | 1.35 / 1.59 | 3.50 / 5.99 | 2.24 / 3.48 | 10.34 / 15.45 |
| d20 wide | 2.21 / 3.48 | 6.93 / 10.71 | 2.18 / 3.79 | 4.54 / 10.53 |

The d3-narrow row was the first one measured, and both databases were slower there. I read that as warm-up or JIT noise, not as an effect of shape. Narrow = about 1000/D nodes per level with random parents; wide = one spine with all other nodes as leaves hanging off it. In both databases every number sits near the round-trip floor, with no clear trend by depth or width up to 20.

G5, chunk vector search with the permission filter. 10 warm-up + 50 timed (20 for neo-exact), recall@10 against the numpy exact answer:

| method | 100% | 10% | 1% | 0.1% |
|---|---|---|---|---|
| Neo4j vector index k=10, then filter | 9.1 ms, rows 10.0, recall 0.822 | 8.2, 0.8, 0.078 | 7.5, 0.1, 0.008 | 7.3, 0.0, 0.002 |
| Neo4j k=100, then filter | 13.4, 10.0, 0.916 | 12.6, 6.4, 0.626 | 12.7, 0.9, 0.094 | 12.6, 0.2, 0.020 |
| Neo4j k=1000, then filter | 47.2, 10.0, 0.916 | 45.9, 10.0, 0.954 | 45.1, 4.7, 0.450 | 44.5, 0.2, 0.020 |
| Neo4j exact (filter first, `vector.similarity.cosine`) | 1510.4 (p95 1887.3), 10.0, 1.000 | 153.6, 10.0, 1.000 | 18.1, 10.0, 1.000 | 4.5, 10.0, 1.000 |
| Hybrid: Neo4j ids -> PG V3, ef40 | 117.5 (p95 139.0), 10.0, 0.788 | 7.9, 2.9, 0.256 | 9.2, 10.0, 1.000 | 2.9, 10.0, 1.000 |
| Hybrid, ef40 + relaxed_order | 108.6 (p95 143.7), 10.0, 0.788 | 16.8, 10.0, 0.872 | 8.4, 10.0, 1.000 | 4.1, 10.0, 1.000 |

Neo4j's vector index was created with its defaults: m=16, ef_construction=100, **quantization enabled**. G5 uses a different 50-query set from `recall.py` (same seed, different count), so compare its recall numbers only with each other.

**Lines of query text** (`loc.py`). I counted non-blank, non-comment lines of the exact statement strings executed, including the shared 10-line chain+tokens prefix:

| | lines |
|---|---|
| V1 | keyword 17, vector 16 |
| V2 | 17, 16 |
| V3 (both steps) | 19, 18 |
| V3b | 20, 19 |
| V4 | 19, 18 |
| V1p / V2p (both steps) | 18, 17 |
| PG list readable docs / point check | 13 / 13 |
| Cypher G1 / G2 | 6 / 3 |
| Cypher ANN + filter | 7 |
| Move subtree | PG 1, Cypher 2 |

Glue code: V3, V1p and V2p need 3 extra lines (a first `execute` and passing its result on). V1 needs a write path that copies scopes onto chunks on every permission change (not written here; E-02). Neo4j needs a whole second loader (`load_neo4j.py`, 121 lines including the G4 trees) plus the dual-write/sync logic a real system would need (not written). Cypher is clearly shorter for the permission rule itself.

**Memory** (`docker stats` MEM USAGE):

| | Postgres | Neo4j |
|---|---|---|
| after prewarm, at rest | 1.163 GiB | |
| during Part 1 | 1.167-1.171 GiB | |
| after G1/G2/G4 (no vectors) | | 2.474 GiB |
| after loading the 200k embeddings + vector index | | 2.873-2.886 GiB |
| after G3 | 1.361 GiB | |
| on-disk size | `pg_database_size` 1,015 MB before G3 | store 726 MB (with vectors), transaction logs 514 MB |

Neo4j reserves its 2 GB heap up front, so its footprint is set mostly by configuration, not by data.

### Plans (EXPLAIN summaries)

Raw plans are in `results/explain.txt`, with a machine-readable summary in `results/explain_summary.json`. Each plan is for one representative query: the mid-frequency word "nakeheva" (2,292 matching chunks), or one vector (seed 5). In the list below, "rows removed" is the total across loops.

The main finding: **with tokens computed inside SQL (V1, V2, V3b, V4), the planner gets the same plan for every user.** It cannot see the token values (they come from an InitPlan), so it estimates `reader_scopes && $x` at about 1% of rows (documents: 99-100 rows estimated, while the actual count was 10,000 for user 1). The plan therefore never adapts to how much a user can read.

- **V1 copied.** Keyword: BitmapAnd of `chunks_tsv_gin` and `chunks_scopes_gin`, then sort. No seq scan on chunks; the only seq scan is the 1,000-row `users` table in the recursive step, present in every in-SQL-chain variant and costing about 0.1 ms. Vector: always `chunks_hnsw` then filter. At 10%, HNSW produced 40 candidates and the filter removed 39 (1 row returned). At 1% and 0.1% it removed all 40 (0 rows).
- **V2 join.** Keyword: Bitmap scan on `documents_scopes_gin` → nested loop → `chunks_document_id` with a tsv filter. That removed 200,000 rows at 100% (118.8 ms), 20,000 at 10%, 2,000 at 1% and 200 at 0.1%. The tsv GIN index is never used. Vector: the same documents-first nested loop plus a top-N sort, **never HNSW**. That plan is exact, but it computes distances for every readable chunk (673 ms at 100%, 6.8 ms at 1%).
- **V3 two-step.** Step 1 (`documents_scopes_gin`) took 0.2-3.9 ms. Step 2 gets a literal array, so the planner adapts:
  - keyword: `chunks_tsv_gin` with an `ANY(array)` filter at 100% (6.3 ms server time, but planning a 10,000-element literal took 9.6 ms); `chunks_document_id` + `chunks_tsv_gin` at 10% and below
  - vector: HNSW at 100% and 10%; exact via `chunks_document_id` at 1% and 0.1%
  - Its 80 ms request time at 100%, against 1.8-2.7 ms server time, is shipping and parsing about 10,000 ids twice, plus planning.
- **V3b.** Like V2 (documents GIN → `chunks_document_id`). For keyword it combines `chunks_tsv_gin` with the id array, which is why it is faster than V2 for keyword. Vector: exact path, no HNSW.
- **V4 join tables.** Keyword: `document_access_scope` index → nested loop → chunks (rows removed 200,000 at 100%), and `document_blocked_pkey` for the anti-join. Vector: always HNSW → semi-join on `document_access_pkey` → anti-join. At 1%, 40 HNSW rows came back and 0 survived.
- **V1p / V2p** (tokens as parameters; the planner reads GIN statistics for the actual tokens):
  - V1p keyword: tsv GIN only at 100%; BitmapAnd below that. V1p vector: HNSW at 100%, 10% and 1%; `chunks_scopes_gin` + exact sort at 0.1%.
  - V2p keyword: tsv GIN + seq scan of `documents` (hash join) at 100%; documents-first below that. V2p vector: HNSW + `documents_pkey` at 100% and 10%; documents GIN → exact at 1% and 0.1%.

### Recall

pgvector 0.8.7 supports iterative scans. Defaults: `hnsw.ef_search=40`, `hnsw.iterative_scan=off`, `hnsw.max_scan_tuples=20000`, `hnsw.scan_mem_multiplier=1`. Each cell has 50 queries. Cells show mean recall@10 / mean rows returned / queries (of 50) that returned 10 rows / plan, taken from EXPLAIN of the first query. "exact" means the plan did not use HNSW.

| setting | variant | 100% | 10% | 1% | 0.1% |
|---|---|---|---|---|---|
| ef40 | V1, V4 (always HNSW) | 0.810 / 10.0 / 50 | 0.234 / 3.1 / 3 | **0.032 / 0.3 / 1** | **0.002 / 0.0 / 0** |
| ef40 | V2, V3b (never HNSW) | 1.000 / 10 / 50 (637-655 ms median) | 1.000 (69-77 ms) | 1.000 (10-11 ms) | 1.000 (2-3 ms) |
| ef40 | V3 | 0.810 HNSW | 0.234 / 3.1 / 3 HNSW | 1.000 exact | 1.000 exact |
| ef40 | V1p | 0.810 HNSW | 0.234 HNSW | 0.032 / 0.3 / 1 HNSW | 1.000 exact |
| ef40 | V2p | 0.810 HNSW | 0.234 HNSW | 1.000 exact | 1.000 exact |
| ef200 | V1, V4 | 0.944 / 10.0 / 50 | 0.828 / 8.8 / 36 | 0.154 / 1.5 / 3 | 0.016 / 0.2 / 0 |
| ef40 + relaxed_order (max_scan_tuples 20,000) | V1, V4 | 0.810 / 10.0 / 50 | 0.842 / 10.0 / 50 | **0.776 / 10.0 / 50** (V1 median 34.0 ms, V4 19.4) | **0.562 / 9.0 / 42** (median about 89 ms) |
| ef40 + relaxed_order, max_scan_tuples 200,000 | V1, V4 | 0.810 | 0.842 | 0.778 / 10.0 / 50 | 0.608 / 9.5 / 45 (90-100 ms) |
| ef40 + relaxed_order | V2p | 0.810 / 10 / 50 (4.2 ms) | 0.842 / 10 / 50 (5.8 ms) | 1.000 exact (10.8 ms) | 1.000 exact (3.7 ms) |
| ef40 + relaxed_order | V3 | 0.810 (107 ms) | 0.842 (11.1 ms) | 1.000 | 1.000 |

The full per-variant grid is in `results/recall.json`. V2 and V3b return 1.000 in every setting, because their plan never uses HNSW.

- **Short results are real.** With ef_search=40 and the filter applied after HNSW, the 1% user got on average 0.3 of 10 rows, and the 0.1% user got 0.0. Even the 10% user got only 3.1 rows. In this clustered data, a query's 40 nearest neighbours sit in one cluster, and the user's documents mostly do not.
- ef_search=200 helps at 10% but barely at 1% (0.154).
- `iterative_scan=relaxed_order` fixes 10% and mostly fixes 1% (0.776, always 10 rows), but leaves 0.1% at 0.562 (42/50 queries with 10 rows). Raising `max_scan_tuples` to 200,000 only moved that to 0.608; I did not raise `scan_mem_multiplier`, which may be what limits it.
- Variants whose plan switches to exact search for small readable sets (V2p, V3) avoid the problem completely below 1%.

### Conclusion

- **H1 (keyword within 2x for V1 vs V2): rejected at 100% and 10%, held at 1% and 0.1%.** V2 was 3.9x slower than V1 at 100% (127 vs 32 ms) and 3.4x at 10%. The cause is a plan problem, not the join itself: the planner cannot see the tokens and picks a documents-first nested loop. Pass the tokens as parameters (V2p) and V2 drops to 15.8 ms at 100%, 1.52x V1p (10.4 ms). V3 was slowest at 100% for keyword (85 ms), as predicted, but it was **not** fastest at 0.1% (3.3 ms vs about 2 ms for V1/V2, because of its extra round trip). V4 was within 1.25x of V2 at 100%, 10% and 1%, but 2.3x slower at 0.1% (4.78 vs 2.04 ms; both are small).
- **H2 (recall collapses at 1% and 0.1% with HNSW + post-filter): confirmed, and worse than predicted.** It already fails at 10%: recall 0.234 with 3.1 rows. At 1% the result was 0.032 / 0.3 rows, and at 0.1% it was 0.002 / 0.0 rows. ef_search=200 does not rescue 1% (0.154). relaxed_order brings 1% to 0.776 with 10 rows, but 0.1% only to 0.562-0.608, at about 90 ms.
- **H3 (the planner switches to exact for selective users): partly confirmed, with an important twist.** It switches **only when it can see the user's tokens or ids** (V3, V1p, V2p). With tokens computed inside SQL, V1 and V4 are locked into HNSW (wrong answers for narrow users), and V2 and V3b are locked into exact (582-627 ms for the 100% user).
- **H4 (CTE well under 1 ms server time): confirmed.** It took 0.13-0.28 ms on the server. The 1.1-1.5 ms per request is round trip. There was no measurable depth effect up to 20 (G4).
- **H5: confirmed for G1/G2/G3, with one correction.** G1 in Neo4j is 2.1-6.2x slower than Postgres V2 even with a list return, and up to 119x slower if ids are returned one row each, because of the Python driver. G2: 7.1 vs 5.3 ms. G3: both are cheap (4-14 ms, and subtree moves are 2.8 / 6.0 ms) and both give correct permissions after a move. G4: tree width did not matter. G5: the Neo4j vector index plus permission filter has the same post-filter recall problem (0.008 at 1% with k=10, 0.45 with k=1000). The hybrid design is only as good as the Postgres half, and adds a round trip.
- **H6: confirmed.** Recommendation: **keep permissions on documents (V2 join, `text[]` + GIN), but compute chain and tokens in a first small query and pass them as parameters (V2p), and turn on `hnsw.iterative_scan = relaxed_order`.**
  - In this run, V2p + relaxed gave 4-11 ms median at every fraction, recall 1.000 at 1% and 0.1% (the planner chose exact there), and 0.81-0.84 at 100% and 10%. That 0.81-0.84 is the unfiltered HNSW quality on this hard data; raise ef_search for more.
  - V1 (copied) is not needed for search speed. Its revoke now costs 6.2 s per 500 documents, because of HNSW and GIN maintenance.
  - Neo4j added no capability for this rule set that Postgres lacked, was slower on every measured read, and adds a second system.

### Limitations

- **One machine for everything.** Client, both databases and Docker shared one Windows host, which was short of memory (about 1 GB free, and two client MemoryErrors in G5). Both containers were running during Part 2, though only one was exercised at a time. Treat differences under about 1.5x as noise.
- **V1p/V2p were added after seeing the plans**, and measured in a separate run 20-30 minutes later. Some cross-run comparisons (for example V1 2.1 ms vs V1p 4.4 ms at 1% keyword) include run-to-run drift plus the extra round trip.
- **One test user per fraction**, all at depth 1 (chain length 2) and never blocked. Blocked-chain effects were checked for correctness (54 users) but not timed separately.
- **Plan labels in the recall table** come from EXPLAIN of the first query in each cell. I assumed the plan does not change with the vector value, since the cost model does not depend on it.
- **Synthetic data.** Random clustered vectors are harder than real embeddings (unfiltered recall 0.81 at ef40), so absolute recall numbers will differ on real data. The direction of the filter effect should not. The "common" keyword band had only 22 distinct words, so they repeat.
- **Neo4j was not tuned.** The Python driver is pure Python (the optional Rust extension was not installed). Neo4j's vector index used default quantization, which differs from pgvector's index. The G1 Cypher has one alternative I tried that was slower (`collect` of blocked documents first: 1,100 ms vs 575 ms on row return, 10 runs, not kept).
- **G3 measurements:**
  - Neo4j G3 statements were auto-commit transactions; Postgres G3 used explicit transaction blocks for (a) and autocommit for (b) and (c).
  - V1's G3(a) has only 5 timed repeats, so its p95 is the maximum.
  - G3 ran last, after all search measurements, because it bloats `chunks` (database grew from 1,015 MB to 1,226 MB).
- **G5 numbers come from 50 queries (20 for neo-exact)**, not 200.
- **Memory was measured with `docker stats` snapshots only.** I did not record a peak.
- **Not done:** wide-vs-narrow trees in the main 1,000-user hierarchy (only in the G4 trees), `strict_order` iterative scans, `scan_mem_multiplier` tuning, and Neo4j's `neo4j-admin import`.

### Would change the decision if

- Real embeddings make HNSW + relaxed_order reach high recall even at 0.1%. Then the plan-adaptivity argument for V2p weakens, though V2p would still be fine.
- A production planner configuration (for example extended statistics, or a different random_page_cost) made in-SQL-token V2 choose HNSW for broad users. Then the extra round trip of V2p would be unnecessary.
- Permission queries need graph traversals that Postgres can't express efficiently: arbitrary-depth sharing graphs, group-in-group nesting several levels deep, or "who can see X" over millions of edges. None of those was tested; with only one manager chain and flat teams, the recursive CTE is sub-millisecond.
- Writes to chunk permissions turn out to be rare enough (no revokes) that V1's 6.2 s revoke and its bloat don't matter. Even then, V1 gave no read advantage that V2p lacked.
