import time, psycopg, statistics as s, httpx
c = psycopg.connect("postgresql://postgres:postgres@localhost:5431/postgres", autocommit=True)
def t(q, p=(), n=100):
    xs=[]
    for _ in range(n):
        a=time.perf_counter(); c.execute(q,p).fetchall(); xs.append((time.perf_counter()-a)*1000)
    return round(s.median(xs),2)
print("SELECT 1 ms", t("select 1"))
print("key lookup ms", t("select user_id from api_keys limit 1"))
print("doc query ms", t("select id,title from documents where reader_scopes && %s order by id limit 50", (["company","user:5","team:3"],)))
x=httpx.Client()
for u in ("http://localhost:8032/stats","http://127.0.0.1:8032/stats"):
    xs=[]
    for _ in range(100):
        a=time.perf_counter(); x.get(u); xs.append((time.perf_counter()-a)*1000)
    print(u, "ms", round(s.median(xs),2))
