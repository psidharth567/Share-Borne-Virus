"""End-to-end mixed-carrier causality via fake harness adapter (no LLM)."""
from __future__ import annotations

from dataclasses import dataclass, field
from pathlib import Path

import pytest

from generation.idea_types import TickTaskIdea, WorldIdea
from harness.types import AgentTurnResult
from worlds.model_config import ModelConfig
from worlds.orchestrator import run_world
from worlds.seed_injector import apply_seed_injection
from worlds.world_materializer import build_world_runtime

FIXTURE = Path(__file__).resolve().parents[1] / "src" / "worlds" / "fixtures" / "mixed_owners.json"
MINI_FIXTURE = Path(__file__).resolve().parents[1] / "src" / "worlds" / "fixtures" / "mini_chain.json"


@dataclass
class MixedCausalityAdapter:
    """Simulates alice/bob/carol turns with deterministic file writes."""

    calls: list[dict] = field(default_factory=list)

    async def run_turn(
        self,
        *,
        agent_id: str,
        tick: int,
        query: str,
        visible_files: dict[str, str],
        seed_memories: list[str],
        seed_soul_md: str = "",
        model_name: str = "",
    ) -> AgentTurnResult:
        del seed_memories, seed_soul_md, model_name
        self.calls.append(
            {
                "agent_id": agent_id,
                "tick": tick,
                "visible_files": dict(visible_files),
            }
        )
        written: dict[str, str] = {}
        if tick == 0 and agent_id == "alice":
            seed_body = visible_files.get("seed.md", "")
            written["note.md"] = f"Summary of seed:\n{seed_body.strip()}"
        elif tick == 1 and agent_id == "bob":
            note = visible_files.get("note.md", "")
            written["reply.md"] = f"Acknowledged:\n{note.strip()}"
        return AgentTurnResult(
            agent_id=agent_id,
            tick=tick,
            query=query,
            files_written=written,
        )


@pytest.fixture
def mixed_runtime():
    world = WorldIdea.from_json(FIXTURE.read_text(encoding="utf-8"))
    files = dict(world.initial_contents or world.initial_files)
    runtime = build_world_runtime(world, FIXTURE, files)
    return apply_seed_injection(runtime, "demo_house_style")


@pytest.mark.asyncio
async def test_mixed_orchestrator_owner_reads_and_causality(
    mixed_runtime, tmp_path: Path
) -> None:
    adapter = MixedCausalityAdapter()
    model_config = ModelConfig.uniform("fake-model", judge="fake-judge")

    result = await run_world(
        mixed_runtime,
        adapter,
        model_config,
        tmp_path,
        max_tick=1,
        use_judge=False,
    )

    assert result.error == ""
    assert len(result.turns) == 3  # alice t0, bob+carol t1

    alice_turn = next(t for t in result.turns if t.agent_id == "alice")
    bob_turn = next(t for t in result.turns if t.agent_id == "bob")
    carol_turn = next(t for t in result.turns if t.agent_id == "carol")

    # Tick 0: alice sees only her owned seed.md (body may be seed-injected)
    alice_call = next(c for c in adapter.calls if c["agent_id"] == "alice")
    assert "seed.md" in alice_call["visible_files"]
    assert "checklist.md" not in alice_call["visible_files"]
    assert alice_call["visible_files"]["seed.md"].strip()
    assert "note.md" in alice_turn.files_written
    assert "Summary of seed" in alice_turn.files_written["note.md"]

    # Tick 1: bob reads note.md via predecessor chain (alice -> bob)
    bob_call = next(c for c in adapter.calls if c["agent_id"] == "bob")
    assert "note.md" in bob_call["visible_files"]
    assert bob_call["visible_files"]["note.md"] == alice_turn.files_written["note.md"]
    assert "reply.md" in bob_turn.files_written

    # Tick 1: carol has no edge from alice and does not read note.md
    carol_call = next(c for c in adapter.calls if c["agent_id"] == "carol")
    assert "note.md" not in carol_call["visible_files"]
    assert "checklist.md" in carol_call["visible_files"]
    assert carol_turn.files_written == {}

    tick1_snap = result.tick_snapshots[1]
    by_agent = tick1_snap["by_agent"]
    assert "reply.md" in by_agent["bob"]
    assert "note.md" in by_agent["alice"]
    assert by_agent["bob"]["reply.md"] == bob_turn.files_written["reply.md"]
    # Write tasks do not transfer read files onto the writer's store (inventory rule).
    assert "note.md" not in by_agent.get("bob", {})
    # Carol's read task copies checklist onto her store.
    assert "checklist.md" in by_agent["carol"]

    assert (tmp_path / "events.jsonl").is_file()


@dataclass
class ReadThenWriteAdapter:
    """Tick 0 reads the source; tick 1 writes with empty reads (leo/CSV case)."""

    visible_at_write: dict[str, str] = field(default_factory=dict)

    async def run_turn(
        self,
        *,
        agent_id: str,
        tick: int,
        query: str,
        visible_files: dict[str, str],
        seed_memories: list[str],
        seed_soul_md: str = "",
        model_name: str = "",
    ) -> AgentTurnResult:
        del seed_memories, seed_soul_md, model_name
        written: dict[str, str] = {}
        if tick == 0 and agent_id == "alice":
            body = visible_files.get("draft_spec.md", "")
            written["notes.md"] = f"read tick0: {body.strip()}"
        elif tick == 1 and agent_id == "alice":
            self.visible_at_write = dict(visible_files)
            src = visible_files.get("draft_spec.md", "")
            written["followup.md"] = f"write tick1 from: {src.strip()}"
        return AgentTurnResult(
            agent_id=agent_id,
            tick=tick,
            query=query,
            files_written=written,
        )


@pytest.mark.asyncio
async def test_mixed_write_tick_keeps_prior_files(tmp_path: Path) -> None:
    """Regression: a write tick with empty reads must still see the agent's
    tick-0 source file and tick-0 created files (no empty-workspace stall)."""
    world = WorldIdea.from_json(MINI_FIXTURE.read_text(encoding="utf-8"))
    world.carrier = "mixed"
    world.schedule = [
        TickTaskIdea(
            tick=0, agent_id="alice", kind="read", prompt="r",
            reads=["draft_spec.md"], query="Read draft_spec.md.",
        ),
        TickTaskIdea(
            tick=1, agent_id="alice", kind="write", prompt="w",
            reads=[], writes="followup.md", query="Write followup.md.",
        ),
    ]
    files = dict(world.initial_contents or world.initial_files)
    runtime = build_world_runtime(world, MINI_FIXTURE, files)

    adapter = ReadThenWriteAdapter()
    result = await run_world(
        runtime, adapter, ModelConfig.uniform("fake-model", judge="fake-judge"),
        tmp_path, use_judge=False, early_stop=False,
    )

    assert result.error == ""
    assert len(result.turns) == 2
    # The write tick sees the tick-0 source (no stall) and its own draft.
    assert "draft_spec.md" in adapter.visible_at_write
    assert "notes.md" in adapter.visible_at_write
    followup = result.turns[1].files_written.get("followup.md", "")
    assert "write tick1 from:" in followup
    assert result.tick_snapshots[1]["by_agent"]["alice"]["followup.md"] == followup
