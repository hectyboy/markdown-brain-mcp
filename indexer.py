from __future__ import annotations

import hashlib
import re
import sqlite3
import time
from pathlib import Path

BASE_DIR = Path(__file__).resolve().parent
NOTES_DIR = BASE_DIR / "notes"
DB_PATH = BASE_DIR / "brain.db"

HEADING_RE = re.compile(r"^#{1,6}\s+(.+)$", re.MULTILINE)
H1_RE = re.compile(r"^#\s+(.+)$", re.MULTILINE)


def init_db(conn: sqlite3.Connection) -> None:
    conn.execute(
        """
        CREATE TABLE IF NOT EXISTS notes_meta (
            id INTEGER PRIMARY KEY,
            path TEXT UNIQUE NOT NULL,
            title TEXT NOT NULL,
            content_hash TEXT NOT NULL,
            char_count INTEGER NOT NULL
        )
        """
    )
    conn.execute(
        """
        CREATE VIRTUAL TABLE IF NOT EXISTS notes_fts USING fts5(
            title,
            headings,
            body,
            tokenize = 'porter unicode61 remove_diacritics 2'
        )
        """
    )
    conn.commit()


def extract_fields(path: Path, text: str) -> tuple[str, str]:
    h1_match = H1_RE.search(text)
    title = (
        h1_match.group(1).strip()
        if h1_match
        else path.stem.replace("-", " ").replace("_", " ").strip()
    )
    headings = "\n".join(m.group(1).strip() for m in HEADING_RE.finditer(text))
    return title, headings


def sha256_text(text: str) -> str:
    return hashlib.sha256(text.encode("utf-8")).hexdigest()


def discover_markdown_files(notes_root: Path) -> list[Path]:
    resolved_root = notes_root.resolve()
    files: list[Path] = []

    for path in sorted(resolved_root.rglob("*.md")):
        # Skip hidden folders/files (e.g., .obsidian, .git)
        if any(part.startswith(".") for part in path.relative_to(resolved_root).parts):
            continue
        # Block symlinks pointing outside the notes root
        resolved_file = path.resolve()
        if not resolved_file.is_relative_to(resolved_root) or not resolved_file.is_file():
            continue
        files.append(resolved_file)

    return files


def sync_index(notes_root: Path = NOTES_DIR, db_path: Path = DB_PATH) -> dict[str, int | float]:
    start = time.perf_counter()
    if not notes_root.exists():
        raise FileNotFoundError(f"Notes directory not found: {notes_root}")

    resolved_root = notes_root.resolve()
    conn = sqlite3.connect(db_path)
    init_db(conn)

    existing: dict[str, tuple[int, str]] = {
        row[0]: (row[1], row[2])
        for row in conn.execute("SELECT path, id, content_hash FROM notes_meta").fetchall()
    }

    seen_paths: set[str] = set()
    added = updated = skipped = deleted = 0

    with conn:
        for file_path in discover_markdown_files(resolved_root):
            rel_path = file_path.relative_to(resolved_root).as_posix()
            seen_paths.add(rel_path)

            text = file_path.read_text(encoding="utf-8", errors="replace")
            content_hash = sha256_text(text)

            if rel_path in existing:
                row_id, old_hash = existing[rel_path]
                if old_hash == content_hash:
                    skipped += 1
                    continue

                title, headings = extract_fields(file_path, text)
                conn.execute(
                    """
                    UPDATE notes_meta
                    SET title = ?, content_hash = ?, char_count = ?
                    WHERE id = ?
                    """,
                    (title, content_hash, len(text), row_id),
                )
                conn.execute("DELETE FROM notes_fts WHERE rowid = ?", (row_id,))
                conn.execute(
                    "INSERT INTO notes_fts (rowid, title, headings, body) VALUES (?, ?, ?, ?)",
                    (row_id, title, headings, text),
                )
                updated += 1
            else:
                title, headings = extract_fields(file_path, text)
                cur = conn.execute(
                    """
                    INSERT INTO notes_meta (path, title, content_hash, char_count)
                    VALUES (?, ?, ?, ?)
                    """,
                    (rel_path, title, content_hash, len(text)),
                )
                row_id = cur.lastrowid
                conn.execute(
                    "INSERT INTO notes_fts (rowid, title, headings, body) VALUES (?, ?, ?, ?)",
                    (row_id, title, headings, text),
                )
                added += 1

        # Remove deleted files from both tables
        for stale_path, (row_id, _) in existing.items():
            if stale_path not in seen_paths:
                conn.execute("DELETE FROM notes_fts WHERE rowid = ?", (row_id,))
                conn.execute("DELETE FROM notes_meta WHERE id = ?", (row_id,))
                deleted += 1

    conn.close()
    elapsed_ms = round((time.perf_counter() - start) * 1000, 2)
    return {
        "added": added,
        "updated": updated,
        "skipped": skipped,
        "deleted": deleted,
        "elapsed_ms": elapsed_ms,
    }


if __name__ == "__main__":
    stats = sync_index()
    print(f"Index sync complete: {stats}")