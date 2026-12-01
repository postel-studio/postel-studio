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
| 3 | `agent.tool.updated` is registered but never published (D06 F3) | **D3**: publish it from the one place a tool call's state changes mid-flight — `runtime/loop.py`'s bounded tool retry (R07 D9): attempt *n* raised, the call is still running, and the backoff sleep (0.5 s → 8 s) is exactly when a client would otherwise see a silent `running` card. `state` stays `running`; `output` carries the retry notice (`RETRYING_MESSAGE`). The live frame also gains `outputTruncated` (same `protocol.frame_output` as `agent.tool.done`): without it the replayed frame carried a field the live frame did not — visible only once the topic had a producer (pitfall T109). | `tests/test_runtime_retry.py::test_a_retried_tool_call_publishes_tool_updated` drives the real loop with an idempotent tool whose executor raises once (`tool.started` → `tool.updated{running}` → `tool.done`, exactly one update for one retry); `tests/test_d04b_events_tools.py::test_a_retried_tool_call_publishes_and_replays_the_same_frame` drives the real `RunsService` + real registry and asserts the subscriber received the frame **and** that the persisted row replays to the same frame. |
| 4 | `repo.unbind` / `session.get` answer `ok` for unknown ids while `repo.get` / `thread.get` answer an error (D06 F5) | **D4**: the majority convention wins and becomes a rule in `07 §1.2`: **a request naming an id that does not exist answers that module's registered not-found code** — `REPO_NOT_BOUND` for repo ids, `INVALID_PARAMS` for thread/bot/run/… ids. Applied to `repo.unbind` (`REPO_NOT_BOUND`) and `session.get` (`INVALID_PARAMS` when the *thread* is unknown; a known thread with no session row still answers `null`, which is the documented "no fabricated row"). | The two new `Refusal` rows in `tests/protocol_cases.py`; D04's `test_session_is_created_on_run_start_and_returned_by_session_get` keeps the known-thread `null`; V01's service-level `removed=False` idempotency is untouched (the rule is a **frame** rule, enforced in `api/`). |
| 5 | `thread.events` replay of `run.started` differs from the live frame in `createdAt` (D06 F4, ~1 ms) | **D5**: the replay is the truth — `thread.events` replays **events** — so the live frame now carries the timestamp of the persisted `run.started` **event row** (`ProtocolStore.append_event`'s returned `created_at`), the same value `api/protocol_events.live_frame` reads back. The persisted payload does not change, so doc 16's schema does not change; `16` §3 records which clock `createdAt` is. `REPLAY_FRAME_EXCEPTIONS` is deleted: the comparison is strict again. | `tests/test_protocol_conformance.py::_replay` compares live and replayed frames field-for-field with no exception list; the frame still carries `createdAt` and the value equals the `events` row's. |

## 2. Acceptance → test map

| Acceptance | Test |
|---|---|
| `audit.list` inside B3's budget; budget row no longer `accepted_miss` | `tools/acceptance/q03_perf.py` B3 row; `tests/test_perf_budgets.py::test_audit_list_on_a_large_log_does_not_regress` |
| `seq` is still the line ordinal and a bad line leaves a gap | `tests/test_rpc_read_frames.py::test_audit_list_pages_by_sequence` |
| `system.echo` documented; routing exception gone | `tests/test_protocol_conformance.py::test_every_routed_method_is_documented` |
| `agent.tool.updated` published by a real flow | `tests/test_runtime_retry.py::test_a_retried_tool_call_publishes_tool_updated`; `tests/test_d04b_events_tools.py::test_a_retried_tool_call_publishes_and_replays_the_same_frame` |
| unknown id answers the registered code on both methods | `tests/protocol_cases.py` `REFUSALS` (driven by `tests/test_protocol_conformance.py`) |
| replay frame == live frame with no exception | `tests/test_protocol_conformance.py::test_thread_events_replay_matches_the_live_subscriber` |

## 3. The exception ledger, before and after

| List (file) | Before | After | Why the removal is safe |
|---|---|---|---|
| `ROUTED_OUTSIDE_07` (`tests/protocol_contract.py`) | `{system.echo}` | **deleted** | `07 §2.1` now lists the method; the check that every routed method is documented runs with an empty exception set. |
| `NO_PRODUCER_TOPICS` (`tests/protocol_contract.py`) | `{agent.tool.updated}` — declared "no producer in the shipped runtime" | **renamed `UNPROVOKED_TOPICS`, still 1 entry, different claim** | The old claim became false when D3 landed. The new claim is narrow and testable: *the producer exists but the conformance scenario cannot provoke it* (a tool retry needs an executor that raises, and the conformance kernel uses the shipped composition root, which has no executor seam), and it names the test that proves the producer. The suite still fails if the topic stops arriving **or** suddenly arrives (stale declaration). This is the one entry left in that file; `ROUTED_OUTSIDE_07` is gone entirely. **Open question for the reviewer**: making this list empty too would need an executor seam in the conformance fixture (a test-only injection point in `create_app`), which is a bigger change than a debt sweep — see §6. |
| `REPLAY_FRAME_EXCEPTIONS` (`tests/test_protocol_conformance.py`) | `{run.started: {createdAt}}` | **deleted** | One clock (D5): a replayed `run.started` frame is byte-identical to the live one, so the generic comparison is strict; its helper `_without()` went with it. |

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

## 5. Scope notes (files touched outside the stated write scope)

Two files outside the write scope had to move for item 1 to be *provable*, and two tests for the
contracts it changed:

| File | Why | Size |
|---|---|---|
| `tools/acceptance/q03_budgets.json` | item 1's acceptance is literally "budget row updated from `recorded miss` to the measured value" — that row lives here | removed `accepted_miss` + `plan` from B3 |
| `docs/design/issues/Q03-performance.md` | same acceptance: the §3 verdict, §4.2 headline, §5 "recorded miss" note and §9 Q03-U1 row all said "missed" | B3 row + §4.2 + §5 + §9 |
| `tests/test_rpc_repo_remote.py` | pinned `repo.unbind`'s old `ok {removed:false}` for an unknown id (D4) | one assertion rewritten |
| `tests/test_perf_budgets.py` | was the recorded-miss guard; now guards the streaming read (item 1) | one test rewritten |
| `tests/test_rpc_threads_runs.py` | CI (2-core runner) failed `test_cancel_running_run_is_cooperative_and_terminal_once` with the last published `run.updated` still `queued`: the test polled the **store** state and then read the publisher, but `_finish` writes the row before it publishes — a pre-existing race in the test, not in the kernel | the wait now polls the published terminal frame (the thing the test asserts) and asserts it is the only non-queued one |

`tools/acceptance/q03_perf.py` itself is **untouched**: it already measured B3 correctly, which is how
the miss was found.

## 6. Open questions

1. **`UNPROVOKED_TOPICS` is not empty** (item 3). Making the conformance suite *receive*
   `agent.tool.updated` needs a way to provoke a tool retry inside the scenario, and the
   composition root has no executor seam. Options: (a) accept the reworded 1-entry declaration
   (taken here), (b) add a test-only `executor` seam to `create_app`, (c) drop the topic
   (rejected: it would delete the documented `agent.tool.updated` frame projection D04b built,
   and `07 §4.14.2`'s topic list is a surface clients subscribe to).
2. **Deep pages of `audit.list` are still O(offset)** — a line-ordinal cursor cannot jump. That
   is the D07 D5 contract, not a regression; the budget names `limit = 50` on the first page.

## 7. Evidence

```text
$ uv run python scripts/evidence.py c11
digest sha256:ef535d3b1bb6b845 · commands 1 · failed 0
$ uv run python scripts/evidence.py q03
digest sha256:20225d3ad60563e6 · commands 2 · failed 0
$ bash scripts/check.sh all
```

`c11`'s single command is the six contract/performance files that carry items 1–5 (118 tests). The
reverse-check pairs run in the full gate: `uv run pytest tests/test_reverse_checks.py` (C11 adds
`C11 #1`, `C11 #4`, `C11 #5` and repairs three anchors the loop restructure broke — pitfall T110).

The measured B3 number is in `Q03-performance.md` §3 (442.3 ms p95 → 0.7 ms p95, and the budget row
no longer carries `accepted_miss`). Numbers are not pasted here: the commands are (C07).