"""Part 2: Neo4j vs Postgres V2.
  sanity  : G1 and G2 vs the pure-Python reference for the same 54 users as the Postgres sanity check
  g1      : list readable documents (ids returned to the client)
  g2      : point check, can user X read document Y
  g3      : changes (a) team loses access to 500 docs (b) user leaves a team (c) move a manager + subtree,
            with a permission check after the move in both databases
  g4      : hierarchy chain (upward) and subtree (downward) on the 1,000-node trees, depth 3/6/10/20, narrow/wide
Run: python bench_graph.py sanity g1 g2 g3 g4   -> results/graph_<part>.json
Only one benchmark runs at a time; the other database container is idle (not stopped) during these runs."""
import json, os, random, sys, time
import numpy as np, psycopg
from neo4j import GraphDatabase
from common import *
from variants import PREFIX, CHAIN_ONLY

WARM, TIMED = 20, 200

# ------------------------------------------------------------------ the queries
CY_G1 = """MATCH (u:User {id: $uid})
WITH u, [(u)-[:REPORTS_TO*0..]->(m:User) | m] AS chain
MATCH (u)-[:MEMBER_OF|EMPLOYED_BY*0..1]->(s)<-[:READABLE_BY]-(d:Document)
WITH DISTINCT d, chain
WHERE NOT EXISTS { MATCH (d)-[:BLOCKED_FOR]->(b:User) WHERE b IN chain }
RETURN d.id AS id"""

# Same query, but the ids come back as ONE list in one record. The Python driver spends ~0.1 ms per record,
# so for 10,000 rows the row-per-id form is dominated by client-side record decoding, not by Neo4j.
CY_G1_LIST = CY_G1.replace("RETURN d.id AS id", "RETURN collect(d.id) AS ids")

CY_G2 = """MATCH (u:User {id: $uid}), (d:Document {id: $did})
RETURN EXISTS { MATCH (u)-[:MEMBER_OF|EMPLOYED_BY*0..1]->(s)<-[:READABLE_BY]-(d) }
   AND NOT EXISTS { MATCH (u)-[:REPORTS_TO*0..]->(:User)<-[:BLOCKED_FOR]-(d) } AS ok"""

PG_G1 = PREFIX + """SELECT d.id FROM documents d
WHERE d.reader_scopes && (SELECT toks FROM me)
  AND NOT (d.blocked && (SELECT names FROM me))"""

PG_G2 = PREFIX + """SELECT EXISTS (SELECT 1 FROM documents d
  WHERE d.id = %(did)s AND d.reader_scopes && (SELECT toks FROM me)
    AND NOT (d.blocked && (SELECT names FROM me)))"""

# G3
PG_G3A = {
    "V2 documents.reader_scopes (array_remove)": ("UPDATE documents SET reader_scopes = array_remove(reader_scopes, %(tok)s) WHERE id = ANY(%(ids)s)",
                                                  "UPDATE documents SET reader_scopes = array_append(reader_scopes, %(tok)s::text) WHERE id = ANY(%(ids)s)"),
    "V4 document_access (DELETE)": ("DELETE FROM document_access WHERE scope = %(tok)s AND document_id = ANY(%(ids)s)",
                                    "INSERT INTO document_access SELECT unnest(%(ids)s::int[]), %(tok)s"),
    "V1 chunks.reader_scopes copied (10,000 chunk rows) + documents": (
        "UPDATE documents SET reader_scopes = array_remove(reader_scopes, %(tok)s) WHERE id = ANY(%(ids)s);"
        "UPDATE chunks SET reader_scopes = array_remove(reader_scopes, %(tok)s) WHERE document_id = ANY(%(ids)s)",
        "UPDATE documents SET reader_scopes = array_append(reader_scopes, %(tok)s::text) WHERE id = ANY(%(ids)s);"
        "UPDATE chunks SET reader_scopes = array_append(reader_scopes, %(tok)s::text) WHERE document_id = ANY(%(ids)s)"),
}
CY_G3A = ("MATCH (d:Document)-[r:READABLE_BY]->(:Team {id: $team}) WHERE d.id IN $ids DELETE r",
          "MATCH (t:Team {id: $team}) UNWIND $ids AS i MATCH (d:Document {id: i}) CREATE (d)-[:READABLE_BY]->(t)")
PG_G3B = ("DELETE FROM memberships WHERE user_id = %(uid)s AND team_id = %(team)s", "INSERT INTO memberships VALUES (%(uid)s, %(team)s)")
CY_G3B = ("MATCH (:User {id: $uid})-[r:MEMBER_OF]->(:Team {id: $team}) DELETE r",
          "MATCH (u:User {id: $uid}), (t:Team {id: $team}) CREATE (u)-[:MEMBER_OF]->(t)")
PG_G3C = "UPDATE users SET manager_id = %(new)s WHERE id = %(mid)s"
CY_G3C = """MATCH (m:User {id: $mid})-[r:REPORTS_TO]->() DELETE r
WITH DISTINCT m MATCH (n:User {id: $new}) CREATE (m)-[:REPORTS_TO]->(n)"""

# G4
PG_G4_UP = """WITH RECURSIVE chain AS (
  SELECT id, manager_id, name FROM h_users WHERE id = %(uid)s
  UNION ALL
  SELECT u.id, u.manager_id, u.name FROM h_users u JOIN chain c ON u.id = c.manager_id
)
SELECT array_agg(name) FROM chain"""
PG_G4_DOWN = """WITH RECURSIVE sub AS (
  SELECT id FROM h_users WHERE id = %(uid)s
  UNION ALL
  SELECT u.id FROM h_users u JOIN sub s ON u.manager_id = s.id
)
SELECT count(*) FROM sub"""
CY_G4_UP = "MATCH (u:HUser {id: $uid})-[:REPORTS_TO*0..]->(m:HUser) RETURN collect(m.name) AS names"
CY_G4_DOWN = "MATCH (r:HUser {id: $uid})<-[:REPORTS_TO*0..]-(x:HUser) RETURN count(x) AS n"


def timeit(fn, warm=WARM, timed=TIMED, args=None):
    lat = []
    for i in range(warm + timed):
        a = args[i % len(args)] if args else None
        t = time.perf_counter(); fn(a); el = (time.perf_counter() - t) * 1000
        if i >= warm: lat.append(el)
    return {"n": len(lat), "median": pct(lat, 50), "p95": pct(lat, 95), "lat": lat}


def neo_ids(s, q, **p):
    return [r[0] for r in s.run(q, **p).values()]


def save(name, obj):
    json.dump(obj, open(os.path.join(RESULTS, f"graph_{name}.json"), "w"), indent=1)


def main(parts):
    meta, _, _ = load()
    su = json.load(open(os.path.join(RESULTS, "sanity_users.json")))
    users = su["random"] + su["blocked_branch"] + list(TEST_USERS.values())
    drv = GraphDatabase.driver(NEO_URI, auth=NEO_AUTH, notifications_min_severity="OFF")
    conn = psycopg.connect(PG_DSN, autocommit=True)
    conn.execute("SET plan_cache_mode = force_custom_plan")
    cur = conn.cursor()
    s = drv.session()
    rnd = random.Random(77)

    if "sanity" in parts:
        res = {"g1_mismatch": [], "g2_mismatch": [], "g2_checked": 0}
        for u in users:
            ref = readable_docs(meta, u)
            if set(neo_ids(s, CY_G1, uid=u)) != ref:
                res["g1_mismatch"].append(u)
            if {r[0] for r in cur.execute(PG_G1, {"uid": u}).fetchall()} != ref:
                res["g1_mismatch"].append(("pg", u))
            # 40 docs per user: 20 readable, 20 not (preferring ones lost to blocking)
            blocked_lost = [d for d in range(N_DOCS) if meta["doc_scopes"][d] & tokens(meta, u) and d not in ref]
            other = [d for d in range(N_DOCS) if d not in ref]
            sample = rnd.sample(sorted(ref), min(20, len(ref))) + blocked_lost[:10] + rnd.sample(other, min(len(other), 20 - min(10, len(blocked_lost))))
            for d in sample:
                ok = s.run(CY_G2, uid=u, did=d).single()[0]
                pg = cur.execute(PG_G2, {"uid": u, "did": d}).fetchone()[0]
                res["g2_checked"] += 1
                if ok != (d in ref) or pg != (d in ref):
                    res["g2_mismatch"].append((u, d, ok, pg, d in ref))
        res["pass"] = not res["g1_mismatch"] and not res["g2_mismatch"]
        print("graph sanity", "PASS" if res["pass"] else "FAIL", res["g1_mismatch"][:5], res["g2_mismatch"][:5], res["g2_checked"], flush=True)
        save("sanity", res)

    if "g1" in parts:
        res = {}
        bb = su["blocked_branch"][0]
        for label, u in list(TEST_USERS.items()) + [("typical (blocked branch)", bb)]:
            n = len(readable_docs(meta, u))
            r_neo = timeit(lambda _: neo_ids(s, CY_G1, uid=u))
            r_neo_list = timeit(lambda _: s.run(CY_G1_LIST, uid=u).single()[0])
            srv = []
            for _ in range(20):
                sm = s.run(CY_G1_LIST, uid=u).consume(); srv.append(sm.result_available_after + sm.result_consumed_after)
            r_pg = timeit(lambda _: cur.execute(PG_G1, {"uid": u}, prepare=True).fetchall())
            res[label] = {"user": u, "readable_docs": n, "neo4j_rows": r_neo, "neo4j_list": r_neo_list,
                          "neo4j_list_server_ms_median_of_20": pct(srv, 50), "postgres_v2": r_pg}
            print("G1", label, n, "neo rows %.2f/%.2f list %.2f/%.2f (server %s) pg %.2f/%.2f" % (r_neo["median"], r_neo["p95"],
                  r_neo_list["median"], r_neo_list["p95"], pct(srv, 50), r_pg["median"], r_pg["p95"]), flush=True)
        save("g1", res)

    if "g2" in parts:
        pairs = [(rnd.choice(users), rnd.randrange(N_DOCS)) for _ in range(WARM + TIMED)]
        r_neo = timeit(lambda a: s.run(CY_G2, uid=a[0], did=a[1]).single()[0], args=pairs)
        r_pg = timeit(lambda a: cur.execute(PG_G2, {"uid": a[0], "did": a[1]}, prepare=True).fetchone()[0], args=pairs)
        print("G2 neo %.2f/%.2f pg %.2f/%.2f" % (r_neo["median"], r_neo["p95"], r_pg["median"], r_pg["p95"]), flush=True)
        save("g2", {"neo4j": r_neo, "postgres_v2": r_pg, "pairs": "200 random (user from the 54 sanity users, random doc)"})

    if "g3" in parts:
        REP = 20
        res = {"repeats": REP, "warmup": 2, "note": "each repeat = timed change incl. commit, then an untimed restore"}
        team = T10
        ids = sorted(d for d in range(N_DOCS) if f"t:{team}" in meta["doc_scopes"][d])[:500]
        tok = f"t:{team}"
        # (a)
        for name, (do, undo) in PG_G3A.items():
            lat = []
            reps = 5 if name.startswith("V1") else REP   # V1 rewrites 10,000 chunk rows incl. HNSW/GIN inserts: fewer repeats
            for i in range(reps + 2):
                t = time.perf_counter()
                with conn.transaction():
                    n = 0
                    for stmt in do.split(";"):
                        n += cur.execute(stmt, {"tok": tok, "ids": ids}).rowcount
                el = (time.perf_counter() - t) * 1000
                with conn.transaction():
                    for stmt in undo.split(";"):
                        cur.execute(stmt, {"tok": tok, "ids": ids})
                if i >= 2: lat.append(el)
            res[f"a: pg {name}"] = {"rows": n, "median": pct(lat, 50), "p95": pct(lat, 95), "n": len(lat), "lat": lat}
            print("G3a", name, n, round(pct(lat, 50), 2), flush=True)
            conn.execute("VACUUM ANALYZE documents"); conn.execute("VACUUM ANALYZE document_access"); conn.execute("VACUUM ANALYZE chunks")
        lat = []
        for i in range(REP + 2):
            t = time.perf_counter()
            summ = s.run(CY_G3A[0], team=team, ids=ids).consume()
            el = (time.perf_counter() - t) * 1000
            s.run(CY_G3A[1], team=team, ids=ids).consume()
            if i >= 2: lat.append(el)
        res["a: neo4j delete 500 READABLE_BY"] = {"rels_deleted": summ.counters.relationships_deleted, "median": pct(lat, 50), "p95": pct(lat, 95), "n": len(lat), "lat": lat}
        print("G3a neo", summ.counters.relationships_deleted, round(pct(lat, 50), 2), flush=True)
        # check restore left U10 unchanged
        assert set(neo_ids(s, CY_G1, uid=U10)) == readable_docs(meta, U10)
        assert {r[0] for r in cur.execute(PG_G1, {"uid": U10}).fetchall()} == readable_docs(meta, U10)
        # (b) remove one user from a team
        ub = su["random"][0]; tb = meta["teams"][ub][0]
        for label, (do, undo), runner in (("pg DELETE memberships", PG_G3B, "pg"), ("neo4j delete MEMBER_OF", CY_G3B, "neo")):
            lat = []
            for i in range(REP + 2):
                t = time.perf_counter()
                if runner == "pg": cur.execute(do, {"uid": ub, "team": tb})
                else: s.run(do, uid=ub, team=tb).consume()
                el = (time.perf_counter() - t) * 1000
                if runner == "pg": cur.execute(undo, {"uid": ub, "team": tb})
                else: s.run(undo, uid=ub, team=tb).consume()
                if i >= 2: lat.append(el)
            res[f"b: {label}"] = {"user": ub, "team": tb, "median": pct(lat, 50), "p95": pct(lat, 95), "n": len(lat), "lat": lat}
            print("G3b", label, round(pct(lat, 50), 2), flush=True)
        # (c) move a manager with their subtree. Pick X in a blocked branch whose lost doc is blocked for a manager A
        #     two or more levels above X; M = the node on X's chain directly below A. Move M under the root:
        #     X must GAIN the blocked docs (unless still blocked by someone else); moving back, X loses them again.
        X = M = A = None
        for x in su["blocked_branch"]:
            ch_ids = []
            u = x
            while u is not None:
                ch_ids.append(u); u = meta["manager"][u]
            for i in range(1, len(ch_ids) - 1):
                a = ch_ids[i + 1] if i + 1 < len(ch_ids) else None
                if a is None or a == 0: continue
                if any(meta["names"][a] in meta["doc_blocked"][d] and meta["doc_scopes"][d] & tokens(meta, x) for d in range(N_DOCS)):
                    X, M, A = x, ch_ids[i], a; break
            if X: break
        old_mgr = meta["manager"][M]
        sub = []
        st = [M]
        while st:
            y = st.pop(); sub.append(y); st.extend(meta["children"][y])
        before = readable_docs(meta, X)
        meta2 = dict(meta); meta2["manager"] = dict(meta["manager"]); meta2["manager"][M] = 0
        after_ref = readable_docs(meta2, X)
        check = {"X": X, "M_moved": M, "old_manager": old_mgr, "blocked_manager_A": A, "new_manager": 0, "subtree_size": len(sub),
                 "readable_before": len(before), "readable_after_ref": len(after_ref), "gained": len(after_ref - before)}
        lat_pg, lat_neo = [], []
        for i in range(REP + 2):
            t = time.perf_counter(); cur.execute(PG_G3C, {"mid": M, "new": 0}); el = (time.perf_counter() - t) * 1000
            if i == 0:
                check["pg_after_matches_ref"] = {r[0] for r in cur.execute(PG_G1, {"uid": X}).fetchall()} == after_ref
                # every user in the moved subtree must match the reference
                check["pg_subtree_all_match"] = all({r[0] for r in cur.execute(PG_G1, {"uid": y}).fetchall()} == readable_docs(meta2, y) for y in sub[:30])
            cur.execute(PG_G3C, {"mid": M, "new": old_mgr})
            if i == 0:
                check["pg_after_move_back_matches_before"] = {r[0] for r in cur.execute(PG_G1, {"uid": X}).fetchall()} == before
            if i >= 2: lat_pg.append(el)
            t = time.perf_counter(); s.run(CY_G3C, mid=M, new=0).consume(); el = (time.perf_counter() - t) * 1000
            if i == 0:
                check["neo_after_matches_ref"] = set(neo_ids(s, CY_G1, uid=X)) == after_ref
                check["neo_subtree_all_match"] = all(set(neo_ids(s, CY_G1, uid=y)) == readable_docs(meta2, y) for y in sub[:30])
            s.run(CY_G3C, mid=M, new=old_mgr).consume()
            if i == 0:
                check["neo_after_move_back_matches_before"] = set(neo_ids(s, CY_G1, uid=X)) == before
            if i >= 2: lat_neo.append(el)
        res["c: pg UPDATE users.manager_id"] = {"median": pct(lat_pg, 50), "p95": pct(lat_pg, 95), "n": len(lat_pg), "lat": lat_pg}
        res["c: neo4j delete+create REPORTS_TO"] = {"median": pct(lat_neo, 50), "p95": pct(lat_neo, 95), "n": len(lat_neo), "lat": lat_neo}
        res["c_check"] = check
        print("G3c", check, round(pct(lat_pg, 50), 2), round(pct(lat_neo, 50), 2), flush=True)
        save("g3", res)

    if "g4" in parts:
        trees = json.load(open(os.path.join(RESULTS, "load_neo4j.json")))["trees"]
        res = {}
        for tr in trees:
            row = {"depth": tr["depth"]}
            # correctness: same chain length / subtree count in both
            pg_up = cur.execute(PG_G4_UP, {"uid": tr["leaf"]}).fetchone()[0]
            neo_up = s.run(CY_G4_UP, uid=tr["leaf"]).single()[0]
            pg_dn = cur.execute(PG_G4_DOWN, {"uid": tr["root"]}).fetchone()[0]
            neo_dn = s.run(CY_G4_DOWN, uid=tr["root"]).single()[0]
            row["chain_len"] = (len(pg_up), len(neo_up)); row["subtree"] = (pg_dn, neo_dn)
            row["agree"] = sorted(pg_up) == sorted(neo_up) and pg_dn == neo_dn
            row["pg_up"] = timeit(lambda _: cur.execute(PG_G4_UP, {"uid": tr["leaf"]}, prepare=True).fetchone())
            row["neo_up"] = timeit(lambda _: s.run(CY_G4_UP, uid=tr["leaf"]).single())
            row["pg_down"] = timeit(lambda _: cur.execute(PG_G4_DOWN, {"uid": tr["root"]}, prepare=True).fetchone())
            row["neo_down"] = timeit(lambda _: s.run(CY_G4_DOWN, uid=tr["root"]).single())
            res[tr["name"]] = row
            print("G4", tr["name"], row["chain_len"], row["subtree"], row["agree"],
                  "up pg %.3f neo %.3f | down pg %.3f neo %.3f" % (row["pg_up"]["median"], row["neo_up"]["median"],
                                                                 row["pg_down"]["median"], row["neo_down"]["median"]), flush=True)
        # round-trip floor for reference
        res["floor_pg_select_1"] = timeit(lambda _: cur.execute("SELECT 1", prepare=True).fetchone())
        res["floor_neo_return_1"] = timeit(lambda _: s.run("RETURN 1").single())
        save("g4", res)
    s.close(); drv.close(); conn.close()


if __name__ == "__main__":
    main(sys.argv[1:])
