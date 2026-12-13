## E-02: Permission storage (reader_scopes text[] + GIN vs document_access join table)

Hypothesis (written before any code; outcome in Conclusion):
- Reads: A (GIN, `reader_scopes && tokens`) and B (`EXISTS` on document_access) are within ~2x of each other for "list readable docs"; B might win for users with many teams.
- Revoke 500 docs: B much cheaper than A (narrow-row deletes vs rewriting wider heap rows plus GIN updates).
- Revoke with 20 chunk rows per doc carrying copied scopes (10,000 row updates + GIN maintenance + bloat): >=10x slower than A without chunks and far slower than B (which needs no chunk write).
- Removing a user from a team touches only the membership table in both designs (tokens computed at query time); zero document rows. Only a design that copies per-user grants onto documents needs doc updates.
- Expectation: B is the safer decision because write cost differences dominate while reads are comparable.

Setup:
- Postgres 16.16 (pgvector/pgvector:pg16, Docker Desktop Linux VM, 12 CPUs, ~8 GB), default config (shared_buffers 128MB). Client: Python 3.12.12 (MSYS2/UCRT build), psycopg 3.3.9 in pure-Python mode (no binary wheel exists for this Python build, so `psycopg[binary]` could not be installed; plain `psycopg` was). Windows 11 host, 12 logical CPUs.
- Data (seed 42): 20,000 documents (about 6,000 private `user:owner`, 10,950 team with 1-2 `team:N` tokens, 3,050 company-wide `company`); 3,500 docs additionally shared with 1-3 individual users; 1,000 users in 1-3 teams (draw from 1/1/2/3), 50 teams. Avg 1.52 tokens per doc, 30,346 document_access rows. A user's tokens = `user:id`, `company`, their `team:*`. Users can read about 3,400-4,000 docs each (avg 3,575 over 50 sampled).
- Design A: `documents.reader_scopes text[]` + GIN. Design B: `document_access(document_id, scope)`, PK (document_id, scope) plus index (scope, document_id). A shared `memberships(user_id, team_id)` table. Token lists are computed in Python beforehand (not timed).
- Chunk test: `chunks_a` 400,000 rows (20 per doc) with copied `reader_scopes` + GIN + btree(document_id); `chunks_b` 400,000 rows with just document_id.
- Revoke target: user 7 got a direct grant `user:7` on 500 random docs (user 7 also owns 2 private docs, so 502 rows carry the token; the revoke touches only the 500 ids).
- Revoke = `UPDATE documents SET reader_scopes = array_remove(reader_scopes,'user:7') WHERE id = ANY(500 ids)` (A) vs `DELETE FROM document_access WHERE scope='user:7' AND document_id = ANY(500 ids)` (B). A single statement is the headline; a 500-statement loop in one transaction is also shown.
- Mutations: each repeat = BEGIN, timed op, ROLLBACK, then an untimed VACUUM of the touched table. 1 warm-up + 7 repeats (5 for chunks). Reads: 3 warm-ups + 30 repeats. Percentiles are nearest rank (with 5-7 samples p95 = max). VACUUM ANALYZE run on all tables before reads.
- Files: `bench.py`, `bloat.py`; raw output `results.json`, `run.log`, `bloat.log`, `explain.txt`.

Sanity check: PASS (all). (a) A and B return identical readable id sets for 50 random users, and both match an independent pure-Python oracle computed from the generated data. (b) After the revoke inside a transaction: rowcounts 500/500, A == B for the same 50 users plus user 7, user 7's readable set equals the oracle (3,774 -> 3,345; they keep docs reachable via team/company/owner), and after ROLLBACK both designs are back to the pre-revoke set. (c) After removing user 9 from team 14, A == B again (3,925 -> 3,651 readable). (d) Chunk level: readable chunk count for user 7 after revoke is 66,900 in both A (scopes on chunks) and B (join through document_access).

Results (ms, client wall-clock, under heavy contention from 4 other experiments):

(1) List readable docs, 30 repeats

| user | query | A median | A p95 | B median | B p95 |
|---|---|---|---|---|---|
| 1 team (3,361 docs) | count | 3.47 | 4.99 | 8.75 | 10.6 |
| 1 team | ids | 116.1 | 297.6 | 127.4 | 153.6 |
| 1 team | ids+title | 224.8 | 509.9 | 249.3 | 526.6 |
| 3 teams (3,962 docs) | count | 5.23 | 8.52 | 13.58 | 17.6 |
| 3 teams | ids | 153.5 | 192.7 | 138.6 | 230.5 |
| 3 teams | ids+title | 219.8 | 393.4 | 228.7 | 301.9 |
| 3 teams, 400k chunks | count of readable chunks (10 reps) | 43.4 | 50.7 | 28.6 | 36.0 |

The ids / ids+title timings are dominated by fetching ~4,000 rows through the pure-Python driver under CPU contention (EXPLAIN execution time for the same ids query is 4.8 ms for A and 14.4 ms for B); treat A vs B on those rows as a tie. The count rows are the cleaner DB-side signal: A about 2.5-3x faster.

(2) Revoke 500 docs (user:7), 7 repeats

| operation | median | p95 (=max) | rows |
|---|---|---|---|
| A single UPDATE | 15.1 | 23.4 | 500 |
| B single DELETE | 9.3 | 14.9 | 500 |
| A loop of 500 UPDATEs (1 txn) | 1091 | 1237 | 500 |
| B loop of 500 DELETEs (1 txn) | 1234 | 1494 | 500 |

(3) Remove user 9 from team 14 (team token is on 280 docs), 7 repeats

| design | median | p95 | rows touched |
|---|---|---|---|
| A and B: `DELETE FROM memberships` | 1.61 | 2.92 | 1 (pg_stat_xact: documents 0 upd, document_access 0 ins/del) |
| C (contrast: user tokens copied onto docs): membership DELETE + UPDATE docs_c | 31.3 | 35.5 | 1 + 280 |

(4) 20 chunks per doc, revoke 500 docs = 10,000 chunk rows, 5 repeats

| operation | median | p95 (=max) |
|---|---|---|
| A: UPDATE chunks_a (10,000 rows, heap + GIN maintenance) | 252 | 280 |
| B: same DELETE as in (2); chunk tables untouched | 9.3 | 14.9 |

Bloat (`bloat.log`: VACUUM FULL baseline, then 3 committed revoke + re-grant cycles of 502 docs = 10,040 chunk rows each, no vacuum in between): chunks_a total 87.45 MB -> 89.7 (revoke 1) -> 92.7 (re-grant 1) -> 100.1 (revoke 3) -> 103.7 MB (re-grant 3); heap 72.7 -> 83.9 MB, GIN 2.6 -> 5.3 MB. Roughly +1.8 MB heap and +0.35 MB GIN per 10k-row rewrite; plain VACUUM did not shrink the files (still 104 MB), only VACUUM FULL did (87.4 MB). In B nothing is written to chunk tables. (Note: a first committed single run inside bench.py showed no growth because free space left by earlier rolled-back/vacuumed runs was reused; the bloat.py run with a clean baseline is the valid one.) Sizes: documents with GIN 7.2 MB total (GIN 0.25 MB) vs document_access 3.3 MB (scope index 0.97 MB).

EXPLAIN (ANALYZE, BUFFERS), user 5 (tokens user:5, company, team:2, team:1, team:5), count query.

Design A (GIN bitmap scan on documents_scopes_gin), execution 4.2 ms:
```
Aggregate  (actual time=4.113..4.117 rows=1 loops=1)
  Buffers: shared hit=773
  ->  Bitmap Heap Scan on documents  (actual time=1.088..3.515 rows=3962 loops=1)
        Recheck Cond: (reader_scopes && '{user:5,company,team:2,team:1,team:5}'::text[])
        Heap Blocks: exact=758
        ->  Bitmap Index Scan on documents_scopes_gin  (actual time=0.933..0.935 rows=4040 loops=1)
              Index Cond: (reader_scopes && '{user:5,company,team:2,team:1,team:5}'::text[])
              Buffers: shared hit=15
Execution Time: 4.163 ms
```
Design B (index-only scan on document_access_scope (scope, document_id) hashed, semi-joined to a full index-only scan of documents_pkey), execution 13.6 ms:
```
Aggregate  (actual time=13.512..13.517 rows=1 loops=1)
  Buffers: shared hit=1008
  ->  Hash Semi Join  (actual time=3.357..13.180 rows=3962 loops=1)
        Hash Cond: (d.id = a.document_id)
        ->  Index Only Scan using documents_pkey on documents d  (actual time=0.016..4.852 rows=20000 loops=1)
              Heap Fetches: 9767
        ->  Hash  (actual time=3.326..3.328 rows=3970 loops=1)
              ->  Index Only Scan using document_access_scope on document_access a  (actual time=0.043..2.437 rows=3970 loops=1)
                    Index Cond: (scope = ANY ('{user:5,company,team:2,team:1,team:5}'::text[]))
                    Heap Fetches: 3846
Execution Time: 13.560 ms
```
Full plans, including the ids queries (A: bitmap + sort 4.8 ms; B: merge semi join 14.4 ms) and the chunk queries (A uses chunks_a_gin, 51 ms for 79k chunk rows; B drives from document_access into chunks_b_doc, 46 ms), are in `explain.txt`. Note B's plan scans all 20,000 documents rows (index-only) rather than starting only from the matching access rows.

Conclusion: The hypothesis was partly right and partly wrong. Reads: A was faster on the DB-side count (about 3x; EXPLAIN 4.2 vs 13.6 ms), the two tied on full id/title lists (client-bound), and B was somewhat faster on chunk-level reads (29 vs 43 ms median, 10 noisy reps). Revoke on documents alone: A and B are the same order (15 vs 9 ms as a single statement; 500-statement loops about 1.1-1.2 s for both, round-trip dominated), so my "B much cheaper" prediction was wrong at this scale. The designs diverge once scopes are copied onto chunks: a 500-doc revoke rewrote 10,000 chunk rows in 252 ms (about 27x B's 9 ms) and left roughly 2 MB of bloat per revoke that plain VACUUM does not return to the OS, and it requires keeping documents and chunks consistent. Removing a user from a team touches only the membership table in both A and B (verified: 0 document rows changed, 1.6 ms) versus 280 doc updates (31 ms) in a design that copies per-user grants onto documents. Recommendation: token-based scopes with team membership resolved at query time; if chunks carry permissions, use B (chunks join through document_access) so revoke cost and bloat do not scale with chunk count; if scopes live only on documents, A is simpler and faster to read. Confidence: medium (sanity passed, but timings are noisy and the data is small; the read gap vs the chunk-write gap could shift at other scales).

Limitations:
- Four other experiments ran concurrently (Postgres containers, pytest), so timings are noisy (see p95/max spreads); with 5-7 mutation repeats p95 equals max. No number is a production latency.
- The client is pure-Python psycopg on an MSYS2 Python (binary build unavailable), which inflates full-list fetch times and hides the DB-side difference for ids/titles.
- Small, cache-hot data (everything fits in shared_buffers): 20k docs, about 1.5 tokens per doc, users in at most 3 teams (token arrays of 3-5 elements). Users with dozens of tokens, a much larger corpus, or cold cache could change plans. GIN fastupdate/pending list was left at defaults and not studied.
- Revokes were timed inside rolled-back transactions with VACUUM between repeats: this excludes commit/WAL fsync, autovacuum and concurrent readers/writers. No concurrency was tested.
- No pgvector/ANN or full-text search was combined with the permission filter; that combination is the real cost of permissions in this service and may favor scopes on chunks.
- Design C is a rough simulation (member user tokens expanded from team tokens; ignores users who keep access by another path). Query B uses EXISTS as specified; other formulations (JOIN, LATERAL) or index choices may change its read times, and its plan scans all of documents.

Would change the decision if: reads of readable chunks combined with vector or full-text search are measured and B's join is much slower than a GIN filter on chunks (for example more than ~3x on the real search query), which would favor A despite its revoke cost; or revokes are rare and the bloat/vacuum cost is acceptable; or users routinely hold dozens of tokens, where the cost of either read path could change.
