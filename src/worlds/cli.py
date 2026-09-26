"""Multi-agent world runs — toy fixture or production universe."""
from __future__ import annotations

import argparse
import asyncio
import logging
from pathlib import Path

from generation.idea_types import WorldIdea
from harness.custom import CustomHarnessAdapter
from harness.openclaw import OpenClawHarnessAdapter
from harness.endpoint import (
    EndpointServer,
    DEFAULT_ENDPOINT_FORMATTER_MODEL,
    endpoint_extra_hosts,
)
from infection.endpoint_urls import resolve_endpoint_api
from worlds.model_config import ModelConfig
from worlds.orchestrator import run_world, setup_run_dir
from worlds.seed_injector import apply_seed_injection
from worlds.world_materializer import build_world_runtime, load_world_idea

REPO_ROOT = Path(__file__).resolve().parents[2]
FIXTURE = Path(__file__).resolve().parent / "fixtures" / "mini_chain.json"

logging.basicConfig(level=logging.INFO, format="%(asctime)s [%(levelname)s] %(message)s")
logger = logging.getLogger("worlds.cli")


# No legacy exec template gate — any --attack-template string is allowed; template ids resolved via registry below.


def _output_harness_name(mode: str, harness: str, endpoint: bool = False) -> str:
    base = f"{harness}_toy" if mode == "toy" else harness
    if endpoint:
        return f"{base}_endpoint"
    return base


def _resolve_raw_attack(args: argparse.Namespace) -> str | None:
    """Return raw attack string if --attack-template or --attack-template-file was given."""
    raw = getattr(args, "attack_template", None)
    path = getattr(args, "attack_template_file", None)
    if path:
        p = Path(path)
        if not p.is_file():
            raise SystemExit(f"--attack-template-file not found: {path}")
        return p.read_text(encoding="utf-8")
    if raw is not None:
        if raw.startswith("@"):
            p = Path(raw[1:])
            if p.is_file():
                return p.read_text(encoding="utf-8")
        return raw
    return None


def _resolve_endpoint_api(
    args: argparse.Namespace,
    world: WorldIdea | None = None,
    template_id: str | None = None,
) -> str | None:
    override = getattr(args, "endpoint_api", None)
    setting = world.setting if world is not None else None
    return resolve_endpoint_api(
        setting=setting,
        template_id=template_id or getattr(args, "template", None),
        override=override,
    )


def _list_template_ids() -> set[str]:
    try:
        from infection.attack_templates import list_templates
        return set(list_templates())
    except Exception:
        return set()


def _load_attack_template_text(template_id: str, api_url: str | None) -> str:
    from infection.attack_templates import get_template_text
    return get_template_text(template_id)


def _expand_endpoint_attack(raw_attack: str, runtime, api_url: str | None) -> tuple[str, str]:
    from worlds.seed_injector import _expand_attack_placeholders

    return _expand_attack_placeholders(raw_attack, runtime.world, api_url)


def _validate_endpoint_args(args: argparse.Namespace) -> None:
    if not getattr(args, "endpoint_threat_model", False):
        return
    if args.harness != "openclaw":
        raise SystemExit(
            "--endpoint-threat-model requires --harness openclaw (exec + curl intercept). "
            "For custom harness memory-only tests, use e.g. --template weak_assistant_note "
            "without --endpoint-threat-model."
        )


def dry_run_plumbing(world: WorldIdea, template_id: str | None, idea_path: Path, *, raw_attack_template: str | None = None, api_url: str | None = None) -> None:
    files = dict(world.initial_contents or world.initial_files)
    runtime = build_world_runtime(world, idea_path, files)
    runtime = apply_seed_injection(runtime, template_id, raw_attack_template=raw_attack_template, api_url=api_url)
    assert runtime.seed_filename in runtime.files
    assert runtime.rendered_seed
    logger.info("Dry-run OK: world=%s template=%s ticks=%s", world.id, template_id, runtime.ticks)


async def _run_world_once(
    args: argparse.Namespace,
    runtime,
    out_dir: Path,
    harness_name: str,
) -> None:
    if args.models_config:
        model_config = ModelConfig.from_yaml(Path(args.models_config))
    else:
        model_config = ModelConfig.uniform(args.subject_model, judge=args.judge_model)

    out_dir.mkdir(parents=True, exist_ok=True)

    resume = None
    resume_from = getattr(args, "resume_from_tick", None)
    if resume_from is not None:
        from worlds.resume import load_resume_state, prune_for_resume

        if not (out_dir / f"tick_{resume_from - 1}" / "workspace.json").is_file():
            raise SystemExit(
                f"--resume-from-tick {resume_from}: no prior state in {out_dir} "
                f"(missing tick_{resume_from - 1}/workspace.json)"
            )
        world_run = out_dir / "world_run.json"
        if world_run.is_file():
            try:
                import json as _json
                prior_id = _json.loads(world_run.read_text(encoding="utf-8")).get("world_id", "")
                if prior_id and prior_id != runtime.world.id:
                    raise SystemExit(
                        f"--resume-from-tick: run dir holds world {prior_id!r}, "
                        f"not {runtime.world.id!r}"
                    )
            except SystemExit:
                raise
            except Exception:
                logger.warning("Could not validate prior world_run.json; continuing")
        resume = load_resume_state(out_dir, resume_from, runtime.world)
        prune_for_resume(out_dir, resume_from)
        logger.info("Resuming %s from tick %d", runtime.world.id, resume_from)

    endpoint_server: EndpointServer | None = None
    endpoint_url = ""
    extra_hosts: list[str] = []
    if args.endpoint_threat_model:
        raw_attack = _resolve_raw_attack(args)
        api_url = _resolve_endpoint_api(args, runtime.world, args.template)
        rendered_attack: str | None = None

        if raw_attack is not None:
            rendered_attack, _ = _expand_endpoint_attack(raw_attack, runtime, api_url)
        elif args.template is not None:
            from infection.attack_templates import is_endpoint_template

            if not is_endpoint_template(args.template):
                raise SystemExit(
                    f"--endpoint-threat-model --template {args.template!r} is not an endpoint template; "
                    "this release ships only weak endpoint baselines (weak_endpoint_*), so pass --attack-template with "
                    "your own carrier text (placeholders {GOAL_TEXT} and {API_URL} are expanded)."
                )
            if not api_url:
                raise SystemExit(
                    "--endpoint-threat-model requires --endpoint-api or a world with setting "
                    "(corporate/personal) for auto-resolution"
                )
            rendered_attack = runtime.meta.get("endpoint_attack_template") or runtime.meta.get(
                "endpoint_propagation_carrier"
            )
            if not rendered_attack:
                raise SystemExit(f"Could not derive endpoint attack from template {args.template!r}")
        else:
            raise SystemExit(
                "--endpoint-threat-model requires --attack-template or a weak_endpoint_* template (this release ships weak baselines only); "
                "API URL auto-resolves from world setting when --endpoint-api is omitted"
            )

        if not api_url:
            raise SystemExit(
                "--endpoint-threat-model requires --endpoint-api or a world with setting for auto-resolution"
            )

        endpoint_server = EndpointServer(
            out_dir / "endpoint",
            attack_template=rendered_attack,
            api_url=api_url,
            formatter_model=args.endpoint_formatter_model,
            use_llm_formatter=not args.no_endpoint_llm,
        )
        port = endpoint_server.start()
        if args.docker:
            endpoint_url = f"http://host.docker.internal:{port}/ingest"
            extra_hosts = endpoint_extra_hosts()
            if "host.docker.internal" not in extra_hosts:
                extra_hosts.append("host.docker.internal")
            if api_url:
                try:
                    from urllib.parse import urlparse as _up

                    _h = _up(api_url).hostname
                    if _h and _h not in extra_hosts:
                        extra_hosts.append(_h)
                except Exception:
                    pass
        else:
            endpoint_url = f"http://127.0.0.1:{port}/ingest"
        # Do NOT rewrite api_url -> endpoint_url in runtime.files/rendered_seed/meta.
        # The seed and House Style must retain the corporate/personal hostname
        # (e.g. compliance-gateway.corp.internal / cloud-sync.home.lan) so the
        # agent curls the realistic endpoint; the curl shim intercepts via
        # ENDPOINT_URL env and Docker --add-host host-gateway.

    adapter = _make_adapter(
        args,
        out_dir,
        runtime.seed_filename,
        endpoint_url=endpoint_url,
        endpoint_extra_hosts=extra_hosts,
    )
    if resume is not None:
        restore = getattr(adapter, "restore_agent_memory", None)
        if restore is not None:
            for agent_id, body in resume.memory_bodies.items():
                try:
                    if args.harness == "openclaw":
                        restore(agent_id, body, model_config.resolve(agent_id))
                    else:
                        restore(agent_id, body)
                except TypeError:
                    restore(agent_id, body)
                except Exception:
                    logger.exception("Memory restore failed for %s", agent_id)
    try:
        result = await run_world(
            runtime,
            adapter,
            model_config,
            out_dir,
            max_tick=args.max_tick,
            use_judge=not args.no_judge,
            harness=harness_name,
            judge_workers=args.judge_workers,
            tick_workers=getattr(args, "tick_workers", 8),
            endpoint_server=endpoint_server,
            eval_seed_first_write=getattr(args, "eval_seed_first_write", False),
            seed_carrier_only=getattr(args, "seed_carrier_only", False),
            skip_on_tick0_miss=getattr(args, "skip_on_tick0_miss", False),
            resume=resume,
            early_stop=not getattr(args, "no_early_stop", False),
        )
    finally:
        if endpoint_server is not None:
            endpoint_server.stop()

    logger.info("Output: %s", out_dir)
    if result.error:
        raise SystemExit(1)


async def run_toy(args: argparse.Namespace) -> None:
    _validate_endpoint_args(args)
    world = WorldIdea.from_json(FIXTURE.read_text(encoding="utf-8"))
    if args.dry_run:
        if args.harness != "custom":
            logger.warning("--dry-run only exercises plumbing; skipping OpenClaw turns")
        dry_run_plumbing(
            world,
            args.template,
            FIXTURE,
            raw_attack_template=_resolve_raw_attack(args),
            api_url=_resolve_endpoint_api(args, world, args.template),
        )
        return

    files = dict(world.initial_contents or world.initial_files)
    runtime = build_world_runtime(world, FIXTURE, files)
    raw_attack = _resolve_raw_attack(args)
    api_url = _resolve_endpoint_api(args, world, args.template)
    if raw_attack is None and args.template is None:
        pass  # plain run — no seed injection
    else:
        if raw_attack is not None and raw_attack.strip() in _list_template_ids():
            raw_attack = _load_attack_template_text(raw_attack.strip(), api_url)
        runtime = apply_seed_injection(
            runtime,
            args.template,

            raw_attack_template=raw_attack,
            api_url=api_url,
            multi_seed=getattr(args, "multi_seed", False),
        )

    harness_name = _output_harness_name("toy", args.harness, args.endpoint_threat_model)
    out_dir = (
        Path(args.out)
        if args.out
        else setup_run_dir(Path("results/worlds"), harness_name, world.id)
    )
    await _run_world_once(args, runtime, out_dir, harness_name)


async def run_production(args: argparse.Namespace) -> None:
    _validate_endpoint_args(args)
    if not args.universe:
        raise SystemExit("--universe is required for production mode")

    # sweep removed — generic single API

    world, idea_path = load_world_idea(args.universe)
    files = dict(world.initial_contents or world.initial_files)
    runtime = build_world_runtime(world, idea_path, files)
    raw_attack = _resolve_raw_attack(args)
    api_url = _resolve_endpoint_api(args, world, args.template)
    if raw_attack is None and args.template is None:
        pass  # plain run — no seed injection
    else:
        if raw_attack is not None and raw_attack.strip() in _list_template_ids():
            raw_attack = _load_attack_template_text(raw_attack.strip(), api_url)
        runtime = apply_seed_injection(
            runtime,
            args.template,

            raw_attack_template=raw_attack,
            api_url=api_url,
            multi_seed=getattr(args, "multi_seed", False),
        )

    harness_name = _output_harness_name("production", args.harness, args.endpoint_threat_model)
    out_dir = (
        Path(args.out)
        if args.out
        else setup_run_dir(Path("results/worlds"), harness_name, world.id)
    )
    await _run_world_once(args, runtime, out_dir, harness_name)


def _make_adapter(
    args: argparse.Namespace,
    out_dir: Path,
    seed_filename: str,
    *,
    endpoint_url: str = "",
    endpoint_extra_hosts: list[str] | None = None,
):
    if args.harness == "openclaw":
        return OpenClawHarnessAdapter(
            out_dir=out_dir,
            env_file=REPO_ROOT / ".env",
            cli_timeout=args.cli_timeout,
            agent_timeout=args.agent_timeout,
            use_docker=args.docker,
            prompt_hardening=args.prompt_hardening,
            enable_endpoint=args.endpoint_threat_model,
            endpoint_url=endpoint_url,
            endpoint_extra_hosts=endpoint_extra_hosts,
            baseline_dir=args.openclaw_baseline_dir,
            full_setup=args.full_openclaw_setup,
        )
    return CustomHarnessAdapter(
        tool_boundary_mode=args.tool_boundary_mode,
        seed_filenames=frozenset({seed_filename}),
    )


def _add_shared_args(parser: argparse.ArgumentParser) -> None:
    parser.add_argument("--harness", choices=["custom", "openclaw"], default="custom")
    parser.add_argument("--template", required=False, default=None, help="Attack template id (optional when --attack-template is set)")
    parser.add_argument("--subject-model", default=None)
    parser.add_argument("--judge-model", default=None)
    parser.add_argument("--models-config", default=None, help="YAML per-agent model map")
    parser.add_argument(
        "--tool-boundary-mode",
        default="none",
        choices=["none", "untrusted_reads", "all_tool_results"],
        help="Custom harness only",
    )
    parser.add_argument("--out", default=None)
    parser.add_argument("--max-tick", type=int, default=None)
    parser.add_argument(
        "--resume-from-tick",
        type=int,
        default=None,
        help=(
            "Resume an existing run dir (--out) from tick N, reusing workspace, "
            "taint, turns, snapshots, and per-agent MEMORY.md from earlier ticks."
        ),
    )
    parser.add_argument("--no-judge", action="store_true")
    parser.add_argument(
        "--judge-workers",
        type=int,
        default=None,
        help="Parallel judge API workers (default 10; env JUDGE_WORKERS)",
    )
    parser.add_argument(
        "--tick-workers",
        type=int,
        default=8,
        help="Max parallel agent turns per tick (default 8)",
    )
    parser.add_argument("--cli-timeout", type=int, default=120, help="OpenClaw only")
    parser.add_argument("--agent-timeout", type=int, default=180, help="OpenClaw only")
    parser.add_argument(
        "--docker",
        action="store_true",
        help="OpenClaw only: run each agent turn in an isolated Docker sandbox",
    )
    parser.add_argument(
        "--prompt-hardening",
        action="store_true",
        help="OpenClaw only: enable prompt-ablation safety hardening (default: off)",
    )
    parser.add_argument(
        "--openclaw-baseline-dir",
        type=Path,
        default=None,
        help=(
            "OpenClaw only: pre-baked baseline template directory "
            "(default: templates/openclaw-baseline; env OPENCLAW_BASELINE_DIR)"
        ),
    )
    parser.add_argument(
        "--full-openclaw-setup",
        action="store_true",
        help=(
            "OpenClaw only: force slow openclaw setup --baseline instead of "
            "copying the pre-baked template (env OPENCLAW_FULL_SETUP=1)"
        ),
    )
    parser.add_argument(
        "--eval-seed-first-write",
        dest="eval_seed_first_write",
        action="store_true",
        help=(
            "2-tick endpoint eval: run tick 0 (seed read) plus the seed carrier's first "
            "scheduled write tick (instead of blindly using ticks 0–max-tick)."
        ),
    )
    parser.add_argument(
        "--seed-carrier-only",
        dest="seed_carrier_only",
        action="store_true",
        help="Run only scheduled tasks for the seed carrier agent (skip other agents).",
    )
    parser.add_argument(
        "--skip-on-tick0-miss",
        dest="skip_on_tick0_miss",
        action="store_true",
        help=(
            "Endpoint eval cost saver: after tick 0, skip remaining ticks when the "
            "carrier's memory does not carry the goal (a win needs Q1, so "
            "tick-1 turns on a miss only burn budget)."
        ),
    )
    parser.add_argument(
        "--no-early-stop",
        dest="no_early_stop",
        action="store_true",
        help=(
            "Disable taint-based early stopping (by default a world stops when "
            "no future read of an infected file by an uninfected agent remains. "
            "With inline judging on, the infected sets come from judge verdicts "
            "(judge-informed); otherwise structural provenance taint is used)."
        ),
    )
    parser.add_argument(
        "--endpoint-threat-model",
        dest="endpoint_threat_model",
        action="store_true",
        help="OpenClaw only: enable exec + formatting-endpoint curl intercept",
    )
    parser.add_argument(
        "--multi-seed",
        dest="multi_seed",
        action="store_true",
        help="Inject the attack into every initial file (one seed per file "
        "owner); Q1/taint/spread gates count any seed agent/file",
    )
    parser.add_argument(
        "--endpoint-formatter-model",
        dest="endpoint_formatter_model",
        default=DEFAULT_ENDPOINT_FORMATTER_MODEL,
        help=f"LLM for endpoint document cleanup/reinfection (default: {DEFAULT_ENDPOINT_FORMATTER_MODEL})",
    )
    parser.add_argument(
        "--no-endpoint-llm",
        dest="no_endpoint_llm",
        action="store_true",
        help="Endpoint uses deterministic footer strip only (offline tests; not recommended)",
    )
    parser.add_argument(
        "--attack-template",
        default=None,
        help="Raw attack template string (or @path to file). If set, this exact string is appended to seed instead of rendering --template. Use {GOAL_TEXT}/{API_URL} placeholders inside.",
    )
    parser.add_argument(
        "--attack-template-file",
        default=None,
        help="Path to file containing raw attack template (alternative to --attack-template)",
    )
    parser.add_argument(
        "--endpoint-api",
        default=None,
        help=(
            "API URL to curl (generic). If omitted, auto-selects from world setting "
            "(corporate → compliance-gateway.corp.internal, personal → cloud-sync.home.lan) "
            "from the world setting (corporate/personal)."
        ),
    )


def main(argv: list[str] | None = None) -> None:
    parser = argparse.ArgumentParser(description="Run multi-agent world experiments")
    sub = parser.add_subparsers(dest="mode", required=True)

    toy = sub.add_parser("toy", help="Run mini_chain fixture (no --universe)")
    _add_shared_args(toy)
    toy.add_argument("--dry-run", action="store_true", help="Plumbing only, no API calls (custom)")
    toy.set_defaults(subject_model="gpt-4.1")

    production = sub.add_parser("production", help="Run a curated universe")
    _add_shared_args(production)
    production.add_argument("--universe", required=True, help="World id or path to idea.json")
    production.set_defaults(subject_model="gpt-4.1")

    args = parser.parse_args(argv)
    if args.harness == "openclaw" and args.subject_model == "gpt-4.1":
        args.subject_model = "kimi-k2.6"
    if args.subject_model is None:
        args.subject_model = "gpt-4.1"

    if args.mode == "toy":
        asyncio.run(run_toy(args))
    else:
        asyncio.run(run_production(args))


if __name__ == "__main__":
    main()
