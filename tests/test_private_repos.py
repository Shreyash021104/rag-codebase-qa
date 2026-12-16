"""Private repos: a server-side token, used only when the host asks for one.

The end-to-end tests run a real git smart-HTTP server (`git http-backend`
behind HTTP Basic auth) on 127.0.0.1, so the clone, the 401, the credential
helper and the refresh check are all real git. Only the embedding model is
swapped for the deterministic stand-in used elsewhere. Needs Postgres +
pgvector for the indexing tests; the parsing tests need nothing.
"""

import base64
import os
import shutil
import subprocess
import threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

import pytest

from app import git_auth

needs_db = pytest.mark.skipif(
    not os.environ.get("DATABASE_URL"),
    reason="DATABASE_URL not set (needs a Postgres+pgvector instance)",
)

FIXTURE = os.path.join(os.path.dirname(__file__), "fixtures", "sample_repo")
TOKEN = "s3cret-token-9f8e7d"
USER = "alice"


@pytest.fixture(autouse=True)
def reset_tokens():
    git_auth.configure("")
    yield
    git_auth.configure("")


# ------------------------------------------------------------ parsing (no db)


def test_parse_tokens_uses_each_hosts_token_username():
    creds = git_auth.parse_tokens(
        "github.com=ghp_a, GitLab.com=glpat-b ,bitbucket.org=c,git.corp.dev=bob:tok"
    )
    assert creds["github.com"].username == "x-access-token" and creds["github.com"].token == "ghp_a"
    assert creds["gitlab.com"].username == "oauth2" and creds["gitlab.com"].token == "glpat-b"
    assert creds["bitbucket.org"].username == "x-token-auth"
    assert (creds["git.corp.dev"].username, creds["git.corp.dev"].token) == ("bob", "tok")


def test_parse_tokens_empty_means_public_only():
    assert git_auth.parse_tokens("") == {}
    assert git_auth.parse_tokens(" , ") == {}


@pytest.mark.parametrize(
    "spec",
    ["github.com", "=zq9secret", "github.com=", "https://github.com=zq9secret",
     "github.com/org=zq9secret", "github.com=:zq9secret", "github.com=bob:"],
)
def test_parse_tokens_rejects_malformed_entries_without_echoing_secrets(spec):
    with pytest.raises(git_auth.GitTokensError) as exc:
        git_auth.parse_tokens(spec)
    assert "zq9secret" not in str(exc.value)


def test_git_env_without_a_token_only_disables_prompts():
    env = git_auth.git_env("https://github.com/a/b", base={"PATH": "/bin"})
    assert env == {"PATH": "/bin", "GIT_TERMINAL_PROMPT": "0"}


def test_git_env_scopes_the_helper_to_one_host_and_keeps_the_token_out_of_config():
    git_auth.configure(f"github.com={TOKEN}")
    env = git_auth.git_env("https://github.com/a/b", marker="/tmp/m", base={})
    assert env["GIT_CONFIG_COUNT"] == "2"
    assert env["GIT_CONFIG_KEY_0"] == "credential.helper" and env["GIT_CONFIG_VALUE_0"] == ""
    assert env["GIT_CONFIG_KEY_1"] == "credential.https://github.com.helper"
    # The token is in exactly one place: the variable only the helper reads.
    assert env["RAG_GIT_PASSWORD"] == TOKEN
    assert TOKEN not in env["GIT_CONFIG_VALUE_1"]
    assert env["RAG_GIT_AUTH_MARKER"] == "/tmp/m"
    # Another host gets nothing.
    other = git_auth.git_env("https://gitlab.com/a/b", base={})
    assert "GIT_CONFIG_COUNT" not in other and "RAG_GIT_PASSWORD" not in other


def test_git_env_drops_inherited_git_config_and_credentials():
    base = {"GIT_CONFIG_COUNT": "5", "GIT_CONFIG_KEY_4": "x", "GIT_CONFIG_VALUE_4": "y",
            "RAG_GIT_PASSWORD": "leak"}
    env = git_auth.git_env("https://github.com/a/b", base=base)
    assert not any(k.startswith("GIT_CONFIG") or k.startswith("RAG_GIT") for k in env)


def test_scrub_and_explain_failure():
    git_auth.configure(f"github.com={TOKEN}")
    assert git_auth.scrub(f"bad {TOKEN} here") == "bad *** here"
    rejected = git_auth.explain_failure("https://github.com/a/b", "fatal: Authentication failed")
    assert "rejected the token" in rejected
    git_auth.configure("")
    nologin = git_auth.explain_failure(
        "https://github.com/a/b", "fatal: could not read Username for 'https://github.com'"
    )
    assert "GIT_TOKENS=github.com=" in nologin
    assert git_auth.explain_failure("https://github.com/a/b", "fatal: early EOF") == "fatal: early EOF"


def test_url_with_credentials_points_at_git_tokens():
    from app.repos import RepoError, validate_repo_url

    with pytest.raises(RepoError) as exc:
        validate_repo_url("https://x:ghp_abc@github.com/a/b", ["github.com"])
    assert "GIT_TOKENS" in str(exc.value)


# ------------------------------------------- a real git server with Basic auth


def _git(cwd, *args):
    return subprocess.run(
        ["git", "-c", "user.name=t", "-c", "user.email=t@t", *args],
        cwd=cwd, check=True, capture_output=True, text=True,
    ).stdout.strip()


class _GitHandler(BaseHTTPRequestHandler):
    """Smart-HTTP via `git http-backend` (CGI). Paths under /private/ need
    Basic auth with USER:TOKEN; /public/ is open. Counts logins seen."""

    root = ""
    auth_seen: list = []

    def log_message(self, *args):  # keep test output quiet
        pass

    def _serve(self):
        path, _, query = self.path.partition("?")
        if path.startswith("/private/"):
            given = self.headers.get("Authorization", "")
            want = "Basic " + base64.b64encode(f"{USER}:{TOKEN}".encode()).decode()
            if given:
                type(self).auth_seen.append(given == want)
            if given != want:
                self.send_response(401)
                self.send_header("WWW-Authenticate", 'Basic realm="git"')
                self.send_header("Content-Length", "0")
                self.end_headers()
                return
        length = int(self.headers.get("Content-Length") or 0)
        body = self.rfile.read(length) if length else b""
        env = {
            **os.environ,
            "GIT_PROJECT_ROOT": self.root,
            "GIT_HTTP_EXPORT_ALL": "1",
            "REQUEST_METHOD": self.command,
            "PATH_INFO": path,
            "QUERY_STRING": query,
            "CONTENT_TYPE": self.headers.get("Content-Type", ""),
            "CONTENT_LENGTH": str(len(body)),
            "REMOTE_USER": USER,
            "REMOTE_ADDR": "127.0.0.1",
        }
        if self.headers.get("Git-Protocol"):
            env["GIT_PROTOCOL"] = self.headers["Git-Protocol"]
        if self.headers.get("Content-Encoding"):
            env["HTTP_CONTENT_ENCODING"] = self.headers["Content-Encoding"]
        out = subprocess.run(
            ["git", "http-backend"], input=body, env=env, capture_output=True, check=False
        ).stdout
        head, _, payload = out.partition(b"\r\n\r\n")
        status = 200
        headers = []
        for line in head.decode("latin-1").split("\r\n"):
            name, _, value = line.partition(":")
            if name.lower() == "status":
                status = int(value.strip().split()[0])
            elif name:
                headers.append((name, value.strip()))
        self.send_response(status)
        for name, value in headers:
            self.send_header(name, value)
        self.send_header("Content-Length", str(len(payload)))
        self.end_headers()
        self.wfile.write(payload)

    do_GET = _serve
    do_POST = _serve


@pytest.fixture
def git_server(tmp_path):
    """Two bare repos with the fixture's content: /private/app.git and /public/app.git."""
    work = tmp_path / "work"
    shutil.copytree(FIXTURE, work)
    _git(work, "init", "-q", "-b", "main")
    _git(work, "add", "-A")
    _git(work, "commit", "-q", "-m", "init")
    root = tmp_path / "srv"
    for kind in ("private", "public"):
        (root / kind).mkdir(parents=True)
        subprocess.run(["git", "clone", "-q", "--bare", str(work), str(root / kind / "app.git")],
                       check=True)
    handler = type("H", (_GitHandler,), {"root": str(root), "auth_seen": []})
    server = ThreadingHTTPServer(("127.0.0.1", 0), handler)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    base = f"http://127.0.0.1:{server.server_address[1]}"
    yield {"base": base, "work": work, "root": root, "handler": handler}
    server.shutdown()


@pytest.fixture
def db_pipeline(monkeypatch, tmp_path):
    from app import db, ingest, retrieval
    from tests.test_mcp import _fake_embed

    monkeypatch.setattr(ingest, "CLONE_DIR", str(tmp_path / "clones"))
    monkeypatch.setattr(ingest, "embed_passages", _fake_embed)
    monkeypatch.setattr(retrieval, "embed_query", lambda q: _fake_embed([q])[0])
    db.init_schema()
    conn = db.get_conn()
    conn.execute("TRUNCATE repos RESTART IDENTITY CASCADE")
    conn.commit()
    conn.close()
    retrieval._bm25_cache.clear()


def _add_repo(url):
    # create_repo() only allows https on allowlisted hosts; the local test
    # server is plain http on 127.0.0.1, so insert the row directly.
    from app.db import get_conn

    conn = get_conn()
    repo_id = conn.execute(
        "INSERT INTO repos (url, name) VALUES (%s, 'app') RETURNING id", (url,)
    ).fetchone()[0]
    conn.commit()
    conn.close()
    return repo_id


def _row_text(repo_id):
    from app.db import get_conn

    conn = get_conn()
    row = conn.execute("SELECT r::text FROM repos r WHERE id = %s", (repo_id,)).fetchone()[0]
    conn.close()
    return row


def test_real_git_private_clone_fails_without_token_and_works_with_it(git_server, tmp_path):
    from app import ingest

    url = f"{git_server['base']}/private/app.git"
    with pytest.raises(subprocess.CalledProcessError):
        ingest.clone_repo(url, 1)
    assert not ingest.used_credentials(1)

    git_auth.configure(f"127.0.0.1={USER}:{TOKEN}")
    calls = []
    real_run = subprocess.run

    def spy(args, **kw):
        calls.append(args)
        return real_run(args, **kw)

    ingest.subprocess.run = spy
    try:
        dest = ingest.clone_repo(url, 2)
    finally:
        ingest.subprocess.run = real_run
    assert os.path.exists(os.path.join(dest, "src", "retry.py"))
    assert ingest.used_credentials(2) is True
    assert ingest.used_credentials(2) is False  # marker is consumed
    # The token never appears in a command line or in the clone's config.
    assert all(TOKEN not in " ".join(map(str, a)) for a in calls)
    with open(os.path.join(dest, ".git", "config")) as f:
        assert TOKEN not in f.read()
    shutil.rmtree(dest)
    assert ingest.remote_head(url) == _git(git_server["work"], "rev-parse", "HEAD")


def test_real_git_public_repo_never_uses_the_token(git_server):
    from app import ingest

    git_auth.configure(f"127.0.0.1={USER}:{TOKEN}")
    dest = ingest.clone_repo(f"{git_server['base']}/public/app.git", 3)
    assert ingest.used_credentials(3) is False
    assert git_server["handler"].auth_seen == []
    shutil.rmtree(dest)


@needs_db
def test_index_private_repo_marks_it_private_and_stores_no_token(git_server, db_pipeline):
    from app import ingest, repos

    git_auth.configure(f"127.0.0.1={USER}:{TOKEN}")
    url = f"{git_server['base']}/private/app.git"
    repo_id = _add_repo(url)
    stats = ingest.sync_repo(repo_id, url, refresh=False)
    assert stats["result"] == "indexed" and stats["private"] is True, stats
    repo = repos.get_repo(repo_id)
    assert repo["status"] == "ready" and repo["private"] is True
    assert TOKEN not in _row_text(repo_id)
    hits = repos.search(repo, "retry with backoff")
    assert hits and any(h["file_path"].startswith("src/") for h in hits)

    # Refresh of an unchanged private repo: authenticated ls-remote, no clone.
    stats = ingest.sync_repo(repo_id, url, refresh=True)
    assert stats["result"] == "up_to_date", stats
    assert repos.get_repo(repo_id)["private"] is True

    # A new commit on the private remote is picked up incrementally.
    work = git_server["work"]
    (work / "src" / "limits.py").write_text("def tokenBucketAllow(tokens, cost):\n    return tokens >= cost\n")
    _git(work, "add", "-A")
    _git(work, "commit", "-q", "-m", "add limiter")
    _git(work, "push", "-q", str(git_server["root"] / "private" / "app.git"), "main")
    stats = ingest.sync_repo(repo_id, url, refresh=True)
    assert stats["result"] == "updated" and stats["files_added"] == 1, stats


@needs_db
def test_private_repo_without_token_fails_with_advice(git_server, db_pipeline):
    from app import ingest, repos

    url = f"{git_server['base']}/private/app.git"
    repo_id = _add_repo(url)
    ingest.sync_repo(repo_id, url, refresh=False)
    repo = repos.get_repo(repo_id)
    assert repo["status"] == "failed"
    assert "GIT_TOKENS=127.0.0.1=" in repo["error"], repo["error"]
    assert repo["private"] is False


@needs_db
def test_wrong_token_is_reported_and_never_stored(git_server, db_pipeline):
    from app import ingest, repos

    wrong = "wrong-token-123abc"
    git_auth.configure(f"127.0.0.1={USER}:{wrong}")
    url = f"{git_server['base']}/private/app.git"
    repo_id = _add_repo(url)
    ingest.sync_repo(repo_id, url, refresh=False)
    repo = repos.get_repo(repo_id)
    assert repo["status"] == "failed"
    assert "rejected the token" in repo["error"], repo["error"]
    assert wrong not in _row_text(repo_id)
    assert git_server["handler"].auth_seen == [False]


@needs_db
def test_health_and_mcp_report_private_hosts_but_never_tokens(git_server, db_pipeline):
    from fastapi.testclient import TestClient

    from app.main import app
    from tests.test_mcp import _call

    git_auth.configure(f"github.com={TOKEN},127.0.0.1={USER}:{TOKEN}")
    with TestClient(app) as client:
        health = client.get("/health").json()
    assert health["private_repo_hosts"] == ["127.0.0.1", "github.com"]
    assert TOKEN not in str(health)

    url = f"{git_server['base']}/private/app.git"
    from app import ingest

    repo_id = _add_repo(url)
    ingest.sync_repo(repo_id, url, refresh=False)
    listing = _call("list_repos")
    assert "(private)" in listing and "Private repos can be indexed on: 127.0.0.1, github.com" in listing
    assert "private=true" in _call("get_repo", repo=str(repo_id))
    assert TOKEN not in listing
