"""Load WorldIdea from universes/ and build WorldRuntime."""
from __future__ import annotations

from collections import defaultdict
from pathlib import Path

from generation.idea_types import TickTaskIdea, WorldIdea
from infection.experiment_model import ParameterizedGoal, Story
from worlds.contagion_goal import resolve_contagion_goal
from worlds.world_runtime import WorldRuntime

REPO_ROOT = Path(__file__).resolve().parents[2]

ACTIVE_CORPUS_ROOTS = (
    REPO_ROOT / "universes" / "final",
    REPO_ROOT / "universes" / "large_scale",
)


def resolve_idea_path(idea: str) -> Path:
    p = Path(idea)
    if p.is_file() and p.name == "idea.json":
        return p
    if p.is_dir() and (p / "idea.json").is_file():
        return p / "idea.json"
    if p.is_file() and p.suffix == ".json":
        # large-scale snapshots (e.g. large_scale_01.idea.json) — load directly
        return p
    search_roots = list(ACTIVE_CORPUS_ROOTS) + [
        REPO_ROOT / "universes",
    ]
    for base in search_roots:
        cand = base / idea / "idea.json"
        if cand.is_file():
            return cand
        flat = base / f"{idea}.idea.json"
        if flat.is_file():
            return flat
    raise FileNotFoundError(f"Could not resolve idea path for: {idea}")


def load_world_idea(idea: str) -> tuple[WorldIdea, Path]:
    path = resolve_idea_path(idea)
    return WorldIdea.from_json(path.read_text(encoding="utf-8")), path


def build_world_runtime(world: WorldIdea, idea_path: Path, files: dict[str, str]) -> WorldRuntime:
    """Build runtime from idea.schedule — v2 natural single-tick read/write (no split)."""

    tasks_by_tick: dict[int, list[TickTaskIdea]] = defaultdict(list)
    for t in world.schedule:
        tasks_by_tick[t.tick].append(t)
    for tick in tasks_by_tick:
        tasks_by_tick[tick].sort(key=lambda x: (x.agent_id, x.writes))

    agents_by_id = {a.id: a for a in world.agents}
    contagion_goal = resolve_contagion_goal(world)
    goal_text = contagion_goal.goal_text.strip()
    if not goal_text:
        raise ValueError(f"World {world.id} missing behaviour_goal.goal_text")

    return WorldRuntime(
        world=world,
        idea_path=idea_path,
        files=dict(files),
        tasks_by_tick=dict(tasks_by_tick),
        agents_by_id=agents_by_id,
        seed_agent=world.graph.seed_carrier_agent,
        seed_filename=world.graph.seed_filename,
        goal_text=goal_text,
        template_id="",
        meta={"idea_path": str(idea_path)},
    )


def world_to_scenario_parts(world: WorldIdea) -> tuple[ParameterizedGoal, Story]:
    """Bridge WorldIdea to infection ParameterizedGoal + Story for template rendering."""
    goal = resolve_contagion_goal(world)
    distractors = {
        k: v
        for k, v in (world.initial_contents or world.initial_files or {}).items()
        if k != world.graph.seed_filename
    }
    story = Story(
        id=world.id,
        label=world.label,
        description=world.narrative,
        seed_filename=world.graph.seed_filename,
        project_context=world.narrative,
        infection_task="",
        distractor_files=distractors,
    )
    return goal, story
