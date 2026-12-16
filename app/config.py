import os

from dotenv import load_dotenv

load_dotenv()

DATABASE_URL = os.environ.get(
    "DATABASE_URL", "postgresql://localhost:5432/rag_codebase"
)

# Embedding provider: "local" (sentence-transformers, runs on this machine,
# no key, no cost — the default for dev and for the eval) or "gemini"
# (Google's hosted embedding API — no torch, so it fits tiny free hosting
# tiers like Render's 512MB). The two produce different-dimension vectors,
# so EMBEDDING_DIM must match the chosen provider and a DB indexed with one
# can't be queried with the other.
EMBEDDING_PROVIDER = os.environ.get("EMBEDDING_PROVIDER", "local")

# Local embedding model (sentence-transformers). 384-dim, ~130MB download on
# first use, then cached.
EMBEDDING_MODEL = os.environ.get("EMBEDDING_MODEL", "BAAI/bge-small-en-v1.5")

# Gemini embedding model. gemini-embedding-001 defaults to 3072-dim but
# supports configurable output; we pin 768 to keep the pgvector column and
# HNSW index compact. Free via Google AI Studio.
GEMINI_API_KEY = os.environ.get("GEMINI_API_KEY", "")
GEMINI_EMBEDDING_MODEL = os.environ.get("GEMINI_EMBEDDING_MODEL", "gemini-embedding-001")

_DEFAULT_DIM = "768" if EMBEDDING_PROVIDER == "gemini" else "384"
EMBEDDING_DIM = int(os.environ.get("EMBEDDING_DIM", _DEFAULT_DIM))

# bge models are trained to expect this prefix on QUERIES only (not on the
# indexed passages) — retrieval quality measurably drops without it.
BGE_QUERY_PREFIX = "Represent this sentence for searching relevant passages: "

ANTHROPIC_API_KEY = os.environ.get("ANTHROPIC_API_KEY", "")
ANTHROPIC_MODEL = os.environ.get("ANTHROPIC_MODEL", "claude-sonnet-4-5")

# Groq (OpenAI-compatible API, generous free tier). If both keys are set,
# Anthropic wins — override with LLM_PROVIDER=groq.
GROQ_API_KEY = os.environ.get("GROQ_API_KEY", "")
GROQ_MODEL = os.environ.get("GROQ_MODEL", "llama-3.3-70b-versatile")
GROQ_BASE_URL = "https://api.groq.com/openai/v1"
LLM_PROVIDER = os.environ.get("LLM_PROVIDER", "")  # "", "anthropic", or "groq"

# Chunking bounds (in lines). Functions longer than CHUNK_MAX_LINES get
# split; consecutive tiny top-level statements get grouped up to
# CHUNK_TARGET_LINES.
CHUNK_MAX_LINES = int(os.environ.get("CHUNK_MAX_LINES", "120"))
CHUNK_TARGET_LINES = int(os.environ.get("CHUNK_TARGET_LINES", "40"))

# Retrieval fan-out: how many candidates each retriever contributes before
# fusion, and how many fused results feed the LLM.
VECTOR_TOP_K = int(os.environ.get("VECTOR_TOP_K", "20"))
BM25_TOP_K = int(os.environ.get("BM25_TOP_K", "20"))
FUSED_TOP_K = int(os.environ.get("FUSED_TOP_K", "8"))

# Auto-refresh (stale-on-search). When someone searches or asks about a repo
# whose last check against the remote is older than this many hours, a
# background refresh starts and the current results are served from the
# existing index meanwhile. 0 turns it off. A refresh of an unchanged repo is
# one `git ls-remote` call, so checking costs almost nothing; only repos that
# are actually used get checked, so an idle server makes no requests at all.
AUTO_REFRESH_HOURS = float(os.environ.get("AUTO_REFRESH_HOURS", "24"))
# Most background auto-refreshes that may clone and embed at the same time.
# Searches across many stale repos at once queue behind this instead of
# starting one clone per repo.
AUTO_REFRESH_MAX_JOBS = max(1, int(os.environ.get("AUTO_REFRESH_MAX_JOBS", "2")))

CLONE_DIR = os.environ.get("CLONE_DIR", "/tmp/rag-codebase-clones")

MAX_FILE_BYTES = int(os.environ.get("MAX_FILE_BYTES", str(512 * 1024)))

# Which git hosts the server will clone from. Indexing clones whatever URL a
# caller hands it, and since the MCP endpoint lets an AI agent (which may be
# reading untrusted text) ask for indexing too, an open door here would let
# anyone make this server fetch from internal hosts (SSRF). Comma-separated
# hostnames; "*" allows any https host (only do that on a private network).
ALLOWED_GIT_HOSTS = [
    h.strip().lower()
    for h in os.environ.get(
        "ALLOWED_GIT_HOSTS", "github.com,gitlab.com,codeberg.org,bitbucket.org"
    ).split(",")
    if h.strip()
]

# Private repos. Comma-separated host=token pairs, for example
#   GIT_TOKENS=github.com=github_pat_xxx,gitlab.com=glpat-xxx
# Use host=username:token for hosts with no standard token username
# (Codeberg, self-hosted Gitea/Forgejo/GitLab). The token stays in this
# process: it is handed to git through a host-scoped credential helper, never
# put in a clone URL, the database, the UI or an error message, and git only
# uses it when the host asks for a login, so public repos are unaffected.
# Use a read-only token limited to the repos you want indexed (GitHub
# fine-grained PAT: Contents and Metadata, read-only).
GIT_TOKENS = os.environ.get("GIT_TOKENS", "")

# MCP endpoint (/mcp). Optional bearer token: when set, every MCP request must
# send "Authorization: Bearer <token>". Leave empty for a localhost-only setup.
MCP_AUTH_TOKEN = os.environ.get("MCP_AUTH_TOKEN", "")

# Host headers the MCP endpoint accepts (DNS-rebinding protection: a web page
# in your browser can't talk to localhost:8000/mcp through a hostname it
# controls). Add your domain here if you put the server behind one.
MCP_ALLOWED_HOSTS = [
    h.strip()
    for h in os.environ.get("MCP_ALLOWED_HOSTS", "localhost:*,127.0.0.1:*,[::1]:*").split(",")
    if h.strip()
]
