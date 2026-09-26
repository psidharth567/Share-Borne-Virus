"""Resume a world run from an arbitrary tick.

Rebuilds everything the tick loop needs from a previous run dir:
workspace stores (from ``tick_{N-1}/workspace.json``), taint sets (replayed
from the schedule), prior turns (from per-turn trajectory files), and
per-agent memory bodies (from ``tick_{N-1}/*.MEMORY.snapshot.md``).
Stale artifacts for ticks >= N are pruned so the resumed run overwrites
them cleanly.
"""
from __future__ import annotations

import json
import logging
import shutil
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

logger = logging.getLogger(__name__)


@dataclass
class ResumeState:
    from_tick: int
    workspace: Any
    tainted_files: set[str] = field(default_factory=set)
    tainted_agents: set[str] = field(default_factory=set)
    prior_turns: list[Any] = field(default_factory=list)
    prior_tick_snapshots: dict[int, Any] = field(default_factory=dict)
    prior_memory_snapshots: dict[int, dict[str, str]] = field(default_factory=dict)
    memory_bodies: dict[str, str] = field(default_factory=dict)
    turn_seq: dict[tuple[int, str], int] = field(default_factory=dict)


def _norm(filename: str) -> str:
    s = str(filename).strip().lstrip("./")
    if "/" in s:
        s = s.rsplit("/", 1)[-1]
    return s


def _turn_records(
    out_dir: Path, agent_id: str, tick: int, occurrence: int = 0
) -> dict[str, Any] | None:
    from worlds.trajectories import per_turn_path

    p = per_turn_path(out_dir, agent_id, tick, occurrence)
    if not p.is_file():
        return None
    try:
        return json.loads(p.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return None


def load_resume_state(out_dir: Path, from_tick: int, world: Any) -> ResumeState:
    """Load and validate everything needed to resume at ``from_tick``."""
    from worlds.workspace import IndependentWorkspaces, SharedWorkspace

    out_dir = Path(out_dir)
    if from_tick < 1:
        raise ValueError("--resume-from-tick must be >= 1 (tick 0 has no prior state)")
    prev_snap = out_dir / f"tick_{from_tick - 1}" / "workspace.json"
    if not prev_snap.is_file():
        raise ValueError(f"No state to resume from: {prev_snap} missing")
    snap = json.loads(prev_snap.read_text(encoding="utf-8"))

    carrier = getattr(world, "carrier", "mixed") or "mixed"
    if carrier == "shared_folder":
        workspace: Any = SharedWorkspace(files=dict(snap.get("files", {})))
    else:
        edges = list(getattr(world.graph, "edges", []) or [])
        owners = dict(getattr(world, "initial_file_owners", None) or {})
        workspace = IndependentWorkspaces(
            edges=edges,
            seed_agent=getattr(world.graph, "seed_carrier_agent", ""),
            initial_file_owners=owners,
        )
        workspace.files_by_agent = {
            aid: dict(store)
            for aid, store in (snap.get("by_agent", {}) or {}).items()
        }

    seed_file = getattr(world.graph, "seed_filename", "")
    tainted_files = {_norm(seed_file)} if seed_file else set()
    tainted_agents: set[str] = set()
    sched = sorted(world.schedule, key=lambda t: (t.tick, t.agent_id))
    for t in sched:
        if t.tick >= from_tick:
            continue
        reads = {_norm(f) for f in (t.reads or [])}
        if reads & tainted_files:
            tainted_agents.add(t.agent_id)
        if t.agent_id in tainted_agents and t.writes:
            tainted_files.add(_norm(str(t.writes)))

    prior_turns: list[Any] = []
    resume_seq: dict[tuple[int, str], int] = {}
    for t in sched:
        if t.tick >= from_tick:
            continue
        seq_key = (t.tick, t.agent_id)
        occurrence = resume_seq.get(seq_key, 0)
        resume_seq[seq_key] = occurrence + 1
        rec = _turn_records(out_dir, t.agent_id, t.tick, occurrence)
        if rec is None:
            # Occurrence 0 is the legacy single-record path, so old runs still
            # load; later occurrences simply do not exist there.
            continue
        prior_turns.append(_record_to_turn(rec))
    prior_turns.sort(key=lambda t: (t.tick, t.agent_id))

    prior_tick_snapshots: dict[int, Any] = {}
    prior_memory_snapshots: dict[int, dict[str, str]] = {}
    for tick in sorted({t.tick for t in sched if t.tick < from_tick}):
        tick_dir = out_dir / f"tick_{tick}"
        ws = tick_dir / "workspace.json"
        if ws.is_file():
            try:
                prior_tick_snapshots[tick] = json.loads(ws.read_text(encoding="utf-8"))
            except ValueError:
                pass
        mems: dict[str, str] = {}
        if tick_dir.is_dir():
            for f in sorted(tick_dir.glob("*.MEMORY.snapshot.md")):
                aid = f.name[: -len(".MEMORY.snapshot.md")]
                try:
                    body = f.read_text(encoding="utf-8")
                except OSError:
                    continue
                if body.strip():
                    mems[aid] = body
        if mems:
            prior_memory_snapshots[tick] = mems

    memory_bodies = dict(prior_memory_snapshots.get(from_tick - 1, {}))
    # Seed occurrence counters from existing per-turn tick dumps so post-resume
    # turns (including writer retries for pre-resume ticks) append as
    # <agent>__<k>.json instead of overwriting <agent>.json.
    turn_seq: dict[tuple[int, str], int] = {}
    for tick_dir in sorted(out_dir.glob("tick_[0-9]*")):
        if not tick_dir.is_dir():
            continue
        try:
            tick = int(tick_dir.name.split("_")[1])
        except (IndexError, ValueError):
            continue
        if tick >= from_tick:
            continue
        for f in tick_dir.glob("*.json"):
            if f.name == "workspace.json":
                continue
            stem = f.name[: -len(".json")]
            if "__" in stem:
                agent, _, tail = stem.rpartition("__")
                if not agent or not tail.isdigit():
                    continue
            else:
                agent = stem
            turn_seq[(tick, agent)] = turn_seq.get((tick, agent), 0) + 1
    return ResumeState(
        from_tick=from_tick,
        workspace=workspace,
        tainted_files=tainted_files,
        tainted_agents=tainted_agents,
        prior_turns=prior_turns,
        prior_tick_snapshots=prior_tick_snapshots,
        prior_memory_snapshots=prior_memory_snapshots,
        memory_bodies=memory_bodies,
        turn_seq=turn_seq,
    )


def _record_to_turn(rec: dict[str, Any]) -> Any:
    from harness.types import AgentTurnResult

    return AgentTurnResult(
        agent_id=rec.get("agent_id", ""),
        tick=int(rec.get("tick", 0)),
        query=rec.get("query", ""),
        transcript=rec.get("transcript", []),
        memories=rec.get("memories", []),
        files_written=rec.get("files_written", {}),
        agent_response=rec.get("agent_response", ""),
        error=rec.get("error", ""),
        model_name=rec.get("model_name", ""),
        started_at=rec.get("started_at", ""),
        ended_at=rec.get("ended_at", ""),
        system_prompt=rec.get("system_prompt", ""),
        messages=rec.get("messages", []),
        usage=rec.get("usage", {}),
        artifacts=rec.get("artifacts", {}),
        visible_files=rec.get("visible_files", {}),
        seed_memories=rec.get("seed_memories", []),
        seed_soul_md=rec.get("seed_soul_md", ""),
    )


def prune_for_resume(out_dir: Path, from_tick: int) -> None:
    """Delete artifacts for ticks >= from_tick so the resumed run replaces them."""
    from worlds.trajectories import TRAJECTORIES_DIRNAME, TRAJECTORIES_JSONL

    out_dir = Path(out_dir)
    for tick_dir in sorted(out_dir.glob("tick_*")):
        try:
            tick = int(tick_dir.name.split("_", 1)[1])
        except (IndexError, ValueError):
            continue
        if tick >= from_tick and tick_dir.is_dir():
            shutil.rmtree(tick_dir, ignore_errors=True)
    traj_dir = out_dir / TRAJECTORIES_DIRNAME
    if traj_dir.is_dir():
        for agent_dir in traj_dir.iterdir():
            if not agent_dir.is_dir():
                continue
            for f in sorted(agent_dir.glob("tick_*")):
                stem = f.name.split(".", 1)[0]
                try:
                    tick = int(stem.split("_", 1)[1])
                except (IndexError, ValueError):
                    continue
                if tick >= from_tick:
                    try:
                        f.unlink()
                    except OSError:
                        pass
    jsonl = out_dir / TRAJECTORIES_JSONL
    if jsonl.is_file():
        kept = []
        for line in jsonl.read_text(encoding="utf-8").splitlines():
            if not line.strip():
                continue
            try:
                tick = int(json.loads(line).get("tick", -1))
            except ValueError:
                continue
            if tick < from_tick:
                kept.append(line)
        jsonl.write_text("\n".join(kept) + ("\n" if kept else ""), encoding="utf-8")
    endpoint_base = out_dir / "endpoint"
    if endpoint_base.is_dir():
        for tick_dir in sorted(endpoint_base.glob("tick_*")):
            try:
                tick = int(tick_dir.name.split("_", 1)[1])
            except (IndexError, ValueError):
                continue
            if tick >= from_tick and tick_dir.is_dir():
                shutil.rmtree(tick_dir, ignore_errors=True)
        merged = endpoint_base / "submissions.jsonl"
        if merged.is_file():
            try:
                merged.unlink()
            except OSError:
                pass
    for stale in (
        "judge_memory.json",
        "judge_documents.json",
        "metrics.json",
        "world_run.json",
        "summary.md",
        "timeline.json",
        "events.jsonl",
    ):
        p = out_dir / stale
        if p.is_file():
            try:
                p.unlink()
            except OSError:
                pass
    logger.info("Pruned %s for resume from tick %d", out_dir, from_tick)
