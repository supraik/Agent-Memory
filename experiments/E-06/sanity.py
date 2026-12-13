"""Sanity check (Part 1): exact (non-ANN) readable chunk sets per variant vs the pure-Python reference.

50 users = 30 random + 20 users in blocked branches (a manager above them, not themselves, is named in some
document's blocked list that their scopes would otherwise let them read). The 4 engineered test users are
checked as well. Also checks that keyword top-10 is identical across variants for a few queries.
Writes results/sanity_users.json (the user list, reused by the Neo4j sanity check) and results/sanity_pg.json.
"""
import json, os, random
import numpy as np, psycopg
from pgvector.psycopg import register_vector
from common import *
from variants import *


def pick_users(meta):
    rnd = random.Random(1234)
    blocked_branch = []
    for u in range(5, N_USERS):
        tok, ch = tokens(meta, u), chain(meta, u)
        managers = set(ch[1:])
        if any(meta["doc_scopes"][d] & tok and meta["doc_blocked"][d] & managers and not meta["doc_blocked"][d] & {ch[0]}
               for d in range(N_DOCS)):
            blocked_branch.append(u)
    bb = rnd.sample(blocked_branch, 20)
    others = rnd.sample([u for u in range(5, N_USERS) if u not in bb], 30)
    return sorted(others), sorted(bb), len(blocked_branch)


def main():
    meta, _, _ = load()
    others, bb, n_bb = pick_users(meta)
    users = others + bb + list(TEST_USERS.values())
    json.dump({"random": others, "blocked_branch": bb, "test_users": TEST_USERS,
               "n_users_in_blocked_branches": n_bb}, open(os.path.join(RESULTS, "sanity_users.json"), "w"), indent=1)
    out = {"users": {}, "mismatches": [], "keyword_mismatches": []}
    with psycopg.connect(PG_DSN, autocommit=True) as conn:
        register_vector(conn)
        cur = conn.cursor()
        for u in users:
            ref = readable_chunks(meta, u)
            n_blocked_away = sum(1 for d in range(N_DOCS) if meta["doc_scopes"][d] & tokens(meta, u)
                                 and meta["doc_blocked"][d] & set(chain(meta, u)))
            row = {"ref_chunks": len(ref), "docs_lost_to_blocking": n_blocked_away, "depth": meta["depth"][u]}
            for v in VARIANTS:
                got = {r[0] for r in run(cur, v, "all", {"uid": u})}
                row[v] = len(got)
                if got != ref:
                    out["mismatches"].append({"user": u, "variant": v, "missing": len(ref - got), "extra": len(got - ref)})
            out["users"][u] = row
            print(u, row, flush=True)
        # keyword top-10 must agree across variants (ties broken by id)
        words = meta["words"]
        for u in [U100, U10, U1] + bb[:3]:
            for q in (words[30], words[300], words[3000]):
                res = {v: [r[0] for r in run(cur, v, "keyword", {"uid": u, "q": q})] for v in VARIANTS}
                if any(res[v] != res["V1"] for v in VARIANTS):
                    out["keyword_mismatches"].append({"user": u, "q": q, "res": res})
                # every returned chunk must be readable per the reference
                if not set(res["V1"]) <= readable_chunks(meta, u):
                    out["keyword_mismatches"].append({"user": u, "q": q, "unreadable_returned": True})
    out["pass"] = not out["mismatches"] and not out["keyword_mismatches"]
    print("PASS" if out["pass"] else "FAIL", out["mismatches"][:5], out["keyword_mismatches"][:2])
    json.dump(out, open(os.path.join(RESULTS, "sanity_pg.json"), "w"), indent=1)


if __name__ == "__main__":
    main()
