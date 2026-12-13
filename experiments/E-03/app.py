"""E-03 app: one endpoint, MODE=A (fresh actor load) or MODE=B (60s TTL actor cache).
Only the ACTOR (user id + scope tokens) is cached in B; the document query runs every request."""
import asyncio, hashlib, os, sys, time, statistics
from contextlib import asynccontextmanager
from fastapi import FastAPI, Header, HTTPException
from psycopg_pool import AsyncConnectionPool

if sys.platform == "win32":  # psycopg async cannot use the default ProactorEventLoop
    asyncio.set_event_loop_policy(asyncio.WindowsSelectorEventLoopPolicy())

MODE = os.environ.get("MODE", "A")
TTL = float(os.environ.get("TTL", "60"))
DSN = "postgresql://postgres:postgres@localhost:5431/postgres"
POOL_MAX = int(os.environ.get("POOL_MAX", "20"))

cache: dict[bytes, tuple[float, tuple[int, list[str]]]] = {}
stats = {"actor_s": [], "total_s": [], "hits": 0, "misses": 0}

@asynccontextmanager
async def lifespan(app):
    app.state.pool = AsyncConnectionPool(DSN, min_size=POOL_MAX, max_size=POOL_MAX, open=False)
    await app.state.pool.open(wait=True)
    yield
    await app.state.pool.close()

app = FastAPI(lifespan=lifespan)

async def load_actor(conn, key_hash: bytes):
    """3 small indexed queries on one connection: key -> user -> memberships."""
    cur = await conn.execute("SELECT user_id FROM api_keys WHERE key_hash=%s", (key_hash,))
    row = await cur.fetchone()
    if not row:
        return None
    cur = await conn.execute("SELECT id FROM users WHERE id=%s AND active", (row[0],))
    u = await cur.fetchone()
    if not u:
        return None
    cur = await conn.execute("SELECT team_id FROM memberships WHERE user_id=%s", (u[0],))
    teams = [r[0] for r in await cur.fetchall()]
    return u[0], ["company", f"user:{u[0]}"] + [f"team:{t}" for t in teams]

@app.get("/docs-list")
async def docs_list(authorization: str = Header(""), limit: int = 50):
    t0 = time.perf_counter()
    if not authorization.startswith("Bearer "):
        raise HTTPException(401)
    key_hash = hashlib.sha256(authorization[7:].encode()).digest()
    async with app.state.pool.connection() as conn:
        ta = time.perf_counter()
        actor = None
        if MODE == "B":
            hit = cache.get(key_hash)
            if hit and hit[0] > ta:
                actor = hit[1]; stats["hits"] += 1
            else:
                stats["misses"] += 1
        if actor is None:
            actor = await load_actor(conn, key_hash)
            if actor and MODE == "B":
                cache[key_hash] = (time.perf_counter() + TTL, actor)
        stats["actor_s"].append(time.perf_counter() - ta)
        if actor is None:
            raise HTTPException(401)
        cur = await conn.execute(
            "SELECT id, title FROM documents WHERE reader_scopes && %s ORDER BY id LIMIT %s",
            (actor[1], limit))
        docs = await cur.fetchall()
    stats["total_s"].append(time.perf_counter() - t0)
    return {"user": actor[0], "doc_ids": [d[0] for d in docs]}

def pct(xs, p):
    xs = sorted(xs); return xs[min(len(xs) - 1, int(p * len(xs)))] * 1000 if xs else None

@app.get("/stats")
async def get_stats(reset: bool = False):
    out = {"mode": MODE, "n": len(stats["actor_s"]), "hits": stats["hits"], "misses": stats["misses"],
           "actor_med_ms": pct(stats["actor_s"], .5), "actor_p95_ms": pct(stats["actor_s"], .95),
           "total_med_ms": pct(stats["total_s"], .5)}
    if reset:
        stats.update(actor_s=[], total_s=[], hits=0, misses=0)
    return out
