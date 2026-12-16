from __future__ import annotations

import contextlib
import os
import re
import sqlite3
import sys
from pathlib import Path
from typing import Any

import sqlite_vec
from sqlite_vec import serialize_float32

DEFAULT_VAULT_DIR = Path(
    os.getenv("BRAIN_VAULT_DIR", "/mnt/c/Users/Admin/ObsidianBrain")
)
DEFAULT_DB_PATH = Path(__file__).resolve().parent / "brain.db"
EMBED_MODEL_NAME = "BAAI/bge-small-en-v1.5"
EMBED_DIM = 384
FASTEMBED_CACHE_DIR = Path(
    os.getenv("FASTEMBED_CACHE_PATH", "~/.cache/fastembed")
).expanduser()

IGNORED_DIRS = {".git", ".obsidian", ".trash", ".venv", "__pycache__", "node_modules"}
MAX_CHUNK_CHARS = 1400
WIKILINK_RE = re.compile(r"\[\[([^\[\]]+)\]\]")
HEADING_RE = re.compile(r"^(#{1,3})\s+(.+)$")

_EMBEDDER_CACHE: dict[bool, Any] = {}


def get_embedder(local_files_only: bool = False):
    """Lazily load FastEmbed with stdout redirected to stderr for MCP stdio safety."""
    if local_files_only in _EMBEDDER_CACHE:
        return _EMBEDDER_CACHE[local_files_only]
    if False in _EMBEDDER_CACHE:
        return _EMBEDDER_CACHE[False]

    from fastembed import TextEmbedding

    with contextlib.redirect_stdout(sys.stderr):
        model = TextEmbedding(
            model_name=EMBED_MODEL_NAME,
            cache_dir=str(FASTEMBED_CACHE_DIR),
            local_files_only=local_files_only,
        )
    _EMBEDDER_CACHE[local_files_only] = model
    return model


def connect_db(db_path: Path = DEFAULT_DB_PATH) -> sqlite3.Connection:
    conn = sqlite3.connect(db_path)
    conn.row_factory = sqlite3.Row
    conn.execute("PRAGMA journal_mode=WAL;")
    conn.enable_load_extension(True)
    sqlite_vec.load(conn)
    conn.enable_load_extension(False)
    return conn


def init_schema(conn: sqlite3.Connection) -> None:
    conn.executescript(
        f"""
        CREATE TABLE IF NOT EXISTS meta (
            key TEXT PRIMARY KEY,
            value TEXT NOT NULL
        );

        CREATE TABLE IF NOT EXISTS chunks (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            path TEXT NOT NULL,
            scope TEXT NOT NULL,
            title TEXT NOT NULL,
            heading TEXT NOT NULL,
            body TEXT NOT NULL,
            mtime_ns INTEGER NOT NULL
        );

        CREATE INDEX IF NOT EXISTS idx_chunks_path ON chunks(path);
        CREATE INDEX IF NOT EXISTS idx_chunks_scope ON chunks(scope);

        CREATE VIRTUAL TABLE IF NOT EXISTS chunks_fts USING fts5(
            title,
            heading,
            body,
            tokenize='porter unicode61'
        );

        CREATE VIRTUAL TABLE IF NOT EXISTS chunks_vec USING vec0(
            embedding float[{EMBED_DIM}] distance_metric=cosine
        );

        CREATE TABLE IF NOT EXISTS links (
            source_path TEXT NOT NULL,
            target_key TEXT NOT NULL,
            PRIMARY KEY (source_path, target_key)
        );
        """
    )


def _strip_frontmatter(text: str) -> str:
    if text.startswith("---\n") or text.startswith("---\r\n"):
        parts = re.split(r"\r?\n---\r?\n", text[4:], maxsplit=1)
        if len(parts) == 2:
            return parts[1]
    return text


def _extract_wikilinks(text: str) -> list[str]:
    targets: set[str] = set()
    for raw in WIKILINK_RE.findall(text):
        target = raw.split("|", 1)[0].split("#", 1)[0].strip()
        if target:
            targets.add(target.removesuffix(".md").lower())
    return sorted(targets)


def _split_long_text(text: str, max_chars: int = MAX_CHUNK_CHARS) -> list[str]:
    text = text.strip()
    if len(text) <= max_chars:
        return [text] if text else []

    paragraphs = [p.strip() for p in re.split(r"\n\s*\n", text) if p.strip()]
    pieces: list[str] = []
    buf = ""
    for para in paragraphs:
        if buf and len(buf) + len(para) + 2 > max_chars:
            pieces.append(buf)
            buf = para
        else:
            buf = f"{buf}\n\n{para}".strip()
    if buf:
        pieces.append(buf)
    return pieces


def parse_markdown_chunks(rel_path: str, raw_text: str) -> tuple[list[dict[str, str]], list[str]]:
    clean_text = _strip_frontmatter(raw_text)
    links = _extract_wikilinks(clean_text)

    parts = Path(rel_path).parts
    scope = parts[0] if len(parts) > 1 else "root"
    fallback_title = Path(rel_path).stem.replace("-", " ").replace("_", " ").strip()

    title = fallback_title
    sections: list[tuple[str, list[str]]] = []
    current_heading = "Overview"
    current_lines: list[str] = []

    for line in clean_text.splitlines():
        m = HEADING_RE.match(line.strip())
        if m:
            level, heading_text = len(m.group(1)), m.group(2).strip()
            if level == 1 and title == fallback_title:
                title = heading_text
            if current_lines:
                sections.append((current_heading, current_lines))
                current_lines = []
            current_heading = heading_text
        else:
            current_lines.append(line)

    if current_lines or not sections:
        sections.append((current_heading, current_lines))

    chunks: list[dict[str, str]] = []
    for heading, lines in sections:
        body = "\n".join(lines).strip()
        if not body:
            continue
        for sub_body in _split_long_text(body):
            chunks.append(
                {
                    "path": rel_path,
                    "scope": scope,
                    "title": title,
                    "heading": heading,
                    "body": sub_body,
                }
            )

    if not chunks:
        chunks.append(
            {
                "path": rel_path,
                "scope": scope,
                "title": title,
                "heading": "Overview",
                "body": clean_text.strip() or title,
            }
        )

    return chunks, links


def _iter_markdown_files(vault_dir: Path) -> list[Path]:
    files: list[Path] = []
    for root, dirs, filenames in os.walk(vault_dir):
        dirs[:] = sorted(d for d in dirs if d not in IGNORED_DIRS and not d.startswith("."))
        for fname in sorted(filenames):
            if fname.lower().endswith(".md"):
                files.append(Path(root) / fname)
    return files


def _embed_passages(chunks: list[dict[str, str]], local_files_only: bool) -> list[bytes]:
    if not chunks:
        return []
    embedder = get_embedder(local_files_only=local_files_only)
    texts = [f"{c['title']} | {c['heading']}\n{c['body']}" for c in chunks]
    with contextlib.redirect_stdout(sys.stderr):
        vectors = list(embedder.passage_embed(texts))
    return [serialize_float32(vec.tolist()) for vec in vectors]


def _delete_file_rows(conn: sqlite3.Connection, rel_path: str) -> None:
    old_ids = [
        r[0]
        for r in conn.execute("SELECT id FROM chunks WHERE path = ?", (rel_path,)).fetchall()
    ]
    if old_ids:
        placeholders = ",".join("?" for _ in old_ids)
        conn.execute(f"DELETE FROM chunks_vec WHERE rowid IN ({placeholders})", old_ids)
        conn.execute(f"DELETE FROM chunks_fts WHERE rowid IN ({placeholders})", old_ids)
        conn.execute("DELETE FROM chunks WHERE path = ?", (rel_path,))
    conn.execute("DELETE FROM links WHERE source_path = ?", (rel_path,))


def reindex_file(
    rel_path: str,
    vault_dir: Path = DEFAULT_VAULT_DIR,
    db_path: Path = DEFAULT_DB_PATH,
    enable_vectors: bool = True,
    local_files_only: bool = True,
) -> int:
    """Re-index a single Markdown file atomically after a write/append."""
    full_path = (vault_dir / rel_path).resolve()
    rel_posix = Path(rel_path).as_posix()

    conn = connect_db(db_path)
    try:
        init_schema(conn)
        _delete_file_rows(conn, rel_posix)

        if not full_path.is_file():
            conn.commit()
            return 0

        raw_text = full_path.read_text(encoding="utf-8", errors="replace")
        mtime_ns = full_path.stat().st_mtime_ns
        chunks, links = parse_markdown_chunks(rel_posix, raw_text)
        vec_blobs = (
            _embed_passages(chunks, local_files_only=local_files_only)
            if enable_vectors
            else []
        )

        for idx, chunk in enumerate(chunks):
            cur = conn.execute(
                """
                INSERT INTO chunks (path, scope, title, heading, body, mtime_ns)
                VALUES (?, ?, ?, ?, ?, ?)
                """,
                (
                    chunk["path"],
                    chunk["scope"],
                    chunk["title"],
                    chunk["heading"],
                    chunk["body"],
                    mtime_ns,
                ),
            )
            row_id = int(cur.lastrowid)
            conn.execute(
                "INSERT INTO chunks_fts(rowid, title, heading, body) VALUES (?, ?, ?, ?)",
                (row_id, chunk["title"], chunk["heading"], chunk["body"]),
            )
            if enable_vectors:
                conn.execute(
                    "INSERT INTO chunks_vec(rowid, embedding) VALUES (?, ?)",
                    (row_id, vec_blobs[idx]),
                )

        for target in links:
            conn.execute(
                "INSERT OR IGNORE INTO links (source_path, target_key) VALUES (?, ?)",
                (rel_posix, target),
            )

        conn.commit()
        return len(chunks)
    finally:
        conn.close()


def index_vault(
    vault_dir: Path = DEFAULT_VAULT_DIR,
    db_path: Path = DEFAULT_DB_PATH,
    enable_vectors: bool = True,
    local_files_only: bool = False,
) -> dict[str, Any]:
    """Full clean rebuild of FTS5 + sqlite-vec + wiki-link tables from the vault."""
    vault_root = vault_dir.resolve()
    if not vault_root.is_dir():
        raise FileNotFoundError(f"Vault directory not found: {vault_root}")

    md_files = _iter_markdown_files(vault_root)
    all_chunks: list[dict[str, Any]] = []
    all_links: list[tuple[str, str]] = []

    for fpath in md_files:
        rel_posix = fpath.relative_to(vault_root).as_posix()
        raw_text = fpath.read_text(encoding="utf-8", errors="replace")
        mtime_ns = fpath.stat().st_mtime_ns
        chunks, links = parse_markdown_chunks(rel_posix, raw_text)
        for c in chunks:
            c["mtime_ns"] = mtime_ns
            all_chunks.append(c)
        for target in links:
            all_links.append((rel_posix, target))

    vec_blobs = (
        _embed_passages(all_chunks, local_files_only=local_files_only)
        if enable_vectors
        else []
    )

    conn = connect_db(db_path)
    try:
        conn.executescript(
            """
            DROP TABLE IF EXISTS chunks_vec;
            DROP TABLE IF EXISTS chunks_fts;
            DROP TABLE IF EXISTS chunks;
            DROP TABLE IF EXISTS links;
            """
        )
        init_schema(conn)

        for idx, chunk in enumerate(all_chunks):
            cur = conn.execute(
                """
                INSERT INTO chunks (path, scope, title, heading, body, mtime_ns)
                VALUES (?, ?, ?, ?, ?, ?)
                """,
                (
                    chunk["path"],
                    chunk["scope"],
                    chunk["title"],
                    chunk["heading"],
                    chunk["body"],
                    chunk["mtime_ns"],
                ),
            )
            row_id = int(cur.lastrowid)
            conn.execute(
                "INSERT INTO chunks_fts(rowid, title, heading, body) VALUES (?, ?, ?, ?)",
                (row_id, chunk["title"], chunk["heading"], chunk["body"]),
            )
            if enable_vectors:
                conn.execute(
                    "INSERT INTO chunks_vec(rowid, embedding) VALUES (?, ?)",
                    (row_id, vec_blobs[idx]),
                )

        conn.executemany(
            "INSERT OR IGNORE INTO links (source_path, target_key) VALUES (?, ?)",
            all_links,
        )
        conn.executemany(
            "INSERT OR REPLACE INTO meta (key, value) VALUES (?, ?)",
            [
                ("vault_dir", str(vault_root)),
                ("embed_model", EMBED_MODEL_NAME if enable_vectors else "disabled"),
                ("embed_dim", str(EMBED_DIM)),
            ],
        )
        conn.commit()
    finally:
        conn.close()

    return {
        "vault_dir": str(vault_root),
        "files_indexed": len(md_files),
        "chunks_indexed": len(all_chunks),
        "links_indexed": len(all_links),
        "vectors_enabled": enable_vectors,
        "embed_model": EMBED_MODEL_NAME if enable_vectors else None,
    }


if __name__ == "__main__":
    stats = index_vault()
    print(stats)