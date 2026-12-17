# COMPANY.md: RAG Codebase Q&A

**Pitch:** Ask any public repo questions in plain English, from a web page or from inside
your AI coding agent, and get answers grounded in the real code with `file:line`
citations. Self-hosted, search needs no API key, and your own private repos work with a
read-only token that never leaves the server.

## Problem

LLMs and coding agents answer fluently about code they have not read, and are often
wrong about the specific library in front of you. Retrieval fixes that only if
retrieval is good, and code breaks naive RAG: fixed-size chunks cut functions in half,
and embeddings miss exact identifiers like `parseConfig`.

## Target user

A developer who works with an AI coding agent (Claude Code, Cursor, VS Code) and keeps
needing it to understand a third-party or unfamiliar repo: a dependency's internals, an
open-source project they want to contribute to, a codebase they just joined. They want it
local, free, and without sending code to a new SaaS.

## Competitors

| Product | What it is | How we differ |
|---|---|---|
| [DeepWiki MCP](https://docs.devin.ai/work-with-devin/deepwiki-mcp) (Cognition) | Free, hosted, no-auth MCP server at `mcp.deepwiki.com/mcp`. Tools: `read_wiki_structure`, `read_wiki_contents`, `ask_wiki_question`. Public repos only; private needs a Devin account and "the Devin MCP server with your Devin API key". | Runs on your machine; indexes on demand; raw hybrid code search instead of a generated wiki; private repos with your own read-only token, no account. |
| [Sourcebot](https://docs.sourcebot.dev/docs/more/mcp-server) | Self-hosted code search platform with an MCP server; accounts (email/password, SSO) on by default and cannot be turned off (read 2026-12-17) (`@sourcebot/mcp`, Node 18+). Tools (re-read 2026-12-15): `grep`, `glob`, `list_tree`, `read_file` (max 500 lines), `list_repos` and git history tools. `search_code` filters by repo ids and languages; query syntax has `repo:`, `file:`, `lang:` and `-` negation (read 2026-12-17). 2026-12-09 reading: only works when self-hosting with auth disabled (not re-checked). | One container plus Postgres, no separate MCP process; semantic plus keyword search fused with RRF; both offer line-range file reads and repo/language filters; we also take path include/exclude globs on `search_code`. |
| Greptile | Hosted codebase-understanding API; MCP access is via community wrappers (for example `sosacrazy126/greptile-mcp`), not verified as first-party. | Free and local; no account. |

## Business model

Open source (MIT), free to self-host. Default cost to a user is $0: local embeddings,
no LLM needed for MCP `search_code` (the user's agent does the reasoning). Optional Groq
free tier or Anthropic key for prose answers in the web UI. Possible later: a hosted
instance for teams with private-repo support (not decided; would need auth and per-user
isolation first).

## Executive status (updated 2026-12-17 20:10 IST)

| Seat | Status | Top risk |
|---|---|---|
| CEO | A team can now share one server over private code with one password | 0 stars; no launch yet |
| CPO | Login form, Log out, MCP setup commands include the token when login is on | One shared password, not per-user accounts |
| CTO | 160 tests (was 135); pure ASGI gate, streaming unaffected | Chunker symbol names for import/export blocks still wrong |
| CISO | UI, REST and MCP locked by `APP_PASSWORD`; throttle, cross-site check, revocable sessions | Logout revocations live in memory; no per-user audit |
| COO | CI smoke now restarts compose with a password and checks every door | No tag yet; 9 Dependabot PRs and PR #2 waiting on Shreyash |
| CMO | README "Share it with your team" section, real screenshot, sourced login comparison row | Generic name: 190 GitHub repos are named `codebase-qa` |
| CFO | Login adds no dependency, table or service: $0 | Real-model tokens and indexing time still not measured |
| GC | No new third-party code (stdlib `hmac`, `secrets`) | No trademark database search; no third-party notices |

## Roadmap (priority order)

1. [x] MCP server for AI coding agents, with UI setup panel [CPO] (2026-12-09)
2. [x] Incremental refresh (changed files only, vector reuse) with a Refresh button and MCP `refresh_repo` [CTO] (2026-12-10)
3. [x] Streaming answers (SSE) in the web UI and API, clickable citations, commit-pinned source links [COO/CPO] (2026-12-14)
4. [x] LAUNCH.md drafts (Show HN, 2 subreddits, X, LinkedIn) per social post rules [CMO] (2026-12-14)
5. [x] Read whole files: MCP `read_file`/`list_files`, REST endpoints, UI file viewer and Browse files, MCP tool annotations [CTO/CPO] (2026-12-15)
6. [x] Auto-refresh on stale search with a per-repo pin, UI/MCP/API freshness notes, job cap and failure back-off [CPO/CTO] (2026-12-15)
7. [ ] Fix chunker symbol names for import/export blocks, re-run eval, publish numbers [CTO] (first next)
8. [ ] Measure real cost: indexing time and RAM for 3 repo sizes with the real model, tokens per answer (the UI now shows tokens per answer; needs a run with a key) [CFO]
9. [ ] First semver release v0.1.0 (CHANGELOG.md exists; `release.yml` publishes on the tag) [COO] (first in line; needs Shreyash's go)
10. [x] Container image publishing workflow (GHCR) on `v*` tags, steps for Shreyash [COO] (2026-12-16)
11. [x] Pin GitHub Actions to commit SHAs (OpenSSF Scorecard Pinned-Dependencies) [CISO] (2026-12-14)
12. [ ] Third-party license notices in image and repo [GC]
13. [ ] Cross-encoder re-ranking, measured with the eval set [CTO]
14. [x] Private repos via a server-side token: host-scoped credential helper, `private` marker in UI/API/MCP, clear errors [CISO/CTO] (2026-12-16)
15. [ ] Good first issues (3-5) and CODE_OF_CONDUCT.md [COO/CMO]
16. [ ] Name and trademark check before launch (GitHub search done 2026-12-15: 190 repos named `codebase-qa`; trademark databases not searched) [GC]
17. [ ] Push webhooks (GitHub) so a push refreshes the index without waiting for a search [CTO/COO]
18. [x] Optional login for the web UI, REST API and MCP: `APP_PASSWORD`, `API_TOKEN`, signed revocable sessions, throttle, cross-site check [CISO] (2026-12-17)
19. [x] Cross-repo search with path/exclude/language filters, Remove a repo, filtered HNSW fix [CMO/CTO/CPO] (2026-12-17)
20. [ ] Symbol filter and per-language chunk counts (listed as good first contributions) [CTO]
21. [ ] Per-user accounts (invite, roles, audit of who read which private repo) behind the same gate [CPO]

## Launch readiness checklist (6 of 15)

- [x] LICENSE present (MIT, already chosen) [GC]
- [x] Repo public [CEO]
- [ ] CI green on every PR (green on #3, #13, #14, #15; keep it) [CTO/COO]
- [ ] One-command quick start on a clean machine with a free no-key path (exists; needs a timed clean-machine check) [CPO/COO]
- [ ] README as landing page: pitch, real demo, usage, sourced comparison (mostly done; cross-repo search section, screenshot and filter comparison row added 2026-12-17; needs a real-model demo with an LLM answer) [CPO/CMO]
- [x] SECURITY.md, Dependabot, least-privilege CI, no secrets, known vulns fixed (Dependabot's first pass ran 2026-12-09; its PRs wait on Shreyash) [CISO]
- [x] Branch protection on main: CI checks only, no required reviews (verified 2026-12-14: required check `test`, strict, 0 approvals) [CISO/COO]
- [ ] CONTRIBUTING.md, CODE_OF_CONDUCT.md, issue/PR templates, 3-5 good first issues (CONTRIBUTING, templates and CoC done 2026-12-17; good first ideas listed in CONTRIBUTING, not yet filed as issues) [COO/CMO]
- [ ] Semver tagged release with CHANGELOG.md (CHANGELOG done; no tag yet) [COO]
- [x] Package/container publishing workflow with steps for Shreyash (`release.yml`, 2026-12-16; steps: `git tag v0.1.0 && git push origin v0.1.0`, then optionally make the GHCR package public in its settings) [COO]
- [ ] Cost and business model section with measured numbers (refresh numbers measured; real-model numbers missing) [CFO]
- [ ] Description, homepage and topics set via REST API (description and topics set; no homepage) [CMO]
- [x] LAUNCH.md drafted per social post rules (2026-12-14) [CMO]
- [ ] Third-party license notices [GC]
- [ ] Listed in MCP directories (official MCP registry, awesome-mcp-servers) after first release [CMO]

Not launch ready.

## Open decisions for Shreyash

- PR #2 (`fix/retrieval-tests-and-bounded-cache`, yours, open since 2026-09-10): merge or close. The 2026-12-17 run changed `app/retrieval.py` (cross-repo search), so #2 may now need a rebase.
- 9 Dependabot PRs (#7 to #12 from 2026-12-09, #18 to #20 from 2026-12-16; #4 to #6 were superseded): the automation only merges its own `daily/` PRs, so these need you. Major bumps worth a look first: google-genai 2 to 3, actions/checkout 4 to 7, actions/setup-python 5 to 7, python 3.12 to 3.15 base image.
- Code of Conduct contact: CODE_OF_CONDUCT.md tells people to reach you through your GitHub profile. If you want a dedicated email, add it there.
- Publish a container image? The GHCR workflow is merged and does nothing until you push
  a `v*` tag. GHCR needs no extra account or secret; Docker Hub would.
- Try private repos yourself: a GitHub fine-grained token with only Contents and
  Metadata read-only, on the repos you choose, then `GIT_TOKENS=github.com=<token>
  docker compose up`. This sandbox could not test against a real private GitHub repo.
- Product name: keep "RAG Codebase Q&A" or pick something searchable before launch. A
  GitHub search on 2026-12-15 found 190 repos named `codebase-qa` (one with a nearly
  identical pitch) and an MCP listing called "Codebase Q&A" on mcpmarket.com.

## Sources

- DeepWiki MCP docs: https://docs.devin.ai/work-with-devin/deepwiki-mcp (read 2026-12-09)
- Sourcebot MCP docs: https://docs.sourcebot.dev/docs/more/mcp-server (read 2026-12-09)
- Claude Code MCP docs (`claude mcp add --transport http`, `--header`): https://code.claude.com/docs/en/mcp (read 2026-12-09)
- Greptile community MCP wrapper: https://mcpservers.org/servers/sosacrazy126/greptile-mcp (listing only; not verified further)
- MCP Python SDK 2.3.0 (`mcp` on PyPI), read from the installed package source.
- pip-audit result for pytest 8.3.4: PYSEC-2026-1845 (run 2026-12-09).
- Anthropic streaming events (`content_block_delta`, `text_delta`): https://platform.claude.com/docs/en/build-with-claude/streaming (read 2026-12-14)
- Show HN guidelines: https://news.ycombinator.com/showhn.html (read 2026-12-14)
- r/selfhosted rules (wiki mirror): https://axebps-redlib.hf.space/r/selfhosted/wiki/rules (read 2026-12-14)
- r/LocalLLaMA rules (wiki mirror): https://r.datuan.dev/r/LocalLLaMA/wiki/index (read 2026-12-14)
- awesome-mcp-servers section headings: https://github.com/punkpeye/awesome-mcp-servers (cloned 2026-12-14)
- Sourcebot MCP tools now (`grep`, `glob`, `list_tree`, `read_file` with `offset`/`limit`, max 500 lines): https://docs.sourcebot.dev/docs/mcp/tools/repositories-and-git.md and https://docs.sourcebot.dev/docs/mcp/tools/code-search.md (read 2026-12-15)
- Sourcebot `GET /api/source` (repo, path, ref; no line range): https://docs.sourcebot.dev/api-reference/git/get-file-contents (read 2026-12-15)
- searchfox-mcp `get_file` (repo, path only): https://glama.ai/mcp/servers/canova/searchfox-mcp/tools/get_file (read 2026-12-15)
- MCP tool annotations (`readOnlyHint` etc., hints only, defaults cautious): https://blog.modelcontextprotocol.io/posts/2026-03-16-tool-annotations/ (read 2026-12-15)
- Sourcebot settings (`reindexIntervalMs` default 1 hour, `maxRepoIndexingJobConcurrency` default 8): https://docs.sourcebot.dev/docs/configuration/config-file.md (read 2026-12-15)
- GitHub repository search `codebase-qa in:name`: 190 results (run 2026-12-15 via the REST API)
- mcpmarket.com "Codebase Q&A" listing: https://mcpmarket.com/server/codebase-q-a (search result only, not opened)
- DeepWiki MCP private repos ("free, remote, no-authentication-required ... public repositories"; private via Devin MCP with a Devin API key): https://docs.devin.ai/work-with-devin/deepwiki-mcp.md (stored copy dated 2026-10-28, read 2026-12-16)
- Sourcebot private GitHub auth (`"token": {"env": "GITHUB_TOKEN"}`; fine-grained PAT Contents + Metadata read-only): https://docs.sourcebot.dev/docs/connections/github.md (read 2026-12-16)
- Git credential helpers (exact host matching, `credential.<URL>.helper`, "!" shell snippets, empty value resets the list): https://git-scm.com/docs/gitcredentials (read 2026-12-16)
- Sourcebot search syntax (`repo:`, `file:`, `lang:`, `-` negation): https://docs.sourcebot.dev/docs/features/search/syntax-reference.md (read 2026-12-17)
- `@sourcebot/mcp` 1.0.4 `search_code` parameters (`filterByRepoIds`, `filterByLanguages`; no path filter): https://www.npmjs.com/package/%40sourcebot%2Fmcp (stored copy, date unknown, read 2026-12-17)
- DeepWiki MCP `ask_wiki_question` ("Ask any question about a GitHub repository"; no multi-repo option documented): https://docs.devin.ai/work-with-devin/deepwiki-mcp.md (read 2026-12-17)
- pgvector HNSW filtered search, measured locally with pgvector 0.8.1 (20,000 chunks, 1% path filter: 0 rows plain, 20 with `hnsw.iterative_scan`), 2026-12-17
- Contributor Covenant 2.1 text: https://github.com/EthicalSource/contributor_covenant (`content/version/2/1/code_of_conduct.md`, cloned 2026-12-17)
- Sourcebot auth ("Email and password authentication is enabled by default"; email codes, SSO; FAQ: "not possible to disable the authentication system"): https://docs.sourcebot.dev/docs/configuration/auth/overview and https://docs.sourcebot.dev/docs/configuration/auth/faq (read 2026-12-17)
- Jupyter Server security (token auth on by default, `Authorization: token ...`, optional password, cookie after login): https://jupyter-server.readthedocs.io/en/stable/operators/security.html (read 2026-12-17)
- OWASP Session Management Cheat Sheet (64+ bits of session id entropy, HttpOnly/Secure/SameSite, server-side expiry): https://cheatsheetseries.owasp.org/cheatsheets/Session_Management_Cheat_Sheet.html (read 2026-12-17)
- Context7 library freshness (on-request check, 1 to 45 day thresholds, manual refresh): https://context7.com/docs/library-updates (read 2026-12-10)
- Sourcegraph repo update frequency (polls, 45 s to 8 h): https://sourcegraph.com/docs/admin/repo/update-frequency (read 2026-12-10)
- DeepWiki docs (no refresh interval stated; "regenerate your wiki"): https://docs.devin.ai/de/work-with-devin/deepwiki.md (read 2026-12-10)
- LiveKit community thread on an outdated DeepWiki repo: https://community.livekit.io/t/livekit-livekit-composite-repo-seems-outdates/328 (read 2026-12-10)

## Decision Log

- **2026-12-09:** Shreyash approved running this repo without required PR approvals
  (approving review count 0) while keeping the required CI status check (`test`).
- **2026-12-09 20:10 IST:** First leadership meeting. Shipped an MCP server so AI coding
  agents can search indexed repos with no API key, bundled with an SSRF allowlist and
  other security hygiene. CTO (incremental re-index) and COO (streaming) deferred.
  Minutes: [meetings/2026-12-09-2010.md](meetings/2026-12-09-2010.md).
- **2026-12-10 12:10 IST:** Second meeting. Shipped incremental refresh (Refresh button,
  REST endpoint, MCP `refresh_repo`; only changed files re-chunked, vectors reused by
  content hash, old index stays live). COO (streaming) deferred again and is first next;
  CMO (LAUNCH.md) waits one meeting. Minutes: [meetings/2026-12-10-1210.md](meetings/2026-12-10-1210.md).
- **2026-12-14 12:10 IST:** Third meeting. Shipped streaming answers (SSE endpoint, Claude
  and Groq, Stop closes the LLM request), clickable citations and commit-pinned source
  links (UI, API and MCP), bundled with LAUNCH.md and SHA-pinned actions. CTO (`get_file`)
  deferred and is first next. Minutes: [meetings/2026-12-14-1210.md](meetings/2026-12-14-1210.md).
- **2026-12-15 04:10 IST:** Fourth meeting. Shipped whole-file reading: MCP `read_file`
  and `list_files`, REST endpoints, an "open file" viewer with highlighted cited lines and
  a Browse files finder, backed by stored file text (old DBs backfill on refresh without
  re-embedding). Bundled MCP tool annotations and a CI smoke step. COO (release) and CPO
  (auto-refresh) deferred; auto-refresh is first next. Minutes: [meetings/2026-12-15-0410.md](meetings/2026-12-15-0410.md).
- **2026-12-15 20:10 IST:** Fifth meeting. Shipped auto-refresh on stale search: a search
  on a repo not checked for 24 h answers at once and refreshes it in the background (one
  job per repo, two at once, failures back off), with notes in the UI, MCP and API and a
  per-repo pin. COO (v0.1.0 release) deferred again and is first next.
  Minutes: [meetings/2026-12-15-2010.md](meetings/2026-12-15-2010.md).
- **2026-12-16 12:10 IST:** Sixth meeting. Shipped private repos: a read-only token in
  `GIT_TOKENS` reaches git only through a host-scoped credential helper (never a URL, the
  DB, argv or an error), repos that needed a login are marked private, failures explain
  themselves. Bundled compose bound to localhost and a GHCR release workflow. CISO's first
  win. Minutes: [meetings/2026-12-16-1210.md](meetings/2026-12-16-1210.md).
- **2026-12-17 04:10 IST:** Seventh meeting. Shipped search across all indexed repos
  with path, exclude and language filters (UI, REST `/api/search`, MCP `repo="*"`), a
  Remove button, and a fix for filtered HNSW searches that returned 0 of 20 rows on
  large indexes. Bundled CODE_OF_CONDUCT.md. CMO's first win; CISO's login is first next.
  Minutes: [meetings/2026-12-17-0410.md](meetings/2026-12-17-0410.md).
- **2026-12-17 20:10 IST:** Eighth meeting. Shipped optional login: one `APP_PASSWORD`
  locks the web UI, REST API and MCP; browsers get signed, revocable `HttpOnly`
  `SameSite=Strict` sessions, scripts and agents use bearer tokens, wrong passwords are
  throttled. CPO (accounts) and CTO (chunker) deferred; chunker fix is first next.
  Minutes: [meetings/2026-12-17-2010.md](meetings/2026-12-17-2010.md).
