# C04 · `task.cancel` racing a claim — one flaky assertion and one real gap it was hiding

- **Type** chore (test determinism + correctness) · **Size** S · **Branch**
  `feat/c04-cancel-race` · **Depends on** nothing.
- **Write scope**: `src/postel_studio/orchestrator.py` (the cancel/claim decision only), `tests/`,
  `docs/design/issues/C04-*`, `docs/codemap/`. **No** schema change, **no** new error code
  (07 §1.3 unchanged), **no** new dependency, **no** `api/` change, **no** `scripts/` change.
- **Found by**: V05's local full-gate run (tree `tree-92eb356242ea5b26`). The failing test predates
  V05 and V05 does not touch this path; V05's run is only where the dice came up.

**User path**: a Bot task is排队中; the user presses **取消任务**. Two things can legitimately
happen depending on whether the worker has picked the task up yet — and in one narrow interleaving
the kernel used to answer "已取消" while the agent went on to run the whole prompt. That is the
part a user feels: the card says cancelled, the worktree still changes.

## 1. Symptom (from the real gate log, not a guess)

`/tmp/v05-check-all.log` — one failure out of 2313 tests, then green 15/15 in isolation and in two
subsequent full runs:

```text
________________ test_cancel_queued_aborts_without_side_effects ________________

    def test_cancel_queued_aborts_without_side_effects(...) -> None:
        """queued 直接取消：迁移成功、worker（这里根本没起）无副作用。"""
        ...
        payload = orch.cancel({"taskId": data["taskId"]})
>       assert payload["state"] == "cancelled"
E       AssertionError: assert 'running' == 'cancelled'
E         - cancelled
E         + running

tests/test_dispatch.py:514: AssertionError
```

The test's premise is "the worker has not started yet". `dispatch` returns `queued` and *then*
starts the worker thread, so "cancel immediately after dispatch" is a race, not a sequence: the
worker can reach `queued → running` before the cancel frame is handled.

## 2. The exact interleavings (reproduced with barriers, not sleeps)

`_run` (worker) and `cancel` (gateway) touch the same row in this order:

```text
worker:  _is_terminal?  →  worktrees.acquire(path)  →  leases.insert  →  transition(queued→running)
                                                                        │
cancel:  _require_task (reads the row)  →  transition(cancelled)  ──────┘
```

Two test-side seams already exist for this ordering, so no production hook is needed:

- `FakeAcquirer(gate=…)` parks the worker **inside `acquire`**, i.e. before its claim;
- a fake `CandidateMaker.snapshot_base` is called by `_run` **exactly between the claim and the
  session** (`orchestrator.py:_run`), i.e. after `queued → running` and before anything runs.

### Window A — the flake (`cancel` reads the row after the claim)

Cancel reads `running` and takes D10's **running** path: if the session does not exist yet it
records `_cancel_requested` and answers with the row as it is (`running`). The worker then builds
the session, sees the flag, calls `session.cancel()` before `prompt()`, and the task ends
`cancelled`. Both the reply and the task are correct — the reply is simply not `cancelled`, and
that is the assertion that went red.

Deterministic reproduction (worker parked between claim and run):

```text
$ PYTHONPATH=$PWD uv run python /tmp/c04/probe_t1.py
row when cancel is called: running
cancel reply state: running
final state: cancelled
sessions built: 1
active lease: None
OLD ASSERTION  payload['state'] == 'cancelled'  -> False
INVARIANT      final state == 'cancelled'        -> True
```

⟹ **This half is case (a): the test's premise is wrong.** "Cancel a *queued* task" is only
deterministic if the test pins the worker before its claim.

### Window B — what the flake was hiding (a real gap, case (b))

The narrow one: `cancel` reads the row while it is still `queued`, so it takes the **queued**
branch; the worker claims the row in between; `transition("cancelled")` then re-reads the row,
sees `running`, and `running → cancelled` **is** a legal edge — so the transition **succeeds**.
The reply is `cancelled`, the row is terminal, and **nothing ever asks the worker to stop**: it
builds the session and runs the whole prompt. The `_finish` at the end loses the race and returns
the already-cancelled row, so the lie is complete.

Timestamped reproduction (cancel's transition held by a test-side `TaskStore` subclass until the
claim happened; the fake session writes a file, which is what an agent run's side effect looks like):

```text
$ PYTHONPATH=$PWD uv run python /tmp/c04/probe_b2.py
[  0.018] transition(cancelled) reads current=queued
[  0.018] transition(running) reads current=queued
[  0.018] worker: claimed (queued->running done); parking before the session
[  0.018] worker: released
[  0.018] transition(cancelled) resumed; current is now running
[  0.018] cancel: returned state=cancelled
[  0.019] worker: session built
[  0.019] worker: session.prompt() starts (the model is asked)
[  0.019] worker: session.prompt() wrote cancel-lost.txt and returns end_turn
[  0.019] transition(failed) reads current=cancelled
[  0.019] cancel reply state: cancelled
[  0.019] final task state: cancelled
[  0.019] sessions built: 1
[  0.019] session.cancel() called: [False]
[  0.019] cancel-lost.txt exists: True
```

The queued branch is **not** a compare-and-swap on `queued`: `TaskStore.transition` is atomic
about the *write*, not about the *state the caller believed it read*. `cancel` must therefore
"claim" its belief, or route the cancel to the worker anyway.

## 3. Ruling

> **D1 — a `queued` cancel that loses the claim must still stop the worker.** The queued branch
> keeps answering `cancelled` (07 §4.3: the frame's answer describes what the kernel did, and it
> did cancel the task), but it must also deliver the cancel to the worker when the row had already
> reached `running` in the meantime. The signal is in the row itself: `started_at` is written only
> on `queued → running` (`TaskStore.transition`), so a `cancelled` row with `started_at` set means
> "the worker claimed before my transition" — exactly the case where a session exists or is about
> to. No new column, no new store API (the store is outside this slice's write scope), no
> second source of truth.

Consequences:

- **D1a — the two cancel paths share one delivery function.** `_request_session_cancel(task_id)`
  is what both branches use: if the session exists, `session.cancel()`; if not, record
  `_cancel_requested` (D10's existing window). The running branch is unchanged behaviourally.
- **D1b — "answered `cancelled`" up to abort latency.** From the queued branch the worker is
  stopped *before* `prompt()` when the session was not built yet (`runner.NativeSession.prompt`
  returns `cancelled` immediately when a cancel was requested first), and during the run when it
  was. So the user-visible promise is "no further changes from this task", which for a live run is
  bounded by one turn — the same bound D10 already states for the running path. The spec does not
  promise "the thread was never scheduled".
- **D1c — the ambiguity is not resolvable in `cancel` alone, and must not be papered over.** A
  cancel-reply of `cancelled` therefore means "terminal, and the worker was told"; it does **not**
  mean "the worktree was never touched" — a worker that was already past `acquire` may have
  created the worktree, and it may have inserted and released a lease. The regression tests
  assert the invariants that are actually true in every interleaving (terminal `cancelled`, no
  active lease, no candidate, no agent side effect) instead of the one that is only true when the
  test wins the race.
- **D2 — every assertion about this path is pinned by a barrier, never by timing.** The three
  interleavings (queued wins / claimed-then-cancel / cancel wins *after* the claim) each become a
  deterministic test; the old test is kept (it is cited from
  [S10](S10-dispatch-run.md#4-acceptance--test-map)) and made deterministic by parking the worker
  in `acquire`.
- **D3 — rejected alternatives.**
  - *Sleep in the test and hope*: that is exactly the bug being fixed; it is the same nondeterminism
    with extra latency.
  - *Assert `payload["state"] in ("cancelled", "running")`*: an assertion that cannot fail (09
    §1.1 / 06 T30's family). Both accepted outcomes get their own deterministic test instead, so
    the accepted set is *exercised*, not merely *allowed*.
  - *Add a `CAS` / `from_state` argument to `TaskStore.transition`*: the cleanest long-term shape,
    but `storage/db.py` is outside this chore's write scope and the state it would guard is fully
    observable in the row (`started_at`). Recorded as a named gap (§6) rather than smuggled in.
  - *Change the queued reply to `running` when the row had been claimed*: the row is already
    terminal by then, so the payload would say `cancelled` anyway; and D10 says the reply
    describes the cancel, not the worker's mood.

## 4. Acceptance → test map

| # | Acceptance | Test |
|---|---|---|
| 1 | cancel while the worker has not claimed → `cancelled` reply, no session built, no candidate, no active lease, task `cancelled` | `tests/test_dispatch.py::test_cancel_queued_aborts_without_side_effects` (now barrier-pinned in `acquire`) |
| 2 | cancel after the claim (Window A) → reply `running` (D10), task still ends `cancelled`, `session.cancel()` was delivered | `tests/test_dispatch.py::test_cancel_after_a_claim_takes_the_running_path` |
| 3 | cancel reads `queued` but the claim lands first (Window B, D1) → reply `cancelled`, worker is still stopped, no agent side effect | `tests/test_dispatch.py::test_cancel_losing_the_claim_still_stops_the_worker` |
| 4 | the existing running-path contract is untouched (`running` reply, `session/cancel` sent, terminal re-cancel → `INVALID_PARAMS`) | `tests/test_dispatch.py::test_cancel_running_sends_session_cancel` |
| 5 | D1 is load-bearing, not decorative | reverse injection `C04 #1` in `tests/test_reverse_checks.py` (§7) |

Executable evidence for every row is in §5 (red-before) and §6 (green-after); the numbers are
pasted from those commands.

## 5. Red-before / green-after

Red-before: the three committed regression tests with `src/postel_studio/orchestrator.py` swapped
back to the pre-fix file (`git checkout <base> -- …`, then restored):

```text
$ git checkout 8d1288edb -- src/postel_studio/orchestrator.py
$ uv run pytest tests/test_dispatch.py -k cancel
            assert final is not None and final.state == "cancelled"
            assert final.started_at is not None, "前提：worker 确实认领过（否则测的是另一格）"
>           assert sessions and sessions[0].cancelled, "认领之后取消必须送到会话（D1）"
E           AssertionError: 认领之后取消必须送到会话（D1）
E           assert ([<tests.test_dispatch.FakeSession object at 0x70a7477a5820>] and False)
E            +  where False = <tests.test_dispatch.FakeSession object at 0x70a7477a5820>.cancelled

tests/test_dispatch.py:678: AssertionError
=========================== short test summary info ============================
FAILED tests/test_dispatch.py::test_cancel_losing_the_claim_still_stops_the_worker
1 failed, 3 passed, 13 deselected in 0.18s
```

The old assertion was red under a barrier too — measured with the pre-fix `cancel` and the worker
held between its claim and the session (probe, `$PYTHONPATH=$PWD uv run python /tmp/c04/probe_t1.py`):

```text
row when cancel is called: running
cancel reply state: running
final state: cancelled
sessions built: 1
active lease: None
OLD ASSERTION  payload['state'] == 'cancelled'  -> False
INVARIANT      final state == 'cancelled'        -> True
```

Green-after:

```text
$ uv run pytest tests/test_dispatch.py -k cancel
4 passed, 13 deselected in 0.14s
```

Stability (09 §1.1: the flake is the thing being fixed, so one green run proves nothing) —
30 iterations of the four cancel tests, each one checked for `4 passed`:

```text
$ for i in $(seq 1 30); do out=$(uv run pytest tests/test_dispatch.py -k cancel 2>&1) || break
    echo "$out" | grep -qE "4 passed" || break; done; echo "iterations_done=$i"
iterations_done=30 fail=0
```

Full gate (`bash scripts/check.sh all`, exit 0):

```text
2385 passed, 1 skipped in 292.83s (0:04:52)
Required test coverage of 60.0% reached. Total coverage: 88.94%
✅ test / ✅ docs / ✅ layers / ✅ codemap / ✅ secrets
质量门禁全部通过
```

## 6. Boundary matrix (the states this decision touches)

| State / ordering | Covered by |
|---|---|
| `queued`, worker not started, cancel wins | acceptance 1 (worker parked in `acquire`) |
| `queued`, worker parked in `acquire` when cancel lands | acceptance 1 (same test: the worker resumes and loses its claim) |
| `running`, session not built | acceptance 2, acceptance 3 |
| `running`, session built and prompting | acceptance 4 (existing) |
| `running`, cancel arrives after the session was built and prompt returned | acceptance 4's second half (`INVALID_PARAMS` on re-cancel) |
| terminal (`succeeded`/`failed`/`cancelled`/`interrupted`) | acceptance 4 (`INVALID_PARAMS`) |
| unknown / missing `taskId` | unchanged (`_require_task`), covered by `test_illegal_transitions_are_refused`'s siblings |

## 7. Reverse injections (09 §2.1)

- **C04 #1** — delete the `started_at` routing from the queued branch (the D1 fix) →
  `test_cancel_losing_the_claim_still_stops_the_worker` must go red: the row is terminal but the
  agent still runs and writes.
- **C04 #2** — delete `if requested: session.cancel()` in `_run` (D10's pre-session window) →
  the same test must go red: the flag is recorded and nobody acts on it.

Both are single-file text injections into a copy of `src/` (the existing mechanism), and their
target is a test that fails on an **assertion**, not on an import/name error.

> **Follow-up:** the barrier in this test was still not an ordering primitive — it waited on a
> conditional side-effect, which a claim that wins the window starves. That is
> [C04b](C04b-barrier-order.md) (06-pitfalls T90). This section keeps the *delivery-path* lesson;
> C04b fixes the witness.

**A barrier-ordering correction (found by CI, not locally).** The first version of
`test_cancel_losing_the_claim_still_stops_the_worker` released the worker's gate and then joined the
cancel thread. That makes "the session was not built yet" a race: if the worker grabs
`_sessions_lock` first it registers the session, `cancel` then finds it and calls
`session.cancel()` directly — a *different* delivery path, which injection #2 does not touch, so
that injection stayed green on CI while it was green-for-the-wrong-reason. The test now joins the
cancel thread **first** (transition + delivery complete) and only then releases the worker, so the
`_cancel_requested` window is the only path and both injections fail on an assertion. The general
lesson is 06-pitfalls T79's last bullet: a barrier test must say which thread is held by whom.

## 8. Codemap

`06-pitfalls.md` gains **T79** (T75–T78 are U02's, taken while this branch was in flight): "a transition that is atomic about
the write is not a CAS on what the caller read — `cancel` must claim its belief or deliver the
cancel anyway". `03-modules/orchestrator.md` gets the new helper and the shifted line numbers;
`05-change-impact.md` gets the row for the cancel/claim seam.

## 9. Non-goals

A `from_state` CAS in `TaskStore.transition` (named gap, §3 D3); task queues beyond one worker per
Bot; any change to the running-path reply; any schema change.
