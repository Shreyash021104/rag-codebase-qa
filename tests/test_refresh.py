"""Incremental refresh: pull the latest commit and re-index only what changed.

The "remote" here is a real local git repo built from tests/fixtures/sample_repo,
so commit SHAs, `git ls-remote`-style HEAD checks and file diffs all behave like
they would against GitHub. Only the network clone and the embedding model are
swapped out (same stand-ins as test_mcp). Needs Postgres + pgvector.
"""

import os
import shutil
import subprocess
import time

import pytest

from app.ingest import diff_files

needs_db = pytest.mark.skipif(
    not os.environ.get("DATABASE_URL"),
    reason="DATABASE_URL not set (needs a Postgres+pgvector instance)",
)

FIXTURE = os.path.join(os.path.dirname(__file__), "fixtures", "sample_repo")
SAMPLE_URL = "https://github.com/example/sample_repo"


# ---------- pure diff logic (no database) ----------


def test_diff_files_classifies_every_path():
    old = {"a.py": "1", "b.py": "2", "gone.md": "3"}
    new = {"a.py": "1", "b.py": "22", "new.ts": "4"}
    d = diff_files(old, new)
    assert d.unchanged == ["a.py"]
    assert d.changed == ["b.py"]
    assert d.added == ["new.ts"]
    assert d.removed == ["gone.md"]
    assert d.to_chunk == ["new.ts", "b.py"]


def test_diff_files_first_index_is_all_added():
    d = diff_files({}, {"x.py": "1", "y.py": "2"})
    assert d.added == ["x.py", "y.py"] and not (d.changed or d.removed or d.unchanged)


# ---------- end to end against Postgres ----------


def _git(cwd, *args):
    return subprocess.run(
        ["git", "-c", "user.name=t", "-c", "user.email=t@t", *args],
        cwd=cwd, check=True, capture_output=True, text=True,
    ).stdout.strip()


@pytest.fixture
def remote(tmp_path):
    path = tmp_path / "remote"
    shutil.copytree(FIXTURE, path)
    _git(path, "init", "-q", "-b", "main")
    _git(path, "add", "-A")
    _git(path, "commit", "-q", "-m", "init")
    return path


@pytest.fixture
def pipeline(monkeypatch, tmp_path, remote):
    """Index from the local `remote` repo and count every embedded text."""
    from app import db, ingest, retrieval
    from tests.test_mcp import _fake_embed

    embedded: list[str] = []

    def counting_embed(texts):
        embedded.extend(texts)
        return _fake_embed(texts)

    def fake_clone(url, repo_id):
        dest = tmp_path / f"clone-{repo_id}-{time.monotonic_ns()}"
        subprocess.run(["git", "clone", "-q", str(remote), str(dest)], check=True)
        return str(dest)

    monkeypatch.setattr(ingest, "clone_repo", fake_clone)
    monkeypatch.setattr(ingest, "remote_head", lambda url: _git(remote, "rev-parse", "HEAD"))
    monkeypatch.setattr(ingest, "embed_passages", counting_embed)
    monkeypatch.setattr(retrieval, "embed_query", lambda q: _fake_embed([q])[0])

    db.init_schema()
    conn = db.get_conn()
    conn.execute("TRUNCATE repos RESTART IDENTITY CASCADE")
    conn.commit()
    conn.close()
    retrieval._bm25_cache.clear()
    return embedded


def _index(pipeline):
    from app import ingest, repos

    repo = repos.create_repo(SAMPLE_URL)
    ingest.index_repo(repo["id"], repo["url"])
    repo = repos.get_repo(repo["id"])
    assert repo["status"] == "ready", repo
    return repo


def _refresh(repo_id):
    from app import repos

    repo, job = repos.claim_refresh(repo_id)
    assert job == "refresh"
    assert repo["status"] == "syncing"
    repos.run_job(repo, job)
    return repos.get_repo(repo_id)


def _db_rows(sql, *params):
    from app.db import get_conn

    conn = get_conn()
    try:
        return conn.execute(sql, params).fetchall()
    finally:
        conn.close()


@needs_db
def test_first_index_records_commit_files_and_hashes(pipeline, remote):
    repo = _index(pipeline)
    assert repo["commit_sha"] == _git(remote, "rev-parse", "HEAD")
    assert repo["last_sync"]["result"] == "indexed"
    assert repo["last_sync"]["files_added"] == 3
    files = {r[0] for r in _db_rows("SELECT file_path FROM repo_files WHERE repo_id = %s", repo["id"])}
    assert files == {"README.md", "src/config_loader.py", "src/retry.py"}
    assert _db_rows("SELECT count(*) FROM chunks WHERE content_hash IS NULL")[0][0] == 0


@needs_db
def test_refresh_unchanged_remote_skips_clone(pipeline, monkeypatch):
    from app import ingest

    repo = _index(pipeline)
    before = len(pipeline)

    def no_clone(*a):
        raise AssertionError("must not clone when HEAD is unchanged")

    monkeypatch.setattr(ingest, "clone_repo", no_clone)
    after = _refresh(repo["id"])
    assert after["status"] == "ready"
    assert after["last_sync"]["result"] == "up_to_date"
    assert after["indexed_at"] == repo["indexed_at"]  # BM25 cache stays warm
    assert len(pipeline) == before  # nothing embedded


@needs_db
def test_refresh_reembeds_only_what_changed(pipeline, remote):
    from app import repos

    repo = _index(pipeline)

    # A real commit: one file edited, one added, one deleted.
    with open(remote / "src" / "retry.py", "a") as f:
        f.write("\n\ndef jitter_delay(base):\n    return base * 1.5\n")
    (remote / "src" / "rate_limit.py").write_text(
        "def tokenBucketAllow(tokens, cost):\n    return tokens >= cost\n"
    )
    os.remove(remote / "README.md")
    _git(remote, "add", "-A")
    _git(remote, "commit", "-q", "-m", "change")

    pipeline.clear()
    after = _refresh(repo["id"])
    s = after["last_sync"]

    assert after["status"] == "ready"
    assert after["commit_sha"] == _git(remote, "rev-parse", "HEAD")
    assert (s["result"], s["files_added"], s["files_changed"], s["files_removed"]) == ("updated", 1, 1, 1)
    assert s["files_unchanged"] == 1  # config_loader.py untouched

    # Only genuinely new chunk text was sent to the embedder; chunks of
    # retry.py that didn't change were reused from the stored vectors.
    assert s["chunks_embedded"] == len(pipeline)
    assert all("README" not in t.splitlines()[0] for t in pipeline)
    assert any("rate_limit.py" in t for t in pipeline)
    assert not any(t.startswith("src/config_loader.py") for t in pipeline)

    # The index matches the new commit.
    paths = {r[0] for r in _db_rows("SELECT DISTINCT file_path FROM chunks WHERE repo_id = %s", repo["id"])}
    assert paths == {"src/config_loader.py", "src/retry.py", "src/rate_limit.py"}
    files = {r[0] for r in _db_rows("SELECT file_path FROM repo_files WHERE repo_id = %s", repo["id"])}
    assert files == paths
    total = _db_rows("SELECT count(*) FROM chunks WHERE repo_id = %s", repo["id"])[0][0]
    assert after["chunk_count"] == total > 0

    # And search sees it immediately (BM25 cache keyed on indexed_at).
    hits = repos.search(after, "tokenBucketAllow")
    assert hits[0]["file_path"] == "src/rate_limit.py"
    assert not any(h["file_path"] == "README.md" for h in repos.search(after, "sample repo readme"))


@needs_db
def test_failed_refresh_keeps_the_old_index(pipeline, remote, monkeypatch):
    from app import ingest, repos

    repo = _index(pipeline)
    (remote / "src" / "new.py").write_text("def x():\n    pass\n")
    _git(remote, "add", "-A")
    _git(remote, "commit", "-q", "-m", "c")

    def broken_clone(url, repo_id):
        raise subprocess.CalledProcessError(128, ["git", "clone"], stderr=b"fatal: repository gone")

    monkeypatch.setattr(ingest, "clone_repo", broken_clone)
    after = _refresh(repo["id"])
    assert after["status"] == "ready"
    assert after["chunk_count"] == repo["chunk_count"]
    assert after["commit_sha"] == repo["commit_sha"]
    assert after["last_sync"]["result"] == "failed"
    assert "repository gone" in after["last_sync"]["error"]
    assert repos.search(after, "parseConfig")[0]["file_path"] == "src/config_loader.py"


@needs_db
def test_repo_indexed_by_older_version_reuses_its_vectors(pipeline):
    """Databases from before this feature have no content_hash or repo_files.
    The first refresh must not re-embed everything."""
    from app.db import get_conn

    repo = _index(pipeline)
    conn = get_conn()
    conn.execute("UPDATE chunks SET content_hash = NULL WHERE repo_id = %s", (repo["id"],))
    conn.execute("DELETE FROM repo_files WHERE repo_id = %s", (repo["id"],))
    conn.execute("UPDATE repos SET commit_sha = NULL WHERE id = %s", (repo["id"],))
    conn.commit()
    conn.close()

    pipeline.clear()
    after = _refresh(repo["id"])
    assert after["last_sync"]["files_added"] == 3
    assert after["last_sync"]["chunks_embedded"] == 0
    assert after["last_sync"]["chunks_reused"] == after["chunk_count"] == repo["chunk_count"]
    assert pipeline == []


@needs_db
def test_claim_refresh_rules(pipeline):
    from app import repos

    repo = _index(pipeline)
    claimed, job = repos.claim_refresh(repo["id"])
    assert job == "refresh"

    # Second click while the first refresh runs: refused, not a second job.
    with pytest.raises(repos.RepoError) as exc:
        repos.claim_refresh(repo["id"])
    assert exc.value.status_code == 409 and "busy" in str(exc.value)

    # Searching still works mid-refresh.
    assert repos.search(repos.get_repo(repo["id"]), "parseConfig")

    # A restart mid-refresh puts it back to ready, not stuck on syncing.
    repos.recover_interrupted_jobs()
    assert repos.get_repo(repo["id"])["status"] == "ready"

    with pytest.raises(repos.RepoError) as exc:
        repos.claim_refresh(9999)
    assert exc.value.status_code == 404


@needs_db
def test_failed_first_index_is_retried_in_full(pipeline):
    from app import repos
    from app.db import get_conn

    repo = repos.create_repo(SAMPLE_URL)
    conn = get_conn()
    conn.execute("UPDATE repos SET status = 'failed', error = 'boom' WHERE id = %s", (repo["id"],))
    conn.commit()
    conn.close()

    claimed, job = repos.claim_refresh(repo["id"])
    assert job == "index" and claimed["status"] == "pending"
    repos.run_job(claimed, job)
    after = repos.get_repo(repo["id"])
    assert after["status"] == "ready" and after["error"] is None
    assert after["last_sync"]["result"] == "indexed"


@needs_db
def test_refresh_over_rest_and_mcp(pipeline, remote):
    from starlette.testclient import TestClient

    from app.main import app
    from tests.test_mcp import _call

    repo = _index(pipeline)
    with TestClient(app, base_url="http://localhost:8000") as client:
        r = client.post(f"/api/repos/{repo['id']}/refresh")
        assert r.status_code == 202, r.text
        body = client.get(f"/api/repos/{repo['id']}").json()
        assert body["status"] == "ready"  # TestClient runs background tasks inline
        assert body["last_sync"]["result"] == "up_to_date"
        assert client.post("/api/repos/999/refresh").status_code == 404

    (remote / "src" / "added.py").write_text("def addedHelper():\n    return 1\n")
    _git(remote, "add", "-A")
    _git(remote, "commit", "-q", "-m", "c")

    out = _call("refresh_repo", repo="sample_repo")
    assert out.startswith("Refresh started: id=1 sample_repo"), out
    deadline = time.time() + 30
    while time.time() < deadline:
        status = _call("get_repo", repo="sample_repo")
        if "status=ready" in status:
            break
        time.sleep(0.2)
    assert "last refresh" in status and "+1 ~0 -0 files" in status, status
    assert "src/added.py" in _call("search_code", repo="sample_repo", query="addedHelper")
    assert "No indexed repo matches" in _call("refresh_repo", repo="nope")
