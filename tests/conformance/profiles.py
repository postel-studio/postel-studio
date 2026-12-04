"""The three shipped adapter profiles — what the conformance runner is pointed at (G07 D3).

Each builder returns an :class:`~tests.conformance.model.AdapterProfile`: how to construct the
adapter (fresh, and in a gated ``{read}`` shape), what it must advertise, the fixture facts the
checks compare against, which object families the platform really has, how each error kind is
produced (or why it can never be), and which skips are documented. A future Gitee/GitCode adapter
adds one more builder here — it does **not** touch the checks (doc 21).

The facts are hand-stated, not derived by calling the adapter: the runner must compare the adapter
against an independent expectation, otherwise it would only prove "the adapter agrees with itself".
"""

from __future__ import annotations

from collections.abc import Callable, Mapping
from pathlib import Path

from postel_studio.remote import (
    READ_ONLY_CAPABILITIES,
    Actor,
    Capability,
    Comment,
    MarkerEnvelope,
    RemoteAdapter,
    RemoteErrorKind,
)
from postel_studio.remote.fake import (
    ALL_CAPABILITIES,
    DEMO_BOT_BODY,
    DEMO_README,
    FakeRemoteAdapter,
)
from postel_studio.remote.github.adapter import (
    GITHUB_PLATFORM_CAPABILITIES,
    GitHubAdapter,
)
from postel_studio.remote.github.transport import (
    HttpResponse,
    Transport,
    TransportError,
    UrllibTransport,
)
from postel_studio.remote.local import LocalGitAdapter
from tests.conformance.model import (
    AdapterProfile,
    ConformanceFacts,
    ErrorScenario,
    ObjectKind,
    RequestCounter,
)
from tests.fixtures.fake_github import (
    APP_TEXT as GITHUB_APP_TEXT,
)
from tests.fixtures.fake_github import (
    RAW_COMMENT_BODY,
    TEST_TOKEN,
    FakeGitHub,
)
from tests.fixtures.fake_github import (
    README_TEXT as GITHUB_README_TEXT,
)
from tests.fixtures.loopback import Response
from tests.test_local_adapter import BINARY_BYTES, COMMIT_PLAN
from tests.test_local_adapter import README_TEXT as LOCAL_README_TEXT
from tests.test_local_adapter import _git as cli_git
from tests.test_local_adapter import _init as init_repo

#: The local contract fixture's expected HEAD text of ``src/app.py`` (four commits update it).
LOCAL_APP_TEXT = "print('hello 4')\n"

#: What every local-repository check compares the README against (raw marker-shaped fenced text).
LOCAL_README_PATH = "README.md"

#: The commit SHAs of the fake adapter's demo fixture, newest first (``FakeDataset.demo()``).
FAKE_COMMITS: tuple[str, ...] = tuple(f"{index:040x}" for index in range(5, 0, -1))

#: The commit SHAs of the loopback GitHub fixture, in the order its ``/commits`` list returns them
#: (the fake server reports commit 1 as the newest; a real GitHub would too).
GITHUB_COMMITS: tuple[str, ...] = tuple(f"{index:040x}" for index in range(1, 6))

#: Page size every shipped adapter is constructed with (also the fake GitHub server's page size).
CONFORMANCE_PAGE_SIZE = 2


class CountingTransport:
    """Wrap a real transport and count requests (D10: a refused write must not reach it)."""

    def __init__(self, inner: Transport) -> None:
        self._inner = inner
        self.requests = 0

    def request(
        self,
        method: str,
        url: str,
        *,
        params: Mapping[str, str | int | None] | None = None,
        headers: Mapping[str, str] | None = None,
        body: bytes | None = None,
        timeout: float | None = None,
    ) -> HttpResponse:
        self.requests += 1
        return self._inner.request(
            method, url, params=params, headers=headers, body=body, timeout=timeout
        )

    def counter(self) -> RequestCounter:
        """The counter callable the profile hands to the runner."""
        return lambda: self.requests


class FailingTransport:
    """A transport that fails every request at the socket boundary (the ``network`` scenario)."""

    def request(
        self,
        method: str,
        url: str,
        *,
        params: Mapping[str, str | int | None] | None = None,
        headers: Mapping[str, str] | None = None,
        body: bytes | None = None,
        timeout: float | None = None,
    ) -> HttpResponse:
        raise TransportError("injected transport failure", timed_out=True)


# ---------------------------------------------------------------------------
# fake adapter
# ---------------------------------------------------------------------------
#: Type of the fake adapter's own fault-injection controls; doubles subclass the same class.
FakeFactory = Callable[..., FakeRemoteAdapter]


def _fake_error_scenarios(
    factory: Callable[[], FakeRemoteAdapter],
) -> dict[RemoteErrorKind, ErrorScenario]:
    """All seven kinds are reachable on the fake adapter (G01 D12 faults / capability kill)."""

    def auth() -> None:
        adapter = factory()
        adapter.expire_auth()
        adapter.get_repo()

    def forbidden() -> None:
        adapter = factory()
        adapter.set_capabilities(READ_ONLY_CAPABILITIES)
        adapter.post_comment(1, "hi", _marker())

    def not_found() -> None:
        factory().get_pull_request(99)

    def conflict() -> None:
        factory().list_commits("main", "not-a-cursor")

    def rate_limited() -> None:
        adapter = factory()
        adapter.plan_fault(RemoteErrorKind.RATE_LIMITED, retry_after=30.0)
        adapter.list_refs()

    def network() -> None:
        adapter = factory()
        adapter.plan_fault(RemoteErrorKind.NETWORK)
        adapter.list_refs()

    def platform() -> None:
        adapter = factory()
        adapter.plan_fault(RemoteErrorKind.PLATFORM)
        adapter.get_repo()

    return {
        RemoteErrorKind.AUTH: auth,
        RemoteErrorKind.FORBIDDEN: forbidden,
        RemoteErrorKind.NOT_FOUND: not_found,
        RemoteErrorKind.CONFLICT: conflict,
        RemoteErrorKind.RATE_LIMITED: rate_limited,
        RemoteErrorKind.NETWORK: network,
        RemoteErrorKind.PLATFORM: platform,
    }


def _marker() -> MarkerEnvelope:
    """A throw-away marker envelope for a scenario where the call is refused before the body."""
    return MarkerEnvelope(marker="<postel-b-01J8Z3K4M5N6P7Q8R9S0T1V2W3>")


def _fake_seed_foreign(adapter: RemoteAdapter, number: int, body: str) -> str | None:
    """Append a third-party comment to the fake's live dataset (V08 authorship check)."""
    if not isinstance(adapter, FakeRemoteAdapter):
        return None
    comment = Comment(
        id="9101",
        raw_body=body,
        author=Actor(platform_id="666", login="mallory", display_name="Mallory"),
        created_at="2026-11-29T12:00:00Z",
    )
    adapter.dataset.comments.setdefault(number, []).append(comment)
    return comment.id


def _fake_facts() -> ConformanceFacts:
    return ConformanceFacts(
        repo_name="example",
        default_branch="main",
        ref="main",
        other_ref="feature/markers",
        file_path="src/app.py",
        file_text="print('hello')\n",
        readme_path="README.md",
        readme_text=DEMO_README,
        commits=FAKE_COMMITS,
        page_size=CONFORMANCE_PAGE_SIZE,
        pull_request_page=(2, 1),
        issue_page=(2, 1),
        comment_number=1,
        write_number=2,  # PR 2 has one comment: page one still has headroom
        comment_ids=("1001", "1002"),
        comment_body=DEMO_BOT_BODY,
        review_number=1,
        review_ids=("5001",),
        forks=("mallory/example", "ada/example", "grace/example-fork"),
        create_head="main",
        create_base="v0.1.0",
    )


def _fake_profile(name: str, factory: FakeFactory) -> AdapterProfile:
    def gated() -> tuple[RemoteAdapter, RequestCounter | None]:
        return factory(capabilities=READ_ONLY_CAPABILITIES), None

    return AdapterProfile(
        name=name,
        make_adapter=factory,
        make_gated_adapter=gated,
        capabilities=ALL_CAPABILITIES,
        gated_capabilities=READ_ONLY_CAPABILITIES,
        facts=_fake_facts(),
        object_support=frozenset(
            {
                ObjectKind.PULL_REQUEST,
                ObjectKind.ISSUE,
                ObjectKind.REVIEW,
                ObjectKind.COMMENT,
            }
        ),
        error_scenarios=_fake_error_scenarios(factory),
        unreachable_kinds={},
        marker_idempotency=True,
        seed_foreign_comment=_fake_seed_foreign,
    )


def fake_profile() -> AdapterProfile:
    """The deterministic in-memory reference adapter: fully capable, no documented exception."""
    return _fake_profile("fake", FakeRemoteAdapter)


def fake_like_profile(name: str, factory: FakeFactory) -> AdapterProfile:
    """A fake-shaped profile for a deliberately broken double (D13) — the runner must reject it."""
    return _fake_profile(name, factory)


# ---------------------------------------------------------------------------
# local git adapter
# ---------------------------------------------------------------------------
def build_local_repository(root: Path) -> Path:
    """Create the real temporary repository the local profile is checked against.

    Five commits (so pagination spans three pages with page size two), a root README whose fenced
    block contains marker-shaped text, a nested file and a binary file (the `platform` scenario).
    Both the test fixture and the ``python -m tests.conformance.report`` CLI use this recipe so the
    evidence cannot drift from the test.
    """
    init_repo(root)
    (root / "README.md").write_text(LOCAL_README_TEXT, encoding="utf-8")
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
    return root


def head_commits(root: Path) -> tuple[str, ...]:
    """Ground truth commit order (newest first) from the real ``git`` CLI."""
    return tuple(cli_git("rev-list", "HEAD", cwd=root).split())


def local_profile(
    root: Path,
    *,
    expected_commits: tuple[str, ...],
) -> AdapterProfile:
    """The offline local git adapter (G06): read-only; no PR/issue/review/comment/fork data."""

    def make() -> RemoteAdapter:
        return LocalGitAdapter(root, page_size=CONFORMANCE_PAGE_SIZE)

    def gated() -> tuple[RemoteAdapter, RequestCounter | None]:
        # The declared adapter is already read-only, so the gated shape is the same instance shape.
        return make(), None

    def not_found() -> None:
        make().get_pull_request(1)

    def conflict() -> None:
        make().list_commits("main", "not-a-cursor")

    def platform() -> None:
        # A binary blob is refused as `platform` by the text-only PRP surface (G06 D8).
        make().get_file("main", "bin.dat")

    def forbidden() -> None:
        make().post_comment(1, "hi", _marker())

    return AdapterProfile(
        name="local",
        make_adapter=make,
        make_gated_adapter=gated,
        capabilities=READ_ONLY_CAPABILITIES,
        gated_capabilities=READ_ONLY_CAPABILITIES,
        facts=ConformanceFacts(
            repo_name=root.name,
            default_branch="main",
            ref="main",
            other_ref="feature/x",
            file_path="src/app.py",
            file_text=LOCAL_APP_TEXT,
            readme_path=LOCAL_README_PATH,
            readme_text=LOCAL_README_TEXT,
            commits=expected_commits,
            page_size=CONFORMANCE_PAGE_SIZE,
        ),
        object_support=frozenset(),
        error_scenarios={
            RemoteErrorKind.NOT_FOUND: not_found,
            RemoteErrorKind.CONFLICT: conflict,
            RemoteErrorKind.PLATFORM: platform,
            RemoteErrorKind.FORBIDDEN: forbidden,
        },
        unreachable_kinds={
            RemoteErrorKind.AUTH: (
                "the local adapter has no credentials: repository access is filesystem permission, "
                "not a token (G06 D1)"
            ),
            RemoteErrorKind.RATE_LIMITED: (
                "there is no remote service to rate-limit a local git read (G06 D13)"
            ),
            RemoteErrorKind.NETWORK: (
                "the local adapter never opens a socket: its git subcommand allowlist is "
                "local-only (G06 D13)"
            ),
        },
        expected_skips={
            "raw_body_preservation:write": (
                "post_comment is not advertised (read-only adapter, 17 §4.1); the read surface "
                "still has to preserve raw text"
            ),
            "write_honesty:post_comment": (
                "no comment capability: the local adapter is read-only (17 §4.1); the refusal is "
                "asserted by capability_gating"
            ),
            "write_honesty:create_pull_request": (
                "no pull_request capability: there is no local PR store (17 §4.1)"
            ),
            "write_honesty:submit_review": (
                "no review capability: there is no local review store (17 §4.1)"
            ),
            "raw_body_preservation:review": (
                "no review capability, so there is no submitted review body to preserve; the "
                "refusal is asserted by capability_gating"
            ),
            "forks_read": (
                "no forks_read capability: a local repository has no fork relationship to list "
                "(G08 D5), so list_forks refuses instead of inventing an empty page"
            ),
            "write_idempotency:post_comment": (
                "no comment capability, so there is no post_comment retry contract to prove"
            ),
            "write_idempotency:authorship": (
                "no comment capability, so there is no marker lookup whose authorship could be "
                "tested"
            ),
        },
    )


# ---------------------------------------------------------------------------
# GitHub adapter (real loopback HTTP)
# ---------------------------------------------------------------------------
def _github_adapter(
    server: FakeGitHub,
    *,
    transport: Transport | None = None,
    capabilities: frozenset[Capability] | None = None,
) -> GitHubAdapter:
    """A GitHub adapter bound to the loopback fake server (real sockets, real JSON bytes)."""

    def no_sleep(_seconds: float) -> None:
        return None

    return GitHubAdapter(
        "octo",
        "demo",
        token_provider=lambda: TEST_TOKEN,
        transport=transport if transport is not None else UrllibTransport(timeout=5.0),
        api_base=server.api_base,
        page_size=CONFORMANCE_PAGE_SIZE,
        max_pages=10,
        capabilities=capabilities,
        sleep=no_sleep,
        rand=lambda: 0.0,
        # Q02 G1: production passes the connected login; the fake account and the fake
        # server's `GET /user` both say "octo", so the marker lookup behaves as it does in
        # the kernel.
        expected_author="octo",
    )


def github_profile(server: FakeGitHub) -> AdapterProfile:
    """The GitHub adapter (G02/G04/G08): every capability the suite checks; no documented skip."""

    def make() -> RemoteAdapter:
        return _github_adapter(server)

    def gated() -> tuple[RemoteAdapter, RequestCounter | None]:
        counting = CountingTransport(UrllibTransport(timeout=5.0))
        adapter = _github_adapter(server, transport=counting, capabilities=READ_ONLY_CAPABILITIES)
        return adapter, counting.counter()

    def armed(status: int, *, headers: tuple[tuple[str, str], ...] = ()) -> None:
        server.arm_error(
            "GET",
            r"/api/repos/octo/demo",
            Response.json({"message": "armed"}, status=status, headers=headers),
        )

    def auth() -> None:
        armed(401)
        make().get_repo()

    def forbidden() -> None:
        armed(403)
        make().get_repo()

    def not_found() -> None:
        make().get_pull_request(99)

    def conflict() -> None:
        armed(409)
        make().get_repo()

    def rate_limited() -> None:
        armed(429, headers=(("Retry-After", "2"),))
        make().get_repo()

    def network() -> None:
        _github_adapter(server, transport=FailingTransport()).get_repo()

    def platform() -> None:
        armed(500)
        make().get_repo()

    def read_back(_previous: RemoteAdapter) -> RemoteAdapter:
        # Writes land on the server, not in the adapter instance; a fresh instance observes the
        # platform state without a per-instance ETag cache masking it (see G07 spec Q6).
        return make()

    def seed_foreign_comment(_adapter: RemoteAdapter, number: int, body: str) -> str | None:
        """Seed a third-party marker copy on the stateful loopback server (V08)."""
        seeded = server.seed_comment(number, body)
        seeded["user"] = {"login": "mallory", "id": 666, "name": "Mallory"}
        return str(seeded["id"])

    return AdapterProfile(
        name="github",
        make_adapter=make,
        make_gated_adapter=gated,
        read_back=read_back,
        capabilities=GITHUB_PLATFORM_CAPABILITIES,
        gated_capabilities=READ_ONLY_CAPABILITIES,
        facts=ConformanceFacts(
            repo_name="demo",
            default_branch="main",
            ref="main",
            other_ref="feature/read",
            file_path="src/app.py",
            file_text=GITHUB_APP_TEXT,
            readme_path="README.md",
            readme_text=GITHUB_README_TEXT,
            commits=GITHUB_COMMITS,
            page_size=CONFORMANCE_PAGE_SIZE,
            pull_request_page=(1, 2),
            issue_page=(3,),  # the fake server's first raw page contains a PR, filtered out
            comment_number=1,
            write_number=3,  # issue 3 has no comments: page one has headroom
            comment_ids=("1001", "1002"),
            comment_body=RAW_COMMENT_BODY,
            review_number=1,
            review_ids=("5001", "5002"),
            forks=("mallory/demo", "ada/demo", "grace/demo-fork"),
            create_head="test",
            create_base="main",
        ),
        object_support=frozenset(
            {
                ObjectKind.PULL_REQUEST,
                ObjectKind.ISSUE,
                ObjectKind.REVIEW,
                ObjectKind.COMMENT,
            }
        ),
        error_scenarios={
            RemoteErrorKind.AUTH: auth,
            RemoteErrorKind.FORBIDDEN: forbidden,
            RemoteErrorKind.NOT_FOUND: not_found,
            RemoteErrorKind.CONFLICT: conflict,
            RemoteErrorKind.RATE_LIMITED: rate_limited,
            RemoteErrorKind.NETWORK: network,
            RemoteErrorKind.PLATFORM: platform,
        },
        unreachable_kinds={},
        # G08: no documented exception left — GitHub declares every capability the suite checks,
        # so an unexpected skip here is a regression, not a platform shape.
        expected_skips={},
        marker_idempotency=True,
        seed_foreign_comment=seed_foreign_comment,
    )


__all__ = [
    "CONFORMANCE_PAGE_SIZE",
    "FAKE_COMMITS",
    "GITHUB_COMMITS",
    "LOCAL_APP_TEXT",
    "LOCAL_README_PATH",
    "CountingTransport",
    "FailingTransport",
    "build_local_repository",
    "fake_like_profile",
    "fake_profile",
    "github_profile",
    "head_commits",
    "local_profile",
]
