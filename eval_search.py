from __future__ import annotations

import sys
import time
from dataclasses import dataclass

from indexer import sync_index
from retriever import read_note, search_notes


@dataclass(frozen=True)
class RetrievalCase:
    name: str
    query: str
    expected_path: str | None  # None asserts zero matches
    max_rank: int = 1


RETRIEVAL_CASES: list[RetrievalCase] = [
    RetrievalCase("stack_env", "Windows WSL Ubuntu laptop", "profile/about-me.md", 1),
    RetrievalCase("engineering_rules", "avoid tool theater and ship working code", "profile/about-me.md", 1),
    RetrievalCase("architecture_bias", "simplest reliable architecture rules", "profile/about-me.md", 1),
    RetrievalCase("brain_goal", "portable model agnostic memory engine", "projects/markdown-brain.md", 1),
    RetrievalCase("milestone_fts5", "SQLite FTS5 current milestone", "projects/markdown-brain.md", 1),
    RetrievalCase("eval_deliverable", "15-query eval script", "projects/markdown-brain.md", 1),
    RetrievalCase("venture_metrics", "reliability rate and API cost per unit", "business/ideas.md", 1),
    RetrievalCase("venture_moat", "distribution bottleneck moat audit", "business/ideas.md", 1),
    RetrievalCase("b2b_pattern", "B2B workflow automation deterministic verification gates", "business/ideas.md", 1),
    RetrievalCase("hashing_task", "incremental hashing indexer", "tasks/active.md", 1),
    RetrievalCase("weekly_tasks", "active tasks this week", "tasks/active.md", 1),
    RetrievalCase("fts_syntax_escape", "B2B -- NOT: (moat???) *venture*", "business/ideas.md", 1),
    RetrievalCase("negative_no_match", "quantum blockchain metaverse", None, 0),
]


def run_evals() -> int:
    sync_stats = sync_index()
    print(f"Synced index before evals: {sync_stats}\n")

    passed = 0
    total = 0
    latencies_ms: list[float] = []

    def record(name: str, ok: bool, detail: str) -> None:
        nonlocal passed, total
        total += 1
        status = "PASS" if ok else "FAIL"
        if ok:
            passed += 1
        print(f"[{status}] {name:<22} | {detail}")

    # Cases 1–13: Retrieval accuracy, FTS5 escaping, and negative abstention
    for case in RETRIEVAL_CASES:
        t0 = time.perf_counter()
        res = search_notes(case.query, limit=3)
        elapsed_ms = round((time.perf_counter() - t0) * 1000, 2)
        latencies_ms.append(elapsed_ms)

        paths = [r["path"] for r in res["results"]]
        if case.expected_path is None:
            ok = len(paths) == 0
            detail = f"hits={len(paths)} (expected 0) in {elapsed_ms}ms"
        else:
            rank = paths.index(case.expected_path) + 1 if case.expected_path in paths else None
            ok = rank is not None and rank <= case.max_rank
            detail = f"rank={rank} expected={case.expected_path} top={paths[:2]} in {elapsed_ms}ms"

        record(case.name, ok, detail)

    # Case 14: Hard token budget enforcement
    capped = search_notes("milestone", limit=5, max_tokens=10)
    budget_ok = capped["truncated"] is True and capped["tokens_used"] <= 10
    record(
        "token_budget_cap",
        budget_ok,
        f"truncated={capped['truncated']} tokens_used={capped['tokens_used']}/10",
    )

    # Case 15: Path-traversal and absolute-path security boundaries
    attacks = ["../../etc/passwd", "/etc/hosts", "../indexer.py"]
    blocked = 0
    for attack in attacks:
        try:
            read_note(attack)
        except ValueError:
            blocked += 1
    security_ok = blocked == len(attacks)
    record(
        "path_boundary_defense",
        security_ok,
        f"blocked={blocked}/{len(attacks)} traversal attempts",
    )

    avg_ms = round(sum(latencies_ms) / len(latencies_ms), 2) if latencies_ms else 0.0
    max_ms = max(latencies_ms) if latencies_ms else 0.0
    rate = round((passed / total) * 100, 1)

    print(f"\nSummary: {passed}/{total} passed ({rate}%) | avg_latency={avg_ms}ms | max_latency={max_ms}ms")
    return 0 if passed == total else 1


if __name__ == "__main__":
    sys.exit(run_evals())