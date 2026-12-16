import psycopg
from pgvector.psycopg import register_vector

from .config import DATABASE_URL, EMBEDDING_DIM

SCHEMA = f"""
CREATE EXTENSION IF NOT EXISTS vector;

CREATE TABLE IF NOT EXISTS repos (
    id BIGSERIAL PRIMARY KEY,
    url TEXT NOT NULL,
    name TEXT NOT NULL,
    status TEXT NOT NULL DEFAULT 'pending',
    error TEXT,
    chunk_count INT NOT NULL DEFAULT 0,
    created_at TIMESTAMPTZ NOT NULL DEFAULT now(),
    indexed_at TIMESTAMPTZ
);

CREATE TABLE IF NOT EXISTS chunks (
    id BIGSERIAL PRIMARY KEY,
    repo_id BIGINT NOT NULL REFERENCES repos(id) ON DELETE CASCADE,
    file_path TEXT NOT NULL,
    start_line INT NOT NULL,
    end_line INT NOT NULL,
    symbol TEXT,
    language TEXT,
    content TEXT NOT NULL,
    embedding vector({EMBEDDING_DIM}) NOT NULL
);

CREATE INDEX IF NOT EXISTS idx_chunks_repo ON chunks(repo_id);

-- HNSW gives good approximate-nearest-neighbor recall without needing to
-- pick a training-set size up front (unlike ivfflat, which wants to be
-- built AFTER the table has representative data). For portfolio-scale
-- corpora the difference is small, but HNSW is the safer default.
CREATE INDEX IF NOT EXISTS idx_chunks_embedding
    ON chunks USING hnsw (embedding vector_cosine_ops);

-- Incremental sync (added 2026-12). ADD COLUMN IF NOT EXISTS makes this a
-- safe in-place migration for databases created before it existed.
--   repos.commit_sha: the commit the index reflects; lets a refresh skip the
--     clone entirely when the remote HEAD hasn't moved.
--   repos.last_sync: what the last refresh did (files added/changed/removed,
--     chunks embedded vs reused), shown in the UI and to MCP clients.
--   chunks.content_hash: sha256 of exactly what was embedded, so a refresh
--     can reuse a stored vector instead of paying to embed the same text again.
--   repo_files: sha256 of every indexed file, which is how a refresh knows
--     which files changed without re-reading the old ones.
ALTER TABLE repos ADD COLUMN IF NOT EXISTS commit_sha TEXT;
ALTER TABLE repos ADD COLUMN IF NOT EXISTS last_sync JSONB;
ALTER TABLE chunks ADD COLUMN IF NOT EXISTS content_hash TEXT;

CREATE INDEX IF NOT EXISTS idx_chunks_repo_hash ON chunks(repo_id, content_hash);

CREATE TABLE IF NOT EXISTS repo_files (
    repo_id BIGINT NOT NULL REFERENCES repos(id) ON DELETE CASCADE,
    file_path TEXT NOT NULL,
    sha256 TEXT NOT NULL,
    PRIMARY KEY (repo_id, file_path)
);

-- File reading (added 2026-12-15). The full text of every indexed file, so
-- an agent (MCP read_file) or a person (the web UI's file viewer) can read
-- the code around a search hit at exactly the indexed commit, without a
-- re-clone. Chunks alone cannot do this: in pallets/click 5% of lines (blank lines,
-- comments between top-level definitions) belong to no chunk.
-- NULL for rows written before this existed; the next refresh fills them in.
ALTER TABLE repo_files ADD COLUMN IF NOT EXISTS content TEXT;
ALTER TABLE repo_files ADD COLUMN IF NOT EXISTS line_count INT;

-- Auto-refresh (added 2026-12-15).
--   repos.auto_refresh: false pins the repo to its indexed commit (searches
--     never trigger a refresh; the Refresh button still works).
--   repos.checked_at: when the index was last compared with the remote,
--     whatever the outcome (indexed, updated, up to date or failed). A
--     search starts a background refresh once this is older than
--     AUTO_REFRESH_HOURS. NULL for older rows; indexed_at stands in for it.
ALTER TABLE repos ADD COLUMN IF NOT EXISTS auto_refresh BOOLEAN NOT NULL DEFAULT true;
ALTER TABLE repos ADD COLUMN IF NOT EXISTS checked_at TIMESTAMPTZ;

-- Private repos (added 2026-12-16). true when the code host asked for a
-- login while cloning, so the clone used a token from GIT_TOKENS. Shown in
-- the UI and to MCP clients; the token itself is never stored.
ALTER TABLE repos ADD COLUMN IF NOT EXISTS private BOOLEAN NOT NULL DEFAULT false;
"""


def get_conn() -> psycopg.Connection:
    # prepare_threshold=None disables psycopg3's automatic prepared
    # statements. Required when the DATABASE_URL points at a transaction-mode
    # connection pooler (e.g. Neon's -pooler endpoint / PgBouncer): a pooled
    # connection can be handed to a different backend between statements, so
    # a prepared statement created on one won't exist on the next, throwing
    # "prepared statement does not exist". Harmless against a direct
    # connection too, so it's safe to leave on unconditionally.
    conn = psycopg.connect(DATABASE_URL, prepare_threshold=None)
    register_vector(conn)
    return conn


def init_schema() -> None:
    with psycopg.connect(DATABASE_URL, autocommit=True, prepare_threshold=None) as conn:
        conn.execute(SCHEMA)
