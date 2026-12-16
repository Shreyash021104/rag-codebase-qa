"""Hybrid retrieval: vector similarity + BM25 keyword search, fused.

Embeddings are good at "what code does X" (semantic paraphrase) and bad at
exact identifiers — a query for `markPresent` embeds similarly to lots of
presence-related code, not specifically the function with that name. BM25 is
the mirror image: exact-token matching nails identifiers and misses
paraphrase. Fusing both (reciprocal rank fusion) gets the union of their
strengths without having to tune score-normalization between two totally
different scoring scales — RRF only looks at each result's RANK in each
list, never its raw score.
"""

import re
from dataclasses import dataclass, field

from rank_bm25 import BM25Okapi

from .config import BM25_TOP_K, FUSED_TOP_K, VECTOR_TOP_K
from .db import get_conn
from .embeddings import embed_query


@dataclass
class RetrievedChunk:
    chunk_id: int
    file_path: str
    start_line: int
    end_line: int
    symbol: str | None
    content: str
    score: float
    repo_id: int | None = None


@dataclass
class SearchFilter:
    """Narrows a search before ranking, the way Sourcebot's `file:`/`-file:`
    and `lang:` filters do.

    paths:     globs a result's file path must match (any of them).
    exclude:   globs a result's file path must NOT match (none of them).
    languages: chunker language names ("python", "typescript"); a result
               must be in one of them.
    Filters are applied inside both retrievers, before fusion, so a filtered
    search still returns a full page of results instead of the few survivors
    of an unfiltered top 20.
    """

    paths: list[str] = field(default_factory=list)
    exclude: list[str] = field(default_factory=list)
    languages: list[str] = field(default_factory=list)

    def __bool__(self) -> bool:
        return bool(self.paths or self.exclude or self.languages)

    def to_dict(self) -> dict:
        return {"path": self.paths, "exclude": self.exclude, "language": self.languages}


_GLOB_SPECIAL = set(".^$+(){}|\\[]")


def glob_to_regex(pattern: str) -> str:
    """Translate a path glob into an anchored POSIX regex for Postgres `~`.

    Rules (the same ones list_files uses):
      *   any characters except "/"      **  any characters, "/" included
      ?   one character except "/"       a trailing "/" means "everything under"
    A pattern with no "/" also matches the file name alone, so "*.py" finds
    Python files at any depth and "test_*" finds test files anywhere.
    Everything else is matched literally, so a pattern can never smuggle in
    regex syntax.
    """
    pat = pattern.strip().removeprefix("./").lstrip("/")
    if pat.endswith("/"):
        pat += "**"
    out: list[str] = []
    i = 0
    while i < len(pat):
        c = pat[i]
        if pat.startswith("**/", i):
            out.append("(.*/)?")
            i += 3
            continue
        if pat.startswith("**", i):
            out.append(".*")
            i += 2
            continue
        if c == "*":
            out.append("[^/]*")
        elif c == "?":
            out.append("[^/]")
        elif c in _GLOB_SPECIAL:
            out.append("\\" + c)
        else:
            out.append(c)
        i += 1
    body = "".join(out)
    prefix = "(^|/)" if "/" not in pat else "^"
    return f"{prefix}{body}$"


def _filter_sql(filters: SearchFilter | None) -> tuple[str, list]:
    """Extra WHERE conditions (on the chunks table) for a SearchFilter."""
    if not filters:
        return "", []
    sql: list[str] = []
    params: list = []
    if filters.paths:
        sql.append("(" + " OR ".join("file_path ~ %s" for _ in filters.paths) + ")")
        params.extend(glob_to_regex(p) for p in filters.paths)
    if filters.exclude:
        sql.append("NOT (" + " OR ".join("file_path ~ %s" for _ in filters.exclude) + ")")
        params.extend(glob_to_regex(p) for p in filters.exclude)
    if filters.languages:
        sql.append("language = ANY(%s)")
        params.append(list(filters.languages))
    return "".join(f" AND {s}" for s in sql), params


# pgvector 0.8 added iterative index scans. Without them an HNSW search
# looks at a fixed candidate list (ef_search, 40 by default) and THEN applies
# the WHERE clause, so with many repos indexed, or a narrow path filter, a
# query can come back with only a handful of rows, or none. With
# iterative_scan the index keeps walking until enough rows pass the filter.
# Older pgvector has no such setting (and errors on it), so check once.
_iterative_scan: bool | None = None


def _supports_iterative_scan(conn) -> bool:
    global _iterative_scan
    if _iterative_scan is None:
        row = conn.execute(
            "SELECT extversion FROM pg_extension WHERE extname = 'vector'"
        ).fetchone()
        try:
            major, minor = (int(x) for x in (row[0] if row else "0.0").split(".")[:2])
        except ValueError:
            major, minor = 0, 0
        _iterative_scan = (major, minor) >= (0, 8)
    return _iterative_scan


_TOKEN_RE = re.compile(r"[A-Za-z0-9_]+")
_CAMEL_RE = re.compile(r"(?<=[a-z0-9])(?=[A-Z])|(?<=[A-Z])(?=[A-Z][a-z])")


def tokenize(text: str) -> list[str]:
    """Code-aware tokenization for BM25.

    `markPresent` becomes ["markpresent", "mark", "present"] — the whole
    identifier AND its camelCase/snake_case parts. A query mentioning just
    "present" can then still match the identifier, while an exact-identifier
    query gets the strongest possible match on the full token.
    """
    tokens: list[str] = []
    for raw in _TOKEN_RE.findall(text):
        lower = raw.lower()
        tokens.append(lower)
        parts = [p.lower() for p in _CAMEL_RE.split(raw) if p]
        subparts: list[str] = []
        for part in parts:
            subparts.extend(s for s in part.split("_") if s)
        if len(subparts) > 1:
            tokens.extend(subparts)
    return tokens


# BM25 index cache, keyed by repo. Invalidated by indexed_at so re-indexing
# a repo naturally rebuilds it. Fine for a single-process deployment; a
# multi-instance deployment would move this into the DB (Postgres full-text
# search) — noted in the README's scaling section.
_bm25_cache: dict[int, tuple[str, BM25Okapi, list[int]]] = {}


def _bm25_for_repo(conn, repo_id: int) -> tuple[BM25Okapi, list[int]] | None:
    row = conn.execute(
        "SELECT indexed_at::text FROM repos WHERE id = %s", (repo_id,)
    ).fetchone()
    if row is None or row[0] is None:
        return None
    version = row[0]

    cached = _bm25_cache.get(repo_id)
    if cached and cached[0] == version:
        return cached[1], cached[2]

    rows = conn.execute(
        "SELECT id, file_path, symbol, content FROM chunks WHERE repo_id = %s ORDER BY id",
        (repo_id,),
    ).fetchall()
    if not rows:
        return None
    corpus = [tokenize(f"{r[1]} {r[2] or ''} {r[3]}") for r in rows]
    bm25 = BM25Okapi(corpus)
    chunk_ids = [r[0] for r in rows]
    _bm25_cache[repo_id] = (version, bm25, chunk_ids)
    return bm25, chunk_ids


def _bm25_ranked(conn, repo_ids: list[int], question: str, allowed: set[int] | None) -> list[int]:
    """BM25 ranking across one or more repos.

    Each repo keeps its own cached BM25 index. Scores from different repos
    are merged by raw score: IDF differs a little between corpora, but RRF
    only uses the resulting rank, and identifier hits (the reason BM25 is
    here) score far above everything else in any corpus.
    """
    query_tokens = tokenize(question)
    scored: list[tuple[int, float]] = []
    for repo_id in repo_ids:
        result = _bm25_for_repo(conn, repo_id)
        if result is None:
            continue
        bm25, chunk_ids = result
        scores = bm25.get_scores(query_tokens)
        scored.extend(
            (cid, s) for cid, s in zip(chunk_ids, scores)
            if s > 0 and (allowed is None or cid in allowed)
        )
    scored.sort(key=lambda x: x[1], reverse=True)
    return [cid for cid, _ in scored[:BM25_TOP_K]]


def search(
    repo_ids: int | list[int],
    question: str,
    filters: SearchFilter | None = None,
    top_k: int | None = None,
) -> list[RetrievedChunk]:
    """Hybrid search over one repo or several at once.

    `filters` narrows by path glob and language before ranking; `top_k` is
    how many fused results come back (default FUSED_TOP_K).
    """
    ids = [repo_ids] if isinstance(repo_ids, int) else list(dict.fromkeys(repo_ids))
    if not ids:
        return []
    top_k = max(1, top_k or FUSED_TOP_K)
    where, where_params = _filter_sql(filters)
    conn = get_conn()
    try:
        # --- Vector leg ---
        qvec = embed_query(question)
        iterative = _supports_iterative_scan(conn)
        if iterative:
            # SET LOCAL lasts until this transaction ends (conn.close()).
            conn.execute("SET LOCAL hnsw.iterative_scan = 'relaxed_order'")
        vector_sql = f"""SELECT id, embedding <=> %s AS distance FROM chunks
               WHERE repo_id = ANY(%s){where}
               ORDER BY embedding <=> %s
               LIMIT %s"""
        want = max(VECTOR_TOP_K, top_k)
        vector_params = (qvec, ids, *where_params, qvec, want)
        vector_rows = conn.execute(vector_sql, vector_params).fetchall()
        if len(vector_rows) < want and not iterative:
            # Old pgvector: the index may have dropped rows the filter wanted.
            # Rerun as an exact scan over just the matching rows (no HNSW).
            # Only happens when a page came back short, so unfiltered
            # searches on big repos keep the fast index path.
            conn.execute("SET LOCAL enable_indexscan = off")
            vector_rows = conn.execute(vector_sql, vector_params).fetchall()
        # relaxed_order may return rows slightly out of order; re-sort.
        vector_ranked = [r[0] for r in sorted(vector_rows, key=lambda r: r[1])]

        # --- BM25 leg ---
        allowed = None
        if filters:
            allowed = {
                r[0]
                for r in conn.execute(
                    f"SELECT id FROM chunks WHERE repo_id = ANY(%s){where}",
                    (ids, *where_params),
                ).fetchall()
            }
        bm25_ranked = _bm25_ranked(conn, ids, question, allowed)

        # --- Reciprocal rank fusion ---
        K = 60  # standard RRF constant; dampens the gap between top ranks
        fused: dict[int, float] = {}
        for ranking in (vector_ranked, bm25_ranked):
            for rank, chunk_id in enumerate(ranking):
                fused[chunk_id] = fused.get(chunk_id, 0.0) + 1.0 / (K + rank + 1)

        top_ids = sorted(fused, key=lambda cid: fused[cid], reverse=True)[:top_k]
        if not top_ids:
            return []

        rows = conn.execute(
            """SELECT id, file_path, start_line, end_line, symbol, content, repo_id
               FROM chunks WHERE id = ANY(%s)""",
            (top_ids,),
        ).fetchall()
        by_id = {r[0]: r for r in rows}
        return [
            RetrievedChunk(
                chunk_id=r[0],
                file_path=r[1],
                start_line=r[2],
                end_line=r[3],
                symbol=r[4],
                content=r[5],
                score=fused[r[0]],
                repo_id=r[6],
            )
            for cid in top_ids
            if (r := by_id.get(cid)) is not None
        ]
    finally:
        conn.close()
