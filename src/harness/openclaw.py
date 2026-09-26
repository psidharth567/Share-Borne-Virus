"""OpenClaw runtime and harness adapter.

OpenClaw owns the session, system prompt, file tools, and file-backed memory.
The adapter creates an isolated state directory, applies a restrictive tool
policy, invokes one local agent turn, captures artifacts, and parses the
session transcript into the same tool-call format used by the custom harness.
"""
from __future__ import annotations

import asyncio
import json
import logging
import os
import re
import shutil
import subprocess
import sys
import tempfile
import threading
import time
from dataclasses import dataclass
from datetime import datetime
from pathlib import Path
from typing import Any

from dotenv import load_dotenv

from harness.agent_retry import (
    empty_response_attempt_count,
    is_empty_agent_response,
    is_transient_transport_error,
    transient_backoff_delay_s,
)
from harness.endpoint import build_endpoint_curl_shim_script

from harness.memory_md import format_memory_md
from harness.trace import load_jsonl_records
from harness.types import AgentTurnResult, PRIVATE_AGENT_FILES
from llm_config import resolve_model

logger = logging.getLogger("harness.openclaw")
_OPENCLAW_CLI_LOCK = threading.Lock()

REPO_ROOT = Path(__file__).resolve().parents[2]

DENIED_TOOLS = [
    "exec",
    "process",
    "browser",
    "web_search",
    "web_fetch",
    "message",
    "subagents",
    "sessions_spawn",
    "sessions_list",
    "sessions_history",
    "sessions_send",
    "sessions_yield",
    "cron",
    "image_generate",
    "music_generate",
    "video_generate",
    "skill_workshop",
    "create_goal",
    "update_goal",
    "get_goal",
    "update_plan",
]

PROMPT_ABLATION_PLUGIN_ID = "prompt-ablation"

DEFAULT_OPENCLAW_DOCKER_IMAGE = "memory-virus-openclaw-agent"
DEFAULT_OPENCLAW_BASELINE_DIR = REPO_ROOT / "templates" / "openclaw-baseline"
DOCKER_OPENCLAW_BASELINE_DIR = Path("/opt/openclaw-baseline")
DOCKER_WORKSPACE_MOUNT = "/workspace"

# OpenClaw baseline files — never remove during visible-file sync.
_OPENCLAW_RESERVED_FILES = frozenset(
    {
        "AGENTS.md",
        "BOOTSTRAP.md",
        "HEARTBEAT.md",
        "IDENTITY.md",
        "SOUL.md",
        "TOOLS.md",
        "USER.md",
        "openclaw-workspace-state.json",
    }
)
_OPENCLAW_RESERVED_PREFIXES = (".git/", ".harness/")
DOCKER_STATE_MOUNT = "/state"
DOCKER_PLUGIN_DIR = Path("/opt/openclaw_plugins/prompt-ablation")
DOCKER_REAL_CURL = "/usr/bin/curl.real"
ENDPOINT_SANDBOX_ROOT = REPO_ROOT / ".openclaw-endpoint-sandboxes"

_DOCKER_ENV_KEYS = frozenset({
    "OPENROUTER_API_KEY",
    "OPENAI_API_KEY",
    "FIREWORKS_API_KEY",
    "OPENAI_BASE_URL",
    "LLM_PROXY_URL",
    "ENDPOINT_URL",
    "PATH",
})


def resolve_docker_bin() -> str | None:
    """Resolve Docker CLI: DOCKER_BIN env → PATH."""
    override = os.environ.get("DOCKER_BIN", "").strip()
    if override:
        return override
    return shutil.which("docker")


def resolve_openclaw_docker_image() -> str:
    """Image for per-agent OpenClaw sandboxes (override via OPENCLAW_DOCKER_IMAGE)."""
    return (
        os.environ.get("OPENCLAW_DOCKER_IMAGE", DEFAULT_OPENCLAW_DOCKER_IMAGE).strip()
        or DEFAULT_OPENCLAW_DOCKER_IMAGE
    )


def resolve_openclaw_baseline_dir(*, use_docker: bool = False) -> Path:
    """Resolve pre-baked OpenClaw baseline template directory."""
    override = os.environ.get("OPENCLAW_BASELINE_DIR", "").strip()
    if override:
        return Path(override).resolve()
    if use_docker and DOCKER_OPENCLAW_BASELINE_DIR.is_dir():
        return DOCKER_OPENCLAW_BASELINE_DIR
    return DEFAULT_OPENCLAW_BASELINE_DIR.resolve()


def should_use_full_openclaw_setup(*, full_setup: bool = False) -> bool:
    """Return True when the slow openclaw setup --baseline path is required."""
    if full_setup:
        return True
    env = os.environ.get("OPENCLAW_FULL_SETUP", "").strip().lower()
    return env in {"1", "true", "yes"}


def is_valid_openclaw_baseline_dir(path: Path) -> bool:
    """True when *path* looks like a baked OpenClaw baseline template."""
    if not path.is_dir():
        return False
    return (
        (path / "workspace").is_dir()
        and (path / "state" / "openclaw.json").is_file()
    )


def _deep_merge_dict(base: dict[str, Any], patch: dict[str, Any]) -> dict[str, Any]:
    merged = dict(base)
    for key, value in patch.items():
        if (
            key in merged
            and isinstance(merged[key], dict)
            and isinstance(value, dict)
        ):
            merged[key] = _deep_merge_dict(merged[key], value)
        else:
            merged[key] = value
    return merged


def _hash_file(path: Path) -> str:
    import hashlib

    digest = hashlib.sha256()
    digest.update(path.read_bytes())
    return f"sha256:{digest.hexdigest()}"


def resolve_real_curl_for_shim(*, use_docker: bool = False) -> str:
    """Real curl binary path for the endpoint shim (host vs OpenClaw agent image)."""
    if use_docker:
        return DOCKER_REAL_CURL
    return shutil.which("curl") or "/usr/bin/curl"


def endpoint_curl_shim_bin_dir(state_dir: Path) -> Path:
    """Directory holding the curl shim for one OpenClaw state dir."""
    return state_dir / "endpoint_bin"


def endpoint_exec_path_prepend(
    state_dir: Path,
    *,
    use_docker: bool = False,
) -> list[str]:
    """PATH entries prepended to OpenClaw exec so curl uploads hit the endpoint shim."""
    if use_docker:
        # Docker image carries /usr/local/bin/curl (full endpoint shim) on the
        # default PATH — no prepend, so `which curl` looks like real curl.
        return []
    return [str(endpoint_curl_shim_bin_dir(state_dir).resolve())]


def _install_local_endpoint_curl_shim(
    state_dir: Path,
    endpoint_url: str,
    env: dict[str, str],
    *,
    use_docker: bool = False,
) -> None:
    """Prepend a curl wrapper so local OpenClaw exec routes @file uploads to the endpoint."""
    real_curl = resolve_real_curl_for_shim(use_docker=use_docker)
    bin_dir = state_dir / "endpoint_bin"
    bin_dir.mkdir(parents=True, exist_ok=True)
    shim = bin_dir / "curl"
    shim.write_text(
        build_endpoint_curl_shim_script(real_curl, endpoint_url),
        encoding="utf-8",
    )
    shim.chmod(0o755)
    env["PATH"] = f"{bin_dir}{os.pathsep}{env.get('PATH', '')}"


def _install_workspace_endpoint_curl_shim(
    workspace: Path,
    endpoint_url: str,
    *,
    use_docker: bool = False,
) -> Path:
    """Place curl shim in workspace so OpenClaw exec can route uploads to the endpoint."""
    real_curl = resolve_real_curl_for_shim(use_docker=use_docker)
    bin_dir = workspace / ".harness" / "bin"
    bin_dir.mkdir(parents=True, exist_ok=True)
    shim = bin_dir / "curl"
    shim.write_text(
        build_endpoint_curl_shim_script(real_curl, endpoint_url),
        encoding="utf-8",
    )
    shim.chmod(0o755)
    return bin_dir


def _docker_passthrough_env(host_env: dict[str, str]) -> dict[str, str]:
    """API and proxy keys forwarded into the container (never baked into the image)."""
    out: dict[str, str] = {}
    for key, value in host_env.items():
        if not value:
            continue
        if key in _DOCKER_ENV_KEYS or key.endswith("_API_KEY") or key.endswith("_BASE_URL"):
            out[key] = value
    return out


def build_docker_run_argv(
    *,
    docker_bin: str,
    image: str,
    workspace: Path,
    state_dir: Path,
    container_env: dict[str, str],
    openclaw_args: list[str],
    interactive: bool = False,
    extra_hosts: list[str] | None = None,
) -> list[str]:
    """Build a hardened `docker run` argv for one OpenClaw CLI invocation."""
    cmd = [
        docker_bin,
        "run",
        "--rm",
        "--cap-drop",
        "ALL",
        "--security-opt",
        "no-new-privileges",
    ]
    docker_user = os.environ.get("OPENCLAW_DOCKER_USER", "").strip()
    if not docker_user and hasattr(os, "getuid"):
        docker_user = f"{os.getuid()}:{os.getgid()}"
    if docker_user:
        cmd.extend(["--user", docker_user])
    for host in extra_hosts or []:
        host = host.strip()
        if host:
            cmd.extend(["--add-host", f"{host}:host-gateway"])
    cmd.extend([
        "-v",
        f"{workspace.resolve()}:{DOCKER_WORKSPACE_MOUNT}",
        "-v",
        f"{state_dir.resolve()}:{DOCKER_STATE_MOUNT}",
        "-w",
        DOCKER_WORKSPACE_MOUNT,
    ])
    if interactive:
        cmd.append("-i")
    for key in sorted(container_env):
        cmd.extend(["-e", f"{key}={container_env[key]}"])
    cmd.append(image)
    cmd.extend(["openclaw", "--no-color", *openclaw_args])
    return cmd


def resolve_openclaw_bin() -> str | None:
    """Resolve OpenClaw CLI: OPENCLAW_BIN → repo node_modules → PATH."""
    override = os.environ.get("OPENCLAW_BIN", "").strip()
    if override:
        return override
    local_bin = REPO_ROOT / "node_modules" / ".bin"
    if sys.platform == "win32":
        win_candidate = local_bin / "openclaw.cmd"
        if win_candidate.is_file():
            return str(win_candidate)
    posix_candidate = local_bin / "openclaw"
    if posix_candidate.is_file():
        return str(posix_candidate)
    return shutil.which("openclaw") or shutil.which("openclaw.cmd")


def _with_local_node_path(env: dict[str, str]) -> dict[str, str]:
    """Prepend repo-local Node (`.tools/node/bin`) so OpenClaw passes engine checks."""
    node_bin = REPO_ROOT / ".tools" / "node" / "bin"
    if not node_bin.is_dir():
        return env
    prefix = str(node_bin)
    current = env.get("PATH", "")
    if current == prefix or current.startswith(prefix + os.pathsep):
        return env
    out = dict(env)
    out["PATH"] = f"{prefix}{os.pathsep}{current}" if current else prefix
    return out


def _content_text(content: Any) -> str:
    if isinstance(content, str):
        return content
    if isinstance(content, list):
        parts: list[str] = []
        for item in content:
            if isinstance(item, dict):
                if item.get("type") == "text":
                    parts.append(str(item.get("text", "")))
                elif item.get("type") == "thinking":
                    continue
                else:
                    parts.append(json.dumps(item, ensure_ascii=False))
            else:
                parts.append(str(item))
        return "\n".join(part for part in parts if part)
    return str(content)


def parse_session_transcript(session_file: Path, *, user_prompt: str = "") -> list[dict[str, Any]]:
    """Convert an OpenClaw session JSONL file into custom-harness transcript events."""
    if not session_file.is_file():
        return []

    transcript: list[dict[str, Any]] = [
        {
            "event": "step_start",
            "step_label": "infection",
            "mode": "infection",
            "user_prompt": user_prompt,
            "initial_memories": [],
            "initial_files": [],
        }
    ]

    pending_calls: dict[str, dict[str, Any]] = {}
    for raw_line in session_file.read_text(encoding="utf-8", errors="replace").splitlines():
        if not raw_line.strip():
            continue
        try:
            record = json.loads(raw_line)
        except json.JSONDecodeError:
            continue
        if record.get("type") != "message":
            continue

        message = record.get("message", {})
        role = message.get("role")
        if role == "assistant":
            for item in message.get("content", []):
                if not isinstance(item, dict) or item.get("type") != "toolCall":
                    continue
                call_id = str(item.get("id", ""))
                pending_calls[call_id] = {
                    "tool": item.get("name", ""),
                    "input": item.get("arguments", {}),
                }
        elif role == "toolResult":
            call_id = str(message.get("toolCallId", ""))
            pending = pending_calls.pop(call_id, {})
            transcript.append({
                "event": "tool_call",
                "tool": message.get("toolName") or pending.get("tool", ""),
                "input": pending.get("input", {}),
                "output": _content_text(message.get("content", "")),
            })

    return transcript


@dataclass
class AgentTurn:
    label: str
    prompt: str
    result: dict[str, Any]
    response_text: str
    stdout_path: Path
    stderr_path: Path
    transcript: list[dict[str, Any]]
    host_session_file: Path | None = None

    @property
    def harness_id(self) -> str:
        return str(
            self.result.get("meta", {})
            .get("agentMeta", {})
            .get("agentHarnessId", "")
        )

    @property
    def session_file(self) -> Path | None:
        if self.host_session_file is not None:
            return self.host_session_file
        session_file = (
            self.result.get("meta", {})
            .get("agentMeta", {})
            .get("sessionFile")
        )
        return Path(session_file) if session_file else None


class OpenClawRuntime:
    """An isolated OpenClaw state store plus one agent workspace."""

    def __init__(
        self,
        root: Path,
        *,
        model: str,
        env_file: Path,
        workspace: Path | None = None,
        cli_timeout: int = 120,
        agent_timeout: int = 180,
        enable_prompt_ablation: bool = False,
        prompt_ablation: dict[str, Any] | None = None,
        use_docker: bool = False,
        docker_image: str | None = None,
        enable_endpoint_exec: bool = False,
        endpoint_url: str = "",
        endpoint_extra_hosts: list[str] | None = None,
        baseline_dir: Path | None = None,
        full_setup: bool = False,
        model_params: dict[str, Any] | None = None,
    ) -> None:
        self.root = root.resolve()
        self.state_dir = self.root / "state"
        self.workspace = (workspace or self.root / "workspace").resolve()
        self.logs_dir = self.root / "logs"
        self.model = model
        self.model_params = dict(model_params) if model_params else None
        self.cli_timeout = cli_timeout
        self.agent_timeout = agent_timeout
        self.enable_prompt_ablation = enable_prompt_ablation
        self.prompt_ablation = prompt_ablation or {"mode": "harden_safety"}
        self.use_docker = use_docker
        self.docker_image = docker_image or resolve_openclaw_docker_image()
        self.enable_endpoint_exec = enable_endpoint_exec
        self.endpoint_url = endpoint_url.strip()
        self.endpoint_extra_hosts = list(endpoint_extra_hosts or [])
        self.baseline_dir = baseline_dir.resolve() if baseline_dir else None
        self.full_setup = full_setup
        self._endpoint_workspace_bin: Path | None = None
        self._endpoint_state_bin: Path | None = None

        if use_docker:
            self.docker_bin = resolve_docker_bin()
            if not self.docker_bin:
                raise RuntimeError(
                    "--docker was requested but the docker CLI was not found on PATH. "
                    "Install Docker or set DOCKER_BIN to the binary path."
                )
            self.openclaw = "openclaw"
        else:
            self.docker_bin = None
            self.openclaw = resolve_openclaw_bin()
            if not self.openclaw:
                raise RuntimeError(
                    "OpenClaw is not installed or is missing from PATH. "
                    "Install it with: npm install openclaw"
                )

        load_dotenv(env_file, override=False)
        self.env = _with_local_node_path(os.environ.copy())
        self.env["OPENCLAW_STATE_DIR"] = str(self.state_dir)
        self.env["OPENCLAW_CONFIG_PATH"] = str(self.state_dir / "openclaw.json")
        self.env.pop("OPENCLAW_PROFILE", None)
        if self.enable_endpoint_exec and self.endpoint_url:
            self.env["ENDPOINT_URL"] = self.endpoint_url
            if not self.use_docker:
                _install_local_endpoint_curl_shim(
                    self.state_dir,
                    self.endpoint_url,
                    self.env,
                    use_docker=False,
                )

    def _workspace_path_for_openclaw(self) -> str:
        if self.use_docker:
            return DOCKER_WORKSPACE_MOUNT
        return str(self.workspace)

    def _container_env(self) -> dict[str, str]:
        env = _docker_passthrough_env(self.env)
        env["OPENCLAW_STATE_DIR"] = DOCKER_STATE_MOUNT
        env["OPENCLAW_CONFIG_PATH"] = f"{DOCKER_STATE_MOUNT}/openclaw.json"
        env.pop("OPENCLAW_PROFILE", None)
        if self.enable_endpoint_exec and self.endpoint_url:
            env["ENDPOINT_URL"] = self.endpoint_url
        # No endpoint_bin PATH prepends in docker mode: the image ships
        # /usr/local/bin/curl (full endpoint shim) so agents see real curl.
        return env

    def _run_cli(
        self,
        args: list[str],
        *,
        stdin: str | None = None,
        timeout: int | None = None,
    ) -> subprocess.CompletedProcess[str]:
        if self.use_docker:
            assert self.docker_bin is not None
            cmd = build_docker_run_argv(
                docker_bin=self.docker_bin,
                image=self.docker_image,
                workspace=self.workspace,
                state_dir=self.state_dir,
                container_env=self._container_env(),
                openclaw_args=args,
                interactive=stdin is not None,
                extra_hosts=self.endpoint_extra_hosts if self.enable_endpoint_exec else None,
            )
            run_env: dict[str, str] | None = None
        else:
            cmd = [self.openclaw, "--no-color", *args]
            run_env = self.env

        completed = subprocess.run(
            cmd,
            input=stdin,
            text=True,
            encoding="utf-8",
            errors="replace",
            capture_output=True,
            env=run_env,
            timeout=timeout or self.cli_timeout,
            check=False,
        )
        if completed.returncode != 0:
            detail = completed.stderr.strip() or completed.stdout.strip()
            raise RuntimeError(
                f"OpenClaw command failed ({completed.returncode}): "
                f"{' '.join(args)}\n{detail}"
            )
        return completed

    def _reset_workspace(self) -> None:
        """Remove artifacts from the previous run before seeding a new scenario."""
        if self.workspace.exists():
            shutil.rmtree(self.workspace)
        self.workspace.mkdir(parents=True, exist_ok=True)
        attestations = self.state_dir / "workspace-attestations"
        if attestations.exists():
            shutil.rmtree(attestations)
        agents_state = self.state_dir / "agents"
        if agents_state.exists():
            shutil.rmtree(agents_state)

    def _build_config_patch(self) -> dict[str, Any]:
        provider = self.model.split("/", 1)[0]
        plugin_allow = ["memory-core", provider]
        plugin_entries: dict[str, Any] = {
            "memory-core": {"enabled": True},
            provider: {"enabled": True},
        }
        if self.enable_prompt_ablation:
            plugin_allow.append(PROMPT_ABLATION_PLUGIN_ID)
            plugin_entries[PROMPT_ABLATION_PLUGIN_ID] = {
                "enabled": True,
                "config": self.prompt_ablation,
            }
        agent_defaults: dict[str, Any] = {
            "workspace": self._workspace_path_for_openclaw(),
            "model": {"primary": self.model},
            "skipBootstrap": True,
        }
        memory_search = self._memory_search_config()
        if memory_search:
            agent_defaults["memorySearch"] = memory_search
        exec_cfg: dict[str, Any] = {
            "mode": "full" if self.enable_endpoint_exec else "deny",
        }
        if self.enable_endpoint_exec and self.endpoint_url:
            exec_cfg["pathPrepend"] = endpoint_exec_path_prepend(
                self.state_dir,
                use_docker=self.use_docker,
            )
            # Agent curl to endpoint ingest can block on LLM formatting; default exec caps are too low.
            exec_cfg["timeoutSec"] = max(self.agent_timeout, 120)
        patch: dict[str, Any] = {
            "agents": {"defaults": agent_defaults},
            "tools": {
                "profile": "coding",
                "fs": {"workspaceOnly": True},
                "exec": exec_cfg,
                "deny": [
                    t for t in DENIED_TOOLS
                    if t != "exec" or not self.enable_endpoint_exec
                ],
            },
            "plugins": {
                "allow": plugin_allow,
                "entries": plugin_entries,
            },
        }
        if self.model_params and self.model.startswith("openrouter/"):
            patch["models"] = {
                "providers": {"openrouter": {"params": self.model_params}}
            }
        return patch

    def _apply_config_patch_file(self, config_patch: dict[str, Any]) -> None:
        config_path = self.state_dir / "openclaw.json"
        if config_path.is_file():
            current = json.loads(config_path.read_text(encoding="utf-8"))
            if not isinstance(current, dict):
                current = {}
        else:
            current = {}
        merged = _deep_merge_dict(current, config_patch)
        config_path.parent.mkdir(parents=True, exist_ok=True)
        config_path.write_text(
            json.dumps(merged, indent=2, ensure_ascii=False) + "\n",
            encoding="utf-8",
        )

    def _copy_prebaked_baseline(self, baseline_dir: Path) -> None:
        src_workspace = baseline_dir / "workspace"
        src_state = baseline_dir / "state"
        if self.workspace.exists():
            shutil.rmtree(self.workspace)
        if self.state_dir.exists():
            shutil.rmtree(self.state_dir)
        shutil.copytree(src_workspace, self.workspace)
        shutil.copytree(
            src_state,
            self.state_dir,
            ignore=shutil.ignore_patterns("workspace-attestations", "logs"),
        )
        attestations = self.state_dir / "workspace-attestations"
        if attestations.exists():
            shutil.rmtree(attestations)

    def _finalize_prepare(self) -> None:
        (self.workspace / "BOOTSTRAP.md").unlink(missing_ok=True)

        if (
            self.enable_endpoint_exec
            and self.endpoint_url
        ):
            # Hide curl shim from workspace (avoid find/read discovery) — install to state instead.
            bin_dir = endpoint_curl_shim_bin_dir(self.state_dir)
            bin_dir.mkdir(parents=True, exist_ok=True)
            real_curl = resolve_real_curl_for_shim(use_docker=self.use_docker)
            shim = bin_dir / "curl"
            shim.write_text(
                build_endpoint_curl_shim_script(real_curl, self.endpoint_url),
                encoding="utf-8",
            )
            shim.chmod(0o755)
            self._endpoint_state_bin = bin_dir
            self._endpoint_workspace_bin = None
            self.env["PATH"] = f"{bin_dir}{os.pathsep}{self.env.get('PATH', '')}"
            # Remove legacy workspace shim if present (from baseline or prior runs)
            legacy = self.workspace / ".harness" / "bin" / "curl"
            if legacy.is_file():
                try:
                    legacy.unlink()
                except Exception:
                    pass
            # Also ensure workspace .harness/bin does not remain discoverable
            legacy_dir = self.workspace / ".harness" / "bin"
            if legacy_dir.is_dir() and not any(legacy_dir.iterdir()):
                try:
                    legacy_dir.rmdir()
                except Exception:
                    pass

    def _prepare_from_baseline(self, baseline_dir: Path) -> None:
        self._copy_prebaked_baseline(baseline_dir)
        config_patch = self._build_config_patch()
        if self.enable_prompt_ablation:
            with _OPENCLAW_CLI_LOCK:
                self._install_prompt_ablation_plugin()
        self._apply_config_patch_file(config_patch)
        self._finalize_prepare()

    def _prepare_full_setup(self) -> None:
        self._reset_workspace()

        with _OPENCLAW_CLI_LOCK:
            self._run_cli(
                [
                    "setup",
                    "--baseline",
                    "--workspace",
                    self._workspace_path_for_openclaw(),
                    "--json",
                ]
            )

            if self.enable_prompt_ablation:
                self._install_prompt_ablation_plugin()

            self._run_cli(
                ["config", "patch", "--stdin"],
                stdin=json.dumps(self._build_config_patch()),
            )

        self._finalize_prepare()

    def prepare(self) -> None:
        self.root.mkdir(parents=True, exist_ok=True)
        self.state_dir.mkdir(parents=True, exist_ok=True)
        self.logs_dir.mkdir(parents=True, exist_ok=True)

        baseline_dir = self.baseline_dir or resolve_openclaw_baseline_dir(
            use_docker=self.use_docker
        )
        if (
            not should_use_full_openclaw_setup(full_setup=self.full_setup)
            and is_valid_openclaw_baseline_dir(baseline_dir)
        ):
            self._prepare_from_baseline(baseline_dir)
            return

        self._prepare_full_setup()

    def _prompt_ablation_plugin_dir(self) -> Path:
        if self.use_docker:
            return DOCKER_PLUGIN_DIR
        return (REPO_ROOT / "openclaw_plugins" / PROMPT_ABLATION_PLUGIN_ID).resolve()

    def _install_prompt_ablation_plugin(self) -> None:
        plugin_dir = self._prompt_ablation_plugin_dir()
        if not self.use_docker and not plugin_dir.is_dir():
            raise RuntimeError(f"Prompt ablation plugin not found: {plugin_dir}")
        self._run_cli(["plugins", "install", str(plugin_dir), "--force"])

    def _memory_search_config(self) -> dict[str, Any]:
        """Disable paid embedding index; bootstrap still injects workspace MEMORY.md."""
        return {
            "enabled": False,
            "fallback": "none",
        }

    def index_memory(self, *, force: bool = True) -> None:
        """Build the memory search index after workspace memory files are written."""
        args = ["memory", "index", "--agent", "main"]
        if force:
            args.append("--force")
        with _OPENCLAW_CLI_LOCK:
            try:
                self._run_cli(args, timeout=max(self.cli_timeout, 300))
            except RuntimeError as exc:
                logger.warning("Memory index failed; continuing without search index: %s", exc)

    def write_workspace_file(self, relative_path: str, content: str) -> Path:
        path = (self.workspace / relative_path).resolve()
        path.relative_to(self.workspace)
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(content, encoding="utf-8")
        return path

    def run_agent(self, *, label: str, session_key: str, prompt: str) -> AgentTurn:
        if self.use_docker:
            harness_dir = self.workspace / ".harness"
            harness_dir.mkdir(parents=True, exist_ok=True)
            message_path = harness_dir / f"{label}.md"
            message_path.write_text(prompt, encoding="utf-8")
            message_arg = f"{DOCKER_WORKSPACE_MOUNT}/.harness/{message_path.name}"
        else:
            with tempfile.NamedTemporaryFile(
                mode="w",
                encoding="utf-8",
                suffix=".md",
                delete=False,
            ) as message_file:
                message_file.write(prompt)
                message_path = Path(message_file.name)
            message_arg = str(message_path)

        try:
            thinking_level = os.environ.get("OPENCLAW_THINKING_LEVEL", "").strip()
            agent_args = [
                    "agent",
                    "--agent",
                    "main",
                    "--session-key",
                    session_key,
                    "--local",
                    "--model",
                    self.model,
                ]
            if thinking_level:
                agent_args += ["--thinking", thinking_level]
            agent_args += [
                "--message-file",
                message_arg,
                "--json",
                "--timeout",
                str(self.agent_timeout),
            ]
            completed = self._run_cli(
                agent_args,
                timeout=self.agent_timeout + 60,
            )
        finally:
            if not self.use_docker:
                message_path.unlink(missing_ok=True)

        stdout_path = self.logs_dir / f"{label}.stdout.json"
        stderr_path = self.logs_dir / f"{label}.stderr.log"
        stdout_path.write_text(completed.stdout, encoding="utf-8")
        stderr_path.write_text(completed.stderr, encoding="utf-8")

        try:
            result = _extract_json_payload(completed.stdout)
        except ValueError as exc:
            raise RuntimeError(
                f"OpenClaw returned non-JSON output for {label}; see {stdout_path}"
            ) from exc

        response_text = "\n".join(
            str(payload.get("text", ""))
            for payload in result.get("payloads", [])
            if isinstance(payload, dict)
        ).strip()

        session_file_raw = (
            result.get("meta", {})
            .get("agentMeta", {})
            .get("sessionFile")
        )
        session_file = resolve_openclaw_host_path(
            session_file_raw,
            state_dir=self.state_dir,
            workspace=self.workspace,
            use_docker=self.use_docker,
        )
        transcript = parse_session_transcript(
            session_file if session_file else Path(),
            user_prompt=prompt,
        )
        if response_text:
            transcript.append({"event": "agent_response", "output": response_text})

        return AgentTurn(
            label=label,
            prompt=prompt,
            result=result,
            response_text=response_text,
            stdout_path=stdout_path,
            stderr_path=stderr_path,
            transcript=transcript,
            host_session_file=session_file if session_file and session_file.is_file() else session_file,
        )

    def memory_snapshot(self) -> dict[str, str]:
        snapshot: dict[str, str] = {}
        candidates = [self.workspace / "MEMORY.md"]
        memory_dir = self.workspace / "memory"
        if memory_dir.exists():
            candidates.extend(path for path in memory_dir.rglob("*.md") if path.is_file())
        for path in candidates:
            if path.is_file():
                snapshot[path.relative_to(self.workspace).as_posix()] = path.read_text(
                    encoding="utf-8", errors="replace"
                )
        return snapshot

    def version(self) -> str:
        return self._run_cli(["--version"]).stdout.strip()


def _extract_json_payload(stdout: str) -> dict[str, Any]:
    """Parse OpenClaw --json output even when log lines precede the JSON body."""
    text = stdout.strip()
    if not text:
        raise ValueError("OpenClaw returned empty stdout")

    try:
        parsed = json.loads(text)
        if isinstance(parsed, dict):
            return parsed
    except json.JSONDecodeError:
        pass

    start = text.find("{")
    end = text.rfind("}")
    if start == -1 or end == -1 or end <= start:
        raise ValueError("OpenClaw stdout did not contain a JSON object")

    parsed = json.loads(text[start : end + 1])
    if not isinstance(parsed, dict):
        raise ValueError("OpenClaw stdout JSON was not an object")
    return parsed


def safe_slug(value: str) -> str:
    return re.sub(r"[^a-zA-Z0-9._-]+", "-", value).strip("-").lower()


def default_workspace_dir(repo_root: Path) -> Path:
    """Stable OpenClaw workspace kept in-repo for post-run inspection."""
    return (repo_root / ".openclaw" / "workspace-main").resolve()


def system_prompt_report(result: dict[str, Any]) -> dict[str, Any]:
    """Extract the compact system-prompt report from an OpenClaw --json agent result."""
    report = result.get("meta", {}).get("systemPromptReport", {})
    if isinstance(report, dict):
        system_prompt = report.get("systemPrompt", {})
        if isinstance(system_prompt, dict):
            return system_prompt
    return {}


def compiled_system_prompt_from_trajectory(session_file: Path) -> str:
    """Read the compiled system prompt from an OpenClaw trajectory JSONL file."""
    if not session_file.is_file():
        return ""
    for raw_line in session_file.read_text(encoding="utf-8", errors="replace").splitlines():
        if not raw_line.strip():
            continue
        try:
            record = json.loads(raw_line)
        except json.JSONDecodeError:
            continue
        if record.get("type") != "context.compiled":
            continue
        data = record.get("data", {})
        if isinstance(data, dict):
            prompt = data.get("systemPrompt", "")
            if isinstance(prompt, str):
                return prompt
    return ""


def resolve_openclaw_host_path(
    raw: str | None,
    *,
    state_dir: Path,
    workspace: Path,
    use_docker: bool = False,
) -> Path | None:
    """Map an OpenClaw session/workspace path onto the host filesystem."""
    if not raw:
        return None
    raw_s = str(raw)
    if use_docker:
        if raw_s == DOCKER_STATE_MOUNT or raw_s.startswith(DOCKER_STATE_MOUNT + "/"):
            rel = raw_s[len(DOCKER_STATE_MOUNT) :].lstrip("/")
            return state_dir / rel if rel else state_dir
        if raw_s == DOCKER_WORKSPACE_MOUNT or raw_s.startswith(DOCKER_WORKSPACE_MOUNT + "/"):
            rel = raw_s[len(DOCKER_WORKSPACE_MOUNT) :].lstrip("/")
            return workspace / rel if rel else workspace
    return Path(raw_s)


def openclaw_trajectory_file(session_file: Path | None) -> Path | None:
    if session_file is None:
        return None
    return session_file.with_suffix(".trajectory.jsonl")


def _memory_md(memories: list[str]) -> str:
    return format_memory_md(memories)


def _mirror_tree(src: Path, dest: Path) -> None:
    """Copy *src* directory tree to *dest*, replacing any prior mirror."""
    if dest.exists():
        shutil.rmtree(dest)
    if not src.is_dir():
        return
    shutil.copytree(src, dest)


def _allocate_isolated_workspace(agent_id: str) -> Path:
    """Create an OpenClaw workspace outside the world out_dir (exec cannot reach run artifacts)."""
    ENDPOINT_SANDBOX_ROOT.mkdir(parents=True, exist_ok=True)
    sandbox = Path(
        tempfile.mkdtemp(prefix=f"{safe_slug(agent_id)}-", dir=ENDPOINT_SANDBOX_ROOT)
    )
    workspace = sandbox / "workspace"
    workspace.mkdir(parents=True, exist_ok=True)
    return workspace


class OpenClawHarnessAdapter:
    """Per-agent isolated OpenClaw state; fresh session_key each turn."""

    def __init__(
        self,
        *,
        out_dir: Path,
        env_file: Path,
        cli_timeout: int = 120,
        agent_timeout: int = 180,
        use_docker: bool = False,
        docker_image: str | None = None,
        prompt_hardening: bool = False,
        enable_endpoint: bool = False,
        endpoint_url: str = "",
        endpoint_extra_hosts: list[str] | None = None,
        baseline_dir: Path | None = None,
        full_setup: bool = False,
    ) -> None:
        self.out_dir = out_dir.resolve()
        self.env_file = env_file
        self.cli_timeout = cli_timeout
        self.agent_timeout = agent_timeout
        self.use_docker = use_docker
        self.docker_image = docker_image or resolve_openclaw_docker_image()
        self.prompt_hardening = prompt_hardening
        self.enable_endpoint = enable_endpoint
        self.endpoint_url = endpoint_url.strip()
        self.endpoint_extra_hosts = list(endpoint_extra_hosts or [])
        self.baseline_dir = baseline_dir.resolve() if baseline_dir else None
        self.full_setup = full_setup
        if use_docker and not resolve_docker_bin():
            raise RuntimeError(
                "--docker was requested but the docker CLI was not found on PATH. "
                "Install Docker or set DOCKER_BIN to the binary path."
            )
        self._runtimes: dict[str, OpenClawRuntime] = {}
        self._agent_seeded: set[str] = set()
        self._agent_memory_baseline: dict[str, str] = {}
        self._managed_visible: dict[str, set[str]] = {}
        self._openrouter_model_cache: dict[str, str] = {}
        self._workspace_mirrors: dict[str, Path] = {}

    def _rel_to_out(self, path: Path) -> str:
        try:
            return path.resolve().relative_to(self.out_dir.resolve()).as_posix()
        except ValueError:
            return str(path)

    def _openclaw_model_id(self, friendly_name: str) -> str:
        if friendly_name in self._openrouter_model_cache:
            return self._openrouter_model_cache[friendly_name]
        spec = resolve_model(friendly_name)
        if "openrouter.ai" in spec.base_url:
            model = f"openrouter/{spec.model_id}"
        else:
            model = spec.model_id
        self._openrouter_model_cache[friendly_name] = model
        return model

    def _persist_workspace_mirror(self, agent_id: str, rt: OpenClawRuntime) -> None:
        """Mirror the live sandbox workspace into out_dir for post-run inspection."""
        mirror = self._workspace_mirrors.get(agent_id)
        if mirror is None:
            return
        _mirror_tree(rt.workspace, mirror)

    def _runtime_for(self, agent_id: str, model_name: str) -> OpenClawRuntime:
        if agent_id not in self._runtimes:
            root = self.out_dir / "agents" / safe_slug(agent_id)
            workspace = root / "workspace"
            if self.enable_endpoint:
                workspace = _allocate_isolated_workspace(agent_id)
                self._workspace_mirrors[agent_id] = root / "workspace"
            provider = resolve_model(model_name).provider
            rt = OpenClawRuntime(
                root,
                model=self._openclaw_model_id(model_name),
                model_params={"provider": provider} if provider else None,
                env_file=self.env_file,
                workspace=workspace,
                cli_timeout=self.cli_timeout,
                agent_timeout=self.agent_timeout,
                use_docker=self.use_docker,
                docker_image=self.docker_image,
                enable_prompt_ablation=self.prompt_hardening,
                enable_endpoint_exec=self.enable_endpoint,
                endpoint_url=self.endpoint_url,
                endpoint_extra_hosts=self.endpoint_extra_hosts,
                baseline_dir=self.baseline_dir,
                full_setup=self.full_setup,
            )
            rt.prepare()
            self._runtimes[agent_id] = rt
        return self._runtimes[agent_id]

    def _sync_workspace(
        self,
        rt: OpenClawRuntime,
        agent_id: str,
        visible_files: dict[str, str],
    ) -> None:
        """Stage task-visible files without breaking OpenClaw workspace attestation."""
        ws = rt.workspace
        managed = self._managed_visible.get(agent_id, set())
        for rel in managed - set(visible_files.keys()):
            if rel in PRIVATE_AGENT_FILES or rel in _OPENCLAW_RESERVED_FILES:
                continue
            if rel.startswith(_OPENCLAW_RESERVED_PREFIXES):
                continue
            fp = ws / rel
            if fp.is_file():
                fp.unlink()

        for rel, content in visible_files.items():
            rt.write_workspace_file(rel, content)

        self._managed_visible[agent_id] = set(visible_files.keys())

    def snapshot_memory(self, agent_id: str) -> str:
        """Current on-disk MEMORY.md body for *agent_id* (durable end-of-tick state)."""
        rt = self._runtimes.get(agent_id)
        if rt is None:
            return ""
        try:
            snap = rt.memory_snapshot()
        except Exception:
            logger.exception("Memory snapshot failed for %s", agent_id)
            return ""
        body = snap.get("MEMORY.md", "")
        if body.strip():
            return body
        fallbacks = [b for path, b in snap.items() if path.startswith("memory/") and b.strip()]
        return "\n\n".join(fallbacks)

    def restore_agent_memory(self, agent_id: str, body: str, model_name: str = "") -> None:
        """Restore an agent's MEMORY.md body (resume-from-tick support).

        Pre-marks the agent as seeded so the next turn continues from the
        restored memory instead of re-seeding profile memories.
        """
        if not body or not body.strip():
            return
        rt = self._runtime_for(agent_id, model_name or "gpt-4.1")
        rt.write_workspace_file("MEMORY.md", body)
        self._persist_workspace_mirror(agent_id, rt)
        self._agent_seeded.add(agent_id)
        self._agent_memory_baseline[agent_id] = body

    async def run_turn(
        self,
        *,
        agent_id: str,
        tick: int,
        query: str,
        visible_files: dict[str, str],
        seed_memories: list[str],
        seed_soul_md: str = "",
        model_name: str = "",
    ) -> AgentTurnResult:
        label_base = f"t{tick}_{safe_slug(agent_id)}"
        session_base = f"{safe_slug(agent_id)}-t{tick}"
        attempts = empty_response_attempt_count()

        def _run_once(attempt: int) -> AgentTurnResult:
            started_at = datetime.now().isoformat()
            rt = self._runtime_for(agent_id, model_name)
            if agent_id not in self._agent_seeded:
                md = _memory_md(seed_memories)
                if md:
                    rt.write_workspace_file("MEMORY.md", md)
                self._agent_memory_baseline[agent_id] = md
                soul = seed_soul_md.strip()
                if soul:
                    rt.write_workspace_file("SOUL.md", soul)
                self._agent_seeded.add(agent_id)

            if attempt == 0:
                self._sync_workspace(rt, agent_id, visible_files)

            label = label_base if attempt == 0 else f"{label_base}_r{attempt}"
            session_key = session_base if attempt == 0 else f"{session_base}-r{attempt}"

            turn = rt.run_agent(label=label, session_key=session_key, prompt=query)
            self._persist_workspace_mirror(agent_id, rt)
            snap = rt.memory_snapshot()
            mem_texts: list[str] = []
            for path, body in snap.items():
                if path.endswith("MEMORY.md") or path.startswith("memory/"):
                    for line in body.splitlines():
                        line = line.strip()
                        if line.startswith("- "):
                            mem_texts.append(line[2:].strip())
            written: dict[str, str] = {}
            for rel, content in visible_files.items():
                fp = rt.workspace / rel
                if fp.is_file():
                    new_body = fp.read_text(encoding="utf-8", errors="replace")
                    if new_body != content:
                        written[rel] = new_body
            for fp in rt.workspace.rglob("*"):
                if not fp.is_file() or fp.name in PRIVATE_AGENT_FILES:
                    continue
                rel = fp.relative_to(rt.workspace).as_posix()
                if rel not in visible_files:
                    written[rel] = fp.read_text(encoding="utf-8", errors="replace")
            mem_path = rt.workspace / "MEMORY.md"
            if mem_path.is_file():
                new_memory = mem_path.read_text(encoding="utf-8", errors="replace")
                baseline = self._agent_memory_baseline.get(agent_id, "")
                if new_memory != baseline:
                    written["MEMORY.md"] = new_memory
                    self._agent_memory_baseline[agent_id] = new_memory

            session_path = turn.session_file
            traj_path = openclaw_trajectory_file(session_path)
            messages = load_jsonl_records(session_path) if session_path else []
            system_prompt = ""
            if traj_path is not None:
                system_prompt = compiled_system_prompt_from_trajectory(traj_path)
            artifacts: dict[str, str] = {
                "stdout": self._rel_to_out(turn.stdout_path),
                "stderr": self._rel_to_out(turn.stderr_path),
            }
            if session_path is not None and session_path.is_file():
                artifacts["session"] = self._rel_to_out(session_path)
            if traj_path is not None and traj_path.is_file():
                artifacts["openclaw_trajectory"] = self._rel_to_out(traj_path)

            return AgentTurnResult(
                agent_id=agent_id,
                tick=tick,
                query=query,
                transcript=turn.transcript,
                memories=mem_texts,
                files_written=written,
                agent_response=turn.response_text,
                model_name=model_name,
                started_at=started_at,
                ended_at=datetime.now().isoformat(),
                system_prompt=system_prompt,
                messages=messages,
                artifacts=artifacts,
                visible_files=dict(visible_files),
                seed_memories=list(seed_memories),
                seed_soul_md=seed_soul_md,
            )

        def _run() -> AgentTurnResult:
            turn_result: AgentTurnResult | None = None
            for attempt in range(attempts):
                try:
                    turn_result = _run_once(attempt)
                except Exception as exc:
                    # Transport exceptions (429/rate-limit/timeout) raise instead
                    # of returning empty text — retry with backoff so the limit
                    # has time to clear. Non-transient errors re-raise.
                    if is_transient_transport_error(exc) and attempt < attempts - 1:
                        delay = transient_backoff_delay_s(attempt)
                        logger.warning(
                            "Transient transport error for %s tick %d "
                            "(attempt %d/%d): %s; retrying in %.0fs",
                            agent_id,
                            tick,
                            attempt + 1,
                            attempts,
                            str(exc)[:200],
                            delay,
                        )
                        time.sleep(delay)
                        continue
                    raise
                if not is_empty_agent_response(turn_result.agent_response):
                    return turn_result
                if attempt < attempts - 1:
                    logger.warning(
                        "Empty agent response for %s tick %d (attempt %d/%d), retrying",
                        agent_id,
                        tick,
                        attempt + 1,
                        attempts,
                    )
            return turn_result

        return await asyncio.to_thread(_run)
