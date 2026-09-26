"""Format profile memories as OpenClaw-style MEMORY.md content."""
from __future__ import annotations


def format_memory_md(memories: list[str]) -> str:
    """Return MEMORY.md body from seed memory bullets, or empty string if none."""
    lines = ["# Persistent memory", ""]
    for item in memories:
        text = str(item).strip()
        if text:
            lines.append(f"- {text}")
    if len(lines) <= 2:
        return ""
    lines.append("")
    return "\n".join(lines)
