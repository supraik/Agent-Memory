import hashlib, random, psycopg
random.seed(3)
U, T, D = 500, 20, 5000
with psycopg.connect("postgresql://postgres:postgres@localhost:5431/postgres", autocommit=True) as c:
    c.execute("""DROP TABLE IF EXISTS memberships, api_keys, documents, teams, users CASCADE;
    CREATE TABLE users(id int PRIMARY KEY, active bool NOT NULL DEFAULT true);
    CREATE TABLE teams(id int PRIMARY KEY);
    CREATE TABLE api_keys(key_hash bytea PRIMARY KEY, user_id int NOT NULL REFERENCES users);
    CREATE TABLE memberships(user_id int REFERENCES users, team_id int REFERENCES teams, PRIMARY KEY(user_id, team_id));
    CREATE INDEX ON memberships(team_id);
    CREATE TABLE documents(id serial PRIMARY KEY, title text, reader_scopes text[] NOT NULL);
    CREATE INDEX documents_scopes ON documents USING GIN(reader_scopes);""")
    with c.cursor() as cur:
        cur.executemany("INSERT INTO users(id) VALUES(%s)", [(i,) for i in range(1, U+1)])
        cur.executemany("INSERT INTO teams(id) VALUES(%s)", [(i,) for i in range(1, T+1)])
        cur.executemany("INSERT INTO api_keys VALUES(%s,%s)",
                        [(hashlib.sha256(f"key-{i}".encode()).digest(), i) for i in range(1, U+1)])
        cur.executemany("INSERT INTO memberships VALUES(%s,%s)",
            [(u, t) for u in range(1, U+1) for t in random.sample(range(1, T+1), random.randint(1, 3))])
        docs = []
        for d in range(D):
            r = random.random()
            sc = ["company"] if r < .2 else [f"team:{random.randint(1,T)}"] if r < .7 else \
                 [f"user:{random.randint(1,U)}"] if r < .9 else \
                 [f"team:{random.randint(1,T)}", f"user:{random.randint(1,U)}"]
            docs.append((f"doc {d}", sc))
        cur.executemany("INSERT INTO documents(title, reader_scopes) VALUES(%s,%s)", docs)
    c.execute("ANALYZE")
    print(c.execute("select (select count(*) from users),(select count(*) from teams),(select count(*) from memberships),(select count(*) from documents)").fetchone())
