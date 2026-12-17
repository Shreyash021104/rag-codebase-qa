"""Optional login for the web UI, the REST API and the MCP endpoint.

Off by default: on localhost (the compose default) there is nobody to keep
out. Set APP_PASSWORD and the whole server is locked:

- People open the web UI, type the password once, and get a session cookie
  (HttpOnly, SameSite=Strict, Secure on https) that lasts SESSION_HOURS.
- Scripts and CI send "Authorization: Bearer <APP_PASSWORD>" (or a separate
  API_TOKEN, so the password itself never goes into scripts).
- AI agents on /mcp send the same bearer header (MCP_AUTH_TOKEN still wins
  for /mcp when it is set, so existing setups keep working).

Sessions are signed, not stored: the cookie holds a random id, an expiry and
an HMAC over both. The signing key mixes SESSION_SECRET (random per process
when unset, so a restart logs people out) with the password, so changing the
password logs everyone out, and a stolen cookie cannot be used to guess the
password offline. Logging out revokes that session id in memory until it
would have expired anyway.

Guessing is slowed per client address: after LOGIN_MAX_FAILURES wrong
passwords in LOGIN_WINDOW_SECONDS, that address gets 429 until the window
passes.
"""

from __future__ import annotations

import hashlib
import hmac
import json
import os
import secrets
import threading
import time
from dataclasses import dataclass, field

COOKIE_NAME = "codeqa_session"
MIN_PASSWORD_LENGTH = 12

LOGIN_MAX_FAILURES = 10
LOGIN_WINDOW_SECONDS = 15 * 60

# Paths anyone may reach while login is on. The page and its static files
# hold no data (the page asks /api/session and shows a login form); /health
# is what container health checks poll, and it drops private details for
# callers who are not logged in.
PUBLIC_PATHS = {"/", "/health", "/api/session", "/api/login", "/api/logout"}
PUBLIC_PREFIXES = ("/static/",)
UNSAFE_METHODS = {"POST", "PUT", "PATCH", "DELETE"}


class AuthConfigError(RuntimeError):
    pass


@dataclass
class Settings:
    password: str = ""
    api_token: str = ""
    mcp_token: str = ""
    session_secret: str = ""
    session_hours: float = 168.0
    cookie_secure: str = "auto"  # "auto" (https only), "true" or "false"
    _key: bytes = field(default=b"", repr=False)

    @property
    def enabled(self) -> bool:
        return bool(self.password)

    def validate(self) -> None:
        if self.password and len(self.password) < MIN_PASSWORD_LENGTH:
            raise AuthConfigError(
                f"APP_PASSWORD must be at least {MIN_PASSWORD_LENGTH} characters "
                "(anyone who can reach the server can try to guess it)."
            )
        if self.api_token and not self.password:
            raise AuthConfigError("API_TOKEN only works together with APP_PASSWORD.")
        if self.api_token and len(self.api_token) < MIN_PASSWORD_LENGTH:
            raise AuthConfigError(f"API_TOKEN must be at least {MIN_PASSWORD_LENGTH} characters.")
        if self.session_hours <= 0:
            raise AuthConfigError("SESSION_HOURS must be greater than 0.")
        if self.cookie_secure not in ("auto", "true", "false"):
            raise AuthConfigError("SESSION_COOKIE_SECURE must be auto, true or false.")

    def key(self) -> bytes:
        if not self._key:
            base = self.session_secret.encode() or secrets.token_bytes(32)
            self._key = hmac.new(base, b"codeqa-session-v1\0" + self.password.encode(), hashlib.sha256).digest()
        return self._key

    def mcp_tokens(self) -> list[str]:
        """Bearer tokens /mcp accepts. MCP_AUTH_TOKEN alone when set (existing
        setups unchanged); otherwise the login secrets, so turning on login
        can never leave /mcp open by accident."""
        if self.mcp_token:
            return [self.mcp_token]
        return [t for t in (self.password, self.api_token) if t]

    def bearer_tokens(self) -> list[str]:
        """Bearer tokens /api accepts."""
        return [t for t in (self.password, self.api_token) if t]


def from_env() -> Settings:
    return Settings(
        password=os.environ.get("APP_PASSWORD", ""),
        api_token=os.environ.get("API_TOKEN", ""),
        mcp_token=os.environ.get("MCP_AUTH_TOKEN", ""),
        session_secret=os.environ.get("SESSION_SECRET", ""),
        session_hours=float(os.environ.get("SESSION_HOURS", "168")),
        cookie_secure=os.environ.get("SESSION_COOKIE_SECURE", "auto").strip().lower(),
    )


SETTINGS = from_env()


def configure(settings: Settings) -> None:
    """Swap the active settings (tests, and startup validation)."""
    global SETTINGS
    settings.validate()
    SETTINGS = settings
    _revoked.clear()
    _failures.clear()


# ---------------------------------------------------------------------------
# Secrets comparison and session tokens


def _same(given: str, expected: str) -> bool:
    # Hash both sides first so the comparison time does not depend on length.
    a = hashlib.sha256(given.encode("utf-8", "surrogateescape")).digest()
    b = hashlib.sha256(expected.encode("utf-8", "surrogateescape")).digest()
    return hmac.compare_digest(a, b)


def check_password(given: str) -> bool:
    return SETTINGS.enabled and _same(given, SETTINGS.password)


def check_bearer(given: str, tokens: list[str]) -> bool:
    ok = False
    for t in tokens:  # no early exit: same work whichever token matches
        ok |= _same(given, t)
    return ok


def _sign(payload: str) -> str:
    return hmac.new(SETTINGS.key(), payload.encode(), hashlib.sha256).hexdigest()


def new_session(now: float | None = None) -> tuple[str, int]:
    """A fresh session cookie value and its expiry (unix seconds).
    The id is 128 random bits (OWASP: at least 64 bits of entropy)."""
    now = time.time() if now is None else now
    expires = int(now + SETTINGS.session_hours * 3600)
    payload = f"{secrets.token_hex(16)}.{expires}"
    return f"{payload}.{_sign(payload)}", expires


_revoked: dict[str, int] = {}
_lock = threading.Lock()


def read_session(value: str, now: float | None = None) -> dict | None:
    """The session in a cookie value, or None if it is forged, expired or
    logged out."""
    now = time.time() if now is None else now
    try:
        sid, expires_s, sig = value.split(".")
        expires = int(expires_s)
    except (ValueError, AttributeError):
        return None
    if len(sid) != 32 or not hmac.compare_digest(sig, _sign(f"{sid}.{expires}")):
        return None
    if expires <= now:
        return None
    with _lock:
        if sid in _revoked:
            return None
    return {"id": sid, "expires": expires}


def revoke(value: str) -> None:
    session = read_session(value)
    if not session:
        return
    now = time.time()
    with _lock:
        # Forget revocations of sessions that have expired anyway.
        for sid, exp in list(_revoked.items()):
            if exp <= now:
                del _revoked[sid]
        _revoked[session["id"]] = session["expires"]


# ---------------------------------------------------------------------------
# Login throttling, per client address

_failures: dict[str, list[float]] = {}


def retry_after(client: str, now: float | None = None) -> int:
    """Seconds this client must wait before trying again (0 = may try)."""
    now = time.time() if now is None else now
    with _lock:
        recent = [t for t in _failures.get(client, []) if t > now - LOGIN_WINDOW_SECONDS]
        if recent:
            _failures[client] = recent
        else:
            _failures.pop(client, None)
        if len(recent) < LOGIN_MAX_FAILURES:
            return 0
        return max(1, int(recent[0] + LOGIN_WINDOW_SECONDS - now) + 1)


def record_failure(client: str, now: float | None = None) -> None:
    now = time.time() if now is None else now
    with _lock:
        _failures.setdefault(client, []).append(now)
        if len(_failures) > 10_000:  # bound memory under a spray of addresses
            oldest = min(_failures, key=lambda k: _failures[k][-1])
            del _failures[oldest]


def clear_failures(client: str) -> None:
    with _lock:
        _failures.pop(client, None)


# ---------------------------------------------------------------------------
# ASGI helpers


def _headers(scope) -> dict[bytes, bytes]:
    return {k.lower(): v for k, v in scope.get("headers") or []}


def _cookies(headers: dict[bytes, bytes]) -> dict[str, str]:
    out = {}
    for part in headers.get(b"cookie", b"").decode("latin-1").split(";"):
        name, _, value = part.strip().partition("=")
        if name:
            out[name] = value
    return out


def bearer_from(headers: dict[bytes, bytes]) -> str | None:
    raw = headers.get(b"authorization", b"").decode("latin-1")
    scheme, _, token = raw.partition(" ")
    return token.strip() if scheme.lower() == "bearer" and token.strip() else None


def session_from(headers: dict[bytes, bytes]) -> dict | None:
    value = _cookies(headers).get(COOKIE_NAME)
    return read_session(value) if value else None


def is_https(scope) -> bool:
    return scope.get("scheme") in ("https", "wss")


def cookie_header(value: str, max_age: int, scope) -> str:
    secure = SETTINGS.cookie_secure == "true" or (SETTINGS.cookie_secure == "auto" and is_https(scope))
    parts = [f"{COOKIE_NAME}={value}", "Path=/", "HttpOnly", "SameSite=Strict", f"Max-Age={max_age}"]
    if secure:
        parts.append("Secure")
    return "; ".join(parts)


def same_origin(headers: dict[bytes, bytes]) -> bool:
    """Cross-site request check for cookie-authenticated writes, on top of
    SameSite=Strict (defence in depth for older browsers and proxies).
    Browsers send Origin on every cross-site POST/PUT/PATCH/DELETE, so a
    request with no Origin and no Sec-Fetch-Site is not from a web page."""
    origin = headers.get(b"origin", b"").decode("latin-1")
    host = headers.get(b"host", b"").decode("latin-1")
    if origin:
        if origin == "null":
            return False
        _, _, rest = origin.partition("://")
        return bool(host) and rest.lower() == host.lower()
    fetch_site = headers.get(b"sec-fetch-site", b"").decode("latin-1")
    return fetch_site in ("", "same-origin", "none")


def is_public(path: str) -> bool:
    return path in PUBLIC_PATHS or path.startswith(PUBLIC_PREFIXES)


async def _send_json(send, status: int, body: dict, extra: list[tuple[bytes, bytes]] = ()) -> None:
    data = json.dumps(body).encode()
    headers = [(b"content-type", b"application/json"), (b"content-length", str(len(data)).encode()), *extra]
    await send({"type": "http.response.start", "status": status, "headers": headers})
    await send({"type": "http.response.body", "body": data})


class AccessGate:
    """ASGI middleware in front of the whole app. Pure ASGI (not
    BaseHTTPMiddleware) so streamed answers pass straight through.

    It marks every request with scope["state"]["auth"] = "off" | "session" |
    "token" | None so routes like /health can show less to strangers. /mcp
    and any other path the routes do not claim is guarded by MCPAuth (it
    takes bearer tokens only; agents do not carry cookies)."""

    def __init__(self, app):
        self.app = app

    async def __call__(self, scope, receive, send):
        if scope["type"] != "http":
            await self.app(scope, receive, send)
            return
        state = scope.setdefault("state", {})
        if not SETTINGS.enabled:
            state["auth"] = "off"
            await self.app(scope, receive, send)
            return

        headers = _headers(scope)
        path = scope.get("path", "")
        token = bearer_from(headers)
        how = None
        if token is not None and check_bearer(token, SETTINGS.bearer_tokens()):
            how = "token"
        elif session_from(headers):
            how = "session"
        state["auth"] = how

        if path == "/mcp" or path.startswith("/mcp/"):
            await self.app(scope, receive, send)  # MCPAuth decides
            return
        if how == "session" and scope["method"] in UNSAFE_METHODS and not same_origin(headers):
            await _send_json(send, 403, {"detail": "cross-site request refused"})
            return
        if how or is_public(path):
            await self.app(scope, receive, send)
            return
        await _send_json(
            send,
            401,
            {"detail": "login required: open the web UI and log in, or send Authorization: Bearer <token>"},
            [(b"www-authenticate", b'Bearer realm="codebase-qa"')],
        )
