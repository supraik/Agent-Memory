"""E-02: reader_scopes text[] + GIN (A) vs document_access join table (B).
Run: .venv/bin/python bench.py   (needs container minimem-e02 on port 5421)"""
import json, random, statistics, time
import psycopg

DSN = "host=localhost port=5421 user=postgres password=postgres dbname=postgres"
N_DOCS, N_USERS, N_TEAMS, CHUNKS = 20_000, 1_000, 50, 20
REVOKE_USER, N_REVOKE = 7, 500
rnd = random.Random(42)
out = {}

conn = psycopg.connect(DSN, autocommit=True)


def q(sql, args=None):
    return conn.execute(sql, args).fetchall()


# ---------------- data ----------------
memberships = {u: rnd.sample(range(N_TEAMS), rnd.choice([1, 1, 2, 3])) for u in range(N_USERS)}
docs = []  # [id, owner, scopes]
kind = {"private": 0, "team": 0, "company": 0}
for i in range(N_DOCS):
    owner, r = rnd.randrange(N_USERS), rnd.random()
    if r < 0.30:
        s = [f"user:{owner}"]; kind["private"] += 1
    elif r < 0.85:
        s = [f"team:{t}" for t in rnd.sample(range(N_TEAMS), rnd.choice([1, 1, 2]))]; kind["team"] += 1
    else:
        s = ["company"]; kind["company"] += 1
    if rnd.random() < 0.15:  # additionally shared with 1-3 individual users
        for u in rnd.sample(range(N_USERS), rnd.randint(1, 3)):
            if f"user:{u}" not in s and u != REVOKE_USER:
                s.append(f"user:{u}")
    docs.append([i, owner, s])
# REVOKE_USER owns nothing and has direct grants on exactly N_REVOKE docs
for d in docs:
    if d[1] == REVOKE_USER and d[2] == [f"user:{REVOKE_USER}"]:
        d[2] = ["company"]
tok7 = f"user:{REVOKE_USER}"
revoke_ids = sorted(rnd.sample(range(N_DOCS), N_REVOKE))
for i in revoke_ids:
    docs[i][2] = [x for x in docs[i][2] if x != tok7] + [tok7]
assert all(d[2] for d in docs)
out["mix_by_base_kind"] = kind
out["docs_with_extra_user_share_or_grant"] = sum(any(x.startswith("user:") for x in d[2]) and d[2][0] != f"user:{d[1]}" or len(d[2]) > 1 and any(x.startswith("user:") for x in d[2][1:]) for d in docs)


def tokens(u):
    return [f"user:{u}", "company"] + [f"team:{t}" for t in memberships[u]]


conn.execute("""
DROP TABLE IF EXISTS chunks_a, chunks_b, docs_c, document_access, documents, memberships CASCADE;
CREATE TABLE documents (id int PRIMARY KEY, title text, body text, reader_scopes text[] NOT NULL);
CREATE TABLE document_access (document_id int NOT NULL REFERENCES documents(id), scope text NOT NULL,
                              PRIMARY KEY (document_id, scope));
CREATE TABLE memberships (user_id int, team_id int, PRIMARY KEY (user_id, team_id));
""")
with conn.cursor() as cur:
    with cur.copy("COPY documents (id,title,body,reader_scopes) FROM STDIN") as cp:
        for i, o, s in docs:
            cp.write_row((i, f"Doc {i} title", "x" * 200, s))
    with cur.copy("COPY document_access (document_id,scope) FROM STDIN") as cp:
        for i, o, s in docs:
            for sc in s:
                cp.write_row((i, sc))
    with cur.copy("COPY memberships FROM STDIN") as cp:
        for u, ts in memberships.items():
            for t in ts:
                cp.write_row((u, t))
conn.execute("CREATE INDEX documents_scopes_gin ON documents USING gin (reader_scopes)")
conn.execute("CREATE INDEX document_access_scope ON document_access (scope, document_id)")
# chunks: A copies scopes onto each chunk (+GIN); B chunks only carry document_id
conn.execute("""
CREATE TABLE chunks_a (id int PRIMARY KEY, document_id int NOT NULL, content text, reader_scopes text[] NOT NULL);
INSERT INTO chunks_a SELECT d.id*100+g, d.id, repeat('c',100), d.reader_scopes FROM documents d, generate_series(1,%s) g;
CREATE INDEX chunks_a_doc ON chunks_a (document_id);
CREATE INDEX chunks_a_gin ON chunks_a USING gin (reader_scopes);
CREATE TABLE chunks_b (id int PRIMARY KEY, document_id int NOT NULL REFERENCES documents(id), content text);
INSERT INTO chunks_b SELECT d.id*100+g, d.id, repeat('c',100) FROM documents d, generate_series(1,%s) g;
CREATE INDEX chunks_b_doc ON chunks_b (document_id);
""" % (CHUNKS, CHUNKS))
# design C (contrast only): per-user grants copied onto docs (team tokens expanded into member user tokens)
conn.execute("""
CREATE TABLE docs_c AS
SELECT d.id, (SELECT coalesce(array_agg(DISTINCT x), '{}') FROM (
    SELECT s AS x FROM unnest(d.reader_scopes) s WHERE s NOT LIKE 'team:%%'
    UNION SELECT 'user:'||m.user_id FROM memberships m WHERE 'team:'||m.team_id = ANY(d.reader_scopes)) z) AS reader_scopes
FROM documents d;
CREATE INDEX docs_c_gin ON docs_c USING gin (reader_scopes);
""")
for t in ("documents", "document_access", "memberships", "chunks_a", "chunks_b", "docs_c"):
    conn.execute(f"VACUUM ANALYZE {t}")

QA = "SELECT id FROM documents WHERE reader_scopes && %s::text[] ORDER BY id"
QB = ("SELECT d.id FROM documents d WHERE EXISTS (SELECT 1 FROM document_access a "
      "WHERE a.document_id = d.id AND a.scope = ANY(%s)) ORDER BY d.id")
QA_CNT = "SELECT count(*) FROM documents WHERE reader_scopes && %s::text[]"
QB_CNT = ("SELECT count(*) FROM documents d WHERE EXISTS (SELECT 1 FROM document_access a "
          "WHERE a.document_id = d.id AND a.scope = ANY(%s))")
QA_T = "SELECT id, title FROM documents WHERE reader_scopes && %s::text[] ORDER BY id"
QB_T = ("SELECT d.id, d.title FROM documents d WHERE EXISTS (SELECT 1 FROM document_access a "
        "WHERE a.document_id = d.id AND a.scope = ANY(%s)) ORDER BY d.id")
QCA = "SELECT count(*) FROM chunks_a WHERE reader_scopes && %s::text[]"
QCB = ("SELECT count(*) FROM chunks_b c WHERE EXISTS (SELECT 1 FROM document_access a "
       "WHERE a.document_id = c.document_id AND a.scope = ANY(%s))")
REV_A = "UPDATE documents SET reader_scopes = array_remove(reader_scopes, %s) WHERE id = ANY(%s)"
REV_B = "DELETE FROM document_access WHERE scope = %s AND document_id = ANY(%s)"
REV_CA = "UPDATE chunks_a SET reader_scopes = array_remove(reader_scopes, %s) WHERE document_id = ANY(%s)"


def readable(sql, u):
    return {r[0] for r in q(sql, (tokens(u),))}


# ---------------- sanity ----------------
sanity = {}
users50 = rnd.sample(range(N_USERS), 50)
bad = [u for u in users50 if readable(QA, u) != readable(QB, u)]
sanity["A == B on 50 random users (before revoke)"] = "PASS" if not bad else f"FAIL {bad}"
sanity["avg readable docs per user (50 users)"] = statistics.mean(len(readable(QA, u)) for u in users50)


def oracle(u):  # independent pure-python computation from the generated data
    t = set(tokens(u))
    return {i for i, o, s in docs if t & set(s)}


sanity["A == python oracle on same 50"] = "PASS" if all(readable(QA, u) == oracle(u) for u in users50) else "FAIL"
sanity["user7 direct grants A rows / B rows (expect 500/500)"] = [
    q("SELECT count(*) FROM documents WHERE %s=ANY(reader_scopes)", (tok7,))[0][0],
    q("SELECT count(*) FROM document_access WHERE scope=%s", (tok7,))[0][0]]
before7 = readable(QA, REVOKE_USER)
conn.execute("BEGIN")
ra = conn.execute(REV_A, (tok7, revoke_ids)).rowcount
rb = conn.execute(REV_B, (tok7, revoke_ids)).rowcount
sanity["revoke rowcounts A / B"] = [ra, rb]
sanity["A == B after revoke (50 users + user7)"] = (
    "PASS" if all(readable(QA, u) == readable(QB, u) for u in users50 + [REVOKE_USER]) else "FAIL")
after7 = readable(QA, REVOKE_USER)
# python oracle after revoke: user7 tokens minus nothing; grants removed
docs_after = [(i, [x for x in s if not (x == tok7 and i in set(revoke_ids))]) for i, o, s in docs]
t7 = set(tokens(REVOKE_USER))
exp7 = {i for i, s in docs_after if t7 & set(s)}
sanity["user7 readable after revoke == oracle"] = "PASS" if after7 == exp7 else "FAIL"
sanity["user7 readable before -> after"] = [len(before7), len(after7)]
conn.execute("ROLLBACK")
sanity["after ROLLBACK user7 restored in A and B"] = (
    "PASS" if readable(QA, REVOKE_USER) == before7 == readable(QB, REVOKE_USER) else "FAIL")
out["sanity"] = sanity
print(json.dumps(sanity, indent=1, default=str))
assert not any(str(v).startswith("FAIL") for v in sanity.values()), "SANITY FAILED"


# ---------------- timing helpers ----------------
def stats(xs):
    xs = sorted(xs); n = len(xs)
    p95 = xs[min(n - 1, -(-95 * n // 100) - 1)]  # nearest-rank
    return {"n": n, "median_ms": round(statistics.median(xs), 3), "p95_ms": round(p95, 3),
            "min_ms": round(xs[0], 3), "max_ms": round(xs[-1], 3)}


def timeit(f, n, warm=3):
    for _ in range(warm):
        f()
    xs = []
    for _ in range(n):
        t = time.perf_counter(); f(); xs.append((time.perf_counter() - t) * 1000)
    return stats(xs)


# ---------------- (1) reads ----------------
by_teams = {k: [u for u in range(N_USERS) if len(memberships[u]) == k] for k in (1, 2, 3)}
utypes = {"1 team": by_teams[1][0], "3 teams": by_teams[3][0]}
reads = {}
for label, u in utypes.items():
    tk = tokens(u); n = len(readable(QA, u))
    for name, sa, sb in (("count", QA_CNT, QB_CNT), ("ids", QA, QB), ("ids+title", QA_T, QB_T)):
        reads[f"{label} (u{u}, {n} readable) / {name} / A"] = timeit(lambda: q(sa, (tk,)), 30)
        reads[f"{label} (u{u}, {n} readable) / {name} / B"] = timeit(lambda: q(sb, (tk,)), 30)
out["reads"] = reads
tk = tokens(utypes["3 teams"])
out["chunk_reads_count_3teams"] = {"A": timeit(lambda: q(QCA, (tk,)), 10), "B": timeit(lambda: q(QCB, (tk,)), 10)}


def explain(sql, u):
    return "\n".join(r[0] for r in q("EXPLAIN (ANALYZE, BUFFERS) " + sql, (tokens(u),)))


u = utypes["3 teams"]
open("explain.txt", "w").write(
    f"-- user {u}, tokens {tokens(u)}\n-- A (ids)\n{explain(QA, u)}\n\n-- B (ids)\n{explain(QB, u)}\n\n"
    f"-- A (count)\n{explain(QA_CNT, u)}\n\n-- B (count)\n{explain(QB_CNT, u)}\n\n"
    f"-- A chunks (count)\n{explain(QCA, u)}\n\n-- B chunks (count)\n{explain(QCB, u)}\n")


# ---------------- mutation harness: BEGIN, run, time, ROLLBACK, untimed VACUUM ----------------
def mutate(fn, table, n=7, warm=1):
    xs = []
    for i in range(n + warm):
        conn.execute("BEGIN")
        t = time.perf_counter(); rc = fn(); dt = (time.perf_counter() - t) * 1000
        conn.execute("ROLLBACK")
        conn.execute(f"VACUUM {table}")  # untimed: clears dead tuples the rollback left behind
        if i >= warm:
            xs.append(dt)
    r = stats(xs); r["rows_affected"] = rc
    return r


# ---------------- (2) revoke 500 ----------------
rev = {}
rev["A single UPDATE (500 docs)"] = mutate(lambda: conn.execute(REV_A, (tok7, revoke_ids)).rowcount, "documents")


def a_loop():
    c = 0
    for i in revoke_ids:
        c += conn.execute("UPDATE documents SET reader_scopes=array_remove(reader_scopes,%s) WHERE id=%s", (tok7, i)).rowcount
    return c


rev["A loop of 500 UPDATEs, 1 txn"] = mutate(a_loop, "documents")
rev["B single DELETE (500 rows)"] = mutate(lambda: conn.execute(REV_B, (tok7, revoke_ids)).rowcount, "document_access")


def b_loop():
    c = 0
    for i in revoke_ids:
        c += conn.execute("DELETE FROM document_access WHERE scope=%s AND document_id=%s", (tok7, i)).rowcount
    return c


rev["B loop of 500 DELETEs, 1 txn"] = mutate(b_loop, "document_access")
out["revoke_500"] = rev

# ---------------- (3) team removal ----------------
user_t = by_teams[3][1]; team_t = memberships[user_t][0]


def stat_xact():
    return {r[0]: list(r[1:]) for r in q("SELECT relname, n_tup_ins, n_tup_upd, n_tup_del FROM pg_stat_xact_user_tables "
                                         "WHERE relname IN ('documents','document_access','memberships','docs_c')")}


n_before = len(readable(QA, user_t))
conn.execute("BEGIN")
base = stat_xact()
conn.execute("DELETE FROM memberships WHERE user_id=%s AND team_id=%s", (user_t, team_t))
after = stat_xact()
tk_after = [f"user:{user_t}", "company"] + [f"team:{t}" for t in memberships[user_t] if t != team_t]
na, nb = len(q(QA, (tk_after,))), len(q(QB, (tk_after,)))
conn.execute("ROLLBACK")
team = {"user": user_t, "team": team_t, "readable_before": n_before, "readable_after_A": na, "readable_after_B": nb,
        "A==B after removal": "PASS" if na == nb else "FAIL",
        "tuple_delta [ins,upd,del] per table": {k: [a - b for a, b in zip(after[k], base[k])]
                                               for k in ("memberships", "documents", "document_access")},
        "docs carrying that team token": q("SELECT count(*) FROM documents WHERE %s=ANY(reader_scopes)", (f"team:{team_t}",))[0][0]}
team["A and B: membership DELETE only"] = mutate(
    lambda: conn.execute("DELETE FROM memberships WHERE user_id=%s AND team_id=%s", (user_t, team_t)).rowcount, "memberships")


def c_removal():
    conn.execute("DELETE FROM memberships WHERE user_id=%s AND team_id=%s", (user_t, team_t))
    return conn.execute("""UPDATE docs_c c SET reader_scopes = array_remove(c.reader_scopes, %s)
                           FROM documents d WHERE d.id=c.id AND %s = ANY(d.reader_scopes)""",
                        (f"user:{user_t}", f"team:{team_t}")).rowcount


team["design C (user tokens copied onto docs): membership DELETE + doc UPDATEs"] = mutate(c_removal, "docs_c")
out["team_removal"] = team

# ---------------- (4) chunks revoke ----------------
def sizes():
    return {"chunks_a_total": q("SELECT pg_total_relation_size('chunks_a')")[0][0],
            "chunks_a_heap": q("SELECT pg_relation_size('chunks_a')")[0][0],
            "chunks_a_gin": q("SELECT pg_relation_size('chunks_a_gin')")[0][0]}


ch = {"A chunks: revoke 500 docs = 10,000 rows": mutate(lambda: conn.execute(REV_CA, (tok7, revoke_ids)).rowcount, "chunks_a", n=5)}
s0 = sizes()
conn.execute("BEGIN"); t = time.perf_counter()
rc = conn.execute(REV_CA, (tok7, revoke_ids)).rowcount
commit_ms = (time.perf_counter() - t) * 1000
conn.execute("COMMIT")
s1 = sizes()
dead = q("SELECT n_dead_tup FROM pg_stat_user_tables WHERE relname='chunks_a'")[0][0]
conn.execute("VACUUM chunks_a"); s2 = sizes()
ch["bloat (one committed revoke, no vacuum between)"] = {
    "rows": rc, "update ms": round(commit_ms, 1), "sizes before": s0, "after revoke": s1, "after VACUUM": s2,
    "n_dead_tup after revoke (may lag)": dead}
conn.execute("UPDATE chunks_a SET reader_scopes = reader_scopes || %s::text WHERE document_id = ANY(%s)", (tok7, revoke_ids))  # re-grant
conn.execute("VACUUM ANALYZE chunks_a")
ch["B chunks: revoke 500 docs"] = {"same DELETE as in (2), 0 chunk rows touched": rev["B single DELETE (500 rows)"]}
conn.execute("BEGIN")
conn.execute(REV_CA, (tok7, revoke_ids)); conn.execute(REV_B, (tok7, revoke_ids))
ca = q(QCA, (tokens(REVOKE_USER),))[0][0]; cb = q(QCB, (tokens(REVOKE_USER),))[0][0]
conn.execute("ROLLBACK")
ch["chunk-level sanity: readable chunk count for user7 after revoke, A vs B"] = ["PASS" if ca == cb else "FAIL", ca, cb]
out["chunks"] = ch

out["env"] = {"server": q("SHOW server_version")[0][0], "psycopg": psycopg.__version__,
              "shared_buffers": q("SHOW shared_buffers")[0][0],
              "sizes_bytes": {"documents_total": q("SELECT pg_total_relation_size('documents')")[0][0],
                              "document_access_total": q("SELECT pg_total_relation_size('document_access')")[0][0],
                              "documents_gin_idx": q("SELECT pg_relation_size('documents_scopes_gin')")[0][0],
                              "document_access_scope_idx": q("SELECT pg_relation_size('document_access_scope')")[0][0],
                              "chunks_a_total": q("SELECT pg_total_relation_size('chunks_a')")[0][0],
                              "chunks_b_total": q("SELECT pg_total_relation_size('chunks_b')")[0][0]},
              "avg_scopes_per_doc": sum(len(d[2]) for d in docs) / len(docs),
              "document_access_rows": q("SELECT count(*) FROM document_access")[0][0]}
json.dump(out, open("results.json", "w"), indent=1, default=str)
print(json.dumps(out, indent=1, default=str))
