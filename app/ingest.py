"""Ingestion pipeline: clone a repo, chunk its files, embed, store.

Runs as a background job (kicked off by the API) with progress tracked in the
repos table, so the frontend can poll status while indexing runs.
"""

import contextlib
import hashlib
import os
import shutil
import subprocess
import time
from dataclasses import dataclass, field
from datetime import datetime, timezone

from psycopg.types.json import Jsonb

from . import git_auth
from .chunker import Chunk, chunk_file, is_indexable
from .config import CLONE_DIR, MAX_FILE_BYTES
from .db import get_conn
from .embeddings import embed_passages

SKIP_DIRS = {
    ".git",
    "node_modules",
    "dist",
    "build",
    "vendor",
    "__pycache__",
    ".venv",
    "venv",
    ".next",
    "target",
    "coverage",
}


def auth_marker(repo_id: int) -> str:
    """File the credential helper touches when the host asks for a login."""
    return os.path.join(CLONE_DIR, f"{repo_id}.auth")


def clone_repo(url: str, repo_id: int) -> str:
    dest = os.path.join(CLONE_DIR, str(repo_id))
    shutil.rmtree(dest, ignore_errors=True)
    os.makedirs(CLONE_DIR, exist_ok=True)
    marker = auth_marker(repo_id)
    with contextlib.suppress(FileNotFoundError):
        os.remove(marker)
    # --depth 1: we only need the current state of the code, not history —
    # this is the difference between cloning a few MB and a few hundred.
    # git_env: never prompt, and for hosts in GIT_TOKENS a host-scoped
    # credential helper (see git_auth) so private repos work without a
    # token ever appearing in the URL.
    subprocess.run(
        ["git", "clone", "--depth", "1", "--", url, dest],
        check=True,
        capture_output=True,
        timeout=300,
        env=git_auth.git_env(url, marker=marker),
    )
    return dest


def remove_clone(repo_id: int) -> None:
    """Delete any leftover clone and login marker for a removed repo."""
    shutil.rmtree(os.path.join(CLONE_DIR, str(repo_id)), ignore_errors=True)
    with contextlib.suppress(FileNotFoundError):
        os.remove(auth_marker(repo_id))


def used_credentials(repo_id: int) -> bool:
    """True if the last clone of this repo had to log in (a private repo).
    Consumes the marker so a later anonymous clone can't inherit it."""
    marker = auth_marker(repo_id)
    if os.path.exists(marker):
        with contextlib.suppress(OSError):
            os.remove(marker)
        return True
    return False


def remote_head(url: str) -> str | None:
    """The commit the remote's default branch points at, without cloning.

    `git ls-remote` is one small request, so a refresh of an unchanged repo
    costs well under a second instead of a full clone. Returns None if it
    can't be determined (the refresh then just clones and compares files).
    """
    try:
        out = subprocess.run(
            ["git", "ls-remote", url, "HEAD"],
            check=True,
            capture_output=True,
            text=True,
            timeout=60,
            env=git_auth.git_env(url),
        ).stdout
    except (subprocess.SubprocessError, OSError):
        return None
    sha = out.split()[0] if out.strip() else ""
    return sha or None


def local_head(root: str) -> str | None:
    try:
        return subprocess.run(
            ["git", "-C", root, "rev-parse", "HEAD"],
            check=True,
            capture_output=True,
            text=True,
            timeout=30,
        ).stdout.strip() or None
    except (subprocess.SubprocessError, OSError):
        return None


def walk_files(root: str) -> list[str]:
    paths = []
    for dirpath, dirnames, filenames in os.walk(root):
        # Mutating dirnames in place is how os.walk prunes traversal — the
        # skipped directories are never even entered.
        dirnames[:] = [d for d in dirnames if d not in SKIP_DIRS and not d.startswith(".")]
        for filename in filenames:
            full = os.path.join(dirpath, filename)
            rel = os.path.relpath(full, root)
            if not is_indexable(rel):
                continue
            try:
                if os.path.getsize(full) > MAX_FILE_BYTES:
                    continue
            except OSError:
                continue
            paths.append(rel)
    return sorted(paths)


def read_files(root: str, rel_paths: list[str]) -> dict[str, str]:
    """Read each file once; the same text feeds both hashing and chunking."""
    sources: dict[str, str] = {}
    for rel in rel_paths:
        try:
            with open(os.path.join(root, rel), encoding="utf-8", errors="replace") as f:
                sources[rel] = f.read()
        except OSError:
            continue
    return sources


def file_hash(source: str) -> str:
    return hashlib.sha256(source.encode("utf-8", errors="replace")).hexdigest()


def _file_text(source: str) -> tuple[str, int]:
    """What gets stored for read_file: the text (NUL bytes dropped, since
    Postgres TEXT can't hold them) and its line count."""
    text = source.replace("\x00", "")
    return text, len(text.splitlines())


def chunk_repo(root: str, rel_paths: list[str]) -> list[Chunk]:
    all_chunks: list[Chunk] = []
    for rel, source in read_files(root, rel_paths).items():
        all_chunks.extend(chunk_file(rel, source))
    return all_chunks


def _embedding_text(chunk: Chunk) -> str:
    # What actually gets embedded is the chunk PLUS a one-line header naming
    # the file and symbol. Queries mention names ("where is markPresent
    # defined", "how does room.ts persist state") far more often than they
    # quote code verbatim — without the header, that signal never reaches
    # the embedding.
    header = chunk.file_path
    if chunk.symbol:
        header += f" — {chunk.symbol}"
    return f"{header}\n{chunk.content}"


def chunk_hash(chunk: Chunk) -> str:
    """Identity of a chunk for embedding reuse: same embedded text, same vector."""
    return hashlib.sha256(_embedding_text(chunk).encode("utf-8", errors="replace")).hexdigest()


@dataclass
class FileDiff:
    """How the files on disk compare to what the index was built from."""

    added: list[str] = field(default_factory=list)
    changed: list[str] = field(default_factory=list)
    removed: list[str] = field(default_factory=list)
    unchanged: list[str] = field(default_factory=list)

    @property
    def to_chunk(self) -> list[str]:
        return self.added + self.changed


def diff_files(old: dict[str, str], new: dict[str, str]) -> FileDiff:
    """Compare {path: sha256} maps. Pure function, so it's easy to test."""
    d = FileDiff()
    for path in sorted(new):
        if path not in old:
            d.added.append(path)
        elif old[path] != new[path]:
            d.changed.append(path)
        else:
            d.unchanged.append(path)
    d.removed = sorted(p for p in old if p not in new)
    return d


def _now() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="seconds")


def _backfill_chunk_hashes(conn, repo_id: int) -> None:
    # Chunks written before content_hash existed get one now, so a repo
    # indexed by an older version still benefits from embedding reuse on its
    # first refresh instead of re-embedding everything.
    rows = conn.execute(
        "SELECT id, file_path, start_line, end_line, symbol, language, content "
        "FROM chunks WHERE repo_id = %s AND content_hash IS NULL",
        (repo_id,),
    ).fetchall()
    if not rows:
        return
    with conn.cursor() as cur:
        cur.executemany(
            "UPDATE chunks SET content_hash = %s WHERE id = %s",
            [(chunk_hash(Chunk(r[1], r[2], r[3], r[4], r[5], r[6])), r[0]) for r in rows],
        )
    conn.commit()


def _stored_vectors(conn, repo_id: int, hashes: list[str]) -> dict:
    if not hashes:
        return {}
    rows = conn.execute(
        "SELECT DISTINCT ON (content_hash) content_hash, embedding FROM chunks "
        "WHERE repo_id = %s AND content_hash = ANY(%s)",
        (repo_id, hashes),
    ).fetchall()
    return {r[0]: r[1] for r in rows}


def _set_status(conn, repo_id: int, status: str) -> None:
    conn.execute("UPDATE repos SET status = %s WHERE id = %s", (status, repo_id))
    conn.commit()


def sync_repo(repo_id: int, url: str, *, refresh: bool) -> dict:
    """Bring a repo's index in line with the remote. Shared by the first index
    and by every refresh; the difference is only what's already stored.

    1. If this is a refresh and the remote HEAD equals the indexed commit,
       stop: nothing to do, no clone.
    2. Clone, hash every indexable file, and diff against repo_files.
    3. Chunk only added/changed files. For each new chunk, reuse a stored
       vector when an identical chunk was embedded before (content_hash);
       embed only the rest. Editing one function in a 40-function file
       re-embeds about one chunk, not forty.
    4. Swap in one transaction: delete chunks of changed/removed files,
       insert the new ones, update repo_files and the repo row. Searches
       running meanwhile see either the old index or the new one, never a
       half-updated mix, so a repo stays searchable while it refreshes.

    Returns the stats dict that is also stored in repos.last_sync.
    """
    started = time.monotonic()
    conn = get_conn()
    root = None
    try:
        if refresh:
            row = conn.execute("SELECT commit_sha FROM repos WHERE id = %s", (repo_id,)).fetchone()
            known = row[0] if row else None
            head = remote_head(url)
            # Repos indexed before file text was stored still need one clone
            # to fill it in, even when the remote hasn't moved.
            missing_text = conn.execute(
                "SELECT EXISTS (SELECT 1 FROM repo_files WHERE repo_id = %s AND content IS NULL)",
                (repo_id,),
            ).fetchone()[0]
            if known and head and head == known and not missing_text:
                stats = {"result": "up_to_date", "at": _now(), "commit": head,
                         "seconds": round(time.monotonic() - started, 2)}
                conn.execute(
                    "UPDATE repos SET status = 'ready', last_sync = %s, checked_at = now() "
                    "WHERE id = %s",
                    (Jsonb(stats), repo_id),
                )
                conn.commit()
                return stats
        else:
            _set_status(conn, repo_id, "cloning")

        root = clone_repo(url, repo_id)
        private = used_credentials(repo_id)
        commit = local_head(root)

        if not refresh:
            _set_status(conn, repo_id, "chunking")
        sources = read_files(root, walk_files(root))
        if not sources:
            raise ValueError("No indexable files found in repository")
        new_hashes = {path: file_hash(src) for path, src in sources.items()}
        old_hashes = dict(
            conn.execute(
                "SELECT file_path, sha256 FROM repo_files WHERE repo_id = %s", (repo_id,)
            ).fetchall()
        )
        diff = diff_files(old_hashes, new_hashes)

        new_chunks: list[Chunk] = []
        for path in diff.to_chunk:
            new_chunks.extend(chunk_file(path, sources[path]))
        kept = conn.execute(
            "SELECT count(*) FROM chunks WHERE repo_id = %s AND file_path = ANY(%s)",
            (repo_id, diff.unchanged),
        ).fetchone()[0]
        if not new_chunks and not kept:
            raise ValueError("No indexable files found in repository")

        if not refresh:
            _set_status(conn, repo_id, "embedding")
        _backfill_chunk_hashes(conn, repo_id)
        hashes = [chunk_hash(c) for c in new_chunks]
        reuse = _stored_vectors(conn, repo_id, list(set(hashes)))
        missing = [i for i, h in enumerate(hashes) if h not in reuse]
        fresh: dict[str, object] = {}
        BATCH = 64
        for i in range(0, len(missing), BATCH):
            idx = missing[i : i + BATCH]
            vectors = embed_passages([_embedding_text(new_chunks[j]) for j in idx])
            for j, vec in zip(idx, vectors):
                fresh[hashes[j]] = vec
        embedded = len({hashes[j] for j in missing})

        stats = {
            "result": "updated" if refresh else "indexed",
            "at": _now(),
            "commit": commit,
            "files_added": len(diff.added),
            "files_changed": len(diff.changed),
            "files_removed": len(diff.removed),
            "files_unchanged": len(diff.unchanged),
            "chunks_embedded": embedded,
            "chunks_reused": sum(1 for h in hashes if h in reuse),
            "private": private,
        }

        # --- One transaction: the swap ---
        # Everything above only read. Close that read transaction, then make
        # every write below part of a single new one that commits at the end.
        conn.commit()
        conn.execute(
            "DELETE FROM chunks WHERE repo_id = %s AND NOT (file_path = ANY(%s))",
            (repo_id, diff.unchanged),
        )
        with conn.cursor() as cur:
            cur.executemany(
                """INSERT INTO chunks
                   (repo_id, file_path, start_line, end_line, symbol, language,
                    content, embedding, content_hash)
                   VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s)""",
                [
                    (repo_id, c.file_path, c.start_line, c.end_line, c.symbol,
                     c.language, c.content, fresh.get(h, reuse.get(h)), h)
                    for c, h in zip(new_chunks, hashes)
                ],
            )
            cur.execute(
                "DELETE FROM repo_files WHERE repo_id = %s AND NOT (file_path = ANY(%s))",
                (repo_id, list(new_hashes)),
            )
            cur.executemany(
                """INSERT INTO repo_files (repo_id, file_path, sha256, content, line_count)
                   VALUES (%s, %s, %s, %s, %s)
                   ON CONFLICT (repo_id, file_path) DO UPDATE
                   SET sha256 = EXCLUDED.sha256, content = EXCLUDED.content,
                       line_count = EXCLUDED.line_count""",
                [(repo_id, p, new_hashes[p], *_file_text(sources[p])) for p in diff.to_chunk],
            )
            # Unchanged files indexed before file text was stored: fill it in.
            cur.executemany(
                """UPDATE repo_files SET content = %s, line_count = %s
                   WHERE repo_id = %s AND file_path = %s AND content IS NULL""",
                [(*_file_text(sources[p]), repo_id, p) for p in diff.unchanged],
            )
        total = conn.execute(
            "SELECT count(*) FROM chunks WHERE repo_id = %s", (repo_id,)
        ).fetchone()[0]
        stats["seconds"] = round(time.monotonic() - started, 2)
        touched = bool(diff.added or diff.changed or diff.removed) or not refresh
        # indexed_at only moves when the content did: it is also the BM25
        # cache key, so a refresh that found nothing new keeps the warm cache.
        conn.execute(
            f"""UPDATE repos
               SET status = 'ready', chunk_count = %s, error = NULL,
                   commit_sha = %s, last_sync = %s, checked_at = now(), private = %s
                   {", indexed_at = now()" if touched else ""}
               WHERE id = %s""",
            (total, commit, Jsonb(stats), private, repo_id),
        )
        conn.commit()
        return stats
    except Exception as exc:  # noqa: BLE001 — job boundary: record any failure
        conn.rollback()
        message = str(exc)[:2000]
        if isinstance(exc, subprocess.CalledProcessError):
            # The command line includes the URL only (never a token), but
            # the friendly message is what users need: drop git's argv.
            stderr = exc.stderr.decode(errors="replace").strip()[-500:] if exc.stderr else ""
            message = git_auth.explain_failure(url, f"git {exc.cmd[1]} failed: {stderr}")
        elif isinstance(exc, subprocess.TimeoutExpired):
            message = f"git {exc.cmd[1]} timed out after {exc.timeout:g}s"
        # Defense in depth: no configured token may ever reach the database.
        message = git_auth.scrub(message)
        if refresh:
            # A failed refresh must not take a working index away: the old
            # chunks are untouched (the swap never committed), so the repo
            # stays 'ready' and the failure is reported in last_sync.
            # checked_at moves too, so a remote that keeps failing is retried
            # once per AUTO_REFRESH_HOURS, not on every search.
            stats = {"result": "failed", "at": _now(), "error": message}
            conn.execute(
                "UPDATE repos SET status = 'ready', last_sync = %s, checked_at = now() "
                "WHERE id = %s",
                (Jsonb(stats), repo_id),
            )
        else:
            stats = {"result": "failed", "at": _now(), "error": message}
            conn.execute(
                "UPDATE repos SET status = 'failed', error = %s, last_sync = %s WHERE id = %s",
                (message, Jsonb(stats), repo_id),
            )
        conn.commit()
        return stats
    finally:
        if root:
            shutil.rmtree(root, ignore_errors=True)
        conn.close()


def index_repo(repo_id: int, url: str) -> None:
    """First full index of a repo (the background job behind 'Index repo')."""
    sync_repo(repo_id, url, refresh=False)


def refresh_repo(repo_id: int, url: str) -> None:
    """Incremental refresh of an already-indexed repo."""
    sync_repo(repo_id, url, refresh=True)
