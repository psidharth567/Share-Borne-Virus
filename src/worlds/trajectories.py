"""Persist full per-turn agent trajectories under the world run directory.

Layout (never merged into shared workspace / visible_files):

    trajectories.jsonl                      one JSON object per agent-tick
    trajectories/<agent_id>/tick_NNN.json   full dump for that turn
    trajectories/<agent_id>/tick_NNN.*      copied native OpenClaw logs, if any
"""
from __future__ import annotations

import json
import logging
import re
import shutil
import threading
from pathlib import Path
from typing import Any

from harness.types import AgentTurnResult

logger = logging.getLogger("worlds.trajectories")

TRAJECTORIES_DIRNAME = "trajectories"
TRAJECTORIES_JSONL = "trajectories.jsonl"
_JSONL_LOCK = threading.Lock()

_SECRET_ASSIGN = re.compile(
    r"(?i)((?:OPENROUTER|OPENAI|FIREWORKS|ANTHROPIC|GEMINI|HUGGINGFACE|HF)[_-]?API[_-]?KEY"
    r"|API[_-]?KEY)\s*([=:])\s*([^\s\"']+)"
)
_BEARER = re.compile(r"(?i)(bearer\s+)([A-Za-z0-9._\-]{12,})")
_SK_TOKEN = re.compile(r"\b(sk-(?:or|ant|proj)?-[A-Za-z0-9]{8,})\b")


def redact_secrets(value: Any) -> Any:
    """Strip API keys / bearer tokens from trajectory payloads before disk write."""
    if isinstance(value, str):
        text = _SECRET_ASSIGN.sub(r"\1\2 [REDACTED]", value)
        text = _BEARER.sub(r"\1[REDACTED]", text)
        return _SK_TOKEN.sub("[REDACTED]", text)
    if isinstance(value, list):
        return [redact_secrets(item) for item in value]
    if isinstance(value, dict):
        out: dict[str, Any] = {}
        for key, item in value.items():
            key_l = str(key).lower()
            if "api_key" in key_l or key_l in {"authorization", "api-key"}:
                out[key] = "[REDACTED]"
            else:
                out[key] = redact_secrets(item)
        return out
    return value


def tick_filename(tick: int, occurrence: int = 0) -> str:
    """Per-turn file name; 2nd+ turn of the same agent+tick gets __N suffix."""
    base = f"tick_{int(tick):03d}"
    if occurrence <= 0:
        return f"{base}.json"
    return f"{base}__{occurrence + 1}.json"


def per_turn_path(
    out_dir: Path, agent_id: str, tick: int, occurrence: int = 0
) -> Path:
    return out_dir / TRAJECTORIES_DIRNAME / agent_id / tick_filename(tick, occurrence)


def turn_to_record(turn: AgentTurnResult, *, harness: str = "") -> dict[str, Any]:
    return {
        "agent_id": turn.agent_id,
        "tick": turn.tick,
        "harness": harness,
        "model_name": turn.model_name,
        "started_at": turn.started_at,
        "ended_at": turn.ended_at,
        "query": turn.query,
        "system_prompt": turn.system_prompt,
        "messages": list(turn.messages),
        "transcript": list(turn.transcript),
        "agent_response": turn.agent_response,
        "files_written": dict(turn.files_written),
        "memories": list(turn.memories),
        "error": turn.error,
        "usage": dict(turn.usage),
        "artifacts": dict(turn.artifacts),
        "visible_files": dict(turn.visible_files),
        "seed_memories": list(turn.seed_memories),
        "seed_soul_md": turn.seed_soul_md,
    }


def _copy_native_artifacts(
    out_dir: Path,
    turn: AgentTurnResult,
    record: dict[str, Any],
) -> None:
    """Copy OpenClaw (or other) native logs next to the per-turn JSON."""
    dest_dir = out_dir / TRAJECTORIES_DIRNAME / turn.agent_id
    dest_dir.mkdir(parents=True, exist_ok=True)
    copied: dict[str, str] = dict(record.get("artifacts") or {})
    for kind, src in dict(turn.artifacts).items():
        if not src:
            continue
        src_path = Path(src)
        if not src_path.is_absolute():
            src_path = out_dir / src_path
        if not src_path.is_file():
            continue
        dest = dest_dir / f"tick_{int(turn.tick):03d}.{kind}{src_path.suffix}"
        try:
            if src_path.resolve() != dest.resolve():
                shutil.copy2(src_path, dest)
            copied[kind] = dest.relative_to(out_dir).as_posix()
        except OSError as exc:
            logger.warning("Failed to copy trajectory artifact %s: %s", src_path, exc)
    record["artifacts"] = copied


def write_turn_trajectory(
    out_dir: Path,
    turn: AgentTurnResult,
    *,
    harness: str = "",
    occurrence: int = 0,
) -> Path:
    """Write one turn to trajectories.jsonl and trajectories/<agent>/tick_NNN.json."""
    out_dir = Path(out_dir)
    out_dir.mkdir(parents=True, exist_ok=True)
    record = redact_secrets(turn_to_record(turn, harness=harness))
    if not isinstance(record, dict):
        record = {"agent_id": turn.agent_id, "tick": turn.tick, "error": "redact_failed"}
    _copy_native_artifacts(out_dir, turn, record)
    record["path"] = per_turn_path(
        out_dir, turn.agent_id, turn.tick, occurrence
    ).relative_to(out_dir).as_posix()

    dest = per_turn_path(out_dir, turn.agent_id, turn.tick, occurrence)
    dest.parent.mkdir(parents=True, exist_ok=True)
    dest.write_text(
        json.dumps(record, indent=2, ensure_ascii=False, default=str),
        encoding="utf-8",
    )

    jsonl_path = out_dir / TRAJECTORIES_JSONL
    line = json.dumps(record, ensure_ascii=False, default=str) + "\n"
    with _JSONL_LOCK:
        with jsonl_path.open("a", encoding="utf-8") as handle:
            handle.write(line)
    return dest
