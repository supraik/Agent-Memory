"""Separate-process load generator. For each level, alternate A/B for REPS repeats.
Each run: prewarm all keys sequentially, 2s warm-up, then DUR s measured. Keys chosen randomly from 200 users."""
import asyncio, json, random, statistics, time, httpx
PORTS = {"A": 8031, "B": 8032}; LEVELS = [1, 10, 50]; REPS = 5; DUR = 6; WARM = 2; NKEYS = 200

async def run_phase(client, base, n, secs, lat):
    end = time.perf_counter() + secs
    async def worker():
        while time.perf_counter() < end:
            k = random.randint(1, NKEYS)
            t = time.perf_counter()
            r = await client.get(f"{base}/docs-list", headers={"Authorization": f"Bearer key-{k}"})
            dt = time.perf_counter() - t
            assert r.status_code == 200, r.status_code
            if lat is not None: lat.append(dt)
    await asyncio.gather(*[worker() for _ in range(n)])

async def one(mode, n):
    base = f"http://localhost:{PORTS[mode]}"
    async with httpx.AsyncClient(limits=httpx.Limits(max_connections=n, max_keepalive_connections=n), timeout=30) as c:
        for k in range(1, NKEYS + 1):  # prewarm every key (fills cache in B)
            await c.get(f"{base}/docs-list", headers={"Authorization": f"Bearer key-{k}"})
        await run_phase(c, base, n, WARM, None)
        await c.get(f"{base}/stats?reset=true")
        lat = []; t0 = time.perf_counter()
        await run_phase(c, base, n, DUR, lat)
        el = time.perf_counter() - t0
        st = (await c.get(f"{base}/stats")).json()
    lat.sort()
    return dict(mode=mode, n=n, rps=len(lat) / el, med=statistics.median(lat) * 1000,
                p95=lat[int(.95 * len(lat))] * 1000, actor_med=st["actor_med_ms"], hits=st["hits"], misses=st["misses"])

async def main():
    out = []
    for n in LEVELS:
        for rep in range(REPS):
            for mode in ("A", "B") if rep % 2 == 0 else ("B", "A"):
                r = await one(mode, n); r["rep"] = rep; out.append(r)
                print({k: round(v, 2) if isinstance(v, float) else v for k, v in r.items()}, flush=True)
    json.dump(out, open("load_results.json", "w"), indent=1)
asyncio.run(main())
