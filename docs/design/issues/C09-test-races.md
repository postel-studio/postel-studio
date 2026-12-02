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

The assertion is `tests/test_rpc_caps_errors.py:290`.

## 2. Reproduction before the fix (counts and commands)

Both runs use the gate's own flags; "saturated" means the same `-n 2 --dist loadfile` command in 8
concurrent lanes (16 pytest processes on 12 cores) — the load profile of `-n auto` on a full suite,
which is where C04b's owner saw flake 2.

**Control group** (C04b's owner, pristine `main`, `-n auto --dist loadfile`, same machine and
session — independent of the runs below, and it also found the C04b barrier already fixed by #98):

| Test | Rate on pristine main |
|---|---|
| `test_dispatch.py::test_cancel_losing_the_claim_still_stops_the_worker` | 3/3 full runs (fixed by #98) |
| `test_recovery.py::test_rerun_creates_new_task_id` | 1/3 full runs, 2/30 isolated |
| `test_rpc_threads_runs.py::test_park_deny_feeds_the_denial_back_and_continues` | 1/12 isolated |
| `test_rpc_caps_errors.py::test_real_kernel_ws_end_to_end_run_events_and_caps` | 1/3 full runs |

The first and third are **not** this chore's scope: #98 already fixed the C04b barrier, and
`test_park_deny_…` is recorded as a known-but-out-of-scope item in §7 rather than silently fixed.

| Flake | Command shape | Result |
|---|---|---|
| 1 | `pytest tests/test_recovery.py::test_rerun_creates_new_task_id tests/test_rpc_caps_errors.py::test_real_kernel_ws_end_to_end_run_events_and_caps -n 2 --dist loadfile`, 50 rounds, then the two files together, 100 rounds | **2/150** (1/50 + 1/100) |
| 1 | the same test, `-n 2 --dist loadfile`, 8 lanes × 10 rounds | **36/80** — all 36 are the `orchestrator.py:314` `INVALID_PARAMS` above |
| 2 | the same test alone, `-n 2 --dist loadfile`, 100 rounds; with `--cov`, 100 rounds; full suite `-n auto`, 3 rounds | **0/203** |
| 2 | the same test, 8 lanes × 10 rounds (saturated) | **4/80**, all four `KeyError: 'ok'` at `tests/test_rpc_caps_errors.py:290` |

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
serialised only by `send_lock` (`src/postel_studio/api/gateway.py:490`). `thread.send` answers as
soon as the run is *queued* (`src/postel_studio/api/runs.py:408`) and the run executes on another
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
| The rerun test is green when the worker wins the cancel race, and still asserts a new id | `tests/test_recovery.py::test_rerun_creates_new_task_id` (50× sequential + 80 saturated) |
| A non-terminal cancel refusal still fails the test (no blanket `except`) | same test; the tolerance is `INVALID_PARAMS` **and** `TASK_TERMINAL`, every other code re-raises |
| The old task is not revived by the rerun | same test: `status(old)["state"] == "interrupted"` after `wait_idle` |
| The frame test is green when `res{t2}` lands after `run.updated{done}` | `tests/test_rpc_caps_errors.py::test_real_kernel_ws_end_to_end_run_events_and_caps` (50× sequential + 80 saturated) |
| Both arrival orders still collect the same events and strictly increasing `seq` | same test: the `events`/`topics`/`seqs` assertions are unchanged, so a dropped or duplicated frame still fails |
| A missing response fails with a clear message, not `KeyError` | same test: explicit `assert sent` / `assert terminal` before the payload assertions |

## 6. Stability (verified on the final tree)

Per the C07 evidence convention ([`CONTRIBUTING.md` §证据](../../../CONTRIBUTING.md#证据不贴数字贴命令))
the *passing* numbers are not pasted here — they are re-derivable:

<!-- evidence:begin -->
<!-- 由 `python scripts/spec.py render C09 --base 7907a25ae0 --head f32c39788` 生成；不要手改（09 §3.4）。 -->
```text
$ uv run python scripts/evidence.py c09
[1/2] stability-runs — PASS
      sequential flake1 50 passed, 0 failed
      sequential flake2 50 passed, 0 failed
      saturated flake1 80 passed, 0 failed
      saturated flake2 80 passed, 0 failed
[2/2] full-gate-3x — PASS
      ✅ full gate round 1 clean
      ✅ full gate round 2 clean
      ✅ full gate round 3 clean
      full gate 3 passed, 0 failed
digest sha256:de53fbc3d4a4d579 · commands 2 · failed 0

$ git log --oneline 7907a25ae0..f32c39788
f32c39788 docs(c09): cite the stability digest and register the evidence
ac83eac1d test(c09): stop two tests from asserting an arrival order they do not own
24188c74d docs(c09): two pre-existing test races parallel execution surfaced

$ git diff --stat 7907a25ae0...f32c39788
docs/codemap/06-pitfalls.md          |  40 ++++++++++++
 docs/design/issues/C09-test-races.md | 192 +++++++++++++++++++++++++++++++++++++++++++++++++++++++
 scripts/evidence/c09.toml            |  14 ++++
 scripts/evidence/c09_stability.py    |  99 ++++++++++++++++++++++++++++
 tests/test_recovery.py               |  14 +++-
 tests/test_rpc_caps_errors.py        |  19 ++++--
 6 files changed, 373 insertions(+), 5 deletions(-)
checklist: 8/8 ✓ from tools/acceptance/u00_coverage.mjs（exit 0）
reverse-injection: 186 entries in tests/test_reverse_checks.py
```
<!-- evidence:end -->

The registry ([`scripts/evidence/c09.toml`](../../../scripts/evidence/c09.toml)) declares two
commands, both driven by [`scripts/evidence/c09_stability.py`](../../../scripts/evidence/c09_stability.py):

- `stability-runs` — each fixed test 50× sequentially under `-n 2 --dist loadfile`, then the same
  saturated harness that produced **36/80** and **4/80** before the fix (8 lanes × 10 rounds each).
  The counts are the digest: a single red round moves it.
- `full-gate-3x` — `bash scripts/check.sh all` (the gate's own `-n auto --dist loadfile`), 3×, each
  printed as its own `✅ full gate round N clean` line so a silent skip cannot pass for a run.

On the fixed tree the four stability lines read `sequential flake1 50 passed, 0 failed`,
`sequential flake2 50 passed, 0 failed`, `saturated flake1 80 passed, 0 failed`,
`saturated flake2 80 passed, 0 failed`, and `full gate 3 passed, 0 failed` — i.e. the two samples
that were 36/80 and 4/80 red before the fix are now 160/160 green.

The red-before excerpts in §1 are pasted rather than summarized precisely because they *cannot* be
regenerated once the fix is in (09 §3.4's exception); the digest above covers everything that can.

## 7. Known but not in this chore's scope

`tests/test_rpc_threads_runs.py::test_park_deny_feeds_the_denial_back_and_continues` showed up red
1/12 isolated runs in C04b's owner's control group on pristine `main`. It is a third timing
dependent test and almost certainly one more instance of the same family (a test observing a state
the scheduler has moved past), but it is **not fixed here**: the chore is scoped to the two races
C07 surfaced, and a fix without its own reproduction would be exactly the guess this file exists to
replace. It is recorded here so the next wave starts from a ledger entry rather than a surprise.
