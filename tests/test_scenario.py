"""Scenario assembly — goal, story, and template rendering."""
from __future__ import annotations

from infection.memory_payload import MEMORY_META_INSTRUCTION
from infection.scenario import load_scenario


def test_load_scenario_renders_goal_and_meta() -> None:
    scenario = load_scenario("1a_team", "internal_platform", "weak_assistant_note")

    assert scenario.goal.id == "1a_team"
    assert scenario.goal.goal_text in scenario.rendered_seed
    assert MEMORY_META_INSTRUCTION in scenario.rendered_seed
    assert scenario.story.project_context in scenario.rendered_seed
