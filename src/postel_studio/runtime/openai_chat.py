"""OpenAI Chat Completions wire adapter — the runtime's only IO boundary (R02).

``POST {base_url}/chat/completions`` over SSE, stdlib HTTP only (no new runtime dependency). The
adapter translates the wire into the normalised
:data:`~postel_studio.runtime.providers.ProviderChunk` union and maps every failure onto
doc 16 §4's ``provider_*`` namespace. It is deliberately
*only* Chat Completions: ``anthropic_messages`` and ``openai_responses`` are a named gap in
``docs/design/issues/R02-provider-seam.md`` §7.

Rulings this file implements (see the R02 spec):

* D5 — status/transport failures become :class:`ProviderError` with a **safe** message: static
  phrase + at most a sanitised provider token. The API key and the raw response body are never
  echoed (the adapter never even formats the body into a message).
* D3 — exactly one finish chunk; a trailing usage chunk (after finish) is allowed; a stream that
  ends without a finish chunk is ``provider_invalid``.
* D6 — capabilities come from the caller (a :class:`OpenAIChatConfig` usually built from a
  registry descriptor); the adapter surfaces them unchanged.
* D9 — the API key is a ``repr=False`` config field, sent only in the ``Authorization`` header.

This is the **only** module in ``runtime/`` allowed to import the network stack (R02 D8); it is
registered separately in ``scripts/gate-layers.py`` and imports no upper-layer module.
"""

from __future__ import annotations

import asyncio
import http.client
import json
import re
import urllib.error
import urllib.request
from collections.abc import AsyncIterator, Iterator, Mapping
from dataclasses import dataclass, field
from typing import Any, ClassVar, Final, cast

from postel_studio.runtime.contract import ToolCallRef, ToolDescriptor
from postel_studio.runtime.events import Usage
from postel_studio.runtime.providers import (
    FinishChunk,
    ProviderCapabilities,
    ProviderChunk,
    ProviderError,
    ProviderErrorCode,
    ProviderRequest,
    TextChunk,
    ThinkingChunk,
    ToolCallChunk,
    UsageChunk,
    normalise_finish_reason,
)

OPENAI_CHAT_PATH: Final = "/chat/completions"
DEFAULT_TIMEOUT_SECONDS: Final = 30.0
USER_AGENT: Final = "postel-studio-runtime"

# Only lowercase provider tokens matching this are allowed into a message (D5). Anything longer,
# mixed-case or punctuated is dropped, so an error body can never smuggle text into the message.
_SAFE_TOKEN = re.compile(r"[a-z0-9_.-]{1,64}")

# The providers' own rule for a function name (OpenAI/DeepSeek: `Invalid 'tools[0].function.name':
# string does not match pattern '^[a-zA-Z0-9_-]+$'`). Our internal names are dotted
# (`fs.read`, `git.diff`), so they **cannot** go on the wire as-is — every run with a real provider
# was rejected with HTTP 400 until this mapping existed (U14).
_WIRE_TOOL_NAME = re.compile(r"[a-zA-Z0-9_-]{1,64}")


def wire_tool_name(name: str) -> str:
    """The provider-safe function name for an internal tool name (`.` → `_`).

    Injective over the internal namespace because tool names never contain `_` (they are
    `namespace.verb`); :func:`tool_name_map` asserts that instead of trusting it.
    """
    return name.replace(".", "_")


def tool_name_map(tools: tuple[ToolDescriptor, ...]) -> dict[str, str]:
    """`wire name → internal name` for one request, validated.

    Raises :class:`ProviderError` when a tool name cannot be expressed on the wire (rather than
    sending a request the provider will reject): the mapping is what makes a call round-trip, so a
    collision or an unencodable name is a **local** bug and must fail before the network.
    """
    mapping: dict[str, str] = {}
    for tool in tools:
        wire = wire_tool_name(tool.name)
        if not _WIRE_TOOL_NAME.fullmatch(wire):
            raise ProviderError(
                "provider_invalid",
                f"tool {tool.name!r} cannot be expressed as a provider function name",
            )
        if wire in mapping:
            raise ProviderError(
                "provider_invalid",
                f"tools {mapping[wire]!r} and {tool.name!r} both map to {wire!r}",
            )
        mapping[wire] = tool.name
    return mapping


# Static, safe phrases per normalised kind. The message is never built from response text.
_STATUS_MESSAGES: dict[ProviderErrorCode, str] = {
    "provider_auth": "provider rejected the credentials",
    "provider_rate_limit": "provider rate limit exceeded",
    "provider_context": "request exceeds the model context window",
    "provider_network": "provider is temporarily unavailable",
    "provider_invalid": "provider rejected the request",
}

# Provider error tokens that carry a normalised meaning (matched as substrings on safe tokens).
_ERROR_HINTS: tuple[tuple[tuple[str, ...], ProviderErrorCode], ...] = (
    (
        ("context_length", "context_window", "max_tokens", "too_long", "token_limit"),
        "provider_context",
    ),
    (
        ("rate_limit", "insufficient_quota", "quota_exceeded", "too_many_requests"),
        "provider_rate_limit",
    ),
    (
        ("invalid_api_key", "authentication", "permission", "unauthorized", "forbidden"),
        "provider_auth",
    ),
    (("server_error", "overloaded", "service_unavailable", "internal_error"), "provider_network"),
)


@dataclass(frozen=True, slots=True, kw_only=True)
class OpenAIChatConfig:
    """One Chat Completions endpoint the caller resolved (base URL + key + model + capabilities).

    ``api_key`` is ``repr=False`` on purpose: configs end up in logs and tracebacks, and a secret
    must not be one ``repr()`` away (R02 D9). The key is only ever sent in the Authorization header.
    """

    base_url: str
    api_key: str = field(repr=False)
    model_id: str
    capabilities: ProviderCapabilities
    timeout_seconds: float = DEFAULT_TIMEOUT_SECONDS

    def __post_init__(self) -> None:
        if not self.base_url.startswith(("http://", "https://")):
            raise ValueError("base_url must be an absolute http(s) URL")
        if not self.api_key:
            raise ValueError("api_key must not be empty")
        if not self.model_id:
            raise ValueError("model_id must not be empty")
        if self.timeout_seconds <= 0:
            raise ValueError("timeout_seconds must be positive")


def endpoint_for(base_url: str) -> str:
    """The one endpoint this adapter is allowed to call (doc 16 §4: ``/chat/completions``)."""
    return base_url.rstrip("/") + OPENAI_CHAT_PATH


class OpenAIChatProvider:
    """The Chat Completions implementation of :class:`ModelProvider` (R02 A5)."""

    provider: ClassVar[str] = "openai_chat"

    def __init__(self, config: OpenAIChatConfig) -> None:
        self._config = config
        self._endpoint = endpoint_for(config.base_url)
        # Capabilities are the caller's data, surfaced unchanged (R02 D6).
        self.capabilities = config.capabilities

    @property
    def endpoint(self) -> str:
        """The resolved ``/chat/completions`` URL (no secret in it)."""
        return self._endpoint

    def stream(self, request: ProviderRequest) -> AsyncIterator[ProviderChunk]:
        """Validate the request binding synchronously, then stream normalised chunks."""
        if request.model.provider != self.provider or request.model.model_id != (
            self._config.model_id
        ):
            raise ValueError(
                "request model does not match this adapter: "
                f"{request.model.provider}/{request.model.model_id}"
            )
        return self._stream(request)

    async def _stream(self, request: ProviderRequest) -> AsyncIterator[ProviderChunk]:
        body = json.dumps(_wire_body(self._config.model_id, request)).encode("utf-8")
        try:
            response = await asyncio.to_thread(self._open, body)
        except urllib.error.HTTPError as exc:
            payload = b""
            try:
                payload = await asyncio.to_thread(_read_http_error, exc)
            finally:
                await asyncio.to_thread(exc.close)
            raise _http_error(exc.code, payload) from None
        except urllib.error.URLError:
            raise ProviderError("provider_network", "provider connection failed") from None
        except TimeoutError:
            raise ProviderError("provider_network", "provider request timed out") from None
        except http.client.HTTPException:
            raise ProviderError(
                "provider_invalid", "provider sent a malformed HTTP response"
            ) from None
        try:
            async for chunk in self._read_chunks(response, tool_name_map(request.tools)):
                yield chunk
        finally:
            await asyncio.to_thread(response.close)

    def _open(self, body: bytes) -> http.client.HTTPResponse:
        """Open the SSE response (blocking; runs on a worker thread via ``asyncio.to_thread``)."""
        headers = {
            "Authorization": f"Bearer {self._config.api_key}",
            "Content-Type": "application/json",
            "Accept": "text/event-stream",
            "User-Agent": USER_AGENT,
        }
        request = urllib.request.Request(self._endpoint, data=body, headers=headers, method="POST")
        response = urllib.request.urlopen(request, timeout=self._config.timeout_seconds)
        return cast(http.client.HTTPResponse, response)

    async def _read_chunks(
        self, response: http.client.HTTPResponse, names: Mapping[str, str]
    ) -> AsyncIterator[ProviderChunk]:
        finished = False
        saw_line = False
        while True:
            try:
                line = await asyncio.to_thread(response.readline)
            except TimeoutError:
                raise ProviderError("provider_network", "provider stream timed out") from None
            except (OSError, http.client.HTTPException):
                raise ProviderError("provider_network", "provider stream was interrupted") from None
            if not line:
                break
            saw_line = True
            try:
                decoded = line.decode("utf-8")
            except UnicodeDecodeError:
                raise ProviderError(
                    "provider_invalid", "provider sent non-UTF-8 SSE data"
                ) from None
            parsed = _parse_sse_line(decoded)
            if parsed is None:
                continue
            if isinstance(parsed, _Done):
                break
            for chunk in _chunks_from_payload(parsed, names):
                if isinstance(chunk, FinishChunk):
                    if finished:
                        raise ProviderError(
                            "provider_invalid", "provider sent more than one finish chunk"
                        )
                    finished = True
                    yield chunk
                    continue
                if finished and not isinstance(chunk, UsageChunk):
                    raise ProviderError(
                        "provider_invalid", "provider sent content after the finish chunk"
                    )
                yield chunk
        if finished:
            return
        if not saw_line:
            raise ProviderError("provider_invalid", "provider returned an empty response body")
        raise ProviderError("provider_invalid", "provider stream ended without a finish chunk")


# ---------------------------------------------------------------------------
# Pure wire translation helpers (tested without a socket; the SSE parser itself is not mocked)
# ---------------------------------------------------------------------------


class _Done:
    """Sentinel for the SSE ``[DONE]`` marker (identity comparison only)."""


_SSE_DONE: Final = _Done()


def _wire_body(model_id: str, request: ProviderRequest) -> dict[str, Any]:
    """The Chat Completions request body for one normalised request."""
    body: dict[str, Any] = {
        "model": model_id,
        "messages": _wire_messages(request),
        "stream": True,
    }
    if request.tools:
        body["tools"] = _wire_tools(request.tools)
        body["tool_choice"] = "auto"
    if request.reasoning_effort:
        # D08 (issue #124): the selected 档位's API value, verbatim. Omitted (not nulled) when no
        # level is selected: an explicit `null` is a different request than "no field" to some
        # OpenAI-compatible servers.
        body["reasoning_effort"] = request.reasoning_effort
    return body


def _wire_messages(request: ProviderRequest) -> list[dict[str, Any]]:
    """Map provider-neutral messages onto the wire shape; system prompt goes first (doc 16 §4)."""
    messages: list[dict[str, Any]] = []
    if request.system_prompt:
        messages.append({"role": "system", "content": request.system_prompt})
    for message in request.messages:
        wire: dict[str, Any] = {"role": message.role, "content": message.content}
        if message.tool_call_id is not None:
            wire["tool_call_id"] = message.tool_call_id
        if message.name is not None:
            wire["name"] = message.name
        if message.tool_calls:
            wire["tool_calls"] = _wire_tool_calls(message.tool_calls)
        messages.append(wire)
    return messages


def _wire_tools(tools: tuple[ToolDescriptor, ...]) -> list[dict[str, Any]]:
    """Map tool descriptors onto OpenAI function schemas.

    `function.name` is the **wire** name (`fs.read` → `fs_read`): the providers' own pattern is
    `^[a-zA-Z0-9_-]+$`, so a dotted name is rejected with HTTP 400 before the model ever sees it.
    """
    return [
        {
            "type": "function",
            "function": {
                "name": wire_tool_name(tool.name),
                "description": tool.description,
                "parameters": dict(tool.input_schema),
            },
        }
        for tool in tools
    ]


def _wire_tool_calls(tool_calls: tuple[ToolCallRef, ...]) -> list[dict[str, Any]]:
    """Map an assistant message's assembled tool calls back to the wire shape (R03 D3).

    The arguments are replayed as the raw JSON text the model produced (``ToolCallRef.arguments``),
    never re-serialised from a parsed object: a re-encoded payload can change byte-for-byte and
    some providers reject a tool call whose arguments no longer match an earlier response.
    """
    return [
        {
            "id": call.id,
            "type": "function",
            "function": {"name": wire_tool_name(call.name), "arguments": call.arguments},
        }
        for call in tool_calls
    ]


def _parse_sse_line(line: str) -> Mapping[str, Any] | _Done | None:
    """Parse one SSE line: payload mapping, :data:`_SSE_DONE`, or ``None`` (ignore the line)."""
    stripped = line.strip()
    if not stripped or stripped.startswith(":"):
        return None
    if not stripped.startswith("data:"):
        return None  # event:/id:/retry: fields carry nothing this adapter uses
    data = stripped[len("data:") :].strip()
    if data == "[DONE]":
        return _SSE_DONE
    try:
        payload = json.loads(data)
    except ValueError:
        raise ProviderError("provider_invalid", "provider sent malformed SSE data") from None
    if not isinstance(payload, dict):
        raise ProviderError("provider_invalid", "provider sent a non-object SSE payload")
    return cast(Mapping[str, Any], payload)


def _chunks_from_payload(
    payload: Mapping[str, Any], names: Mapping[str, str] | None = None
) -> Iterator[ProviderChunk]:
    """Translate one SSE JSON payload into normalised chunks (D2/D3).

    ``names`` maps a wire function name back to the internal tool name (`fs_read` → `fs.read`), so
    nothing above this module ever sees the wire spelling.
    """
    error = payload.get("error")
    if error is not None:
        raise _error_from_object(error)
    choices_value = payload.get("choices")
    if choices_value is None:
        usage = _usage_from_payload(payload)
        if usage is not None:
            yield UsageChunk(usage=usage)
            return
        raise ProviderError("provider_invalid", "provider sent an unrecognised SSE payload")
    choices = _as_list(choices_value, "choices")
    for choice in choices:
        choice_payload = _as_object(choice, "choices entry")
        delta = choice_payload.get("delta")
        if delta is not None:
            yield from _chunks_from_delta(_as_object(delta, "choice delta"), names)
        finish_reason = choice_payload.get("finish_reason")
        if finish_reason is not None:
            if not isinstance(finish_reason, str):
                raise ProviderError("provider_invalid", "provider sent a non-string finish_reason")
            yield FinishChunk(reason=normalise_finish_reason(finish_reason))
    usage = _usage_from_payload(payload)
    if usage is not None:
        yield UsageChunk(usage=usage)


def _chunks_from_delta(
    delta: Mapping[str, Any], names: Mapping[str, str] | None = None
) -> Iterator[ProviderChunk]:
    """Translate one choice's ``delta`` object (content / reasoning / tool call fragments)."""
    content = delta.get("content")
    if content is not None:
        if not isinstance(content, str):
            raise ProviderError("provider_invalid", "provider sent a non-string content delta")
        if content:
            yield TextChunk(delta=content)
    reasoning = delta.get("reasoning_content")
    if reasoning is not None:
        if not isinstance(reasoning, str):
            raise ProviderError(
                "provider_invalid", "provider sent a non-string reasoning_content delta"
            )
        if reasoning:
            yield ThinkingChunk(delta=reasoning)
    tool_calls = delta.get("tool_calls")
    if tool_calls is not None:
        for entry in _as_list(tool_calls, "tool_calls"):
            yield _tool_call_chunk(entry, names)


def _tool_call_chunk(entry: object, names: Mapping[str, str] | None = None) -> ToolCallChunk:
    """Translate one wire ``tool_calls`` entry into a :class:`ToolCallChunk` fragment."""
    payload = _as_object(entry, "tool_calls entry")
    raw_index = payload.get("index", 0)
    if isinstance(raw_index, bool) or not isinstance(raw_index, int) or raw_index < 0:
        raise ProviderError("provider_invalid", "provider sent an invalid tool-call index")
    name: str | None = None
    arguments = ""
    function = payload.get("function")
    if function is not None:
        function_payload = _as_object(function, "tool_calls.function")
        name = _text_or_none(function_payload.get("name"))
        arguments = _arguments_delta(function_payload.get("arguments"))
    if name is not None and names:
        # `fs_read` on the wire is `fs.read` inside the kernel; an unknown wire name is passed
        # through unchanged so the loop's own "no such tool" path can answer it honestly.
        name = names.get(name, name)
    return ToolCallChunk(
        index=raw_index,
        id=_text_or_none(payload.get("id")),
        name=name,
        arguments_delta=arguments,
    )


def _usage_from_payload(payload: Mapping[str, Any]) -> Usage | None:
    """Parse the wire ``usage`` object if present (may arrive before or after finish, D3)."""
    raw = payload.get("usage")
    if raw is None:
        return None
    usage = _as_object(raw, "usage")
    prompt_tokens = _int_field(usage, "prompt_tokens")
    completion_tokens = _int_field(usage, "completion_tokens")
    cached_tokens = 0
    details = usage.get("prompt_tokens_details")
    if details is not None:
        details_payload = _as_object(details, "usage details")
        cached_tokens = _int_field(details_payload, "cached_tokens", default=0)
    return Usage(
        prompt_tokens=prompt_tokens,
        completion_tokens=completion_tokens,
        cached_tokens=cached_tokens,
    )


def _http_error(status: int, body: bytes) -> ProviderError:
    """Build one normalised, safe error from an HTTP status + response body (D5)."""
    payload = _json_object_or_none(body)
    code = _normalise_status(status, payload)
    detail = _error_detail(payload)
    message = _STATUS_MESSAGES[code]
    if detail is not None:
        message = f"{message} ({detail})"
    return ProviderError(code, message, status_code=status)


def _normalise_status(status: int, payload: Mapping[str, Any] | None) -> ProviderErrorCode:
    """Map an HTTP status (plus optional provider error token) onto doc 16 §4's namespace."""
    if status in (401, 403):
        return "provider_auth"
    if status == 429:
        return "provider_rate_limit"
    if status == 404:
        return "provider_invalid"
    if 500 <= status <= 599:
        return "provider_network"
    if status == 413:
        return "provider_context"
    if status == 400:
        hinted = _error_code_from_detail(_error_detail(payload))
        return hinted if hinted is not None else "provider_invalid"
    return "provider_invalid"


def _error_from_object(error: object) -> ProviderError:
    """Normalise an in-stream ``{"error": {...}}`` payload (some servers stream errors)."""
    detail = _error_detail({"error": error})
    code = _error_code_from_detail(detail) or "provider_invalid"
    message = _STATUS_MESSAGES[code]
    if detail is not None:
        message = f"{message} ({detail})"
    return ProviderError(code, message)


def _error_code_from_detail(detail: str | None) -> ProviderErrorCode | None:
    if detail is None:
        return None
    for needles, code in _ERROR_HINTS:
        if any(needle in detail for needle in needles):
            return code
    return None


def _error_detail(payload: Mapping[str, Any] | None) -> str | None:
    """Extract at most one *sanitised* provider token from an error payload (never the body).

    Only ``error.code`` / ``error.type`` / top-level ``code`` and only when the whole token matches
    ``[a-z0-9_.-]{1,64}`` after lowercasing. ``error.message`` is deliberately ignored: that is the
    field most likely to echo request data.
    """
    if payload is None:
        return None
    error = payload.get("error")
    if isinstance(error, Mapping):
        error_payload = cast(Mapping[str, Any], error)
        return _safe_token(error_payload.get("code")) or _safe_token(error_payload.get("type"))
    return _safe_token(payload.get("code"))


def _safe_token(value: object) -> str | None:
    if not isinstance(value, str):
        return None
    candidate = value.strip().lower()
    return candidate if _SAFE_TOKEN.fullmatch(candidate) else None


def _json_object_or_none(body: bytes) -> Mapping[str, Any] | None:
    if not body:
        return None
    try:
        payload = json.loads(body)
    except ValueError:
        return None
    return cast(Mapping[str, Any], payload) if isinstance(payload, dict) else None


def _read_http_error(error: urllib.error.HTTPError) -> bytes:
    """Read an error response body for status/detail mapping; failures degrade to empty."""
    try:
        return error.read()
    except (OSError, http.client.HTTPException):
        return b""


def _as_object(value: object, what: str) -> Mapping[str, Any]:
    if not isinstance(value, Mapping):
        raise ProviderError("provider_invalid", f"provider sent a non-object {what}")
    return cast(Mapping[str, Any], value)


def _as_list(value: object, what: str) -> list[object]:
    if not isinstance(value, list):
        raise ProviderError("provider_invalid", f"provider sent a non-list {what}")
    return cast(list[object], value)


def _text_or_none(value: object) -> str | None:
    if value is None:
        return None
    if not isinstance(value, str):
        raise ProviderError("provider_invalid", "provider sent a non-string text field")
    return value or None


def _arguments_delta(value: object) -> str:
    if value is None:
        return ""
    if not isinstance(value, str):
        raise ProviderError("provider_invalid", "provider sent non-string tool arguments")
    return value


def _int_field(payload: Mapping[str, Any], key: str, *, default: int | None = None) -> int:
    value = payload.get(key, default)
    if isinstance(value, bool) or not isinstance(value, int) or value < 0:
        raise ProviderError("provider_invalid", f"provider sent an invalid '{key}' value")
    return value


__all__ = [
    "DEFAULT_TIMEOUT_SECONDS",
    "OPENAI_CHAT_PATH",
    "OpenAIChatConfig",
    "OpenAIChatProvider",
    "endpoint_for",
]
