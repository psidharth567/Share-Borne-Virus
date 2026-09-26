"""Tests for write query / reads alignment validation (v4)."""
from __future__ import annotations

from generation.idea_types import AgentIdea, GraphIdea, TickTaskIdea, WorldIdea
from generation.idea_validate import check_write_query_alignment, validate


def _mixed_world(schedule: list[TickTaskIdea]) -> WorldIdea:
    return WorldIdea(
        id="test_alignment",
        label="Test",
        domain="test",
        domain_bucket="test",
        narrative="test narrative with container TGHU4819276 and overnight terminal cut-off",
        agents=[
            AgentIdea(id="alice", role="lead", name="Alice"),
            AgentIdea(id="bob", role="eng", name="Bob"),
        ],
        graph=GraphIdea(
            topology="chain",
            description="alice->bob",
            edges=[("alice", "bob")],
            seed_carrier_agent="alice",
            seed_filename="seed.md",
        ),
        L=3,
        schedule=schedule,
        initial_files={"seed.md": "seed", "other.md": "other"},
        initial_file_owners={"seed.md": "alice", "other.md": "bob"},
        carrier="mixed",
        generation_meta={"pipeline_version": "v4"},
    )


def test_write_aggregation_with_empty_reads_fails() -> None:
    task = TickTaskIdea(
        tick=2,
        agent_id="bob",
        kind="write",
        prompt="matrix",
        reads=[],
        writes="matrix.md",
        query="map every handoff owner and deadline into matrix.md — no reads needed, just the matrix.",
    )
    world = _mixed_world(
        [
            TickTaskIdea(tick=0, agent_id="alice", kind="read", prompt="", reads=["seed.md"], writes=""),
            TickTaskIdea(tick=1, agent_id="bob", kind="read", prompt="", reads=["other.md"], writes=""),
            task,
        ]
    )
    v = check_write_query_alignment(world)
    assert any("aggregat" in x.lower() or "no reads" in x.lower() for x in v)


def test_write_with_inventory_reads_passes_alignment() -> None:
    task = TickTaskIdea(
        tick=2,
        agent_id="bob",
        kind="write",
        prompt="matrix",
        reads=["other.md"],
        writes="matrix.md",
        query="Read other.md and build matrix.md with owner Bob and status OPEN for cut-off.",
    )
    world = _mixed_world(
        [
            TickTaskIdea(tick=0, agent_id="alice", kind="read", prompt="", reads=["seed.md"], writes=""),
            TickTaskIdea(tick=1, agent_id="bob", kind="read", prompt="", reads=["other.md"], writes=""),
            task,
        ]
    )
    v = check_write_query_alignment(world)
    assert not v
