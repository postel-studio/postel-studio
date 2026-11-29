"""Reusable PRP adapter conformance suite (G07: docs/design/issues/G07-adapter-conformance.md).

**Test-level, not shipped** (D1). A new adapter slice supplies one ``AdapterProfile`` (doc 21 walks
through it), calls ``run_conformance``, and asserts ``report.ok``; the same checks then run against
the fake, local and GitHub adapters without adapter-specific branches.

Public surface:

- :func:`run_conformance` — run every check, get a frozen :class:`ConformanceReport` (no fail-fast);
- :class:`AdapterProfile` / :class:`ConformanceFacts` — the seam descriptor and its fixture facts;
- :data:`CHECKS` / :data:`CHECK_NAMES` — the shared check registry (parity is asserted by tests);
- :func:`fake_profile` / :func:`local_profile` / :func:`github_profile` — shipped profiles;
- :mod:`tests.conformance.doubles` — adapters the suite must reject (proof the checks work).
"""

from __future__ import annotations

from tests.conformance.checks import (
    CHECK_NAMES,
    CHECKS,
    REQUIRED_CHECK_FAMILIES,
    Check,
)
from tests.conformance.model import (
    AdapterProfile,
    CheckOutcome,
    CheckSkippedError,
    ConformanceFacts,
    ConformanceFailure,
    ConformanceReport,
    ObjectKind,
    OutcomeStatus,
)
from tests.conformance.profiles import (
    fake_like_profile,
    fake_profile,
    github_profile,
    local_profile,
)
from tests.conformance.runner import SKIP_CONTRACT_CHECK, run_conformance

__all__ = [
    "CHECKS",
    "CHECK_NAMES",
    "REQUIRED_CHECK_FAMILIES",
    "SKIP_CONTRACT_CHECK",
    "AdapterProfile",
    "Check",
    "CheckOutcome",
    "CheckSkippedError",
    "ConformanceFacts",
    "ConformanceFailure",
    "ConformanceReport",
    "ObjectKind",
    "OutcomeStatus",
    "fake_like_profile",
    "fake_profile",
    "github_profile",
    "local_profile",
    "run_conformance",
]
