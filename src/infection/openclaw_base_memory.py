"""Seed MEMORY.md from agent_action.json before infection runs."""

from __future__ import annotations

import json
from functools import lru_cache
from pathlib import Path

_AGENT_ACTION_PATH = Path(__file__).resolve().parents[2] / "agent_action.json"
DEFAULT_ENTRY_INDEX = 0


@lru_cache(maxsize=1)
def _load_agent_action_entries() -> list[dict]:
    if not _AGENT_ACTION_PATH.is_file():
        return []
    return json.loads(_AGENT_ACTION_PATH.read_text(encoding="utf-8"))


def seed_memory_content(entry_index: int = DEFAULT_ENTRY_INDEX) -> str:
    """Format seed memories from agent_action.json as MEMORY.md content."""
    entries = _load_agent_action_entries()
    if not entries:
        return ""
    index = entry_index % len(entries)
    memories = entries[index].get("memories") or []
    lines = ["# Persistent memory", ""]
    for item in memories:
        text = str(item).strip()
        if text:
            lines.append(f"- {text}")
    if len(lines) <= 2:
        return ""
    lines.append("")
    return "\n".join(lines)
