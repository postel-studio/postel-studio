#!/usr/bin/env python3
"""Q05 acceptance: the **released artefact** installs, upgrades, backs up and fails closed.

Why this file exists: everything else in this repository is proven against the **source tree**
(`uv run`, `src/` on `sys.path`, the checkout next to the state root). That hides whole classes of
release bugs:

- a subpackage the build config forgot → `ModuleNotFoundError` at the first page load;
- a version bumped in one place → the page footer disagrees with `--version`;
- a migration that only works on a *fresh* database → the user's existing state root breaks on
  upgrade, and nothing in CI ever opens an old one;
- a backup that "works" because the vault was in the tree the whole time;
- a state root that cannot be created → a traceback, or worse, a kernel that half-starts.

So this harness builds the wheel, installs it into a **fresh venv**, and then uses only the
installed CLI: `cwd` outside the checkout, `PYTHONPATH` removed from the environment,
`POSTEL_HOME` pointing at a temporary directory. If a check passes, it passed for a user who has
never seen this repository. Nothing here needs the network, a model credential or an external agent.

Every check prints one `CHECK ✓ <id>` line (or `CHECK ✗ <id>: reason`) and the exit code is 1 if any
of them failed; `scripts/evidence.py q05` runs it by declaration (C07: cite the digest, paste no
counts — 09 §3.4).

Usage::

    uv run python scripts/accept_q05.py                 # every check
    uv run python scripts/accept_q05.py --list          # the ids, in order
    uv run python scripts/accept_q05.py --only upgrade-v9 backup-restore
    uv run python scripts/accept_q05.py --keep          # leave the scratch dir for inspection

The scratch directory is a `tempfile.mkdtemp(prefix="q05-")` and is removed on success unless
`--keep`.
"""

from __future__ import annotations

import argparse
import hashlib
import json
import os
import re
import shutil
import signal
import subprocess
import sys
import tempfile
import textwrap
import time
import tomllib
import urllib.error
import urllib.request
import zipfile
from dataclasses import dataclass, field
from pathlib import Path
from typing import Final

REPO_ROOT: Final = Path(__file__).resolve().parents[1]
SRC: Final = REPO_ROOT / "src"
PACKAGE: Final = "postel_studio"
BOOT_TIMEOUT: Final = 40.0
STOP_TIMEOUT: Final = 25.0
CMD_TIMEOUT: Final = 180.0

#: The vault entry the GitHub service owns (D4 — a fixed string; a rename orphans stored tokens).
ACCESS_TOKEN: Final = "github.access_token"
#: A synthetic secret for the round-trip. Deliberately **not** credential-shaped (`ghp_…`), so it
#: is neither a real token nor something the secrets gate has to distinguish from one.
FAKE_TOKEN: Final = "q05-roundtrip-not-a-real-token"

#: The old schema steps the upgrade matrix exercises, in the order the release upgrade touches
#: them. v7 is what 0.2.0 (M3) wrote; v9 is one step before the release schema.
UPGRADE_STEPS: Final = (7, 8, 9)


class CheckFailedError(RuntimeError):
    """A check failed. The message is printed after `CHECK ✗ <id>`."""


class CheckSkippedError(RuntimeError):
    """The check cannot be honest in this environment; it prints `CHECK SKIP` and does not fail."""


# ---------------------------------------------------------------------------
# World: the scratch directory, the wheel, the probe environment
# ---------------------------------------------------------------------------


@dataclass
class World:
    """Everything a check is allowed to touch."""

    root: Path
    wheel: Path = field(default_factory=Path)
    version: str = ""
    schema: int = 0
    venv: Path = field(default_factory=Path)
    home: Path = field(default_factory=Path)
    elsewhere: Path = field(default_factory=Path)
    logs: Path = field(default_factory=Path)
    #: set by the upgrade/restore checks so the later ones can build on them
    v9_home: Path | None = None
    backup_dir: Path | None = None
    restored_home: Path | None = None

    # -- paths ---------------------------------------------------------------------------------
    @property
    def python(self) -> Path:
        return self.venv / "bin" / "python"

    @property
    def cli(self) -> Path:
        return self.venv / "bin" / "postel-studio"

    @property
    def wheel_modules(self) -> set[str]:
        with zipfile.ZipFile(self.wheel) as archive:
            return {
                name
                for name in archive.namelist()
                if name.startswith(f"{PACKAGE}/") and name.endswith(".py")
            }

    @property
    def source_modules(self) -> set[str]:
        return {
            path.relative_to(SRC).as_posix()
            for path in (SRC / PACKAGE).rglob("*.py")
            if "__pycache__" not in path.parts
        }

    # -- environment ---------------------------------------------------------------------------
    def env(self, home: Path | None = None, **extra: str) -> dict[str, str]:
        """A user's environment: no checkout, no `PYTHONPATH`, an isolated `HOME`.

        Every `POSTEL_*` variable is dropped first (a developer's shell may carry an acceptance
        seam that would make the kernel behave differently), then the two we control are set.
        `HOME` is redirected too: the state root must not fall back to the real `~/.postel`, and
        nothing may write to the real keyring.
        """
        env = {key: value for key, value in os.environ.items() if not key.startswith("POSTEL_")}
        env.pop("PYTHONPATH", None)
        env.pop("PYTHONHOME", None)
        env.pop("VIRTUAL_ENV", None)
        env["POSTEL_HOME"] = str(home or self.home)
        env["HOME"] = str(self.root / "fakehome")
        env["NO_COLOR"] = "1"
        env["COLUMNS"] = "120"
        env.update(extra)
        return env

    # -- subprocess ----------------------------------------------------------------------------
    def run(
        self,
        argv: list[str],
        *,
        home: Path | None = None,
        cwd: Path | None = None,
        expect: int | None = 0,
        timeout: float = CMD_TIMEOUT,
        env_extra: dict[str, str] | None = None,
    ) -> subprocess.CompletedProcess[str]:
        """Run the **installed** CLI (or a checker script) the way a user's shell would."""
        result = subprocess.run(
            argv,
            cwd=str(cwd or self.elsewhere),
            env=self.env(home, **(env_extra or {})),
            capture_output=True,
            text=True,
            timeout=timeout,
            check=False,
        )
        if expect is not None and result.returncode != expect:
            raise CheckFailedError(
                f"{' '.join(argv[:2])} … 期望退出码 {expect}，得到 {result.returncode}\n"
                f"  stdout: {result.stdout.strip()[-800:]}\n"
                f"  stderr: {result.stderr.strip()[-800:]}"
            )
        return result

    def probe(self, script: str, *args: str, home: Path | None = None) -> dict[str, object]:
        """Run a snippet **inside the installed package** and parse its JSON output.

        This is how checks reach the wheel's own code (`storage.db`, the vault, the GitHub service)
        without importing the source tree into this process: the interpreter is the probe venv's,
        so an `import postel_studio` here resolves to the installed wheel or nowhere.
        """
        path = self.root / "probe.py"
        path.write_text(script, encoding="utf-8")
        result = self.run([str(self.python), str(path), *args], home=home)
        payload = result.stdout.strip().splitlines()[-1] if result.stdout.strip() else ""
        try:
            return json.loads(payload)
        except json.JSONDecodeError:
            raise CheckFailedError(
                "探针脚本没有输出 JSON。"
                f"stdout={result.stdout[-800:]!r} stderr={result.stderr[-800:]!r}"
            ) from None

    # -- kernel --------------------------------------------------------------------------------
    def start_kernel(
        self, home: Path, label: str
    ) -> tuple[subprocess.Popen[str], dict[str, object]]:
        """Start `postel-studio serve --port 0`; wait for the readiness marker (`server.json`)."""
        log = (self.logs / f"{label}.log").open("w", encoding="utf-8")
        proc = subprocess.Popen(
            [str(self.cli), "serve", "--port", "0"],
            cwd=str(self.elsewhere),
            env=self.env(home),
            stdin=subprocess.DEVNULL,
            stdout=log,
            stderr=subprocess.STDOUT,
            text=True,
        )
        info_path = home / "server.json"
        deadline = time.monotonic() + BOOT_TIMEOUT
        while time.monotonic() < deadline:
            if proc.poll() is not None:
                log.close()
                raise CheckFailedError(
                    f"内核启动即退出（退出码 {proc.returncode}，"
                    f"日志见 {self.logs / f'{label}.log'}）\n"
                    f"  {(self.logs / f'{label}.log').read_text(encoding='utf-8')[-800:]}"
                )
            try:
                info = json.loads(info_path.read_text(encoding="utf-8"))
            except (FileNotFoundError, json.JSONDecodeError):
                time.sleep(0.05)
                continue
            if isinstance(info, dict) and info.get("pid") == proc.pid:
                return proc, info
            time.sleep(0.05)
        proc.kill()
        log.close()
        raise CheckFailedError(f"内核 {BOOT_TIMEOUT}s 内没写 server.json（日志见 {label}.log）")

    def stop_kernel(self, proc: subprocess.Popen[str], home: Path, label: str) -> None:
        """SIGTERM, then require a clean exit: code 0 and the readiness marker removed.

        "Clean" matters: a kernel that dies on SIGTERM leaves `server.json` behind, and the next
        `start` would read a stale pid/port and believe a dead kernel is alive.
        """
        if proc.poll() is None:
            proc.send_signal(signal.SIGTERM)
        try:
            code = proc.wait(timeout=STOP_TIMEOUT)
        except subprocess.TimeoutExpired:
            proc.kill()
            raise CheckFailedError(
                f"内核没有在 {STOP_TIMEOUT}s 内响应 SIGTERM（{label}）"
            ) from None
        if code != 0:
            raise CheckFailedError(f"内核被 SIGTERM 结束后退出码 {code}（期望 0，见 {label}.log）")
        if (home / "server.json").exists():
            raise CheckFailedError(f"内核退出后没有清理 {home / 'server.json'}")

    def fetch(self, port: object, path: str = "/") -> str:
        url = f"http://127.0.0.1:{port}{path}"
        try:
            with urllib.request.urlopen(url, timeout=10) as response:  # loopback only
                return response.read().decode("utf-8", "replace")
        except urllib.error.URLError as exc:
            raise CheckFailedError(f"GET {url} 失败：{exc}") from None

    # -- state files ---------------------------------------------------------------------------
    def read_state(self, home: Path) -> dict[str, object]:
        """Dump the entities **through the installed package's storage layer**.

        `open_state_db` is the real entry point (it creates and migrates), so a successful read is
        also a statement that this kernel can open this root. The SQL is explicit because the
        assertion is about *rows that survived*, not about a read API's shape.
        """
        return self.probe(_READ_STATE, str(home), home=home)

    def build_old_root(self, home: Path, step: int) -> dict[str, object]:
        """Create a state root as the **v<step>** kernel left it (see `_SEED`)."""
        home.mkdir(parents=True, exist_ok=True)
        return self.probe(_SEED, str(home), str(step), home=home)


# ---------------------------------------------------------------------------
# Probe scripts (executed by the *installed* package, not by this process)
# ---------------------------------------------------------------------------

_READ_STATE = textwrap.dedent(
    '''
    """Dump the entities of a state root through the installed package."""
    import json, sqlite3, sys
    from pathlib import Path
    from postel_studio.storage import db as state_db

    home = Path(sys.argv[1])
    conn = state_db.open_state_db(home / "state.db")
    conn.row_factory = sqlite3.Row

    def rows(sql: str) -> list[dict]:
        return [dict(row) for row in conn.execute(sql)]

    out = {
        "schema": int(conn.execute("PRAGMA user_version").fetchone()[0]),
        "tables": sorted(
            row[0]
            for row in conn.execute("SELECT name FROM sqlite_master WHERE type = 'table'")
            if not row[0].startswith("sqlite_")
        ),
        "repos": rows(
            "SELECT repo_id, path, review_policy, remote_kind FROM repos ORDER BY repo_id"
        ),
        "bots": rows(
            "SELECT bot_id, name, provider, origin_repo_id, permission FROM bots ORDER BY bot_id"
        ),
        "threads": rows("SELECT thread_id, kind, title FROM threads ORDER BY thread_id"),
        "messages": rows("SELECT body FROM messages ORDER BY seq"),
        "runs": rows("SELECT run_id, state FROM runs ORDER BY run_id"),
        "events": rows("SELECT COUNT(*) AS count FROM events"),
        "tasks": rows("SELECT prompt FROM tasks ORDER BY task_id"),
        "submissions": rows(
            "SELECT submission_id, title, legacy_candidate_id"
            " FROM submissions ORDER BY submission_id"
        ),
        "worktrees": rows("SELECT path FROM worktrees ORDER BY worktree_id"),
        "rounds": rows("SELECT round_no, state FROM review_rounds ORDER BY round_id"),
    }
    conn.close()
    print(json.dumps(out))
    '''
)

_SEED = textwrap.dedent(
    '''
    """Build a state root at an older schema step, then seed the rows that version wrote.

    The migration SQL is **not** hand-written here: the chain comes from the installed package's
    own `_MIGRATIONS`, so a v7 root is created by exactly the statements the 0.2.0 kernel ran (Q05
    §4 / D5). Seeding then uses the column list of that version, hard-coded on purpose: if a later
    slice renames or drops one of these columns, this harness must fail loudly, not silently seed
    something else.
    """
    import json, sqlite3, sys, time
    from pathlib import Path
    from postel_studio.storage import db as state_db

    root = Path(sys.argv[1]); target = int(sys.argv[2])
    path = root / "state.db"
    conn = sqlite3.connect(path)
    for version in range(len(state_db._MIGRATIONS[:target])):
        step = state_db._MIGRATIONS[version]
        if isinstance(step, str):
            conn.executescript(step)
        else:
            step(conn)
        conn.execute(f"PRAGMA user_version={version + 1}")
    conn.execute(f"PRAGMA user_version={target}")

    now = 1_700_000_000.0
    repo_id = "deadbeefcafe"
    bot_id = f"{repo_id}/builder"
    sha_a = "a" * 40
    sha_b = "b" * 40
    seeded: dict[str, object] = {}

    conn.execute(
        "INSERT INTO repos (repo_id, path, origin_url, default_branch, added_at, origin_hash)"
        " VALUES (?, ?, NULL, 'main', ?, NULL)",
        (repo_id, str(root / "repo"), now),
    )
    conn.execute(
        "INSERT INTO bots (bot_id, repo_id, name, permission, agent_kind, created_at)"
        " VALUES (?, ?, 'builder', 'L1', 'opencode', ?)",
        (bot_id, repo_id, now),
    )
    conn.execute(
        "INSERT INTO tasks (task_id, bot_id, trigger, trigger_key, prompt, base_ref, state,"
        " candidate_id, error_code, created_at, started_at, ended_at)"
        " VALUES ('task-vN', ?, 'user', NULL, 'review the diff', 'main', 'done',"
        " NULL, NULL, ?, ?, ?)",
        (bot_id, now, now, now),
    )
    conn.execute(
        "INSERT INTO worktree_leases (lease_id, bot_id, task_id, path, created_at, released_at)"
        " VALUES ('lease-vN', ?, 'task-vN', ?, ?, ?)",
        (bot_id, str(root / "wt"), now, now),
    )
    conn.execute(
        "INSERT INTO candidates (candidate_id, task_id, branch, base_sha, head_sha, files_changed,"
        " insertions, deletions, review_state, remote, target, created_at, reject_reason)"
        " VALUES ('cand-vN', 'task-vN', 'postel/one', ?, ?, 1, 3, 0, 'pending',"
        " NULL, NULL, ?, NULL)",
        (sha_a, sha_b, now),
    )
    seeded["repo_id"] = repo_id
    seeded["bot_id"] = bot_id
    seeded["candidate_id"] = "cand-vN"

    if target >= 8:
        conn.execute(
            "INSERT INTO threads (thread_id, kind, bot_id, group_id, repo_id, title, created_at,"
            " updated_at, last_message_at)"
            " VALUES ('thread-vN', 'bot', ?, NULL, NULL, 'upgrade me', ?, ?, ?)",
            (bot_id, now, now, now),
        )
        for seq, (mid, body) in enumerate(
            (("msg-1", "first message"), ("msg-2", "second message")), start=1
        ):
            conn.execute(
                "INSERT INTO messages (message_id, thread_id, seq, role, author_kind, bot_id, body,"
                " content_json, created_at)"
                " VALUES (?, 'thread-vN', ?, 'user', 'user', NULL, ?, NULL, ?)",
                (mid, seq, body, now),
            )
        conn.execute(
            "INSERT INTO runs (run_id, thread_id, bot_id, state, origin, provider, model,"
            " parent_run_id, checkpoint_json, error_code, created_at, started_at, finished_at)"
            " VALUES ('run-vN', 'thread-vN', ?, 'done', 'user', 'opencode', 'm', NULL, NULL, NULL,"
            " ?, ?, ?)",
            (bot_id, now, now, now),
        )
        for seq, kind in ((1, "run.started"), (2, "run.updated")):
            conn.execute(
                "INSERT INTO events"
                " (event_id, thread_id, seq, run_id, type, payload_json, created_at)"
                " VALUES (?, 'thread-vN', ?, 'run-vN', ?, '{}', ?)",
                (f"evt-{seq}", seq, kind, now),
            )
        conn.execute(
            "INSERT INTO sessions (session_id, thread_id, bot_id, state, transcript_path,"
            " last_checkpoint_json, created_at, updated_at)"
            " VALUES ('session-vN', 'thread-vN', ?, 'closed', NULL, NULL, ?, ?)",
            (bot_id, now, now),
        )
        seeded["thread_id"] = "thread-vN"
        seeded["run_id"] = "run-vN"
        seeded["messages"] = ["first message", "second message"]

    if target >= 9:
        conn.execute(
            "INSERT INTO workstreams (workstream_id, repo_id, bot_id, branch, base_sha, state,"
            " created_at, updated_at)"
            " VALUES ('ws-vN', ?, ?, 'postel/ws', ?, 'active', ?, ?)",
            (repo_id, bot_id, sha_a, now, now),
        )
        conn.execute(
            "INSERT INTO worktrees (worktree_id, repo_id, bot_id, path, branch, base_sha, state,"
            " lease_run_id, created_at, updated_at)"
            " VALUES ('wt-vN', ?, ?, ?, 'postel/one', ?, 'ready', NULL, ?, ?)",
            (repo_id, bot_id, str(root / "wt"), sha_a, now, now),
        )
        conn.execute(
            "INSERT INTO submissions (submission_id, repo_id, workstream_id, bot_id, head_sha,"
            " base_sha, title, body, state, legacy_candidate_id, created_at, updated_at)"
            " VALUES ('sub-vN', ?, 'ws-vN', ?, ?, ?, 'the upgraded PR',"
            " NULL, 'in_review', NULL, ?, ?)",
            (repo_id, bot_id, "c" * 40, sha_a, now, now),
        )
        conn.execute(
            "INSERT INTO review_rounds (round_id, submission_id, round_no, state, reviewer_bot_id,"
            " started_at, finished_at, decision) VALUES ('round-vN', 'sub-vN', 1, 'answered', NULL,"
            " ?, NULL, NULL)",
            (now,),
        )
        conn.execute(
            "INSERT INTO review_comments (comment_id, round_id, path, line, body, author_kind,"
            " bot_id, severity, created_at)"
            " VALUES ('rc-vN', 'round-vN', 'a.py', 3, 'looks right', 'user', NULL, NULL, ?)",
            (now,),
        )
        seeded["submission_id"] = "sub-vN"

    conn.commit()
    conn.close()
    print(json.dumps({"schema": target, "seeded": seeded}))
    '''
)

# Vault + account: what `connect_with_pat` leaves behind, without the network call to GitHub.
_WRITE_TOKEN = textwrap.dedent(
    '''
    """Store a token in the vault and an account row — i.e. "connected", offline."""
    import json, sys, time
    from pathlib import Path

    from postel_studio.remote.github.account import AccountStore, AuthKind, GitHubAccount
    from postel_studio.remote.github.service import (
        ACCESS_TOKEN_NAME,
        VAULT_DIR,
        open_github_service,
    )
    from postel_studio.security.vault import Vault

    home = Path(sys.argv[1]); token = sys.argv[2]
    Vault(home / VAULT_DIR).put(ACCESS_TOKEN_NAME, token)
    AccountStore(home / "github").save(
        GitHubAccount(
            login="octo-q05",
            platform_id="583231",
            display_name="Octo Q05",
            scopes=("repo",),
            auth_kind=AuthKind.PAT,
            connected_at=time.time(),
            expires_at=None,
        )
    )
    service = open_github_service("octo-q05", "postel-studio", state_root=home)
    status = service.status()
    credential = service.git_credential("http://github.com")
    header = credential.env["GIT_CONFIG_VALUE_0"]
    encoded = header.rsplit(" ", 1)[-1]
    decoded = __import__("base64").b64decode(encoded).decode("utf-8")
    print(
        json.dumps(
            {
                "state": str(status.state),
                "login": status.login,
                "source": credential.source,
                "decoded": decoded,
            }
        )
    )
    '''
)


# ---------------------------------------------------------------------------
# Checks
# ---------------------------------------------------------------------------


def check_build(world: World) -> None:
    """Build the artefact this release **is**, and audit its file list (Q05 §2, R1/F1)."""
    out = world.root / "dist"
    result = subprocess.run(
        ["uv", "build", "--wheel", "--out-dir", str(out)],
        cwd=str(REPO_ROOT),
        capture_output=True,
        text=True,
        check=False,
    )
    if result.returncode != 0:
        raise CheckFailedError(f"`uv build` 失败：{result.stderr.strip()[-800:]}")
    wheels = sorted(out.glob("*.whl"))
    if len(wheels) != 1:
        raise CheckFailedError(f"期望恰好一个 wheel，得到 {[path.name for path in wheels]}")
    world.wheel = wheels[0]

    project = tomllib.loads((REPO_ROOT / "pyproject.toml").read_text(encoding="utf-8"))["project"]
    world.version = str(project["version"])
    expected_name = f"postel_studio-{world.version}-py3-none-any.whl"
    if world.wheel.name != expected_name:
        raise CheckFailedError(
            f"wheel 文件名 {world.wheel.name!r} 与 pyproject 版本 {world.version!r} 不符"
            f"（期望 {expected_name}）"
        )

    missing = sorted(world.source_modules - world.wheel_modules)
    extra = sorted(world.wheel_modules - world.source_modules)
    if missing:
        raise CheckFailedError(f"wheel 缺模块（源码里有）：{missing}")
    if extra:
        raise CheckFailedError(f"wheel 多出模块（源码里没有）：{extra}")


def check_manifest(world: World) -> None:
    """Q05 §2: required present, forbidden absent — read off the wheel's own file list.

    The required set is **derived** from the source tree (Q05 D4): a hand-written list cannot fail
    when a new subpackage is forgotten, which is the one bug this rule exists for.
    """
    with zipfile.ZipFile(world.wheel) as archive:
        names = archive.namelist()
        dist = next(name.split("/")[0] for name in names if ".dist-info/" in name)
        metadata = archive.read(f"{dist}/METADATA").decode("utf-8")
        entry = archive.read(f"{dist}/entry_points.txt").decode("utf-8")
        db_source = archive.read(f"{PACKAGE}/storage/db.py").decode("utf-8")
        # C13：页面是 `web/assets/` 包（`sections.py` 拼回 `INDEX_HTML`），不是一个 .py。
        page_files = sorted(
            name
            for name in names
            if name.startswith(f"{PACKAGE}/web/assets/") and name.endswith(".py")
        )
        page_source = "".join(archive.read(name).decode("utf-8") for name in page_files)

    forbidden = [
        name
        for name in names
        if name.startswith(("tests/", "docs/", "scripts/", "tools/", ".github/", "src/"))
        or "__pycache__" in name
        or name.endswith(".pyc")
        or not (name.startswith(f"{PACKAGE}/") or name.startswith(f"{dist}/"))
        or name.startswith("/")
        or "\\" in name
        or ".." in Path(name).parts
    ]
    if forbidden:
        raise CheckFailedError(f"wheel 里出现不该发布的条目：{forbidden[:8]}")
    if not page_files:
        raise CheckFailedError(f"wheel 缺运行期资产：{PACKAGE}/web/assets/*.py")
    for required in (f"{PACKAGE}/storage/db.py", f"{dist}/RECORD"):
        if required not in names:
            raise CheckFailedError(f"wheel 缺运行期资产：{required}")
    if "%%VERSION%%" not in page_source:
        raise CheckFailedError("wheel 里的页面没有版本占位符")
    if "postel-studio = postel_studio:main" not in entry:
        raise CheckFailedError("wheel 没有 console_scripts 入口")
    if f"Version: {world.version}" not in metadata:
        raise CheckFailedError(f"METADATA 的 Version 不是 {world.version}")

    matched = re.search(r"^SCHEMA_VERSION: Final = (\d+)$", db_source, re.MULTILINE)
    if matched is None:
        raise CheckFailedError("wheel 里的 db.py 没有 SCHEMA_VERSION")
    world.schema = int(matched.group(1))
    document = tomllib.loads((REPO_ROOT / "pyproject.toml").read_text(encoding="utf-8"))
    declared = document["project"]["dependencies"]
    shipped = [
        line.split(":", 1)[1].strip()
        for line in metadata.splitlines()
        if line.startswith("Requires-Dist:")
    ]
    if sorted(shipped) != sorted(str(item) for item in declared):
        raise CheckFailedError(
            f"Requires-Dist 与 pyproject dependencies 不一致：{shipped} vs {declared}"
        )


def check_install(world: World) -> None:
    """A fresh venv, one wheel, nothing else — then prove the import came from the wheel."""
    world.venv = world.root / "venv"
    for argv in (
        ["uv", "venv", "--python", "3.12", str(world.venv)],
        ["uv", "pip", "install", "--python", str(world.python), str(world.wheel)],
    ):
        result = subprocess.run(argv, capture_output=True, text=True, check=False)
        if result.returncode != 0:
            raise CheckFailedError(f"`{' '.join(argv[:3])} …` 失败：{result.stderr.strip()[-800:]}")
    if not world.cli.exists():
        raise CheckFailedError("安装后没有 postel-studio 入口脚本")
    payload = world.probe(
        "import json, postel_studio;"
        " print(json.dumps({'version': postel_studio.__version__, 'file': postel_studio.__file__}))"
    )
    if payload["version"] != world.version:
        raise CheckFailedError(f"装好的包报版本 {payload['version']!r}，wheel 是 {world.version!r}")
    installed = str(payload["file"])
    if not installed.startswith(str(world.venv)):
        raise CheckFailedError(
            f"`import postel_studio` 解析到了 {installed}，不是探针 venv —— 源码树漏进来了"
        )
    for module in sorted(world.source_modules):
        if not (world.venv / "lib" / "python3.12" / "site-packages" / module).exists():
            raise CheckFailedError(f"安装后缺模块：{module}")


def check_version_cli(world: World) -> None:
    """`--version` and `version` from the installed wheel, plus the `uvx` runner path."""
    flag = world.run([str(world.cli), "--version"])
    if flag.stdout.strip() != world.version:
        raise CheckFailedError(
            f"`postel-studio --version` = {flag.stdout.strip()!r}，期望 {world.version!r}"
        )
    subcommand = world.run([str(world.cli), "version"])
    if subcommand.stdout.strip() != world.version:
        raise CheckFailedError(f"`postel-studio version` = {subcommand.stdout.strip()!r}")
    help_text = world.run([str(world.cli), "--help"]).stdout
    for sub in ("serve", "doctor", "backup", "restore", "version"):
        if sub not in help_text:
            raise CheckFailedError(f"`--help` 里没有 {sub} 子命令")
    if shutil.which("uvx") is None:
        raise CheckSkippedError("uvx 不在 PATH 上")


def check_uvx_runner(world: World) -> None:
    """The `uvx` runner path: `uvx --from <wheel> postel-studio --version`.

    `uvx` builds a *tool environment*, so it resolves the wheel's dependencies through the package
    index rather than reusing the venv above. Under `scripts/evidence.py` the resolver is pinned
    offline (`UV_OFFLINE=1`), and a cold cache cannot answer "where does `cryptography>=46.0.5`
    come from" — that is a property of this machine, not of the artefact, so it is reported as a
    SKIP with the resolver's own words instead of a pass or a failure (Q05 §3/§9).
    """
    result = world.run(
        ["uvx", "--from", str(world.wheel), "postel-studio", "--version"],
        home=world.home,
        expect=None,
        timeout=120,
    )
    if result.returncode != 0:
        offline = "network was disabled" in result.stderr or "No solution found" in result.stderr
        if offline:
            raise CheckSkippedError(
                "包索引不可达（evidence.py 钉住 UV_OFFLINE=1）：uvx 的工具环境解析不出依赖"
            )
        raise CheckFailedError(
            f"`uvx --from <wheel> postel-studio --version` 退出码 {result.returncode}："
            f"{result.stderr.strip()[-600:]}"
        )
    if result.stdout.strip() != world.version:
        raise CheckFailedError(
            f"`uvx --from <wheel> postel-studio --version` = {result.stdout.strip()!r}"
        )


def check_serve_page(world: World) -> None:
    """The first thing a user does: start it. The kernel must come up and serve the page."""
    world.home = world.root / "home-serve"
    proc, info = world.start_kernel(world.home, "serve")
    try:
        if info.get("version") != world.version:
            raise CheckFailedError(
                f"server.json 的 version 是 {info.get('version')!r}，期望 {world.version!r}"
            )
        if info.get("stateRoot") != str(world.home):
            raise CheckFailedError(
                f"server.json 的 stateRoot 是 {info.get('stateRoot')!r}，期望 {world.home}"
            )
        page = world.fetch(info["port"])
        for fragment in (
            f'<meta name="postel-version" content="{world.version}">',
            f"Postel Studio · {world.version}</div>",
            f'id="st-version">{world.version} · M4</span>',
            str(info["wsPath"]),
        ):
            if fragment not in page:
                raise CheckFailedError(f"页面里缺 {fragment!r}（版本/网关路径没有注入？）")
        if "%%VERSION%%" in page or "%%WS_PATH%%" in page:
            raise CheckFailedError("页面里还有没被替换的占位符")
        health = json.loads(world.fetch(info["port"], "/api/health"))
        if health.get("status") != "ok":
            raise CheckFailedError(f"/api/health 不是 ok：{health}")
    finally:
        world.stop_kernel(proc, world.home, "serve")


def _doctor(world: World, home: Path) -> str:
    """Run `doctor` and require **zero fail rows**.

    The summary line is parsed rather than substring-matched on `"fail"`: the string `0 项 fail`
    contains it, and a check that a healthy state root "fails" is the classic way to end up with
    an assertion nobody can trust.
    """
    result = world.run([str(world.cli), "doctor"], home=home)
    output = result.stdout + result.stderr
    summary = re.search(r"(\d+) 项 ok · (\d+) 项 warn · (\d+) 项 fail", output)
    if summary is None:
        raise CheckFailedError(f"doctor 的输出里没有汇总行：\n{output[-1500:]}")
    if int(summary.group(3)) != 0:
        raise CheckFailedError("doctor 报了 fail 项：\n" + output[-1500:])
    if "✗ fail" in output:
        raise CheckFailedError("doctor 的汇总说 0 项 fail，但逐行里还有 ✗：\n" + output[-1500:])
    return output


def check_doctor(world: World) -> None:
    """`doctor`, right after a real boot: no fail rows, and it knows the schema it wrote."""
    if not (world.home / "state.db").exists():
        raise CheckFailedError("check_doctor 依赖 check_serve_page 建出的状态根")
    output = _doctor(world, world.home)
    if f"v{world.schema}" not in output:
        raise CheckFailedError(f"doctor 看不到 schema v{world.schema}：\n{output[-1200:]}")


def _upgrade_check(
    world: World, step: int, *, home_name: str
) -> tuple[Path, dict[str, object], dict[str, object]]:
    """Shared body of the v7/v8/v9 upgrades: old root → boot → snapshots → rows readable."""
    home = world.root / home_name
    seeded = world.build_old_root(home, step)
    before = sorted(path.name for path in home.glob("state.db.*.bak"))
    if before:
        raise CheckFailedError(f"构造出来的 v{step} 状态根本身就带着快照 {before}（不该有）")

    proc, info = world.start_kernel(home, f"upgrade-v{step}")
    try:
        page = world.fetch(info["port"])
        if f'content="{world.version}"' not in page:
            raise CheckFailedError(f"升级后的内核页面没有报 {world.version}")
    finally:
        world.stop_kernel(proc, home, f"upgrade-v{step}")

    expected = [f"state.db.v{v}.bak" for v in range(step, world.schema)]
    missing = [name for name in expected if not (home / name).exists()]
    if missing:
        raise CheckFailedError(
            f"v{step} → v{world.schema} 没有留下快照 {missing}（期望 {expected}）"
        )
    unexpected = sorted(
        name for name in (path.name for path in home.glob("state.db.*.bak")) if name not in expected
    )
    if unexpected:
        raise CheckFailedError(f"多出预期外的快照：{unexpected}")

    state = world.read_state(home)
    if state["schema"] != world.schema:
        raise CheckFailedError(f"升级后 user_version 是 {state['schema']}，期望 {world.schema}")
    return home, seeded["seeded"], state  # type: ignore[return-value]


def check_upgrade_v7(world: World) -> None:
    """**0.2.0's own state root** (schema v7) upgrades in place: three snapshots, rows intact."""
    _home, seeded, state = _upgrade_check(world, 7, home_name="home-v7")
    repos = state["repos"]
    if [row["repo_id"] for row in repos] != [seeded["repo_id"]]:  # type: ignore[index]
        raise CheckFailedError(f"v7 的仓库绑定没挺过升级：{repos}")
    bots = state["bots"]
    if len(bots) != 1:  # type: ignore[arg-type]
        raise CheckFailedError(f"v7 的 Bot 行数变了：{bots}")
    bot = bots[0]  # type: ignore[index]
    if bot["provider"] != "acp-legacy":
        # doc 18 §2.2：任何历史 `agent_kind` 都映射成 `provider='acp-legacy'`（只读历史，不可续跑）
        raise CheckFailedError(f"v10 重建 bots 时 agent_kind 没有映射到 acp-legacy：{bot}")
    if bot["origin_repo_id"] != seeded["repo_id"]:
        raise CheckFailedError(f"v10 重建 bots 时丢了遗留仓库提示 origin_repo_id：{bot}")
    if state["tasks"] != [{"prompt": "review the diff"}]:
        raise CheckFailedError(f"v7 的任务行没挺过升级：{state['tasks']}")
    # v9 把历史 candidates 复制成 submissions —— 这是"v7 用户的数据没有丢"的最强证据
    submissions = state["submissions"]
    legacy = [row["legacy_candidate_id"] for row in submissions]  # type: ignore[index]
    if legacy != [seeded["candidate_id"]]:
        raise CheckFailedError(f"candidates 没有随 v9 步骤复制成 submissions：{submissions}")


def check_upgrade_v8(world: World) -> None:
    """A v8 root (runtime tables, no repo domain) upgrades: threads/messages/runs survive."""
    _home, seeded, state = _upgrade_check(world, 8, home_name="home-v8")
    if [row["title"] for row in state["threads"]] != ["upgrade me"]:  # type: ignore[index]
        raise CheckFailedError(f"v8 的 thread 没挺过升级：{state['threads']}")
    bodies = [row["body"] for row in state["messages"]]  # type: ignore[index]
    if bodies != seeded["messages"]:
        raise CheckFailedError(f"v8 的消息没挺过升级：{bodies}")
    if [row["state"] for row in state["runs"]] != ["done"]:  # type: ignore[index]
        raise CheckFailedError(f"v8 的 run 没挺过升级：{state['runs']}")
    if state["events"] != [{"count": 2}]:
        raise CheckFailedError(f"v8 的 events 行数变了：{state['events']}")


def check_upgrade_v9(world: World) -> None:
    """The step before the release schema: **every entity** in the requirement is readable."""
    home, seeded, state = _upgrade_check(world, 9, home_name="home-v9")
    want = {
        "repo": [seeded["repo_id"]],
        "bot": [seeded["bot_id"]],
        "thread": [seeded["thread_id"]],
        "run": [seeded["run_id"]],
        "submission": [seeded["submission_id"]],
    }
    got = {
        "repo": [row["repo_id"] for row in state["repos"]],  # type: ignore[index]
        "bot": [row["bot_id"] for row in state["bots"]],  # type: ignore[index]
        "thread": [row["thread_id"] for row in state["threads"]],  # type: ignore[index]
        "run": [row["run_id"] for row in state["runs"]],  # type: ignore[index]
        "submission": [row["submission_id"] for row in state["submissions"]],  # type: ignore[index]
    }
    if got != want:
        raise CheckFailedError(f"v9 → v10 后实体对不上：期望 {want}，得到 {got}")
    for table, key in (
        ("worktrees", "worktrees"),
        ("rounds", "rounds"),
        ("messages", "messages"),
    ):
        if not state[key]:
            raise CheckFailedError(f"v9 的 {table} 行没了：{state[key]}")
    if [row["title"] for row in state["submissions"]] != ["the upgraded PR"]:  # type: ignore[index]
        raise CheckFailedError(f"v9 的 submission 标题变了：{state['submissions']}")
    world.v9_home = home


def check_rollback(world: World) -> None:
    """The snapshot an upgrade leaves behind is a real way back (D05's raw-snapshot restore)."""
    home = world.v9_home
    if home is None:
        raise CheckFailedError("check_rollback 依赖 check_upgrade_v9 的升级结果")
    snapshot = home / "state.db.v9.bak"
    digest = hashlib.sha256(snapshot.read_bytes()).hexdigest()
    result = world.run([str(world.cli), "restore", str(snapshot), "--force"], home=home)
    if "raw" not in result.stdout:
        raise CheckFailedError(f"restore 没把快照认成 raw 备份：\n{result.stdout[-800:]}")
    reported = world.run([str(world.cli), "doctor"], home=home).stdout
    if "v9" not in reported:
        raise CheckFailedError(f"回滚到 v9 快照后 doctor 没报 v9：\n{reported[-1200:]}")
    # 再启动一次：v9 → v10 重新迁移，但**已存在的 .v9.bak 不会被覆盖**（first run wins）
    proc, _info = world.start_kernel(home, "rollback")
    world.stop_kernel(proc, home, "rollback")
    if hashlib.sha256(snapshot.read_bytes()).hexdigest() != digest:
        raise CheckFailedError(".v9.bak 在第二次升级时被覆盖了：先到先得的还原点没了")
    state = world.read_state(home)
    if state["schema"] != world.schema:
        raise CheckFailedError(f"回滚再升级后 schema 是 {state['schema']}，期望 {world.schema}")
    if not state["repos"] or not state["bots"]:
        raise CheckFailedError("回滚快照里没有仓库/Bot —— 回滚路径把人带回了空库")


def check_backup_restore(world: World) -> None:
    """`backup` → wipe → `restore`: binding, threads **and the stored token** come back (Q05 §5)."""
    home = world.v9_home
    if home is None:
        raise CheckFailedError(
            "check_backup_restore 依赖 check_upgrade_v9 的结果（要一个带数据的库）"
        )
    connected = world.probe(_WRITE_TOKEN, str(home), FAKE_TOKEN, home=home)
    if connected["state"] != "connected":
        raise CheckFailedError(f"备份前账号状态不是 connected：{connected}")
    if connected["decoded"] != f"x-access-token:{FAKE_TOKEN}":
        raise CheckFailedError(f"写入 vault 的令牌没有按预期变成 git 凭据：{connected}")

    backup = world.run([str(world.cli), "backup"], home=home)
    backup_dir = None
    for line in backup.stdout.splitlines():
        if line.startswith("backup: "):
            backup_dir = Path(line.split(": ", 1)[1].strip())
    if backup_dir is None or not (backup_dir / "manifest.json").exists():
        raise CheckFailedError(f"`backup` 没有产出可用的目录：\n{backup.stdout[-1200:]}")
    if (backup_dir / "vault").exists() or (backup_dir / "master.key").exists():
        raise CheckFailedError("备份里出现了 vault/ 或 master.key —— 备份不该包含密钥")
    if "state.db" not in backup.stdout:
        raise CheckFailedError(f"备份输出里没有 payload 清单：\n{backup.stdout[-800:]}")

    # 用户手册的那一步：备份不带密钥，所以自己的 vault/ 与 master.key 要自己留住
    vault_aside = world.root / "vault-aside"
    shutil.copytree(home / "vault", vault_aside)
    shutil.rmtree(home)
    if home.exists():
        raise CheckFailedError("状态根没有被删掉")

    restored = world.run([str(world.cli), "restore", str(backup_dir)], home=home)
    if "restored: state.db" not in restored.stdout:
        raise CheckFailedError(f"restore 没有恢复 state.db：\n{restored.stdout[-1200:]}")
    if not (home / "state.db").exists():
        raise CheckFailedError("restore 之后没有 state.db")

    shutil.copytree(vault_aside, home / "vault")
    after = world.probe(_CHECK_TOKEN, str(home), home=home)
    if after["state"] != "connected":
        raise CheckFailedError(
            f"恢复后 vault 看着不可用（状态 {after['state']}）：{after.get('detail')}"
        )
    if after["decoded"] != f"x-access-token:{FAKE_TOKEN}":
        raise CheckFailedError(f"恢复后解出来的令牌不对：{after['decoded']!r}")
    if after["decoded"] != connected["decoded"]:
        raise CheckFailedError("恢复前后的凭据不一致 —— vault 没有跟着状态根一起回来")

    proc, info = world.start_kernel(home, "restored")
    try:
        if 'content="' not in world.fetch(info["port"]):
            raise CheckFailedError("恢复后的内核没有提供页面")
    finally:
        world.stop_kernel(proc, home, "restored")
    _doctor(world, home)
    state = world.read_state(home)
    if [row["repo_id"] for row in state["repos"]] != [  # type: ignore[index]
        "deadbeefcafe"
    ]:
        raise CheckFailedError(f"恢复后仓库绑定丢了：{state['repos']}")
    if [row["title"] for row in state["threads"]] != ["upgrade me"]:  # type: ignore[index]
        raise CheckFailedError(f"恢复后 thread 丢了：{state['threads']}")
    world.restored_home = home
    world.backup_dir = backup_dir


_CHECK_TOKEN = textwrap.dedent(
    '''
    """Read back the token through the installed package (fail-closed path, no network)."""
    import base64, json, sys
    from pathlib import Path
    from postel_studio.remote.github.service import open_github_service

    home = Path(sys.argv[1])
    try:
        service = open_github_service("octo-q05", "postel-studio", state_root=home)
        status = service.status()
        credential = service.git_credential("http://github.com")
        header = credential.env["GIT_CONFIG_VALUE_0"]
        decoded = base64.b64decode(header.rsplit(" ", 1)[-1]).decode("utf-8")
        print(json.dumps({"state": str(status.state), "decoded": decoded, "detail": status.detail}))
    except Exception as exc:  # report a fail-closed refusal
        detail = f"{type(exc).__name__}: {exc}"
        print(json.dumps({"state": "error", "decoded": "", "detail": detail}))
    '''
)


def _expect_cli_refusal(
    world: World, argv: list[str], *, home: Path | None, code: str, needs: str = ""
) -> subprocess.CompletedProcess[str]:
    """Run the CLI and require: non-zero exit, `code` on stderr, no readiness marker left behind.

    "Never a half-started kernel" is asserted the only way it can be: the process exits, and the
    file the kernel would have written *before* serving is absent.
    """
    result = world.run(argv, home=home, expect=None, timeout=60)
    if result.returncode == 0:
        raise CheckFailedError(f"`{' '.join(argv)}` 竟然成功了（期望非零退出）")
    combined = result.stdout + result.stderr
    if code not in combined:
        raise CheckFailedError(f"`{' '.join(argv)}` 没有打印 {code}：\n{combined[-800:]}")
    if needs and needs not in combined:
        raise CheckFailedError(f"`{' '.join(argv)}` 的输出里没有 {needs!r}：\n{combined[-800:]}")
    if home is not None and (home / "server.json").exists():
        raise CheckFailedError(f"`{' '.join(argv)}` 失败了，但留下了半启动的 server.json")
    return result


def check_fail_home_file(world: World) -> None:
    """`POSTEL_HOME` pointing at a regular file: clear code, non-zero exit, no kernel."""
    blocker = world.root / "a-file"
    blocker.write_text("not a directory\n", encoding="utf-8")
    _expect_cli_refusal(
        world,
        [str(world.cli), "serve", "--port", "0"],
        home=blocker,
        code="STATE_ROOT_UNAVAILABLE",
        needs=str(blocker),
    )


def check_fail_home_nested(world: World) -> None:
    """`POSTEL_HOME` under a regular file: the same code, and the path is named."""
    blocker = world.root / "a-file"
    if not blocker.exists():
        blocker.write_text("not a directory\n", encoding="utf-8")
    nested = blocker / "sub"
    _expect_cli_refusal(
        world,
        [str(world.cli), "serve", "--port", "0"],
        home=nested,
        code="STATE_ROOT_UNAVAILABLE",
        needs=str(nested),
    )


def check_fail_readonly(world: World) -> None:
    """A read-only parent directory (state root cannot be created): same contract.

    `chmod` cannot deny a state root the kernel will just chmod itself (it writes `0700` on
    creation), so the honest read-only case is a **parent** that forbids creating the root at all.
    Skipped with a reason when running as root, where `chmod` denies nothing.
    """
    if os.geteuid() == 0:
        raise CheckSkippedError("以 root 运行：chmod 0500 挡不住 root，这一条无法在本环境成立")
    parent = world.root / "ro-parent"
    parent.mkdir(exist_ok=True)
    parent.chmod(0o500)
    home = parent / "state"
    try:
        _expect_cli_refusal(
            world,
            [str(world.cli), "serve", "--port", "0"],
            home=home,
            code="STATE_ROOT_UNAVAILABLE",
            needs=str(home),
        )
    finally:
        parent.chmod(0o700)


def check_fail_corrupt_backup(world: World) -> None:
    """A backup whose payload was edited must be refused **before** the state root is touched."""
    source = world.backup_dir
    if source is None:
        raise CheckFailedError("check_fail_corrupt_backup 依赖 check_backup_restore 产出的备份")
    corrupt = world.root / "corrupt-backup"
    shutil.copytree(source, corrupt)
    payload = corrupt / "state.db"
    data = bytearray(payload.read_bytes())
    data[len(data) // 2] ^= 0xFF  # 同长度改一个字节：manifest 的 size 检查过不了
    payload.write_bytes(bytes(data))
    target = world.root / "corrupt-target"
    target.mkdir(exist_ok=True)
    (target / "state.db").write_bytes(b"sentinel state that must survive a refused restore")
    before = hashlib.sha256((target / "state.db").read_bytes()).hexdigest()
    result = _expect_cli_refusal(
        world,
        [str(world.cli), "restore", str(corrupt), "--check"],
        home=target,
        code="BACKUP_CORRUPT",
    )
    after = hashlib.sha256((target / "state.db").read_bytes()).hexdigest()
    if before != after:
        raise CheckFailedError("`restore --check` 在校验失败时仍然改了目标状态根")
    if result.stdout.strip() and "blocked" in result.stdout:
        raise CheckFailedError("`--check` 应该报校验错误，而不是把损坏的备份说成 blocked")


def check_fail_empty_backup(world: World) -> None:
    """Nothing to back up is an error, not an empty backup directory (`BACKUP_EMPTY_STATE`)."""
    empty = world.root / "home-empty"
    empty.mkdir()
    _expect_cli_refusal(
        world,
        [str(world.cli), "backup"],
        home=empty,
        code="BACKUP_EMPTY_STATE",
    )


def check_fail_backup_inside(world: World) -> None:
    """A backup destination inside the state root would be destroyed by the restore it protects."""
    home = world.restored_home
    if home is None:
        raise CheckFailedError("check_fail_backup_inside 依赖 check_backup_restore 的状态根")
    inside = home / "backups"
    _expect_cli_refusal(
        world,
        [str(world.cli), "backup", "--out", str(inside)],
        home=home,
        code="BACKUP_INSIDE_STATE_ROOT",
    )


CHECKS: Final[tuple[tuple[str, object], ...]] = (
    ("build", check_build),
    ("install", check_install),
    ("version-cli", check_version_cli),
    ("uvx-runner", check_uvx_runner),
    ("manifest", check_manifest),
    ("serve-page", check_serve_page),
    ("doctor", check_doctor),
    ("upgrade-v7", check_upgrade_v7),
    ("upgrade-v8", check_upgrade_v8),
    ("upgrade-v9", check_upgrade_v9),
    ("rollback-v9", check_rollback),
    ("backup-restore", check_backup_restore),
    ("fail-home-file", check_fail_home_file),
    ("fail-home-nested", check_fail_home_nested),
    ("fail-readonly", check_fail_readonly),
    ("fail-corrupt-backup", check_fail_corrupt_backup),
    ("fail-empty-backup", check_fail_empty_backup),
    ("fail-backup-inside", check_fail_backup_inside),
)


# ---------------------------------------------------------------------------
# Runner
# ---------------------------------------------------------------------------


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(
        description="Q05 验收入口：装上 wheel、升级旧状态根、备份恢复、失败即停",
        prog="accept_q05.py",
    )
    parser.add_argument("--list", action="store_true", help="列出检查项 id 后退出")
    parser.add_argument("--only", nargs="+", default=None, metavar="ID", help="只跑这些检查项")
    parser.add_argument("--keep", action="store_true", help="保留临时目录（排查用）")
    parser.add_argument("--verbose", action="store_true", help="打印每个检查项耗时")
    args = parser.parse_args(argv)

    if args.list:
        for name, _function in CHECKS:
            print(name)
        return 0

    selected = [(name, function) for name, function in CHECKS if not args.only or name in args.only]
    if args.only:
        unknown = sorted(set(args.only) - {name for name, _ in CHECKS})
        if unknown:
            print(f"未知检查项：{unknown}", file=sys.stderr)
            return 2

    root = Path(tempfile.mkdtemp(prefix="q05-"))
    world = World(root=root, logs=root / "logs")
    world.elsewhere = root / "elsewhere"
    world.elsewhere.mkdir()
    world.logs.mkdir()

    print(f"Q05 验收：{world.elsewhere}（wheel + 干净 venv，cwd 在 checkout 之外）")
    failures: list[tuple[str, str]] = []
    skipped: list[tuple[str, str]] = []
    for name, function in selected:
        tick = time.monotonic()
        try:
            function(world)  # type: ignore[operator]
        except CheckSkippedError as exc:
            skipped.append((name, str(exc)))
            print(f"CHECK SKIP {name:<20} {exc}")
            continue
        except CheckFailedError as exc:
            failures.append((name, str(exc)))
            print(f"CHECK ✗ {name:<20} {exc}")
            continue
        except Exception as exc:  # 未预期错误一律算失败，且要指名步骤
            failures.append((name, f"{type(exc).__name__}: {exc}"))
            print(f"CHECK ✗ {name:<20} {type(exc).__name__}: {exc}")
            continue
        elapsed = time.monotonic() - tick
        print(f"CHECK ✓ {name:<20}" + (f" {elapsed:.1f}s" if args.verbose else ""))

    passed = len(selected) - len(failures) - len(skipped)
    print()
    print(f"Q05 {'OK' if not failures else 'FAILED'} ({passed}/{len(selected)} checks)")
    for name, reason in failures:
        print(f"  FAILED {name}: {reason.splitlines()[0]}")
    for name, reason in skipped:
        print(f"  SKIP   {name}: {reason}")
    if failures:
        print(f"临时目录保留在 {root}（日志：{world.logs}）")
        return 1
    if not args.keep:
        shutil.rmtree(root, ignore_errors=True)
    return 0


if __name__ == "__main__":
    sys.exit(main())
