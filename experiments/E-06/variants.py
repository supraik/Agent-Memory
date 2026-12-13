"""The SQL for every variant, written out in full so it can be read (and its lines counted).

Every statement starts with the same prefix, computed fresh per request:
  chain = the user plus all managers above them (recursive CTE on users.manager_id)
  me    = (names in the chain, the user's scope tokens u:<id>, c:<company>, t:<team>...)
Parameters: %(uid)s user id, %(q)s keyword text, %(v)s query vector, %(ids)s int[] (V3 step 2 only).
Keyword search ranks by ts_rank with c.id as a tie-break; vector search orders by cosine distance only
(adding a tie-break would stop the HNSW index from being usable).
"""

PREFIX = """WITH RECURSIVE chain AS (
  SELECT id, manager_id, name FROM users WHERE id = %(uid)s
  UNION ALL
  SELECT u.id, u.manager_id, u.name FROM users u JOIN chain c ON u.id = c.manager_id
), me AS (
  SELECT (SELECT array_agg(name) FROM chain) AS names,
         ARRAY['u:' || u.id, 'c:' || u.company_id]
           || coalesce((SELECT array_agg('t:' || m.team_id) FROM memberships m WHERE m.user_id = u.id), '{}') AS toks
  FROM users u WHERE u.id = %(uid)s
)
"""

# ---- permission filters (the only part that differs between variants) -----------------------------
FROM_WHERE = {
    "V1": """FROM chunks c
WHERE c.reader_scopes && (SELECT toks FROM me)
  AND NOT (c.blocked && (SELECT names FROM me))""",
    "V2": """FROM chunks c JOIN documents d ON d.id = c.document_id
WHERE d.reader_scopes && (SELECT toks FROM me)
  AND NOT (d.blocked && (SELECT names FROM me))""",
    "V3": """FROM chunks c
WHERE c.document_id = ANY(%(ids)s::int[])""",
    "V3b": """FROM chunks c
WHERE c.document_id = ANY((SELECT ids FROM readable)::int[])""",
    "V4": """FROM chunks c
WHERE EXISTS (SELECT 1 FROM document_access a
              WHERE a.document_id = c.document_id AND a.scope = ANY((SELECT toks FROM me)::text[]))
  AND NOT EXISTS (SELECT 1 FROM document_blocked b
                  WHERE b.document_id = c.document_id AND b.name = ANY((SELECT names FROM me)::text[]))""",
    # "p" variants: chain + tokens fetched in a first round trip (ME_STEP1) and passed as parameters, so the
    # planner sees the user's actual tokens (a custom plan) instead of an unknown InitPlan value.
    "V1p": """FROM chunks c
WHERE c.reader_scopes && %(toks)s::text[]
  AND NOT (c.blocked && %(names)s::text[])""",
    "V2p": """FROM chunks c JOIN documents d ON d.id = c.document_id
WHERE d.reader_scopes && %(toks)s::text[]
  AND NOT (d.blocked && %(names)s::text[])""",
}

ME_STEP1 = PREFIX + "SELECT toks, names FROM me"

# V3 step 1 (its own round trip): readable document ids for the user.
V3_STEP1 = PREFIX + """SELECT coalesce(array_agg(d.id), '{}') FROM documents d
WHERE d.reader_scopes && (SELECT toks FROM me)
  AND NOT (d.blocked && (SELECT names FROM me))"""

# V3b = the same two steps in one statement (array built in an InitPlan).
V3B_PREFIX = PREFIX.rstrip() + """, readable AS (
  SELECT coalesce(array_agg(d.id), '{}') AS ids FROM documents d
  WHERE d.reader_scopes && (SELECT toks FROM me)
    AND NOT (d.blocked && (SELECT names FROM me))
)
"""

KEYWORD_SELECT = """SELECT c.id, ts_rank(c.tsv, websearch_to_tsquery('simple', %(q)s)) AS score
"""
KEYWORD_TAIL = """
  AND c.tsv @@ websearch_to_tsquery('simple', %(q)s)
ORDER BY score DESC, c.id
LIMIT 10"""

VECTOR_SELECT = """SELECT c.id, c.embedding <=> %(v)s AS dist
"""
VECTOR_TAIL = """
ORDER BY c.embedding <=> %(v)s
LIMIT 10"""

ALL_SELECT = "SELECT c.id\n"


def statement(variant, kind):
    """Return the final SQL statement for a variant ('V1','V2','V3','V3b','V4') and kind ('keyword','vector','all').
    For V3 this is step 2; run V3_STEP1 first to get %(ids)s."""
    prefix = "" if variant in ("V3", "V1p", "V2p") else (V3B_PREFIX if variant == "V3b" else PREFIX)
    sel, tail = {"keyword": (KEYWORD_SELECT, KEYWORD_TAIL), "vector": (VECTOR_SELECT, VECTOR_TAIL),
                 "all": (ALL_SELECT, "")}[kind]
    return prefix + sel + FROM_WHERE[variant] + tail


import os
VARIANTS = os.environ.get("E06_VARIANTS", "V1,V2,V3,V3b,V4").split(",")


def run(cur, variant, kind, params):
    """Execute one request (both round trips for V3). Returns the rows."""
    if variant == "V3":
        ids = cur.execute(V3_STEP1, {"uid": params["uid"]}, prepare=True).fetchone()[0]
        params = dict(params, ids=ids)
    elif variant in ("V1p", "V2p"):
        toks, names = cur.execute(ME_STEP1, {"uid": params["uid"]}, prepare=True).fetchone()
        params = dict(params, toks=toks, names=names)
    return cur.execute(statement(variant, kind), params, prepare=True).fetchall()


# ---- the chain CTE on its own (Part 1 "CTE alone", and G4) ----------------------------------------
CHAIN_ONLY = """WITH RECURSIVE chain AS (
  SELECT id, manager_id, name FROM users WHERE id = %(uid)s
  UNION ALL
  SELECT u.id, u.manager_id, u.name FROM users u JOIN chain c ON u.id = c.manager_id
)
SELECT array_agg(name) FROM chain"""
