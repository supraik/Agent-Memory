"""Create the Postgres schema and load the generated data with COPY. Times each step -> results/load_pg.json."""
import json, os, time
import numpy as np, psycopg
from pgvector.psycopg import register_vector
from common import *

SCHEMA = """
DROP TABLE IF EXISTS chunks, document_access, document_blocked, documents, memberships, users CASCADE;
CREATE TABLE users (id int PRIMARY KEY, manager_id int REFERENCES users(id), name text UNIQUE NOT NULL, company_id int NOT NULL);
CREATE INDEX ON users (manager_id);
CREATE TABLE memberships (user_id int REFERENCES users(id), team_id int, PRIMARY KEY (user_id, team_id));
CREATE TABLE documents (id int PRIMARY KEY, title text, reader_scopes text[] NOT NULL, blocked text[] NOT NULL DEFAULT '{}');
CREATE TABLE document_access (document_id int REFERENCES documents(id), scope text, PRIMARY KEY (document_id, scope));
CREATE TABLE document_blocked (document_id int REFERENCES documents(id), name text, PRIMARY KEY (document_id, name));
-- One chunks table serves all variants: V1 reads the copied reader_scopes/blocked columns, V2-V4 only document_id.
CREATE TABLE chunks (
  id int PRIMARY KEY, document_id int NOT NULL, ord int NOT NULL, body text NOT NULL,
  tsv tsvector GENERATED ALWAYS AS (to_tsvector('simple', body)) STORED,
  embedding vector(384) NOT NULL,
  reader_scopes text[] NOT NULL, blocked text[] NOT NULL DEFAULT '{}');
"""
INDEXES = [
    ("documents_scopes_gin", "CREATE INDEX documents_scopes_gin ON documents USING gin (reader_scopes)"),
    ("documents_blocked_gin", "CREATE INDEX documents_blocked_gin ON documents USING gin (blocked)"),
    ("document_access_scope", "CREATE INDEX document_access_scope ON document_access (scope, document_id)"),
    ("document_blocked_name", "CREATE INDEX document_blocked_name ON document_blocked (name, document_id)"),
    ("chunks_document_id", "CREATE INDEX chunks_document_id ON chunks (document_id)"),
    ("chunks_scopes_gin", "CREATE INDEX chunks_scopes_gin ON chunks USING gin (reader_scopes)"),
    ("chunks_blocked_gin", "CREATE INDEX chunks_blocked_gin ON chunks USING gin (blocked)"),
    ("chunks_tsv_gin", "CREATE INDEX chunks_tsv_gin ON chunks USING gin (tsv)"),
    ("chunks_hnsw", "CREATE INDEX chunks_hnsw ON chunks USING hnsw (embedding vector_cosine_ops)"),  # m=16, ef_construction=64
]


def main():
    meta, word_idx, emb = load()
    words = np.array(meta["words"], dtype=object)
    out = {}
    with psycopg.connect(PG_DSN, autocommit=True) as conn:
        conn.execute("CREATE EXTENSION IF NOT EXISTS vector")
        register_vector(conn)
        conn.execute(SCHEMA)
        t = time.perf_counter()
        with conn.cursor() as cur:
            with cur.copy("COPY users (id, manager_id, name, company_id) FROM STDIN") as cp:
                for u in sorted(meta["manager"], key=lambda i: meta["depth"][i]):
                    cp.write_row((u, meta["manager"][u], meta["names"][u], meta["company"][u]))
            with cur.copy("COPY memberships FROM STDIN") as cp:
                for u, ts in meta["teams"].items():
                    for tm in ts:
                        cp.write_row((u, tm))
            with cur.copy("COPY documents FROM STDIN") as cp:
                for d in range(N_DOCS):
                    cp.write_row((d, f"doc {d}", sorted(meta["doc_scopes"][d]), sorted(meta["doc_blocked"][d])))
            with cur.copy("COPY document_access FROM STDIN") as cp:
                for d in range(N_DOCS):
                    for s in meta["doc_scopes"][d]:
                        cp.write_row((d, s))
            with cur.copy("COPY document_blocked FROM STDIN") as cp:
                for d in range(N_DOCS):
                    for n in meta["doc_blocked"][d]:
                        cp.write_row((d, n))
        out["small_tables_s"] = time.perf_counter() - t
        t = time.perf_counter()
        with conn.cursor() as cur:
            with cur.copy("COPY chunks (id, document_id, ord, body, embedding, reader_scopes, blocked) FROM STDIN WITH (FORMAT BINARY)") as cp:
                cp.set_types(["int4", "int4", "int4", "text", "vector", "text[]", "text[]"])
                for c in range(N_CHUNKS):
                    d = c // CHUNKS_PER_DOC
                    cp.write_row((c, d, c % CHUNKS_PER_DOC, " ".join(words[word_idx[c]]), np.asarray(emb[c]),
                                  sorted(meta["doc_scopes"][d]), sorted(meta["doc_blocked"][d])))
        out["chunks_copy_s"] = time.perf_counter() - t
        print("copy done", out, flush=True)
        for name, sql in INDEXES:
            t = time.perf_counter(); conn.execute(sql); out[f"index_{name}_s"] = time.perf_counter() - t
            print(name, round(out[f"index_{name}_s"], 1), flush=True)
        t = time.perf_counter(); conn.execute("VACUUM ANALYZE"); out["vacuum_analyze_s"] = time.perf_counter() - t
        out["db_size_bytes"] = conn.execute("SELECT pg_database_size(current_database())").fetchone()[0]
        out["sizes"] = dict(conn.execute("""SELECT relname, pg_total_relation_size(oid) FROM pg_class
             WHERE relname IN ('chunks','documents','document_access','document_blocked','chunks_hnsw','chunks_tsv_gin',
                               'chunks_scopes_gin','chunks_blocked_gin','documents_scopes_gin')""").fetchall())
        out["counts"] = {t: conn.execute(f"SELECT count(*) FROM {t}").fetchone()[0]
                         for t in ("users", "memberships", "documents", "document_access", "document_blocked", "chunks")}
    print(json.dumps(out, indent=1))
    json.dump(out, open(os.path.join(RESULTS, "load_pg.json"), "w"), indent=1)


if __name__ == "__main__":
    main()
