"""Repo operations shared by the REST API and the MCP server.

Both front doors (the web UI's JSON API and the MCP endpoint that AI coding
agents talk to) need the same four things: validate a git URL, start
indexing, look repos up, and answer a question. Keeping that logic here means
a fix (say, to URL validation) can't land in one door and miss the other.
"""

import fnmatch
import logging
import threading
import time
from collections.abc import Iterator
from dataclasses import dataclass, field
from datetime import datetime, timedelta, timezone
from urllib.parse import quote, urlsplit

from . import ingest, llm, retrieval
from .chunker import EXTENSION_LANGUAGES
from .config import (
    ALLOWED_GIT_HOSTS,
    AUTO_REFRESH_HOURS,
    AUTO_REFRESH_MAX_JOBS,
    FUSED_TOP_K,
)
from .db import get_conn

log = logging.getLogger(__name__)

REPO_COLUMNS = (
    "id, url, name, status, error, chunk_count, indexed_at, commit_sha, last_sync, "
    "auto_refresh, checked_at, private"
)

# Statuses in which the repo has a complete index that can be searched.
# "syncing" = a refresh is running; the previous index stays live until the
# refresh swaps in the new one in a single transaction.
SEARCHABLE = ("ready", "syncing")
# Statuses of a first index still in progress.
INDEXING = ("pending", "cloning", "chunking", "embedding")


class RepoError(Exception):
    """A caller mistake we can explain (bad URL, unknown repo, not ready)."""

    def __init__(self, message: str, status_code: int = 400):
        super().__init__(message)
        self.status_code = status_code


@dataclass
class AskResult:
    question: str
    answer: str | None
    llm_configured: bool
    sources: list[dict]
    freshness: dict = field(default_factory=dict)

    def to_dict(self) -> dict:
        return {
            "question": self.question,
            "answer": self.answer,
            "llm_configured": self.llm_configured,
            "sources": self.sources,
            "freshness": self.freshness,
        }


def validate_repo_url(url: str, allowed_hosts: list[str] | None = None) -> str:
    """Return a cleaned clone URL, or raise RepoError explaining why not.

    Rules: https only, no embedded credentials (they would be stored in the
    database and shown in the UI; private repos use GIT_TOKENS on the server
    instead), and the host must be on the allowlist so the server can't be
    pointed at internal addresses.
    """
    allowed = ALLOWED_GIT_HOSTS if allowed_hosts is None else allowed_hosts
    url = (url or "").strip()
    parts = urlsplit(url)
    if parts.scheme != "https":
        raise RepoError("Only https git URLs are supported")
    if parts.username or parts.password:
        raise RepoError(
            "Remove credentials from the URL. For private repos, the server admin sets "
            "GIT_TOKENS (host=token) instead, so the token never lands in the database"
        )
    host = (parts.hostname or "").lower()
    if not host:
        raise RepoError("URL has no host")
    if "*" not in allowed and host not in allowed:
        raise RepoError(
            f"Host '{host}' is not allowed. Allowed hosts: {', '.join(allowed)} "
            "(set ALLOWED_GIT_HOSTS to change this)"
        )
    path = parts.path.rstrip("/")
    if path.count("/") < 2:
        raise RepoError("URL should look like https://host/owner/repo")
    if parts.query or parts.fragment:
        raise RepoError("URL must not contain a query string or fragment")
    return f"https://{parts.netloc}{path}"


def repo_name(url: str) -> str:
    return url.rstrip("/").removesuffix(".git").split("/")[-1]


def row_to_dict(row) -> dict:
    return {
        "id": row[0],
        "url": row[1],
        "name": row[2],
        "status": row[3],
        "error": row[4],
        "chunk_count": row[5],
        "indexed_at": row[6].isoformat() if row[6] else None,
        "commit_sha": row[7],
        "last_sync": row[8],
        "auto_refresh": row[9],
        "checked_at": row[10].isoformat() if row[10] else None,
        "private": row[11],
    }


def create_repo(url: str) -> dict:
    """Validate and record a repo. Indexing is started by the caller."""
    clean = validate_repo_url(url)
    conn = get_conn()
    try:
        row = conn.execute(
            f"INSERT INTO repos (url, name) VALUES (%s, %s) RETURNING {REPO_COLUMNS}",
            (clean, repo_name(clean)),
        ).fetchone()
        conn.commit()
    finally:
        conn.close()
    return row_to_dict(row)


def start_indexing_in_thread(repo: dict) -> None:
    # The REST API uses FastAPI's BackgroundTasks; MCP tool calls have no such
    # hook, so they hand the job to a daemon thread. index_repo records its
    # own progress and failures in the repos table either way.
    threading.Thread(
        target=ingest.index_repo, args=(repo["id"], repo["url"]), daemon=True
    ).start()


def claim_refresh(repo_id: int) -> tuple[dict, str]:
    """Mark a repo as being refreshed and say which job to run.

    The status change is a single conditional UPDATE, so two clicks (or a
    click and an agent's refresh_repo call) can't start two jobs on the same
    repo: only the first one matches the WHERE clause.

    - ready  -> syncing: incremental refresh; searches keep working meanwhile.
    - failed -> pending: the first index never finished, so retry it in full.
    Returns (repo, job) where job is "refresh" or "index".
    """
    conn = get_conn()
    try:
        row = conn.execute(
            f"""UPDATE repos
                SET status = CASE WHEN status = 'ready' THEN 'syncing' ELSE 'pending' END
                WHERE id = %s AND status IN ('ready', 'failed')
                RETURNING {REPO_COLUMNS}""",
            (repo_id,),
        ).fetchone()
        conn.commit()
    finally:
        conn.close()
    if row is None:
        current = get_repo(repo_id)  # raises 404 if it doesn't exist
        raise RepoError(
            f"Repo is busy (status: {current['status']}); try again when it finishes", 409
        )
    repo = row_to_dict(row)
    return repo, ("refresh" if repo["status"] == "syncing" else "index")


def delete_repo(repo_id: int) -> dict:
    """Remove a repo and everything indexed for it (chunks, file text).

    Only a repo at rest (ready or failed) can be removed: a running clone or
    refresh would otherwise write rows for a repo that no longer exists. The
    status check and the delete are one statement, so a refresh that starts
    at the same moment either wins (and this returns 409) or never starts.
    """
    conn = get_conn()
    try:
        row = conn.execute(
            f"DELETE FROM repos WHERE id = %s AND status IN ('ready', 'failed') "
            f"RETURNING {REPO_COLUMNS}",
            (repo_id,),
        ).fetchone()
        conn.commit()
    finally:
        conn.close()
    if row is None:
        current = get_repo(repo_id)  # raises 404 if it doesn't exist
        raise RepoError(
            f"Repo is busy (status: {current['status']}); remove it when that finishes", 409
        )
    retrieval._bm25_cache.pop(repo_id, None)
    ingest.remove_clone(repo_id)
    return row_to_dict(row)


def recover_interrupted_jobs() -> None:
    """Called at startup. Indexing jobs run inside the server process, so a
    restart kills any that were in flight and their status would otherwise
    say "syncing" or "embedding" forever. A refresh that died never committed
    its swap, so the old index is intact: back to ready. A first index that
    died has nothing usable: mark it failed so Refresh can retry it."""
    conn = get_conn()
    try:
        conn.execute("UPDATE repos SET status = 'ready' WHERE status = 'syncing'")
        conn.execute(
            "UPDATE repos SET status = 'failed', error = 'Interrupted by a server restart; "
            "click Refresh to retry' WHERE status = ANY(%s)",
            (list(INDEXING),),
        )
        conn.commit()
    finally:
        conn.close()


def run_job(repo: dict, job: str) -> None:
    fn = ingest.refresh_repo if job == "refresh" else ingest.index_repo
    fn(repo["id"], repo["url"])


def start_refresh_in_thread(repo_id: int) -> dict:
    repo, job = claim_refresh(repo_id)
    threading.Thread(target=run_job, args=(repo, job), daemon=True).start()
    return repo


# ---------- auto-refresh (stale-on-search) ----------
#
# The same pattern Context7 uses for its library docs: nothing polls in the
# background. When a repo is actually searched and its last check against the
# remote is older than AUTO_REFRESH_HOURS, that search starts an incremental
# refresh in the background and is answered from the current index right
# away. The next search after the refresh lands sees the new commit. Repos
# nobody uses are never checked, so an idle server makes no requests.

# Caps how many auto-refreshes clone and embed at once. A claimed repo whose
# job is waiting here shows "syncing" and stays searchable on its old index.
_auto_slots = threading.BoundedSemaphore(AUTO_REFRESH_MAX_JOBS)


def _run_auto_job(repo: dict) -> None:
    with _auto_slots:
        run_job(repo, "refresh")


def _start_auto_job(repo: dict) -> None:
    # A module-level hook so tests can run the job inline instead of in a thread.
    threading.Thread(target=_run_auto_job, args=(repo,), daemon=True).start()


def _parse_time(iso: str | None) -> datetime | None:
    return datetime.fromisoformat(iso) if iso else None


def freshness(repo: dict, started: bool = False) -> dict:
    """How current a repo's index is, for the UI, the API and MCP replies.

    `checked_at` is the last time the index was compared with the remote
    (older rows fall back to indexed_at). `stale` means it is past the
    auto-refresh window. `refreshing` means a refresh is running now, and
    `auto_refresh_started` that this very request started it.
    """
    checked = _parse_time(repo.get("checked_at")) or _parse_time(repo.get("indexed_at"))
    hours = AUTO_REFRESH_HOURS
    stale = bool(
        hours > 0 and checked and datetime.now(timezone.utc) - checked > timedelta(hours=hours)
    )
    return {
        "commit": repo.get("commit_sha"),
        "checked_at": checked.isoformat() if checked else None,
        "auto_refresh": bool(repo.get("auto_refresh", True)) and hours > 0,
        "auto_refresh_hours": hours if hours > 0 else None,
        "stale": stale and not started,
        "refreshing": started or repo.get("status") == "syncing",
        "auto_refresh_started": started,
    }


def claim_auto_refresh(repo_id: int) -> dict | None:
    """Claim a stale repo for a background refresh, or return None.

    One conditional UPDATE decides it, so when ten agents search the same
    stale repo at once exactly one refresh starts: the first UPDATE flips the
    status to 'syncing' and the other nine no longer match `status = 'ready'`.
    """
    hours = AUTO_REFRESH_HOURS
    if hours <= 0:
        return None
    conn = get_conn()
    try:
        row = conn.execute(
            f"""UPDATE repos SET status = 'syncing'
                WHERE id = %s AND status = 'ready' AND auto_refresh
                  AND COALESCE(checked_at, indexed_at) < now() - make_interval(secs => %s)
                RETURNING {REPO_COLUMNS}""",
            (repo_id, hours * 3600),
        ).fetchone()
        conn.commit()
    finally:
        conn.close()
    return row_to_dict(row) if row else None


def ensure_fresh(repo: dict) -> dict:
    """Called on every search/ask. Starts a background refresh if the repo
    is stale and auto-refresh is on; never blocks the caller on git or the
    embedder. Returns the freshness dict to send back with the results."""
    claimed = None
    if repo.get("status") == "ready" and repo.get("auto_refresh", True):
        claimed = claim_auto_refresh(repo["id"])
    if claimed:
        log.info("auto-refresh started for repo %s (%s)", repo["id"], repo["name"])
        _start_auto_job(claimed)
        return freshness(claimed, started=True)
    return freshness(repo)


def set_auto_refresh(repo_id: int, enabled: bool) -> dict:
    """Turn auto-refresh on or off for one repo. Off pins the index to the
    commit it has now (useful when you are studying a specific version)."""
    conn = get_conn()
    try:
        row = conn.execute(
            f"UPDATE repos SET auto_refresh = %s WHERE id = %s RETURNING {REPO_COLUMNS}",
            (bool(enabled), repo_id),
        ).fetchone()
        conn.commit()
    finally:
        conn.close()
    if row is None:
        raise RepoError("Repo not found", 404)
    return row_to_dict(row)


def list_repos() -> list[dict]:
    conn = get_conn()
    try:
        rows = conn.execute(f"SELECT {REPO_COLUMNS} FROM repos ORDER BY created_at DESC").fetchall()
    finally:
        conn.close()
    return [{**r, "freshness": freshness(r)} for r in map(row_to_dict, rows)]


def get_repo(repo_id: int) -> dict:
    conn = get_conn()
    try:
        row = conn.execute(f"SELECT {REPO_COLUMNS} FROM repos WHERE id = %s", (repo_id,)).fetchone()
    finally:
        conn.close()
    if row is None:
        raise RepoError("Repo not found", 404)
    repo = row_to_dict(row)
    repo["freshness"] = freshness(repo)
    return repo


def resolve_repo(ref: str | int) -> dict:
    """Find a repo by id, name ("flask"), owner/name ("pallets/flask") or URL.

    AI agents don't know our numeric ids, so MCP tools accept whatever the
    agent naturally has. When several rows match (the same repo indexed twice),
    the most recent ready one wins.
    """
    text = str(ref).strip()
    if text.isdigit():
        return get_repo(int(text))
    needle = text.lower().rstrip("/").removesuffix(".git")
    repos = list_repos()  # newest first
    matches = [
        r
        for r in repos
        if r["url"].lower().rstrip("/").removesuffix(".git") == needle
        or r["name"].lower() == needle
        or r["url"].lower().rstrip("/").removesuffix(".git").endswith("/" + needle)
    ]
    if not matches:
        raise RepoError(f"No indexed repo matches '{text}'. Use list_repos to see what exists.", 404)
    ready = [r for r in matches if r["status"] in SEARCHABLE]
    return (ready or matches)[0]


def source_url(repo_url: str, commit: str | None, path: str, start: int, end: int) -> str | None:
    """Link to the cited lines on the code host, pinned to the indexed commit.

    Pinning to the commit (not a branch) means the link shows exactly the
    code the answer was based on, even after the repo moves on. Before the
    first sync has recorded a commit we fall back to HEAD. Hosts we don't
    know the URL scheme for get no link (None).
    """
    parts = urlsplit(repo_url)
    host = (parts.hostname or "").lower()
    base = f"https://{parts.netloc}{parts.path.rstrip('/').removesuffix('.git')}"
    ref = commit or "HEAD"
    path = quote(path)
    if host == "github.com":
        return f"{base}/blob/{ref}/{path}#L{start}-L{end}"
    if host == "gitlab.com":
        return f"{base}/-/blob/{ref}/{path}#L{start}-{end}"
    if host == "codeberg.org":
        return f"{base}/src/commit/{ref}/{path}#L{start}-L{end}"
    if host == "bitbucket.org":
        return f"{base}/src/{ref}/{path}#lines-{start}:{end}"
    return None


def _to_source(repo: dict, c: retrieval.RetrievedChunk) -> dict:
    return {
        "file_path": c.file_path,
        "start_line": c.start_line,
        "end_line": c.end_line,
        "symbol": c.symbol,
        "content": c.content,
        "url": source_url(repo["url"], repo.get("commit_sha"), c.file_path, c.start_line, c.end_line),
    }


def _require_ready(repo: dict) -> None:
    if repo["status"] not in SEARCHABLE:
        detail = f" ({repo['error']})" if repo["status"] == "failed" and repo["error"] else ""
        raise RepoError(f"Repo is not ready yet (status: {repo['status']}){detail}", 409)


# ---------- search filters and cross-repo search ----------

# Languages a filter can name: the chunker's own names, plus the file
# extensions people actually type ("py", "ts"). Markdown, YAML and other
# text files are indexed without a language, so filter those by path
# ("*.md", "docs/").
LANGUAGES = sorted(set(EXTENSION_LANGUAGES.values()))
_LANGUAGE_ALIASES = {ext.lstrip("."): lang for ext, lang in EXTENSION_LANGUAGES.items()}
_LANGUAGE_ALIASES.update({"js": "javascript", "ts": "typescript", "golang": "go",
                          "c#": "csharp", "c++": "cpp", "shell": "bash", "sh": "bash"})
MAX_FILTER_PATTERNS = 10
MAX_PATTERN_CHARS = 200
MAX_SEARCH_RESULTS = 20


def _split(value: str | list[str] | None) -> list[str]:
    if value is None:
        return []
    items = value if isinstance(value, list) else str(value).split(",")
    return [i.strip() for i in items if i and i.strip()]


def parse_filters(
    path: str | list[str] | None = None,
    exclude: str | list[str] | None = None,
    language: str | list[str] | None = None,
) -> retrieval.SearchFilter:
    """Build a SearchFilter from what a caller typed. Each argument is a
    comma-separated string or a list: path="src/**,lib/", exclude="*_test.go",
    language="py,ts". Raises RepoError on anything we cannot honour, so the
    caller hears about a typo instead of getting silently unfiltered results."""
    paths, excludes = _split(path), _split(exclude)
    for pats in (paths, excludes):
        if len(pats) > MAX_FILTER_PATTERNS:
            raise RepoError(f"At most {MAX_FILTER_PATTERNS} path patterns per filter")
        for p in pats:
            if len(p) > MAX_PATTERN_CHARS:
                raise RepoError(f"Path pattern longer than {MAX_PATTERN_CHARS} characters")
    languages: list[str] = []
    for raw in _split(language):
        name = raw.lower()
        name = _LANGUAGE_ALIASES.get(name, name)
        if name not in LANGUAGES:
            raise RepoError(
                f"Unknown language '{raw}'. Use one of: {', '.join(LANGUAGES)}. "
                "Docs and config files have no language; filter them by path (\"*.md\")."
            )
        if name not in languages:
            languages.append(name)
    return retrieval.SearchFilter(paths=paths, exclude=excludes, languages=languages)


def _top_k(limit: int | None) -> int:
    if limit is None:
        return FUSED_TOP_K
    return max(1, min(int(limit), MAX_SEARCH_RESULTS))


def search(
    repo: dict,
    query: str,
    limit: int | None = None,
    filters: retrieval.SearchFilter | None = None,
) -> list[dict]:
    """Ranked sources for a query. Does not trigger auto-refresh by itself;
    front doors call ensure_fresh() first so they can tell the user."""
    _require_ready(repo)
    query = (query or "").strip()
    if not query:
        raise RepoError("Question must not be empty")
    chunks = retrieval.search(repo["id"], query, filters, top_k=_top_k(limit))
    return [_to_source(repo, c) for c in chunks]


def resolve_scope(refs: str | list[str] | None) -> list[dict]:
    """The repos a cross-repo search covers.

    None, "", "*" or "all" means every searchable repo. Otherwise a list (or
    comma-separated string) of ids, names, owner/name or URLs, each resolved
    like resolve_repo. Asking for a repo that exists but is still indexing is
    an error, so an agent is not told "nothing found" about code it never
    searched.
    """
    wanted = _split(refs)
    if not wanted or any(w.lower() in ("*", "all") for w in wanted):
        scope = [r for r in list_repos() if r["status"] in SEARCHABLE]
        if not scope:
            raise RepoError("No indexed repo is ready to search yet. Index one first.", 409)
        return scope
    scope: list[dict] = []
    for ref in wanted:
        repo = resolve_repo(ref)
        _require_ready(repo)
        if all(r["id"] != repo["id"] for r in scope):
            scope.append(repo)
    return scope


def search_many(
    refs: str | list[str] | None,
    query: str,
    limit: int | None = None,
    filters: retrieval.SearchFilter | None = None,
) -> dict:
    """One ranked list across several repos (all ready repos by default).

    Each source carries the repo it came from. Stale repos start their
    background refresh like a single-repo search does; the freshness notes
    come back per repo for the ones that have something to say.
    """
    query = (query or "").strip()
    if not query:
        raise RepoError("Query must not be empty")
    scope = resolve_scope(refs)
    notes = {}
    for repo in scope:
        fresh = ensure_fresh(repo)
        if fresh.get("auto_refresh_started") or fresh.get("refreshing") or fresh.get("stale"):
            notes[repo["name"]] = fresh
    by_id = {r["id"]: r for r in scope}
    chunks = retrieval.search(list(by_id), query, filters, top_k=_top_k(limit))
    sources = []
    for c in chunks:
        repo = by_id[c.repo_id]
        sources.append({**_to_source(repo, c), "repo": repo["name"], "repo_id": repo["id"]})
    return {
        "query": query,
        "repos": [{"id": r["id"], "name": r["name"], "commit": r.get("commit_sha")} for r in scope],
        "filters": filters.to_dict() if filters else None,
        "sources": sources,
        "freshness": notes,
    }


def ask(repo: dict, question: str, filters: retrieval.SearchFilter | None = None) -> AskResult:
    _require_ready(repo)
    question = (question or "").strip()
    if not question:
        raise RepoError("Question must not be empty")
    fresh = ensure_fresh(repo)
    chunks = retrieval.search(repo["id"], question, filters)
    sources = [_to_source(repo, c) for c in chunks]
    answer = None
    if chunks and llm.llm_available():
        answer = llm.synthesize_answer(question, chunks)
    return AskResult(question, answer, llm.llm_available(), sources, fresh)


def ask_stream(
    repo: dict, question: str, filters: retrieval.SearchFilter | None = None
) -> Iterator[tuple[str, dict]]:
    """Answer a question as a stream of (event, data) pairs for the web UI.

    Order: one "sources" event as soon as retrieval finishes (so the user can
    start reading the cited code while the model is still writing), then
    "token" events with pieces of the answer, then exactly one of "done" or
    "error". With no LLM key there are no tokens: sources, then done.

    Bad input (unknown repo, not ready, empty question) raises RepoError
    here, before anything is sent, so the API can still answer with a normal
    4xx status instead of a stream that starts and then fails.
    """
    _require_ready(repo)
    question = (question or "").strip()
    if not question:
        raise RepoError("Question must not be empty")
    return _ask_events(repo, question, filters)


def _ask_events(
    repo: dict, question: str, filters: retrieval.SearchFilter | None = None
) -> Iterator[tuple[str, dict]]:
    started = time.perf_counter()

    def ms() -> int:
        return round((time.perf_counter() - started) * 1000)

    fresh = ensure_fresh(repo)
    chunks = retrieval.search(repo["id"], question, filters)
    has_llm = llm.llm_available()
    yield "sources", {
        "question": question,
        "llm_configured": has_llm,
        "sources": [_to_source(repo, c) for c in chunks],
        "retrieval_ms": ms(),
        "freshness": fresh,
    }
    if not chunks or not has_llm:
        yield "done", {"answer_chars": 0, "usage": None, "first_token_ms": None, "total_ms": ms()}
        return

    usage: dict = {}
    first_token_ms = None
    chars = 0
    try:
        for piece in llm.stream_answer(question, chunks, usage):
            if first_token_ms is None:
                first_token_ms = ms()
            chars += len(piece)
            yield "token", {"text": piece}
    except Exception as exc:  # provider down, bad key, rate limit, network
        # Log the details for the operator; send the user only the error
        # type, so nothing from the request (headers, keys) can leak.
        log.exception("LLM stream failed for repo %s", repo["id"])
        yield "error", {
            "message": f"The answer could not be finished ({type(exc).__name__}). "
            "The sources above are still valid.",
            "answer_chars": chars,
        }
        return
    yield "done", {
        "answer_chars": chars,
        "usage": usage or None,
        "first_token_ms": first_token_ms,
        "total_ms": ms(),
    }


# ---------- reading files (MCP read_file / list_files, web UI file viewer) ----------

# Most lines one read returns. An agent that asks for a whole 5,000-line file
# would otherwise flood its own context window; it can page with start_line.
# 500 matches what Sourcebot's read_file allows per call.
MAX_READ_LINES = 500
MAX_LIST_FILES = 500


def list_files(repo: dict, pattern: str | None = None, limit: int = 200) -> dict:
    """Indexed file paths with their line counts, optionally filtered by a
    glob ("*.py", "src/**/test_*"). Matching is on the whole path, and a
    pattern with no "/" also matches the file name alone, so "*.py" finds
    Python files at any depth."""
    _require_ready(repo)
    pattern = (pattern or "").strip()
    limit = max(1, min(int(limit), MAX_LIST_FILES))
    conn = get_conn()
    try:
        rows = conn.execute(
            "SELECT file_path, line_count FROM repo_files WHERE repo_id = %s ORDER BY file_path",
            (repo["id"],),
        ).fetchall()
    finally:
        conn.close()

    def matches(path: str) -> bool:
        if not pattern:
            return True
        if fnmatch.fnmatchcase(path, pattern):
            return True
        return "/" not in pattern and fnmatch.fnmatchcase(path.rsplit("/", 1)[-1], pattern)

    hits = [{"path": r[0], "lines": r[1]} for r in rows if matches(r[0])]
    return {
        "repo": repo["name"],
        "commit": repo.get("commit_sha"),
        "pattern": pattern or None,
        "total": len(hits),
        "truncated": len(hits) > limit,
        "files": hits[:limit],
    }


def read_file(
    repo: dict, path: str, start_line: int | None = None, end_line: int | None = None
) -> dict:
    """Lines start_line..end_line (1-indexed, inclusive) of an indexed file,
    exactly as it was at the indexed commit.

    Reads come from the database, never the filesystem, so a path like
    "../../etc/passwd" is just a file name that isn't indexed. At most
    MAX_READ_LINES lines come back; `truncated` and `next_start_line` tell
    the caller how to read on.
    """
    _require_ready(repo)
    path = (path or "").strip().lstrip("/").removeprefix("./")
    if not path:
        raise RepoError("Path must not be empty")
    conn = get_conn()
    try:
        row = conn.execute(
            "SELECT content, line_count FROM repo_files WHERE repo_id = %s AND file_path = %s",
            (repo["id"], path),
        ).fetchone()
        suggestions = []
        if row is None:
            name = path.rsplit("/", 1)[-1]
            suggestions = [
                r[0]
                for r in conn.execute(
                    "SELECT file_path FROM repo_files WHERE repo_id = %s "
                    "AND (file_path = %s OR file_path LIKE %s) ORDER BY length(file_path) LIMIT 5",
                    (repo["id"], name, "%/" + name.replace("%", r"\%").replace("_", r"\_")),
                ).fetchall()
            ]
    finally:
        conn.close()
    if row is None:
        hint = f" Did you mean: {', '.join(suggestions)}?" if suggestions else (
            " Use list_files to see indexed paths."
        )
        raise RepoError(f"File '{path}' is not in the index of {repo['name']}.{hint}", 404)
    content, _ = row
    if content is None:
        raise RepoError(
            "This repo was indexed before file text was stored. Refresh it once "
            "(Refresh button or refresh_repo) to enable reading files.",
            409,
        )
    lines = content.splitlines()
    total = len(lines)
    start = 1 if start_line is None else int(start_line)
    if start < 1:
        raise RepoError("start_line must be 1 or more")
    if total and start > total:
        raise RepoError(f"start_line {start} is past the end of {path} ({total} lines)")
    end = total if end_line is None else int(end_line)
    if total == 0:
        end = 0
    elif end < start:
        raise RepoError("end_line must not be before start_line")
    end = min(end, total, start + MAX_READ_LINES - 1)
    truncated = end < total and (end_line is None or end < int(end_line))
    return {
        "repo": repo["name"],
        "path": path,
        "commit": repo.get("commit_sha"),
        "start_line": start if total else 0,
        "end_line": end,
        "total_lines": total,
        "truncated": truncated,
        "next_start_line": end + 1 if truncated else None,
        "content": "\n".join(lines[start - 1 : end]),
        "url": source_url(repo["url"], repo.get("commit_sha"), path, max(start, 1), max(end, 1)),
    }
