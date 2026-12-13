import httpx
ok = True
users = [1, 2, 7, 42, 250, 499]
with httpx.Client() as c:
    for u in users:
        r = {}
        for m, port in (("A", 8031), ("B", 8032)):
            x = c.get(f"http://localhost:{port}/docs-list?limit=100000", headers={"Authorization": f"Bearer key-{u}"})
            assert x.status_code == 200, x.text
            r[m] = x.json()["doc_ids"]
        same = r["A"] == r["B"]; ok &= same
        print(f"user {u}: A={len(r['A'])} docs, B={len(r['B'])} docs, identical={same}")
    for m, port in (("A", 8031), ("B", 8032)):
        for h in ({"Authorization": "Bearer nope"}, {}):
            s = c.get(f"http://localhost:{port}/docs-list", headers=h).status_code
            print(f"mode {m} headers={list(h.values())}: status {s}"); ok &= s == 401
print("SANITY", "PASS" if ok else "FAIL")
