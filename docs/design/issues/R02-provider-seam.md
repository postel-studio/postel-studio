# R02 — Provider seam: ModelProvider, fake provider, OpenAI-compatible adapter

**Slice:** R02 (doc [15](../15-build-plan-70.md) §4, E1 — native runtime), lane A/runtime.
**Depends on:** R01 (runtime contracts + typed events, merged in `f8be1da`; design
[16 §1–§4](../16-runtime-design.md)).
**Branch:** `feat/r02-provider-seam`.
**Write scope:** `src/postel_studio/runtime/`, `tests/`, `docs/design/issues/R02-*`,
`docs/codemap/`, `scripts/gate-layers.py`.
**Not in scope:** Anthropic Messages and OpenAI Responses adapters (named gap, §7), the turn loop
(R03), retries / abort wiring (R03/R07), tool execution (R04), approvals (R05), sessions (R06),
scheduler (R08), conformance suite (R09), and any change to `storage/`, `remote/`, `web/`.

## 1. User-visible acceptance

R02 is the provider slice: it brings the runtime's first two model seams and nothing is clickable
yet. What becomes true is that **one provider-independent stream of normalised chunks** can be
produced two ways — deterministically by a scripted fake provider, and for real by an OpenAI
Chat Completions adapter talking to a local HTTP server — and that what a provider can do is
**data read from configuration**, not a hardcoded per-Bot table. Provider failures arrive as
normalised `provider_*` errors whose message is safe to log or show (never the API key, never the
raw response body).

Observable proof: `postel_studio.runtime` exposes the chunk union, the `ModelProvider` protocol,
the fake provider and the registry; `postel_studio.runtime.openai_chat` streams from a real
`http.server` fixture and maps every documented boundary to a normalised error kind.

| # | Acceptance criterion |
|---|---|
| R02-A1 | A `ModelProvider.stream(request)` yields a stream of normalised chunks: `text`, `thinking`, `tool-call`, `usage`, `finish` — as typed frozen objects, in wire order, with the exact field names frozen in §2. The fake provider and the OpenAI adapter both satisfy the protocol (static + runtime conformance). |
| R02-A2 | Tool-call deltas **assemble correctly across chunks**, split arguments included: `assemble_tool_calls()` concatenates argument fragments per provider `index`, keeps `id`/`name` first-wins, orders by `index`, and rejects an incomplete/contradictory call with `provider_invalid`. Parallel calls (two indices interleaved) assemble into two calls with the right ids, names and arguments. |
| R02-A3 | Capability flags are **surfaced as data**, never hardcoded per Bot: a config-declared `ModelDescriptor` produces `ProviderCapabilities`; the registry resolves a `ModelRef` → descriptor → capabilities without network or database access; two models of the same provider with different descriptors surface different capabilities; an unknown model raises `UnknownModelError`. |
| R02-A4 | The **fake provider is deterministic** (`script` is data; no clock, randomness, IO, or request dependence) and its named scripts cover text, thinking, usage, tool calls (split and parallel), the empty stream, and injection of **all five** normalised `provider_*` kinds. It refuses to emit chunks that contradict its declared capabilities (capability honesty). |
| R02-A5 | **One real wire adapter** — OpenAI Chat Completions — works against a **real local HTTP server** (`http.server` in a thread, no parser mocking): `POST {base_url}/chat/completions`, `Authorization: Bearer <key>`, SSE parsing, `choices[0].delta.content`, `reasoning_content`, `tool_calls` deltas, `usage`, `finish_reason`. The adapter sends no other endpoint. |
| R02-A6 | Every documented failure boundary normalises onto doc 16 §4's namespace — 401/403 (`provider_auth`), 429 (`provider_rate_limit`), context-length 400/413 (`provider_context`), 5xx/timeout/connection failure (`provider_network`), 404/malformed SSE/empty body/stream without finish (`provider_invalid`) — with a safe message: the API key and the raw response body are never echoed, and `status_code` carries the HTTP status instead. |
| R02-A7 | **Purity stays honest**: `contract.py`, `events.py`, `stub.py` (and the new `providers.py`, `registry.py`, `fake.py`) import no IO/network; `openai_chat.py` is registered in `scripts/gate-layers.py` as the **only** runtime file allowed to import the network stack and still imports no upper layer; `import postel_studio.runtime` does not import the wire adapter. |
| R02-A8 | The provider registry is **config-declared and secret-free**: descriptors carry provider, model id, context, capability flags and cost; they are constructed without network/DB; no descriptor or registry stores an API key, and no `repr()` leaks one (the adapter takes the key as a `repr=False` field and never logs it). |

## 2. Key rulings (frozen by this slice)

**D1 — `ModelProvider.stream()` is a sync method returning an async iterator.**
Doc 16 §4's signature is kept literally: `def stream(request) -> AsyncIterator[ProviderChunk]`
(not `async def`). Same reasoning as R01 D1: building the stream must not be able to fail
asynchronously, and wrappers (usage accounting in R07) can tee the iterator before the first chunk.
The concrete adapters may implement it as `async def` *generators* — calling an async generator
function is itself synchronous.

```python
class ModelProvider(Protocol):
    capabilities: ProviderCapabilities

    def stream(self, request: ProviderRequest) -> AsyncIterator[ProviderChunk]: ...
```

**D2 — The chunk union is closed and its field names are frozen.**

```python
@dataclass(frozen=True, slots=True, kw_only=True)
class TextChunk:
    delta: str


@dataclass(frozen=True, slots=True, kw_only=True)
class ThinkingChunk:
    delta: str


@dataclass(frozen=True, slots=True, kw_only=True)
class ToolCallChunk:
    index: int
    id: str | None
    name: str | None
    arguments_delta: str


@dataclass(frozen=True, slots=True, kw_only=True)
class UsageChunk:
    usage: Usage


@dataclass(frozen=True, slots=True, kw_only=True)
class FinishChunk:
    reason: FinishReason


type ProviderChunk = TextChunk | ThinkingChunk | ToolCallChunk | UsageChunk | FinishChunk
```

`Usage` and `FinishReason` are R01's existing types (`events.py`), so usage accounting and
`turn.done.finish_reason` (R03) speak the same vocabulary as the event stream. Text/thinking carry
`delta` (the same name as `text.delta` / `thinking.delta`): a chunk is a delta, and the consumer
accumulates. `ToolCallChunk.arguments_delta` is named explicitly so nobody mistakes it for a whole
JSON document.

**D3 — A well-formed stream yields exactly one `FinishChunk`, but usage may follow it.**
OpenAI's `stream_options.include_usage` sends usage in a trailing chunk **after** the chunk that
carries `finish_reason`; a consumer that assumes "finish is last" drops usage. Ruling: `FinishChunk`
is emitted exactly once and is the last *content-bearing* chunk; `UsageChunk` may appear before or
after it, and the stream continues until `[DONE]`/EOF. Anything else after finish is
`provider_invalid`. A stream that ends without any finish chunk is `provider_invalid` — the adapter
never invents a finish reason.

**D4 — Tool-call fragments are assembled by `index`, with explicit merge semantics.**
`assemble_tool_calls(chunks)` returns `AssembledToolCall(index, id, name, arguments)`:
`arguments` is the concatenation of every `arguments_delta` for that index (in stream order);
`id` and `name` are **first non-empty wins** (providers repeat or re-send them inconsistently; a
second, different value is a contract violation); result order is `index` ascending. A call with no
id, no name, or a conflicting id/name is `provider_invalid` — silently inventing `call_<n>` would
make a fabricated tool result look real.

**D5 — Errors normalise onto doc 16 §4's closed namespace.**
`ProviderErrorCode` is the five-code union from `events.PROVIDER_ERROR_CODES`
(`provider_auth | provider_rate_limit | provider_context | provider_network | provider_invalid`).
`ProviderError(code, message, *, status_code=None)` is the **only** exception the provider seam
raises for provider-originated failures; the code lives in the type, not in message text. Status
mapping (adapter):

| Wire condition | Code |
|---|---|
| 401 / 403 (also 400 whose provider code is an auth code) | `provider_auth` |
| 429 (also `rate_limit_exceeded`, `insufficient_quota`) | `provider_rate_limit` |
| 400/413 whose provider code is `context_length_exceeded` / max-token | `provider_context` |
| 5xx, timeout (connect or read), connection failure, truncated stream | `provider_network` |
| 404, other 4xx, malformed SSE, empty response body, no finish chunk | `provider_invalid` |

Safe messages are static phrases (plus an optional **sanitised** provider error token: at most
`[a-z0-9_.-]{1,64}` from `error.code`/`error.type` — never `error.message`, never the body, never
request headers). `status_code` is HTTP metadata, not secret.

**D6 — Capabilities are data from the descriptor, not from the provider name or the Bot.**
`ModelDescriptor.capabilities` is the single translation from config to `ProviderCapabilities`.
The adapter receives capabilities from its caller (the composition root / registry) and exposes
them unchanged: it does not probe, guess, or hardcode them. The fake provider declares capabilities
too and rejects a script that contradicts them (thinking without `reasoning`, tool calls without
`tools`, two indices without `parallel_tool_calls`, any script with `streaming=False`).

**D7 — The fake provider is deterministic by construction.**
`FakeProvider(script, capabilities)` holds a tuple of `ProviderChunk | ProviderError`; streaming
iterates the tuple and raises a scripted `ProviderError` in place. No clock, no random, no IO, and
the request does not influence the script, so two runs of the same script produce equal chunk
tuples. Every wire failure scenario is expressible as a script, which is what makes R09's
conformance suite independent of the network.

**D8 — `openai_chat.py` is the single IO boundary of the runtime; the package stays importable
without it.**
`runtime/__init__.py` re-exports the pure seam (protocol, chunks, fake, registry) but **not** the
wire adapter: `import postel_studio.runtime` must not load the HTTP stack, and the composition root
(R03 and later) imports `postel_studio.runtime.openai_chat` explicitly. In `scripts/gate-layers.py`
the pure runtime files get network modules added to their forbidden list (defence in depth on top
of the purity test), while `runtime/openai_chat.py` is registered separately with the upper-layer
forbids but without a network forbid — network capability exists in exactly one registered file.

**D9 — The registry is pure configuration; secrets are the caller's problem.**
`ProviderRegistry` is built from `ModelDescriptor`s (or `from_mappings()` rows) with no IO in the
constructor. `ModelDescriptor` has no secret field; `ModelCost` is optional pricing metadata
(per-million input/output/cached tokens) for R07's accounting. The API key is resolved by the
caller and passed to `OpenAIChatConfig(api_key=...)`, a `repr=False` field; the adapter never puts
it in a request body, prompt, log line or exception message.

**D10 — Chat Completions only; the other two adapters are a named gap.**
Doc 16 §4 names three adapters. R02 ships exactly one real one (`openai_chat`); `anthropic_messages`
and `openai_responses` stay unimplemented and are called out in §7 as a named gap (with the
normalised chunk union as their target). There is no partial/placeholder adapter: a missing adapter
is honest, a stub that pretends to talk to a provider is not.

## 3. Boundary matrix

Enumerated from the data model and the wire protocol, not from the happy path.

| Surface | States that must be covered | Covered by |
|---|---|---|
| Chunk union | each of the 5 kinds produced; frozen; unknown chunk kind impossible (closed union) | `test_runtime_providers.py` chunk tests |
| Tool-call assembly | single split arguments; parallel interleaved indices; id/name repeated identically; id/name first-wins; missing id; missing name; conflicting id on one index; empty arguments (no-arg tool) | `test_runtime_providers.py::test_*assembl*` |
| Finish normalisation | `stop`, `length`, `tool_calls`, `function_call`, `content_filter`, unknown token | `test_runtime_providers.py::test_finish_reason_*` |
| Fake provider scripts | canonical text+thinking+usage; tool call split; parallel calls; empty stream (finish only); each of the 5 error kinds; partial text then error | `test_runtime_fake.py` |
| Fake capability honesty | thinking with `reasoning=False`; tool call with `tools=False`; two indices with `parallel_tool_calls=False`; `streaming=False` | `test_runtime_fake.py::test_fake_provider_rejects_*` |
| Registry | descriptor → capabilities; same provider, different models; duplicate descriptor; unknown model; config mappings (valid, missing required, bad type); cost present/absent | `test_runtime_registry.py` |
| Wire request | path `/chat/completions`; bearer header; model id; system prompt; user/assistant/tool messages; tools schema; `stream: true` | `test_runtime_openai_chat.py::test_request_*` |
| SSE parse | text deltas; `reasoning_content`; split tool-call arguments; parallel tool calls; usage before/after finish; `[DONE]`; comments/`event:` lines ignored | `test_runtime_openai_chat.py::test_stream_*` |
| HTTP errors | 401, 403, 404, 429, 400 context-length, 413, 500, 503 | `test_runtime_openai_chat.py::test_http_*` |
| Transport errors | timeout during headers, timeout during body, connection refused | `test_runtime_openai_chat.py::test_*timeout*`, `::test_connection_failure_*` |
| Malformed input | non-JSON `data:` line; non-object JSON; `choices` of wrong type; bad `usage`; content after finish; duplicate finish; empty body; stream without finish | `test_runtime_openai_chat.py::test_malformed_*`, `::test_empty_*`, `::test_missing_finish_*` |
| Secret safety | 401 body echoing the key; verbose provider error message; `repr(config)`/`repr(provider)`; `str(ProviderError)` | `test_runtime_openai_chat.py::test_provider_error_never_echoes_the_api_key`, `::test_config_repr_hides_the_api_key` |
| Purity / layers | pure modules import no IO; exactly one IO-capable runtime file; package import does not load it; gate registers adapter | `test_runtime_purity.py` |

## 4. Acceptance → test map

| Acceptance | Test |
|---|---|
| R02-A1 | `tests/test_runtime_providers.py::test_chunk_union_covers_the_five_normalised_kinds`, `tests/test_runtime_providers.py::test_provider_protocol_is_satisfied_by_both_providers`, `tests/test_runtime_fake.py::test_canonical_script_streams_text_thinking_and_usage` |
| R02-A2 | `tests/test_runtime_providers.py::test_assembled_tool_call_arguments_span_chunks`, `::test_parallel_tool_calls_assemble_by_index`, `::test_tool_call_without_id_is_rejected`, `::test_conflicting_id_on_one_index_is_rejected` |
| R02-A3 | `tests/test_runtime_registry.py::test_capabilities_come_from_the_descriptor`, `::test_same_provider_models_surface_their_own_capabilities`, `::test_unknown_model_raises` |
| R02-A4 | `tests/test_runtime_fake.py::test_fake_provider_is_deterministic`, `::test_canonical_script_streams_text_thinking_and_usage`, `::test_tool_call_script_assembles`, `::test_parallel_tool_call_script_assembles`, `::test_empty_stream_...`, `::test_every_provider_error_kind_is_injectable`, `::test_fake_provider_rejects_*` |
| R02-A5 | `tests/test_runtime_openai_chat.py::test_request_path_headers_and_body`, `::test_stream_text_thinking_and_finish`, `::test_stream_tool_call_deltas_assemble`, `::test_stream_parallel_tool_calls_assemble`, `::test_usage_is_parsed_before_or_after_finish` |
| R02-A6 | `tests/test_runtime_openai_chat.py::test_http_401_maps_to_provider_auth` (and the parametrised `::test_http_status_maps_to_normalised_code`), `::test_timeout_maps_to_provider_network`, `::test_malformed_sse_is_provider_invalid`, `::test_empty_body_is_provider_invalid`, `::test_provider_error_never_echoes_the_api_key` |
| R02-A7 | `tests/test_runtime_purity.py::test_pure_modules_import_no_io`, `::test_openai_chat_is_the_only_network_capable_runtime_file`, `::test_package_import_does_not_load_the_wire_adapter`, `::test_gate_layer_registration_covers_every_runtime_file`; `scripts/gate-layers.py` |
| R02-A8 | `tests/test_runtime_registry.py::test_registry_is_built_from_config_without_io`, `::test_descriptor_has_no_secret_field`, `::test_descriptor_repr_is_secret_free` |
| type-checked at build time | `mypy --strict`: `assert_type` on chunk fields; `provider: ModelProvider = FakeProvider(...)` structural assignment; `assert_type` on assembled call fields |
| reverse checks (09 §2.1) | `tests/test_reverse_checks.py` `R02 #1–#4` (§6) |

## 5. Executed evidence

Every command in this section was run **after** the implementation commit, in this worktree
(`/home/postel/workspace/wt/r02`, branch `feat/r02-provider-seam`); the blocks are the tails of the
real output (09 §3.4: numbers are pasted from commands, never from memory). They are recorded in a
separate evidence commit on this branch so the spec-first commit stays first.

### 5.1 Provider-seam tests

```bash
uv run pytest tests/test_runtime_providers.py tests/test_runtime_fake.py \
  tests/test_runtime_registry.py tests/test_runtime_openai_chat.py tests/test_runtime_purity.py \
  --no-cov -o addopts="--strict-markers --strict-config" -q
```
```text
........................................................................ [ 60%]
................................................                         [100%]
120 passed in 20.81s
```

### 5.2 A live fake-provider stream (no network)

```bash
uv run python -c '
import asyncio
from postel_studio.runtime import (
    FakeProvider, Message, ModelRef, ProviderRequest,
    assemble_tool_calls, canonical_script, parallel_tool_call_script,
)
request = ProviderRequest(
    model=ModelRef(provider="fake", model_id="fake-model"),
    system_prompt="",
    messages=(Message(role="user", content="hi"),),
)
async def main():
    chunks = [chunk async for chunk in FakeProvider(script=canonical_script()).stream(request)]
    print("canonical:", [type(chunk).__name__ for chunk in chunks])
    print("text:", "".join(chunk.delta for chunk in chunks if type(chunk).__name__ == "TextChunk"))
    calls = assemble_tool_calls(
        [chunk async for chunk in FakeProvider(script=parallel_tool_call_script()).stream(request)]
    )
    print("parallel calls:", [(call.id, call.name, call.arguments) for call in calls])
asyncio.run(main())
'
```
```text
canonical: ['ThinkingChunk', 'TextChunk', 'TextChunk', 'UsageChunk', 'FinishChunk']
text: fake reply
parallel calls: [('call_1', 'fs.read', '{"path": "a.txt"}'), ('call_2', 'fs.read', '{"path": "b.txt"}')]
```

### 5.3 The wire adapter against a real local HTTP server

```bash
uv run python -c '
import asyncio
from postel_studio.runtime import ProviderCapabilities, ProviderError
from postel_studio.runtime.openai_chat import OpenAIChatConfig, OpenAIChatProvider
from tests.openai_stub import OpenAIChatStub, StubResponse, sse_chunks
from tests.provider_util import make_provider_request
CAPS = ProviderCapabilities(tools=True, parallel_tool_calls=True, reasoning=True)
def make_provider(base_url):
    return OpenAIChatProvider(OpenAIChatConfig(
        base_url=base_url, api_key="sk-demo-not-a-real-key", model_id="test-model",
        capabilities=CAPS, timeout_seconds=2.0,
    ))
async def main():
    with OpenAIChatStub(StubResponse(chunks=sse_chunks(
        {"choices": [{"delta": {"content": "Hello"}}]},
        {"choices": [{"delta": {}, "finish_reason": "stop"}],
         "usage": {"prompt_tokens": 5, "completion_tokens": 1}},
    ))) as stub:
        provider = make_provider(stub.base_url)
        chunks = [chunk async for chunk in provider.stream(make_provider_request())]
        print("wire path:", stub.requests[0].path)
        print("chunks:", [type(chunk).__name__ for chunk in chunks])
    with OpenAIChatStub(StubResponse(
        status=429, body=b'{"error": {"code": "rate_limit_exceeded"}}'
    )) as stub:
        try:
            [chunk async for chunk in make_provider(stub.base_url).stream(make_provider_request())]
        except ProviderError as error:
            print("error:", error.code, "| status:", error.status_code, "|", error.message)
asyncio.run(main())
'
```
```text
wire path: /v1/chat/completions
chunks: ['TextChunk', 'FinishChunk', 'UsageChunk']
error: provider_rate_limit | status: 429 | provider rate limit exceeded (rate_limit_exceeded)
```

### 5.4 Layer / docs gates

```bash
uv run python scripts/gate-layers.py
```
```text
✅ 层依赖门禁通过（46 个模块，46 条登记）
```
```bash
uv run python scripts/gate-docs.py
```
```text
✅ 文档门禁通过（md 文件 83 / 内联行号 94 / 模块符号行 578 / 模块符号跳过 86 / 符号行 15 / 行数表 37 / 链接 423 / 页面 id 1）
```

### 5.5 Full gate (`bash scripts/check.sh all`)

The branch is rebased onto `origin/main` (G01 and D02 landed after R02 started) and the whole gate
was re-run on the rebased tree, so these are the final numbers this PR ships. The first local run
hit a real-agent (`tests/test_permission_gate.py`, `@needs_agent`) 90s timeout under machine load;
that test passed in isolation (7.58s) and the clean re-run below is the one quoted:

```text
All checks passed!
189 files already formatted
Success: no issues found in 96 source files
Required test coverage of 60.0% reached. Total coverage: 89.89%
1096 passed in 191.13s (0:03:11)
✅ test

✅ docs

✅ layers

✅ codemap

✅ secrets

质量门禁全部通过
```

New runtime files are well covered: `providers.py` 100%, `registry.py` 100%, `fake.py` 100%,
`openai_chat.py` 93% (the uncovered lines are defensive parser branches).

### 5.7 Packaging smoke (`bash scripts/check.sh build`, not part of `all`)

```text
0.2.0
✅ build

质量门禁全部通过
```

### 5.6 Reverse checks

```bash
uv run pytest tests/test_reverse_checks.py --no-cov -o addopts="--strict-markers --strict-config" -q -k "R02"
uv run pytest tests/test_reverse_checks.py --no-cov -o addopts="--strict-markers --strict-config" -q -k "R02 or D02"
```
```text
.....                                                                    [100%]
5 passed, 107 deselected in 1.95s
........                                                                 [100%]
8 passed, 104 deselected in 2.49s
```
Each of the five injected defects (see §6) turns its named test red for the right reason; every
other entry in `INJECTIONS` is untouched — the 15 wave-1 injections are R01 #1–#4, G01 #1–#3,
D02 #1–#3 and R02 #1–#5.

## 6. Reverse checks (09 §2.1)

Five injected defects in `tests/test_reverse_checks.py` `INJECTIONS`; each must turn exactly the
named test red. Appended only — R01's `#1–#4`, G01's `#1–#3`, D02's `#1–#3` and every earlier entry
stay untouched.

| # | Injected defect | Must turn red |
|---|---|---|
| R02 #1 | `_normalise_status` maps 401/403 to `provider_invalid` instead of `provider_auth` | `test_http_status_maps_to_normalised_code` (401 case) |
| R02 #2 | `ModelDescriptor.capabilities` hardcodes `parallel_tool_calls=True` for every model | `test_capabilities_come_from_the_descriptor` |
| R02 #3 | `assemble_tool_calls` replaces argument fragments instead of appending them | `test_assembled_tool_call_arguments_span_chunks` |
| R02 #4 | `_http_error` puts the raw response body into the message | `test_provider_error_never_echoes_the_api_key` |
| R02 #5 | `FakeProvider` stops rejecting a thinking script when `reasoning=False` | `test_fake_provider_rejects_thinking_without_reasoning` |

## 7. Decisions, named gaps and open questions

- **Named gap: `anthropic_messages` and `openai_responses` adapters are not implemented.** Doc 16
  §4 lists three wire formats; R02 implements one. They normalise to the same `ProviderChunk` union
  and need no contract change, but they are a later slice / plan amendment. Do not read R02's
  registry or adapter list as "all providers supported".
- **Named gap: provider-side usage is only recorded when the wire sends it.** The adapter does not
  send `stream_options.include_usage` (some OpenAI-compatible servers reject unknown body fields);
  it parses usage whenever a chunk carries it. If a provider omits it, `turn.done.usage` will be
  absent (R03/R07 decide whether to make include_usage configurable).
- **Named gap: assistant tool-call history.** R01's `Message` cannot represent an assistant message
  that carries `tool_calls` (only `content` + `tool_call_id`). R02's adapter maps history
  faithfully for the shapes R01 can express; multi-turn tool-call history is R03's contract
  extension, not silently invented here.
- **Named gap: no retry/abort wiring.** Retries on `provider_rate_limit`/`provider_network` and
  abort of an in-flight provider call belong to R03/R07 (doc 16 §3). R02 only normalises errors so
  those layers can decide.
- **`provider` identity on the seam.** The adapter exposes `provider = "openai_chat"` as a class
  constant for diagnostics; `ModelRef.provider` remains the registry key. No new event variant or
  WS frame/error code is added by this slice, so `07-api-contract.md`, `01-overview.md` and
  `04-capabilities.md` are unchanged.
- **No cipher/vault work.** Doc 16 §4 says secrets are resolved through the local vault at call
  time. R02 keeps the seam secret-free and accepts the resolved key from the caller; the vault
  itself is a later storage/settings slice.

## 8. Not done / not verified

- Not done: the two other wire adapters (named gap above); turn loop, retries and abort (R03/R07);
  tool execution (R04); approvals (R05); transcript/session persistence (R06); scheduler (R08);
  conformance suite (R09).
- Not verified: no UI-facing surface exists in this slice, so no `tools/acceptance/*.mjs` run
  applies (09 §3.2 is n/a — `web/` untouched). No live third-party provider is called in CI; the
  wire adapter is proven against a real local HTTP server only.
- `conftest.py`, CI workflow and dependencies (`pyproject.toml` / `uv.lock`) are unchanged
  (09 §2.3): the adapter uses the standard library, so the "no new runtime dependency" rule holds.
