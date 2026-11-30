# C03 · Stale worktree leases — a SIGKILLed kernel must not make the next dispatch hang forever

- **Type** chore (correctness/reliability) · **Size** S · **Branch** `feat/c03-lease-reclaim` ·
  **Depends on** nothing.
- **Write scope**: `src/postel_studio/orchestrator.py`, `src/postel_studio/storage/` (reclaim path),
  `src/postel_studio/domain/models.py` (one state-machine edge, D2), `tests/`,
  `docs/design/issues/C03-*`, `docs/design/06-data-model.md` §3.1 + `docs/design/07-api-contract.md`
  §4.3 (the two places that state the edges — a new edge may not exist only in code), `docs/codemap/`.
  **No** schema change (`SCHEMA_VERSION` stays 10, no new column), **no** new error code, no new
  dependency, no `scripts/` change.
- **Found by**: A02's native acceptance rewrite, [A02](A02-acceptance-native.md) **D8** and §7 item 4.
  A02 recorded the gap instead of fixing it (outside its write scope) and routed M3's denial step
  through a second Bot; its §7 item 4 hands the fix to the scheduler/lease work (R08), i.e. here.

**User path**: a Bot is mid-task, the user closes the laptop / the kernel is killed / the machine
loses power. The user reopens the app, sees the interrupted task, presses **重跑**. The kernel answers
`{"state":"queued"}`, the page shows 排队中 — and it stays 排队中 forever. Every later dispatch for
that Bot answers `BUSY`. Nothing in the UI, the kernel log or `audit.list` says why, and the only way
out is `rm -rf ~/.postel` (which throws away every repo binding and Bot the user has).

## 1. Symptom (reproduced against a real kernel, real SIGKILL, real state root)

`Orchestrator.__init__` marks the dead kernel's tasks `interrupted` (D7) but leaves its
`worktree_leases` row with `released_at IS NULL`. The next `task.dispatch` for that Bot passes the
`active_for_bot` check (the task is terminal now), inserts a `queued` row, starts a worker — and the
worker dies on the `leases_active_per_bot` partial unique index, *inside the pre-`running` window*, so
the task can never be settled. Red-before, `origin/main` = `6b22ea96c`:

```bash
# The reproduction is the acceptance test itself (real kernel via scripts/accept_kernel.py, a real
# git repo, a held lease, SIGKILL, then a second kernel on the same POSTEL_HOME) run against the
# pre-fix sources. §6 pastes the transcript of exactly this command.
uv run pytest tests/test_lease_reclaim.py::test_real_kernel_sigkill_then_redispatch_succeeds -q
```

```text
第一任内核：任务已 running 且模型已被问到 -> 01M8NHJ6BK2ZWQ8SX2S36B1RWZ
SIGKILL 后租约行： [{'lease_id': '01M8NHJ6C1XX6DEP6H614833S0', 'bot_id': 'd5e84a191ce5/builder',
                     'task_id': '01M8NHJ6BK2ZWQ8SX2S36B1RWZ', 'released_at': None}]
SIGKILL 后任务： ('running', None)
第二任内核看到的老任务： interrupted
再派活应答： {'taskId': '01M8NHJ6V4QV6QDH4VJZWNMMFV', 'state': 'queued', 'botId': 'd5e84a191ce5/builder'}
第二任内核上再派的任务状态轨迹： ['queued']
再派后的租约行： [{'lease_id': '01M8NHJ6C1XX6DEP6H614833S0', 'released_at': None}]   # 还是那条
再派后的任务行： ('queued', None)                                                    # 永远 queued
审计里 lease.reclaimed： []
内核日志 k2 尾部：… 已启动 / WebSocket accepted / connection open / 网关连接关闭，当前活动连接 0
```

The second kernel's whole log for that dispatch is eight lines of boot banner plus the WS handshake:
**no error at all**. The failure exists only as an exception that died with the worker thread.

The same hang is reachable **without any lease**, which is the second half of this slice:

```text
$ uv run python /tmp/c03/probe2.py     # Orchestrator + a worktree acquirer that refuses
queued→failed 在表里吗： False
取工作区失败后的任务行： ('queued', None)
该 Bot 还能再派活吗： True （True = 永远 BUSY，用户既看不到错也重试不了）
租约行： []
```

So "the task stays `queued`" is not a lease bug: it is what `_run` does with **any** failure that
happens before `queued→running`. The lease leak is merely the most common way to reach it.

## 2. Root cause (three links, each independently reproducible)

1. **Nothing reclaims leases on boot.** `Orchestrator.__init__` calls `TaskStore.mark_interrupted()`
   and nothing else. A `SIGKILL` skips `_run`'s `finally`, so the row keeps `released_at IS NULL`
   forever (06 §2.5: `released_at IS NULL` *is* the definition of an active lease).
2. **The next dispatch for that Bot inserts a second active lease** (`orchestrator.py:304`,
   `LeaseStore.insert`) and the `leases_active_per_bot` partial unique index refuses it — the index
   is doing exactly its job; the row it protects is a lie.
3. **A failure in that window cannot be recorded.** `_run`'s handlers all funnel into
   `_finish(task_id, "failed", code)`, which calls `TaskStore.transition`. But `queued → failed` is
   **not** in `TASK_TRANSITIONS` (06 §3.1), so `transition` returns `None`, `_finish` re-reads the row
   and hands back the *unchanged* `queued` task. `_publish` then publishes `{"state":"queued"}` — a
   silent no-op dressed as a status update. The task is terminal-less, `tasks_active_per_bot` keeps
   it active, and every later dispatch is `BUSY`.

Link 3 is why the bug is invisible rather than merely annoying: the orchestrator *believes* it
recorded the failure (`except Exception` → "任务必须终态化" comment) and it did not.

## 3. Invariant and decisions

> **D1 — A lease is provably orphaned iff the kernel that wrote it can no longer write the state
> root; that is decidable exactly at boot, and only by the lock.** `worktree_leases` has no owner
> column and v10 is final, so per-row liveness (a pid probe per lease) is not available and must not
> be invented. The single-instance guarantee is the substitute: while a kernel lives it holds
> `<state root>/kernel.lock`, and `serve()` refuses to boot beside it (`KERNEL_ALREADY_RUNNING`). A
> process that **owns** the lock is therefore the only writer, and every `released_at IS NULL` row it
> finds belongs to a previous process. A process that does **not** own the lock proves nothing and
> must not touch those rows.

Consequences:

- **D1a — reclaim is lock-gated, not unconditional.** `Orchestrator.__init__` reclaims only when
  `storage.paths.owns_state_root()` is true (the lock file names this pid). This is what makes
  "a live lease is not reclaimed" a *structural* property instead of a hope: an embedded/second
  orchestrator next to a running kernel leaves live leases alone (covered by a test and by a reverse
  injection). It also keeps `--force` correct: a forced takeover owns the lock, so it reclaims the
  previous kernel's leases — which is exactly what `--force` promises ("旧进程会写不出状态").
- **D1b — reclaim is a normal release, nothing else.** It sets `released_at` (06 §2.5: no row
  deletion, the audit trail stays), leaves the worktree on disk, leaves a dirty worktree dirty, and
  deletes no user file (19 §1 / **D10**). It does not touch the worktree, does not run `git`, and
  does not prune anything.
- **D1c — the reclaim is recorded.** One `audit_log` row per reclaimed lease with a deterministic id
  (`lease.reclaimed:<lease_id>`, `INSERT OR IGNORE`), mirroring R08's `run.interrupted`. Booting
  twice therefore reclaims once *and* writes one row: the id is the idempotency key, not a counter.

> **D2 — a task the user was told is `queued` may fail before a worker starts.** `queued` is a
> promise ("accepted, will run"); when the pre-flight step that the promise depends on fails
> (worktree acquire, lease insert) the only honest record is `failed` + a registered 07 §1.3 code.
> `TASK_TRANSITIONS["queued"]` therefore gains `failed` — one edge, `queued → succeeded` stays
> impossible, and the state machine still refuses every other illegal pair. 06 §3.1's table and
> 07 §4.3's lifecycle are amended in the same PR: an edge that exists only in `models.py` is a doc
> lie (T64).

> **D3 — `interrupted` keeps meaning "内核重启过", and keeps its existing UI text.** The tasks the
> dead kernel left behind are settled by the existing `mark_interrupted()` (D7) — `interrupted` is a
> terminal state, the page renders 被打断（内核重启过，确认后可重跑）and offers 重跑. We do **not**
> attach an `errorCode` to them: the user-facing reason is the state itself, and
> `被打断（INTERNAL）` would tell them *less*. Registered codes are for genuine failures (D2), where
> the page renders `失败（<code>）` with the code's text from `api/errors.ERROR_TEXT`.

> **D4 — a failure the worker did not plan for is logged, not just stored.** The
> `except Exception` arm now also emits one `logger.warning` with the exception *type* (never its
> message, which may carry a path) before `_finish`. A row in `state.db` is invisible to a user who
> reports "it hangs"; the kernel log is what they will be asked to paste.

> **D5 — rejected alternatives.**
> - *Add a `pid`/`owner` column and probe liveness per lease*: schema change (v10 is final), and
>   `pid_alive()` is unsafe as an ownership test — after a SIGKILL the pid can be **reused** by any
>   other process, which would resurrect the row instead of reclaiming it. The lock is the one
>   check that cannot be reused: it is a file the new kernel must actively take over.
> - *Reclaim in `serve()` before `create_app()`*: it would work, but it splits the boot accounting
>   from `mark_interrupted()` (same event, two places) and it would be skipped by every in-process
>   `create_app()` test. The orchestrator already owns "the previous kernel is gone" (D7).
> - *Delete the stale lease rows instead of releasing them*: 06 §2.5 keeps released rows as audit
>   trail; deleting would make "this Bot ran here at T" unreadable and is strictly more destructive.
> - *Mark the stuck task `interrupted` instead of `failed`*: a lie ("内核重启过" when no restart
>   happened to that task) and it re-arms the 重跑 button for a failure the user should read first.
> - *Let `_finish` bypass `transition` with a raw UPDATE* (the `mark_interrupted` trick): it would
>   turn the state machine into an honour system and lose the CAS that makes terminal states
>   first-wins. The edge (D2) is the smaller, documented change.

## 4. Acceptance → test map

| # | Acceptance criterion | Test |
|---|---|---|
| 1 | A kernel that owns the state root releases every active lease at boot, settles the task to `interrupted`, and records one `lease.reclaimed` audit row | `tests/test_lease_reclaim.py::test_boot_reclaims_the_lease_a_killed_kernel_left_behind` |
| 2 | A process that does **not** own the state root reclaims nothing — a live lease survives another orchestrator being constructed (D1a) | `tests/test_lease_reclaim.py::test_a_live_lease_is_not_reclaimed_by_a_process_that_does_not_own_the_root` (reverse-injection target) |
| 3 | Booting twice reclaims once: the second boot finds nothing, and neither the lease rows nor `audit_log` grow a duplicate (D1c) | `tests/test_lease_reclaim.py::test_booting_twice_reclaims_once` |
| 4 | End to end on a real kernel: SIGKILL with a held lease → boot → the old task is `interrupted` → `task.dispatch` for the **same** Bot reaches a terminal state instead of hanging, and its worktree is on disk and unmodified (D1b) | `tests/test_lease_reclaim.py::test_real_kernel_sigkill_then_redispatch_succeeds` (§6 red-before) |
| 5 | A pre-flight failure is visible: the task ends `failed` + a registered code, `task.updated` says so, and the Bot is dispatchable again (D2) | `tests/test_dispatch.py::test_worktree_failure_before_the_worker_starts_is_visible` |
| 6 | A lease conflict is surfaced as `failed` + `BUSY`, never as a silent `queued` | `tests/test_dispatch.py::test_lease_conflict_is_visible_and_does_not_wedge_the_bot` |
| 7 | The reverse-injection harness can turn criterion 2 and criterion 5 red by restoring the old behaviour | `tests/test_reverse_checks.py` C03 entries |
| 8 | No regression anywhere else | `bash scripts/check.sh all` (§6) |

Boundary matrix (states this slice touches, not the happy path):

| State | Expected | Covered by |
|---|---|---|
| lock owned, one active lease, task `running` | lease released, task `interrupted`, 1 audit row | 1, 4 |
| lock owned, one active lease, task `queued` | lease released, task `interrupted` (D7, unchanged) | 1 (seeds `running`; `queued` covered by the existing D7 test) |
| lock owned, **no** active lease | no write at all (not even `released_at` churn) | 3 (second boot) |
| lock **not** owned (no lock file / foreign pid) | nothing reclaimed, nothing written | 2 |
| lock is a stale file naming a dead pid (what SIGKILL leaves) | `serve()` overwrites it, the new owner reclaims | 4 (real path), `test_server_boot.py::test_overwrites_stale_lock_when_pid_is_dead` (existing) |
| another kernel alive beside us | it holds the lock → `serve()` refuses (`KERNEL_ALREADY_RUNNING`), so no reclaim can run beside a live owner | existing `test_server_boot.py::test_refuses_to_start_when_lock_pid_is_alive` |
| dirty worktree at reclaim time | **left dirty**, files untouched (D10) | 4 (asserts the checkout is intact) |
| two leases for the same Bot (partial index) | impossible by construction; posts as `BUSY` if a writer forces it | 6 |
| failure **after** `queued→running` (existing paths) | unchanged: `failed` / `cancelled` / `CONTEXT_CONFLICT` | existing `tests/test_dispatch.py` |
| lease insert itself conflicts | `failed` + `BUSY`, bot re-dispatchable | 6 |
| second boot, same process, same lock | 0 reclaimed, 0 new audit rows | 3 |

## 5. Contract summary

- New / changed PRP fields, error codes, DOM ids, schema **: none**. `SCHEMA_VERSION` stays 10.
- One state-machine edge added: `queued → failed` (D2), documented in 06 §3.1 and 07 §4.3.
- One new boot-time write path: lock-gated lease reclaim + `lease.reclaimed` audit rows (D1).
- Behaviour change, stated: after a crash, the first dispatch for a Bot whose worktree lease leaked
  now succeeds (its stale lease is released at boot) instead of staying `queued` forever; and any
  remaining pre-flight failure becomes a visible `failed` task instead of a permanent `BUSY`.

## 6. Evidence (commands actually run; outputs pasted from the terminal)

> Base: `origin/main` = `119f0f2da` (V04 landed while this slice was in flight; the branch was
> rebased onto it, and the numbers below were re-taken **after** that rebase — the earlier
> pre-rebase run said the same thing, so nothing here is a copy of a stale tree). Branch tip when
> they were taken: the `fix(kernel): …` commit on top of this spec.
>
> The rebase was not a fast-forward: `docs/codemap/06-pitfalls.md` and
> `tests/test_reverse_checks.py` conflicted with V04's T67–T69 and U01b entries. Both merges kept
> **every** entry — this slice's pitfall is therefore **T70**, not T67, and its three reverse
> injections sit after U01b #2's.

**Red before the fix.** The tests are the *new* ones; only `src/` is rolled back to the spec commit
(`git archive e0b761de3 src`), so every failure is the product's, not a missing test:

```text
$ PYTHONPATH=/tmp/c03-prefix/src uv run pytest \
    tests/test_lease_reclaim.py::test_boot_reclaims_the_lease_a_killed_kernel_left_behind \
    tests/test_dispatch.py::test_worktree_failure_before_the_worker_starts_is_visible \
    tests/test_dispatch.py::test_lease_conflict_is_visible_and_does_not_wedge_the_bot -q
>       assert leases.active_for_task(task.task_id) is None, "活跃租约必须被释放"
E       AssertionError: 活跃租约必须被释放
E       assert WorktreeLease(lease_id='01M8NMZ1ECYYHRR5GQJQ9K6EA8', bot_id='0123456789ab/a',
E        task_id='01M8NMZ1EC5909N4ASJTMDXETC', path='/tmp/postel-wt', created_at=1796022961.6122324,
E        released_at=None) is None
>       assert final.state == "failed", f"任务必须如实终结，实际 {final.state}"
E       AssertionError: 任务必须如实终结，实际 queued
E       assert 'queued' == 'failed'
>       assert final.state == "failed" and final.error_code == "BUSY", (
E       AssertionError: ('queued', None)
E       assert ('queued' == 'failed'
FAILED tests/test_lease_reclaim.py::test_boot_reclaims_the_lease_a_killed_kernel_left_behind
FAILED tests/test_dispatch.py::test_worktree_failure_before_the_worker_starts_is_visible
FAILED tests/test_dispatch.py::test_lease_conflict_is_visible_and_does_not_wedge_the_bot
```

The end-to-end one is the §1 reproduction, so it fails the way the user experiences it — no
assertion on an internal accessor, just a task that never leaves `queued`:

```text
$ PYTHONPATH=/tmp/c03-prefix/src uv run pytest \
    tests/test_lease_reclaim.py::test_real_kernel_sigkill_then_redispatch_succeeds -q
>       raise RuntimeError(f"任务 {task_id} 在 {timeout}s 内没有终态：{task}")
E       RuntimeError: 任务 01M8NMZ96GWKMWFH8GT501J42C 在 60.0s 内没有终态：
E       {'taskId': '01M8NMZ96GWKMWFH8GT501J42C', 'botId': 'f96309284b15/builder', 'state': 'queued',
E        'prompt': '再派一次', 'baseRef': None, 'createdAt': 1796022969.5523174}
FAILED tests/test_lease_reclaim.py::test_real_kernel_sigkill_then_redispatch_succeeds
```

**Green after the fix** (same tests, no `PYTHONPATH`):

```text
$ uv run pytest tests/test_lease_reclaim.py tests/test_dispatch.py::test_worktree_failure_before_the_worker_starts_is_visible tests/test_dispatch.py::test_lease_conflict_is_visible_and_does_not_wedge_the_bot -v
tests/test_lease_reclaim.py ........                                     [ 80%]
tests/test_dispatch.py ..                                                [100%]

============================== 10 passed in 1.05s ==============================
```

**Reverse injection (09 §2.1)** — restore the old behaviour and the named test must go red:

```text
$ REVERSE_SHOW_RED=1 uv run pytest tests/test_reverse_checks.py -k C03 -s
--- injected: C03 #1：启动期回收不再看内核锁 → 别人的活跃租约被当成孤儿回收 ---
>       assert orch.reclaimed_leases == []
E       AssertionError: assert [WorktreeLeas...22443.275011)] == []
E       Left contains one more item: WorktreeLease(lease_id='01M8NMF78AAXREW2QQQJX82XVA', …
WARNING  postel_studio.orchestrator:orchestrator.py:199 启动期回收了 1 条上一任内核遗留的活跃租约…
1 failed in 0.11s
--- injected: C03 #2：拆掉 queued→failed 边 → 前置失败的任务永远 queued ---
>       assert final.state == "failed", f"任务必须如实终结，实际 {final.state}"
E       AssertionError: 任务必须如实终结，实际 queued
1 failed in 0.09s
--- injected: C03 #3：租约冲突不再翻成 BUSY → 用户拿到 INTERNAL（去报障而不是去等）---
E       AssertionError: ('failed', 'INTERNAL')
E       assert ('failed' == 'failed' and 'INTERNAL' == 'BUSY')
1 failed in 0.11s

12 passed, 152 deselected in 4.04s
```

**Full gate** (`bash scripts/check.sh all`):

```text
=== lint ===
All checks passed!
✅ lint
=== format ===
357 files already formatted
✅ format
=== types ===
Success: no issues found in 217 source files
✅ types
=== test ===
Required test coverage of 60.0% reached. Total coverage: 89.00%
2282 passed, 1 skipped in 280.30s (0:04:40)
✅ test
=== docs ===
✅ 文档门禁通过（md 文件 126 / 内联行号 131 / 内联行号跳过 1 / 模块符号行 1411 / 模块符号跳过 243 / 符号行 18 / 行数表 92 / 链接 795 / 页面 id 1）
✅ docs
=== layers ===
✅ 层依赖门禁通过（104 个模块，104 条登记）
✅ layers
=== codemap ===
✅ 代码与代码地图同时改动
✅ codemap
=== secrets ===
未发现凭据
✅ secrets

质量门禁全部通过
```

## 7. Not done / not verified

- **Not done — `scripts/check-spec-first.py` slice prefixes.** Its whitelist is `S` + wave-1
  `R/G/D/V/U/A/Q`; it does not know the chore prefix `C`, so it reports a violation for this
  branch's `docs(c03):` first commit even though the spec *is* the first commit (same limitation
  C01 and C02 recorded). The guard is a read-before-push command, not part of `check.sh all` or CI;
  widening a gate is not in this slice's write scope. Run it with `--base origin/main~2` to see the
  same verdict C01/C02 saw.
- **Not done — the v9 `worktrees` table's own lease column.** V02's `storage/worktree_store.py`
  keeps `leased_bot_id` on the worktree row; the orchestrator path (`task.dispatch`) does not use
  that store, and reclaiming it would need a second, different "is this orphaned" decision. Left
  alone deliberately: one reclaim path, one invariant.
- **Not done — `--force` reclaims too.** A forced takeover owns the lock, so it reclaims the
  previous kernel's leases. That is what `--force` already promises ("旧进程会写不出状态"), but it
  is worth stating: `--force` now also silently releases leases held by a kernel that is still
  alive. Accepting that is the point of `--force`; a test pins the lock-gate, not the user's intent.
- **Not verified — a second kernel started with `--force` against a *live* one.** The unit tests
  cover "no lock / foreign lock ⇒ no reclaim" and the real-kernel test covers "own lock ⇒ reclaim";
  the forced-takeover-while-live path is exercised only through `test_acquire_lock_overwrites_when_forced`
  (the lock itself), not end to end.
- **Not verified — Windows.** `owns_state_root()` reads the lock payload and compares pgids, which
  is portable, but `pid_alive`/`os.kill` and the whole SIGKILL story are POSIX-shaped; the repo has
  never claimed Windows support for the kernel child processes.
