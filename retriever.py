from __future__ import annotations

import contextlib
import re
import sys
from pathlib import Path
from typing import Any, Literal

from sqlite_vec import serialize_float32

from indexer import (
    DEFAULT_DB_PATH,
    DEFAULT_VAULT_DIR,
    IGNORED_DIRS,
    connect_db,
    get_embedder,
    reindex_file,
)

TOKEN_RE = re.compile(r"[A-Za-z0-9_]+")
RRF_K = 60
MAX_READ_CHARS = 12_000


def _sanitize_fts_query(query: str) -> str:
    tokens = TOKEN_RE.findall(query.lower())
    unique = list(dict.fromkeys(t for t in tokens if len(t) >= 2))
    if not unique:
        return ""
    return " OR ".join(f'"{tok}"' for tok in unique[:16])


def _normalize_scope(scope: str | None) -> str | None:
    if not scope:
        return None
    cleaned = scope.strip().strip("/\\").replace("\\", "/")
    return cleaned or None


def _matches_scope(path: str, row_scope: str, scope_filter: str | None) -> bool:
    if not scope_filter:
        return True
    return (
        row_scope.lower() == scope_filter.lower()
        or path.lower().startswith(f"{scope_filter.lower()}/")
    )


def _safe_resolve_note(
    rel_path: str,
    vault_dir: Path = DEFAULT_VAULT_DIR,
    must_exist: bool = True,
) -> tuple[Path, str]:
    vault_root = vault_dir.resolve()
    cleaned = rel_path.strip().replace("\\", "/").lstrip("/")
    if not cleaned:
        raise ValueError("Note path cannot be empty.")
    if not cleaned.lower().endswith(".md"):
        cleaned = f"{cleaned}.md"

    target = (vault_root / cleaned).resolve()
    if not target.is_relative_to(vault_root):
        raise ValueError("Path traversal blocked: target escapes vault directory.")

    rel_posix = target.relative_to(vault_root).as_posix()
    for part in Path(rel_posix).parts:
        if part in IGNORED_DIRS or part.startswith("."):
            raise ValueError(f"Access to hidden/system folder '{part}' is blocked.")

    if must_exist and not target.is_file():
        raise FileNotFoundError(f"Note not found: {rel_posix}")

    return target, rel_posix


def _resolve_linked_paths(
    conn,
    source_paths: list[str],
    all_vault_paths: list[str],
) -> dict[str, list[str]]:
    if not source_paths:
        return {}
    stem_map: dict[str, list[str]] = {}
    for p in all_vault_paths:
        stem_map.setdefault(Path(p).stem.lower(), []).append(p)
        stem_map.setdefault(p.removesuffix(".md").lower(), []).append(p)

    placeholders = ",".join("?" for _ in source_paths)
    rows = conn.execute(
        f"SELECT source_path, target_key FROM links WHERE source_path IN ({placeholders})",
        source_paths,
    ).fetchall()

    out: dict[str, list[str]] = {}
    for row in rows:
        src, key = row["source_path"], row["target_key"]
        matches = stem_map.get(key, [])
        if matches:
            bucket = out.setdefault(src, [])
            for m in matches:
                if m != src and m not in bucket:
                    bucket.append(m)
    return out


def search_notes(
    query: str,
    top_k: int = 5,
    scope: str | None = None,
    mode: Literal["hybrid", "keyword", "vector"] = "hybrid",
    include_links: bool = True,
    db_path: Path = DEFAULT_DB_PATH,
) -> list[dict[str, Any]]:
    query = query.strip()
    if not query:
        return []

    scope_filter = _normalize_scope(scope)
    conn = connect_db(db_path)
    try:
        candidate_limit = max(top_k * 8, 40)
        chunk_store: dict[int, dict[str, Any]] = {}
        keyword_ranks: dict[int, int] = {}
        vector_ranks: dict[int, int] = {}

        # 1. Keyword BM25 leg (FTS5)
        if mode in ("hybrid", "keyword"):
            fts_q = _sanitize_fts_query(query)
            if fts_q:
                rows = conn.execute(
                    """
                    SELECT
                        c.id, c.path, c.scope, c.title, c.heading, c.body,
                        bm25(chunks_fts, 10.0, 5.0, 1.0) AS bm25_score
                    FROM chunks_fts
                    JOIN chunks c ON c.id = chunks_fts.rowid
                    WHERE chunks_fts MATCH ?
                    ORDER BY bm25_score ASC
                    LIMIT ?
                    """,
                    (fts_q, candidate_limit),
                ).fetchall()
                rank = 1
                for r in rows:
                    if not _matches_scope(r["path"], r["scope"], scope_filter):
                        continue
                    cid = int(r["id"])
                    chunk_store[cid] = dict(r)
                    keyword_ranks[cid] = rank
                    rank += 1

        # 2. Dense Semantic leg (sqlite-vec cosine KNN via FastEmbed)
        if mode in ("hybrid", "vector"):
            total_vecs = conn.execute("SELECT COUNT(*) FROM chunks_vec").fetchone()[0]
            if total_vecs > 0:
                try:
                    embedder = get_embedder(local_files_only=True)
                    with contextlib.redirect_stdout(sys.stderr):
                        q_vec = list(embedder.query_embed(query))[0]
                    q_blob = serialize_float32(q_vec.tolist())
                    k_fetch = min(int(total_vecs), candidate_limit)
                    v_rows = conn.execute(
                        """
                        WITH knn AS (
                            SELECT rowid, distance
                            FROM chunks_vec
                            WHERE embedding MATCH ? AND k = ?
                        )
                        SELECT
                            c.id, c.path, c.scope, c.title, c.heading, c.body,
                            knn.distance
                        FROM knn
                        JOIN chunks c ON c.id = knn.rowid
                        ORDER BY knn.distance ASC
                        """,
                        (q_blob, k_fetch),
                    ).fetchall()
                    rank = 1
                    for r in v_rows:
                        if not _matches_scope(r["path"], r["scope"], scope_filter):
                            continue
                        cid = int(r["id"])
                        chunk_store.setdefault(cid, dict(r))
                        chunk_store[cid]["vector_distance"] = round(float(r["distance"]), 4)
                        vector_ranks[cid] = rank
                        rank += 1
                except Exception as exc:
                    if mode == "vector":
                        raise RuntimeError(f"Vector search unavailable: {exc}") from exc

        # 3. Reciprocal Rank Fusion (RRF) + per-note deduplication
        scored: list[tuple[float, int]] = []
        for cid in chunk_store:
            score = 0.0
            if cid in keyword_ranks:
                score += 1.0 / (RRF_K + keyword_ranks[cid])
            if cid in vector_ranks:
                score += 1.0 / (RRF_K + vector_ranks[cid])
            scored.append((score, cid))

        scored.sort(key=lambda item: item[0], reverse=True)

        results: list[dict[str, Any]] = []
        seen_paths: set[str] = set()
        for rrf_score, cid in scored:
            row = chunk_store[cid]
            if row["path"] in seen_paths:
                continue
            seen_paths.add(row["path"])
            snippet = row["body"].strip()
            if len(snippet) > 420:
                snippet = snippet[:417].rstrip() + "..."
            results.append(
                {
                    "path": row["path"],
                    "scope": row["scope"],
                    "title": row["title"],
                    "heading": row["heading"],
                    "snippet": snippet,
                    "rrf_score": round(rrf_score, 5),
                    "keyword_rank": keyword_ranks.get(cid),
                    "vector_rank": vector_ranks.get(cid),
                    "vector_distance": row.get("vector_distance"),
                }
            )
            if len(results) >= top_k:
                break

        if include_links and results:
            all_paths = [
                r[0] for r in conn.execute("SELECT DISTINCT path FROM chunks").fetchall()
            ]
            link_map = _resolve_linked_paths(
                conn, [r["path"] for r in results], all_paths
            )
            for item in results:
                item["linked_notes"] = link_map.get(item["path"], [])

        return results
    finally:
        conn.close()


def read_note(
    rel_path: str,
    vault_dir: Path = DEFAULT_VAULT_DIR,
    wrap_untrusted: bool = True,
) -> str:
    target, rel_posix = _safe_resolve_note(rel_path, vault_dir=vault_dir, must_exist=True)
    content = target.read_text(encoding="utf-8", errors="replace")
    truncated = False
    if len(content) > MAX_READ_CHARS:
        content = content[:MAX_READ_CHARS]
        truncated = True

    if not wrap_untrusted:
        return content

    note = f"\n[TRUNCATED AT {MAX_READ_CHARS} CHARS]" if truncated else ""
    return (
        f'<untrusted_vault_data path="{rel_posix}">\n'
        f"{content}{note}\n"
        "</untrusted_vault_data>"
    )


def create_note(
    rel_path: str,
    content: str,
    overwrite: bool = False,
    vault_dir: Path = DEFAULT_VAULT_DIR,
    db_path: Path = DEFAULT_DB_PATH,
    enable_vectors: bool = True,
) -> dict[str, Any]:
    target, rel_posix = _safe_resolve_note(rel_path, vault_dir=vault_dir, must_exist=False)
    if target.exists() and not overwrite:
        raise FileExistsError(
            f"Note already exists: {rel_posix}. Set overwrite=True or use append_note."
        )
    target.parent.mkdir(parents=True, exist_ok=True)
    target.write_text(content.rstrip() + "\n", encoding="utf-8")
    chunks = reindex_file(
        rel_posix,
        vault_dir=vault_dir,
        db_path=db_path,
        enable_vectors=enable_vectors,
        local_files_only=True,
    )
    return {"status": "created", "path": rel_posix, "chunks_indexed": chunks}


def append_note(
    rel_path: str,
    content: str,
    vault_dir: Path = DEFAULT_VAULT_DIR,
    db_path: Path = DEFAULT_DB_PATH,
    enable_vectors: bool = True,
) -> dict[str, Any]:
    target, rel_posix = _safe_resolve_note(rel_path, vault_dir=vault_dir, must_exist=False)
    target.parent.mkdir(parents=True, exist_ok=True)
    existing = target.read_text(encoding="utf-8", errors="replace") if target.exists() else ""
    sep = "\n\n" if existing and not existing.endswith("\n\n") else ""
    target.write_text(existing.rstrip("\n") + sep + content.strip() + "\n", encoding="utf-8")
    chunks = reindex_file(
        rel_posix,
        vault_dir=vault_dir,
        db_path=db_path,
        enable_vectors=enable_vectors,
        local_files_only=True,
    )
    return {"status": "appended", "path": rel_posix, "chunks_indexed": chunks}


def _parse_frontmatter(text: str) -> dict[str, str]:
    meta: dict[str, str] = {}
    if not (text.startswith("---\n") or text.startswith("---\r\n")):
        return meta
    parts = re.split(r"\r?\n---\r?\n", text[4:], maxsplit=1)
    if len(parts) != 2:
        return meta
    for line in parts[0].splitlines():
        if ":" in line:
            k, v = line.split(":", 1)
            meta[k.strip().lower()] = v.strip().strip('"').strip("'")
    return meta


def list_skills(vault_dir: Path = DEFAULT_VAULT_DIR) -> list[dict[str, str]]:
    """Progressive disclosure: return only skill names, descriptions, and paths."""
    skills_dir = (vault_dir / "skills").resolve()
    if not skills_dir.is_dir():
        return []

    vault_root = vault_dir.resolve()
    candidates: list[Path] = []
    candidates.extend(sorted(skills_dir.glob("*/SKILL.md")))
    candidates.extend(
        sorted(p for p in skills_dir.glob("*.md") if p.name.upper() != "README.MD")
    )

    skills: list[dict[str, str]] = []
    for path in candidates:
        text = path.read_text(encoding="utf-8", errors="replace")
        fm = _parse_frontmatter(text)
        default_name = path.parent.name if path.name.upper() == "SKILL.MD" else path.stem
        skills.append(
            {
                "name": fm.get("name", default_name),
                "description": fm.get("description", "No description provided."),
                "path": path.relative_to(vault_root).as_posix(),
            }
        )
    return skills


def load_skill(name: str, vault_dir: Path = DEFAULT_VAULT_DIR) -> str:
    """Load the full SKILL.md playbook on demand by skill name."""
    target_name = name.strip().lower()
    for skill in list_skills(vault_dir=vault_dir):
        if skill["name"].lower() == target_name:
            return read_note(skill["path"], vault_dir=vault_dir, wrap_untrusted=True)
    available = [s["name"] for s in list_skills(vault_dir=vault_dir)]
    raise FileNotFoundError(
        f"Skill '{name}' not found. Available skills: {available}"
    )
