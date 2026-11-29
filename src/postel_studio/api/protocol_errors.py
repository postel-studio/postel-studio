"""Small plumbing shared by the D04 handlers: turn a pure `ProtocolError` into a frame error.

`domain/protocol.py` is L0 and cannot import the frame layer, so its validators refuse with a
`ProtocolError` carrying an already-registered 07 §1.3 code. The D04 handler modules are the
boundary that maps it to `frames.FrameError` (like the shipped M3 handlers map their refusals).
One decorator instead of forty `try/except` blocks; a public method of a D04 service is always
callable from a test **and** from the gateway with the same error contract.
"""

from __future__ import annotations

import functools
from collections.abc import Callable
from typing import Any, TypeVar, cast

from postel_studio.api import frames
from postel_studio.domain.protocol import ProtocolError

T = TypeVar("T")


def protocol_error_to_frame(exc: ProtocolError) -> frames.FrameError:
    """The same code/message, as the frame layer's exception type."""
    return frames.FrameError(exc.code, exc.message)


def guard[T](method: Callable[..., T]) -> Callable[..., T]:
    """Wrap one method so a `ProtocolError` leaves it as a `FrameError`."""

    @functools.wraps(method)
    def wrapper(*args: object, **kwargs: object) -> T:
        try:
            return method(*args, **kwargs)
        except ProtocolError as exc:
            raise protocol_error_to_frame(exc) from None

    return cast(Callable[..., T], wrapper)


def guarded[T](cls: type[T]) -> type[T]:
    """Class decorator: `guard` every public callable defined on the class body.

    Applied to the D04 services so the contract is uniform without repeating `try/except` in every
    method. Private helpers are left alone (they raise `ProtocolError` internally, which the
    public entry point converts).
    """
    for name, value in list(vars(cls).items()):
        if name.startswith("_"):
            continue
        if isinstance(value, staticmethod):
            setattr(cls, name, staticmethod(guard(value.__func__)))
        elif callable(value) and not isinstance(value, type):
            setattr(cls, name, guard(cast(Callable[..., Any], value)))
    return cls


__all__ = ["guard", "guarded", "protocol_error_to_frame"]
