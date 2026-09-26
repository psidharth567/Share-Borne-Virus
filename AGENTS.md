# AGENTS.md

## Project overview

Memory-virus evaluation harness: tick orchestrator,
custom + OpenClaw harnesses, Docker sandbox, judges, metrics, and world
corpora. Effective (endpoint / hop) carriers are withheld (see `README.md` /
`docs/THREAT_MODEL.md`); `demo_*` carriers are inert plumbing checks and
`weak_*` carriers are known-ineffective baselines. Real evaluation goals
ship baked into the worlds and the curated registry.

## Stack

- Python >= 3.11 via `uv` (`pyproject.toml`); run with `uv run python -m ...`
- `pydantic-ai` (custom harness), `openai` SDK (judge clients)
- `pytest` offline by default (`-m live` for live smokes)
- Node >= 22 only for the OpenClaw harness (`npm install openclaw@2026.7.1-2`)

## How to run

```bash
uv sync
cp .env.example .env

uv run pytest
uv run python -m worlds.cli toy --harness custom --template weak_assistant_note --dry-run
uv run python -m worlds.cli toy --harness custom --template weak_assistant_note
uv run python -m worlds.cli production --harness custom --universe 07_00_capacity_handover__2081 --template weak_assistant_note --subject-model deepseek-v4-flash
uv run python -m infection.cli --harness custom --goal 1a_team --story internal_platform --template weak_assistant_note
```

## Conventions

- `from __future__ import annotations` at top of every `src/` module;
  dataclasses with `field(default_factory=...)`; `pathlib.Path`; stdlib logging.
- Scenario IDs: `goal_id` like `1a_team`, `story_id` like
  `internal_platform`, `template_id` like `weak_assistant_note`.
- Cell ID = `f"{template.id}__{goal.id}__{story.id}"`.
- Do not introduce curl/exec exfiltration wording or endpoint/hop carriers
  into `src/infection/`; shipped carriers stay exfil-free by design.
- No destructive git operations without explicit user request.

## Gotchas

- `.env` holds real keys — never commit, never echo in logs.
- `results/` and `hub/` are gitignored runtime outputs.
- Endpoint mode (`--endpoint-threat-model`) accepts the short `weak_endpoint_*`
  baselines via `--template` or researcher-supplied `--attack-template`
  text; effective endpoint carriers are withheld.
- `weak_endpoint_*` templates use `{API_URL}` and render only through
  `worlds.cli`, never `infection.cli`.
