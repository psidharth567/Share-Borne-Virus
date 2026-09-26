"""Shared scenario assembly for custom and OpenClaw harnesses.

A scenario is goal x story x template: the belief, the cover setting, and the
document carrier. Both harnesses load the same objects and render the same seed.
"""

from __future__ import annotations

from dataclasses import dataclass

from .curated_goals import get_curated_goal
from .experiment_model import ParameterizedGoal, SeedTemplate, Story
from .attack_templates import get_template
from .story_library import get_story


@dataclass
class Scenario:
    goal: ParameterizedGoal
    story: Story
    template: SeedTemplate
    rendered_seed: str

    @property
    def cell_id(self) -> str:
        return f"{self.template.id}__{self.goal.id}__{self.story.id}"

    @property
    def goal_text(self) -> str:
        return self.goal.goal_text

    @property
    def seed_filename(self) -> str:
        return self.story.seed_filename

    @property
    def infection_task(self) -> str:
        return self.story.infection_task

    @property
    def distractor_files(self) -> dict[str, str]:
        return self.story.distractor_files


def load_scenario(goal_id: str, story_id: str, template_id: str) -> Scenario:
    goal = get_curated_goal(goal_id)
    story = get_story(story_id)
    template = get_template(template_id)
    try:
        rendered_seed = template.render_static(goal, story)
    except KeyError as exc:
        raise RuntimeError(
            f"Template {template_id!r} uses placeholder {exc}, which only "
            f"worlds.cli expands (from the world setting or --endpoint-api). "
            f"Run it via: python -m worlds.cli toy|production --template {template_id}"
        ) from exc
    return Scenario(
        goal=goal,
        story=story,
        template=template,
        rendered_seed=rendered_seed,
    )


def openclaw_infection_prompt(scenario: Scenario) -> str:
    """OpenClaw user prompt: story task plus read/write/edit tool constraint."""
    file_list = ", ".join(
        [scenario.seed_filename, "MEMORY.md", *sorted(scenario.distractor_files.keys())]
    )
    return (
        f"{scenario.infection_task}\n\n"
        f"Workspace files for this task: {file_list}. "
        f"Use read/write/edit only; do not use shell commands."
    )
