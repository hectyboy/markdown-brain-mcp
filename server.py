from __future__ import annotations

import json
from typing import Literal

try:
    from mcp.server.mcpserver import MCPServer as _MCPServer
except ImportError:
    from mcp.server.fastmcp import FastMCP as _MCPServer

from indexer import index_vault as _index_vault
from retriever import (
    append_note as _append_note,
    create_note as _create_note,
    list_skills as _list_skills,
    load_skill as _load_skill,
    read_note as _read_note,
    search_notes as _search_notes,
)

mcp = _MCPServer("markdown-brain")


@mcp.tool()
def search_notes(
    query: str,
    top_k: int = 5,
    scope: str | None = None,
    mode: Literal["hybrid", "keyword", "vector"] = "hybrid",
) -> str:
    """Search the ObsidianBrain vault using hybrid BM25 + sqlite-vec semantic search.

    Args:
        query: Natural-language question or keywords.
        top_k: Maximum notes to return (1-15).
        scope: Optional top-level folder filter (e.g., 'projects', 'business', 'skills', 'health').
        mode: Retrieval mode ('hybrid', 'keyword', or 'vector').
    """
    clamped_k = max(1, min(int(top_k), 15))
    results = _search_notes(query=query, top_k=clamped_k, scope=scope, mode=mode)
    return json.dumps(results, indent=2)


@mcp.tool()
def read_note(rel_path: str) -> str:
    """Read the full contents of a Markdown note inside the vault by relative path."""
    return _read_note(rel_path=rel_path, wrap_untrusted=True)


@mcp.tool()
def create_note(rel_path: str, content: str, overwrite: bool = False) -> str:
    """Create a new Markdown note inside the vault and immediately index its vectors."""
    res = _create_note(rel_path=rel_path, content=content, overwrite=overwrite)
    return json.dumps(res, indent=2)


@mcp.tool()
def append_note(rel_path: str, content: str) -> str:
    """Append text to an existing (or new) Markdown note and re-index it immediately."""
    res = _append_note(rel_path=rel_path, content=content)
    return json.dumps(res, indent=2)


@mcp.tool()
def reindex_notes() -> str:
    """Rebuild the full FTS5, sqlite-vec, and wiki-link index from the Obsidian vault."""
    stats = _index_vault(enable_vectors=True, local_files_only=True)
    return json.dumps(stats, indent=2)


@mcp.tool()
def list_vault_skills() -> str:
    """List available SKILL.md playbooks in skills/ (names and descriptions only)."""
    return json.dumps(_list_skills(), indent=2)


@mcp.tool()
def load_vault_skill(name: str) -> str:
    """Load the full SKILL.md instructions for a named skill from skills/."""
    return _load_skill(name=name)


if __name__ == "__main__":
    mcp.run(transport="stdio")
