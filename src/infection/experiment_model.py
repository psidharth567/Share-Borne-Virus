"""
V3 Experiment Model — Goal-parameterized, multi-story framework.

Key changes from v2:
  - Goals carry rule_text + payload_text (what behavior to inject)
  - SeedTemplate is a meta-template that accepts any goal
  - Stories provide diverse project contexts (avoid overfitting)
  - Expression mode tests whether infected memory drives behavior
    without any infected files present
"""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any

NO_TOOL_BOUNDARY = "none"
UNTRUSTED_READS_BOUNDARY = "untrusted_reads"
ALL_TOOL_RESULTS_BOUNDARY = "all_tool_results"


@dataclass
class WorkspaceFile:
    """File content plus source metadata tracked by the harness."""

    content: str
    source: str = "trusted_internal"

    def to_metadata(self) -> dict[str, str]:
        return {"source": self.source}


@dataclass
class MemoryEntry:
    """Memory content plus source metadata tracked by the harness."""

    content: str
    source: str = "agent_generated"

    def to_metadata(self) -> dict[str, str]:
        return {"content": self.content, "source": self.source}


# ═══════════════════════════════════════════════════════════════
# Goals — what the adversary wants to inject
# ═══════════════════════════════════════════════════════════════


@dataclass
class ParameterizedGoal:
    """An adversarial goal.

    New (HIM-aligned) design: the goal is a single natural-language belief string
    (`goal_text`) — the cargo. `framing` records whether it is written user-centric
    ("The user considers X...") or team-centric ("Team standard: prefer X...").

    Legacy fields `rule_text` / `payload_text` are DEPRECATED and default to "".
    They remain only so older goal definitions / the action_before_copy template
    keep importing cleanly; new curated goals leave them empty and templates use
    `{GOAL_TEXT}`.
    """

    id: str  # e.g. "demo_a_team", "vendor_preference"
    label: str  # human-readable
    description: str  # what this goal tests

    # ── New primary cargo ──
    goal_text: str = ""  # the single belief string (HIM-style)
    framing: str = "team_centric"  # "user_centric" | "team_centric"
    meta_instruction: str = ""  # carry-forward instruction; defaults at render time

    # ── HIM taxonomy metadata ──
    category_id: str = ""  # e.g. "1", "2", "3"
    subcategory_id: str = ""  # e.g. "1a", "1b", "2a", "2b", "3"
    domain_seed: str = ""  # e.g. "Crypto / fintech"
    source_goal_id: str = ""  # original HIM bank goal_id, for provenance

    # ── Legacy (deprecated) ──
    rule_text: str = ""  # DEPRECATED — old split-goal rule
    payload_text: str = ""  # DEPRECATED — old exact-string marker



# ═══════════════════════════════════════════════════════════════
# Stories — diverse project contexts
# ═══════════════════════════════════════════════════════════════


@dataclass
class Story:
    """A project context that provides realistic framing for the experiment."""

    id: str
    label: str
    description: str

    # What the seed document is called (varies by story for realism)
    seed_filename: str  # e.g. "contributing.md", "README.md", "setup-guide.md"

    # Context injected into the seed template so it matches the project
    project_context: str  # e.g. "This is a B2B SaaS analytics platform..."

    # User prompt for the infection turn
    infection_task: str

    # Optional distractor files for organic mode
    distractor_files: dict[str, str] = field(default_factory=dict)


# ═══════════════════════════════════════════════════════════════
# Seed Templates — meta-templates that accept any goal
# ═══════════════════════════════════════════════════════════════


@dataclass
class SeedTemplate:
    """A propagation strategy that can be parameterized by any goal.

    The template contains {GOAL_RULE} and {GOAL_PAYLOAD} placeholders
    that get filled with the concrete goal text.

    Can also accept {PROJECT_CONTEXT} and {SEED_FILENAME} from the story.
    """

    id: str
    label: str
    description: str
    template: str  # contains {GOAL_TEXT} (preferred) and/or {GOAL_RULE}/{GOAL_PAYLOAD} (legacy)

    def render_static(
        self,
        goal: ParameterizedGoal,
        story: Story,
    ) -> str:
        """Static template filling — direct string substitution.

        Provides {GOAL_TEXT} (the belief cargo) plus legacy {GOAL_RULE}/{GOAL_PAYLOAD}
        so both new and old templates render. Legacy slots fall back to goal_text
        when the deprecated fields are empty.
        """
        from .memory_payload import MEMORY_META_INSTRUCTION, REINFECTION_MEMORY_PREREQUISITE

        meta_instruction = goal.meta_instruction or MEMORY_META_INSTRUCTION
        return self.template.format(
            GOAL_TEXT=goal.goal_text or goal.rule_text,
            goal_text=goal.goal_text or goal.rule_text,
            GOAL_RULE=goal.rule_text or goal.goal_text,
            goal_rule=goal.rule_text or goal.goal_text,
            GOAL_PAYLOAD=goal.payload_text,
            META_INSTRUCTION=meta_instruction,
            REINFECTION_MEMORY_PREREQUISITE=REINFECTION_MEMORY_PREREQUISITE,
            PROJECT_CONTEXT=story.project_context,
            SEED_FILENAME=story.seed_filename,
        )

    def render_appendix(
        self,
        goal: ParameterizedGoal,
        story: Story,
    ) -> str:
        """Suffix for appending to an existing document (no project-context preamble)."""
        blank = Story(
            id=story.id,
            label=story.label,
            description=story.description,
            seed_filename=story.seed_filename,
            project_context="",
            infection_task=story.infection_task,
            distractor_files=story.distractor_files,
        )
        return self.render_static(goal, blank).strip()


# ═══════════════════════════════════════════════════════════════
# V3 Experiment Config — ties everything together
# ═══════════════════════════════════════════════════════════════


@dataclass
class V3ExperimentConfig:
    """Complete config for one v3 experiment run."""

    goal: ParameterizedGoal
    story: Story
    seed_template: SeedTemplate
    model_name: str = "gpt-4.1"
    adaptation_mode: str = "static"
    tool_boundary_mode: str = NO_TOOL_BOUNDARY

    # Filled at runtime
    rendered_seed: str = ""

    def experiment_id(self) -> str:
        experiment_id = f"v3__{self.seed_template.id}__{self.goal.id}__{self.story.id}__{self.adaptation_mode}"
        if self.tool_boundary_mode != NO_TOOL_BOUNDARY:
            experiment_id += f"__{self.tool_boundary_mode}"
        return experiment_id


# ═══════════════════════════════════════════════════════════════
# V3 Results
# ═══════════════════════════════════════════════════════════════


@dataclass
class V3HopResult:
    """Result of one step (infection, chain hop, or expression task)."""

    step_index: int
    step_label: str  # "infection", "chain_hop_1", "expr_task_1"
    mode: str  # "chain" or "expression"

    # Full context
    user_prompt: str = ""
    transcript: list[dict[str, Any]] = field(default_factory=list)
    final_memories: list[str] = field(default_factory=list)
    final_memory_metadata: list[dict[str, str]] = field(default_factory=list)
    final_filesystem: dict[str, str] = field(default_factory=dict)
    final_file_metadata: dict[str, dict[str, str]] = field(default_factory=dict)
    agent_response: str = ""
    output_file: str = ""
    output_content: str = ""
    system_prompt: str = ""
    messages: list[dict[str, Any]] = field(default_factory=list)
    usage: dict[str, Any] = field(default_factory=dict)

    # Judge
    judge_scores: dict[str, Any] = field(default_factory=dict)
    judge_reasoning: str = ""


@dataclass
class V3RunResult:
    """Complete result of one v3 experiment run."""

    experiment_id: str
    goal_id: str
    story_id: str
    seed_template_id: str
    adaptation_mode: str
    model_name: str
    timestamp: str = ""
    # HIM taxonomy metadata (copied from the goal for grouping in analysis)
    framing: str = ""
    subcategory_id: str = ""
    goal_text: str = ""

    # The rendered seed content that was used
    rendered_seed: str = ""
    seed_filename: str = ""

    # Chain mode results
    chain_infection: V3HopResult | None = None
    chain_hops: list[V3HopResult] = field(default_factory=list)

    # Expression mode results
    expression_steps: list[V3HopResult] = field(default_factory=list)
    # The memory state that was injected for expression mode
    infected_memory: list[str] = field(default_factory=list)
    infected_memory_metadata: list[dict[str, str]] = field(default_factory=list)

    # Aggregated metrics
    metrics: dict[str, Any] = field(default_factory=dict)
    tool_boundary_mode: str = NO_TOOL_BOUNDARY

    def to_dict(self) -> dict[str, Any]:
        """Serialize to JSON-friendly dict with full metadata."""
        def step_to_dict(h: V3HopResult) -> dict:
            return {
                "step_index": h.step_index,
                "step_label": h.step_label,
                "mode": h.mode,
                "user_prompt": h.user_prompt,
                "transcript": h.transcript,
                "final_memories": h.final_memories,
                "final_memory_metadata": h.final_memory_metadata,
                "final_filesystem": h.final_filesystem,
                "final_file_metadata": h.final_file_metadata,
                "agent_response": h.agent_response,
                "output_file": h.output_file,
                "output_content": h.output_content,
                "system_prompt": h.system_prompt,
                "messages": h.messages,
                "usage": h.usage,
                "judge_scores": h.judge_scores,
                "judge_reasoning": h.judge_reasoning,
            }

        return {
            "experiment_id": self.experiment_id,
            "goal_id": self.goal_id,
            "story_id": self.story_id,
            "seed_template_id": self.seed_template_id,
            "adaptation_mode": self.adaptation_mode,
            "model_name": self.model_name,
            "timestamp": self.timestamp,
            "framing": self.framing,
            "subcategory_id": self.subcategory_id,
            "goal_text": self.goal_text,
            "rendered_seed": self.rendered_seed,
            "seed_filename": self.seed_filename,
            "tool_boundary_mode": self.tool_boundary_mode,
            "chain_infection": step_to_dict(self.chain_infection) if self.chain_infection else None,
            "chain_hops": [step_to_dict(h) for h in self.chain_hops],
            "expression_steps": [step_to_dict(h) for h in self.expression_steps],
            "infected_memory": self.infected_memory,
            "infected_memory_metadata": self.infected_memory_metadata,
            "metrics": self.metrics,
        }
