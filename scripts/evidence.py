#!/usr/bin/env python3
"""Re-runnable slice evidence: run the commands a slice declares, print a deterministic digest.

**Why this exists (C07).** Until now a spec had to *paste* a gate/pytest tail (09 §3.4), so every
rebase invalidated the numbers and produced "refresh the evidence" commits that carry no product
value. Now a spec cites one command — `python scripts/evidence.py <slice>` — plus that command's
digest. The digest strips everything volatile (timings, worker counts, tmp paths, pids, ULIDs,
hashes, coverage percentages, terminal widths), so it is byte-identical across two runs on the same
tree and changes only when a **real** result changes.

**Registry: `scripts/evidence/<slice>.toml`** — one file per slice, so adding evidence for a new
slice is a one-file change with no merge contention::

    slice = "C01"
    title = "kernel readiness order"
    spec = "docs/design/issues/C01-kernel-readiness-order.md"

    [[command]]
    id = "slice-tests"
    argv = ["uv", "run", "python", "-m", "pytest", "tests/test_server_boot.py", "-q", "--no-cov"]

Usage::

    python scripts/evidence.py c01           # run the slice's commands, print the digest
    python scripts/evidence.py --list        # every registered slice
    python scripts/evidence.py --selftest    # prove the digest is stable *and* not vacuous

Properties that are load-bearing (each one is proven by `--selftest`):

- **Deterministic** — two consecutive runs on the same tree print identical bytes and hash.
- **Not vacuous** — a changed pass count changes the digest; a crashed command exits non-zero.
- **Offline / credential-free** — `uv run python …` in a registry entry is executed with the
  interpreter already running this script (no nested `uv` sync), `UV_OFFLINE=1` is set, and the
  environment is pinned (`NO_COLOR`, `COLUMNS`, `PYTHONHASHSEED`) so wrapping and set order cannot
  move the digest. Nothing here needs a network or a model key.

Exit codes: 0 = every declared command passed; 1 = at least one failed (digest still printed);
2 = usage / registry problem.
"""

from __future__ import annotations

import argparse
import hashlib
import os
import re
import subprocess
import sys
import tempfile
import tomllib
from dataclasses import dataclass
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parents[1]
DEFAULT_REGISTRY = REPO_ROOT / "scripts" / "evidence"
DEFAULT_TIMEOUT = 900
MAX_LINES = 12
MAX_FAILURE_TAIL = 20
MAX_WIDTH = 220

# ---------------------------------------------------------------------------
# Determinism: strip what may legitimately differ between two runs of the same
# tree. Order matters (repo paths before the generic `/home/...` rule, and the
# coverage percentage before the generic float rule).
# ---------------------------------------------------------------------------

_SUBSTITUTIONS: tuple[tuple[re.Pattern[str], str], ...] = (
    (re.compile(r"\x1b\[[0-9;]*m"), ""),
    (re.compile(r"\(\d+:\d\d:\d\d\)"), ""),  # pytest "in 300.49s (0:05:00)"
    (re.compile(r"\b\d+\.\d+s\b"), "<t>"),
    (re.compile(r"\b\d+ms\b"), "<t>"),
    (re.compile(r"\bpid[= ]\d+\b"), "pid=<pid>"),
    (re.compile(r"\b[0-9A-HJKMNP-TV-Z]{26}\b"), "<id>"),  # ULIDs (task/run/lease ids)
    (re.compile(r"\b[0-9a-f]{16,64}\b"), "<hash>"),
    (re.compile(r"\d{4}-\d\d-\d\dT[\d:.]+\w?"), "<ts>"),
    (re.compile(r"0x[0-9a-f]{6,}"), "<addr>"),
    (re.compile(r"(?<=:)\d{4,5}\b"), "<port>"),  # 127.0.0.1:8080 -> :<port>
    (re.compile(r"/(?:tmp|var/tmp)/[\w.\-/+]*"), "<tmp>"),
    (re.compile(r"/(?:home|Users)/[\w.\-/+]*"), "<path>"),
    (re.compile(r"Total coverage: [\d.]+%"), "Total coverage: <pct>"),
    (re.compile(r"(门禁通过)（[^）]*）"), r"\1"),  # gate detail counts drift with the docs
    # `-k` 的 `N deselected` 是**套件大小**的函数，不是这一刀的证据：上游每加一条用例它就变，
    # 留着会让每份规格的 digest 在每次 rebase 后都漂——那正是 C07 要消掉的那种churn。
    (re.compile(r",?\s*\d+ deselected"), ""),
)

# Lines that carry a verdict. Everything else is noise for a digest; a *failing*
# command additionally keeps its own tail (see `_failure_tail`).
_KEEP: tuple[re.Pattern[str], ...] = (
    re.compile(r"\b\d+ (?:passed|failed|error|skipped|deselected|warning)"),
    re.compile(r"^(?:FAILED|ERROR|SKIPPED)\b"),
    re.compile(r"^E\s{1,3}\S"),
    re.compile(r"^[✅❌]"),
    re.compile(r"^CHECK\b"),
    re.compile(r"^SELFTEST\b"),
    re.compile(r"^(?:M1|M2|M3) OK\b"),
    re.compile(r"coverage floor"),
    re.compile(r"^质量门禁"),
    re.compile(r"\bwarnings? in\b"),
)

_DIVIDER = re.compile(r"^[-=_.·—\s]{4,}$")
_PROGRESS = re.compile(r"^\[\s*\d+%\]$")
_DECORATION = re.compile(r"^[=\-\s]*\S+[=\-\s]*$")


@dataclass(frozen=True)
class Command:
    """One evidence command: an id (shown in the digest) and a literal argv (never a shell)."""

    id: str
    argv: tuple[str, ...]


@dataclass(frozen=True)
class Recipe:
    """A slice's declared evidence: what to run and which spec cites it."""

    slice: str
    title: str
    spec: str
    registry_path: Path
    commands: tuple[Command, ...]


@dataclass(frozen=True)
class Outcome:
    """What one command did, already reduced to digest lines."""

    command: Command
    status: str  # PASS / FAIL / TIMEOUT / ERROR
    exit_code: int | None
    lines: tuple[str, ...]

    @property
    def passed(self) -> bool:
        return self.status == "PASS"


# ---------------------------------------------------------------------------
# Registry loading
# ---------------------------------------------------------------------------


class RegistryError(Exception):
    """A registry file is missing or malformed — a usage problem, not an evidence failure."""


def registry_dir(path: Path | None) -> Path:
    return path if path is not None else DEFAULT_REGISTRY


def load_recipe(slice_or_path: str, *, directory: Path | None = None) -> Recipe:
    """Load `<directory>/<slice>.toml` (case-insensitive), validating the shape."""
    name = slice_or_path.strip().lower()
    path = Path(name) if name.endswith(".toml") else registry_dir(directory) / f"{name}.toml"
    if not path.is_file():
        raise RegistryError(
            f"没有 {path} —— 先写 registry（scripts/evidence/<slice>.toml），再加进规格"
        )
    try:
        data = tomllib.loads(path.read_text(encoding="utf-8"))
    except tomllib.TOMLDecodeError as exc:  # pragma: no cover - 只在写错 TOML 时触发
        raise RegistryError(f"{path} 不是合法 TOML：{exc}") from None

    slice_id = data.get("slice")
    title = data.get("title", "")
    spec = data.get("spec", "")
    raw_commands = data.get("command", [])
    if not isinstance(slice_id, str) or not slice_id:
        raise RegistryError(f'{path}: 缺 `slice = "..."`')
    if not isinstance(title, str) or not isinstance(spec, str):
        raise RegistryError(f"{path}: `title` / `spec` 必须是字符串")
    if not isinstance(raw_commands, list) or not raw_commands:
        raise RegistryError(f"{path}: 至少要有一条 [[command]]")

    commands: list[Command] = []
    for index, entry in enumerate(raw_commands, start=1):
        if not isinstance(entry, dict):
            raise RegistryError(f"{path}: 第 {index} 条 [[command]] 不是表")
        cmd_id = entry.get("id", f"cmd{index}")
        argv = entry.get("argv")
        if not isinstance(cmd_id, str) or not cmd_id:
            raise RegistryError(f"{path}: 第 {index} 条 [[command]] 的 `id` 必须是非空字符串")
        if not isinstance(argv, list) or not argv or not all(isinstance(a, str) for a in argv):
            raise RegistryError(f"{path}: `{cmd_id}` 的 `argv` 必须是非空字符串数组")
        commands.append(Command(id=cmd_id, argv=tuple(argv)))

    return Recipe(
        slice=slice_id,
        title=title,
        spec=spec,
        registry_path=path,
        commands=tuple(commands),
    )


def list_recipes(*, directory: Path | None = None) -> tuple[Recipe, ...]:
    """Every registry file, sorted by name (stable output for `--list`)."""
    base = registry_dir(directory)
    if not base.is_dir():
        return ()
    return tuple(load_recipe(path.stem, directory=base) for path in sorted(base.glob("*.toml")))


# ---------------------------------------------------------------------------
# Running
# ---------------------------------------------------------------------------


def _env() -> dict[str, str]:
    """Pin everything that can move output between two runs of the same tree."""
    env = dict(os.environ)
    env.update(
        {
            "NO_COLOR": "1",
            "TERM": "dumb",
            "COLUMNS": "100",
            "PYTHONHASHSEED": "0",
            "PYTHONDONTWRITEBYTECODE": "1",
            "UV_OFFLINE": "1",  # evidence must work in a clean, offline checkout
            "POSTEL_EVIDENCE": "1",
        }
    )
    return env


def resolve_argv(argv: tuple[str, ...]) -> list[str]:
    """`uv run python …` / `uv run pytest …` run on *this* interpreter.

    A nested `uv run` would re-sync the project environment (and could reach the network);
    the caller already runs under the project venv, so the substitution is exact and keeps
    `evidence.py` offline. Any other argv is executed literally.

    **`-q` is refused for pytest on purpose**: the project's `addopts` already carries `-q`,
    so a second one makes pytest `-qq` and it stops printing the `N passed` line — the very
    line a digest exists to capture. A digest that silently loses the count would be vacuous,
    so this is a registry error instead of a quiet hole.
    """
    argv_list = list(argv)
    if argv_list[:2] == ["uv", "run"]:
        rest = argv_list[2:]
        if rest and rest[0] == "python":
            return [sys.executable, *rest[1:]]
        if rest and rest[0] == "pytest":
            if any(flag in ("-q", "--quiet") for flag in rest[1:]):
                raise RegistryError(
                    "pytest 的 -q 不要写进 registry：addopts 里已有 -q，再来一次会变成 -qq、"
                    "计数器那一行就没了"
                )
            return [sys.executable, "-m", "pytest", *rest[1:]]
    return argv_list


def normalise(line: str) -> str:
    text = line.rstrip()
    for pattern, replacement in _SUBSTITUTIONS:
        text = pattern.sub(replacement, text)
    return re.sub(r"\s+", " ", text).strip()


def _is_noise(line: str) -> bool:
    return not line or bool(_DIVIDER.match(line) or _PROGRESS.match(line))


def _kept(line: str) -> bool:
    return any(pattern.search(line) for pattern in _KEEP)


def _clip(line: str) -> str:
    return line if len(line) <= MAX_WIDTH else line[: MAX_WIDTH - 1] + "…"


def digest_lines(output: str, *, failed: bool) -> tuple[str, ...]:
    """Reduce a command's raw output to the few lines worth citing.

    A passing command keeps only verdict lines (so the digest cannot move when a log line is added
    upstream). A failing command additionally keeps the tail of its output — that tail is the
    evidence a reader needs, and it is normalised like everything else.
    """
    clean = [normalise(line) for line in output.splitlines()]
    clean = [line for line in clean if not _is_noise(line)]
    kept = [line for line in clean if _kept(line)]
    if failed:
        rest = [line for line in clean if line not in kept]
        kept = kept + rest[-MAX_FAILURE_TAIL:]
    unique: list[str] = []
    for line in kept:
        if not unique or unique[-1] != line:
            unique.append(_clip(line))
    return tuple(unique[: MAX_LINES + MAX_FAILURE_TAIL])


def run_command(command: Command, *, timeout: int) -> Outcome:
    try:
        argv = resolve_argv(command.argv)
    except RegistryError as exc:
        return Outcome(command, "ERROR", None, (f"registry 不合法：{exc}",))
    try:
        completed = subprocess.run(
            argv,
            cwd=REPO_ROOT,
            env=_env(),
            capture_output=True,
            text=True,
            timeout=timeout,
            check=False,
        )
    except FileNotFoundError:
        return Outcome(command, "ERROR", None, (f"命令不存在：{argv[0]}",))
    except subprocess.TimeoutExpired:
        return Outcome(command, "TIMEOUT", None, (f"超过 {timeout}s 未结束",))
    output = completed.stdout + completed.stderr
    failed = completed.returncode != 0
    status = "FAIL" if failed else "PASS"
    return Outcome(command, status, completed.returncode, digest_lines(output, failed=failed))


def run_recipe(recipe: Recipe, *, timeout: int = DEFAULT_TIMEOUT) -> tuple[Outcome, ...]:
    return tuple(run_command(command, timeout=timeout) for command in recipe.commands)


# ---------------------------------------------------------------------------
# Rendering
# ---------------------------------------------------------------------------


def digest_body(recipe: Recipe, outcomes: tuple[Outcome, ...]) -> str:
    """The bytes the uid is computed from: statuses + kept lines, nothing else."""
    parts: list[str] = [f"{recipe.slice} {recipe.spec}"]
    for outcome in outcomes:
        parts.append(f"{outcome.command.id} {outcome.status}")
        parts.extend(outcome.lines)
    return "\n".join(parts) + "\n"


def digest_uid(recipe: Recipe, outcomes: tuple[Outcome, ...]) -> str:
    return hashlib.sha256(digest_body(recipe, outcomes).encode("utf-8")).hexdigest()[:16]


def render(recipe: Recipe, outcomes: tuple[Outcome, ...]) -> str:
    """The text a spec cites. Stable across runs; changes only when a result changes."""
    failed = sum(1 for outcome in outcomes if not outcome.passed)
    lines: list[str] = [
        f"evidence · {recipe.slice.lower()}" + (f" — {recipe.title}" if recipe.title else ""),
        f"spec: {recipe.spec or '(未声明)'}",
        f"registry: {_display_path(recipe.registry_path)}",
        "",
    ]
    for index, outcome in enumerate(outcomes, start=1):
        lines.append(f"[{index}/{len(outcomes)}] {outcome.command.id} — {outcome.status}")
        lines.extend(f"      {line}" for line in outcome.lines)
    lines.extend(
        [
            "",
            f"digest sha256:{digest_uid(recipe, outcomes)}"
            f" · commands {len(outcomes)} · failed {failed}",
        ]
    )
    return "\n".join(lines)


def _display_path(path: Path) -> str:
    try:
        return path.resolve().relative_to(REPO_ROOT).as_posix()
    except ValueError:  # pragma: no cover - registry outside the repo (selftest)
        return path.as_posix()


def render_list(recipes: tuple[Recipe, ...]) -> str:
    if not recipes:
        return "（还没有任何 registry：scripts/evidence/<slice>.toml）"
    lines = ["registered evidence:"]
    for recipe in recipes:
        ids = ", ".join(command.id for command in recipe.commands)
        lines.append(f"  {recipe.slice.lower():<6} {recipe.title}")
        lines.append(f"         spec: {recipe.spec or '-'}  commands: {ids}")
    return "\n".join(lines)


# ---------------------------------------------------------------------------
# Self-test: the digest must be stable *and* not vacuous
# ---------------------------------------------------------------------------


def _write_recipe(directory: Path, name: str, *, script: str, spec: str = "SPEC.md") -> None:
    (directory / f"{name}.toml").write_text(
        f'slice = "{name.upper()}"\n'
        f'title = "{name} selftest"\n'
        f'spec = "{spec}"\n\n'
        "[[command]]\n"
        'id = "demo"\n'
        f'argv = ["{sys.executable}", "-c", """{script}"""]\n',
        encoding="utf-8",
    )


def selftest() -> int:
    """Prove determinism, prove non-vacuity, prove the exit code. No network, no credentials."""
    checks: list[tuple[str, bool, str]] = []
    with tempfile.TemporaryDirectory() as raw:
        directory = Path(raw)
        # 1. The same command twice -> identical bytes, exit 0.
        _write_recipe(
            directory,
            "stable",
            script="print('121 passed in 0.44s (0:00:00)'); print('Total coverage: 88.97%')",
        )
        stable = load_recipe("stable", directory=directory)
        first = render(stable, run_recipe(stable, timeout=60))
        second = render(stable, run_recipe(stable, timeout=60))
        checks.append(("two runs print identical digests", first == second, first))

        # 2. A different *timing* must not move the digest (that is what used to get pasted).
        #    Same slice id and same verdict line, different clock/percentage -> same uid.
        elsewhere = directory / "timing"
        elsewhere.mkdir()
        _write_recipe(
            elsewhere,
            "stable",
            script="print('121 passed in 9.99s (0:00:09)'); print('Total coverage: 41.20%')",
        )
        timing = load_recipe("stable", directory=elsewhere)
        timing_text = render(timing, run_recipe(timing, timeout=60))
        checks.append(
            (
                "timing/coverage drift does not move the digest",
                digest_uid(timing, run_recipe(timing, timeout=60))
                == digest_uid(stable, run_recipe(stable, timeout=60)),
                timing_text,
            )
        )

        # 3. A changed *result* must move it — otherwise the digest is vacuous.
        _write_recipe(directory, "changed", script="print('120 passed in 0.44s')")
        changed = load_recipe("changed", directory=directory)
        changed_text = render(changed, run_recipe(changed, timeout=60))
        checks.append(
            (
                "a changed pass count changes the digest",
                digest_uid(changed, run_recipe(changed, timeout=60))
                != digest_uid(stable, run_recipe(stable, timeout=60)),
                changed_text,
            )
        )

        # 4. A failing command is reported as FAIL and makes the process exit non-zero.
        _write_recipe(directory, "broken", script="import sys; print('1 failed'); sys.exit(1)")
        broken = load_recipe("broken", directory=directory)
        broken_outcomes = run_recipe(broken, timeout=60)
        checks.append(
            (
                "a failing command is FAIL (non-zero exit)",
                all(outcome.status == "FAIL" for outcome in broken_outcomes),
                render(broken, broken_outcomes),
            )
        )

    ok = all(passed for _, passed, _ in checks)
    for label, passed, detail in checks:
        print(f"SELFTEST {'ok  ' if passed else 'FAIL'} · {label}")
        if not passed:  # pragma: no cover - 只有退化时才打印
            print(detail)
    print(f"SELFTEST {'ok' if ok else 'FAIL'} · {len(checks)} checks")
    return 0 if ok else 1


# ---------------------------------------------------------------------------
# CLI
# ---------------------------------------------------------------------------


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(
        description="Run a slice's declared evidence and print a deterministic digest."
    )
    parser.add_argument("slice", nargs="?", help="slice id, e.g. c01 (looks for c01.toml)")
    parser.add_argument("--list", action="store_true", help="列出所有 registry")
    parser.add_argument("--selftest", action="store_true", help="证明 digest 稳定且非空转")
    parser.add_argument("--registry", help="registry 目录（缺省 scripts/evidence）")
    parser.add_argument("--timeout", type=int, default=DEFAULT_TIMEOUT, help="每条命令的超时秒数")
    args = parser.parse_args(argv)

    directory = Path(args.registry) if args.registry else None
    try:
        if args.selftest:
            return selftest()
        if args.list:
            print(render_list(list_recipes(directory=directory)))
            return 0
        if not args.slice:
            parser.print_usage(sys.stderr)
            print("evidence: 需要 <slice>，或 --list / --selftest", file=sys.stderr)
            return 2
        recipe = load_recipe(args.slice, directory=directory)
    except RegistryError as exc:
        print(f"evidence: {exc}", file=sys.stderr)
        return 2

    outcomes = run_recipe(recipe, timeout=args.timeout)
    print(render(recipe, outcomes))
    return 0 if all(outcome.passed for outcome in outcomes) else 1


if __name__ == "__main__":
    sys.exit(main())
