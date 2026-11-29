"""Provider capability data (doc 16 §4).

Capabilities come from provider config plus a probe result, never from a hardcoded per-bot table
(doc 16 §4). R01 freezes only the data type: the ``ModelProvider`` protocol, chunk normalisation
and the concrete adapters are R02.
"""

from __future__ import annotations

from dataclasses import dataclass


@dataclass(frozen=True, slots=True, kw_only=True)
class ProviderCapabilities:
    """What one provider/model pairing can do (doc 16 §4).

    ``max_context`` is the context window in tokens (``0`` means "not probed yet"); the rest are
    feature flags. The adapter must surface the probed value, not its own hopes.
    """

    tools: bool = False
    parallel_tool_calls: bool = False
    reasoning: bool = False
    images: bool = False
    max_context: int = 0
    streaming: bool = True
