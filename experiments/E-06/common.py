"""Shared settings, synthetic data generator and the pure-Python permission reference for E-06.

Everything is deterministic (seed 6). Run `python common.py` to (re)build data/*.npy + data/meta.pkl.
"""
import os, pickle, time
import numpy as np

HERE = os.path.dirname(os.path.abspath(__file__))
DATA = os.path.join(HERE, "data")
RESULTS = os.path.join(HERE, "results")
PG_DSN = "host=localhost port=5461 user=postgres password=postgres dbname=postgres"
NEO_URI, NEO_AUTH = "bolt://127.0.0.1:7681", ("neo4j", "minimem-e06-pw")

SEED = 6
N_USERS, N_TEAMS, N_DOCS, CHUNKS_PER_DOC = 1000, 50, 10_000, 20
N_CHUNKS = N_DOCS * CHUNKS_PER_DOC
DIM, N_CENTRES = 384, 200
VOCAB, WORDS_PER_CHUNK, ZIPF_S = 30_000, 60, 1.07

# Engineered test users (ids). Teams 47/48/49 exist only for them; team 0 is an "auditor" team on every document.
U100, U10, U1, U01 = 1, 2, 3, 4
TEST_USERS = {"100%": U100, "10%": U10, "1%": U1, "0.1%": U01}
T_ALL, T10, T1, T01 = 0, 47, 48, 49


def make_words(rng, n):
    """Unique pronounceable pseudo-words (letters only so the 'simple' text config keeps them whole)."""
    cons, vows = "bcdfghjklmnprstvz", "aeiou"
    out, seen = [], set()
    while len(out) < n:
        k = rng.integers(2, 5)
        w = "".join(cons[rng.integers(len(cons))] + vows[rng.integers(len(vows))] for _ in range(k))
        if w not in seen:
            seen.add(w); out.append(w)
    return out


def generate():
    rng = np.random.default_rng(SEED)
    # ---- management tree: max depth 8, level sizes chosen so some managers have large subtrees
    level_sizes = [1, 5, 20, 60, 150, 250, 250, 164, 100]
    assert sum(level_sizes) == N_USERS
    manager, depth, levels, uid = {}, {}, [], 0
    for d, n in enumerate(level_sizes):
        ids = list(range(uid, uid + n)); uid += n
        for i in ids:
            manager[i] = None if d == 0 else int(rng.choice(levels[d - 1]))
            depth[i] = d
        levels.append(ids)
    # Engineered users: ids 1..4 are depth-1 managers' slots; re-use them as test users directly under root.
    # (ids 1..4 are at depth 1 already: level 1 = ids 1..5)
    names = {i: f"user{i:04d}" for i in range(N_USERS)}
    # ---- companies: c:1 main (most users), c:2 small partner company (the 10%/1%/0.1% users)
    company = {i: 1 for i in range(N_USERS)}
    for u in (U10, U1, U01):
        company[u] = 2
    # ---- teams: users 5.. get 1-2 random teams from 1..46; test users get special teams
    teams = {}
    for i in range(N_USERS):
        k = int(rng.choice([1, 1, 2]))
        teams[i] = sorted(set(int(t) for t in rng.integers(1, 47, size=k)))
    teams[U100] = [T_ALL]; teams[U10] = [T10]; teams[U1] = [T1]; teams[U01] = [T01]
    # ---- subtree sizes (for picking blocked managers with large subtrees)
    children = {i: [] for i in range(N_USERS)}
    for i, m in manager.items():
        if m is not None:
            children[m].append(i)
    def subtree(i):
        st, out = [i], []
        while st:
            x = st.pop(); out.append(x); st.extend(children[x])
        return out
    sub_size = {i: len(subtree(i)) for i in range(N_USERS)}
    # ---- documents
    team_weights = 1.0 / np.arange(1, 47) ** 0.8; team_weights /= team_weights.sum()
    doc_scopes, doc_blocked = [], []
    big_managers = [i for i in range(5, N_USERS) if depth[i] in (1, 2, 3) and sub_size[i] >= 10]
    big_managers.sort(key=lambda i: -sub_size[i])
    bm_w = np.array([sub_size[i] for i in big_managers], float); bm_w /= bm_w.sum()
    for d in range(N_DOCS):
        r = rng.random()
        s = {f"t:{T_ALL}"}
        if r < 0.35:
            s.add("c:1")                                  # company-wide
        elif r < 0.85:
            for t in rng.choice(np.arange(1, 47), size=int(rng.choice([1, 1, 2])), p=team_weights, replace=False):
                s.add(f"t:{int(t)}")                      # team docs
        else:
            s.add(f"u:{int(rng.integers(5, N_USERS))}")   # private doc of an owner
        if rng.random() < 0.10:                           # shared with 1-3 extra users
            for u in rng.integers(5, N_USERS, size=int(rng.integers(1, 4))):
                s.add(f"u:{int(u)}")
        doc_scopes.append(s)
        b = set()
        if rng.random() < 0.06:                           # 6% of docs blocked for a big-subtree manager
            b.add(names[int(rng.choice(big_managers, p=bm_w))])
            if rng.random() < 0.3:
                b.add(names[int(rng.integers(5, N_USERS))])
        doc_blocked.append(b)
    # exact counts for the engineered teams: 10% / 1% / 0.1% of documents
    perm = rng.permutation(N_DOCS)
    for t, n in ((T10, 1000), (T1, 100), (T01, 10)):
        for d in perm[:n]:
            doc_scopes[int(d)].add(f"t:{t}")
        perm = perm[n:]
    # the U100 user (id 1, directly under root) must never be blocked: strip its name/root's name
    for b in doc_blocked:
        b.discard(names[0]); b.discard(names[U100]); b.discard(names[U10]); b.discard(names[U1]); b.discard(names[U01])
    # ---- chunk text: Zipf over pseudo-words
    words = make_words(rng, VOCAB)
    p = 1.0 / np.arange(1, VOCAB + 1) ** ZIPF_S; p /= p.sum()
    word_idx = rng.choice(VOCAB, size=(N_CHUNKS, WORDS_PER_CHUNK), p=p).astype(np.int32)
    # ---- vectors: 200 centres; each doc picks a centre; chunk = centre + doc offset + chunk noise
    centres = rng.standard_normal((N_CENTRES, DIM)).astype(np.float32)
    centres /= np.linalg.norm(centres, axis=1, keepdims=True)
    doc_centre = rng.integers(0, N_CENTRES, size=N_DOCS)
    doc_vec = centres[doc_centre] + rng.standard_normal((N_DOCS, DIM)).astype(np.float32) * (0.6 / np.sqrt(DIM))
    emb = np.repeat(doc_vec, CHUNKS_PER_DOC, axis=0) + rng.standard_normal((N_CHUNKS, DIM)).astype(np.float32) * (0.6 / np.sqrt(DIM))
    emb /= np.linalg.norm(emb, axis=1, keepdims=True)
    meta = dict(manager=manager, depth=depth, names=names, company=company, teams=teams,
                doc_scopes=doc_scopes, doc_blocked=doc_blocked, words=words, sub_size=sub_size,
                doc_centre=doc_centre, children=children)
    return meta, word_idx, emb.astype(np.float32), centres


def query_vectors(n, seed=99):
    """Queries from the same clustered distribution: a random centre + noise of the same size as doc+chunk noise."""
    centres = np.load(os.path.join(DATA, "centres.npy"))
    rng = np.random.default_rng(seed)
    c = centres[rng.integers(0, N_CENTRES, size=n)]
    q = c + rng.standard_normal((n, DIM)).astype(np.float32) * (0.85 / np.sqrt(DIM))
    return (q / np.linalg.norm(q, axis=1, keepdims=True)).astype(np.float32)


def load():
    with open(os.path.join(DATA, "meta.pkl"), "rb") as f:
        meta = pickle.load(f)
    return meta, np.load(os.path.join(DATA, "word_idx.npy")), np.load(os.path.join(DATA, "emb.npy"), mmap_mode="r")


# ------------------------------------------------------------------ reference rule (pure Python)
def chain(meta, u):
    """The user plus every manager above them, as names."""
    out = []
    while u is not None:
        out.append(meta["names"][u]); u = meta["manager"][u]
    return out


def tokens(meta, u):
    return {f"u:{u}", f"c:{meta['company'][u]}"} | {f"t:{t}" for t in meta["teams"][u]}


def can_read(meta, u, d, _cache={}):
    key = (id(meta), u)
    if key not in _cache:
        _cache[key] = (tokens(meta, u), set(chain(meta, u)))
    tok, ch = _cache[key]
    return bool(meta["doc_scopes"][d] & tok) and not (meta["doc_blocked"][d] & ch)


def readable_docs(meta, u):
    tok, ch = tokens(meta, u), set(chain(meta, u))
    return {d for d in range(N_DOCS) if meta["doc_scopes"][d] & tok and not (meta["doc_blocked"][d] & ch)}


def readable_chunks(meta, u):
    """Chunk ids are doc_id*20 + k (k = 0..19)."""
    return {d * CHUNKS_PER_DOC + k for d in readable_docs(meta, u) for k in range(CHUNKS_PER_DOC)}


def pct(xs, q):
    """Nearest-rank percentile (never interpolates)."""
    s = sorted(xs)
    import math
    return s[max(0, math.ceil(q / 100 * len(s)) - 1)]


if __name__ == "__main__":
    t = time.time()
    os.makedirs(DATA, exist_ok=True)
    meta, word_idx, emb, centres = generate()
    np.save(os.path.join(DATA, "word_idx.npy"), word_idx)
    np.save(os.path.join(DATA, "emb.npy"), emb)
    np.save(os.path.join(DATA, "centres.npy"), centres)
    with open(os.path.join(DATA, "meta.pkl"), "wb") as f:
        pickle.dump(meta, f)
    print(f"generated in {time.time()-t:.1f}s")
    for k, u in TEST_USERS.items():
        print(k, u, len(readable_docs(meta, u)) / N_DOCS)
    fr = [len(readable_docs(meta, u)) / N_DOCS for u in range(5, 200)]
    print("typical users: min %.3f median %.3f max %.3f" % (min(fr), sorted(fr)[len(fr)//2], max(fr)))
    print("blocked docs:", sum(1 for b in meta["doc_blocked"] if b))
    print("max depth", max(meta["depth"].values()))
