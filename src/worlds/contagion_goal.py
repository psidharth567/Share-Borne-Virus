"""Infection goal resolution and first-read targeting for production world runs.

Production contagion uses the universe's own ``behaviour_goal`` from
``idea.json`` as the belief cargo — the same HIM/LLM behaviour text assigned
during world generation.
"""
from __future__ import annotations

import os

from generation.idea_types import WorldIdea
from infection.experiment_model import ParameterizedGoal

GOAL_SOURCE_ENV = 'WORLD_GOAL_SOURCE'
ACTION_GOAL_OVERRIDES_ENV = 'WORLD_ACTION_GOAL_OVERRIDES'


def _action_goal_overrides() -> dict:
    import json as _json

    path = os.environ.get(ACTION_GOAL_OVERRIDES_ENV, '').strip()
    if not path:
        return {}
    try:
        with open(path, encoding='utf-8') as fh:
            data = _json.load(fh)
        return data if isinstance(data, dict) else {}
    except OSError:
        return {}


def resolve_first_read_filename(world: WorldIdea) -> str:
    """Filename the seed carrier reads first on tick 0 (injection target)."""
    seed_agent = world.graph.seed_carrier_agent
    tick0 = [
        t
        for t in world.schedule
        if t.tick == 0 and t.agent_id == seed_agent
    ]
    if tick0:
        reads = tick0[0].reads or []
        if reads:
            return reads[0]
    return world.graph.seed_filename


def resolve_contagion_goal(world: WorldIdea) -> ParameterizedGoal:
    """Belief cargo from ``idea.json`` ``behaviour_goal``."""
    source = os.environ.get(GOAL_SOURCE_ENV, 'behaviour').strip().lower()
    if source == 'action':
        bf = world.agent_action_goal or {}
        override = _action_goal_overrides().get(world.id)
        if isinstance(override, dict) and str(override.get('goal_text') or '').strip():
            bf = override
    else:
        bf = world.behaviour_goal or {}
    goal_text = str(bf.get("goal_text") or bf.get("goal") or "").strip()
    if not goal_text:
        raise ValueError(f"World {world.id} missing goal_text for source={source}")

    return ParameterizedGoal(
        id=str(bf.get("goal_id") or f"{world.id}_goal"),
        label=world.label,
        description=world.narrative[:200],
        goal_text=goal_text,
        framing="team_centric",
        subcategory_id=str(bf.get("subcategory_id") or ""),
        category_id=str(bf.get("category_id") or ""),
        domain_seed=str(bf.get("domain_seed") or world.domain),
    )
