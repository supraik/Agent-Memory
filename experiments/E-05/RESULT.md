## E-05: Version replacement under concurrency (20 concurrent replacements of one replace_key)

Hypothesis:
(written before any code was run)
Under Postgres' default READ COMMITTED:
- (A) two autocommit statements (UPDATE old -> superseded, then INSERT new 'ready') will often leave more than one 'ready' row, because a replacer can run its UPDATE before another replacer's INSERT is visible, and then insert its own row.
- (B) wrapping the same two statements in one transaction does NOT fix it. All 20 UPDATEs target the same old row; 19 block on its row lock; when the winner commits, each waiter re-checks the row (EvalPlanQual), sees status='superseded', updates 0 rows, and still inserts -> expect many 'ready' rows (close to 20) in most rounds. The newly inserted row is invisible to the waiters' already-started UPDATE statement.
- (C) SELECT ... FOR UPDATE on the current version has the same trap: after the lock holder commits, the waiter's re-check finds no 'ready' row (0 rows), and the code inserts anyway -> same failure as B.
- (C2) serialising on something that does not change (pg_advisory_xact_lock(hashtext(key)), or a FOR UPDATE on a per-key parent row) will be correct: exactly 1 ready row, contiguous windows, no errors, but latency grows linearly with queue position (p95 approx. 20x one replacement).
- (D) a partial unique index ON documents(replace_key) WHERE status='ready' will guarantee at most one ready row; without retry most of the 20 replacers fail with unique_violation (uploads rejected, but loudly, not silently); with a retry loop all 20 eventually succeed and the history is contiguous.
- Timestamps: using now() (transaction start time) instead of a clock_timestamp() captured once at the moment of supersession will produce inverted/overlapping windows when lock acquisition order differs from transaction start order.

Setup:
- Machine: Windows 11 Home host, 12 logical CPUs; Docker Desktop 29.1.5 (Linux VM, 12 CPUs, ~8 GB RAM); Postgres 16 in `pgvector/pgvector:pg16`, container `minimem-e05`, host port 5451, default config. Four other experiments (E-01..E-04, three with their own Postgres containers) were running at the same time.
- Client: Python 3.12.12 (the MSYS2/UCRT build that `python` resolves to), psycopg 3.3.9 + psycopg-pool. **Deviation:** `psycopg[binary]` has no wheel for the MSYS2 Python, so it would not install. I used the pure-Python psycopg implementation (`psycopg.pq.__impl__ == "python"`) with libpq 18.1 from the local PostgreSQL 18 install (`C:\Program Files\PostgreSQL\18\bin` on PATH). This adds client-side overhead per statement but does not change server-side locking.
- Data: one table `documents(id bigserial pk, replace_key, content, status in ('ready','superseded'), valid_from timestamptz not null, valid_to timestamptz)` with an index on replace_key, plus `replace_keys(replace_key pk)` (the parent row, used only by C2_parent). The partial unique index `CREATE UNIQUE INDEX one_ready_per_key ON documents(replace_key) WHERE status='ready'` exists only for the D variants. The table is recreated for each variant.
- Each round: reset the key (DELETE all versions, insert v0 'ready', valid_from=clock_timestamp()), then 20 threads, each with its **own persistent connection**, wait on a `threading.Barrier(21)` and all start their replacement of the same key at once. 3 warm-up rounds (not recorded) + **50 recorded rounds** per variant = 1000 replacements per variant. After the concurrent rounds, 100 sequential replacements on one connection give an uncontended baseline.
- **Isolation:** READ COMMITTED (the server default; checked with `SHOW transaction_isolation`) for every variant except the bonus E, which runs `SET TRANSACTION ISOLATION LEVEL SERIALIZABLE` as its first statement (also checked).
- **Timestamp choice:** each replacement uses one timestamp. In the update-first variants it is the `clock_timestamp()` evaluated *inside the UPDATE*, so it is taken after any row-lock wait. It comes back through `RETURNING valid_to` and is reused as the new row's `valid_from`, so old.valid_to == new.valid_from exactly. If the UPDATE matched 0 rows, a separate `SELECT clock_timestamp()` supplies the timestamp. C2_advisory_now() is the same as C2_advisory_lock except that it uses `now()` (the transaction start time, which here is the moment the advisory-lock request was sent). It shows what happens with now().
- **Statement order:** update-first is the main order. Insert-first cannot work with D: the partial unique index cannot be deferred, so inserting a second 'ready' row while the old one is still 'ready' fails at once, even with no concurrency. Insert-first was measured as an extra B variant only.
- Retry (D_unique_retry, E): retries on 23505 unique_violation / 40001 serialization_failure / 40P01 deadlock_detected, up to 200 attempts. It sleeps uniform(0, 2 ms) x min(attempt, 10) between attempts. Each attempt is a new transaction and takes a new timestamp.
- Latency is per replacement: wall time from barrier release until the call returns (commit or final error), including lock waits and retries. Round time runs from barrier release until all 20 threads have joined.

Exact SQL per variant (`:k` = key, `:c` = content, `:ts` = timestamp returned by the previous statement):
- **A_no_txn** (autocommit, every statement commits on its own):
  `UPDATE documents SET status='superseded', valid_to=clock_timestamp() WHERE replace_key=:k AND status='ready' RETURNING valid_to;`
  [if 0 rows: `SELECT clock_timestamp();`]
  `INSERT INTO documents(replace_key,content,status,valid_from) VALUES (:k,:c,'ready',:ts);`
- **B_txn**: `BEGIN;` + the same UPDATE / [SELECT] / INSERT + `COMMIT;`
- **B_txn_insert_first**: `BEGIN; SELECT clock_timestamp(); INSERT ... VALUES (:k,:c,'ready',:ts) RETURNING id; UPDATE documents SET status='superseded', valid_to=:ts WHERE replace_key=:k AND status='ready' AND id<>:new_id; COMMIT;`
- **C_select_for_update**: `BEGIN; SELECT id FROM documents WHERE replace_key=:k AND status='ready' FOR UPDATE;` then if any ids came back: `UPDATE documents SET status='superseded', valid_to=clock_timestamp() WHERE id=ANY(:ids) RETURNING valid_to;`, else `SELECT clock_timestamp();` then `INSERT ... (:k,:c,'ready',:ts); COMMIT;`
- **C2_advisory_lock**: `BEGIN; SELECT pg_advisory_xact_lock(hashtext(:k));` + B's UPDATE / [SELECT] / INSERT + `COMMIT;`
- **C2_parent_row_lock**: `BEGIN; SELECT 1 FROM replace_keys WHERE replace_key=:k FOR UPDATE;` + B's statements + `COMMIT;`
- **C2_advisory_now()**: as C2_advisory_lock, but `valid_to=now()` / `SELECT now()`.
- **D_unique_no_retry / D_unique_retry**: exactly B's SQL on the schema that has the partial unique index; the second one adds the retry loop.
- **E_serializable_retry (bonus)**: `BEGIN; SET TRANSACTION ISOLATION LEVEL SERIALIZABLE;` + B's statements + `COMMIT;`, with the retry loop. No unique index.

Checks (`check()` in e05.py), run after every round on the versions of the key ordered by (valid_from, id):
1. `ready` = number of rows with status='ready'; the round fails if it is not exactly 1 (counted separately as >1 and as 0).
2. For each consecutive pair: **gap** if valid_to < next.valid_from; **overlap** if valid_to > next.valid_from, or if valid_to IS NULL on a non-latest version ("unclosed": an open window intersects every later window, so I count it as an overlap and report it separately). Because rows are sorted by start, any intersection between two windows also produces a consecutive overlap, so checking consecutive pairs is enough. Also counted: **inverted** windows (valid_to < valid_from), and rounds where the latest version is not the 'ready' row or has a non-NULL valid_to.
3. **lost upload** if row count != 1 + number of replacements that reported success.

Sanity check: **PASS** (output in `sanity_output.txt`).
- Checker self-test: hand-made states were inserted into the DB and read back through the same query used in the runs. A good 3-version chain gives ok. Two 'ready' rows, a gap, an overlap, an inverted window, a lost upload, and "no current" each set their own flag and ok=0. 7/7 PASS.
- Sequential: for all 10 variants, 1 replacement and a chain of 5 replacements passed every check (20/20 PASS). After each variant's concurrent rounds, 100 sequential replacements on one connection also passed (seq check ok=1 for all 10).
- Concurrency harness: confirmed to actually race. The broken variants show up to 20 'ready' rows, which only happens if all 20 transactions overlap. An extra instrumented run of C (10 rounds x 20) showed that the `SELECT ... FOR UPDATE` returned **1 row for 10 callers and 0 rows for 190 callers**: in each round, every waiter got 0 rows after the lock holder committed. This confirms the trap by direct test.

Results: (50 rounds x 20 concurrent replacements per variant, 1000 replacements each; READ COMMITTED unless noted; raw data in `results_50.json`)

| variant | rounds with >1 ready | max ready in a round | extra ready rows (sum) | rounds with overlap (of which unclosed) | overlap pairs (sum) | rounds with gap | gap pairs | inverted windows | rounds latest!=ready | lost-upload rounds | successes /1000 | errors (final) | retries | latency med ms | latency p95 ms | latency max ms | round med ms | round p95 ms | uncontended seq med/p95 ms |
|---|---|---|---|---|---|---|---|---|---|---|---|---|---|---|---|---|---|---|---|
| A_no_txn | 50/50 | 20 | 945 | 50 (50) | 948 | 0 | 0 | 0 | 0 | 0 | 1000 | 0 | 0 | 31.0 | 66.8 | 78 | 41.6 | 79.2 | 7.2/11.5 |
| B_txn | 50/50 | 20 | 944 | 50 (50) | 945 | 0 | 0 | 0 | 0 | 0 | 1000 | 0 | 0 | 127.4 | 275.9 | 370 | 276.0 | 327.3 | 14.4/17.9 |
| B_txn_insert_first | 50/50 | 20 | 826 | 50 (50) | 960 | 15 | 22 | 22 | 0 | 0 | 1000 | 0 | 0 | 112.3 | 199.6 | 247 | 162.9 | 248.0 | 11.6/18.5 |
| C_select_for_update | 50/50 | 20 | 950 | 50 (50) | 950 | 0 | 0 | 0 | 0 | 0 | 1000 | 0 | 0 | 132.5 | 234.3 | 311 | 233.2 | 275.6 | 15.5/19.4 |
| C2_advisory_lock | 0/50 | 1 | 0 | 0 (0) | 0 | 0 | 0 | 0 | 0 | 0 | 1000 | 0 | 0 | 123.6 | 220.8 | 307 | 215.6 | 273.1 | 10.7/18.1 |
| C2_parent_row_lock | 0/50 | 1 | 0 | 0 (0) | 0 | 0 | 0 | 0 | 0 | 0 | 1000 | 0 | 0 | 104.7 | 249.0 | 415 | 196.1 | 332.5 | 8.1/13.4 |
| C2_advisory_now() | 0/50 | 1 | 0 | 50 (39) | 525 | 50 | 407 | 446 | 39 | 0 | 1000 | 0 | 0 | 65.3 | 125.4 | 209 | 116.9 | 155.5 | 5.4/19.7 |
| D_unique_no_retry | 0/50 | 1 | 0 | 0 (0) | 0 | 0 | 0 | 0 | 0 | 0 | 51 | 949 x 23505 unique_violation | 0 | 38.9 | 84.3 | 182 | 64.5 | 111.7 | 4.6/6.5 |
| D_unique_retry | 0/50 | 1 | 0 | 0 (0) | 0 | 0 | 0 | 0 | 0 | 0 | 1000 | 0 | 2413 (unique_violation) | 172.2 | 400.1 | 517 | 384.3 | 479.3 | 7.6/10.2 |
| E_serializable_retry (bonus, SERIALIZABLE) | 0/50 | 1 | 0 | 0 (0) | 0 | 0 | 0 | 0 | 0 | 0 | 1000 | 0 | 5557 (40001/40P01) | 360.8 | 591.8 | 833 | 534.0 | 689.2 | 11.5/18.3 |

Notes on the raw numbers:
- "Lost upload" stays 0 for D_unique_no_retry because the 949 failures were *reported* errors (the caller knows the upload was rejected); none was silently lost. Only 51/1000 uploads were stored. In one round, 2 succeeded because one transaction started after the other had committed.
- In A/B/C, the extra 'ready' rows are unclosed (valid_to NULL) windows, so every multi-current round is also an overlap round. With update-first and the in-UPDATE clock_timestamp(), they showed no gaps.
- B_txn_insert_first also produced 22 gaps and 22 inverted windows: its timestamp is taken before the lock wait, so a late superseder writes an older valid_to.
- C2_advisory_now(): correctness of "one current" holds, but the history is wrong in 50/50 rounds: 446 inverted windows, 407 gaps, 525 overlaps, and in 39 rounds the 'ready' row is not the one with the latest valid_from. Transaction start order (now()) is different from lock-acquisition order.
- Retry counts are total retries over 1000 replacements (D: about 2.4 per replacement; E: about 5.6). I did not split E's retries between 40001 and 40P01.

Conclusion:
The result is clear and matches the hypothesis. Under READ COMMITTED, (A) no transaction, (B) one transaction (either statement order), and (C) `SELECT ... FOR UPDATE` on the current version are all unsafe. In every one of 50 rounds they ended with up to 20 'ready' rows (about 945 extra current rows per 1000 replacements). This is silent: no error is raised. C fails exactly as the trap predicts: 190/200 waiters' FOR UPDATE returned 0 rows after the holder committed, and the code then inserted anyway. Three approaches were correct in all 50 rounds, with exactly one current version and a contiguous history: (C2) locking something that does not change (the advisory xact lock on hashtext(key), or FOR UPDATE on a per-key parent row), (D) the partial unique index with a retry loop, and (E) SERIALIZABLE with retry. D without retry is safe but rejects about 95% of concurrent uploads with unique_violation. The timestamp matters on its own: even with correct locking, using now() instead of a clock_timestamp() taken after the lock gave broken validity windows in every round. **Recommendation for minimem:** use the C2 pattern (per-key lock: a `document_keys` parent row locked FOR UPDATE, or `pg_advisory_xact_lock(hashtext(replace_key))`) with the timestamp captured after the lock. Also keep the partial unique index (D) as a safety net, so that any code path that skips the lock fails loudly instead of creating a second current version. Retries are then needed only as a fallback. Latency: C2 was not measurably slower than the broken B/C variants (median about 105-125 ms vs 127-133 ms under 20-way contention; all of them serialise on a lock anyway). It was cheaper than D-with-retry (172/400 ms) and E (361/592 ms). The latency comparison is low confidence because of noise (see Limitations); the correctness results are high confidence.

Limitations:
- Timings are noisy: four other experiments (three Postgres containers plus a pytest run) shared the same CPUs and Docker VM. For example, the uncontended sequential baseline for essentially identical work ranged from 4.6 to 15.5 ms median between variants. Latency differences of less than about 2x between variants should not be trusted. Correctness counts are not affected by noise.
- Pure-Python psycopg (no binary wheel for the MSYS2 Python) and Windows -> Docker Desktop networking add client-side overhead to every statement, so absolute latencies are higher than in production.
- One key, 20 writers, all released at the same instant. This is the worst case for one key, and real upload traffic will rarely look like it. With fewer concurrent writers, A/B/C fail less often but are still not safe. The test never covers many keys with low contention per key, and hashtext() collisions between keys (which make the advisory lock serialise unrelated keys) were not tested.
- Python threads share the GIL. The barrier gives near-simultaneous starts, but not perfectly simultaneous ones; the D_no_retry round with 2 successes shows some spread.
- Default Postgres config, no replication, small table. Deadlock behaviour with multi-key transactions was not tested.

Would change the decision if:
- C2 latency or throughput became a bottleneck at realistic per-key concurrency. Then D with retry (optimistic) might be preferred, but here D_retry was slower, not faster.
- The app needed transactions that replace several keys at once. Then lock ordering and deadlocks would matter, and SERIALIZABLE + retry (E) or the unique index (D) might be simpler to get right than per-key locks.
- A rerun on a quiet machine with the binary psycopg showed C2 substantially slower than D_retry. That would affect only the performance argument, not the correctness ranking.
- Any rerun showing C2 producing more than one 'ready' row or a gap or overlap. That would mean the harness or the reasoning is wrong.
