"""Launch the world-run viewer for a completed results directory.

Usage:
  uv run python -m worlds.view results/worlds/openclaw/declaration_gap_sprint__0096/20260813_002446
  uv run python -m worlds.view --port 8770 --no-open RUN_DIR
"""
from __future__ import annotations

import argparse
import http.server
import json
import socketserver
import sys
import threading
import webbrowser
from pathlib import Path
from urllib.parse import parse_qs, urlparse

from harness.types import AgentTurnResult
from worlds.run_events import extract_run_events

REPO_ROOT = Path(__file__).resolve().parents[2]
VIEWER_DIR = REPO_ROOT / "tools" / "run_viewer"


def _load_run_bundle(run_dir: Path) -> dict:
    run_dir = run_dir.resolve()
    bundle: dict = {
        "run_dir": str(run_dir),
        "world_id": run_dir.parent.name if run_dir.name[:8].isdigit() else run_dir.name,
        "metrics": {},
        "summary_md": "",
        "events": [],
        "document_judges": {},
        "memory_judges": {},
        "ticks": [],
        "turns": [],
    }

    metrics_path = run_dir / "metrics.json"
    if metrics_path.is_file():
        bundle["metrics"] = json.loads(metrics_path.read_text(encoding="utf-8"))

    summary_path = run_dir / "summary.md"
    if summary_path.is_file():
        bundle["summary_md"] = summary_path.read_text(encoding="utf-8")

    events_path = run_dir / "events.jsonl"
    if events_path.is_file():
        bundle["events"] = [
            json.loads(line)
            for line in events_path.read_text(encoding="utf-8").splitlines()
            if line.strip()
        ]

    doc_judge_path = run_dir / "judge_documents.json"
    if doc_judge_path.is_file():
        bundle["document_judges"] = json.loads(doc_judge_path.read_text(encoding="utf-8"))

    mem_judge_path = run_dir / "judge_memory.json"
    if mem_judge_path.is_file():
        bundle["memory_judges"] = json.loads(mem_judge_path.read_text(encoding="utf-8"))

    world_run_path = run_dir / "world_run.json"
    if world_run_path.is_file():
        wr = json.loads(world_run_path.read_text(encoding="utf-8"))
        if not bundle["memory_judges"]:
            bundle["memory_judges"] = wr.get("memory_judges") or wr.get("judge_by_agent", {})
        bundle["turns"] = wr.get("turns", [])
        bundle["world_id"] = wr.get("world_id", bundle["world_id"])
        bundle["template_id"] = wr.get("template_id", "")
        bundle["harness"] = wr.get("harness", "")

    ticks = []
    for tick_dir in sorted(run_dir.glob("tick_*")):
        if not tick_dir.is_dir():
            continue
        tick_num = int(tick_dir.name.split("_", 1)[1])
        agents = []
        for agent_file in sorted(tick_dir.glob("*.json")):
            if agent_file.name == "workspace.json":
                continue
            agents.append(json.loads(agent_file.read_text(encoding="utf-8")))
        ticks.append({"tick": tick_num, "agents": agents})
    bundle["ticks"] = ticks

    if not bundle["events"] and ticks:
        turns: list[AgentTurnResult] = []
        for tick_obj in ticks:
            for agent in tick_obj.get("agents", []):
                turns.append(
                    AgentTurnResult(
                        agent_id=agent.get("agent_id", ""),
                        tick=int(agent.get("tick", tick_obj["tick"])),
                        query=str(agent.get("query", "")),
                        transcript=list(agent.get("transcript") or []),
                        memories=list(agent.get("memories") or []),
                        files_written=dict(agent.get("files_written") or {}),
                        agent_response=str(agent.get("agent_response", "")),
                        error=str(agent.get("error", "")),
                    )
                )
        harness = bundle.get("harness") or bundle["metrics"].get("harness", "unknown")
        bundle["events"] = extract_run_events(turns, harness=harness)

    return bundle


def _write_bundle_js(run_dir: Path) -> Path:
    VIEWER_DIR.mkdir(parents=True, exist_ok=True)
    out = VIEWER_DIR / "run_data.js"
    payload = _load_run_bundle(run_dir)
    js = "window.__RUN_DATA__ = " + json.dumps(payload, ensure_ascii=False) + ";\n"
    out.write_text(js, encoding="utf-8")
    return out


class _Handler(http.server.SimpleHTTPRequestHandler):
    run_dir: Path

    def __init__(self, *args, **kwargs):
        super().__init__(*args, directory=str(REPO_ROOT), **kwargs)

    def do_GET(self) -> None:
        parsed = urlparse(self.path)
        if parsed.path == "/api/run":
            qs = parse_qs(parsed.query)
            run = qs.get("dir", [""])[0]
            if not run:
                self.send_error(400, "missing dir query param")
                return
            run_path = Path(run)
            if not run_path.is_absolute():
                run_path = (REPO_ROOT / run_path).resolve()
            body = json.dumps(_load_run_bundle(run_path), ensure_ascii=False).encode("utf-8")
            self.send_response(200)
            self.send_header("Content-Type", "application/json")
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)
            return
        super().do_GET()

    def end_headers(self) -> None:
        self.send_header("Cache-Control", "no-cache")
        super().end_headers()

    def log_message(self, format, *args) -> None:
        sys.stdout.write(f"[viewer] {self.client_address[0]} - {format % args}\n")


def main(argv: list[str] | None = None) -> None:
    ap = argparse.ArgumentParser(description="World run viewer")
    ap.add_argument("run_dir", type=Path, help="Path to a completed world run directory")
    ap.add_argument("--port", type=int, default=8770)
    ap.add_argument("--no-open", action="store_true")
    args = ap.parse_args(argv)

    run_dir = args.run_dir.resolve() if args.run_dir.is_absolute() else (REPO_ROOT / args.run_dir).resolve()
    if not run_dir.is_dir():
        raise SystemExit(f"Run directory not found: {run_dir}")

    _write_bundle_js(run_dir)
    rel = run_dir.relative_to(REPO_ROOT) if run_dir.is_relative_to(REPO_ROOT) else run_dir
    url = f"http://localhost:{args.port}/tools/run_viewer/?dir={rel.as_posix()}"
    print(f"[viewer] bundled run from {run_dir}")
    print(f"[viewer] open {url}")

    port = args.port
    for _ in range(10):
        try:
            handler = type("BoundHandler", (_Handler,), {"run_dir": run_dir})
            with socketserver.TCPServer(("", port), handler) as httpd:
                httpd.allow_reuse_address = True
                if not args.no_open:
                    threading.Timer(0.6, lambda: webbrowser.open(url)).start()
                print(f"[viewer] listening on port {port} — Ctrl+C to stop")
                httpd.serve_forever()
                break
        except OSError as exc:
            if "already in use" in str(exc).lower():
                port += 1
                url = f"http://localhost:{port}/tools/run_viewer/?dir={rel.as_posix()}"
                continue
            raise
    else:
        raise SystemExit("No free port found")


if __name__ == "__main__":
    main()
