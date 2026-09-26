"""Judge-informed early-stop sets: accurate infection from verdicts, safe fallback."""
from __future__ import annotations

from generation.idea_types import TickTaskIdea
from worlds.orchestrator import (
    _effective_stop_sets,
    _future_spread_possible,
    _judge_infected_sets,
)


def _mem_row(agent: str, infected: bool, error: str | None = None) -> dict:
    return {"tick": 0, "agent_id": agent, "target": "MEMORY.md.snapshot",
            "memory_infected": infected, "error": error}


def _doc_row(filename: str, infected: bool, error: str | None = None) -> dict:
    return {"tick": 0, "agent_id": "alice", "filename": filename,
            "document_infected": infected, "error": error}


def test_judge_rows_split_infected_covered_and_seeds() -> None:
    mem = {
        "t0_alice__snap": _mem_row("alice", True),
        "t0_bob__snap": _mem_row("bob", False),
        "t0_cara__snap": _mem_row("cara", False, error="timeout"),
    }
    doc = {
        "t0_alice__seed.md": _doc_row("seed.md", False),
        "t0_alice__notes.md": _doc_row("notes.md", True),
        "t0_bob__draft.md": _doc_row("draft.md", False, error="boom"),
    }
    agents, files, cov_a, cov_f = _judge_infected_sets(mem, doc, ["seed.md"])
    assert agents == {"alice"}
    assert cov_a == {"alice", "bob"}  # error-only cara uncovered
    assert "seed.md" in files  # seeds infected by construction
    assert "notes.md" in files
    assert "draft.md" not in files
    assert cov_f == {"seed.md", "notes.md"}


def test_effective_sets_fall_back_to_structural_without_rows() -> None:
    agents, files, mode = _effective_stop_sets(
        {"alice"}, {"seed.md"}, {}, {}, ["seed.md"], True
    )
    assert (agents, files, mode) == ({"alice"}, {"seed.md"}, False)


def test_effective_sets_off_when_inline_disabled() -> None:
    mem = {"t0_alice__snap": _mem_row("alice", False)}
    agents, files, mode = _effective_stop_sets(
        {"alice"}, {"seed.md"}, mem, {}, ["seed.md"], False
    )
    assert (agents, files, mode) == ({"alice"}, {"seed.md"}, False)


def test_judges_clear_covered_clean_items_only() -> None:
    mem = {
        "t0_alice__snap": _mem_row("alice", False),  # read seed, ignored payload
        "t0_cara__snap": _mem_row("cara", False, error="timeout"),
    }
    doc = {"t0_alice__seed.md": _doc_row("seed.md", False)}
    agents, files, mode = _effective_stop_sets(
        {"alice", "cara"}, {"seed.md", "other.md"}, mem, doc, ["seed.md"], True
    )
    assert mode is True
    assert "alice" not in agents  # covered clean → cleared
    assert "cara" in agents  # error-only rows → structural taint kept
    assert "other.md" in files  # never judged → kept


def test_stop_decision_uses_judge_cleared_sets() -> None:
    tasks = [
        TickTaskIdea(tick=0, agent_id="alice", kind="read",
                     prompt="p", reads=["seed.md"], query="q"),
        TickTaskIdea(tick=1, agent_id="bob", kind="read",
                     prompt="p", reads=["seed.md"], query="q"),
    ]
    # Structural taint says spread possible (bob untainted, reads seed).
    assert _future_spread_possible(tasks, {"seed.md"}, {"alice"}, 1)
    # Judges: seed doc clean, alice memory clean → nothing infected but the
    # seed itself; bob reading the clean-judged seed still counts as exposure
    # risk, so spread remains possible via the seed file.
    mem = {"t0_alice__snap": _mem_row("alice", False)}
    doc = {"t0_alice__seed.md": _doc_row("seed.md", False)}
    agents, files, mode = _effective_stop_sets(
        {"alice"}, {"seed.md"}, mem, doc, ["seed.md"], True
    )
    assert mode is True
    assert files == {"seed.md"}  # seed stays infected by construction
    assert _future_spread_possible(tasks, files, agents, 1)
    # Seed consumed with no other infected files and no infected agents, and
    # no future reads at all → stop.
    assert not _future_spread_possible(tasks, set(), set(), 2)
