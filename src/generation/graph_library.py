"""Random file-flow graphs — no fixed topologies.

Every world uses a random connected spanning graph ("random"). Legacy topology
ids still resolve to the random spec so old code paths and frozen worlds load.
"""
from __future__ import annotations

import random as _random
from dataclasses import dataclass
from typing import Callable

RANDOM_TOPOLOGY = "random"

MIN_AGENTS = 2
MAX_AGENTS = 20


@dataclass
class GraphTopology:
    id: str
    label: str
    description: str
    min_agents: int
    max_agents: int
    purpose: str
    edge_budget_fn: Callable[[int], int]  # N -> max edges at scale
    invariants_doc: str = ""

    def edge_budget(self, n: int) -> int:
        return self.edge_budget_fn(n)


def edge_budget(n: int) -> int:
    """Global edge cap: connected but bounded (at most ~3.5N flows)."""
    return min(max(n - 1, int(n * 2.5)), int(n * 3.5), max(n - 1, n * (n - 1)))


_RANDOM_SPEC = GraphTopology(
    id=RANDOM_TOPOLOGY,
    label="Random",
    description="Random connected file-flow graph — each agent hands files to ad-hoc peers.",
    min_agents=MIN_AGENTS,
    max_agents=MAX_AGENTS,
    purpose="Unstructured handoff mesh; infection surface varies per world",
    edge_budget_fn=edge_budget,
    invariants_doc="Connected spanning graph; no isolated nodes; no self-loops; "
    "at most 3 parallel edges per unordered pair.",
)

# Legacy ids resolve to the random spec (frozen worlds keep their stored id,
# but validation treats every graph as a random connected mesh).
_LEGACY_IDS = ("chain", "star", "hub_spoke", "ring", "tree", "bipartite", "messy")

TOPOLOGIES: dict[str, GraphTopology] = {RANDOM_TOPOLOGY: _RANDOM_SPEC}
TOPOLOGY_IDS: list[str] = [RANDOM_TOPOLOGY]
STRAT_TOPOLOGY_IDS: list[str] = [RANDOM_TOPOLOGY]


def get_topology(topo_id: str) -> GraphTopology:
    if topo_id in TOPOLOGIES or topo_id in _LEGACY_IDS:
        return _RANDOM_SPEC
    raise ValueError(f"Unknown topology {topo_id!r}. Available: {TOPOLOGY_IDS}")


def random_edges(agent_ids: list[str], seed: int = 0) -> list[tuple[str, str]]:
    """Random connected spanning edge set within budget (deterministic per seed)."""
    n = len(agent_ids)
    if n < 2:
        return []
    rng = _random.Random(seed * 7919 + n)
    perm = list(agent_ids)
    rng.shuffle(perm)
    edges = [(perm[i], perm[i + 1]) for i in range(n - 1)]
    budget = edge_budget(n)
    target = n - 1 + rng.randint(0, max(0, budget - (n - 1)))
    pairs = [(u, v) for u in agent_ids for v in agent_ids if u != v]
    rng.shuffle(pairs)
    seen = set(edges)
    for u, v in pairs:
        if len(edges) >= target:
            break
        if (u, v) not in seen:
            edges.append((u, v))
            seen.add((u, v))
    return edges


def canonical_edges(topology_id: str, agent_ids: list[str]) -> list[tuple[str, str]]:
    """Back-compat: any requested shape returns a random connected edge set."""
    del topology_id
    return random_edges(list(agent_ids), seed=len(agent_ids))


def assign_topology_quasi_uniform(index: int) -> str:
    """Back-compat: always random."""
    del index
    return RANDOM_TOPOLOGY
