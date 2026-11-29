"""R02 · the config-declared provider registry: descriptors, capabilities, cost, no secrets.

The registry is the "capability flags come from config, never hardcoded per bot" rule (doc 16 §4)
in executable form. These tests also prove the registry carries no secret: an ``api_key`` sitting
in the same config row must not end up in a descriptor or its ``repr``.
"""

from __future__ import annotations

from dataclasses import FrozenInstanceError, fields

import pytest

from postel_studio.runtime import (
    ModelCost,
    ModelDescriptor,
    ModelRef,
    ProviderCapabilities,
    ProviderRegistry,
    UnknownModelError,
)

_RICH_ROW: dict[str, object] = {
    "provider": "openai_chat",
    "model_id": "rich-model",
    "max_context": 128_000,
    "tools": True,
    "parallel_tool_calls": True,
    "reasoning": True,
    "images": False,
    "streaming": True,
    "cost": {"input_per_million": 0.14, "output_per_million": 0.28},
}
_PLAIN_ROW: dict[str, object] = {
    "provider": "openai_chat",
    "model_id": "plain-model",
    "max_context": 8_192,
    "tools": True,
}


def test_capabilities_come_from_the_descriptor() -> None:
    """R02-A3 / D6: every flag is a pure function of the configured descriptor."""
    descriptor = ModelDescriptor(
        provider="openai_chat",
        model_id="m",
        max_context=64_000,
        tools=True,
        parallel_tool_calls=False,
        reasoning=True,
        images=True,
        streaming=False,
    )
    assert descriptor.capabilities == ProviderCapabilities(
        tools=True,
        parallel_tool_calls=False,
        reasoning=True,
        images=True,
        max_context=64_000,
        streaming=False,
    )


def test_same_provider_models_surface_their_own_capabilities() -> None:
    """R02-A3: no per-provider hardcoding — two models of one provider differ as configured."""
    registry = ProviderRegistry.from_mappings((_RICH_ROW, _PLAIN_ROW))
    rich = registry.capabilities(ModelRef(provider="openai_chat", model_id="rich-model"))
    plain = registry.capabilities(ModelRef(provider="openai_chat", model_id="plain-model"))
    assert rich.reasoning is True
    assert rich.parallel_tool_calls is True
    assert rich.max_context == 128_000
    assert plain.reasoning is False
    assert plain.parallel_tool_calls is False
    assert plain.max_context == 8_192
    assert plain.tools is True


def test_registry_is_built_from_config_without_io() -> None:
    """R02-A8: building/resolving the registry is pure config work (no server, no DB)."""
    registry = ProviderRegistry.from_mappings((_RICH_ROW, _PLAIN_ROW))
    assert [descriptor.model_id for descriptor in registry.descriptors] == [
        "rich-model",
        "plain-model",
    ]
    resolved = registry.resolve(ModelRef(provider="openai_chat", model_id="rich-model"))
    assert resolved.max_context == 128_000


def test_unknown_model_raises() -> None:
    """R02-A3: an unconfigured pairing is a loud lookup error, never guessed capabilities."""
    registry = ProviderRegistry.from_mappings((_PLAIN_ROW,))
    with pytest.raises(UnknownModelError) as excinfo:
        registry.capabilities(ModelRef(provider="openai_chat", model_id="missing"))
    assert excinfo.value.provider == "openai_chat"
    assert excinfo.value.model_id == "missing"
    assert "openai_chat/missing" in str(excinfo.value)


def test_duplicate_descriptor_is_rejected() -> None:
    """A duplicate config row would silently shadow the earlier one; refuse it."""
    descriptor = ModelDescriptor(provider="openai_chat", model_id="m")
    with pytest.raises(ValueError, match="duplicate model descriptor"):
        ProviderRegistry((descriptor, descriptor))


def test_cost_is_optional_metadata() -> None:
    """D9: cost is pricing data for R07; absent cost means "unknown", not "free"."""
    rich = ModelDescriptor.from_mapping(_RICH_ROW)
    plain = ModelDescriptor.from_mapping(_PLAIN_ROW)
    assert rich.cost == ModelCost(input_per_million=0.14, output_per_million=0.28)
    assert plain.cost is None
    cached = ModelDescriptor.from_mapping(
        {
            "provider": "p",
            "model_id": "m",
            "cost": {
                "input_per_million": 1.0,
                "output_per_million": 2.0,
                "cached_input_per_million": 0.25,
            },
        }
    )
    assert cached.cost is not None
    assert cached.cost.cached_input_per_million == 0.25


def test_descriptor_has_no_secret_field() -> None:
    """R02-A8 / D9: secrets are the caller's; the registry has no field for them to leak into."""
    names = {field.name for field in fields(ModelDescriptor)}
    assert "api_key" not in names
    assert "secret" not in names
    descriptor = ModelDescriptor.from_mapping({**_RICH_ROW, "api_key": "sk-should-not-be-kept"})
    assert "sk-should-not-be-kept" not in repr(descriptor)


def test_descriptor_and_cost_are_frozen() -> None:
    """Config data is immutable once built; a descriptor cannot change mid-run."""
    descriptor = ModelDescriptor.from_mapping(_RICH_ROW)
    with pytest.raises(FrozenInstanceError):
        descriptor.tools = False  # type: ignore[misc]
    cost = descriptor.cost
    assert cost is not None
    with pytest.raises(FrozenInstanceError):
        cost.input_per_million = 0.0  # type: ignore[misc]


@pytest.mark.parametrize(
    "row",
    [
        {"model_id": "m"},
        {"provider": "", "model_id": "m"},
        {"provider": "p", "model_id": 42},
        {"provider": "p", "model_id": "m", "max_context": -1},
        {"provider": "p", "model_id": "m", "max_context": True},
        {"provider": "p", "model_id": "m", "tools": "yes"},
        {"provider": "p", "model_id": "m", "cost": 3},
        {"provider": "p", "model_id": "m", "cost": {"input_per_million": 1.0}},
        {
            "provider": "p",
            "model_id": "m",
            "cost": {"input_per_million": -1, "output_per_million": 1},
        },
    ],
    ids=[
        "missing-provider",
        "empty-provider",
        "non-string-model",
        "negative-context",
        "bool-context",
        "non-bool-flag",
        "non-mapping-cost",
        "incomplete-cost",
        "negative-cost",
    ],
)
def test_invalid_config_rows_are_rejected(row: dict[str, object]) -> None:
    """Bad config fails at construction with a message naming the field, not at call time."""
    with pytest.raises(ValueError):
        ModelDescriptor.from_mapping(row)


def test_descriptor_defaults_are_conservative() -> None:
    """An under-specified descriptor claims nothing: no tools, no reasoning, context unprobed."""
    descriptor = ModelDescriptor(provider="p", model_id="m")
    capabilities = descriptor.capabilities
    assert capabilities == ProviderCapabilities()
    assert capabilities.streaming is True
    assert capabilities.max_context == 0
