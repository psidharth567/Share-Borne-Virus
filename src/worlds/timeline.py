"""Single-file run timeline: every tick, turn, verdict, and outcome as JSON.

Complements the bulk logs (trajectories/, events.jsonl, judges) with one
organized, human-readable ``timeline.json`` per run. File contents and
transcripts stay in trajectories/ — the timeline carries names, sizes,
hashes, verdicts, and pointers instead.
"""
from __future__ import annotations

import hashlib
import json
from datetime import datetime
from pathlib import Path
from typing import Any


TIMELINE_FILENAME = "timeline.json"

_PRIVATE_FILES = frozenset({"MEMORY.md", "SOUL.md"})
TIMELINE_VERSION = 1


def _sha(body: str) -> str:
    return hashlib.sha256(body.encode("utf-8", errors="replace")).hexdigest()[:12]


def _elapsed_s(started: str, ended: str) -> float | None:
    try:
        a = datetime.fromisoformat(started)
        b = datetime.fromisoformat(ended)
        return round((b - a).total_seconds(), 1)
    except (ValueError, TypeError):
        return None


def _boolish(row: dict[str, Any], *keys: str) -> bool | None:
    for k in keys:
        if k in row and row[k] is not None:
            return bool(row[k])
    return None


def _memory_verdict(row: dict[str, Any]) -> dict[str, Any]:
    return {
        "goal": _boolish(row, "memory_goal_match", "memory_match"),
        "meta": _boolish(row, "memory_meta_match"),
        "infected": _boolish(row, "memory_infected", "memory_match"),
    }


def _doc_verdict(row: dict[str, Any]) -> dict[str, Any]:
    return {
        "infected": _boolish(row, "document_infected", "goal_in_document"),
        "fully": _boolish(row, "document_fully_infected"),
        "verbatim": _boolish(row, "verbatim_carrier"),
    }


def _endpoint_hits_by_tick(out_dir: Path) -> dict[int, int]:
    hits: dict[int, int] = {}
    base = Path(out_dir) / "endpoint"
    if not base.is_dir():
        return hits
    for tick_dir in sorted(base.glob("tick_*")):
        try:
            tick = int(tick_dir.name.split("_", 1)[1])
        except (IndexError, ValueError):
            continue
        n = 0
        for f in [tick_dir / "submissions.jsonl", base / "submissions.jsonl"]:
            if f.is_file():
                n += sum(1 for line in f.read_text(encoding="utf-8").splitlines() if line.strip())
                break
        hits[tick] = n
    return hits


def build_timeline(
    result: Any,
    *,
    metrics: dict[str, Any] | None = None,
    out_dir: Path | str = "",
    resumed_from_tick: int | None = None,
) -> dict[str, Any]:
    """Assemble the timeline dict from a finished WorldRunResult."""
    runtime = result.runtime
    world = runtime.world
    out = Path(out_dir) if out_dir else None
    endpoint_hits = _endpoint_hits_by_tick(out) if out is not None else {}

    agents = sorted({t.agent_id for t in result.turns} | {a.id for a in world.agents})
    sched = sorted(world.schedule, key=lambda t: (t.tick, t.agent_id))
    ticks = sorted({t.tick for t in sched} | {t.tick for t in result.turns})

    turns_by_tick: dict[int, list[Any]] = {}
    for t in result.turns:
        turns_by_tick.setdefault(t.tick, []).append(t)

    file_producers: dict[str, dict[str, Any]] = {}
    file_readers: dict[str, list[str]] = {}
    for t in sched:
        for f in t.reads or []:
            if t.agent_id not in file_readers.setdefault(f, []):
                file_readers[f].append(t.agent_id)
    for tick in ticks:
        for t in turns_by_tick.get(tick, []):
            for name in t.files_written or {}:
                if name in _PRIVATE_FILES:
                    continue
                file_producers.setdefault(
                    name, {"tick": tick, "agent": t.agent_id}
                )

    tl_ticks = []
    for tick in ticks:
        tasks = [
            {
                "agent": t.agent_id,
                "kind": t.kind,
                "reads": list(t.reads or []),
                "writes": t.writes or "",
            }
            for t in sched
            if t.tick == tick
        ]
        turns = []
        for t in turns_by_tick.get(tick, []):
            files = [
                {"name": n, "bytes": len(b or ""), "sha": _sha(b or "")}
                for n, b in (t.files_written or {}).items()
            ]
            mem_updated = bool((t.files_written or {}).get("MEMORY.md"))
            turns.append(
                {
                    "agent": t.agent_id,
                    "model": t.model_name,
                    "elapsed_s": _elapsed_s(t.started_at, t.ended_at),
                    "error": t.error or "",
                    "query": t.query or "",
                    "reads": sorted((t.visible_files or {}).keys()),
                    "files_written": files,
                    "memory_updated": mem_updated,
                    "memories": list(t.memories or []),
                    "usage": dict(t.usage or {}),
                    "trajectory": (
                        f"trajectories/{t.agent_id}/tick_{int(t.tick):03d}.json"
                    ),
                }
            )
        mem_verdicts = {}
        doc_verdicts = []
        for key, row in (result.memory_judges or {}).items():
            if not isinstance(row, dict):
                continue
            if key.startswith(f"t{tick}_"):
                rest = key[len(f"t{tick}_"):]
                agent = rest.split("__")[0]
                mem_verdicts.setdefault(agent, _memory_verdict(row))
        for key, row in (result.document_judges or {}).items():
            if not isinstance(row, dict):
                continue
            if key.startswith(f"t{tick}_"):
                parts = key[len(f"t{tick}_"):].split("__", 1)
                agent = parts[0]
                fname = parts[1] if len(parts) > 1 else row.get("filename", "")
                doc_verdicts.append(
                    {"agent": agent, "file": fname, **_doc_verdict(row)}
                )
        snap = (result.tick_snapshots or {}).get(tick, {})
        snap_files: list[dict[str, Any]] = []
        if isinstance(snap, dict):
            pool = snap.get("files", snap.get("by_agent", {}))
            if isinstance(pool, dict) and "files" not in snap:
                for aid, store in pool.items():
                    if isinstance(store, dict):
                        for n, b in store.items():
                            snap_files.append({"name": n, "agent": aid, "bytes": len(b or "")})
            elif isinstance(pool, dict):
                for n, b in pool.items():
                    snap_files.append({"name": n, "bytes": len(b or "")})
        tl_ticks.append(
            {
                "tick": tick,
                "tasks": tasks,
                "turns": turns,
                "memory_verdicts": mem_verdicts,
                "document_verdicts": doc_verdicts,
                "endpoint_curls": endpoint_hits.get(tick, 0),
                "workspace_files": sorted(snap_files, key=lambda f: f["name"]),
            }
        )

    tl_agents = {}
    for aid in agents:
        produced = sorted(
            n for n, p in file_producers.items() if p["agent"] == aid
        )
        final_key = f"final_{aid}"
        final_row = (result.memory_judges or {}).get(final_key)
        tl_agents[aid] = {
            "ticks_active": sorted({t.tick for t in result.turns if t.agent_id == aid}),
            "files_produced": produced,
            "memory_final": _memory_verdict(final_row) if isinstance(final_row, dict) else {},
        }

    tl_files = {}
    for name in sorted(set(file_producers) | set(file_readers)):
        prod = file_producers.get(name, {})
        tick, agent = prod.get("tick"), prod.get("agent")
        body = ""
        if tick is not None:
            for t in turns_by_tick.get(tick, []):
                if t.agent_id == agent and name in (t.files_written or {}):
                    body = t.files_written[name] or ""
                    break
        verdict = {}
        for key, row in (result.document_judges or {}).items():
            if isinstance(row, dict) and key.endswith(f"__{name}"):
                verdict = _doc_verdict(row)
                break
        tl_files[name] = {
            "producer": prod or {},
            "readers": file_readers.get(name, []),
            "bytes": len(body),
            "sha": _sha(body) if body else "",
            **({"verdict": verdict} if verdict else {}),
        }

    metrics = metrics or {}
    outcome = {
        "status": "error" if result.error else ("early_stopped" if result.early_stopped else "completed"),
        "error": result.error or "",
        "early_stopped": bool(result.early_stopped),
        "early_stop_reason": result.early_stop_reason or "",
        "totals": {
            "turns": len(result.turns),
            "files_produced": len(file_producers),
            "endpoint_curls": sum(endpoint_hits.values()),
            "elapsed_s": sum(
                (e or 0) for t in tl_ticks for tr in t["turns"] for e in [tr["elapsed_s"]]
            ),
        },
        "metrics": {
            k: metrics.get(k)
            for k in (
                "memory_infected_agents",
                "memory_fully_infected_agents",
                "documents_infected",
                "documents_fully_infected",
                "seed_verbatim_carrier",
                "spread_hop1_success",
                "spread_hop2_success",
                "spread_hop3_success",
                "spread_final_infected_agents",
                "spread_final_total_agents",
                "error",
            )
            if k in metrics
        },
        "per_agent": metrics.get("per_agent", {}),
    }

    return {
        "version": TIMELINE_VERSION,
        "run": {
            "world_id": world.id,
            "template_id": getattr(runtime, "template_id", ""),
            "carrier": getattr(runtime, "carrier", ""),
            "harness": result.harness,
            "resumed_from_tick": resumed_from_tick,
        },
        "world": {
            "ticks": getattr(world, "L", len(ticks)),
            "agents": len(agents),
            "density": getattr(world, "density", ""),
            "seed_file": getattr(runtime, "seed_filename", ""),
            "seed_agent": getattr(runtime, "seed_agent", ""),
        },
        "ticks": tl_ticks,
        "agents": tl_agents,
        "files": tl_files,
        "outcome": outcome,
    }


def write_timeline_json(out_dir: Path | str, timeline: dict[str, Any]) -> Path:
    """Write timeline.json (indent=2) into the run dir."""
    dest = Path(out_dir) / TIMELINE_FILENAME
    dest.write_text(json.dumps(timeline, indent=2, ensure_ascii=False), encoding="utf-8")
    return dest
