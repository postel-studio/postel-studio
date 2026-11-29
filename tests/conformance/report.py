"""Human-readable conformance report for the shipped adapters (G07 evidence tooling).

Run from the repository root:

    uv run python -m tests.conformance.report

It builds the same fixtures the tests use (a real temporary git repository, the real loopback fake
GitHub server), runs the one shared runner over the fake / local / GitHub profiles, then runs it
over the deliberately broken doubles and prints the **named** check each lie fails. This is how
the G07 spec's executable evidence is produced (09 §3.4) — it is not a pytest session and it
changes nothing.
"""

from __future__ import annotations

import tempfile
from collections.abc import Callable
from pathlib import Path

from postel_studio.remote.fake import FakeRemoteAdapter
from tests.conformance import doubles
from tests.conformance.model import AdapterProfile
from tests.conformance.profiles import (
    build_local_repository,
    fake_like_profile,
    fake_profile,
    github_profile,
    head_commits,
    local_profile,
)
from tests.conformance.runner import run_conformance
from tests.fixtures.fake_github import FakeGitHub


def _print_report(label: str, profile: AdapterProfile) -> None:
    report = run_conformance(profile)
    skipped = sorted(report.skipped)
    print(
        f"{label}: ok={report.ok} checks={len(report.outcomes)} "
        f"passed={len(report.passed)} skipped={skipped}"
    )


#: The lie each double tells, and the check that must name it (mirrors the parametrised test).
BROKEN_DOUBLES: tuple[tuple[type[FakeRemoteAdapter], str], ...] = (
    (doubles.LyingCommentAdapter, "write_honesty:post_comment"),
    (doubles.MarkerMutatingAdapter, "raw_body_preservation"),
    (doubles.UnnormalisedErrorAdapter, "error_normalisation"),
    (doubles.WrongKindErrorAdapter, "error_normalisation"),
    (doubles.QueryIgnoringCursorAdapter, "cursor_query_binding"),
    (doubles.ClaimedButRefusedAdapter, "write_honesty:submit_review"),
)


def _print_broken(label: str, factory: Callable[..., FakeRemoteAdapter], check: str) -> None:
    report = run_conformance(fake_like_profile(label, factory))
    failure = report.failure_for(check)
    assert failure is not None, f"{label}: {check} did not fail; failures={report.failures}"
    detail = failure.detail if len(failure.detail) <= 118 else failure.detail[:115] + "..."
    print(f"{label}: ok={report.ok} {check} -> {detail}")


def main() -> int:
    """Run the suite over the shipped adapters and the broken doubles; print one line each."""
    with tempfile.TemporaryDirectory() as tmp:
        root = build_local_repository(Path(tmp) / "conformance-repo")
        _print_report("fake  ", fake_profile())
        _print_report("local ", local_profile(root, expected_commits=head_commits(root)))
        with FakeGitHub(page_size=2) as server:
            _print_report("github", github_profile(server))

    print("\n-- deliberately broken adapters (the runner must reject each one) --")
    for double, check in BROKEN_DOUBLES:
        _print_broken(f"broken:{double.__name__}", double, check)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
