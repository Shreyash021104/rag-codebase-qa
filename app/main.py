import json
import time
from contextlib import asynccontextmanager

from fastapi import BackgroundTasks, FastAPI, HTTPException, Query, Request
from fastapi.responses import FileResponse, StreamingResponse
from fastapi.staticfiles import StaticFiles
from pydantic import BaseModel
from starlette.responses import JSONResponse

from . import auth, git_auth, ingest, llm, repos
from .config import AUTO_REFRESH_HOURS
from .db import init_schema
from .mcp_server import build_http_app, mcp


@asynccontextmanager
async def lifespan(_app: FastAPI):
    # Fail at startup, not on the first private clone, if GIT_TOKENS is malformed.
    git_auth.credentials()
    # Same for login settings: a too-short APP_PASSWORD stops the server
    # instead of protecting it badly.
    auth.SETTINGS.validate()
    init_schema()
    repos.recover_interrupted_jobs()
    # The MCP transport keeps a task group for in-flight requests; it has to
    # be running for /mcp to answer. Its session manager can only run once,
    # so each startup builds a fresh transport app and swaps it in behind
    # the (fixed) mount below.
    mcp_gate.inner = build_http_app()
    async with mcp.session_manager.run():
        yield


app = FastAPI(title="RAG Codebase Q&A", lifespan=lifespan)
# Optional login (APP_PASSWORD). Off by default; see app/auth.py.
app.add_middleware(auth.AccessGate)


class CreateRepoRequest(BaseModel):
    url: str


class AskRequest(BaseModel):
    question: str
    # Optional filters, same meaning as on /api/search: comma-separated globs
    # or language names, for example path="src/**", language="py".
    path: str | list[str] | None = None
    exclude: str | list[str] | None = None
    language: str | list[str] | None = None

    def filters(self):
        return repos.parse_filters(self.path, self.exclude, self.language)


class LoginRequest(BaseModel):
    password: str


class UpdateRepoRequest(BaseModel):
    auto_refresh: bool


def _http_error(exc: repos.RepoError) -> HTTPException:
    return HTTPException(exc.status_code, str(exc))


def _auth_state(request: Request):
    return getattr(request.state, "auth", "off")


@app.get("/health")
def health(request: Request):
    body = {
        "ok": True,
        "auth_required": auth.SETTINGS.enabled,
        "llm_configured": llm.llm_available(),
        "mcp_path": "/mcp",
        "auto_refresh_hours": AUTO_REFRESH_HOURS if AUTO_REFRESH_HOURS > 0 else None,
        # Hosts that have a token in GIT_TOKENS (never the tokens themselves),
        # so the UI can say which private repos this server can index.
        "private_repo_hosts": git_auth.hosts(),
        # Names the `language` search filter accepts.
        "languages": repos.LANGUAGES,
    }
    if _auth_state(request) is None:
        # Health checks still work without a login; strangers just do not
        # learn which private hosts this server holds tokens for.
        body["private_repo_hosts"] = None
    return body


@app.get("/api/session")
def session_info(request: Request):
    """Whether this server wants a login, and whether the caller has one."""
    how = _auth_state(request)
    out = {"auth_required": auth.SETTINGS.enabled, "authenticated": how is not None, "via": how}
    if how == "session":
        s = auth.session_from(auth._headers(request.scope))
        out["expires_at"] = s["expires"] if s else None
    return out


def _client(request: Request) -> str:
    return request.client.host if request.client else "unknown"


@app.post("/api/login")
def login(body: LoginRequest, request: Request):
    """Trade the password for a session cookie (HttpOnly, SameSite=Strict).
    429 after too many wrong passwords from one address."""
    if not auth.SETTINGS.enabled:
        raise HTTPException(400, "login is not enabled on this server (APP_PASSWORD is not set)")
    if not auth.same_origin(auth._headers(request.scope)):
        raise HTTPException(403, "cross-site request refused")
    client = _client(request)
    wait = auth.retry_after(client)
    if wait:
        raise HTTPException(
            429, f"too many wrong passwords; try again in {wait} seconds", headers={"Retry-After": str(wait)}
        )
    if not auth.check_password(body.password):
        auth.record_failure(client)
        raise HTTPException(401, "wrong password")
    auth.clear_failures(client)
    value, expires = auth.new_session()
    resp = JSONResponse({"authenticated": True, "expires_at": expires})
    resp.headers.append("set-cookie", auth.cookie_header(value, expires - int(time.time()), request.scope))
    resp.headers["cache-control"] = "no-store"
    return resp


@app.post("/api/logout")
def logout(request: Request):
    """End this browser's session (the cookie stops working server-side too)."""
    value = auth._cookies(auth._headers(request.scope)).get(auth.COOKIE_NAME)
    if value:
        auth.revoke(value)
    resp = JSONResponse({"authenticated": False})
    resp.headers.append("set-cookie", auth.cookie_header("", 0, request.scope))
    return resp


@app.get("/api/search")
def search_all(
    q: str,
    repos_: str = Query("", alias="repos"),
    path: str = "",
    exclude: str = "",
    lang: str = "",
    limit: int = Query(10, ge=1, le=repos.MAX_SEARCH_RESULTS),
):
    """One ranked search across several indexed repos (all ready ones when
    `repos` is empty), with optional filters:

    - repos:   comma-separated ids or names ("1,flask" or "pallets/flask")
    - path:    comma-separated globs a file must match ("src/**,*.py")
    - exclude: comma-separated globs a file must not match ("tests/,*_test.go")
    - lang:    comma-separated languages ("python,ts")

    Retrieval only, so it needs no LLM key. Every source names its repo.
    """
    try:
        filters = repos.parse_filters(path, exclude, lang)
        return repos.search_many(repos_, q, limit, filters)
    except repos.RepoError as exc:
        raise _http_error(exc) from None


@app.post("/api/repos", status_code=201)
def create_repo(body: CreateRepoRequest, background: BackgroundTasks):
    try:
        repo = repos.create_repo(body.url)
    except repos.RepoError as exc:
        raise _http_error(exc) from None
    background.add_task(ingest.index_repo, repo["id"], repo["url"])
    return repo


@app.get("/api/repos")
def list_repos():
    return {"repos": repos.list_repos()}


@app.get("/api/repos/{repo_id}")
def get_repo(repo_id: int):
    try:
        return repos.get_repo(repo_id)
    except repos.RepoError as exc:
        raise _http_error(exc) from None


@app.patch("/api/repos/{repo_id}")
def update_repo(repo_id: int, body: UpdateRepoRequest):
    """Turn auto-refresh on or off. Off pins the repo to its indexed commit."""
    try:
        repos.set_auto_refresh(repo_id, body.auto_refresh)
        return repos.get_repo(repo_id)
    except repos.RepoError as exc:
        raise _http_error(exc) from None


@app.delete("/api/repos/{repo_id}")
def delete_repo(repo_id: int):
    """Remove a repo and its index. 409 while it is indexing or refreshing."""
    try:
        return repos.delete_repo(repo_id)
    except repos.RepoError as exc:
        raise _http_error(exc) from None


@app.post("/api/repos/{repo_id}/refresh", status_code=202)
def refresh_repo(repo_id: int, background: BackgroundTasks):
    """Pull the latest commit and re-index only what changed."""
    try:
        repo, job = repos.claim_refresh(repo_id)
    except repos.RepoError as exc:
        raise _http_error(exc) from None
    background.add_task(repos.run_job, repo, job)
    return repo


@app.post("/api/repos/{repo_id}/ask")
def ask(repo_id: int, body: AskRequest):
    try:
        repo = repos.get_repo(repo_id)
        return repos.ask(repo, body.question, body.filters()).to_dict()
    except repos.RepoError as exc:
        raise _http_error(exc) from None


@app.get("/api/repos/{repo_id}/files")
def list_files(repo_id: int, pattern: str = "", limit: int = Query(200, ge=1, le=500)):
    """Indexed file paths with line counts, optionally filtered by a glob."""
    try:
        return repos.list_files(repos.get_repo(repo_id), pattern, limit)
    except repos.RepoError as exc:
        raise _http_error(exc) from None


@app.get("/api/repos/{repo_id}/file")
def read_file(
    repo_id: int,
    path: str,
    start: int | None = Query(None, ge=1),
    end: int | None = Query(None, ge=1),
):
    """Lines of one indexed file at the indexed commit (at most 500 per call)."""
    try:
        return repos.read_file(repos.get_repo(repo_id), path, start, end)
    except repos.RepoError as exc:
        raise _http_error(exc) from None


def _sse(event: str, data: dict) -> str:
    # Server-sent events framing: an event name line, one data line of JSON
    # (json.dumps never emits raw newlines), and a blank line to end it.
    return f"event: {event}\ndata: {json.dumps(data)}\n\n"


def _sse_stream(events):
    try:
        for event, data in events:
            yield _sse(event, data)
    finally:
        # Runs when the client disconnects mid-answer (Stop button, closed
        # tab): closing the event generator closes the LLM request with it.
        events.close()


@app.post("/api/repos/{repo_id}/ask/stream")
def ask_stream(repo_id: int, body: AskRequest):
    """Same answer as /ask, streamed as server-sent events.

    Events: `sources` (retrieved code, sent before the LLM starts), `token`
    (a piece of the answer), then `done` (timings and token usage) or
    `error`. Validation errors are normal 4xx JSON responses, because they
    are raised before the stream starts.
    """
    try:
        repo = repos.get_repo(repo_id)
        events = repos.ask_stream(repo, body.question, body.filters())
    except repos.RepoError as exc:
        raise _http_error(exc) from None
    return StreamingResponse(
        _sse_stream(events),
        media_type="text/event-stream",
        # no-transform/X-Accel-Buffering: stop proxies (nginx, some PaaS
        # routers) from holding the stream back until it ends.
        headers={"Cache-Control": "no-cache, no-transform", "X-Accel-Buffering": "no"},
    )


@app.get("/")
def index_page():
    return FileResponse("static/index.html")


app.mount("/static", StaticFiles(directory="static"), name="static")


class MCPAuth:
    """Optional bearer-token gate in front of the MCP endpoint.

    Off by default (localhost use, where DNS-rebinding protection already
    stops browsers from reaching it). With MCP_AUTH_TOKEN, or with login on
    (APP_PASSWORD, API_TOKEN), clients send "Authorization: Bearer <token>".
    `tokens` is a string, or a function returning the accepted tokens so a
    settings change applies without rebuilding the app.
    """

    def __init__(self, inner, tokens):
        self.inner = inner
        self.tokens = tokens

    def _accepted(self) -> list[str]:
        t = self.tokens() if callable(self.tokens) else self.tokens
        return [t] if isinstance(t, str) and t else list(t or [])

    async def __call__(self, scope, receive, send):
        accepted = self._accepted()
        if accepted and scope["type"] == "http":
            given = auth.bearer_from(auth._headers(scope))
            if given is None or not auth.check_bearer(given, accepted):
                await JSONResponse(
                    {"error": "unauthorized"},
                    status_code=401,
                    headers={"WWW-Authenticate": 'Bearer realm="codebase-qa"'},
                )(scope, receive, send)
                return
        await self.inner(scope, receive, send)


# Mounted last so it only sees paths no route above claimed (i.e. /mcp).
# The real transport app is plugged in by lifespan() at startup.
mcp_gate = MCPAuth(
    JSONResponse({"error": "starting up"}, status_code=503), lambda: auth.SETTINGS.mcp_tokens()
)
app.mount("/", mcp_gate)
