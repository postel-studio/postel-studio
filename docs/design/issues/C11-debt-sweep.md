# C11 · Debt sweep: the "reported, not fixed" ledger

- **Type** chore (no new capability) · **Branch** `feat/c11-debt-sweep` · **Depends on** the audits
  that reported these items: [D06](D06-protocol-conformance.md) F1/F3/F4/F5,
  [Q03](Q03-performance.md) §9 Q03-U1.
- **Write scope**: `src/postel_studio/api/`, `src/postel_studio/runtime/loop.py` (item 3 only),
  `tests/`, `docs/design/07-api-contract.md`, `docs/design/16-runtime-design.md`,
  `docs/design/issues/C11-*`, `docs/codemap/`, `scripts/evidence/q03.toml`, plus the Q03 budget row
  (`tools/acceptance/q03_budgets.json`) and the Q03 spec's B3 verdict, because item 1's acceptance
  is stated as a budget-row update.

**User path**: nothing new is clickable. What changes is that five known defects leave the ledger:
a paged audit read stops costing 442 ms, a served method appears in the contract it is served under,
a subscribed topic either delivers or is no longer advertised, an unknown id no longer answers `ok`
on two methods while erroring on two others, and a replay frame is byte-identical to the live frame
it claims to replay. M5 starts from a known-defect ledger that is empty for these five.

## 1. Items, origins, decisions

Each row's **decision** is the contract text that lands; **proof** is what makes it checkable.

| # | Item (origin) | Decision | Proof |
|---|---|---|---|
| 1 | `audit.list` misses its 250 ms budget (Q03-U1: 442 ms p95 on a 100 000-line log) | **D1**: the handler streams the append-only file and stops after `limit` matching rows instead of materialising and filtering it. `seq` stays the **physical line ordinal** (a skipped bad line leaves an honest gap, D07 D5), and the returned row is still the stored object plus `seq` — payload byte-identical. | Q03's harness (`tools/acceptance/q03_perf.py`, B3 row) on the same 100 000-line fixture; `tests/test_perf_budgets.py` compares the paged read against the same-test full-file baseline (no wall-clock ceiling — Q03's own lesson); `tests/test_rpc_read_frames.py` keeps the `seq`/gap/payload assertions. |
| 2 | `system.echo` is served but absent from `07` §2.1 (D06 F1) | **D2**: add the row (additive: the method's behaviour does not change) and delete `ROUTED_OUTSIDE_07`, the exception that existed only for it. | `tests/test_protocol_conformance.py` "every routed method is documented" with an empty exception set. |
| 3 | `agent.tool.updated` is registered but never published (D06 F3) | **D3**: publish it from the one place a tool call's state changes mid-flight — `runtime/loop.py`'s bounded tool retry (R07 D9): attempt *n* raised, the call is still running, and the backoff sleep (0.5 s → 8 s) is exactly when a client would otherwise see a silent `running` card. `state` stays `running`; `output` carries the retry notice. The topic stops being producer-less. | `tests/test_runtime_tools_loop.py` drives the real loop with an idempotent tool whose executor raises once: `tool.started` → `tool.updated{state:"running"}` → `tool.done`; `tests/test_rpc_threads_runs.py` drives the real `RunsService` and asserts the subscriber received the frame and that the persisted row replays to the same frame. |
| 4 | `repo.unbind` / `session.get` answer `ok` for unknown ids while `repo.get` / `thread.get` answer an error (D06 F5) | **D4**: the majority convention wins and becomes a rule in `07 §1.2`: **a request naming an id that does not exist answers that module's registered not-found code** — `REPO_NOT_BOUND` for repo ids, `INVALID_PARAMS` for thread/bot/run/… ids. Applied to `repo.unbind` (`REPO_NOT_BOUND`) and `session.get` (`INVALID_PARAMS` when the *thread* is unknown; a known thread with no session row still answers `null`, which is the documented "no fabricated row"). | The two new `Refusal` rows in `tests/protocol_cases.py`; D04's `test_session_is_created_on_run_start_and_returned_by_session_get` keeps the known-thread `null`; V01's service-level `removed=False` idempotency is untouched (the rule is a **frame** rule, enforced in `api/`). |
| 5 | `thread.events` replay of `run.started` differs from the live frame in `createdAt` (D06 F4, ~1 ms) | **D5**: the replay is the truth — `thread.events` replays **events** — so the live frame now carries the timestamp of the persisted `run.started` **event row** (`ProtocolStore.append_event`'s returned `created_at`), the same value `api/protocol_events.live_frame` reads back. The persisted payload does not change, so doc 16's schema does not change; `16` §3 records which clock `createdAt` is. `REPLAY_FRAME_EXCEPTIONS` is deleted: the comparison is strict again. | `tests/test_protocol_conformance.py::_replay` compares live and replayed frames field-for-field with no exception list; the frame still carries `createdAt` and the value equals the `events` row's. |

## 2. Acceptance → test map

| Acceptance | Test |
|---|---|
| `audit.list` inside B3's budget; budget row no longer `accepted_miss` | `tools/acceptance/q03_perf.py` B3 row; `tests/test_perf_budgets.py::test_audit_list_on_a_large_log_costs_less_than_a_full_scan` |
| `seq` is still the line ordinal and a bad line leaves a gap | `tests/test_rpc_read_frames.py::test_audit_list_pages_by_sequence` |
| `system.echo` documented; routing exception gone | `tests/test_protocol_conformance.py::test_every_routed_method_is_documented` |
| `agent.tool.updated` published by a real flow | `tests/test_runtime_tools_loop.py::test_a_retried_tool_call_publishes_tool_updated`; `tests/test_rpc_threads_runs.py::test_a_retried_tool_call_publishes_and_replays_the_same_frame` |
| unknown id answers the registered code on both methods | `tests/protocol_cases.py` `REFUSALS` (driven by `tests/test_protocol_conformance.py`) |
| replay frame == live frame with no exception | `tests/test_protocol_conformance.py::test_thread_events_replay_matches_live_frames` |

## 3. The exception ledger, before and after

| List (file) | Before | After | Why the removal is safe |
|---|---|---|---|
| `ROUTED_OUTSIDE_07` (`tests/protocol_contract.py`) | `{system.echo}` | **deleted** | `07 §2.1` now lists the method; the check that every routed method is documented runs with an empty exception set. |
| `NO_PRODUCER_TOPICS` (`tests/protocol_contract.py`) | `{agent.tool.updated}` | **deleted** | The loop publishes it (D3); the suite's "every registered topic reached a live subscriber" check now requires it, with no exemption. |
| `REPLAY_FRAME_EXCEPTIONS` (`tests/test_protocol_conformance.py`) | `{run.started: {createdAt}}` | **deleted** | One clock (D5): a replayed `run.started` frame is byte-identical to the live one, so the generic comparison is strict. |

## 4. Decisions that are deliberately *not* taken

- **N1 — no wall-clock ceiling for B3.** A "≤ 250 ms in this process" assertion fails on a slower
  runner (Q03's first CI run did exactly that). The unit guard compares against the same-test
  full-file scan; the human-facing budget number is Q03's harness on Q03's machine.
- **N2 — no schema change for D5.** Persisting the run row's `created_at` inside the event payload
  would change doc 16's persisted schema to protect a 1 ms difference. The event row already has a
  timestamp; using it on both sides is the cheaper honesty.
- **N3 — no removal of `agent.tool.updated` from `KNOWN_TOPICS`.** Topics are a subscribed surface
  (a client can `subscribe` to a literal name); deleting a registered topic turns a working
  subscription into `INVALID_PARAMS`. D3 gives it a producer instead, which is what the missing
  half was.
- **N4 — no service-level change for D4.** `repo_service.unbind`'s `removed=False` for an unknown id
  is V01's documented idempotency for the *service*. The ambiguous surface is the **frame**, so the
  rule is enforced in `api/repo_rpc.py` / `api/runs.py`.

## 5. Evidence

```text
$ bash scripts/check.sh fast
$ bash scripts/check.sh all
$ uv run python tools/acceptance/q03_perf.py
```

The measured B3 number is in `Q03-performance.md` §3 (and the budget row no longer carries
`accepted_miss`). Numbers are not pasted here: the commands are (C07).