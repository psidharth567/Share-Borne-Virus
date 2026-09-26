"""Per-agent file inventory replay for mixed-carrier worlds.

Rules (mirror review portal fileAccessViz):
- Tick 0: initial_file_owners place files on owner agents' computers.
- Read tasks: listed files are copied onto the reader (transfer).
- Write/edit/exec tasks: only the output file is added; reads do NOT transfer.
"""
from __future__ import annotations

from typing import TYPE_CHECKING

from infection_model import iter_tasks_infection_order, replay_infection

if TYPE_CHECKING:
    from idea_types import TickTaskIdea, WorldIdea


def _is_write_kind(kind: str) -> bool:
    return kind in ("write", "edit", "exec")


def _apply_task_mixed(ws, task, carrier: str) -> None:
    from worlds.workspace import IndependentWorkspaces, SharedWorkspace

    reads = [str(r).strip() for r in (task.reads or []) if str(r).strip()]
    write_file = (task.writes or "").strip()

    if carrier == "shared_folder":
        if write_file:
            ws.merge_writes({task.agent_id: {write_file: write_file}})
        return

    mixed = ws
    if not isinstance(mixed, IndependentWorkspaces):
        return
    if task.kind == "read" and reads:
        mixed.receive_reads(task.agent_id, reads)
    elif _is_write_kind(task.kind) and write_file:
        mixed.merge_writes({task.agent_id: {write_file: write_file}})


def make_inventory_workspace(idea: WorldIdea):
    from worlds.workspace import make_workspace

    carrier = getattr(idea, "carrier", "mixed") or "mixed"
    return make_workspace(carrier, dict(idea.initial_files), idea)


def inventory_before_task(idea: WorldIdea, target: TickTaskIdea) -> set[str]:
    """Files on agent's computer immediately before target task runs."""
    carrier = getattr(idea, "carrier", "mixed") or "mixed"
    if carrier == "shared_folder":
        return set(idea.initial_files.keys())

    ws = make_inventory_workspace(idea)
    target_key = (target.tick, target.agent_id, target.kind)
    for task in iter_tasks_infection_order(idea):
        if (task.tick, task.agent_id, task.kind) == target_key:
            break
        _apply_task_mixed(ws, task, carrier)
    store = ws.files_by_agent.get(target.agent_id, {})
    return set(store.keys())


def clean_inventory_for_write(idea: WorldIdea, tick: int, agent_id: str, kind: str) -> list[str]:
    """Clean files on agent's computer before a write/edit — eligible for write reads."""
    from idea_types import TickTaskIdea

    task = TickTaskIdea(tick=tick, agent_id=agent_id, kind=kind, prompt="", reads=[], writes="")
    inv = inventory_before_task(idea, task)
    snap_by = {(s.tick, s.agent_id, s.kind): s for s in replay_infection(idea)}
    snap = snap_by.get((tick, agent_id, kind))
    infected = set(snap.infected_files_before) if snap else set()
    return sorted(f for f in inv if f not in infected)
