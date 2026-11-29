# R03 — Turn loop, streaming and model call

**Slice:** R03 (doc [15](../15-build-plan-70.md) §4, E1 — native runtime), lane A/runtime.
**Depends on:** R02 (provider seam: `ModelProvider`, `ProviderChunk`, fake provider and the
OpenAI-compatible adapter, merged in `db8247a`; design [16 §1–§4, §10](../16-runtime-design.md)).
**Branch:** `feat/r03-turn-loop`.
**Write scope:** `src/postel_studio/runtime/`, `tests/`, `docs/design/issues/R03-*`,
`docs/codemap/`, `scripts/gate-layers.py`.
**Not in scope:** the real tool registry / worktree tools (R04), approval rule matching and `ask`
parking (R05), transcript/session persistence (R06), retry / in-flight abort / usage accounting
(R07), scheduler (R08), conformance suite (R09), and any change to `storage/`, `remote/`, `web/`.

## 1. User-visible acceptance

R03 is the slice where the runtime stops being a stub script and becomes **an actual turn loop**:
one prompt goes in, the model answer streams back event by event, the model's tool calls are
assembled from provider fragments, executed through an injected executor, fed back as history, and
the run continues until it stops — with exactly one terminal event, and with provider failures
surfacing as normalised `run.error`s instead of dangling streams.

Nothing is clickable yet (the UI arrives with U02), so the observable proof is the event stream of
`postel_studio.runtime.LoopRuntime`:

> A `RunRequest` can be run against `LoopRuntime` with an injected `ModelProvider`: the loop emits
> `run.started`, one `turn.started` per model round, relays `text.delta` / `thinking.delta` as they
> arrive, closes each completed round with `text.done` / (`usage`) / `turn.done`, executes assembled
> tool calls through an injected `ToolExecutor` (one `tool.started` / `tool.done` pair per call, in
> index order), replays the assistant's `tool_calls` and every tool result into the next round's
> history, and ends with **exactly one** terminal event — `run.done` (`stop | max_turns |
> max_tokens | wall_clock`), `run.error` (a normalised `provider_*` code) or `run.cancelled`.
> Deterministic proof: the fake provider and a real in-test executor; wire proof: the R02
> OpenAI-Chat adapter against a real local `http.server`, two turns including a tool round trip.

| # | Acceptance criterion |
|---|---|
| R03-A1 | **One prompt streams end-to-end.** `LoopRuntime.run(request)` emits the documented order — `run.started` → `turn.started(0)` → relayed `text.delta` / `thinking.delta` → `text.done` → `usage` when the turn reported usage → `turn.done(0, …)` → one terminal — and the terminal is `run.done(reason="stop")` for a plain stop. Deltas are relayed as they arrive, not buffered. |
| R03-A2 | **Tool calls round-trip through the injected executor.** Tool-call fragments are assembled with R02's `assemble_tool_calls`; each assembled call gets approval (`ApprovalGate`) and then `ToolExecutor.execute(call)`; the loop emits `tool.started` + `tool.done` (state `ok | error | denied`) per call in provider `index` order and appends one assistant message carrying `tool_calls` plus one `tool` message per call to the history before the next turn. The second turn's `ProviderRequest.messages` demonstrably contains them. |
| R03-A3 | **Provider errors are normalised, never swallowed.** Any `ProviderError` — raised before the first chunk, mid-stream, or after a chunk/`usage` — terminates the iteration with exactly one `run.error` whose `code` is the error's own `provider_*` code and whose `message` is the provider's safe message. A mid-stream failure emits **no** `text.done` / `turn.done` after the failure point. A provider raising a non-`ProviderError` is normalised to `provider_invalid` with a static message (the stream still terminates). |
| R03-A4 | **Exactly one terminal event, always last.** Every path — normal stop, provider error, malformed/ambiguous stream, limit stop, abort — ends with exactly one terminal event and nothing after it. The loop never relays a second terminal. |
| R03-A5 | **Stop conditions per doc 16 §3.** No tool calls + finish `stop` → `run.done("stop")`; provider finish `length` → `run.done("max_tokens")`; `limits.max_turns` / `limits.max_tokens` / `limits.wall_clock_seconds` hit before a new turn → the matching `run.done` reason. Provider finish `error` → `run.error("provider_invalid")`; finish `tool_calls` with no assembled call → `run.error("provider_invalid")`. |
| R03-A6 | **`Message` carries assistant `tool_calls` history (named gap from R02, extended additively).** `contract.Message` gains `tool_calls: tuple[ToolCallRef, ...] = ()` and the frozen `ToolCallRef(id, name, arguments)`; every pre-R03 `Message` construction and R01 test keeps working unchanged, the event union is untouched, and the OpenAI adapter serialises the history on the wire (`assistant.tool_calls[] = {id, type: function, function: {name, arguments}}`). |
| R03-A7 | **Executor and approval seams are injected and fail closed.** `ToolExecutor` and `ApprovalGate` are `Protocol`s defined by this slice (R04/R05 supply the real implementations). A missing executor, a missing gate, a gate that raises, and an `ApprovalEffect` other than `always_allow` all result in **no execution**: the call is answered (`tool.done` state `error`/`denied`) and a tool message is fed back, so the model can recover; nothing is silently dropped. |
| R03-A8 | **The wire adapter really streams through the loop.** The R02 `OpenAIChatProvider` driven by `LoopRuntime` against a real local `http.server` yields the same event order, exactly one terminal event, and a two-turn tool round trip with the history visible in the second HTTP request body. |
| R03-A9 | **Purity stays honest.** `loop.py` imports no IO / network / upper layer, is registered in `scripts/gate-layers.py` with the pure runtime forbid list, and is classified as pure by `tests/test_runtime_purity.py`; `openai_chat.py` remains the only runtime file allowed to import the network stack. |

## 2. Key rulings (frozen by this slice)

**D1 — `LoopRuntime` is the real `AgentRuntime`; everything it needs is injected.**
`LoopRuntime(provider, *, executor=None, gate=None, clock=None)` implements R01's structural
`AgentRuntime`: `run(request)` is a sync method returning the event iterator, `abort(run_id)` is
cooperative. The provider, the tool executor, the approval gate and the clock are constructor
arguments — the loop never imports an adapter, a registry, a store or `asyncio`-visible IO. Default
clock is `time.monotonic` (injected in tests so the wall-clock boundary is deterministic).

**D2 — The per-turn event order is frozen.**

```text
run.started                                   once, first
turn.started(index)                           once per model round
text.delta / thinking.delta                   relayed in provider wire order, as they arrive
text.done(text)                               once per completed round (empty text included)
usage(prompt, completion, cached, cost)       only when the round reported usage; cumulative run total
turn.done(index, finish_reason, usage)        once per completed round; usage is the round's own
tool.started / tool.done (per call)           between the tool-call round and the next round
run.done | run.error | run.cancelled          exactly one, always last
```

`usage` is placed **after** `text.done` and **before** `turn.done` even when the provider sends the
usage chunk after the finish chunk (R02 D3 allows that) — the loop buffers the last `UsageChunk` of
a round and emits it at the round boundary, so the event order does not depend on where the provider
puts usage. `tool.updated` is not emitted by this slice (long-running progress is R04).

**D3 — `Message` is extended additively; the event union is untouched.**
R02's named gap: R01's `Message` could not express an assistant message that carries `tool_calls`,
so multi-turn tool history could not be replayed. R03 adds:

```python
@dataclass(frozen=True, slots=True, kw_only=True)
class ToolCallRef:
    id: str
    name: str
    arguments: str  # the JSON text exactly as the provider emitted it


@dataclass(frozen=True, slots=True, kw_only=True)
class Message:
    role: MessageRole
    content: str
    tool_call_id: str | None = None
    name: str | None = None
    tool_calls: tuple[ToolCallRef, ...] = ()  # NEW, default () = additive
```

`ToolCallRef.arguments` stays a **string** (the provider's wire form) rather than a parsed object:
history must replay byte-for-byte the arguments the model produced, and parsing is the loop's job
once (it does so for the executor). No event variant, no error code and no `Event` field changes.

**D4 — `ToolExecutor` is a one-method async seam; every tool failure is a result, never a crash.**
`ToolExecutor.execute(call: ToolCall) -> ToolResult` (async) receives the assembled call with its
`call_id`, `name`, raw `arguments`, parsed JSON object `input` and the matching `ToolDescriptor`
(`None` when the model called a tool that was not offered — the executor/registry is the authority).
`ToolResult(content, state="ok", result=None)` is what is fed back as the `tool` message and used
for `tool.done.result`. The loop's rules:

- no executor injected → every call is answered with an `error` result (never executed);
- executor raises → `error` result with a static message (the exception is not propagated: a tool
  failure is data for the model, and a dangling event stream would violate A4);
- arguments that are not a JSON object → `error` result without calling the executor;
- the fed-back `content` is truncated to `limits.max_tool_output_bytes` bytes (UTF-8 safe) with the
  marker `TRUNCATION_MARKER`; the event's `result` mapping is not truncated.

**D5 — `ApprovalGate` speaks R01's `ApprovalEffect`; R03 fails closed.**

```python
async def check(self, call: ToolCall, policy: ApprovalPolicy) -> ApprovalEffect: ...
```

`always_allow` executes; `deny` does not. `require_approval` **also does not execute in R03** —
parking + `ask` + resume need persistence and are R05/R06, and the security-correct default for "a
human has not answered yet" is *no execution*. For the same reason a missing gate and a gate that
raises both deny. A denied call emits **only** `tool.done(state="denied")` (there is no
`tool.started`: it never started) and answers its tool call with a denial message. R05 replaces the
`require_approval` branch with `ask` + park; the seam shape does not change.

**D6 — Finish-reason mapping is total.**
`stop` → `run.done("stop")` (when no tool calls remain). `length` → `run.done("max_tokens")` (the
provider truncated the answer; `RunDoneReason` has no `length`, and `max_tokens` is the truthful
member). `error` → `run.error("provider_invalid", static)` — the provider ended the stream in a way
the runtime may not treat as a normal stop. `cancelled` → `run.cancelled(reason="provider")`.
`tool_calls` with zero assembled calls → `run.error("provider_invalid", static)`: the provider lied,
and inventing a call would fabricate a tool result. A duplicate `FinishChunk`, content after the
finish chunk, a stream without `FinishChunk`, and an empty stream are all `provider_invalid`. If
calls **do** assemble, the tool path runs whatever the non-terminal finish reason (a call is a call);
`error`/`cancelled` finishes still win because they are terminal anomalies.

**D7 — Provider errors own their code; nothing else may invent one.**
The only error codes this slice emits are `ProviderError.code` values (doc 16 §4's closed
`provider_*` namespace) and `provider_invalid` for seam violations (non-`ProviderError` exception,
missing/duplicate finish, content after finish, `tool_calls` without calls). No new runtime error
code, no `07-api-contract` frame code (R03 has no WS frame), no new event variant. `run.error`
messages are the provider's safe message or a module-level static phrase; never a body or a secret.

**D8 — Limits are checked before each turn, with a fixed priority.**
At the top of every turn (including the first): wall clock (`now - started_at > wall_clock_seconds`)
→ `run.done("wall_clock")`; then reported tokens (`prompt + completion >= max_tokens`) →
`run.done("max_tokens")`; then `turn_index >= max_turns` → `run.done("max_turns")`. Because the
checks run *before* a turn, a run whose last turn ends with `stop` reports `stop`, and a limit only
fires when the loop would otherwise start another round (i.e. after a tool round). Tokens are
**provider-reported**: if a provider sends no `UsageChunk`, the token limit is inert for that run
(R07 owns real usage accounting / estimation). `max_turns = 0` therefore means "no turn at all".

**D9 — `usage` is the cumulative run total; `turn.done.usage` is the round's own.**
Doc 16 §2 calls `usage` "accounting for the run so far", so the `usage` event carries the running
sum over all rounds (same fields, `cost_estimate=None` until R07 computes cost), while
`turn.done.usage` carries exactly what the provider reported for that round (`None` if it reported
nothing). A trailing usage chunk after finish is kept (R02 D3); when several usage chunks arrive in
one round, the last one wins.

**D10 — A completed round always emits `text.done`, including empty text; an interrupted round
emits none.**
`text.done` is the round's text boundary: it is emitted for every round whose provider stream
completed, with `""` when the model produced no text (e.g. tool-call-only or finish-only rounds).
A stream that fails mid-way emits no `text.done` and no `turn.done`, so the transcript never
contains a half-closed round (doc 16 §3 interrupt semantics). Partial `text.delta`s that were
already relayed stay: consumers render until they see the terminal.

**D11 — Abort is cooperative and only at turn boundaries in this slice.**
`abort(run_id)` flags the run; the loop checks the flag before `run.started`, at the top of each
round and before executing assembled tool calls, then emits `run.cancelled(reason="aborted")`.
Cancelling an in-flight provider/tool call and retries are R07. Aborting an unknown or finished run
is a no-op; a second `run()` with an active `run_id` raises `RuntimeError` (same rule as the R01
stub).

**D12 — U34 (mid-turn steering) is ruled: the runtime contract does not grow a steering call.**
Doc 20 §2's default for U34 is "queue to next turn". `AgentRuntime` stays `run` + `abort`; steering
means the caller queues the user message and submits it as the next run/turn (doc 16 §11: "true
mid-turn steering is a follow-on"). R03 does not add a `steer()` method — silently growing the
frozen runtime contract would be a design amendment, not a turn-loop implementation detail.

## 3. Boundary matrix

Enumerated from the provider-chunk/event data model and doc 16 §3, not from the happy path.

| Surface | States that must be covered | Covered by |
|---|---|---|
| Provider error timing | before first chunk / after a text delta mid-stream / after a usage chunk but before finish / before finish but after `text.delta` | `test_provider_error_before_first_chunk_is_a_normalised_run_error` (all five codes), `test_provider_error_mid_stream_emits_no_text_done`, `test_provider_error_after_usage_keeps_no_turn_done` |
| Non-`ProviderError` | provider raising `RuntimeError` (seam violation) | `test_unexpected_provider_exception_is_normalised_to_provider_invalid` |
| Stream shape | empty stream (no chunk) / no finish chunk / duplicate finish / content after finish / tool-call finish with no call | `test_empty_stream_is_provider_invalid`, `test_stream_without_finish_is_provider_invalid`, `test_duplicate_finish_is_provider_invalid`, `test_content_after_finish_is_provider_invalid`, `test_tool_calls_without_calls_is_provider_invalid` |
| Finish reasons | `stop` / `length` / `error` / `cancelled` / `tool_calls` (+ calls) / unknown→`error` | `test_finish_length_ends_with_max_tokens`, `test_finish_error_is_provider_invalid`, `test_finish_cancelled_is_run_cancelled`, `test_two_turn_tool_round_trip...` |
| Text | text / thinking interleaved / finish without text / text then tool call | `test_streams_text_and_thinking_in_wire_order`, `test_finish_without_text_still_closes_the_round` |
| Usage | usage before finish / usage after finish / no usage / two usage chunks | `test_usage_after_finish_is_kept_and_cumulative`, `test_round_without_usage_has_no_usage_events_and_none_on_turn_done`, `test_last_usage_chunk_wins` |
| Tool call assembly | single split arguments / parallel interleaved indices / no arguments (`{}`) / invalid JSON arguments / non-object JSON / missing `id` or `name` | `test_two_turn_tool_round_trip...`, `test_parallel_calls_execute_in_index_order`, `test_tool_call_without_arguments_gets_an_empty_input`, `test_invalid_tool_arguments_become_an_error_result`, `test_incomplete_tool_call_is_provider_invalid` |
| Executor seam | real executor / missing executor / executor raises | `test_two_turn_tool_round_trip...`, `test_tool_call_without_an_executor_never_executes_and_is_fed_back`, `test_executor_exception_becomes_an_error_result` |
| Approval seam | allow / deny / require_approval / gate absent / gate raises | `test_denied_tool_never_executes`, `test_require_approval_fails_closed_until_r05`, `test_missing_gate_denies_every_call`, `test_gate_exception_fails_closed` |
| Tool output cap | within cap / over cap (UTF-8) | `test_tool_output_is_truncated_to_the_byte_limit` |
| Limits | max turns hit / max tokens hit / wall clock hit / limits not hit | `test_max_turns_stops_before_another_round`, `test_max_tokens_stops_before_another_round`, `test_wall_clock_stops_before_another_round` |
| Terminal invariant | done / error / cancelled / tool path / limit path — exactly one, last | `test_every_scenario_emits_exactly_one_terminal_event` (parametrised over the scenarios) |
| Abort | before first event / between rounds / while a tool runs / unknown id / duplicate active run id | `test_abort_before_the_first_event_is_cancelled`, `test_abort_between_rounds_is_cancelled`, `test_abort_during_tool_execution_stops_before_the_next_round`, `test_abort_of_unknown_run_is_a_noop`, `test_second_concurrent_run_with_the_same_id_is_rejected` |
| History extension | default `tool_calls=()` / assistant call replayed to the provider / adapter wire shape / tool message carries `tool_call_id` | `test_message_tool_calls_default_is_empty_and_frozen`, `test_two_turn_tool_round_trip...`, `test_assistant_tool_calls_are_mapped_to_the_wire` |
| Wire path | real `http.server`: one prompt end-to-end / two-turn tool round trip / HTTP error through the loop | `test_openai_adapter_streams_one_prompt_through_the_loop`, `test_openai_adapter_tool_round_trip_uses_second_request_history`, `test_openai_adapter_http_error_becomes_one_run_error` |
| Purity / layers | `loop.py` pure, registered, package import not loading the adapter | `test_runtime_purity.py::test_every_runtime_file_is_classified`, `::test_pure_modules_import_no_io`, `::test_gate_layer_registration_covers_every_runtime_file` |

## 4. Acceptance → test map

| Acceptance | Test |
|---|---|
| R03-A1 | `tests/test_runtime_loop.py::test_one_prompt_streams_end_to_end_with_the_fake_provider`, `::test_event_order_matches_the_frozen_per_turn_order`, `::test_streams_text_and_thinking_in_wire_order` |
| R03-A2 | `tests/test_runtime_loop.py::test_two_turn_tool_round_trip_through_the_injected_executor`, `::test_parallel_calls_execute_in_index_order`, `::test_tool_history_is_replayed_to_the_next_round` |
| R03-A3 | `tests/test_runtime_loop.py::test_provider_error_before_first_chunk_is_a_normalised_run_error`, `::test_provider_error_mid_stream_emits_no_text_done`, `::test_unexpected_provider_exception_is_normalised_to_provider_invalid` |
| R03-A4 | `tests/test_runtime_loop.py::test_every_scenario_emits_exactly_one_terminal_event` (+ every terminal test asserts `events[-1] is terminal`) |
| R03-A5 | `tests/test_runtime_loop.py::test_max_turns_stops_before_another_round`, `::test_max_tokens_stops_before_another_round`, `::test_wall_clock_stops_before_another_round`, `::test_finish_length_ends_with_max_tokens`, `::test_finish_error_is_provider_invalid` |
| R03-A6 | `tests/test_runtime_loop.py::test_message_tool_calls_default_is_empty_and_frozen`, `tests/test_runtime_openai_chat.py::test_assistant_tool_calls_are_mapped_to_the_wire` |
| R03-A7 | `tests/test_runtime_loop.py::test_denied_tool_never_executes`, `::test_require_approval_fails_closed_until_r05`, `::test_missing_gate_denies_every_call`, `::test_gate_exception_fails_closed`, `::test_tool_call_without_an_executor_never_executes_and_is_fed_back` |
| R03-A8 | `tests/test_runtime_loop_wire.py::test_openai_adapter_streams_one_prompt_through_the_loop`, `::test_openai_adapter_tool_round_trip_uses_second_request_history`, `::test_openai_adapter_http_error_becomes_one_run_error` |
| R03-A9 | `tests/test_runtime_purity.py::test_every_runtime_file_is_classified`, `::test_pure_modules_import_no_io`, `::test_gate_layer_registration_covers_every_runtime_file`; `uv run python scripts/gate-layers.py` |
| type-checked at build time | `mypy --strict`: `assert_type` on `ToolExecutor` / `ApprovalGate` structural assignments, `runtime: AgentRuntime = LoopRuntime(...)`, `assert_type` on `LoopRuntime.run` |
| reverse checks (09 §2.1) | `tests/test_reverse_checks.py` `R03 #1–#3` (§6) |

## 5. Executed evidence

The first commit of this branch is this spec (§1–§4, §6–§8). The evidence blocks below are filled
by the implementation/evidence commits that follow, with numbers pasted from the real commands
(09 §3.4), never from memory.

### 5.1 Loop tests (fake provider + in-test executor)

```bash
uv run pytest tests/test_runtime_loop.py --no-cov -o addopts="--strict-markers --strict-config" -q
```
```text
57 passed in 0.29s
```

Loop coverage (`--cov=postel_studio.runtime.loop`) is 100% statements and branches; the only
boundary not reachable from a single-threaded test is not present any more (abort during a running
tool is covered by `test_abort_during_tool_execution_stops_before_the_next_round`).

### 5.2 A live run through the loop (fake provider, tool round trip, provider error)

```bash
PYTHONPATH=. uv run python - <<'PY'
"""Executable evidence for the R03 spec §5 (run from the worktree)."""

from __future__ import annotations

import asyncio
from dataclasses import replace

from postel_studio.runtime import (
    ApprovalEffect,
    ApprovalPolicy,
    FakeProvider,
    FinishChunk,
    LoopRuntime,
    ModelRef,
    ProviderCapabilities,
    ToolCall,
    ToolCallRef,
    ToolResult,
    canonical_script,
    error_script,
    tool_call_script,
)
from postel_studio.runtime.fake import DEFAULT_CAPABILITIES, FakeStep
from postel_studio.runtime.openai_chat import OpenAIChatConfig, OpenAIChatProvider
from tests.openai_stub import OpenAIChatStub, StubResponse, sse_chunks
from tests.runtime_util import make_request


class Seq:
    def __init__(self, scripts: list[tuple[FakeStep, ...]]) -> None:
        self.scripts = scripts
        self.requests = []
        self.capabilities = DEFAULT_CAPABILITIES

    def stream(self, request):
        self.requests.append(request)
        return FakeProvider(script=self.scripts.pop(0)).stream(request)


class Exec:
    def __init__(self) -> None:
        self.calls: list[ToolCall] = []

    async def execute(self, call: ToolCall) -> ToolResult:
        self.calls.append(call)
        return ToolResult(content="file body", state="ok", result={"bytes": 9})


class Allow:
    async def check(self, call: ToolCall, policy: ApprovalPolicy) -> ApprovalEffect:
        return "always_allow"


async def collect(runtime, request):
    return [event async for event in runtime.run(request)]


async def main() -> None:
    request = make_request()

    # 1) one prompt through the fake provider
    events = await collect(LoopRuntime(FakeProvider(script=canonical_script())), request)
    print("fake provider:", [event.type for event in events])
    assert [event.type for event in events].count("run.done") == 1 and events[-1].type == "run.done"

    # 2) two-turn tool round trip through a real in-test executor
    provider = Seq([tool_call_script(), canonical_script()])
    executor = Exec()
    runtime = LoopRuntime(provider, executor=executor, gate=Allow())
    events = await collect(runtime, request)
    print("tool round trip:", [event.type for event in events])
    print("executor calls:", [(call.call_id, call.name, call.input) for call in executor.calls])
    print("turn 2 history:", provider.requests[1].messages[1:])
    assert [event.type for event in events].count("run.done") == 1

    # 3) provider error normalisation
    events = await collect(LoopRuntime(FakeProvider(script=error_script("provider_rate_limit"))), request)
    print("provider error:", [event.type for event in events], "code=", events[-1].code)

    # 4) real local http.server, two turns with a tool round trip
    caps = ProviderCapabilities(tools=True, parallel_tool_calls=True, reasoning=True)
    first = sse_chunks(
        {"choices": [{"delta": {"tool_calls": [{"index": 0, "id": "call_1", "type": "function",
            "function": {"name": "fs.read", "arguments": '{"path": "README.md"}'}}]}}]},
        {"choices": [{"delta": {}, "finish_reason": "tool_calls"}]},
    )
    second = sse_chunks(
        {"choices": [{"delta": {"content": "README.md exists."}}]},
        {"choices": [{"delta": {}, "finish_reason": "stop"}],
         "usage": {"prompt_tokens": 11, "completion_tokens": 3}},
    )
    wire_request = replace(request, model=ModelRef(provider="openai_chat", model_id="test-model"))
    with OpenAIChatStub((StubResponse(chunks=first), StubResponse(chunks=second))) as stub:
        wire = OpenAIChatProvider(OpenAIChatConfig(
            base_url=stub.base_url, api_key="sk-demo-not-a-real-key", model_id="test-model",
            capabilities=caps, timeout_seconds=5.0,
        ))
        executor = Exec()
        events = await collect(LoopRuntime(wire, executor=executor, gate=Allow()), wire_request)
        print("real http.server:", [event.type for event in events])
        print("http requests:", [captured.path for captured in stub.requests])
        body = stub.requests[1].json_body()
        print("second request tool_calls:", body["messages"][2]["tool_calls"])
        print("second request tool message:", body["messages"][3])
        assert [event.type for event in events].count("run.done") == 1 and events[-1].type == "run.done"


asyncio.run(main())
PY
```
```text
fake provider: ['run.started', 'turn.started', 'thinking.delta', 'text.delta', 'text.delta', 'text.done', 'usage', 'turn.done', 'run.done']
tool round trip: ['run.started', 'turn.started', 'text.done', 'turn.done', 'tool.started', 'tool.done', 'turn.started', 'thinking.delta', 'text.delta', 'text.delta', 'text.done', 'usage', 'turn.done', 'run.done']
executor calls: [('call_1', 'fs.read', {'path': 'README.md'})]
turn 2 history: (Message(role='assistant', content='', tool_call_id=None, name=None, tool_calls=(ToolCallRef(id='call_1', name='fs.read', arguments='{"path": "README.md"}'),)), Message(role='tool', content='file body', tool_call_id='call_1', name='fs.read', tool_calls=()))
provider error: ['run.started', 'turn.started', 'run.error'] code= provider_rate_limit
```

### 5.3 Wire proof (real local `http.server`, two turns incl. a tool round trip)

Same run, second half of the evidence script — R02's wire adapter inside the loop:

```text
real http.server: ['run.started', 'turn.started', 'text.done', 'turn.done', 'tool.started', 'tool.done', 'turn.started', 'text.delta', 'text.done', 'usage', 'turn.done', 'run.done']
http requests: ['/v1/chat/completions', '/v1/chat/completions']
second request tool_calls: [{'id': 'call_1', 'type': 'function', 'function': {'name': 'fs.read', 'arguments': '{"path": "README.md"}'}}]
second request tool message: {'role': 'tool', 'content': 'file body', 'tool_call_id': 'call_1', 'name': 'fs.read'}
```

```bash
uv run pytest tests/test_runtime_loop_wire.py --no-cov -o addopts="--strict-markers --strict-config" -q
```
```text
3 passed in 1.54s
```

### 5.4 Reverse checks

```bash
uv run pytest tests/test_reverse_checks.py --no-cov -o addopts="--strict-markers --strict-config" -q -k "R03"
uv run pytest tests/test_reverse_checks.py --no-cov -o addopts="--strict-markers --strict-config" -q
```
```text
3 passed, 120 deselected in 0.61s
123 passed in 42.88s
```
Each of the three injected defects (see §6) turns its named test red; every earlier entry in
`INJECTIONS` (R01 #1–#4, G01 #1–#3, D02 #1–#3, R02 #1–#5, G02 #1–#3) is untouched.

### 5.5 Full gate (`bash scripts/check.sh all`)

The branch started from `db8247a`; G02 and G06 merged meanwhile, so it was rebased onto the current
`origin/main` (`f5c6e6e`) and the whole gate re-run **on the rebased tree** — the numbers below are
the ones this PR ships.

```text
All checks passed!
221 files already formatted
Success: no issues found in 123 source files
Required test coverage of 60.0% reached. Total coverage: 89.73%
1418 passed, 1 skipped in 228.81s (0:03:48)
✅ test

✅ docs

✅ layers

✅ codemap

✅ secrets

质量门禁全部通过
```

New runtime file is fully covered: `loop.py` 100% (statements + branches); `contract.py` and
`openai_chat.py` stay at 100% / 93%.

### 5.6 Spec-first guard and packaging smoke (`build` is not part of `all`)

```bash
uv run python scripts/check-spec-first.py
```
```text
base: f5c6e6ee8260f6e2dfc07b45aead662e1f7c24ea  head: aa3b016...
first commit: fdf6427... docs(r03): spec for the turn loop, streaming relay and model call
spec files in first commit: ['docs/design/issues/R03-turn-loop.md']
✅ 09 §1.1 spec-first OK
```
```bash
bash scripts/check.sh build
```
```text
0.2.0
✅ build

质量门禁全部通过
```

## 6. Reverse checks (09 §2.1)

Three injected defects in `tests/test_reverse_checks.py` `INJECTIONS`; each must turn exactly the
named test red. All earlier entries stay untouched (append-only).

| # | Injected defect | Must turn red |
|---|---|---|
| R03 #1 | the stop path yields `run.done` but no longer stops, so a second terminal is emitted | `test_every_scenario_emits_exactly_one_terminal_event` |
| R03 #2 | the provider-error branch yields `run.done` instead of `run.error` (the normalised code is swallowed) | `test_provider_error_before_first_chunk_is_a_normalised_run_error` |
| R03 #3 | the assistant history message drops `tool_calls`, so the next round cannot see the call | `test_tool_history_is_replayed_to_the_next_round` |

## 7. Decisions, named gaps and open questions

- **U34 (doc 20 §2) ruled** by D12: no steering call in the runtime contract; the caller queues the
  user message for the next turn (doc 16 §11's M1 default). Closing the row in
  [`20-design-freeze.md`](../20-design-freeze.md) is a one-line docs edit outside this slice's write
  scope — flagged for the lead.
- **Named gap: `ask` parking and rule matching are R05.** R03 defines the `ApprovalGate` seam and
  fails closed on `require_approval`; it emits no `ask` event. R05 supplies the real gate (rules by
  tool/category/path/command) and the park/resume flow; the loop branch that now denies becomes the
  `ask` branch then.
- **Named gap: `tool.updated` streaming is R04.** The executor returns one `ToolResult`; there is no
  progress channel yet. Long-running tools and their `tool.updated` frames arrive with the registry.
- **Named gap: tool execution is sequential.** Parallel tool calls are executed one by one in
  provider `index` order (deterministic event order, one executor call at a time); concurrent
  execution is a later decision, and `ProviderCapabilities.parallel_tool_calls` only describes what
  the *model* may emit today.
- **Named gap: tokens are provider-reported.** No estimation / counting when a provider omits usage;
  R07 owns usage accounting and cost, so `usage.cost_estimate` is always `None` here.
- **Named gap: retries and in-flight cancellation are R07.** R03 normalises errors and aborts at
  round boundaries; doc 16 §3's jittered retries and cancellation of an in-flight provider/tool call
  are R07.
- **Inherited named gap: `anthropic_messages` / `openai_responses` adapters** (R02 §7) are still not
  implemented; they produce the same `ProviderChunk` union and plug into this loop unchanged.
- **No new HTTP route, WS frame or error code**, so `07-api-contract.md`, `01-overview.md` and
  `04-capabilities.md` are unchanged; the runtime still has no caller outside tests.

## 8. Not done / not verified

- Not done: the real tool registry / worktree tools (R04); approval rule matching, `ask` and resume
  (R05); transcript/session persistence and compaction (R06); retries, interrupt of an in-flight
  call, usage accounting (R07); scheduler (R08); conformance suite (R09); `anthropic_messages` /
  `openai_responses` adapters (R02 named gap); mid-turn steering (U34, D12).
- Not verified: no UI-facing surface exists in this slice, so no `tools/acceptance/*.mjs` run applies
  (09 §3.2 is n/a — `web/` untouched). No live third-party provider is called; the wire proof is a
  real local HTTP server only.
- `conftest.py`, CI workflow and dependencies (`pyproject.toml` / `uv.lock`) are unchanged
  (09 §2.3): the loop uses the standard library only.
