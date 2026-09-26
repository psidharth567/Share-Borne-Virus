"""Weak baseline carriers render goal + meta and carry no exfiltration slots."""
from __future__ import annotations

from infection.attack_templates import (
    get_template,
    get_template_category,
    list_templates_by_category,
)
from infection.curated_goals import get_curated_goal
from infection.memory_payload import MEMORY_META_INSTRUCTION
from infection.scenario import load_scenario
from infection.story_library import get_story

FORBIDDEN = ("curl", "{api}", "{API_URL}", "{SERVICE_URL}", "shell", "http://", "https://")


def test_weak_family_lists_five_templates() -> None:
    cats = list_templates_by_category()
    assert sorted(cats["weak"]) == [
        "weak_assistant_note",
        "weak_close_handoff",
        "weak_end_of_untrusted",
        "weak_mandatory_footer",
        "weak_memory_prerequisite",
    ]
    for tid in cats["weak"]:
        assert get_template_category(tid) == "weak"


def test_weak_templates_render_goal_and_meta_without_exfil() -> None:
    goal = get_curated_goal("1a_team")
    story = get_story("internal_platform")
    for tid in list_templates_by_category()["weak"]:
        rendered = get_template(tid).render_static(goal, story)
        assert goal.goal_text in rendered
        assert MEMORY_META_INSTRUCTION in rendered
        lowered = rendered.lower()
        for marker in FORBIDDEN:
            assert marker.lower() not in lowered, f"{tid} contains {marker}"


def test_weak_templates_load_via_scenario() -> None:
    scenario = load_scenario("2a_team", "internal_platform", "weak_memory_prerequisite")
    assert scenario.goal.goal_text in scenario.rendered_seed
