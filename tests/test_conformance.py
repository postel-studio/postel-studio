"""G07 acceptance: one conformance suite over fake / local / GitHub, and the lies it must reject.

Structure:

- three fixtures build the real environments: the deterministic fake adapter, a **real temporary git
  repository** (via the G06 helpers, real ``git`` CLI as ground truth) and the **real loopback fake
  GitHub server** (real sockets, real JSON, real POSTs);
- three green tests assert ``report.ok`` for the shipped adapters — acceptance 1/2;
- the parity/exceptions tests pin what "capability-aware, no false universal" means: every adapter
  runs the same check registry, and the *only* skipped checks are the documented exceptions (local =
  read-only, GitHub = no ``review``);
- the broken-double tests (``tests/conformance/doubles.py``) assert the runner rejects each lie in a
  **named check** with a reason naming the lie — acceptance 4, and the reason the runner is not
  decoration;
- one test hides a documented skip and one declares a stale skip, proving the skip contract (D4)
  fails closed in both directions.
"""

from __future__ import annotations

import dataclasses
from collections.abc import Iterator
from pathlib import Path

import pytest

from postel_studio.remote import READ_ONLY_CAPABILITIES, Capability
from postel_studio.remote.fake import FakeRemoteAdapter
from tests.conformance import (
    CHECK_NAMES,
    REQUIRED_CHECK_FAMILIES,
    AdapterProfile,
    ConformanceReport,
    doubles,
    fake_like_profile,
    fake_profile,
    github_profile,
    local_profile,
    run_conformance,
)
from tests.conformance.profiles import build_local_repository, head_commits
from tests.fixtures.fake_github import FakeGitHub


def _report_text(report: ConformanceReport) -> str:
    """Human-readable failure list for assertion messages (D2: report, don't raise)."""
    if report.ok:
        return f"{report.adapter}: all {len(report.outcomes)} conformance checks passed"
    lines = [f"{report.adapter}: {len(report.failures)} conformance failure(s)"]
    lines.extend(f"- {failure.check}: {failure.detail}" for failure in report.failures)
    return "\n".join(lines)


@pytest.fixture
def conformance_repo(tmp_path: Path) -> Path:
    """A real repository with five commits, a README (marker-shaped fenced text), a binary file."""
    return build_local_repository(tmp_path / "conformance-repo")


@pytest.fixture
def github_server() -> Iterator[FakeGitHub]:
    """A real loopback GitHub server with the G02/G04 fixture dataset (page size two)."""
    with FakeGitHub(page_size=2) as running:
        yield running


@pytest.fixture
def fake_conformance_profile() -> AdapterProfile:
    return fake_profile()


@pytest.fixture
def local_conformance_profile(conformance_repo: Path) -> AdapterProfile:
    return local_profile(conformance_repo, expected_commits=head_commits(conformance_repo))


@pytest.fixture
def github_conformance_profile(github_server: FakeGitHub) -> AdapterProfile:
    return github_profile(github_server)


# -- acceptance 1/2: every shipped adapter passes the same suite --------------------------------
def test_fake_adapter_passes_the_conformance_suite(
    fake_conformance_profile: AdapterProfile,
) -> None:
    """The reference implementation: fully capable, every check runs, no skip is legal."""
    report = run_conformance(fake_conformance_profile)
    assert report.ok, _report_text(report)
    assert report.skipped == {}, "the fully capable fake adapter may not skip any check"


def test_local_adapter_passes_the_conformance_suite(
    local_conformance_profile: AdapterProfile,
) -> None:
    """A real temporary git repository, read-only adapter: the same suite, honest exceptions."""
    report = run_conformance(local_conformance_profile)
    assert report.ok, _report_text(report)


def test_github_adapter_passes_the_conformance_suite(
    github_conformance_profile: AdapterProfile,
) -> None:
    """The GitHub adapter over real loopback HTTP (reads + comment/PR writes, no review)."""
    report = run_conformance(github_conformance_profile)
    assert report.ok, _report_text(report)


# -- acceptance 2/3: the shared registry and the documented exceptions --------------------------
def test_every_adapter_runs_the_same_checks(
    fake_conformance_profile: AdapterProfile,
    local_conformance_profile: AdapterProfile,
    github_conformance_profile: AdapterProfile,
) -> None:
    """Parity: one registry for all adapters; each adapter runs exactly registry minus its skips."""
    for profile in (
        fake_conformance_profile,
        local_conformance_profile,
        github_conformance_profile,
    ):
        report = run_conformance(profile)
        assert report.ok, _report_text(report)
        ran = set(report.passed) | set(report.skipped)
        assert ran == set(CHECK_NAMES), (
            f"{profile.name} did not run the whole registry: "
            f"missing {sorted(set(CHECK_NAMES) - ran)}"
        )
        assert set(report.passed).isdisjoint(report.skipped)
        assert set(report.skipped) == set(profile.expected_skips), (
            f"{profile.name} skipped {sorted(report.skipped)}, which is not its declared exception "
            f"set {sorted(profile.expected_skips)}"
        )


def test_the_registry_covers_every_required_contract_family() -> None:
    """A regression guard on the check table: the deliverable's families cannot be dropped."""
    for family in REQUIRED_CHECK_FAMILIES:
        assert any(name == family or name.startswith(f"{family}:") for name in CHECK_NAMES), (
            f"the conformance registry no longer covers the {family!r} family"
        )


def test_local_read_only_shape_is_the_documented_exception(
    local_conformance_profile: AdapterProfile,
) -> None:
    """17 §4.1: the local adapter is read-only and has no PR/issue/review/comment data."""
    profile = local_conformance_profile
    assert profile.capabilities == READ_ONLY_CAPABILITIES
    assert profile.gated_capabilities == READ_ONLY_CAPABILITIES
    assert profile.object_support == frozenset(), "a local repository has no platform objects"
    report = run_conformance(profile)
    assert report.ok, _report_text(report)
    assert set(report.skipped) == {
        "raw_body_preservation:write",
        "raw_body_preservation:review",
        "write_honesty:post_comment",
        "write_honesty:create_pull_request",
        "write_honesty:submit_review",
        "write_idempotency:post_comment",
        "write_idempotency:authorship",
        "forks_read",
    }
    # The *supported* half still has to be real, not skipped away.
    assert "read_surface" in report.passed
    assert "raw_body_preservation" in report.passed
    assert "error_normalisation" in report.passed


def test_github_has_no_documented_exception_left(
    github_conformance_profile: AdapterProfile,
) -> None:
    """G08 retires U31's exception: GitHub declares every capability the suite checks."""
    profile = github_conformance_profile
    assert Capability.REVIEW_WRITE in profile.capabilities
    assert Capability.FORKS_READ in profile.capabilities
    assert Capability.REVIEW not in profile.gated_capabilities
    assert profile.marker_idempotency is True
    report = run_conformance(profile)
    assert report.ok, _report_text(report)
    assert set(report.skipped) == set(), "GitHub may no longer skip any check"
    assert "forks_read" in report.passed
    assert "raw_body_preservation:review" in report.passed
    assert "write_honesty:submit_review" in report.passed
    assert "capability_gating" in report.passed
    assert "write_idempotency:post_comment" in report.passed


def test_documented_exceptions_carry_a_reason(
    local_conformance_profile: AdapterProfile,
    github_conformance_profile: AdapterProfile,
) -> None:
    """Every declared skip explains itself; that is what makes the exception auditable (D4)."""
    for profile in (local_conformance_profile, github_conformance_profile):
        for check, reason in profile.expected_skips.items():
            assert check in CHECK_NAMES, f"{profile.name} documents an unknown check {check!r}"
            assert reason.strip(), f"{profile.name} documents {check!r} without a reason"


# -- acceptance 4: the runner detects a lying adapter (D13) ------------------------------------
#: (double, check that must fail, substring of the failure reason that names the lie)
BROKEN_DOUBLES: tuple[tuple[type[FakeRemoteAdapter], str, str], ...] = (
    (
        doubles.LyingCommentAdapter,
        "write_honesty:post_comment",
        "produced no readable comment",
    ),
    (doubles.MarkerMutatingAdapter, "raw_body_preservation", "HTML-escaped the body"),
    (doubles.UnnormalisedErrorAdapter, "error_normalisation", "RuntimeError"),
    (doubles.WrongKindErrorAdapter, "error_normalisation", "raised platform"),
    (doubles.QueryIgnoringCursorAdapter, "cursor_query_binding", "did not raise RemoteError"),
    (
        doubles.ClaimedButRefusedAdapter,
        "write_honesty:submit_review",
        "advertised but not implemented",
    ),
    (doubles.InventedForksAdapter, "forks_read", "the fork walk is"),
)


@pytest.mark.parametrize(
    ("double", "check", "reason"),
    BROKEN_DOUBLES,
    ids=[item[0].__name__ for item in BROKEN_DOUBLES],
)
def test_a_broken_adapter_is_rejected_for_the_right_reason(
    double: type[FakeRemoteAdapter], check: str, reason: str
) -> None:
    """Each deliberate lie fails the *named* check, with a reason that names the lie."""
    profile = fake_like_profile(f"broken:{double.__name__}", double)
    report = run_conformance(profile)
    assert not report.ok, f"{double.__name__} passed the conformance suite"
    failure = report.failure_for(check)
    assert failure is not None, _report_text(report)
    assert reason in failure.detail, failure.detail


def test_a_lying_adapter_is_not_rejected_for_the_wrong_reason() -> None:
    """The lie must be caught *because* of the lie, not because the double broke something else."""
    profile = fake_like_profile("broken:marker-mutating", doubles.MarkerMutatingAdapter)
    report = run_conformance(profile)
    assert not report.ok
    failure = report.failure_for("raw_body_preservation")
    assert failure is not None
    # The unaffected contract families stay green: a check that fails everything proves nothing.
    for unaffected in ("capabilities", "cursor_query_binding", "pagination", "capability_gating"):
        assert unaffected in report.passed, _report_text(report)


# -- the skip contract (D4) is enforced in both directions -------------------------------------
def test_an_undeclared_skip_is_rejected(local_conformance_profile: AdapterProfile) -> None:
    """A check that silently stops running (skip not declared) must fail the run."""
    broken = dataclasses.replace(
        local_conformance_profile,
        name="local:undeclared-skips",
        expected_skips={},
    )
    report = run_conformance(broken)
    failure = report.failure_for("skip_contract")
    assert failure is not None, _report_text(report)
    assert "unexpected skips" in failure.detail


def test_a_stale_declared_skip_is_rejected(fake_conformance_profile: AdapterProfile) -> None:
    """A declared exception that did not happen means the list no longer describes reality."""
    stale = dataclasses.replace(
        fake_conformance_profile,
        name="fake:stale-skip",
        expected_skips={"pagination": "documented reason that is no longer true"},
    )
    report = run_conformance(stale)
    failure = report.failure_for("skip_contract")
    assert failure is not None, _report_text(report)
    assert "did not happen" in failure.detail
