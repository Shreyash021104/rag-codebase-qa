# Changelog

All notable changes to this project. The format follows
[Keep a Changelog](https://keepachangelog.com/en/1.1.0/) and the project will use
[Semantic Versioning](https://semver.org/) from its first release (v0.1.0, not tagged yet).

## [Unreleased]

### Added
- Optional login. Set `APP_PASSWORD` and the web UI shows a login form, every `/api`
  route, `/docs` and `/mcp` answer 401 without a login, and scripts and agents use
  `Authorization: Bearer <API_TOKEN or password>`. Session cookies are signed,
  `HttpOnly`, `SameSite=Strict`, `Secure` on https, last `SESSION_HOURS` (7 days) and are
  revoked on **Log out**. Wrong passwords are throttled per address (429). Cross-site
  writes are refused. `/api/session`, `/api/login`, `/api/logout` are new; `/health`
  gains `auth_required`. The MCP setup panel adds the `Authorization` header when login
  is on.
- Search across repos. `GET /api/search?q=...` returns one ranked list over every ready
  repo (or `repos=1,click`), each hit tagged with its repo. MCP `search_code` accepts
  `repo="*"` or a comma-separated list. The web UI has a **Search across repos** panel
  with a repo picker.
- Search filters: `path` and `exclude` globs and `language` on `/api/search`, on
  `/ask` and `/ask/stream` (JSON body), and as `path`, `exclude_path` and `language` on
  MCP `search_code` (`path` and `language` on `ask_codebase`). Unknown languages are an
  error that lists the valid names. `/health` returns `languages`.
- **Remove** a repo: `DELETE /api/repos/{id}` and a button in the repo list. Refused
  with 409 while the repo is indexing or refreshing.
- `CODE_OF_CONDUCT.md` (Contributor Covenant 2.1).

### Fixed
- Filtered or multi-repo vector searches no longer come back short on large indexes:
  pgvector 0.8's iterative HNSW scan is turned on when available, and older pgvector
  retries a short page as an exact scan (measured: 0 of 20 rows before, 20 of 20 after,
  on 20,000 chunks with a 1% path filter).
- `search_code(limit=...)` above 8 now returns up to 20 results; the fused list used to
  be cut at 8 first.
- Source rows no longer overflow the page on phone-width screens.

- Private repos. Set `GIT_TOKENS` (`github.com=github_pat_xxx`, several hosts
  comma-separated, `host=username:token` for other hosts) and the server can index and
  refresh private repos from the web UI, the API and MCP `index_repo`. Git gets the
  token through a host-scoped credential helper passed in environment variables, so it
  is never in a URL, the database, a reply, an error or a command line, and it is only
  used when the host asks for a login.
- Repos that needed a login are marked **private** in the UI, `private` in the API
  (`repos.private`, migrated in place) and `(private)` in MCP `list_repos`, which also
  says which hosts have a token. `/health` returns `private_repo_hosts`.
- Clear errors for private repos: no token for the host, or a token the host rejected.
- `.github/workflows/release.yml`: on a `v*` tag, runs the tests and publishes the
  container image to GHCR (`ghcr.io/shreyash021104/rag-codebase-qa`). Nothing runs until
  a tag is pushed.

### Changed
- `docker compose` now publishes the app on `127.0.0.1:8000` instead of every network
  interface, because the UI has no login and may now hold private code.
- Git failures are stored as `git clone failed: <git's message>` instead of the full
  command line.
- Auto-refresh on stale search. When a repo is searched or asked about and its last
  check against the remote is older than `AUTO_REFRESH_HOURS` (default 24), the request
  is answered from the current index and an incremental refresh starts in the
  background. The web UI, MCP replies and the API (`freshness`) say when results come
  from an index that is being refreshed. Only one refresh starts per repo however many
  searches arrive; at most `AUTO_REFRESH_MAX_JOBS` (default 2) run at once; failing
  remotes are retried once per window.
- Per-repo **auto-refresh** toggle in the web UI and `PATCH /api/repos/{id}`
  (`{"auto_refresh": false}` pins a repo to its indexed commit). MCP `get_repo` shows
  the setting and when the repo was last checked.
- `repos.checked_at` and `repos.auto_refresh` columns, migrated in place.
- Read whole files, not just excerpts. Each source in the web UI has **open file**: the
  full file at the indexed commit, line numbers, cited lines highlighted, paging for big
  files. **Browse files** finds any indexed file by glob.
- MCP tools `read_file(repo, path, start_line, end_line)` (up to 500 lines per call,
  says where to continue) and `list_files(repo, pattern)`.
- REST endpoints `GET /api/repos/{id}/file` and `GET /api/repos/{id}/files`.
- MCP tool annotations: read-only tools are marked `readOnlyHint`, index and refresh are
  marked non-destructive.
- File text is stored per indexed file (`repo_files.content`, `line_count`). Older
  databases migrate in place; their next refresh fills the text in without re-embedding.
- Streaming answers in the web UI. Sources appear as soon as retrieval finishes, then
  the answer streams in word by word (Claude or Groq). A Stop button ends the answer and
  closes the LLM request. New endpoint `POST /api/repos/{id}/ask/stream` (server-sent
  events: `sources`, `token`, `done` or `error`).
- Citations in answers link to the excerpt they cite.
- Every source has a link to the cited lines on GitHub, GitLab, Codeberg or Bitbucket,
  pinned to the indexed commit (`url` on each source in the API, also in MCP
  `search_code` output).
- Time to retrieve, time to first word, total time and provider-reported token usage
  are shown under each answer.
- LAUNCH.md with draft launch posts (Show HN, r/selfhosted, r/LocalLLaMA, X, LinkedIn).
- Incremental refresh. A **Refresh** button in the web UI, `POST /api/repos/{id}/refresh`
  and the MCP tool `refresh_repo` pull a repo's latest commit and re-index only the files
  that changed. An unchanged remote is detected with `git ls-remote` without cloning.
  Vectors of unchanged chunks are reused by content hash instead of re-embedded.
- Search keeps working while a refresh runs (new status `syncing`); a failed refresh
  keeps the previous index and reports the error.
- Each repo records the indexed commit and what its last index or refresh did (files
  added, changed, removed; chunks embedded and reused; seconds), shown in the UI and in
  the MCP `get_repo` output.
- Repos whose first index failed can be retried with the same button ("Retry").
- Jobs interrupted by a server restart no longer stay stuck: refreshes return to
  `ready`, unfinished first indexes become `failed` with a retry hint.
- MCP server for AI coding agents (`search_code`, `ask_codebase`, `index_repo`,
  `get_repo`, `list_repos`) with a "Connect your AI agent" panel in the UI (#3).

### Changed
- GitHub Actions in CI are pinned to full commit SHAs (OpenSSF Scorecard
  Pinned-Dependencies). CI's docker smoke test now also streams an answer.
- Database schema migrates in place on startup (new `repo_files` table, `commit_sha`,
  `last_sync` and `content_hash` columns).
- `git` never prompts for credentials during clone (`GIT_TERMINAL_PROMPT=0`), so a
  private or deleted repo fails fast instead of hanging until the timeout.

### Security
- Git host allowlist for indexing (SSRF protection), HTML escaping in the UI, optional
  bearer token and DNS-rebinding protection on `/mcp`, SECURITY.md, Dependabot,
  read-only CI token (#3).
