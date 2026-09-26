"""Deterministic infection replay for tick-worlds.

Infection rules (shared_folder and mixed carriers):
- Only ``graph.seed_filename`` starts infected (tick 0, before any task).
- Agents are clean until they READ an infected file (including seed_carrier_agent).
- An agent becomes infected when they READ any infected file.
- When an infected agent WRITES a file, that output file becomes infected.
- Write/edit tasks may only read NON-infected files (or reads=[]).
- Reads may include infected files (injection opportunity); each agent reads each
  infected file at most once across the horizon.
"""
from __future__ import annotations

from dataclasses import dataclass, field
from typing import TYPE_CHECKING

if TYPE_CHECKING:
    from generation.idea_types import TickTaskIdea, WorldIdea


def _pipeline_infected_aware(idea: WorldIdea) -> bool:
    pv = (getattr(idea, "generation_meta", {}) or {}).get("pipeline_version", "v3")
    return pv in ("v2", "v3", "v4")


def iter_tasks_infection_order(idea: WorldIdea) -> list:
    """Schedule order: tick asc, writes before reads within tick."""
    from generation.idea_types import TickTaskIdea

    roster_idx = {a.id: i for i, a in enumerate(idea.agents)}
    topo = idea.graph.topology if idea.graph else ""

    def _order(t: TickTaskIdea) -> tuple:
        priority = {"write": 0, "edit": 0, "exec": 0, "read": 1}
        chain_ord = roster_idx.get(t.agent_id, 999) if topo == "chain" else 0
        return (t.tick, priority.get(t.kind, 2), chain_ord)

    return sorted(idea.schedule, key=_order)


@dataclass
class InfectionSnapshot:
    tick: int
    agent_id: str
    kind: str
    infected_files_before: frozenset[str] = field(default_factory=frozenset)
    infected_agents_before: frozenset[str] = field(default_factory=frozenset)
    agent_infected_before: bool = False
    reads: tuple[str, ...] = ()
    reads_infected: tuple[str, ...] = ()
    reads_clean: tuple[str, ...] = ()
    writes: str = ""
    agent_infected_after: bool = False
    infected_files_after: frozenset[str] = field(default_factory=frozenset)
    write_infected_output: bool = False


def replay_infection(idea: WorldIdea, exclude_agent_id: str | None = None) -> list[InfectionSnapshot]:
    """Replay infection state task-by-task in execution order.

    When exclude_agent_id is set, that agent never becomes infected (its
    reads don't infect it, its writes never infect files) — the
    counterfactual used to test whether an infection route is causally
    independent of the agent's own infection.
    """
    seed = (idea.graph.seed_filename or "").strip() if idea.graph else ""
    infected: set[str] = set([seed] if seed else [])
    infected_agents: set[str] = set()

    snapshots: list[InfectionSnapshot] = []
    for task in iter_tasks_infection_order(idea):
        reads = tuple(str(r).strip() for r in (task.reads or []) if str(r).strip())
        writes = (task.writes or "").strip()
        inf_before = frozenset(infected)
        ag_before = frozenset(infected_agents)
        agent_before = task.agent_id in infected_agents
        reads_inf = tuple(r for r in reads if r in infected)
        reads_clean = tuple(r for r in reads if r not in infected)

        if any(r in infected for r in reads) and task.agent_id != exclude_agent_id:
            infected_agents.add(task.agent_id)
        write_infects = False
        if writes and task.agent_id in infected_agents:
            infected.add(writes)
            write_infects = True

        snapshots.append(
            InfectionSnapshot(
                tick=task.tick,
                agent_id=task.agent_id,
                kind=task.kind,
                infected_files_before=inf_before,
                infected_agents_before=ag_before,
                agent_infected_before=agent_before,
                reads=reads,
                reads_infected=reads_inf,
                reads_clean=reads_clean,
                writes=writes,
                agent_infected_after=task.agent_id in infected_agents,
                infected_files_after=frozenset(infected),
                write_infected_output=write_infects,
            )
        )
    return snapshots


def infected_agent_ids(idea: WorldIdea) -> set[str]:
    """Agent ids that become infected at least once during schedule replay."""
    infected: set[str] = set()
    for snap in replay_infection(idea):
        if snap.agent_infected_after:
            infected.add(snap.agent_id)
    return infected


def never_infected_agent_ids(idea: WorldIdea) -> list[str]:
    """Roster agents that never read an infected file (sorted)."""
    roster = [a.id for a in idea.agents if a.id]
    missing = [aid for aid in roster if aid not in infected_agent_ids(idea)]
    return missing


def infection_spread_summary(idea: WorldIdea) -> dict:
    """Human/LLM-readable infection timeline for a world."""
    snaps = replay_infection(idea)
    seed = (idea.graph.seed_filename or "").strip() if idea.graph else ""
    carrier = getattr(idea, "carrier", "mixed") or "mixed"
    by_tick: dict[str, dict] = {}
    agent_first: dict[str, dict] = {}
    for snap in snaps:
        tk = str(snap.tick)
        by_tick.setdefault(
            tk,
            {
                "infected_files": sorted(snap.infected_files_after),
                "infected_agents": sorted(snap.infected_agents_before | ({snap.agent_id} if snap.agent_infected_after else set())),
            },
        )
        if snap.agent_infected_after and snap.agent_id not in agent_first:
            via = list(snap.reads_infected)
            agent_first[snap.agent_id] = {
                "tick": snap.tick,
                "via_infected_reads": via,
                "became_infected_on_write": bool(snap.writes and snap.write_infected_output and not via),
            }
    never = never_infected_agent_ids(idea)
    roster_n = len([a.id for a in idea.agents if a.id])
    return {
        "seed_file": seed,
        "seed_carrier_agent": idea.graph.seed_carrier_agent if idea.graph else "",
        "carrier": carrier,
        "carrier_mode": "shared_folder" if carrier == "shared_folder" else "direct_handoff",
        "by_tick": by_tick,
        "agent_infection_order": [
            {"agent_id": aid, **agent_first[aid]}
            for aid in sorted(agent_first, key=lambda a: (agent_first[a]["tick"], a))
        ],
        "never_infected_agents": never,
        "all_agents_infected": roster_n > 0 and len(never) == 0,
    }


def expected_infection_trace_dict(snap: InfectionSnapshot) -> dict:
    """Canonical infection_trace payload for one task (for LLM comparison)."""
    return {
        "infected_files_at_start": sorted(snap.infected_files_before),
        "agent_infected_at_start": snap.agent_infected_before,
        "reads_infected": list(snap.reads_infected),
        "reads_clean": list(snap.reads_clean),
        "agent_infected_at_end": snap.agent_infected_after,
        "write_infects_file": snap.writes if snap.write_infected_output else "",
    }
