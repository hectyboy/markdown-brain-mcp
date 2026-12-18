# markdown-brain-mcp (v2)

Local, zero-cost hybrid search and agent-memory MCP server bridging a native Windows Obsidian vault (`ObsidianBrain`) with a WSL SQLite backend (`FTS5` + `sqlite-vec`).

## Architecture
- **Hybrid Retrieval:** Combines SQLite `FTS5` BM25 with `sqlite-vec` cosine KNN (`BAAI/bge-small-en-v1.5` via local CPU `fastembed`) using Reciprocal Rank Fusion (`k=60`).
- **Scoping & Graph Hops:** Supports folder-level namespace filtering (`projects`, `business`, `skills`, `health`) and 1-hop Obsidian `[[wiki-link]]` resolution.
- **Controlled Write-Back:** `create_note` and `append_note` enforce vault containment, block `.git`/`.obsidian` writes, and incrementally re-embed modified files.
- **Progressive Disclosure Skills:** `list_vault_skills` exposes only `SKILL.md` metadata; `load_vault_skill` pulls full playbooks on demand wrapped in `<untrusted_vault_data>` tags.

## Benchmark (8 Paraphrase Queries)
- **Keyword Only (v1):** Recall@1 75.0% | Recall@3 75.0% | MRR 0.750 | 0.38 ms
- **Hybrid RRF (v2):** Recall@1 75.0% | Recall@3 100.0% | MRR 0.854 | 4.49 ms
- **Security & Integrity:** Path traversal blocked (3/3), incremental reindex verified, stdio clean.

## MCP Tools Exposed
`search_notes`, `read_note`, `create_note`, `append_note`, `reindex_notes`, `list_vault_skills`, `load_vault_skill`
