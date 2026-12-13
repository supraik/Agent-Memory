import json, statistics as s
d = json.load(open("load_results.json"))
print("| clients | mode | req/s (median of 5) | latency median ms (median of runs) | p95 ms (median of runs) | actor-load server-side median ms | cache hit% | run-to-run req/s min-max |")
print("|---|---|---|---|---|---|---|---|")
for n in (1, 10, 50):
    for m in "AB":
        r = [x for x in d if x["n"] == n and x["mode"] == m]
        h = sum(x["hits"] for x in r); ms = sum(x["misses"] for x in r)
        hit = f"{100*h/(h+ms):.1f}" if m == "B" else "n/a"
        print(f"| {n} | {m} | {s.median(x['rps'] for x in r):.0f} | {s.median(x['med'] for x in r):.2f} | {s.median(x['p95'] for x in r):.2f} | {s.median(x['actor_med'] for x in r):.3f} | {hit} | {min(x['rps'] for x in r):.0f}-{max(x['rps'] for x in r):.0f} |")
