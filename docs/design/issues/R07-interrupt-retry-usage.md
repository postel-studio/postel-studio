# R07 — Interrupt/cancel, retry policy, usage accounting

**Slice:** R07 (doc [15](../15-build-plan-70.md) §4, E1 — native runtime), lane A/runtime.
**Depends on:** R03 (`LoopRuntime`'s cooperative abort, provider seam and normalised errors, merged in
`7ebdf6d`'s history), R04 (`ToolRegistry` — `ToolDescriptor.idempotent` is the only retryable tool
contract) and R05 (the `ask` park seam and its `cancel_run`/`close_run` lifecycle); design
[16 §3, §6, §10](../16-runtime-design.md) is authoritative.
**Branch:** `feat/r07-interrupt-retry`.
**Write scope:** `src/postel_studio/runtime/`, `tests/`, `docs/design/issues/R07-*`,
`docs/codemap/`, `scripts/gate-layers.py`.
**Not in scope:** scheduler and run-status persistence (R08), sessions/transcripts store + restart
(R06), conformance suite (R09), UI (U lane), provider adapters other than the existing
`openai_chat` (R02), and any change to `storage/`, `remote/`, `web/`.

## 1. User-visible acceptance

R03 normalised provider failures and R05 parked the run on `ask`; R07 is the slice where a run can
actually be **stopped mid-flight**, where transient provider failures are **retried safely**, and
where every model round's token spend is **accounted for exactly once**. Nothing is clickable yet
(the UI arrives with U02/U-lane), so the observable proof is the event stream of
`postel_studio.runtime.LoopRuntime`:

> `abort(run_id)` on a live run cancels the in-flight model call, the in-flight tool call, the retry
> backoff or the parked approval wait, and ends the run **within the same turn** with exactly one
> `run.cancelled` — no second model round, no half-closed `text.done`/`turn.done`, no `tool.done`
> for the interrupted call and no partially executed batch fed back as transcript. A transient
> provider failure (`provider_rate_limit` / `provider_network` / timeout) is retried with jittered
> exponential backoff (at most 3 attempts) while it is still safe — never after a tool call has
> executed and never after consumer-visible text was relayed; exhaustion surfaces the normalised
> `run.error`. An idempotent tool whose executor raises may be retried once; a non-idempotent tool is
> never retried. Every completed model round adds its prompt/completion/cached tokens and a
> cost estimate (from an injected `ModelCost`) exactly once to `usage`, `turn.done.usage` carries
> that round's own accounting, and an error/interrupt terminal reports the usage accrued so far.

| # | Acceptance criterion |
|---|---|
| R07-A1 | **Abort stops within one turn.** `abort(run_id)` sets a run cancellation token; every in-flight await (a provider chunk, a tool execution, a retry backoff sleep) races that token and is cancelled when it fires. The run then ends with exactly one `run.cancelled(reason="aborted")` as the last event: no `text.done`/`turn.done` for the interrupted round, no second model round, and a cancelled tool call produces no `tool.done` and no tool message in the history (no partial tool result). Abort before the first token, mid-stream, during a tool and while parked all behave this way. |
| R07-A2 | **A parked ask never outlives its run.** Aborting a run parked in `ask` wakes the park (`ApprovalAbortedError`) and ends with one `run.cancelled("aborted")`; the park holds no pending ask afterwards and a late `decide` is an explicit `UnknownApprovalError` (R05 `close_run` discipline, asserted end to end). The tool never executes and no tool result is fed back. |
| R07-A3 | **Retry policy is bounded, jittered and injected.** `provider_rate_limit`, `provider_network` and a raw `TimeoutError` (normalised to `provider_network`) are retried with jittered exponential backoff: at most 3 attempts (the first call + up to 2 retries), delay `min(max_delay, base * 2**(attempt-1))` plus non-negative jitter, capped at `max_delay`. `provider_auth` / `provider_context` / `provider_invalid` are never retried. Retry decisions are testable with an injected `sleep` recorder and `rand` — the suite never actually sleeps. Exhaustion surfaces the normalised provider error (`run.error` with its own `code` and safe message). |
| R07-A4 | **Retry safety.** A provider round is retried only while (a) the failed attempt relayed no `text.delta`/`thinking.delta` (a retried stream must not duplicate consumer-visible content), (b) no tool call has executed in the run (doc 16 §3: retries only "before any tool call executes in that turn" — implemented as the conservative per-run reading, see D3), and (c) the attempt budget is not exhausted. Tool calls are **never** retried automatically unless the `ToolDescriptor` declares `idempotent` **and** the executor raised (a seam/infrastructure failure); a returned `state="error"` result is deterministic data and is fed back once. A tool retry is bounded (`tool_max_attempts=2`) and uses the same injected backoff. |
| R07-A5 | **Usage accounting is exact and survives errors/interrupts.** Each completed model round contributes its `Usage` (prompt/completion/cached tokens + `cost_estimate` computed from an injected `ModelCost`) to the run totals **once**; `turn.done.usage` is that round's own accounting and the cumulative `usage` event is the run total (doc 16 §2, R03 D9). Before any `run.error`/`run.cancelled` terminal that has accrued usage, a final cumulative `usage` snapshot is emitted. A failed/retried attempt's usage is not committed, so a retry can never double count (the retry supersedes the round). With no `ModelCost` injected `cost_estimate` stays `None` (R03 behaviour preserved). |
| R07-A6 | **The frozen invariants hold.** Only `_turn_loop` yields a terminal event and every terminal branch returns immediately (exactly one terminal, always last — including on every new retry/interrupt path). Approvals stay fail-closed (missing/raising gate, `require_approval` without a park). No new event type, no new `07 §1.3` error code, no new `run.cancelled` reason, no WS frame. `loop.py` stays pure (no IO/network) and `runtime/retry.py` is registered in `scripts/gate-layers.py` and `tests/test_runtime_purity.py`. |
| R07-A7 | **Proof through the real loop.** Tests drive the real `LoopRuntime` with the real R02 fake/scripted provider, real R04 `ToolRegistry` inside a real temporary worktree, and real R05 gate/park where parking is involved. A real long-running `exec.run` child process is interrupted by `abort` and the run ends within one turn. |
| R07-A8 | **Reverse injections + codemap.** `tests/test_reverse_checks.py` gains two append-only injections — R07 #1 "abort ends within a turn" and R07 #2 "no retry after a tool call" — each turning its named test red. The runtime codemap page documents cancel/retry/usage semantics, the new module and its symbols/line numbers. |

## 2. Key rulings (frozen by this slice)

**D1 — Interrupt is cancellation of the in-flight call, not only a flag.**
R03 D11 aborted at turn boundaries only and named in-flight cancellation as R07's. `abort(run_id)`
now sets `_Cancellation.requested` **and** an `asyncio.Event`; a helper races every cancellable await
against that event:

```text
work = ensure_future(call)            # anext(provider stream) / executor.execute / sleep(delay)
wake = ensure_future(event.wait())
await wait([work, wake], FIRST_COMPLETED)
  event fired (or already fired)     -> cancel work, await it (so its `finally` runs), raise _Aborted
  work finished                      -> cancel wake, return work's result (or re-raise its error)
```

The race is wrapped around: one provider chunk at a time (`_stream_turn`), one tool execution
(`_execute`), one retry backoff sleep, and one approval wait (the park already does its own wake in
R05, kept unchanged). `_Aborted` is an internal exception; `_turn_loop` maps it to the single
`run.cancelled(reason="aborted")` terminal. The existing cooperative boundary checks (before
`run.started`, at the top of every round, before executing assembled calls) stay: they make an abort
issued while the consumer is between events deterministic, and they are what R03's boundary tests
pin.

**D2 — Cancellation of a cancelled stream is clean.** Cancelling the task that awaits
`anext(provider_iterator)` throws `CancelledError` into the provider's async generator, so its
`finally` runs and its connection/response is closed; the loop never leaves a dangling provider
task. On the tool side the executor's coroutine is cancelled at its await; a real `ToolRegistry`
call that is already blocked in its worker thread cannot be killed from the event loop (R04's
process shell owns the child) — the run still ends immediately, but the worker keeps running to its
own timeout. That is a **named gap** (§7), not a silent claim: the event stream records
`tool.started` and the terminal, so the call is still auditable at the event level.

**D3 — The retry boundary is "no tool has executed in the run" and "nothing was relayed".**
Doc 16 §3 freezes: "provider 429/5xx/timeout retried with jittered backoff (max 3, only before any
tool call executes in that turn)". This slice reads "that turn" as the run's model-call sequence and
implements the conservative form: once **any** tool call has executed in the run, provider failures
are surfaced without retry. Two reasons: re-driving a model round after side effects are on disk is
not idempotent by contract, and the boundary matrix + reverse check R07 #2 exist precisely because
the retry must not happen after a tool call. Independently, a failed attempt that already relayed
consumer-visible text/thinking must not be retried — a second attempt would duplicate the stream.
Both guards are separate flags and both are tested. (If the design owner intends per-round semantics
instead, only `_should_retry_provider`'s tool guard moves; recorded as an open question in §7.)

**D4 — Retry entries are normalised provider errors; timeouts are provider_network.**
The retryable set is exactly `{"provider_rate_limit", "provider_network"}` (doc 16 §4: 429 and
5xx/timeout normalise there; `openai_chat` already maps 429→`provider_rate_limit`,
5xx/timeout→`provider_network`). A provider that raises a raw `TimeoutError` (a seam timeout, not a
`ProviderError`) is normalised to `ProviderError("provider_network", PROVIDER_TIMEOUT_MESSAGE)` and
retried; if exhausted it surfaces as `run.error(code="provider_network")` — "exhaustion surfaces the
normalised provider error". `provider_auth`/`provider_context`/`provider_invalid` and every
non-`ProviderError` exception keep R03 D7's mapping (no retry).

**D5 — Backoff is a pure, frozen policy; sleep and randomness are injected.**
`runtime/retry.py` (new, pure — stdlib `random` only) holds:

```python
@dataclass(frozen=True, slots=True)
class RetryPolicy:
    provider_max_attempts: int = 3  # first call + up to 2 retries
    tool_max_attempts: int = 2  # only for idempotent descriptors whose executor raised
    base_delay: float = 0.5
    max_delay: float = 8.0
    jitter: float = 0.25
```

Validation is fail-fast at construction (no impossible policy reaches the loop). The delay after a
failed attempt `n` (1-based) is G04's formula, which can never fire earlier than the exponential
floor:

```text
wait  = min(max_delay, base_delay * 2 ** (n - 1))
delay = min(max_delay, wait + wait * jitter * rand())     # rand() >= 0
```

`LoopRuntime(..., retry=RetryPolicy(...), sleep=recorder, rand=constant)`; the default `sleep` is a
wrapper around `asyncio.sleep`, so production behaviour is unchanged while tests assert the exact
delay list with no wall-clock waiting. `rand` default is `random.random`.

**D6 — Usage is per completed model round; retries supersede the round.**
The run accumulates `prompt_tokens`, `completion_tokens`, `cached_tokens` and `cost_estimate` from
**completed** rounds only. `_stream_turn` buffers a round's usage in `_TurnAccumulator` (R03 D9: last
`UsageChunk` wins, trailing usage kept) and the committed totals are updated once, at the round
boundary. A retried attempt's accumulator is thrown away: the round did not complete, and the retry
re-accounts the same round; counting both would double count the logical round (and providers
generally do not report usable usage for failed requests). `turn.done.usage` is the round's own
`Usage` (now including its `cost_estimate`); the `usage` event is the cumulative run total. Reverse
check and tests pin the "retried attempt usage is not double counted" guard.

**D7 — Accrued usage is reported before error/interrupt terminals.**
A run that fails or is aborted must not lose its accounting: if any usage has accrued, a final
cumulative `usage` event is emitted immediately before `run.error` / `run.cancelled`. It is a
snapshot (the same numbers may already have been reported after the last completed round), which is
idempotent for consumers and keeps the invariant "an accounting event is the last thing a consumer
sees before a terminal, when usage exists". Normal `run.done` terminals add nothing (every completed
round already reported its cumulative snapshot at its boundary).

**D8 — Cost is injected, never looked up.**
`LoopRuntime(..., cost=ModelCost(...))`; `registry.ModelCost` (USD per million tokens) is already
the config-declared shape. The composition root resolves the model's `ModelCost` and injects it; the
loop stays pure and never imports the registry or reads config. Cost per round:

```text
billable_input = prompt_tokens - cached_tokens
round_cost = (billable_input * input_per_million
              + cached_tokens * (cached_input_per_million or input_per_million)
              + completion_tokens * output_per_million) / 1_000_000
```

No `ModelCost` → `cost_estimate=None` everywhere (R03 behaviour, no invented price).

**D9 — Tool retries are opt-in by descriptor and bounded.**
`ToolDescriptor.idempotent` (R04) is the only tool-retry contract. The loop retries a tool call at
most `tool_max_attempts - 1` extra times, and only when the executor **raised** (a seam/plumbing
failure the loop currently turns into `FAILED_MESSAGE`). A returned `ToolResult(state="error")` is
the tool reporting a deterministic failure and is fed back once (retrying it would duplicate a
possibly-side-effecting call for no information gain). Denied calls, calls with unparsable
arguments, unknown/unoffered tools and a missing executor are never retried. Tool retries emit no
new event (the event union is closed); they are observable through executor call counts, the audit
sink and the injected `sleep`.

**D10 — Terminal discipline and the frozen vocabulary are untouched.**
Every terminal is still yielded only by `_turn_loop`, and every branch returns immediately. No new
event variant, no new `provider_*` code, no new `07 §1.3` frame code, no new `run.cancelled` reason
(R05's `aborted` / `approval_timeout` / `provider` are reused). Retries are invisible to the event
stream by design ("retry is idempotent" — a consumer cannot observe an attempt that produced no
event).

**D11 — The event stream is the interrupted call's audit trail.**
A cancelled in-flight tool emits `tool.started` and then the terminal — never `tool.done` (it did not
reach a terminal state of its own) and never a fed-back tool message. R04's `audit_log` record is
written by `ToolRegistry._finish`, which a cancelled execution never reaches; the runtime's own
event stream (persisted as `events` rows by R06) is therefore the authoritative audit of "this call
started and was interrupted". Recorded as a named gap for R08/R09 to decide whether a separate
`tool.updated(state="running")`-style interruption record is needed.

## 3. Boundary matrix

Enumerated from the cancellation/retry/usage data model and doc 16 §3, not from the happy path.

| Surface | States that must be covered | Covered by |
|---|---|---|
| Abort timing | between `run()` and first event / before first provider token / after first `text.delta` mid-stream / between rounds / during tool execution / during retry backoff / during approval park | `test_abort_before_the_first_event_is_cancelled` (R03), `test_abort_before_the_first_token_cancels_the_in_flight_provider_call`, `test_abort_mid_stream_stops_before_the_round_closes`, `test_abort_between_rounds_is_cancelled` (R03), `test_abort_during_tool_execution_cancels_the_tool_call`, `test_abort_during_the_retry_backoff_ends_the_run`, `test_abort_while_parked_closes_the_ask` |
| Abort outcome | exactly one `run.cancelled`, last / no second provider round / no `text.done`+`turn.done` for the interrupted round / no `tool.done`+tool message for the interrupted call / provider generator closed / parked ask closed after run | `test_interrupt_ends_within_one_turn_with_one_terminal`, `test_abort_mid_stream_stops_before_the_round_closes`, `test_abort_during_tool_execution_cancels_the_tool_call`, `test_abort_cancels_the_provider_generator`, `test_abort_while_parked_closes_the_ask` |
| Abort on unknown/finished run | unknown id / already finished id / second run with an active id | `test_abort_of_unknown_run_is_a_noop` (R03), `test_second_concurrent_run_with_the_same_id_is_rejected` (R03) |
| Provider error retryability | `provider_rate_limit` / `provider_network` / raw `TimeoutError` / `provider_auth` / `provider_context` / `provider_invalid` / non-`ProviderError` | `test_provider_rate_limit_is_retried_then_succeeds`, `test_provider_network_error_is_retried_then_succeeds`, `test_timeout_is_normalised_and_retried_then_succeeds`, `test_non_retryable_provider_errors_are_not_retried`, `test_unexpected_provider_exception_is_not_retried` |
| Retry budget | success on attempt 1 / success after 1 retry / exhausted at the attempt cap | `test_provider_rate_limit_is_retried_then_succeeds`, `test_retry_exhaustion_surfaces_the_normalised_provider_error` |
| Retry safety | after a tool call executed (must not) / after consumer-visible delta (must not) / after only buffered chunks+usage (may, and failed-attempt usage not counted) | `test_retry_is_disabled_after_a_tool_call_executed`, `test_mid_stream_failure_is_not_retried`, `test_retried_attempt_usage_is_not_double_counted` |
| Backoff arithmetic | exponential growth / jitter non-negative / cap at `max_delay` / invalid policy rejected / exact list recorded via injected sleep | `test_retry_delays_use_jittered_exponential_backoff`, `test_retry_policy_rejects_impossible_values`, `test_retry_policy_retryable_codes_are_the_provider_transient_set` |
| Tool retry | idempotent descriptor + executor raises / non-idempotent descriptor + executor raises / idempotent exhausted / executor returns an `error` result / unknown tool / denied call / missing executor | `test_idempotent_tool_is_retried_when_the_executor_raises`, `test_non_idempotent_tool_is_not_retried`, `test_tool_retry_exhaustion_becomes_one_error_result`, `test_a_returned_error_result_is_not_retried`, `test_unknown_tool_call_is_not_retried`, `test_denied_tool_call_is_not_retried` |
| Usage | provider usage present / absent / cached tokens / several usage chunks in a round / cumulative across rounds / cost configured / cost absent / cost exhaustion on error / usage on interrupt / retried-attempt usage | `test_usage_is_cumulative_and_turn_done_carries_the_round`, `test_provider_without_usage_keeps_zero_accounting`, `test_cached_tokens_use_the_cached_price`, `test_last_usage_chunk_wins` (R03), `test_cost_estimate_is_computed_from_the_injected_model_cost`, `test_no_cost_configured_means_no_cost_estimate`, `test_error_terminal_reports_accrued_usage`, `test_interrupt_terminal_reports_accrued_usage`, `test_retried_attempt_usage_is_not_double_counted` |
| Terminal invariant | done / error / cancelled / tool path / limit path / retry path / interrupt path — exactly one, last | `test_every_scenario_emits_exactly_one_terminal_event` (R03), `test_interrupt_ends_within_one_turn_with_one_terminal`, every new terminal test asserts `events[-1] is terminal` |
| Real components | real temp worktree + real `ToolRegistry` + real long-running `exec.run` process interrupted / real `InMemoryApprovalPark` abort | `test_abort_during_a_real_exec_run_process`, `test_abort_while_parked_closes_the_ask` |
| Purity / layers | new `runtime/retry.py` pure + registered / loop still pure / package import surface | `tests/test_runtime_purity.py::test_every_runtime_file_is_classified`, `::test_pure_modules_import_no_io`, `::test_gate_layer_registration_covers_every_runtime_file` |

## 4. Acceptance → test map

| Acceptance | Test |
|---|---|
| R07-A1 | `tests/test_runtime_interrupt.py::test_abort_before_the_first_token_cancels_the_in_flight_provider_call`, `::test_abort_mid_stream_stops_before_the_round_closes`, `::test_abort_during_tool_execution_cancels_the_tool_call`, `::test_interrupt_ends_within_one_turn_with_one_terminal`, `::test_abort_cancels_the_provider_generator`; updated `tests/test_runtime_loop.py::test_abort_during_tool_execution_cancels_the_tool_call` |
| R07-A2 | `tests/test_runtime_interrupt.py::test_abort_while_parked_closes_the_ask`; R05 `tests/test_runtime_approvals_loop.py::test_abort_while_parked_ends_with_one_cancelled_event` stays green |
| R07-A3 | `tests/test_runtime_retry.py::test_provider_rate_limit_is_retried_then_succeeds`, `::test_provider_network_error_is_retried_then_succeeds`, `::test_timeout_is_normalised_and_retried_then_succeeds`, `::test_retry_exhaustion_surfaces_the_normalised_provider_error`, `::test_non_retryable_provider_errors_are_not_retried`, `::test_unexpected_provider_exception_is_not_retried`, `::test_retry_delays_use_jittered_exponential_backoff`, `::test_retry_policy_rejects_impossible_values`, `::test_retry_policy_retryable_codes_are_the_provider_transient_set` |
| R07-A4 | `tests/test_runtime_retry.py::test_retry_is_disabled_after_a_tool_call_executed`, `::test_mid_stream_failure_is_not_retried`, `::test_idempotent_tool_is_retried_when_the_executor_raises`, `::test_non_idempotent_tool_is_not_retried`, `::test_tool_retry_exhaustion_becomes_one_error_result`, `::test_a_returned_error_result_is_not_retried`, `::test_unknown_tool_call_is_not_retried`, `::test_denied_tool_call_is_not_retried` |
| R07-A5 | `tests/test_runtime_usage.py::test_usage_is_cumulative_and_turn_done_carries_the_round`, `::test_cost_estimate_is_computed_from_the_injected_model_cost`, `::test_cached_tokens_use_the_cached_price`, `::test_no_cost_configured_means_no_cost_estimate`, `::test_error_terminal_reports_accrued_usage`, `::test_interrupt_terminal_reports_accrued_usage`, `::test_retried_attempt_usage_is_not_double_counted`, `::test_provider_without_usage_keeps_zero_accounting` |
| R07-A6 | R03's `test_every_scenario_emits_exactly_one_terminal_event` (all scenarios), R05's fail-closed suites, `tests/test_runtime_purity.py`, `tests/test_gate_layers.py`; every new terminal test asserts exactly one terminal |
| R07-A7 | `tests/test_runtime_interrupt.py::test_abort_during_a_real_exec_run_process` (real worktree + real `ToolRegistry` + real child process); `tests/test_runtime_retry.py` uses the real `ScriptedProvider`/`FakeProvider`; R05's real-gate/park loop tests stay green |
| R07-A8 | `tests/test_reverse_checks.py` `R07 #1–#2` (§6); `docs/codemap/03-modules/runtime.md` |
| type-checked at build time | `mypy --strict`: `RetryPolicy` validation, injected `sleep`/`rand`/`cost` constructor types, `_Cancelled` branch narrowing; `LoopRuntime` still assignable to `AgentRuntime` |
| reverse checks (09 §2.1) | `tests/test_reverse_checks.py` `R07 #1–#2` (§6) |

## 5. Executed evidence

The first commit of this branch is this spec (§1–§4, §6–§8). The evidence blocks below are filled by
the implementation/evidence commits that follow, with numbers pasted from the real commands (09
§3.4), never from memory.

### 5.1 Retry policy and retry-path tests

```bash
uv run pytest tests/test_runtime_retry.py --no-cov -o addopts="--strict-markers --strict-config" -q
```
```text
27 passed in 0.05s
```

Covers: 429 / network / raw-timeout retry→success, exhaustion surfacing the normalised provider
error, the non-retryable codes (auth / context / invalid) and a seam-violating provider surfaced
immediately, a mid-stream failure and a post-tool failure **never** retried, retried-attempt usage
not double counted, the exact jittered-exponential delay list via the injected sleep recorder,
policy construction validation, and the idempotent / non-idempotent / exhausted / returned-error /
unknown / denied tool-retry matrix.

### 5.2 Usage accounting tests

```bash
uv run pytest tests/test_runtime_usage.py --no-cov -o addopts="--strict-markers --strict-config" -q
```
```text
14 passed in 0.04s
```

Covers: cumulative `usage` vs the round's `turn.done.usage`, cost arithmetic from the injected
`ModelCost` (input / output / cached price, cached fallback to the input price, no cost → `None`),
cross-round accumulation without double counting, and the accrued-usage snapshot on the three
error exits (finish `error`, `tool_calls` with no call, seam violation) plus the interrupt exit.

### 5.3 Interrupt tests (in-flight provider/tool/park/backoff)

```bash
uv run pytest tests/test_runtime_interrupt.py --no-cov -o addopts="--strict-markers --strict-config" -q
```
```text
10 passed in 0.06s
```

Covers: abort before the first token, mid-stream, during a tool, during the retry backoff, while
parked, after `tool.done` (next round) and between two parallel calls; the provider async generator
is closed; a parked ask is closed and no longer answerable; a real `exec.run` child process is
interrupted and the run ends immediately.

Combined coverage of the two touched/new loop modules (all loop-driving suites):

```bash
uv run pytest tests/test_runtime_retry.py tests/test_runtime_usage.py tests/test_runtime_interrupt.py \
  tests/test_runtime_loop.py tests/test_runtime_approvals_loop.py tests/test_runtime_tools_loop.py \
  tests/test_runtime_loop_wire.py --cov=postel_studio.runtime.loop --cov=postel_studio.runtime.retry \
  --cov-report=term-missing -q
```
```text
Name                                 Stmts   Miss Branch BrPart  Cover   Missing
--------------------------------------------------------------------------------
src/postel_studio/runtime/loop.py      439     11    142      4    97%   439, 720-724, 870->exit, 892->897, 895-896, 916, 919-920
src/postel_studio/runtime/retry.py      44      0     16      0   100%
--------------------------------------------------------------------------------
TOTAL                                 483     11    158      4    98%
Required test coverage of 60.0% reached. Total coverage: 97.66%
```

The remaining `loop.py` misses are defensive branches carried over from R03/R05 — an outer task
cancellation wrapper, the R05 gate-raises-while-describing/confirming paths, and the
`assemble_tool_calls`-failure usage snapshot — not R07's interrupt/retry paths.

### 5.4 A live abort/retry/usage trace (script, not a test)

```bash
PYTHONPATH=".:src" uv run python /tmp/r07_trace.py
```
```text
in-flight provider abort: ['run.started', 'turn.started', 'run.cancelled'] | requests=1 closed=True elapsed=0.1ms
mid-stream abort:          ['run.started', 'turn.started', 'text.delta', 'run.cancelled'] | closed=True
tool abort:                ['run.started', 'turn.started', 'text.done', 'turn.done', 'tool.started', 'run.cancelled'] | calls=1 cancelled=True requests=1
parked abort:              ['run.started', 'turn.started', 'text.done', 'turn.done', 'ask', 'run.cancelled'] | pending=() file=False late_decision=UnknownApprovalError
real exec.run abort:       ['run.started', 'turn.started', 'text.done', 'turn.done', 'tool.started', 'run.cancelled'] | loop_elapsed_after_abort=0.0ms
retry -> success:          ['run.started', 'turn.started', 'thinking.delta', 'text.delta', 'text.delta', 'text.done', 'usage', 'turn.done', 'run.done'] | attempts=2 delays=[0.5] terminal=run.done:stop
retry exhausted:           ['run.started', 'turn.started', 'run.error'] | attempts=3 delays=[0.5, 1.0] code=provider_network
retry after tool (never):  ['run.started', 'turn.started', 'text.done', 'turn.done', 'tool.started', 'tool.done', 'turn.started', 'run.error'] | attempts=2 delays=[] code=provider_rate_limit
usage:                     events=[(1000, 100, 0.0045), (1500, 150, 0.00675)] terminal=run.done
usage on error terminal:   usage=[(100, 10, 0.00045), (100, 10, 0.00045)] tail=['turn.started', 'usage', 'run.error'] code=provider_rate_limit
```

The trace drives the shipped `LoopRuntime`: the in-flight abort returns in **0.1ms** with one
`run.cancelled` and the provider generator closed; the parked abort leaves `pending=()` and a late
decision is `UnknownApprovalError`; the real `exec.run` child process is interrupted with the run
ending in **0.0ms** (the child itself is R04's named gap, §7); the 429 retry sleeps exactly the 0.5s
first backoff; exhaustion sleeps `[0.5, 1.0]` and ends `run.error(provider_network)`; a failure
after a tool executed has `delays=[]` and two attempts only; usage is cumulative
`(1000,100,0.0045) → (1500,150,0.00675)` at 3/15 USD per Mtok; and the error terminal is preceded by
the accrued-usage snapshot.

### 5.5 Reverse checks

```bash
uv run pytest tests/test_reverse_checks.py --no-cov -o addopts="--strict-markers --strict-config" -q -k "R07"
uv run pytest tests/test_reverse_checks.py --no-cov -o addopts="--strict-markers --strict-config" -q
```
```text
2 passed, 141 deselected in 1.76s
143 passed in 54.63s
```

Red evidence with `REVERSE_SHOW_RED=1`:

```text
--- injected: R07 #1：abort 不再打断 in-flight provider 调用（要等它自己结束，一个 turn 内结束失守） ---
>               raise TimeoutError from exc_val
E               TimeoutError
FAILED tests/test_runtime_interrupt.py::test_interrupt_ends_within_one_turn_with_one_terminal
--- injected: R07 #2：工具执行后仍重试 provider 失败（retry after a tool call 失守） ---
>       assert len(provider.requests) == 2, "a retry happened after a tool executed"
E       AssertionError: a retry happened after a tool executed
E       assert 3 == 2
FAILED tests/test_runtime_retry.py::test_retry_is_disabled_after_a_tool_call_executed
```

Both injected defects turn exactly their named test red for the right reason (an assertion /
`wait_for` timeout, not a `TypeError`-style runtime breakage). The R05 #2 injection's anchor was
re-indented (+4 spaces) and its injected call updated to R07's `_execute(call, cancellation)`
signature when R07 wrapped the tool batch in a `try:` — same defect, same target test, append-only
preserved. All earlier injections (R01–R05, G- and C-lane) still pass in the full run above.

### 5.6 Full gate (`bash scripts/check.sh all`)

The branch was rebased onto the then-current `origin/main` (`e03152c`) after R06, G07, V02 and A01 merged; the whole
gate was re-run **on the rebased tree** — the numbers below are the ones this PR ships.

```text
=== lint ===
All checks passed!
✅ lint

=== format ===
301 files already formatted
✅ format

=== types ===
Success: no issues found in 183 source files
✅ types

=== test ===
Required test coverage of 60.0% reached. Total coverage: 89.89%
1949 passed, 5 skipped in 216.99s (0:03:36)
✅ test

=== docs ===
✅ 文档门禁通过（md 文件 108 / 内联行号 93 / 模块符号行 1113 / 模块符号跳过 180 / 符号行 15 / 行数表 76 / 链接 605 / 页面 id 1）
✅ docs

=== layers ===
✅ 层依赖门禁通过（86 个模块，86 条登记）
✅ layers

=== codemap ===
✅ 代码与代码地图同时改动
✅ codemap

=== secrets ===
未发现凭据
✅ secrets

质量门禁全部通过
```

### 5.7 Spec-first guard and packaging smoke (`build` is not part of `all`)

```bash
uv run python scripts/check-spec-first.py
```
```text
base: e03152cab7681c14ae04e28e22de43571a0916b7  head: ef9352a71a781125c01715a940d11a7c8b8b9a77
first commit: fc773bf13e docs(r07): spec for interrupt/cancel, retry policy and usage accounting
spec files in first commit: ['docs/design/issues/R07-interrupt-retry-usage.md']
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

Two injected defects in `tests/test_reverse_checks.py` `INJECTIONS`; each must turn exactly the named
test red. All earlier entries stay untouched (append-only).

| # | Injected defect | Must turn red |
|---|---|---|
| R07 #1 | the in-flight race ignores its cancellation wake and awaits the work anyway, so `abort()` no longer stops a blocked model/tool call within the turn | `tests/test_runtime_interrupt.py::test_interrupt_ends_within_one_turn_with_one_terminal` |
| R07 #2 | the provider-retry guard drops "no tool executed in this run", so a transient failure **after** a tool executed is retried | `tests/test_runtime_retry.py::test_retry_is_disabled_after_a_tool_call_executed` |

## 7. Decisions, named gaps and open questions

- **R03's named gap "retries and in-flight cancellation are R07" is closed** for the provider call,
  the tool call, the retry backoff and the parked wait. The R03 boundary checks are kept (they make
  between-events aborts deterministic), and R03's cooperative-only abort test for a running tool is
  updated to R07's semantics (no `tool.done` for the interrupted call).
- **Named gap: a real blocking tool cannot be killed from the event loop.** `ToolRegistry.execute`
  runs the handler in a worker thread; cancelling the await ends the run immediately but the thread
  and its child process keep running until their own timeout (`tools/process.py` owns the child and
  exposes no kill handle). The runtime records `tool.started` + the terminal; the R04 `audit_log`
  row for the interrupted call is never written because `_finish` is not reached (D11). R08/R09 own
  whether a cancellation-aware registry (kill handle / process group) and an explicit interruption
  audit record are needed.
- **Named gap: in-flight cancellation of a provider stream depends on the adapter's generator
  closing.** The loop cancels the `anext` task; `openai_chat`'s `finally` closes the HTTP response
  when the generator is closed. Adapters that swallow `CancelledError` would delay the stop; the
  contract stays "the provider must be an async iterator whose cancellation closes its transport".
- **Named gap: retry-able usage from a failed attempt is discarded** (D6). Honest accounting of
  provider-billed-but-failed attempts would need provider-specific reporting; this slice counts
  completed rounds, which is what `turn.done` means.
- **Open question for the design owner: "that turn" scope.** Doc 16 §3 says retries happen "only
  before any tool call executes in that turn"; this slice implements the conservative per-run
  reading (no retry after any tool executed) because "retry after a tool call must not happen" is
  the acceptance wording. If per-round semantics were intended, only `_should_retry_provider`'s
  tool guard changes (and the reverse check with it).
- **Open question: `tool.updated` for retry/retry exhaustion.** The event union has `tool.updated`,
  but R03/R04 do not emit it. R07 deliberately adds no event (retries are invisible, D10); a UI that
  wants to show "retrying…" would need an event variant, which is a design amendment, not this
  slice.
- **Named gap: `provider_invalid` / auth / context are never retried** even when a provider
  transiently misbehaves; that is doc 16 §3's list (429/5xx/timeout), not an omission.
- No new HTTP route, WS frame or `07 §1.3` error code, so `07-api-contract.md`, `01-overview.md` and
  `04-capabilities.md` are unchanged; the runtime still has no caller outside tests.

## 8. Not done / not verified

- Not done: scheduler / run-status persistence (`cancelled` run rows, restart) — R08; transcript and
  session store (R06); conformance suite (R09); UI stop button (U lane); provider adapters other
  than `openai_chat` (R02 named gap); `tool.updated` retry progress (open question above).
- Not verified: no live third-party provider is called (the retry tests use the scripted fake
  provider; the R03 wire proof already covers the real local HTTP server); no real long-running tool
  is *killed* (the run stops within one turn, the worker continues — named gap in §7).
- `conftest.py`, CI workflow and dependencies (`pyproject.toml` / `uv.lock`) are unchanged (09 §2.3):
  the new module uses the standard library only.
