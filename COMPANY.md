# COMPANY.md: RAG Codebase Q&A

**Pitch:** Ask any public repo questions in plain English, from a web page or from inside
your AI coding agent, and get answers grounded in the real code with `file:line`
citations. Self-hosted, and search needs no API key.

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
| [DeepWiki MCP](https://docs.devin.ai/work-with-devin/deepwiki-mcp) (Cognition) | Free, hosted, no-auth MCP server at `mcp.deepwiki.com/mcp`. Tools: `read_wiki_structure`, `read_wiki_contents`, `ask_wiki_question`. Public repos only; private needs a Devin account. | Runs on your machine; indexes on demand; raw hybrid code search instead of a generated wiki. |
| [Sourcebot](https://docs.sourcebot.dev/docs/more/mcp-server) | Self-hosted code search platform with an MCP server (`@sourcebot/mcp`, Node 18+). Tools: `search_code`, `list_repos`, `get_file_source`. Only works when self-hosting with auth disabled. | One container plus Postgres, no separate MCP process; semantic plus keyword search fused with RRF. |
| Greptile | Hosted codebase-understanding API; MCP access is via community wrappers (for example `sosacrazy126/greptile-mcp`), not verified as first-party. | Free and local; no account. |

## Business model

Open source (MIT), free to self-host. Default cost to a user is $0: local embeddings,
no LLM needed for MCP `search_code` (the user's agent does the reasoning). Optional Groq
free tier or Anthropic key for prose answers in the web UI. Possible later: a hosted
instance for teams with private-repo support (not decided; would need auth and per-user
isolation first).

## Executive status (updated 2026-12-10)

| Seat | Status | Top risk |
|---|---|---|
| CEO | MCP + incremental refresh shipped: "real, current code for your agent, locally" | 0 stars; no launch yet |
| CPO | Returning users can update a repo in one click or one MCP call, and see what changed | Agents can't read around a hit (`get_file` missing) |
| CTO | 45 tests (was 35); refresh tested against a real local git remote; stuck jobs recover on restart | Chunker mislabels import blocks (`"ioredis"`); refresh is manual only |
| CISO | Clone never prompts for credentials; failed refresh keeps the old index | Actions pinned to tags not SHAs (Scorecard); no auth on web UI/REST (localhost by design) |
| COO | CHANGELOG.md, issue and PR templates; CI smoke now also refreshes the indexed repo | Streaming deferred twice; 9 Dependabot PRs waiting on Shreyash |
| CMO | README has refresh section with real screenshot and measured numbers | No LAUNCH.md yet |
| CFO | Refresh of an unchanged repo embeds 0 chunks; embed counts recorded per sync | Real-model indexing time and LLM cost per answer still not measured by us |
| GC | No new dependencies this run | No third-party notices in image; no name/trademark search yet |

## Roadmap (priority order)

1. [x] MCP server for AI coding agents, with UI setup panel [CPO] (2026-12-09)
2. [x] Incremental refresh (changed files only, vector reuse) with a Refresh button and MCP `refresh_repo` [CTO] (2026-12-10)
3. [ ] Streaming answers (SSE) in the web UI and API [COO] (first in line)
4. [ ] LAUNCH.md drafts (Show HN, 2 subreddits, X, LinkedIn) per social post rules [CMO]
5. [ ] `get_file(repo, path, start, end)` MCP tool so agents can read around a hit [CPO]
6. [ ] Auto-refresh: re-check the commit when a repo is searched and its last sync is older than N hours (the pattern Context7 uses) [CPO/CTO]
7. [ ] Fix chunker symbol names for import/export blocks, re-run eval, publish numbers [CTO]
8. [ ] Measure real cost: indexing time and RAM for 3 repo sizes with the real model, tokens per answer [CFO]
9. [ ] First semver release v0.1.0 (CHANGELOG.md now exists) [COO]
10. [ ] Container image publishing workflow (GHCR), steps for Shreyash [COO]
11. [ ] Pin GitHub Actions to commit SHAs (OpenSSF Scorecard Pinned-Dependencies) [CISO]
12. [ ] Third-party license notices in image and repo [GC]
13. [ ] Cross-encoder re-ranking, measured with the eval set [CTO]
14. [ ] Private repos via a server-side token (never stored in the DB URL) [CISO]
15. [ ] Good first issues (3-5) and CODE_OF_CONDUCT.md [COO/CMO]
16. [ ] Name and trademark check before launch [GC]

## Launch readiness checklist (3 of 15)

- [x] LICENSE present (MIT, already chosen) [GC]
- [x] Repo public [CEO]
- [ ] CI green on every PR (green on #3; keep it) [CTO/COO]
- [ ] One-command quick start on a clean machine with a free no-key path (exists; needs a timed clean-machine check) [CPO/COO]
- [ ] README as landing page: pitch, real demo, usage, sourced comparison (mostly done; needs real-model MCP demo) [CPO/CMO]
- [x] SECURITY.md, Dependabot, least-privilege CI, no secrets, known vulns fixed (Dependabot's first pass ran 2026-12-09; its PRs wait on Shreyash) [CISO]
- [ ] Branch protection on main: CI checks only, no required reviews (set; verify job name `test` stays required) [CISO/COO]
- [ ] CONTRIBUTING.md, CODE_OF_CONDUCT.md, issue/PR templates, 3-5 good first issues (CONTRIBUTING and templates done; CoC and issues missing) [COO/CMO]
- [ ] Semver tagged release with CHANGELOG.md (CHANGELOG done; no tag yet) [COO]
- [ ] Package/container publishing workflow with steps for Shreyash [COO]
- [ ] Cost and business model section with measured numbers (refresh numbers measured; real-model numbers missing) [CFO]
- [ ] Description, homepage and topics set via REST API (description and topics set; no homepage) [CMO]
- [ ] LAUNCH.md drafted per social post rules [CMO]
- [ ] Third-party license notices [GC]
- [ ] Listed in MCP directories (official MCP registry, awesome-mcp-servers) after first release [CMO]

Not launch ready.

## Open decisions for Shreyash

- PR #2 (`fix/retrieval-tests-and-bounded-cache`, yours, open since 2026-09-10): merge or close. Runs so far have not touched `app/retrieval.py`, so it should still merge cleanly.
- 9 Dependabot PRs (#4 to #12, opened 2026-12-09): the automation only merges its own `daily/` PRs, so these need you. Major bumps worth a look first: google-genai 2 to 3, actions/checkout 4 to 7, actions/setup-python 5 to 7, python 3.12 to 3.13 base image.
- Publish a container image (GHCR needs no extra account; Docker Hub does)?
- Product name: keep "RAG Codebase Q&A" or pick something searchable before launch.

## Sources

- DeepWiki MCP docs: https://docs.devin.ai/work-with-devin/deepwiki-mcp (read 2026-12-09)
- Sourcebot MCP docs: https://docs.sourcebot.dev/docs/more/mcp-server (read 2026-12-09)
- Claude Code MCP docs (`claude mcp add --transport http`, `--header`): https://code.claude.com/docs/en/mcp (read 2026-12-09)
- Greptile community MCP wrapper: https://mcpservers.org/servers/sosacrazy126/greptile-mcp (listing only; not verified further)
- MCP Python SDK 2.3.0 (`mcp` on PyPI), read from the installed package source.
- pip-audit result for pytest 8.3.4: PYSEC-2026-1845 (run 2026-12-09).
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
