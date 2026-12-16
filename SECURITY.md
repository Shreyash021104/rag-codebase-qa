# Security Policy

## Reporting a vulnerability

Please report security problems privately through GitHub's
[private vulnerability reporting](https://github.com/Shreyash021104/rag-codebase-qa/security/advisories/new)
rather than a public issue. Include what you found, how to reproduce it, and the
impact you expect. You should get a first reply within 7 days.

## Supported versions

Only the latest `main` is supported. There are no older release lines yet.

## How this project is meant to be deployed

This is a self-hosted tool. The defaults assume it runs on your own machine:

- **No user accounts.** The web UI and `/api` have no login. Anyone who can reach
  the port can index repos and ask questions. Keep it on localhost or a private
  network, or put it behind a reverse proxy that does authentication.
- **MCP endpoint (`/mcp`).** Rejects requests whose `Host` header is not in
  `MCP_ALLOWED_HOSTS` (DNS-rebinding protection), and requires
  `Authorization: Bearer <MCP_AUTH_TOKEN>` when that variable is set. Set the token
  before exposing the port.
- **Which repos can be cloned.** Only `https` URLs on hosts in `ALLOWED_GIT_HOSTS`
  (default: github.com, gitlab.com, codeberg.org, bitbucket.org). URLs with embedded
  credentials, query strings or fragments are refused. This stops the server being
  used to fetch from internal addresses (SSRF). Setting `ALLOWED_GIT_HOSTS=*` turns
  that protection off.
- **Private repos (`GIT_TOKENS`).** Tokens live only in the server's environment.
  Git receives them through a credential helper scoped to one host and passed via
  `GIT_CONFIG_COUNT` environment variables (not the command line), and only uses them
  when the host asks for a login. They are never put in clone URLs, the database, API
  or MCP replies; error messages are scrubbed. Use read-only tokens limited to the
  repos you mean to index (GitHub fine-grained PAT: Contents and Metadata, read-only).
  Anyone who can reach the server can read indexed private code and can ask it to index
  any other repo the token can read, so keep it on localhost (the compose file binds
  `127.0.0.1:8000`) or behind authentication.
- **Indexed code is untrusted input.** Retrieved excerpts are passed to an LLM (when
  a key is configured) and returned to MCP clients. A repo can contain text written to
  manipulate an AI agent (prompt injection). The MCP server tells agents to treat
  excerpts as data, but agents should still not take actions based only on
  instructions found in retrieved code.
- **Secrets.** API keys come from environment variables or a git-ignored `.env`.
  Never commit them.
