"""Credentials for private repos, kept on the server and out of every URL.

How a token reaches git, and why this way:

- The token lives only in this process's environment (GIT_TOKENS). It is
  never put in a clone URL, so it can't end up in the repos table, the UI,
  an MCP reply, `git remote -v` or an error message.
- Each git command gets a *credential helper* scoped to one host
  (`credential.https://github.com.helper`). Git asks a helper only after the
  server answers 401, so public repos are cloned anonymously exactly as
  before, and git never offers the credential to a different host (it
  compares host names exactly, so a redirect elsewhere gets nothing).
- The helper is passed with GIT_CONFIG_COUNT/KEY/VALUE environment variables
  (git >= 2.31), not `-c` arguments: a command line is visible to every user
  on the machine through `ps`, a process environment is not.
- The helper reads the token from an environment variable too, so the token
  is not even part of the config value.
- When git does call the helper, it also touches a marker file. That is how
  the indexer knows the host demanded credentials, i.e. the repo is private,
  and the UI and MCP can say so.
"""

from __future__ import annotations

import os
from dataclasses import dataclass
from urllib.parse import urlsplit

from .config import GIT_TOKENS

# The username each host expects next to an access token over https. Other
# hosts (Codeberg, self-hosted Gitea/Forgejo, GitLab on your own domain)
# take an explicit "username:token" in GIT_TOKENS.
DEFAULT_USERNAMES = {
    "github.com": "x-access-token",
    "gitlab.com": "oauth2",
    "bitbucket.org": "x-token-auth",
}
FALLBACK_USERNAME = "git"

# Shell snippet git runs as the helper. "get" is the only operation that
# returns anything; "store" and "erase" are ignored, so nothing is ever
# written to disk by git's credential machinery.
_HELPER = (
    '!f() { test "$1" = get || exit 0; '
    'if [ -n "$RAG_GIT_AUTH_MARKER" ]; then : > "$RAG_GIT_AUTH_MARKER"; fi; '
    "printf 'username=%s\\npassword=%s\\n' \"$RAG_GIT_USERNAME\" \"$RAG_GIT_PASSWORD\"; }; f"
)


@dataclass(frozen=True)
class Credential:
    host: str
    username: str
    token: str


class GitTokensError(ValueError):
    pass


def parse_tokens(spec: str) -> dict[str, Credential]:
    """Parse "github.com=ghp_x,git.example.com=alice:tok" into {host: Credential}.

    Hosts are lower-cased. A value with a ":" is "username:token"; without,
    the host's usual token username is used. Raises GitTokensError naming the
    entry (never the token) when an entry is malformed.
    """
    creds: dict[str, Credential] = {}
    for i, raw in enumerate((spec or "").split(","), 1):
        entry = raw.strip()
        if not entry:
            continue
        host, sep, value = entry.partition("=")
        host = host.strip().lower()
        value = value.strip()
        if not sep or not host or not value or "/" in host or ":" in host:
            raise GitTokensError(
                f"GIT_TOKENS entry {i} should look like host=token or host=username:token"
            )
        user, colon, token = value.partition(":")
        if colon:
            if not user or not token:
                raise GitTokensError(f"GIT_TOKENS entry {i} has an empty username or token")
        else:
            user, token = DEFAULT_USERNAMES.get(host, FALLBACK_USERNAME), value
        creds[host] = Credential(host, user, token)
    return creds


_creds: dict[str, Credential] | None = None


def credentials() -> dict[str, Credential]:
    """The configured credentials, parsed once."""
    global _creds
    if _creds is None:
        _creds = parse_tokens(GIT_TOKENS)
    return _creds


def configure(spec: str) -> None:
    """Replace the configured credentials (tests, and tools that embed the app)."""
    global _creds
    _creds = parse_tokens(spec)


def hosts() -> list[str]:
    """Hosts that have a credential; safe to show (no secrets)."""
    return sorted(credentials())


def credential_for(url: str) -> Credential | None:
    host = (urlsplit(url).hostname or "").lower()
    return credentials().get(host)


def git_env(url: str, marker: str | None = None, base: dict | None = None) -> dict:
    """The environment for a git command that talks to `url`.

    Always: no terminal prompts (a private repo without a token must fail,
    not hang). When a credential exists for the URL's host: a helper scoped
    to that scheme and host, and the token in variables only it reads.
    """
    env = dict(os.environ if base is None else base)
    env["GIT_TERMINAL_PROMPT"] = "0"
    # Never inherit an outer GIT_CONFIG_* list (it would shift our indexes).
    for key in [k for k in env if k.startswith("GIT_CONFIG_KEY_") or k.startswith("GIT_CONFIG_VALUE_")]:
        del env[key]
    env.pop("GIT_CONFIG_COUNT", None)
    for key in ("RAG_GIT_USERNAME", "RAG_GIT_PASSWORD", "RAG_GIT_AUTH_MARKER"):
        env.pop(key, None)

    cred = credential_for(url)
    if cred is None:
        return env
    parts = urlsplit(url)
    context = f"{parts.scheme}://{parts.netloc.rsplit('@', 1)[-1]}"
    env.update(
        {
            "GIT_CONFIG_COUNT": "2",
            # An empty helper first resets any helper from system/global
            # config, so a developer's own keychain is never consulted.
            "GIT_CONFIG_KEY_0": "credential.helper",
            "GIT_CONFIG_VALUE_0": "",
            "GIT_CONFIG_KEY_1": f"credential.{context}.helper",
            "GIT_CONFIG_VALUE_1": _HELPER,
            "RAG_GIT_USERNAME": cred.username,
            "RAG_GIT_PASSWORD": cred.token,
        }
    )
    if marker:
        env["RAG_GIT_AUTH_MARKER"] = marker
    return env


def scrub(text: str) -> str:
    """Remove every configured token from text that may be shown or stored."""
    for cred in credentials().values():
        if cred.token:
            text = text.replace(cred.token, "***")
    return text


def explain_failure(url: str, message: str) -> str:
    """Turn git's "could not read Username" into advice the user can act on."""
    lowered = message.lower()
    asked_for_login = (
        "could not read username" in lowered
        or "authentication failed" in lowered
        or "terminal prompts disabled" in lowered
    )
    if not asked_for_login:
        return message
    host = (urlsplit(url).hostname or "").lower()
    if credential_for(url) is None:
        return (
            f"{host} asked for a login: the repo is private or does not exist. "
            f"To index private repos, set GIT_TOKENS={host}=<read-only token> on the server."
        )
    return (
        f"{host} rejected the token in GIT_TOKENS: it may be expired, or it cannot "
        "read this repo (check the URL and the token's repository access)."
    )
