"""Config-declared provider registry (doc 16 §4): descriptors, capabilities and cost.

The registry answers exactly one question without IO: *what can this provider/model pairing do?*
It is built from descriptors the caller's config loader already parsed — no network probe, no
database row, no secret. Doc 16 §4: "models rows (provider, model id, context, tool support,
cost); capability flags come from config + probe result, never hardcoded per bot."

Rulings (R02 D6/D9, `docs/design/issues/R02-provider-seam.md`):

* capabilities are a pure function of the descriptor (``ModelDescriptor.capabilities``); nothing
  here knows about bots, so two bots on the same model cannot disagree;
* secrets are **not** registry data: the API key is resolved by the caller and passed to the
  adapter; descriptors and their ``repr`` carry no secret;
* ``from_mappings`` accepts the config row shape and ignores unknown keys, so a config file that
  also holds an ``api_key`` for the caller cannot leak it into the registry.

This module is pure (R02 D8): no IO, no network, no upper layer.
"""

from __future__ import annotations

from collections.abc import Iterable, Mapping
from dataclasses import dataclass
from typing import Any, cast

from postel_studio.runtime.contract import ModelRef
from postel_studio.runtime.providers import ProviderCapabilities


@dataclass(frozen=True, slots=True, kw_only=True)
class ModelCost:
    """Pricing metadata for R07's usage accounting (USD per million tokens)."""

    input_per_million: float
    output_per_million: float
    cached_input_per_million: float | None = None


@dataclass(frozen=True, slots=True, kw_only=True)
class ModelDescriptor:
    """One configured provider/model pairing (doc 16 §4).

    Field names mirror :class:`~postel_studio.runtime.providers.ProviderCapabilities` where they
    correspond, so the translation in :attr:`capabilities` stays a one-liner that cannot drift.
    ``max_context`` follows the capability convention: ``0`` means "not probed yet".
    """

    provider: str
    model_id: str
    max_context: int = 0
    tools: bool = False
    parallel_tool_calls: bool = False
    reasoning: bool = False
    images: bool = False
    streaming: bool = True
    cost: ModelCost | None = None

    @property
    def capabilities(self) -> ProviderCapabilities:
        """The capability flags this descriptor promises (R02 A3/D6)."""
        return ProviderCapabilities(
            tools=self.tools,
            parallel_tool_calls=self.parallel_tool_calls,
            reasoning=self.reasoning,
            images=self.images,
            max_context=self.max_context,
            streaming=self.streaming,
        )

    @classmethod
    def from_mapping(cls, row: Mapping[str, Any]) -> ModelDescriptor:
        """Build a descriptor from one config row, validating types (no IO).

        Unknown keys are ignored on purpose: a row that also carries deployment secrets (for the
        caller's vault) must not end up in the registry (R02 D9).
        """
        provider = _required_text(row, "provider")
        model_id = _required_text(row, "model_id")
        max_context = _non_negative_int(row, "max_context", default=0)
        cost = _cost_from_mapping(row.get("cost"))
        return cls(
            provider=provider,
            model_id=model_id,
            max_context=max_context,
            tools=_flag(row, "tools", default=False),
            parallel_tool_calls=_flag(row, "parallel_tool_calls", default=False),
            reasoning=_flag(row, "reasoning", default=False),
            images=_flag(row, "images", default=False),
            streaming=_flag(row, "streaming", default=True),
            cost=cost,
        )


class UnknownModelError(LookupError):
    """The registry was asked for a provider/model pairing it has no descriptor for."""

    def __init__(self, model: ModelRef) -> None:
        super().__init__(f"unknown model: {model.provider}/{model.model_id}")
        self.provider = model.provider
        self.model_id = model.model_id


class ProviderRegistry:
    """The config-declared model table (doc 16 §4); constructed without network or DB."""

    def __init__(self, descriptors: Iterable[ModelDescriptor]) -> None:
        by_key: dict[tuple[str, str], ModelDescriptor] = {}
        for descriptor in descriptors:
            key = (descriptor.provider, descriptor.model_id)
            if key in by_key:
                raise ValueError(
                    f"duplicate model descriptor: {descriptor.provider}/{descriptor.model_id}"
                )
            by_key[key] = descriptor
        self._by_key = by_key

    @classmethod
    def from_mappings(cls, rows: Iterable[Mapping[str, Any]]) -> ProviderRegistry:
        """Build the registry from config rows (the shape a config loader hands over)."""
        return cls(ModelDescriptor.from_mapping(row) for row in rows)

    @property
    def descriptors(self) -> tuple[ModelDescriptor, ...]:
        """Every configured descriptor, in configuration order."""
        return tuple(self._by_key.values())

    def resolve(self, model: ModelRef) -> ModelDescriptor:
        """Look up one pairing; unknown models raise :class:`UnknownModelError`."""
        descriptor = self._by_key.get((model.provider, model.model_id))
        if descriptor is None:
            raise UnknownModelError(model)
        return descriptor

    def capabilities(self, model: ModelRef) -> ProviderCapabilities:
        """Surface the configured capability flags for one pairing (R02 A3)."""
        return self.resolve(model).capabilities


def _required_text(row: Mapping[str, Any], key: str) -> str:
    value = row.get(key)
    if not isinstance(value, str) or not value.strip():
        raise ValueError(f"model descriptor needs a non-empty string '{key}'")
    return value


def _non_negative_int(row: Mapping[str, Any], key: str, *, default: int) -> int:
    value = row.get(key, default)
    if isinstance(value, bool) or not isinstance(value, int) or value < 0:
        raise ValueError(f"model descriptor needs a non-negative integer '{key}'")
    return value


def _flag(row: Mapping[str, Any], key: str, *, default: bool) -> bool:
    value = row.get(key, default)
    if not isinstance(value, bool):
        raise ValueError(f"model descriptor needs a boolean '{key}'")
    return value


def _cost_from_mapping(value: Any) -> ModelCost | None:
    if value is None:
        return None
    if not isinstance(value, Mapping):
        raise ValueError("model descriptor 'cost' must be a mapping")
    cost = cast(Mapping[str, Any], value)
    return ModelCost(
        input_per_million=_non_negative_float(cost, "input_per_million"),
        output_per_million=_non_negative_float(cost, "output_per_million"),
        cached_input_per_million=_optional_non_negative_float(cost, "cached_input_per_million"),
    )


def _non_negative_float(row: Mapping[str, Any], key: str) -> float:
    value = row.get(key)
    if isinstance(value, bool) or not isinstance(value, int | float) or value < 0:
        raise ValueError(f"model cost needs a non-negative number '{key}'")
    return float(value)


def _optional_non_negative_float(row: Mapping[str, Any], key: str) -> float | None:
    if row.get(key) is None:
        return None
    return _non_negative_float(row, key)
