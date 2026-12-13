"""E-05: version replacement under concurrency.

Run:  .venv/bin/python e05.py sanity      # checker self-test + sequential checks
      .venv/bin/python e05.py run [rounds]

All variants run at READ COMMITTED (Postgres default) except E (SERIALIZABLE).
"""
import json
import random
import statistics
import sys
import threading
import time
from collections import Counter

import psycopg
from psycopg import errors

DSN = "host=localhost port=5451 user=postgres password=postgres dbname=postgres"
KEY = "doc-1"
N_CONC = 20

# ---------------------------------------------------------------- schema

def setup_schema(conn, with_unique_index):
    conn.execute("DROP TABLE IF EXISTS documents, replace_keys")
    conn.execute("""
        CREATE TABLE documents (
            id          bigserial PRIMARY KEY,
            replace_key text        NOT NULL,
            content     text        NOT NULL,
            status      text        NOT NULL CHECK (status IN ('ready','superseded')),
            valid_from  timestamptz NOT NULL,
            valid_to    timestamptz
        )""")
    conn.execute("CREATE INDEX documents_key ON documents(replace_key)")
    # parent row per key, used only by variant C2-parent
    conn.execute("CREATE TABLE replace_keys (replace_key text PRIMARY KEY)")
    if with_unique_index:
        conn.execute("CREATE UNIQUE INDEX one_ready_per_key "
                     "ON documents(replace_key) WHERE status = 'ready'")


def reset_key(conn):
    """Delete all versions of KEY and insert one initial 'ready' version v0."""
    conn.execute("DELETE FROM documents WHERE replace_key = %s", (KEY,))
    conn.execute("INSERT INTO replace_keys VALUES (%s) ON CONFLICT DO NOTHING", (KEY,))
    conn.execute("INSERT INTO documents(replace_key, content, status, valid_from) "
                 "VALUES (%s, 'v0', 'ready', clock_timestamp())", (KEY,))

# ---------------------------------------------------------------- SQL building blocks

def update_then_insert(cur, key, content, ts_expr="clock_timestamp()"):
    """Supersede current version, then insert the new one with valid_from = the
    same timestamp that was written into the old row's valid_to."""
    cur.execute(f"UPDATE documents SET status = 'superseded', valid_to = {ts_expr} "
                f"WHERE replace_key = %s AND status = 'ready' RETURNING valid_to", (key,))
    rows = cur.fetchall()
    if rows:
        ts = max(r[0] for r in rows)
    else:  # nothing to supersede (first version, or lost a race)
        ts = cur.execute(f"SELECT {ts_expr}").fetchone()[0]
    cur.execute("INSERT INTO documents(replace_key, content, status, valid_from) "
                "VALUES (%s, %s, 'ready', %s)", (key, content, ts))

# ---------------------------------------------------------------- variants
# Each variant: fn(conn, key, content). Connections are autocommit=True;
# `with conn.transaction()` issues BEGIN ... COMMIT (ROLLBACK on exception).

def v_A(conn, key, content):                      # two statements, no transaction
    update_then_insert(conn.cursor(), key, content)

def v_B(conn, key, content):                      # one transaction, update-first
    with conn.transaction():
        update_then_insert(conn.cursor(), key, content)

def v_B_insfirst(conn, key, content):             # one transaction, insert-first
    with conn.transaction():
        cur = conn.cursor()
        ts = cur.execute("SELECT clock_timestamp()").fetchone()[0]
        new_id = cur.execute("INSERT INTO documents(replace_key, content, status, valid_from) "
                             "VALUES (%s, %s, 'ready', %s) RETURNING id",
                             (key, content, ts)).fetchone()[0]
        cur.execute("UPDATE documents SET status = 'superseded', valid_to = %s "
                    "WHERE replace_key = %s AND status = 'ready' AND id <> %s",
                    (ts, key, new_id))

def v_C(conn, key, content):                      # one transaction + SELECT ... FOR UPDATE
    with conn.transaction():
        cur = conn.cursor()
        ids = [r[0] for r in cur.execute(
            "SELECT id FROM documents WHERE replace_key = %s AND status = 'ready' FOR UPDATE",
            (key,)).fetchall()]
        if ids:
            ts = max(r[0] for r in cur.execute(
                "UPDATE documents SET status = 'superseded', valid_to = clock_timestamp() "
                "WHERE id = ANY(%s) RETURNING valid_to", (ids,)).fetchall())
        else:
            ts = cur.execute("SELECT clock_timestamp()").fetchone()[0]
        cur.execute("INSERT INTO documents(replace_key, content, status, valid_from) "
                    "VALUES (%s, %s, 'ready', %s)", (key, content, ts))

def v_C2_adv(conn, key, content):                 # advisory xact lock per key
    with conn.transaction():
        cur = conn.cursor()
        cur.execute("SELECT pg_advisory_xact_lock(hashtext(%s))", (key,))
        update_then_insert(cur, key, content)

def v_C2_parent(conn, key, content):              # FOR UPDATE on a per-key parent row
    with conn.transaction():
        cur = conn.cursor()
        cur.execute("SELECT 1 FROM replace_keys WHERE replace_key = %s FOR UPDATE", (key,))
        update_then_insert(cur, key, content)

def v_C2_adv_now(conn, key, content):             # same as C2_adv but now() = txn start
    with conn.transaction():
        cur = conn.cursor()
        cur.execute("SELECT pg_advisory_xact_lock(hashtext(%s))", (key,))
        update_then_insert(cur, key, content, ts_expr="now()")

def v_E_serializable(conn, key, content):         # B-style statements at SERIALIZABLE
    with conn.transaction():
        cur = conn.cursor()
        cur.execute("SET TRANSACTION ISOLATION LEVEL SERIALIZABLE")
        update_then_insert(cur, key, content)

# D variants use v_B on a schema with the partial unique index.

RETRYABLE = (errors.UniqueViolation, errors.SerializationFailure, errors.DeadlockDetected)

def with_retry(fn, max_attempts=200):
    def wrapped(conn, key, content):
        for attempt in range(1, max_attempts + 1):
            try:
                fn(conn, key, content)
                return attempt - 1          # number of retries used
            except RETRYABLE:
                if attempt == max_attempts:
                    raise
                time.sleep(random.uniform(0, 0.002) * min(attempt, 10))
    return wrapped

# name -> (function, unique_index?, retry?)
VARIANTS = {
    "A_no_txn":          (v_A, False, False),
    "B_txn":             (v_B, False, False),
    "B_txn_insert_first":(v_B_insfirst, False, False),
    "C_select_for_update":(v_C, False, False),
    "C2_advisory_lock":  (v_C2_adv, False, False),
    "C2_parent_row_lock":(v_C2_parent, False, False),
    "C2_advisory_now()": (v_C2_adv_now, False, False),
    "D_unique_no_retry": (v_B, True, False),
    "D_unique_retry":    (with_retry(v_B), True, True),
    "E_serializable_retry (bonus)": (with_retry(v_E_serializable), False, True),
}

# ---------------------------------------------------------------- checker

def read_versions(conn, key=KEY):
    return conn.execute("SELECT id, status, valid_from, valid_to FROM documents "
                        "WHERE replace_key = %s ORDER BY valid_from, id", (key,)).fetchall()


def check(rows, successes):
    """rows ordered by (valid_from, id). Returns a dict of problem counts.
    gap      : non-latest version with valid_to <  next.valid_from
    overlap  : non-latest version with valid_to >  next.valid_from, or valid_to NULL
               (open window = +infinity, intersects every later window).
               Because rows are sorted by valid_from, any intersection between two
               windows implies a consecutive-pair overlap, so consecutive checks suffice.
    unclosed : subset of overlap: non-latest version with valid_to NULL
    inverted : valid_to < valid_from (negative-length window)
    lost     : len(rows) != 1 + successes
    """
    ready = sum(1 for r in rows if r[1] == "ready")
    res = dict(ready=ready, multi_current=int(ready > 1), no_current=int(ready == 0),
               gaps=0, overlaps=0, unclosed=0, inverted=0,
               latest_not_ready=0, lost=int(len(rows) != 1 + successes),
               rows=len(rows))
    for i, (_id, status, vf, vt) in enumerate(rows):
        if vt is not None and vt < vf:
            res["inverted"] += 1
        if i + 1 < len(rows):
            nxt_vf = rows[i + 1][2]
            if vt is None:
                res["overlaps"] += 1
                res["unclosed"] += 1
            elif vt < nxt_vf:
                res["gaps"] += 1
            elif vt > nxt_vf:
                res["overlaps"] += 1
        else:
            if status != "ready" or vt is not None:
                res["latest_not_ready"] += 1
    res["ok"] = int(ready == 1 and res["gaps"] == 0 and res["overlaps"] == 0
                    and res["inverted"] == 0 and res["latest_not_ready"] == 0
                    and res["lost"] == 0)
    return res

# ---------------------------------------------------------------- sanity

def checker_selftest(conn):
    """Feed hand-made states through the DB + checker; each must be flagged."""
    setup_schema(conn, with_unique_index=False)
    t = "2026-01-01 00:00:0%s+00"
    cases = {
        # name: (rows (status, valid_from, valid_to), successes, expected flag)
        "good chain": ([("superseded", t % 1, t % 2), ("superseded", t % 2, t % 3),
                        ("ready", t % 3, None)], 2, "ok"),
        "two ready": ([("superseded", t % 1, t % 2), ("ready", t % 2, None),
                       ("ready", t % 3, None)], 2, "multi_current"),
        "gap": ([("superseded", t % 1, t % 2), ("ready", t % 3, None)], 1, "gaps"),
        "overlap": ([("superseded", t % 1, t % 4), ("ready", t % 3, None)], 1, "overlaps"),
        "inverted": ([("superseded", t % 1, t % 3), ("superseded", t % 3, t % 2),
                      ("ready", t % 4, None)], 2, "inverted"),
        "lost upload": ([("superseded", t % 1, t % 2), ("ready", t % 2, None)], 2, "lost"),
        "no current": ([("superseded", t % 1, t % 2), ("superseded", t % 2, t % 3)], 1,
                       "no_current"),
    }
    all_pass = True
    for name, (rows, succ, flag) in cases.items():
        conn.execute("DELETE FROM documents")
        for st, vf, vt in rows:
            conn.execute("INSERT INTO documents(replace_key, content, status, valid_from, valid_to) "
                         "VALUES (%s, 'x', %s, %s, %s)", (KEY, st, vf, vt))
        res = check(read_versions(conn), succ)
        passed = (res["ok"] == 1) if flag == "ok" else (res[flag] > 0 and res["ok"] == 0)
        all_pass &= passed
        print(f"  checker self-test {name:12s}: flag={flag:14s} -> "
              f"{'PASS' if passed else 'FAIL'}  {res}")
    return all_pass


def sequential_sanity(conn):
    all_pass = True
    for name, (fn, uniq, _retry) in VARIANTS.items():
        setup_schema(conn, uniq)
        for n in (1, 5):
            reset_key(conn)
            for i in range(n):
                fn(conn, KEY, f"seq-{i}")
            res = check(read_versions(conn), n)
            all_pass &= bool(res["ok"])
            print(f"  sequential {name:30s} n={n}: {'PASS' if res['ok'] else 'FAIL'} {res}")
    # isolation levels actually in effect
    lvl = conn.execute("SHOW transaction_isolation").fetchone()[0]
    with conn.transaction():
        conn.execute("SET TRANSACTION ISOLATION LEVEL SERIALIZABLE")
        lvl_e = conn.execute("SHOW transaction_isolation").fetchone()[0]
    print(f"  default isolation: {lvl}; variant E isolation: {lvl_e}")
    return all_pass

# ---------------------------------------------------------------- concurrent run

def run_round(conns, fn, round_no):
    barrier = threading.Barrier(N_CONC + 1)
    out = [None] * N_CONC

    def worker(i):
        barrier.wait()
        t0 = time.perf_counter()
        try:
            retries = fn(conns[i], KEY, f"r{round_no}-w{i}") or 0
            out[i] = ("ok", time.perf_counter() - t0, retries, None)
        except psycopg.Error as e:
            out[i] = ("err", time.perf_counter() - t0, 0,
                      f"{e.sqlstate} {type(e).__name__}")

    threads = [threading.Thread(target=worker, args=(i,)) for i in range(N_CONC)]
    for t in threads:
        t.start()
    barrier.wait()
    t0 = time.perf_counter()
    for t in threads:
        t.join()
    return out, time.perf_counter() - t0


def pct(xs, p):
    xs = sorted(xs)
    k = max(0, min(len(xs) - 1, int(round(p / 100 * len(xs) + 0.5)) - 1))
    return xs[k]


def run_variant(name, rounds, warmup=3):
    fn, uniq, _retry = VARIANTS[name]
    admin = psycopg.connect(DSN, autocommit=True)
    setup_schema(admin, uniq)
    conns = [psycopg.connect(DSN, autocommit=True) for _ in range(N_CONC)]
    agg = Counter()
    errs = Counter()
    lat, round_times, retries = [], [], 0
    bad_rounds = Counter()
    for r in range(warmup + rounds):
        reset_key(admin)
        out, rt = run_round(conns, fn, r)
        if r < warmup:
            continue
        succ = sum(1 for o in out if o[0] == "ok")
        res = check(read_versions(admin), succ)
        for k in ("gaps", "overlaps", "unclosed", "inverted", "latest_not_ready", "lost",
                  "multi_current", "no_current"):
            if res[k]:
                bad_rounds[k] += 1
            agg[k] += res[k]
        agg["extra_ready"] += max(0, res["ready"] - 1)
        agg["max_ready"] = max(agg["max_ready"], res["ready"])
        agg["ok_rounds"] += res["ok"]
        agg["successes"] += succ
        for o in out:
            lat.append(o[1])
            retries += o[2]
            if o[0] == "err":
                errs[o[3]] += 1
        round_times.append(rt)
    # uncontended baseline: 100 sequential replacements on one connection
    reset_key(admin)
    seq = []
    for i in range(100):
        t0 = time.perf_counter()
        fn(conns[0], KEY, f"seq-{i}")
        seq.append(time.perf_counter() - t0)
    seq_ok = check(read_versions(admin), 100)["ok"]
    for c in conns:
        c.close()
    admin.close()
    return dict(variant=name, rounds=rounds, agg=dict(agg), bad_rounds=dict(bad_rounds),
                errors=dict(errs), retries=retries,
                lat_med_ms=statistics.median(lat) * 1000, lat_p95_ms=pct(lat, 95) * 1000,
                lat_max_ms=max(lat) * 1000,
                round_med_ms=statistics.median(round_times) * 1000,
                round_p95_ms=pct(round_times, 95) * 1000,
                seq_med_ms=statistics.median(seq) * 1000, seq_p95_ms=pct(seq, 95) * 1000,
                seq_check_ok=seq_ok)


def main():
    mode = sys.argv[1] if len(sys.argv) > 1 else "sanity"
    if mode == "sanity":
        with psycopg.connect(DSN, autocommit=True) as conn:
            ok1 = checker_selftest(conn)
            ok2 = sequential_sanity(conn)
        print("SANITY", "PASS" if ok1 and ok2 else "FAIL")
    elif mode == "run":
        rounds = int(sys.argv[2]) if len(sys.argv) > 2 else 50
        only = sys.argv[3:] or list(VARIANTS)
        results = []
        for name in only:
            res = run_variant(name, rounds)
            results.append(res)
            print(json.dumps(res), flush=True)
        with open(f"results_{rounds}.json", "w") as f:
            json.dump(results, f, indent=1)


if __name__ == "__main__":
    main()
