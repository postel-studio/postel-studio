"""G06: the local adapter against G01's **contract suite** — same expectations, honest divergence.

G07 will run one conformance suite over the fake, local and GitHub adapters. Until then this file
does the reusable half:

- ``LOCAL_OP_CONTRACT`` mirrors G01's ``OP_CONTRACT`` (imported, not copied): every interface
  operation gets one local check, and a new operation added to the interface fails here until the
  local adapter answers it too;
- the invariants the fake guarantees and the local adapter must share (cursor semantics, raw text,
  empty-result shapes, pagination) are asserted with the same wording as the fake's suite;
- the **deliberate** divergence is asserted as a difference, not hidden: the fake is fully capable
  and its writes succeed; the local adapter advertises ``read`` only and refuses writes with
  ``forbidden`` (17 §4 "never fake data", G01 D11).

Fixtures are the real-repository fixtures from ``tests/test_local_adapter.py`` (same course: real
``git`` subprocesses, the CLI as ground truth); nothing here mocks git.
"""

from __future__ import annotations

import inspect
from collections.abc import Callable
from pathlib import Path

import pytest

from postel_studio.remote import (
    READ_ONLY_CAPABILITIES,
    READ_OPS,
    WRITE_OPS,
    Capability,
    Commit,
    CreatePullRequestInput,
    FileContent,
    LocalGitAdapter,
    MarkerEnvelope,
    Page,
    Readme,
    Ref,
    RefKind,
    RemoteAdapter,
    RemoteError,
    RemoteErrorKind,
    RepoRef,
    ReviewEvent,
    ReviewSubmission,
    TreeEntry,
    TreeEntryType,
)
from postel_studio.remote.fake import ALL_CAPABILITIES, FakeRemoteAdapter

# The real-repository scaffolding lives next to the boundary-matrix tests (one course: real git
# subprocesses, CLI as ground truth). ``tests/gateway_util.py`` is the precedent for shared test
# helpers; the fixtures below stay local so no module imports another module's fixture names.
from tests.test_local_adapter import (
    BINARY_BYTES,
    COMMIT_PLAN,
    README_TEXT,
    FixtureRepo,
)
from tests.test_local_adapter import (
    _git as cli_git,
)
from tests.test_local_adapter import (
    _init as init_repo,
)

FRESH_MARKER = "<postel-b-01J8Z3K4M5N6P7Q8R9S0T1V2X5>"


@pytest.fixture
def contract_repo(tmp_path: Path) -> FixtureRepo:
    """A real repository with five commits, a README, a directory, a binary file and two refs."""
    root = init_repo(tmp_path / "proj")
    (root / "README.md").write_text(README_TEXT, encoding="utf-8")
    (root / "docs").mkdir()
    (root / "docs" / "guide.md").write_text("# guide\n", encoding="utf-8")
    (root / "src").mkdir()
    (root / "src" / "app.py").write_text("print('hello')\n", encoding="utf-8")
    (root / "bin.dat").write_bytes(BINARY_BYTES)
    cli_git("add", "-A", cwd=root)
    cli_git("commit", "-qm", COMMIT_PLAN[0][0], cwd=root, when=COMMIT_PLAN[0][1])
    for index, (message, when) in enumerate(COMMIT_PLAN[1:], start=1):
        (root / "src" / "app.py").write_text(f"print('hello {index}')\n", encoding="utf-8")
        cli_git("add", "-A", cwd=root)
        cli_git("commit", "-qm", message, cwd=root, when=when)
    cli_git("branch", "feature/x", "main~2", cwd=root)
    commits = tuple(cli_git("rev-list", "HEAD", cwd=root).split())
    assert len(commits) == len(COMMIT_PLAN)
    return FixtureRepo(root=root, commits=commits)


@pytest.fixture
def contract_adapter(contract_repo: FixtureRepo) -> LocalGitAdapter:
    """The local adapter on the contract repository, page size two (pagination is exercised)."""
    return LocalGitAdapter(contract_repo.root, page_size=2)


LOCAL_OP_CONTRACT: dict[str, Callable[[LocalGitAdapter], None]] = {}


def _contract(name: str) -> Callable[[Callable[[LocalGitAdapter], None]], None]:
    """Register one local check under the interface operation name (G01 table shape)."""

    def register(check: Callable[[LocalGitAdapter], None]) -> None:
        LOCAL_OP_CONTRACT[name] = check

    return register


# -- one local check per interface operation -----------------------------------------------------
@_contract("capabilities")
def _check_capabilities(adapter_: LocalGitAdapter) -> None:
    assert adapter_.capabilities() == READ_ONLY_CAPABILITIES


@_contract("get_repo")
def _check_get_repo(adapter_: LocalGitAdapter) -> None:
    binding = adapter_.get_repo()
    assert isinstance(binding, RepoRef)
    assert binding.name == "proj"
    assert binding.default_branch
    assert binding.capabilities == READ_ONLY_CAPABILITIES


@_contract("list_refs")
def _check_list_refs(adapter_: LocalGitAdapter) -> None:
    refs = adapter_.list_refs()
    assert refs
    assert all(isinstance(ref, Ref) for ref in refs)
    assert all(ref.kind in (RefKind.BRANCH, RefKind.TAG) for ref in refs)
    assert all(len(ref.sha) in (40, 64) for ref in refs)


@_contract("get_tree")
def _check_get_tree(adapter_: LocalGitAdapter) -> None:
    tree = adapter_.get_tree("main")
    assert tree
    assert all(isinstance(entry, TreeEntry) for entry in tree)
    assert all(entry.type in tuple(TreeEntryType) for entry in tree)
    blobs = [entry for entry in tree if entry.type is TreeEntryType.BLOB]
    assert blobs
    assert all(isinstance(entry.size, int) for entry in blobs)
    directories = [entry for entry in tree if entry.type is TreeEntryType.TREE]
    assert directories
    assert all(entry.size is None for entry in directories)


@_contract("get_file")
def _check_get_file(adapter_: LocalGitAdapter) -> None:
    content = adapter_.get_file("main", "README.md")
    assert isinstance(content, FileContent)
    assert content.path == "README.md"
    assert content.text


@_contract("get_readme")
def _check_get_readme(adapter_: LocalGitAdapter) -> None:
    readme = adapter_.get_readme("main")
    assert isinstance(readme, Readme)
    assert readme.path == "README.md"
    assert readme.text


@_contract("list_commits")
def _check_list_commits(adapter_: LocalGitAdapter) -> None:
    page = adapter_.list_commits("main")
    assert isinstance(page, Page)
    assert page.items
    assert all(isinstance(commit, Commit) for commit in page.items)
    assert len(page.items) == 2, "page_size is 2 — the same table-check shape as the fake's"
    assert page.has_more is True


@_contract("list_pull_requests")
def _check_list_pull_requests(adapter_: LocalGitAdapter) -> None:
    assert adapter_.list_pull_requests() == Page.empty()


@_contract("get_pull_request")
def _check_get_pull_request(adapter_: LocalGitAdapter) -> None:
    with pytest.raises(RemoteError) as caught:
        adapter_.get_pull_request(1)
    assert caught.value.kind is RemoteErrorKind.NOT_FOUND


@_contract("list_comments")
def _check_list_comments(adapter_: LocalGitAdapter) -> None:
    with pytest.raises(RemoteError) as caught:
        adapter_.list_comments(1)
    assert caught.value.kind is RemoteErrorKind.NOT_FOUND


@_contract("list_issues")
def _check_list_issues(adapter_: LocalGitAdapter) -> None:
    assert adapter_.list_issues() == Page.empty()


@_contract("get_issue")
def _check_get_issue(adapter_: LocalGitAdapter) -> None:
    with pytest.raises(RemoteError) as caught:
        adapter_.get_issue(1)
    assert caught.value.kind is RemoteErrorKind.NOT_FOUND


@_contract("list_reviews")
def _check_list_reviews(adapter_: LocalGitAdapter) -> None:
    with pytest.raises(RemoteError) as caught:
        adapter_.list_reviews(1)
    assert caught.value.kind is RemoteErrorKind.NOT_FOUND


@_contract("post_comment")
def _check_post_comment(adapter_: LocalGitAdapter) -> None:
    with pytest.raises(RemoteError) as caught:
        adapter_.post_comment(1, "hello", MarkerEnvelope(marker=FRESH_MARKER))
    assert caught.value.kind is RemoteErrorKind.FORBIDDEN


@_contract("create_pull_request")
def _check_create_pull_request(adapter_: LocalGitAdapter) -> None:
    with pytest.raises(RemoteError) as caught:
        adapter_.create_pull_request(
            CreatePullRequestInput(head="main", base="main", title="t", body="b")
        )
    assert caught.value.kind is RemoteErrorKind.FORBIDDEN


@_contract("submit_review")
def _check_submit_review(adapter_: LocalGitAdapter) -> None:
    with pytest.raises(RemoteError) as caught:
        adapter_.submit_review(1, ReviewSubmission(event=ReviewEvent.COMMENT, body="note"))
    assert caught.value.kind is RemoteErrorKind.FORBIDDEN


@_contract("list_forks")
def _check_list_forks(adapter_: LocalGitAdapter) -> None:
    """G08 D5: the optional read is ``forbidden``, **not** an honest-looking empty page."""
    with pytest.raises(RemoteError) as caught:
        adapter_.list_forks()
    assert caught.value.kind is RemoteErrorKind.FORBIDDEN
    assert "forks_read" in str(caught.value)


def _protocol_operations() -> set[str]:
    """Every public method the ``RemoteAdapter`` Protocol declares, by reflection (as G01 does)."""
    return {
        name
        for name, member in inspect.getmembers(RemoteAdapter, inspect.isfunction)
        if not name.startswith("_")
    }


def test_local_covers_every_adapter_op() -> None:
    """验收 1: the same operation table as G01, reconciled against the Protocol by reflection."""
    from tests.test_remote_contract import OP_CONTRACT

    assert set(LOCAL_OP_CONTRACT) == set(OP_CONTRACT)
    assert set(LOCAL_OP_CONTRACT) == _protocol_operations()
    assert set(READ_OPS) | set(WRITE_OPS) | {"capabilities"} == set(LOCAL_OP_CONTRACT)


@pytest.mark.parametrize("op", sorted(LOCAL_OP_CONTRACT))
def test_local_op_contract(contract_adapter: LocalGitAdapter, op: str) -> None:
    """验收 8: one check per operation, on a fresh real-repository adapter."""
    LOCAL_OP_CONTRACT[op](contract_adapter)


def test_local_adapter_is_a_remote_adapter(contract_repo: FixtureRepo) -> None:
    """验收 1: the adapter really satisfies the Protocol (mypy checks the structural assignment)."""
    remote: RemoteAdapter = LocalGitAdapter(contract_repo.root)
    assert remote.get_repo().name == "proj"
    assert remote.list_refs()
    assert remote.get_tree("main")
    assert remote.get_file("main", "README.md").text
    assert remote.get_readme("main").path == "README.md"
    assert remote.list_commits("main").items
    assert remote.list_pull_requests() == Page.empty()
    assert remote.list_issues() == Page.empty()


# -- invariants shared with the fake --------------------------------------------------------------
def _collect_commit_shas(adapter_: LocalGitAdapter) -> list[str]:
    shas: list[str] = []
    page = adapter_.list_commits("main")
    shas.extend(commit.sha for commit in page.items)
    while page.next_cursor is not None:
        page = adapter_.list_commits("main", page.next_cursor)
        shas.extend(commit.sha for commit in page.items)
    return shas


def test_local_shares_the_fake_cursor_semantics(contract_repo: FixtureRepo) -> None:
    """验收 8 / G01 D8: same cursor semantics the fake's contract suite pins."""
    first = LocalGitAdapter(contract_repo.root, page_size=2)
    second = LocalGitAdapter(contract_repo.root, page_size=2)
    collected = _collect_commit_shas(first)
    assert collected == list(contract_repo.commits)
    assert collected == _collect_commit_shas(second), "the cursor chain is deterministic"
    assert len(collected) == len(set(collected)), "no commit repeats across pages"

    cursor = first.list_commits("main").next_cursor
    assert cursor is not None
    with pytest.raises(RemoteError) as caught:
        first.list_commits("feature/x", cursor)
    assert caught.value.kind is RemoteErrorKind.CONFLICT
    with pytest.raises(RemoteError) as caught:
        first.list_commits("main", "garbage-cursor")
    assert caught.value.kind is RemoteErrorKind.CONFLICT


def test_local_pages_and_empty_results_have_the_fake_shape(contract_repo: FixtureRepo) -> None:
    """验收 8: ``Page`` is the same shape the fake returns (items tuple + last-page ``None``)."""
    page = LocalGitAdapter(contract_repo.root, page_size=2).list_commits("main")
    assert isinstance(page, Page)
    assert isinstance(page.items, tuple)
    assert page.next_cursor is None or isinstance(page.next_cursor, str)
    assert Page.empty() == Page(items=(), next_cursor=None)
    assert Page.empty().has_more is False


def test_local_raw_text_is_not_rendered_or_normalised(contract_repo: FixtureRepo) -> None:
    """验收 8 / G01 D3: marker-shaped text arrives byte for byte; no escaping, no fence loss."""
    text = LocalGitAdapter(contract_repo.root).get_readme("main").text
    assert text == README_TEXT
    assert "<postel-b-01J8Z3K4M5N6P7Q8R9S0T1V2W3>" in text
    assert "```" in text
    assert "&lt;" not in text
    assert "&amp;" not in text


# -- the deliberate divergence: capability honesty ------------------------------------------------
def test_local_write_ops_differ_from_the_fake(contract_repo: FixtureRepo) -> None:
    """验收 5/8: the fake is fully capable and succeeds; the local adapter is ``forbidden``.

    This is the one place where the two adapters must **not** agree, so it is asserted as a
    difference (instead of weakening the shared checks above).
    """
    fake = FakeRemoteAdapter()
    local = LocalGitAdapter(contract_repo.root)

    created = fake.post_comment(1, "thanks!", MarkerEnvelope(marker=FRESH_MARKER))
    assert created.raw_body == "thanks!"
    with pytest.raises(RemoteError) as caught:
        local.post_comment(1, "thanks!", MarkerEnvelope(marker=FRESH_MARKER))
    assert caught.value.kind is RemoteErrorKind.FORBIDDEN

    pull = fake.create_pull_request(
        CreatePullRequestInput(head="main", base="v0.1.0", title="Docs", body="body")
    )
    assert pull.number == 3
    with pytest.raises(RemoteError) as caught:
        local.create_pull_request(
            CreatePullRequestInput(head="main", base="v0.1.0", title="Docs", body="body")
        )
    assert caught.value.kind is RemoteErrorKind.FORBIDDEN

    review = fake.submit_review(2, ReviewSubmission(event=ReviewEvent.COMMENT, body="note"))
    assert review.state
    with pytest.raises(RemoteError) as caught:
        local.submit_review(2, ReviewSubmission(event=ReviewEvent.COMMENT, body="note"))
    assert caught.value.kind is RemoteErrorKind.FORBIDDEN

    forks = fake.list_forks()
    assert forks.items, "the fully capable fake really lists forks (G08)"
    with pytest.raises(RemoteError) as caught:
        local.list_forks()
    assert caught.value.kind is RemoteErrorKind.FORBIDDEN

    assert fake.capabilities() == ALL_CAPABILITIES
    assert local.capabilities() == READ_ONLY_CAPABILITIES
    assert ALL_CAPABILITIES - local.capabilities() == {
        Capability.COMMENT,
        Capability.PULL_REQUEST,
        Capability.REVIEW,
        Capability.FORKS_READ,
    }


def test_local_only_produces_reachable_error_kinds(contract_adapter: LocalGitAdapter) -> None:
    """D12: an offline adapter can only produce these four kinds — the rest are unreachable."""
    observed: set[RemoteErrorKind] = set()
    cases: tuple[Callable[[], object], ...] = (
        lambda: contract_adapter.get_tree("no-such-ref"),
        lambda: contract_adapter.list_commits("main", "garbage"),
        lambda: contract_adapter.get_file("main", "bin.dat"),
        lambda: contract_adapter.post_comment(1, "x", MarkerEnvelope(marker="m")),
    )
    for case in cases:
        with pytest.raises(RemoteError) as caught:
            case()
        observed.add(caught.value.kind)
    assert observed == {
        RemoteErrorKind.NOT_FOUND,
        RemoteErrorKind.CONFLICT,
        RemoteErrorKind.PLATFORM,
        RemoteErrorKind.FORBIDDEN,
    }
    unreachable = {
        RemoteErrorKind.AUTH,
        RemoteErrorKind.RATE_LIMITED,
        RemoteErrorKind.NETWORK,
    }
    assert observed.isdisjoint(unreachable), "no credentials/remote means these are unreachable"
