import hmac
from contextlib import asynccontextmanager

from fastapi import BackgroundTasks, FastAPI, HTTPException
from fastapi.responses import FileResponse
from fastapi.staticfiles import StaticFiles
from pydantic import BaseModel
from starlette.responses import JSONResponse

from . import ingest, llm, repos
from .config import MCP_AUTH_TOKEN
from .db import init_schema
from .mcp_server import build_http_app, mcp


@asynccontextmanager
async def lifespan(_app: FastAPI):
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


class CreateRepoRequest(BaseModel):
    url: str


class AskRequest(BaseModel):
    question: str


def _http_error(exc: repos.RepoError) -> HTTPException:
    return HTTPException(exc.status_code, str(exc))


@app.get("/health")
def health():
    return {"ok": True, "llm_configured": llm.llm_available(), "mcp_path": "/mcp"}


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
        return repos.ask(repo, body.question).to_dict()
    except repos.RepoError as exc:
        raise _http_error(exc) from None


@app.get("/")
def index_page():
    return FileResponse("static/index.html")


app.mount("/static", StaticFiles(directory="static"), name="static")


class MCPAuth:
    """Optional bearer-token gate in front of the MCP endpoint.

    Off by default (localhost use, where DNS-rebinding protection already
    stops browsers from reaching it). Set MCP_AUTH_TOKEN before exposing the
    server on a network; clients then send "Authorization: Bearer <token>".
    """

    def __init__(self, inner, token: str):
        self.inner = inner
        self.token = token

    async def __call__(self, scope, receive, send):
        if self.token and scope["type"] == "http":
            headers = dict(scope.get("headers") or [])
            given = headers.get(b"authorization", b"").decode("latin-1")
            expected = f"Bearer {self.token}"
            if not hmac.compare_digest(given.encode(), expected.encode()):
                await JSONResponse({"error": "unauthorized"}, status_code=401)(scope, receive, send)
                return
        await self.inner(scope, receive, send)


# Mounted last so it only sees paths no route above claimed (i.e. /mcp).
# The real transport app is plugged in by lifespan() at startup.
mcp_gate = MCPAuth(JSONResponse({"error": "starting up"}, status_code=503), MCP_AUTH_TOKEN)
app.mount("/", mcp_gate)
