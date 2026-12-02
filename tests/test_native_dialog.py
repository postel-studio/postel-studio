"""U15 D1 · the system folder chooser: the command table, the parse, and the honest failures.

No test here opens a real dialog — the runner is injected. What is worth pinning is exactly what a
manual click cannot check repeatedly: which command each platform gets, how its output is parsed
(paths with spaces, a trailing newline, a localized cancel), and the four ways there is no dialog.
"""

from __future__ import annotations

import shutil
import subprocess
from collections.abc import Sequence
from pathlib import Path

import pytest

from postel_studio import native_dialog
from postel_studio.native_dialog import DirectoryPicker, PickResult


@pytest.fixture(autouse=True)
def _a_chooser_exists(monkeypatch: pytest.MonkeyPatch) -> None:
    """Pretend zenity is installed for every test in this file.

    Without this, `DirectoryPicker.pick` answers `NOT_SUPPORTED` on any machine that has no
    zenity/kdialog — which is exactly what CI is. The two tests that care about a *missing*
    binary override this fixture themselves, so the absence stays covered.
    """
    monkeypatch.setattr(shutil, "which", lambda name: f"/usr/bin/{name}")


class _Runner:
    """Records the argv it was given and answers with a canned result."""

    def __init__(
        self,
        *,
        code: int = 0,
        stdout: str = "",
        stderr: str = "",
        raises: Exception | None = None,
    ) -> None:
        self.code = code
        self.stdout = stdout
        self.stderr = stderr
        self.raises = raises
        self.calls: list[Sequence[str]] = []

    def run(self, argv: Sequence[str], timeout: float) -> tuple[int, str, str]:
        self.calls.append(list(argv))
        if self.raises is not None:
            raise self.raises
        return self.code, self.stdout, self.stderr


def _picker(
    runner: _Runner, *, platform: str = "linux", display: str | None = ":0"
) -> DirectoryPicker:
    environ = {"DISPLAY": display} if display is not None else {}
    return DirectoryPicker(runner=runner, platform=platform, environ=environ)


# ---------------------------------------------------------------------------
# the platform command table
# ---------------------------------------------------------------------------


def test_linux_prefers_zenity_and_falls_back_to_kdialog(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(shutil, "which", lambda name: f"/usr/bin/{name}")
    argv = native_dialog.command_for_platform("linux")
    assert argv is not None and argv[0] == "zenity"
    assert "--directory" in argv

    monkeypatch.setattr(
        shutil, "which", lambda name: None if name == "zenity" else f"/usr/bin/{name}"
    )
    argv = native_dialog.command_for_platform("linux")
    assert argv is not None and argv[0] == "kdialog"
    assert "--getexistingdirectory" in argv


def test_no_linux_chooser_at_all_is_none(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(shutil, "which", lambda name: None)
    assert native_dialog.command_for_platform("linux") is None


def test_macos_uses_osascript(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(shutil, "which", lambda name: "/usr/bin/osascript")
    argv = native_dialog.command_for_platform("darwin")
    assert argv is not None and argv[0] == "osascript"
    assert "choose folder" in " ".join(argv)


def test_windows_uses_powershell(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(shutil, "which", lambda name: "C:/powershell.exe")
    argv = native_dialog.command_for_platform("win32")
    assert argv is not None and argv[0] == "powershell"
    assert "FolderBrowserDialog" in " ".join(argv)


def test_the_chooser_is_never_given_secrets_in_its_environment(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """The dialog needs DISPLAY/theme variables; it has no business seeing a model key."""
    monkeypatch.setenv("POSTEL_API_KEY", "sk-should-not-reach-a-child")
    monkeypatch.setenv("DISPLAY", ":0")
    env = native_dialog._child_env()
    assert "POSTEL_API_KEY" not in env
    assert env.get("DISPLAY") == ":0"


# ---------------------------------------------------------------------------
# parsing: paths are messy
# ---------------------------------------------------------------------------


def test_a_path_with_spaces_comes_back_whole() -> None:
    runner = _Runner(stdout="/home/u/my code/some proj\n")
    result = _picker(runner).pick()
    assert result.path == "/home/u/my code/some proj"
    assert result.cancelled is False and result.error is None


def test_a_trailing_newline_and_blank_lines_are_dropped() -> None:
    runner = _Runner(stdout="\n/home/u/proj\n\n")
    assert _picker(runner).pick().path == "/home/u/proj"


def test_a_tilde_is_expanded() -> None:
    runner = _Runner(stdout="~/code/proj\n")
    assert _picker(runner).pick().path == str(Path("~/code/proj").expanduser())


# ---------------------------------------------------------------------------
# the four ways there is no path
# ---------------------------------------------------------------------------


def test_cancel_exit_code_one_is_a_cancel_not_an_error() -> None:
    """zenity/kdialog answer 1 for Cancel; that is a user decision, not a failure."""
    runner = _Runner(code=1, stderr="")
    result = _picker(runner).pick()
    assert result.cancelled is True
    assert result.error is None


def test_a_localized_cancel_message_is_recognised() -> None:
    runner = _Runner(code=1, stderr="已取消\n")
    assert _picker(runner).pick().cancelled is True


def test_exit_zero_with_no_output_is_treated_as_cancel() -> None:
    assert _picker(_Runner(stdout="")).pick().cancelled is True


def test_headless_answers_not_supported_without_spawning() -> None:
    """No DISPLAY/WAYLAND → say so, and do **not** start a process that would hang or die."""
    runner = _Runner()
    result = _picker(runner, display=None).pick()
    assert result.error == "NOT_SUPPORTED"
    assert "图形界面" in result.detail
    assert runner.calls == [], "a headless machine must not spawn a GUI process"


def test_missing_chooser_binaries_name_what_to_install(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(shutil, "which", lambda name: None)
    result = _picker(_Runner()).pick()
    assert result.error == "NOT_SUPPORTED"
    assert "zenity" in result.detail and "kdialog" in result.detail


def test_timeout_is_adapter_timeout() -> None:
    runner = _Runner(raises=subprocess.TimeoutExpired(cmd="zenity", timeout=1))
    result = _picker(runner).pick()
    assert result.error == "ADAPTER_TIMEOUT"


def test_a_broken_chooser_gives_one_safe_line_not_a_traceback() -> None:
    runner = _Runner(code=2, stderr="Gtk-WARNING **: cannot open display\nsecond line\n")
    result = _picker(runner).pick()
    assert result.error == "INTERNAL"
    assert "Gtk-WARNING" in result.detail
    assert "second line" not in result.detail, "one line only — never a stack or a dump"
    assert len(result.detail) <= native_dialog.STDERR_MAX_CHARS + 40


def test_a_failed_spawn_is_internal_not_a_crash() -> None:
    runner = _Runner(raises=OSError("no such file"))
    result = _picker(runner).pick()
    assert result.error == "INTERNAL"
    assert "OSError" in result.detail


def test_pick_result_defaults_are_an_empty_answer() -> None:
    """The type's defaults must not read as "picked the empty path"."""
    blank = PickResult()
    assert blank.path is None and blank.cancelled is False and blank.error is None
