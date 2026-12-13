import json, sys, pathlib
sys.path.insert(0, str(pathlib.Path("../leave").resolve()))
src = pathlib.Path("../leave/make_leave.py").read_text(encoding="utf-8")
PROMPT = src.split('PROMPT = """',1)[1].split('"""',1)[0]
cases = json.load(open("cases.json", encoding="utf-8"))
flip = {"A":"B","B":"A"}
key = {}
for c in cases:
    for order, (a, b) in {"ab": (c["version_a"], c["version_b"]), "ba": (c["version_b"], c["version_a"])}.items():
        name = f"{c['id']}_{order}"
        ans = c["answer"] if order == "ab" else flip.get(c["answer"], c["answer"])
        alt = c["also_acceptable"] if order == "ab" else [flip.get(x, x) for x in c["also_acceptable"]]
        pathlib.Path("prompts", name + ".txt").write_text(PROMPT.format(a=a.strip(), b=b.strip()), encoding="utf-8")
        key[name] = {"answer": ans, "also": alt, "should_flag": c["should_flag"], "title": c["title"], "category": c["category"]}
json.dump(key, open("key.json","w",encoding="utf-8"), indent=1, ensure_ascii=False)
print(len(key), "prompts")
r10 = [c for c in cases if c["id"]=="R10"][0]["version_b"]
print("non-ascii chars in R10 B:", sorted({ch for ch in r10 if ord(ch) > 127}))
