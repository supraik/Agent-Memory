"""Load the same data into Neo4j with UNWIND batches over bolt, plus the G4 hierarchy trees
(also loaded into Postgres table h_users). Times each step -> results/load_neo4j.json.

Model: (:User)-[:REPORTS_TO]->(:User), (:User)-[:MEMBER_OF]->(:Team), (:User)-[:EMPLOYED_BY]->(:Company)
       (:Document)-[:READABLE_BY]->(:Team|:User|:Company), (:Document)-[:BLOCKED_FOR]->(:User), (:Chunk)-[:PART_OF]->(:Document)
EMPLOYED_BY is an addition to the brief's model: a user's c:<company> token needs an edge to resolve.
G4 trees: (:HUser {id, tree})-[:REPORTS_TO]->(:HUser)."""
import json, os, sys, time
import numpy as np, psycopg
from neo4j import GraphDatabase
from common import *

B = 5000


def hier_trees():
    """G4 trees, 1,000 nodes each, max depth D in (3,6,10,20), two shapes:
    narrow = nodes spread evenly over the D levels below the root, each parent random in the level above
             (average fan-out about 1 below level 1)
    wide   = a spine of D nodes from root to the deepest leaf; every other node is a leaf hanging off a random
             spine node (fan-out about 1000/D per spine node)
    Returns list of (tree_name, rows[(id, manager_id, name)], deepest_leaf_id, root_id)."""
    rng = np.random.default_rng(20)
    trees = []
    for ti, (D, shape) in enumerate([(d, s) for d in (3, 6, 10, 20) for s in ("narrow", "wide")]):
        base = 100_000 * (ti + 1)
        rows, nid = [(base, None, f"h{base}")], base + 1
        if shape == "narrow":
            prev = [base]; per = (1000 - 1) // D
            for lvl in range(1, D + 1):
                n = per if lvl < D else 1000 - 1 - per * (D - 1)
                cur = []
                for _ in range(n):
                    rows.append((nid, int(rng.choice(prev)), f"h{nid}")); cur.append(nid); nid += 1
                prev = cur
            leaf = prev[0]
        else:
            spine = [base]
            for lvl in range(1, D + 1):
                rows.append((nid, spine[-1], f"h{nid}")); spine.append(nid); nid += 1
            while len(rows) < 1000:
                rows.append((nid, int(rng.choice(spine[:-1])), f"h{nid}")); nid += 1
            leaf = spine[-1]
        trees.append((f"d{D}-{shape}", rows, leaf, base, D))
    return trees


def batches(xs, n=B):
    for i in range(0, len(xs), n):
        yield xs[i:i + n]


def main():
    meta, _, _ = load()
    out = {}
    drv = GraphDatabase.driver(NEO_URI, auth=NEO_AUTH)
    with drv.session() as s:
        s.run("MATCH (n) CALL { WITH n DETACH DELETE n } IN TRANSACTIONS OF 10000 ROWS").consume()
        for lbl in ("User", "Team", "Company", "Document", "Chunk", "HUser"):
            s.run(f"CREATE CONSTRAINT {lbl.lower()}_id IF NOT EXISTS FOR (n:{lbl}) REQUIRE n.id IS UNIQUE").consume()
        s.run("CREATE INDEX user_name IF NOT EXISTS FOR (n:User) ON (n.name)").consume()
        s.run("CALL db.awaitIndexes(300)").consume()
        t0 = time.perf_counter()
        users = [{"id": u, "name": meta["names"][u], "mgr": meta["manager"][u], "company": meta["company"][u],
                  "teams": meta["teams"][u]} for u in range(N_USERS)]
        s.run("UNWIND range(0, 49) AS t CREATE (:Team {id: t})").consume()
        s.run("UNWIND [1, 2] AS c CREATE (:Company {id: c})").consume()
        s.run("UNWIND $rows AS r CREATE (:User {id: r.id, name: r.name})", rows=users).consume()
        s.run("""UNWIND $rows AS r MATCH (u:User {id: r.id})
                 OPTIONAL MATCH (m:User {id: r.mgr}) FOREACH (_ IN CASE WHEN m IS NULL THEN [] ELSE [1] END | CREATE (u)-[:REPORTS_TO]->(m))
                 WITH u, r MATCH (c:Company {id: r.company}) CREATE (u)-[:EMPLOYED_BY]->(c)
                 WITH u, r UNWIND r.teams AS t MATCH (tm:Team {id: t}) CREATE (u)-[:MEMBER_OF]->(tm)""", rows=users).consume()
        out["users_teams_s"] = time.perf_counter() - t0
        t0 = time.perf_counter()
        docs = []
        for d in range(N_DOCS):
            sc = meta["doc_scopes"][d]
            docs.append({"id": d, "u": [int(x[2:]) for x in sc if x[0] == "u"], "t": [int(x[2:]) for x in sc if x[0] == "t"],
                         "c": [int(x[2:]) for x in sc if x[0] == "c"], "b": sorted(meta["doc_blocked"][d])})
        for bt in batches(docs):
            s.run("UNWIND $rows AS r CREATE (:Document {id: r.id, title: 'doc ' + r.id})", rows=bt).consume()
        for bt in batches(docs, 2000):
            s.run("""UNWIND $rows AS r MATCH (d:Document {id: r.id})
                     CALL { WITH d, r UNWIND r.u AS x MATCH (n:User {id: x}) CREATE (d)-[:READABLE_BY]->(n) }
                     CALL { WITH d, r UNWIND r.t AS x MATCH (n:Team {id: x}) CREATE (d)-[:READABLE_BY]->(n) }
                     CALL { WITH d, r UNWIND r.c AS x MATCH (n:Company {id: x}) CREATE (d)-[:READABLE_BY]->(n) }
                     CALL { WITH d, r UNWIND r.b AS x MATCH (n:User {name: x}) CREATE (d)-[:BLOCKED_FOR]->(n) }""", rows=bt).consume()
        out["documents_s"] = time.perf_counter() - t0
        t0 = time.perf_counter()
        chunk_rows = [{"id": c, "d": c // CHUNKS_PER_DOC} for c in range(N_CHUNKS)]
        for bt in batches(chunk_rows, 10000):
            s.run("UNWIND $rows AS r MATCH (d:Document {id: r.d}) CREATE (:Chunk {id: r.id, ord: r.id % 20})-[:PART_OF]->(d)", rows=bt).consume()
        out["chunks_s"] = time.perf_counter() - t0
        # ---- G4 trees in both databases
        t0 = time.perf_counter()
        trees = hier_trees()
        for name, rows, leaf, root, D in trees:
            rr = [{"id": i, "mgr": m, "name": n, "tree": name} for i, m, n in rows]
            s.run("UNWIND $rows AS r CREATE (:HUser {id: r.id, name: r.name, tree: r.tree})", rows=rr).consume()
            s.run("UNWIND $rows AS r MATCH (u:HUser {id: r.id}), (m:HUser {id: r.mgr}) CREATE (u)-[:REPORTS_TO]->(m)",
                  rows=[x for x in rr if x["mgr"] is not None]).consume()
        out["g4_trees_neo4j_s"] = time.perf_counter() - t0
        out["counts"] = {r["l"]: r["n"] for r in s.run("MATCH (n) RETURN labels(n)[0] AS l, count(*) AS n").data()}
        out["rel_counts"] = {r["t"]: r["n"] for r in s.run("MATCH ()-[r]->() RETURN type(r) AS t, count(*) AS n").data()}
    drv.close()
    with psycopg.connect(PG_DSN, autocommit=True) as conn:
        conn.execute("DROP TABLE IF EXISTS h_users")
        conn.execute("CREATE TABLE h_users (id int PRIMARY KEY, manager_id int, name text NOT NULL, tree text NOT NULL)")
        with conn.cursor().copy("COPY h_users FROM STDIN") as cp:
            for name, rows, leaf, root, D in trees:
                for i, m, n in rows:
                    cp.write_row((i, m, n, name))
        conn.execute("CREATE INDEX ON h_users (manager_id)")
        conn.execute("VACUUM ANALYZE h_users")
    out["trees"] = [{"name": n, "leaf": l, "root": r, "depth": D} for n, _, l, r, D in trees]
    print(json.dumps(out, indent=1))
    json.dump(out, open(os.path.join(RESULTS, "load_neo4j.json"), "w"), indent=1)


if __name__ == "__main__":
    main()
