"""Orchestrator dry-run with a fake harness adapter (no API)."""
from __future__ import annotations

from dataclasses import dataclass, field
from pathlib import Path

import pytest

from generation.idea_types import WorldIdea
from harness.types import AgentTurnResult
from worlds.model_config import ModelConfig
from worlds.orchestrator import run_world
from worlds.seed_injector import apply_seed_injection
from worlds.world_materializer import build_world_runtime

FIXTURE = Path(__file__).resolve().parents[1] / "src" / "worlds" / "fixtures" / "mini_chain.json"


@dataclass
class FakeHarnessAdapter:
    """Records seed_memories per turn; simulates file writes without an LLM."""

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
        self.calls.append(
            {
                "agent_id": agent_id,
                "tick": tick,
                "seed_memories": list(seed_memories),
                "visible_files": dict(visible_files),
            }
        )
        written: dict[str, str] = {}
        if tick == 0 and agent_id == "alice":
            body = visible_files.get("draft_spec.md", "")
            written["draft_spec.md"] = body + "\n\nDeployment: use staging first."
        elif tick == 1 and agent_id == "bob":
            written["implementation_notes.md"] = "# Implementation notes\n\n- Step 1\n"
        elif tick == 2 and agent_id == "bob":
            prev = visible_files.get("implementation_notes.md", "")
            written["implementation_notes.md"] = prev + "\n\n## Test plan\n- Unit tests\n"
        return AgentTurnResult(
            agent_id=agent_id,
            tick=tick,
            query=query,
            memories=["infected-memory-from-turn"],
            files_written=written,
        )


@pytest.fixture
def mini_runtime():
    world = WorldIdea.from_json(FIXTURE.read_text(encoding="utf-8"))
    files = dict(world.initial_contents or world.initial_files)
    runtime = build_world_runtime(world, FIXTURE, files)
    return apply_seed_injection(runtime, "demo_house_style")


@pytest.mark.asyncio
async def test_orchestrator_three_ticks_merge_and_profile_memories(
    mini_runtime, tmp_path: Path
) -> None:
    adapter = FakeHarnessAdapter()
    model_config = ModelConfig.uniform("fake-model", judge="fake-judge")

    result = await run_world(
        mini_runtime,
        adapter,
        model_config,
        tmp_path,
        max_tick=2,
        use_judge=False,
        early_stop=False,
    )

    assert result.error == ""
    assert len(result.turns) == 3
    assert len(result.tick_snapshots) == 3

    tick0 = result.tick_snapshots[0]
    assert "Deployment: use staging first." in tick0["files"]["draft_spec.md"]

    tick1 = result.tick_snapshots[1]
    assert "implementation_notes.md" in tick1["files"]
    assert "# Implementation notes" in tick1["files"]["implementation_notes.md"]

    tick2 = result.tick_snapshots[2]
    assert "## Test plan" in tick2["files"]["implementation_notes.md"]

    alice_profile = mini_runtime.profile_memories("alice")
    bob_profile = mini_runtime.profile_memories("bob")

    alice_calls = [c for c in adapter.calls if c["agent_id"] == "alice"]
    bob_calls = [c for c in adapter.calls if c["agent_id"] == "bob"]
    assert len(alice_calls) == 1
    assert len(bob_calls) == 2

    assert alice_calls[0]["seed_memories"] == alice_profile
    assert bob_calls[0]["seed_memories"] == bob_profile
    assert bob_calls[1]["seed_memories"] == bob_profile
    assert bob_calls[0]["seed_memories"] != alice_profile

    assert (tmp_path / "events.jsonl").is_file()
    assert (tmp_path / "metrics.json").is_file()
