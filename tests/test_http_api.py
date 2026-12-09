"""HTTP-level tests: the /mcp endpoint as a real MCP client reaches it
(JSON-RPC over Streamable HTTP), its host/token protections, and the REST
API's URL validation. Needs Postgres (the app initialises its schema on
startup)."""

import os

import pytest
from starlette.applications import Starlette
from starlette.responses import PlainTextResponse
from starlette.routing import Route
from starlette.testclient import TestClient

pytestmark = pytest.mark.skipif(
    not os.environ.get("DATABASE_URL"),
    reason="DATABASE_URL not set (needs a Postgres+pgvector instance)",
)

MCP_HEADERS = {
    "Accept": "application/json, text/event-stream",
    "Content-Type": "application/json",
    "MCP-Protocol-Version": "2025-06-18",
}
INIT = {
    "jsonrpc": "2.0",
    "id": 1,
    "method": "initialize",
    "params": {
        "protocolVersion": "2025-06-18",
        "capabilities": {},
        "clientInfo": {"name": "pytest", "version": "0"},
    },
}


@pytest.fixture
def client():
    from app.main import app

    with TestClient(app, base_url="http://localhost:8000") as c:
        yield c


def test_mcp_endpoint_lists_tools_over_http(client):
    r = client.post("/mcp", json=INIT, headers=MCP_HEADERS)
    assert r.status_code == 200, r.text
    assert r.json()["result"]["serverInfo"]["name"] == "codebase-qa"

    r = client.post(
        "/mcp",
        json={"jsonrpc": "2.0", "id": 2, "method": "tools/list", "params": {}},
        headers=MCP_HEADERS,
    )
    assert r.status_code == 200, r.text
    names = {t["name"] for t in r.json()["result"]["tools"]}
    assert {"search_code", "index_repo", "list_repos"} <= names


def test_mcp_rejects_foreign_host_header(client):
    # DNS-rebinding protection: a page on evil.example resolving to 127.0.0.1
    # must not be able to drive the MCP endpoint from someone's browser.
    r = client.post("/mcp", json=INIT, headers={**MCP_HEADERS, "Host": "evil.example"})
    assert r.status_code in (400, 403, 421)


def test_health_and_ui_still_served(client):
    assert client.get("/health").json()["mcp_path"] == "/mcp"
    page = client.get("/")
    assert page.status_code == 200 and "Connect your AI agent" in page.text


def test_rest_api_rejects_disallowed_host(client):
    r = client.post("/api/repos", json={"url": "https://10.0.0.5/team/secret"})
    assert r.status_code == 400
    assert "not allowed" in r.json()["detail"]


def test_bearer_token_gate():
    from app.main import MCPAuth

    async def ok(_request):
        return PlainTextResponse("ok")

    inner = Starlette(routes=[Route("/mcp", ok, methods=["POST"])])
    c = TestClient(MCPAuth(inner, "s3cret"))
    assert c.post("/mcp").status_code == 401
    assert c.post("/mcp", headers={"Authorization": "Bearer wrong"}).status_code == 401
    assert c.post("/mcp", headers={"Authorization": "Bearer s3cret"}).text == "ok"
    # No token configured: open (localhost default).
    assert TestClient(MCPAuth(inner, "")).post("/mcp").text == "ok"
