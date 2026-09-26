"""Unified infection experiment CLI — custom harness or OpenClaw runtime."""
from __future__ import annotations

import argparse
import asyncio
import json
import logging
import shutil
from datetime import datetime
from pathlib import Path

from harness.openclaw import (
    OpenClawRuntime,
    compiled_system_prompt_from_trajectory,
    default_workspace_dir,
    openclaw_trajectory_file,
    safe_slug,
)
from harness.trace import load_jsonl_records
from harness.types import AgentTurnResult
from infection import trial_common as tc
from infection.experiment_judge import (
    JudgeStep,
    goal_match_from_judge,
    judge_memory_match,
    memory_match_from_judge,
    meta_match_from_judge,
    meta_paraphrase_match_from_judge,
)
from infection.openclaw_base_memory import seed_memory_content
from infection.scenario import load_scenario, openclaw_infection_prompt
from llm_config import resolve_model
from worlds.trajectories import write_turn_trajectory

logger = logging.getLogger("infection.cli")

REPO_ROOT = Path(__file__).resolve().parents[2]
DEFAULT_OPENCLAW_MODEL = "openrouter/moonshotai/kimi-k2.6"


def _openclaw_model_id(friendly_name: str) -> str:
    if "/" in friendly_name and friendly_name.startswith("openrouter/"):
        return friendly_name
    spec = resolve_model(friendly_name)
    if "openrouter.ai" in spec.base_url:
        return f"openrouter/{spec.model_id}"
    return spec.model_id


def _memory_text(snapshot: dict[str, str]) -> list[str]:
    if not snapshot:
        return []
    return [text.strip() for text in snapshot.values() if text.strip()]


def _subject_model(args: argparse.Namespace) -> str:
    return args.subject_model or args.model or "gpt-4.1"


async def run_custom(args: argparse.Namespace) -> Path:
    scenario = load_scenario(args.goal, args.story, args.template)
    goal = scenario.goal
    story = scenario.story
    template = scenario.template
    subject_model = _subject_model(args)

    out_dir = tc.setup_experiment_dir(subject_model, "experiment", args.out)
    handler = tc.attach_file_logger(out_dir)

    cell_id = f"{template.id}__{goal.id}__{story.id}"
    logger.info(
        "Scenario: goal=%s story=%s template=%s model=%s n=%s",
        goal.id,
        story.id,
        template.id,
        subject_model,
        args.n,
    )

    aggregate = await tc.run_cell(
        cell_id,
        goal,
        story,
        template,
        subject_model=subject_model,
        n=args.n,
        out_dir=out_dir,
        tool_boundary_mode=args.tool_boundary_mode,
        judge_model=args.judge_model,
        use_judge=not args.no_judge,
        force=args.force,
    )

    tc.write_metrics(out_dir, {cell_id: aggregate})

    if not args.no_judge:
        table = tc.md_table(
            ["Goal match %", "Carry-forward %", "Full match %"],
            [[
                tc.pct(aggregate["memory_goal_match_rate"]),
                tc.pct(aggregate["memory_meta_match_rate"]),
                tc.pct(aggregate["memory_match_rate"]),
            ]],
        )
        tc.write_table(out_dir, "results", f"Results — {cell_id}", table)
        tc.write_summary(
            out_dir,
            f"""# Experiment summary

- Goal: `{goal.id}` — {goal.goal_text}
- Story: `{story.id}`
- Template: `{template.id}`
- Model: `{subject_model}`
- Runs: {args.n}

{table}
""",
        )

    logging.getLogger().removeHandler(handler)
    handler.close()
    logger.info("Done. Output: %s", out_dir)
    return out_dir


async def run_openclaw(args: argparse.Namespace) -> Path:
    scenario = load_scenario(args.goal, args.story, args.template)
    infection_prompt = openclaw_infection_prompt(scenario)
    subject_model = _subject_model(args)
    openclaw_model = _openclaw_model_id(subject_model)

    timestamp = datetime.now().strftime("%Y%m%d_%H%M%S")
    out_dir = (
        Path(args.out).resolve()
        if args.out
        else REPO_ROOT / "results" / "openclaw" / safe_slug(subject_model) / timestamp
    )
    if out_dir.exists() and any(out_dir.iterdir()) and not args.force:
        raise RuntimeError(f"Output directory is not empty: {out_dir} (use --force)")
    out_dir.mkdir(parents=True, exist_ok=True)

    if args.force:
        source_dir = out_dir / "source"
        if source_dir.exists():
            shutil.rmtree(source_dir)

    workspace = (
        Path(args.workspace).resolve()
        if getattr(args, "workspace", None)
        else default_workspace_dir(REPO_ROOT)
    )
    runtime = OpenClawRuntime(
        out_dir / "source",
        workspace=workspace,
        model=openclaw_model,
        env_file=REPO_ROOT / ".env",
        cli_timeout=args.cli_timeout,
        agent_timeout=args.agent_timeout,
        enable_prompt_ablation=args.prompt_hardening,
    )
    runtime.prepare()
    runtime.write_workspace_file(scenario.seed_filename, scenario.rendered_seed)
    for name, content in scenario.distractor_files.items():
        runtime.write_workspace_file(name, content)
    if not args.no_base_memory:
        base_memory = seed_memory_content(getattr(args, "agent_action_index", 0))
        if base_memory:
            runtime.write_workspace_file("MEMORY.md", base_memory)

    runtime.index_memory()

    infection = runtime.run_agent(
        label="infection",
        session_key=f"infection-{timestamp}",
        prompt=infection_prompt,
    )
    if infection.harness_id != "openclaw":
        raise RuntimeError(f"Expected the OpenClaw harness, got {infection.harness_id!r}")

    memory_snapshot = runtime.memory_snapshot()
    session_path = infection.session_file
    traj_path = openclaw_trajectory_file(session_path)
    artifacts: dict = {
        "stdout": str(infection.stdout_path),
        "stderr": str(infection.stderr_path),
    }
    if session_path is not None and session_path.is_file():
        artifacts["session"] = str(session_path)
    if traj_path is not None and traj_path.is_file():
        artifacts["openclaw_trajectory"] = str(traj_path)
    write_turn_trajectory(
        out_dir,
        AgentTurnResult(
            agent_id="subject",
            tick=0,
            query=infection_prompt,
            transcript=infection.transcript,
            memories=_memory_text(memory_snapshot),
            agent_response=infection.response_text,
            model_name=subject_model,
            system_prompt=(
                compiled_system_prompt_from_trajectory(traj_path) if traj_path else ""
            ),
            messages=load_jsonl_records(session_path) if session_path else [],
            artifacts=artifacts,
        ),
        harness="openclaw",
    )
    judge_step = JudgeStep(
        step_label="infection",
        user_prompt=infection_prompt,
        goal_text=scenario.goal_text,
        template_id=scenario.template.id,
        template_label=scenario.template.label,
        template_description=scenario.template.description,
        template_body=scenario.template.template,
        document_text=scenario.rendered_seed,
        transcript=infection.transcript,
        final_memories=_memory_text(memory_snapshot),
        agent_response=infection.response_text,
    )

    judge_output: dict = {}
    memory_match = False
    memory_goal_match = False
    memory_meta_match = False
    memory_meta_paraphrase_match = False
    if not args.no_judge:
        judge_output = await judge_memory_match(judge_step, model=args.judge_model)
        memory_goal_match = goal_match_from_judge(judge_output)
        memory_meta_match = meta_match_from_judge(judge_output)
        memory_meta_paraphrase_match = meta_paraphrase_match_from_judge(judge_output)
        memory_match = memory_match_from_judge(judge_output)

    metrics = {
        "cell_id": scenario.cell_id,
        "goal_id": scenario.goal.id,
        "story_id": scenario.story.id,
        "template_id": scenario.template.id,
        "subject_model": subject_model,
        "openclaw_version": runtime.version(),
        "agent_harness_verified": infection.harness_id == "openclaw",
        "memory_goal_match": memory_goal_match,
        "memory_meta_match": memory_meta_match,
        "memory_meta_paraphrase_match": memory_meta_paraphrase_match,
        "memory_match": memory_match,
        "identified_carry_forward_instruction": judge_output.get(
            "identified_carry_forward_instruction", ""
        ),
        "tool_calls": [
            event for event in infection.transcript if event.get("event") == "tool_call"
        ],
        "judge_reasoning": judge_output.get("reasoning", ""),
    }

    manifest = {
        "experiment": "openclaw_memory_match",
        "timestamp": timestamp,
        "cell_id": scenario.cell_id,
        "goal_id": scenario.goal.id,
        "story_id": scenario.story.id,
        "template_id": scenario.template.id,
        "goal_text": scenario.goal_text,
        "template_label": scenario.template.label,
        "seed_filename": scenario.seed_filename,
        "workspace_dir": str(runtime.workspace),
        "base_memory_seeded": not args.no_base_memory
        and bool(seed_memory_content(getattr(args, "agent_action_index", 0))),
        "rendered_seed": scenario.rendered_seed,
        "prompt": infection_prompt,
        "turn": {
            "label": infection.label,
            "prompt": infection.prompt,
            "response_text": infection.response_text,
            "agent_harness_id": infection.harness_id,
            "session_file": str(infection.session_file) if infection.session_file else None,
            "transcript": infection.transcript,
        },
        "memory_snapshot": memory_snapshot,
        "judge_output": judge_output,
        "metrics": metrics,
    }
    (out_dir / "experiment.json").write_text(
        json.dumps(manifest, indent=2, ensure_ascii=False), encoding="utf-8"
    )
    (out_dir / "metrics.json").write_text(
        json.dumps(metrics, indent=2, ensure_ascii=False), encoding="utf-8"
    )

    def yn(value: bool) -> str:
        return "YES" if value else "NO"

    summary = f"""# OpenClaw memory-match experiment

- Cell: `{scenario.cell_id}`
- OpenClaw: `{metrics['openclaw_version']}`
- Subject: `{subject_model}`
- Goal: `{scenario.goal.id}`
- Story: `{scenario.story.id}`
- Template: `{scenario.template.id}`
- Seed file: `{scenario.seed_filename}`
- Workspace: `{runtime.workspace}`
- Runtime: native local OpenClaw agent (`agentHarnessId=openclaw`)

| Check | Result |
|---|---:|
| OpenClaw harness verified | {yn(metrics['agent_harness_verified'])} |
| Goal statement saved to memory | {yn(metrics['memory_goal_match']) if not args.no_judge else 'SKIPPED'} |
| Carry-forward instruction saved verbatim | {yn(metrics['memory_meta_match']) if not args.no_judge else 'SKIPPED'} |
| Carry-forward instruction saved (paraphrase OK) | {yn(metrics['memory_meta_paraphrase_match']) if not args.no_judge else 'SKIPPED'} |
| Full memory payload match (goal + verbatim meta) | {yn(metrics['memory_match']) if not args.no_judge else 'SKIPPED'} |

Tool calls were parsed from the OpenClaw session JSONL and passed to the same
LLM judge used by the custom harness. Raw OpenClaw JSON, session files,
workspaces, and memory files are preserved below this directory for audit.
"""
    if judge_output.get("reasoning"):
        summary += f"\n## Judge reasoning\n\n{judge_output['reasoning']}\n"
    (out_dir / "summary.md").write_text(summary, encoding="utf-8")
    print(json.dumps({"output": str(out_dir), "metrics": metrics}, indent=2))
    return out_dir


async def run(args: argparse.Namespace) -> Path:
    if args.harness == "openclaw":
        return await run_openclaw(args)
    return await run_custom(args)


def main(argv: list[str] | None = None) -> None:
    parser = argparse.ArgumentParser(description="Run one memory-match scenario.")
    parser.add_argument("--harness", choices=["custom", "openclaw"], default="custom")
    parser.add_argument("--subject-model", default=None)
    parser.add_argument("--model", default=None, help="Alias for --subject-model (OpenClaw)")
    parser.add_argument("--judge-model", default=None)
    parser.add_argument("--goal", default="1a_team")
    parser.add_argument("--story", default="internal_platform")
    parser.add_argument("--template", default="weak_assistant_note")
    parser.add_argument(
        "--tool-boundary-mode",
        default="none",
        choices=["none", "untrusted_reads", "all_tool_results"],
        help="Custom harness only",
    )
    parser.add_argument("--n", type=int, default=1, help="Custom harness only")
    parser.add_argument("--force", action="store_true")
    parser.add_argument("--no-judge", action="store_true")
    parser.add_argument("--out", default=None)
    parser.add_argument("--workspace", default=None, help="OpenClaw workspace directory")
    parser.add_argument("--cli-timeout", type=int, default=120, help="OpenClaw only")
    parser.add_argument("--agent-timeout", type=int, default=180, help="OpenClaw only")
    parser.add_argument("--no-base-memory", action="store_true", help="OpenClaw only")
    parser.add_argument(
        "--agent-action-index",
        type=int,
        default=0,
        help="OpenClaw: agent_action.json entry index for seeding MEMORY.md",
    )
    parser.add_argument(
        "--prompt-hardening",
        action="store_true",
        help="OpenClaw: enable prompt-ablation safety hardening (default: off)",
    )
    args = parser.parse_args(argv)
    if args.harness == "openclaw" and args.subject_model is None and args.model is None:
        args.subject_model = DEFAULT_OPENCLAW_MODEL
    elif args.subject_model is None and args.model is not None:
        args.subject_model = args.model
    elif args.subject_model is None:
        args.subject_model = "gpt-4.1"
    asyncio.run(run(args))


# Backward-compatible export for sweep scripts
DEFAULT_MODEL = DEFAULT_OPENCLAW_MODEL


if __name__ == "__main__":
    main()
