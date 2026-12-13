## E-03: Actor loading per request (fresh vs 60s TTL cache)
Hypothesis: Loading the actor (key lookup + memberships + scope tokens) is 3 small indexed queries; a 60s in-memory actor cache (B) will cut median latency by a modest amount (roughly 20-40%) and raise req/s at 10-50 concurrency, because the document query still runs every request. With B, a removed team membership stays effective for up to the 60s TTL (stale window); with A it is effective immediately.
(Written before any code. Pass criterion: B shows clearly lower median latency / higher req/s than A, and the stale window for B is close to the TTL.)

Setup:
- Data: 500 users, 20 teams, 994 memberships (1-3 teams per user), 5000 documents (20% `company`, 50% one `team:N`, 20% `user:N`, 10% team+user). `documents.reader_scopes text[]` has a GIN index; `api_keys.key_hash bytea` (SHA-256) is the PK. The stale test adds team 21 with 10 team-only docs and 3 extra users.
- App: FastAPI, one endpoint `GET /docs-list`, `MODE=A|B` env var, otherwise identical code (A on port 8031, B on port 8032, both up at once). Auth = SHA-256 of the bearer key, then `api_keys` lookup. Actor load = 3 small indexed queries (api_keys, users, memberships) on one pooled connection; scope tokens are `company`, `user:N`, `team:N`. Document query `reader_scopes && tokens ORDER BY id LIMIT 50` (GIN) runs EVERY request in both modes.
- B caches ONLY the actor (user id + scope tokens), keyed by key hash, TTL 60 s, process-local dict. The document list is NOT cached.
- Pool: psycopg_pool AsyncConnectionPool, fixed 20 connections, shared by A and B (one uvicorn worker each; a single event loop rarely has more than ~20 queries in flight; 50 clients queue on the pool).
- Load: separate process, httpx.AsyncClient, random key from 200 distinct users per request (200 cache entries in B). Per run: touch all 200 keys sequentially (fills the B cache), 2 s warm-up, then 6 s measured. 5 repeats per level per mode, A/B order alternated per repeat. Levels 1, 10, 50 clients. Reported: median across the 5 runs of each run's median latency, p95 latency and req/s.
- Versions: Postgres 16 (pgvector/pgvector:pg16 in Docker Desktop 29.1.5 Linux VM, container minimem-e03, host port 5431), psycopg 3.3.9 (binary), FastAPI 0.165, uvicorn 0.55, httpx 0.29, Python 3.11.9 (see deviations). Windows 11, 12 logical CPUs. Load client, app servers and Postgres all share this machine.
- Deviations: (1) The `python` on PATH is MSYS2's 3.12.12, for which pip could not resolve psycopg-binary / pydantic wheels, so the venv uses the Windows Python 3.11.9 instead. (2) On Windows psycopg async cannot run on the ProactorEventLoop that uvicorn uses by default (no uvloop on Windows); `run.py` starts uvicorn on a SelectorEventLoop, probably slower than Linux/uvloop. (3) Four other experiments (three with their own Postgres containers, one pytest run) ran at the same time, so all timings are noisy.

Sanity check: PASS (`sanity.py`). For users 1, 2, 7, 42, 250, 499, A and B returned identical doc-id lists with no limit (1117-1437 docs each), before any membership change. A missing header and a bad key (`Bearer nope`) returned 401 in both modes. B's stats showed cache hits and an actor-load time of ~0.004 ms vs ~3-4 ms in A, confirming the cache is really used.

Results:

Load test, final run (`load_results.json`; shared machine; 5 runs x 6 s per cell):

| clients | mode | req/s (median) | latency median ms | p95 ms | actor-load step, server-side median ms | B cache hit % | req/s min-max over runs |
|---|---|---|---|---|---|---|---|
| 1 | A | 80 | 11.36 | 20.87 | 3.15 | n/a | 69-84 |
| 1 | B | 98 | 10.01 | 13.52 | 0.004 | 95.0 | 83-208 |
| 10 | A | 103 | 61.54 | 267.58 | 4.32 | n/a | 88-114 |
| 10 | B | 108 | 59.04 | 274.93 | 0.004 | 99.5 | 91-116 |
| 50 | A | 54 | 625.01 | 2452.87 | 4.09 | n/a | 50-121 |
| 50 | B | 51 | 670.14 | 2660.71 | 0.004 | 95.3 | 47-55 |

(B hit rate is below 100% because entries expire every 60 s during the ~12-minute benchmark.)

Earlier complete run 1 (same code, machine visibly more loaded; `load_results_run1.json`):

| clients | mode | req/s | median ms | p95 ms |
|---|---|---|---|---|
| 1 | A | 31 | 31.17 | 46.94 |
| 1 | B | 43 | 22.50 | 33.74 |
| 10 | A | 47 | 133.49 | 652.87 |
| 10 | B | 48 | 128.92 | 681.84 |
| 50 | A | 56 | 646.26 | 2286.36 |
| 50 | B | 53 | 673.58 | 2443.65 |

Extra sequential check (200 requests, 1 client, outside the 5x protocol): A median 6.1-6.3 ms, B 4.8-8.5 ms; server-side actor load 2.6-3.1 ms (A) vs 0.004 ms (B); total handler time 4.0-4.8 ms (A) vs 2.5-4.1 ms (B).

Stale-permission window (`stale.py`, `stale_out.txt`; polling once per second; the first poll at t=0 creates the cache entry; times in seconds from the first poll):

| scenario | membership deleted at | last poll returning team docs | first poll without them | stale window |
|---|---|---|---|---|
| A, delete at ~10 s | 10.4 s | 9.4 s (before the delete) | 10.4 s (the very next poll) | 0 s (within 1 s poll interval) |
| B, delete at ~3 s | 4.0 s | 60.3 s | 61.4 s | 57.4 s |
| B, delete at ~30 s | 30.4 s | 60.1 s | 61.1 s | 30.7 s |

B keeps serving team 21's 10 documents until the cache entry created at the first poll expires at ~60 s; the window is TTL minus the entry's age at deletion, up to the full 60 s. One run per scenario (the mechanism is deterministic).

Conclusion: Inconclusive on speed, clear on staleness. The actor load costs ~3-4 ms server-side per request in A (3 sequential round trips) and ~0 in B, but it was a small part of end-to-end latency: at 1 client B was ~12% faster in median latency in the final run (10.0 vs 11.4 ms; 98 vs 80 req/s) and ~28% faster in run 1 (22.5 vs 31.2 ms), but at 10 clients the difference is ~4% and at 50 clients B was ~7% slower, all within run-to-run noise (req/s ranges overlap). The server was saturated by something other than the actor step (single event loop on Windows SelectorEventLoop, a loaded machine, 50 clients queuing on 20 connections), so p95 and throughput at 10-50 clients mostly measure contention, not the cache. The hypothesis (20-40% gain at concurrency) is NOT supported at 10/50 clients and only weakly at 1 client. The stale window is as expected: up to 60 s in B (measured 57.4 s and 30.7 s) versus immediate in A. Since the saving is a few ms per request and the price is up to 60 s of continued access after revocation, this data does not justify a 60 s TTL actor cache for an access-control service. Start with A (possibly collapsing the 3 queries into one JOIN, which removes 2 round trips) and add caching only if profiling shows actor load dominating. If caching is needed later: a short TTL (2-5 s), cache-bust on membership/key changes (single-process only), or a per-user permission version counter checked cheaply. None of these mitigations were implemented or measured.

Limitations:
- Windows 11 with Docker Desktop port forwarding, SelectorEventLoop (no uvloop), Python 3.11 instead of 3.12, and four concurrent experiments: absolute numbers are noisy and low (~100 req/s); run 1 and the final run differ by 2-3x. On Linux/uvloop, a dedicated DB or a real network the saturation point and the actor-load cost would differ (higher network RTT would make B look better).
- Load client, server and DB share one machine; at 50 clients the Python client itself may be a bottleneck, and the ~2.5 s p95 there is queueing, not meaningful latency.
- Small data (5000 docs, 500 users), LIMIT 50 doc query, actor load is only 3 trivial indexed queries; a heavier actor load (more tables, scope derivation) would raise the benefit of caching.
- The cache is per process; multi-worker deployments get one cache per worker with unsynchronised windows, and a cache-bust would not reach other workers.
- 200 keys picked uniformly; thundering herd at TTL expiry not studied. Stale test is one run per scenario with ~1 s polling resolution.

Would change the decision if: a quieter Linux/uvloop or real-network measurement showed actor load taking a large share (e.g. >30%) of p95 latency at the expected production concurrency, or the product accepts a documented revocation delay up to the TTL, or a short-TTL / version-counter variant gave ~1-5 s staleness at a similar saving. Conversely, if revocation must be immediate, a TTL cache without invalidation is ruled out regardless of speed.
