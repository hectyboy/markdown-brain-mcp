# markdown-brain-mcp

Local-first, model-agnostic Markdown retrieval engine exposed over the Model Context Protocol (MCP). Built with Python's standard library (`sqlite3` FTS5) and MCP SDK v2—zero vector database overhead, zero framework bloat.

## Architecture
- `indexer.py`: Incremental SHA-256 sync from plain `.md` files into relational metadata (`notes_meta`) + FTS5 full-text index (`notes_fts`) with Porter stemming.
- `retriever.py`: Weighted BM25 search (`title=5.0`, `headings=3.0`, `body=1.0`), FTS5 syntax sanitization, strict per-call token budgets (`1,500` snippet cap / `3,000` read cap), and directory boundary checks.
- `server.py`: Read-only `stdio` MCP server exposing `search_brain`, `read_brain_note`, and `reindex_brain`. All retrieved text is wrapped in `<untrusted_note_content>` tags; logs route strictly to `stderr`.
- `SKILL.md`: Model-agnostic progressive-disclosure instructions (search snippets first, load full notes only when confirmed relevant).
- `eval_search.py`: 15-case benchmark verifying top-1 retrieval accuracy, FTS5 operator escaping, negative abstention, token truncation, and path-traversal defense.

## Benchmark Results
- **Eval Pass Rate:** 15/15 (100.0%)
- **Avg Query Latency:** 0.18 ms (max 0.28 ms)
- **Security Controls:** 3/3 traversal attacks blocked (`../../etc/passwd`, `/etc/hosts`, `../indexer.py`)

## Quickstart (WSL / Linux)
```bash
python3 -m venv .venv
source .venv/bin/activate
pip install -r requirements.txt
python3 indexer.py
python3 eval_search.py