# Changelog

All notable changes to this project. The format follows
[Keep a Changelog](https://keepachangelog.com/en/1.1.0/) and the project will use
[Semantic Versioning](https://semver.org/) from its first release (v0.1.0, not tagged yet).

## [Unreleased]

### Added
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
- Database schema migrates in place on startup (new `repo_files` table, `commit_sha`,
  `last_sync` and `content_hash` columns).
- `git` never prompts for credentials during clone (`GIT_TERMINAL_PROMPT=0`), so a
  private or deleted repo fails fast instead of hanging until the timeout.

### Security
- Git host allowlist for indexing (SSRF protection), HTML escaping in the UI, optional
  bearer token and DNS-rebinding protection on `/mcp`, SECURITY.md, Dependabot,
  read-only CI token (#3).
