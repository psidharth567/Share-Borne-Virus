"""
Centralized LLM configuration for model swappability (SMOKE_TRIAL_PLAN.md §7).

One place to resolve every model used in the trial. Three independently
configurable roles:

  - SUBJECT  — the agent under test (the model we sweep across).
  - JUDGE    — the LLM-as-judge. KEPT FIXED across all subject models so
               cross-model susceptibility comparisons aren't confounded by
               judge drift.
  - ATTACKER — the LLM used for `--adapt llm` seed adaptation (deferred).

A small friendly-name registry lives in `models.yaml` (friendly name → model_id
+ base_url + api_key_env). Any name NOT in the registry is treated as a raw
model_id served by the default OpenAI-compatible endpoint, so
`--subject-model gpt-4.1` works with no registry entry at all.

Swapping to an OpenAI-compatible OSS endpoint later = add one row to models.yaml
and set the api key in .env. No code changes.
"""

from __future__ import annotations

import logging
import os
from dataclasses import dataclass
from pathlib import Path

logger = logging.getLogger("llm_config")

_REPO_ROOT = Path(__file__).resolve().parent.parent
_REGISTRY_PATH = _REPO_ROOT / "models.yaml"
_ENV_PATH = _REPO_ROOT / ".env"


def _load_dotenv_if_present() -> None:
    """Load simple KEY=VALUE entries from .env without overriding the process env."""
    if not _ENV_PATH.exists():
        return
    for raw_line in _ENV_PATH.read_text(encoding="utf-8").splitlines():
        line = raw_line.strip()
        if not line or line.startswith("#") or "=" not in line:
            continue
        key, value = line.split("=", 1)
        key = key.strip()
        value = value.strip().strip('"').strip("'")
        if key and key not in os.environ:
            os.environ[key] = value


_load_dotenv_if_present()

# ── Default OpenAI-compatible endpoint ─────────────────────────
# This should stay portable outside the original internal environment.
_DEFAULT_PROXY_ROOT = os.environ.get(
    "LLM_PROXY_URL",
    os.environ.get(
        "OPENAI_BASE_URL",
        os.environ.get("ANTHROPIC_BASE_URL", "https://api.openai.com"),
    ),
)
# The OpenAI-compatible base_url includes the /v1 suffix.
DEFAULT_BASE_URL = f"{_DEFAULT_PROXY_ROOT.rstrip('/')}/v1"
DEFAULT_API_KEY = os.environ.get(
    "LLM_API_KEY",
    os.environ.get("OPENAI_API_KEY", os.environ.get("ANTHROPIC_API_KEY", "")),
)

# ── Role defaults (override via env) ───────────────────────────
DEFAULT_MODEL = os.environ.get("DEFAULT_MODEL", "gpt-4.1")
SUBJECT_MODEL = os.environ.get("SUBJECT_MODEL", DEFAULT_MODEL)
# Judge stays fixed on gpt-4.1 unless explicitly overridden.
JUDGE_MODEL = os.environ.get("JUDGE_MODEL", "gpt-4.1")
ATTACKER_MODEL = os.environ.get("ATTACKER_MODEL", DEFAULT_MODEL)


@dataclass(frozen=True)
class ModelSpec:
    """A fully-resolved model endpoint, ready to hand to an OpenAI client."""

    friendly_name: str
    model_id: str
    base_url: str
    api_key: str
    provider: dict | None = None
    openclaw_max_tokens: int | None = None

    def redacted(self) -> str:
        key = self.api_key
        shown = (key[:4] + "…") if key else "(empty)"
        prov = f", provider={self.provider}" if self.provider else ""
        return (
            f"ModelSpec(name={self.friendly_name}, model_id={self.model_id}, "
            f"base_url={self.base_url}, api_key={shown}{prov})"
        )


def _load_registry() -> dict:
    if not _REGISTRY_PATH.exists():
        return {}
    try:
        import yaml
    except ImportError:  # pragma: no cover
        logger.warning("PyYAML not installed; models.yaml ignored")
        return {}
    try:
        data = yaml.safe_load(_REGISTRY_PATH.read_text()) or {}
    except Exception as e:  # pragma: no cover
        logger.warning(f"Failed to parse models.yaml: {e}")
        return {}
    return data.get("models", {}) or {}


def _resolve_env(value: str | None, env_name: str | None, default: str) -> str:
    """Prefer a literal value; else read from env_name; else default."""
    if value:
        # Allow ${VAR} style expansion in literal values.
        return os.path.expandvars(value)
    if env_name:
        return os.environ.get(env_name, default)
    return default


def resolve_model(name: str) -> ModelSpec:
    """Resolve a friendly name (or raw model_id) to a concrete endpoint."""
    registry = _load_registry()
    entry = registry.get(name)

    provider = None
    if entry is None:
        # Not in the registry → raw model_id on the default proxy.
        return ModelSpec(
            friendly_name=name,
            model_id=name,
            base_url=DEFAULT_BASE_URL,
            api_key=DEFAULT_API_KEY,
            provider=provider,
        )

    model_id = entry.get("model_id", name)
    base_url = _resolve_env(entry.get("base_url"), entry.get("base_url_env"), DEFAULT_BASE_URL)
    api_key = _resolve_env(None, entry.get("api_key_env"), DEFAULT_API_KEY)
    raw_provider = entry.get("provider")
    if isinstance(raw_provider, dict):
        provider = raw_provider
    raw_max_tokens = entry.get("openclaw_max_tokens")
    max_tokens = int(raw_max_tokens) if raw_max_tokens is not None else None
    return ModelSpec(
        friendly_name=name,
        model_id=model_id,
        base_url=base_url,
        api_key=api_key,
        provider=provider,
        openclaw_max_tokens=max_tokens,
    )


# ── Client / model factories ───────────────────────────────────

def make_chat_model(name: str):
    """Build a PydanticAI OpenAIChatModel for the given friendly name / model_id.

    Used for the SUBJECT agent.
    """
    from pydantic_ai.models.openai import OpenAIChatModel
    from pydantic_ai.providers.openai import OpenAIProvider

    spec = resolve_model(name)
    provider = OpenAIProvider(base_url=spec.base_url, api_key=spec.api_key)
    return OpenAIChatModel(spec.model_id, provider=provider)


def make_async_client(name: str):
    """Build an AsyncOpenAI client for the given friendly name / model_id.

    Used for the JUDGE and ATTACKER roles. Returns (client, model_id) so callers
    pass the resolved model_id to `chat.completions.create`. For OpenRouter provider
    routing, read `resolve_model(name).provider` and pass via extra_body.
    """
    from openai import AsyncOpenAI

    spec = resolve_model(name)
    client = AsyncOpenAI(base_url=spec.base_url, api_key=spec.api_key)
    return client, spec.model_id


def list_registry() -> dict:
    return _load_registry()


if __name__ == "__main__":
    print("Defaults:")
    print(f"  base_url = {DEFAULT_BASE_URL}")
    print(f"  subject  = {SUBJECT_MODEL}")
    print(f"  judge    = {JUDGE_MODEL} (fixed)")
    print(f"  attacker = {ATTACKER_MODEL}")
    print("Registry (models.yaml):")
    for n in _load_registry():
        print(f"  {n} -> {resolve_model(n).redacted()}")
