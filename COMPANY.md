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

## Executive status (updated 2026-12-09)

| Seat | Status | Top risk |
|---|---|---|
| CEO | MCP shipped; positioning is now "real code for your agent, locally" | 0 stars; no launch yet |
| CPO | Agent users get value with zero keys; UI has copyable setup | Docker build takes minutes on first run |
| CTO | 35 tests (was 6), incl. end-to-end index + MCP search | Chunker mislabels some import blocks (`"ioredis"`); wholesale re-index |
| CISO | SSRF allowlist, UI escaping, MCP Host checks + optional token, SECURITY.md, Dependabot, CI read-only token | No auth on web UI/REST (documented, localhost by design) |
| COO | CI checks the MCP endpoint against the real model in Docker | No release, no CHANGELOG, no published image |
| CMO | README has MCP section, real screenshot, sourced comparison | No LAUNCH.md yet |
| CFO | $0 default path | Real-model indexing time and LLM cost per question not measured by us |
| GC | MIT; deps MIT/Apache-2.0/LGPL-3.0 (psycopg) | No third-party notices in image; no name/trademark search yet |

## Roadmap (priority order)

1. [x] MCP server for AI coding agents, with UI setup panel [CPO] (2026-12-09)
2. [ ] Streaming answers (SSE) in the web UI and API [COO]
3. [ ] Incremental re-index (changed files only) with a Refresh button and MCP `refresh_repo` [CTO]
4. [ ] Fix chunker symbol names for import/export blocks, re-run eval, publish numbers [CTO]
5. [ ] `get_file(repo, path, start, end)` MCP tool so agents can read around a hit [CPO]
6. [ ] Measure real cost: indexing time and RAM for 3 repo sizes, tokens per answer [CFO]
7. [ ] LAUNCH.md drafts (Show HN, 2 subreddits, X, LinkedIn) per social post rules [CMO]
8. [ ] First semver release v0.1.0 with CHANGELOG.md [COO]
9. [ ] Container image publishing workflow (GHCR), steps for Shreyash [COO]
10. [ ] Third-party license notices in image and repo [GC]
11. [ ] Cross-encoder re-ranking, measured with the eval set [CTO]
12. [ ] Private repos via a server-side token (never stored in the DB URL) [CISO]
13. [ ] Good first issues (3-5) and issue/PR templates, CODE_OF_CONDUCT.md [COO/CMO]
14. [ ] Name and trademark check before launch [GC]

## Launch readiness checklist (2 of 15)

- [x] LICENSE present (MIT, already chosen) [GC]
- [x] Repo public [CEO]
- [ ] CI green on every PR (green on this PR is the first data point; keep it) [CTO/COO]
- [ ] One-command quick start on a clean machine with a free no-key path (exists; needs a timed clean-machine check) [CPO/COO]
- [ ] README as landing page: pitch, real demo, usage, sourced comparison (mostly done; needs real-model MCP demo) [CPO/CMO]
- [ ] SECURITY.md, Dependabot, least-privilege CI, no secrets, known vulns fixed (all done this run; ticks after Dependabot's first pass) [CISO]
- [ ] Branch protection on main: CI checks only, no required reviews (set; verify job name `test` stays required) [CISO/COO]
- [ ] CONTRIBUTING.md, CODE_OF_CONDUCT.md, issue/PR templates, 3-5 good first issues [COO/CMO]
- [ ] Semver tagged release with CHANGELOG.md [COO]
- [ ] Package/container publishing workflow with steps for Shreyash [COO]
- [ ] Cost and business model section with measured numbers [CFO]
- [ ] Description, homepage and topics set via REST API (description and topics set; no homepage) [CMO]
- [ ] LAUNCH.md drafted per social post rules [CMO]
- [ ] Third-party license notices [GC]
- [ ] Listed in MCP directories (official MCP registry, awesome-mcp-servers) after first release [CMO]

Not launch ready.

## Open decisions for Shreyash

- PR #2 (`fix/retrieval-tests-and-bounded-cache`, yours, open since 2026-09-10): merge or close. This run did not touch `app/retrieval.py` so it should still merge cleanly.
- Publish a container image (GHCR needs no extra account; Docker Hub does)?
- Product name: keep "RAG Codebase Q&A" or pick something searchable before launch.

## Sources

- DeepWiki MCP docs: https://docs.devin.ai/work-with-devin/deepwiki-mcp (read 2026-12-09)
- Sourcebot MCP docs: https://docs.sourcebot.dev/docs/more/mcp-server (read 2026-12-09)
- Claude Code MCP docs (`claude mcp add --transport http`, `--header`): https://code.claude.com/docs/en/mcp (read 2026-12-09)
- Greptile community MCP wrapper: https://mcpservers.org/servers/sosacrazy126/greptile-mcp (listing only; not verified further)
- MCP Python SDK 2.3.0 (`mcp` on PyPI), read from the installed package source.
- pip-audit result for pytest 8.3.4: PYSEC-2026-1845 (run 2026-12-09).

## Decision Log

- **2026-12-09:** Shreyash approved running this repo without required PR approvals
  (approving review count 0) while keeping the required CI status check (`test`).
- **2026-12-09 20:10 IST:** First leadership meeting. Shipped an MCP server so AI coding
  agents can search indexed repos with no API key, bundled with an SSRF allowlist and
  other security hygiene. CTO (incremental re-index) and COO (streaming) deferred.
  Minutes: [meetings/2026-12-09-2010.md](meetings/2026-12-09-2010.md).
