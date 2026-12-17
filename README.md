# RAG-Powered Codebase Q&A Assistant

Paste a GitHub repo (public, or your own private one with a read-only token), wait a
few seconds for indexing, then ask questions in
plain English — "how does the token bucket refill?", "where is send_file
implemented?" — and get answers grounded in the actual code, citing real files and
line numbers instead of hallucinated generalities.

<p align="center">
  <img src="docs/demo.gif" alt="Asking a codebase questions in plain English and getting answers with file:line citations" width="100%" />
  <br>
  <em>Ask a repo questions in plain English; get answers grounded in the real code with file:line citations. (<a href="docs/demo.mp4">full-quality video</a>)</em>
</p>

## Run it in one command

Self-hostable, and **no API key required** — embeddings run locally, so you can
index a repo and get cited retrieval results with nothing but Docker installed:

```bash
git clone https://github.com/Shreyash021104/rag-codebase-qa
cd rag-codebase-qa
docker compose up          # Postgres+pgvector and the app, wired together
# open http://localhost:8000
```

The first `docker compose up` builds the image (installs deps, bakes in the embedding
model) — a few minutes; after that it's instant. Want synthesized prose answers on
top of the retrieved code? Set a free [Groq](https://console.groq.com) key first:
`export GROQ_API_KEY=...` then `docker compose up`.

Prefer a manual (non-Docker) setup? See [Running locally](#running-locally).

The compose file publishes the app on `127.0.0.1:8000` only. To share it with your team,
set a password first: see [Share it with your team](#share-it-with-your-team-optional-login).

## Use it from your AI coding agent (MCP)

The same server is also an [MCP](https://modelcontextprotocol.io) server, so Claude
Code, Cursor or VS Code can search the repos you index instead of guessing about
them. With `docker compose up` running:

```bash
claude mcp add --transport http codebase-qa http://localhost:8000/mcp
```

Cursor (`.cursor/mcp.json`), or VS Code (`.vscode/mcp.json`, with `servers` as the
top-level key and `"type": "http"` added):

```json
{ "mcpServers": { "codebase-qa": { "url": "http://localhost:8000/mcp" } } }
```

The web UI shows these snippets with the right address filled in
(**Connect your AI agent**):

<p align="center"><img src="docs/mcp-connect.png" alt="The Connect your AI agent panel in the web UI, showing the claude mcp add command and the Cursor JSON config" width="80%"></p>

Tools the agent gets:

| Tool | What it does |
|---|---|
| `search_code(repo, query, limit=8)` | Hybrid search (vectors + identifier-aware BM25), ranked excerpts with `file:line` citations. **No LLM key needed**: your agent is the LLM. |
| `read_file(repo, path, start_line=1, end_line=None)` | The file's lines at the indexed commit, numbered, up to 500 per call, with the `start_line` to read on. Lets the agent see the whole function, the imports and the callers around a hit. |
| `list_files(repo, pattern="")` | Indexed paths with line counts, filtered by a glob (`*.py`, `src/**`). |
| `ask_codebase(repo, question)` | Prose answer with citations, if this server has a Groq/Anthropic key; otherwise the excerpts. |
| `index_repo(url)` | Starts indexing a public repo in the background. Reuses an existing index of the same URL. |
| `refresh_repo(repo)` | Pulls the latest commit and re-indexes only the files that changed. Search keeps working meanwhile. Rarely needed: a search on a repo not checked for `AUTO_REFRESH_HOURS` refreshes it in the background on its own. |
| `get_repo(repo)` / `list_repos()` | Indexing status, the indexed commit, what the last refresh changed, and what is available. |

Read-only tools (`search_code`, `read_file`, `list_files`, `get_repo`, `list_repos`)
carry the MCP `readOnlyHint` annotation, so clients that trust this server can run them
without asking each time.

`repo` can be an id, a name (`flask`), `owner/name` (`pallets/flask`) or the URL. A
real session against this repo's sister project (code excerpts trimmed; recorded in a
sandbox that used a stand-in embedder, so ranking with the real bge model can differ):

```text
> index_repo("https://github.com/Shreyash021104/distributed-rate-limiter-gateway")
Indexing started: id=1 distributed-rate-limiter-gateway. Poll get_repo('1').
> search_code("Shreyash021104/distributed-rate-limiter-gateway", "tokenBucket refill", limit=3)
3 result(s) from distributed-rate-limiter-gateway (https://github.com/Shreyash021104/distributed-rate-limiter-gateway), best first:
[1] src/limiters/tokenBucket.ts:18-21 (TokenBucketOptions)
[2] src/limiters/tokenBucket.ts:6-16 ("ioredis")
[3] src/limiters/tokenBucket.ts:23-51 (TokenBucketLimiter)
```

For clients that launch a subprocess instead of connecting over HTTP, there is a stdio
mode: `python -m app.mcp_server` (needs `DATABASE_URL`).

**Exposing it beyond localhost?** Turn on the login (`APP_PASSWORD`, below): `/mcp` then
needs `Authorization: Bearer <token>` too (in Claude Code add `--header "Authorization:
Bearer ..."`; the setup panel in the UI shows the exact command). Add your hostname to
`MCP_ALLOWED_HOSTS`. A separate `MCP_AUTH_TOKEN` still works and takes priority on `/mcp`.

## Read the code around a hit

A search result is an excerpt. Often the answer is ten lines above it (the imports, the
class it belongs to) or in the caller below it. So the server keeps the full text of
every indexed file, exactly as it was at the indexed commit, and serves it three ways:

- **Web UI:** every source has **open file**. It opens the whole file with line numbers,
  the cited lines highlighted and scrolled into view, and "Show earlier/later lines" to
  page through big files. **Browse files** under the question box finds any indexed file
  by glob.
- **MCP:** `read_file(repo, path, start_line, end_line)` and `list_files(repo, pattern)`.
- **REST:** `GET /api/repos/{id}/file?path=src/app.py&start=40&end=90` and
  `GET /api/repos/{id}/files?pattern=*.py`.

<p align="center"><img src="docs/file-viewer.png" alt="The file viewer in the web UI showing src/click/core.py at commit 656c391 with the cited lines 239 to 358 highlighted" width="80%"></p>

```text
> read_file("pallets/click", "src/click/core.py", start_line=2400)
src/click/core.py lines 2400-2899 of 4361 (click @ 656c391b60c9)
https://github.com/pallets/click/blob/656c391b60c93f2cb052967f7e9c66a8d678900d/src/click/core.py#L2400-L2899
2400
2401      def format_commands(self, ctx: Context, formatter: HelpFormatter) -> None:
...
[truncated at 2899 of 4361 lines; call read_file again with start_line=2900]
```

Why store the text instead of gluing chunks back together: on pallets/click, 2,018 of
40,161 lines (5%) are in no chunk at all (blank lines and comments between top-level
definitions), so a rebuilt file would have holes. Storing it costs 1.3 MB of text for
145 files (664 kB on disk after Postgres compression) next to 6.2 MB for the chunks
table. A read takes about 20 ms. Reads come only from the database, so a path like
`../../etc/passwd` is just a name that is not in the index.

Repos indexed by an older version answer `read_file` with "refresh it once"; that
refresh clones once to fill the text in, even if the remote has not moved, without
re-embedding anything.

## Keep an index fresh: incremental refresh

Repos move. Click **Refresh** next to a repo in the web UI (or call
`refresh_repo` from your agent, or `POST /api/repos/{id}/refresh`) and the server:

1. Asks the remote for its current commit with `git ls-remote`. If it matches the
   indexed commit, it stops there: no clone, no embedding, about half a second.
2. Otherwise clones, hashes every file, and compares with the hashes stored at the last
   index. Only added and changed files are re-chunked.
3. Before embedding a chunk, it checks whether an identical chunk was embedded before
   and reuses that vector. Editing one function in a big file re-embeds that function,
   not the whole file.
4. Swaps the new chunks in with a single database transaction. The old index keeps
   answering searches until the moment of the swap, and a refresh that fails (repo
   deleted, network down) leaves the old index in place and reports why.

<p align="center"><img src="docs/refresh.png" alt="A repo row in the web UI showing the indexed commit and the last refresh: 0 added, 3 changed, 0 removed files, 0 chunks embedded, 67 reused, 0.85 seconds" width="80%"></p>

Measured in a sandbox on [pallets/click](https://github.com/pallets/click) (145 files,
1,330 chunks; stand-in embedder because the model download was blocked there, so real
embedding time would make the full index slower and the savings larger):

| Action | Time | Chunks embedded |
|---|---|---|
| First index | 3.31 s | 1,328 |
| Refresh, remote unchanged | 0.41 s | 0 (no clone) |
| Refresh, 3 files differ | 0.85 s | 0 (67 reused) |

Databases created by older versions migrate in place on startup; their first refresh
also reuses existing vectors.

### Auto-refresh: indexes keep themselves current

You do not have to remember to click Refresh. When anyone searches or asks about a repo
(web UI, REST or an agent over MCP) and its last check against the remote is older than
`AUTO_REFRESH_HOURS` (default 24), that request:

1. Answers right away from the current index. Nobody waits on git.
2. Starts the incremental refresh above in the background, and says so: the web UI
   shows a note naming the commit the results came from, MCP `search_code` and
   `ask_codebase` start their reply with a one-line note, and the API adds a
   `freshness` object to `/ask` and to the `sources` event of `/ask/stream`.
3. The next search after the refresh lands sees the new commit.

<p align="center"><img src="docs/auto-refresh.png" alt="The web UI after asking about a repo last checked a day ago: a note says it is refreshing in the background and the results are from commit 656c391; the repo row shows an auto-refresh checkbox and 'checked just now: already up to date'" width="80%"></p>

Details that matter in practice:

- **Nothing polls.** Repos nobody searches are never checked, so an idle server makes no
  requests. This is the on-request pattern Context7 uses for library docs; Sourcebot
  instead re-indexes every repo on a fixed timer (`reindexIntervalMs`, default 1 hour).
- **Cheap when nothing changed.** An unchanged remote is one `git ls-remote`: 0.31 s for
  pallets/click in our run, no clone, no embedding.
- **One refresh, however many searches.** The claim is a single conditional `UPDATE`, so
  ten agents hitting the same stale repo start exactly one job. At most
  `AUTO_REFRESH_MAX_JOBS` (default 2) auto-refreshes clone and embed at once.
- **Failures back off.** A remote that fails (deleted, network down) keeps the old index
  and is retried once per window, not on every search.
- **Pin a version.** Untick **auto-refresh** on a repo (or
  `PATCH /api/repos/{id}` with `{"auto_refresh": false}`) to keep it at the indexed
  commit, for example while studying a specific release. The Refresh button still works.
  `AUTO_REFRESH_HOURS=0` turns the feature off server-wide.

## Answers stream in, and every source links to the exact lines

Ask a question in the web UI and the cited code shows up first, as soon as retrieval
finishes (tens of milliseconds), while the model is still writing. With an LLM key
configured, the answer then appears word by word. A **Stop** button ends it early,
and stopping also closes the request to the LLM, so you stop paying for tokens you
will not read.

- Citations like `(src/click/core.py:1340)` inside the answer are links: click one and
  the matching excerpt opens and scrolls into view.
- Every source has a **view on host** link to those lines on GitHub, GitLab, Codeberg
  or Bitbucket, pinned to the indexed commit, so the link shows exactly the code the
  answer was based on even after the repo moves on. MCP `search_code` results carry the
  same link for your agent to show you.
- Under the answer: time to retrieve, time to first word, total time, and the input
  and output token counts the provider reported, so you can see what a question costs.

<p align="center"><img src="docs/streaming-sources.png" alt="The web UI after asking 'how does click parse command line options' with no LLM key: 8 sources retrieved in 17 ms, each with a 'view on host' link" width="80%"></p>

The screenshot is the no-key mode (sources only) on pallets/click, from a sandbox run
with the stand-in embedder, so ranking there is weaker than with the real model.

The API behind it is `POST /api/repos/{id}/ask/stream` (server-sent events):

```bash
curl -N -X POST http://localhost:8000/api/repos/1/ask/stream \
  -H "Content-Type: application/json" -d '{"question": "how are retries handled?"}'
# event: sources   {"sources": [{"file_path": ..., "url": ...}], "retrieval_ms": 17, ...}
# event: token     {"text": "Retries are "}          (repeated; only with an LLM key)
# event: done      {"first_token_ms": ..., "total_ms": ..., "usage": {"input_tokens": ..., "output_tokens": ...}}
#   or event: error {"message": "..."} if the provider fails mid-answer (sources stay valid)
```

Bad input (unknown repo, repo not ready, empty question) gets a normal 4xx JSON error
before the stream starts. The non-streaming `POST /api/repos/{id}/ask` still works.

## Search across all your repos, with path and language filters

Index your service and the libraries it depends on, then search them in one go. One
ranked list comes back, and every hit says which repo it is from:

<p align="center"><img src="docs/cross-repo-search.png" alt="The 'Search across repos' panel: query 'connection timeout' over requests, itsdangerous and click, filtered to Python and excluding tests/ and docs/. Twelve hits, each tagged with its repo, with 'view on host' and 'open file' links." width="80%"></p>

The screenshot is a real run on psf/requests, pallets/itsdangerous and pallets/click
(1,813 chunks), with the stand-in embedder the tests use (huggingface.co is blocked in
that sandbox), so ranking with the real model can differ. The search took 87 to 128 ms.

Filters work on one repo or many, in the web UI (**Filters** under both search boxes),
the API and MCP:

| Filter | Example | Meaning |
|---|---|---|
| path | `src/**, *.py` | Only files matching any of these globs |
| exclude | `tests/, *_test.go` | Skip files matching any of these globs |
| language | `python, ts` | Only these languages (`py`, `ts`, `js`, `golang` and other short names work) |

Globs: `*` stays inside one folder, `**` crosses folders, a trailing `/` means everything
under it, and a pattern with no `/` also matches the file name at any depth. Markdown and
config files have no language, so filter them by path (`*.md`). An unknown language is
an error that lists the valid names, not a silent empty result.

```bash
# REST: all ready repos (or repos=1,click), retrieval only, no LLM key needed
curl -G localhost:8000/api/search --data-urlencode "q=connection timeout" \
  -d exclude=tests/,docs/ -d lang=python -d limit=10

# Ask with filters, so the answer is built only from matching code
curl -X POST localhost:8000/api/repos/1/ask -H "Content-Type: application/json" \
  -d '{"question": "how are timeouts applied?", "path": "src/**"}'
```

From an agent, `search_code(repo="*", query="Timeout", exclude_path="tests/",
language="python")` searches every indexed repo; `repo="requests,click"` searches two.
`ask_codebase` takes `path` and `language` too.

**Filters do not empty the results.** pgvector's HNSW index looks at a fixed number of
nearest candidates (40 by default) and applies the `WHERE` clause after that. We measured
it on 20,000 chunks with a path filter that keeps 1% of them: the plain query returned 0
rows. Searches now turn on pgvector's iterative index scan when the database has pgvector
0.8 or newer (measured with 0.8.1: all 20 rows); on older pgvector a short page is
retried as an exact scan (tested by forcing that path: all 20 rows).
`search_code(limit=...)` also now returns up to 20 results; before, it stopped at 8.

**Remove a repo** you no longer need with **Remove** in the repo list or
`DELETE /api/repos/{id}`, so it stops showing up in cross-repo results. It deletes the
chunks and stored file text; a repo that is indexing or refreshing answers 409 until it
finishes. There is no MCP tool for it on purpose: an agent should not delete indexes.

## Private repos: your own code, with a token that stays on the server

Give the server a read-only token and it can index private repos on that host, from the
web UI or from your agent's `index_repo`:

```bash
# GitHub fine-grained token: pick only the repos you want, permissions
# Contents: Read-only and Metadata: Read-only. Nothing else.
export GIT_TOKENS=github.com=github_pat_xxx
docker compose up
```

Several hosts: `GIT_TOKENS=github.com=github_pat_xxx,gitlab.com=glpat-xxx`. For a host
with no standard token username (Codeberg, a self-hosted Gitea, Forgejo or GitLab) write
`host=username:token`, and add a self-hosted host to `ALLOWED_GIT_HOSTS` too.

<p align="center"><img src="docs/private-repos.png" alt="The repo list: a public repo, and a repo cloned from a server that required a login, marked 'private'. Above it: 'Private repos work on 127.0.0.1, github.com (token set on the server)'." width="80%"></p>

The screenshot is from a sandbox run: "payments-service" is a copy of pallets/click
served by a local git server that requires a login, which is how the tests check this
feature too (huggingface.co and private GitHub access are not available there).

How the token is handled:

- **Never in a URL.** It is not part of any clone URL, so it cannot end up in the
  database, the UI, an MCP reply or an error message. URLs with credentials in them are
  still refused. Error text is scrubbed for the token as a second line of defense.
- **Only when the host asks.** Git gets a credential helper scoped to exactly one host
  (`credential.https://github.com.helper`). Git calls it only after the host answers
  "401, log in", so public repos are still cloned anonymously, and git does not offer
  the token to any other host.
- **Not on the command line.** The helper is passed through `GIT_CONFIG_COUNT`
  environment variables, not `git -c ...`, because any user on the machine can read
  command lines with `ps`. The helper reads the token from an environment variable too,
  and ignores git's requests to store it.
- **You can see which repos needed it.** A repo the host asked a login for is marked
  **private** in the UI, `private: true` in the API and `(private)` in MCP
  `list_repos`. `/health` lists the hosts that have a token (never the tokens).
- **Clear failures.** A private repo on a host with no token fails with "github.com
  asked for a login: the repo is private or does not exist. To index private repos, set
  GIT_TOKENS=github.com=...". A wrong or expired token says the token was rejected.

Once indexed, a private repo's code is served by this server like any other. Keep the
server on localhost (the compose default) or turn on the login below before anyone else
can reach it.

## Share it with your team: optional login

Set one password and the whole server is locked: the web UI, the REST API and the MCP
endpoint. Off by default, so a laptop setup stays one command.

```bash
# On the machine that runs it (a 12+ character password; a random one is easiest):
export APP_PASSWORD="$(openssl rand -base64 18)"
export SESSION_SECRET="$(openssl rand -hex 32)"   # keeps people logged in across restarts
export API_TOKEN="$(openssl rand -hex 24)"        # optional: for scripts, so they never hold the password
docker compose up
```

<p align="center"><img src="docs/login.png" alt="The web UI with login on: a Log in panel with a password field and the message 'wrong password' after a bad attempt; no repos or search panels are shown." width="80%"></p>

- **People** open the page, type the password once and get a session cookie for 7 days
  (`SESSION_HOURS`). The cookie is `HttpOnly`, `SameSite=Strict`, and `Secure` on https.
  **Log out** ends that session on the server too, not just in the browser. Changing the
  password logs everyone out.
- **Scripts** send `Authorization: Bearer $API_TOKEN` (or the password):
  `curl -H "Authorization: Bearer $API_TOKEN" localhost:8000/api/repos`.
- **AI agents** send the same header to `/mcp`. With login on, the setup panel's commands
  include it:
  `claude mcp add --transport http codebase-qa https://code.example.com/mcp --header "Authorization: Bearer <token>"`
- **Guessing is slowed.** Ten wrong passwords from one address in 15 minutes and that
  address waits (HTTP 429 with `Retry-After`). A password shorter than 12 characters
  stops the server at startup instead of protecting it badly.
- **Strangers see nothing.** Without a login every `/api` route, `/docs` and `/mcp`
  answer 401. The page itself loads (it only shows the login form) and `/health` still
  answers for container health checks, minus the list of private-repo hosts.
- **Cross-site requests are refused.** A web page on another site can't use your
  cookie to index, refresh or remove repos: `SameSite=Strict`, plus a check that the
  `Origin` matches the server.

To serve other machines, change the compose `ports` line to `"8000:8000"`, put the app
behind https (Caddy, nginx, a PaaS), and add your hostname to `MCP_ALLOWED_HOSTS`. Behind
a proxy, start uvicorn with `--proxy-headers --forwarded-allow-ips=<proxy ip>` so the
throttle sees real client addresses and cookies get `Secure`.

One shared password, not user accounts: everyone who has it sees every indexed repo.
Per-user accounts and SSO are not built (Sourcebot, for comparison, has email/password
accounts on by default and SSO, and its docs say auth cannot be turned off).

### How this compares

| | This project | [DeepWiki MCP](https://docs.devin.ai/work-with-devin/deepwiki-mcp) | [Sourcebot MCP](https://docs.sourcebot.dev/docs/more/mcp-server) |
|---|---|---|---|
| Runs where | Your machine (`docker compose up`) | Hosted by Cognition | Your Sourcebot instance |
| Which repos | Any public repo on an allowed host, indexed on demand; private repos with a read-only token in `GIT_TOKENS` | Public repos only on the free service; private needs a Devin account and API key | Repos configured in Sourcebot; private via a token in the connection config |
| Needs | Docker. No API key for search | Nothing (free, no auth) | Node 18+, a running Sourcebot, and auth disabled on it |
| Search style | Hybrid: embeddings + identifier-aware BM25, fused with RRF | Questions answered over a generated wiki | Regex and glob code search (`grep`, `glob`) |
| Read a file | `read_file` with a line range, at the indexed commit (500 lines per call) | Wiki pages, not source files | `read_file` with `offset`/`limit` (500 lines max) and a git `ref` |
| Many repos, filters | `search_code(repo="*")` or a list; `path`, `exclude_path` globs and `language` | One repo per question (docs list no multi-repo option) | `filterByRepoIds` and `filterByLanguages` on `search_code`; `repo:`, `file:`, `lang:` and `-` negation in its query syntax |
| Login | Off by default; one `APP_PASSWORD` locks UI, REST and MCP, with bearer tokens for scripts and agents | None on the free service | Accounts on by default (email/password, email codes, SSO); its FAQ says auth cannot be turned off |

Facts from each project's own docs, read 2026-12-09 (Sourcebot tool list re-read
2026-12-15; login row from Sourcebot's [auth overview](https://docs.sourcebot.dev/docs/configuration/auth/overview) and [FAQ](https://docs.sourcebot.dev/docs/configuration/auth/faq), read 2026-12-17; filter rows read 2026-12-17 from Sourcebot's
[search syntax](https://docs.sourcebot.dev/docs/features/search/syntax-reference.md) and
[`@sourcebot/mcp`](https://www.npmjs.com/package/%40sourcebot%2Fmcp) pages). DeepWiki is the easiest if your
repo is public and you are happy with a hosted service. Sourcebot is a fuller code
search platform. This project is the small, local option that works offline after the
first build and adds semantic search on top of keyword search.

## The problem

LLMs answer questions about code fluently and are routinely wrong about *your* code
— they answer from training-data averages, not from the repository in front of you.
Retrieval-Augmented Generation (RAG) fixes this by finding the actually-relevant
code first and forcing the model to answer only from it. The catch: RAG quality is
bottlenecked by retrieval quality, and code breaks the standard RAG playbook in two
specific ways this project is built around:

1. **Naive chunking poisons embeddings.** Split files into fixed-size windows and
   you routinely cut functions in half — an embedding of "the bottom half of one
   function plus the top of the next" represents neither, so queries about either
   match it poorly.
2. **Embeddings are bad at exact identifiers.** A query for `markPresent` embeds
   similarly to lots of presence-related code — semantic similarity is exactly the
   wrong tool for "find this specific name."

## Architecture

```
 GitHub URL
     │
     ▼
 Clone (--depth 1) ──▶ Walk files ──▶ AST-aware chunking ──▶ Embed locally ──▶ pgvector
                       (skip deps,     (tree-sitter: one       (bge-small,       (HNSW index,
                        binaries,       chunk per function/     384-dim, runs     one row per
                        >512KB)         class, symbol name      on this           chunk with
                                        attached; loose         machine, no      file/line/
                                        statements grouped;     API, no cost)     symbol)
                                        text fallback for
                                        docs/configs)

 Question ──▶ embed query ──▶ pgvector top-20 ──┐
         └──▶ code-aware BM25 top-20 ───────────┼──▶ reciprocal rank fusion ──▶ top 8
              (markPresent → markpresent,       │
               mark, present)                   ▼
                                     LLM (Claude or Groq/Llama),
                                     strictly grounded:
                                     "answer ONLY from these excerpts,
                                      cite (file:line) as you go"
                                     — or, with no API key configured,
                                     return the excerpts themselves
```

## Tech stack

| Layer | Choice |
|---|---|
| Ingestion/chunking | Python, tree-sitter (`tree-sitter-language-pack`, 20+ languages) |
| Embeddings | `BAAI/bge-small-en-v1.5` via sentence-transformers (default: local, free, no key, 384-dim) — pluggable to Google Gemini (768-dim, hosted) |
| Vector store | Postgres + pgvector (HNSW, cosine) — no extra moving part beyond the DB |
| Keyword leg | BM25 (`rank-bm25`) with code-aware tokenization, fused via RRF |
| LLM | Claude *or* Groq (Llama) — pluggable, auto-detected from configured key; strictly grounded prompting with mandatory citations; optional at runtime |
| API/frontend | FastAPI + a single static page (no build step) |
| Agent access | MCP server (official `mcp` Python SDK), Streamable HTTP at `/mcp` plus stdio |

## The hardest decisions

### 1. Chunk along the code's own boundaries — and the wrapper-node bug

The chunker parses every file with tree-sitter and cuts at declared boundaries: one
chunk per top-level function/class (symbol name attached), consecutive small
statements (imports, constants) grouped, oversized definitions split with the symbol
kept on every piece, and a plain-window fallback for anything unparseable (READMEs,
configs — which answer a lot of real questions and would be silly to skip).

The real bug this surfaced: my first version treated a node as a "definition" by
inspecting its type (`function_definition`, `class_declaration`, ...). Testing
against a real TypeScript file from another of my projects showed every *exported*
symbol coming out as anonymous blob chunks — `export class Room` parses as an
`export_statement` *wrapping* the class declaration, and the wrapper's type matches
nothing. One level of unwrapping fixed it, and the before/after is stark: the same
file went from "one 3,600-character chunk called `None`" to named chunks for `Room`,
`RoomRegistry`, `RoomConnection`. If you've ever wondered why RAG-over-code demos
often feel worse on TypeScript than Python, this class of bug is a decent guess.

### 2. Hybrid retrieval, because embeddings and keyword search fail in opposite ways

Embeddings handle paraphrase ("how do clients get identified?") and miss exact
identifiers; BM25 nails identifiers and misses paraphrase. This project runs both —
pgvector top-20 and BM25 top-20 — and fuses with **reciprocal rank fusion**, which
combines rankings using only each result's *position* in each list. That sidesteps
the ugly problem score-based fusion has: cosine similarities and BM25 scores live on
completely different, incomparable scales, and any weighting between them is a magic
number you'd have to tune. RRF has one well-studied constant (k=60) and no tuning.

Two code-specific details that matter more than they look:
- **BM25 tokenization splits identifiers**: `markPresent` indexes as `markpresent`
  *and* `mark` + `present`, so partial-name queries still hit, while exact-name
  queries get the strongest match.
- **What gets embedded isn't just the code** — each chunk is prefixed with a header
  line naming its file and symbol. Questions mention names ("where is X defined,"
  "how does room.ts persist state") far more often than they quote code verbatim;
  without the header, that signal never reaches the embedding at all.

### 3. Local embeddings, and the LLM as the optional last step — not a load-bearing one

Embeddings are pluggable via `EMBEDDING_PROVIDER`: **local** (bge-small via
sentence-transformers — zero cost, no key, no quota, and the whole pipeline is
testable with no external dependency; the default, and what you get on a fresh clone)
or **gemini** (Google's hosted embedding API — no torch, so it fits tiny free hosting
tiers). The LLM call for answer synthesis is likewise the *last, optional* step and
provider-agnostic (Claude or Groq): with no key configured at all, the API returns
the retrieved excerpts with citations instead of prose — degraded, not broken. That
mirrors how the system actually fails in production: if retrieval is good, the raw
excerpts are still useful; if retrieval is bad, no LLM can save the answer anyway.

Having the eval set (below) made the provider choice a measured decision rather than a
guess — Gemini embeddings scored higher than local bge-small on the same 15 questions
(top-1 80% vs 60%), which is exactly the "is this upgrade worth it" question the
harness exists to answer. But local is the **default** on purpose: Gemini's free tier
is rate- *and* daily-quota-limited (indexing throttles into sub-batches with backoff
in `app/embeddings.py`, and heavy re-indexing can exhaust the daily cap), so for an
open-source project where anyone clones and indexes repos, the zero-dependency local
path is the robust choice. Pick Gemini deliberately when you want its accuracy and
have quota to spare.

### 4. Measure retrieval, don't vibe-check it

`scripts/eval.py` holds 15 hand-labeled questions about a repo I know intimately
(the [rate limiter gateway](https://github.com/Shreyash021104/distributed-rate-limiter-gateway)
— labeled by reading the code, not generated). The metric is top-k retrieval
accuracy: did an expected file appear in the top k chunks?

Measured results, both embedding providers:

| metric | local (bge-small, default) | Gemini (optional) |
|---|---|---|
| top-1 accuracy | 9/15 (60%) | 12/15 (80%) |
| top-3 accuracy | 13/15 (87%) | **15/15 (100%)** |
| top-5 accuracy | 15/15 (100%) | 15/15 (100%) |

Also verified against a real third-party codebase (Flask, 954 chunks, indexed in
~24s locally): "how does `app.route` register a view function?" correctly surfaces
the `Scaffold` class where the decorator actually lives; "where is `send_file`
implemented?" puts the implementation in the top 3.

## Running locally

Requires Postgres with pgvector, and git. No API keys needed for everything except
answer synthesis.

```bash
# Postgres + pgvector (macOS/Homebrew; pgvector needs to match your PG version —
# built from source here since the brew formula targets newer PG):
brew install postgresql@16 && brew services start postgresql@16
git clone --branch v0.8.0 https://github.com/pgvector/pgvector /tmp/pgvector
make -C /tmp/pgvector install PG_CONFIG=/opt/homebrew/opt/postgresql@16/bin/pg_config
createdb rag_codebase

# App
python3 -m venv .venv
.venv/bin/pip install -r requirements.txt
cp .env.example .env               # optional: add GROQ_API_KEY (free) for prose answers
.venv/bin/uvicorn app.main:app     # http://localhost:8000
```

That's the whole setup — **no API keys required** to index a repo and get cited
retrieval results, because embeddings run locally by default. A free Groq (or
Anthropic) key just upgrades the raw excerpts into a synthesized prose answer.

First indexing run downloads the embedding model (~130MB, one time, cached).

```bash
# Run the tests (chunker + URL validation always; schema, MCP and HTTP tests
# run when DATABASE_URL is set; they use a stand-in embedder, no model download):
.venv/bin/python -m pytest

# Reproduce the eval (index the labeled repo first via the UI or API, note its id):
.venv/bin/python -m scripts.eval <repo_id>
```

## What I'd change at 10x scale

- **BM25 lives in process memory**, rebuilt per repo per process. Fine for one
  instance and portfolio-scale repos; multi-instance or monorepo scale moves this
  into Postgres full-text search (`tsvector` + GIN) so both retrieval legs live in
  the same store the vectors do.
- **Refresh runs in process.** Incremental refresh and auto-refresh on stale search
  run as background threads inside the web server, capped by `AUTO_REFRESH_MAX_JOBS`.
  At scale this becomes a job queue fed by push webhooks, with workers instead of
  threads, so a busy server does not clone in its request process.
- **No cross-encoder re-ranking.** The standard quality ladder after hybrid
  retrieval is re-ranking the top ~50 with a small cross-encoder model; the eval
  harness exists precisely to measure whether that's worth the latency here.

## Configuration

All optional, via environment variables or `.env` (see `.env.example`):

| Variable | Default | Purpose |
|---|---|---|
| `GROQ_API_KEY` / `ANTHROPIC_API_KEY` | empty | Prose answers. Without one you get cited excerpts. |
| `EMBEDDING_PROVIDER` | `local` | `local` (bge-small, no key) or `gemini` |
| `GIT_TOKENS` | empty | Private repos: `host=token` pairs, comma-separated (`host=username:token` for other hosts). Used only when the host asks for a login. |
| `ALLOWED_GIT_HOSTS` | `github.com,gitlab.com,codeberg.org,bitbucket.org` | Hosts the indexer may clone from. `*` allows any https host. |
| `AUTO_REFRESH_HOURS` | `24` | A search refreshes a repo in the background once its last check is older than this. `0` turns it off. |
| `AUTO_REFRESH_MAX_JOBS` | `2` | Most auto-refreshes that clone and embed at the same time |
| `APP_PASSWORD` | empty | Turns on the login for the web UI, `/api` and `/mcp`. At least 12 characters. |
| `API_TOKEN` | empty | Extra bearer token for scripts and agents (needs `APP_PASSWORD`) |
| `SESSION_SECRET` | random per start | Signs session cookies; set it so restarts don't log people out |
| `SESSION_HOURS` | `168` | How long a login lasts |
| `SESSION_COOKIE_SECURE` | `auto` | `auto` (Secure on https), `true` or `false` |
| `MCP_AUTH_TOKEN` | empty | Bearer token for `/mcp` only. When set it replaces the login secrets there. |
| `MCP_ALLOWED_HOSTS` | `localhost:*,127.0.0.1:*,[::1]:*` | Host headers `/mcp` accepts (DNS-rebinding protection) |

## License

MIT
