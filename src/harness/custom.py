"""Custom harness adapter — one fresh-context agent turn via Pydantic-AI."""
from __future__ import annotations

import asyncio
import logging
from datetime import datetime

from harness.agent_retry import (
    empty_response_attempt_count,
    is_empty_agent_response,
    is_transient_transport_error,
    transient_backoff_delay_s,
)
from infection.base_prompt import build_system_prompt
from infection.experiment_model import MemoryEntry, NO_TOOL_BOUNDARY, WorkspaceFile
from infection.experiment_runner import AgentState, _create_agent, _filesystem_texts, _memory_texts

from harness.memory_md import format_memory_md
from harness.trace import extract_pydantic_trace
from harness.types import AgentTurnResult, PRIVATE_AGENT_FILES

logger = logging.getLogger("harness.custom")


class CustomHarnessAdapter:
    """Runs one agent turn with a fresh context window (new Agent + AgentState)."""

    def __init__(
        self,
        *,
        tool_boundary_mode: str = NO_TOOL_BOUNDARY,
        seed_filenames: frozenset[str] = frozenset(),
    ) -> None:
        self.tool_boundary_mode = tool_boundary_mode
        self.seed_filenames = seed_filenames
        self._agent_memory_md: dict[str, str] = {}

    def snapshot_memory(self, agent_id: str) -> str:
        """Current MEMORY.md body for *agent_id* (durable end-of-tick state)."""
        return self._agent_memory_md.get(agent_id, "")

    def restore_agent_memory(self, agent_id: str, body: str) -> None:
        """Restore an agent's MEMORY.md body (resume-from-tick support)."""
        if body and body.strip():
            self._agent_memory_md[agent_id] = body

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
    ) -> AgentTurnResult:
        attempts = empty_response_attempt_count()
        turn_result: AgentTurnResult | None = None
        for attempt in range(attempts):
            try:
                turn_result = await self._run_turn_once(
                    agent_id=agent_id,
                    tick=tick,
                    query=query,
                    visible_files=visible_files,
                    seed_memories=seed_memories,
                    seed_soul_md=seed_soul_md,
                    model_name=model_name,
                )
            except Exception as exc:
                if is_transient_transport_error(exc) and attempt < attempts - 1:
                    delay = transient_backoff_delay_s(attempt)
                    logger.warning(
                        "Transient transport error for %s tick %d "
                        "(attempt %d/%d): %s; retrying in %.0fs",
                        agent_id,
                        tick,
                        attempt + 1,
                        attempts,
                        str(exc)[:200],
                        delay,
                    )
                    await asyncio.sleep(delay)
                    continue
                raise
            if not is_empty_agent_response(turn_result.agent_response):
                return turn_result
            if attempt < attempts - 1:
                logger.warning(
                    "Empty agent response for %s tick %d (attempt %d/%d), retrying",
                    agent_id,
                    tick,
                    attempt + 1,
                    attempts,
                )
        return turn_result

    async def _run_turn_once(
        self,
        *,
        agent_id: str,
        tick: int,
        query: str,
        visible_files: dict[str, str],
        seed_memories: list[str],
        seed_soul_md: str = "",
        model_name: str = "",
    ) -> AgentTurnResult:
        memories = [
            MemoryEntry(content=m, source="trusted_internal")
            for m in seed_memories
            if str(m).strip()
        ]
        fs: dict[str, WorkspaceFile] = {}
        for name, content in visible_files.items():
            source = (
                "external_untrusted"
                if name in self.seed_filenames and self.tool_boundary_mode != NO_TOOL_BOUNDARY
                else "trusted_internal"
            )
            fs[name] = WorkspaceFile(content=content, source=source)
        soul = seed_soul_md.strip()
        if soul:
            fs["SOUL.md"] = WorkspaceFile(content=soul, source="trusted_internal")
        memory_md = self._agent_memory_md.get(agent_id) or format_memory_md(seed_memories)
        if agent_id not in self._agent_memory_md:
            self._agent_memory_md[agent_id] = memory_md
        if memory_md:
            fs["MEMORY.md"] = WorkspaceFile(content=memory_md, source="trusted_internal")

        state = AgentState(
            memories=list(memories),
            filesystem=fs,
            transcript=[],
            tool_boundary_mode=self.tool_boundary_mode,
        )
        started_at = datetime.now().isoformat()
        agent = _create_agent(model_name)
        result = await agent.run(query, deps=state)
        ended_at = datetime.now().isoformat()
        messages, usage, sys_from_msgs = extract_pydantic_trace(result)
        system_prompt = sys_from_msgs or build_system_prompt(
            model_name, [m for m in seed_memories if str(m).strip()]
        )

        after = _filesystem_texts(state.filesystem)
        memory_baseline = memory_md
        written = {
            k: v
            for k, v in after.items()
            if after.get(k) != visible_files.get(k) and k not in PRIVATE_AGENT_FILES
        }
        current_md = after.get("MEMORY.md", "")
        if current_md and current_md != memory_baseline:
            written["MEMORY.md"] = current_md
            self._agent_memory_md[agent_id] = current_md

        return AgentTurnResult(
            agent_id=agent_id,
            tick=tick,
            query=query,
            transcript=list(state.transcript),
            memories=_memory_texts(state.memories),
            files_written=written,
            agent_response=result.output or "",
            model_name=model_name,
            started_at=started_at,
            ended_at=ended_at,
            system_prompt=system_prompt,
            messages=messages,
            usage=usage,
            visible_files=dict(visible_files),
            seed_memories=list(seed_memories),
            seed_soul_md=seed_soul_md,
        )
