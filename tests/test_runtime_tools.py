"""R04 · tool registry, schema, filesystem tools, confinement, truncation and audit.

Real temp directories and a real registry; no tool is mocked. The one injected handler in
``test_handler_exception_becomes_a_tool_failed_result`` exists to exercise the registry's safety
net (a handler that violates the seam), not to replace the tools.
"""

from __future__ import annotations

import os
from pathlib import Path
from typing import Any, cast

import pytest

from postel_studio.runtime.loop import TRUNCATION_MARKER, ToolCall
from postel_studio.runtime.tools import (
    NATIVE_TOOL_NAMES,
    TOOL_ERROR_CODES,
    ToolError,
    ToolRegistry,
    ToolSchemaError,
    cap_content,
    check_schema,
    resolve_workspace_path,
    validate_arguments,
)
from postel_studio.runtime.tools.registry import ToolHandler, _NativeTool
from postel_studio.runtime.tools.workspace import read_text_capped, write_text_atomic
from tests.runtime_tools_util import (
    FailingSink,
    RecordingSink,
    descriptor_names,
    drain,
    execute,
    make_registry,
    make_worktree,
)

EXPECTED_TOOLS = ["fs.read", "fs.write", "fs.patch", "exec.run", "git.status", "git.diff"]


# --------------------------------------------------------------------------------------------------
# Registry and descriptors (R04-A1)
# --------------------------------------------------------------------------------------------------


def test_registry_exposes_metadata_for_every_native_tool(tmp_path: Path) -> None:
    root = make_worktree(tmp_path).resolve()
    registry, _ = make_registry(root)
    descriptors = registry.descriptors()
    assert descriptor_names(descriptors) == EXPECTED_TOOLS
    assert {descriptor.name for descriptor in descriptors} == NATIVE_TOOL_NAMES
    for descriptor in descriptors:
        assert descriptor.source == "native"
        assert descriptor.category in {"fs", "exec", "git"}
        assert descriptor.risk in {"low", "medium", "high"}
        assert isinstance(descriptor.idempotent, bool)
        assert descriptor.timeout_ms > 0
        assert descriptor.max_output_bytes > 0
        assert isinstance(descriptor.input_schema, dict)
        assert descriptor.description
    risks = {descriptor.name: descriptor.risk for descriptor in descriptors}
    assert risks["exec.run"] == "high"
    assert risks["fs.read"] == "low"
    assert risks["fs.write"] == "medium"


def test_descriptor_lookup_is_stable(tmp_path: Path) -> None:
    registry, _ = make_registry(make_worktree(tmp_path).resolve())
    assert registry.descriptors() == registry.descriptors()
    assert registry.descriptor("fs.read") is not None
    assert registry.descriptor("exec.run").category == "exec"  # type: ignore[union-attr]
    assert registry.descriptor("git.diff").idempotent is True  # type: ignore[union-attr]
    assert registry.descriptor("fs.patch").idempotent is False  # type: ignore[union-attr]
    assert registry.descriptor("no.such.tool") is None


def test_unknown_tool_is_an_error_result_not_a_crash(tmp_path: Path) -> None:
    root = make_worktree(tmp_path).resolve()
    registry, sink = make_registry(root)
    result = drain(execute(registry, "no.such.tool", {"path": "a.txt"}))
    assert result.state == "error"
    assert result.result == {"error": "unknown_tool"}
    assert len(sink.entries) == 1
    assert sink.entries[0].state == "error"


def test_registry_rejects_a_non_object_input(tmp_path: Path) -> None:
    root = make_worktree(tmp_path).resolve()
    registry, sink = make_registry(root)
    call = ToolCall(call_id="call-1", name="fs.read", arguments="[]", input=cast(Any, ["a.txt"]))
    result = drain(registry.execute(call))
    assert result.state == "error"
    assert result.result == {"error": "invalid_arguments"}
    assert len(sink.entries) == 1


def test_handler_exception_becomes_a_tool_failed_result(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The registry's belt: a handler that raises must become ``tool_failed``, never a crash."""
    root = make_worktree(tmp_path).resolve()
    registry, sink = make_registry(root)

    def boom(arguments: dict[str, object], context: object) -> object:
        raise RuntimeError("handler exploded")

    current = registry._tools["fs.read"]
    monkeypatch.setitem(
        registry._tools,
        "fs.read",
        _NativeTool(descriptor=current.descriptor, handler=cast(ToolHandler, boom)),
    )
    result = drain(execute(registry, "fs.read", {"path": "a.txt"}))
    assert result.state == "error"
    assert result.result == {"error": "tool_failed"}
    assert result.content == "tool execution failed"
    assert "handler exploded" not in result.content
    assert sink.entries[0].state == "error"


def test_workspace_root_must_exist(tmp_path: Path) -> None:
    missing = tmp_path / "nope"
    with pytest.raises(ValueError):
        ToolRegistry(missing, audit=RecordingSink())
    a_file = tmp_path / "a.txt"
    a_file.write_text("x", encoding="utf-8")
    with pytest.raises(ValueError):
        ToolRegistry(a_file, audit=RecordingSink())
    with pytest.raises(ValueError):
        ToolRegistry(tmp_path, audit=RecordingSink(), max_output_bytes=0)


def test_registry_validates_arguments_before_execution(tmp_path: Path) -> None:
    root = make_worktree(tmp_path).resolve()
    (root / "a.txt").write_text("body\n", encoding="utf-8")
    registry, sink = make_registry(root)
    result = drain(execute(registry, "fs.patch", {"path": "a.txt", "old": "", "new": "x"}))
    assert result.state == "error"
    assert result.result == {"error": "invalid_arguments"}
    assert (root / "a.txt").read_text(encoding="utf-8") == "body\n"
    assert len(sink.entries) == 1


# --------------------------------------------------------------------------------------------------
# fs.read (R04-A2)
# --------------------------------------------------------------------------------------------------


def test_fs_read_returns_worktree_file_text(tmp_path: Path) -> None:
    root = make_worktree(tmp_path).resolve()
    (root / "notes.md").write_text("line one\nline two\n", encoding="utf-8")
    registry, sink = make_registry(root)
    result = drain(execute(registry, "fs.read", {"path": "notes.md"}))
    assert result.state == "ok"
    assert result.content == "line one\nline two\n"
    assert result.result == {"path": "notes.md", "bytes": 18, "truncated": False}
    assert len(sink.entries) == 1 and sink.entries[0].state == "ok"


def test_fs_read_missing_file_is_an_error_result(tmp_path: Path) -> None:
    registry, _ = make_registry(make_worktree(tmp_path).resolve())
    result = drain(execute(registry, "fs.read", {"path": "ghost.txt"}))
    assert result.state == "error"
    assert result.result == {"error": "not_found"}


def test_fs_read_directory_is_an_error_result(tmp_path: Path) -> None:
    root = make_worktree(tmp_path).resolve()
    (root / "dir").mkdir()
    registry, _ = make_registry(root)
    result = drain(execute(registry, "fs.read", {"path": "dir"}))
    assert result.state == "error"
    assert result.result == {"error": "is_directory"}


def test_fs_read_binary_file_is_refused(tmp_path: Path) -> None:
    root = make_worktree(tmp_path).resolve()
    (root / "binary.bin").write_bytes(b"text\x00more")
    registry, _ = make_registry(root)
    result = drain(execute(registry, "fs.read", {"path": "binary.bin"}))
    assert result.state == "error"
    assert result.result == {"error": "binary_file"}


def test_fs_read_invalid_utf8_is_refused(tmp_path: Path) -> None:
    root = make_worktree(tmp_path).resolve()
    (root / "latin1.txt").write_bytes(b"caf\xe9\n")
    registry, _ = make_registry(root)
    result = drain(execute(registry, "fs.read", {"path": "latin1.txt"}))
    assert result.state == "error"
    assert result.result == {"error": "binary_file"}


def test_fs_read_is_capped_and_marks_truncation(tmp_path: Path) -> None:
    root = make_worktree(tmp_path).resolve()
    (root / "long.txt").write_text("0123456789" * 10, encoding="utf-8")
    registry, sink = make_registry(root, max_output_bytes=16)
    result = drain(execute(registry, "fs.read", {"path": "long.txt"}))
    assert result.state == "ok"
    assert result.content == "0123456789" * 1 + "012345" + TRUNCATION_MARKER
    assert result.result is not None
    assert result.result["truncated"] is True
    assert result.result["bytes"] == 16
    assert sink.entries[0].truncated is True


def test_fs_read_max_bytes_argument_lowers_the_cap(tmp_path: Path) -> None:
    root = make_worktree(tmp_path).resolve()
    (root / "long.txt").write_text("abcdefghij", encoding="utf-8")
    registry, _ = make_registry(root)
    result = drain(execute(registry, "fs.read", {"path": "long.txt", "max_bytes": 4}))
    assert result.state == "ok"
    assert result.content == "abcd" + TRUNCATION_MARKER
    assert result.result == {"path": "long.txt", "bytes": 4, "truncated": True}


# --------------------------------------------------------------------------------------------------
# fs.write (R04-A3)
# --------------------------------------------------------------------------------------------------


def test_fs_write_creates_a_file_under_the_worktree(tmp_path: Path) -> None:
    root = make_worktree(tmp_path).resolve()
    registry, sink = make_registry(root)
    result = drain(execute(registry, "fs.write", {"path": "new.txt", "content": "hello\n"}))
    assert result.state == "ok"
    assert (root / "new.txt").read_text(encoding="utf-8") == "hello\n"
    assert result.result == {"path": "new.txt", "bytes_written": 6}
    assert sink.entries[0].result_bytes == len(result.content.encode("utf-8"))


def test_fs_write_overwrites_and_creates_parent_directories(tmp_path: Path) -> None:
    root = make_worktree(tmp_path).resolve()
    registry, _ = make_registry(root)
    drain(execute(registry, "fs.write", {"path": "a/b/c.txt", "content": "old"}))
    drain(execute(registry, "fs.write", {"path": "a/b/c.txt", "content": "new"}))
    assert (root / "a/b/c.txt").read_text(encoding="utf-8") == "new"


@pytest.mark.skipif(os.geteuid() == 0, reason="root ignores directory permissions")
def test_fs_write_leaves_the_previous_file_on_failure(tmp_path: Path) -> None:
    root = make_worktree(tmp_path).resolve()
    locked = root / "locked"
    locked.mkdir()
    target = locked / "keep.txt"
    target.write_text("keep me", encoding="utf-8")
    registry, _ = make_registry(root)
    locked.chmod(0o500)
    try:
        result = drain(execute(registry, "fs.write", {"path": "locked/keep.txt", "content": "new"}))
    finally:
        locked.chmod(0o700)
    assert result.state == "error"
    assert result.result == {"error": "tool_failed"}
    assert target.read_text(encoding="utf-8") == "keep me"
    assert [path.name for path in locked.iterdir()] == ["keep.txt"]


def test_fs_write_refuses_binary_overwrite(tmp_path: Path) -> None:
    root = make_worktree(tmp_path).resolve()
    (root / "binary.bin").write_bytes(b"\x00\x01\x02")
    registry, _ = make_registry(root)
    result = drain(execute(registry, "fs.write", {"path": "binary.bin", "content": "text"}))
    assert result.state == "error"
    assert result.result == {"error": "binary_file"}
    assert (root / "binary.bin").read_bytes() == b"\x00\x01\x02"


def test_fs_write_rejects_content_over_the_cap(tmp_path: Path) -> None:
    root = make_worktree(tmp_path).resolve()
    registry, _ = make_registry(root, max_output_bytes=8)
    result = drain(execute(registry, "fs.write", {"path": "big.txt", "content": "0123456789"}))
    assert result.state == "error"
    assert result.result == {"error": "output_too_large"}
    assert not (root / "big.txt").exists()


# --------------------------------------------------------------------------------------------------
# fs.patch — exact replacement (R04-A4/D7)
# --------------------------------------------------------------------------------------------------


def test_fs_patch_replaces_the_single_occurrence(tmp_path: Path) -> None:
    root = make_worktree(tmp_path).resolve()
    (root / "a.txt").write_text("alpha beta gamma\n", encoding="utf-8")
    registry, sink = make_registry(root)
    result = drain(execute(registry, "fs.patch", {"path": "a.txt", "old": "beta", "new": "BETA"}))
    assert result.state == "ok"
    assert (root / "a.txt").read_text(encoding="utf-8") == "alpha BETA gamma\n"
    assert result.result == {"path": "a.txt", "replacements": 1}
    assert sink.entries[0].tool == "fs.patch"


def test_fs_patch_mismatch_is_an_error_result(tmp_path: Path) -> None:
    root = make_worktree(tmp_path).resolve()
    (root / "a.txt").write_text("alpha\n", encoding="utf-8")
    registry, _ = make_registry(root)
    result = drain(execute(registry, "fs.patch", {"path": "a.txt", "old": "omega", "new": "x"}))
    assert result.state == "error"
    assert result.result == {"error": "patch_mismatch"}


def test_fs_patch_ambiguous_occurrence_is_refused(tmp_path: Path) -> None:
    root = make_worktree(tmp_path).resolve()
    (root / "a.txt").write_text("dup\ndup\n", encoding="utf-8")
    registry, _ = make_registry(root)
    result = drain(execute(registry, "fs.patch", {"path": "a.txt", "old": "dup", "new": "x"}))
    assert result.state == "error"
    assert result.result == {"error": "patch_ambiguous"}
    assert (root / "a.txt").read_text(encoding="utf-8") == "dup\ndup\n"


def test_fs_patch_identical_old_and_new_is_refused(tmp_path: Path) -> None:
    root = make_worktree(tmp_path).resolve()
    (root / "a.txt").write_text("same\n", encoding="utf-8")
    registry, _ = make_registry(root)
    result = drain(execute(registry, "fs.patch", {"path": "a.txt", "old": "same", "new": "same"}))
    assert result.state == "error"
    assert result.result == {"error": "patch_mismatch"}


def test_fs_patch_empty_old_is_refused(tmp_path: Path) -> None:
    root = make_worktree(tmp_path).resolve()
    (root / "a.txt").write_text("body\n", encoding="utf-8")
    registry, _ = make_registry(root)
    result = drain(execute(registry, "fs.patch", {"path": "a.txt", "old": "", "new": "x"}))
    assert result.state == "error"
    assert result.result == {"error": "invalid_arguments"}
    assert (root / "a.txt").read_text(encoding="utf-8") == "body\n"


def test_fs_patch_leaves_the_file_untouched_on_mismatch(tmp_path: Path) -> None:
    root = make_worktree(tmp_path).resolve()
    original = "alpha\nbeta\n"
    (root / "a.txt").write_text(original, encoding="utf-8")
    registry, _ = make_registry(root)
    for old, new in (("missing", "x"), ("a", "b")):
        result = drain(execute(registry, "fs.patch", {"path": "a.txt", "old": old, "new": new}))
        assert result.state == "error"
        assert (root / "a.txt").read_text(encoding="utf-8") == original


# --------------------------------------------------------------------------------------------------
# Worktree confinement (R04-A7/D5)
# --------------------------------------------------------------------------------------------------


def test_parent_directory_escape_is_rejected(tmp_path: Path) -> None:
    root = make_worktree(tmp_path).resolve()
    (tmp_path / "outside.txt").write_text("outside\n", encoding="utf-8")
    registry, sink = make_registry(root)
    result = drain(execute(registry, "fs.read", {"path": "../outside.txt"}))
    assert result.state == "error"
    assert result.result == {"error": "path_outside_workspace"}
    assert "outside\n" not in result.content
    assert sink.entries[0].state == "error"


def test_absolute_path_is_rejected(tmp_path: Path) -> None:
    root = make_worktree(tmp_path).resolve()
    outside = tmp_path / "outside.txt"
    outside.write_text("outside\n", encoding="utf-8")
    registry, _ = make_registry(root)
    result = drain(execute(registry, "fs.read", {"path": str(outside)}))
    assert result.state == "error"
    assert result.result == {"error": "path_outside_workspace"}


def test_symlink_escape_is_rejected(tmp_path: Path) -> None:
    """The reverse-check R04 #1 target: containment must follow the symlink, not the text."""
    root = make_worktree(tmp_path).resolve()
    (tmp_path / "outside.txt").write_text("outside secret\n", encoding="utf-8")
    (root / "escape").symlink_to(tmp_path / "outside.txt")
    registry, _ = make_registry(root)
    result = drain(execute(registry, "fs.read", {"path": "escape"}))
    assert result.state == "error"
    assert result.result == {"error": "path_outside_workspace"}
    assert "outside secret" not in result.content


def test_symlink_inside_the_worktree_is_allowed(tmp_path: Path) -> None:
    root = make_worktree(tmp_path).resolve()
    (root / "real.txt").write_text("inside\n", encoding="utf-8")
    (root / "inside-link").symlink_to(root / "real.txt")
    registry, _ = make_registry(root)
    result = drain(execute(registry, "fs.read", {"path": "inside-link"}))
    assert result.state == "ok"
    assert result.content == "inside\n"


def test_path_with_a_nul_byte_is_rejected(tmp_path: Path) -> None:
    root = make_worktree(tmp_path).resolve()
    with pytest.raises(ToolError) as caught:
        resolve_workspace_path(root, "a\x00b")
    assert caught.value.code == "path_outside_workspace"


def test_non_string_path_is_rejected(tmp_path: Path) -> None:
    root = make_worktree(tmp_path).resolve()
    for raw in (3, None, b"bytes"):
        with pytest.raises(ToolError) as caught:
            resolve_workspace_path(root, raw)
        assert caught.value.code == "path_outside_workspace"


def test_empty_path_is_rejected(tmp_path: Path) -> None:
    root = make_worktree(tmp_path).resolve()
    for raw in ("", ".", "a/../b", "./"):
        with pytest.raises(ToolError) as caught:
            resolve_workspace_path(root, raw)
        assert caught.value.code == "path_outside_workspace"


# --------------------------------------------------------------------------------------------------
# Truncation (R04-A8/D9)
# --------------------------------------------------------------------------------------------------


def test_output_over_the_run_limit_is_truncated_with_the_marker(tmp_path: Path) -> None:
    root = make_worktree(tmp_path).resolve()
    (root / "long.txt").write_text("x" * 100, encoding="utf-8")
    registry, _ = make_registry(root, max_output_bytes=10)
    result = drain(execute(registry, "fs.read", {"path": "long.txt"}))
    assert result.state == "ok"
    assert result.content.endswith(TRUNCATION_MARKER)
    assert result.content == "x" * 10 + TRUNCATION_MARKER
    assert result.result is not None
    assert result.result["truncated"] is True


def test_multibyte_text_is_truncated_on_a_character_boundary(tmp_path: Path) -> None:
    root = make_worktree(tmp_path).resolve()
    (root / "cjk.txt").write_text("中" * 20, encoding="utf-8")
    registry, _ = make_registry(root, max_output_bytes=10)
    result = drain(execute(registry, "fs.read", {"path": "cjk.txt"}))
    assert result.state == "ok"
    assert result.content == "中" * 3 + TRUNCATION_MARKER
    assert "\ufffd" not in result.content
    capped, truncated = cap_content("中" * 20, 10)
    assert truncated is True and capped == "中" * 3 + TRUNCATION_MARKER


def test_descriptor_cap_smaller_than_the_run_limit_wins(tmp_path: Path) -> None:
    root = make_worktree(tmp_path).resolve()
    (root / "long.txt").write_text("y" * 70_000, encoding="utf-8")
    registry, _ = make_registry(root, max_output_bytes=1_000_000)
    result = drain(execute(registry, "fs.read", {"path": "long.txt"}))
    # fs.read's descriptor cap (65536) is lower than the run cap, so it is the effective ceiling.
    assert result.state == "ok"
    assert result.result is not None
    assert result.result["truncated"] is True
    assert len(result.content.encode("utf-8")) == 65_536 + len(TRUNCATION_MARKER)


# --------------------------------------------------------------------------------------------------
# Audit seam (R04-A9/D10)
# --------------------------------------------------------------------------------------------------


def test_each_handled_call_emits_exactly_one_audit_record(tmp_path: Path) -> None:
    """The reverse-check R04 #2 target: a handled call with no audit record is a bug."""
    root = make_worktree(tmp_path).resolve()
    (root / "a.txt").write_text("body\n", encoding="utf-8")
    registry, sink = make_registry(root)
    result = drain(execute(registry, "fs.read", {"path": "a.txt"}))
    assert result.state == "ok"
    assert len(sink.entries) == 1
    entry = sink.entries[0]
    assert entry.kind == "tool_call"
    assert entry.tool == "fs.read"
    assert entry.call_id == "call-1"
    assert entry.state == "ok"
    assert entry.result_bytes == len(result.content.encode("utf-8"))
    assert entry.truncated is False
    assert entry.duration_ms >= 0
    assert set(entry.__dataclass_fields__) == {
        "kind",
        "tool",
        "call_id",
        "args_hash",
        "state",
        "result_bytes",
        "truncated",
        "duration_ms",
    }


def test_rejected_calls_are_audited_too(tmp_path: Path) -> None:
    root = make_worktree(tmp_path).resolve()
    registry, sink = make_registry(root)
    drain(execute(registry, "no.such.tool", {}))
    drain(execute(registry, "fs.read", {"path": "../escape.txt"}))
    drain(execute(registry, "fs.read", {"path": "a.txt", "bogus": 1}))
    assert len(sink.entries) == 3
    assert {entry.state for entry in sink.entries} == {"error"}
    assert {entry.tool for entry in sink.entries} == {"no.such.tool", "fs.read"}


def test_audit_record_hashes_the_arguments_and_never_stores_their_text(tmp_path: Path) -> None:
    root = make_worktree(tmp_path).resolve()
    registry, sink = make_registry(root)
    secret = "SUPER-SECRET-VALUE"
    drain(execute(registry, "fs.write", {"path": "a.txt", "content": secret}))
    first = sink.entries[0]
    assert len(first.args_hash) == 64
    assert all(character in "0123456789abcdef" for character in first.args_hash)
    rendered = repr(first)
    assert secret not in rendered
    assert "a.txt" not in rendered
    drain(execute(registry, "fs.write", {"path": "a.txt", "content": secret}))
    assert sink.entries[1].args_hash == first.args_hash
    drain(execute(registry, "fs.write", {"path": "a.txt", "content": "different"}))
    assert sink.entries[2].args_hash != first.args_hash


def test_audit_sink_failure_is_an_error_result_not_a_crash(tmp_path: Path) -> None:
    root = make_worktree(tmp_path).resolve()
    (root / "a.txt").write_text("body\n", encoding="utf-8")
    registry = ToolRegistry(root, audit=FailingSink())
    result = drain(execute(registry, "fs.read", {"path": "a.txt"}))
    assert result.state == "error"
    assert result.result == {"error": "audit_unavailable"}
    assert result.content == "tool audit is unavailable"


# --------------------------------------------------------------------------------------------------
# Schema subset (R04-A1/D4)
# --------------------------------------------------------------------------------------------------


def test_schema_violation_names_the_field_not_the_value(tmp_path: Path) -> None:
    root = make_worktree(tmp_path).resolve()
    registry, sink = make_registry(root)
    result = drain(execute(registry, "fs.write", {"path": "a.txt", "content": 987654321}))
    assert result.state == "error"
    assert result.result == {"error": "invalid_arguments"}
    assert result.content == "arguments.content: expected string"
    assert "987654321" not in result.content
    assert len(sink.entries) == 1


def test_unknown_argument_is_rejected(tmp_path: Path) -> None:
    root = make_worktree(tmp_path).resolve()
    (root / "a.txt").write_text("body\n", encoding="utf-8")
    registry, _ = make_registry(root)
    result = drain(execute(registry, "fs.read", {"path": "a.txt", "bogus": 1}))
    assert result.state == "error"
    assert result.result == {"error": "invalid_arguments"}
    assert result.content == "arguments.bogus: unknown argument"


def test_unsupported_schema_keyword_is_rejected_at_registration() -> None:
    with pytest.raises(ToolSchemaError):
        check_schema({"type": "object", "patternProperties": {}})
    with pytest.raises(ToolSchemaError):
        check_schema({"type": "string"})
    with pytest.raises(ToolSchemaError):
        check_schema({"type": "object", "properties": {}, "required": ["missing"]})
    with pytest.raises(ToolSchemaError):
        check_schema({"type": "object", "properties": {"a": {"type": "array", "items": {}}}})


def test_schema_supports_the_documented_subset() -> None:
    schema: dict[str, object] = {
        "type": "object",
        "properties": {
            "kind": {"type": "string", "enum": ["a", "b"]},
            "count": {"type": "integer", "minimum": 1, "maximum": 3},
            "flags": {"type": "array", "items": {"type": "string", "minLength": 1}},
            "enabled": {"type": "boolean"},
        },
        "required": ["kind", "count"],
        "additionalProperties": False,
    }
    validate_arguments(schema, {"kind": "a", "count": 2, "flags": ["x"], "enabled": False})
    cases: list[dict[str, object]] = [
        {"kind": "c", "count": 2},
        {"kind": "a", "count": 0},
        {"kind": "a", "count": 4},
        {"kind": "a", "count": 2, "flags": [""]},
        {"kind": "a", "count": 2, "enabled": "yes"},
        {"kind": "a"},
        {"kind": "a", "count": 2, "extra": 1},
    ]
    for arguments in cases:
        with pytest.raises(ToolError) as caught:
            validate_arguments(schema, arguments)
        assert caught.value.code == "invalid_arguments"


# --------------------------------------------------------------------------------------------------
# Helpers under direct test (real files, no registry)
# --------------------------------------------------------------------------------------------------


def test_read_text_capped_treats_truncated_multibyte_as_text(tmp_path: Path) -> None:
    path = tmp_path / "cjk.txt"
    path.write_text("中" * 4, encoding="utf-8")
    text, truncated = read_text_capped(path, 10)
    assert truncated is True
    assert text == "中" * 3


def test_write_text_atomic_replaces_atomically(tmp_path: Path) -> None:
    path = tmp_path / "nested" / "a.txt"
    assert write_text_atomic(path, "first") == 5
    assert path.read_text(encoding="utf-8") == "first"
    assert write_text_atomic(path, "second") == 6
    assert path.read_text(encoding="utf-8") == "second"
    assert sorted(entry.name for entry in path.parent.iterdir()) == ["a.txt"]


def test_every_emitted_error_token_is_in_the_closed_vocabulary(tmp_path: Path) -> None:
    root = make_worktree(tmp_path).resolve()
    registry, _ = make_registry(root)
    calls: list[tuple[str, dict[str, Any]]] = [
        ("no.such.tool", {}),
        ("fs.read", {"path": "../escape"}),
        ("fs.read", {"path": "ghost"}),
        ("fs.read", {"path": "a", "bogus": 1}),
        ("exec.run", {"argv": ["sudo", "id"]}),
        ("exec.run", {"argv": ["definitely-not-a-real-command-r04"]}),
        ("git.status", {}),
    ]
    for name, arguments in calls:
        result = drain(execute(registry, name, arguments))
        assert result.state == "error"
        assert result.result is not None
        assert result.result["error"] in TOOL_ERROR_CODES, (name, result.result)
