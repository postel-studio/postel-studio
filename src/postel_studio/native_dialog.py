"""The system's own folder chooser, called by the kernel on the user's machine (U15 D1).

**Why the kernel and not the page.** A browser cannot hand back an absolute path: the File System
Access API's `showDirectoryPicker()` returns a handle (the spec withholds the path) and
`<input webkitdirectory>` yields relative ones. `repo.bind` needs the path on disk, so the only
way to let a user *browse* instead of *type* is to ask the operating system from the process
that already runs on their machine — this kernel, a loopback single-user app (05 §1.1).

**What this module is not.** It is not a file browser, a sandbox escape, or an authorisation. It
answers one question — "which directory did the user pick?" — and the answer is then treated as
untrusted input by `RepoService` (`BAD_CWD` / `NOT_A_REPO` are still the gate). A path chosen in a
dialog gets no more trust than a path typed into a box.

**Failure is data, not an exception the caller has to guess at**: a cancel is a success with no
path; a headless machine, a missing chooser binary, a timeout and a chooser that errored are four
distinct answers, each with one honest sentence.
"""

from __future__ import annotations

import os
import shutil
import subprocess
import sys
from collections.abc import Sequence
from dataclasses import dataclass
from pathlib import Path
from typing import Final, Protocol

#: How long a human gets to find a folder and click OK. A modal dialog has no other deadline.
PICK_TIMEOUT_SECONDS: Final = 180.0

#: The one line we are willing to quote from a chooser's stderr (never a traceback, never a path).
STDERR_MAX_CHARS: Final = 300

TITLE: Final = "选择仓库文件夹"


@dataclass(frozen=True, slots=True)
class PickResult:
    """What the chooser answered: a path, a cancel, or a reason there is no dialog here."""

    path: str | None = None
    cancelled: bool = False
    #: `None` when a path came back; else `NOT_SUPPORTED` / `ADAPTER_TIMEOUT` / `INTERNAL`.
    error: str | None = None
    detail: str = ""


class CommandRunner(Protocol):
    """The only thing this module needs from the outside world (tests inject their own)."""

    def run(self, argv: Sequence[str], timeout: float) -> tuple[int, str, str]: ...


class SubprocessRunner:
    """Literal argv, no shell, a deadline — the same discipline as every other subprocess here."""

    def run(self, argv: Sequence[str], timeout: float) -> tuple[int, str, str]:
        completed = subprocess.run(
            list(argv),
            shell=False,
            capture_output=True,
            text=True,
            timeout=timeout,
            check=False,
            env=_child_env(),
        )
        return completed.returncode, completed.stdout, completed.stderr


def _child_env() -> dict[str, str]:
    """The chooser inherits the user's session but no credential-looking variables.

    The dialog needs `DISPLAY` / `WAYLAND_DISPLAY` / `DBUS_SESSION_BUS_ADDRESS` and its theme
    variables; it has no business receiving a model key or a token that happens to be in our env.
    """
    keep = {
        "PATH",
        "HOME",
        "LANG",
        "LC_ALL",
        "LC_CTYPE",
        "TZ",
        "DISPLAY",
        "WAYLAND_DISPLAY",
        "XDG_RUNTIME_DIR",
        "XDG_CURRENT_DESKTOP",
        "XDG_SESSION_TYPE",
        "DBUS_SESSION_BUS_ADDRESS",
        "GTK_THEME",
        "QT_QPA_PLATFORM",
    }
    env = {name: value for name, value in os.environ.items() if name in keep}
    env.setdefault("PATH", "/usr/local/bin:/usr/bin:/bin")
    return env


def has_graphics_session(environ: dict[str, str] | None = None) -> bool:
    """True when this process can plausibly show a window (Linux/macOS/Windows each have a way)."""
    env = os.environ if environ is None else environ
    if sys.platform in {"win32", "darwin"}:
        return True
    return bool(env.get("DISPLAY") or env.get("WAYLAND_DISPLAY"))


def linux_command() -> tuple[str, ...] | None:
    """The first available Linux chooser: zenity, then kdialog. Neither present → `None`."""
    if shutil.which("zenity"):
        return ("zenity", "--file-selection", "--directory", f"--title={TITLE}")
    if shutil.which("kdialog"):
        return ("kdialog", "--getexistingdirectory", str(Path.home()), "--title", TITLE)
    return None


def macos_command() -> tuple[str, ...]:
    script = f'POSIX path of (choose folder with prompt "{TITLE}")'
    return ("osascript", "-e", script)


def windows_command() -> tuple[str, ...]:
    """PowerShell + WinForms `FolderBrowserDialog`; prints the chosen path on stdout."""
    script = (
        "Add-Type -AssemblyName System.Windows.Forms;"
        f"$d = New-Object System.Windows.Forms.FolderBrowserDialog;"
        f"$d.Description = '{TITLE}';"
        "if ($d.ShowDialog() -eq [System.Windows.Forms.DialogResult]::OK)"
        " { Write-Output $d.SelectedPath }"
    )
    return ("powershell", "-NoProfile", "-NonInteractive", "-Command", script)


def command_for_platform(platform: str | None = None) -> tuple[str, ...] | None:
    """The chooser argv for this platform, or `None` when there is no usable one."""
    name = sys.platform if platform is None else platform
    if name.startswith("win"):
        return windows_command() if shutil.which("powershell") else None
    if name == "darwin":
        return macos_command() if shutil.which("osascript") else None
    return linux_command()


def _first_line(text: str) -> str:
    for line in text.splitlines():
        stripped = line.strip()
        if stripped:
            return stripped[:STDERR_MAX_CHARS]
    return ""


class DirectoryPicker:
    """Ask the OS for one directory. Injectable runner so tests never spawn a dialog."""

    def __init__(
        self,
        *,
        runner: CommandRunner | None = None,
        platform: str | None = None,
        environ: dict[str, str] | None = None,
        timeout: float = PICK_TIMEOUT_SECONDS,
    ) -> None:
        self._runner = runner if runner is not None else SubprocessRunner()
        self._platform = sys.platform if platform is None else platform
        self._environ = dict(os.environ) if environ is None else dict(environ)
        self._timeout = timeout

    def pick(self) -> PickResult:
        """Open the dialog once. Never raises for a user-visible reason; see :class:`PickResult`."""
        if not has_graphics_session(self._environ):
            return PickResult(
                error="NOT_SUPPORTED",
                detail="这台机器没有图形界面（DISPLAY / WAYLAND_DISPLAY 都是空的），请直接输入路径",
            )
        argv = command_for_platform(self._platform)
        if argv is None:
            return PickResult(
                error="NOT_SUPPORTED",
                detail="没有找到可用的文件夹选择器；Linux 上装 zenity 或 kdialog 即可",
            )
        try:
            code, stdout, stderr = self._runner.run(argv, self._timeout)
        except subprocess.TimeoutExpired:
            return PickResult(
                error="ADAPTER_TIMEOUT",
                detail=f"文件夹选择器 {int(self._timeout)} 秒内没有返回",
            )
        except OSError as exc:
            return PickResult(error="INTERNAL", detail=f"启动选择器失败：{type(exc).__name__}")
        if code != 0:
            # zenity / kdialog answer **1** for Cancel — usually with *nothing* on stderr, which is
            # why "exit 1 and no message" has to mean cancel rather than a generic failure. A real
            # error (a broken display, a missing Gtk) comes with a message and stays INTERNAL.
            detail = _first_line(stderr) or _first_line(stdout)
            if code == 1 and (not detail or _looks_like_cancel(detail)):
                return PickResult(cancelled=True)
            return PickResult(
                error="INTERNAL",
                detail=f"选择器退出码 {code}" + (f"：{detail}" if detail else ""),
            )
        path = _first_line(stdout)
        if not path:
            # Exit 0 with nothing on stdout is what a Cancel looks like on some versions.
            return PickResult(cancelled=True)
        return PickResult(path=str(Path(path).expanduser()))


_CANCEL_WORDS: Final = ("cancel", "取消", "abort", "dismiss")


def _looks_like_cancel(detail: str) -> bool:
    lowered = detail.casefold()
    return any(word in lowered for word in _CANCEL_WORDS)
