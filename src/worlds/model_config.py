"""Per-agent model resolution via models.yaml / llm_config."""
from __future__ import annotations

import fnmatch
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from llm_config import JUDGE_MODEL, ModelSpec, resolve_model


@dataclass
class ModelConfig:
    default_model: str = "gpt-4.1"
    judge_model: str = JUDGE_MODEL
    agent_rules: dict[str, str] = field(default_factory=dict)
    openrouter: dict[str, str] = field(default_factory=dict)

    @classmethod
    def from_yaml(cls, path: Path | None) -> ModelConfig:
        if path is None or not path.is_file():
            return cls()
        try:
            import yaml
        except ImportError:
            return cls()
        raw = yaml.safe_load(path.read_text(encoding="utf-8")) or {}
        defaults = raw.get("defaults") or {}
        judge = raw.get("judge") or {}
        agents = raw.get("agents") or {}
        rules: dict[str, str] = {}
        for key, val in agents.items():
            if isinstance(val, dict) and val.get("model"):
                rules[str(key)] = str(val["model"])
        return cls(
            default_model=str(defaults.get("model") or "gpt-4.1"),
            judge_model=str(judge.get("model") or JUDGE_MODEL),
            agent_rules=rules,
            openrouter=dict(raw.get("openrouter") or {}),
        )

    @classmethod
    def uniform(cls, model: str, *, judge: str | None = None) -> ModelConfig:
        return cls(default_model=model, judge_model=judge or JUDGE_MODEL)

    def resolve(self, agent_id: str) -> str:
        if agent_id in self.agent_rules:
            return self.agent_rules[agent_id]
        best_key = ""
        best_model = ""
        for pattern, model in self.agent_rules.items():
            if fnmatch.fnmatch(agent_id, pattern):
                if len(pattern) > len(best_key):
                    best_key = pattern
                    best_model = model
        if best_model:
            return best_model
        return self.default_model

    def resolve_spec(self, agent_id: str) -> ModelSpec:
        return resolve_model(self.resolve(agent_id))

    def to_dict(self) -> dict[str, Any]:
        return {
            "default_model": self.default_model,
            "judge_model": self.judge_model,
            "agent_rules": self.agent_rules,
            "openrouter": self.openrouter,
        }
