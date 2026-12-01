"""D04 · `repo.*` and `remote.*` contract tests (real git + real loopback GitHub double).

Repo reads go through V01's service and a **real** temporary git repository (CONTRIBUTING: no
mocked git); remote reads/writes go over a real socket to `tests/fixtures/fake_github.py`. The D04
handlers are the only thing under test: payload shapes, caps, and the registered error codes.
"""

from __future__ import annotations

import shutil
import subprocess
from collections.abc import Callable, Iterator
from pathlib import Path
from typing import Final

import pytest

from postel_studio.api import frames
from postel_studio.api.protocol_store import ProtocolStore
from postel_studio.api.remote_rpc import RemoteAccountsService, RemoteService
from postel_studio.api.repo_rpc import RepoRpc
from postel_studio.api.repository import RepositoryService
from postel_studio.domain import protocol
from postel_studio.domain.repos import DEFAULT_PROTECTED_PATHS, RemoteKind, ReviewPolicy
from postel_studio.remote.github.account import AccountStore
from postel_studio.remote.github.oauth import OAuthEndpoints
from postel_studio.remote.github.service import GitHubService
from postel_studio.remote.github.transport import UrllibTransport
from postel_studio.repo_service import RepoService
from postel_studio.security.vault import Vault
from postel_studio.storage.db import RemoteAccountStore, RepoStore
from postel_studio.storage.repo_bindings import RepoBindingStore
from tests.fixtures.fake_github import TEST_TOKEN, FakeGitHub

GIT: Final = shutil.which("git")


def _git(*args: str, cwd: Path) -> str:
    if GIT is None:  # pragma: no cover - environment guard
        raise AssertionError("these tests need a real git executable")
    result = subprocess.run(
        [GIT, *args], cwd=cwd, shell=False, capture_output=True, text=True, check=False
    )
    assert result.returncode == 0, result.stderr
    return result.stdout


def _make_repo(tmp_path: Path, name: str = "proj", *, origin: str | None = None) -> Path:
    """A real local git repository with one commit (README.md contains `# demo`)."""
    root = tmp_path / name
    root.mkdir(parents=True, exist_ok=True)
    _git("init", "-q", "--initial-branch=main", cwd=root)
    (root / "README.md").write_text("# demo\n", encoding="utf-8")
    _git("add", "README.md", cwd=root)
    _git(
        "-c",
        "user.name=D04 Test",
        "-c",
        "user.email=d04@example.test",
        "commit",
        "-q",
        "-m",
        "initial",
        cwd=root,
    )
    if origin is not None:
        _git("remote", "add", "origin", origin, cwd=root)
    return root


def _rows(value: object) -> list[dict[str, object]]:
    assert isinstance(value, list)
    return [row for row in value if isinstance(row, dict)]


def _code(call: Callable[[], object]) -> str:
    with pytest.raises(frames.FrameError) as caught:
        call()
    return caught.value.code


@pytest.fixture
def stores(state_home: Path) -> Iterator[tuple[RepoBindingStore, RepoStore]]:
    bindings = RepoBindingStore()
    repos = RepoStore()
    yield bindings, repos
    bindings.close()
    repos.close()


def _local_rpc(stores: tuple[RepoBindingStore, RepoStore]) -> RepoRpc:
    bindings, repos = stores
    service = RepoService(bindings)
    return RepoRpc(service, RepositoryService(repos))


# ---------------------------------------------------------------------------
# repo.*
# ---------------------------------------------------------------------------


def test_repo_get_payload_has_binding_and_capabilities(
    stores: tuple[RepoBindingStore, RepoStore], tmp_path: Path
) -> None:
    rpc = _local_rpc(stores)
    legacy = RepositoryService(stores[1]).bind({"path": str(_make_repo(tmp_path))})
    repo_id = legacy["repoId"]
    assert isinstance(repo_id, str)
    payload = rpc.get({"repoId": repo_id})
    assert tuple(payload) == protocol.REPO_PAYLOAD_FIELDS
    assert payload["repoId"] == repo_id
    assert payload["remoteKind"] == "local"
    assert payload["defaultRef"] == "main"
    assert payload["reviewPolicy"] == "auto"
    assert payload["protectedPaths"] == list(DEFAULT_PROTECTED_PATHS)
    assert payload["capabilities"] == ["read"]  # local adapter: read only, honestly
    assert "updatedAt" in payload  # NULL for a row bound by the shipped M3 path


def test_repo_tree_readme_commits_over_a_real_local_repo(
    stores: tuple[RepoBindingStore, RepoStore], tmp_path: Path
) -> None:
    rpc = _local_rpc(stores)
    root = _make_repo(tmp_path)
    (root / "src").mkdir()
    (root / "src" / "app.py").write_text("print(1)\n", encoding="utf-8")
    _git("add", "src/app.py", cwd=root)
    _git("-c", "user.name=T", "-c", "user.email=t@e.test", "commit", "-q", "-m", "second", cwd=root)
    repo_id = RepositoryService(stores[1]).bind({"path": str(root)})["repoId"]
    assert isinstance(repo_id, str)

    tree = rpc.tree({"repoId": repo_id})
    paths = {entry["path"] for entry in _rows(tree["entries"])}
    assert {"README.md", "src/app.py"} <= paths
    assert tree["truncated"] is False

    readme = rpc.readme({"repoId": repo_id})
    assert readme is not None
    assert readme["path"] == "README.md"
    assert readme["text"] == "# demo\n"
    assert readme["truncated"] is False

    commits = rpc.commits({"repoId": repo_id})
    messages = [commit["message"] for commit in _rows(commits["commits"])]
    assert messages == ["second", "initial"]
    assert commits["nextCursor"] is None
    assert _code(lambda: rpc.tree({"repoId": "deadbeefcafe"})) == "REPO_NOT_BOUND"
    assert _code(lambda: rpc.tree({"repoId": repo_id, "ref": "-bad"})) == "INVALID_PARAMS"


def test_repo_readme_cap_truncates_with_a_flag(
    stores: tuple[RepoBindingStore, RepoStore], tmp_path: Path
) -> None:
    rpc = _local_rpc(stores)
    root = _make_repo(tmp_path)
    (root / "README.md").write_text("x" * (protocol.README_MAX_BYTES + 100), encoding="utf-8")
    _git("add", "README.md", cwd=root)
    _git("-c", "user.name=T", "-c", "user.email=t@e.test", "commit", "-q", "-m", "big", cwd=root)
    repo_id = RepositoryService(stores[1]).bind({"path": str(root)})["repoId"]
    assert isinstance(repo_id, str)
    readme = rpc.readme({"repoId": repo_id})
    assert readme is not None
    assert readme["truncated"] is True
    assert len(str(readme["text"]).encode("utf-8")) <= protocol.README_MAX_BYTES


def test_repo_tree_cap_truncates_with_a_flag(
    stores: tuple[RepoBindingStore, RepoStore], tmp_path: Path
) -> None:
    rpc = _local_rpc(stores)
    root = _make_repo(tmp_path)
    bulk = root / "bulk"
    bulk.mkdir()
    for index in range(protocol.TREE_MAX_ENTRIES + 5):
        (bulk / f"f{index:04d}.txt").write_text("x", encoding="utf-8")
    _git("add", "bulk", cwd=root)
    _git("-c", "user.name=T", "-c", "user.email=t@e.test", "commit", "-q", "-m", "bulk", cwd=root)
    repo_id = RepositoryService(stores[1]).bind({"path": str(root)})["repoId"]
    assert isinstance(repo_id, str)
    tree = rpc.tree({"repoId": repo_id})
    assert tree["truncated"] is True
    assert len(_rows(tree["entries"])) == protocol.TREE_MAX_ENTRIES


def test_repo_update_writes_policy_and_protected_paths_and_rebind_preserves_them(
    stores: tuple[RepoBindingStore, RepoStore], tmp_path: Path
) -> None:
    rpc = _local_rpc(stores)
    root = _make_repo(tmp_path)
    RepositoryService(stores[1]).bind({"path": str(root)})
    repo_id = RepositoryService(stores[1]).list()[0]["repoId"]
    assert isinstance(repo_id, str)

    updated = rpc.update(
        {"repoId": repo_id, "reviewPolicy": "assisted", "protectedPaths": ["docs/**"]}
    )
    assert updated["reviewPolicy"] == "assisted"
    assert updated["protectedPaths"] == ["docs/**"]

    # A rebind must not reset user configuration (V01 D5).
    RepositoryService(stores[1]).bind({"path": str(root)})
    again = rpc.get({"repoId": repo_id})
    assert again["reviewPolicy"] == "assisted"
    assert again["protectedPaths"] == ["docs/**"]
    assert ReviewPolicy(again["reviewPolicy"]) is ReviewPolicy.ASSISTED

    assert _code(lambda: rpc.update({"repoId": repo_id, "reviewPolicy": "review"})) == (
        "INVALID_PARAMS"
    )
    assert _code(lambda: rpc.update({"repoId": repo_id, "protectedPaths": []})) == (
        "INVALID_PARAMS"
    )


def test_repo_unbind_is_row_only_and_refuses_dependents(
    stores: tuple[RepoBindingStore, RepoStore], tmp_path: Path
) -> None:
    rpc = _local_rpc(stores)
    root = _make_repo(tmp_path)
    repo_id = RepositoryService(stores[1]).bind({"path": str(root)})["repoId"]
    assert isinstance(repo_id, str)
    assert rpc.unbind({"repoId": repo_id}) == {"removed": True, "repoId": repo_id}
    assert root.is_dir()  # never touches user files
    # C11 / D06 F5: the **frame** follows 07 §1.2's unknown-id rule — after the first unbind the id
    # names nothing, so the second call answers `REPO_NOT_BOUND` like `repo.get` does. The
    # service-level idempotency (`RepoService.unbind` → `removed=False`) is unchanged and asserted
    # in `test_repo_service.py::test_unbind_missing_id_is_removed_false`.
    with pytest.raises(frames.FrameError) as refused:
        rpc.unbind({"repoId": repo_id})
    assert refused.value.code == "REPO_NOT_BOUND"


def test_repo_bind_remote_kind_is_explicit(
    stores: tuple[RepoBindingStore, RepoStore], tmp_path: Path
) -> None:
    rpc = _local_rpc(stores)
    root = _make_repo(tmp_path)
    # Default: the shipped M3 payload (five fields), unchanged.
    legacy = rpc.bind({"path": str(root)})
    assert tuple(legacy) == ("repoId", "name", "path", "originUrl", "defaultBranch")
    # Explicit local: D04 payload with the review policy applied.
    explicit = rpc.bind({"path": str(root), "remoteKind": "local", "reviewPolicy": "manual"})
    assert explicit["remoteKind"] == "local"
    assert explicit["reviewPolicy"] == "manual"
    assert _code(lambda: rpc.bind({"path": str(root), "remoteKind": "gitee"})) == "INVALID_PARAMS"


# ---------------------------------------------------------------------------
# remote.*
# ---------------------------------------------------------------------------


class GitHubEnv:
    """G02's service wired to the loopback fake, sharing one vault + account store."""

    def __init__(self, server: FakeGitHub, directory: Path) -> None:
        self.server = server
        self.directory = directory
        self.vault = Vault(directory / "vault", keyring_enabled=False, machine_id="d04-test")
        self.accounts = AccountStore(directory / "github")

    def factory(self, owner: str, name: str) -> GitHubService:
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


@pytest.fixture
def github() -> Iterator[FakeGitHub]:
    with FakeGitHub(page_size=2) as running:
        yield running


def _github_repo(
    env: GitHubEnv, tmp_path: Path, bindings: RepoBindingStore
) -> tuple[RepoService, str]:
    service = RepoService(bindings, github_adapter_factory=env.factory)
    checkout = _make_repo(tmp_path, "gh", origin="https://github.com/octo/demo.git")
    bound = service.bind(checkout, remote_kind=RemoteKind.GITHUB)
    return service, bound.repo.repo_id


def test_remote_account_list_connect_disconnect(
    github: FakeGitHub, tmp_path: Path, state_home: Path
) -> None:
    env = GitHubEnv(github, tmp_path)
    account_store = RemoteAccountStore()
    protocol_store = ProtocolStore()
    try:
        service = RemoteAccountsService(
            account_store,
            protocol_store,
            env.factory("postel", "account"),
            publisher=_NoopPublisher(),
            account_file=env.accounts.path,
        )
        assert service.list({}) == []  # disconnected: honest empty list

        connected = service.connect({"token": TEST_TOKEN})
        assert connected["platform"] == "github"
        assert connected["connected"] is True
        assert "token" not in str(connected).lower()
        assert connected["login"] == "octo"
        rows = service.list({})
        assert len(rows) == 1 and rows[0]["accountId"] == connected["accountId"]
        assert "tokenRef" not in rows[0] and "token_ref" not in rows[0]

        assert _code(lambda: service.connect({"token": "ghp_" + "b" * 36})) == "REMOTE_AUTH"
        assert _code(lambda: service.connect({"token": ""})) == "INVALID_PARAMS"

        assert service.disconnect({}) == {"connected": False, "disconnected": 1}
        assert service.list({}) == []
    finally:
        account_store.close()
        protocol_store.close()


def test_remote_pr_list_get_create_over_the_fake_github_server(
    github: FakeGitHub, tmp_path: Path, state_home: Path, stores: tuple[RepoBindingStore, RepoStore]
) -> None:
    env = GitHubEnv(github, tmp_path)
    # The GitHub binding probes the remote, so the account must be connected first.
    env.factory("octo", "demo").connect_with_pat(TEST_TOKEN)
    service, repo_id = _github_repo(env, tmp_path, stores[0])
    remote = RemoteService(service, _NoopPublisher())

    listing = remote.pr_list({"repoId": repo_id})
    numbers = [item["number"] for item in _rows(listing["pullRequests"])]
    assert numbers == [1, 2]
    assert listing["nextCursor"] is None

    one = remote.pr_get({"repoId": repo_id, "number": 1})
    assert one["number"] == 1
    assert one["state"] in {"open", "closed"}
    assert "merged" not in one  # PRP cannot express merged (G01 D10/Q2)
    assert _code(lambda: remote.pr_get({"repoId": repo_id, "number": 999})) == "REPO_NOT_BOUND"

    created = remote.pr_create(
        {"repoId": repo_id, "head": "test", "base": "main", "title": "New thing"}
    )
    assert created["number"] == 3
    assert created["title"] == "New thing"
    # A duplicate head/base pair is a normalised conflict → the registered ALREADY_EXISTS.
    assert (
        _code(
            lambda: remote.pr_create(
                {"repoId": repo_id, "head": "test", "base": "main", "title": "dupe"}
            )
        )
        == "ALREADY_EXISTS"
    )


def test_remote_comment_posts_the_body_verbatim(
    github: FakeGitHub, tmp_path: Path, state_home: Path, stores: tuple[RepoBindingStore, RepoStore]
) -> None:
    env = GitHubEnv(github, tmp_path)
    # The GitHub binding probes the remote, so the account must be connected first.
    env.factory("octo", "demo").connect_with_pat(TEST_TOKEN)
    service, repo_id = _github_repo(env, tmp_path, stores[0])
    remote = RemoteService(service, _NoopPublisher())
    body = "hello **world**\nsecond line\n"
    posted = remote.comment_post({"repoId": repo_id, "number": 1, "body": body})
    assert posted["number"] == 1
    assert posted["body"] == body
    # A human comment carries no marker: the stored raw body is byte-identical.
    adapter = env.factory("octo", "demo").adapter()
    comments = adapter.list_comments(1)
    assert comments[-1].raw_body == body


def test_local_repo_remote_writes_are_refused_with_a_registered_code(
    stores: tuple[RepoBindingStore, RepoStore], tmp_path: Path
) -> None:
    rpc = _local_rpc(stores)
    service = RepoService(stores[0])
    repo_id = RepositoryService(stores[1]).bind({"path": str(_make_repo(tmp_path))})["repoId"]
    assert isinstance(repo_id, str)
    remote = RemoteService(service, _NoopPublisher())
    # A local repo honestly has an empty PR page ...
    assert remote.pr_list({"repoId": repo_id})["pullRequests"] == []
    # ... and its writes are refused by the PRP capability gate, not silently "succeed".
    assert (
        _code(
            lambda: remote.pr_create(
                {"repoId": repo_id, "head": "feature/x", "base": "main", "title": "t"}
            )
        )
        == "PERMISSION_DENIED"
    )
    assert _code(lambda: remote.comment_post({"repoId": repo_id, "number": 1, "body": "hi"})) == (
        "PERMISSION_DENIED"
    )
    assert _code(lambda: rpc.get({"repoId": "deadbeefcafe"})) == "REPO_NOT_BOUND"


class _NoopPublisher:
    def publish(self, topic: str, data: dict[str, object]) -> None:
        return None
