"""The conformance runner: run every check and return a report (never fail fast; G07 D2).

Why a report and not a fail-fast assert: the deliverable is "a lying/broken adapter fails for the
**right** reason". A runner that raises on the first divergence can only name one thing; a report
shows which contract families an adapter violates. The report is frozen data, so tests can assert on
named checks (``report.failure_for("write_honesty:post_comment")``) instead of matching tracebacks.

The runner also enforces the **skip contract** (D4): the set of checks that actually skipped must be
exactly ``profile.expected_skips``. An unexpected skip means the suite silently weakened; a declared
skip that did not happen means the exception list no longer describes reality. Both are failures.
"""

from __future__ import annotations

from tests.conformance.checks import CHECKS
from tests.conformance.model import (
    AdapterProfile,
    CheckOutcome,
    CheckSkippedError,
    ConformanceFailure,
    ConformanceReport,
    OutcomeStatus,
)

#: The check id under which a skip-contract violation is reported (not an adapter check).
SKIP_CONTRACT_CHECK = "skip_contract"


def _describe(exc: BaseException) -> str:
    """Compact, actionable failure text: the exception type plus its message."""
    message = str(exc).strip()
    return f"{type(exc).__name__}: {message}" if message else type(exc).__name__


def run_conformance(profile: AdapterProfile) -> ConformanceReport:
    """Run the whole shared check set against ``profile`` and return the frozen report (D2).

    The adapter is rebuilt by the profile for every check (``make_adapter`` and
    ``make_gated_adapter``), so one check cannot leave another with half-written state — important
    for the stateful GitHub fake server, where writes persist across checks by design.
    """
    outcomes: list[CheckOutcome] = []
    failures: list[ConformanceFailure] = []

    for check in CHECKS:
        try:
            check.run(profile)
        except CheckSkippedError as skipped:
            outcomes.append(CheckOutcome(check.name, OutcomeStatus.SKIPPED, detail=skipped.reason))
        except Exception as exc:
            detail = _describe(exc)
            outcomes.append(CheckOutcome(check.name, OutcomeStatus.FAILED, detail=detail))
            failures.append(ConformanceFailure(check.name, detail))
        else:
            outcomes.append(CheckOutcome(check.name, OutcomeStatus.PASSED))

    skip_failure = _skip_contract_failure(profile, outcomes)
    if skip_failure is not None:
        outcomes.append(
            CheckOutcome(SKIP_CONTRACT_CHECK, OutcomeStatus.FAILED, skip_failure.detail)
        )
        failures.append(skip_failure)

    return ConformanceReport(
        adapter=profile.name, outcomes=tuple(outcomes), failures=tuple(failures)
    )


def _skip_contract_failure(
    profile: AdapterProfile, outcomes: list[CheckOutcome]
) -> ConformanceFailure | None:
    """Compare the skips that happened with the documented exceptions (D4)."""
    actual = {o.check for o in outcomes if o.status is OutcomeStatus.SKIPPED}
    declared = set(profile.expected_skips)
    if actual == declared:
        return None
    parts: list[str] = []
    unexpected = sorted(actual - declared)
    if unexpected:
        parts.append(
            f"unexpected skips (a check silently did not run, so the suite weakened): {unexpected}"
        )
    stale = sorted(declared - actual)
    if stale:
        parts.append(
            f"declared skips that did not happen (the exception list no longer describes reality): "
            f"{stale}"
        )
    return ConformanceFailure(SKIP_CONTRACT_CHECK, "; ".join(parts))


__all__ = ["SKIP_CONTRACT_CHECK", "run_conformance"]
