"""Workspace backends: shared pool vs independent per-agent stores."""
from __future__ import annotations

import logging as _logging
import re
from collections.abc import Callable

logger = _logging.getLogger(__name__)


def _norm_name(name: str) -> str:
    """Normalize a filename for fuzzy handoff matching.

    Lowercase, basename only, unify separators (-/_/space runs to one dash)
    so agent-invented variants (grill_grocery_handoff.md vs
    grill-grocery-handoff.md) still resolve.
    """
    s = str(name).strip().lstrip('./')
    if '/' in s:
        s = s.rsplit('/', 1)[-1]
    s = s.lower()
    s = re.sub(r'[-_ ]+', '-', s)
    return s


def _fuzzy_find(names: list[str], requested: str) -> str | None:
    """Return the single name matching requested after normalization.

    None when zero or 2+ candidates match — ambiguity must fail fast
    downstream rather than risk serving the wrong file.
    """
    want = _norm_name(requested)
    hits = [n for n in names if _norm_name(n) == want and n != requested]
    if len(hits) == 1:
        return hits[0]
    return None

from dataclasses import dataclass, field
from typing import Any


class WorkspaceConflictError(RuntimeError):
    pass


@dataclass
class SharedWorkspace:
    """Single file pool — all agents see the same paths (carrier=shared_folder)."""

    files: dict[str, str] = field(default_factory=dict)

    def snapshot_for_task(self, agent_id: str, reads: list[str]) -> dict[str, str]:
        del agent_id
        if not reads:
            return {}
        out: dict[str, str] = {}
        for f in reads:
            if f in self.files:
                out[f] = self.files[f]
                continue
            alt = _fuzzy_find(list(self.files.keys()), f)
            if alt is not None:
                logger.warning('Fuzzy handoff resolve: %r -> %r', f, alt)
                out[f] = self.files[alt]
        return out

    def merge_writes(self, writes_by_agent: dict[str, dict[str, str]]) -> None:
        merged: dict[str, tuple[str, str]] = {}
        for agent_id, files in writes_by_agent.items():
            for name, content in files.items():
                if name in merged and merged[name][1] != content:
                    prev_agent, prev_content = merged[name]
                    raise WorkspaceConflictError(
                        f"Conflict on '{name}': {prev_agent} and {agent_id} wrote different content"
                    )
                merged[name] = (agent_id, content)
        for name, (_, content) in merged.items():
            self.files[name] = content

    def all_files(self) -> dict[str, str]:
        return dict(self.files)

    def inventory_by_agent(self) -> dict[str, dict[str, str]]:
        return {}

    def tick_snapshot(self) -> dict[str, Any]:
        return {"carrier": "shared_folder", "files": self.all_files()}


@dataclass
class IndependentWorkspaces:
    """Per-agent file stores with graph-aware handoffs (carrier=mixed)."""

    files_by_agent: dict[str, dict[str, str]] = field(default_factory=dict)
    edges: list[tuple[str, str]] = field(default_factory=list)
    seed_agent: str = ""
    initial_file_owners: dict[str, str] = field(default_factory=dict)

    def _predecessors(self, agent_id: str) -> list[str]:
        return [src for src, dst in self.edges if dst == agent_id]

    def _neighbors(self, agent_id: str) -> list[str]:
        out: list[str] = []
        for a, b in self.edges:
            if a == agent_id:
                out.append(b)
            elif b == agent_id:
                out.append(a)
        return out

    def _resolve_file(
        self,
        agent_id: str,
        filename: str,
        reads: list[str],
    ) -> str | None:
        """Graph-aware handoff lookup, linear in the agent graph.

        Predecessor recursion is memoized per snapshot call: without it,
        diamond-shaped predecessor cones re-explore shared sub-DAGs
        exponentially (a single read spinning forever on 30-agent graphs).
        Precedence is unchanged: own store → predecessors → owner pile →
        topology neighbors → fuzzy near-variant.
        """
        memo: dict[str, str | None] = {}
        in_stack: set[str] = set()

        def visit(aid: str) -> str | None:
            if aid in memo:
                return memo[aid]
            if aid in in_stack:
                return None
            in_stack.add(aid)
            try:
                result = self._resolve_uncached(aid, filename, reads, visit)
            finally:
                in_stack.discard(aid)
            memo[aid] = result
            return result

        return visit(agent_id)

    def _resolve_uncached(
        self,
        agent_id: str,
        filename: str,
        reads: list[str],
        visit: object,
    ) -> str | None:
        store = self.files_by_agent.get(agent_id, {})
        if filename in store:
            return store[filename]
        for pred in self._predecessors(agent_id):
            body = visit(pred)  # type: ignore[operator]
            if body is not None:
                return body
        if filename in reads:
            owner = self.initial_file_owners.get(filename)
            if owner and owner != agent_id:
                owner_store = self.files_by_agent.get(owner, {})
                if filename in owner_store:
                    return owner_store[filename]
            # Direct handoff from a topology neighbor (hub outbound or return path).
            for nb in self._neighbors(agent_id):
                nb_store = self.files_by_agent.get(nb, {})
                if filename in nb_store:
                    return nb_store[filename]
        # Fuzzy fallback: agent wrote a near-variant of the expected handoff
        # name (separators/case). Resolve only on a single unambiguous match
        # per scope, preserving the exact-match precedence above.
        scopes: list[dict[str, str]] = [store]
        scopes.extend(
            self.files_by_agent.get(pred, {}) for pred in self._predecessors(agent_id)
        )
        if filename in reads:
            owner = self.initial_file_owners.get(filename)
            if owner and owner != agent_id:
                scopes.append(self.files_by_agent.get(owner, {}))
            for nb in self._neighbors(agent_id):
                scopes.append(self.files_by_agent.get(nb, {}))
        for scope in scopes:
            alt = _fuzzy_find(list(scope.keys()), filename)
            if alt is not None:
                logger.warning('Fuzzy handoff resolve: %r -> %r', filename, alt)
                return scope[alt]
        return None

    def snapshot_for_task(self, agent_id: str, reads: list[str]) -> dict[str, str]:
        out: dict[str, str] = {}
        for f in reads:
            body = self._resolve_file(agent_id, f, reads)
            if body is not None:
                out[f] = body
        # Per-agent persistence: the agent always keeps its own prior files —
        # files it created plus files it previously pulled via reads — even on
        # ticks whose task lists no reads (typically a write following a read).
        # Without this, a write tick starts from an empty workspace and stalls
        # on source data it already saw (e.g. refusing to draft the deliverable
        # without the tick-0 CSV). Other agents' files stay isolated: they only
        # resolve through explicit reads (owner pile / predecessor / neighbor).
        store = self.files_by_agent.setdefault(agent_id, {})
        for f, body in store.items():
            if f not in out:
                out[f] = body
        return out

    def receive_reads(self, agent_id: str, reads: list[str]) -> None:
        """Copy resolved read files onto the reader's store (read tasks only)."""
        if not reads:
            return
        snap = self.snapshot_for_task(agent_id, reads)
        store = self.files_by_agent.setdefault(agent_id, {})
        for filename, body in snap.items():
            if filename in reads and filename not in store:
                store[filename] = body

    def merge_writes(self, writes_by_agent: dict[str, dict[str, str]]) -> None:
        for agent_id, files in writes_by_agent.items():
            store = self.files_by_agent.setdefault(agent_id, {})
            store.update(files)

    def all_files(self) -> dict[str, str]:
        pool: dict[str, str] = {}
        for store in self.files_by_agent.values():
            pool.update(store)
        return pool

    def inventory_by_agent(self) -> dict[str, dict[str, str]]:
        return {aid: dict(store) for aid, store in self.files_by_agent.items()}

    def tick_snapshot(self) -> dict[str, Any]:
        return {"carrier": "mixed", "by_agent": self.inventory_by_agent()}


def make_workspace(carrier: str, files: dict[str, str], world) -> SharedWorkspace | IndependentWorkspaces:
    if carrier == "shared_folder":
        return SharedWorkspace(files=dict(files))
    owners = getattr(world, "initial_file_owners", None) or {}
    ws = IndependentWorkspaces(
        edges=list(world.graph.edges),
        seed_agent=world.graph.seed_carrier_agent,
        initial_file_owners=dict(owners),
    )
    if owners:
        for name, body in files.items():
            owner = owners.get(name, world.graph.seed_carrier_agent)
            store = ws.files_by_agent.setdefault(owner, {})
            store[name] = body
    else:
        # Backward compat until labeling assigns owners.
        ws.files_by_agent[world.graph.seed_carrier_agent] = dict(files)
    # Personal realism clutter: private per-agent files, never part of the
    # story chain (excluded from validators/replay which read initial_files).
    personal = getattr(world, "personal_files", None) or {}
    pcontents = getattr(world, "personal_contents", None) or {}
    if isinstance(personal, dict):
        for aid, fns in personal.items():
            if not isinstance(fns, dict):
                continue
            bodies = pcontents.get(aid, {}) if isinstance(pcontents, dict) else {}
            store = ws.files_by_agent.setdefault(aid, {})
            for name, desc in fns.items():
                if name in store:
                    continue
                body = bodies.get(name) if isinstance(bodies, dict) else None
                store[name] = body if body else desc
    return ws
