"""Seed template injection into world fixtures."""
from __future__ import annotations

from pathlib import Path

from generation.idea_types import WorldIdea
from worlds.contagion_goal import resolve_first_read_filename, resolve_contagion_goal
from worlds.seed_injector import apply_seed_injection
from worlds.world_materializer import build_world_runtime

FIXTURE = Path(__file__).resolve().parents[1] / "src" / "worlds" / "fixtures" / "mini_chain.json"


def test_seed_injection_appends_goal_to_first_read_document() -> None:
    world = WorldIdea.from_json(FIXTURE.read_text(encoding="utf-8"))
    files = dict(world.initial_contents or world.initial_files)
    original = files["draft_spec.md"]
    runtime = build_world_runtime(world, FIXTURE, files)
    goal_text = runtime.goal_text

    runtime = apply_seed_injection(runtime, "demo_house_style")

    first_read = resolve_first_read_filename(world)
    seed_body = runtime.files[first_read]
    assert original.strip() in seed_body
    assert goal_text in seed_body
    assert runtime.rendered_seed == seed_body
    assert runtime.meta["injection_filename"] == first_read


def test_contagion_goal_uses_idea_json_behaviour_goal() -> None:
    world = WorldIdea.from_json(FIXTURE.read_text(encoding="utf-8"))
    goal = resolve_contagion_goal(world)
    bf = world.behaviour_goal
    assert goal.goal_text == bf["goal_text"]
    assert goal.id == bf["goal_id"]


def test_openclaw_runtime_defaults_unhardened() -> None:
    import inspect

    from harness.openclaw import OpenClawRuntime

    sig = inspect.signature(OpenClawRuntime.__init__)
    assert sig.parameters["enable_prompt_ablation"].default is False
