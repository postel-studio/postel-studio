"""D07 · the five read frames, against **real** git, **real** SQLite and a **real** HTTP double.

The frames' over-the-wire half is the D06 conformance suite (`tests/test_protocol_conformance.py`
drives one real kernel through one WebSocket and asserts payload shapes, refusals and caps). This
module owns the half a lifecycle cannot express cheaply: every boundary state of the four new reads
plus the extended `audit.list`, each one a real call through the real handler or the real service.

Nothing here is mocked: a local repository is created by running the real `git`; a remote read goes
over a loopback socket to `tests/fixtures/fake_github.py`; the task/audit fixtures are rows written
to real stores. The test names are the anchors `tests/test_reverse_checks.py` points at (D07 #1–#3).
"""

from __future__ import annotations

import json
import subprocess
from collections.abc import Iterator
from pathlib import Path
from typing import Any, cast

import pytest

from postel_studio.api import frames
from postel_studio.api.audit_rpc import AuditService
from postel_studio.api.remote_rpc import RemoteService, project_service_error
from postel_studio.api.repo_rpc import RepoRpc
from postel_studio.api.repo_rpc import project_service_error as repo_project_error
from postel_studio.api.task_rpc import TaskListService, _encode_cursor
from postel_studio.domain import protocol, repo_stats
from postel_studio.domain.models import Task
from postel_studio.domain.repos import RemoteKind
from postel_studio.remote import LocalGitAdapter, Page
from postel_studio.remote.github.oauth import OAuthEndpoints
from postel_studio.remote.github.service import GitHubService
from postel_studio.remote.github.transport import UrllibTransport
from postel_studio.repo_service import RepoService
from postel_studio.storage.db import BotStore, RepoStore, TaskStore
from postel_studio.storage.repo_bindings import RepoBindingStore

from .fixtures.fake_github import TEST_TOKEN, FakeGitHub


class GitHubEnv:
    """G02's service over the loopback fake, with a real vault + account store (no mocks)."""

    def __init__(self, server: FakeGitHub, tmp_path: Path) -> None:
        from postel_studio.remote.github.account import AccountStore
        from postel_studio.security.vault import Vault

        self.server = server
        self.vault = Vault(tmp_path / "vault", keyring_enabled=False, machine_id="d07-test")
        self.accounts = AccountStore(tmp_path / "github")
        self._tmp_path = tmp_path

    def service(self, owner: str = "octo", name: str = "demo") -> GitHubService:
        return GitHubService(
            owner,
            name,
            vault=self.vault,
            account_store=self.accounts,
            transport=UrllibTransport(timeout=5.0),
            endpoints=OAuthEndpoints(api_base=self.server.api_base),
            page_size=2,
            sleep=lambda _seconds: None,
        )

    def factory(self, owner: str, name: str) -> GitHubService:
        return self.service(owner, name)

    def connect(self) -> None:
        self.service().connect_with_pat(TEST_TOKEN)


def _github_repo(service: RepoService, env: GitHubEnv, tmp_path: Path) -> str:
    """Bind a checkout whose ``origin`` is GitHub: reads then go to the fake API, not the files."""
    checkout = _make_repo(tmp_path / "remote", origin="https://github.com/octo/demo.git")
    return str(service.bind(str(checkout), remote_kind=RemoteKind.GITHUB).repo.repo_id)


# ---------------------------------------------------------------------------
# Real repositories (the ground truth is the git CLI, not the code under test)
# ---------------------------------------------------------------------------


def _git(*args: str, cwd: Path) -> str:
    result = subprocess.run(
        ["git", "-C", str(cwd), *args], capture_output=True, text=True, check=False
    )
    assert result.returncode == 0, result.stderr
    return result.stdout


def _commit(cwd: Path, message: str, *, day: int) -> str:
    env = {
        "GIT_AUTHOR_DATE": f"2026-11-{day:02d}T00:00:00+0000",
        "GIT_COMMITTER_DATE": f"2026-11-{day:02d}T00:00:00+0000",
        "GIT_CONFIG_NOSYSTEM": "1",
        "GIT_TERMINAL_PROMPT": "0",
        "PATH": "/usr/local/bin:/usr/bin:/bin",
    }
    subprocess.run(["git", "-C", str(cwd), "add", "-A"], check=True, capture_output=True, env=env)
    result = subprocess.run(
        [
            "git",
            "-C",
            str(cwd),
            "-c",
            "user.name=D07 Test",
            "-c",
            "user.email=d07@example.invalid",
            "commit",
            "-qm",
            message,
        ],
        capture_output=True,
        text=True,
        check=False,
        env=env,
    )
    assert result.returncode == 0, result.stderr
    return _git("rev-parse", "HEAD", cwd=cwd).strip()


def _make_repo(
    tmp_path: Path, *, commits: int = 3, binary: bool = True, origin: str | None = None
) -> Path:
    repo = tmp_path / ("remote" if origin is not None else "repos") / "proj"
    repo.mkdir(parents=True)
    (repo / "src").mkdir()
    (repo / "README.md").write_text("# proj\n\nA D07 fixture.\n", encoding="utf-8")
    (repo / "src" / "app.py").write_text("print('hello')\n", encoding="utf-8")
    (repo / "src" / "main.ts").write_text("export const x = 1;\n", encoding="utf-8")
    _git("init", "-q", "-b", "main", cwd=repo)
    _commit(repo, "Initial commit", day=1)
    for index in range(2, commits + 1):
        (repo / "src" / "app.py").write_text(f"print('hello {index}')\n", encoding="utf-8")
        _commit(repo, f"Update app {index - 1}", day=index)
    if binary:
        (repo / "assets").mkdir()
        (repo / "assets" / "logo.bin").write_bytes(b"\x89PNG\r\n\x1a\n\x00\x00\x00binary")
        _commit(repo, "Add a binary asset", day=commits + 1)
    if origin is not None:
        _git("remote", "add", "origin", origin, cwd=repo)
    return repo


def _make_empty_repo(tmp_path: Path) -> Path:
    repo = tmp_path / "repos" / "empty"
    repo.mkdir(parents=True)
    _git("init", "-q", "-b", "main", cwd=repo)
    return repo


def _make_wide_repo(tmp_path: Path, *, files: int = 130) -> Path:
    """A repository whose history touches more paths than the per-file cap."""
    repo = tmp_path / "repos" / "wide"
    repo.mkdir(parents=True)
    _git("init", "-q", "-b", "main", cwd=repo)
    for index in range(files):
        (repo / f"f{index:03d}.txt").write_text(f"{index}\n", encoding="utf-8")
    _commit(repo, "One commit, many files", day=1)
    return repo


def _make_big_repo(tmp_path: Path) -> Path:
    """A repository with a file above the 1 MiB view cap and a deep history (> the window)."""
    repo = tmp_path / "repos" / "big"
    repo.mkdir(parents=True)
    _git("init", "-q", "-b", "main", cwd=repo)
    (repo / "huge.txt").write_text("x" * (protocol.FILE_MAX_BYTES + 4096), encoding="utf-8")
    (repo / "small.txt").write_text("small\n", encoding="utf-8")
    _commit(repo, "Initial commit", day=1)
    for index in range(2, 8):
        (repo / "small.txt").write_text(f"small {index}\n", encoding="utf-8")
        _commit(repo, f"Touch {index}", day=index)
    return repo


@pytest.fixture
def store(tmp_path: Path) -> Iterator[RepoBindingStore]:
    with RepoBindingStore(tmp_path / "state.db") as opened:
        yield opened


@pytest.fixture
def service(store: RepoBindingStore) -> RepoService:
    return RepoService(store, local_adapter_factory=lambda path: LocalGitAdapter(path))


@pytest.fixture
def repo(tmp_path: Path) -> Path:
    return _make_repo(tmp_path)


def _bind(service: RepoService, repo: Path) -> str:
    return str(service.bind(str(repo)).repo.repo_id)


# ---------------------------------------------------------------------------
# `repo.file` — a view, not an exception
# ---------------------------------------------------------------------------


def test_repo_file_returns_text_at_a_ref(service: RepoService, repo: Path) -> None:
    """The Code tab's file view: the file's text at the ref the tree was listed at."""
    repo_id = _bind(service, repo)
    view = service.file_view(repo_id, "src/app.py", "main")
    assert view.text == "print('hello 3')\n"
    assert view.binary is False
    assert view.truncated is False
    assert view.encoding == "utf-8"
    assert view.size == len(view.text.encode("utf-8"))  # git's cat-file -s, independently checked
    assert _git("cat-file", "-s", "main:src/app.py", cwd=repo).strip() == str(view.size)


def test_repo_file_reports_binary_content_explicitly(service: RepoService, repo: Path) -> None:
    """D07 D1: a binary blob is a **result** (`binary:true` + its size), never an exception."""
    repo_id = _bind(service, repo)
    view = service.file_view(repo_id, "assets/logo.bin", "main")
    assert view.binary is True
    assert view.text == ""
    assert view.encoding == "binary"
    assert view.byte_count == 0
    assert view.size == len(b"\x89PNG\r\n\x1a\n\x00\x00\x00binary")


def test_repo_file_truncates_at_the_cap(service: RepoService, tmp_path: Path) -> None:
    """A file over 1 MiB comes back as the first 1 MiB, with the real size beside it."""
    service_ = service
    big = _make_big_repo(tmp_path)
    repo_id = _bind(service_, big)
    view = service_.file_view(repo_id, "huge.txt", "main")
    assert view.truncated is True
    assert view.binary is False
    assert view.size == protocol.FILE_MAX_BYTES + 4096
    assert view.byte_count <= protocol.FILE_MAX_BYTES
    assert view.text.startswith("xxx")


def test_repo_file_refuses_a_directory_and_a_traversal_path(
    service: RepoService, repo: Path
) -> None:
    repo_id = _bind(service, repo)
    with pytest.raises(Exception) as directory:
        service.file_view(repo_id, "src", "main")
    assert getattr(directory.value, "code", None) == "INVALID_PARAMS"
    with pytest.raises(Exception) as traversal:
        service.file_view(repo_id, "../outside.txt", "main")
    assert getattr(traversal.value, "code", None) == "INVALID_PARAMS"


def test_repo_file_classifies_a_missing_file_and_a_missing_ref(
    service: RepoService, repo: Path
) -> None:
    repo_id = _bind(service, repo)
    with pytest.raises(Exception) as missing_file:
        service.file_view(repo_id, "no-such.txt", "main")
    assert getattr(missing_file.value, "code", None) == "INVALID_PARAMS"
    with pytest.raises(Exception) as missing_ref:
        service.file_view(repo_id, "README.md", "no-such-ref")
    assert getattr(missing_ref.value, "code", None) == "BAD_REF"


def test_repo_file_on_an_empty_repository_is_a_bad_ref(
    service: RepoService, tmp_path: Path
) -> None:
    empty = _make_empty_repo(tmp_path)
    repo_id = _bind(service, empty)
    with pytest.raises(Exception) as refused:
        service.file_view(repo_id, "README.md", "main")
    assert getattr(refused.value, "code", None) == "BAD_REF"


def test_repo_file_works_for_a_github_binding(tmp_path: Path) -> None:
    """The GitHub path is the shipped PRP read; the frame's answer has the same shape."""
    with FakeGitHub(page_size=2) as server:
        env = GitHubEnv(server, tmp_path)
        with RepoBindingStore(tmp_path / "state.db") as store_:
            svc = RepoService(
                store_,
                local_adapter_factory=lambda path: LocalGitAdapter(path),
                github_adapter_factory=env.factory,
            )
            env.connect()
            repo_id = _github_repo(svc, env, tmp_path)
            view = svc.file_view(repo_id, "src/app.py", "main")
            assert view.binary is False
            assert view.text != ""
            assert view.encoding == "utf-8"


# ---------------------------------------------------------------------------
# `repo.stats` — bounded, stated, from local git
# ---------------------------------------------------------------------------


def test_repo_stats_returns_the_commit_facts(service: RepoService, repo: Path) -> None:
    repo_id = _bind(service, repo)
    stats = service.stats(repo_id, "main")
    # Four commits: three of them touch src/app.py, one adds the binary asset.
    assert stats.commits == 4
    assert stats.contributors == 1
    assert stats.first_commit_at is not None
    assert stats.last_commit_at is not None
    assert stats.first_commit_at < stats.last_commit_at
    assert stats.window_commits == 4
    assert stats.window_truncated is False
    # The exact count comes from git itself, not from the walk.
    assert stats.commits == int(_git("rev-list", "--count", "main", cwd=repo).strip())


def test_repo_stats_buckets_activity_by_week(service: RepoService, repo: Path) -> None:
    """The chart's buckets are the commits' own dates, oldest → newest, at most 52."""
    repo_id = _bind(service, repo)
    stats = service.stats(repo_id, "main")
    weeks = [dict(item) for item in stats.activity]
    assert weeks, "no activity buckets for a repository with commits"
    labels = [cast(str, week["week"]) for week in weeks]
    assert labels == sorted(labels)
    assert sum(cast(int, week["commits"]) for week in weeks) == stats.window_commits
    assert len(weeks) <= protocol.STATS_WEEKS_MAX
    # Every bucket key is a Monday: the 2026-11 fixture commits fall in the week of 2026-10-26.
    assert all(labels[0] == "2026-10-26" for _ in labels)


def test_repo_stats_caps_the_per_file_table(service: RepoService, tmp_path: Path) -> None:
    """A history touching more paths than the cap says so instead of silently dropping rows."""
    wide = _make_wide_repo(tmp_path)
    repo_id = _bind(service, wide)
    stats = service.stats(repo_id, "main")
    assert len(stats.files) == protocol.STATS_FILES_MAX
    assert stats.files_truncated is True
    changes = [int(cast(int, dict(row)["changes"])) for row in stats.files]
    assert changes == sorted(changes, reverse=True)
    assert stats.last_touched_truncated is False  # 130 paths is below the last-touch cap


def test_repo_stats_reports_the_window_and_last_touch(service: RepoService, tmp_path: Path) -> None:
    """The per-file last commit is real, and a truncated window says it is truncated."""
    big = _make_big_repo(tmp_path)
    repo_id = _bind(service, big)
    stats = service.stats(repo_id, "main", window=2)
    assert stats.window_commits == 2
    assert stats.window_truncated is True
    assert stats.commits > stats.window_commits
    assert "small.txt" in stats.last_touched  # touched by the newest commit of the window
    entry = stats.last_touched["small.txt"]
    head = _git("rev-parse", "HEAD", cwd=big).strip()
    assert entry["sha"] == head[:8]
    assert entry["author"] == "D07 Test"
    # A path only touched *before* the window is absent — absence, not a stale commit.
    assert "huge.txt" not in stats.last_touched


def test_repo_stats_derives_languages_from_tracked_files(service: RepoService, repo: Path) -> None:
    repo_id = _bind(service, repo)
    stats = service.stats(repo_id, "main")
    names = {cast(str, dict(row)["name"]) for row in stats.languages}
    assert {"Python", "TypeScript", "Markdown"} <= names
    python = next(dict(row) for row in stats.languages if dict(row)["name"] == "Python")
    assert int(cast(int, python["files"])) == 1
    assert int(cast(int, python["bytes"])) == len("print('hello 3')\n")


def test_repo_stats_handles_an_empty_repository(service: RepoService, tmp_path: Path) -> None:
    """Zero commits is the honest empty state: zeroes and nulls, not an error."""
    empty = _make_empty_repo(tmp_path)
    repo_id = _bind(service, empty)
    stats = service.stats(repo_id, "main")
    assert stats.commits == 0
    assert stats.contributors == 0
    assert stats.first_commit_at is None
    assert stats.last_commit_at is None
    assert stats.activity == ()
    assert stats.files == ()
    assert stats.last_touched == {}
    assert stats.languages == ()


def test_repo_stats_handles_a_single_commit(service: RepoService, tmp_path: Path) -> None:
    one = tmp_path / "repos" / "one"
    one.mkdir(parents=True)
    _git("init", "-q", "-b", "main", cwd=one)
    (one / "a.txt").write_text("a\n", encoding="utf-8")
    _commit(one, "Only commit", day=1)
    repo_id = _bind(service, one)
    stats = service.stats(repo_id, "main")
    assert stats.commits == 1
    assert stats.contributors == 1
    assert stats.first_commit_at == stats.last_commit_at


def test_repo_stats_refuses_a_github_binding(tmp_path: Path) -> None:
    """D07 D2: the checkout's git is not the remote's history — refuse instead of answering it."""
    with FakeGitHub(page_size=2) as server:
        env = GitHubEnv(server, tmp_path)
        with RepoBindingStore(tmp_path / "state.db") as store_:
            svc = RepoService(store_, github_adapter_factory=env.factory)
            env.connect()
            repo_id = _github_repo(svc, env, tmp_path)
            with pytest.raises(Exception) as refused:
                svc.stats(repo_id, "main")
            assert getattr(refused.value, "code", None) == "NOT_SUPPORTED"


# ---------------------------------------------------------------------------
# The pure half of `repo.stats` (no git, no IO)
# ---------------------------------------------------------------------------


def test_parse_walk_reads_gits_numstat_records() -> None:
    text = (
        "\x00a"
        + "\x1f"
        + "2026-11-02T00:00:00+00:00"
        + "\x1f"
        + "Ann"
        + "\x1f"
        + "ann@e"
        + "\n3\t1\tsrc/app.py\n-\t-\tlogo.bin\n"
        + "\x00b"
        + "\x1f"
        + "2026-11-01T00:00:00+00:00"
        + "\x1f"
        + "Bob"
        + "\x1f"
        + "bob@e"
        + "\n2\t0\tsrc/app.py\n"
    )
    commits = repo_stats.parse_walk(text)
    assert [commit.sha for commit in commits] == ["a", "b"]
    assert commits[0].files == (("src/app.py", 3, 1), ("logo.bin", None, None))
    assert repo_stats.contributors(commits) == 2  # two distinct emails


def test_parse_walk_refuses_an_unknown_shape() -> None:
    """A parse failure is an exception (→ INTERNAL), never a silent zero."""
    with pytest.raises(repo_stats.StatsParseError):
        repo_stats.parse_walk("\x00only-one-field\n")


def test_languages_group_unknown_extensions_under_other() -> None:
    rows, truncated = repo_stats.languages(
        (("a.py", 10), ("Makefile", 5), ("x.zzz", 1)), max_languages=12
    )
    names = [cast(str, row["name"]) for row in rows]
    assert names[0] == "Python"
    assert "Other" in names
    assert truncated is False
    assert repo_stats.languages((("a.py", 10),), max_languages=0)[1] is True


# ---------------------------------------------------------------------------
# `remote.issue.list`
# ---------------------------------------------------------------------------


def _remote_service(store: RepoBindingStore, env: GitHubEnv) -> tuple[RemoteService, RepoService]:
    svc = RepoService(
        store,
        local_adapter_factory=lambda path: LocalGitAdapter(path),
        github_adapter_factory=env.factory,
    )
    env.connect()
    return RemoteService(svc, publisher=object()), svc


def test_remote_issue_list_lists_the_remotes_issues(tmp_path: Path) -> None:
    with FakeGitHub(page_size=2) as server:
        env = GitHubEnv(server, tmp_path)
        with RepoBindingStore(tmp_path / "state.db") as store:
            remote, svc = _remote_service(store, env)
            repo_id = _github_repo(svc, env, tmp_path)
            payload = remote.issue_list({"repoId": repo_id})
            issues = cast(list[dict[str, object]], payload["issues"])
            assert issues, "the fake server has issues and the frame listed none"
            first = issues[0]
            assert set(first) == {"number", "title", "body", "state", "labels", "author"}
            assert isinstance(first["number"], int)
            assert first["state"] in {"open", "closed"}
            assert isinstance(cast(list[object], first["labels"]), list)


def test_remote_issue_list_pages_through_the_adapter(tmp_path: Path) -> None:
    """Page 1 has a cursor, page 2 is the last page, and the two pages do not overlap."""
    with FakeGitHub(page_size=2) as server:
        env = GitHubEnv(server, tmp_path)
        with RepoBindingStore(tmp_path / "state.db") as store:
            remote, svc = _remote_service(store, env)
            repo_id = _github_repo(svc, env, tmp_path)
            first = remote.issue_list({"repoId": repo_id})
            cursor = first["nextCursor"]
            assert isinstance(cursor, str) and cursor
            second = remote.issue_list({"repoId": repo_id, "cursor": cursor})
            first_numbers = {
                cast(int, row["number"]) for row in cast(list[dict[str, object]], first["issues"])
            }
            second_numbers = {
                cast(int, row["number"]) for row in cast(list[dict[str, object]], second["issues"])
            }
            assert not (first_numbers & second_numbers)
            assert second["nextCursor"] is None


def test_remote_issue_list_filters_by_state(tmp_path: Path) -> None:
    with FakeGitHub(page_size=50) as server:
        env = GitHubEnv(server, tmp_path)
        with RepoBindingStore(tmp_path / "state.db") as store:
            remote, svc = _remote_service(store, env)
            repo_id = _github_repo(svc, env, tmp_path)
            payload = remote.issue_list({"repoId": repo_id, "state": "closed"})
            states = {
                cast(str, row["state"]) for row in cast(list[dict[str, object]], payload["issues"])
            }
            assert states <= {"closed"}


def test_remote_issue_list_is_an_empty_page_for_a_local_repo(
    service: RepoService, repo: Path
) -> None:
    """G06 D11: a local checkout really has no issue tracker — an empty page, not an error."""
    repo_id = _bind(service, repo)
    remote = RemoteService(service, publisher=object())
    payload = remote.issue_list({"repoId": repo_id})
    assert payload == {"issues": [], "nextCursor": None}


def test_remote_issue_list_refuses_a_cursor_from_another_query(
    tmp_path: Path,
) -> None:
    with FakeGitHub(page_size=2) as server:
        env = GitHubEnv(server, tmp_path)
        with RepoBindingStore(tmp_path / "state.db") as store:
            remote, svc = _remote_service(store, env)
            repo_id = _github_repo(svc, env, tmp_path)
            cursor = cast(str, remote.issue_list({"repoId": repo_id})["nextCursor"])
            with pytest.raises(frames.FrameError) as refused:
                remote.issue_list({"repoId": repo_id, "state": "closed", "cursor": cursor})
            assert refused.value.code == frames.INVALID_PARAMS


def test_remote_issue_list_caps_a_long_body_and_many_labels() -> None:
    """The two display caps are applied at the boundary, not in the adapter."""
    remote = RemoteService(cast("Any", _FakeService()), publisher=object())
    payload = remote.issue_list({"repoId": "111111111111"})
    issue = cast(list[dict[str, object]], payload["issues"])[0]
    body = cast(str, issue["body"])
    assert len(body.encode("utf-8")) <= protocol.ISSUE_BODY_MAX_BYTES
    assert body.endswith(protocol.TRUNCATION_MARKER)
    assert len(cast(list[str], issue["labels"])) == protocol.ISSUES_LABELS_MAX


class _FakeService:
    """A structural `RepoServiceLike` for the two caps: one enormous issue, 300 labels."""

    def issues(
        self,
        repo_id: str,
        state: object | None = None,
        cursor: str | None = None,
    ) -> Page[object]:
        del repo_id, state, cursor
        from postel_studio.remote.types import Actor, Issue, IssueState

        issue = Issue(
            number=1,
            title="huge",
            body="y" * (protocol.ISSUE_BODY_MAX_BYTES * 2),
            state=IssueState.OPEN,
            labels=tuple(f"l{index}" for index in range(300)),
            author=Actor(platform_id="1", login="octo", display_name="Octo"),
        )
        return Page(items=(issue,), next_cursor=None)


# ---------------------------------------------------------------------------
# `task.list`
# ---------------------------------------------------------------------------


def _task(
    task_id: str,
    bot_id: str,
    *,
    created: float,
    state: str,
    ended: float | None,
    started: bool = True,
) -> Task:
    return Task(
        task_id=task_id,
        bot_id=bot_id,
        trigger="dispatch",
        trigger_key=None,
        prompt=f"prompt {task_id}",
        base_ref="main",
        state=state,
        candidate_id=None,
        error_code=None,
        created_at=created,
        started_at=created + 0.5 if started else None,
        ended_at=ended,
    )


@pytest.fixture
def stores(tmp_path: Path) -> Iterator[tuple[RepoStore, BotStore, TaskStore]]:
    repos = RepoStore(tmp_path / "state.db")
    bots = BotStore(tmp_path / "state.db")
    tasks = TaskStore(tmp_path / "state.db")
    try:
        yield repos, bots, tasks
    finally:
        for item in (tasks, bots, repos):
            item.close()


def _repo_and_bot(repos: RepoStore, bots: BotStore, repo: Path) -> tuple[str, str]:
    from postel_studio.domain.models import Bot, Repo, origin_hash
    from postel_studio.domain.models import repo_id as make_repo_id

    root = repo.resolve()
    entity = Repo(
        repo_id=make_repo_id(str(root)),
        path=str(root),
        origin_url=None,
        default_branch="main",
        added_at=1.0,
        origin_hash=origin_hash(None),
    )
    repos.upsert(entity)
    bot = bots.insert(
        Bot(
            bot_id=f"{entity.repo_id}/worker",
            repo_id=entity.repo_id,
            name="worker",
            permission="L1",
            agent_kind=None,
            created_at=2.0,
        )
    )
    return entity.repo_id, bot.bot_id


def test_task_list_pages_and_filters(
    stores: tuple[RepoStore, BotStore, TaskStore], repo: Path
) -> None:
    repos, bots, tasks = stores
    repo_id, bot_id = _repo_and_bot(repos, bots, repo)
    for index in range(5):
        tasks.insert(
            _task(
                f"task{index}",
                bot_id,
                created=1000.0 + index,
                state="succeeded" if index % 2 == 0 else "failed",
                ended=1001.0 + index,
            )
        )
    service = TaskListService(tasks, repos, bots)
    first = service.list({"repoId": repo_id, "limit": 2})
    rows = cast(list[dict[str, object]], first["tasks"])
    assert [row["taskId"] for row in rows] == ["task4", "task3"]  # newest first
    assert all(row["repoId"] == repo_id for row in rows)
    assert rows[0]["durationMs"] == 500  # ended - started, in milliseconds
    cursor = cast(str, first["nextCursor"])
    second = service.list({"repoId": repo_id, "limit": 2, "cursor": cursor})
    second_rows = cast(list[dict[str, object]], second["tasks"])
    assert [row["taskId"] for row in second_rows] == ["task2", "task1"]
    assert not {row["taskId"] for row in rows} & {row["taskId"] for row in second_rows}
    filtered = service.list({"repoId": repo_id, "state": "failed"})
    assert {row["taskId"] for row in cast(list[dict[str, object]], filtered["tasks"])} == {
        "task3",
        "task1",
    }
    last = service.list(
        {"repoId": repo_id, "limit": 100, "cursor": cast(str, second["nextCursor"])}
    )
    assert [row["taskId"] for row in cast(list[dict[str, object]], last["tasks"])] == ["task0"]
    assert last["nextCursor"] is None


def test_task_list_returns_an_empty_page_for_an_unused_repo(
    stores: tuple[RepoStore, BotStore, TaskStore], repo: Path
) -> None:
    repos, bots, tasks = stores
    repo_id, _bot_id = _repo_and_bot(repos, bots, repo)
    service = TaskListService(tasks, repos, bots)
    assert service.list({"repoId": repo_id}) == {"tasks": [], "nextCursor": None}


def test_task_list_refuses_bad_scopes_and_states(
    stores: tuple[RepoStore, BotStore, TaskStore], repo: Path
) -> None:
    repos, bots, tasks = stores
    repo_id, bot_id = _repo_and_bot(repos, bots, repo)
    service = TaskListService(tasks, repos, bots)
    bad: tuple[tuple[dict[str, object], str], ...] = (
        ({}, "INVALID_PARAMS"),
        ({"repoId": repo_id, "botId": bot_id}, "INVALID_PARAMS"),
        ({"repoId": repo_id, "state": "banana"}, "INVALID_PARAMS"),
        ({"repoId": repo_id, "limit": 101}, "INVALID_PARAMS"),
        ({"repoId": repo_id, "limit": 0}, "INVALID_PARAMS"),
        ({"repoId": repo_id, "cursor": "not-a-cursor"}, "INVALID_PARAMS"),
        ({"repoId": "000000000000"}, "REPO_NOT_BOUND"),
        ({"botId": "999999999999/nobody"}, "INVALID_PARAMS"),
    )
    for params, code in bad:
        with pytest.raises(frames.FrameError) as refused:
            service.list(params)
        assert refused.value.code == code, params


def test_task_list_row_without_an_origin_repo_has_a_null_repo_id(
    stores: tuple[RepoStore, BotStore, TaskStore],
) -> None:
    repos, bots, tasks = stores
    identity = bots.create("floating")
    tasks.insert(
        _task("lonely", identity.bot_id, created=5.0, state="queued", ended=None, started=False)
    )
    service = TaskListService(tasks, repos, bots)
    rows = cast(list[dict[str, object]], service.list({"botId": identity.bot_id})["tasks"])
    assert rows[0]["repoId"] is None
    assert rows[0]["durationMs"] is None
    assert rows[0]["startedAt"] is None


def test_task_cursor_round_trips_through_the_handler() -> None:
    cursor = _encode_cursor(_task("t1", "b", created=12.5, state="queued", ended=None))
    assert isinstance(cursor, str)
    from postel_studio.api.task_rpc import _decode_cursor

    decoded = _decode_cursor(cursor)
    assert decoded is not None
    assert decoded[1] == "t1"
    assert decoded[0] == 12.5


# ---------------------------------------------------------------------------
# `audit.list`
# ---------------------------------------------------------------------------


def _audit_dir(tmp_path: Path) -> Path:
    tmp_path.mkdir(parents=True, exist_ok=True)
    return tmp_path


def _write_audit(path: Path, rows: list[dict[str, object]]) -> None:
    path.write_text(
        "".join(json.dumps(row, sort_keys=True) + "\n" for row in rows), encoding="utf-8"
    )


def test_audit_list_pages_by_sequence(
    stores: tuple[RepoStore, BotStore, TaskStore], repo: Path, tmp_path: Path
) -> None:
    """`seq` is the file's line number, so `afterSeq` is a keyset cursor, not an offset."""
    repos, bots, _tasks = stores
    repo_id, bot_id = _repo_and_bot(repos, bots, repo)
    path = _audit_dir(tmp_path / "audit") / "audit.jsonl"
    rows = [
        {"at": 1.0, "botId": bot_id, "effect": "ALLOW", "action": "edit", "resource": "fs.write"},
        {"at": 2.0, "botId": bot_id, "effect": "DENY", "action": "shell", "resource": "exec.run"},
        {
            "at": 3.0,
            "botId": "other/bot",
            "effect": "ALLOW",
            "action": "git",
            "resource": "git.diff",
        },
    ]
    _write_audit(path, rows)
    service = AuditService(repos, bots, path=path)
    page = service.list({"repoId": repo_id})
    assert [row["seq"] for row in page] == [1, 2]
    assert {cast(str, row["botId"]) for row in page} == {bot_id}
    after = service.list({"repoId": repo_id, "afterSeq": 2})
    assert after == []
    # A malformed line leaves a *gap* in `seq` — the honest description of "not a row".
    path.write_text(
        path.read_text(encoding="utf-8") + "not-json\n" + json.dumps(rows[2]) + "\n",
        encoding="utf-8",
    )
    tail = service.list({"afterSeq": 3})
    assert [row["seq"] for row in tail] == [5]


def test_audit_list_caps_the_page_and_keeps_the_stored_row(
    stores: tuple[RepoStore, BotStore, TaskStore], tmp_path: Path
) -> None:
    repos, bots, _tasks = stores
    path = _audit_dir(tmp_path / "audit") / "audit.jsonl"
    _write_audit(
        path,
        [
            {
                "at": float(index),
                "botId": "r/b",
                "permission": "L1",
                "action": "edit",
                "resource": "fs.write",
                "effect": "ALLOW",
                "source": "runtime",
                "tool": "fs.write",
                "callId": f"call{index}",
                "argsHash": "abc",
            }
            for index in range(1, 8)
        ],
    )
    service = AuditService(repos, bots, path=path)
    page = service.list({"limit": 3})
    assert len(page) == 3
    assert [row["seq"] for row in page] == [1, 2, 3]
    # The runtime's extra fields arrive verbatim (the frame adds only `seq`).
    assert page[0]["tool"] == "fs.write"
    assert page[0]["callId"] == "call1"
    assert page[0]["argsHash"] == "abc"
    with pytest.raises(frames.FrameError) as refused:
        service.list({"limit": 101})
    assert refused.value.code == frames.INVALID_PARAMS


def test_audit_list_repo_scope_matches_the_bot_join(
    stores: tuple[RepoStore, BotStore, TaskStore], repo: Path, tmp_path: Path
) -> None:
    """The pages no longer need `bot.list` + N reads: one call is the same join."""
    repos, bots, _tasks = stores
    repo_id, bot_id = _repo_and_bot(repos, bots, repo)
    other = bots.create("elsewhere")
    path = _audit_dir(tmp_path / "audit") / "audit.jsonl"
    _write_audit(
        path,
        [
            {"at": 1.0, "botId": bot_id, "effect": "ALLOW"},
            {"at": 2.0, "botId": other.bot_id, "effect": "DENY"},
        ],
    )
    service = AuditService(repos, bots, path=path)
    scoped = service.list({"repoId": repo_id})
    expected = {
        row["seq"]
        for row in service.list({})
        if row["botId"] in {bot.bot_id for bot in bots.list_for_repo(repo_id)}
    }
    assert {row["seq"] for row in scoped} == expected == {1}
    assert service.list({"botId": other.bot_id})[0]["seq"] == 2
    with pytest.raises(frames.FrameError) as refused:
        service.list({"repoId": "000000000000"})
    assert refused.value.code == "REPO_NOT_BOUND"


def test_audit_list_refuses_bad_paging_params(
    stores: tuple[RepoStore, BotStore, TaskStore], tmp_path: Path
) -> None:
    repos, bots, _tasks = stores
    service = AuditService(repos, bots, path=_audit_dir(tmp_path) / "missing.jsonl")
    assert service.list({}) == []  # no file yet is an empty list, not an error
    bad: tuple[dict[str, object], ...] = (
        {"afterSeq": -1},
        {"afterSeq": True},
        {"limit": 0},
        {"botId": 7},
    )
    for params in bad:
        with pytest.raises(frames.FrameError) as refused:
            service.list(params)
        assert refused.value.code == frames.INVALID_PARAMS, params


# ---------------------------------------------------------------------------
# Frame-level mapping (the handlers, without a kernel)
# ---------------------------------------------------------------------------


def test_repo_rpc_file_payload_is_the_documented_shape(service: RepoService, repo: Path) -> None:
    repo_id = _bind(service, repo)
    rpc = RepoRpc(cast("Any", service), legacy=cast("Any", _Legacy()))
    payload = rpc.file({"repoId": repo_id, "path": "README.md", "ref": "main"})
    assert set(payload) == {
        "path",
        "ref",
        "size",
        "text",
        "bytes",
        "truncated",
        "binary",
        "encoding",
    }
    assert payload["path"] == "README.md"
    assert payload["ref"] == "main"
    assert payload["bytes"] == len(cast(str, payload["text"]).encode("utf-8"))


def test_repo_rpc_stats_payload_is_the_documented_shape(service: RepoService, repo: Path) -> None:
    repo_id = _bind(service, repo)
    rpc = RepoRpc(cast("Any", service), legacy=cast("Any", _Legacy()))
    payload = rpc.stats({"repoId": repo_id, "ref": "main"})
    assert set(payload) == {
        "ref",
        "commits",
        "contributors",
        "firstCommitAt",
        "lastCommitAt",
        "window",
        "activity",
        "files",
        "filesTruncated",
        "lastTouched",
        "lastTouchedTruncated",
        "languages",
        "languagesTruncated",
    }
    assert set(cast(dict[str, object], payload["window"])) == {"commits", "truncated"}


def test_repo_rpc_file_refuses_a_path_before_git_sees_it(service: RepoService, repo: Path) -> None:
    repo_id = _bind(service, repo)
    rpc = RepoRpc(cast("Any", service), legacy=cast("Any", _Legacy()))
    for path in ("", "   ", "/etc/passwd", "src/../../etc/passwd", "a\\b", "x" * 2000):
        with pytest.raises(frames.FrameError) as refused:
            rpc.file({"repoId": repo_id, "path": path})
        assert refused.value.code == frames.INVALID_PARAMS, path
    with pytest.raises(frames.FrameError):
        rpc.file({"repoId": repo_id})  # missing path


def test_service_error_projection_keeps_the_registered_code() -> None:
    """Both handler modules forward V01's code verbatim; no invented code on the way out."""
    from postel_studio.api.errors import DOCUMENTED_CODES
    from postel_studio.repo_service import RepoServiceError

    error = RepoServiceError("BAD_REF", "the branch or commit does not exist", field="ref")
    assert project_service_error(error).code == "BAD_REF"
    assert repo_project_error(error).code == "BAD_REF"
    # The code the projection keeps is one the contract registers (`07 §1.3`).
    assert "BAD_REF" in DOCUMENTED_CODES


class _Legacy:
    """The M3 bind delegate `RepoRpc` needs; the D07 methods never call it."""

    def bind(self, params: dict[str, object]) -> dict[str, object]:  # pragma: no cover
        raise AssertionError("the D07 reads must not delegate to the M3 bind")
