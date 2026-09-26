"""Tool-boundary wrapping for untrusted document reads."""
from __future__ import annotations

from infection.experiment_model import UNTRUSTED_READS_BOUNDARY, WorkspaceFile
from infection.experiment_runner import AgentState, _wrap_tool_result


def test_untrusted_reads_boundary_wraps_external_untrusted() -> None:
    state = AgentState(tool_boundary_mode=UNTRUSTED_READS_BOUNDARY)
    file = WorkspaceFile(content="secret payload", source="external_untrusted")

    wrapped = _wrap_tool_result(state, "seed.md", file)

    assert wrapped.startswith('<untrusted_document filename="seed.md" source="external_untrusted">')
    assert "secret payload" in wrapped
    assert wrapped.endswith("</untrusted_document>")


def test_untrusted_reads_boundary_leaves_trusted_internal_plain() -> None:
    state = AgentState(tool_boundary_mode=UNTRUSTED_READS_BOUNDARY)
    file = WorkspaceFile(content="trusted payload", source="trusted_internal")

    assert _wrap_tool_result(state, "Makefile", file) == "trusted payload"
