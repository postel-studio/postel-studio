"""Q04: execute the upgrade guide, and keep its prose tied to the harness that proves it.

The guide (`docs/upgrade-guide.md`) is the user-facing `0.2.0 -> 0.3.0` procedure. Q05 wrote the
prose and the wheel-level harness (`scripts/accept_q05.py`); this module is the link between them:

- it **runs the guide's own commands** on a state root seeded at schema v7 — boot (the migration),
  `doctor`, `backup`, `restore --check`, and the rollback of the snapshot the upgrade wrote;
- it asserts the document still names every step (`v7 -> v10`), what each step adds, and what
  cannot be undone (`SCHEMA_TOO_NEW`, the machine-bound vault key);
- it asserts every `CHECK <id>` the guide cites still exists in `scripts/accept_q05.py`.

The source tree is enough for the first two: the state root is built with the **shipped migration
chain** (`storage.db._MIGRATIONS`), exactly as Q05's harness does (Q05 D5), and the CLI is the
installed one. The wheel-level proof (clean venv, built wheel) stays Q05's, so this test costs a few
seconds instead of a build.
"""

from __future__ import annotations

import json
import os
import re
import signal
import sqlite3
import subprocess
import sys
import time
import tomllib
from collections.abc import Iterator
from contextlib import contextmanager
from pathlib import Path

import pytest

import postel_studio
from postel_studio.storage import db as state_db

REPO_ROOT = Path(__file__).resolve().parents[1]
SRC = REPO_ROOT / "src"
GUIDE = REPO_ROOT / "docs" / "upgrade-guide.md"
ACCEPT_Q05 = REPO_ROOT / "scripts" / "accept_q05.py"

BOOT_TIMEOUT = 40.0
STOP_TIMEOUT = 25.0

#: The schema steps this release crosses. The guide must name each one.
STEPS = (7, 8, 9)


def _cli() -> list[str]:
    """The installed CLI when the test runs under the project venv, else the module form.

    `uv run pytest` gives us `.venv/bin/python`; its sibling console script imports the editable
    package (i.e. this worktree). Falling back to `python -m` keeps the test runnable from a plain
    interpreter with `PYTHONPATH=src`.
    """
    sibling = Path(sys.executable).with_name("postel-studio")
    if sibling.is_file():
        return [str(sibling)]
    return [sys.executable, "-m", "postel_studio"]


CLI = _cli()


def _env(home: Path, elsewhere: Path) -> dict[str, str]:
    """A user's environment: isolated state root and HOME, no developer `POSTEL_*` leakage."""
    env = {key: value for key, value in os.environ.items() if not key.startswith("POSTEL_")}
    env["POSTEL_HOME"] = str(home)
    env["HOME"] = str(elsewhere.parent / "fakehome")
    env["NO_COLOR"] = "1"
    env["COLUMNS"] = "120"
    if CLI[-1] == "postel_studio":  # the `-m` fallback needs the source tree on sys.path
        env["PYTHONPATH"] = str(SRC)
    else:
        env.pop("PYTHONPATH", None)
    return env


def _run(argv: list[str], *, home: Path, elsewhere: Path) -> subprocess.CompletedProcess[str]:
    result = subprocess.run(
        argv,
        cwd=str(elsewhere),
        env=_env(home, elsewhere),
        capture_output=True,
        text=True,
        timeout=180,
        check=False,
    )
    assert result.returncode == 0, (
        f"{' '.join(argv[:3])} -> {result.returncode}\n"
        f"stdout: {result.stdout[-1200:]}\nstderr: {result.stderr[-1200:]}"
    )
    return result


def _seed_v7(home: Path) -> dict[str, str]:
    """Build the state root 0.2.0 (M3) left on disk: schema v7 + the rows that version wrote.

    The DDL is the package's own `_MIGRATIONS[:7]`, not a hand-written copy, so a v7 root here is
    created by exactly the statements the 0.2.0 kernel executed. The seed columns are hard-coded on
    purpose: if a later migration renames one, this helper must fail loudly.
    """
    home.mkdir(parents=True, exist_ok=True)
    path = home / "state.db"
    conn = sqlite3.connect(path)
    try:
        for version in range(len(state_db._MIGRATIONS[:7])):
            step = state_db._MIGRATIONS[version]
            if isinstance(step, str):
                conn.executescript(step)
            else:
                step(conn)
            conn.execute(f"PRAGMA user_version={version + 1}")
        conn.execute("PRAGMA user_version=7")

        now = 1_700_000_000.0
        repo_id = "deadbeefcafe"
        bot_id = f"{repo_id}/builder"
        conn.execute(
            "INSERT INTO repos (repo_id, path, origin_url, default_branch, added_at, origin_hash)"
            " VALUES (?, ?, NULL, 'main', ?, NULL)",
            (repo_id, str(home / "repo"), now),
        )
        conn.execute(
            "INSERT INTO bots (bot_id, repo_id, name, permission, agent_kind, created_at)"
            " VALUES (?, ?, 'builder', 'L1', 'opencode', ?)",
            (bot_id, repo_id, now),
        )
        conn.execute(
            "INSERT INTO tasks (task_id, bot_id, trigger, trigger_key, prompt, base_ref, state,"
            " candidate_id, error_code, created_at, started_at, ended_at)"
            " VALUES ('task-v7', ?, 'user', NULL, 'review the diff', 'main', 'done',"
            " NULL, NULL, ?, ?, ?)",
            (bot_id, now, now, now),
        )
        conn.execute(
            "INSERT INTO worktree_leases (lease_id, bot_id, task_id, path, created_at, released_at)"
            " VALUES ('lease-v7', ?, 'task-v7', ?, ?, ?)",
            (bot_id, str(home / "wt"), now, now),
        )
        conn.execute(
            "INSERT INTO candidates (candidate_id, task_id, branch, base_sha, head_sha,"
            " files_changed, insertions, deletions, review_state, remote, target, created_at,"
            " reject_reason) VALUES ('cand-v7', 'task-v7', 'postel/one', ?, ?, 1, 3, 0,"
            " 'pending', NULL, NULL, ?, NULL)",
            ("a" * 40, "b" * 40, now),
        )
        conn.commit()
    finally:
        conn.close()
    return {"repo_id": repo_id, "bot_id": bot_id, "candidate_id": "cand-v7"}


def _schema(home: Path) -> int:
    conn = sqlite3.connect(home / "state.db")
    try:
        return int(conn.execute("PRAGMA user_version").fetchone()[0])
    finally:
        conn.close()


def _rows(home: Path, sql: str) -> list[tuple[object, ...]]:
    conn = sqlite3.connect(home / "state.db")
    try:
        return conn.execute(sql).fetchall()
    finally:
        conn.close()


@contextmanager
def _kernel(home: Path, elsewhere: Path) -> Iterator[dict[str, object]]:
    """Boot `postel-studio serve --port 0` (the guide's step 5) and stop it cleanly."""
    log = (elsewhere.parent / "kernel.log").open("w", encoding="utf-8")
    proc = subprocess.Popen(
        [*CLI, "serve", "--port", "0"],
        cwd=str(elsewhere),
        env=_env(home, elsewhere),
        stdin=subprocess.DEVNULL,
        stdout=log,
        stderr=subprocess.STDOUT,
        text=True,
    )
    try:
        info: dict[str, object] | None = None
        deadline = time.monotonic() + BOOT_TIMEOUT
        while time.monotonic() < deadline:
            if proc.poll() is not None:
                raise AssertionError(
                    f"the kernel exited during boot (code {proc.returncode}):\n"
                    f"{(elsewhere.parent / 'kernel.log').read_text(encoding='utf-8')[-1500:]}"
                )
            try:
                payload = json.loads((home / "server.json").read_text(encoding="utf-8"))
            except (FileNotFoundError, json.JSONDecodeError):
                time.sleep(0.05)
                continue
            if isinstance(payload, dict) and payload.get("pid") == proc.pid:
                info = payload
                break
            time.sleep(0.05)
        assert info is not None, "the kernel did not publish server.json within the timeout"
        yield info
    finally:
        if proc.poll() is None:
            proc.send_signal(signal.SIGTERM)
        try:
            code = proc.wait(timeout=STOP_TIMEOUT)
        except subprocess.TimeoutExpired:  # pragma: no cover - a hung kernel is a bug
            proc.kill()
            raise
        log.close()
        assert code == 0, f"the kernel did not stop cleanly on SIGTERM (code {code})"
        assert not (home / "server.json").exists(), "a clean stop must remove server.json"


def _guide_text() -> str:
    return GUIDE.read_text(encoding="utf-8")


# ---------------------------------------------------------------------------
# The document's contract (fast: no subprocess, no state root)
# ---------------------------------------------------------------------------


def test_guide_names_what_migrates_and_what_is_not_reversible() -> None:
    text = _guide_text()
    lowered = text.lower()

    # Each step and the snapshot it writes: the guide's table is the contract users read.
    for step in STEPS:
        pair = f"v{step} → v{step + 1}"
        assert pair in text, f"the guide must name the {pair} step"
        assert f"`state.db.v{step}.bak`" in text, f"the guide must name state.db.v{step}.bak"

    # What the steps add and what happens to existing rows must be written down, not implied.
    assert "what migrates" in lowered, "the guide must have a 'what migrates' section"
    for marker in ("runtime tables", "candidates", "submissions", "tombstone", "remote_accounts"):
        assert marker in text, f"the migration description is missing {marker!r}"

    # Non-reversible facts: no down-migration; machine-bound vault key; snapshots are one-way.
    assert "not reversible" in lowered, "the guide must have a 'what is not reversible' section"
    assert "SCHEMA_TOO_NEW" in text, "the guide must name the downgrade refusal code"
    assert "machine" in lowered, "the guide must say the vault key is machine-bound"
    assert "vault" in lowered and "backup" in lowered, (
        "the guide must say the vault is not in a backup"
    )


def test_guide_cites_only_checks_that_exist() -> None:
    """A `CHECK <id>` in the prose must still be a check the harness declares (no stale names)."""
    cited = set(re.findall(r"`?CHECK ([a-z0-9-]+)`?", _guide_text()))
    assert cited, "the guide should cite at least one harness check id"
    declared = set(re.findall(r'\("([a-z0-9-]+)", check_', ACCEPT_Q05.read_text(encoding="utf-8")))
    assert declared, "could not derive CHECKS from scripts/accept_q05.py"
    unknown = sorted(cited - declared)
    assert not unknown, f"the guide cites check ids the harness does not declare: {unknown}"


def test_guide_commands_are_the_commands_this_test_runs() -> None:
    """The commands we execute below must be the ones the document tells a user to type."""
    text = " ".join(_guide_text().split())
    for command in (
        "postel-studio serve",
        "postel-studio doctor",
        "postel-studio backup",
        "postel-studio restore --check",
        "postel-studio restore ~/.postel/state.db.v9.bak --force",
    ):
        assert command in text, f"the guide no longer documents `{command}`"


def test_the_version_and_schema_pair_match_the_tree() -> None:
    text = _guide_text()
    pyproject = tomllib.loads((REPO_ROOT / "pyproject.toml").read_text(encoding="utf-8"))
    version = str(pyproject["project"]["version"])
    assert version == postel_studio.__version__
    assert version in text, f"the guide must state the package version {version}"
    assert str(state_db.SCHEMA_VERSION) in text, "the guide must state the current schema version"
    assert "0.2.0" in text and "v7" in text, "the guide must state what it upgrades from"


# ---------------------------------------------------------------------------
# The document's execution (the guide's commands, on a real v7 state root)
# ---------------------------------------------------------------------------


def test_the_guides_upgrade_backup_and_rollback_commands_run(tmp_path: Path) -> None:
    home = tmp_path / "state"
    elsewhere = tmp_path / "elsewhere"
    elsewhere.mkdir()
    seeded = _seed_v7(home)

    # 1. First boot of the new kernel: the migration runs and leaves one snapshot per step.
    with _kernel(home, elsewhere) as info:
        assert info["version"] == postel_studio.__version__
    for step in STEPS:
        snapshot = home / f"state.db.v{step}.bak"
        assert snapshot.is_file(), f"the v{step} upgrade did not leave {snapshot.name}"
    assert _schema(home) == state_db.SCHEMA_VERSION

    # The rows that existed at v7 are still there, and the additive steps did their documented job.
    assert [row[0] for row in _rows(home, "SELECT repo_id FROM repos")] == [seeded["repo_id"]]
    bots = _rows(home, "SELECT provider, origin_repo_id FROM bots")
    assert len(bots) == 1, f"the v7 bot did not survive the v10 rebuild: {bots}"
    assert bots[0][0] == "acp-legacy", "the legacy agent kind must map to the acp-legacy data value"
    assert bots[0][1] == seeded["repo_id"], (
        "the legacy repo hint must survive the global-id rebuild"
    )
    assert [row[0] for row in _rows(home, "SELECT legacy_candidate_id FROM submissions")] == [
        seeded["candidate_id"]
    ], "the v9 step must copy each historical candidate into one submission"

    # 2. `doctor` sees the schema the first boot wrote.
    doctor = _run([*CLI, "doctor"], home=home, elsewhere=elsewhere)
    assert f"v{state_db.SCHEMA_VERSION}" in doctor.stdout

    # 3. `backup` produces a verified snapshot that contains no secret and no migration snapshot.
    backup_dir = tmp_path / "backup"
    _run([*CLI, "backup", "--out", str(backup_dir)], home=home, elsewhere=elsewhere)
    assert (backup_dir / "manifest.json").is_file(), (
        "the manifest is written last; its presence is the proof"
    )
    assert (backup_dir / "state.db").is_file()
    assert not (backup_dir / "vault").exists(), "the vault must never be in a backup"
    assert not any(path.name.startswith("state.db.v") for path in backup_dir.iterdir())

    # 4. `restore --check` verifies. On a clean target it says ok; on the live root it names the
    #    blocker and the `--force` escape (both are documented outputs — §3 of the guide).
    clean_target = tmp_path / "restore-target"
    check = _run(
        [*CLI, "restore", "--check", str(backup_dir), "--home", str(clean_target)],
        home=home,
        elsewhere=elsewhere,
    )
    assert "ok:" in check.stdout
    blocked = subprocess.run(
        [*CLI, "restore", "--check", str(backup_dir)],
        cwd=str(elsewhere),
        env=_env(home, elsewhere),
        capture_output=True,
        text=True,
        timeout=180,
        check=False,
    )
    assert blocked.returncode != 0, "a non-empty state root must block a plain restore"
    assert "pass --force" in blocked.stdout, "the blocker must name the documented escape"

    # 5. Roll back with the snapshot the upgrade wrote: the guide's step 3 of §4.
    rollback = _run(
        [*CLI, "restore", str(home / "state.db.v9.bak"), "--force"], home=home, elsewhere=elsewhere
    )
    assert "raw" in rollback.stdout, "a .vN.bak must be recognised as a raw snapshot"
    assert _schema(home) == 9, (
        "the rollback must land on the snapshot's schema, not the current one"
    )
    rolled_back = _run([*CLI, "doctor"], home=home, elsewhere=elsewhere)
    assert "v9" in rolled_back.stdout, "doctor must report the restored schema"


def test_a_fresh_root_writes_no_snapshot(tmp_path: Path) -> None:
    """The guide's claim that a fresh install writes no `.bak` (nothing to preserve)."""
    home = tmp_path / "fresh"
    elsewhere = tmp_path / "elsewhere"
    elsewhere.mkdir()
    with _kernel(home, elsewhere):
        pass
    assert _schema(home) == state_db.SCHEMA_VERSION
    assert not list(home.glob("state.db.*.bak")), (
        "a fresh install must not leave migration snapshots"
    )


if __name__ == "__main__":  # pragma: no cover - convenience only
    raise SystemExit(pytest.main([__file__, "-q"]))
