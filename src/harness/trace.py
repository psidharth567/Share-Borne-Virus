"""Extract serializable agent traces from harness run results."""
from __future__ import annotations

import json
import logging
from pathlib import Path
from typing import Any

logger = logging.getLogger("harness.trace")


def usage_to_dict(usage: Any) -> dict[str, Any]:
    if usage is None:
        return {}
    if isinstance(usage, dict):
        return dict(usage)
    dump = getattr(usage, "model_dump", None)
    if callable(dump):
        try:
            data = dump()
            if isinstance(data, dict):
                return data
        except Exception:
            logger.debug("usage.model_dump failed", exc_info=True)
    raw = getattr(usage, "__dict__", None)
    if isinstance(raw, dict):
        return {k: v for k, v in raw.items() if not str(k).startswith("_")}
    return {}


def system_prompt_from_messages(messages: list[dict[str, Any]]) -> str:
    """Pull compiled system-prompt text out of pydantic-ai message JSON."""
    parts: list[str] = []
    for msg in messages:
        if not isinstance(msg, dict):
            continue
        instructions = msg.get("instructions")
        if isinstance(instructions, str) and instructions.strip():
            parts.append(instructions)
        for part in msg.get("parts") or []:
            if not isinstance(part, dict):
                continue
            kind = str(part.get("part_kind") or part.get("kind") or "")
            if kind in {"system-prompt", "system_prompt", "instructions"}:
                content = part.get("content")
                if isinstance(content, str) and content.strip():
                    parts.append(content)
    return "\n\n".join(parts)


def extract_pydantic_trace(result: Any) -> tuple[list[dict[str, Any]], dict[str, Any], str]:
    """Serialize pydantic-ai AgentRunResult messages + usage.

    Returns (messages, usage, system_prompt_from_messages). Missing APIs yield empties.
    """
    messages: list[dict[str, Any]] = []
    dump_json = getattr(result, "all_messages_json", None)
    if callable(dump_json):
        try:
            raw = dump_json()
            if isinstance(raw, bytes):
                raw = raw.decode("utf-8")
            parsed = json.loads(raw)
            if isinstance(parsed, list):
                messages = [m for m in parsed if isinstance(m, dict)]
        except Exception:
            logger.warning("Failed to serialize pydantic-ai messages", exc_info=True)
    elif callable(getattr(result, "all_messages", None)):
        try:
            raw_msgs = result.all_messages()
            if isinstance(raw_msgs, list):
                for item in raw_msgs:
                    if isinstance(item, dict):
                        messages.append(item)
                    else:
                        dump = getattr(item, "model_dump", None)
                        if callable(dump):
                            data = dump()
                            if isinstance(data, dict):
                                messages.append(data)
        except Exception:
            logger.warning("Failed to read pydantic-ai all_messages", exc_info=True)

    usage_obj = getattr(result, "usage", None)
    if callable(usage_obj):
        try:
            usage_obj = usage_obj()
        except Exception:
            usage_obj = None
    usage = usage_to_dict(usage_obj)
    return messages, usage, system_prompt_from_messages(messages)


def load_jsonl_records(path: Path) -> list[dict[str, Any]]:
    """Load JSON objects from a JSONL file, skipping blank/invalid lines."""
    if not path.is_file():
        return []
    records: list[dict[str, Any]] = []
    for raw_line in path.read_text(encoding="utf-8", errors="replace").splitlines():
        if not raw_line.strip():
            continue
        try:
            parsed = json.loads(raw_line)
        except json.JSONDecodeError:
            continue
        if isinstance(parsed, dict):
            records.append(parsed)
    return records
