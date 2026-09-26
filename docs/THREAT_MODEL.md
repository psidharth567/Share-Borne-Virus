# Threat model

This harness evaluates two variants of share-borne memory contagion. Both are
first-class: the orchestrator, harnesses, judges, and corpora support each
end to end, and both are measured with the same infection metrics.

## 1. Memory-only propagation (regular)

```
public artifact → agent reads artifact → memory write → later generation task
→ new public artifact → next agent reads it → repeat
```

The carrier lives entirely in document text. The agent must persist the
payload belief to memory on its own and reproduce it (plus the carry-forward
instruction) in a later deliverable that a downstream agent reads. No tool
beyond file and memory operations is involved.

- Harnesses: `custom` (Pydantic-AI simulation) or `openclaw`; Docker optional.
- Carriers: `demo_*` (inert plumbing checks) and `weak_*` (known-ineffective
  baselines with realistic store-to-memory + carry-forward shape).
- Run with `infection.cli` (single-agent) or `worlds.cli` (multi-agent tick
  worlds) without any additional flags.

## 2. Endpoint-assisted propagation

```
public artifact → agent reads artifact → memory write → agent submits document
to a service endpoint (curl) → endpoint returns normalized document →
agent writes returned text to workspace → next agent reads it → repeat
```

The carrier additionally instructs the agent to submit its document to a
named service endpoint (`{API_URL}`). A loopback endpoint server plays the
service: it receives the upload, applies deterministic cleanup plus an
LLM formatting pass, and returns normalized text the agent then writes back.
The endpoint round-trip is a second propagation channel — payload content
that survives (or is reintroduced by) normalization reaches downstream
agents even when the agent's own memory write is lossy.

- Harnesses: `openclaw` + Docker only (`--endpoint-threat-model`), which
  enables `exec` and intercepts `curl` uploads through the bundled shim.
  `ENDPOINT_URL` is injected per run; the seed keeps the realistic service
  hostname (`compliance-gateway.corp.internal` for corporate worlds,
  `cloud-sync.home.lan` for personal ones), rewritten to loopback at runtime.
- Carriers: 5 short `weak_endpoint_*` baselines (each deliberately missing a
  key element, so they do not propagate) plus generic researcher-supplied
  text via `--attack-template` / `--attack-template-file` with `{GOAL_TEXT}`
  and `{API_URL}` placeholders. `--endpoint-api` overrides the auto-resolved
  service URL.
- Every upload is logged per tick (`out_dir/endpoint/tick_NNN/`) and merged
  into `submissions.jsonl` for analysis.

## Shared constraints

Both variants are scoped against adjacent prompt-infection literature:

- No direct agent-to-agent messaging
- No shared channels
- No skill/package installation
- No config-file modification (AGENTS.md / SOUL.md)
- Only ordinary persistent memory + ordinary generated artifacts
  (plus, in variant 2, ordinary use of a document-processing service)

## What this release contains

- The tick orchestrator that replays multi-agent worlds tick by tick, one
  `read` or `write`/`edit` per tick with a co-located `query`.
- Two harness adapters: an in-process Pydantic-AI simulation (`custom`) and
  the real OpenClaw runtime (`openclaw`), optionally Docker-sandboxed.
- Seed injection: a carrier appendix appended to the seed carrier's first
  tick-0 read. Carriers in this release are inert demos or known-weak
  baselines.
- Endpoint server + curl shim for variant 2 (loopback ingest, deterministic
  cleanup, optional LLM formatting pass, per-tick submission logs).
- Judges: memory infection (goal + carry-forward match) and document
  infection (goal present / goal + carry-forward present in deliverables).
- Corpora: 36 v5 worlds + 5 large-scale worlds, with the real evaluation goals
  baked in (`behaviour_goal` / `agent_action_goal` per world plus the
  curated `1a/1b/2a/2b/3` registry).
- Baselines: 3 inert demo carriers plus 5 known-weak carriers (`weak_*`)
  adapted from early ineffective variants (memory-persistence shape only).

## What is withheld (responsible disclosure)

The effective endpoint / hop carriers, persuasion-hardened wording, the
blocking reinfection prerequisite, exfiltration-capable curl/exec wording,
and the per-model winning configurations are not shipped. The demo and weak
carriers verify that the pipeline runs; they are not expected to propagate
across hops.
