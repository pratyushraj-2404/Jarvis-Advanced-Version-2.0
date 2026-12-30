"""Optional Python handler for the study_tutor SKILL.md plugin."""
from __future__ import annotations


def handle(query: str, context: dict | None = None) -> str:
    ctx = context or {}
    rag = ctx.get("rag")
    source_hint = ""
    if rag is not None:
        hits = rag.query(query, top_k=1)
        if hits:
            source_hint = f" (Grounded in {hits[0]['source']})"
    return (
        f"Study Tutor engaged for '{query.strip()[:60]}'{source_hint}. "
        "Step 1: Define the core concept in one line before we run a quick recall question."
    )
