"""D08 · the `provider.*` frame handlers (issue #124).

The handlers are deliberately thin: params in, payload out, and the **one** place the two D08
refusal types become frame errors. `provider_service.py` owns every rule (validation, vault, probe,
resolution); `api/gateway.py` only routes.

Error mapping (07 §1.3, all registered):

* `ProviderValidationError` → its own `code` (`INVALID_PARAMS`, `NOT_SUPPORTED`, `ALREADY_EXISTS`,
  `INTERNAL`);
* `ProviderUnavailableError` → `ADAPTER_UNAVAILABLE` / `PROVIDER_AUTH` / `ADAPTER_TIMEOUT` /
  `NOT_SUPPORTED`;
* anything else is a bug and stays a 500 (`INTERNAL` at the gateway's boundary).

No method returns the API key, a mask of it, or the vault ref name. The key enters the kernel
only through `create`/`update`/`probe` params and leaves only inside `Vault.put` / an
Authorization header.
"""

from __future__ import annotations

import functools
from collections.abc import Callable
from typing import Any, cast

from postel_studio.api import frames
from postel_studio.domain import providers as vocab
from postel_studio.provider_service import ProviderService


def guard[T](method: Callable[..., T]) -> Callable[..., T]:
    """Translate the two D08 refusal types into the frame envelope (same code/message)."""

    @functools.wraps(method)
    def wrapper(*args: object, **kwargs: object) -> T:
        try:
            return method(*args, **kwargs)
        except (vocab.ProviderValidationError, vocab.ProviderUnavailableError) as exc:
            raise frames.FrameError(exc.code, exc.message) from None

    return cast(Callable[..., T], wrapper)


def guarded[T](cls: type[T]) -> type[T]:
    """Class decorator: `guard` every public callable defined on the class body."""
    for name, value in list(vars(cls).items()):
        if name.startswith("_"):
            continue
        if isinstance(value, staticmethod):
            setattr(cls, name, staticmethod(guard(value.__func__)))
        elif callable(value) and not isinstance(value, type):
            setattr(cls, name, guard(cast(Callable[..., Any], value)))
    return cls


@guarded
class ProviderRpc:
    """One service instance, eight methods (D08 §4)."""

    def __init__(self, service: ProviderService) -> None:
        self._service = service

    def list(self, params: dict[str, object]) -> dict[str, object]:
        del params
        return self._service.list_providers()

    def create(self, params: dict[str, object]) -> dict[str, object]:
        return self._service.create(params)

    def update(self, params: dict[str, object]) -> dict[str, object]:
        return self._service.update(params)

    def delete(self, params: dict[str, object]) -> dict[str, object]:
        return self._service.delete(params)

    def model_create(self, params: dict[str, object]) -> dict[str, object]:
        return self._service.model_create(params)

    def model_update(self, params: dict[str, object]) -> dict[str, object]:
        return self._service.model_update(params)

    def model_delete(self, params: dict[str, object]) -> dict[str, object]:
        return self._service.model_delete(params)

    def probe(self, params: dict[str, object]) -> dict[str, object]:
        return self._service.probe(params)


__all__ = ["ProviderRpc", "guard", "guarded"]
