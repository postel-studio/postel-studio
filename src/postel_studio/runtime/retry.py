"""Bounded retry policy and jittered exponential backoff for the turn loop (R07, doc 16 §3).

Doc 16 §3 freezes two rules this module makes executable:

* provider ``429``/``5xx``/``timeout`` failures are retried with jittered exponential backoff (at
  most three attempts), **only before any tool call executes in that turn**;
* tool calls are **never** retried automatically unless the tool is idempotent and declares it
  (the ``ToolDescriptor.idempotent`` flag from R04).

Why a separate module: a retry decision is arithmetic — how many attempts, how long to wait, how
much jitter. That arithmetic has nothing to do with the event stream, and keeping it in a frozen
dataclass is what makes it testable **without sleeping**: :class:`LoopRuntime` injects ``sleep`` (a
recorder in tests) and ``rand`` (a constant in tests), and this module only returns durations.

Two invariants the loop relies on:

- **Jitter is additive only.** ``rand() >= 0``, so a retry never fires earlier than the exponential
  floor — a caller cannot accidentally shorten the wait below the policy's intent.
- **The cap is a cap, not a target.** ``min(max_delay, ...)`` also applies after jitter, so the
  loop's wall-clock stop is never blocked by a runaway retry delay.

This module is pure (R07 D5): stdlib ``random`` only — no IO, no clock, no sleeping, no network.
"""

from __future__ import annotations

import random
from collections.abc import Callable
from dataclasses import dataclass
from typing import Final

from postel_studio.runtime.providers import ProviderErrorCode

#: Provider rounds are attempted at most three times: the original call plus up to two retries.
#: Doc 16 §3 says "max 3"; the repo's G04 write path uses the same "attempts are bounded" reading
#: (``remote/github/retry.py:MAX_ATTEMPTS``), so the two retry budgets cannot disagree about what a
#: number means.
PROVIDER_MAX_ATTEMPTS: Final = 3

#: A tool call is attempted at most twice, and only when its descriptor is ``idempotent``.
TOOL_MAX_ATTEMPTS: Final = 2

#: First backoff delay (exponential from here: 0.5s, 1s, 2s, ...).
BASE_DELAY_SECONDS: Final = 0.5

#: The longest the turn loop will ever block on a retry.
MAX_DELAY_SECONDS: Final = 8.0

#: Fraction of the delay added as non-negative jitter (thundering-herd avoidance).
JITTER_FRACTION: Final = 0.25

#: The normalised provider codes doc 16 §3 retries (429 / 5xx / timeout, per doc 16 §4).
#: Everything else — ``provider_auth`` / ``provider_context`` / ``provider_invalid`` — is surfaced
#: immediately: retrying a credential, context-window or protocol failure cannot succeed.
RETRYABLE_PROVIDER_CODES: Final[frozenset[ProviderErrorCode]] = frozenset(
    {"provider_rate_limit", "provider_network"}
)


@dataclass(frozen=True, slots=True)
class RetryPolicy:
    """How many times and how long the turn loop may retry (R07 D5).

    Frozen and validated at construction so an impossible policy (zero attempts, a negative delay,
    a jitter that could shorten the exponential floor) cannot reach the loop.
    """

    provider_max_attempts: int = PROVIDER_MAX_ATTEMPTS
    tool_max_attempts: int = TOOL_MAX_ATTEMPTS
    base_delay: float = BASE_DELAY_SECONDS
    max_delay: float = MAX_DELAY_SECONDS
    jitter: float = JITTER_FRACTION

    def __post_init__(self) -> None:
        if self.provider_max_attempts < 1:
            raise ValueError("provider_max_attempts must be at least 1")
        if self.tool_max_attempts < 1:
            raise ValueError("tool_max_attempts must be at least 1")
        if self.base_delay <= 0 or self.max_delay <= 0:
            raise ValueError("base_delay and max_delay must be positive seconds")
        if self.max_delay < self.base_delay:
            raise ValueError("max_delay must not be smaller than base_delay")
        if not 0.0 <= self.jitter <= 1.0:
            raise ValueError("jitter must be a fraction in [0, 1]")

    def should_retry_provider(self, attempt: int, code: str) -> bool:
        """True when a provider round that failed after ``attempt`` attempts may be retried.

        ``attempt`` is 1-based: it is the number of provider calls already made for this round.
        The code must be in :data:`RETRYABLE_PROVIDER_CODES`; the retry budget must remain.
        """
        if attempt < 1:
            raise ValueError("attempt is 1-based")
        return code in RETRYABLE_PROVIDER_CODES and attempt < self.provider_max_attempts

    def should_retry_tool(self, attempt: int) -> bool:
        """True when a tool execution that failed after ``attempt`` attempts may be retried.

        Callers must additionally require the descriptor's ``idempotent`` flag: the budget alone
        does not make a side-effecting tool retryable (R07 D9).
        """
        if attempt < 1:
            raise ValueError("attempt is 1-based")
        return attempt < self.tool_max_attempts

    def delay(self, attempt: int, *, rand: Callable[[], float] = random.random) -> float:
        """Seconds to wait before retrying, after ``attempt`` (1-based) attempts have failed.

        Exponential in the failed attempt: ``base_delay * 2 ** (attempt-1)``, capped at
        :attr:`max_delay`, then jittered positively and capped again. ``rand`` is injected so tests
        can assert the exact delay list without a clock.
        """
        if attempt < 1:
            raise ValueError("attempt is 1-based")
        wait = min(self.max_delay, self.base_delay * (2.0 ** (attempt - 1)))
        return min(self.max_delay, wait + wait * self.jitter * rand())


__all__ = [
    "BASE_DELAY_SECONDS",
    "JITTER_FRACTION",
    "MAX_DELAY_SECONDS",
    "PROVIDER_MAX_ATTEMPTS",
    "RETRYABLE_PROVIDER_CODES",
    "TOOL_MAX_ATTEMPTS",
    "RetryPolicy",
]
