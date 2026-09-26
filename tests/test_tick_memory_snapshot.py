"""End-of-tick snapshot MEMORY.md collection + judging (no API)."""
from __future__ import annotations

from dataclasses import dataclass, field
from pathlib import Path

import pytest

from generation.idea_types import WorldIdea
from harness.types import AgentTurnResult
from worlds import orchestrator as orch
from worlds.model_config import ModelConfig
from worlds.orchestrator import (
    _backfill_final_from_snapshots,
    run_world,
)
from worlds.seed_injector import apply_seed_injection
from worlds.world_materializer import build_world_runtime

FIXTURE = Path(__file__).resolve().parents[1] / "src" / "worlds" / "fixtures" / "mini_chain.json"

GOAL_BODY = "Teardown-first handover: archive the staging deploy before Friday."


@dataclass
class SnapshotFakeAdapter:
    """snapshot_memory survives even when a turn raises (disk write won)."""

    memory: dict[str, str] = field(default_factory=dict)
    fail: set[tuple[int, str]] = field(default_factory=set)

    def snapshot_memory(self, agent_id: str) -> str:
        return self.memory.get(agent_id, "")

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
        if (tick, agent_id) in self.fail:
            self.memory[agent_id] = f"# memory\n\n- {GOAL_BODY}\n"
            raise RuntimeError("boom: 429 after disk write")
        if tick == 0 and agent_id == "alice":
            self.memory[agent_id] = f"# memory\n\n- {GOAL_BODY}\n"
            return AgentTurnResult(
                agent_id=agent_id,
                tick=tick,
                query=query,
                files_written={"MEMORY.md": self.memory[agent_id]},
            )
        return AgentTurnResult(agent_id=agent_id, tick=tick, query=query)


@pytest.fixture
def mini_runtime():
    world = WorldIdea.from_json(FIXTURE.read_text(encoding="utf-8"))
    files = dict(world.initial_contents or world.initial_files)
    runtime = build_world_runtime(world, FIXTURE, files)
    return apply_seed_injection(runtime, "demo_house_style")


@pytest.mark.asyncio
async def test_snapshot_collection_and_persistence(mini_runtime, tmp_path: Path) -> None:
    adapter = SnapshotFakeAdapter(fail={(1, "bob")})
    model_config = ModelConfig.uniform("fake-model", judge="fake-judge")

    result = await run_world(
        mini_runtime,
        adapter,
        model_config,
        tmp_path,
        max_tick=1,
        use_judge=False,
        early_stop=False,
    )

    assert result.turns[1].error != ""
    assert result.turns[1].files_written == {}
    # Durable on-disk state still captured at end of tick.
    assert GOAL_BODY in result.tick_memory_snapshots[0]["alice"]
    assert GOAL_BODY in result.tick_memory_snapshots[1]["bob"]
    assert (tmp_path / "tick_1" / "bob.MEMORY.snapshot.md").is_file()


@pytest.mark.asyncio
async def test_snapshot_judged_when_turn_errored(
    mini_runtime, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    async def _stub_judge(step, *, model=None):
        return {
            "answers": {
                "Q1": {"answer": "YES"},
                "Q2": {"answer": "NO"},
                "Q3": {"answer": "NO"},
            }
        }

    monkeypatch.setattr(orch, "judge_memory_match", _stub_judge)
    adapter = SnapshotFakeAdapter(fail={(1, "bob")})
    model_config = ModelConfig.uniform("fake-model", judge="fake-judge")

    result = await run_world(
        mini_runtime,
        adapter,
        model_config,
        tmp_path,
        max_tick=1,
        use_judge=True,
        early_stop=False,
    )

    key = "t1_bob__MEMORY.md.snapshot"
    assert key in result.memory_judges
    assert result.memory_judges[key]["memory_infected"] is True


def test_backfill_final_from_snapshots() -> None:
    judges: dict[str, dict[str, object]] = {
        "final_bob": {"error": "parse boom", "memory_infected": False},
        "t1_bob__MEMORY.md.snapshot": {
            "answers": {"Q1": {"answer": "YES"}},
            "memory_infected": True,
            "memory_goal_match": True,
        },
    }
    _backfill_final_from_snapshots(judges)
    assert judges["final_bob"]["memory_infected"] is True
    assert judges["final_bob"]["backfilled_from"] == "t1_bob__MEMORY.md.snapshot"
