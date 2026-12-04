"""V01 · the repo bind/list/code-read service, against **real** repositories and a **real** HTTP
GitHub double.

No mocks of the thing under test (CONTRIBUTING "真实行为优先"):

- every local repository is created by running the real ``git`` executable and the expected tree /
  refs / file text are re-derived from the ``git`` CLI (ground truth), not from our own adapter;
- every GitHub read goes over a real loopback socket to ``tests/fixtures/fake_github.py``;
- the state DB is a real SQLite file in ``tmp_path``; "persisted" means a row read back with SQL.

The test names in the V01 spec (§5 acceptance map, §4 boundary matrix) are the anchors: the
reverse-check injections in ``tests/test_reverse_checks.py`` point at two of them by name.
"""

from __future__ import annotations

import ast
import dataclasses
import re
import shutil
import socket
import sqlite3
import subprocess
from collections.abc import Callable, Iterator
from dataclasses import dataclass
from pathlib import Path
from typing import cast

import pytest

from postel_studio import repo_service as repo_service_mod
from postel_studio.api.errors import DOCUMENTED_CODES
from postel_studio.domain.models import Repo
from postel_studio.domain.repos import (
    DEFAULT_PROTECTED_PATHS,
    BindOutcome,
    BoundRepo,
    RemoteKind,
    RepoBinding,
    ReviewPolicy,
    UnbindOutcome,
)
from postel_studio.remote import (
    CreatePullRequestInput,
    LocalGitAdapter,
    MarkerEnvelope,
    Page,
    RefKind,
    RemoteErrorKind,
    ReviewEvent,
    TreeEntryType,
)
from postel_studio.remote.github.account import AccountStore
from postel_studio.remote.github.oauth import OAuthEndpoints
from postel_studio.remote.github.service import GitHubService
from postel_studio.remote.github.transport import UrllibTransport
from postel_studio.repo_service import (
    ADAPTER_UNAVAILABLE,
    BAD_CWD,
    BAD_REF,
    INVALID_PARAMS,
    NOT_A_REPO,
    NOT_SUPPORTED,
    PERMISSION_DENIED,
    REPO_NOT_BOUND,
    WORKTREE_CONFLICT,
    GitHubAdapterFactory,
    RepoService,
    RepoServiceError,
)
from postel_studio.security.vault import Vault
from postel_studio.storage.repo_bindings import RepoBindingStore

from .fixtures.fake_github import (
    APP_TEXT,
    GUIDE_TEXT,
    README_TEXT,
    TEST_TOKEN,
    FakeGitHub,
)
from .fixtures.loopback import Response

HEX12 = re.compile(r"^[0-9a-f]{12}$")

#: The fixture commits' messages, newest first as ``git log`` reports them.
_COMMIT_MESSAGES = ("Update app 3", "Update app 2", "Update app 1", "Initial commit")


def _git(*args: str, cwd: Path, check: bool = True) -> str:
    """The real ``git`` executable (test scaffolding; the code under test spawns its own)."""
    result = subprocess.run(
        ["git", "-c", "user.email=test@example.invalid", "-c", "user.name=test", *args],
        cwd=cwd,
        capture_output=True,
        text=True,
        check=False,
    )
    if check:
        assert result.returncode == 0, f"git {args} failed: {result.stderr}"
    return result.stdout


def _commit(cwd: Path, message: str, *, day: int) -> None:
    """One commit with a deterministic author/committer date (stable ``git log`` order)."""
    env = {
        "GIT_AUTHOR_DATE": f"2026-11-0{day}T00:00:00+0000",
        "GIT_COMMITTER_DATE": f"2026-11-0{day}T00:00:00+0000",
    }
    subprocess.run(
        ["git", "-c", "user.email=test@example.invalid", "-c", "user.name=test", "add", "-A"],
        cwd=cwd,
        check=True,
        capture_output=True,
        env=_git_env(),
    )
    result = subprocess.run(
        [
            "git",
            "-c",
            "user.email=test@example.invalid",
            "-c",
            "user.name=test",
            "commit",
            "-qm",
            message,
        ],
        cwd=cwd,
        check=False,
        capture_output=True,
        text=True,
        env={**_git_env(), **env},
    )
    assert result.returncode == 0, result.stderr


def _git_env() -> dict[str, str]:
    return {
        "GIT_CONFIG_NOSYSTEM": "1",
        "GIT_TERMINAL_PROMPT": "0",
        "PATH": "/usr/local/bin:/usr/bin:/bin",
    }


def _make_repo(
    tmp_path: Path,
    name: str = "proj",
    *,
    commits: int = 4,
    readme: bool = True,
    origin: str | None = None,
) -> Path:
    """A real git repository: branches, a tag, a nested tree and deterministic commits."""
    repo = tmp_path / "repos" / name
    repo.mkdir(parents=True)
    (repo / "src").mkdir()
    (repo / "docs").mkdir()
    if readme:
        (repo / "README.md").write_text("# proj\n\nA V01 fixture.\n", encoding="utf-8")
    (repo / "src" / "app.py").write_text("print('hello')\n", encoding="utf-8")
    (repo / "docs" / "guide.md").write_text("# guide\n", encoding="utf-8")
    _git("init", "-q", "-b", "main", cwd=repo)
    _commit(repo, "Initial commit", day=1)
    for index in range(2, commits + 1):
        (repo / "src" / "app.py").write_text(f"print('hello {index}')\n", encoding="utf-8")
        _commit(repo, f"Update app {index - 1}", day=index)
    _git("tag", "v1.0.0", cwd=repo)
    _git("branch", "feature/read", cwd=repo)
    if origin is not None:
        _git("remote", "add", "origin", origin, cwd=repo)
    return repo


def _make_empty_repo(tmp_path: Path, name: str = "empty") -> Path:
    repo = tmp_path / "repos" / name
    repo.mkdir(parents=True)
    _git("init", "-q", "-b", "main", cwd=repo)
    return repo


def _cli_tree(repo: Path, ref: str) -> dict[str, TreeEntryType]:
    """``git ls-tree -r -t`` as ``{path: type}`` — the ground truth for the adapter's tree."""
    out = _git("ls-tree", "-r", "-t", "--full-tree", ref, cwd=repo)
    entries: dict[str, TreeEntryType] = {}
    for record in out.splitlines():
        meta, _, path = record.partition("\t")
        kind = meta.split()[1]
        entries[path] = TreeEntryType.TREE if kind == "tree" else TreeEntryType.BLOB
    return entries


def _row(store: RepoBindingStore, repo_id: str) -> sqlite3.Row | None:
    with sqlite3.connect(store.path) as conn:
        conn.row_factory = sqlite3.Row
        row = conn.execute(
            "SELECT remote_kind, remote_owner, remote_name, remote_id, default_remote_branch,"
            " review_policy, protected_paths_json, updated_at FROM repos WHERE repo_id = ?",
            (repo_id,),
        ).fetchone()
    return cast("sqlite3.Row | None", row)


def _repo_count(store: RepoBindingStore) -> int:
    with sqlite3.connect(store.path) as conn:
        row = conn.execute("SELECT COUNT(*) FROM repos").fetchone()
    assert row is not None
    return int(row[0])


def _error_code(outcome: Callable[[], object]) -> str:
    with pytest.raises(RepoServiceError) as caught:
        outcome()
    return caught.value.code


# ---------------------------------------------------------------------------
# fixtures
# ---------------------------------------------------------------------------


@pytest.fixture
def store(tmp_path: Path) -> Iterator[RepoBindingStore]:
    """A real SQLite state DB in ``tmp_path`` (never the user's state root)."""
    ticks = iter(range(1000, 2000))

    def clock() -> float:
        return float(next(ticks))

    with RepoBindingStore(tmp_path / "state.db", clock=clock) as opened:
        yield opened


@pytest.fixture
def service(store: RepoBindingStore) -> RepoService:
    """Local reads with ``page_size=2`` so the cursor path is exercised by default."""
    return RepoService(
        store,
        local_adapter_factory=lambda path: LocalGitAdapter(path, page_size=2),
    )


@pytest.fixture
def github() -> Iterator[FakeGitHub]:
    with FakeGitHub(page_size=2) as server:
        yield server


@dataclass
class GitHubEnv:
    """The G02 service wired to the loopback fake, sharing one vault + account store."""

    server: FakeGitHub
    api_base: str
    vault: Vault
    accounts: AccountStore

    def factory(self, owner: str, name: str) -> GitHubService:
        return self.service(owner, name)

    def service(
        self,
        owner: str = "octo",
        name: str = "demo",
        *,
        api_base: str | None = None,
    ) -> GitHubService:
        return GitHubService(
            owner,
            name,
            vault=self.vault,
            account_store=self.accounts,
            transport=UrllibTransport(timeout=5.0),
            endpoints=OAuthEndpoints(api_base=api_base or self.api_base),
            page_size=2,
            sleep=lambda _seconds: None,
        )

    def connect(self) -> None:
        self.service().connect_with_pat(TEST_TOKEN)


@pytest.fixture
def github_env(github: FakeGitHub, tmp_path: Path) -> GitHubEnv:
    return GitHubEnv(
        server=github,
        api_base=github.api_base,
        vault=Vault(tmp_path / "vault", keyring_enabled=False, machine_id="v01-test"),
        accounts=AccountStore(tmp_path / "github"),
    )


def _github_service(
    store: RepoBindingStore,
    env: GitHubEnv,
    *,
    factory: GitHubAdapterFactory | None = None,
) -> RepoService:
    return RepoService(
        store,
        local_adapter_factory=lambda path: LocalGitAdapter(path, page_size=2),
        github_adapter_factory=factory or env.factory,
    )


def _github_checkout(tmp_path: Path, *, name: str = "proj") -> Path:
    """A local checkout whose ``origin`` is GitHub and whose files differ from the fake API data.

    The difference is what proves the GitHub reads come from the adapter, not the checkout.
    """
    repo = _make_repo(tmp_path, name=name, origin="https://github.com/octo/demo.git")
    (repo / "src" / "app.py").write_text("print('local checkout')\n", encoding="utf-8")
    (repo / "local-only.txt").write_text("not on the remote\n", encoding="utf-8")
    _git("add", "-A", cwd=repo)
    _commit(repo, "local only", day=9)
    return repo


def _insert_worktree(store: RepoBindingStore, repo_id: str) -> None:
    """Simulate V02's state so unbind's refusal is tested against real rows, not a mock."""
    conn = sqlite3.connect(store.path)
    try:
        conn.execute("PRAGMA foreign_keys = ON")
        with conn:
            conn.execute(
                "INSERT INTO bots (bot_id, name, created_at) VALUES (?, ?, ?)",
                ("bot_v01", "builder", 1.0),
            )
            conn.execute(
                "INSERT INTO worktrees (worktree_id, repo_id, bot_id, path, state,"
                " created_at, updated_at) VALUES (?, ?, ?, ?, ?, ?, ?)",
                ("wt_v01", repo_id, "bot_v01", "/tmp/v01-worktree", "ready", 1.0, 1.0),
            )
    finally:
        conn.close()


def _dead_api_base() -> str:
    """An API base on a closed loopback port: a real connection refusal, not a mocked error."""
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as probe:
        probe.bind(("127.0.0.1", 0))
        port = int(probe.getsockname()[1])
    return f"http://127.0.0.1:{port}/api"


# ---------------------------------------------------------------------------
# A1/A7 · bind + list, the persisted v9 columns
# ---------------------------------------------------------------------------


def test_bind_local_persists_the_v9_columns_and_returns_typed_outcome(
    service: RepoService, store: RepoBindingStore, tmp_path: Path
) -> None:
    repo = _make_repo(tmp_path)
    outcome = service.bind(repo)
    assert isinstance(outcome, BindOutcome)
    assert outcome.reused is False
    bound = outcome.repo
    assert isinstance(bound, BoundRepo)
    assert HEX12.match(bound.repo_id) is not None
    assert bound.path == str(repo.resolve())
    assert bound.name == "proj"
    assert bound.binding == RepoBinding(remote_kind=RemoteKind.LOCAL)
    assert bound.origin_url is None
    assert bound.default_branch == "main"
    assert bound.default_ref == "main"
    assert bound.review_policy is ReviewPolicy.AUTO
    assert bound.protected_paths == DEFAULT_PROTECTED_PATHS
    assert bound.protected_paths_json == "[]"
    assert bound.updated_at is not None
    row = _row(store, bound.repo_id)
    assert row is not None
    assert row["remote_kind"] == "local"
    assert row["remote_owner"] is None
    assert row["remote_name"] is None
    assert row["remote_id"] is None
    assert row["default_remote_branch"] is None
    assert row["review_policy"] == "auto"
    assert row["protected_paths_json"] == "[]"


def test_bind_subdirectory_stores_the_repository_root(service: RepoService, tmp_path: Path) -> None:
    """S3 D2: users paste ``proj/src``; the binding is ``proj``."""
    repo = _make_repo(tmp_path)
    bound = service.bind(repo / "src").repo
    assert bound.path == str(repo.resolve())
    assert bound.name == "proj"


def test_bind_bare_repository(tmp_path: Path) -> None:
    """G06 D15: a bare repository is a legitimate binding."""
    source = _make_repo(tmp_path, "source")
    bare = tmp_path / "repos" / "bare.git"
    _git("clone", "-q", "--bare", str(source), str(bare), cwd=tmp_path)
    with RepoBindingStore(tmp_path / "state.db") as store:
        service = RepoService(store, local_adapter_factory=lambda path: LocalGitAdapter(path))
        bound = service.bind(bare).repo
        assert bound.path == str(bare.resolve())
        assert bound.default_branch == "main"
        assert "main" in {ref.name for ref in service.branches(bound.repo_id)}


def test_list_returns_bound_rows_in_stable_order(service: RepoService, tmp_path: Path) -> None:
    first = _make_repo(tmp_path, "alpha")
    second = _make_repo(tmp_path, "beta")
    one = service.bind(first).repo
    two = service.bind(second).repo
    listed = service.list()
    assert [item.repo_id for item in listed] == [one.repo_id, two.repo_id]
    assert [item.name for item in listed] == ["alpha", "beta"]
    assert all(isinstance(item, BoundRepo) for item in listed)


def test_get_unbound_repo_is_repo_not_bound(service: RepoService) -> None:
    with pytest.raises(RepoServiceError) as caught:
        service.get("0123456789ab")
    assert caught.value.code == REPO_NOT_BOUND
    assert caught.value.field == "repoId"
    assert _error_code(lambda: service.get("")) == INVALID_PARAMS


# ---------------------------------------------------------------------------
# B1/B2/B8/B22 · bind refuses without persisting
# ---------------------------------------------------------------------------


def test_bind_non_repo_path_is_not_a_repo_and_persists_nothing(
    service: RepoService, store: RepoBindingStore, tmp_path: Path
) -> None:
    plain = tmp_path / "not-a-repo"
    plain.mkdir()
    assert _error_code(lambda: service.bind(plain)) == NOT_A_REPO
    a_file = tmp_path / "file.txt"
    a_file.write_text("x\n", encoding="utf-8")
    assert _error_code(lambda: service.bind(a_file)) == NOT_A_REPO
    assert _error_code(lambda: service.bind(tmp_path / "does-not-exist")) == NOT_A_REPO
    assert _repo_count(store) == 0


def test_bind_relative_path_is_bad_cwd(service: RepoService, store: RepoBindingStore) -> None:
    assert _error_code(lambda: service.bind("relative/path")) == BAD_CWD
    assert _error_code(lambda: service.bind("~/proj")) == BAD_CWD
    assert _repo_count(store) == 0


def test_bind_github_requires_a_github_origin(
    service: RepoService, store: RepoBindingStore, tmp_path: Path
) -> None:
    no_origin = _make_repo(tmp_path, "no-origin")
    gitlab = _make_repo(tmp_path, "gitlab", origin="https://gitlab.com/octo/demo.git")
    assert (
        _error_code(lambda: service.bind(no_origin, remote_kind=RemoteKind.GITHUB)) == NOT_SUPPORTED
    )
    assert _error_code(lambda: service.bind(gitlab, remote_kind=RemoteKind.GITHUB)) == NOT_SUPPORTED
    assert _repo_count(store) == 0


def test_unknown_remote_kind_is_invalid_params(
    service: RepoService, store: RepoBindingStore, tmp_path: Path
) -> None:
    repo = _make_repo(tmp_path)
    assert _error_code(lambda: service.bind(repo, remote_kind="gitee")) == INVALID_PARAMS
    assert _error_code(lambda: service.bind(repo, review_policy="sometimes")) == INVALID_PARAMS
    assert _repo_count(store) == 0


# ---------------------------------------------------------------------------
# B12/B13 · idempotent bind, preservation, kind switch
# ---------------------------------------------------------------------------


def test_bind_twice_is_idempotent_and_preserves_policy(
    service: RepoService, store: RepoBindingStore, tmp_path: Path
) -> None:
    repo = _make_repo(tmp_path)
    first = service.bind(repo, review_policy=ReviewPolicy.MANUAL)
    assert first.reused is False
    second = service.bind(repo)
    assert second.reused is True
    assert second.repo.repo_id == first.repo.repo_id
    assert second.repo.path == first.repo.path
    assert second.repo.review_policy is ReviewPolicy.MANUAL
    assert second.repo.binding.remote_kind is RemoteKind.LOCAL
    assert service.list()[0].review_policy is ReviewPolicy.MANUAL
    assert _repo_count(store) == 1
    row = _row(store, first.repo.repo_id)
    assert row is not None
    assert row["review_policy"] == "manual"


def test_rebind_with_the_other_kind_switches_the_adapter(
    store: RepoBindingStore,
    github_env: GitHubEnv,
    tmp_path: Path,
) -> None:
    github_env.connect()
    repo = _github_checkout(tmp_path)
    service = _github_service(store, github_env)
    local = service.bind(repo).repo
    assert local.binding.remote_kind is RemoteKind.LOCAL
    local_readme = service.readme(local.repo_id)
    assert local_readme is not None
    assert local_readme.text.startswith("# proj")  # the checkout's README

    switched = service.bind(repo, remote_kind=RemoteKind.GITHUB)
    assert switched.reused is True
    assert switched.repo.repo_id == local.repo_id
    assert switched.repo.binding.remote_kind is RemoteKind.GITHUB
    assert switched.repo.binding.remote_owner == "octo"
    assert switched.repo.binding.remote_name == "demo"
    remote_readme = service.readme(local.repo_id)
    assert remote_readme is not None
    assert remote_readme.text == README_TEXT  # now the remote's README
    assert _repo_count(store) == 1


# ---------------------------------------------------------------------------
# B15/B16/B14 · unbind
# ---------------------------------------------------------------------------


def test_unbind_removes_only_the_row_and_keeps_user_files(
    service: RepoService, store: RepoBindingStore, tmp_path: Path
) -> None:
    repo = _make_repo(tmp_path)
    bound = service.bind(repo).repo
    before = {path.relative_to(repo) for path in repo.rglob("*") if ".git" not in path.parts}
    outcome = service.unbind(bound.repo_id)
    assert isinstance(outcome, UnbindOutcome)
    assert outcome.removed is True
    assert outcome.blocked_by == ()
    assert (repo / ".git").is_dir()
    assert (repo / "README.md").is_file()
    after = {path.relative_to(repo) for path in repo.rglob("*") if ".git" not in path.parts}
    assert after == before
    assert service.list() == []
    # Idempotent delete: the second call reports removed=False instead of failing.
    assert service.unbind(bound.repo_id) == UnbindOutcome(removed=False)
    # And the same path can be bound again.
    assert service.bind(repo).reused is False
    assert _repo_count(store) == 1


def test_unbind_is_refused_by_any_no_action_fk_not_just_worktrees(
    service: RepoService, store: RepoBindingStore, tmp_path: Path
) -> None:
    """The blocker list is discovered from the schema (threads too), not hard-coded tables."""
    repo = _make_repo(tmp_path)
    bound = service.bind(repo).repo
    conn = sqlite3.connect(store.path)
    try:
        conn.execute("PRAGMA foreign_keys = ON")
        with conn:
            conn.execute(
                "INSERT INTO threads (thread_id, kind, repo_id, created_at, updated_at)"
                " VALUES (?, 'repo', ?, 1.0, 1.0)",
                ("thread_v01", bound.repo_id),
            )
    finally:
        conn.close()
    with pytest.raises(RepoServiceError) as caught:
        service.unbind(bound.repo_id)
    assert caught.value.code == WORKTREE_CONFLICT
    assert "threads" in caught.value.message
    assert _row(store, bound.repo_id) is not None


def test_unbind_keeps_bots_that_only_hint_at_the_repo(
    service: RepoService, store: RepoBindingStore, tmp_path: Path
) -> None:
    """`bots.origin_repo_id` is ``ON DELETE SET NULL``: it must not block, and must survive."""
    repo = _make_repo(tmp_path)
    bound = service.bind(repo).repo
    conn = sqlite3.connect(store.path)
    try:
        conn.execute("PRAGMA foreign_keys = ON")
        with conn:
            conn.execute(
                "INSERT INTO bots (bot_id, name, origin_repo_id, created_at) VALUES (?, ?, ?, ?)",
                ("bot_legacy", "legacy-bot", bound.repo_id, 1.0),
            )
    finally:
        conn.close()
    assert service.unbind(bound.repo_id).removed is True
    with sqlite3.connect(store.path) as raw:
        row = raw.execute("SELECT origin_repo_id FROM bots WHERE bot_id = 'bot_legacy'").fetchone()
    assert row == (None,)


def test_unbind_missing_id_is_removed_false(service: RepoService) -> None:
    """07 §2.2's ``{removed:bool}`` shape: deleting a binding that is not there is not an error."""
    assert service.unbind("0123456789ab") == UnbindOutcome(removed=False)


def test_unbind_with_worktrees_present_is_refused(
    service: RepoService, store: RepoBindingStore, tmp_path: Path
) -> None:
    repo = _make_repo(tmp_path)
    bound = service.bind(repo).repo
    _insert_worktree(store, bound.repo_id)
    with pytest.raises(RepoServiceError) as caught:
        service.unbind(bound.repo_id)
    assert caught.value.code == WORKTREE_CONFLICT
    assert caught.value.field == "repoId"
    assert "worktrees" in caught.value.message
    # Nothing was deleted: parent row, child row and user files are all still there.
    assert _row(store, bound.repo_id) is not None
    with sqlite3.connect(store.path) as conn:
        assert conn.execute("SELECT COUNT(*) FROM worktrees").fetchone()[0] == 1
    assert (repo / "README.md").is_file()


# ---------------------------------------------------------------------------
# A4/A5/A6 · local reads match the real repository
# ---------------------------------------------------------------------------


def test_local_reads_match_the_real_repository(service: RepoService, tmp_path: Path) -> None:
    repo = _make_repo(tmp_path)
    bound = service.bind(repo).repo

    refs = service.branches(bound.repo_id)
    by_name = {ref.name: ref for ref in refs}
    assert by_name["main"].kind is RefKind.BRANCH
    assert by_name["feature/read"].kind is RefKind.BRANCH
    assert by_name["v1.0.0"].kind is RefKind.TAG
    assert by_name["main"].sha == _git("rev-parse", "main", cwd=repo).strip()

    tree = service.tree(bound.repo_id)
    assert {entry.path: entry.type for entry in tree} == _cli_tree(repo, "main")
    assert all(entry.size is None for entry in tree if entry.type is TreeEntryType.TREE)

    readme = service.readme(bound.repo_id)
    assert readme is not None
    assert readme.path == "README.md"
    assert readme.text == (repo / "README.md").read_text(encoding="utf-8")

    content = service.file(bound.repo_id, "src/app.py")
    assert content.path == "src/app.py"
    assert content.text == (repo / "src" / "app.py").read_text(encoding="utf-8")


def test_local_repo_without_readme_is_an_empty_state(service: RepoService, tmp_path: Path) -> None:
    repo = _make_repo(tmp_path, "no-readme", readme=False)
    bound = service.bind(repo).repo
    assert service.readme(bound.repo_id) is None


def test_commits_paginate_through_the_prp_cursor(service: RepoService, tmp_path: Path) -> None:
    repo = _make_repo(tmp_path)
    bound = service.bind(repo).repo
    first = service.commits(bound.repo_id)
    assert len(first.items) == 2
    assert first.next_cursor is not None
    second = service.commits(bound.repo_id, cursor=first.next_cursor)
    assert len(second.items) == 2
    assert second.next_cursor is None
    collected = [commit.message for commit in (*first.items, *second.items)]
    assert tuple(collected) == _COMMIT_MESSAGES
    assert first.items[0].sha == _git("rev-parse", "HEAD", cwd=repo).strip()
    assert (
        _error_code(lambda: service.commits(bound.repo_id, cursor="not-a-cursor")) == INVALID_PARAMS
    )


def test_missing_file_at_a_valid_ref_is_invalid_params(
    service: RepoService, tmp_path: Path
) -> None:
    repo = _make_repo(tmp_path)
    bound = service.bind(repo).repo
    assert _error_code(lambda: service.file(bound.repo_id, "docs/missing.md")) == INVALID_PARAMS


def test_local_pull_requests_and_issues_are_empty_and_writes_forbidden(
    service: RepoService, tmp_path: Path
) -> None:
    """G06 D11: a local repository has no PR/issue data and declares no write capability."""
    repo = _make_repo(tmp_path)
    bound = service.bind(repo).repo
    assert service.pull_requests(bound.repo_id) == Page.empty()
    assert service.issues(bound.repo_id) == Page.empty()
    assert (
        _error_code(lambda: service.pull_requests(bound.repo_id, cursor="junk")) == INVALID_PARAMS
    )
    marker = MarkerEnvelope(marker="<postel-b-01J8Z3K4M5N6P7Q8R9S0T1V2W3>")
    forbidden_calls: tuple[Callable[[], object], ...] = (
        lambda: service.post_comment(bound.repo_id, 1, "hi", marker),
        lambda: service.create_pull_request(
            bound.repo_id, CreatePullRequestInput(head="f", base="main", title="t", body="b")
        ),
        lambda: service.submit_review(bound.repo_id, 1, ReviewEvent.COMMENT, "lgtm"),
    )
    for outcome in forbidden_calls:
        with pytest.raises(RepoServiceError) as caught:
            outcome()
        assert caught.value.code == PERMISSION_DENIED
        assert caught.value.kind is RemoteErrorKind.FORBIDDEN
    assert _git("status", "--porcelain", cwd=repo).strip() == ""  # no write reached the checkout


# ---------------------------------------------------------------------------
# B5/B6/B7 · empty repository, missing default branch, deleted checkout
# ---------------------------------------------------------------------------


def test_empty_repository_reads_are_empty_states(service: RepoService, tmp_path: Path) -> None:
    repo = _make_empty_repo(tmp_path)
    bound = service.bind(repo).repo
    assert service.branches(bound.repo_id) == ()
    assert service.tree(bound.repo_id) == ()
    assert service.readme(bound.repo_id) is None
    assert service.commits(bound.repo_id) == Page.empty()
    assert _error_code(lambda: service.file(bound.repo_id, "README.md")) == BAD_REF


def test_missing_default_branch_read_is_bad_ref(
    service: RepoService, store: RepoBindingStore, tmp_path: Path
) -> None:
    repo = _make_repo(tmp_path)
    bound = service.bind(repo).repo
    _git("branch", "-m", "main", "trunk", cwd=repo)  # HEAD follows; the stored default is stale
    assert _error_code(lambda: service.tree(bound.repo_id)) == BAD_REF
    assert _error_code(lambda: service.readme(bound.repo_id)) == BAD_REF
    assert _error_code(lambda: service.tree(bound.repo_id, ref="main")) == BAD_REF
    assert "trunk" in {ref.name for ref in service.branches(bound.repo_id)}
    assert _row(store, bound.repo_id) is not None  # the row is not damaged by the failed read


def test_deleted_local_repo_reads_are_repo_not_bound(service: RepoService, tmp_path: Path) -> None:
    repo = _make_repo(tmp_path)
    bound = service.bind(repo).repo
    shutil.rmtree(repo)
    for outcome in (
        lambda: service.branches(bound.repo_id),
        lambda: service.tree(bound.repo_id),
        lambda: service.readme(bound.repo_id),
        lambda: service.commits(bound.repo_id),
        lambda: service.pull_requests(bound.repo_id),
    ):
        assert _error_code(outcome) == REPO_NOT_BOUND


# ---------------------------------------------------------------------------
# B21 · protected-path default rule
# ---------------------------------------------------------------------------


def test_empty_or_corrupt_protected_paths_resolve_to_the_defaults(
    service: RepoService, store: RepoBindingStore, tmp_path: Path
) -> None:
    repo = _make_repo(tmp_path)
    bound = service.bind(repo).repo
    assert bound.protected_paths == DEFAULT_PROTECTED_PATHS

    def write(value: str) -> None:
        with sqlite3.connect(store.path) as conn:
            conn.execute(
                "UPDATE repos SET protected_paths_json = ? WHERE repo_id = ?",
                (value, bound.repo_id),
            )

    write('["custom/**", "release/**"]')
    custom = service.get(bound.repo_id)
    assert custom.protected_paths == ("custom/**", "release/**")
    assert custom.protected_paths_json == '["custom/**", "release/**"]'
    write("not json at all")
    assert service.get(bound.repo_id).protected_paths == DEFAULT_PROTECTED_PATHS
    write("[]")
    assert service.get(bound.repo_id).protected_paths == DEFAULT_PROTECTED_PATHS
    write('{"not": "a list"}')
    assert service.get(bound.repo_id).protected_paths == DEFAULT_PROTECTED_PATHS


# ---------------------------------------------------------------------------
# A2/A3 · GitHub end to end through the loopback fake
# ---------------------------------------------------------------------------


def test_bind_github_persists_remote_identity_from_the_adapter(
    store: RepoBindingStore, github_env: GitHubEnv, tmp_path: Path
) -> None:
    github_env.connect()
    repo = _github_checkout(tmp_path)
    service = _github_service(store, github_env)
    bound = service.bind(repo, remote_kind=RemoteKind.GITHUB).repo

    assert bound.binding == RepoBinding(
        remote_kind=RemoteKind.GITHUB,
        remote_owner="octo",
        remote_name="demo",
        remote_id="octo/demo",
        default_remote_branch="main",
    )
    assert bound.origin_url == "https://github.com/octo/demo.git"
    assert bound.default_branch == "main"  # the local checkout's HEAD
    assert bound.default_ref == "main"  # reads use the remote default (D4)
    assert bound.review_policy is ReviewPolicy.AUTO
    row = _row(store, bound.repo_id)
    assert row is not None
    assert row["remote_kind"] == "github"
    assert row["remote_owner"] == "octo"
    assert row["remote_name"] == "demo"
    assert row["remote_id"] == "octo/demo"
    assert row["default_remote_branch"] == "main"
    assert row["review_policy"] == "auto"
    # Validation went through the real HTTP server before persistence.
    assert github_env.server.requests_for("GET", "/api/repos/octo/demo")


def test_github_reads_come_from_the_adapter_not_the_local_checkout(
    store: RepoBindingStore, github_env: GitHubEnv, tmp_path: Path
) -> None:
    """The checkout's files differ from the fake API's: only the adapter can produce these reads."""
    github_env.connect()
    repo = _github_checkout(tmp_path)
    assert (repo / "README.md").read_text(encoding="utf-8").startswith("# proj")
    service = _github_service(store, github_env)
    bound = service.bind(repo, remote_kind=RemoteKind.GITHUB).repo

    readme = service.readme(bound.repo_id)
    assert readme is not None
    assert readme.text == README_TEXT
    assert readme.text != (repo / "README.md").read_text(encoding="utf-8")

    tree_paths = {entry.path for entry in service.tree(bound.repo_id)}
    assert tree_paths == {entry["path"] for entry in github_env.server.tree}
    assert "local-only.txt" not in tree_paths
    assert service.file(bound.repo_id, "src/app.py").text == APP_TEXT
    assert service.file(bound.repo_id, "src/app.py").text != (repo / "src" / "app.py").read_text(
        encoding="utf-8"
    )


def test_github_branch_tag_tree_readme_file_and_commits(
    store: RepoBindingStore, github_env: GitHubEnv, tmp_path: Path
) -> None:
    github_env.connect()
    repo = _github_checkout(tmp_path)
    service = _github_service(store, github_env)
    bound = service.bind(repo, remote_kind=RemoteKind.GITHUB).repo

    refs = service.branches(bound.repo_id)
    kinds = {ref.name: ref.kind for ref in refs}
    assert kinds["main"] is RefKind.BRANCH
    assert kinds["feature/read"] is RefKind.BRANCH
    assert kinds["test"] is RefKind.BRANCH
    assert kinds["v1.0.0"] is RefKind.TAG

    github_readme = service.readme(bound.repo_id)
    assert github_readme is not None
    assert github_readme.text == README_TEXT
    assert service.file(bound.repo_id, "docs/guide.md").text == GUIDE_TEXT
    assert _error_code(lambda: service.file(bound.repo_id, "docs/no-such.md")) == INVALID_PARAMS

    first = service.commits(bound.repo_id)
    assert len(first.items) == 2
    assert first.next_cursor is not None
    second = service.commits(bound.repo_id, cursor=first.next_cursor)
    assert len(second.items) == 2
    assert (
        _error_code(lambda: service.commits(bound.repo_id, cursor="foreign-cursor"))
        == INVALID_PARAMS
    )
    walked = [commit.message for commit in (*first.items, *second.items)]
    assert len(walked) == len(set(walked)) == 4
    assert all(message.startswith("commit ") for message in walked)

    pulls = service.pull_requests(bound.repo_id)
    assert [pull.number for pull in pulls.items] == [1, 2]
    issues = service.issues(bound.repo_id)
    assert {issue.number for issue in issues.items} == {3}  # the PR row is filtered out


def test_github_readme_404_is_an_empty_state(
    store: RepoBindingStore, github_env: GitHubEnv, tmp_path: Path
) -> None:
    github_env.connect()
    repo = _github_checkout(tmp_path)
    service = _github_service(store, github_env)
    bound = service.bind(repo, remote_kind=RemoteKind.GITHUB).repo

    github_env.server.arm_error(
        "GET",
        r"/api/repos/octo/demo/readme",
        Response.json({"message": "Not Found"}, status=404),
    )
    assert service.readme(bound.repo_id) is None


# ---------------------------------------------------------------------------
# B9/B10/B11 · GitHub failures: validate before persist, degrade honestly after
# ---------------------------------------------------------------------------


def test_bind_github_auth_failure_persists_nothing(
    store: RepoBindingStore, github_env: GitHubEnv, tmp_path: Path
) -> None:
    github_env.connect()
    repo = _github_checkout(tmp_path)
    service = _github_service(store, github_env)
    github_env.server.accepted_tokens = set()  # the bound token is now rejected with 401
    with pytest.raises(RepoServiceError) as caught:
        service.bind(repo, remote_kind=RemoteKind.GITHUB)
    assert caught.value.code == PERMISSION_DENIED
    assert caught.value.kind is RemoteErrorKind.AUTH
    assert _repo_count(store) == 0


def test_bind_github_unreachable_remote_is_adapter_unavailable(
    store: RepoBindingStore, github_env: GitHubEnv, tmp_path: Path
) -> None:
    github_env.connect()
    dead = _dead_api_base()
    service = RepoService(
        store,
        local_adapter_factory=lambda path: LocalGitAdapter(path),
        github_adapter_factory=lambda owner, name: github_env.service(owner, name, api_base=dead),
    )
    repo = _github_checkout(tmp_path)
    with pytest.raises(RepoServiceError) as caught:
        service.bind(repo, remote_kind=RemoteKind.GITHUB)
    assert caught.value.code == ADAPTER_UNAVAILABLE
    assert caught.value.retryable is True
    assert caught.value.kind is RemoteErrorKind.NETWORK
    assert _repo_count(store) == 0


def test_github_read_after_the_remote_breaks_degrades_honestly(
    store: RepoBindingStore, github_env: GitHubEnv, tmp_path: Path
) -> None:
    github_env.connect()
    repo = _github_checkout(tmp_path)
    service = _github_service(store, github_env)
    bound = service.bind(repo, remote_kind=RemoteKind.GITHUB).repo
    github_env.server.close()  # the API is now unreachable; the binding is untouched
    broken_reads: tuple[Callable[[], object], ...] = (
        lambda: service.branches(bound.repo_id),
        lambda: service.tree(bound.repo_id),
        lambda: service.pull_requests(bound.repo_id),
    )
    for outcome in broken_reads:
        with pytest.raises(RepoServiceError) as caught:
            outcome()
        assert caught.value.code == ADAPTER_UNAVAILABLE
        assert caught.value.retryable is True
    assert _row(store, bound.repo_id) is not None


def test_github_review_write_is_forwarded_since_g08(
    store: RepoBindingStore, github_env: GitHubEnv, tmp_path: Path
) -> None:
    """G08 resolved U31: the service forwards the review write it can now declare.

    The seam still consults the adapter's capability set (that is the only fact source); what
    changed is the platform truth. The fake server therefore *does* receive the POST.
    """
    github_env.connect()
    repo = _github_checkout(tmp_path)
    service = _github_service(store, github_env)
    bound = service.bind(repo, remote_kind=RemoteKind.GITHUB).repo
    review = service.submit_review(bound.repo_id, 1, ReviewEvent.APPROVE, "lgtm")
    assert review.body == "lgtm"
    assert github_env.server.requests_for("POST", "/api/repos/octo/demo/pulls/1/reviews")


def test_github_comment_write_forwards_through_the_capability_gate(
    store: RepoBindingStore, github_env: GitHubEnv, tmp_path: Path
) -> None:
    """G04 is merged, so the service must **forward** a declared capability, not refuse it.

    V01 does not own the write path (G04 does); this only proves the V01 seam consults the adapter's
    capability set and forwards to it (the fake server receives the POST).
    """
    github_env.connect()
    repo = _github_checkout(tmp_path)
    service = _github_service(store, github_env)
    bound = service.bind(repo, remote_kind=RemoteKind.GITHUB).repo
    marker = MarkerEnvelope(marker="<postel-b-01J8Z3K4M5N6P7Q8R9S0T1V2X9>")
    posted = service.post_comment(
        bound.repo_id, 1, "<postel-b-01J8Z3K4M5N6P7Q8R9S0T1V2X9>\nhello", marker
    )
    assert posted.raw_body.startswith("<postel-b-01J8Z3K4M5N6P7Q8R9S0T1V2X9>")
    assert github_env.server.requests_for("POST", "/api/repos/octo/demo/issues/1/comments")


def test_every_service_error_code_is_in_the_07_contract() -> None:
    module = Path(repo_service_mod.__file__).resolve()
    tree = ast.parse(module.read_text(encoding="utf-8"), filename=str(module))
    declared: set[str] = set()
    for node in ast.walk(tree):
        if not isinstance(node, ast.AnnAssign) or not isinstance(node.target, ast.Name):
            continue
        if not isinstance(node.value, ast.Constant) or not isinstance(node.value.value, str):
            continue
        annotation = ast.unparse(node.annotation)
        is_code_name = node.target.id.isupper() and not node.target.id.startswith("_")
        if "Final" in annotation and is_code_name:
            declared.add(node.value.value)
        # Also catch unmapped exceptions raised directly with a literal code.
    assert declared, "no Final string codes found — the scan is broken"
    assert declared <= DOCUMENTED_CODES, sorted(declared - DOCUMENTED_CODES)
    assert set(repo_service_mod._MESSAGES) <= DOCUMENTED_CODES


# ---------------------------------------------------------------------------
# API-shape guards (D1: the new modules are the only ones touched)
# ---------------------------------------------------------------------------


def test_repo_service_never_imports_the_frame_layer_or_a_framework() -> None:
    source = Path(repo_service_mod.__file__).read_text(encoding="utf-8")
    tree = ast.parse(source)
    imported: set[str] = set()
    for node in ast.walk(tree):
        if isinstance(node, ast.ImportFrom) and node.module:
            imported.add(node.module)
            imported.update(f"{node.module}.{alias.name}" for alias in node.names)
        elif isinstance(node, ast.Import):
            imported.update(alias.name for alias in node.names)
    forbidden = ("postel_studio.api", "postel_studio.web", "fastapi", "starlette", "uvicorn")
    bad = sorted(
        name
        for name in imported
        if any(name == prefix or name.startswith(prefix + ".") for prefix in forbidden)
    )
    assert bad == []


def test_bound_repo_is_a_frozen_typed_result(service: RepoService, tmp_path: Path) -> None:
    bound = service.bind(_make_repo(tmp_path)).repo
    with pytest.raises(dataclasses.FrozenInstanceError):
        bound.binding = RepoBinding()  # type: ignore[misc]
    assert isinstance(bound, BoundRepo)
    assert isinstance(bound.repo, Repo)
    assert bound.default_ref == bound.repo.default_branch
