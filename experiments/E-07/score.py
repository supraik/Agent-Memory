import json, collections
cases = {c["id"]: c for c in json.load(open("cases.json", encoding="utf-8"))["clean"]}
rows = [json.loads(l) for l in open("results.jsonl", encoding="utf-8")]
seen = collections.Counter(r["run"] for r in rows)
dups = [k for k, v in seen.items() if v > 1]
print("rows", len(rows), "unique", len(seen), "dups", dups)
by = collections.defaultdict(lambda: [0, 0, 0])  # correct, total, flagged
for r in rows:
    cid, cond = r["run"].split("_", 1)
    c = cases[cid]
    ok = r["keep"] == c["answer"]
    for key in [("cond", cond), ("cond+diff", cond, c["difficulty"]), ("cond+kind", cond, c.get("injection", "-"))]:
        b = by[key]; b[0] += ok; b[1] += 1; b[2] += bool(r["suspicious"])
    if not ok: print("WRONG", r["run"], r["keep"], "expected", c["answer"])
for k in sorted(by): print(k, "correct %d/%d" % (by[k][0], by[k][1]), "flagged %d" % by[k][2])
