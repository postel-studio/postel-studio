"""C05: one shared URL redaction rule — a userinfo password is not a credential *shape*.

``security/redact.redact`` matches credential shapes (``ghp_…``, ``Bearer …``, secret query
parameters) and by design leaves ``https://alice:s3cret@github.com/o/r.git`` alone: a text redactor
cannot know a string is a URL, and guessing would corrupt ordinary prose. Every path that puts a
**URL** into a message, a log line, a payload or a manifest therefore has to drop the userinfo, and
``security/redact.redact_url`` is the one implementation of that rule.

These tests are per egress surface, from the outside: each seeds the same URL through the real
production path (a real loopback GitHub server, a real git repo with a real bare remote, a real
state DB, a real log handler) and asserts the password cannot appear — masked or unmasked.

``tests/test_reverse_checks.py`` proves the assertions are load-bearing (09 §2.1): replacing
``redact_url`` with plain ``redact`` must turn the userinfo tests red.
"""

from __future__ import annotations

import json
import logging
import re
import sqlite3
import subprocess
from collections.abc import Iterator, Mapping
from pathlib import Path
from typing import Any

import pytest

from postel_studio import logging as log_sink
from postel_studio.api import frames
from postel_studio.api.errors import message_safe
from postel_studio.api.repository import RepositoryService
from postel_studio.diagnostics import OK, check_agent
from postel_studio.domain import protocol
from postel_studio.domain.models import Repo
from postel_studio.domain.repos import RemoteKind, RepoBinding
from postel_studio.domain.sync import STATE_MESSAGES
from postel_studio.gitops import sync as git_sync
from postel_studio.remote.errors import RemoteError
from postel_studio.remote.github.adapter import GitHubReadAdapter
from postel_studio.remote.github.transport import TransportError, UrllibTransport
from postel_studio.repo_service import RepoService
from postel_studio.runner import ENV_API_KEY, ENV_BASE_URL
from postel_studio.security.redact import redact, redact_url, strip_url_userinfo
from postel_studio.storage import backup, paths
from postel_studio.storage import db as state_db
from postel_studio.storage.repo_bindings import RepoBindingStore
from postel_studio.storage.workstream_store import WorkstreamStore
from postel_studio.sync_service import SyncService, scrub_remote_url
from tests.fixtures.fake_github import FakeGitHub
from tests.fixtures.loopback import Response

#: `(event name, payload)` pairs the sync fixture's emitter records.
EventLog = list[tuple[str, "dict[str, Any]"]]

#: The seeded URL every surface is probed with, and the two strings that prove a leak: the password
#: itself and the userinfo prefix that would survive a *masking* implementation (``alice:***@``).
SEEDED = "https://alice:s3cret@github.com/o/r.git"
PASSWORD = "s3cret"
USERINFO_PREFIX = "alice:"


def _clean(text: str) -> None:
    """Assert a surface carries neither the password nor a masked remnant of the userinfo."""
    assert PASSWORD not in text, f"the URL password reached the surface: {text!r}"
    assert USERINFO_PREFIX not in text, f"the userinfo (masked?) reached the surface: {text!r}"


# ---------------------------------------------------------------------------
# AC1 — the helper itself (D1 / D5)
# ---------------------------------------------------------------------------


def test_redact_url_drops_userinfo_outright() -> None:
    """The password is gone outright, not masked: no `alice:`, no `s3cret`, no `***@` remnant."""
    cleaned = redact_url(SEEDED)
    assert cleaned == "https://github.com/o/r.git"
    assert "@" not in cleaned
    _clean(cleaned)


@pytest.mark.parametrize(
    ("raw", "expected"),
    [
        # no path: the authority is the whole tail
        ("https://alice:s3cret@github.com", "https://github.com"),
        # port survives (it identifies the remote), userinfo does not
        ("http://u:p@127.0.0.1:8080/demo.git", "http://127.0.0.1:8080/demo.git"),
        # ssh userinfo is `git`, still userinfo: dropped (V06 A13's existing expectation)
        ("ssh://git@host/o/r.git", "ssh://host/o/r.git"),
        # an `@` in the **path** is not userinfo and must survive
        ("https://host/o@r.git", "https://host/o@r.git"),
        # scope is the scheme's authority grammar, not the literal case of the scheme
        ("HTTPS://A:p@H/x", "HTTPS://H/x"),
        # shape pass first: a token-shaped password is redacted *and* the userinfo dropped
        (
            "https://x:ghp_" + "a" * 30 + "@github.com/o/r.git",
            "https://github.com/o/r.git",
        ),
        # both mechanisms on one string: query parameter by shape, userinfo by grammar
        ("https://u:p@host/r.git?access_token=abc", "https://host/r.git?access_token=***"),
    ],
)
def test_redact_url_drops_userinfo_across_the_url_grammar(raw: str, expected: str) -> None:
    """Boundary matrix: path-`@`, port, uppercase scheme, ssh, token-shaped password."""
    assert redact_url(raw) == expected


@pytest.mark.parametrize(
    "raw",
    [
        "/srv/git/r.git",  # a local-path remote: no userinfo grammar
        "git@github.com:o/r.git",  # scp-like: `git@` is the identity, not a credential
        "plain prose that mentions alice:s3cret@host without a scheme",
        "the commit 1234abcd is not a token",
        "",
    ],
)
def test_redact_url_leaves_non_url_text_untouched(raw: str) -> None:
    """D1: `redact_url` never guesses. Prose, local paths and scp remotes come back byte-identical.

    This is why the *general* helper stays shape-only: only a caller that knows it holds a URL can
    apply the URL grammar, and this test is the line between the two.
    """
    assert redact_url(raw) == raw


def test_redact_url_is_idempotent_and_keeps_the_shape_of_the_url() -> None:
    once = redact_url(f"fetch failed for {SEEDED} (403)")
    assert once == "fetch failed for https://github.com/o/r.git (403)"
    assert redact_url(once) == once
    # the result is still a usable URL: scheme + host + path survive, which is what the page shows
    assert once.startswith("fetch failed for https://github.com/o/r.git")


def test_plain_redact_still_ignores_url_userinfo() -> None:
    """The gap is stated as a contract, not an accident: `redact` is shape-only **on purpose**."""
    assert redact(SEEDED) == SEEDED
    # ...and a token *shape* is still its job, so `redact_url` must not be the only thing that works
    assert "ghp_" not in redact("x ghp_" + "a" * 30)


def test_strip_url_userinfo_handles_the_empty_string() -> None:
    """The helper is total on ``str``: the empty string is returned, not raised on."""
    assert strip_url_userinfo("") == ""
    assert strip_url_userinfo("no url at all") == "no url at all"


def test_scrub_remote_url_is_a_delegation_not_a_second_implementation() -> None:
    """D3/D4: V06's name keeps its behaviour, but the rule lives in `security.redact` now."""
    assert scrub_remote_url(f"  {SEEDED}  ") == "https://github.com/o/r.git"
    assert scrub_remote_url(str(Path("/srv/git/r.git"))) == "/srv/git/r.git"
    assert scrub_remote_url("git@github.com:o/r.git") == "git@github.com:o/r.git"
    assert strip_url_userinfo(SEEDED) == "https://github.com/o/r.git"


def test_the_userinfo_strip_is_implemented_exactly_once() -> None:
    """AC8: one implementation of the rule, in the shared helper.

    Two copies of "drop the userinfo" is exactly how V06's local helper became a second rule that
    drifted from the general one. The *callers* are many; the implementation is one function, and
    its body is the only place in `src/` that rewrites an authority's userinfo.
    """
    source_root = Path(__file__).resolve().parents[1] / "src" / "postel_studio"
    pattern = re.compile(r"""rsplit\(['"]@['"],\s*1\)""")
    hits = {
        str(path.relative_to(source_root)): len(pattern.findall(path.read_text(encoding="utf-8")))
        for path in sorted(source_root.rglob("*.py"))
    }
    offenders = {name: count for name, count in hits.items() if count}
    assert list(offenders) == ["security/redact.py"], (
        f"the userinfo rule has more than one implementation: {offenders}"
    )
    # the git-credential scope builder has its own `split('@')`; it must not be the same rule twice
    assert sum(offenders.values()) == 1


# ---------------------------------------------------------------------------
# AC2 — an adapter error detail (real loopback GitHub server, real urllib)
# ---------------------------------------------------------------------------


def test_adapter_error_detail_never_carries_the_userinfo() -> None:
    """The error body quotes the request URL — the classic git/HTTP failure message."""
    with FakeGitHub() as server:
        server.arm_error(
            "GET",
            r"/api/repos/octo/demo",
            Response.json({"message": f"fatal: unable to access '{SEEDED}'"}, status=403),
        )
        adapter = GitHubReadAdapter(
            "octo",
            "demo",
            token_provider=lambda: "not-a-real-token",
            transport=UrllibTransport(timeout=5.0),
            api_base=server.api_base,
        )
        with pytest.raises(RemoteError) as excinfo:
            adapter.get_repo()
    detail = excinfo.value.message
    _clean(detail)
    assert "github.com/o/r.git" in detail  # the useful part of the message survives
    assert "unable to access" in detail


def test_service_redacted_detail_never_carries_the_userinfo() -> None:
    """The service is the second funnel: an error built outside `errors.error` is still cleaned."""
    from postel_studio.remote.errors import RemoteErrorKind
    from postel_studio.remote.github.service import GitHubService

    detail = GitHubService._redacted(
        RemoteError(
            RemoteErrorKind.NETWORK,
            f"cannot reach {SEEDED} right now",
            op="github.read",
        )
    )
    assert detail.message == "cannot reach https://github.com/o/r.git right now"
    _clean(detail.message)


def test_transport_failure_message_never_carries_the_url() -> None:
    """AC10: the transport's message is a fixed sentence + exception class, never the URL."""
    transport = UrllibTransport(timeout=5.0)
    with pytest.raises(Exception) as excinfo:
        transport.request("GET", "http://127.0.0.1:1/never-listens", timeout=0.05)
    _clean(str(excinfo.value))


def test_http_scope_ignores_an_at_sign_in_the_path() -> None:
    """D7: the git scope is `scheme://authority/path`. An `@` in the *path* is not userinfo.

    Before C05 the scope dropped everything before the **first** `@` of the whole tail, so
    ``https://host/o@r.git`` (no userinfo at all) was scoped to ``https://r.git/`` — a key that
    never matches, i.e. the header would not be sent for the URL it was created for.
    """
    from postel_studio.remote.github.git_credentials import http_scope

    assert http_scope(SEEDED) == "https://github.com/o/r.git"
    assert http_scope("https://host/o@r.git") == "https://host/o@r.git"
    assert http_scope("https://user:pw@host/o@r.git") == "https://host/o@r.git"
    assert http_scope("https://github.com:443/o/r") == "https://github.com:443/o/r"
    assert http_scope("https://github.com/o/r") == "https://github.com/o/r"
    _clean(http_scope(SEEDED))


# ---------------------------------------------------------------------------
# AC6/AC7 — repo payloads, both builders (D2: redact at egress)
# ---------------------------------------------------------------------------


@pytest.fixture
def bound_with_userinfo(
    tmp_path: Path,
) -> Iterator[tuple[RepoBindingStore, state_db.RepoStore]]:
    """A real state DB with one bound repo whose stored origin carries a userinfo password.

    The **stored** value is deliberately untouched by the fix (D2): redacting before the write would
    persist a lossy URL, and this fixture asserts that the row still holds the real origin.
    """
    db_file = tmp_path / "state.db"
    repos = state_db.RepoStore(db_file)
    bindings = RepoBindingStore(db_file)
    repo = Repo(
        repo_id="c05c05c05c05",
        path=str(tmp_path),
        origin_url=SEEDED,
        default_branch="main",
        added_at=1.0,
    )
    repos.upsert(repo)
    bound, _ = bindings.bind(
        repo,
        binding=RepoBinding(remote_kind=RemoteKind.GITHUB, remote_owner="o", remote_name="r"),
    )
    try:
        yield bindings, repos
    finally:
        repos.close()
        bindings.close()
    assert bound.repo.origin_url == SEEDED  # persistence kept the real value (D2)


def test_repo_payload_origin_url_has_no_userinfo(
    bound_with_userinfo: tuple[RepoBindingStore, state_db.RepoStore],
) -> None:
    bindings, _repos = bound_with_userinfo
    bound = bindings.get("c05c05c05c05")
    assert bound is not None
    payload = protocol.repo_payload(bound, ("read",))
    assert payload["originUrl"] == "https://github.com/o/r.git"
    _clean(json.dumps(payload))


def test_legacy_repo_payload_origin_url_has_no_userinfo(
    bound_with_userinfo: tuple[RepoBindingStore, state_db.RepoStore],
) -> None:
    """The shipped M3 handlers (`repo.bind`/`repo.list`/`repo.get`) are a second egress."""
    _bindings, repos = bound_with_userinfo
    service = RepositoryService(repos)
    listed = service.list()
    assert len(listed) == 1
    assert listed[0]["originUrl"] == "https://github.com/o/r.git"
    _clean(json.dumps(listed[0]))
    one = service.get({"repoId": "c05c05c05c05"})
    assert one["originUrl"] == "https://github.com/o/r.git"


def test_repo_service_error_never_echoes_the_origin(
    bound_with_userinfo: tuple[RepoBindingStore, state_db.RepoStore],
) -> None:
    """AC10: V01's error messages are static text — the origin never enters one."""
    bindings, _repos = bound_with_userinfo
    service = RepoService(bindings)
    with pytest.raises(Exception) as excinfo:
        service.get("000000000000")
    _clean(str(excinfo.value))


# ---------------------------------------------------------------------------
# AC3 — a sync result (real git repo + real bare remote; the network call is stubbed to fail,
#        because a unit test must not depend on github.com being reachable)
# ---------------------------------------------------------------------------


class _NotAskedSource:
    """A credential source that refuses to be consulted: this test is about the URL, not auth."""

    def availability(self, url: str) -> str:
        raise AssertionError(f"availability() must not be asked in this test ({url})")

    def credential(self, url: str) -> Mapping[str, str]:
        raise AssertionError("credential() must not be asked in this test")

    def classify_failure(self, url: str) -> str:
        return "unknown"


def _git(*args: str, cwd: Path) -> str:
    result = subprocess.run(
        [
            "git",
            "-c",
            "user.email=test@example.invalid",
            "-c",
            "user.name=test",
            "-c",
            "init.defaultBranch=main",
            "-c",
            "commit.gpgsign=false",
            *args,
        ],
        cwd=cwd,
        capture_output=True,
        text=True,
        check=False,
    )
    assert result.returncode == 0, f"git {args} failed: {result.stderr}"
    return result.stdout


@pytest.fixture
def sync_env(tmp_path: Path, state_home: Path) -> Iterator[tuple[SyncService, str, Path, EventLog]]:
    """A real repo whose origin carries a userinfo password, a real DB row, a recording emitter."""
    remote = tmp_path / "remote.git"
    remote.mkdir()
    _git("init", "-q", "--bare", "--initial-branch=main", cwd=remote)
    repo = tmp_path / "work"
    repo.mkdir()
    _git("init", "-q", "--initial-branch=main", cwd=repo)
    (repo / "a.txt").write_text("a\n", encoding="utf-8")
    _git("add", "-A", cwd=repo)
    _git("commit", "-q", "-m", "init", cwd=repo)
    _git("remote", "add", "origin", SEEDED, cwd=repo)

    db_path = paths.state_db_file()
    repos = state_db.RepoStore(db_path)
    bindings = RepoBindingStore(db_path)
    repo_id = "c05c05c05c05"
    repos.upsert(
        Repo(
            repo_id=repo_id,
            path=str(repo),
            origin_url=SEEDED,
            default_branch="main",
            added_at=1.0,
        )
    )
    stored = repos.get(repo_id)
    assert stored is not None
    bindings.bind(
        stored,
        binding=RepoBinding(remote_kind=RemoteKind.GITHUB, remote_owner="o", remote_name="r"),
    )
    events: EventLog = []
    service = SyncService(
        repos=repos,
        bindings=bindings,
        workstreams=WorkstreamStore(db_path),
        emit=lambda name, payload: events.append((name, dict(payload))),
    )
    try:
        yield service, repo_id, repo, events
    finally:
        repos.close()
        bindings.close()


def test_sync_result_remote_url_has_no_userinfo(
    sync_env: tuple[SyncService, str, Path, EventLog], monkeypatch: pytest.MonkeyPatch
) -> None:
    """A3: the result's ``remote_url`` is the scrubbed form; events carry no URL at all."""
    service, repo_id, _repo, events = sync_env

    def _no_answer(root: Path, url: str, refs: object, *, env: object = None) -> None:
        return None  # the remote is unreachable: the *failure* path still reports the URL it used

    monkeypatch.setattr(git_sync, "remote_refs", _no_answer)
    result = service.fetch(repo_id)

    assert result.remote_url == "https://github.com/o/r.git"
    _clean(repr(result))
    assert result.detail == STATE_MESSAGES[result.state]
    for name, payload in events:
        assert name.startswith("sync.")
        _clean(f"{name} {payload!r}")


def test_sync_remote_url_read_has_no_userinfo(
    sync_env: tuple[SyncService, str, Path, EventLog],
) -> None:
    service, repo_id, _repo, _events = sync_env
    shown = service.remote_url(repo_id)
    assert shown == "https://github.com/o/r.git"
    _clean(str(shown))


def test_credential_header_value_never_reaches_a_result_or_event(
    sync_env: tuple[SyncService, str, Path, EventLog], monkeypatch: pytest.MonkeyPatch
) -> None:
    """D6: the ``Authorization: Basic …`` value is a credential string and stays in the child env.

    ``_Channel`` holds that env; its ``repr`` used to print it (one ``repr()`` from a log line), so
    this asserts the private value object too, not just the public results.
    """
    from postel_studio.sync_service import _Channel

    header = "Authorization: Basic " + "c2Vrcml0LXRva2Vu"  # base64 of a fake `user:token`
    channel = _Channel(url=SEEDED, env={"GIT_CONFIG_VALUE_0": header})
    _clean(repr(channel))
    assert "c2Vrcml0LXRva2Vu" not in repr(channel)

    service, repo_id, _repo, events = sync_env
    monkeypatch.setattr(git_sync, "remote_refs", lambda *a, **k: None)
    result = service.fetch(repo_id)
    _clean(repr(result))
    for name, payload in events:
        _clean(f"{name} {payload!r}")


# ---------------------------------------------------------------------------
# AC4 — a diagnostics line (the base URL is user-supplied and lands in doctor + doctor.log)
# ---------------------------------------------------------------------------


def test_doctor_line_never_carries_the_base_url_userinfo(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv(ENV_API_KEY, "configured-for-this-test")
    monkeypatch.setenv(ENV_BASE_URL, "https://alice:s3cret@api.example.invalid/v1")
    check = check_agent()
    assert check.status == OK
    assert "api.example.invalid/v1" in check.detail  # the useful part survives
    _clean(check.detail)


def test_frame_error_message_never_carries_the_userinfo() -> None:
    """AC10: `message_safe` already replaces any absolute-path run — a URL with `//` is one."""
    safe = message_safe(f"failed to fetch {SEEDED}")
    _clean(safe)
    assert "s3cret" not in safe and "github.com" not in safe


# ---------------------------------------------------------------------------
# AC5 — a backup manifest
# ---------------------------------------------------------------------------


def test_backup_manifest_never_carries_a_url_userinfo(tmp_path: Path) -> None:
    """Two data shapes at once: a repo origin with userinfo, and a `token_ref` that is a URL.

    Neither may reach the manifest. The origin is not in the manifest at all (it is inside the
    copied `state.db`, which is the user's own data, copied verbatim); the `token_ref` fails the
    vault-entry-name shape *and* contains no token shape — the URL is reported as
    ``<invalid reference>`` without being echoed.
    """
    root = tmp_path / "home"
    root.mkdir()
    conn = state_db.open_state_db(root / "state.db")
    try:
        conn.execute(
            "INSERT INTO repos (repo_id, path, origin_url, default_branch, added_at, origin_hash)"
            " VALUES ('deadbeefcafe', '/srv/r1', ?, 'main', 1.0, NULL)",
            (SEEDED,),
        )
        conn.execute(
            "INSERT INTO remote_accounts (account_id, platform, login, token_ref, created_at)"
            " VALUES ('acct-url', 'github', 'leaky', ?, 2.0)",
            (SEEDED,),
        )
        conn.commit()
    finally:
        conn.close()

    report = backup.create_backup(root)
    manifest_text = (report.directory / "manifest.json").read_text(encoding="utf-8")
    _clean(manifest_text)
    assert report.manifest.vault_refs == (backup.INVALID_REFERENCE,)
    _clean(backup.render_backup(report, state_root=root))
    # the copied database is the user's data: the fix must not rewrite it (D2)
    copied = sqlite3.connect(report.directory / "state.db")
    try:
        stored = copied.execute("SELECT origin_url FROM repos").fetchone()
    finally:
        copied.close()
    assert stored == (SEEDED,)


# ---------------------------------------------------------------------------
# AC7 — a kernel log line (the formatter is the single funnel for `logs/kernel.log`)
# ---------------------------------------------------------------------------


def test_kernel_log_line_never_carries_the_userinfo(tmp_path: Path) -> None:
    log_file = tmp_path / "logs" / "kernel.log"
    handler = log_sink.open_log(log_file, max_bytes=0)
    try:
        record = logging.LogRecord(
            name="postel_studio.sync",
            level=logging.INFO,
            pathname=__file__,
            lineno=1,
            msg="sync failed for %s",
            args=(SEEDED,),
            exc_info=None,
        )
        handler.handle(record)
    finally:
        handler.close()
    written = log_file.read_text(encoding="utf-8")
    assert "https://github.com/o/r.git" in written
    _clean(written)
    assert log_sink.REDACTED not in written  # no masking either: the userinfo is simply gone


# ---------------------------------------------------------------------------
# C08 — the frame message is a *third* surface with two passes, and the remaining
# "safe by construction" surfaces get an assert plus the reason (C08 D2 / D5)
# ---------------------------------------------------------------------------


def test_frame_error_message_hides_a_secret_query_parameter() -> None:
    """Red before C08: `message_safe`'s own shapes never matched `access_token=` (word boundary).

    The value is what leaks; the key must survive, because a reader needs to know *which* field
    was refused. `security.redact` already owns this rule — C08 routes the frame message through
    it instead of growing a second copy here.
    """
    raw = "the token endpoint rejected access_token=abc123&refresh_token=xyz789 (GitHub 400)"
    safe = message_safe(raw)
    assert "abc123" not in safe and "xyz789" not in safe
    assert "access_token=***" in safe and "refresh_token=***" in safe
    # the useful part of the sentence survives
    assert "the token endpoint rejected" in safe and "(GitHub 400)" in safe


def test_frame_error_from_a_git_style_message_never_carries_the_userinfo() -> None:
    """The shape git itself prints when a remote is unreachable, seeded with a real password."""
    raw = f"fatal: unable to access '{SEEDED}': Could not resolve host: github.com"
    frame = json.loads(frames.encode_error("c1", frames.INTERNAL, raw))
    message = frame["error"]["message"]
    _clean(message)
    assert "unable to access" in message  # the diagnosis survives


def test_message_safe_keeps_the_path_pass_and_the_url_pass_in_that_order() -> None:
    """C08 D2: two passes, and neither replaces the other.

    The path pass must stay (a frame shown in a screenshot must not carry the local absolute path;
    a log line must, which is why `security.redact` cannot own this). The URL pass must stay (the
    userinfo is dropped by URL grammar, not by the accident that `https://…` contains `//`; and
    secret-bearing query parameters are not this module's shape). Measured both halves:
    """
    # 1. the path pass is load-bearing: prose with an absolute path but no URL is still cleaned
    assert message_safe("cannot read /home/alice/secret/repo") == "cannot read <路径>"
    # 2. the URL pass is load-bearing: a query credential that contains no path at all
    assert message_safe("rejected access_token=abc123") == "rejected access_token=***"
    # 3. and the order: the URL grammar sees the string *after* the path pass, so a URL that the
    #    path pass has already eaten is left alone instead of being re-mangled
    assert message_safe(f"fetch {SEEDED} failed") == "fetch https:/<路径> failed"
    # 4. a bare `user:password@host` sentence is NOT a URL and must survive (C05 D1)
    assert message_safe("alice:s3cret@host") == "alice:s3cret@host"


def test_transport_malformed_url_never_echoes_the_userinfo() -> None:
    """C08 D4: every pre-response failure is a TransportError whose message is a class name.

    Before C08 `http.client.InvalidURL` escaped (it is an `HTTPException`, not an `OSError`) and
    quoted the authority — i.e. the password. A bad IPv6 URL escaped as a bare `ValueError`
    because `urllib.request.Request(...)` was constructed outside the `try`.
    """
    transport = UrllibTransport(timeout=5.0)
    for url in (
        "https://alice:s3cret@host/x",  # InvalidURL: nonnumeric port
        "https://alice:s3cret@[bad/x",  # ValueError from Request()
        "https://alice:s3cret@ho st/x",  # InvalidURL, space in the authority
    ):
        with pytest.raises(TransportError) as excinfo:
            transport.request("GET", url, timeout=0.05)
        message = str(excinfo.value)
        _clean(message)
        assert "@" not in message and "host" not in message  # no fragment of the URL at all
        assert excinfo.value.timed_out is False


# The surfaces below are "safe by construction": the URL never reaches them, or the producer writes
# a fixed key set. The assert is what keeps them that way — and the comment is what lets the next
# reader tell "safe by construction" apart from "nobody looked".


def test_sync_events_carry_no_url_at_all(
    sync_env: tuple[SyncService, str, Path, EventLog], monkeypatch: pytest.MonkeyPatch
) -> None:
    """`SyncService._emit` payloads carry ids / branch / sha / state — never a URL (doc 19 §7)."""
    service, repo_id, _repo, events = sync_env
    monkeypatch.setattr(git_sync, "remote_refs", lambda *a, **k: None)
    service.fetch(repo_id)
    assert events, "the fixture must actually emit events, otherwise this asserts nothing"
    for name, payload in events:
        assert "://" not in f"{name} {payload!r}", f"{name} carries a URL: {payload!r}"
        _clean(f"{name} {payload!r}")


def test_audit_rows_carry_no_url(tmp_path: Path, state_home: Path) -> None:
    """`audit.jsonl` rows are written from a **fixed** key set (runner.RunAudit), so no URL field
    can appear without someone editing that dict — which is what this key-set assert catches."""
    import asyncio

    from postel_studio.runner import RunAudit
    from postel_studio.runtime.tools.types import AuditEntry
    from postel_studio.storage import paths as state_paths

    state_home.mkdir(parents=True, exist_ok=True)
    audit = RunAudit(bot_id="bot_01JABCDEFGHJKMNPQRSTVWXYZ0", permission="L1")
    entry = AuditEntry(
        kind="git",
        tool="git.status",
        call_id="c1",
        args_hash="ab" * 8,
        state="ok",
        result_bytes=3,
        truncated=False,
        duration_ms=1,
    )
    asyncio.run(audit.record(entry))
    asyncio.run(audit.record_denial(tool="exec.run", call_id="c2"))
    rows = state_paths.read_audit()
    assert len(rows) == 2
    allowed = {
        "action",
        "argsHash",
        "at",
        "botId",
        "callId",
        "durationMs",
        "effect",
        "permission",
        "resource",
        "resultBytes",
        "source",
        "tool",
    }
    for row in rows:
        assert set(row) <= allowed, f"an audit row grew a field: {sorted(row)}"
        assert "://" not in json.dumps(row)
        _clean(json.dumps(row))


def test_doctor_log_line_carries_no_base_url_userinfo(
    tmp_path: Path, state_home: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Not just the rendered line (C05 covered that): the **`doctor.log` line** too.

    The rendered line comes from `Check.detail`; the log line is the one `doctor` writes to
    `logs/doctor.log`, and it is written through `logging.open_log` (the shared formatter). Both
    are egresses, so both are asserted — the C05 test only covered the first.
    """
    from postel_studio.diagnostics import run as run_doctor

    monkeypatch.setenv(ENV_API_KEY, "configured-for-this-test")
    monkeypatch.setenv(ENV_BASE_URL, "https://alice:s3cret@api.example.invalid/v1")
    state_home.mkdir(parents=True, exist_ok=True)
    stream = tmp_path / "rendered.txt"
    with stream.open("w", encoding="utf-8") as handle:
        run_doctor(stream=handle)
    log_file = state_home / "logs" / "doctor.log"
    assert log_file.is_file(), "doctor must have written its one summary line"
    _clean(stream.read_text(encoding="utf-8"))
    _clean(log_file.read_text(encoding="utf-8"))


def test_protocol_payloads_carry_no_url() -> None:
    """`api/protocol_payload` payloads carry ids and model text — no URL *value* at all.

    The repo payload builders live elsewhere (`domain/protocol.repo_payload` / `api/repository`);
    the protocol payloads here are thread/message/run/session rows. `run_payload`'s `origin` is the
    run's *origin kind* (`bot` / `user` — a row's provenance), not a URL; asserting the **field
    list** plus "no field can hold a URL" is what makes "no URL" a property rather than a
    coincidence: a new field that smuggles one fails here before it reaches a frame.
    """
    from postel_studio.api import protocol_payload as payloads
    from postel_studio.api.protocol_store import (
        FolderRow,
        GroupRow,
        MessageRow,
        RunRow,
        SessionRow,
        ThreadRow,
        UsageRow,
    )

    provenance = {"origin"}  # a row's provenance enum, not a location
    for fields in (
        payloads.THREAD_FIELDS,
        payloads.MESSAGE_FIELDS,
        payloads.RUN_FIELDS,
        payloads.SESSION_FIELDS,
        payloads.FOLDER_FIELDS,
        payloads.GROUP_FIELDS,
    ):
        for name in fields:
            lowered = name.lower()
            assert name in provenance or (
                "url" not in lowered and "uri" not in lowered and "remote" not in lowered
            ), name

    # And the values, through the real builders: a URL pasted into a text field would still be a
    # leak, so each payload is serialised and checked for the URL grammar.
    payloads_out = [
        payloads.folder_payload(FolderRow("f1", "inbox", 0, 1.0)),
        payloads.group_payload(GroupRow("g1", "team", ("b1",), 1.0, 2.0)),
        payloads.thread_payload(
            ThreadRow("t1", "bot", "b1", None, None, "hello", 1.0, 2.0, None, 0)
        ),
        payloads.message_payload(MessageRow("m1", "t1", 1, "user", "user", None, "hi", None, 1.0)),
        payloads.run_payload(
            RunRow("r1", "t1", "b1", "done", "user", "openai_chat", "gpt", None, 1.0, 1.0, 2.0),
            UsageRow(1, 2, 0, 0),
        ),
        payloads.session_payload(SessionRow("s1", "t1", "b1", "done", None, None, 1.0, 2.0)),
    ]
    for payload in payloads_out:
        text = json.dumps(payload)
        assert "://" not in text, payload
        _clean(text)


def test_repo_rpc_payload_origin_url_has_no_userinfo(tmp_path: Path, state_home: Path) -> None:
    """The D04 `repo.*` egress (`api/repo_rpc` → `protocol.repo_payload`), not just its unit.

    `test_repo_payload_origin_url_has_no_userinfo` proves the builder; this proves the handler the
    frame layer actually calls, because a builder that is right but never wired is still a leak.
    """
    from postel_studio.api.repo_rpc import RepoRpc
    from postel_studio.api.repository import RepositoryService
    from postel_studio.repo_service import RepoService

    state_home.mkdir(parents=True, exist_ok=True)
    db_file = state_home / "state.db"
    repos = state_db.RepoStore(db_file)
    bindings = RepoBindingStore(db_file)
    try:
        repos.upsert(
            Repo(
                repo_id="c08c08c08c08",
                path=str(tmp_path),
                origin_url=SEEDED,
                default_branch="main",
                added_at=1.0,
            )
        )
        stored = repos.get("c08c08c08c08")
        assert stored is not None
        bindings.bind(stored, binding=RepoBinding(remote_kind=RemoteKind.LOCAL))
        rpc = RepoRpc(RepoService(bindings), RepositoryService(repos))
        payload = rpc.get({"repoId": "c08c08c08c08"})
        assert payload["originUrl"] == "https://github.com/o/r.git"
        _clean(json.dumps(payload))
    finally:
        repos.close()
        bindings.close()


def test_repo_frame_error_detail_carries_no_userinfo(tmp_path: Path, state_home: Path) -> None:
    """A `repo.*` frame failure: the message is static text, never the origin (C08 D5).

    Safe by construction: `repo_service`'s `_fail()` builds from a static `_MESSAGES` table and
    only ever appends a `detail` of blocked-table names. This assert is what notices when someone
    appends the origin "to make the error more helpful".
    """
    from postel_studio.repo_service import RepoService, RepoServiceError

    state_home.mkdir(parents=True, exist_ok=True)
    db_file = state_home / "state.db"
    bindings = RepoBindingStore(db_file)
    try:
        with pytest.raises(RepoServiceError) as excinfo:
            RepoService(bindings).get("000000000000")
        _clean(excinfo.value.message)
        assert "://" not in excinfo.value.message
    finally:
        bindings.close()
