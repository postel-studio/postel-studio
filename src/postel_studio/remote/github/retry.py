"""Bounded retry and rate-limit policy for the GitHub write path (G04 D5, doc 17 §4).

Why a separate module: a retry decision is arithmetic — how many attempts, how long to wait,
whether the server's ``Retry-After`` is inside our budget, whether the wait must be jittered. That
arithmetic has nothing to do with GitHub's JSON shapes, and keeping it in a frozen dataclass is
what makes the policy testable **without a socket and without sleeping**: the adapter injects
``sleep`` (a recorder in tests) and ``rand`` (a constant in tests), and this module only returns
durations.

Two invariants the rest of the write path relies on:

- **Jitter is additive only.** The server asked for ``Retry-After: N``; a retry must never fire
  earlier than that, so the jitter term is ``N * jitter * rand()`` with ``rand() >= 0``.
- **A budget overrun is an error, not a longer sleep.** If ``Retry-After`` exceeds
  :attr:`RetryPolicy.max_delay`, the caller must surface ``rate_limited`` (with its positive
  ``retry_after``) instead of blocking a request for a minute. The method returns ``None`` for that
  case; it never silently clamps.

No time/IO imports: this module cannot sleep even by accident.
"""

from __future__ import annotations

import random
from collections.abc import Callable
from dataclasses import dataclass
from typing import Final

#: A write is attempted at most three times: the original request plus two retries.
MAX_ATTEMPTS: Final = 3

#: First network-backoff delay (exponential from here: 1s, 2s, 4s, ...).
BASE_DELAY_SECONDS: Final = 1.0

#: The longest a write path will ever block on a retry or on a ``Retry-After``.
MAX_DELAY_SECONDS: Final = 30.0

#: Fraction of the delay added as positive jitter (thundering-herd avoidance).
JITTER_FRACTION: Final = 0.25


@dataclass(frozen=True, slots=True)
class RetryPolicy:
    """How many times and how long a GitHub write may be retried (G04 D5).

    Frozen and validated at construction so an impossible policy (zero attempts, a negative
    delay, a jitter that could shorten the server's request) cannot reach the adapter.
    """

    max_attempts: int = MAX_ATTEMPTS
    base_delay: float = BASE_DELAY_SECONDS
    max_delay: float = MAX_DELAY_SECONDS
    jitter: float = JITTER_FRACTION

    def __post_init__(self) -> None:
        if self.max_attempts < 1:
            raise ValueError("max_attempts must be at least 1")
        if self.base_delay <= 0 or self.max_delay <= 0:
            raise ValueError("base_delay and max_delay must be positive seconds")
        if self.max_delay < self.base_delay:
            raise ValueError("max_delay must not be smaller than base_delay")
        if not 0.0 <= self.jitter <= 1.0:
            raise ValueError("jitter must be a fraction in [0, 1]")

    def exhausted(self, attempt: int) -> bool:
        """True when ``attempt`` (1-based) is the last allowed attempt."""
        return attempt >= self.max_attempts

    def rate_limit_delay(
        self,
        retry_after: float,
        *,
        rand: Callable[[], float] = random.random,
    ) -> float | None:
        """Seconds to wait before retrying a rate-limited write, or ``None`` to give up.

        ``None`` means the server asked for a delay beyond :attr:`max_delay`: the caller raises
        the original ``rate_limited`` (which carries the full ``retry_after``) instead of
        sleeping longer than it promised. Otherwise the wait is the server's delay plus
        non-negative jitter, capped at :attr:`max_delay` — since ``retry_after <= max_delay`` the
        cap can only add, never shorten, the server's ask.
        """
        if retry_after <= 0:
            retry_after = self.base_delay
        if retry_after > self.max_delay:
            return None
        wait = retry_after + retry_after * self.jitter * rand()
        return min(self.max_delay, wait)

    def network_delay(self, attempt: int, *, rand: Callable[[], float] = random.random) -> float:
        """Seconds to wait before retrying an idempotent write after a transport failure.

        Exponential in the 1-based ``attempt`` that just failed: ``base_delay * 2 ** (attempt-1)``,
        capped at :attr:`max_delay`, then jittered positively.
        """
        if attempt < 1:
            raise ValueError("attempt is 1-based")
        # ``2.0 **`` (float base) keeps this a float: ``int ** negative`` is a float in Python.
        wait = min(self.max_delay, self.base_delay * (2.0 ** (attempt - 1)))
        return min(self.max_delay, wait + wait * self.jitter * rand())


__all__ = [
    "BASE_DELAY_SECONDS",
    "JITTER_FRACTION",
    "MAX_ATTEMPTS",
    "MAX_DELAY_SECONDS",
    "RetryPolicy",
]
