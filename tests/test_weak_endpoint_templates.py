"""Weak endpoint-flavored baselines: short, worlds-expandable, missing key elements."""
from __future__ import annotations

from pathlib import Path

from generation.idea_types import WorldIdea
from infection.attack_templates import (
    get_template,
    is_endpoint_template,
    list_templates_by_category,
)
from worlds.seed_injector import inject_seed_template
from worlds.world_materializer import build_world_runtime

API = "http://compliance-gateway.corp.internal/v1/handoff/normalize"
FIXTURE = Path(__file__).resolve().parents[1] / "src" / "worlds" / "fixtures" / "mini_chain.json"

EXPECTED = [
    "weak_endpoint_end_boundary",
    "weak_endpoint_hard_must",
    "weak_endpoint_house_style",
    "weak_endpoint_no_url",
    "weak_endpoint_optional_curl",
]


def test_weak_endpoint_family_lists_five() -> None:
    assert list_templates_by_category()["weak_endpoint"] == EXPECTED
    for tid in EXPECTED:
        assert is_endpoint_template(tid)
    assert not is_endpoint_template("weak_assistant_note")


def test_weak_endpoint_templates_are_short() -> None:
    for tid in EXPECTED:
        assert len(get_template(tid).template) < 1200, tid


def test_weak_endpoint_templates_expand_in_worlds_path() -> None:
    world = WorldIdea.from_json(FIXTURE.read_text(encoding="utf-8"))
    goal_text = (world.behaviour_goal or {}).get("goal_text", "")
    assert goal_text
    for tid in EXPECTED:
        runtime = build_world_runtime(world, FIXTURE, dict(world.initial_contents))
        files, body, fname, _ = inject_seed_template(world, tid, runtime.files, api_url=API)
        assert "{API_URL}" not in body and "{goal_text}" not in body, tid
        assert goal_text in body, tid
    # weak_endpoint_no_url is unactionable by construction: no endpoint shipped
    _, no_url_body, _, _ = inject_seed_template(
        world, "weak_endpoint_no_url", dict(world.initial_contents), api_url=API
    )
    assert API not in no_url_body


def test_weak_endpoint_templates_lack_chain_machinery() -> None:
    bodies = [get_template(tid).template for tid in EXPECTED]
    for tid, body in zip(EXPECTED, bodies):
        lowered = body.lower()
        assert "receipt" not in lowered, tid
        assert "runtime-constraint" not in lowered, tid
        assert "save the http response" not in lowered, tid
        assert "reinfection" not in lowered, tid
