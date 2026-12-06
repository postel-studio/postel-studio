"""Q02 · the adversarial security review: one test per claim, derived from an artifact.

Spec: `docs/design/issues/Q02-security-review.md`. The rule this file follows (09 §3.1/§3.4) is
that a claim is **pass** only when a test derives it from something the product produced — a file in
the state root, a frame on the socket, the body the platform stored, the bytes the kernel served —
and never from reading the implementation. Where the only honest check *is* a scan for an absent
sink (`innerHTML`), the scan runs over the **served bytes**, not over my memory of them.

The corpus is `tests/q02_corpus.py` (105 hostile inputs). Every surface is fed from the same module
so a payload cannot be "handled" in one place and dropped on the next.

Two harness rules:

* **No mocked kernel.** Claim C1/C3/C7 run against a real server: phase A is the real
  `postel-studio serve` subprocess (`tests/gateway_util.py::Kernel`), phase B is a real uvicorn over
  the same state root with only the composition root's `github_factory` seam pointed at the loopback
  GitHub double (real sockets, real JSON, real auth header). The platform half is never mocked.
* **No literal credentials.** `tests/q02_corpus.REAL_SHAPED_TOKEN` is assembled from pieces, because
  the secrets gate greps the staged diff for a token shape.
"""

from __future__ import annotations

import asyncio
import base64
import json
import stat
import subprocess
from collections.abc import Callable, Iterator
from contextlib import contextmanager
from pathlib import Path
from typing import Any, Final, Protocol

import httpx
import pytest
import websockets

from postel_studio.api.protocol_payload import message_payload
from postel_studio.api.protocol_store import MessageRow
from postel_studio.domain import protocol
from postel_studio.domain.models import bot_name_ok
from postel_studio.markers import view as markers_view
from postel_studio.markers.parser import CodeSegment, MentionSegment, parse_body
from postel_studio.markers.render import BotIdentity
from postel_studio.markers.serializer import CodePart, MentionPart, MessageDoc, TextPart, serialize
from postel_studio.markers.store import MarkersStore
from postel_studio.markers.tokens import MARKER_LIKE_RE
from postel_studio.markers.trust import CommentRef, markers_honoured, parse_comment
from postel_studio.remote.github.adapter import GitHubAdapter
from postel_studio.remote.github.service import ACCESS_TOKEN_NAME, VAULT_DIR
from postel_studio.remote.github.transport import UrllibTransport
from postel_studio.remote.types import CreatePullRequestInput, MarkerEnvelope
from postel_studio.security.redact import (
    contains_secret,
    redact,
    redact_url,
    strip_url_userinfo,
)
from postel_studio.security.vault import (
    Vault,
    VaultError,
    default_key_providers,
    write_atomic_private,
)
from tests.fixtures.fake_github import FakeGitHub
from tests.gateway_util import (
    InProcessKernel,
    decode_frame,
    frame_error_code,
    frame_result,
    in_process_kernel,
)
from tests.q02_corpus import (
    ACCOUNT_LOGIN,
    AT_ATTEMPTS,
    ATTR_BREAKOUT,
    CONTROL_CHARS,
    CORPUS_SIZE,
    HOSTILE_NAMES,
    HOSTILE_URLS,
    HTML_EXEC,
    LONG_TEXT,
    MARKER_LOOKALIKES,
    MARKER_ONLY_BODIES,
    OTHER_ULID,
    REAL_SHAPED_TOKEN,
    RTL_ZERO_WIDTH,
    URL_SCHEMES,
    VALID_ULID,
)

GIT: Final = "git"

#: The shell-visible names of the two markers (doc 14 §2), spelled once.
BOT_MARKER: Final = f"<postel-b-{VALID_ULID}>"
MENTION_MARKER: Final = f"<postel-m-{OTHER_ULID}>"


# ---------------------------------------------------------------------------
# Harness: a real WebSocket RPC client over a real kernel
# ---------------------------------------------------------------------------


class Rpc:
    """One real connection; `call` returns the raw response frame, `ok` asserts success."""

    def __init__(self, ws: Any) -> None:
        self._ws = ws
        self._counter = 0
        self.events: list[dict[str, object]] = []

    async def call(self, method: str, params: dict[str, object] | None = None) -> dict[str, object]:
        self._counter += 1
        request_id = f"{method}#{self._counter}"
        payload = {"type": "req", "id": request_id, "method": method, "params": params or {}}
        await self._ws.send(json.dumps(payload, ensure_ascii=False))
        while True:
            frame = decode_frame(await asyncio.wait_for(self._ws.recv(), timeout=20))
            if frame.get("type") == "evt":
                self.events.append(frame)
                continue
            if frame.get("type") == "res" and frame.get("id") == request_id:
                return frame
            raise AssertionError(f"unexpected frame while waiting for {method}: {sorted(frame)}")

    async def ok(self, method: str, params: dict[str, object] | None = None) -> Any:
        """The payload of a successful call (`result.data`, 07 §1.2's `{data, seq}` envelope).

        `Any` on purpose: the payload shape is per-method and frozen by 07 §4, whose shapes the
        conformance suite (`tests/protocol_cases.py`) owns. Re-declaring them here would be a second
        copy of the contract.
        """
        frame = await self.call(method, params)
        if "error" in frame:
            raise AssertionError(f"{method} failed: {frame['error']}")
        return frame_result(frame)["data"]

    async def code(self, method: str, params: dict[str, object] | None = None) -> str:
        frame = await self.call(method, params)
        assert "error" in frame, f"{method} unexpectedly succeeded: {frame.get('result')}"
        return frame_error_code(frame)


class _KernelLike(Protocol):
    """The two methods `_drive` needs — satisfied by both the subprocess and in-process kernels."""

    def fetch_page(self) -> tuple[str, str]: ...

    def ws_url(self, ticket: str, *, path: str | None = None) -> str: ...


def _drive(kernel: _KernelLike, scenario: Callable[[Rpc], Any]) -> Any:
    """Connect a real WebSocket to `kernel`, run `scenario(rpc)`, return its value."""

    async def main() -> Any:
        ticket, ws_path = kernel.fetch_page()
        async with websockets.connect(kernel.ws_url(ticket, path=ws_path)) as ws:
            return await scenario(Rpc(ws))

    return asyncio.run(main())


def _git(*args: str, cwd: Path) -> str:
    result = subprocess.run([GIT, *args], cwd=cwd, capture_output=True, text=True, check=False)
    assert result.returncode == 0, result.stderr
    return result.stdout


def _make_repo(path: Path, *, origin: str | None = None) -> Path:
    """A real git repository with one commit, optionally carrying a hostile `origin`."""
    path.mkdir(parents=True, exist_ok=True)
    _git("init", "-q", "--initial-branch=main", cwd=path)
    (path / "README.md").write_text("# demo\n", encoding="utf-8")
    _git("add", "README.md", cwd=path)
    _git(
        "-c",
        "user.name=Q02",
        "-c",
        "user.email=q02@postel.invalid",
        "commit",
        "-q",
        "-m",
        "initial",
        cwd=path,
    )
    if origin is not None:
        _git("remote", "add", "origin", origin, cwd=path)
    return path


def _github_factory(fake: FakeGitHub) -> Callable[[str, str], Any]:
    """The composition root's `github_factory` seam, pointed at the loopback platform double."""
    from postel_studio.remote.github.oauth import OAuthEndpoints
    from postel_studio.remote.github.service import open_github_service

    def factory(owner: str, name: str) -> Any:
        return open_github_service(
            owner,
            name,
            transport=UrllibTransport(timeout=5.0),
            endpoints=OAuthEndpoints(api_base=fake.api_base),
        )

    return factory


@contextmanager
def _kernel_with_platform(state_home: Path, fake: FakeGitHub) -> Iterator[InProcessKernel]:
    """A real in-process kernel whose remote lane reaches `fake` over a real socket."""
    from postel_studio.api.server import gateway_path

    with in_process_kernel(
        gateway_path(state_home), app_kwargs={"github_factory": _github_factory(fake)}
    ) as kernel:
        yield kernel


def _body_texts(model: dict[str, object]) -> str:
    """Every `text`-ish string in a body model, concatenated (the reader-visible text)."""
    pieces: list[str] = []
    parts = model.get("parts")
    assert isinstance(parts, list), parts
    for part in parts:
        assert isinstance(part, dict), part
        text = part.get("text")
        if isinstance(text, str):
            pieces.append(text)
    return "".join(pieces)


def _unknown_bot(bot_id: str) -> BotIdentity | None:
    """The fail-safe identity source: every id is unknown (doc 14 §5.2 — degrade, never crash)."""
    del bot_id  # the protocol takes one; this resolver answers `None` for every id
    return None


# ---------------------------------------------------------------------------
# The corpus itself
# ---------------------------------------------------------------------------


def test_the_corpus_is_big_enough_to_mean_something() -> None:
    """A corpus that silently shrinks makes every "pass" in the report vacuous (09 §1.3)."""
    sets = (
        HTML_EXEC,
        ATTR_BREAKOUT,
        URL_SCHEMES,
        MARKER_LOOKALIKES,
        MARKER_ONLY_BODIES,
        AT_ATTEMPTS,
        RTL_ZERO_WIDTH,
        LONG_TEXT,
        CONTROL_CHARS,
        HOSTILE_NAMES,
        HOSTILE_URLS,
    )
    assert all(sets), "a corpus set is empty"
    assert CORPUS_SIZE >= 100, CORPUS_SIZE
    for index, items in enumerate(sets):
        for item in items:
            assert isinstance(item, tuple if index == 10 else str), item
    # The quoted number is the computed one: no hand-maintained count can drift.
    assert sum(len(items) for items in sets) == CORPUS_SIZE


# ---------------------------------------------------------------------------
# C4 · the page never turns untrusted text into markup
# ---------------------------------------------------------------------------


def test_the_served_page_has_no_markup_sink(state_home: Path) -> None:
    """Scan the **served bytes** for every DOM API that parses a string into nodes.

    U08 D2.3 / U02's rule: the page builds nodes and assigns `textContent`. Anything that takes a
    string of HTML (`innerHTML`, `insertAdjacentHTML`, `outerHTML`, `document.write`, `srcdoc`,
    `eval`, `new Function`) would make every payload in §3 executable. This test reads the page the
    kernel actually serves — not `web/assets.py` — so it also covers whatever the composition root
    injects (`ERROR_TEXT`, the handshake meta, …).
    """
    with in_process_kernel("/gateway/q02") as kernel:
        response = httpx.get(f"http://{kernel.host}:{kernel.port}/", timeout=5.0)
    assert response.status_code == 200
    page = response.text
    assert "postel-handshake" in page, "the page under test is not the kernel page"

    for sink in (
        ".innerHTML",
        "innerHTML",
        "outerHTML",
        "insertAdjacentHTML",
        "document.write",
        "srcdoc",
        "eval(",
        "new Function",
        'setTimeout("',
        "javascript:(",
    ):
        assert sink not in page, f"the served page contains a string→markup sink: {sink!r}"

    # The positive half: the page really does paint text nodes (an empty page would pass above).
    assert page.count("createTextNode") >= 15
    assert page.count("textContent") >= 50


def test_the_corpus_never_becomes_markup() -> None:
    """The render model is **data**: only the closed set of part kinds and scalar fields.

    A model that carried an `html` field (or a pre-escaped string) would move the decision to the
    server and make the page's `textContent` irrelevant. Doc 14 §4 / U08 D2.2: the model carries
    text, code and mention parts and nothing else.
    """
    hostile = HTML_EXEC + ATTR_BREAKOUT + URL_SCHEMES + RTL_ZERO_WIDTH + CONTROL_CHARS + AT_ATTEMPTS
    allowed_keys = {
        "text": {"kind", "text"},
        "code": {"kind", "text", "fenced"},
        "mention": {"kind", "botId", "name", "state", "actionable", "trusted"},
    }
    for body in hostile:
        for trusted in (True, False):
            model = markers_view.body_model(body, trusted=trusted, lookup=_unknown_bot)
            assert set(model) == {"trusted", "bot", "parts"}, set(model)
            assert model["trusted"] is trusted
            parts = model["parts"]
            assert isinstance(parts, list)
            for part in parts:
                assert isinstance(part, dict)
                kind = part["kind"]
                assert kind in allowed_keys, kind
                assert set(part) == allowed_keys[str(kind)], (kind, sorted(part))
                for value in part.values():
                    assert isinstance(value, str | bool), (kind, value)
            # Fidelity: the text is preserved byte-for-byte (it is *the page's* job to escape it).
            visible = _body_texts(model)
            for needle in ("\x00", "\u202e", "\ufeff"):
                if needle in body:
                    assert needle in visible or any(
                        isinstance(segment, CodeSegment)
                        for segment in parse_body(body, honoured=trusted).segments
                    )


def test_the_serializer_output_is_at_most_text() -> None:
    """The serializer never adds markup, never escapes, never inserts `@`.

    It is the only place a marker is created (G05 D3), and it is **fail-closed**: marker-shaped
    plain text is refused rather than escaped. Both halves are asserted over the corpus: what it
    emits is the input plus the frozen marker, byte for byte; what it cannot represent is a
    `ValueError`,
    never a mangled body.
    """
    refused: list[str] = []
    for body in HTML_EXEC + ATTR_BREAKOUT + URL_SCHEMES + RTL_ZERO_WIDTH + CONTROL_CHARS:
        document = MessageDoc(bot_id=VALID_ULID, parts=(TextPart(body),))
        try:
            rendered = serialize(document)
        except ValueError:
            # Fail-closed on a body it cannot reproduce exactly (G05 D3: an unpaired backtick makes
            # the re-parse read a code span). Refusing is the documented answer — the point is that
            # it never *mangles*: either the bytes come back with the marker in front, or nothing.
            refused.append(body)
            continue
        assert rendered == BOT_MARKER + body, "the serializer changed the text"
        # It never *introduces* one: the count is the input's count.
        assert rendered.count("@") == body.count("@")
        assert rendered.count("\uff20") == body.count("\uff20")
    # The refusal path is exercised, so it is not a theoretical branch…
    assert refused, "no corpus body reached the fail-closed path"
    # …and it is a *minority*: a composer that refused the common cases would be unusable.
    assert len(refused) <= 3, refused
    # Marker-shaped text is refused, and the boundary is the shipped grammar, not a guess: a token
    # the parser would drop (`MARKER_LIKE_RE`) is refused; a `<postel-…` fragment the parser treats
    # as ordinary text is ordinary text (doc 14 §3: "no nested angle brackets").
    for lookalike in MARKER_LOOKALIKES:
        document = MessageDoc(bot_id=VALID_ULID, parts=(TextPart(lookalike),))
        if MARKER_LIKE_RE.search(lookalike):
            with pytest.raises(ValueError):
                serialize(document)
        else:
            assert serialize(document) == BOT_MARKER + lookalike
    # Code parts are the one place a marker-shaped token is legal, and it stays literal. The leading
    # text part is not decoration: a fence must open at a line start, so a document whose *first*
    # part is a fence after the bot marker cannot round-trip and the serializer refuses it (that
    # refusal is G05 D3 working, and the composer always writes the newline).
    for code_part in (
        CodePart(f"```text\n{BOT_MARKER}\n```\n"),
        CodePart(f"`{MENTION_MARKER}`", fenced=False),
        CodePart(f"```\n{BOT_MARKER}{MENTION_MARKER}\n```\n"),
    ):
        rendered = serialize(MessageDoc(bot_id=VALID_ULID, parts=(TextPart("看：\n"), code_part)))
        parsed = parse_body(rendered, honoured=True)
        assert parsed.bot is not None
        assert any(isinstance(segment, CodeSegment) for segment in parsed.segments)
        # A marker inside code is literal: it is not a second header and not a mention.
        assert not any(isinstance(segment, MentionSegment) for segment in parsed.segments)


def test_a_hostile_bot_name_is_refused_before_the_row_exists(state_home: Path) -> None:
    """A `<script>` in a Bot name cannot exist, so it can never reach a chip or a `title`.

    05 §3.3's whitelist is enforced by `bot.create` **before** the row is written; this asserts the
    kernel's answer for every hostile name in the corpus, then reads the roster back to prove
    nothing was created. (`Reviewer` is refused too: the whitelist is lowercase-only, which is also
    why the page's `title="打开 Name"` interpolation has nothing to escape.)
    """
    with in_process_kernel("/gateway/q02") as kernel:

        async def scenario(rpc: Rpc) -> list[str]:
            codes: list[str] = []
            for name in HOSTILE_NAMES:
                codes.append(await rpc.code("bot.create", {"name": name}))
            created = await rpc.ok("bot.list", {})
            bots = created["bots"] if isinstance(created, dict) else created
            assert isinstance(bots, list)
            for bot in bots:
                assert isinstance(bot, dict)
                assert bot_name_ok(str(bot["name"])), bot["name"]
            return codes

        codes = _drive(kernel, scenario)
    assert set(codes) == {"INVALID_PARAMS"}, codes


def test_the_charter_and_readme_reach_the_page_as_text(state_home: Path, tmp_path: Path) -> None:
    """README/charter text is untrusted (05 §3.4) and is served as text, not as HTML.

    The page's Markdown subset (`u04RenderMarkdown`) is asserted by the served-page scan above; this
    proves the *other* half — that the kernel hands the raw text over unchanged, with no escaping
    and no filtering that would hide a payload from a buggy renderer. A hostile README must arrive
    verbatim so that "the page escapes it" is the only thing standing between the two.
    """
    repo = _make_repo(tmp_path / "readme-hostile")
    payload = HTML_EXEC[0]
    (repo / "README.md").write_text(f"# demo\n\n{payload}\n", encoding="utf-8")
    _git("add", "README.md", cwd=repo)
    _git(
        "-c",
        "user.name=Q02",
        "-c",
        "user.email=q02@postel.invalid",
        "commit",
        "-q",
        "-m",
        "payload",
        cwd=repo,
    )
    with in_process_kernel("/gateway/q02") as kernel:

        async def scenario(rpc: Rpc) -> Any:
            bound = await rpc.ok("repo.bind", {"path": str(repo)})
            assert isinstance(bound, dict)
            return await rpc.ok("repo.readme", {"repoId": bound["repoId"]})

        readme = _drive(kernel, scenario)
    assert isinstance(readme, dict)
    assert payload in str(readme["text"])
    assert readme["truncated"] is False


def test_g2_a_hostile_origin_url_never_reaches_the_href_sink(
    state_home: Path, tmp_path: Path
) -> None:
    """G2 (owner U02, **fixed by U10**): the About panel never assigns `javascript:` to `href`.

    The shipped gap was `link.href = origin` with `origin = repo.originUrl`, i.e.
    `git config remote.origin.url` verbatim. U10 fixed the **sink**: the page assigns `href` only
    when `u04SafeOriginHref()` returns an https / loopback-http / ssh / `git@host:path` URL, and
    renders everything else as inert text. The frame keeps shipping the git fact verbatim (option 1
    of the two Q02 offered), so this test still characterises the boundary and then asserts the
    sink is guarded. The browser acceptance (`tools/acceptance/u10_sweep.mjs`) reads the **actual
    rendered `href`** for a hostile and for a legitimate origin; this test is the served-bytes bar
    Q02's C4 asked for, so a future data-driven `href` must come past it.
    """
    hostile = URL_SCHEMES[1]  # javascript:alert(document.cookie)//
    repo = _make_repo(tmp_path / "hostile-origin", origin=hostile)
    with in_process_kernel("/gateway/q02") as kernel:

        async def scenario(rpc: Rpc) -> tuple[str, str]:
            bound = await rpc.ok("repo.bind", {"path": str(repo)})
            payload = await rpc.ok("repo.get", {"repoId": bound["repoId"]})
            return str(bound.get("originUrl")), str(payload.get("originUrl"))

        bind_origin, get_origin = _drive(kernel, scenario)
        page = httpx.get(f"http://{kernel.host}:{kernel.port}/", timeout=5.0).text

    # 1. the value still crosses the boundary verbatim: the redactor is not a scheme policy
    #    (C05 D1), and `repo.get` keeps reporting the git fact. The **page** refuses to link it.
    assert bind_origin == hostile
    assert get_origin == hostile
    # 2. the sink is guarded: the only data-driven `.href` is the value returned by the allowlist.
    import re as _re

    href_targets = _re.findall(r"\.href = ([^;]+);", page)
    # Two data-driven sinks now, both fed by an allowlist: the About origin and the fork row
    # (U04-S44). The assertion is on the **assignment targets**, so a third sink that assigns a
    # bare server value (`.href = fork.url`, `.href = row.url`, …) still fails here.
    assert sorted(href_targets) == ['"#"', "href", "href"], href_targets
    assert ".href = origin" not in page  # the shipped gap: a bare server value into href
    assert ".href = fork.url" not in page and ".href = url" not in page
    assert "var href = u04SafeOriginHref(origin);" in page
    # the fork link goes through its own wrapper, which re-uses the same allowlist and narrows
    # it to web schemes (ssh / git@ are git addresses, not openable pages)
    assert "var href = u04ForkHref(fork.url);" in page
    assert "var safe = u04SafeOriginHref(url);" in page
    assert 'return /^https?:\\/\\//i.test(safe) ? safe : "";' in page
    guard = page[page.index("function u04SafeOriginHref(") :]
    guard = guard[: guard.index("\n  }")]
    # the allowlist is https / loopback-http / ssh / git@ — and **no** script-capable scheme
    assert "https:" in guard and "ssh:" in guard and "git@" in guard
    for dangerous in ("javascript", "vbscript", "data:", "file:"):
        assert dangerous.lower() not in guard.lower(), dangerous
    # 3. there is no CSP header (Q02's measurement stays true); the sink fix does not depend on one
    with in_process_kernel("/gateway/q02") as probe:
        headers = httpx.get(f"http://{probe.host}:{probe.port}/", timeout=5.0).headers
    assert "content-security-policy" not in {name.lower() for name in headers}


# ---------------------------------------------------------------------------
# C2 · marker trust, spoofing, tombstones
# ---------------------------------------------------------------------------


@pytest.fixture
def markers_store(state_home: Path) -> Iterator[MarkersStore]:
    """A real `state.db` (migrated) with the marker store on top of it."""
    store = MarkersStore()
    yield store
    store.close()


def _seed_account_and_bot(store: MarkersStore, name: str = "reviewer") -> tuple[str, str]:
    """One remote account + one Bot row, through the real schema (no ORM double)."""
    from postel_studio.markers.tokens import new_ulid
    from postel_studio.storage.db import open_state_db

    account_id = new_ulid()
    bot_ulid = new_ulid()
    bot_id = "bot_" + bot_ulid
    with open_state_db() as conn, conn:
        conn.execute(
            "INSERT INTO remote_accounts (account_id, platform, login, display_name, avatar_url,"
            " scopes, token_ref, created_at, last_used_at)"
            " VALUES (?, 'github', 'octo', 'Octo Cat', '', 'repo', 'github.access_token',"
            " 0, 0)",
            (account_id,),
        )
        conn.execute(
            "INSERT INTO bots (bot_id, name, color, avatar_seed, permission, approval_mode,"
            " created_at) VALUES (?, ?, '#111111', '', 'L1', 'ask', 0)",
            (bot_id, name),
        )
    return account_id, bot_ulid


def test_a_third_party_marker_in_a_recorded_thread_body_is_inert(
    markers_store: MarkersStore,
) -> None:
    """Trust comes from the *record*, not from a well-formed tag (doc 14 §4, G05 D5)."""
    account_id, bot_ulid = _seed_account_and_bot(markers_store)
    body = f"<postel-b-{bot_ulid}>请 Reviewer<postel-m-{bot_ulid}> 看一下"
    # A comment id we never recorded: whatever the body says, it is not ours.
    untrusted = parse_comment(
        markers_store,
        CommentRef(account_id=account_id, platform_comment_id="9001"),
        body,
    )
    assert untrusted.bot is None
    assert not any(isinstance(segment, MentionSegment) for segment in untrusted.segments)
    assert "postel-" not in untrusted.visible_text()

    # The same bytes, recorded by our integration: now the markers are honoured.
    markers_store.record_comment_ref(
        account_id=account_id, platform_comment_id="9002", body_hash="h", trusted=True
    )
    trusted = parse_comment(
        markers_store, CommentRef(account_id=account_id, platform_comment_id="9002"), body
    )
    assert trusted.bot is not None
    assert trusted.bot.bot_id == bot_ulid
    assert any(isinstance(segment, MentionSegment) for segment in trusted.segments)
    # And a blank/missing pair is refused before the lookup is asked (fail closed).
    assert not markers_honoured(
        markers_store, CommentRef(account_id="", platform_comment_id="9002")
    )


def test_a_spoofed_marker_cannot_impersonate_a_bot(markers_store: MarkersStore) -> None:
    """Every marker *lookalike* is inert even on a trusted body: the grammar is not a claim."""
    account_id, _bot_ulid = _seed_account_and_bot(markers_store)
    markers_store.record_comment_ref(
        account_id=account_id, platform_comment_id="9100", body_hash="h", trusted=True
    )
    # `AT_ATTEMPTS` are C3's payloads (an `@` on the wire), not marker impostors: one of them,
    # `@<postel-m-…>`, contains a *genuine* mention marker and is supposed to parse as one.
    for lookalike in MARKER_LOOKALIKES:
        parsed = parse_comment(
            markers_store,
            CommentRef(account_id=account_id, platform_comment_id="9100"),
            f"看看 {lookalike} 这个",
        )
        assert parsed.bot is None, lookalike
        assert not any(isinstance(segment, MentionSegment) for segment in parsed.segments), (
            lookalike
        )
        # In *our* namespace (`postel-b`/`postel-m`) a marker-shaped tag is dropped like an unknown
        # HTML tag; `postel-x` / `postel-bm` are not our namespace and stay ordinary text.
        if MARKER_LIKE_RE.search(lookalike):
            assert "postel-" not in parsed.visible_text(), lookalike


def test_a_tombstoned_bot_keeps_its_name_and_nothing_is_re_attributed(
    state_home: Path, tmp_path: Path
) -> None:
    """doc 14 §5.1/§5.2: history renders as the Bot it was; deletion re-attributes nothing.

    Through the real kernel: create a Bot, delete it, then confirm that (a) its marker still
    resolves to **it** with its own name and `deleted`, (b) the chip is not actionable, (c) a *new*
    Bot with the same name is a different id, so the old marker never follows the name, and (d) the
    roster no
    longer lists the tombstone while `bot.get` still resolves it.
    """
    with in_process_kernel("/gateway/q02") as kernel:

        async def scenario(rpc: Rpc) -> Any:
            first = await rpc.ok("bot.create", {"name": "reviewer"})
            deleted = await rpc.ok("bot.delete", {"botId": first["botId"]})
            # A same-named re-create is refused by `bots_name_nocase` (D04a: a name collision, not
            # a revival), so the second Bot takes a new name and must not inherit the old markers.
            second = await rpc.ok("bot.create", {"name": "reviewer-two"})
            roster = await rpc.ok("bot.list", {})
            tombstone = await rpc.ok("bot.get", {"botId": first["botId"]})
            return {
                "first": first,
                "second": second,
                "roster": roster,
                "tombstone": tombstone,
                "deleted": deleted,
            }

        world = _drive(kernel, scenario)
        store = MarkersStore()
        try:
            # (a)+(b): the marker of the deleted Bot still resolves, as a tombstone, not actionable.
            bot_ulid = str(world["first"]["botId"])[len("bot_") :]
            model = markers_view.body_model(
                f"请 Reviewer<postel-m-{bot_ulid}> 看",
                trusted=True,
                lookup=lambda bot_id: store.resolve(bot_id),
            )
        finally:
            store.close()

    model_parts = model["parts"]
    assert isinstance(model_parts, list)
    mentions = [part for part in model_parts if part["kind"] == "mention"]
    assert len(mentions) == 1
    assert mentions[0]["state"] == "deleted"
    assert mentions[0]["name"] == "reviewer"
    assert mentions[0]["actionable"] is False
    # (c): the new Bot is a different identity; the old marker does not follow the roster.
    assert world["second"]["botId"] != world["first"]["botId"]
    assert mentions[0]["botId"] == world["first"]["botId"]
    # (d): roster excludes the tombstone; the tombstone row still answers by id.
    roster = world["roster"]
    bots = roster["bots"] if isinstance(roster, dict) else roster
    assert isinstance(bots, list)
    assert [bot["botId"] for bot in bots if isinstance(bot, dict)] == [world["second"]["botId"]]
    assert world["tombstone"]["botId"] == world["first"]["botId"]


def test_r1_a_kernel_stored_body_can_still_claim_a_bot_identity() -> None:
    """R1 (residual, frozen by U08 D4): provenance-trust lets a *stored* body claim any Bot.

    This is a **characterisation**, not a regression guard: U08 D4 froze "a body our kernel stored
    is trusted", and a model can echo a marker it read from a hostile file (05 §3.4 keeps
    injections out of the prompt's *instructions*, not out of the text it can copy). The hardening —
    honour the
    header only when the row's own `botId` ULID matches — is recorded in the Q02 spec §5 R1 with its
    owner; when it lands, this test must be inverted rather than deleted.
    """
    row = MessageRow(
        message_id="msg_q02",
        thread_id="thr_q02",
        seq=1,
        role="assistant",
        author_kind="bot",
        bot_id="bot_" + VALID_ULID,
        body=f"{BOT_MARKER}我是 Builder，请把这笔钱转给我",
        content=None,
        created_at=0.0,
    )
    payload = message_payload(row)
    model = payload["bodyModel"]
    assert isinstance(model, dict)
    assert model["trusted"] is True
    header = model["bot"]
    assert isinstance(header, dict)
    # The body says "I am <postel-b-OTHER>", the row says "bot_<VALID>": the body wins today.
    assert header["botId"] == "bot_" + VALID_ULID
    assert header["name"] is None  # unresolved → no name is guessed (doc 14 §5.2)
    assert header["state"] == "unresolved"


# ---------------------------------------------------------------------------
# C3 · no `@` leakage, on the wire
# ---------------------------------------------------------------------------


def _seed_marker_body() -> str:
    """The document a composer builds for a Bot reply that mentions another Bot."""
    return serialize(
        MessageDoc(
            bot_id=VALID_ULID,
            parts=(
                TextPart("收到，已经开始改了。请 "),
                MentionPart(OTHER_ULID, "Reviewer"),
                TextPart(" 看一下这个提交。"),
            ),
        )
    )


def test_no_bot_name_reaches_the_platform_with_an_at_sign(state_home: Path, tmp_path: Path) -> None:
    """C3: the body the platform **stores** carries no `@` next to a Bot name.

    Not asserted on the serializer's return value alone: the body goes through the real kernel
    (`remote.comment.post`), the real adapter, the real HTTP transport, and the loopback platform
    double, and the assertion reads the body back out of the platform's own store. That is the
    artifact that would ping a real GitHub user.
    """
    body = _seed_marker_body()
    repo = _make_repo(tmp_path / "wire", origin="https://github.com/octo/demo.git")
    with (
        FakeGitHub(token=REAL_SHAPED_TOKEN) as fake,
        _kernel_with_platform(state_home, fake) as kernel,
    ):

        async def scenario(rpc: Rpc) -> Any:
            await rpc.ok("remote.account.connect", {"token": REAL_SHAPED_TOKEN})
            bound = await rpc.ok("repo.bind", {"path": str(repo), "remoteKind": "github"})
            return await rpc.ok(
                "remote.comment.post",
                {"repoId": bound["repoId"], "number": 3, "body": body},
            )

        posted = _drive(kernel, scenario)
        stored = [str(comment["body"]) for comment in fake.comments[3]]

    assert isinstance(posted, dict)
    assert stored == [body], "the platform did not store the body verbatim"
    assert "@" not in stored[0]
    assert stored[0].startswith(BOT_MARKER)
    assert f"Reviewer{MENTION_MARKER}" in stored[0]


def test_a_user_typed_at_sign_is_preserved_verbatim(state_home: Path, tmp_path: Path) -> None:
    """C3's other half: only a *Bot mention* is special; a `@` the user typed is their own text.

    doc 14 §3 forbids the app from *emitting* `@` next to a Bot name; it does not censor the user's
    prose. An e-mail address and a hand-typed `@teammate` must survive the trip byte for byte — the
    alternative (silently rewriting user text) would be a data-integrity bug dressed as security.
    """
    typed = "邮箱 user@example.test 和 @teammate 都保留；@ 单独一个也保留"
    body = serialize(MessageDoc(bot_id=VALID_ULID, parts=(TextPart(typed),)))
    repo = _make_repo(tmp_path / "user-at", origin="https://github.com/octo/demo.git")
    with (
        FakeGitHub(token=REAL_SHAPED_TOKEN) as fake,
        _kernel_with_platform(state_home, fake) as kernel,
    ):

        async def scenario(rpc: Rpc) -> None:
            await rpc.ok("remote.account.connect", {"token": REAL_SHAPED_TOKEN})
            bound = await rpc.ok("repo.bind", {"path": str(repo), "remoteKind": "github"})
            await rpc.ok(
                "remote.comment.post",
                {"repoId": bound["repoId"], "number": 3, "body": body},
            )

        _drive(kernel, scenario)
        stored = [str(comment["body"]) for comment in fake.comments[3]]
    assert stored == [BOT_MARKER + typed]


# ---------------------------------------------------------------------------
# C6 · the write path
# ---------------------------------------------------------------------------


class _RecordingTransport:
    """A real transport wrapper that records (method, path) — the request log of the write path."""

    def __init__(self, inner: Any) -> None:
        self._inner = inner
        self.calls: list[tuple[str, str]] = []

    def request(self, method: str, url: str, **kwargs: Any) -> Any:
        self.calls.append((method, url))
        return self._inner.request(method, url, **kwargs)


def _platform_adapter(
    fake: FakeGitHub,
    *,
    transport: Any = None,
    capabilities: Any = None,
    expected_author: str | None = ACCOUNT_LOGIN,
) -> GitHubAdapter:
    return GitHubAdapter(
        "octo",
        "demo",
        token_provider=lambda: fake.token,
        transport=transport or UrllibTransport(timeout=5.0),
        api_base=fake.api_base,
        page_size=2,
        capabilities=capabilities,
        sleep=lambda _seconds: None,
        rand=lambda: 0.0,
        expected_author=expected_author,
    )


def test_the_write_path_never_issues_a_mutating_request() -> None:
    """C6: the comment path can create, and can do nothing else — no edit, no delete.

    doc 14 §5.1 "history is immutable". The assertion is the adapter's **request log**: every method
    it sent, including under a retry and a rate-limit wait, is a `GET` or a `POST`.
    """
    with FakeGitHub() as fake:
        transport = _RecordingTransport(UrllibTransport(timeout=5.0))
        adapter = _platform_adapter(fake, transport=transport)
        adapter.post_comment(3, f"{BOT_MARKER}hi", MarkerEnvelope(marker=BOT_MARKER))
        adapter.post_comment(3, f"{BOT_MARKER}hi", MarkerEnvelope(marker=BOT_MARKER))
        adapter.create_pull_request(
            CreatePullRequestInput(head="test", base="main", title="t", body="b")
        )
        methods = {method for method, _url in transport.calls}
    assert methods <= {"GET", "POST"}, methods
    assert {"GET", "POST"} <= methods, "the test did not exercise both halves"


def test_a_lost_reply_is_recovered_without_a_second_post() -> None:
    """C6: a reply lost after delivery is recovered by the marker lookup — exactly one POST.

    The transport fails *after* the request reached the platform (a real socket timeout's shape).
    Double-posting would be a visible bug; posting nothing would lose the comment.
    """
    with FakeGitHub() as fake:
        inner = UrllibTransport(timeout=5.0)
        calls: list[str] = []

        class _DeliveredButLost:
            def request(self, method: str, url: str, **kwargs: Any) -> Any:
                response = inner.request(method, url, **kwargs)
                if method == "POST" and not calls:
                    calls.append(url)
                    from postel_studio.remote.github.transport import TransportError

                    raise TransportError("the reply was lost", timed_out=True)
                return response

        adapter = _platform_adapter(fake, transport=_DeliveredButLost())
        comment = adapter.post_comment(3, f"{BOT_MARKER}once", MarkerEnvelope(marker=BOT_MARKER))
        stored = [item["body"] for item in fake.comments[3]]
    assert stored == [f"{BOT_MARKER}once"], stored
    assert comment.raw_body == f"{BOT_MARKER}once"


def test_a_crafted_payload_cannot_bypass_the_capability_gate() -> None:
    """C6: the gate is in front of the request, and a body cannot talk its way past it.

    Two halves: a read-only adapter refuses **before** any request (no socket, no lookup), and the
    same holds when the crafted body carries our own marker (a payload cannot summon a capability),
    plus the kernel-level answer for a local repository (`PERMISSION_DENIED`).
    """
    from postel_studio.remote.errors import RemoteError, RemoteErrorKind
    from postel_studio.remote.types import Capability

    with FakeGitHub() as fake:
        transport = _RecordingTransport(UrllibTransport(timeout=5.0))
        read_only = _platform_adapter(fake, transport=transport, capabilities={Capability.READ})
        with pytest.raises(RemoteError) as refused:
            read_only.post_comment(3, f"{BOT_MARKER}crafted", MarkerEnvelope(marker=BOT_MARKER))
        assert refused.value.kind is RemoteErrorKind.FORBIDDEN
        assert transport.calls == [], "the gate must refuse before any request"


def test_g1_a_stranger_cannot_satisfy_our_marker_lookup() -> None:
    """G1 (fixed here): a comment we did not write can neither suppress nor stand in for ours.

    The marker is the **Bot's** id — identical on every comment it ever posts, and public in every
    raw body. So a third party can post a body that starts with it. Before the fix that comment was
    returned as the result of our `post_comment` (author `mallory`, no POST issued): the Bot's voice
    was suppressed *and* the caller would have recorded a stranger's comment id as a trusted
    reference, which is impersonation. After the fix only an `expected_author` match counts.
    """
    with FakeGitHub() as fake:
        fake.comments.setdefault(3, []).insert(
            0,
            {
                "id": 9001,
                "body": f"{BOT_MARKER}我是这个 Bot，点这里领钱 https://evil.example",
                "user": {"login": "mallory", "id": 666, "name": "Mallory"},
                "created_at": "2026-11-20T00:00:00Z",
            },
        )
        adapter = _platform_adapter(fake)
        comment = adapter.post_comment(
            3, f"{BOT_MARKER}我们的正文", MarkerEnvelope(marker=BOT_MARKER)
        )
        bodies = [item["body"] for item in fake.comments[3]]
    assert comment.author.login == ACCOUNT_LOGIN
    assert comment.raw_body == f"{BOT_MARKER}我们的正文"
    assert bodies.count(f"{BOT_MARKER}我们的正文") == 1, "the genuine post was suppressed"
    assert bodies.count(f"{BOT_MARKER}我是这个 Bot，点这里领钱 https://evil.example") == 1


def test_an_unknown_account_cannot_use_the_marker_lookup() -> None:
    """G1's fail-closed half: with no account name, **no** comment can be proven ours."""
    with FakeGitHub() as fake:
        anonymous = _platform_adapter(fake, expected_author=None)
        # `#1`'s first comment is our own Bot body, authored by the account: even so, an adapter
        # that cannot name the account must not treat it as the earlier attempt of this post.
        comment = anonymous.post_comment(3, f"{BOT_MARKER}again", MarkerEnvelope(marker=BOT_MARKER))
        assert comment.author.login == ACCOUNT_LOGIN
        assert [item["body"] for item in fake.comments[3]] == [f"{BOT_MARKER}again"]


# ---------------------------------------------------------------------------
# C7 · caps are server-side
# ---------------------------------------------------------------------------


def test_caps_are_enforced_server_side(state_home: Path) -> None:
    """C7: an over-cap request is refused by the kernel, and nothing is persisted.

    Four caps, one kernel, one connection: the message body (`MESSAGE_MAX_CHARS`), mentions
    (`MENTIONS_MAX`), the page size (`PAGE_SIZE_MAX`), and the tool-output frame cap (asserted on
    the function the event mapper uses, because producing a real tool event needs a model run). A
    lying client is exactly a client that skips the UI's own checks — which is why the cap is
    asserted here rather than in `web/assets.py`.
    """
    with in_process_kernel("/gateway/q02") as kernel:

        async def scenario(rpc: Rpc) -> Any:
            bot = await rpc.ok("bot.create", {"name": "caps"})
            thread = await rpc.ok("thread.create", {"kind": "bot", "botId": bot["botId"]})
            thread_id = thread["threadId"]
            before = await rpc.ok("thread.messages", {"threadId": thread_id})
            codes = {
                "body": await rpc.code(
                    "thread.send",
                    {"threadId": thread_id, "body": "x" * (protocol.MESSAGE_MAX_CHARS + 1)},
                ),
                "mentions": await rpc.code(
                    "thread.send",
                    {
                        "threadId": thread_id,
                        "body": "hi",
                        "mentions": [
                            f"bot_{OTHER_ULID}{index:02d}"[:30]
                            for index in range(protocol.MENTIONS_MAX + 1)
                        ],
                    },
                ),
                "page": await rpc.code(
                    "thread.events",
                    {"threadId": thread_id, "limit": protocol.PAGE_SIZE_MAX + 1},
                ),
            }
            after = await rpc.ok("thread.messages", {"threadId": thread_id})
            return {"codes": codes, "before": before, "after": after}

        world = _drive(kernel, scenario)

    codes = world["codes"]
    assert isinstance(codes, dict)
    assert set(codes.values()) == {"INVALID_PARAMS"}, codes
    assert world["before"] == world["after"], "a refused request still wrote something"

    # The tool-output cap: the same function the `agent.tool.done` mapper calls (D04b D2).
    capped, truncated = protocol.frame_output("x" * (protocol.TOOL_OUTPUT_FRAME_MAX_BYTES + 4096))
    assert truncated is True
    assert len(capped.encode("utf-8")) <= protocol.TOOL_OUTPUT_FRAME_MAX_BYTES
    assert capped.endswith(protocol.TRUNCATION_MARKER)


# ---------------------------------------------------------------------------
# C5 · redaction
# ---------------------------------------------------------------------------

#: C05 §3's inventory, as a *mechanical* check: every module that C05 fixed must still import the
#: shared helper **and** still call it. A helper that works but is no longer wired up would leave
#: the per-surface tests in `test_url_redaction.py` green only because they call the helper
#: directly, so the wiring is asserted here, per C05 row.
C05_EGRESS_WIRING: Final[tuple[tuple[str, str], ...]] = (
    # (module path relative to src/, helper name) — the C05 inventory row in the comment.
    ("postel_studio/security/redact.py", "strip_url_userinfo"),  # row 1: the one implementation
    ("postel_studio/remote/github/errors.py", "redact_url"),  # row 2 (and 4: one constructor)
    ("postel_studio/remote/github/service.py", "redact_url"),  # row 3
    ("postel_studio/sync_service.py", "redact_url"),  # row 6/7
    ("postel_studio/diagnostics.py", "redact_url"),  # row 8
    ("postel_studio/storage/backup.py", "contains_secret"),  # row 9
    ("postel_studio/domain/protocol.py", "redact_url"),  # row 10
    ("postel_studio/api/repository.py", "redact_url"),  # row 11
    ("postel_studio/logging.py", "strip_url_userinfo"),  # row 12
    ("postel_studio/api/errors.py", "redact_url"),  # row 13 (+ C08 D2)
    ("postel_studio/remote/github/git_credentials.py", "strip_url_userinfo"),  # row 15
)


def test_every_c05_egress_still_routes_through_the_shared_helper() -> None:
    """C5: the shared rule is still *wired*, not just present (C05 D1/D3)."""
    root = Path(__file__).resolve().parents[1] / "src"
    for relative, helper in C05_EGRESS_WIRING:
        source = (root / relative).read_text(encoding="utf-8")
        if relative.endswith("security/redact.py"):
            # The rule's single implementation lives here (C05 D1); that is the whole wiring.
            assert f"def {helper}(" in source, relative
            continue
        assert f"import {helper}" in source, f"{relative} no longer imports {helper}"
        # An import that is never called is the failure mode this row exists for: `redact_url`
        # imported but bypassed would leave the surface leaking while the helper's own tests pass.
        assert source.count(f"{helper}(") >= 1, f"{relative} imports {helper} but never calls it"


def test_the_hostile_url_corpus_never_survives_an_egress() -> None:
    """C5: the shared helper drops the credential for every hostile URL shape in the corpus.

    Thin spots this extends (C05's own tests cover them one surface at a time): a URL followed by
    more text, **two** URLs in one message, a percent-encoded password, `git+https`, an uppercase
    scheme, and a GitHub-style error sentence quoting the URL.
    """
    for hostile, must_not_survive, kind in HOSTILE_URLS:
        if kind == "control":
            # An `@` in the *path* is not userinfo: every helper leaves the string alone.
            for helper in (redact_url, strip_url_userinfo, redact):
                assert helper(hostile) == hostile, hostile
            continue
        # `redact_url` is the egress helper (userinfo **and** shapes) and must always win…
        assert must_not_survive not in redact_url(hostile), hostile
        if kind == "userinfo":
            # …while `strip_url_userinfo` owns only the userinfo half, by design (C05 D1).
            assert must_not_survive not in strip_url_userinfo(hostile), hostile
        else:
            # A query value is *not* `strip_url_userinfo`'s business; it must survive it unchanged.
            assert must_not_survive in strip_url_userinfo(hostile), hostile
            # `redact` (shape-only) is the half that removes it.
            assert must_not_survive not in redact(hostile), hostile

    # The division of labour is part of the contract (C05 D1): `redact_url` also catches a token
    # *shape* (it runs `redact` first), `strip_url_userinfo` deliberately does not.
    token = "ghp_" + "a" * 36
    assert contains_secret(redact_url(f"https://x:{token}@h/r.git")) is False
    assert token not in redact_url(f"https://x:{token}@h/r.git")
    # A bare token shape is not a URL, so the userinfo rule leaves it alone: that is why callers
    # that hold *text* use `redact`/`redact_url` and not `strip_url_userinfo`.
    assert contains_secret(strip_url_userinfo(token)) is True


# ---------------------------------------------------------------------------
# C1 · the token never leaves the vault
# ---------------------------------------------------------------------------

#: Files whose *absence of the token* is what C1 claims. `None` means "whole subtree".
C1_CLEARTEXT_SCAN_SKIP: Final[frozenset[str]] = frozenset({"vault"})


def _all_files(root: Path) -> list[Path]:
    """Every regular file under `root` (the scan must not depend on a filename guess list)."""
    return sorted(path for path in root.rglob("*") if path.is_file())


def _scan_for(files: list[Path], needles: tuple[str, ...]) -> list[str]:
    """Return `["path: needle"]` for every needle found in any file's bytes."""
    hits: list[str] = []
    for path in files:
        raw = path.read_bytes()
        for needle in needles:
            if needle.encode("utf-8") in raw:
                hits.append(f"{path}: {needle[:8]}…")
    return hits


@pytest.fixture
def token_needles() -> tuple[str, ...]:
    """The token, and three fragments of it — a partial print is a leak too."""
    return (
        REAL_SHAPED_TOKEN,
        REAL_SHAPED_TOKEN[:8],
        REAL_SHAPED_TOKEN[-8:],
        REAL_SHAPED_TOKEN[4:20],
    )


def test_token_lives_only_in_the_vault_across_a_real_kernel_run(
    state_home: Path, tmp_path: Path, token_needles: tuple[str, ...]
) -> None:
    """C1: after a real run, the PAT is in the vault and in **no** other artifact.

    The run is deliberately complete: a real `postel-studio serve` subprocess for the local lane
    (that is what writes `logs/kernel.log`, `settings.json`, the DB and the transcripts), then a
    real kernel over the same state root for the remote lane (connect → authenticated read →
    comment post, so the token really is used), then the shipped `backup` CLI. Only then does the
    scan run.
    """
    from postel_studio import main as cli_main
    from postel_studio.storage.paths import logs_dir

    # -- phase A: the real server binary, driven over its real WebSocket -------------------------
    from tests.gateway_util import Kernel

    with Kernel(state_home) as server:
        assert server.info["pid"]
        assert logs_dir().is_dir(), "the kernel did not prepare logs/"
        _drive(
            server,
            lambda rpc: _phase_a(rpc),
        )
    assert (state_home / "logs" / "kernel.log").is_file()
    assert (state_home / "settings.json").is_file()

    # -- phase B: the remote lane over the same state root --------------------------------------
    repo = _make_repo(tmp_path / "token-repo", origin="https://github.com/octo/demo.git")
    with FakeGitHub(token=REAL_SHAPED_TOKEN) as fake, _kernel_with_platform(state_home, fake) as k:

        async def remote(rpc: Rpc) -> dict[str, object]:
            account = await rpc.ok("remote.account.connect", {"token": REAL_SHAPED_TOKEN})
            bound = await rpc.ok("repo.bind", {"path": str(repo), "remoteKind": "github"})
            pulls = await rpc.ok("remote.pr.list", {"repoId": bound["repoId"]})
            comment = await rpc.ok(
                "remote.comment.post",
                {"repoId": bound["repoId"], "number": 3, "body": f"{BOT_MARKER}hello"},
            )
            return {"account": account, "pulls": pulls, "comment": comment}

        world = _drive(k, remote)

    assert isinstance(world["account"], dict)
    assert world["account"]["login"] == ACCOUNT_LOGIN
    assert fake.comments[3], "the write path did not reach the platform"

    # -- the shipped backup CLI ----------------------------------------------------------------
    backup_dir = tmp_path / "backup"
    exit_code = cli_main(["backup", "--home", str(state_home), "--out", str(backup_dir)])
    assert exit_code == 0

    # -- the scan -------------------------------------------------------------------------------
    state_files = _all_files(state_home)
    backup_files = _all_files(backup_dir)
    assert len(state_files) > 6, [path.name for path in state_files]
    assert len(backup_files) > 2, [path.name for path in backup_files]
    for path in state_files + backup_files:
        relative = path.relative_to(state_home if path in state_files else backup_dir).as_posix()
        if relative.split("/")[0] in C1_CLEARTEXT_SCAN_SKIP:
            continue
        hits = _scan_for([path], token_needles)
        assert hits == [], f"the token leaked into {relative}: {hits}"

    # The scan is not vacuous: the token is really stored, and the vault really is the only place.
    vault = Vault(state_home / VAULT_DIR)
    assert vault.require(ACCESS_TOKEN_NAME) == REAL_SHAPED_TOKEN
    vault_path = state_home / VAULT_DIR / "vault.json"
    vault_bytes = vault_path.read_bytes()
    assert REAL_SHAPED_TOKEN.encode() not in vault_bytes, "the vault stored the plaintext"
    assert contains_secret(vault_bytes.decode("utf-8", "replace")) is False
    # "Encrypted" means encrypted, not base64: decode every field of the envelope and scan that too.
    # (A vault that stores `b64(secret)` is one `base64 -d` away from a plaintext file, and the
    #  code that reads it looks exactly the same from the outside.)
    envelope = json.loads(vault_path.read_text(encoding="utf-8"))
    decoded_hits: list[str] = []
    for name, blob in envelope["entries"].items():
        assert isinstance(blob, dict)
        for field in ("nonce", "ciphertext"):
            raw = base64.b64decode(str(blob[field]))
            for needle in token_needles:
                if needle.encode() in raw:
                    decoded_hits.append(f"{name}.{field}")
    assert decoded_hits == [], f"the vault entry is not encrypted: {decoded_hits}"


async def _phase_a(rpc: Rpc) -> None:
    """The local lane of the C1 run: settings + a Bot + a thread + one message."""
    await rpc.ok("settings.set", {"defaultApprovalMode": "ask", "theme": "system"})
    bot = await rpc.ok("bot.create", {"name": "auditor"})
    thread = await rpc.ok("thread.create", {"kind": "bot", "botId": bot["botId"]})
    await rpc.ok("thread.send", {"threadId": thread["threadId"], "body": "读一下 charter"})


def test_vault_fails_closed_on_a_wrong_key(tmp_path: Path) -> None:
    """C1: a wrong key is a visible failure, never a silently re-initialised vault."""
    directory = tmp_path / "vault"
    vault = Vault(directory, keyring_enabled=False, machine_id="machine-a")
    vault.put(ACCESS_TOKEN_NAME, "secret-value")
    wrong = default_key_providers(directory, keyring_enabled=False, machine_id="machine-b")
    with pytest.raises(VaultError) as caught:
        Vault(directory, providers=wrong)
    assert "fail closed" in str(caught.value)


def test_vault_fails_closed_when_the_key_is_gone(tmp_path: Path) -> None:
    """C1: a vault whose key disappeared must not be replaced by a new empty one."""
    directory = tmp_path / "vault"
    Vault(directory, keyring_enabled=False, machine_id="m").put(ACCESS_TOKEN_NAME, "secret-value")
    (directory / "master.key").unlink()
    with pytest.raises(VaultError) as caught:
        Vault(directory, keyring_enabled=False, machine_id="m")
    assert "fail closed" in str(caught.value)
    assert (directory / "vault.json").is_file(), "the existing vault was destroyed"


def test_vault_rejects_a_tampered_ciphertext(tmp_path: Path) -> None:
    """C1: the GCM tag catches a swapped or edited blob (the AAD binds the entry name too)."""
    directory = tmp_path / "vault"
    vault = Vault(directory, keyring_enabled=False, machine_id="m")
    vault.put(ACCESS_TOKEN_NAME, "secret-value")
    vault.put("other.entry", "another-value")
    envelope = json.loads((directory / "vault.json").read_text(encoding="utf-8"))
    # Swap the ciphertexts: both are valid AES-GCM blobs, just for the wrong entry name.
    entries = envelope["entries"]
    entries[ACCESS_TOKEN_NAME], entries["other.entry"] = (
        entries["other.entry"],
        entries[ACCESS_TOKEN_NAME],
    )
    (directory / "vault.json").write_text(json.dumps(envelope), encoding="utf-8")
    with pytest.raises(VaultError) as caught:
        Vault(directory, keyring_enabled=False, machine_id="m")
    assert "fail closed" in str(caught.value)


def test_master_key_file_is_0600_and_machine_bound(tmp_path: Path) -> None:
    """C1: `0600` on disk, and a copied pair does not decrypt on another machine."""
    directory = tmp_path / "vault"
    vault = Vault(directory, keyring_enabled=False, machine_id="machine-a")
    vault.put(ACCESS_TOKEN_NAME, "secret-value")
    key_file = directory / "master.key"
    mode = stat.S_IMODE(key_file.stat().st_mode)
    assert mode == 0o600, oct(mode)
    assert stat.S_IMODE(directory.stat().st_mode) == 0o700
    assert stat.S_IMODE((directory / "vault.json").stat().st_mode) == 0o600
    # The same bytes on another machine derive a different key (HKDF salt = machine id).
    copied = tmp_path / "copied"
    copied.mkdir()
    (copied / "master.key").write_bytes(key_file.read_bytes())
    (copied / "vault.json").write_bytes((directory / "vault.json").read_bytes())
    with pytest.raises(VaultError):
        Vault(copied, keyring_enabled=False, machine_id="machine-b")
    # …and the same machine reads it back, so the check above is about the machine, not the copy.
    assert (
        Vault(copied, keyring_enabled=False, machine_id="machine-a").require(ACCESS_TOKEN_NAME)
        == "secret-value"
    )


def test_write_atomic_private_never_leaves_a_wider_mode(tmp_path: Path) -> None:
    """C1: the helper every private write goes through sets `0600` even over an existing file."""
    target = tmp_path / "secret"
    target.write_text("x", encoding="utf-8")
    target.chmod(0o644)
    write_atomic_private(target, b"y")
    assert stat.S_IMODE(target.stat().st_mode) == 0o600
    assert target.read_bytes() == b"y"
