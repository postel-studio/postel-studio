"""Marker tokens: the invisible ULID tags of doc 14 §2 (and their ULID primitives).

Doc 14's markers are HTML tags GitHub strips but our app reads: ``<postel-b-ULID>`` identifies a
Bot-authored body and ``<postel-m-ULID>`` identifies a mention target. A ULID is Crockford base32
(26 characters, ``[0-9A-HJKMNP-TV-Z]``), which is a valid tag-name character set after the
``postel-b-`` / ``postel-m-`` prefix — that is why the marker format works at all.

V08's additive amendment (doc 14 §2.1) lets a **bot** marker carry a second ULID, the **attempt
id**: ``<postel-b-BOT_ULID-ATTEMPT_ULID>``. The base token is unchanged (``bot_marker(bot_id)``
still returns exactly ``<postel-b-BOT_ULID>``); the suffix exists so G04's idempotency key can
identify one *attempt* instead of the Bot. Mention markers keep exactly one ULID.

This module is pure: stdlib only (``re``, ``time``, ``threading``, ``secrets``), no IO, no network,
no other :mod:`postel_studio` package. It deliberately owns its own ULID encoder rather than
importing
``postel_studio.domain.models.ulid`` (G05 D7): the marker dialect must be consumable by the composer
and the renderer without dragging the kernel in. A test cross-checks both encoders on identical
``(timestamp, randomness)`` input so the two formats cannot drift.

Monotonicity: :func:`new_ulid` is **strictly increasing within a process**. A ULID's first 48 bits
are a millisecond timestamp, so two ids minted in the same millisecond could otherwise sort
ambiguously; bumping the previous 130-bit value by one keeps ids ordered and distinct. The kernel's
``domain.models.ulid`` intentionally does not do this (it relies on 2^-80 randomness), so the two
generators differ only in that property, never in encoding.
"""

from __future__ import annotations

import re
import secrets
import threading
import time
from typing import Final

#: Crockford base32: no ``I``, ``L``, ``O``, ``U`` (they would be confusable with 1/1/0/V).
CROCKFORD_ALPHABET: Final = "0123456789ABCDEFGHJKMNPQRSTVWXYZ"

#: A ULID is 26 characters of Crockford base32 (130 bits, top two bits zero).
ULID_LENGTH: Final = 26

#: Largest 48-bit millisecond timestamp a ULID can carry.
ULID_MAX_MS: Final = (1 << 48) - 1

#: The two marker tag names of doc 14 §2 (lowercase, per the doc's serialization rules).
BOT_TAG: Final = "postel-b"
MENTION_TAG: Final = "postel-m"

#: Raw prefixes of the two markers (``<postel-b-`` / ``<postel-m-``), before the ULID.
BOT_MARKER_PREFIX: Final = "<postel-b-"
MENTION_MARKER_PREFIX: Final = "<postel-m-"

#: Exactly a marker: lowercase tag name + a valid ULID (D2), plus the optional bot-attempt suffix
#: of V08 (doc 14 §2.1). Case-sensitive on purpose. Group 3 is ``None`` for the frozen form.
MARKER_RE: Final = re.compile(
    r"<(postel-[bm])-([0-9A-HJKMNP-TV-Z]{26})(?:-([0-9A-HJKMNP-TV-Z]{26}))?>"
)

#: Anything tag-shaped with our prefix (any case, any "id"): recognised only to be rendered inert.
MARKER_LIKE_RE: Final = re.compile(r"</?postel-[bm]-[^<>]*>", re.IGNORECASE)

_ULID_RE: Final = re.compile(r"[0-9A-HJKMNP-TV-Z]{26}")

#: Guards the process-monotonic counter. Module state is intentional: monotonicity is a
#: *per-process* promise, not a per-call one.
_MONOTONIC_LOCK: Final = threading.Lock()
_last_value: int = -1


def is_ulid(value: object) -> bool:
    """``True`` iff ``value`` is exactly a 26-character Crockford-base32 ULID."""
    return isinstance(value, str) and _ULID_RE.fullmatch(value) is not None


def _encode_value(value: int) -> str:
    """Encode a 128-bit ``(timestamp_ms << 80) | randomness`` value as 26 Crockford characters."""
    chars = [CROCKFORD_ALPHABET[(value >> shift) & 0x1F] for shift in range(130 - 5, -1, -5)]
    return "".join(chars)


def _decode_value(value: str) -> int:
    """Inverse of :func:`_encode_value`; raises ``ValueError`` for anything that is not a ULID."""
    if not is_ulid(value):
        raise ValueError(f"not a ULID: {value!r}")
    decoded = 0
    for char in value:
        decoded = (decoded << 5) | CROCKFORD_ALPHABET.index(char)
    return decoded


def ulid(now_ms: int | None = None, randomness: bytes | None = None) -> str:
    """Build a ULID from explicit or generated parts. Both arguments are test seams (D7).

    ``now_ms=None`` reads the wall clock; ``randomness=None`` draws 10 bytes from the OS. Injected
    values are encoded literally (deterministic tests); no monotonic bump is applied to them.
    """
    if now_ms is None:
        now_ms = int(time.time() * 1000)
    if randomness is None:
        randomness = secrets.token_bytes(10)
    if not isinstance(now_ms, int) or isinstance(now_ms, bool) or not 0 <= now_ms <= ULID_MAX_MS:
        raise ValueError(f"timestamp is not a 48-bit millisecond value: {now_ms!r}")
    if len(randomness) != 10:
        raise ValueError("the random part of a ULID is exactly 10 bytes")
    return _encode_value((now_ms << 80) | int.from_bytes(randomness, "big"))


def new_ulid() -> str:
    """Mint a fresh ULID, strictly increasing within this process (D7)."""
    global _last_value
    value = (int(time.time() * 1000) << 80) | int.from_bytes(secrets.token_bytes(10), "big")
    with _MONOTONIC_LOCK:
        if value <= _last_value:
            value = _last_value + 1
        _last_value = value
    return _encode_value(value)


def ulid_timestamp_ms(value: str) -> int:
    """Decode the 48-bit millisecond timestamp from a ULID (tests and ordering checks)."""
    return _decode_value(value) >> 80


def bot_marker(bot_id: str, attempt_id: str | None = None) -> str:
    """The body marker of a Bot-authored comment (doc 14 §2/§2.1).

    ``attempt_id=None`` returns the frozen token ``<postel-b-BOT_ULID>`` byte for byte — the form
    every pre-V08 body has and every reader must keep accepting. An ``attempt_id`` appends the
    optional suffix: ``<postel-b-BOT_ULID-ATTEMPT_ULID>``. The suffix is the idempotency identity
    of **one attempt**, so the same Bot's next comment cannot collide with this one (V08); the
    attempt id is minted once when the comment is queued and reused by a retry.
    """
    if not is_ulid(bot_id):
        raise ValueError(f"a Bot id used in a marker must be a ULID: {bot_id!r}")
    if attempt_id is None:
        return f"{BOT_MARKER_PREFIX}{bot_id}>"
    if not is_ulid(attempt_id):
        raise ValueError(f"an attempt id used in a marker must be a ULID: {attempt_id!r}")
    return f"{BOT_MARKER_PREFIX}{bot_id}-{attempt_id}>"


def mention_marker(bot_id: str) -> str:
    """The inline marker of a mention target: ``<postel-m-ULID>`` (doc 14 §2)."""
    if not is_ulid(bot_id):
        raise ValueError(f"a Bot id used in a marker must be a ULID: {bot_id!r}")
    return f"{MENTION_MARKER_PREFIX}{bot_id}>"
