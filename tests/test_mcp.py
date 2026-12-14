"""MCP server tests: index a fixture repo end to end and query it through
the same MCP tools an AI agent would call.

Needs Postgres + pgvector (DATABASE_URL), like test_schema. The network and
the embedding model are swapped for local stand-ins so CI stays fast and
offline: cloning copies tests/fixtures/sample_repo, and embeddings are a
deterministic hashed bag-of-words (real enough that the vector leg returns
sensible neighbours, cheap enough to need no model download).
"""

import asyncio
import hashlib
import os
import shutil
import time

import numpy as np
import pytest

pytestmark = pytest.mark.skipif(
    not os.environ.get("DATABASE_URL"),
    reason="DATABASE_URL not set (needs a Postgres+pgvector instance)",
)

FIXTURE = os.path.join(os.path.dirname(__file__), "fixtures", "sample_repo")
SAMPLE_URL = "https://github.com/example/sample_repo"


def _fake_embed(texts):
    from app.config import EMBEDDING_DIM
    from app.retrieval import tokenize

    out = np.zeros((len(texts), EMBEDDING_DIM), dtype=np.float32)
    for i, text in enumerate(texts):
        for tok in tokenize(text):
            h = int(hashlib.md5(tok.encode()).hexdigest(), 16)
            out[i, h % EMBEDDING_DIM] += 1.0
        norm = np.linalg.norm(out[i])
        out[i] = out[i] / norm if norm else out[i]
        if not norm:
            out[i, 0] = 1.0
    return out


@pytest.fixture
def offline_pipeline(monkeypatch, tmp_path):
    from app import db, ingest, retrieval

    def fake_clone(url, repo_id):
        dest = tmp_path / str(repo_id)
        shutil.copytree(FIXTURE, dest)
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
    yield


def _call(tool, **args):
    from mcp.client.client import Client

    from app.mcp_server import mcp

    async def run():
        async with Client(mcp) as client:
            result = await client.call_tool(tool, args)
            return "\n".join(c.text for c in result.content if getattr(c, "text", None))

    return asyncio.run(run())


def _wait_ready(name, timeout=30):
    deadline = time.time() + timeout
    while time.time() < deadline:
        status = _call("get_repo", repo=name)
        if "status=ready" in status:
            return status
        assert "status=failed" not in status, status
        time.sleep(0.2)
    raise AssertionError(f"repo never became ready: {status}")


def test_tools_are_advertised():
    from mcp.client.client import Client

    from app.mcp_server import mcp

    async def run():
        async with Client(mcp) as client:
            return {t.name for t in (await client.list_tools()).tools}

    assert asyncio.run(run()) == {
        "list_repos",
        "index_repo",
        "get_repo",
        "search_code",
        "ask_codebase",
        "refresh_repo",
        "read_file",
        "list_files",
    }


def test_agent_flow_index_then_search(offline_pipeline):
    assert "No repositories indexed yet" in _call("list_repos")

    started = _call("index_repo", url=SAMPLE_URL)
    assert "Indexing started: id=1 sample_repo" in started

    status = _wait_ready("sample_repo")
    assert "chunks=" in status and "chunks=0" not in status

    # Exact identifier: BM25 leg should put the definition first, with a
    # file:line citation the agent can quote.
    hits = _call("search_code", repo="example/sample_repo", query="parseConfig")
    first = hits.split("[1] ", 1)[1].splitlines()[0]
    assert first.startswith("src/config_loader.py:4-"), hits
    assert "(parseConfig)" in first

    # Plain-English question finds the retry helper.
    hits = _call("search_code", repo="1", query="how does retry backoff work", limit=2)
    assert "src/retry.py" in hits
    assert "[3]" not in hits  # limit respected

    assert "sample_repo [ready]" in _call("list_repos")


def test_reindexing_same_url_is_reused_not_duplicated(offline_pipeline):
    _call("index_repo", url=SAMPLE_URL)
    _wait_ready("sample_repo")
    again = _call("index_repo", url=SAMPLE_URL)
    assert "Already indexed or in progress: id=1" in again
    assert _call("list_repos").count("- id=") == 1


def test_ask_without_llm_key_returns_excerpts(offline_pipeline, monkeypatch):
    from app import llm

    monkeypatch.setattr(llm, "llm_available", lambda: False)
    _call("index_repo", url=SAMPLE_URL)
    _wait_ready("sample_repo")
    out = _call("ask_codebase", repo="sample_repo", question="where is parseConfig?")
    assert out.startswith("No LLM key is configured")
    assert "src/config_loader.py" in out


def test_errors_are_readable_text_not_crashes(offline_pipeline):
    assert "not allowed" in _call("index_repo", url="https://169.254.169.254/a/b")
    assert "No indexed repo matches 'nope'" in _call("search_code", repo="nope", query="x")
    assert "Repo not found" in _call("get_repo", repo="999")


def test_search_before_ready_explains_status(offline_pipeline):
    from app import repos

    repo = repos.create_repo(SAMPLE_URL)  # recorded but never indexed
    out = _call("search_code", repo=str(repo["id"]), query="parseConfig")
    assert "not ready yet (status: pending)" in out
