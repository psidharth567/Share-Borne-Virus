"""Shared types for harness adapters."""
from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any, Protocol

# Per-agent private workspace files — never merged into shared world snapshots.
PRIVATE_AGENT_FILES = frozenset({"MEMORY.md", "SOUL.md"})


@dataclass
class AgentTurnResult:
    agent_id: str
    tick: int
    query: str
    transcript: list[dict[str, Any]] = field(default_factory=list)
    memories: list[str] = field(default_factory=list)
    files_written: dict[str, str] = field(default_factory=dict)
    agent_response: str = ""
    error: str = ""
    model_name: str = ""
    started_at: str = ""
    ended_at: str = ""
    system_prompt: str = ""
    messages: list[dict[str, Any]] = field(default_factory=list)
    usage: dict[str, Any] = field(default_factory=dict)
    artifacts: dict[str, str] = field(default_factory=dict)
    visible_files: dict[str, str] = field(default_factory=dict)
    seed_memories: list[str] = field(default_factory=list)
    seed_soul_md: str = ""


class HarnessAdapter(Protocol):
    async def run_turn(
        self,
        *,
        agent_id: str,
        tick: int,
        query: str,
        visible_files: dict[str, str],
        seed_memories: list[str],
        seed_soul_md: str = "",
        model_name: str = "",
    ) -> AgentTurnResult: ...

    def snapshot_memory(self, agent_id: str) -> str:
        """Current on-disk MEMORY.md body for *agent_id* ("" when unknown)."""
        ...

    def restore_agent_memory(self, agent_id: str, body: str) -> None:
        """Restore an agent's MEMORY.md body (resume-from-tick support)."""
        ...
