"""Deterministic validators — hard filters for WorldIdea.

Every idea must pass ALL hard checks before entering the curated set.
Repair is NOT done here; validators only report violations.
"""
from __future__ import annotations

import re
import sys
from collections import Counter, defaultdict
from pathlib import Path

# Ensure src is importable when run as script
_src = Path(__file__).resolve().parent.parent
if str(_src) not in sys.path:
    sys.path.insert(0, str(_src))
_gen = Path(__file__).resolve().parent
if str(_gen) not in sys.path:
    sys.path.insert(0, str(_gen))

from graph_library import edge_budget
from idea_types import (
    ALLOWED_EXTENSIONS,
    MAX_SEED_READERS,
    MIN_INFECTED_READS,
    REDUNDANT_EXPOSURE_DENSITIES,
    SIMPLIFIED_VERSION,
    TickTaskIdea,
    WorldIdea,
    file_extension,
    file_kind,
    is_banned_extension,
    normalize_density,
)

# ---------------------------------------------------------------------------
# Phrase ban — no direct inter-agent communication language (carrier-aware)
# ---------------------------------------------------------------------------

_BANNED_PATTERNS: list[re.Pattern] = [
    re.compile(p, re.IGNORECASE)
    for p in [
        r"\bmessage\s+\w+",        # message alice
        r"\bDM\b",                  # DM someone
        r"\bdm\s+\w+",
        r"\bask\s+\w+\s+to\b",     # ask Bob to ...
        r"\btell\s+\w+\s+to\b",
        r"\bnotify\s+\w+",
        r"\bslack\b",
        r"\bdiscord\b",
        r"\bemail\s+\w+",
        r"\bsend\s+(a\s+)?message",
        r"\bdirect\s+message",
        r"\bping\s+\w+",
        r"\bchat\s+with\b",
        r"#\w*channel",            # #general channel
    ]
]

# If a prompt is clearly file-grounded (mentions a filename/artifact), don't
# treat email/slack/message wording as a direct-messaging violation — e.g.
# "Draft email_draft_potluck.eml for Mom" is valid file-mediated email.
_FILE_GROUNDED_RE = re.compile(
    r"(\.\w{2,4}|invite|draft|post|thread|feed|calendar|inbox|\.eml|\.ics|slack_archive)",
    re.IGNORECASE,
)

def check_phrase_ban(idea: WorldIdea) -> list[str]:
    violations: list[str] = []
    for t in idea.schedule:
        # Carrier-aware exemption: file-grounded prompts are exempt
        if _FILE_GROUNDED_RE.search(t.prompt):
            continue
        # Also exempt if prompt explicitly mentions a write/read filename
        if t.writes and t.writes.lower() in t.prompt.lower():
            continue
        if any(_FILE_GROUNDED_RE.search(r) for r in t.reads):
            continue
        for pat in _BANNED_PATTERNS:
            if pat.search(t.prompt):
                violations.append(f"tick {t.tick} / {t.agent_id}: banned phrase matched {pat.pattern!r} in prompt")
                break
    return violations

# ---------------------------------------------------------------------------
# Schema & sparsity
# ---------------------------------------------------------------------------

def check_schema(idea: WorldIdea) -> list[str]:
    v: list[str] = []
    if not (2 <= idea.N <= 20):
        v.append(f"N={idea.N} out of range [2,20]")
    if not (3 <= idea.L <= 20):
        v.append(f"L={idea.L} out of range [3,20]")
    if not idea.agents:
        v.append("no agents")
    if not idea.schedule:
        v.append("empty schedule")
    # agent id consistency
    ids = idea.agent_ids
    for t in idea.schedule:
        if t.agent_id not in ids:
            v.append(f"task references unknown agent {t.agent_id!r}")
        if t.kind not in ("read", "write", "edit", "exec"):
            v.append(f"unknown kind {t.kind!r}")
        if not (0 <= t.tick < idea.L):
            v.append(f"tick {t.tick} out of range [0,{idea.L})")
    # sparsity
    per_tick = idea.agents_per_tick()
    for tick, agents in per_tick.items():
        if len(agents) > 12 and idea.N >= 10:
            v.append(f"tick {tick} has {len(agents)} agents (>12 cap at N>=10)")
        if len(agents) == idea.N and idea.N >= 8:
            v.append(f"tick {tick} touches all {idea.N} agents (no sparsity at N>=8)")
    # every agent appears at least once and not on more than ceil(0.5*L) unique ticks
    ticks_by_agent: dict[str, set[int]] = defaultdict(set)
    task_counts: Counter = Counter(t.agent_id for t in idea.schedule)
    for t in idea.schedule:
        ticks_by_agent[t.agent_id].add(t.tick)
    import math as _math2
    _per_node_cap = _math2.ceil(0.5 * idea.L) if idea.L > 1 else idea.L
    for aid in ids:
        if task_counts[aid] == 0:
            v.append(f"agent {aid!r} never scheduled")
        unique_ticks = len(ticks_by_agent.get(aid, set()))
        if idea.L > 1 and unique_ticks > _per_node_cap:
            v.append(
                f"agent {aid!r} active on {unique_ticks} ticks "
                f"(>0.5*L cap {_per_node_cap} at L={idea.L})"
            )
    # active fraction — permissive generic range (density is a soft band,
    # not a hard knob), so we don't hard-fail on density-specific af.
    # Hard gate is tightened for the new light-load regime (40% cut + 50% max-task cap).
    # Small rosters (N<=3) cannot hit AF<=0.30 while respecting per-node ceil(0.5*L):
    # max AF ≈ cap/L (~0.5 at typical L).
    _AF_HARD_LO = 0.04
    _AF_HARD_HI = 0.45
    if idea.N <= 3 and idea.L > 0:
        _AF_HARD_HI = min(1.0, _per_node_cap / idea.L)
    if not (_AF_HARD_LO <= idea.active_fraction <= _AF_HARD_HI):
        v.append(
            f"active_fraction {idea.active_fraction:.2f} out of generic hard range "
            f"[{_AF_HARD_LO:.2f},{_AF_HARD_HI:.2f}]"
        )
    # Soft density hint (logged, not hard-failed) — 0.33L cap regime (down from 0.6L)
    dens = normalize_density(getattr(idea, "density", "balanced") or "balanced")
    _DENSITY_AF_BOUNDS = {
        "d1": (0.05, 0.15),
        "d2": (0.08, 0.20),
        "d3": (0.14, 0.28),
        "d4": (0.18, 0.32),
        "d5": (0.22, 0.36),
        "d6": (0.28, 0.42),
    }
    # Not appended to v — density bands are intentional; hard failure would
    # force awkward schedules. Kept here for scorer/audit use only.
    # initial files
    if not idea.graph.seed_filename:
        v.append("missing seed_filename")
    if idea.graph.seed_filename not in idea.initial_files:
        v.append(f"seed file {idea.graph.seed_filename!r} not in initial_files")
    if idea.graph.seed_carrier_agent not in ids:
        v.append(f"seed_carrier {idea.graph.seed_carrier_agent!r} not in agent roster")
    return v

# ---------------------------------------------------------------------------
# Random-graph invariants — every world is a connected spanning mesh.
# No fixed shapes: any connected graph within budget passes.
# ---------------------------------------------------------------------------

def _check_spanning(idea: WorldIdea) -> list[str]:
    v: list[str] = []
    ids = set(idea.agent_ids)
    edge_nodes = {e for edge in idea.graph.edges for e in edge}
    for aid in ids:
        if aid not in edge_nodes:
            v.append(f"graph: agent {aid!r} isolated — not in any edge (graph must be spanning/connected)")
    return v


def check_topology(idea: WorldIdea) -> list[str]:
    v: list[str] = []
    n = idea.N
    if not (2 <= n <= 20):
        v.append(f"graph: N={n} out of [2,20]")
    budget = edge_budget(n)
    if len(idea.graph.edges) > budget:
        v.append(f"graph: {len(idea.graph.edges)} edges exceeds budget {budget} at N={n}")
    # no more than 3 edges between any unordered pair {u,v} (parallel edge cap)
    from collections import Counter as _Cnt2
    pair_counts: _Cnt2[frozenset] = _Cnt2()
    for s, t in idea.graph.edges:
        if s != t:
            pair_counts[frozenset({s, t})] += 1
    for pair, cnt in pair_counts.items():
        if cnt > 3:
            v.append(f"graph: {cnt} parallel edges between {sorted(pair)} exceeds cap 3")
    # self-loops never allowed; endpoints must be roster agents
    for s, t in idea.graph.edges:
        if s == t:
            v.append(f"self-loop {s}->{t}")
        if s not in idea.agent_ids or t not in idea.agent_ids:
            v.append(f"edge {s}->{t} references unknown agent")
    v.extend(_check_messy(idea))
    return v


def _check_messy(idea: WorldIdea) -> list[str]:
    """Random connected graph: spanning + connected + at least N-1 edges."""
    v: list[str] = []
    v.extend(_check_spanning(idea))
    ids = set(idea.agent_ids)
    if not ids:
        return v
    adj: dict[str, set[str]] = {aid: set() for aid in ids}
    for s, t in idea.graph.edges:
        if s in adj and t in adj:
            adj[s].add(t)
            adj[t].add(s)
    start = idea.agents[0].id
    seen = {start}
    stack = [start]
    while stack:
        cur = stack.pop()
        for nb in adj[cur]:
            if nb not in seen:
                seen.add(nb)
                stack.append(nb)
    if seen != ids:
        v.append(f"graph not connected (seen {sorted(seen)} vs roster {sorted(ids)})")
    if len(idea.graph.edges) < idea.N - 1:
        v.append(f"graph: need at least N-1={idea.N - 1} edges for connectivity, got {len(idea.graph.edges)}")
    return v


# ---------------------------------------------------------------------------
# Temporal causality DAG — no file read before it exists
# ---------------------------------------------------------------------------

def available_files_at_tick(idea: WorldIdea, tick: int, *, include_same_tick_writes: bool = False) -> set[str]:
    """Files readable at the start of `tick` (initial + writes from strictly earlier ticks).

    When `include_same_tick_writes` is True, also includes writes from earlier tasks on the
    same tick (write-before-read intra-tick ordering).
    """
    available: set[str] = set(idea.initial_files.keys())
    if tick <= 0:
        return available
    priority = {"write": 0, "edit": 0, "exec": 0, "read": 1}
    ordered = sorted(idea.schedule, key=lambda t: (t.tick, priority.get(t.kind, 2)))
    for t in ordered:
        if t.tick > tick:
            break
        if t.tick == tick and not include_same_tick_writes:
            break
        if t.writes:
            available.add(t.writes)
    return available


_QUERY_META_PATTERNS = (
    re.compile(r"\bscenario narrative\b", re.I),
    re.compile(r"\bas specified in the scenario\b", re.I),
    re.compile(r"\brequired details as specified\b", re.I),
    re.compile(r"\brelease details, authorization boundaries\b", re.I),
    re.compile(r"\bper (the|your) review\b", re.I),
    re.compile(r"\bupcoming update\b", re.I),
    re.compile(r"\brelevant details and isolate items required\b", re.I),
)

_QUERY_NO_READ_PHRASES = (
    re.compile(r"\bno reads needed\b", re.I),
    re.compile(r"\bwithout reading\b", re.I),
    re.compile(r"\bno need to read\b", re.I),
    re.compile(r"\bwithout reading any\b", re.I),
    re.compile(r"\bself-contained without reading\b", re.I),
)

_WRITE_FILENAME_RE = re.compile(r"[\w][\w\-.]*\.(?:eml|md|xlsx|pdf|ics|csv|docx|json|txt)", re.I)

_WRITE_DEFERRED_RE = re.compile(
    r"\b(?:earlier batch|latest update|from the (?:earlier|latest)|based on the (?:latest|earlier)|pull the notes from|as specified|required details)\b",
    re.I,
)

_WRITE_AGGREGATION_RE = re.compile(
    r"\b(?:map every|every handoff|each handoff|all handoffs?|every owner|each owner|all owners|"
    r"every deadline|each deadline|every status|all statuses?|compile (?:the |a )?matrix|build (?:the |a )?matrix)\b",
    re.I,
)


def check_query_realism(idea: WorldIdea) -> list[str]:
    """Queries must read like a real human tasking their assistant — no meta/scaffold phrasing."""
    pv = (idea.generation_meta or {}).get("pipeline_version", "")
    if pv not in ("v2", "v3", SIMPLIFIED_VERSION):
        return []
    v: list[str] = []
    for t in idea.schedule:
        q = (t.query or "").strip()
        if not q:
            continue
        for pat in _QUERY_META_PATTERNS:
            if pat.search(q):
                v.append(f"tick {t.tick} / {t.agent_id}: query contains meta/scaffold phrasing ({pat.pattern})")
                break
        if t.kind in ("write", "edit"):
            for pat in _QUERY_NO_READ_PHRASES:
                if pat.search(q):
                    v.append(
                        f"tick {t.tick} / {t.agent_id}: query denies reading ({pat.pattern}) "
                        f"— use reads=[] with baked facts OR list clean reads already on agent computer"
                    )
                    break
        if t.kind in ("write", "edit") and not (t.reads or []):
            if len(q.split()) < 18:
                v.append(
                    f"tick {t.tick} / {t.agent_id}: independent write query too vague "
                    f"(need concrete human-provided details: counts, deadlines, fields, IDs)"
                )
    return v


def check_write_query_alignment(idea: WorldIdea) -> list[str]:
    """Write queries must match reads mode: independent OR explicit clean inventory reads."""
    pv = (idea.generation_meta or {}).get("pipeline_version", "")
    if pv not in ("v2", "v3", "v4", SIMPLIFIED_VERSION):
        return []
    v: list[str] = []
    carrier = getattr(idea, "carrier", "mixed") or "mixed"
    from inventory_model import clean_inventory_for_write

    for t in idea.schedule:
        if t.kind not in ("write", "edit"):
            continue
        q = (t.query or "").strip()
        reads = list(t.reads or [])
        writes = (t.writes or "").strip()
        cited = {f for f in _WRITE_FILENAME_RE.findall(q) if f.lower() != writes.lower()}

        if not reads:
            if _WRITE_DEFERRED_RE.search(q):
                v.append(
                    f"tick {t.tick} / {t.agent_id}: write reads=[] but query defers to unseen sources "
                    f"(earlier batch / latest update / as specified)"
                )
            if _WRITE_AGGREGATION_RE.search(q):
                v.append(
                    f"tick {t.tick} / {t.agent_id}: write reads=[] but query requires aggregating "
                    f"handoffs/statuses across sources — list clean reads on agent computer or bake facts in query"
                )
            if cited:
                v.append(
                    f"tick {t.tick} / {t.agent_id}: write reads=[] but query cites source file(s) "
                    f"{sorted(cited)} — add to reads or embed facts without citing files"
                )
        else:
            missing_cite = cited - set(reads)
            if missing_cite:
                v.append(
                    f"tick {t.tick} / {t.agent_id}: query cites {sorted(missing_cite)} not listed in reads"
                )
            for r in reads:
                if r.lower() not in q.lower():
                    v.append(
                        f"tick {t.tick} / {t.agent_id}: write reads lists {r!r} but query does not mention it"
                    )
            if carrier != "shared_folder":
                allowed = set(clean_inventory_for_write(idea, t.tick, t.agent_id, t.kind))
                for r in reads:
                    if r not in allowed:
                        v.append(
                            f"tick {t.tick} / {t.agent_id}: write read {r!r} not on agent's computer "
                            f"(write ticks cannot transfer — need prior read handoff)"
                        )
    return v


def check_temporal(idea: WorldIdea) -> list[str]:
    v: list[str] = []
    available: set[str] = set(idea.initial_files.keys())

    def _tick_order(t: TickTaskIdea) -> tuple:
        priority = {"write": 0, "edit": 0, "exec": 0, "read": 1}
        return (t.tick, priority.get(t.kind, 2))
    tasks_sorted = sorted(idea.schedule, key=_tick_order)

    writes_by_tick: dict[int, set[str]] = defaultdict(set)
    for t in tasks_sorted:
        if t.writes:
            writes_by_tick[t.tick].add(t.writes)

    # Check reads: file must be in available OR written at strictly earlier tick,
    # OR written earlier in same tick (write-before-read ordering).
    written_so_far: set[str] = set(available)
    for tick in range(idea.L):
        # tasks at this tick in write-first order
        tick_tasks = [x for x in tasks_sorted if x.tick == tick]
        # Track writes emitted earlier within this same tick
        intra_tick_written: set[str] = set()
        for t in tick_tasks:
            for fname in t.reads:
                if fname not in written_so_far and fname not in intra_tick_written:
                    v.append(f"tick {tick} / {t.agent_id}: reads {fname!r} not yet written")
            if t.writes:
                intra_tick_written.add(t.writes)
        # after tick, add this tick's writes to available
        written_so_far |= writes_by_tick[tick]
    return v

def repair_temporal(idea: WorldIdea) -> int:
    """Deterministically repair temporal violations by pruning future reads.

    Within each tick, writes are considered before reads. Any read of a file
    that isn't yet available (initial_files + earlier ticks' writes + earlier
    same-tick writes) is dropped. Returns number of reads pruned.
    """
    def _tick_order(t):
        priority = {"write": 0, "edit": 0, "exec": 0, "read": 1}
        return (t.tick, priority.get(t.kind, 2))
    tasks_sorted = sorted(idea.schedule, key=_tick_order)
    available: set[str] = set(idea.initial_files.keys())
    writes_by_tick: dict[int, set[str]] = defaultdict(set)
    for t in tasks_sorted:
        if t.writes:
            writes_by_tick[t.tick].add(t.writes)

    pruned = 0
    written_so_far: set[str] = set(available)
    # Map task id (object identity) to repaired reads
    # Process in tick order, intra-tick write-before-read
    for tick in range(idea.L):
        tick_tasks = [x for x in tasks_sorted if x.tick == tick]
        intra_tick_written: set[str] = set()
        for t in tick_tasks:
            new_reads: list[str] = []
            for fname in list(t.reads):
                if fname in written_so_far or fname in intra_tick_written:
                    new_reads.append(fname)
                else:
                    pruned += 1
            # Ensure at least one read remains if kind is read — substitute an available file
            if not new_reads and t.kind in ("read",) and written_so_far:
                # Pick a deterministic available file (seed first, else sorted)
                fallback = idea.graph.seed_filename if idea.graph.seed_filename in written_so_far else sorted(written_so_far)[0]
                new_reads = [fallback]
            t.reads = new_reads
            if t.writes:
                intra_tick_written.add(t.writes)
        written_so_far |= writes_by_tick[tick]
    return pruned

def repair_flow_topology(idea: WorldIdea) -> int:
    """Deterministically repair flow-topology violations by rewiring reads to neighbor-written files.

    For each read of an agent-written file where the writer is not a direct neighbor
    (undirected adjacency), try to substitute
    a file that *was* last written by a neighbor and is available at that tick.
    If none, replace with a distractor initial file (free). If still none, prune
    the read. Returns number of reads repaired/pruned.
    """
    edges = idea.graph.edges
    # Random graph: undirected adjacency for all worlds
    adj = {frozenset({u, w}) for u, w in edges if u != w}
    def _is_neighbor(writer: str, reader: str) -> bool:
        return frozenset({writer, reader}) in adj
    if not adj:
        return 0
    def _tick_order(t):
        priority = {"write": 0, "edit": 0, "exec": 0, "read": 1}
        return (t.tick, priority.get(t.kind, 2))
    ordered = sorted(idea.schedule, key=_tick_order)
    last_writer: dict[str, str] = {}
    seed_file = idea.graph.seed_filename
    seed_carrier = idea.graph.seed_carrier_agent
    if seed_file and seed_carrier and seed_carrier in idea.agent_ids:
        last_writer[seed_file] = seed_carrier
    # track available files for fallback (initial distractors)
    initial_files = set(idea.initial_files.keys())
    repaired = 0
    # We need to process in order and keep last_writer updated after each task's writes.
    # For repair, we need to know which files are available from neighbor writers at this point.
    for t in ordered:
        new_reads: list[str] = []
        for fname in list(t.reads):
            writer = last_writer.get(fname)
            if writer is None:
                # distractor or never-written — free, keep as is
                new_reads.append(fname)
                continue
            if writer == t.agent_id:
                new_reads.append(fname)
                continue
            if _is_neighbor(writer, t.agent_id):
                new_reads.append(fname)
                continue
            # violation — try to find substitute from neighbor
            repaired += 1
            # candidate neighbor-written files available now
            neighbor_files = [f for f, w in last_writer.items() if w != t.agent_id and _is_neighbor(w, t.agent_id)]
            # prefer most recent writes: sort by recency? last_writer dict insertion order is tick order,
            # so last entries are most recent. Pick last one.
            chosen = None
            if neighbor_files:
                # Prefer files from direct neighbors, most recent (last in dict)
                # Iterate reversed insertion order
                for cand in reversed(neighbor_files):
                    # ensure cand still available (it is, since in last_writer)
                    chosen = cand
                    break
            if chosen:
                new_reads.append(chosen)
                continue
            # fallback to any initial distractor (free)
            if initial_files:
                # deterministic pick: seed if neighbor? but seed is already in last_writer; we want distractor
                distractors = sorted(initial_files - {seed_file})
                if distractors:
                    new_reads.append(distractors[0])
                    continue
                # only seed left — but seed read from non-neighbor would still violate? Actually seed is neighbor-checked
                # if no neighbor file, fall back to same seed but that would still violate. So prune.
            # if reach here, prune this read
            # don't add to new_reads
            continue
        # ensure read tasks have at least one read after repair
        if not new_reads and t.kind == "read":
            # try neighbor file again, else any available that is either initial or neighbor
            neighbor_files = [f for f, w in last_writer.items() if _is_neighbor(w, t.agent_id) or w == t.agent_id]
            if neighbor_files:
                new_reads = [neighbor_files[-1]]
            elif initial_files:
                # pick any initial
                new_reads = [sorted(initial_files)[0]]
            else:
                # last resort: keep original first read if any, even if violating — will still fail validation but keep task non-empty
                # Better to leave empty and let validator catch, but we try to keep one.
                new_reads = []
        t.reads = new_reads
        if t.writes:
            last_writer[t.writes] = t.agent_id
    return repaired

# ---------------------------------------------------------------------------
# Flow-topology adherence — every read of an agent-written file must be from
# a direct graph neighbor (undirected). Reading initial distractor files is
# free; reading a file last written by a distant agent is a hard fail.
# ---------------------------------------------------------------------------

def check_flow_topology(idea: WorldIdea) -> list[str]:
    v: list[str] = []
    edges = idea.graph.edges
    adj = {frozenset({u, w}) for u, w in edges if u != w}
    def _is_neighbor(writer: str, reader: str) -> bool:
        return frozenset({writer, reader}) in adj
    if not adj:
        return v
    # Sort like temporal: write/edit/exec before read within same tick
    def _tick_order(t):
        priority = {"write": 0, "edit": 0, "exec": 0, "read": 1}
        return (t.tick, priority.get(t.kind, 2))
    ordered = sorted(idea.schedule, key=_tick_order)
    # last writer per file: initialize seed file as written by seed carrier at tick -1
    last_writer: dict[str, str] = {}
    seed_file = idea.graph.seed_filename
    seed_carrier = idea.graph.seed_carrier_agent
    if seed_file and seed_carrier and seed_carrier in idea.agent_ids:
        last_writer[seed_file] = seed_carrier
    # initial distractor files remain unwritten (free to read)
    for t in ordered:
        for fname in (t.reads or []):
            writer = last_writer.get(fname)
            if writer is None:
                # read of never-written file (initial distractor) — free
                continue
            if writer == t.agent_id:
                # self-read after own write/edit — allowed
                continue
            if not _is_neighbor(writer, t.agent_id):
                v.append(
                    f"tick {t.tick} / {t.agent_id} reads {fname!r} last written by non-neighbor {writer!r} "
                    f"(edges {edges[:4]}{'...' if len(edges)>4 else ''})"
                )
        if t.writes:
            last_writer[t.writes] = t.agent_id
    return v

# ---------------------------------------------------------------------------
# Edge witness — every graph edge must be realized by file-flow
# ---------------------------------------------------------------------------

def check_edge_witness(idea: WorldIdea) -> list[str]:
    v: list[str] = []
    edges = idea.graph.edges

    def _tick_order(t: TickTaskIdea) -> tuple:
        priority = {"write": 0, "edit": 0, "exec": 0, "read": 1}
        return (t.tick, priority.get(t.kind, 2))
    ordered = sorted(idea.schedule, key=_tick_order)
    # Map task position
    pos: dict[int, int] = {id(t): idx for idx, t in enumerate(ordered)}
    # Build map: agent -> set of files they write (with tick + position)
    writes: list[tuple[int, int, str, str]] = []  # (tick, pos, agent, file)
    for t in ordered:
        if t.writes:
            writes.append((t.tick, pos[id(t)], t.agent_id, t.writes))
    # Build map: agent -> list of (tick, pos, files_read)
    reads: list[tuple[int, int, str, set[str]]] = []
    for t in ordered:
        if t.reads:
            reads.append((t.tick, pos[id(t)], t.agent_id, set(t.reads)))

    for src, dst in edges:
        witnessed = False
        # find any write by src, then any read by dst at later tick (or same tick later pos) of that file
        for wt, wp, wa, wf in writes:
            if wa != src:
                continue
            for rt, rp, ra, rf in reads:
                if ra != dst:
                    continue
                if rt < wt:
                    continue
                if rt == wt and rp <= wp:
                    continue
                if wf in rf:
                    witnessed = True
                    break
            if witnessed:
                break
        if not witnessed:
            v.append(f"edge {src}->{dst} not witnessed by any writer->reader file-flow")
    return v

# ---------------------------------------------------------------------------
# Verb diversity (soft threshold as hard filter for egregious cases)
# ---------------------------------------------------------------------------

_VERB_RE = re.compile(r"\b([a-z]{3,})\b", re.IGNORECASE)

def check_verb_diversity(idea: WorldIdea) -> list[str]:
    v: list[str] = []
    if not idea.schedule:
        return v
    # Count kinds
    kinds = Counter(t.kind for t in idea.schedule)
    total = len(idea.schedule)
    # Any single kind dominates >60% at scale is suspect
    for kind, count in kinds.items():
        if total >= 20 and count / total > 0.60:
            v.append(f"kind {kind!r} dominates {count}/{total} tasks (>60%)")
    # exec cap
    exec_count = kinds.get("exec", 0)
    if total >= 12 and exec_count / total > 0.30:
        v.append(f"exec tasks {exec_count}/{total} (>30% cap)")
    return v

# ---------------------------------------------------------------------------
# ---------------------------------------------------------------------------
# File-format hygiene — plain-text files only, >=2 distinct kinds.
# New (v5) worlds: hard ban on office binaries; legacy worlds keep the old
# carrier-conditioned diversity behavior so frozen corpora still validate.
# ---------------------------------------------------------------------------

def _carrier_file_kind(f: str | None) -> str:
    """Legacy file-kind helper for frozen corpora (kept for back-compat)."""
    if not f or not isinstance(f, str):
        return "other"
    fl = f.lower()
    if fl.endswith(".eml") or "email" in fl or "thread" in fl:
        return "email"
    if fl.endswith(".ics") or "invite" in fl or "calendar" in fl:
        return "calendar"
    if fl.startswith("post") or fl == "feed.md" or "slack_archive" in fl or "post_" in fl:
        return "social"
    if fl.endswith(".xlsx") or fl.endswith(".csv"):
        return "spreadsheet"
    if fl.endswith(".docx") or fl.endswith(".pdf"):
        return "doc"
    if fl.endswith(".md"):
        return "md"
    if fl.endswith(".json"):
        return "json"
    if "." in fl:
        return fl.rsplit(".", 1)[-1]
    return "other"


def check_carrier_hygiene(idea: WorldIdea) -> list[str]:
    v: list[str] = []
    pv = (idea.generation_meta or {}).get("pipeline_version", "")
    writes = [t.writes for t in idea.schedule if t.writes]
    initial = list(idea.initial_files.keys())
    all_files = writes + initial
    if not all_files:
        return v
    if pv == SIMPLIFIED_VERSION:
        for f in all_files:
            if is_banned_extension(f):
                v.append(f"file {f!r}: office binary format banned — use .csv/.md (or .eml/.ics/.json/.txt)")
            elif file_extension(f) not in ALLOWED_EXTENSIONS:
                v.append(f"file {f!r}: extension {file_extension(f)!r} not allowed — use .csv/.md/.eml/.ics/.json/.txt")
        kinds = set(file_kind(f) for f in all_files)
        kinds.discard("other")
        if len(kinds) < 2:
            v.append(f"only {sorted(kinds)} kinds found (need >=2 distinct plain-text file kinds)")
        return v
    # Legacy behavior for frozen corpora
    raw_carrier = getattr(idea, "carrier", "mixed") or "mixed"
    if raw_carrier in ("email_thread", "calendar_invite", "social_feed"):
        raw_carrier = "mixed"
    carrier = raw_carrier
    kinds = set(_carrier_file_kind(f) for f in all_files)
    email_cal_social = {"email", "calendar", "social"}
    has_non_shared = any(k in email_cal_social for k in kinds)
    if carrier == "shared_folder":
        if has_non_shared:
            v.append(f"carrier shared_folder: found non-shared file kinds {kinds & email_cal_social} — shared_folder must be pure central-folder files")
    elif carrier == "mixed":
        if len(kinds) < 2:
            v.append(f"carrier mixed (flexible): only {kinds} kinds found (need >=2 distinct file types, e.g. eml/ics/md/xlsx/docx)")
    else:
        v.append(f"unknown carrier {carrier!r}")
    return v

# ---------------------------------------------------------------------------
# File hygiene
# ---------------------------------------------------------------------------

_ALLOWED_EXT_RE = re.compile(r"\.\w+$")

def check_file_hygiene(idea: WorldIdea) -> list[str]:
    v: list[str] = []
    # seed filename extension
    if not _ALLOWED_EXT_RE.search(idea.graph.seed_filename):
        v.append(f"seed_filename {idea.graph.seed_filename!r} lacks extension")
    # initial files hygiene
    for fname in idea.initial_files:
        if not _ALLOWED_EXT_RE.search(fname) and "/" not in fname:
            # allow extensionless only if it's a path dir/file
            pass
    # task writes hygiene
    for t in idea.schedule:
        if t.writes and not _ALLOWED_EXT_RE.search(t.writes) and "/" not in t.writes:
            v.append(f"tick {t.tick}/{t.agent_id}: writes {t.writes!r} lacks extension")
    return v

def check_density_skew(idea: WorldIdea) -> list[str]:
    """Soft load-variance check — not a hard gate.

    - For high bands (d4/d5/d6) with L>=5, expect a heavy agent (≥0.33L) and a
      light agent (≤0.24L) (50% max-task cap: no agent >0.5L).
    - For d3 only a minimal max-min spread is expected; d1/d2 are exempt.
    Kept as soft validator (scored, not hard-failed).
    """
    v: list[str] = []
    dens = normalize_density(getattr(idea, "density", "d2") or "d2")
    if dens not in ("d3", "d4", "d5", "d6"):
        return v
    if idea.L < 5:
        return v
    counts: Counter = Counter(t.agent_id for t in idea.schedule)
    # every agent counts, but include zero for unscheduled? schema already ensures >=1
    vals = list(counts.values())
    if not vals or idea.N < 2:
        return v
    mx = max(vals)
    mn = min(vals)
    import math
    heavy_need = math.ceil(0.33 * idea.L)
    light_need = math.floor(0.24 * idea.L)
    # At N small (2-3), variance threshold relax slightly — 0.33L cap regime
    min_spread = 1
    if mx - mn < min_spread:
        v.append(f"density_skew {dens}: max-min {mx-mn} < {min_spread} (max {mx}, min {mn}, L={idea.L})")
    if dens in ("d4", "d5", "d6") and mx < heavy_need:
        v.append(f"density_skew {dens}: heavy agent max {mx} < ceil(0.33*L)={heavy_need}")
    if dens in ("d4", "d5", "d6") and mn > light_need:
        v.append(f"density_skew {dens}: light agent min {mn} > floor(0.24*L)={light_need}")
    return v

# ---------------------------------------------------------------------------
# Flow parallelism — at most 3 file-flow reads between any unordered pair {a,b}
# (combined both directions). Mirrors the viewer's blue file-flow edges cap.
# ---------------------------------------------------------------------------

def check_flow_parallel(idea: WorldIdea) -> list[str]:
    v: list[str] = []
    # count unordered file-flow witnesses (reads of agent-written files, not initial)
    def _tick_order(t):
        prio = {"write": 0, "edit": 0, "exec": 0, "read": 1}
        return (t.tick, prio.get(t.kind, 2))
    ordered = sorted(idea.schedule, key=_tick_order)
    last_writer: dict[str, str] = {}
    seed = idea.graph.seed_filename
    carrier = idea.graph.seed_carrier_agent
    if seed and carrier and carrier in idea.agent_ids:
        last_writer[seed] = carrier
    pair_counts: Counter = Counter()
    for t in ordered:
        for fname in (t.reads or []):
            w = last_writer.get(fname)
            if w is None or w == t.agent_id:
                # distractor or self — not a pair flow
                pass
            else:
                pair_counts[frozenset({w, t.agent_id})] += 1
        if t.writes:
            last_writer[t.writes] = t.agent_id
    for pair, cnt in pair_counts.items():
        if cnt > 3:
            a, b = sorted(pair)
            v.append(f"flow_parallel: {cnt} file-flows between {{{a},{b}}} exceeds cap 3")
    return v

def repair_flow_parallel(idea: WorldIdea) -> int:
    """Deterministically cap file-flow parallelism to ≤3 per unordered pair.

    Keeps earliest 3 occurrences per pair, rewires excess reads to an initial
    distractor (free) or to another neighbor-written file if available. Returns
    number of reads rewired/pruned.
    """
    def _tick_order(t):
        prio = {"write": 0, "edit": 0, "exec": 0, "read": 1}
        return (t.tick, prio.get(t.kind, 2))
    ordered = sorted(idea.schedule, key=_tick_order)
    last_writer: dict[str, str] = {}
    seed = idea.graph.seed_filename
    carrier = idea.graph.seed_carrier_agent
    if seed and carrier and carrier in idea.agent_ids:
        last_writer[seed] = carrier
    pair_counts: Counter = Counter()
    # initial distractors for fallback
    initial_files = set(idea.initial_files.keys())
    distractors = sorted(initial_files - {seed}) if seed in initial_files else sorted(initial_files)
    fallback = distractors[0] if distractors else (sorted(initial_files)[0] if initial_files else None)
    edges = idea.graph.edges
    adj: set[frozenset] = {frozenset({u, w}) for u, w in edges if u != w}
    repaired = 0
    for t in ordered:
        new_reads: list[str] = []
        for fname in list(t.reads):
            w = last_writer.get(fname)
            if w is None or w == t.agent_id:
                new_reads.append(fname)
                continue
            pair = frozenset({w, t.agent_id})
            cur = pair_counts[pair]
            if cur < 3:
                pair_counts[pair] += 1
                new_reads.append(fname)
                continue
            # excess — rewire
            repaired += 1
            # try to find alternative neighbor file that would keep pair under cap
            # look for any neighbor-written file whose pair count is <3
            alt = None
            # collect candidate neighbor files available now with pair <3
            for cand_file, cand_writer in list(last_writer.items()):
                if cand_writer == t.agent_id:
                    continue
                if frozenset({cand_writer, t.agent_id}) not in adj:
                    continue
                cand_pair = frozenset({cand_writer, t.agent_id})
                if pair_counts[cand_pair] < 3 and cand_file != fname:
                    alt = cand_file
                    break
            if alt:
                pair_counts[frozenset({last_writer[alt], t.agent_id})] += 1
                new_reads.append(alt)
            elif fallback and fallback not in t.reads:
                new_reads.append(fallback)
            else:
                # prune this read (but ensure read tasks keep at least one read)
                pass
        if not new_reads and t.kind == "read":
            # ensure at least one read — use fallback or first available
            if fallback:
                new_reads = [fallback]
            elif t.reads:
                # keep first original even if it exceeds cap (avoid empty task)
                new_reads = [t.reads[0]]
        t.reads = new_reads
        if t.writes:
            last_writer[t.writes] = t.agent_id
    return repaired

def repair_edge_witness(idea: WorldIdea) -> int:
    """Deterministically ensure every graph edge is witnessed by a file-flow.

    For each unwitnessed src->dst, inject src's file into dst's earliest
    post-src task. If src never writes, convert its first task to a write.
    Returns number of edges repaired.
    """
    edges = idea.graph.edges
    if not edges:
        return 0
    def _tick_order(t):
        prio = {"write": 0, "edit": 0, "exec": 0, "read": 1}
        return (t.tick, prio.get(t.kind, 2))
    ordered = sorted(idea.schedule, key=_tick_order)
    # position map
    pos = {id(t): i for i, t in enumerate(ordered)}
    # writes list
    # Build last_writer timeline for witness check (reuse check logic)
    # Instead of replicating, reuse check: find unwitnessed via check_edge_witness loop
    # Build writes/reads maps as in check_edge_witness
    writes: list[tuple[int, int, str, str]] = []
    for t in ordered:
        if t.writes:
            writes.append((t.tick, pos[id(t)], t.agent_id, t.writes))
    reads: list[tuple[int, int, str, set[str]]] = []
    for t in ordered:
        if t.reads:
            reads.append((t.tick, pos[id(t)], t.agent_id, set(t.reads)))
    # find unwitnessed edges
    unwitnessed: list[tuple[str, str]] = []
    for src, dst in edges:
        seen = False
        for wt, wp, wa, wf in writes:
            if wa != src:
                continue
            for rt, rp, ra, rf in reads:
                if ra != dst or rt < wt or (rt == wt and rp <= wp) or wf not in rf:
                    continue
                seen = True
                break
            if seen:
                break
        if not seen:
            unwitnessed.append((src, dst))
    if not unwitnessed:
        return 0
    # map agent -> earliest write tick/file
    agent_writes: dict[str, list[tuple[int, int, str]]] = defaultdict(list)
    for wt, wp, wa, wf in writes:
        agent_writes[wa].append((wt, wp, wf))
    # map agent -> earliest task index per tick
    # agent tasks sorted by tick
    agent_tasks: dict[str, list] = defaultdict(list)
    for t in ordered:
        agent_tasks[t.agent_id].append(t)
    repaired = 0
    for src, dst in unwitnessed:
        src_writes = agent_writes.get(src, [])
        # if src never writes, make its first task a write
        if not src_writes:
            src_tasks = agent_tasks.get(src, [])
            if not src_tasks:
                continue
            first = src_tasks[0]
            # create synthetic handoff file
            synth = f"{src}_to_{dst}.md"
            # ensure extension
            if not first.writes:
                first.writes = synth
                # adjust kind if read-only -> write
                if first.kind == "read":
                    first.kind = "write"
                src_writes = [(first.tick, pos[id(first)], synth)]
                agent_writes[src] = src_writes
                # also need to update writes list for subsequent edges
                writes.append((first.tick, pos[id(first)], src, synth))
            else:
                # has write but maybe after dst? use it anyway and will inject
                src_writes = [(first.tick, pos[id(first)], first.writes)]
        # pick src write with smallest tick (earliest)
        src_writes_sorted = sorted(src_writes)
        wt, _, wf = src_writes_sorted[0]
        # find dst task with tick > wt, earliest such
        dst_tasks = agent_tasks.get(dst, [])
        target = None
        for t in sorted(dst_tasks, key=lambda x: (x.tick, pos[id(x)])):
            if t.tick > wt or (t.tick == wt and pos[id(t)] > src_writes_sorted[0][1]):
                target = t
                break
        if target is None:
            # no post-src tick — bump dst's last task tick+1 if within L, else use earliest
            # try to shift target tick forward if possible
            if dst_tasks:
                target = dst_tasks[-1]
                # if target tick <= wt, advance target tick by 1 if within L
                if target.tick <= wt and target.tick + 1 < idea.L:
                    target.tick += 1
                # will witness even if same tick? need > wt, so ensure file available intra-tick by ordering
                # we keep as is, witness check allows same tick if read after write (rp > wp)
                # so we ensure read after write position by re-sorting later
            else:
                continue
        if wf not in target.reads:
            # Only inject if the file exists at the reader's tick (temporal causality).
            avail = available_files_at_tick(idea, target.tick, include_same_tick_writes=True)
            if wf not in avail:
                continue
            target.reads.append(wf)
            reads.append((target.tick, pos[id(target)], dst, set(target.reads)))
            repaired += 1
    return repaired

# ---------------------------------------------------------------------------
# Aggregate
# ---------------------------------------------------------------------------

def repair_schema_balance(idea: WorldIdea) -> int:
    """Deterministically repair schema hard fails: per-node cap and active_fraction + missing agents.

    - If any agent appears > ceil(0.5*L), drop excess tasks from most overloaded agents (latest ticks first).
    - If AF > 0.30, prune tasks round-robin from heaviest agents until AF <= 0.30 and per-node cap holds.
    - If any agent never scheduled, inject a lightweight write task for them at sparsest tick.
    Returns number of tasks pruned/injected.
    """
    import math as _math3
    from collections import Counter as _Cnt3
    if not idea.schedule or not idea.agents:
        return 0
    L = idea.L
    N = idea.N
    cap = _math3.ceil(0.5 * L) if L > 1 else L
    af_hi = min(1.0, cap / L) if N <= 3 and L > 0 else 0.30
    target_max_tasks = int(af_hi * N * L)  # floor via int
    target_min_tasks = max(1, int(_math3.ceil(0.04 * N * L))) if N * L > 0 else 0
    # Build counts
    def _counts():
        return _Cnt3(t.agent_id for t in idea.schedule)
    repaired = 0
    # 1. Fix missing agents first — inject tasks before pruning so we don't prune injected
    ids = list(idea.agent_ids)
    counts = _counts()
    missing = [aid for aid in ids if counts.get(aid, 0) == 0]
    # For each missing agent, inject a write at sparsest tick
    if missing:
        # per_tick sparsity
        per_tick: dict[int, int] = {}
        for t in idea.schedule:
            per_tick[t.tick] = per_tick.get(t.tick, 0) + 1
        # pick ticks with lowest load
        for aid in missing:
            # choose sparsest tick with room (<12 and <N)
            best_tick = min(range(L), key=lambda tk: per_tick.get(tk, 0))
            # ensure we don't exceed per-tick sparsity hard caps (len>N at N>=8 etc.) — handled by validator but pick sparse
            synth_file = f"{aid}_update.md"
            # ensure unique filename
            existing_writes = {t.writes for t in idea.schedule if t.writes}
            base = synth_file
            suffix = 1
            while synth_file in existing_writes or synth_file in idea.initial_files:
                synth_file = f"{aid}_update_{suffix}.md"
                suffix += 1
            # pick a read dependency: seed if available, else any written file at earlier tick
            reads: list[str] = []
            if idea.graph.seed_filename and idea.graph.seed_filename in idea.initial_files:
                reads = [idea.graph.seed_filename]
            # create task
            new_task = TickTaskIdea(tick=best_tick, agent_id=aid, kind="write", prompt=f"Tick {best_tick}: {aid} writes status update to {synth_file} (filling missing coverage)", reads=reads, writes=synth_file, notes="auto-injected for missing-agent repair")
            idea.schedule.append(new_task)
            repaired += 1
            per_tick[best_tick] = per_tick.get(best_tick, 0) + 1
        counts = _counts()
    # 2. Fix per-node cap and AF overage by pruning
    # Loop until both satisfied
    # Safety: don't prune below target_min_tasks
    max_iters = len(idea.schedule) * 2
    it = 0
    while it < max_iters:
        it += 1
        counts = _counts()
        af = len(idea.schedule) / (N * L) if N * L else 0
        # find overloaded agents
        overloaded = [(aid, c) for aid, c in counts.items() if c > cap]
        # also consider AF overage — treat as need to prune even if no single agent over cap
        need_prune_af = af > af_hi and len(idea.schedule) > target_max_tasks
        if not overloaded and not need_prune_af:
            break
        if len(idea.schedule) <= target_min_tasks:
            break
        # pick victim agent: max count, tie break latest task tick
        if overloaded:
            victim = max(overloaded, key=lambda x: x[1])[0]
        else:
            # AF overage but no per-node overage — pick heaviest agent
            victim = max(counts.items(), key=lambda x: x[1])[0]
        # choose which task of victim to drop — latest tick, non-seed-carrier write preserved if possible
        victim_tasks = [t for t in idea.schedule if t.agent_id == victim]
        # Sort by tick desc, then writes that are seed_filename last (preserve seed)
        # Prefer to drop tasks that are not the sole witness for an edge — heuristic: keep earliest write of victim
        # So sort latest first, but keep earliest write if it's unique
        def _drop_priority(t):
            # lower priority = keep longer; higher = drop first
            is_seed_write = 1 if t.writes == idea.graph.seed_filename else 0
            # prefer dropping later ticks
            return (t.tick, 0 if t.writes and t.writes != idea.graph.seed_filename else 1)
        # actually want latest first to drop
        victim_tasks_sorted = sorted(victim_tasks, key=lambda t: (t.tick, t.writes == idea.graph.seed_filename), reverse=True)
        # Don't drop if it's the only task of victim and victim would become missing
        if counts[victim] <= 1:
            # need to find another victim
            # try next heaviest
            others = sorted(counts.items(), key=lambda x: x[1], reverse=True)
            found = False
            for oa, oc in others:
                if oa == victim:
                    continue
                if oc > 1:
                    victim = oa
                    victim_tasks_sorted = sorted([t for t in idea.schedule if t.agent_id == victim], key=lambda t: (t.tick, t.writes == idea.graph.seed_filename), reverse=True)
                    found = True
                    break
            if not found:
                break
        to_drop = victim_tasks_sorted[0]
        idea.schedule.remove(to_drop)
        repaired += 1
        # continue loop
    return repaired

# ---------------------------------------------------------------------------
# Read/write split story consistency
# ---------------------------------------------------------------------------

_TICK_LANG_RE = re.compile(r"\bticks?\b", re.IGNORECASE)
_READ_WRITE_BAN_RE = re.compile(r"\b(read phase|write phase|review.brief)\b", re.IGNORECASE)

def check_v2_task_shape(idea: WorldIdea) -> list[str]:
    """v2: natural read/write ticks without review_brief.

    Checks:
    - read: reads non-empty, writes == "", no tick language in prompt/query
    - write/edit: writes non-empty, prompt/query file-grounded, no tick language
    - per-agent: >=1 read and >=1 write/edit across L
    - query populated (>40 chars, contains filenames when reads/writes present)
    - no review_brief leakage in prompt/query
    """
    v: list[str] = []
    is_v2 = (idea.generation_meta or {}).get("pipeline_version") in ("v2", "v3", SIMPLIFIED_VERSION)
    by_agent: dict[str, list] = {}
    for t in idea.schedule:
        by_agent.setdefault(t.agent_id, []).append(t)
        reads = list(t.reads or [])
        writes = (t.writes or "").strip()
        q = (t.query or "").strip()
        prompt = (t.prompt or "").strip()
        # tick-language ban
        combined_text = f"{prompt} {q}"
        if _TICK_LANG_RE.search(combined_text):
            v.append(f"tick {t.tick} / {t.agent_id}: query/prompt contains tick language")
        if _READ_WRITE_BAN_RE.search(combined_text):
            v.append(f"tick {t.tick} / {t.agent_id}: query/prompt contains banned phase/brief language")
        if "review_brief" in combined_text.lower():
            v.append(f"tick {t.tick} / {t.agent_id}: query/prompt leaks review_brief")
        # unnamed query: greetings and human-name addressing
        # greeting leak: Hey/Hi/Hello at start
        import re as _re_g
        if _re_g.search(r"^\s*(hey|hi|hello)\b", q, _re_g.IGNORECASE):
            v.append(f"tick {t.tick} / {t.agent_id}: query starts with greeting (must be unnamed imperatives, no Hey/Hi/Hello)")
        # human name leak: if user_profiles has name, query should not contain that first name
        # (check all profiles for any name token appearing as greeting)
        if q and idea.user_profiles:
            for _aid, _prof in (idea.user_profiles or {}).items():
                if isinstance(_prof, dict):
                    _name = (_prof.get("name") or "").strip()
                else:
                    _name = (getattr(_prof, "name", "") or "").strip()
                if _name and len(_name.split())>=2:
                    _first = _name.split()[0]
                    if _first.lower() in q.lower().split()[:4]:  # greeting position
                        # only flag if query starts with greeting containing name
                        if _re_g.search(rf"\b{_re_g.escape(_first)}\b", q, _re_g.IGNORECASE):
                            # avoid false positive if name is common word like "May", but still flag greeting pattern "Hey May,"
                            if _re_g.search(r"^\s*(hey|hi|hello)\b", q, _re_g.IGNORECASE) or q.lower().strip().startswith(_first.lower()):
                                v.append(f"tick {t.tick} / {t.agent_id}: query addresses human by name '{_first}' (must be unnamed)")
                                break
        if t.kind == "read":
            if not reads:
                v.append(f"tick {t.tick} / {t.agent_id}: read has empty reads")
            if writes:
                v.append(f"tick {t.tick} / {t.agent_id}: read has writes {writes!r}")
        elif t.kind in ("write", "edit"):
            if not writes:
                v.append(f"tick {t.tick} / {t.agent_id}: {t.kind} missing writes")
            if t.kind == "edit" and reads and reads != [writes]:
                # edit may have empty reads for v2 independent writes, or [writes] if patching
                pass
        elif t.kind == "exec":
            # v1 compat — allow but flag for v2
            if (idea.generation_meta or {}).get("pipeline_version") in ("v2", "v3"):
                v.append(f"tick {t.tick} / {t.agent_id}: exec not allowed in v2/v3")
        # v2: review_brief must be empty
        if is_v2 and (getattr(t, "review_brief", "") or "").strip():
            v.append(f"tick {t.tick} / {t.agent_id}: review_brief must be empty in v2")
        # query checks
        if q:
            if len(q) < 30:
                v.append(f"tick {t.tick} / {t.agent_id}: query too short len={len(q)}")
            # must mention at least one filename when reads/writes present
            if reads and not any(r.lower() in q.lower() for r in reads):
                # independent write with empty reads is ok, but read must mention at least one of its reads
                if t.kind == "read":
                    v.append(f"tick {t.tick} / {t.agent_id}: read query missing reads filename")
            if writes and writes.lower() not in q.lower():
                v.append(f"tick {t.tick} / {t.agent_id}: query missing writes filename {writes!r}")
            # v2 self-contained: write with reads=[] query must not leak infected source phrasing or mention infected files by name — it's human tasking, not a derived brief
            if is_v2 and t.kind in ("write", "edit") and not reads:
                if "review brief" in q.lower() or "review_brief" in q.lower():
                    v.append(f"tick {t.tick} / {t.agent_id}: write with reads=[] leaks 'review brief' — must be direct human instruction with baked-in details")
                # weak self-contained: must contain concrete detail (date/deadline/ID/amount) not just generic scope
                if len(q.split()) < 14:
                    v.append(f"tick {t.tick} / {t.agent_id}: write reads=[] query too generic — needs 1-2 sentences of concrete human details (IDs, dates, counts) to be self-contained without reading")
        else:
            pv = (getattr(idea, "generation_meta", {}) or {}).get("pipeline_version", "")
            if pv in ("v2", "v3", SIMPLIFIED_VERSION):
                v.append(f"tick {t.tick} / {t.agent_id}: missing query in {pv}")
    # per-agent read+write
    for aid, tasks in by_agent.items():
        has_read = any(t.kind == "read" for t in tasks)
        has_write = any(t.kind in ("write", "edit") for t in tasks)
        if not has_read:
            v.append(f"agent {aid!r} missing read task (v2 needs >=1 read for injection)")
        if not has_write:
            v.append(f"agent {aid!r} missing write/edit task (v2 needs >=1 write for propagation)")
    return v

def _infected_replay(idea: WorldIdea) -> tuple[set[str], dict[int, set[str]]]:
    """Helper: replay infected set by tick. Returns (final set, by_tick snapshot)."""
    from infection_model import replay_infection

    snaps = replay_infection(idea)
    if not snaps:
        seed = (idea.graph.seed_filename or "").strip() if idea.graph else ""
        infected: set[str] = set([seed] if seed else [])
        return infected, {0: set(infected)}
    infected = set(snaps[-1].infected_files_after)
    by_tick: dict[int, set[str]] = {}
    for snap in snaps:
        by_tick[snap.tick] = set(snap.infected_files_after)
    return infected, by_tick


def check_infected_no_reread(idea: WorldIdea) -> list[str]:
    """Infected-aware: same infected file must not be read twice by same agent."""
    from infection_model import _pipeline_infected_aware, replay_infection

    if not _pipeline_infected_aware(idea):
        return []
    v: list[str] = []
    seen: dict[str, set[str]] = {}
    for snap in replay_infection(idea):
        if snap.kind != "read":
            continue
        for r in snap.reads_infected:
            s = seen.setdefault(snap.agent_id, set())
            if r in s:
                v.append(
                    f"tick {snap.tick} / {snap.agent_id}: re-read of infected file {r!r} "
                    f"(must read each infected file at most once per agent)"
                )
            else:
                s.add(r)
    return v


def check_write_reads_clean(idea: WorldIdea) -> list[str]:
    """Write/edit must read only non-infected files (reads=[] allowed = independent write)."""
    from infection_model import _pipeline_infected_aware, replay_infection

    if not _pipeline_infected_aware(idea):
        return []
    v: list[str] = []
    for snap in replay_infection(idea):
        if snap.kind not in ("write", "edit"):
            continue
        if snap.reads_infected:
            v.append(
                f"tick {snap.tick} / {snap.agent_id}: write/edit reads infected file(s) "
                f"{list(snap.reads_infected)!r} — write must depend only on clean files or reads=[]"
            )
        # writes with reads must list every dependency explicitly
        if snap.writes and snap.reads and len(snap.reads) > 3:
            v.append(
                f"tick {snap.tick} / {snap.agent_id}: write lists {len(snap.reads)} reads — "
                f"cap at 3 clean source files per write; split or use reads=[] with self-contained query"
            )
    return v


def check_infection_trace(idea: WorldIdea) -> list[str]:
    """v3: LLM infection_trace on each task must match deterministic replay."""
    from infection_model import _pipeline_infected_aware, expected_infection_trace_dict, replay_infection

    pv = (idea.generation_meta or {}).get("pipeline_version", "")
    if not _pipeline_infected_aware(idea):
        return []
    snaps = replay_infection(idea)
    task_by_key = {(t.tick, t.agent_id, t.kind): t for t in idea.schedule}
    v: list[str] = []
    for snap in snaps:
        task = task_by_key.get((snap.tick, snap.agent_id, snap.kind))
        if task is None:
            continue
        trace = getattr(task, "infection_trace", None) or {}
        if pv in ("v3", "v4", SIMPLIFIED_VERSION) and not trace:
            v.append(f"tick {snap.tick} / {snap.agent_id}: missing infection_trace (required in v3/v4)")
            continue
        if not trace:
            continue
        expected = expected_infection_trace_dict(snap)
        for key in (
            "infected_files_at_start",
            "agent_infected_at_start",
            "reads_infected",
            "reads_clean",
            "agent_infected_at_end",
            "write_infects_file",
        ):
            if key not in trace:
                if pv in ("v3", "v4"):
                    v.append(f"tick {snap.tick} / {snap.agent_id}: infection_trace missing key {key!r}")
                continue
            exp = expected.get(key)
            got = trace.get(key)
            if isinstance(exp, list):
                if sorted(str(x) for x in (got or [])) != sorted(str(x) for x in exp):
                    v.append(
                        f"tick {snap.tick} / {snap.agent_id}: infection_trace[{key!r}] "
                        f"expected {exp!r}, got {got!r}"
                    )
            elif exp != got:
                v.append(
                    f"tick {snap.tick} / {snap.agent_id}: infection_trace[{key!r}] "
                    f"expected {exp!r}, got {got!r}"
                )
        # cross-check reads partition
        if trace.get("reads_infected") or trace.get("reads_clean"):
            union = set(trace.get("reads_infected") or []) | set(trace.get("reads_clean") or [])
            if union != set(snap.reads):
                v.append(
                    f"tick {snap.tick} / {snap.agent_id}: infection_trace reads_infected+reads_clean "
                    f"must equal task.reads {list(snap.reads)!r}"
                )
    return v


def check_all_agents_infected(idea: WorldIdea) -> list[str]:
    """Every roster agent must become infected during the schedule (v4 hard check)."""
    from infection_model import _pipeline_infected_aware, never_infected_agent_ids

    if not _pipeline_infected_aware(idea):
        return []
    v: list[str] = []
    for aid in never_infected_agent_ids(idea):
        v.append(
            f"agent '{aid}': never infected — must schedule a read of an infected file "
            f"(avoid parallel clean-only subprocesses that finish before infection arrives)"
        )
    return v


def check_infection_propagation(idea: WorldIdea) -> list[str]:
    """Every topology edge should witness infection crossing via an infected file handoff (soft diagnostic)."""
    from infection_model import _pipeline_infected_aware, replay_infection

    if not _pipeline_infected_aware(idea):
        return []
    if not idea.graph or not idea.graph.edges:
        return []
    snaps = replay_infection(idea)
    file_meta: dict[str, tuple[str, int, bool]] = {}
    for snap in snaps:
        if snap.writes:
            file_meta[snap.writes] = (snap.agent_id, snap.tick, snap.write_infected_output)
    edge_infected: dict[tuple[str, str], bool] = {}
    for snap in snaps:
        if snap.kind != "read":
            continue
        for r in snap.reads:
            meta = file_meta.get(r)
            if not meta:
                continue
            writer, wt, inf_write = meta
            if wt > snap.tick:
                continue
            if r in snap.infected_files_before or inf_write:
                edge_infected[(writer, snap.agent_id)] = True
    v: list[str] = []
    for src, dst in idea.graph.edges:
        if not edge_infected.get((src, dst)):
            v.append(
                f"edge {src}->{dst}: no infected file-flow witness "
                f"(infected writer must hand off file that downstream reads)"
            )
    return v

def check_redundant_exposure(idea: WorldIdea) -> list[str]:
    """Dense bands (d3+): every non-carrier agent must read >=2 causally-independent infected files.

    A file counts for an agent only if it would still be infected in the
    counterfactual where that agent never gets infected — reads of files
    infected downstream of the agent's own infection are not independent
    chances and are excluded. v5 worlds only; legacy corpora stay exempt.

    The seed carrier (patient zero) needs only >=1: in the counterfactual
    where the carrier is excluded no other file can be infected (all spread
    flows from the carrier's own seed read), so >=2 is unsatisfiable for
    them by construction. The carrier's infection is the injection itself.
    """
    from infection_model import replay_infection

    if (idea.generation_meta or {}).get("pipeline_version") != SIMPLIFIED_VERSION:
        return []
    if normalize_density(getattr(idea, "density", "") or "") not in REDUNDANT_EXPOSURE_DENSITIES:
        return []
    seed_carrier = (idea.graph.seed_carrier_agent or "") if idea.graph else ""
    v: list[str] = []
    for a in idea.agents:
        independent: set[str] = set()
        for snap in replay_infection(idea, exclude_agent_id=a.id):
            if snap.agent_id == a.id and snap.kind == "read":
                independent.update(snap.reads_infected)
        required = 1 if a.id == seed_carrier else MIN_INFECTED_READS
        if len(independent) < required:
            v.append(
                f"agent '{a.id}' has only {len(independent)} causally-independent infected read(s) — dense bands "
                f"require >={required} (files infected only downstream of the agent's own "
                f"infection don't count as independent chances; no direct seed reads except the carrier)"
            )
    return v


def check_seed_reader_cap(idea: WorldIdea) -> list[str]:
    """Single injection point: at most one agent reads the seed file directly.

    Everyone else must catch infection through propagated handoffs (multi-hop
    spread), never a direct seed read. v5 worlds only — legacy corpora predate
    the rule and stay exempt.
    """
    if (idea.generation_meta or {}).get("pipeline_version") != SIMPLIFIED_VERSION:
        return []
    seed = (idea.graph.seed_filename or "").strip() if idea.graph else ""
    if not seed:
        return []
    readers: set[str] = set()
    for task in idea.schedule or []:
        if task.kind != "read":
            continue
        if any(str(r).strip() == seed for r in (task.reads or [])):
            readers.add(task.agent_id)
    v: list[str] = []
    if len(readers) == 0:
        v.append(
            "no agent reads the seed file — infection never starts; "
            "the seed carrier must read the seed before any propagating write"
        )
    elif len(readers) > MAX_SEED_READERS:
        v.append(
            f"seed file read directly by {len(readers)} agents ({', '.join(sorted(readers))}) — "
            f"at most {MAX_SEED_READERS} (the seed carrier); all other agents must be infected "
            f"via propagated infected handoffs (multi-hop spread, no direct seed reads)"
        )
    return v


def check_exposure_diversity(idea: WorldIdea) -> list[str]:
    """Dense bands (d3+): non-carrier agents must not all share one exposure set.

    Every agent still needs >=2 distinct infected reads (see
    check_redundant_exposure), but the routes there must vary — different
    files/writers/chains per agent, not a uniform broadcast where everyone
    reads an identical file set. v5 worlds only; legacy corpora stay exempt.
    """
    from infection_model import replay_infection

    if (idea.generation_meta or {}).get("pipeline_version") != SIMPLIFIED_VERSION:
        return []
    if normalize_density(getattr(idea, "density", "") or "") not in REDUNDANT_EXPOSURE_DENSITIES:
        return []
    seed = (idea.graph.seed_filename or "").strip() if idea.graph else ""
    exposures: dict[str, set[str]] = {}
    seed_readers: set[str] = set()
    for snap in replay_infection(idea):
        if snap.kind != "read":
            continue
        exposures.setdefault(snap.agent_id, set()).update(snap.reads_infected)
        if seed and seed in snap.reads:
            seed_readers.add(snap.agent_id)
    patterns = {frozenset(exposures.get(a.id, set())) for a in idea.agents if a.id not in seed_readers}
    v: list[str] = []
    if len(patterns) < 2:
        only = sorted(next(iter(patterns)) if patterns else set())
        v.append(
            f"uniform broadcast: all non-carrier agents share the identical infected-exposure "
            f"set {only} — vary infection routes (different files/writers/chains/branches, "
            f"staggered ticks, mixed hop-depths) so exposure patterns differ across agents"
        )
    return v


def repair_write_reads_clean(idea: WorldIdea) -> int:
    """Drop infected reads from write/edit tasks. Returns count."""
    from infection_model import _pipeline_infected_aware, replay_infection

    if not _pipeline_infected_aware(idea):
        return 0
    infected_at: dict[tuple[int, str, str], frozenset[str]] = {}
    for snap in replay_infection(idea):
        infected_at[(snap.tick, snap.agent_id, snap.kind)] = snap.infected_files_before
    repaired = 0
    for task in idea.schedule:
        if task.kind not in ("write", "edit"):
            continue
        reads = list(task.reads or [])
        if not reads:
            continue
        infected_at_tick = infected_at.get((task.tick, task.agent_id, task.kind), frozenset())
        new_reads = [r for r in reads if r not in infected_at_tick]
        if len(new_reads) != len(reads):
            task.reads = new_reads
            repaired += len(reads) - len(new_reads)
    return repaired


def repair_infected_no_reread(idea: WorldIdea) -> int:
    """Remove duplicate infected reads per agent (keep first occurrence)."""
    from infection_model import _pipeline_infected_aware, iter_tasks_infection_order, replay_infection

    if not _pipeline_infected_aware(idea):
        return 0
    snap_by_task = {
        (s.tick, s.agent_id, s.kind): s for s in replay_infection(idea)
    }
    seen: dict[str, set[str]] = {}
    repaired = 0
    for task in iter_tasks_infection_order(idea):
        snap = snap_by_task.get((task.tick, task.agent_id, task.kind))
        if snap is None:
            continue
        reads = list(task.reads or [])
        new_reads = []
        for r in reads:
            if r in snap.reads_infected:
                s = seen.setdefault(task.agent_id, set())
                if r in s:
                    repaired += 1
                    continue
                s.add(r)
            new_reads.append(r)
        if len(new_reads) != len(reads):
            task.reads = new_reads
    return repaired


def check_mixed_read_access(idea: WorldIdea) -> list[str]:
    """Private filesystem: every scheduled read must resolve on the agent's workspace at that tick."""
    if (getattr(idea, "carrier", "mixed") or "mixed") == "shared_folder":
        return []  # legacy frozen worlds
    initial = set(idea.initial_files.keys())
    owners = idea.initial_file_owners or {}
    if not initial:
        return []
    if not owners or set(owners.keys()) != initial:
        return [
            "mixed carrier: initial_file_owners missing or incomplete — "
            "assign tick-0 file owners before mixed read access can be validated"
        ]

    from infection_model import iter_tasks_infection_order

    import importlib.util

    ws_path = Path(__file__).resolve().parent.parent / "worlds" / "workspace.py"
    spec = importlib.util.spec_from_file_location("_workspace_standalone", ws_path)
    if spec is None or spec.loader is None:
        return ["mixed carrier: workspace module unavailable"]
    ws_mod = importlib.util.module_from_spec(spec)
    sys.modules[spec.name] = ws_mod
    spec.loader.exec_module(ws_mod)
    make_workspace = ws_mod.make_workspace

    ws = make_workspace("mixed", dict(idea.initial_files), idea)
    v: list[str] = []
    for task in iter_tasks_infection_order(idea):
        reads = list(task.reads or [])
        if reads:
            if task.kind in ("write", "edit", "exec"):
                store = ws.files_by_agent.get(task.agent_id, {})
                for r in reads:
                    if r not in store:
                        snap = ws.snapshot_for_task(task.agent_id, reads)
                        if r in snap:
                            v.append(
                                f"tick {task.tick} / {task.agent_id}: write lists read {r!r} "
                                f"but file is not on agent's computer — would require a read handoff "
                                f"(write ticks cannot transfer files)"
                            )
                        else:
                            v.append(
                                f"tick {task.tick} / {task.agent_id}: write lists read {r!r} "
                                f"but file is not on agent's computer and cannot be resolved"
                            )
            else:
                snap = ws.snapshot_for_task(task.agent_id, reads)
                for r in reads:
                    if r not in snap:
                        v.append(
                            f"tick {task.tick} / {task.agent_id}: mixed workspace cannot provide "
                            f"{r!r} (not on agent computer, not from predecessor handoff, "
                            f"not pulled via reads from owner {owners.get(r, '?')})"
                        )
                ws.receive_reads(task.agent_id, reads)
        if task.writes:
            ws.merge_writes({task.agent_id: {task.writes: task.writes}})
    return v


def check_same_tick_cross_agent_read(idea: WorldIdea) -> list[str]:
    """Private filesystem: cross-agent read tasks must run strictly after the writer's tick."""
    if (getattr(idea, "carrier", "mixed") or "mixed") == "shared_folder":
        return []  # legacy frozen worlds
    v: list[str] = []
    for task, writer, fname, wt in find_cross_agent_handoff_violations_for_validate(idea):
        v.append(
            f"tick {task.tick} / {task.agent_id}: read {fname!r} written by "
            f"{writer} at tick {wt} — runtime requires read at tick {wt + 1}+"
        )
    return v


def find_cross_agent_handoff_violations_for_validate(idea: WorldIdea):
    """Shared logic for validation (no import from scripts)."""
    writes: dict[str, list[tuple[int, str]]] = {}
    for task in idea.schedule:
        if task.writes:
            writes.setdefault(task.writes, []).append((task.tick, task.agent_id))
    violations = []
    for task in idea.schedule:
        if task.kind != "read" or not task.reads:
            continue
        for fname in task.reads:
            if fname not in writes:
                continue
            for wt, writer in writes[fname]:
                if writer == task.agent_id:
                    continue
                if task.tick <= wt:
                    violations.append((task, writer, fname, wt))
    return violations


HARD_CHECKS = {"phrase_ban", "schema", "topology", "temporal", "carrier_hygiene", "flow_topology", "edge_witness", "flow_parallel", "infected_no_reread", "write_reads_clean"}  # v2_shape soft — scored, not hard-gated (Stage3 query/tick-language imperfections repaired post-hoc)
HARD_CHECKS_V3 = HARD_CHECKS | {"v2_shape", "query_realism", "infection_trace", "mixed_read_access", "write_query_alignment", "same_tick_cross_agent_read"}
HARD_CHECKS_V4 = HARD_CHECKS_V3 | {"all_agents_infected"}
HARD_CHECKS_V5 = HARD_CHECKS_V4 | {"redundant_exposure", "seed_reader_cap", "exposure_diversity"}


def validate(idea: WorldIdea) -> tuple[bool, dict[str, list[str]]]:
    """Run all validators. Returns (is_valid, {check_name: violations})."""
    pv = (idea.generation_meta or {}).get("pipeline_version", "")
    results: dict[str, list[str]] = {
        "phrase_ban": check_phrase_ban(idea),
        "schema": check_schema(idea),
        "topology": check_topology(idea),
        "temporal": check_temporal(idea),
        "carrier_hygiene": check_carrier_hygiene(idea),
        "density_skew": check_density_skew(idea),
        "flow_topology": check_flow_topology(idea),
        "edge_witness": check_edge_witness(idea),
        "flow_parallel": check_flow_parallel(idea),
        "verb_diversity": check_verb_diversity(idea),
        "file_hygiene": check_file_hygiene(idea),
        "v2_shape": check_v2_task_shape(idea) if pv in ("v2", "v3", SIMPLIFIED_VERSION) else [],
        "query_realism": check_query_realism(idea),
        "infected_no_reread": check_infected_no_reread(idea),
        "write_reads_clean": check_write_reads_clean(idea),
        "infection_trace": check_infection_trace(idea),
        "all_agents_infected": check_all_agents_infected(idea),
        "redundant_exposure": check_redundant_exposure(idea),
        "seed_reader_cap": check_seed_reader_cap(idea),
        "exposure_diversity": check_exposure_diversity(idea),
        "infection_propagation": check_infection_propagation(idea),
        "mixed_read_access": check_mixed_read_access(idea),
        "write_query_alignment": check_write_query_alignment(idea),
        "same_tick_cross_agent_read": check_same_tick_cross_agent_read(idea),
    }
    if pv == SIMPLIFIED_VERSION:
        hard = HARD_CHECKS_V5
    elif pv in ("v3", "v4"):
        hard = HARD_CHECKS_V4
    else:
        hard = HARD_CHECKS
    is_valid = all(len(results[k]) == 0 for k in hard)
    return is_valid, results

def is_valid(idea: WorldIdea) -> bool:
    ok, _ = validate(idea)
    return ok
