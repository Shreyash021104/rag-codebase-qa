"""Cross-repo search, path/language filters and removing a repo.

The glob translation tests need nothing. The rest index two fixture repos
end to end (offline: cloning copies a fixture, embeddings are the hashed
bag-of-words stand-in from test_mcp) and query them through the REST API
and the MCP tools, like the web UI and an AI agent would.
"""

import os
import re
import shutil

import pytest

from tests.test_mcp import FIXTURE, SAMPLE_URL, _call, _fake_embed

OTHER_FIXTURE = os.path.join(os.path.dirname(__file__), "fixtures", "other_repo")
OTHER_URL = "https://github.com/example/other_repo"

needs_db = pytest.mark.skipif(
    not os.environ.get("DATABASE_URL"),
    reason="DATABASE_URL not set (needs a Postgres+pgvector instance)",
)


# ---------- glob translation (no database) ----------


def _matches(pattern: str, path: str) -> bool:
    # Postgres `~` and Python `re` agree on everything glob_to_regex emits
    # (anchors, groups, [^/], escaped literals), so `re` can stand in here.
    from app.retrieval import glob_to_regex

    return re.search(glob_to_regex(pattern), path) is not None


@pytest.mark.parametrize(
    "pattern, path, expected",
    [
        ("*.py", "app/main.py", True),  # no "/" -> matches the file name anywhere
        ("*.py", "main.py", True),
        ("*.py", "app/main.pyc", False),
        ("src/*.py", "src/a.py", True),
        ("src/*.py", "src/deep/a.py", False),  # * stays inside one folder
        ("src/**", "src/deep/a.py", True),
        ("src/", "src/deep/a.py", True),  # trailing slash = everything under
        ("src/", "lib/src_a.py", False),
        ("**/test_*.py", "test_a.py", True),
        ("**/test_*.py", "a/b/test_a.py", True),
        ("test_?.py", "pkg/test_a.py", True),
        ("test_?.py", "pkg/test_ab.py", False),
        ("./docs/*.md", "docs/a.md", True),
        ("a.b", "aXb", False),  # "." is literal, not regex "any character"
        ("(x)|y", "y", False),  # regex syntax can't be smuggled in
        ("(x)|y", "(x)|y", True),
    ],
)
def test_glob_to_regex(pattern, path, expected):
    assert _matches(pattern, path) is expected


def test_parse_filters_accepts_aliases_and_rejects_typos():
    from app import repos

    f = repos.parse_filters("src/**, lib/", ["tests/"], "py, TS,python")
    assert f.paths == ["src/**", "lib/"]
    assert f.exclude == ["tests/"]
    assert f.languages == ["python", "typescript"]
    assert not repos.parse_filters("", None, "")

    with pytest.raises(repos.RepoError, match="Unknown language 'pyton'"):
        repos.parse_filters(language="pyton")
    with pytest.raises(repos.RepoError, match="At most 10"):
        repos.parse_filters(path=",".join(f"p{i}" for i in range(11)))


# ---------- end to end over two indexed repos ----------


@pytest.fixture
def two_repos(monkeypatch, tmp_path):
    from app import db, ingest, repos, retrieval

    def fake_clone(url, repo_id):
        dest = tmp_path / str(repo_id)
        shutil.copytree(OTHER_FIXTURE if "other_repo" in url else FIXTURE, dest)
        return str(dest)

    monkeypatch.setattr(ingest, "clone_repo", fake_clone)
    monkeypatch.setattr(ingest, "embed_passages", _fake_embed)
    monkeypatch.setattr(retrieval, "embed_query", lambda q: _fake_embed([q])[0])

    db.init_schema()
    conn = db.get_conn()
    conn.execute("TRUNCATE repos RESTART IDENTITY CASCADE")
    conn.commit()
    conn.close()
    retrieval._bm25_cache.clear()

    for url in (SAMPLE_URL, OTHER_URL):
        repo = repos.create_repo(url)
        ingest.index_repo(repo["id"], repo["url"])
        assert repos.get_repo(repo["id"])["status"] == "ready"
    yield


@pytest.fixture
def client(two_repos):
    from starlette.testclient import TestClient

    from app.main import app

    with TestClient(app, base_url="http://localhost:8000") as c:
        yield c


@needs_db
def test_search_spans_all_repos_and_names_each_source(client):
    r = client.get("/api/search", params={"q": "retry backoff", "limit": 20})
    assert r.status_code == 200, r.text
    body = r.json()
    assert {x["name"] for x in body["repos"]} == {"sample_repo", "other_repo"}
    found = {(s["repo"], s["file_path"]) for s in body["sources"]}
    assert ("sample_repo", "src/retry.py") in found
    assert ("other_repo", "lib/http_client.js") in found
    for s in body["sources"]:
        assert s["repo_id"] in (1, 2)
        assert s["url"].startswith(f"https://github.com/example/{s['repo']}/blob/")


@needs_db
def test_search_scope_by_name_and_id(client):
    only_other = client.get("/api/search", params={"q": "retry", "repos": "other_repo"}).json()
    assert {s["repo"] for s in only_other["sources"]} == {"other_repo"}
    by_id = client.get("/api/search", params={"q": "retry", "repos": "1"}).json()
    assert {s["repo"] for s in by_id["sources"]} == {"sample_repo"}
    missing = client.get("/api/search", params={"q": "retry", "repos": "nope"})
    assert missing.status_code == 404 and "No indexed repo matches 'nope'" in missing.text


@needs_db
def test_path_exclude_and_language_filters(client):
    def files(**params):
        r = client.get("/api/search", params={"q": "retry fetch url", "limit": 20, **params})
        assert r.status_code == 200, r.text
        return {s["file_path"] for s in r.json()["sources"]}

    assert files(path="lib/") == {"lib/http_client.js"}
    assert files(path="*.py") <= {"src/retry.py", "src/config_loader.py", "tests/test_client.py"}
    assert "tests/test_client.py" not in files(exclude="tests/")
    js = files(lang="js")
    assert js == {"lib/http_client.js"}
    assert all(p.endswith(".py") for p in files(lang="python"))
    # Markdown has no language, so a language filter leaves READMEs out.
    assert not any(p.endswith(".md") for p in files(lang="python,javascript"))

    bad = client.get("/api/search", params={"q": "x", "lang": "klingon"})
    assert bad.status_code == 400 and "Unknown language 'klingon'" in bad.json()["detail"]


@needs_db
def test_limit_above_default_page_size_is_honoured(client):
    # The fused list used to be cut at FUSED_TOP_K (8) before `limit` applied,
    # so asking for more than 8 silently returned 8.
    from app.config import FUSED_TOP_K

    r = client.get("/api/search", params={"q": "retry fetch url parse json config", "limit": 20})
    assert len(r.json()["sources"]) > FUSED_TOP_K


@needs_db
def test_ask_honours_filters_without_llm(client, monkeypatch):
    from app import llm

    monkeypatch.setattr(llm, "llm_available", lambda: False)
    r = client.post("/api/repos/1/ask", json={"question": "retry", "path": "src/config_loader.py"})
    assert r.status_code == 200, r.text
    assert {s["file_path"] for s in r.json()["sources"]} == {"src/config_loader.py"}

    r = client.post("/api/repos/1/ask/stream", json={"question": "retry", "language": "nope"})
    assert r.status_code == 400


@needs_db
def test_mcp_search_code_across_repos_with_filters(two_repos):
    out = _call("search_code", repo="*", query="retry backoff", limit=10)
    assert "across 2 repo(s)" in out
    assert "sample_repo: src/retry.py:" in out
    assert "other_repo: lib/http_client.js:" in out

    out = _call("search_code", repo="sample_repo,other_repo", query="retry", language="javascript")
    assert "Filtered to language javascript." in out
    assert "sample_repo:" not in out and "other_repo: lib/http_client.js:" in out

    # A single repo keeps the familiar format, now filterable.
    out = _call("search_code", repo="other_repo", query="retry", exclude_path="lib/")
    assert "result(s) from other_repo" in out and "lib/http_client.js" not in out

    assert "Unknown language" in _call("search_code", repo="*", query="x", language="cobol")


@needs_db
def test_remove_repo_deletes_index_and_leaves_others(client):
    from app import db

    r = client.delete("/api/repos/2")
    assert r.status_code == 200 and r.json()["name"] == "other_repo"
    assert client.get("/api/repos/2").status_code == 404
    assert client.delete("/api/repos/2").status_code == 404

    conn = db.get_conn()
    try:
        left = conn.execute("SELECT DISTINCT repo_id FROM chunks").fetchall()
        files = conn.execute("SELECT count(*) FROM repo_files WHERE repo_id = 2").fetchone()[0]
    finally:
        conn.close()
    assert left == [(1,)] and files == 0

    body = client.get("/api/search", params={"q": "retry"}).json()
    assert {s["repo"] for s in body["sources"]} == {"sample_repo"}


@needs_db
def test_remove_refuses_while_busy(client):
    from app import db

    conn = db.get_conn()
    conn.execute("UPDATE repos SET status = 'syncing' WHERE id = 1")
    conn.commit()
    conn.close()
    r = client.delete("/api/repos/1")
    assert r.status_code == 409 and "busy (status: syncing)" in r.json()["detail"]
    # A syncing repo still serves searches from its previous index.
    assert client.get("/api/search", params={"q": "retry", "repos": "1"}).status_code == 200


@needs_db
def test_search_with_nothing_ready_explains(two_repos):
    from starlette.testclient import TestClient

    from app import db
    from app.main import app

    conn = db.get_conn()
    conn.execute("UPDATE repos SET status = 'embedding'")
    conn.commit()
    conn.close()
    with TestClient(app, base_url="http://localhost:8000") as c:
        # Startup marks interrupted first indexes failed; either way, none is ready.
        r = c.get("/api/search", params={"q": "retry"})
    assert r.status_code == 409 and "No indexed repo is ready" in r.json()["detail"]


# ---------- filtered vector search on a large index ----------


@needs_db
@pytest.mark.parametrize("iterative", [True, False])
def test_narrow_filter_still_fills_the_page_on_a_large_hnsw_index(monkeypatch, iterative):
    """20,000 chunks, a path filter that keeps 1% of them. Plain HNSW looks
    at ~40 nearest candidates and then filters, which measured 0 rows here;
    the search must still return a full page, via pgvector 0.8's iterative
    scan or, on older pgvector, an exact-scan retry."""
    import numpy as np

    from app import db, retrieval
    from app.config import EMBEDDING_DIM

    N = 3000  # big enough that the planner picks the HNSW index
    rng = np.random.default_rng(7)
    monkeypatch.setattr(retrieval, "embed_query", lambda q: rng.standard_normal(EMBEDDING_DIM).astype(np.float32))
    db.init_schema()
    conn = db.get_conn()
    try:
        conn.execute("TRUNCATE repos RESTART IDENTITY CASCADE")
        conn.execute("INSERT INTO repos (url, name, status) VALUES ('https://x/a/big', 'big', 'ready')")
        with conn.cursor().copy(
            "COPY chunks (repo_id, file_path, start_line, end_line, content, embedding) FROM STDIN"
        ) as copy:
            for i in range(N):
                vec = "[" + ",".join(f"{x:.4f}" for x in rng.standard_normal(EMBEDDING_DIM)) + "]"
                path = "lib/x.js" if i % 100 == 0 else "src/y.py"  # 1% match
                copy.write_row((1, path, 1, 1, "zz", vec))
        conn.execute("ANALYZE chunks")
        conn.commit()
    finally:
        conn.close()
    retrieval._bm25_cache.clear()

    # At this test's size the planner would just scan the table; at real
    # sizes (measured: 20,000 chunks) it picks the HNSW index. Make it pick
    # the index here too, for the plain query and for search() itself.
    def index_conn():
        c = db.get_conn()
        c.execute("SET enable_seqscan = off")
        c.execute("SET enable_sort = off")  # rules out "scan by repo, then sort"
        c.execute("SET hnsw.ef_search = 10")  # fewer candidates: the loss is certain
        return c

    conn = index_conn()
    try:
        qvec = rng.standard_normal(EMBEDDING_DIM).astype(np.float32)
        plain_sql = (
            "SELECT id FROM chunks WHERE repo_id = 1 AND file_path ~ '^lib/' "
            "ORDER BY embedding <=> %s LIMIT 20"
        )
        supported = retrieval._supports_iterative_scan(conn)
        version = conn.execute(
            "SELECT extversion FROM pg_extension WHERE extname = 'vector'"
        ).fetchone()[0]
        if supported:
            # Show the plain behaviour, whatever this pgvector's default is.
            conn.execute("SET hnsw.iterative_scan = off")
        plan = " ".join(r[0] for r in conn.execute("EXPLAIN " + plain_sql, (qvec,)).fetchall())
        plain = conn.execute(plain_sql, (qvec,)).fetchall()
    finally:
        conn.close()
    if "idx_chunks_embedding" in plan:
        # The problem: HNSW applies the filter after its candidate list.
        assert len(plain) < 20, f"pgvector {version}: {plan[:200]}"

    if iterative and not supported:
        pytest.skip("pgvector < 0.8 has no iterative scan")
    monkeypatch.setattr(retrieval, "get_conn", index_conn)
    monkeypatch.setattr(retrieval, "_iterative_scan", iterative)
    hits = retrieval.search(1, "anything", retrieval.SearchFilter(paths=["lib/"]), top_k=20)
    assert len(hits) == 20  # 30 rows match the filter
    assert {h.file_path for h in hits} == {"lib/x.js"}
