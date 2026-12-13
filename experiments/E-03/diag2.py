import asyncio, time, statistics as s, psycopg
asyncio.set_event_loop_policy(asyncio.WindowsSelectorEventLoopPolicy())
async def main():
    c = await psycopg.AsyncConnection.connect("postgresql://postgres:postgres@localhost:5431/postgres", autocommit=True)
    xs=[]
    for _ in range(100):
        a=time.perf_counter(); await (await c.execute("select 1")).fetchall(); xs.append((time.perf_counter()-a)*1000)
    print("async select1 median ms", round(s.median(xs),2), "p95", round(sorted(xs)[94],2))
asyncio.run(main())
