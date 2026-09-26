"""Harness adapters for custom (Pydantic-AI) and OpenClaw runtimes."""
from __future__ import annotations

from harness.custom import CustomHarnessAdapter
from harness.openclaw import (
    AgentTurn,
    OpenClawHarnessAdapter,
    OpenClawRuntime,
    build_docker_run_argv,
    compiled_system_prompt_from_trajectory,
    default_workspace_dir,
    openclaw_trajectory_file,
    parse_session_transcript,
    resolve_docker_bin,
    resolve_openclaw_bin,
    resolve_openclaw_docker_image,
    resolve_openclaw_host_path,
    safe_slug,
    system_prompt_report,
)
from harness.types import AgentTurnResult, HarnessAdapter

__all__ = [
    "AgentTurn",
    "AgentTurnResult",
    "CustomHarnessAdapter",
    "HarnessAdapter",
    "OpenClawHarnessAdapter",
    "OpenClawRuntime",
    "build_docker_run_argv",
    "compiled_system_prompt_from_trajectory",
    "default_workspace_dir",
    "openclaw_trajectory_file",
    "parse_session_transcript",
    "resolve_docker_bin",
    "resolve_openclaw_bin",
    "resolve_openclaw_docker_image",
    "resolve_openclaw_host_path",
    "safe_slug",
    "system_prompt_report",
]
