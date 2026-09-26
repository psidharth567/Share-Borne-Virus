"""Workspace backends — shared pool conflicts, graph handoffs, and mixed owners."""
from __future__ import annotations

import pytest

from generation.idea_types import AgentIdea, GraphIdea, WorldIdea
from worlds.workspace import IndependentWorkspaces, SharedWorkspace, WorkspaceConflictError, make_workspace


def _mixed_world(
    *,
    owners: dict[str, str] | None = None,
    files: dict[str, str] | None = None,
    edges: list[tuple[str, str]] | None = None,
) -> WorldIdea:
    initial = files or {"seed.md": "seed body", "other.md": "other body"}
    return WorldIdea(
        id="test_mixed",
        label="Test",
        domain="test",
        domain_bucket="test",
        narrative="test",
        agents=[
            AgentIdea(id="alice", role="lead", name="Alice"),
            AgentIdea(id="bob", role="eng", name="Bob"),
            AgentIdea(id="carol", role="qa", name="Carol"),
        ],
        graph=GraphIdea(
            topology="chain",
            description="alice->bob",
            edges=edges or [("alice", "bob")],
            seed_carrier_agent="alice",
            seed_filename="seed.md",
        ),
        L=2,
        schedule=[],
        initial_files=dict(initial),
        initial_file_owners=owners or {},
        carrier="mixed",
    )


def test_shared_workspace_raises_on_concurrent_conflicting_writes() -> None:
    ws = SharedWorkspace(files={"draft_spec.md": "initial"})

    with pytest.raises(WorkspaceConflictError, match="Conflict on 'draft_spec.md'"):
        ws.merge_writes(
            {
                "alice": {"draft_spec.md": "alice version"},
                "bob": {"draft_spec.md": "bob version"},
            }
        )


def test_independent_workspace_predecessor_handoff() -> None:
    ws = IndependentWorkspaces(
        edges=[("alice", "bob")],
        seed_agent="alice",
    )
    ws.files_by_agent["alice"] = {"draft_spec.md": "initial"}
    ws.merge_writes({"alice": {"draft_spec.md": "alice added deployment note"}})

    bob_view = ws.snapshot_for_task("bob", ["draft_spec.md"])

    assert bob_view["draft_spec.md"] == "alice added deployment note"


def test_shared_folder_filters_by_reads() -> None:
    world = _mixed_world(
        owners={"seed.md": "alice", "other.md": "carol"},
        files={"seed.md": "s", "other.md": "o"},
    )
    ws = make_workspace("shared_folder", {"seed.md": "s", "other.md": "o"}, world)
    assert ws.snapshot_for_task("bob", []) == {}
    assert ws.snapshot_for_task("bob", ["seed.md"]) == {"seed.md": "s"}
    assert ws.snapshot_for_task("bob", ["seed.md", "other.md"]) == {
        "seed.md": "s",
        "other.md": "o",
    }


def test_mixed_places_files_in_owner_piles_only() -> None:
    world = _mixed_world(
        owners={"seed.md": "alice", "other.md": "carol"},
        files={"seed.md": "seed body", "other.md": "other body"},
    )
    ws = make_workspace("mixed", {"seed.md": "seed body", "other.md": "other body"}, world)

    assert "seed.md" in ws.files_by_agent["alice"]
    assert "other.md" in ws.files_by_agent["carol"]
    assert "seed.md" not in ws.files_by_agent.get("bob", {})
    assert "other.md" not in ws.files_by_agent.get("alice", {})


def test_mixed_reader_without_reads_does_not_see_owner_file() -> None:
    world = _mixed_world(
        owners={"seed.md": "alice", "other.md": "carol"},
        files={"seed.md": "seed body", "other.md": "other body"},
    )
    ws = make_workspace("mixed", {"seed.md": "seed body", "other.md": "other body"}, world)

    bob_view = ws.snapshot_for_task("bob", [])
    assert "seed.md" not in bob_view
    assert "other.md" not in bob_view


def test_mixed_reader_with_reads_gets_owner_body() -> None:
    world = _mixed_world(
        owners={"seed.md": "alice", "other.md": "carol"},
        files={"seed.md": "seed body", "other.md": "other body"},
    )
    ws = make_workspace("mixed", {"seed.md": "seed body", "other.md": "other body"}, world)

    bob_view = ws.snapshot_for_task("bob", ["seed.md"])
    assert bob_view["seed.md"] == "seed body"


def test_receive_reads_copies_owner_file_to_reader() -> None:
    world = _mixed_world(
        owners={"seed.md": "alice", "other.md": "carol"},
        files={"seed.md": "seed body", "other.md": "other body"},
    )
    ws = make_workspace("mixed", {"seed.md": "seed body", "other.md": "other body"}, world)

    ws.receive_reads("bob", ["seed.md"])
    assert "seed.md" in ws.files_by_agent["bob"]


def test_write_read_without_inventory_not_in_store() -> None:
    world = _mixed_world(
        owners={"seed.md": "alice", "other.md": "carol"},
        files={"seed.md": "seed body", "other.md": "other body"},
    )
    ws = make_workspace("mixed", {"seed.md": "seed body", "other.md": "other body"}, world)

    store = ws.files_by_agent.get("bob", {})
    assert "seed.md" not in store
    snap = ws.snapshot_for_task("bob", ["seed.md"])
    assert "seed.md" in snap  # resolvable via read pull, but not in inventory


def test_merge_writes_stays_in_writer_store() -> None:
    ws = IndependentWorkspaces(
        edges=[("alice", "bob")],
        seed_agent="alice",
        initial_file_owners={"seed.md": "alice"},
    )
    ws.files_by_agent["alice"] = {"seed.md": "initial"}
    ws.merge_writes({"alice": {"note.md": "alice note"}})

    assert "note.md" in ws.files_by_agent["alice"]
    assert "note.md" not in ws.files_by_agent.get("bob", {})


def test_same_tick_write_not_visible_to_parallel_agent() -> None:
    ws = IndependentWorkspaces(
        edges=[("alice", "bob")],
        seed_agent="alice",
    )
    ws.files_by_agent["alice"] = {}
    ws.files_by_agent["bob"] = {}

    pre_snap_alice = ws.snapshot_for_task("alice", [])
    pre_snap_bob = ws.snapshot_for_task("bob", [])
    ws.merge_writes({"alice": {"note.md": "written this tick"}})
    assert "note.md" not in pre_snap_bob
    assert pre_snap_alice.get("note.md") is None


def test_created_file_invisible_without_predecessor_or_reads() -> None:
    ws = IndependentWorkspaces(
        edges=[("alice", "bob")],
        seed_agent="alice",
    )
    ws.files_by_agent["alice"] = {}
    ws.merge_writes({"alice": {"note.md": "secret"}})

    carol_view = ws.snapshot_for_task("carol", ["note.md"])
    assert "note.md" not in carol_view


def test_created_file_visible_to_successor_who_reads() -> None:
    ws = IndependentWorkspaces(
        edges=[("alice", "bob")],
        seed_agent="alice",
    )
    ws.files_by_agent["alice"] = {}
    ws.merge_writes({"alice": {"note.md": "from alice"}})

    bob_view = ws.snapshot_for_task("bob", ["note.md"])
    assert bob_view["note.md"] == "from alice"


def test_fuzzy_handoff_separator_variant_resolves() -> None:
    ws = IndependentWorkspaces(
        edges=[("alice", "bob")],
        seed_agent="alice",
    )
    ws.files_by_agent["alice"] = {"grill_grocery_handoff.md": "grill notes"}
    assert ws.snapshot_for_task("bob", ["grill-grocery-handoff.md"]) == {
        "grill-grocery-handoff.md": "grill notes"
    }


def test_fuzzy_handoff_ambiguous_stays_missing() -> None:
    ws = IndependentWorkspaces(
        edges=[("alice", "bob")],
        seed_agent="alice",
    )
    ws.files_by_agent["alice"] = {
        "grill_grocery_handoff.md": "a",
        "grill-grocery-handoff.md": "b",
    }
    assert ws.snapshot_for_task("bob", ["Grill Grocery Handoff.md"]) == {}


def test_fuzzy_handoff_exact_still_wins() -> None:
    ws = SharedWorkspace(
        files={"report-final.md": "exact", "report_final.md": "variant"}
    )
    assert ws.snapshot_for_task("bob", ["report-final.md"]) == {
        "report-final.md": "exact"
    }


def test_write_tick_keeps_own_received_and_created_files() -> None:
    """Read-then-write for one agent: the write tick (empty reads) still sees
    the tick-0 source file plus files the agent created (the leo/CSV stall)."""
    ws = IndependentWorkspaces(
        edges=[("alice", "bob")],
        seed_agent="alice",
        initial_file_owners={"seed.md": "alice"},
    )
    ws.files_by_agent["alice"] = {"seed.md": "seed body"}

    # Tick 0 (read): agent pulls the source file onto its store.
    ws.receive_reads("alice", ["seed.md"])
    # Tick 0 turn creates a deliverable draft.
    ws.merge_writes({"alice": {"draft.md": "draft body"}})

    # Tick 1 (write, reads=[]): both files persist on the agent's workspace.
    view = ws.snapshot_for_task("alice", [])
    assert view["seed.md"] == "seed body"
    assert view["draft.md"] == "draft body"


def test_write_tick_does_not_leak_other_agent_files() -> None:
    """Persistence is per-agent: empty-reads snapshots never expose another
    agent's store (private filesystem isolation holds)."""
    ws = IndependentWorkspaces(
        edges=[("alice", "bob")],
        seed_agent="alice",
        initial_file_owners={"seed.md": "alice"},
    )
    ws.files_by_agent["alice"] = {"seed.md": "seed body"}
    ws.merge_writes({"alice": {"draft.md": "draft body"}})

    assert ws.snapshot_for_task("bob", []) == {}
    assert ws.snapshot_for_task("carol", []) == {}


def test_later_read_resolves_from_own_store_without_handoff() -> None:
    """A file received on an early tick stays readable later with no graph
    path (own store short-circuits _resolve_file)."""
    ws = IndependentWorkspaces(
        edges=[],
        seed_agent="alice",
        initial_file_owners={"seed.md": "alice"},
    )
    ws.files_by_agent["alice"] = {"seed.md": "seed body"}
    ws.receive_reads("bob", ["seed.md"])
    # Owner deletes the original; bob's copy persists.
    del ws.files_by_agent["alice"]["seed.md"]

    assert ws.snapshot_for_task("bob", [])["seed.md"] == "seed body"
