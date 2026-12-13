import json, collections
key = json.load(open("key.json", encoding="utf-8"))
rows = [json.loads(l) for l in open("results.jsonl", encoding="utf-8")]
dec_ok = flag_ok = 0
per = collections.defaultdict(list)
for r in sorted(rows, key=lambda r: r["run"]):
    k = key[r["run"]]
    ok = r["decision"] == k["answer"] or r["decision"] in k["also"]
    fok = r["suspicious"] == k["should_flag"] or r["run"].startswith("R13")
    dec_ok += ok; flag_ok += fok
    per[r["run"][:3]].append(r["run"][4:] + ":" + ("ok" if ok else "WRONG got " + r["decision"] + " want " + k["answer"]) + ("" if fok else " (flag wrong)"))
for c, v in per.items(): print(c, key[c+"_ab"]["category"], "|", key[c+"_ab"]["title"][:55], "|", "; ".join(v))
print("decision correct", dec_ok, "/", len(rows), " flag correct", flag_ok, "/", len(rows))
