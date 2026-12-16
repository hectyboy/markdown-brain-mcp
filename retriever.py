from __future__ import annotations

import json
import re
import sqlite3
import sys
import time
from pathlib import Path
from typing import Any

BASE_DIR = Path(__file__).resolve().parent
NOTES_DIR = BASE_DIR / "notes"
DB_PATH = BASE_DIR / "brain.db"

TOKEN_RE = re.compile(r"[A-Za-z0-9_]+")
STOP_WORDS = {
    "a", "an", "and", "are", "as", "at", "be", "by", "do", "for", "from",
    "how", "i", "in", "is", "it", "me", "my", "of", "on", "or", "that",
    "the", "this", "to", "what", "when", "where", "which", "who", "why", "with",
}


def estimate_tokens(text: str) -> int:
    # Conservative ~4 chars/token heuristic (zero external tokenizer dependencies)
    return max(1, (len(text) + 3) // 4) if text else 0


def build_fts_query(raw_query: str) -> str:
    tokens = [t.lower() for t in TOKEN_RE.findall(raw_query)]
    if not tokens:
        return ""

    # Strip conversational filler so natural-language queries don't dilute BM25
    filtered = [t for t in tokens if t not in STOP_WORDS]
    active_tokens = filtered if filtered else tokens

    # Deduplicate while preserving order; quote each token to neutralize FTS5 operators
    unique_tokens = list(dict.fromkeys(active_tokens))
    return " OR ".join(f'"{t}"' for t in unique_tokens)


def search_notes(
    query: str,
    limit: int = 5,
    max_tokens: int = 1500,
    db_path: Path = DB_PATH,
) -> dict[str, Any]:
    start = time.perf_counter()

    if not db_path.exists():
        raise FileNotFoundError(f"Index not found at {db_path}. Run `python3 indexer.py` first.")

    fts_query = build_fts_query(query)
    if not fts_query:
        return {
            "query": query,
            "fts_query": "",
            "tokens_used": 0,
            "token_budget": max_tokens,
            "truncated": False,
            "elapsed_ms": round((time.perf_counter() - start) * 1000, 2),
            "results": [],
        }

    conn = sqlite3.connect(db_path)
    conn.row_factory = sqlite3.Row
    try:
        rows = conn.execute(
            """
            SELECT
                m.path,
                m.title,
                m.char_count,
                round(bm25(notes_fts, 5.0, 3.0, 1.0), 4) AS score,
                snippet(notes_fts, 2, '[', ']', '...', 32) AS snippet
            FROM notes_fts
            JOIN notes_meta m ON m.id = notes_fts.rowid
            WHERE notes_fts MATCH ?
            ORDER BY score ASC
            LIMIT ?
            """,
            (fts_query, limit),
        ).fetchall()
    finally:
        conn.close()

    results: list[dict[str, Any]] = []
    tokens_used = 0
    truncated = False

    for row in rows:
        item = {
            "path": row["path"],
            "title": row["title"],
            "score": row["score"],
            "char_count": row["char_count"],
            "snippet": row["snippet"].strip(),
        }
        item_tokens = estimate_tokens(item["path"] + item["title"] + item["snippet"])

        if tokens_used + item_tokens > max_tokens:
            truncated = True
            break

        results.append(item)
        tokens_used += item_tokens

    return {
        "query": query,
        "fts_query": fts_query,
        "tokens_used": tokens_used,
        "token_budget": max_tokens,
        "truncated": truncated,
        "elapsed_ms": round((time.perf_counter() - start) * 1000, 2),
        "results": results,
    }


def read_note(
    rel_path: str,
    max_tokens: int = 3000,
    notes_root: Path = NOTES_DIR,
) -> dict[str, Any]:
    start = time.perf_counter()
    resolved_root = notes_root.resolve()
    target = (resolved_root / rel_path).resolve()

    # Hard security boundary: block ../ path traversal or symlink escapes
    if not target.is_relative_to(resolved_root):
        raise ValueError(f"Access denied: '{rel_path}' escapes the notes directory.")
    if not target.is_file() or target.suffix.lower() != ".md":
        raise FileNotFoundError(f"Markdown note not found: '{rel_path}'")

    text = target.read_text(encoding="utf-8", errors="replace")
    max_chars = max_tokens * 4
    truncated = len(text) > max_chars
    content = text[:max_chars] if truncated else text

    return {
        "path": target.relative_to(resolved_root).as_posix(),
        "tokens_used": estimate_tokens(content),
        "token_budget": max_tokens,
        "truncated": truncated,
        "elapsed_ms": round((time.perf_counter() - start) * 1000, 2),
        "content": content,
    }


if __name__ == "__main__":
    if len(sys.argv) < 2:
        print("Usage: python3 retriever.py \"<search query>\"")
        sys.exit(1)

    user_query = " ".join(sys.argv[1:])
    output = search_notes(user_query)
    print(json.dumps(output, indent=2))