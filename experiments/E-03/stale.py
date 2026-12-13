"""Stale-permission window. Team 21 owns 10 docs only readable via team:21. Each scenario polls once per second."""
import asyncio, hashlib, time, httpx, psycopg
asyncio.set_event_loop_policy(asyncio.WindowsSelectorEventLoopPolicy())
DSN = "postgresql://postgres:postgres@localhost:5431/postgres"
# (label, port, user_id, seconds-after-first-poll to delete membership)
SCEN = [("A, delete at +10s", 8031, 1001, 10), ("B, delete at +3s", 8032, 1002, 3), ("B, delete at +30s", 8032, 1003, 30)]
with psycopg.connect(DSN, autocommit=True) as c:
    c.execute("DELETE FROM memberships WHERE team_id=21; DELETE FROM documents WHERE reader_scopes='{team:21}'; "
              "DELETE FROM api_keys WHERE user_id>=1001; DELETE FROM users WHERE id>=1001; DELETE FROM teams WHERE id=21")
    c.execute("INSERT INTO teams VALUES(21)")
    for _, _, u, _ in SCEN:
        c.execute("INSERT INTO users(id) VALUES(%s)", (u,))
        c.execute("INSERT INTO api_keys VALUES(%s,%s)", (hashlib.sha256(f"key-{u}".encode()).digest(), u))
        c.execute("INSERT INTO memberships VALUES(%s,21)", (u,))
    for i in range(10):
        c.execute("INSERT INTO documents(title, reader_scopes) VALUES(%s,%s)", (f"team21 doc {i}", ["team:21"]))
    team_ids = {r[0] for r in c.execute("SELECT id FROM documents WHERE reader_scopes='{team:21}'")}

async def scenario(label, port, u, del_at):
    t0 = time.monotonic(); deleted = None; rows = []
    async with httpx.AsyncClient() as cl, await psycopg.AsyncConnection.connect(DSN, autocommit=True) as db:
        while True:
            t = time.monotonic() - t0
            if deleted is None and t >= del_at:
                await db.execute("DELETE FROM memberships WHERE user_id=%s AND team_id=21", (u,))
                deleted = time.monotonic() - t0
            r = await cl.get(f"http://localhost:{port}/docs-list?limit=100000", headers={"Authorization": f"Bearer key-{u}"})
            n = len(team_ids & set(r.json()["doc_ids"]))
            rows.append((time.monotonic() - t0, n))
            if deleted is not None and n == 0: break
            if t > 100: break
            await asyncio.sleep(1)
    gone = rows[-1][0]
    print(f"{label}: membership deleted at t={deleted:.1f}s; team docs visible until t={max(x for x,n in rows if n>0):.1f}s; "
          f"first poll without them t={gone:.1f}s; STALE WINDOW = {gone-deleted:.1f}s (polls={len(rows)})")
    for x, n in rows:
        if abs(x - (deleted or 0)) < 3.5 or x == rows[-1][0] or x < 1.5 or round(x) % 10 == 0:
            print(f"   t={x:5.1f}s  team-21 docs returned={n}{'  <- after delete' if deleted is not None and x >= deleted else ''}")

async def main(): await asyncio.gather(*[scenario(*s) for s in SCEN])
asyncio.run(main())
