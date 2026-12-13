## E-01: Document body storage (one row per document vs one row per line)
Hypothesis (written before any code):
- Ingest and storage: A (whole body in one text column) is faster to ingest and much smaller, because TOAST compresses large bodies (pglz) while B pays ~28+ bytes of tuple header per line plus a PK index.
- Read lines 100-150: B is faster and flat in document size (index range scan on (document_id, line_no)); A must detoast and split the entire body, so it degrades roughly linearly with doc length (several ms at 50,000 lines vs well under 1 ms for B). At 500 lines both are sub-millisecond-to-few-ms and the difference is small.
- Grep across readable docs: with no index, A-server-side-split and B are in the same ballpark (both scan all text; B has more per-row overhead). A-fetch-and-scan-in-Python is clearly slowest (transfer + interpreter). A trigram index on the whole body will NOT help at 500+ lines/doc, since nearly every doc contains the word, so it cannot prefilter. A trigram GIN on B's per-line text helps the rare word (0.1%) by >10x on large sizes, but gives little or nothing for the common word (5%), where the planner should prefer a seq scan.
- Expected decision: B (row per line) with trigram index if grep matters, because citations are line-numbered and ranges are a core operation; A only wins if documents are small and grep is rare.



Setup:
- Data: 200 synthetic docs per size, sizes 50 / 500 / 5,000 / 50,000 lines (B rows: 10k / 100k / 1M / 10M). NO scaling down was needed; all four sizes ran at full scale. Lines are 6-12 vocabulary words plus a random `refNNNNNN` token (~80 bytes avg; raw text 1 / 8 / 82 / 828 MiB). Doc ids 1..200, `owner = id % 2`; the test user reads owner 0 = 100 docs (half); same filter in A and B.
- Grep words planted (random case, so ILIKE is genuinely needed) on ~0.1% of lines (`zephyrq`) and ~5% (`invoice`); all queries use `ILIKE '%word%'` and return (document_id, line_no).
- Schemas: A `a_N(id pk, owner, body text)`; B `b_N(document_id, line_no, text, PK(document_id, line_no))` plus a tiny `d_N(id, owner)` joined for the permission filter. Trigram: `GIN (text gin_trgm_ops)` on B; `GIN (body gin_trgm_ops)` on A.
- A grep variants: (a) server-side `unnest(string_to_array(body, E'\n')) WITH ORDINALITY` + ILIKE; (b) fetch all readable bodies, scan in Python (`word in line.lower()`); (c) (a) plus a whole-body `ILIKE` prefilter, with a trigram index on body.
- Reads: lines 100-150 of a random doc (30 reps over random docs, plus a warm-up round). A: `(string_to_array(body,E'\n'))[100:150]` server-side, or fetch body and split in Python. B: `line_no BETWEEN 100 AND 150` on the PK. For the 50-line size the answer is empty (0 rows in both A and B); it was still timed but only measures round trip, so ignore it as a read benchmark.
- Ingest: `COPY` from a pre-generated file (generation excluded), single run per size (no median; not repeated at 10M rows). B ingest includes PK maintenance; the trigram build is reported separately. `VACUUM ANALYZE` after ingest and after each index build, before timings.
- Timing: warm cache, 1 warm-up then 10 reps (sizes <= 5,000) or 5 reps (50,000) for grep; 30 reps for reads. Median and p95 (nearest rank; with 5 reps p95 is the max). Python 3.12.12, psycopg 3.3.9 (pure-Python implementation using a local libpq, since `psycopg-binary` had no installable wheel), autocommit, full result set fetched. Postgres 16.16 (pgvector/pgvector:pg16) in Docker Desktop on Windows 11, 12 logical CPUs, container `--memory=3g`, `shared_buffers=512MB`, `maintenance_work_mem=512MB`, `max_wal_size=4GB`; parallel query and JIT left at defaults. Client reaches Postgres over localhost TCP via Docker, so every query pays a ~2 ms round trip.

Sanity check: PASS for all four sizes. (1) Row counts: A has 200 rows, B has exactly 200 x N rows. (2) For 10 random docs per size: A server slice == A Python slice == B text list, B line_nos are exactly 100..., and row count equals the expected `max(0, min(151, N+1) - 100)` (0 for N=50, 51 otherwise). (3) For each size and word, the (document_id, line_no) hit sets from B no-trigram, B trigram, A server split, A Python scan and A trigram-prefilter are identical. Hit counts are near the planted fraction (rare, hits vs expected: 1/5 at N=50 [too few to mean anything], 61/50, 544/500, 5,090/5,000; common: 234/250, 2,442/2,500, 24,929/25,000, 251,152/250,000). Caveat: the Python scan and the SQL both run on the same ingested data, so this validates query equivalence and ingest consistency, not the data generator itself.

Results (times in ms, median / p95, unless noted; machine was under contention, see Limitations):

Storage (MiB; "table" = heap + TOAST; B totals exclude the tiny docs table):

| lines/doc | A total (table + PK) | B table | B PK index | B trigram idx | B total no-trgm | B total with trgm | A body-trigram idx | raw text |
|---|---|---|---|---|---|---|---|---|
| 50 | 0.4 | 1.2 | 0.2 | 1.4 | 1.4 | 2.8 | 0.43 | 1 |
| 500 | 2.8 | 11.8 | 2.1 | 12.5 | 13.9 | 25.9 | 0.62 | 8 |
| 5,000 | 25.4 | 112.8 | 21.5 | 90.6 | 134.3 | 224.9 | 0.66 | 82 |
| 50,000 | 249.4 | 1127.6 | 214.2 | 821.6 | 1341.8 | 2163.1 | 0.66 | 828 |

Ingest (seconds, single run) and index build:

| lines/doc | A COPY | B COPY (incl PK) | B trigram build | A body-trigram build |
|---|---|---|---|---|
| 50 | 0.07 | 0.06 | 0.3 | 0.3 |
| 500 | 0.42 | 0.52 | 5.0 | 1.3 |
| 5,000 | 3.8 | 3.7 | 41 | 12 |
| 50,000 | 23.2 | 30.9 | 163 | 66 |

Read lines 100-150 (rows returned in brackets):

| lines/doc | A server slice | A fetch + Python split | B PK range |
|---|---|---|---|
| 50 [0] | 2.7 / 3.5 | 2.6 / 3.9 | 2.3 / 3.7 |
| 500 [51] | 5.7 / 21.9 | 2.9 / 4.3 | 15.5 / 27.1 (noisy) |
| 5,000 [51] | 7.9 / 10.8 | 8.3 / 16.3 | 5.8 / 11.4 |
| 50,000 [51] | 21.3 / 26.0 | 100.4 / 131.9 | 6.3 / 9.4 |

Grep, rare word (~0.1% of lines), 100 readable docs:

| lines/doc | hits | A SQL split | A fetch+Python | A SQL + body-trgm prefilter | B no trgm | B trgm |
|---|---|---|---|---|---|---|
| 50 | 1 | 18 / 24 | 47 / 74 | 4 / 7 | 26 / 30 | 3 / 4 |
| 500 | 61 | 98 / 128 | 373 / 594 | 157 / 219 | 151 / 188 | 8 / 31 |
| 5,000 | 544 | 689 / 1049 | 384 / 480 | 1635 / 2309 | 454 / 496 | 40 / 49 |
| 50,000 | 5,090 | 5553 / 6320 | 4874 / 5199 | 11374 / 12886 | 3758 / 4009 | 163 / 191 |

Grep, common word (~5% of lines):

| lines/doc | hits | A SQL split | A fetch+Python | A SQL + body-trgm prefilter | B no trgm | B trgm |
|---|---|---|---|---|---|---|
| 50 | 234 | 68 / 119 | 55 / 78 | 56 / 107 | 53 / 84 | 46 / 58 |
| 500 | 2,442 | 760 / 1057 | 378 / 459 | 468 / 668 | 739 / 880 | 508 / 647 |
| 5,000 | 24,929 | 1968 / 4026 | 989 / 2258 | 3479 / 7033 | 2308 / 3149 | 1700 / 2258 |
| 50,000 | 251,152 | 12088 / 12497 | 5643 / 5820 | 17650 / 17997 | 9538 / 13990 | 12435 / 12981 |

Planner notes (from EXPLAIN): B's trigram index was chosen for both words at all sizes, including the common word at 50,000 lines where it was slower than the seq scan (12.4 s vs 9.5 s). A's body-trigram index was chosen only at 50 lines/doc; at >= 500 lines/doc the planner ignored it (every doc contains the word), so that variant just pays for an extra whole-body ILIKE and is the slowest column at larger sizes. Differences of 1-2x among the no-index variants at 50-5,000 lines are within this machine's noise.

Conclusion: B (one row per line) is the better fit for minimem, at a real storage cost, with medium confidence. At 50,000 lines/doc, reading lines 100-150 takes ~6 ms in B vs 21 ms (A, server slice) and 100 ms (A, fetch and split in Python), and B's cost does not grow with document length while A's does; at 5,000 lines and below the read difference is inconclusive (B was even slower at 500 lines, which I attribute to contention). A trigram index on B's text cuts rare-word grep by roughly 11-23x at >= 500 lines (3.8 s to 0.16 s at 50,000), but does nothing useful for a common word (5%): 1.0-1.5x faster at <= 5,000 lines and 1.3x slower at 50,000. Without an index, grep is a full scan either way and A is not meaningfully better than B (50,000 lines: A SQL split 5.6 s / 12.1 s vs B 3.8 s / 9.5 s for rare/common; fetch-and-scan in Python was fastest for the common word at 5.6 s but ships ~800 MiB of bodies to the client). A trigram index on A's body is useless for this workload. Costs of B: 5.4x the storage of A without trigram (1.34 GiB vs 0.25 GiB at 50,000 lines) and 8.7x with it (2.16 GiB), because A's bodies are TOAST-compressed ~3x while B pays per-row overhead plus a PK index; ingest is about equal up to 5,000 lines and ~33% slower for B at 50,000 (31 s vs 23 s, one run each), plus ~3 minutes for the trigram build. The hypothesis was confirmed for reads, trigram behaviour and storage; the ingest difference was smaller than predicted. Ingest numbers are single runs; the read comparison at <= 5,000 lines is inconclusive.

Limitations:
- Four other experiments (E-02, E-03, E-05 Postgres containers, E-04 pytest) ran concurrently on the same 12 CPUs and shared the Docker VM's ~8 GB RAM, so absolute timings are noisy and sometimes inconsistent (B at 500 lines reads slower than at 5,000). Millisecond-scale read numbers are dominated by a ~2 ms localhost/Docker round trip; trust only the 50,000-line comparison.
- Synthetic text from a small vocabulary: TOAST compression and trigram posting lists are likely better than for real prose, so A's compression advantage and B's trigram index size may differ on real documents.
- Everything is warm in the page cache; cold reads would likely favour B more for range reads.
- One user, half the docs readable, no real ACL (E-02's job). In B the filter is a join to a docs table; denormalising owner onto line rows would change B's cost.
- Not measured: updating or deleting lines/documents, versioning, concurrent load, LIMIT/ranking, real ingest through an API. Ingest is a single COPY run per size from a file.
- Grep returns full result sets (up to 251k rows), so client transfer is part of the common-word timings; pure-Python psycopg inflates that cost versus psycopg-binary. `ILIKE '%w%'` is substring matching, not word matching.
- JIT and parallel query were left at defaults and their effect was not isolated.

Would change the decision if: (a) real documents are mostly small (<= ~500 lines) and grep is rare or handled by another mechanism, since A's ~5x smaller storage and simpler writes then win and B's read advantage disappears; (b) storage or ingest cost is a hard constraint (B + trigram is ~9x A); (c) grep is mostly common words over large corpora, in which case neither design nor the trigram index helps and a different search structure (tsvector/FTS) matters more than A vs B; (d) a rerun on a quiet machine showed B's range reads at 500-5,000 lines to be no faster than A's, which would limit B's advantage to very long documents.
