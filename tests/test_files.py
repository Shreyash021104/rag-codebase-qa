"""Reading files: MCP read_file / list_files, the REST endpoints behind the
web UI's file viewer, and how stored file text survives refreshes.

Uses the same offline stand-ins as test_mcp and test_refresh (local fixture
repo, hashed bag-of-words embeddings). Needs Postgres + pgvector.
"""

# ruff: noqa: F811  (pytest fixtures are imported, then named as parameters)

import asyncio
import os

import pytest

pytestmark = pytest.mark.skipif(
    not os.environ.get("DATABASE_URL"),
    reason="DATABASE_URL not set (needs a Postgres+pgvector instance)",
)

from tests.test_mcp import SAMPLE_URL, _call, offline_pipeline  # noqa: F401
from tests.test_refresh import (  # noqa: F401
    _db_rows,
    _git,
    _index,
    _refresh,
    pipeline,
    remote,
)

with open(os.path.join(os.path.dirname(__file__), "fixtures", "sample_repo", "src", "retry.py")) as _f:
    RETRY_LINES = _f.read().splitlines()


def _ready(pipeline):
    return _index(pipeline)


# ---------- repos.read_file / list_files ----------


def test_read_whole_file_matches_disk(pipeline):
    from app import repos

    repo = _ready(pipeline)
    f = repos.read_file(repo, "src/retry.py")
    assert f["content"].splitlines() == RETRY_LINES
    assert (f["start_line"], f["end_line"], f["total_lines"]) == (1, len(RETRY_LINES), len(RETRY_LINES))
    assert f["truncated"] is False and f["next_start_line"] is None
    assert f["commit"] == repo["commit_sha"]
    assert f["url"].endswith(f"/blob/{repo['commit_sha']}/src/retry.py#L1-L{len(RETRY_LINES)}")


def test_read_line_range_and_leading_slash(pipeline):
    from app import repos

    repo = _ready(pipeline)
    f = repos.read_file(repo, "/src/retry.py", 4, 6)
    assert f["content"].splitlines() == RETRY_LINES[3:6]
    assert (f["start_line"], f["end_line"]) == (4, 6)
    # end past EOF is clipped, not an error
    f = repos.read_file(repo, "./src/retry.py", 10, 9999)
    assert f["end_line"] == len(RETRY_LINES) and f["truncated"] is False


def test_read_caps_lines_and_says_where_to_continue(pipeline, monkeypatch):
    from app import repos

    monkeypatch.setattr(repos, "MAX_READ_LINES", 5)
    repo = _ready(pipeline)
    f = repos.read_file(repo, "src/retry.py")
    assert (f["start_line"], f["end_line"]) == (1, 5)
    assert f["truncated"] is True and f["next_start_line"] == 6
    nxt = repos.read_file(repo, "src/retry.py", f["next_start_line"])
    assert nxt["content"].splitlines() == RETRY_LINES[5:10]


def test_read_rejects_bad_ranges(pipeline):
    from app import repos

    repo = _ready(pipeline)
    with pytest.raises(repos.RepoError, match="past the end"):
        repos.read_file(repo, "src/retry.py", 500)
    with pytest.raises(repos.RepoError, match="before start_line"):
        repos.read_file(repo, "src/retry.py", 5, 2)
    with pytest.raises(repos.RepoError, match="1 or more"):
        repos.read_file(repo, "src/retry.py", 0)
    with pytest.raises(repos.RepoError, match="must not be empty"):
        repos.read_file(repo, "  ")


def test_unknown_path_suggests_by_file_name_and_never_touches_disk(pipeline):
    from app import repos

    repo = _ready(pipeline)
    with pytest.raises(repos.RepoError, match="Did you mean: src/retry.py") as exc:
        repos.read_file(repo, "lib/retry.py")
    assert exc.value.status_code == 404
    # Path traversal is just an unknown name: reads only come from the DB.
    with pytest.raises(repos.RepoError, match="not in the index"):
        repos.read_file(repo, "../../../../etc/passwd")
    # LIKE wildcards in the name are escaped, not treated as patterns.
    with pytest.raises(repos.RepoError, match="Use list_files"):
        repos.read_file(repo, "%")


def test_list_files_glob(pipeline):
    from app import repos

    repo = _ready(pipeline)
    all_files = repos.list_files(repo)
    assert [f["path"] for f in all_files["files"]] == [
        "README.md", "src/config_loader.py", "src/retry.py"
    ]
    assert all_files["files"][2]["lines"] == len(RETRY_LINES)
    # no "/" in the pattern: matches the file name at any depth
    assert [f["path"] for f in repos.list_files(repo, "*.py")["files"]] == [
        "src/config_loader.py", "src/retry.py"
    ]
    assert [f["path"] for f in repos.list_files(repo, "src/c*")["files"]] == ["src/config_loader.py"]
    limited = repos.list_files(repo, "", limit=1)
    assert limited["truncated"] is True and limited["total"] == 3 and len(limited["files"]) == 1


# ---------- stored text across refreshes ----------


def test_refresh_updates_stored_text(pipeline, remote):
    from app import repos

    repo = _ready(pipeline)
    (remote / "src" / "retry.py").write_text("def retry():\n    return 42\n")
    _git(remote, "commit", "-qam", "rewrite retry")
    repo = _refresh(repo["id"])
    f = repos.read_file(repo, "src/retry.py")
    assert f["content"] == "def retry():\n    return 42" and f["total_lines"] == 2
    assert f["commit"] == _git(remote, "rev-parse", "HEAD")


def test_repo_indexed_before_file_text_gets_backfilled_on_refresh(pipeline):
    """A database from before this feature has repo_files rows with no text.
    read_file explains what to do, and a refresh fills the text in even
    though the remote hasn't moved (normally a no-clone fast path)."""
    from app import repos
    from app.db import get_conn

    repo = _ready(pipeline)
    conn = get_conn()
    conn.execute("UPDATE repo_files SET content = NULL, line_count = NULL")
    conn.commit()
    conn.close()
    with pytest.raises(repos.RepoError, match="Refresh it once") as exc:
        repos.read_file(repo, "src/retry.py")
    assert exc.value.status_code == 409

    repo = _refresh(repo["id"])
    assert repo["last_sync"]["result"] == "updated"
    assert repo["last_sync"]["chunks_embedded"] == 0  # nothing re-embedded
    assert _db_rows("SELECT count(*) FROM repo_files WHERE content IS NULL")[0][0] == 0
    assert repos.read_file(repo, "src/retry.py")["content"].splitlines() == RETRY_LINES

    # and the next refresh takes the fast path again
    assert _refresh(repo["id"])["last_sync"]["result"] == "up_to_date"


# ---------- MCP tools ----------


def test_mcp_read_file_and_list_files(offline_pipeline):
    from tests.test_mcp import _wait_ready

    _call("index_repo", url=SAMPLE_URL)
    _wait_ready("sample_repo")

    out = _call("read_file", repo="sample_repo", path="src/retry.py", start_line=4, end_line=5)
    assert out.startswith(f"src/retry.py lines 4-5 of {len(RETRY_LINES)} (sample_repo")
    assert f"4  {RETRY_LINES[3]}" in out and f"5  {RETRY_LINES[4]}" in out
    assert "/blob/" in out and "#L4-L5" in out

    listing = _call("list_files", repo="1", pattern="*.py")
    assert listing.startswith("2 file(s) in sample_repo")
    assert f"src/retry.py  ({len(RETRY_LINES)} lines)" in listing

    assert "Did you mean: src/retry.py" in _call("read_file", repo="1", path="retry.py")
    assert "No indexed files matching '*.go'" in _call("list_files", repo="1", pattern="*.go")


def test_mcp_read_file_tells_agent_how_to_continue(offline_pipeline, monkeypatch):
    from app import repos
    from tests.test_mcp import _wait_ready

    monkeypatch.setattr(repos, "MAX_READ_LINES", 3)
    _call("index_repo", url=SAMPLE_URL)
    _wait_ready("sample_repo")
    out = _call("read_file", repo="1", path="src/retry.py")
    assert "call read_file again with start_line=4" in out


def test_tool_annotations_mark_reads_read_only():
    from mcp.client.client import Client

    from app.mcp_server import mcp

    async def run():
        async with Client(mcp) as client:
            return {t.name: t.annotations for t in (await client.list_tools()).tools}

    ann = asyncio.run(run())
    for name in ("read_file", "list_files", "search_code", "get_repo", "list_repos"):
        assert ann[name].read_only_hint is True, name
        assert ann[name].open_world_hint is False, name
    for name in ("index_repo", "refresh_repo"):
        assert ann[name].read_only_hint is False and ann[name].destructive_hint is False, name


# ---------- REST endpoints (the web UI's file viewer) ----------


def test_http_file_endpoints(pipeline):
    from fastapi.testclient import TestClient

    from app.main import app

    repo = _ready(pipeline)
    with TestClient(app) as client:
        r = client.get(f"/api/repos/{repo['id']}/file", params={"path": "src/retry.py", "start": 2, "end": 5})
        assert r.status_code == 200, r.text
        assert r.json()["content"] == "\n".join(RETRY_LINES[1:5])

        r = client.get(f"/api/repos/{repo['id']}/file", params={"path": "nope.py"})
        assert r.status_code == 404
        r = client.get(f"/api/repos/{repo['id']}/file", params={"path": "src/retry.py", "start": 0})
        assert r.status_code == 422  # rejected by validation before reaching the DB

        r = client.get(f"/api/repos/{repo['id']}/files", params={"pattern": "*.md"})
        assert r.status_code == 200
        assert [f["path"] for f in r.json()["files"]] == ["README.md"]

        assert client.get("/api/repos/999/files").status_code == 404
