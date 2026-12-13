"""EXPLAIN (ANALYZE, BUFFERS) for one representative query per variant x search type x readable fraction.
Saves the raw plans to results/explain.txt and a machine summary to results/explain_summary.json:
indexes used, any Seq Scan, total 'Rows Removed by Filter' / 'Rows Removed by Join Filter', execution time."""
import json, os, re
import psycopg
from pgvector.psycopg import register_vector
from common import *
from variants import *
from bench_pg import keyword_queries


def summarise(plan_lines):
    txt = "\n".join(plan_lines)
    idx = sorted(set(re.findall(r"(?:Index Scan|Index Only Scan|Bitmap Index Scan)(?: Backward)? (?:using|on) (\w+)", txt)))
    seq = sorted(set(re.findall(r"Seq Scan on (\w+)", txt)))
    # EXPLAIN prints per-loop averages: multiply by the loops of the node the line belongs to
    removed, loops = 0, 1
    for l in plan_lines:
        m = re.search(r"actual time=\S+ rows=\d+ loops=(\d+)", l)
        if m: loops = int(m.group(1))
        m = re.search(r"Rows Removed by (?:Join )?Filter: (\d+)", l)
        if m: removed += int(m.group(1)) * loops
    recheck = sum(int(x) for x in re.findall(r"Rows Removed by Index Recheck: (\d+)", txt))
    ex = re.search(r"Execution Time: ([\d.]+)", txt)
    pl = re.search(r"Planning Time: ([\d.]+)", txt)
    top = plan_lines[0].strip()
    h = re.search(r"Index Scan using chunks_hnsw.*?actual time=[\d.]+\.\.[\d.]+ rows=(\d+) loops=(\d+)", txt)
    lim = re.search(r"actual time=[\d.]+\.\.[\d.]+ rows=(\d+)", plan_lines[0])
    return {"indexes": idx, "seq_scans": seq, "rows_removed_by_filter": removed, "rows_removed_by_recheck": recheck,
            "execution_ms": float(ex.group(1)) if ex else None, "planning_ms": float(pl.group(1)) if pl else None,
            "hnsw_used": "chunks_hnsw" in idx, "hnsw_rows_out": int(h.group(1)) * int(h.group(2)) if h else None,
            "rows_returned": int(lim.group(1)) if lim else None, "top_node": top}


def main():
    meta, word_idx, _ = load()
    kq = keyword_queries(word_idx, meta["words"], 220)
    word = next(q for q in kq if q[0].startswith("mid"))  # a mid-frequency word
    vec = query_vectors(1, seed=5)[0]
    summ, raw = [], []
    with psycopg.connect(PG_DSN, autocommit=True) as conn:
        register_vector(conn)
        conn.execute("SET plan_cache_mode = force_custom_plan")
        cur = conn.cursor()
        for kind in ("keyword", "vector"):
            for frac, uid in TEST_USERS.items():
                for v in VARIANTS:
                    p = {"uid": uid, "q": word[1], "v": vec}
                    if v == "V3":
                        p["ids"] = cur.execute(V3_STEP1, {"uid": uid}).fetchone()[0]
                    if v in ("V1p", "V2p"):
                        p["toks"], p["names"] = cur.execute(ME_STEP1, {"uid": uid}).fetchone()
                    sql = statement(v, kind)
                    lines = [re.sub(r"'\[[-0-9.e,]+\]'::vector", "'[<384 floats>]'::vector", r[0])
                             for r in cur.execute("EXPLAIN (ANALYZE, BUFFERS) " + sql, p).fetchall()]
                    s = summarise(lines); s.update(kind=kind, fraction=frac, variant=v)
                    summ.append(s)
                    raw.append(f"===== {kind} | {frac} readable (user {uid}) | {v} | query={'word ' + word[1] if kind == 'keyword' else 'vector seed 5'}\n" + "\n".join(lines))
                    print(kind, frac, v, s["indexes"], s["seq_scans"], s["rows_removed_by_filter"], s["hnsw_rows_out"], s["rows_returned"], s["execution_ms"], flush=True)
        # V3 step 1 plan, once per fraction
        for frac, uid in TEST_USERS.items():
            lines = [r[0] for r in cur.execute("EXPLAIN (ANALYZE, BUFFERS) " + V3_STEP1, {"uid": uid}).fetchall()]
            s = summarise(lines); s.update(kind="v3_step1", fraction=frac, variant="V3")
            summ.append(s); raw.append(f"===== V3 step 1 | {frac} (user {uid})\n" + "\n".join(lines))
    open(os.path.join(RESULTS, "explain.txt"), "w").write("\n\n".join(raw))
    json.dump(summ, open(os.path.join(RESULTS, "explain_summary.json"), "w"), indent=1)


if __name__ == "__main__":
    main()
