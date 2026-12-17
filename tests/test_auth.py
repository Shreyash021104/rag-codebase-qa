"""Optional login (APP_PASSWORD): sessions, throttling, the cross-site check,
and the whole app locked end to end (web UI page, REST, streaming, MCP).

The first half needs nothing. The second half runs the real app against
Postgres with the offline stand-ins from test_mcp (no network, no model).
"""

import os

import pytest
from starlette.applications import Starlette
from starlette.responses import PlainTextResponse
from starlette.routing import Route
from starlette.testclient import TestClient

from app import auth
from tests.test_mcp import SAMPLE_URL, _call, _wait_ready, offline_pipeline  # noqa: F401
from tests.test_http_api import INIT, MCP_HEADERS

PASSWORD = "correct horse battery"
API_TOKEN = "ci-token-0123456789"

needs_db = pytest.mark.skipif(
    not os.environ.get("DATABASE_URL"),
    reason="DATABASE_URL not set (needs a Postgres+pgvector instance)",
)


@pytest.fixture
def login_on():
    before = auth.SETTINGS
    auth.configure(auth.Settings(password=PASSWORD, api_token=API_TOKEN, session_secret="test-secret"))
    yield auth.SETTINGS
    auth.configure(before)


# ---------------------------------------------------------------- settings


@pytest.mark.parametrize(
    "kwargs, message",
    [
        ({"password": "short"}, "at least 12"),
        ({"api_token": "x" * 20}, "only works together"),
        ({"password": PASSWORD, "api_token": "short"}, "API_TOKEN must be"),
        ({"password": PASSWORD, "session_hours": 0}, "SESSION_HOURS"),
        ({"password": PASSWORD, "cookie_secure": "maybe"}, "SESSION_COOKIE_SECURE"),
    ],
)
def test_bad_settings_stop_startup(kwargs, message):
    with pytest.raises(auth.AuthConfigError, match=message):
        auth.Settings(**kwargs).validate()


def test_off_by_default_and_mcp_token_still_wins():
    assert not auth.Settings().enabled
    assert auth.Settings().mcp_tokens() == []
    s = auth.Settings(password=PASSWORD, api_token=API_TOKEN)
    assert s.mcp_tokens() == [PASSWORD, API_TOKEN]
    # An existing MCP_AUTH_TOKEN keeps working exactly as before.
    assert auth.Settings(password=PASSWORD, mcp_token="mcp-only-token").mcp_tokens() == ["mcp-only-token"]
    assert auth.Settings(mcp_token="mcp-only-token").bearer_tokens() == []


# ---------------------------------------------------------------- sessions


def test_session_round_trip_expiry_and_tamper(login_on):
    value, expires = auth.new_session(now=1_000)
    assert expires == 1_000 + 168 * 3600
    sid = value.split(".")[0]
    assert len(sid) == 32  # 128 random bits
    assert auth.read_session(value, now=1_001)["id"] == sid
    assert auth.read_session(value, now=expires) is None  # expired
    forged_expiry = value.replace(f".{expires}.", f".{expires + 999}.")
    assert auth.read_session(forged_expiry, now=1_001) is None
    assert auth.read_session(value[:-1] + ("0" if value[-1] != "0" else "1"), now=1_001) is None
    for junk in ("", "a.b", "a.b.c.d", "x" * 32 + ".notanumber.sig"):
        assert auth.read_session(junk) is None
    # Two logins never share an id.
    assert auth.new_session()[0].split(".")[0] != auth.new_session()[0].split(".")[0]


def test_password_change_logs_everyone_out(login_on):
    value, _ = auth.new_session()
    assert auth.read_session(value)
    auth.configure(auth.Settings(password=PASSWORD + "!", session_secret="test-secret"))
    assert auth.read_session(value) is None


def test_logout_revokes_the_session(login_on):
    a, _ = auth.new_session()
    b, _ = auth.new_session()
    auth.revoke(a)
    assert auth.read_session(a) is None
    assert auth.read_session(b)  # other browsers stay logged in


def test_login_throttle_per_address(login_on):
    now = 5_000.0
    for _ in range(auth.LOGIN_MAX_FAILURES):
        assert auth.retry_after("1.2.3.4", now) == 0
        auth.record_failure("1.2.3.4", now)
    wait = auth.retry_after("1.2.3.4", now)
    assert 0 < wait <= auth.LOGIN_WINDOW_SECONDS + 1
    assert auth.retry_after("5.6.7.8", now) == 0  # other addresses unaffected
    assert auth.retry_after("1.2.3.4", now + auth.LOGIN_WINDOW_SECONDS + 1) == 0


@pytest.mark.parametrize(
    "headers, ok",
    [
        ({b"host": b"localhost:8000", b"origin": b"http://localhost:8000"}, True),
        ({b"host": b"localhost:8000", b"origin": b"https://evil.example"}, False),
        ({b"host": b"localhost:8000", b"origin": b"null"}, False),
        ({b"host": b"localhost:8000", b"sec-fetch-site": b"cross-site"}, False),
        ({b"host": b"localhost:8000", b"sec-fetch-site": b"same-origin"}, True),
        ({b"host": b"localhost:8000"}, True),  # curl, scripts: no browser, no CSRF
    ],
)
def test_same_origin(headers, ok):
    assert auth.same_origin(headers) is ok


def test_cookie_flags(login_on):
    http = auth.cookie_header("v", 60, {"scheme": "http"})
    assert "HttpOnly" in http and "SameSite=Strict" in http and "Max-Age=60" in http
    assert "Secure" not in http
    assert "Secure" in auth.cookie_header("v", 60, {"scheme": "https"})
    auth.SETTINGS.cookie_secure = "true"
    assert "Secure" in auth.cookie_header("v", 60, {"scheme": "http"})


# ---------------------------------------------------------------- gate (no DB)


def _tiny_app():
    async def ok(request):
        return PlainTextResponse(f"ok:{request.state.auth}")

    app = Starlette(
        routes=[
            Route("/", ok),
            Route("/health", ok),
            Route("/static/app.js", ok),
            Route("/api/repos", ok, methods=["GET", "POST"]),
        ]
    )
    return auth.AccessGate(app)


def test_gate_is_transparent_when_login_is_off():
    c = TestClient(_tiny_app())
    assert c.get("/api/repos").text == "ok:off"


def test_gate_locks_api_but_not_page_or_health(login_on):
    c = TestClient(_tiny_app(), base_url="http://localhost:8000")
    r = c.get("/api/repos")
    assert r.status_code == 401 and r.headers["www-authenticate"].startswith("Bearer")
    assert c.get("/").text == "ok:None"
    assert c.get("/health").text == "ok:None"
    assert c.get("/static/app.js").status_code == 200
    assert c.get("/api/repos", headers={"Authorization": "Bearer wrong"}).status_code == 401
    assert c.get("/api/repos", headers={"Authorization": f"Bearer {PASSWORD}"}).text == "ok:token"
    assert c.get("/api/repos", headers={"Authorization": f"Bearer {API_TOKEN}"}).text == "ok:token"

    value, _ = auth.new_session()
    c.cookies.set(auth.COOKIE_NAME, value)
    assert c.get("/api/repos").text == "ok:session"
    assert c.post("/api/repos", headers={"Origin": "http://localhost:8000"}).text == "ok:session"
    r = c.post("/api/repos", headers={"Origin": "https://evil.example"})
    assert r.status_code == 403


def test_mcp_gate_follows_login_settings(login_on):
    from app.main import MCPAuth

    async def ok(_request):
        return PlainTextResponse("ok")

    inner = Starlette(routes=[Route("/mcp", ok, methods=["POST"])])
    c = TestClient(MCPAuth(inner, lambda: auth.SETTINGS.mcp_tokens()))
    assert c.post("/mcp").status_code == 401
    assert c.post("/mcp", headers={"Authorization": "Bearer nope"}).status_code == 401
    assert c.post("/mcp", headers={"Authorization": f"Bearer {PASSWORD}"}).text == "ok"
    assert c.post("/mcp", headers={"Authorization": f"bearer {API_TOKEN}"}).text == "ok"


# ---------------------------------------------------------------- real app


@pytest.fixture
def locked_client(offline_pipeline, login_on):  # noqa: F811
    from app.main import app

    with TestClient(app, base_url="http://localhost:8000") as c:
        yield c


@needs_db
def test_whole_app_locked_then_login_logout(locked_client):
    c = locked_client
    # A stranger sees the page (so it can show the login form) and nothing else.
    assert c.get("/").status_code == 200
    health = c.get("/health").json()
    assert health["ok"] and health["auth_required"] is True and health["private_repo_hosts"] is None
    assert c.get("/api/session").json() == {"auth_required": True, "authenticated": False, "via": None}
    for method, path in [
        ("GET", "/api/repos"),
        ("GET", "/api/search?q=x"),
        ("POST", "/api/repos"),
        ("DELETE", "/api/repos/1"),
        ("POST", "/api/repos/1/ask/stream"),
        ("GET", "/openapi.json"),
        ("GET", "/docs"),
    ]:
        assert c.request(method, path).status_code == 401, path
    assert c.post("/mcp", json=INIT, headers=MCP_HEADERS).status_code == 401

    # Wrong password, then the right one.
    r = c.post("/api/login", json={"password": "nope"}, headers={"Origin": "http://localhost:8000"})
    assert r.status_code == 401 and r.json()["detail"] == "wrong password"
    r = c.post("/api/login", json={"password": PASSWORD}, headers={"Origin": "http://localhost:8000"})
    assert r.status_code == 200, r.text
    cookie = r.headers["set-cookie"]
    assert cookie.startswith(f"{auth.COOKIE_NAME}=") and "HttpOnly" in cookie and "SameSite=Strict" in cookie
    assert PASSWORD not in cookie
    s = c.get("/api/session").json()
    assert s["authenticated"] and s["via"] == "session" and s["expires_at"] > 0
    assert c.get("/api/repos").status_code == 200
    assert isinstance(c.get("/health").json()["private_repo_hosts"], list)

    # A cross-site page can't use the cookie to change anything.
    r = c.post("/api/repos", json={"url": SAMPLE_URL}, headers={"Origin": "https://evil.example"})
    assert r.status_code == 403

    old = c.cookies.get(auth.COOKIE_NAME)
    assert c.post("/api/logout").json() == {"authenticated": False}
    assert c.get("/api/repos").status_code == 401
    # The old cookie is dead server-side too, not just deleted in this browser.
    c.cookies.set(auth.COOKIE_NAME, old)
    assert c.get("/api/repos").status_code == 401


@needs_db
def test_scripts_and_agents_use_bearer_tokens(locked_client):
    c = locked_client
    h = {"Authorization": f"Bearer {API_TOKEN}"}
    assert c.post("/api/repos", json={"url": SAMPLE_URL}, headers=h).status_code in (201, 409)
    _wait_ready("sample_repo")
    hits = c.get("/api/search", params={"q": "parseConfig"}, headers=h).json()["sources"]
    assert hits and hits[0]["file_path"] == "src/config_loader.py"

    # Streaming answers pass through the gate untouched.
    from app.repos import resolve_repo

    repo_id = resolve_repo("sample_repo")["id"]
    r = c.post(f"/api/repos/{repo_id}/ask/stream", json={"question": "parseConfig"}, headers=h)
    assert r.status_code == 200 and "event: sources" in r.text

    # An AI agent on /mcp with the password as its bearer token.
    mh = {**MCP_HEADERS, "Authorization": f"Bearer {PASSWORD}"}
    r = c.post("/mcp", json=INIT, headers=mh)
    assert r.status_code == 200, r.text
    assert r.json()["result"]["serverInfo"]["name"] == "codebase-qa"


@needs_db
def test_login_is_throttled(locked_client):
    c = locked_client
    for _ in range(auth.LOGIN_MAX_FAILURES):
        assert c.post("/api/login", json={"password": "guess"}).status_code == 401
    r = c.post("/api/login", json={"password": PASSWORD})
    assert r.status_code == 429 and int(r.headers["retry-after"]) > 0
    # Even the right password waits: otherwise the 429 would leak nothing but
    # a guesser could keep going.
    assert "set-cookie" not in r.headers


@needs_db
def test_login_endpoint_when_login_is_off(offline_pipeline):  # noqa: F811
    from app.main import app

    with TestClient(app, base_url="http://localhost:8000") as c:
        assert c.get("/api/session").json() == {"auth_required": False, "authenticated": True, "via": "off"}
        assert c.post("/api/login", json={"password": "x" * 20}).status_code == 400
        assert c.get("/api/repos").status_code == 200


@needs_db
def test_cross_site_login_refused(locked_client):
    r = locked_client.post("/api/login", json={"password": PASSWORD}, headers={"Origin": "https://evil.example"})
    assert r.status_code == 403 and "set-cookie" not in r.headers
