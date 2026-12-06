"""U31 · `repo.review.submit` + the submission page's remote-review block.

Two layers, two kinds of evidence:

* **The frame** goes through the real `RepoService` over a real git checkout, with the reference
  fake (`remote/fake.py`) standing in for GitHub. The fake echoes the submitted review (G08 D6), so
  "the body reached the wire byte-for-byte" is asserted against what the adapter actually received —
  not against a mock's expectation.
* **The page** is the real `web/assets/submission.py` source executed under a stub DOM by
  `tests/fixtures/u31_remote_probe.mjs` (node). The probe reports what the module built and which
  frames it sent, so capability gating, the double-click guard and "the draft survives a failure"
  are asserted against the shipped JS rather than against a copy of it.

The local flow is pinned last: a local-bound submission must gain **no** remote control (U31 D6).
"""

from __future__ import annotations

import json
import shutil
import subprocess
from collections.abc import Iterator
from pathlib import Path
from typing import Any, Final

import pytest

from postel_studio.api import frames
from postel_studio.api.repo_rpc import RepoRpc
from postel_studio.api.repository import RepositoryService
from postel_studio.domain import protocol
from postel_studio.domain.repos import RemoteKind
from postel_studio.remote import READ_ONLY_CAPABILITIES
from postel_studio.remote.fake import FakeRemoteAdapter
from postel_studio.repo_service import RepoService
from postel_studio.storage.db import RepoStore
from postel_studio.storage.repo_bindings import RepoBindingStore
from postel_studio.web.assets.submission import SCRIPT

GIT: Final = shutil.which("git")
NODE: Final = shutil.which("node")

#: The hostile body the brief asks for: a marker an adapter might be tempted to "protect", a
#: `javascript:` link, CRLF, a fenced block and 4k of prose. Nothing here is sanitised on purpose —
#: a review body is user text and the read side decides trust (G05), not the write path.
HOSTILE: Final = (
    f"LGTM but see <postel-b-{'A' * 26}> and [x](javascript:alert(1))\r\n"
    "line two with a CRLF\r\n"
    "```text\n<postel-m-AAAA>\n```\n" + "评审正文 " * 900 + "\nend"
)

REVIEW_FIELDS: Final = (
    "repoId",
    "number",
    "reviewId",
    "state",
    "author",
    "body",
    "submittedAt",
)


def _git(*args: str, cwd: Path) -> str:
    assert GIT is not None, "these tests need a real git executable"
    result = subprocess.run(
        [GIT, *args], cwd=cwd, shell=False, capture_output=True, text=True, check=False
    )
    assert result.returncode == 0, result.stderr
    return result.stdout


def _checkout(tmp_path: Path, name: str = "gh") -> Path:
    """A real checkout with a `github.com` origin — `repo.bind(remote_kind=github)` needs one."""
    root = tmp_path / name
    root.mkdir(parents=True, exist_ok=True)
    _git("init", "-q", "--initial-branch=main", cwd=root)
    (root / "README.md").write_text("# demo\n", encoding="utf-8")
    _git("add", "README.md", cwd=root)
    _git(
        "-c",
        "user.name=U31 Test",
        "-c",
        "user.email=u31@example.test",
        "commit",
        "-q",
        "-m",
        "initial",
        cwd=root,
    )
    _git("remote", "add", "origin", "https://github.com/postel/example.git", cwd=root)
    return root


@pytest.fixture
def stores(state_home: Path) -> Iterator[tuple[RepoBindingStore, RepoStore]]:
    bindings = RepoBindingStore()
    repos = RepoStore()
    yield bindings, repos
    bindings.close()
    repos.close()


def _github_rpc(
    stores: tuple[RepoBindingStore, RepoStore],
    tmp_path: Path,
    *,
    fake: FakeRemoteAdapter | None = None,
) -> tuple[RepoRpc, FakeRemoteAdapter, str]:
    """`RepoRpc` over a GitHub binding whose adapter is the reference fake (shared instance)."""
    bindings, repos = stores
    adapter = fake if fake is not None else FakeRemoteAdapter()
    service = RepoService(bindings, github_adapter_factory=lambda _owner, _name: adapter)
    bound = service.bind(_checkout(tmp_path), remote_kind=RemoteKind.GITHUB)
    return RepoRpc(service, RepositoryService(repos)), adapter, bound.repo.repo_id


def _reviews(adapter: FakeRemoteAdapter, number: int) -> list[Any]:
    return list(adapter.dataset.reviews.get(number, ()))


def _code(call: Any) -> str:
    with pytest.raises(frames.FrameError) as caught:
        call()
    return caught.value.code


# ---------------------------------------------------------------------------
# The frame: shape, wire body, capability gate, error mapping
# ---------------------------------------------------------------------------


def test_the_payload_is_the_normalised_review_plus_its_request_key(
    stores: tuple[RepoBindingStore, RepoStore], tmp_path: Path
) -> None:
    rpc, fake, repo_id = _github_rpc(stores, tmp_path)
    before = len(_reviews(fake, 1))

    payload = rpc.submit_review(
        {"repoId": repo_id, "number": 1, "event": "approve", "body": "看起来不错"}
    )

    assert tuple(payload) == REVIEW_FIELDS
    assert payload["repoId"] == repo_id and payload["number"] == 1
    assert payload["state"] == "approved"
    assert payload["body"] == "看起来不错"
    assert payload["submittedAt"] == "2026-11-29T12:00:00Z"  # the fake's deterministic clock
    assert "url" not in payload  # PRP's Review has no url; U31 does not invent one
    assert len(_reviews(fake, 1)) == before + 1  # the review really was appended


@pytest.mark.parametrize(
    ("event", "state"),
    [
        ("approve", "approved"),
        ("request_changes", "changes_requested"),
        ("comment", "commented"),
    ],
)
def test_each_event_maps_to_the_normalised_state(
    stores: tuple[RepoBindingStore, RepoStore],
    tmp_path: Path,
    event: str,
    state: str,
) -> None:
    rpc, fake, repo_id = _github_rpc(stores, tmp_path)
    payload = rpc.submit_review(
        {"repoId": repo_id, "number": 1, "event": event, "body": f"{event} 说明"}
    )
    assert payload["state"] == state
    assert _reviews(fake, 1)[-1].body == f"{event} 说明"


def test_approve_may_omit_the_body(
    stores: tuple[RepoBindingStore, RepoStore], tmp_path: Path
) -> None:
    """An approval is an act; GitHub accepts it without prose, so the frame sends `""`."""
    rpc, fake, repo_id = _github_rpc(stores, tmp_path)
    payload = rpc.submit_review({"repoId": repo_id, "number": 1, "event": "approve"})
    assert payload["body"] == ""
    assert _reviews(fake, 1)[-1].body == ""


@pytest.mark.parametrize("event", ["request_changes", "comment"])
def test_an_unactionable_event_is_refused_before_the_adapter(
    stores: tuple[RepoBindingStore, RepoStore], tmp_path: Path, event: str
) -> None:
    """U31 D2: no body = not actionable. Refused with INVALID_PARAMS, and nothing was appended."""
    rpc, fake, repo_id = _github_rpc(stores, tmp_path)
    before = len(_reviews(fake, 1))
    code = _code(lambda: rpc.submit_review({"repoId": repo_id, "number": 1, "event": event}))
    assert code == frames.INVALID_PARAMS
    assert len(_reviews(fake, 1)) == before


def test_the_hostile_body_reaches_the_service_byte_for_byte(
    stores: tuple[RepoBindingStore, RepoStore], tmp_path: Path
) -> None:
    """Markers, a `javascript:` link, CRLF, a fence and 4k of prose: unchanged both ways."""
    rpc, fake, repo_id = _github_rpc(stores, tmp_path)
    payload = rpc.submit_review(
        {"repoId": repo_id, "number": 1, "event": "request_changes", "body": HOSTILE}
    )

    assert payload["body"] == HOSTILE
    received = _reviews(fake, 1)[-1].body
    assert received == HOSTILE
    assert received.encode("utf-8") == HOSTILE.encode("utf-8")
    assert "\r\n" in received and "```text" in received  # a normaliser would have eaten these
    assert "javascript:alert(1)" in received  # escaping would have broken the user's text
    # No Bot marker was added by the caller (a human review claims no Bot identity, U31 D4).
    assert received.startswith("LGTM") and not received.startswith("<postel-")


@pytest.mark.parametrize(
    "params",
    [
        {"number": 1, "event": "approve"},  # no repoId
        {"repoId": "$", "number": 0, "event": "approve"},
        {"repoId": "$", "number": "1", "event": "approve"},
        {"repoId": "$", "number": True, "event": "approve"},
        {"repoId": "$", "number": 1, "event": "banana"},
        {"repoId": "$", "number": 1, "event": "approve", "body": "   "},
        {"repoId": "$", "number": 1, "event": "approve", "body": "x" * 200_001},
    ],
)
def test_parameter_errors_are_invalid_params(
    stores: tuple[RepoBindingStore, RepoStore],
    tmp_path: Path,
    params: dict[str, object],
) -> None:
    rpc, fake, repo_id = _github_rpc(stores, tmp_path)
    before = len(_reviews(fake, 1))
    params = {key: (repo_id if value == "$" else value) for key, value in params.items()}
    with pytest.raises(frames.FrameError) as caught:
        rpc.submit_review(params)
    assert caught.value.code == frames.INVALID_PARAMS
    assert len(_reviews(fake, 1)) == before


def test_an_unknown_repo_is_repo_not_bound(
    stores: tuple[RepoBindingStore, RepoStore], tmp_path: Path
) -> None:
    rpc, _fake, _repo_id = _github_rpc(stores, tmp_path)
    code = _code(
        lambda: rpc.submit_review({"repoId": "000000000000", "number": 1, "event": "approve"})
    )
    assert code == protocol.REPO_NOT_BOUND


def test_an_adapter_without_the_review_capability_refuses_before_any_call(
    stores: tuple[RepoBindingStore, RepoStore], tmp_path: Path
) -> None:
    """The capability gate is the service's (G08), so the refusal costs no adapter call."""
    calls: list[str] = []

    class Counting(FakeRemoteAdapter):
        def submit_review(self, number: int, review: Any) -> Any:  # pragma: no cover - not reached
            calls.append("submit_review")
            return super().submit_review(number, review)

    counted = Counting(capabilities=READ_ONLY_CAPABILITIES)
    rpc, fake, repo_id = _github_rpc(stores, tmp_path, fake=counted)
    before = len(_reviews(fake, 1))
    code = _code(
        lambda: rpc.submit_review(
            {"repoId": repo_id, "number": 1, "event": "approve", "body": "ok"}
        )
    )
    assert code == "PERMISSION_DENIED"
    assert calls == []  # never reached the adapter
    assert len(_reviews(fake, 1)) == before  # and nothing was written


def test_a_bad_credential_says_reconnect_not_no_rights(
    stores: tuple[RepoBindingStore, RepoStore], tmp_path: Path
) -> None:
    rpc, fake, repo_id = _github_rpc(stores, tmp_path)
    fake.expire_auth()
    code = _code(
        lambda: rpc.submit_review(
            {"repoId": repo_id, "number": 1, "event": "approve", "body": "ok"}
        )
    )
    assert code == protocol.REMOTE_AUTH


def test_a_local_binding_is_refused_by_the_same_capability(
    stores: tuple[RepoBindingStore, RepoStore], tmp_path: Path
) -> None:
    """A local repository has no `review`: `PERMISSION_DENIED`, no subprocess, no write."""
    bindings, repos = stores
    service = RepoService(bindings)
    bound = service.bind(_checkout(tmp_path, "local"))
    rpc = RepoRpc(service, RepositoryService(repos))
    code = _code(
        lambda: rpc.submit_review(
            {"repoId": bound.repo.repo_id, "number": 1, "event": "approve", "body": "ok"}
        )
    )
    assert code == "PERMISSION_DENIED"


# ---------------------------------------------------------------------------
# The page module: real source, stub DOM, node
# ---------------------------------------------------------------------------


def _probe(scenario: dict[str, object], tmp_path: Path) -> dict[str, Any]:
    """Run `tests/fixtures/u31_remote_probe.mjs` over the real page source.

    `node` is the same dependency the acceptance lane has: with no node on PATH the page tests
    **skip with a reason** (the repo's rule for browser-side tooling, `test_u09_parity_gate.py`),
    never pretend the page was exercised.
    """
    if NODE is None:  # pragma: no cover - environment guard
        pytest.skip("node 不在 PATH 上；远端评审页的探针需要 node≥18")
    probe = Path(__file__).parent / "fixtures" / "u31_remote_probe.mjs"
    script = tmp_path / "_u31_script.js"
    script.write_text(SCRIPT, encoding="utf-8")
    result = subprocess.run(
        [NODE, str(probe), str(script), json.dumps(scenario)],
        capture_output=True,
        text=True,
        check=False,
        timeout=60,
    )
    assert result.returncode == 0, result.stderr
    parsed = json.loads(result.stdout)
    assert isinstance(parsed, dict)
    return parsed


def test_the_remote_block_is_built_only_for_a_github_binding(tmp_path: Path) -> None:
    local = _probe({"remoteKind": "local", "capabilities": ["read"]}, tmp_path)
    assert local["block"] == "absent"

    github = _probe({"remoteKind": "github", "capabilities": ["read", "review"]}, tmp_path)
    assert github["block"] == "present"
    assert github["buttons"] == ["批准", "请求修改", "评论"]
    assert github["disabled"] == [False, False, False]


def test_a_capability_less_adapter_renders_disabled_actions_with_the_reason(
    tmp_path: Path,
) -> None:
    """U31 D5: the button is disabled **before** the click and the reason is on the same screen."""
    result = _probe({"remoteKind": "github", "capabilities": ["read", "comment"]}, tmp_path)
    assert result["block"] == "present"
    assert result["disabled"] == [True, True, True]
    assert result["reason"] == "这个适配器不暴露远端评审"
    assert result["frames"] == []  # rendering sent nothing


def test_request_changes_and_comment_need_a_body_on_the_page_too(tmp_path: Path) -> None:
    result = _probe(
        {
            "remoteKind": "github",
            "capabilities": ["read", "review"],
            "number": 7,
            "body": "",
            "click": "request_changes",
        },
        tmp_path,
    )
    assert result["frames"] == []
    assert result["status"].startswith("要求修改 / 评论必须写正文")


def test_a_successful_review_reports_what_was_created_and_clears_the_draft(
    tmp_path: Path,
) -> None:
    result = _probe(
        {
            "remoteKind": "github",
            "capabilities": ["read", "review"],
            "number": 7,
            "body": "  请补边界用例  ",
            "click": "approve",
            "reply": {
                "repoId": "repo_1",
                "number": 7,
                "reviewId": "4242",
                "state": "approved",
                "author": "octo",
                "body": "  请补边界用例  ",
                "submittedAt": "2026-11-30T00:00:00Z",
            },
        },
        tmp_path,
    )
    (frame,) = result["frames"]
    assert frame["method"] == "repo.review.submit"
    assert frame["params"] == {
        "repoId": "repo_1",
        "number": 7,
        "event": "approve",
        "body": "  请补边界用例  ",  # unmodified; the page adds no marker (U31 D4)
    }
    assert "approved" in result["status"] and "4242" in result["status"]
    assert result["draft"] == ""  # cleared only after success


def test_a_failure_keeps_the_typed_text_and_maps_the_error(tmp_path: Path) -> None:
    result = _probe(
        {
            "remoteKind": "github",
            "capabilities": ["read", "review"],
            "number": 7,
            "body": "这段文字不能丢",
            "click": "request_changes",
            "error": "ADAPTER_UNAVAILABLE",
        },
        tmp_path,
    )
    assert len(result["frames"]) == 1  # it did try
    assert result["draft"] == "这段文字不能丢"  # ... and the prose is still there
    assert result["status"].startswith("远端评审没有提交")
    assert "正文已保留" in result["status"]


def test_a_double_click_sends_exactly_one_request(tmp_path: Path) -> None:
    """A review has no idempotency key on GitHub (G08 D7): the client guard is the only one."""
    result = _probe(
        {
            "remoteKind": "github",
            "capabilities": ["read", "review"],
            "number": 7,
            "body": "只发一次",
            "click": "comment",
            "twice": True,
        },
        tmp_path,
    )
    assert len(result["frames"]) == 1
    assert result["frames"][0]["params"]["event"] == "comment"


def test_the_page_adds_nothing_for_a_local_binding(tmp_path: Path) -> None:
    """U31 D6: a local submission keeps U05's flow; the remote block is never created."""
    result = _probe({"remoteKind": "local", "capabilities": ["read"]}, tmp_path)
    assert result["block"] == "absent"
    assert result["buttons"] == []
    assert result["frames"] == []
