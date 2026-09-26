"""Production runtime types for multi-agent world execution."""
from __future__ import annotations

from dataclasses import dataclass, field
from pathlib import Path

from generation.idea_types import AgentIdea, TickTaskIdea, WorldIdea


@dataclass
class WorldRuntime:
    world: WorldIdea
    idea_path: Path
    files: dict[str, str]
    tasks_by_tick: dict[int, list[TickTaskIdea]]
    agents_by_id: dict[str, AgentIdea]
    seed_agent: str
    seed_filename: str
    goal_text: str
    template_id: str
    rendered_seed: str = ""
    meta: dict = field(default_factory=dict)
    seed_agents: list[str] = field(default_factory=list)
    seed_filenames: list[str] = field(default_factory=list)

    @property
    def seed_agent_list(self) -> list[str]:
        """All seed carrier agents (multi-seed) or [seed_agent] (single-seed)."""
        return list(self.seed_agents) if self.seed_agents else [self.seed_agent]

    @property
    def seed_file_list(self) -> list[str]:
        """All injected seed files (multi-seed) or [seed_filename]."""
        return list(self.seed_filenames) if self.seed_filenames else [self.seed_filename]

    @property
    def ticks(self) -> list[int]:
        return sorted(self.tasks_by_tick.keys())

    @property
    def L(self) -> int:
        return self.world.L

    @property
    def carrier(self) -> str:
        return self.world.carrier

    def profile_memories(self, agent_id: str) -> list[str]:
        prof = (self.world.user_profiles or {}).get(agent_id)
        if prof is None:
            return []
        if hasattr(prof, "memories"):
            return list(prof.memories or [])
        if isinstance(prof, dict):
            return list(prof.get("memories") or [])
        return []

    def profile_soul_md(self, agent_id: str) -> str:
        prof = (self.world.user_profiles or {}).get(agent_id)
        if prof is None:
            return ""
        if hasattr(prof, "soul_md"):
            return str(prof.soul_md or "").strip()
        if isinstance(prof, dict):
            return str(prof.get("soul_md") or "").strip()
        return ""
