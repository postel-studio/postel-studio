# C09 · two pre-existing test races that parallel execution surfaced

- **Type** chore (test determinism) · **Size** XS · **Branch** `feat/c09-test-races` · **Follow-up
  to** [C07](C07-gate-and-evidence.md) (the gate went parallel). **No product change**: `src/` is
  untouched.
- **Write scope**: `tests/test_recovery.py`, `tests/test_rpc_caps_errors.py`,
  `docs/design/issues/C09-*`, `docs/codemap/`.
- **Found by**: C07's `-n auto --dist loadfile` adoption made both visible; neither is caused by a
  recent slice. C04b's stability run saw the second one twice in three full runs on a branch whose
  diff touches neither file.

**User path**: none directly. A test that is red for a reason unrelated to what it asserts costs a
whole investigation (C04b was that investigation) and teaches people to rerun the gate instead of
reading it. Both tests have to be red for the right reason or green for the right reason.

## 1. Symptom (the real logs, not paraphrases)

### 1.1 Flake 1 — the rerun test's teardown cancels a task that already finished

`tests/test_recovery.py::test_rerun_creates_new_task_id`, one in fifty idle rounds, 36 in 80 under
saturation (§2):

```text
        data = orch.dispatch({"botId": bot_ids[0], "prompt": "重跑"})
        assert isinstance(data["taskId"], str)
        assert data["taskId"] != old.task_id
        assert data["state"] == "queued"
>       orch.cancel({"taskId": data["taskId"]})

        if task.state == "running":
            self._request_session_cancel(task.task_id)
            return self._payload(task)
>       raise self._fail(INVALID_PARAMS, MSG_TASK_FINISHED)
E       postel_studio.api.frames.FrameError: INVALID_PARAMS: 任务已结束，不能再取消
```

The failing call is `tests/test_recovery.py:218`; the refusal is raised at
`src/postel_studio/orchestrator.py:314`.

### 1.2 Flake 2 — the frame loop asserts a response it may have broken before reading

`tests/test_rpc_caps_errors.py::test_real_kernel_ws_end_to_end_run_events_and_caps`, 4 in 80 under
saturation, 0 in 203 idle/secondary runs:

```text
                    while asyncio.get_running_loop().time() < deadline:
                        ...
                        if frame.get("type") == "evt":
                            events.append(frame)
                            if frame.get("topic") == "run.updated" and frame["data"]["state"] == "done":
                                break
                    return sent, events, str(thread_id)
...
>       assert sent["ok"] is True, sent
E       KeyError: 'ok'
```

The assertion is `tests/test_rpc_caps_errors.py:287`.

## 2. Reproduction before the fix (counts and commands)

Both runs use the gate's own flags; "saturated" means the same `-n 2 --dist loadfile` command in 8
concurrent lanes (16 pytest processes on 12 cores) — the load profile of `-n auto` on a full suite,
which is where C04b's owner saw flake 2.

| Flake | Command shape | Result |
|---|---|---|
| 1 | `pytest tests/test_recovery.py::test_rerun_creates_new_task_id tests/test_rpc_caps_errors.py::test_real_kernel_ws_end_to_end_run_events_and_caps -n 2 --dist loadfile`, 50 rounds, then the two files together, 100 rounds | **2/150** (1/50 + 1/100) |
| 1 | the same test, `-n 2 --dist loadfile`, 8 lanes × 10 rounds | **36/80** — all 36 are the `orchestrator.py:314` `INVALID_PARAMS` above |
| 2 | the same test alone, `-n 2 --dist loadfile`, 100 rounds; with `--cov`, 100 rounds; full suite `-n auto`, 3 rounds | **0/203** |
| 2 | the same test, 8 lanes × 10 rounds (saturated) | **4/80**, all four `KeyError: 'ok'` at `tests/test_rpc_caps_errors.py:287` |

The asymmetry is the lesson, not an accident: flake 1 is won by the *worker* (any scheduling noise
lets it finish first), while flake 2 needs the *event loop* to be starved long enough for the
executor thread to complete the whole run — that is why 203 idle runs are green and saturation is
not.

## 3. Diagnosis

### 3.1 Flake 1: the product is right, the teardown asserts a stale observation

`task.dispatch` answers `queued` and the worker owns everything after that (07 §4.3). The test's
worker is the fail-closed default factory (`run_spec.unconfigured_session`), so it reaches a
terminal `failed` quickly; the test's teardown then calls `cancel` on whatever state the row is in
**by then**. 07 §4.3 says a terminal task answers `INVALID_PARAMS`「任务已结束，不能再取消」 and
does nothing — `orchestrator.cancel`'s last branch. Under load the worker wins that race in 45% of
runs; on an idle machine it loses in 1 run out of 50. The teardown is a *cleanup step*, not the
assertion under test, and it was written as if `dispatch` → `cancel` were ordered.

The claim the test exists to make (07 §4.3, S15 acceptance 4) is: a rerun is a **new** task id and
the old task is left terminal. `cancel`'s reply was never part of that claim.

### 3.2 Flake 2: the loop owns a positional assumption it does not own

The gateway sends `res` from the receive loop and `evt` from a separate `pump` task; both are
serialised only by `send_lock` (`src/postel_studio/api/gateway.py:453`). `thread.send` answers as
soon as the run is *queued* (`src/postel_studio/api/runs.py:407`) and the run executes on another
thread, so the interleaving of `res{id:"t2"}` and the events is a scheduling outcome, **not** a
protocol guarantee. 02b §2.2 only promises that `evt` frames are strictly increasing in `seq`; it
does not promise where the response lands among them.

The loop breaks on the first `run.updated{state:"done"}` and then asserts `sent["ok"]`. When the
loop is starved, the executor finishes the whole (fake, therefore fast) run before the receive loop
gets to send `res`, so the break happens first and `sent` is `{}`. The test asserts a response while
its loop is allowed to stop before that response arrives.

## 4. Fixes

### D1 — teardown tolerates `INVALID_PARAMS` **only** on a row that is already terminal

`tests/test_recovery.py`: keep the cleanup, re-raise every other `FrameError`, and make the
terminal case assert the two facts that were always the point:

- the cancel refusal carries `INVALID_PARAMS` (the documented code for a terminal task);
- the row really is terminal (`TASK_TERMINAL`), so the refusal is about the state and not about a
  typo, a wrong id or a missing row;
- after `wait_idle`, the new task is terminal and the old task is still `interrupted` — the rerun
  did not revive it.

### D2 — read frames until **both** the response and the terminal event are collected

`tests/test_rpc_caps_errors.py`: replace "break on `done`, then hope `sent` is filled" with one
overall deadline and two independent predicates; keep reading while either is missing, then assert
both explicitly. Arrival order can no longer decide the outcome, and a genuine timeout says which
of the two never arrived instead of raising `KeyError`.

### D3 — the fix is additive to the product (explicitly: no product race)

Neither failure is a product bug: 07 §4.3 and 02b §2.2 describe exactly what happened, and the tests
were asserting more than the protocol promises. `src/` is untouched by this PR; if a future client
needs request/response ordering against events, that is a protocol decision (02b), not a test fix.

## 5. Acceptance → test mapping

| Acceptance (what must be true after the fix) | Test |
|---|---|
| The rerun test is green when the worker wins the cancel race, and still asserts a new id | `tests/test_recovery.py::test_rerun_creates_new_task_id` (saturated 50×) |
| A non-terminal cancel refusal still fails the test (no blanket `except`) | same test; the tolerance is `INVALID_PARAMS` **and** `TASK_TERMINAL`, every other code re-raises |
| The old task is not revived by the rerun | same test: `status(old)["state"] == "interrupted"` after `wait_idle` |
| The frame test is green when `res{t2}` lands after `run.updated{done}` | `tests/test_rpc_caps_errors.py::test_real_kernel_ws_end_to_end_run_events_and_caps` (saturated 50×) |
| Both arrival orders still collect the same events and strictly increasing `seq` | same test: the `events`/`topics`/`seqs` assertions are unchanged, so a dropped or duplicated frame still fails |
| A missing response fails with a clear message, not `KeyError` | same test: explicit `assert sent` / `assert terminal` before the payload assertions |

## 6. Stability (verified on the final tree)

- Each fixed test 50× under `-n 2 --dist loadfile`: see §6.1.
- Full gate (`bash scripts/check.sh all`, `-n auto`) 3× clean: see §6.2.
- Same saturated harness that produced 36/80 and 4/80, re-run after the fix: see §6.3.

The numbers are recorded in the commit that adds them, per the C07 evidence convention
([`CONTRIBUTING.md` §证据](../../../CONTRIBUTING.md#证据不贴数字贴命令)); the red-before excerpts in
§1 are pasted rather than summarized because that failure can no longer be produced.
