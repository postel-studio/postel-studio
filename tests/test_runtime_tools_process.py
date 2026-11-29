"""R04 · ``exec.run`` against real child processes and ``git.status``/``git.diff`` against real
temporary repositories.

No process or repository is faked: every command is a real ``python -c`` / real ``git`` run in a
``tmp_path`` worktree, so timeout, output cap, environment scrubbing and the read-only git
behaviour are observed, not asserted about a mock.
"""

from __future__ import annotations

import json
import sys
import time
from pathlib import Path
from typing import Any

import pytest

from postel_studio.runtime.loop import TRUNCATION_MARKER
from tests.runtime_tools_util import (
    drain,
    execute,
    git_worktree,
    make_registry,
    make_worktree,
)


def _python(code: str, *arguments: str) -> list[str]:
    """A literal argv that runs ``code`` under the test interpreter (no shell involved)."""
    return [sys.executable, "-c", code, *arguments]


# --------------------------------------------------------------------------------------------------
# exec.run (R04-A5)
# --------------------------------------------------------------------------------------------------


def test_exec_run_returns_stdout_and_exit_code(tmp_path: Path) -> None:
    root = make_worktree(tmp_path).resolve()
    registry, sink = make_registry(root)
    result = drain(execute(registry, "exec.run", {"argv": _python("print('hi')")}))
    assert result.state == "ok"
    assert result.content == "exit_code: 0\nhi\n"
    assert result.result == {"exit_code": 0, "truncated": False, "timed_out": False}
    assert sink.entries[0].tool == "exec.run"
    assert sink.entries[0].state == "ok"


def test_exec_run_non_zero_exit_is_an_error_result(tmp_path: Path) -> None:
    root = make_worktree(tmp_path).resolve()
    registry, _ = make_registry(root)
    result = drain(execute(registry, "exec.run", {"argv": _python("raise SystemExit(3)")}))
    assert result.state == "error"
    assert result.result == {"exit_code": 3, "truncated": False, "timed_out": False}
    assert result.content.startswith("exit_code: 3\n")


def test_exec_run_timeout_kills_the_process(tmp_path: Path) -> None:
    root = make_worktree(tmp_path).resolve()
    registry, _ = make_registry(root)
    started = time.monotonic()
    result = drain(
        execute(
            registry,
            "exec.run",
            {"argv": _python("import time; time.sleep(30)"), "timeout_ms": 200},
        )
    )
    elapsed = time.monotonic() - started
    assert result.state == "error"
    assert result.result is not None
    assert result.result["error"] == "timeout"
    assert result.content.startswith("command timed out after 200ms")
    assert elapsed < 10.0, f"the child was not killed (elapsed {elapsed:.1f}s)"


def test_exec_run_output_is_capped_and_killed_at_the_limit(tmp_path: Path) -> None:
    root = make_worktree(tmp_path).resolve()
    registry, _ = make_registry(root, max_output_bytes=1024)
    result = drain(
        execute(
            registry,
            "exec.run",
            {"argv": _python("import sys; sys.stdout.write('x' * 200_000)")},
        )
    )
    assert result.state == "error"
    assert result.result is not None
    assert result.result["error"] == "output_too_large"
    assert result.result["truncated"] is True
    assert result.content.endswith(TRUNCATION_MARKER)
    assert len(result.content) <= 1024 + len(TRUNCATION_MARKER)


def test_exec_run_scrubs_the_environment(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    root = make_worktree(tmp_path).resolve()
    monkeypatch.setenv("POSTEL_SECRET_TOKEN", "do-not-leak")
    monkeypatch.setenv("OPENAI_API_KEY", "sk-do-not-leak")
    monkeypatch.setenv("AWS_SECRET_ACCESS_KEY", "do-not-leak")
    registry, _ = make_registry(root)
    result = drain(
        execute(
            registry,
            "exec.run",
            {"argv": _python("import json, os; print(json.dumps(dict(os.environ)))")},
        )
    )
    assert result.state == "ok"
    environment = json.loads(result.content.split("\n", 1)[1])
    assert "POSTEL_SECRET_TOKEN" not in environment
    assert "OPENAI_API_KEY" not in environment
    assert "AWS_SECRET_ACCESS_KEY" not in environment
    assert "HOME" not in environment
    assert environment["GIT_TERMINAL_PROMPT"] == "0"
    assert environment["GIT_CONFIG_NOSYSTEM"] == "1"
    assert environment["GIT_CEILING_DIRECTORIES"] == str(root.parent)
    assert "PATH" in environment


def test_exec_run_denies_a_privilege_command(tmp_path: Path) -> None:
    root = make_worktree(tmp_path).resolve()
    registry, _ = make_registry(root)
    for argv in (["sudo", "id"], ["/usr/bin/sudo", "id"], ["SYSTEMCTL", "--version"]):
        result = drain(execute(registry, "exec.run", {"argv": argv}))
        assert result.state == "error"
        assert result.result == {"error": "command_denied"}, argv


def test_exec_run_missing_command_is_an_error_result(tmp_path: Path) -> None:
    root = make_worktree(tmp_path).resolve()
    registry, _ = make_registry(root)
    result = drain(execute(registry, "exec.run", {"argv": ["definitely-not-a-real-command-r04"]}))
    assert result.state == "error"
    assert result.result == {"error": "command_not_found"}


def test_exec_run_rejects_a_bad_argv(tmp_path: Path) -> None:
    root = make_worktree(tmp_path).resolve()
    registry, _ = make_registry(root)
    cases: list[dict[str, object]] = [
        {"argv": []},
        {"argv": "echo hi"},
        {"argv": [""]},
        {"argv": ["echo", "a\x00b"]},
        {"argv": ["echo"] * 65},
        {"argv": [3]},
        {"argv": ["echo", "x"], "timeout_ms": 0},
    ]
    for arguments in cases:
        result = drain(execute(registry, "exec.run", arguments))
        assert result.state == "error", arguments
        assert result.result == {"error": "invalid_arguments"}, arguments


def test_exec_run_passes_argv_literally_without_a_shell(tmp_path: Path) -> None:
    root = make_worktree(tmp_path).resolve()
    registry, _ = make_registry(root)
    payload = ["a; rm -rf /", "$(whoami)", "`id`", "&& echo injected"]
    result = drain(
        execute(
            registry,
            "exec.run",
            {"argv": _python("import sys; print(repr(sys.argv[1:]))", *payload)},
        )
    )
    assert result.state == "ok"
    assert repr(payload) in result.content


def test_exec_run_cwd_escape_is_rejected(tmp_path: Path) -> None:
    root = make_worktree(tmp_path).resolve()
    registry, _ = make_registry(root)
    for cwd in ("..", "../outside", str(tmp_path), "/"):
        result = drain(execute(registry, "exec.run", {"argv": _python("print(1)"), "cwd": cwd}))
        assert result.state == "error", cwd
        assert result.result == {"error": "path_outside_workspace"}, cwd


def test_exec_run_cwd_must_exist(tmp_path: Path) -> None:
    root = make_worktree(tmp_path).resolve()
    registry, _ = make_registry(root)
    result = drain(execute(registry, "exec.run", {"argv": _python("print(1)"), "cwd": "nope"}))
    assert result.state == "error"
    assert result.result == {"error": "not_found"}


def test_exec_run_runs_in_the_worktree_by_default(tmp_path: Path) -> None:
    root = make_worktree(tmp_path).resolve()
    (root / "sub").mkdir()
    registry, _ = make_registry(root)
    result = drain(
        execute(registry, "exec.run", {"argv": _python("import os; print(os.getcwd())")})
    )
    assert result.state == "ok"
    assert result.content.split("\n", 1)[1].strip() == str(root)
    nested = drain(
        execute(
            registry,
            "exec.run",
            {"argv": _python("import os; print(os.getcwd())"), "cwd": "sub"},
        )
    )
    assert nested.state == "ok"
    assert nested.content.split("\n", 1)[1].strip() == str(root / "sub")


# --------------------------------------------------------------------------------------------------
# git.status / git.diff (R04-A6)
# --------------------------------------------------------------------------------------------------


def test_git_status_reports_a_clean_worktree(tmp_path: Path) -> None:
    root = git_worktree(tmp_path).resolve()
    registry, _ = make_registry(root)
    result = drain(execute(registry, "git.status", {}))
    assert result.state == "ok"
    assert result.result == {"exit_code": 0, "truncated": False}
    assert result.content.startswith("## ")
    assert "README.md" not in result.content


def test_git_status_reports_dirty_files(tmp_path: Path) -> None:
    root = git_worktree(tmp_path).resolve()
    (root / "README.md").write_text("changed\n", encoding="utf-8")
    (root / "new.txt").write_text("new\n", encoding="utf-8")
    registry, _ = make_registry(root)
    result = drain(execute(registry, "git.status", {}))
    assert result.state == "ok"
    assert " M README.md" in result.content
    assert "?? new.txt" in result.content


def test_git_status_on_an_empty_repository_is_not_an_error(tmp_path: Path) -> None:
    root = make_worktree(tmp_path).resolve()
    (root / ".keep").write_text("", encoding="utf-8")
    registry, _ = make_registry(root)
    from tests.runtime_tools_util import _git

    _git(root, "init", "-q")
    result = drain(execute(registry, "git.status", {}))
    assert result.state == "ok"
    assert result.content.startswith("## ")
    assert ".keep" in result.content


def test_git_diff_shows_unstaged_changes(tmp_path: Path) -> None:
    root = git_worktree(tmp_path).resolve()
    (root / "README.md").write_text("hello\nworld\n", encoding="utf-8")
    registry, _ = make_registry(root)
    result = drain(execute(registry, "git.diff", {}))
    assert result.state == "ok"
    assert "--- a/README.md" in result.content
    assert "+++ b/README.md" in result.content
    assert "+world" in result.content


def test_git_diff_staged_shows_index_changes(tmp_path: Path) -> None:
    root = git_worktree(tmp_path).resolve()
    (root / "README.md").write_text("hello\nstaged\n", encoding="utf-8")
    from tests.runtime_tools_util import _git

    _git(root, "add", "README.md")
    registry, _ = make_registry(root)
    unstaged = drain(execute(registry, "git.diff", {}))
    assert unstaged.state == "ok"
    assert unstaged.content == ""
    staged = drain(execute(registry, "git.diff", {"staged": True}))
    assert staged.state == "ok"
    assert "+staged" in staged.content


def test_git_diff_with_no_changes_is_empty(tmp_path: Path) -> None:
    root = git_worktree(tmp_path).resolve()
    registry, _ = make_registry(root)
    result = drain(execute(registry, "git.diff", {}))
    assert result.state == "ok"
    assert result.content == ""
    assert result.result == {"exit_code": 0, "truncated": False}


def test_git_diff_path_filter_and_escape(tmp_path: Path) -> None:
    root = git_worktree(tmp_path).resolve()
    (root / "a.txt").write_text("a\n", encoding="utf-8")
    (root / "b.txt").write_text("b\n", encoding="utf-8")
    (tmp_path / "outside.txt").write_text("outside\n", encoding="utf-8")
    from tests.runtime_tools_util import _git

    _git(root, "add", "a.txt", "b.txt")
    _git(
        root,
        "-c",
        "user.name=R04 Test",
        "-c",
        "user.email=r04@example.test",
        "commit",
        "-q",
        "-m",
        "f",
    )
    (root / "a.txt").write_text("a changed\n", encoding="utf-8")
    (root / "b.txt").write_text("b changed\n", encoding="utf-8")
    registry, _ = make_registry(root)
    filtered = drain(execute(registry, "git.diff", {"path": "b.txt"}))
    assert filtered.state == "ok"
    assert "b.txt" in filtered.content
    assert "a.txt" not in filtered.content
    escape = drain(execute(registry, "git.diff", {"path": "../outside.txt"}))
    assert escape.state == "error"
    assert escape.result == {"error": "path_outside_workspace"}


def test_git_tools_on_a_non_repository_are_error_results(tmp_path: Path) -> None:
    root = make_worktree(tmp_path).resolve()
    (root / "a.txt").write_text("a\n", encoding="utf-8")
    registry, _ = make_registry(root)
    cases: list[tuple[str, dict[str, Any]]] = [("git.status", {}), ("git.diff", {})]
    for name, arguments in cases:
        result = drain(execute(registry, name, arguments))
        assert result.state == "error", name
        assert result.result is not None
        assert result.result["error"] == "git_failed", name


def test_git_tools_do_not_change_the_worktree(tmp_path: Path) -> None:
    root = git_worktree(tmp_path).resolve()
    (root / "README.md").write_text("hello\ndirty\n", encoding="utf-8")
    (root / "untracked.txt").write_text("u\n", encoding="utf-8")
    registry, _ = make_registry(root)
    from tests.runtime_tools_util import _git

    before_status = drain(execute(registry, "git.status", {})).content
    before_head = _git(root, "rev-parse", "HEAD")
    before_files = {
        path.relative_to(root): path.read_bytes()
        for path in root.rglob("*")
        if path.is_file() and ".git" not in path.relative_to(root).parts
    }
    drain(execute(registry, "git.status", {}))
    drain(execute(registry, "git.diff", {}))
    drain(execute(registry, "git.diff", {"staged": True}))
    assert _git(root, "rev-parse", "HEAD") == before_head
    assert drain(execute(registry, "git.status", {})).content == before_status
    after_files = {
        path.relative_to(root): path.read_bytes()
        for path in root.rglob("*")
        if path.is_file() and ".git" not in path.relative_to(root).parts
    }
    assert after_files == before_files


def test_git_tools_audit_with_the_recording_sink(tmp_path: Path) -> None:
    root = git_worktree(tmp_path).resolve()
    registry, sink = make_registry(root)
    drain(execute(registry, "git.status", {}))
    assert len(sink.entries) == 1
    assert sink.entries[0].tool == "git.status"
    assert sink.entries[0].state == "ok"
