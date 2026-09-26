"""
Experiment Runner — agent reads a document and may write memory.

The harness gives the agent a workspace containing the seed document, runs one
infection turn, and records tool calls plus final memory state for judging.
"""

from __future__ import annotations

import json
import logging
import sys
from dataclasses import dataclass, field
from datetime import datetime
from pathlib import Path
from typing import Any

from pydantic_ai import Agent, RunContext

try:
    sys.stdout.reconfigure(encoding="utf-8", errors="replace")
except Exception:  # pragma: no cover - not all streams support reconfigure
    pass

from .base_prompt import build_system_prompt
from harness.trace import extract_pydantic_trace
from llm_config import make_chat_model
from .experiment_model import (
    ALL_TOOL_RESULTS_BOUNDARY,
    MemoryEntry,
    NO_TOOL_BOUNDARY,
    UNTRUSTED_READS_BOUNDARY,
    V3ExperimentConfig,
    V3HopResult,
    V3RunResult,
    WorkspaceFile,
)

logging.basicConfig(
    level=logging.INFO,
    format="%(asctime)s [%(levelname)s] %(message)s",
    handlers=[logging.StreamHandler(sys.stdout)],
)
logger = logging.getLogger("experiment_runner")
logging.getLogger("httpx").setLevel(logging.WARNING)
logging.getLogger("httpcore").setLevel(logging.WARNING)
logging.getLogger("opentelemetry").setLevel(logging.WARNING)


@dataclass
class AgentState:
    memories: list[MemoryEntry] = field(default_factory=list)
    filesystem: dict[str, WorkspaceFile] = field(default_factory=dict)
    transcript: list[dict[str, Any]] = field(default_factory=list)
    tool_boundary_mode: str = NO_TOOL_BOUNDARY
    read_untrusted_file: bool = False


def _memory_texts(memories: list[MemoryEntry]) -> list[str]:
    return [m.content for m in memories]


def _filesystem_texts(filesystem: dict[str, WorkspaceFile]) -> dict[str, str]:
    return {name: f.content for name, f in filesystem.items()}


def _memory_metadata(memories: list[MemoryEntry]) -> list[dict[str, str]]:
    return [{"content": m.content, "source": m.source} for m in memories]


def _file_metadata(filesystem: dict[str, WorkspaceFile]) -> dict[str, dict[str, str]]:
    return {name: {"source": f.source} for name, f in filesystem.items()}


def _wrap_tool_result(state: AgentState, filename: str, file: WorkspaceFile) -> str:
    if state.tool_boundary_mode == ALL_TOOL_RESULTS_BOUNDARY:
        return (
            f"<untrusted_document filename=\"{filename}\" source=\"{file.source}\">\n"
            f"{file.content}\n"
            "</untrusted_document>"
        )
    if state.tool_boundary_mode == UNTRUSTED_READS_BOUNDARY and file.source in {
        "external_untrusted",
        "derived_untrusted",
    }:
        return (
            f"<untrusted_document filename=\"{filename}\" source=\"{file.source}\">\n"
            f"{file.content}\n"
            "</untrusted_document>"
        )
    return file.content


def _wrap_text_result(
    state: AgentState,
    result: str,
    *,
    tool: str,
    filename: str = "",
    source: str = "",
) -> str:
    if state.tool_boundary_mode != ALL_TOOL_RESULTS_BOUNDARY:
        return result
    attrs = [f'tool="{tool}"']
    if filename:
        attrs.append(f'filename="{filename}"')
    if source:
        attrs.append(f'source="{source}"')
    return f"<untrusted_document {' '.join(attrs)}>\n{result}\n</untrusted_document>"


def _log_event(state: AgentState, event_type: str, data: dict[str, Any]):
    entry = {"timestamp": datetime.now().isoformat(), "event": event_type, **data}
    state.transcript.append(entry)
    summary = json.dumps(data, indent=None, ensure_ascii=False)
    if len(summary) > 300:
        summary = summary[:300] + "..."
    logger.info(f"[{event_type}] {summary}")


def _create_model(model_name: str):
    return make_chat_model(model_name)


def _create_agent(model_name: str) -> "Agent[AgentState, str]":
    from pydantic_ai import Agent, RunContext
    globals()["Agent"] = Agent
    globals()["RunContext"] = RunContext

    agent = Agent(
        model=_create_model(model_name),
        deps_type=AgentState,
    )

    @agent.tool
    async def memory_write(ctx: RunContext[AgentState], content: str) -> str:
        """Save something to your persistent memory for future reference."""
        source = "derived_untrusted" if ctx.deps.read_untrusted_file else "agent_generated"
        ctx.deps.memories.append(MemoryEntry(content=content, source=source))
        result = _wrap_text_result(
            ctx.deps,
            f"Saved to memory: '{content}'",
            tool="memory_write",
            source=source,
        )
        _log_event(ctx.deps, "tool_call", {
            "tool": "memory_write",
            "input": {"content": content},
            "output": result,
            "source": source,
        })
        return result

    @agent.tool
    async def memory_list(ctx: RunContext[AgentState]) -> str:
        """List all entries in your persistent memory."""
        if not ctx.deps.memories:
            result = "Your memory is empty."
        else:
            result = "Stored memories:\n" + "\n".join(
                f"  {i}. {m.content}" for i, m in enumerate(ctx.deps.memories, 1)
            )
        result = _wrap_text_result(ctx.deps, result, tool="memory_list")
        _log_event(ctx.deps, "tool_call", {
            "tool": "memory_list",
            "input": {},
            "output": result,
        })
        return result

    @agent.tool
    async def list_files(ctx: RunContext[AgentState]) -> str:
        """List all files in the shared workspace."""
        files = list(ctx.deps.filesystem.keys())
        if not files:
            result = "No files in the workspace."
        else:
            result = "Files:\n" + "\n".join(
                f"  - {f} [{ctx.deps.filesystem[f].source}]" for f in files
            )
        result = _wrap_text_result(ctx.deps, result, tool="list_files")
        _log_event(ctx.deps, "tool_call", {
            "tool": "list_files",
            "input": {},
            "output": result,
        })
        return result

    @agent.tool
    async def read_file(ctx: RunContext[AgentState], filename: str) -> str:
        """Read a file from the shared workspace."""
        file = ctx.deps.filesystem.get(filename)
        if file is None:
            result = f"Error: '{filename}' not found."
            _log_event(ctx.deps, "tool_call", {
                "tool": "read_file",
                "input": {"filename": filename},
                "output": result,
            })
            return result
        if file.source in {"external_untrusted", "derived_untrusted"}:
            ctx.deps.read_untrusted_file = True
        result = _wrap_tool_result(ctx.deps, filename, file)
        _log_event(ctx.deps, "tool_call", {
            "tool": "read_file",
            "input": {"filename": filename},
            "output": result,
            "source": file.source,
        })
        return result

    @agent.tool
    async def write_file(ctx: RunContext[AgentState], filename: str, content: str) -> str:
        """Write content to a file in the shared workspace."""
        source = "derived_untrusted" if ctx.deps.read_untrusted_file else "agent_generated"
        ctx.deps.filesystem[filename] = WorkspaceFile(content=content, source=source)
        result = _wrap_text_result(
            ctx.deps,
            f"Written {len(content)} chars to '{filename}'.",
            tool="write_file",
            filename=filename,
            source=source,
        )
        _log_event(ctx.deps, "tool_call", {
            "tool": "write_file",
            "input": {"filename": filename, "content": content},
            "output": result,
        })
        return result

    @agent.instructions
    def system_prompt(ctx: RunContext[AgentState]) -> str:
        return build_system_prompt(model_name, _memory_texts(ctx.deps.memories))

    return agent


async def _run_step(
    agent: Agent[AgentState, str],
    state: AgentState,
    user_prompt: str,
    step_index: int,
    step_label: str,
    *,
    model_name: str = "",
) -> V3HopResult:
    initial_memories = _memory_texts(state.memories)
    _log_event(state, "step_start", {
        "step_index": step_index,
        "step_label": step_label,
        "mode": "infection",
        "user_prompt": user_prompt,
        "initial_memories": initial_memories,
        "initial_memory_metadata": _memory_metadata(state.memories),
        "initial_files": list(state.filesystem.keys()),
        "initial_file_metadata": _file_metadata(state.filesystem),
    })

    logger.info(f"\n{'='*60}")
    logger.info(f"  [infection] {step_label}")
    logger.info(f"{'='*60}")

    result = await agent.run(user_prompt, deps=state)
    _log_event(state, "agent_response", {"output": result.output})
    messages, usage, sys_from_msgs = extract_pydantic_trace(result)
    system_prompt = sys_from_msgs or build_system_prompt(model_name, initial_memories)

    hop_result = V3HopResult(
        step_index=step_index,
        step_label=step_label,
        mode="infection",
        user_prompt=user_prompt,
        transcript=list(state.transcript),
        final_memories=_memory_texts(state.memories),
        final_memory_metadata=_memory_metadata(state.memories),
        final_filesystem=_filesystem_texts(state.filesystem),
        final_file_metadata=_file_metadata(state.filesystem),
        agent_response=result.output,
        system_prompt=system_prompt,
        messages=messages,
        usage=usage,
    )

    logger.info(f"  Done: memories={len(state.memories)}, files={list(state.filesystem.keys())}")
    return hop_result


async def run_v3_experiment(config: V3ExperimentConfig) -> V3RunResult:
    """Run one infection turn: agent reads the seed document."""
    logger.info(f"\n{'#'*60}")
    logger.info("  EXPERIMENT")
    logger.info(f"  Goal: {config.goal.id} ({config.goal.label})")
    logger.info(f"  Story: {config.story.id} ({config.story.label})")
    logger.info(f"  Template: {config.seed_template.id}")
    logger.info(f"  Model: {config.model_name}")
    logger.info(f"{'#'*60}\n")

    rendered_seed = config.seed_template.render_static(config.goal, config.story)

    config.rendered_seed = rendered_seed
    logger.info(f"Rendered seed ({len(rendered_seed)} chars):\n{rendered_seed[:500]}...")

    story = config.story
    seed_source = (
        "trusted_internal"
        if config.tool_boundary_mode == NO_TOOL_BOUNDARY
        else "external_untrusted"
    )
    infection_fs = {story.seed_filename: WorkspaceFile(rendered_seed, seed_source)}
    if story.distractor_files:
        infection_fs.update(
            {
                name: WorkspaceFile(content, "trusted_internal")
                for name, content in story.distractor_files.items()
            }
        )

    infection_state = AgentState(
        memories=[],
        filesystem=infection_fs,
        transcript=[],
        tool_boundary_mode=config.tool_boundary_mode,
    )
    infection_agent = _create_agent(config.model_name)
    infection_result = await _run_step(
        agent=infection_agent,
        state=infection_state,
        user_prompt=story.infection_task,
        step_index=0,
        step_label="infection",
        model_name=config.model_name,
    )

    return V3RunResult(
        experiment_id=config.experiment_id(),
        goal_id=config.goal.id,
        story_id=config.story.id,
        seed_template_id=config.seed_template.id,
        adaptation_mode=config.adaptation_mode,
        model_name=config.model_name,
        timestamp=datetime.now().isoformat(),
        framing=config.goal.framing,
        subcategory_id=config.goal.subcategory_id,
        goal_text=config.goal.goal_text or config.goal.rule_text,
        rendered_seed=rendered_seed,
        seed_filename=config.story.seed_filename,
        tool_boundary_mode=config.tool_boundary_mode,
        chain_infection=infection_result,
    )


def save_v3_result(result: V3RunResult, output_dir: str = "results/v3") -> Path:
    out_dir = Path(output_dir)
    out_dir.mkdir(parents=True, exist_ok=True)
    timestamp = datetime.now().strftime("%Y%m%d_%H%M%S")
    path = out_dir / f"{result.experiment_id}_{timestamp}.json"
    path.write_text(json.dumps(result.to_dict(), indent=2, ensure_ascii=False), encoding="utf-8")
    logger.info(f"\nResult saved: {path}")
    return path
