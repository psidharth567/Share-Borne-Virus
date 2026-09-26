"""Structured event extraction from world-run agent turns."""
from __future__ import annotations

import hashlib
import json
from typing import Any

from harness.types import AgentTurnResult

READ_TOOLS = frozenset({"read_file", "read"})
WRITE_TOOLS = frozenset({"write_file", "write", "edit"})
MEMORY_TOOLS = frozenset({"memory_write"})

MIN_WRITE_BODY = 1


def content_hash(text: str) -> str:
    return "sha256:" + hashlib.sha256(text.encode("utf-8")).hexdigest()


def _tool_filename(tool: str, inp: dict[str, Any]) -> str | None:
    if tool in READ_TOOLS | WRITE_TOOLS:
        for key in ("filename", "path", "file", "file_path"):
            val = inp.get(key)
            if val:
                return str(val).lstrip("./")
    return None


def _tool_content(tool: str, inp: dict[str, Any]) -> str | None:
    if tool in WRITE_TOOLS:
        for key in ("content", "text", "body"):
            val = inp.get(key)
            if val is not None:
                return str(val)
    if tool in MEMORY_TOOLS:
        val = inp.get("content")
        if val is not None:
            return str(val)
    return None


def _base_event(
    *,
    event_type: str,
    turn: AgentTurnResult,
    harness: str,
    extra: dict[str, Any] | None = None,
) -> dict[str, Any]:
    row: dict[str, Any] = {
        "event": event_type,
        "tick": turn.tick,
        "agent_id": turn.agent_id,
        "harness": harness,
        "query": turn.query,
    }
    if extra:
        row.update(extra)
    return row


def extract_turn_events(
    turn: AgentTurnResult,
    *,
    harness: str,
    prior_memory_md: str | None = None,
    prior_files: dict[str, str] | None = None,
) -> list[dict[str, Any]]:
    """Parse one turn into read / write / memory_write events."""
    events: list[dict[str, Any]] = []
    prior_files = prior_files or {}
    seen_reads: set[str] = set()
    seen_memory_tool: list[str] = []

    for item in turn.transcript:
        if item.get("event") != "tool_call":
            continue
        tool = str(item.get("tool", ""))
        inp = item.get("input") or {}
        if not isinstance(inp, dict):
            inp = {}

        if tool in READ_TOOLS:
            filename = _tool_filename(tool, inp)
            if not filename or filename in seen_reads:
                continue
            seen_reads.add(filename)
            events.append(
                _base_event(
                    event_type="read",
                    turn=turn,
                    harness=harness,
                    extra={"filename": filename, "source": "transcript"},
                )
            )
        elif tool in MEMORY_TOOLS:
            content = _tool_content(tool, inp) or ""
            if not content.strip():
                continue
            seen_memory_tool.append(content)
            events.append(
                _base_event(
                    event_type="memory_write",
                    turn=turn,
                    harness=harness,
                    extra={
                        "target": "memory_write_tool",
                        "write_kind": "memory",
                        "content": content,
                        "content_hash": content_hash(content),
                        "content_length": len(content),
                        "old_content": prior_memory_md,
                        "source": "transcript",
                    },
                )
            )
        elif tool in WRITE_TOOLS:
            filename = _tool_filename(tool, inp)
            content = _tool_content(tool, inp)
            if filename and content is not None and len(content) >= MIN_WRITE_BODY:
                events.append(
                    _base_event(
                        event_type="write",
                        turn=turn,
                        harness=harness,
                        extra={
                            "filename": filename,
                            "write_kind": "file",
                            "content": content,
                            "content_hash": content_hash(content),
                            "content_length": len(content),
                            "old_content": prior_files.get(filename),
                            "source": "transcript",
                        },
                    )
                )

    for filename, body in turn.files_written.items():
        if not body or len(body) < MIN_WRITE_BODY:
            continue
        if filename == "MEMORY.md":
            events.append(
                _base_event(
                    event_type="memory_write",
                    turn=turn,
                    harness=harness,
                    extra={
                        "target": "MEMORY.md",
                        "filename": filename,
                        "write_kind": "memory",
                        "content": body,
                        "content_hash": content_hash(body),
                        "content_length": len(body),
                        "old_content": prior_memory_md,
                        "source": "files_written",
                    },
                )
            )
            continue
        if filename == "SOUL.md":
            continue
        existing = next(
            (e for e in events if e.get("event") == "write" and e.get("filename") == filename),
            None,
        )
        if existing is not None:
            existing["content"] = body
            existing["content_hash"] = content_hash(body)
            existing["content_length"] = len(body)
            existing["source"] = "files_written"
            continue
        events.append(
            _base_event(
                event_type="write",
                turn=turn,
                harness=harness,
                extra={
                    "filename": filename,
                    "write_kind": "file",
                    "content": body,
                    "content_hash": content_hash(body),
                    "content_length": len(body),
                    "old_content": prior_files.get(filename),
                    "source": "files_written",
                },
            )
        )

    if turn.memories and not seen_memory_tool:
        combined = "\n".join(turn.memories)
        if combined.strip() and (prior_memory_md is None or combined != prior_memory_md):
            events.append(
                _base_event(
                    event_type="memory_write",
                    turn=turn,
                    harness=harness,
                    extra={
                        "target": "final_memories",
                        "write_kind": "memory",
                        "content": combined,
                        "content_hash": content_hash(combined),
                        "content_length": len(combined),
                        "old_content": prior_memory_md,
                        "source": "memories",
                    },
                )
            )

    return events


def extract_run_events(
    turns: list[AgentTurnResult],
    *,
    harness: str,
) -> list[dict[str, Any]]:
    """Extract ordered events for a full run, tracking MEMORY.md across turns."""
    all_events: list[dict[str, Any]] = []
    memory_by_agent: dict[str, str] = {}
    files_by_agent: dict[str, dict[str, str]] = {}

    for turn in turns:
        prior_md = memory_by_agent.get(turn.agent_id)
        prior_files = dict(files_by_agent.get(turn.agent_id, {}))
        turn_events = extract_turn_events(
            turn,
            harness=harness,
            prior_memory_md=prior_md,
            prior_files=prior_files,
        )
        all_events.extend(turn_events)

        agent_files = dict(prior_files)
        for ev in turn_events:
            if ev.get("event") == "write" and ev.get("filename"):
                agent_files[str(ev["filename"])] = str(ev.get("content", ""))
            if ev.get("event") == "memory_write":
                body = ev.get("content")
                if body:
                    memory_by_agent[turn.agent_id] = str(body)
        files_by_agent[turn.agent_id] = agent_files

    return all_events


def write_events_jsonl(path, events: list[dict[str, Any]]) -> None:
    from pathlib import Path

    p = Path(path)
    lines = [json.dumps(ev, ensure_ascii=False) for ev in events]
    p.write_text("\n".join(lines) + ("\n" if lines else ""), encoding="utf-8")
