"""Auto-refresh: a search on a stale repo starts a background refresh, is
answered from the current index right away, and the next search sees the new
commit. Uses the same local git "remote" as test_refresh, so commit checks
and diffs are real; only cloning over the network and the embedding model
are swapped out. Needs Postgres + pgvector.
"""

import os
import subprocess
from datetime import datetime, timedelta, timezone

import pytest

from tests.test_refresh import _db_rows, _git, _index, pipeline, remote  # noqa: F401

needs_db = pytest.mark.skipif(
    not os.environ.get("DATABASE_URL"),
    reason="DATABASE_URL not set (needs a Postgres+pgvector instance)",
)


@pytest.fixture
def inline_jobs(monkeypatch):
    """Run auto-refresh jobs inline (not in a thread) and record them."""
    from app import repos

    started = []

    def run_now(repo):
        started.append(repo["id"])
        repos._run_auto_job(repo)

    monkeypatch.setattr(repos, "_start_auto_job", run_now)
    monkeypatch.setattr(repos, "AUTO_REFRESH_HOURS", 24.0)
    return started


def _age(repo_id, hours, column="checked_at"):
    from app.db import get_conn

    conn = get_conn()
    conn.execute(
        f"UPDATE repos SET {column} = now() - make_interval(hours => %s) WHERE id = %s",
        (hours, repo_id),
    )
    conn.commit()
    conn.close()


def _commit_new_function(remote_path):
    (remote_path / "src" / "rate_limit.py").write_text(
        "def tokenBucketAllow(tokens, cost):\n    return tokens >= cost\n"
    )
    _git(remote_path, "add", "-A")
    _git(remote_path, "commit", "-q", "-m", "add rate limiter")
    return _git(remote_path, "rev-parse", "HEAD")


def _call(tool, **args):
    from tests.test_mcp import _call as call

    return call(tool, **args)


# ------------------------------------------------------------- core behaviour


@needs_db
def test_index_records_checked_at_and_fresh_repo_is_left_alone(pipeline, inline_jobs):  # noqa: F811
    from app import repos

    repo = _index(pipeline)
    assert repo["checked_at"] is not None
    assert repo["auto_refresh"] is True
    f = repos.ensure_fresh(repo)
    assert inline_jobs == []
    assert f["stale"] is False and f["refreshing"] is False and f["auto_refresh"] is True
    assert f["commit"] == repo["commit_sha"]


@needs_db
def test_stale_search_refreshes_in_background_and_next_search_sees_new_code(
    pipeline, remote, inline_jobs  # noqa: F811
):
    from app import repos

    repo = _index(pipeline)
    old_commit = repo["commit_sha"]
    new_commit = _commit_new_function(remote)
    _age(repo["id"], 25)

    out = _call("search_code", repo="sample_repo", query="parseConfig")
    assert inline_jobs == [repo["id"]]
    assert "background refresh just started" in out
    assert old_commit[:12] in out
    assert "src/config_loader.py" in out  # still answered

    after = repos.get_repo(repo["id"])
    assert after["status"] == "ready"
    assert after["commit_sha"] == new_commit
    assert after["last_sync"]["result"] == "updated"
    assert after["freshness"]["stale"] is False

    out = _call("search_code", repo="sample_repo", query="tokenBucketAllow")
    assert inline_jobs == [repo["id"]]  # fresh again: no second refresh
    assert "Note:" not in out
    assert out.split("\n\n")[1].startswith("[1] src/rate_limit.py")


@needs_db
def test_unchanged_remote_only_moves_checked_at(pipeline, monkeypatch, inline_jobs):  # noqa: F811
    from app import ingest, repos

    repo = _index(pipeline)
    _age(repo["id"], 30)

    def no_clone(*a):
        raise AssertionError("must not clone when HEAD is unchanged")

    monkeypatch.setattr(ingest, "clone_repo", no_clone)
    repos.ensure_fresh(repos.get_repo(repo["id"]))
    after = repos.get_repo(repo["id"])
    assert after["last_sync"]["result"] == "up_to_date"
    assert after["indexed_at"] == repo["indexed_at"]
    assert after["checked_at"] != repo["checked_at"]
    assert after["freshness"]["stale"] is False


@needs_db
def test_pinned_repo_never_auto_refreshes(pipeline, inline_jobs):  # noqa: F811
    from app import repos

    repo = _index(pipeline)
    repos.set_auto_refresh(repo["id"], False)
    _age(repo["id"], 100)

    out = _call("search_code", repo="sample_repo", query="parseConfig")
    assert inline_jobs == []
    assert "auto-refresh is off" in out
    assert repos.get_repo(repo["id"])["freshness"]["stale"] is True
    assert "auto-refresh: off" in _call("get_repo", repo="sample_repo")


@needs_db
def test_zero_hours_disables_auto_refresh(pipeline, monkeypatch, inline_jobs):  # noqa: F811
    from app import repos

    monkeypatch.setattr(repos, "AUTO_REFRESH_HOURS", 0.0)
    repo = _index(pipeline)
    _age(repo["id"], 1000)
    f = repos.ensure_fresh(repos.get_repo(repo["id"]))
    assert inline_jobs == []
    assert f["auto_refresh"] is False and f["stale"] is False and f["auto_refresh_hours"] is None


@needs_db
def test_only_one_of_many_concurrent_searches_claims_the_refresh(pipeline, monkeypatch):  # noqa: F811
    from app import repos

    monkeypatch.setattr(repos, "AUTO_REFRESH_HOURS", 24.0)
    repo = _index(pipeline)
    _age(repo["id"], 25)
    claims = [repos.claim_auto_refresh(repo["id"]) for _ in range(5)]
    assert sum(c is not None for c in claims) == 1
    assert repos.get_repo(repo["id"])["status"] == "syncing"
    # Searches keep working on the old index while it is claimed.
    hits = repos.search(repos.get_repo(repo["id"]), "parseConfig")
    assert hits[0]["file_path"] == "src/config_loader.py"


@needs_db
def test_failing_remote_is_retried_once_per_window_not_every_search(
    pipeline, remote, monkeypatch, inline_jobs  # noqa: F811
):
    from app import ingest, repos

    repo = _index(pipeline)
    _commit_new_function(remote)
    _age(repo["id"], 25)

    def broken_clone(url, repo_id):
        raise subprocess.CalledProcessError(128, ["git", "clone"], stderr=b"fatal: gone")

    monkeypatch.setattr(ingest, "clone_repo", broken_clone)
    for _ in range(3):
        repos.ensure_fresh(repos.get_repo(repo["id"]))
    assert inline_jobs == [repo["id"]]
    after = repos.get_repo(repo["id"])
    assert after["status"] == "ready"
    assert after["last_sync"]["result"] == "failed"
    assert after["commit_sha"] == repo["commit_sha"]  # old index kept


@needs_db
def test_rows_from_before_checked_at_fall_back_to_indexed_at(pipeline, inline_jobs):  # noqa: F811
    from app import repos
    from app.db import get_conn

    repo = _index(pipeline)
    conn = get_conn()
    conn.execute("UPDATE repos SET checked_at = NULL WHERE id = %s", (repo["id"],))
    conn.commit()
    conn.close()
    assert repos.get_repo(repo["id"])["freshness"]["stale"] is False
    _age(repo["id"], 48, column="indexed_at")
    f = repos.ensure_fresh(repos.get_repo(repo["id"]))
    assert f["auto_refresh_started"] is True and inline_jobs == [repo["id"]]


def test_freshness_marks_old_checks_stale_without_db(monkeypatch):
    from app import repos

    monkeypatch.setattr(repos, "AUTO_REFRESH_HOURS", 6.0)
    old = (datetime.now(timezone.utc) - timedelta(hours=7)).isoformat()
    new = (datetime.now(timezone.utc) - timedelta(hours=1)).isoformat()
    assert repos.freshness({"checked_at": old, "status": "ready"})["stale"] is True
    assert repos.freshness({"checked_at": new, "status": "ready"})["stale"] is False
    syncing = repos.freshness({"checked_at": old, "status": "syncing"})
    assert syncing["refreshing"] is True
    started = repos.freshness({"checked_at": old, "status": "syncing"}, started=True)
    assert started["auto_refresh_started"] is True and started["stale"] is False


def test_freshness_note_wording():
    from app.mcp_server import freshness_note

    assert freshness_note({"stale": False, "refreshing": False}) == ""
    note = freshness_note({
        "commit": "abcdef1234567890", "checked_at": "2026-12-01T00:00:00+00:00",
        "auto_refresh_hours": 24.0, "auto_refresh_started": True, "refreshing": True,
    })
    assert "abcdef123456" in note and "24h" in note
    assert "refresh is running" in freshness_note({"commit": "abc", "refreshing": True})


# ------------------------------------------------------------------- HTTP API


@pytest.fixture
def client(pipeline):  # noqa: F811
    from starlette.testclient import TestClient

    from app.main import app

    with TestClient(app, base_url="http://localhost:8000") as c:
        yield c


@needs_db
def test_patch_toggles_auto_refresh_and_validates(client, pipeline):  # noqa: F811
    repo = _index(pipeline)
    r = client.patch(f"/api/repos/{repo['id']}", json={"auto_refresh": False})
    assert r.status_code == 200, r.text
    assert r.json()["auto_refresh"] is False
    assert r.json()["freshness"]["auto_refresh"] is False
    assert client.get("/api/repos").json()["repos"][0]["auto_refresh"] is False
    assert client.patch(f"/api/repos/{repo['id']}", json={}).status_code == 422
    assert client.patch("/api/repos/999999", json={"auto_refresh": True}).status_code == 404
    assert client.get("/health").json()["auto_refresh_hours"] is not None


@needs_db
def test_stream_and_ask_report_freshness(client, pipeline, remote, inline_jobs, monkeypatch):  # noqa: F811
    from app import llm
    from tests.test_streaming import _parse_sse

    monkeypatch.setattr(llm, "llm_available", lambda: False)
    repo = _index(pipeline)
    r = client.post(f"/api/repos/{repo['id']}/ask", json={"question": "parseConfig"})
    assert r.json()["freshness"]["stale"] is False

    _commit_new_function(remote)
    _age(repo["id"], 25)
    r = client.post(f"/api/repos/{repo['id']}/ask/stream", json={"question": "parseConfig"})
    events = _parse_sse(r.text)
    f = events[0][1]["freshness"]
    assert events[0][0] == "sources"
    assert f["auto_refresh_started"] is True and f["commit"] == repo["commit_sha"]
    assert inline_jobs == [repo["id"]]
