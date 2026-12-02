"""U15 · `repo.inspect` (read-only path probe) and the injected folder chooser's frame wiring.

The system dialog itself cannot be clicked in CI, so the picker is injected everywhere: these tests
drive a fake chooser through the real `RepoRpc`, and the platform command table / output parsing /
failure answers are covered separately in `tests/test_native_dialog.py`.
"""

from __future__ import annotations

import subprocess
from pathlib import Path

import pytest

from postel_studio.api.repo_rpc import RepoRpc
from postel_studio.native_dialog import PickResult
from postel_studio.repo_service import RepoService

from .test_repo_service import service as service
from .test_repo_service import store as store


class _NoLegacy:
    """`repo.bind` on the legacy path is not exercised here."""

    def bind(self, params: dict[str, object]) -> dict[str, object]:  # pragma: no cover
        raise AssertionError("legacy bind must not be called")


class _FakePicker:
    def __init__(self, result: PickResult) -> None:
        self._result = result
        self.calls = 0

    def pick(self) -> PickResult:
        self.calls += 1
        return self._result


def _git(cwd: Path, *args: str) -> None:
    subprocess.run(
        ["git", "-C", str(cwd), *args],
        check=True,
        capture_output=True,
        text=True,
        env={
            "PATH": "/usr/bin:/bin",
            "GIT_AUTHOR_NAME": "t",
            "GIT_AUTHOR_EMAIL": "t@t",
            "GIT_COMMITTER_NAME": "t",
            "GIT_COMMITTER_EMAIL": "t@t",
            "HOME": str(cwd),
        },
    )


def _make_repo(root: Path, *, origin: str | None = None) -> Path:
    repo = root / "proj"
    repo.mkdir()
    _git(repo, "init", "-q")
    (repo / "a.txt").write_text("x", encoding="utf-8")
    _git(repo, "add", "-A")
    _git(repo, "commit", "-qm", "init")
    if origin is not None:
        _git(repo, "remote", "add", "origin", origin)
    return repo


def _rpc(service: RepoService, picker: _FakePicker | None = None) -> RepoRpc:
    return RepoRpc(service, _NoLegacy(), picker=picker)


# ---------------------------------------------------------------------------
# repo.inspect — "not a repo" is data, never an error
# ---------------------------------------------------------------------------


def test_inspect_reports_a_real_repository_and_its_origin(
    service: RepoService, tmp_path: Path
) -> None:
    repo = _make_repo(tmp_path, origin="git@github.com:o/p.git")
    payload = _rpc(service).inspect({"path": str(repo)})
    assert payload["isRepo"] is True
    assert payload["root"] == str(repo)
    assert payload["name"] == "proj"
    assert payload["originUrl"] == "git@github.com:o/p.git"
    assert payload["alreadyBound"] is False
    assert payload["reason"] == ""


def test_inspect_corrects_a_subdirectory_to_the_repository_root(
    service: RepoService, tmp_path: Path
) -> None:
    """S3 D2: a pasted subdirectory binds to the root, so the dialog must *show* the root."""
    repo = _make_repo(tmp_path)
    nested = repo / "src"
    nested.mkdir()
    payload = _rpc(service).inspect({"path": str(nested)})
    assert payload["isRepo"] is True
    assert payload["root"] == str(repo), "the dialog must show where the repo really is"


def test_inspect_answers_a_non_repository_as_data(service: RepoService, tmp_path: Path) -> None:
    """A half-typed path is not an error — the dialog renders this inline, not as a red toast."""
    plain = tmp_path / "notes"
    plain.mkdir()
    payload = _rpc(service).inspect({"path": str(plain)})
    assert payload["exists"] is True
    assert payload["isRepo"] is False
    assert "git" in str(payload["reason"])


def test_inspect_distinguishes_missing_relative_and_empty(
    service: RepoService, tmp_path: Path
) -> None:
    rpc = _rpc(service)
    missing = rpc.inspect({"path": str(tmp_path / "nope")})
    assert missing["exists"] is False and "不存在" in str(missing["reason"])
    relative = rpc.inspect({"path": "code/proj"})
    assert relative["exists"] is False and "绝对路径" in str(relative["reason"])
    empty = rpc.inspect({"path": "  "})
    assert empty["exists"] is False


def test_inspect_redacts_credentials_in_the_origin(service: RepoService, tmp_path: Path) -> None:
    """C05's egress rule: the dialog is an egress, so a `user:pass@host` origin must not leak."""
    repo = _make_repo(tmp_path, origin="https://alice:hunter2@github.com/o/p.git")
    payload = _rpc(service).inspect({"path": str(repo)})
    origin = str(payload["originUrl"])
    assert "hunter2" not in origin
    assert "alice" not in origin


def test_inspect_reports_an_already_bound_repository(service: RepoService, tmp_path: Path) -> None:
    repo = _make_repo(tmp_path)
    service.bind(str(repo))
    payload = _rpc(service).inspect({"path": str(repo)})
    assert payload["alreadyBound"] is True


def test_inspect_writes_nothing(service: RepoService, tmp_path: Path) -> None:
    """Read-only means the bound set does not change, whatever the probe says."""
    repo = _make_repo(tmp_path)
    before = service.list()
    _rpc(service).inspect({"path": str(repo)})
    assert service.list() == before


# ---------------------------------------------------------------------------
# repo.pick — three answers, and the picker is injected
# ---------------------------------------------------------------------------


def test_pick_returns_the_chosen_path(service: RepoService) -> None:
    picker = _FakePicker(PickResult(path="/home/u/code/proj"))
    payload = _rpc(service, picker).pick({})
    assert payload == {"path": "/home/u/code/proj", "cancelled": False}
    assert picker.calls == 1


def test_cancel_is_an_ok_frame_with_no_path(service: RepoService) -> None:
    """The user changed their mind; that is not a failure and must not raise."""
    payload = _rpc(service, _FakePicker(PickResult(cancelled=True))).pick({})
    assert payload == {"path": None, "cancelled": True}


def test_a_missing_chooser_is_not_supported(service: RepoService) -> None:
    """No picker injected at all → the frame says so instead of pretending the feature exists."""
    with pytest.raises(Exception) as caught:
        _rpc(service, None).pick({})
    assert "NOT_SUPPORTED" in repr(caught.value) or "没有配置文件夹选择器" in str(caught.value)


def test_a_headless_machine_answers_not_supported(service: RepoService) -> None:
    picker = _FakePicker(
        PickResult(
            error="NOT_SUPPORTED",
            detail="这台机器没有图形界面（DISPLAY / WAYLAND_DISPLAY 都是空的），请直接输入路径",
        )
    )
    with pytest.raises(Exception) as caught:
        _rpc(service, picker).pick({})
    assert "图形界面" in str(caught.value)
