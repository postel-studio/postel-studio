# R08 — Single-process run scheduler (claim, states, restart safety)

**Slice:** R08 (doc [15](../15-build-plan-70.md) §4, E1 — native runtime), lane A/runtime.
**Depends on:** R03 (`LoopRuntime` and its cooperative `abort`, merged in `d087585`), R05 (the
`ask`/park seam and `InMemoryApprovalPark`, merged in `2d7e630`), D01 (schema v8 `runs` table +
`runs_active_per_bot` partial unique index, merged in `a989da7`'s history). Design
[16 §1, §7, §10](../16-runtime-design.md), schema [18 §3.1, §4](../18-schema-v8.md), port-map
note [15 §3.1](../15-build-plan-70.md) (`scheduler/runs.py`: "simplify: one process, transactional
claim, no leases; keep run states/checkpoints for parity").
**Branch:** `feat/r08-scheduler`.
**Write scope:** new `src/postel_studio/scheduler/`, `src/postel_studio/storage/` (one new minimal
module — `storage/db.py` is untouched), `tests/`, `docs/design/issues/R08-*`, `docs/codemap/`,
`scripts/gate-layers.py`.
**Not in scope:** R05/R07 internals (`runtime/approvals.py`, `runtime/loop.py` are consumed through
their public seams, never edited), R06 session/transcript persistence (`runtime/store.py`,
`storage/run_store.py`; R06 merged to `main` while this slice was in progress — `bda4533`; the state
vocabulary is imported from it and the remaining run-lifecycle seam is documented in §7),
multi-process leases/fences (frozen simplification D24), the `run.*` RPC methods and their
`RUN_BUSY` code (D04), UI, retry policy (R07), review policy.

## 1. User-visible acceptance

R08 is the slice where a run stops being "an async iterator someone happens to consume" and becomes
**a durable, claimable unit of work**: it is enqueued, claimed exactly once by the single-process
worker, survives a kernel restart as `interrupted` instead of pretending to still run, can be
cancelled in every state (delegating to `LoopRuntime.abort` so a parked run wakes up), and is
resumed from its last checkpoint as a **new** run. There is still no button — the observable proof
is the `runs` row state machine plus the audited transitions in the real `state.db`.

> **Acceptance in one paragraph.** With a real SQLite `state.db`: (1) a `queued` run is claimed by
> exactly one of N concurrent claimers (real threads, real connections) and the dispatcher runs
> exactly once; (2) at most one `queued|running|waiting_approval` run exists per Bot, enforced by
> D01's partial unique index and surfaced as the registered `BUSY` code; (3) every state transition
> is CAS-guarded and illegal ones are refused; (4) a restart marks every in-flight row
> (`running`/`waiting_approval`) `interrupted`, writes the reason to `audit_log`, leaves `queued`
> rows dispatchable and never re-claims an `interrupted` row; (5) an `interrupted`/`cancelled` run
> with a checkpoint is resumable as a new `queued` run with `origin='resume'` and
> `parent_run_id`; (6) `cancel` works from `queued` (direct), `running` and `waiting_approval`
> (through an injected abort seam that the composition root binds to `LoopRuntime.abort`, which in
> turn closes the park), and is a no-op on an already-terminal row; (7) a crashed dispatch, a
> deleted Bot with a queued row, and a locked database never leave a silently-active row behind.

| # | Acceptance criterion |
|---|---|
| R08-A1 | **Transactional claim, exactly once.** `claim(run_id)` transitions `queued → running` in one SQLite statement (`UPDATE … WHERE state='queued'`); with N real threads and N separate connections racing on the same run, exactly one gets a record and every other gets `None`. Same via `dispatch(run_id, worker)`: the worker callable is invoked exactly once and the run reaches terminal. |
| R08-A2 | **One active run per Bot, `BUSY` at the boundary.** A second `submit()` for a Bot that already has an active run raises `StateError("BUSY", …)` (the 07 §1.3 code; no new code); the matching `runs_active_per_bot` violation is caught as the data-level backstop, so a check-then-insert race still loses. A terminal run frees the Bot. A `waiting_approval` run blocks only **its own** Bot: another Bot can submit and claim normally. |
| R08-A3 | **Run states and transitions are enforced.** The closed set is doc 16 §7's `queued \| running \| waiting_approval \| done \| failed \| cancelled \| interrupted`; the allowed edges are frozen in the spec (D2) and validated *before* any write, while the write itself is a compare-and-swap (`WHERE state = <from>`). An illegal edge raises `IllegalTransition`; terminal states are absolute; a repeated transition to the **same** terminal state is idempotent (the loop's terminal event may race the user's cancel), a different terminal state is refused ("first terminal wins"). |
| R08-A4 | **Restart safety, no fake-running row.** `recover_after_restart()` marks every `running`/`waiting_approval` row `interrupted` in one `BEGIN IMMEDIATE` transaction, writes one `audit_log` row per interrupted run carrying the reason, and returns a `RecoveryReport`. `queued` rows are left queued (they never started, they stay dispatchable); terminal rows are untouched. Running it twice is a no-op. An `interrupted` row is **never** claimable or dispatchable. |
| R08-A5 | **Resume from the last checkpoint.** `save_checkpoint(run_id, payload)` stores the payload through the `RunStore` seam (opaque JSON in `runs.checkpoint_json`; the payload schema is R06's). `resume(run_id)` requires a terminal `interrupted`/`cancelled` source and a non-null checkpoint, then creates a **new** `queued` run with `origin='resume'`, `parent_run_id` = the source, and the checkpoint copied; the source row stays terminal. No checkpoint ⇒ `RunNotResumable` (the doc 16 §3 answer: "otherwise the user retries"). |
| R08-A6 | **Cancel works in every state.** `queued` → `cancelled` directly (no abort call; the Bot is freed for the next submit). `running`/`waiting_approval` → the injected abort seam is called first (composition root binds `LoopRuntime.abort`, which also closes the park's ask), then the row is recorded `cancelled`; the loop's own later terminal transition is an idempotent no-op. An abort seam that raises leaves the row untouched and propagates. An already-terminal row is returned unchanged (abort not called). An unknown run raises `RunNotFound`. A real `LoopRuntime` parked on `ask` + `InMemoryApprovalPark` is cancelled end-to-end: `ask` → `cancel` → one `run.cancelled(reason="aborted")`, no tool execution. |
| R08-A7 | **Honest failure — no silently active row.** A dispatcher that raises marks the run `failed` with `error_code="INTERNAL"` + an audit row, then re-raises. A dispatcher that returns while the run is still active is a contract violation: the run is marked `failed` and a `SchedulerError` is raised. A queued run whose Bot has been tombstoned (`bots.deleted_at` set) is resolved `cancelled` with an audit row and **never dispatched** (the tombstone is an intentional user action, not an error, so no invented error code). A locked database surfaces as a typed `RunQueueLocked` and changes nothing (retryable). A stale `running` row from a crashed process is never re-claimed; only restart recovery resolves it. |
| R08-A8 | **No schema, protocol or layer drift.** No migration, no new table/column, no new error code, no route/frame. `scheduler/` imports `storage/run_queue.py` + `domain.state` only (not `sqlite3`, not the API/web/gitops layers); `storage/run_queue.py` imports `storage.db` + `domain.models` only. Both new packages/files are registered in `scripts/gate-layers.py`; the codemap gains a `scheduler` module page, the module-index line rows and one `02-layers` edge row. |
| R08-A9 | **Reverse injections.** `tests/test_reverse_checks.py` gains two append-only injections: removing the `state='queued'` CAS guard from the claim turns the concurrent-claim test red; narrowing restart recovery to `running` only turns the restart test red. Both prove the named tests are not decorative (09 §2.1). |

## 2. Key rulings (frozen by this slice)

**D1 — Layout: `scheduler/` (coordination) + `storage/run_queue.py` (one SQLite writer).**
`src/postel_studio/scheduler/runs.py` owns the state machine, claim/dispatch/cancel/recover/resume
policy and the injected seams; it does not import `sqlite3`. `src/postel_studio/storage/run_queue.py`
is the only new file that executes SQL: it reads/writes `runs`, writes `audit_log`, and reads
`bots.deleted_at` for the dispatchability guard (the one cross-table read, needed by A7).
`storage/db.py` is **not** edited (another slice owns it); the schema is frozen history, this module
only uses columns that v8 already created. `scripts/gate-layers.py` registers both files;
`scheduler/__init__.py` re-exports the public surface.

> **Why two files.** The same reason V01 created `storage/repo_bindings.py`: the shared store file
> is concurrently owned by another slice, and keeping SQL in one small module makes "which module
> is allowed to write a run row" reviewable. It also keeps the scheduler importable without
> `sqlite3` for unit tests of the transition table.

**D2 — The transition table (pure, validated before every write).**

```text
queued            -> running | cancelled
running           -> waiting_approval | done | failed | cancelled | interrupted
waiting_approval  -> running | cancelled | interrupted
done | failed | cancelled | interrupted -> (terminal; no outgoing edge)
```

`ACTIVE_RUN_STATES = {queued, running, waiting_approval}` (the D01 index predicate, identical to
R06's tuple) and `TERMINAL_RUN_STATES = {done, failed, cancelled, interrupted}`. The table lives in
`scheduler/runs.py`; the storage layer accepts only an explicit `from_states` tuple, so a policy
bug cannot widen it silently. Timestamps are set at the edges the schema implies: `started_at` on
`queued → running` (claim only; `waiting_approval → running` does not restart the clock),
`finished_at` on every terminal edge.

**D3 — Claim is one CAS `UPDATE`; no leases, no fences, no SELECT-then-UPDATE.**
The transaction is the statement: `UPDATE runs SET state='running', started_at=? WHERE run_id=? AND
state='queued' AND EXISTS (SELECT 1 FROM bots WHERE bot_id=runs.bot_id AND deleted_at IS NULL)`.
SQLite serialises writers, so N connections race safely: one matches the row, the rest match
nothing. Python's `sqlite3` uses a DEFERRED transaction by default; a `SELECT …` followed by
`UPDATE …` in the same transaction would open a read lock and upgrade — the busy handler does not
retry that upgrade and the second claimer gets `SQLITE_BUSY` instead of "you lost". Hence the
single-statement CAS (see pitfalls entry added by this slice). Single process, WAL mode (the
`open_state_db` posture), no expired-lease reaper, no fence token: doc 16 §7's frozen
simplification. The consequence is documented rather than hidden: **one kernel per `state.db`**;
running two kernels against the same file is unsupported (the second would recover the first's
in-flight runs as `interrupted`).

**D4 — One active run per Bot: fail fast *and* let the database back-stop it.**
`submit()` first checks `bots` availability and raises `StateError(INVALID_PARAMS, …)` for an
unknown/tombstoned Bot (no row is written), then inserts the `queued` row. The insert can still lose
a race against a concurrent `submit()` for the same Bot; the `runs_active_per_bot` partial unique
index (D01) rejects it and the store maps that integrity error to `ActiveRunExists`, which the
scheduler surface as `StateError(BUSY, RUN_BUSY_MESSAGE)`. Two locks, one code — the same shape as
S10's `tasks_active_per_bot` defence. This slice adds **no** error code: `BUSY` is already 07 §1.3
and `api/errors.ERROR_TEXT` carries it.

**D5 — Checkpoints are opaque JSON at the seam; R06 owns the payload schema.**
`save_checkpoint(run_id, payload: Mapping[str, object])` serialises the mapping into
`runs.checkpoint_json` and is only allowed while the run is active; `checkpoint(run_id)` returns the
decoded mapping (or `None`). R08 never interprets the payload. R06's `Checkpoint` value object
(`runtime/store.py` on `feat/r06-sessions`) serialises with `to_json()` into exactly this slot, and
`Checkpoint.from_json()` decodes it; the merge follow-up is "`SessionRunner` calls
`scheduler.save_checkpoint(run_id, checkpoint.to_json())` and R08's `resume()` hands the payload to
`Checkpoint.from_json()`" — no schema change, no second checkpoint store. R06 merged to `main`
while this slice was in progress (`bda4533`), so `RunState`/`ACTIVE_RUN_STATES`/
`TERMINAL_RUN_STATES` are now **imported** from `runtime/store.py` (single source); the checkpoint
seam above stays a method pair (R08 still never interprets the payload) with a real test.

**D6 — Restart recovery is a single audited transaction; `interrupted` is terminal and never
re-dispatched.**
`recover_after_restart()` reads the in-flight rows, CAS-transitions each to `interrupted`, writes
one `audit_log` row (`action="run.interrupted"`, deterministic `audit_id=f"run.interrupted:{run_id}"`)
with `{"reason": …, "from": <state>}` in one `BEGIN IMMEDIATE` transaction, and returns the renamed
rows. `queued` rows are reported but untouched. Because `claim()` only accepts `state='queued'`, an
interrupted row is unreachable for dispatch by construction. Re-running recovery finds no in-flight
rows and writes nothing. The boot caller is one line — `RunScheduler(...).recover_after_restart()` —
and that call site is the composition root's job (U/A01), not this slice's.

**D7 — Cancel delegates to the loop, records the user's intent, and is idempotent.**
`cancel(run_id, abort: Callable[[str], None] | None = None)`:
`queued` → CAS `queued → cancelled` (no abort; the Bot is free immediately).
`running` / `waiting_approval` → call `abort(run_id)` first (if provided), then CAS to `cancelled`.
The composition root binds that seam to `LoopRuntime.abort`, which sets the cooperative cancellation
flag **and** calls `park.cancel_run(run_id)`, so a parked run wakes with one
`run.cancelled(reason="aborted")` — the loop's own terminal transition then finds the row already
`cancelled` and is a no-op (same-terminal idempotency, D2). If `abort` raises, the row is left
untouched and the error propagates (the caller retries / surfaces it); silently cancelling a run
whose worker was never signalled would be the fake state this slice exists to prevent.
Terminal row → returned unchanged, abort not called. Unknown → `RunNotFound`.

**D8 — Resume creates a new run; the interrupted row stays as history.**
`resume(run_id)` requires a terminal `interrupted`/`cancelled` row with a checkpoint, then inserts a
new `queued` run with a fresh `run_id`, `origin="resume"`, `parent_run_id=<source>`, the source's
`thread_id`/`bot_id`/`provider`/`model` and a copy of `checkpoint_json`. It is a normal queued run
from then on (claim/dispatch/BUSY all apply, and the Bot must have no other active run). The source
row is never mutated. Rejected with `RunNotResumable` when the state is not resumable or no
checkpoint exists.

**D9 — No new schema, no new protocol surface, no silent state.**
No migration (TEXT/REAL columns used are exactly v8's), no `run.*` RPC (D04), no new error code
(`BUSY`, `INVALID_PARAMS`, `INTERNAL` are all registered), no event type. Problems that cannot be
expressed as an error code are recorded in `audit_log` with a static reason (never an exception
message that could carry user data): dispatch crash → `failed` + `run.dispatch_failed`; tombstoned
Bot → `cancelled` + `run.cancelled.bot_unavailable`; restart → `interrupted` + `run.interrupted`.
The database-locked case is a typed `RunQueueLocked` (not a frame code): there is no service
boundary in this slice, and mapping a transient SQLite lock onto `BUSY` would lie about the reason.

## 3. Boundary matrix (from the data model, not from the happy path)

| # | Boundary | Expected behaviour | Test |
|---|---|---|---|
| B1 | Two concurrent claims of the same `queued` run (real threads, separate connections) | one winner, `running`, `started_at` set; all others `None` | `test_concurrent_claims_have_exactly_one_winner` |
| B2 | Two concurrent `dispatch()` calls for the same run | worker invoked exactly once; run terminal | `test_concurrent_dispatch_invokes_the_worker_exactly_once` |
| B3 | Restart while `queued` | stays `queued`; not in `interrupted` report; claimable afterwards | `test_restart_keeps_queued_runs_dispatchable` |
| B4 | Restart while `running` | `interrupted` + audit reason; `claim`/`dispatch` return `None` | `test_restart_interrupts_in_flight_runs_with_a_reason` |
| B5 | Restart while `waiting_approval` | same as B4 (a parked run is in-flight) | `test_restart_interrupts_in_flight_runs_with_a_reason` |
| B6 | Restart with all seven states present | exact mapping; terminal rows untouched; second recovery no-op | `test_restart_marks_every_state_exactly_once` |
| B7 | Cancel a `queued` run | `cancelled`, abort not called, Bot free for the next submit | `test_cancel_queued_run_needs_no_abort_and_frees_the_bot` |
| B8 | Cancel a `running` run | abort called with the run id; `cancelled` | `test_cancel_running_and_parked_runs_delegate_to_the_abort_seam` |
| B9 | Cancel a `waiting_approval` run | same as B8 | `test_cancel_running_and_parked_runs_delegate_to_the_abort_seam` |
| B10 | Cancel a parked run through a real `LoopRuntime` + park | one `run.cancelled("aborted")`; DB `cancelled`; no tool executed | `test_cancel_a_really_parked_run_through_loop_runtime` |
| B11 | Cancel an already-terminal run / unknown run | terminal returned unchanged, abort not called / `RunNotFound` | `test_cancel_after_terminal_returns_it_and_cancel_unknown_raises` |
| B12 | Abort seam raises | row unchanged, exception propagates | `test_cancel_propagates_an_abort_failure_without_changing_state` |
| B13 | Bot deleted (tombstoned) while its run is `queued` | resolved `cancelled`, audit row, never dispatched | `test_tombstoned_bot_queued_run_is_cancelled_not_dispatched` |
| B14 | Submit when the Bot already has an active run | `StateError("BUSY")`; the competing Bot is unaffected | `test_one_active_run_per_bot_is_busy` |
| B15 | Submit an unknown/tombstoned Bot | `StateError("INVALID_PARAMS")`, no row written | `test_submit_refuses_unknown_or_tombstoned_bot` |
| B16 | `waiting_approval` does not block another Bot | second Bot submits/claims while the first is parked | `test_waiting_approval_does_not_block_another_bot` |
| B17 | Stale `running` row (crashed worker) | never re-claimed; only recovery resolves it | `test_stale_running_row_is_never_reclaimed` |
| B18 | Dispatcher raises | `failed`/`INTERNAL`, audit row, exception re-raised | `test_dispatch_crash_fails_the_run_and_raises` |
| B19 | Dispatcher returns while still active | `failed` + `SchedulerError` (contract violation) | `test_dispatch_that_returns_while_active_is_a_failure` |
| B20 | Database write-locked by another connection | typed `RunQueueLocked`, no state change; works after the lock is released | `test_locked_database_is_a_typed_failure_and_changes_nothing` |
| B21 | Checkpoint on an active run / terminal run | stored and read back / refused | `test_checkpoint_round_trip_and_terminal_refusal` |
| B22 | Resume `interrupted`/`cancelled` with a checkpoint | new `queued` row, `origin="resume"`, parent link, checkpoint copy; source untouched | `test_resume_creates_a_new_queued_run_from_the_last_checkpoint` |
| B23 | Resume without checkpoint, from a non-resumable state, or while the Bot is busy | `RunNotResumable` / `RunNotResumable` / `BUSY` | `test_resume_refuses_what_cannot_be_resumed` |
| B24 | Illegal transition (`done → running`, double terminal, etc.) | `IllegalTransition` before any write | `test_transition_table_is_enforced` |
| B25 | Duplicate `run_id` insert | refused (`ActiveRunExists` / integrity error), no second row | `test_duplicate_run_id_is_refused` |

### 3.1 States to enumerate (doc 16 §7)

| Entity | States that must be covered |
|---|---|
| run | `queued`, `running`, `waiting_approval`, `done`, `failed`, `cancelled`, `interrupted` (the restart matrix B3–B6 walks all seven) |
| bot | available, tombstoned (B13/B15), busy with an active run (B14), busy but parked (B16) |
| claimer | first, loser, losing to a state change, losing to a lock (B1/B2/B20) |
| checkpoint | absent, present, corrupt JSON on read (refused, never half-resumed) |

## 4. Acceptance → test map

| Acceptance | Test file::test |
|---|---|
| R08-A1 | `tests/test_scheduler_runs.py::test_concurrent_claims_have_exactly_one_winner`; `…::test_concurrent_dispatch_invokes_the_worker_exactly_once` |
| R08-A2 | `…::test_one_active_run_per_bot_is_busy`; `…::test_waiting_approval_does_not_block_another_bot`; `…::test_submit_refuses_unknown_or_tombstoned_bot` |
| R08-A3 | `…::test_transition_table_matches_doc_16`; `…::test_transition_table_is_enforced`; `…::test_first_terminal_wins_and_same_terminal_is_idempotent` |
| R08-A4 | `…::test_restart_marks_every_state_exactly_once`; `…::test_restart_interrupts_in_flight_runs_with_a_reason`; `…::test_restart_keeps_queued_runs_dispatchable`; `…::test_stale_running_row_is_never_reclaimed` |
| R08-A5 | `…::test_checkpoint_round_trip_and_terminal_refusal`; `…::test_resume_creates_a_new_queued_run_from_the_last_checkpoint`; `…::test_resume_refuses_what_cannot_be_resumed` |
| R08-A6 | `…::test_cancel_queued_run_needs_no_abort_and_frees_the_bot`; `…::test_cancel_running_and_parked_runs_delegate_to_the_abort_seam`; `…::test_cancel_after_terminal_returns_it_and_cancel_unknown_raises`; `…::test_cancel_propagates_an_abort_failure_without_changing_state`; `tests/test_scheduler_cancel_loop.py::test_cancel_a_really_parked_run_through_loop_runtime` |
| R08-A7 | `…::test_dispatch_crash_fails_the_run_and_raises`; `…::test_dispatch_that_returns_while_active_is_a_failure`; `…::test_tombstoned_bot_queued_run_is_cancelled_not_dispatched`; `…::test_locked_database_is_a_typed_failure_and_changes_nothing`; `…::test_duplicate_run_id_is_refused` |
| R08-A8 | `tests/test_gate_layers.py`; `tests/test_gate_docs.py`; `tests/test_gate_codemap.py`; `tests/test_scheduler_purity.py::test_scheduler_does_not_import_sqlite_or_upper_layers` |
| R08-A9 | `tests/test_reverse_checks.py` (two new `INJECTIONS` rows; the existing parametrised runner executes them) |

## 5. Executable evidence (commands the author actually ran)

Every number below is pasted from the command that produced it (09 §3.4).

### 5.1 The slice's own tests (real SQLite; 33 tests)

```console
$ uv run pytest tests/test_scheduler_runs.py
27 passed in 0.29s
$ uv run pytest tests/test_scheduler_cancel_loop.py tests/test_scheduler_purity.py
6 passed in 0.10s
```

`test_scheduler_runs.py` = the boundary matrix (§3 B1–B25); `test_scheduler_cancel_loop.py` = the
real `LoopRuntime` + `InMemoryApprovalPark` cancel/resume integration (B10); `test_scheduler_purity.py`
= the second layer lock (A8).

### 5.2 Concurrency determinism (real threads × 10 independent runs)

```console
$ for i in $(seq 1 10); do uv run pytest     tests/test_scheduler_runs.py::test_concurrent_claims_have_exactly_one_winner     tests/test_scheduler_runs.py::test_concurrent_dispatch_invokes_the_worker_exactly_once     tests/test_scheduler_runs.py::test_concurrent_submits_have_exactly_one_winner 2>&1 | tail -1; done
      3 passed in 0.14s
      3 passed in 0.16s
      3 passed in 0.17s   (×3)
      3 passed in 0.18s   (×3)
      3 passed in 0.19s
      3 passed in 0.21s
```

All 10 runs: **`3 passed`** (no flake in 30 race executions).

### 5.3 Ad-hoc traces (scripts, not tests — same shape as R05 §5.3)

Concurrent claim, 8 real threads with 8 real connections:

```console
$ uv run python /tmp/r08_claim_trace.py
claimers=8 winners=1 winner=run_01M8MMT69915KNZW0BDB7W7FMV
row: state=running started_at=set finished_at=None
```

Restart recovery across all seven run states:

```console
$ uv run python /tmp/r08_restart_trace.py
before: {'queued': 'queued', 'running': 'running', 'waiting_approval': 'waiting_approval', 'done': 'done', 'failed': 'failed', 'cancelled': 'cancelled', 'interrupted': 'interrupted'}
reason: kernel restart (evidence trace)
interrupted: ['run_1', 'run_2']
after:  {'queued': 'queued', 'running': 'interrupted', 'waiting_approval': 'interrupted', 'done': 'done', 'failed': 'failed', 'cancelled': 'cancelled', 'interrupted': 'interrupted'}
active: [('run_0', 'queued')]
audit run_1: {"from": "running", "reason": "kernel restart (evidence trace)"}
audit run_2: {"from": "waiting_approval", "reason": "kernel restart (evidence trace)"}
second recovery interrupted: ()
```

### 5.4 Reverse injections (09 §2.1) — both target tests really go red

```console
$ REVERSE_SHOW_RED=1 uv run pytest     "tests/test_reverse_checks.py::test_injected_defect_turns_the_target_test_red" -q -s -k R08
--- injected: R08 #1：claim 丢掉 `state = 'queued'` 守卫（已 running 的行也能被第二个 claimer 认领→ 双重派发） ---
>       assert len(winners) == 1, [record.run_id for record in winners]
E       AssertionError: ['run_01M8MMTC10RZ7YP9CJ9V3C8PEF', 'run_01M8MMTC10RZ7YP9CJ9V3C8PEF', ...]
FAILED tests/test_scheduler_runs.py::test_concurrent_claims_have_exactly_one_winner
--- injected: R08 #2：重启恢复只处理 running（waiting_approval 行变成没有 worker 的活行→ 重启后留下假 running/parked 状态） ---
>           assert set(report.interrupted_ids) == {ids["running"], ids["waiting_approval"]}
E           AssertionError: assert {'run_1'} == {'run_1', 'run_2'}
FAILED tests/test_scheduler_runs.py::test_restart_marks_every_state_exactly_once
```

The same command without injection: `2 passed` (the injector runner and its copy checks). Injecting
either defect while *not* running that test leaves the rest of the suite untouched — the injections
are appended to `tests/test_reverse_checks.py`'s `INJECTIONS`, so the existing parametrised runner
executes them; no entry was edited or removed (`len(INJECTIONS)` 131 → 133 on the final
`da19b3b` base; every reverse injection merged after R08 — G07, V02, R06, A01, R07 — is preserved
in the same tuple, which the 133-count and the green suite below confirm).

### 5.5 Full local gate (`bash scripts/check.sh all`)

```console
$ bash scripts/check.sh all
=== lint ===
All checks passed!
✅ lint
=== format ===
309 files already formatted
✅ format
=== types ===
Success: no issues found in 189 source files
✅ types
=== test ===
...
src/postel_studio/scheduler/runs.py              239     29     74     19    84%   ...
src/postel_studio/storage/run_queue.py           226     24     50     15    85%   ...
...
Required test coverage of 60.0% reached. Total coverage: 89.68%
1984 passed, 5 skipped in 216.44s (0:03:36)
✅ test
=== docs ===
✅ 文档门禁通过（md 文件 110 / 内联行号 93 / 模块符号行 1172 / 模块符号跳过 180 / 符号行 15 / 行数表 79 / 链接 618 / 页面 id 1）
✅ docs
=== layers ===
✅ 层依赖门禁通过（89 个模块，89 条登记）
✅ layers
=== codemap ===
✅ 代码与代码地图同时改动
✅ codemap
=== secrets ===
未发现凭据
✅ secrets
质量门禁全部通过
```

The 33 new tests are part of that `1984 passed` (the `da19b3b` tip had 1951 + our 33 = 1984; the
5 skips are the pre-existing ACP-era real-model/opencode gates). This gate was re-run on the final rebase
over `da19b3b` (G07 + V02 + R06 + A01 + R07 merged).

### 5.6 Packaging smoke (`build` is intentionally outside `all`)

```console
$ bash scripts/check.sh build
...
0.2.0
✅ build
质量门禁全部通过
```

### 5.7 Spec-first guard

```console
$ git log --oneline --reverse origin/main..HEAD
5274284 docs(r08): spec for the single-process run scheduler
c8dedb2 feat(r08): single-process run scheduler with a transactional claim
4c3bf55 test(r08): prove claim, restart, cancel and resume on real SQLite
b38f929 test(r08): add the no-double-dispatch and no-fake-running reverse injections
```

The spec (acceptance, rulings, boundary matrix) landed as the branch's first commit, before any
implementation. Final base: `da19b3b` (R07 merged). The branch was rebased several times while
concurrent slices (G07, V02, R06, A01, R07) landed on `main`; each rebase resolved the append-only
tables by keeping **both** sides, and every reverse injection merged after R08 remains in
`tests/test_reverse_checks.py` (`len(INJECTIONS)` 131 → 133, suite green above).

## 6. Reverse checks (09 §2.1)

| # | Defect injected | Target test that must go red |
|---|---|---|
| R08 #1 | `storage/run_queue.py`: the claim `UPDATE` loses its `state='queued'` guard (a "claim" of a row someone else already claimed) | `tests/test_scheduler_runs.py::test_concurrent_claims_have_exactly_one_winner` |
| R08 #2 | `storage/run_queue.py`: restart recovery only selects `state='running'`, leaving `waiting_approval` rows fake-active | `tests/test_scheduler_runs.py::test_restart_marks_every_state_exactly_once` |

## 7. Decisions, named gaps and follow-ups

* **R06 integration (merged mid-slice; one seam left).** R06 (`feat/r06-sessions`) was **not**
  merged when this slice started, so R08 defined its own minimal seam. It merged to `main` during
  the slice (`bda4533`), and this branch was rebased onto it: the state vocabulary is now imported
  from `runtime/store.py` (single source, no copy) and the branch is green against R06's tests.
  The remaining seam is the **run-lifecycle writer**: `storage/run_store.py::SQLiteRunStore` still
  has `start_run`/`finish_run`/`save_checkpoint` that write `runs` as `running` directly, while
  this slice's `storage/run_queue.py` owns the `queued → claimed` lifecycle. Nothing in the runtime
  path uses both yet (A01 owns the composition root and is in flight), so this is a **documented
  convergence point**, not a live double write: A01/D04 should create runs through `submit()`,
  claim them through `claim()`, and have `SessionRunner` delegate `save_checkpoint(run_id,
  checkpoint.to_json())`; R06's `start_run`/`finish_run` then delegate to this scheduler (or are
  removed). Tracked as the follow-up below and in the codemap page.
* **Boot wiring is A01/D04's job.** `recover_after_restart()` is the API; this slice does not call
  it from `api/server.py` (that file is outside the write scope and A01 owns the composition root).
  The test proves the call works against a database a *previous process* left behind.
* **`BUSY` mapping.** The scheduler raises `StateError(BUSY, …)`; D04's `run.*` RPC will translate
  `StateError.code` into the frame envelope. No new code is added here (D04 may add `RUN_BUSY`; if
  it does, the mapping is one line at the service boundary).
* **`RunQueueLocked` has no frame code.** It is a local persistence failure with no service surface
  yet; mapping it onto a registered code is D04's call (likely `INTERNAL`, retryable).
* **`submit()` refuses tombstoned Bots with `INVALID_PARAMS`.** No `BOT_NOT_FOUND` code exists in
  07 §1.3; the Bot id in the request is simply no longer valid. The claim-time guard (B13) covers
  the race where the tombstone lands after the row exists.
* **Corrupt checkpoint JSON on read** raises `SchedulerError` instead of half-resuming; resume then
  behaves as "no checkpoint" for the caller to retry. R06's `Checkpoint.from_json` is the future
  schema validator.

## 8. Not done / not verified

* No process-level (multi-process) claim test: the concurrency proof is N real threads with N
  separate SQLite connections, which exercises the same WAL write lock a second process would.
  Multi-process scheduling is explicitly unsupported (D3), so a cross-process test would certify a
  configuration the design forbids.
* No retry policy (R07), no usage accounting (R07); transcript reload/compaction equality is
  R06's own proof and is not re-verified here.
* No boot wiring in `api/server.py` and no `run.*` RPC (A01/D04); no UI.
* Checkpoint **payload** validation is R06's; this slice only proves opaque round-trip + resume
  hand-off.
