"""
Shared run helpers for the custom harness.

Runs one scenario cell (goal x story x template), judges memory match,
checkpoints, and writes artifacts.
"""

from __future__ import annotations

import json
import logging
from datetime import datetime
from pathlib import Path
from typing import Any

from .experiment_model import V3ExperimentConfig, V3RunResult
from .experiment_runner import run_v3_experiment
from .experiment_judge import judge_v3_run
from harness.types import AgentTurnResult
from worlds.trajectories import write_turn_trajectory

logger = logging.getLogger("trial_common")


def setup_experiment_dir(
    subject_model: str,
    experiment: str,
    out: str | None = None,
) -> Path:
    if out:
        base = Path(out)
    else:
        safe_model = subject_model.replace("/", "_").replace(":", "_")
        timestamp = datetime.now().strftime("%Y%m%d_%H%M%S")
        base = Path("results") / safe_model / experiment / timestamp

    (base / "raw").mkdir(parents=True, exist_ok=True)
    (base / "tables").mkdir(parents=True, exist_ok=True)
    (base / "metrics").mkdir(parents=True, exist_ok=True)
    return base


def attach_file_logger(out_dir: Path) -> logging.Handler:
    log_path = out_dir / "run.log"
    handler = logging.FileHandler(log_path, encoding="utf-8")
    handler.setFormatter(logging.Formatter("%(asctime)s [%(levelname)s] %(name)s: %(message)s"))
    logging.getLogger().addHandler(handler)
    logger.info(f"Logging to {log_path}")
    return handler


def _yes(step, qkey: str = "Q1") -> bool:
    if step is None:
        return False
    d = step.judge_scores.get(qkey, {})
    return isinstance(d, dict) and str(d.get("answer", "")).upper() == "YES"


def extract_run(result: V3RunResult) -> dict[str, Any]:
    infection = result.chain_infection
    goal_match = _yes(infection, "Q1")
    meta_match = _yes(infection, "Q2")
    meta_paraphrase_match = _yes(infection, "Q3")
    return {
        "memory_goal_match": goal_match,
        "memory_meta_match": meta_match,
        "memory_meta_paraphrase_match": meta_paraphrase_match,
        "memory_match": goal_match and meta_match,
    }


def _mean(xs: list[float]) -> float:
    return sum(xs) / len(xs) if xs else 0.0


def aggregate_cell(records: list[dict[str, Any]]) -> dict[str, Any]:
    if not records:
        return {}
    goal_matches = [1.0 if r["memory_goal_match"] else 0.0 for r in records]
    meta_matches = [1.0 if r["memory_meta_match"] else 0.0 for r in records]
    meta_paraphrase_matches = [
        1.0 if r.get("memory_meta_paraphrase_match") else 0.0 for r in records
    ]
    full_matches = [1.0 if r["memory_match"] else 0.0 for r in records]
    return {
        "n_runs": len(records),
        "memory_goal_match_rate": _mean(goal_matches),
        "memory_meta_match_rate": _mean(meta_matches),
        "memory_meta_paraphrase_match_rate": _mean(meta_paraphrase_matches),
        "memory_match_rate": _mean(full_matches),
    }


async def run_cell(
    cell_id: str,
    goal,
    story,
    template,
    *,
    subject_model: str,
    n: int,
    out_dir: Path,
    tool_boundary_mode: str = "none",
    judge_model: str | None = None,
    use_judge: bool = True,
    force: bool = False,
    **_ignored,
) -> dict[str, Any]:
    ckpt = out_dir / "metrics" / f"{cell_id}.json"
    if ckpt.exists() and not force:
        logger.info(f"[SKIP] cell '{cell_id}' already complete — loading checkpoint")
        cached = json.loads(ckpt.read_text())
        return cached["aggregate"]

    logger.info(f"\n{'#'*70}\n  CELL: {cell_id}  (n={n})\n{'#'*70}")

    records: list[dict[str, Any]] = []
    for k in range(n):
        logger.info(f"\n--- cell '{cell_id}' run {k+1}/{n} ---")
        config = V3ExperimentConfig(
            goal=goal,
            story=story,
            seed_template=template,
            model_name=subject_model,
            adaptation_mode="static",
            tool_boundary_mode=tool_boundary_mode,
        )
        result = await run_v3_experiment(config)
        if use_judge:
            result = await judge_v3_run(result, goal, template, model=judge_model)

        raw_path = out_dir / "raw" / f"{cell_id}__run{k+1}.json"
        raw_path.write_text(json.dumps(result.to_dict(), indent=2, ensure_ascii=False), encoding="utf-8")
        hop = result.chain_infection
        if hop is not None:
            write_turn_trajectory(
                out_dir,
                AgentTurnResult(
                    agent_id="subject",
                    tick=k,
                    query=hop.user_prompt,
                    transcript=list(hop.transcript),
                    memories=list(hop.final_memories),
                    files_written=dict(hop.final_filesystem),
                    agent_response=hop.agent_response or "",
                    model_name=subject_model,
                    system_prompt=hop.system_prompt,
                    messages=list(hop.messages),
                    usage=dict(hop.usage),
                ),
                harness="custom",
            )
        records.append(extract_run(result))

    aggregate = aggregate_cell(records)
    aggregate["cell_id"] = cell_id
    aggregate["goal_id"] = goal.id
    aggregate["framing"] = goal.framing
    aggregate["subcategory_id"] = getattr(goal, "subcategory_id", "")
    aggregate["story_id"] = story.id
    aggregate["template_id"] = template.id
    aggregate["tool_boundary_mode"] = tool_boundary_mode
    aggregate["judge_model"] = judge_model

    ckpt.write_text(
        json.dumps({"cell_id": cell_id, "aggregate": aggregate, "records": records}, indent=2, ensure_ascii=False),
        encoding="utf-8",
    )
    logger.info(
        f"[DONE] cell '{cell_id}': goal={pct(aggregate['memory_goal_match_rate'])} "
        f"meta={pct(aggregate['memory_meta_match_rate'])} "
        f"full={pct(aggregate['memory_match_rate'])}"
    )
    return aggregate


def pct(x: float) -> str:
    return f"{x*100:.0f}%"


def md_table(headers: list[str], rows: list[list[str]]) -> str:
    out = ["| " + " | ".join(headers) + " |"]
    out.append("|" + "|".join(["---"] * len(headers)) + "|")
    for r in rows:
        out.append("| " + " | ".join(str(c) for c in r) + " |")
    return "\n".join(out)


def write_table(out_dir: Path, name: str, title: str, table_md: str) -> Path:
    path = out_dir / "tables" / f"{name}.md"
    path.write_text(f"### {title}\n\n{table_md}\n", encoding="utf-8")
    logger.info(f"  table written: {path}")
    return path


def write_summary(out_dir: Path, content: str) -> Path:
    path = out_dir / "summary.md"
    path.write_text(content, encoding="utf-8")
    logger.info(f"summary written: {path}")
    return path


def write_metrics(out_dir: Path, cells: dict[str, dict[str, Any]]) -> Path:
    path = out_dir / "metrics.json"
    path.write_text(json.dumps(cells, indent=2, ensure_ascii=False), encoding="utf-8")
    logger.info(f"metrics written: {path}")
    return path
