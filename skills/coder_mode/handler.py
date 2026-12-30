"""Optional Python handler for the coder_mode SKILL.md plugin."""
from __future__ import annotations


def handle(query: str, context: dict | None = None) -> str:
    return (
        f"Coder Mode active for '{query.strip()[:60]}'. "
        "Share the traceback or snippet (or press Ctrl+Shift+E on copied code) for root-cause analysis and a minimal patch."
    )
