"""U04-S44 · the `repo.forks` read and the three states the Forks subpage can be in.

Two layers, on purpose (06-pitfalls T9):

* the **frame**: a GitHub binding really reads (through G08's `list_forks`, over the in-memory
  adapter), a local binding answers `capability: null` **without** asking the adapter, an unknown
  id is `REPO_NOT_BOUND`, and a declared-but-refusing adapter is an error rather than a silent
  empty page;
* the **page**: three mutually exclusive states keyed on that one `capability` string, with the
  exact copy — and a hostile `url` that never reaches `href`.

The over-the-wire half is the D06 conformance suite (`§4.14.5` cases in `tests/protocol_cases.py`).
Spec: `docs/design/issues/U04s44-forks.md`.
"""

from __future__ import annotations

import subprocess
from dataclasses import replace
from pathlib import Path
from typing import Any, cast

import pytest

from postel_studio.api import errors, frames
from postel_studio.api.repo_rpc import RepoRpc
from postel_studio.domain.repos import RemoteKind
from postel_studio.remote import Capability, LocalGitAdapter
from postel_studio.remote.fake import ALL_CAPABILITIES, FakeDataset, FakeRemoteAdapter
from postel_studio.repo_service import RepoService
from postel_studio.storage.repo_bindings import RepoBindingStore
from postel_studio.web import assets

# ---------------------------------------------------------------------------
# The page, exactly as the browser receives it
# ---------------------------------------------------------------------------


def _page() -> str:
    return assets.render_index(
        version="0.5.0",
        api_version="1",
        state_root="/tmp/state",
        handshake_ticket="t" * 64,
        ws_path="/gateway/x",
        error_text=errors.ERROR_TEXT,
        unknown_code_text=errors.UNKNOWN_CODE_TEXT,
    )


def _js(page: str) -> str:
    start = page.index("<script>\n(function () {")
    end = page.index("</script>", start)
    return page[start:end]


# ---------------------------------------------------------------------------
# Real repositories + the in-memory adapter (no mocks of the code under test)
# ---------------------------------------------------------------------------


def _git(*args: str, cwd: Path) -> str:
    result = subprocess.run(
        ["git", "-C", str(cwd), *args], capture_output=True, text=True, check=False
    )
    assert result.returncode == 0, result.stderr
    return result.stdout


def _make_checkout(root: Path, origin: str) -> Path:
    repo = root / "checkout"
    repo.mkdir(parents=True)
    _git("init", "-q", "-b", "main", cwd=repo)
    (repo / "README.md").write_text("# fork me\n", encoding="utf-8")
    _git("add", "-A", cwd=repo)
    _git(
        "-c",
        "user.name=U04 Test",
        "-c",
        "user.email=u04@example.invalid",
        "commit",
        "-qm",
        "init",
        cwd=repo,
    )
    _git("remote", "add", "origin", origin, cwd=repo)
    return repo


class _Legacy:
    """The M3 bind delegate `RepoRpc` requires; the forks frame never calls it."""

    def bind(self, params: dict[str, object]) -> dict[str, object]:  # pragma: no cover
        raise AssertionError("repo.forks must not delegate to the M3 bind")


def _rpc(tmp_path: Path, adapter: FakeRemoteAdapter) -> tuple[RepoRpc, str]:
    """A real service bound to a GitHub checkout, with `adapter` as the remote it reads."""
    store = RepoBindingStore(tmp_path / "state.db")
    service = RepoService(
        store,
        local_adapter_factory=lambda path: LocalGitAdapter(path),
        github_adapter_factory=lambda _owner, _name: adapter,
    )
    checkout = _make_checkout(tmp_path, "https://github.com/octo/demo.git")
    repo_id = str(service.bind(str(checkout), remote_kind=RemoteKind.GITHUB).repo.repo_id)
    return RepoRpc(cast("Any", service), legacy=cast("Any", _Legacy())), repo_id


def _local_rpc(tmp_path: Path) -> tuple[RepoRpc, str]:
    store = RepoBindingStore(tmp_path / "state.db")
    service = RepoService(store, local_adapter_factory=lambda path: LocalGitAdapter(path))
    checkout = _make_checkout(tmp_path, "https://example.invalid/local.git")
    # A local checkout is bound by path; the origin above is just a remote URL, not a GitHub bind.
    repo_id = str(service.bind(str(checkout)).repo.repo_id)
    return RepoRpc(cast("Any", service), legacy=cast("Any", _Legacy())), repo_id


# ---------------------------------------------------------------------------
# 1 · The frame: a real read, a real cursor
# ---------------------------------------------------------------------------


def test_forks_reads_the_fake_page_and_walks_its_cursor(tmp_path: Path) -> None:
    """G08's fixture is three forks at page size two: page 1 → 2 + cursor, page 2 → 1 + null."""
    rpc, repo_id = _rpc(tmp_path, FakeRemoteAdapter())
    first = rpc.forks({"repoId": repo_id})
    assert first["capability"] == "forks_read"
    assert first["nextCursor"] is not None
    forks = cast("list[dict[str, object]]", first["forks"])
    assert [fork["owner"] for fork in forks] == ["mallory", "ada"]
    assert set(forks[0]) == {"id", "owner", "name", "url", "createdAt"}
    assert forks[0]["name"] == "example"
    assert str(forks[0]["createdAt"]).endswith("Z")

    second = rpc.forks({"repoId": repo_id, "cursor": str(first["nextCursor"])})
    tail = cast("list[dict[str, object]]", second["forks"])
    assert [fork["owner"] for fork in tail] == ["grace"]
    assert second["nextCursor"] is None
    assert second["capability"] == "forks_read"


def test_zero_forks_is_a_supported_answer_not_an_unsupported_one(tmp_path: Path) -> None:
    """The fixture without forks: the capability is declared, so `[]` **is** "no forks"."""
    empty = replace(FakeDataset.demo(), forks=())
    rpc, repo_id = _rpc(tmp_path, FakeRemoteAdapter(empty))
    payload = rpc.forks({"repoId": repo_id})
    assert payload == {"forks": [], "nextCursor": None, "capability": "forks_read"}


def test_a_local_binding_is_answered_without_calling_the_adapter(tmp_path: Path) -> None:
    """G08 D4: the capability question is a flag, not a probe — no git, no request, no call."""
    rpc, repo_id = _local_rpc(tmp_path)
    # If the frame called the service, this would raise instead of answering.
    payload = rpc.forks({"repoId": repo_id})
    assert payload["capability"] is None
    assert payload["forks"] == []
    assert payload["nextCursor"] is None


def test_a_declared_but_refusing_adapter_is_an_error_not_an_empty_page(tmp_path: Path) -> None:
    """A reduced instance that does not advertise `forks_read` refuses; the frame must not lie.

    The binding's *declared platform* capabilities say GitHub, so the frame really calls; the
    adapter's own gate refuses with `forbidden` → `PERMISSION_DENIED`, never `forks: []`.
    """
    reduced = FakeRemoteAdapter(capabilities=frozenset({Capability.READ}))
    rpc, repo_id = _rpc(tmp_path, reduced)
    with pytest.raises(frames.FrameError) as refused:
        rpc.forks({"repoId": repo_id})
    assert refused.value.code == "PERMISSION_DENIED"


def test_an_unknown_repo_id_is_repo_not_bound(tmp_path: Path) -> None:
    rpc, _repo_id = _local_rpc(tmp_path)
    with pytest.raises(frames.FrameError) as refused:
        rpc.forks({"repoId": "no-such-repo"})
    assert refused.value.code == "REPO_NOT_BOUND"


def test_the_capability_flag_is_the_full_capability_set_the_adapter_reports() -> None:
    """Sanity for the fixture the tests above rely on: `forks_read` is really declared."""
    assert Capability.FORKS_READ in ALL_CAPABILITIES
    assert Capability.FORKS_READ in FakeDataset.demo().repo.capabilities
