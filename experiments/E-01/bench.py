"""E-01: document body storage. A = one row per doc (body text). B = one row per line.

Usage: python bench.py <lines_per_doc> [docs=200]
Writes results/<size>.json. Tables are dropped at the end of a run.
"""
import json, os, random, statistics, sys, time
import psycopg

DSN = "host=localhost port=5411 user=postgres password=postgres dbname=postgres"
LINES = int(sys.argv[1])
DOCS = int(sys.argv[2]) if len(sys.argv) > 2 else 200
HERE = os.path.dirname(os.path.abspath(__file__))
DATA = os.path.join(HERE, "data"); os.makedirs(DATA, exist_ok=True)
os.makedirs(os.path.join(HERE, "results"), exist_ok=True)
A, B, D = f"a_{LINES}", f"b_{LINES}", f"d_{LINES}"   # A docs table, B lines table, B docs table
RARE, COMMON = "zephyrq", "invoice"                  # planted on ~0.1% / ~5% of lines
P = {RARE: 0.001, COMMON: 0.05}
USER_OWNER = 0                                       # test user may read docs with owner = 0 (id even -> half)
SMALL = LINES <= 5000
GREP_REPS = 10 if SMALL else 5
READ_REPS = 30

VOCAB = ("report budget meeting quarter policy access review memory design server client cache index query "
         "update status release customer product market planning travel hiring contract legal security backup "
         "deploy monitor latency storage network schema record owner admin team project roadmap summary notes "
         "action risk issue ticket support billing payment refund order shipping vendor audit compliance training "
         "onboarding handbook finance revenue cost forecast target metric dashboard alert incident postmortem").split()
assert not any(RARE in w or COMMON in w for w in VOCAB)


def make_pool(rng, n=50000):
    return [" ".join(rng.choice(VOCAB) for _ in range(rng.randint(6, 12))) for _ in range(n)]


def gen_doc(doc_id, pool):
    rng = random.Random(LINES * 100003 + doc_id)
    out = []
    for _ in range(LINES):
        line = pool[rng.randrange(len(pool))] + f" ref{rng.randrange(10**6)}"
        for w, p in P.items():
            if rng.random() < p:   # plant with random case so ILIKE (not LIKE) is really needed
                line += " " + rng.choice([w, w.upper(), w.capitalize()])
        out.append(line)
    return out


def write_files():
    pool = make_pool(random.Random(42))
    with open(f"{DATA}/a.tsv", "w", newline="\n") as fa, open(f"{DATA}/b.tsv", "w", newline="\n") as fb, \
         open(f"{DATA}/d.tsv", "w", newline="\n") as fd:
        for i in range(1, DOCS + 1):
            lines = gen_doc(i, pool)
            fd.write(f"{i}\t{i % 2}\n")
            fa.write(f"{i}\t{i % 2}\t" + "\\n".join(lines) + "\n")   # COPY text format: \n escaped
            fb.writelines(f"{i}\t{n}\t{t}\n" for n, t in enumerate(lines, 1))


def copy_file(cur, sql, path):
    with cur.copy(sql) as cp, open(path, "rb") as f:
        while chunk := f.read(1 << 20):
            cp.write(chunk)


def timed(fn):
    t = time.perf_counter(); r = fn(); return time.perf_counter() - t, r


def stats(xs):
    xs = sorted(xs); p95 = xs[min(len(xs) - 1, -(-95 * len(xs) // 100) - 1)]  # nearest rank
    return {"median_ms": statistics.median(xs) * 1000, "p95_ms": p95 * 1000, "n": len(xs), "min_ms": xs[0] * 1000}


def bench(fn, reps, warm=1):
    """Run fn warm+reps times, return (stats, last_result)."""
    for _ in range(warm): fn()
    ts, r = [], None
    for _ in range(reps):
        t, r = timed(fn); ts.append(t)
    return stats(ts), r


def sizes(cur, rel):
    cur.execute("select pg_table_size(%s::regclass), pg_indexes_size(%s::regclass), pg_total_relation_size(%s::regclass)", (rel,) * 3)
    t, i, tot = cur.fetchone(); return {"table_bytes": t, "indexes_bytes": i, "total_bytes": tot}


def index_size(cur, name):
    cur.execute("select pg_relation_size(%s::regclass)", (name,)); return cur.fetchone()[0]


# ---- queries --------------------------------------------------------------------------------
def a_read_sql(cur, doc, lo=100, hi=150):
    cur.execute("select (string_to_array(body, E'\\n'))[%s:%s] from " + A + " where id=%s", (lo, hi, doc))
    return cur.fetchone()[0] or []

def a_read_py(cur, doc, lo=100, hi=150):
    cur.execute(f"select body from {A} where id=%s", (doc,))
    return cur.fetchone()[0].split("\n")[lo - 1:hi]

def b_read(cur, doc, lo=100, hi=150):
    cur.execute(f"select line_no, text from {B} where document_id=%s and line_no between %s and %s order by line_no", (doc, lo, hi))
    return cur.fetchall()

A_SQL = ("select a.id, t.n from " + A + " a cross join lateral unnest(string_to_array(a.body, E'\\n')) "
         "with ordinality as t(line, n) where a.owner=%s and t.line ilike %s")
A_PRE = ("select a.id, t.n from " + A + " a cross join lateral unnest(string_to_array(a.body, E'\\n')) "
         "with ordinality as t(line, n) where a.owner=%s and a.body ilike %s and t.line ilike %s")
B_SQL = (f"select l.document_id, l.line_no from {B} l join {D} d on d.id=l.document_id "
         "where d.owner=%s and l.text ilike %s")

def a_grep_sql(cur, w):
    cur.execute(A_SQL, (USER_OWNER, f"%{w}%")); return set(cur.fetchall())

def a_grep_pre(cur, w):
    cur.execute(A_PRE, (USER_OWNER, f"%{w}%", f"%{w}%")); return set(cur.fetchall())

def a_grep_py(cur, w):
    cur.execute(f"select id, body from {A} where owner=%s", (USER_OWNER,))
    w = w.lower(); hits = set()
    for doc, body in cur.fetchall():
        for n, line in enumerate(body.split("\n"), 1):
            if w in line.lower(): hits.add((doc, n))
    return hits

def b_grep(cur, w):
    cur.execute(B_SQL, (USER_OWNER, f"%{w}%")); return set(cur.fetchall())

def plan_uses(cur, sql, args, needle):
    cur.execute("explain " + sql, args); txt = "\n".join(r[0] for r in cur.fetchall()); return needle in txt


def main():
    res = {"lines_per_doc": LINES, "docs": DOCS, "greps": {}, "reads": {}, "sanity": {}}
    t0 = time.time(); write_files(); res["gen_seconds"] = time.time() - t0
    res["file_bytes"] = {k: os.path.getsize(f"{DATA}/{k}.tsv") for k in "abd"}
    print(f"[{LINES}] generated in {res['gen_seconds']:.0f}s", res["file_bytes"], flush=True)

    with psycopg.connect(DSN, autocommit=True) as con, con.cursor() as cur:
        cur.execute("create extension if not exists pg_trgm")
        for t in (A, B, D): cur.execute(f"drop table if exists {t}")
        cur.execute(f"create table {A}(id int primary key, owner int not null, body text not null)")
        cur.execute(f"create table {D}(id int primary key, owner int not null)")
        cur.execute(f"create table {B}(document_id int not null, line_no int not null, text text not null, primary key(document_id, line_no))")

        # (3) ingest: COPY from prepared file (generation excluded), single run
        res["ingest_s"] = {}
        res["ingest_s"]["A"] = timed(lambda: copy_file(cur, f"copy {A} from stdin", f"{DATA}/a.tsv"))[0]
        copy_file(cur, f"copy {D} from stdin", f"{DATA}/d.tsv")
        res["ingest_s"]["B"] = timed(lambda: copy_file(cur, f"copy {B} from stdin", f"{DATA}/b.tsv"))[0]
        print(f"[{LINES}] ingest", res["ingest_s"], flush=True)
        for t in (A, B, D): cur.execute(f"vacuum analyze {t}")
        cur.execute(f"select count(*) from {A}"); assert cur.fetchone()[0] == DOCS
        cur.execute(f"select count(*) from {B}"); res["b_rows"] = cur.fetchone()[0]; assert res["b_rows"] == DOCS * LINES
        res["storage"] = {"A": sizes(cur, A), "B_no_trgm": sizes(cur, B)}

        # (1) read lines 100-150 (all docs picked at random; size 50 -> empty result by construction)
        rng = random.Random(7); docs = [rng.randint(1, DOCS) for _ in range(READ_REPS + 1)]
        for name, fn in (("A_sql_slice", a_read_sql), ("A_fetch_py", a_read_py), ("B_range", b_read)):
            it = iter(docs * 2)
            s, r = bench(lambda: fn(cur, next(it)), READ_REPS)
            res["reads"][name] = s
        sane = True
        for d in docs[:10]:
            a1, a2 = a_read_sql(cur, d), a_read_py(cur, d)
            b = b_read(cur, d)
            ok = a1 == a2 == [t for _, t in b] and [n for n, _ in b] == list(range(100, 100 + len(b)))
            ok &= len(b) == max(0, min(151, LINES + 1) - 100)
            sane &= ok
        res["sanity"]["read_equal"] = sane; res["reads"]["rows_returned"] = len(b)
        print(f"[{LINES}] reads", {k: v for k, v in res["reads"].items() if k != 'rows_returned'}, "sanity", sane, flush=True)

        # (2) grep. B without trigram first.
        words = {"rare": RARE, "common": COMMON}
        hits = {}
        def run_grep(label, wname, w, fn):
            s, r = bench(lambda: fn(cur, w), GREP_REPS)
            res["greps"].setdefault(wname, {})[label] = s; hits.setdefault(wname, {})[label] = r
            print(f"[{LINES}] grep {wname} {label}: median {s['median_ms']:.0f} ms p95 {s['p95_ms']:.0f} hits {len(r)}", flush=True)
        for wn, w in words.items(): run_grep("B_no_trgm", wn, w, b_grep)

        # trigram on B text
        t = timed(lambda: cur.execute(f"create index {B}_trgm on {B} using gin (text gin_trgm_ops)"))[0]
        cur.execute(f"vacuum analyze {B}")
        res["b_trgm_build_s"] = t; res["storage"]["B_trgm_index_bytes"] = index_size(cur, f"{B}_trgm")
        res["storage"]["B_with_trgm"] = sizes(cur, B)
        print(f"[{LINES}] B trgm built {t:.0f}s size {res['storage']['B_trgm_index_bytes']/2**20:.0f} MiB", flush=True)
        res["b_plan_uses_trgm"] = {wn: plan_uses(cur, B_SQL, (USER_OWNER, f"%{w}%"), f"{B}_trgm") for wn, w in words.items()}
        for wn, w in words.items(): run_grep("B_trgm", wn, w, b_grep)

        # A variants (SQL split, Python scan, and body-trigram prefilter)
        for wn, w in words.items():
            run_grep("A_sql_split", wn, w, a_grep_sql)
            run_grep("A_fetch_python", wn, w, a_grep_py)
        try:
            t = timed(lambda: cur.execute(f"create index {A}_trgm on {A} using gin (body gin_trgm_ops)"))[0]
            res["a_body_trgm_build_s"] = t; res["storage"]["A_body_trgm_index_bytes"] = index_size(cur, f"{A}_trgm")
            cur.execute(f"vacuum analyze {A}")
            print(f"[{LINES}] A body trgm built {t:.0f}s size {res['storage']['A_body_trgm_index_bytes']/2**20:.0f} MiB", flush=True)
            res["a_plan_uses_trgm"] = {wn: plan_uses(cur, A_PRE, (USER_OWNER, f"%{w}%", f"%{w}%"), f"{A}_trgm") for wn, w in words.items()}
            for wn, w in words.items(): run_grep("A_sql_body_trgm_prefilter", wn, w, a_grep_pre)
        except Exception as e:
            res["a_body_trgm_error"] = repr(e); print("A body trgm failed", e, flush=True)

        # sanity: all variants return identical (doc, line) sets, and counts are near the planted fraction
        readable_lines = (DOCS // 2) * LINES
        for wn in words:
            sets = hits[wn]; ref = sets["B_no_trgm"]
            res["sanity"][wn] = {"hits": len(ref), "expected_approx": round(readable_lines * P[words[wn]]),
                                 "all_equal": all(s == ref for s in sets.values()), "variants": sorted(sets)}
        print(f"[{LINES}] sanity", res["sanity"], flush=True)

        for t in (A, B, D): cur.execute(f"drop table {t}")
    for k in "abd": os.remove(f"{DATA}/{k}.tsv")
    json.dump(res, open(f"{HERE}/results/{LINES}.json", "w"), indent=1)


main()
