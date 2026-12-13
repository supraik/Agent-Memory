"""Bloat of design A with chunks: VACUUM FULL for a clean baseline, then 3 committed revoke/re-grant cycles, NO vacuum between."""
import json, psycopg
c = psycopg.connect("host=localhost port=5421 user=postgres password=postgres dbname=postgres", autocommit=True)
q = lambda s, a=None: c.execute(s, a).fetchall()
ids = [r[0] for r in q("SELECT document_id FROM document_access WHERE scope='user:7' ORDER BY 1")]
ids = [i for i in ids if q("SELECT 1 FROM documents WHERE id=%s AND 'user:7'=ANY(reader_scopes)", (i,))]
print(len(ids), "docs with user:7 grant")
c.execute("VACUUM FULL chunks_a"); c.execute("ANALYZE chunks_a")
def sz(): return dict(heap=q("SELECT pg_relation_size('chunks_a')")[0][0], gin=q("SELECT pg_relation_size('chunks_a_gin')")[0][0],
                       total=q("SELECT pg_total_relation_size('chunks_a')")[0][0], dead=None)
res = [("baseline after VACUUM FULL", sz())]
for k in range(3):
    n = c.execute("UPDATE chunks_a SET reader_scopes=array_remove(reader_scopes,'user:7') WHERE document_id=ANY(%s)", (ids,)).rowcount
    res.append((f"after revoke #{k+1} ({n} rows)", sz()))
    c.execute("UPDATE chunks_a SET reader_scopes=reader_scopes||'user:7'::text WHERE document_id=ANY(%s)", (ids,))
    res.append((f"after re-grant #{k+1}", sz()))
for name, s in res: print(f"{name:35s} heap={s['heap']/1e6:7.2f}MB gin={s['gin']/1e6:6.2f}MB total={s['total']/1e6:7.2f}MB")
c.execute("VACUUM chunks_a"); s = sz(); print("after VACUUM (no FULL)", s)
c.execute("VACUUM FULL chunks_a"); print("after VACUUM FULL", sz())
