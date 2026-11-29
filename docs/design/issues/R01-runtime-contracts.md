# R01 — Runtime contracts + typed event system

**Slice:** R01 (doc [15](../15-build-plan-70.md) §4, E1 — native runtime), lane A/runtime.
**Depends on:** P02 (doc [16](../16-runtime-design.md) design freeze, merged in `a462413`).
**Branch:** `feat/r01-runtime-contracts`.
**Write scope:** `src/postel_studio/runtime/`, `tests/`, `docs/design/issues/R01-*`,
`docs/codemap/`, `scripts/gate-layers.py`.
**Not in scope:** provider adapters and network (R02), turn loop (R03), tool registry (R04),
approval enforcement (R05), sessions/transcripts (R06), scheduler (R08), conformance suite (R09),
and any change to `storage/`, `remote/`, `web/`.

## 1. User-visible acceptance

R01 is the contract slice of the runtime vertical: nothing is clickable yet, and the acceptance is
the **object** every later slice persists, renders and replays — a run's event stream.

> A run can be started against a runtime and observed as an ordered stream of **typed** events:
> each event is a frozen Python object, every event carries the run id and thread id it belongs to,
> the stream always ends with exactly one terminal event (`run.done` / `run.error` /
> `run.cancelled`), and `abort(run_id)` stops a live stream at the next event boundary after emitting
> `run.cancelled`. The event set is closed and registered: a consumer written against this slice can
> pattern-match every variant without a `dict`/`get()` fallback, and the same payload can be encoded
> to JSON and decoded back to an equal event (the shape a `events` row will be stored in, doc 16 §2).

Observable proof: `postel_studio.runtime` exposes the contract, and a deterministic **stub runtime**
(the real implementation of the contract used by tests and later slices) emits every variant while
satisfying the abort and id-propagation rules.

| # | Acceptance criterion |
|---|---|
| R01-A1 | A stub run yields every event variant doc 16 §2 defines, each one an instance of the base event type and of the union alias; the union is registered as exactly the 17 documented type strings. |
| R01-A2 | Every emitted variant carries the `run_id` and `thread_id` from the `RunRequest` unchanged. |
| R01-A3 | Event payloads round-trip through JSON: `event_to_dict` is JSON-serialisable, `event_from_dict` returns an equal event; unknown `type` is rejected, unknown extra fields are ignored (additive-only events). |
| R01-A4 | `abort(run_id)` terminates a live iteration: the last event is `run.cancelled` and nothing is emitted after it. Aborting an unknown or already-finished run is a no-op, not an error. |
| R01-A5 | The stub is deterministic: the same `RunRequest` produces an identical event sequence (no clock, no random, no wall-clock dependency). |
| R01-A6 | Provider capability data is a complete, frozen type for doc 16 §4's flags (`tools`, `parallel_tool_calls`, `reasoning`, `images`, `max_context`, `streaming`). |

## 2. Key rulings (frozen by this slice)

**D1 — `AgentRuntime` is a structural `Protocol`, `run()` is a sync method.**
Doc 16 §1's signature is kept literally: `def run(request) -> AsyncIterator[AgentRuntimeEvent]`
(not `async def`), plus `async def abort(run_id: str) -> None`. A `Protocol` rather than an ABC:
fakes/tests and later decorators (store tee, scheduler wrapper) must not be forced through
inheritance. Constructor wiring (providers, stores, tools, approval gate) is implementation-defined
and arrives in R02+; R01 freezes only these two methods.

**D2 — Every event is a frozen dataclass carrying `run_id` and `thread_id`.**
`RuntimeEvent` declares those two fields first; every variant inherits them. There is **no `seq`
field**: doc 16 §2 assigns `seq` in the store, so a runtime-emitted event is position-free and
replayable (events are the payload, per-thread ordering is storage's job).

**D3 — The discriminator stays the doc string (`run.started`, `text.delta`, …).**
Each class exposes it as a `ClassVar[str] EVENT_TYPE`, the base exposes a read-only `type` property,
`AgentRuntimeEvent` is the union alias and `EVENT_TYPES` is the closed registry used by the codec
and by the tests. Adding a variant therefore requires touching the registry, the spec and the tests
together — silently shipping a new event is not possible.

**D4 — Event payloads are JSON-native and additive-only.**
`event_to_dict(event) -> dict[str, Any]` is `{"type": EVENT_TYPE, **dataclass fields}`;
`event_from_dict` decodes by `type`, ignores unknown extra fields (doc 16 §2: consumers ignore
unknown fields) and rejects an unknown `type` with `EventDecodeError`. A missing required field is
also an `EventDecodeError`. Nested payloads are plain JSON objects (`dict`/`list`/str/num/bool/null);
the only nested typed value is `Usage`, which decodes back to `Usage` so equality holds.

**D5 — Terminal events are exactly one per run, with doc 16 §2's field names.**
`run.done.reason` ∈ `{"stop", "max_turns", "max_tokens", "wall_clock"}`.
`run.error` carries `code` + `message`; `code` is the **normalised provider/runtime code** from
doc 16 §4 (`provider_auth | provider_rate_limit | provider_context | provider_network |
provider_invalid`), *not* a `07 §1.3` WebSocket frame code — this slice adds no frame error code
(see §7, decision note). `run.cancelled.reason` is `"aborted"` for an abort-driven cancellation.

**D6 — `Limits` carries the subagent depth cap; R01 closes U33.**
Doc 20 §2 U33 (owner R01) is ruled as **1 level** and expressed as
`Limits.max_subagent_depth: int = 1` (doc 16 §11: "exposed but limited to one level (default: 1;
document cap)"). The stub is the first consumer: with the cap below 1 it must not emit
`subagent.*` events, and no variant ever emits a grand-child run. Enforcement in the scheduler is
R08; R01 fixes the contract field and the cap.

**D7 — Provider capabilities are data-only in R01.**
`ProviderCapabilities` is a frozen dataclass with the six doc 16 §4 flags. The `ModelProvider`
protocol, chunk normalisation and adapters are R02 and are deliberately not invented here.

**D8 — Abort is cooperative, idempotent and no-op-safe.**
`abort(run_id)` sets a per-run cancellation token; the runtime checks it between events and emits
`run.cancelled` before ending. Aborting an unknown run id or a run whose terminal event was already
delivered is a no-op (`None`), never an exception. Aborting twice is idempotent. The runtime never
kills the caller's iterator from another task: termination happens at the next event boundary.

**D9 — The runtime package is pure.**
No IO, network, subprocess, SQLite or framework imports; provider, store, tool registry and approval
gate are injected by the caller in later slices. The package is registered in
`scripts/gate-layers.py` (`runtime/*` forbid `api`, `web`, `storage`, `gitops`, `agent`,
`orchestrator`, `candidates`, `diagnostics`, `fastapi`, `starlette`, `uvicorn`, `subprocess`,
`sqlite3`).

**D10 — Stub determinism is a contract, not a convenience.**
`StubRuntime` derives every value from the `RunRequest` (child run ids are `<parent run id>.1`);
identical requests produce identical event sequences, compared by dataclass equality. This is what
makes R03/R09 conformance tests reproducible against a fake provider.

## 3. Boundary matrix

Enumerated from the event protocol and the data model, not from the happy path.

| Surface | States that must be covered | Covered by |
|---|---|---|
| Event variant | all 17 documented type strings registered | `test_union_covers_every_documented_event_type` |
| Event identity | every variant carries `run_id` + `thread_id`; wrong/empty id is a failure | `test_every_variant_carries_run_and_thread_ids`, `test_ids_are_propagated_to_every_event` |
| Terminal event | `done` / `error` / `cancelled`; exactly one, last | `test_stub_emits_every_documented_variant`, `test_stub_error_terminal_carries_normalised_code`, `test_abort_terminates_the_iteration` |
| Codec | known type / unknown type / missing `type` / missing required field / unknown extra field / non-string `type` | `test_payload_round_trips_through_the_codec`, `test_payload_is_json_serialisable`, `test_unknown_event_type_is_rejected`, `test_missing_required_field_is_rejected`, `test_unknown_fields_are_ignored_so_the_union_can_grow` |
| Abort | before first event / mid-stream / after terminal / unknown id / twice | `test_abort_terminates_the_iteration`, `test_abort_before_the_first_event_cancels_the_run`, `test_abort_of_unknown_or_finished_run_is_a_noop`, `test_abort_is_idempotent_mid_stream` |
| Duplicate run id | same id started twice concurrently is rejected; sequential reuse after a terminal event is allowed | `test_second_concurrent_run_with_the_same_id_is_rejected` |
| Contract types | every request/provider type rejects mutation | `test_contract_types_are_frozen` |
| Determinism | same request twice; ids derived from request only | `test_stub_run_is_deterministic` |
| Subagent cap (U33) | cap 1 (default) emits exactly one child level; cap 0 emits none; no grand-child | `test_subagent_events_respect_the_depth_cap` |
| Provider capabilities | full profile / minimal (no tools, no reasoning) / frozen | `test_provider_capabilities_are_complete_and_frozen` |
| Request defaults | `origin` = `user`, no MCP session, no approval rules, depth cap 1 | `test_run_request_defaults` |

## 4. Acceptance → test map

| Acceptance | Test |
|---|---|
| R01-A1 | `tests/test_runtime_events.py::test_union_covers_every_documented_event_type`, `tests/test_runtime_stub.py::test_stub_emits_every_documented_variant` |
| R01-A2 | `tests/test_runtime_events.py::test_every_variant_carries_run_and_thread_ids`, `tests/test_runtime_stub.py::test_ids_are_propagated_to_every_event` |
| R01-A3 | `tests/test_runtime_events.py::test_payload_round_trips_through_the_codec`, `::test_payload_is_json_serialisable`, `::test_unknown_event_type_is_rejected`, `::test_missing_required_field_is_rejected`, `::test_unknown_fields_are_ignored_so_the_union_can_grow` |
| R01-A4 | `tests/test_runtime_stub.py::test_abort_terminates_the_iteration`, `::test_abort_before_the_first_event_cancels_the_run`, `::test_abort_of_unknown_or_finished_run_is_a_noop`, `::test_abort_is_idempotent_mid_stream` |
| D8 duplicate run id | `tests/test_runtime_stub.py::test_second_concurrent_run_with_the_same_id_is_rejected` |
| D2/D4 frozen contract types | `tests/test_runtime_contract.py::test_contract_types_are_frozen` |
| D9 pure package + layer registration | `uv run python scripts/gate-layers.py` (no IO/framework imports, all 5 files registered) — output in §5.3 |
| R01-A5 | `tests/test_runtime_stub.py::test_stub_run_is_deterministic` |
| R01-A6 | `tests/test_runtime_contract.py::test_provider_capabilities_are_complete_and_frozen` |
| D5 terminal fields | `tests/test_runtime_stub.py::test_stub_error_terminal_carries_normalised_code` |
| D6 / U33 | `tests/test_runtime_stub.py::test_subagent_events_respect_the_depth_cap`, `tests/test_runtime_contract.py::test_run_request_defaults` |
| type-checked at build time | `mypy --strict` over `tests/`: `assert_type` narrowing of `AgentRuntimeEvent`, and `runtime: AgentRuntime = StubRuntime()` structural-conformance assignment |

## 5. Executed evidence

Every command below was run in this worktree (`/home/postel/workspace/wt/r01`, branch
`feat/r01-runtime-contracts`) on 2026-11-30; the blocks are the **tails of the real output**, per
09 §3.4 (numbers pasted from commands, never from memory).

### 5.1 Contract tests

```bash
uv run pytest tests/test_runtime_events.py tests/test_runtime_stub.py tests/test_runtime_contract.py \
  --no-cov -o addopts="--strict-markers --strict-config"
```
```text
tests/test_runtime_contract.py ..............                            [100%]

============================== 69 passed in 0.06s ==============================
```

### 5.2 A live run through the stub

```bash
uv run python -c 'import asyncio
from postel_studio.runtime import StubRuntime, RunRequest, ModelRef, Limits, ApprovalPolicy, WorkspaceRef
async def main():
    rt = StubRuntime()
    req = RunRequest(run_id="r-1", thread_id="t-1", bot_id="b-1",
                     model=ModelRef(provider="openai_chat", model_id="stub"), system_prompt="",
                     messages=(), tools=(),
                     limits=Limits(max_turns=4, max_tokens=1000, wall_clock_seconds=30.0,
                                   max_tool_output_bytes=4096),
                     approval_policy=ApprovalPolicy(mode="auto"),
                     workspace=WorkspaceRef(path="/tmp/wt", branch="main"))
    kinds = [e.type async for e in rt.run(req)]
    print(len(kinds), sorted(set(kinds)))
asyncio.run(main())'
```
```text
16 ['ask', 'checkpoint', 'run.done', 'run.started', 'subagent.done', 'subagent.started', 'text.delta', 'text.done', 'thinking.delta', 'tool.done', 'tool.started', 'tool.updated', 'turn.done', 'turn.started', 'usage']
```

16 of the 17 variants appear on the `done` path; `run.cancelled` is produced by the abort path
(`test_abort_terminates_the_iteration`), and `test_stub_emits_every_documented_variant` asserts the
union of the three paths equals `EVENT_TYPES`.

### 5.3 Layer / docs gates

```bash
uv run python scripts/gate-layers.py
```
```text
✅ 层依赖门禁通过（37 个模块，37 条登记）
```
```bash
uv run python scripts/gate-docs.py
```
```text
✅ 文档门禁通过（md 文件 78 / 内联行号 92 / 模块符号行 413 / 模块符号跳过 57 / 符号行 15 / 行数表 29 / 链接 365 / 页面 id 1）
```

### 5.4 Full gate (`bash scripts/check.sh all`)

```text
Required test coverage of 60.0% reached. Total coverage: 87.86%
779 passed in 145.97s (0:02:25)
✅ test

✅ docs

✅ layers

✅ codemap

✅ secrets

质量门禁全部通过
```

Individual gates: `ruff check .` → `All checks passed!`; `ruff format --check .` →
`162 files already formatted`; `mypy` → `Success: no issues found in 74 source files`.
The new runtime files are covered: `events.py` 99% (155 stmts), `contract.py` / `providers.py` /
`stub.py` 100%.

### 5.5 Reverse checks

```bash
uv run pytest tests/test_reverse_checks.py --no-cov -k "R01"
```
```text
....                                                                     [100%]
```
Each of the four injected defects (see §6) turns its named test red for the right reason.

Spec-first guard: the branch's first commit is this file (`4329f58`, `docs(r01): …`). Note that
`scripts/check-spec-first.py` only recognises `docs(sN):` / `S<N>-*.md` slice names; R01 is the
first `R` slice, so the manual guard needs a `[SR]\d+` widening (out of this slice's write scope —
see §7).

## 6. Reverse checks (09 §2.1)

Four defects are injected in `tests/test_reverse_checks.py` `INJECTIONS`; each must turn exactly
the named test red:

| # | Injected defect | Must turn red |
|---|---|---|
| R01 #1 | stub ignores the abort token (keeps emitting the script and `run.done`) | `test_abort_terminates_the_iteration` |
| R01 #2 | stub hardcodes a wrong `thread_id` on `run.started` | `test_ids_are_propagated_to_every_event` |
| R01 #3 | a variant is dropped from `EVENT_TYPES` | `test_union_covers_every_documented_event_type` |
| R01 #4 | `event_from_dict` falls back to `RunStartedEvent` for an unknown `type` | `test_unknown_event_type_is_rejected` |

## 7. Decisions and open questions

- **U33 (doc 20 §2) closed** by this slice: subagent depth cap = 1, expressed as
  `Limits.max_subagent_depth` (default 1) and honoured by the stub.
- **`run.error.code` namespace.** The terminal error code is doc 16 §4's normalised provider/runtime
  namespace, not a `07 §1.3` WS frame code. This slice introduces no new frame error code; when R03
  maps provider errors onto frame codes it must use `07 §1.3` entries only.
- **Spec-first guard naming.** `scripts/check-spec-first.py` matches `docs(sN):` and
  `docs/design/issues/S<N>-*.md`; this branch follows the lead's instructed name
  (`R01-runtime-contracts.md`, subject `docs(r01): …`). Widening the guard to `[SR]\d+` is a
  separate chore (not in R01's write scope) — flagged so review does not read a failed manual guard
  as a spec-first violation.
- **No new HTTP route / WS frame / error code / DOM id**, so `07-api-contract.md`,
  `01-overview.md` and `04-capabilities.md` are unchanged.

## 8. Not done / not verified

- Not done: provider protocol, adapters, network (R02); turn loop (R03); tool execution (R04);
  approval matching (R05); transcript/session persistence (R06); scheduler (R08); conformance suite
  against a fake provider (R09).
- Not verified: nothing UI-facing exists in this slice, so no `tools/acceptance/*.mjs` run applies
  (09 §3.2 is n/a — `web/` untouched).
- `conftest.py`, CI workflow and dependencies are unchanged (09 §2.3).
