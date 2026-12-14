# LAUNCH.md (DRAFTS ONLY)

Everything below is a draft for Shreyash to rewrite in his own words. Nothing here has
been posted anywhere. Follow every platform rule that requires an AI-assisted label (for
example X's "Made with AI" label), and say plainly in each post that much of the code
and these drafts were written with Claude.

Written 2026-12-14 by the CMO seat, from facts verified in the repo and in sandbox runs.

## Before posting (blockers and prerequisites)

- Product name: still "RAG Codebase Q&A". Pick the final name first (open decision in
  COMPANY.md); a launch under a generic name is hard to find later.
- Tag v0.1.0 so posts can link a release, not just `main`.
- Record a real demo with an LLM key (Groq free tier works) so the streaming answer is
  shown for real. The repo's current screenshots come from a sandbox without the
  embedding model or an LLM key; say so if you reuse them.
- Measure indexing time with the real embedding model on your own machine. Every number
  below comes from runs with a stand-in embedder.

## Raw facts (verified 2026-12-14 unless noted)

- One command: `docker compose up`, then open http://localhost:8000. No API key needed
  for indexing and search; embeddings run locally (BAAI/bge-small-en-v1.5).
- Hybrid retrieval: pgvector embeddings plus identifier-aware BM25, fused with
  reciprocal rank fusion. Chunks follow the code's own boundaries (tree-sitter).
- MCP server at `/mcp` with 6 tools: `search_code`, `ask_codebase`, `index_repo`,
  `refresh_repo`, `get_repo`, `list_repos`. `search_code` needs no LLM key.
- Incremental refresh: unchanged remote checked with `git ls-remote` in 0.41 s; a
  3-file change on pallets/click re-embedded 0 chunks and reused 67 (2026-12-10 run).
- pallets/click: 145 files, 1,330 chunks, indexed in 2.53 s in the sandbox; retrieval
  for a question took 17 ms (stand-in embedder, so real-model indexing is slower).
- Streaming answers: sources arrive first, then the answer word by word; Stop closes the
  LLM request. Every source links to the exact lines on GitHub, GitLab, Codeberg or
  Bitbucket, pinned to the indexed commit.
- 62 automated tests, CI runs them plus a docker compose smoke test that indexes a real
  repo, queries it over MCP, streams an answer and refreshes it.
- MIT licensed. Public repo.
- Limitations to admit: public repos only; no auth on the web UI (meant for localhost);
  answer quality with an LLM not yet measured by us; real-model indexing time not yet
  measured by us.

## Show HN

Rule check (https://news.ycombinator.com/showhn.html, read 2026-12-14): "Show HN is for
something you've made that other people can play with." Also: "The project should be
non-trivial. Don't post quickly-generated one-offs" and "Please don't ask friends to
upvote or comment." It is on topic as a thing people can run on their computers.

- **Angle:** your coding agent reads the real code of a library before it answers, and
  nothing leaves your machine.
- **Draft title:** Show HN: Self-hosted code search for your AI agent, with line-cited sources
- **Draft text:**
  > I kept watching my coding agent guess about libraries it had never read. So I built
  > a small server that indexes a public repo and lets the agent search it over MCP.
  > Search mixes embeddings with keyword matching, because embeddings miss exact names
  > like parseConfig. It runs with docker compose and needs no API key for search.
  > Refreshing a repo only re-embeds files that changed. The web UI streams answers and
  > every source links to the exact lines at the indexed commit. Public repos only for
  > now, and I have not measured answer quality with an LLM yet. A lot of the code was
  > written with Claude.
- **Add one thing only you know:** why you built this, what broke, or what you learned.

## Reddit: r/selfhosted

Rule check (rules wiki mirror https://axebps-redlib.hf.space/r/selfhosted/wiki/rules,
read 2026-12-14; check the live sidebar before posting): Rule 5, "any content that is
posted to the subreddit must involve a self-hosted application, service, website, etc."
Rule 2 lists "Announce your affiliation with the product" and "Engage! (this is a big
one, as POST-and-runs do not do well here)."

- **Angle:** a self-hosted alternative to hosted code Q&A for your agent; no account.
- **Draft:**
  > I made this (disclosure: it's my project). It's a self-hosted server that indexes a
  > public git repo so you, or your AI coding agent over MCP, can ask questions and get
  > answers with file:line sources. docker compose up, Postgres with pgvector inside,
  > no API key for search. Refresh only re-embeds changed files. No auth on the web UI
  > yet, so keep it on localhost or behind your proxy. Happy to answer questions.
- **Add one thing only you know.**

## Reddit: r/LocalLLaMA (probably skip; read this first)

Rule check (wiki mirror https://r.datuan.dev/r/LocalLLaMA/wiki/index, read 2026-12-14):
Rule 4, "Limit Self Promotion": "The 1/10th rule is a good guideline: self-promotion
should not be more than 10% of your content." Rule 3: "Completely/primarily LLM
generated copy, code is not allowed". General Counsel's view: much of this repo's
code was written with Claude, so a post here likely breaks Rule 3. Post only if you
can honestly say the code is mainly yours, and write the post fully yourself.

- **Angle:** local embeddings, no API key, works with a local or free-tier LLM.
- **Draft:**
  > Built a local code Q&A server: bge-small embeddings on CPU, pgvector plus BM25
  > fused with RRF, tree-sitter chunks. No key needed for search; Groq's free tier or
  > Claude for prose answers, streamed. Not tested with a local LLM yet.
- **Add one thing only you know.**

## X (under 280 characters)

- **Angle:** stop your agent guessing about a library's internals.
- **Draft (222 characters):**
  > My coding agent kept guessing about libraries it hadn't read. Built a small
  > self-hosted server it can search over MCP. Hybrid search, file:line sources,
  > refresh re-embeds only changed files. Public repos only for now. #MCP
- Use X's "Made with AI" label if the post or media qualifies.
- **Add one thing only you know.**

## LinkedIn

- **Angle:** what you learned building retrieval for code.
- **Draft:**
  > Side project: a self-hosted server that lets an AI coding agent search a repo's real
  > code before answering. The lesson that surprised me: embeddings alone miss exact
  > names like parseConfig, so search combines them with keyword matching. The repo is
  > open source (MIT). It only handles public repos so far.
- **Add one thing only you know.**

## Awesome lists and directories (after v0.1.0)

- punkpeye/awesome-mcp-servers (https://github.com/punkpeye/awesome-mcp-servers),
  section "Developer Tools" (`### 💻 Developer Tools`), or "end to end RAG platforms"
  (`### 🔎 end to end RAG platforms`). Use the list's legend markers for a Python,
  local service (🐍 🏠). Headings checked 2026-12-14.
- The official MCP registry, once a release exists (listing steps not yet researched).
