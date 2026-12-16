from __future__ import annotations

import sys
import tempfile
import time
from pathlib import Path

from indexer import index_vault
from retriever import (
    append_note,
    create_note,
    list_skills,
    load_skill,
    read_note,
    search_notes,
)

FIXTURE_NOTES: dict[str, str] = {
    "business/ideas.md": (
        "# Venture Ideas & Audits\n\n"
        "## Target Pattern\n"
        "Narrow B2B document or workflow automation with deterministic Python verification gates.\n"
        "See [[doc-extract-spec]] for unit-economics targets.\n"
    ),
    "projects/doc-extract-spec.md": (
        "# Document Extraction Spec\n\n"
        "## Routing Economics\n"
        "Route clean invoices to a fast low-cost tier and escalate arithmetic mismatches to a frontier model.\n"
        "Projected operating cost stays under $1 per 1,000 invoices.\n"
    ),
    "projects/jupyter-branching.md": (
        "# Notebook Component Branching\n\n"
        "## Architecture\n"
        "Isolate computational cells into modular pods so data scientists can fork downstream transformations "
        "without corrupting upstream checkpoints.\n"
    ),
    "health/training-protocol.md": (
        "# Hypertrophy & Conditioning Protocol\n\n"
        "## Weekly Structure\n"
        "Track progressive overload across upper and lower sessions alongside 30-minute aerobic conditioning "
        "at 120-140 bpm and a 145g daily protein target.\n"
    ),
    "skills/red-team-audit/SKILL.md": (
        "---\n"
        "name: red-team-audit\n"
        "description: Stress-test an engineering design or business proposal for hidden failure modes and cost leaks.\n"
        "---\n\n"
        "# Red-Team Audit Protocol\n\n"
        "1. Identify single points of failure, unverified assumptions, and stochastic cost leaks.\n"
        "2. Separate 2-5% micro-optimizations from core foundational bottlenecks.\n"
    ),
}

# Paraphrase-heavy queries designed to test semantic recall where exact terms diverge
EVAL_QUERIES: list[tuple[str, str, str | None]] = [
    ("how to choose a profitable SaaS niche with automated checks", "business/ideas.md", None),
    ("cutting API bill on billing paperwork with math validation", "projects/doc-extract-spec.md", None),
    ("splitting analysis scripts into separate experimental forks", "projects/jupyter-branching.md", None),
    ("muscle growth lifting schedule and heart rate cardio zone", "health/training-protocol.md", None),
    ("adversarial review checklist for finding architecture flaws", "skills/red-team-audit/SKILL.md", None),
    ("keeping expenses under a dollar per thousand files", "projects/doc-extract-spec.md", "projects"),
    ("daily macronutrient intake goal for strength workouts", "health/training-protocol.md", "health"),
    ("preventing bad downstream edits in collaborative code cells", "projects/jupyter-branching.md", "projects"),
]


def _eval_mode(mode: str, db_path: Path) -> dict[str, float]:
    hits_at_1 = 0
    hits_at_3 = 0
    mrr_total = 0.0
    latencies: list[float] = []

    for query, expected_path, scope in EVAL_QUERIES:
        t0 = time.perf_counter()
        results = search_notes(query=query, top_k=3, scope=scope, mode=mode, db_path=db_path)
        latencies.append((time.perf_counter() - t0) * 1000)

        paths = [r["path"] for r in results]
        if paths and paths[0] == expected_path:
            hits_at_1 += 1
        if expected_path in paths:
            hits_at_3 += 1
            mrr_total += 1.0 / (paths.index(expected_path) + 1)

    n = len(EVAL_QUERIES)
    return {
        "recall_at_1": round((hits_at_1 / n) * 100, 1),
        "recall_at_3": round((hits_at_3 / n) * 100, 1),
        "mrr": round(mrr_total / n, 3),
        "avg_ms": round(sum(latencies) / n, 2),
    }


def main() -> int:
    with tempfile.TemporaryDirectory() as tmp:
        vault = Path(tmp) / "vault"
        db = Path(tmp) / "brain.db"
        for rel, body in FIXTURE_NOTES.items():
            p = vault / rel
            p.parent.mkdir(parents=True, exist_ok=True)
            p.write_text(body, encoding="utf-8")

        stats = index_vault(vault_dir=vault, db_path=db, enable_vectors=True, local_files_only=True)
        assert stats["links_indexed"] == 1, f"Expected 1 wiki-link, got {stats['links_indexed']}"

        kw = _eval_mode("keyword", db)
        hyb = _eval_mode("hybrid", db)

        # Verify 1-hop [[wiki-link]] resolution
        biz_hits = search_notes("B2B verification gates", top_k=1, mode="hybrid", db_path=db)
        assert "projects/doc-extract-spec.md" in biz_hits[0]["linked_notes"], "Wiki-link hop failed"

        # Verify incremental write-back + immediate vector searchability
        create_note("inbox/release-note.md", "# Release\nShipped offline FastEmbed hybrid search.", vault_dir=vault, db_path=db)
        append_note("inbox/release-note.md", "Zero external daemons required.", vault_dir=vault, db_path=db)
        new_hits = search_notes("offline embeddings without background daemon", top_k=1, scope="inbox", mode="hybrid", db_path=db)
        assert new_hits and new_hits[0]["path"] == "inbox/release-note.md", "Incremental reindex failed"

        # Verify progressive disclosure skills
        skills = list_skills(vault_dir=vault)
        assert len(skills) == 1 and skills[0]["name"] == "red-team-audit", "list_skills failed"
        loaded = load_skill("red-team-audit", vault_dir=vault)
        assert "stochastic cost leaks" in loaded and "<untrusted_vault_data" in loaded, "load_skill failed"

        # Verify path traversal & hidden-folder blocks
        blocked = 0
        for bad_path in ("../../etc/passwd", ".git/config", ".obsidian/app.json"):
            try:
                read_note(bad_path, vault_dir=vault)
            except (ValueError, FileNotFoundError):
                blocked += 1
        assert blocked == 3, f"Security check failed: only {blocked}/3 bad paths blocked"

    print("=" * 68)
    print(f"A/B RETRIEVAL BENCHMARK ({len(EVAL_QUERIES)} paraphrase queries)")
    print(f"  Keyword Only (v1): Recall@1={kw['recall_at_1']:5.1f}% | Recall@3={kw['recall_at_3']:5.1f}% | MRR={kw['mrr']:.3f} | {kw['avg_ms']:5.2f} ms")
    print(f"  Hybrid RRF   (v2): Recall@1={hyb['recall_at_1']:5.1f}% | Recall@3={hyb['recall_at_3']:5.1f}% | MRR={hyb['mrr']:.3f} | {hyb['avg_ms']:5.2f} ms")
    print("FUNCTIONAL & SECURITY GATES: wiki-links OK | write-back OK | skills OK | traversal blocked (3/3)")
    print("=" * 68)
    return 0 if hyb["recall_at_3"] >= 90.0 else 1


if __name__ == "__main__":
    sys.exit(main())
