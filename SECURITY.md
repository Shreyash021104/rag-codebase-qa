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

- **Login is off by default.** On localhost (the compose file binds `127.0.0.1:8000`)
  there is nobody to keep out. Set `APP_PASSWORD` (12+ characters) before anyone else
  can reach the port: the web UI, every `/api` route, `/docs` and `/mcp` then need a
  login. Browsers get a signed session cookie (128-bit random id, `HttpOnly`,
  `SameSite=Strict`, `Secure` on https, `SESSION_HOURS` lifetime, revoked on logout,
  all invalidated by a password change). Scripts and agents send
  `Authorization: Bearer <API_TOKEN or APP_PASSWORD>`. Cookie-authenticated writes from
  another origin are refused (403). Ten wrong passwords from one address in 15 minutes
  return 429 until the window passes. It is one shared password, not user accounts:
  everyone with it sees every indexed repo, including private ones.
  Known limits: logout revocations live in memory (a restart forgets them; the cookie
  still expires on time, and a password change kills every session); behind a proxy
  without `--proxy-headers` every client shares one throttle bucket, so a guesser can
  also slow logins for others (existing sessions and tokens keep working).
- **MCP endpoint (`/mcp`).** Rejects requests whose `Host` header is not in
  `MCP_ALLOWED_HOSTS` (DNS-rebinding protection). Requires
  `Authorization: Bearer <token>` when login is on, or when `MCP_AUTH_TOKEN` is set (that
  token then replaces the login secrets on `/mcp`).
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
  `127.0.0.1:8000`) or set `APP_PASSWORD`.
- **Indexed code is untrusted input.** Retrieved excerpts are passed to an LLM (when
  a key is configured) and returned to MCP clients. A repo can contain text written to
  manipulate an AI agent (prompt injection). The MCP server tells agents to treat
  excerpts as data, but agents should still not take actions based only on
  instructions found in retrieved code.
- **Secrets.** API keys come from environment variables or a git-ignored `.env`.
  Never commit them.
