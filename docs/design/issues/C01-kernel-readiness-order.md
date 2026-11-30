# C01 · Kernel readiness order — publish `server.json` only after `state.db` is migrated

- **Type** chore (reliability) · **Size** S · **Branch** `feat/c01-kernel-readiness` ·
  **Depends on** nothing.
- **Write scope**: `src/postel_studio/api/server.py`, `tests/`, `docs/codemap/`, this spec.
  No schema change, no new table, no change to `storage/db.py` or `tests/test_recovery.py`.

**User path**: start the kernel once, `kill -9` it, start it again — the second kernel must boot
against a database that is either untouched or fully migrated. A crash during the first boot must
never hand the next boot a half-migrated `state.db` just because the first kernel had already
announced that it was ready.

## 1. Symptom (the real CI flake)

`tests/test_recovery.py::test_real_kernel_restart_interrupts_half_done_task` failed in CI with
`sqlite3.OperationalError: no such table: worktree_leases`, reproduced ~2/80 locally and green on
re-run. The test starts a real kernel, `SIGKILL`s it, writes rows into the kernel's `state.db`, then
boots a second kernel and asks `task.status`.

The failing table is the first clue that this is **not** an orchestration bug: `worktree_leases` is
created by migration **v4**, and it can only be missing while `PRAGMA user_version` says `>= 4`.

Executable root-cause probe (deterministic; builds the state a `SIGKILL` leaves behind — v1–v3
applied, then the first half of v4, version still 3 — and reopens it):

```console
$ uv run python - <<'EOF'
import sqlite3, tempfile, pathlib
from postel_studio.storage import db as D
tmp = pathlib.Path(tempfile.mkdtemp()); p = tmp / "state.db"
c = sqlite3.connect(p)
for step in D._MIGRATIONS[:3]:            # v1..v3, exactly as a real boot applies them
    c.executescript(step)
c.execute("PRAGMA user_version=3")
c.executescript(D._MIGRATIONS[3].split("CREATE TABLE worktree_leases")[0])  # half of v4
c.commit(); c.close()
print("tables before:", sorted(r[0] for r in sqlite3.connect(p).execute(
    "SELECT name FROM sqlite_master WHERE type='table'")))
D.open_state_db(p)
EOF
tables before: ['bots', 'repos', 'tasks']
sqlite3.OperationalError: no such table: worktree_leases
```

## 2. Root cause (five links, each independently reproducible)

1. `api/server.py::_run` published readiness **before** the database was migrated. The old order was
   `write_token()` + `write_server_info()` → `create_app()`, and the schema migration happens inside
   `create_app()`: every store constructor (`RepoStore`, `BotStore`, `TaskStore`, `LeaseStore`,
   `CandidateStore`) calls the re-entrant `migrate()`.
2. `server.json` is the **only** readiness signal (`02b §2.1`). Consumers (`gateway_util.Kernel`,
   the page, `doctor`) act on it immediately. The recovery harness therefore returned as soon as
   `server.json` appeared and `SIGKILL`ed the first kernel — inside the window where the marker is
   present but the schema is still v0.
3. The legacy migration steps (v1–v6) are not atomic: they run through `conn.executescript()`, which
   commits implicitly and does not wrap the script in a transaction (pitfall `T50`). The kill landed
   between `CREATE TABLE tasks` (plus its two indexes) and `CREATE TABLE worktree_leases`.
4. On the next boot, `migrate()` re-ran v4, hit `table tasks already exists`, and its S17 fallback
   (`U23`) advanced `user_version` — the fallback recognises "this whole step was already applied",
   but cannot distinguish that from **"one big step was applied halfway"**. The rest of the script is
   never executed, yet the version moves on.
5. v10 rebuilds `bots` and counts every child table before/after; `_V10_BOT_CHILD_TABLES` contains
   `worktree_leases`, so the first `SELECT COUNT(*) FROM worktree_leases` raises
   `no such table: worktree_leases` and the kernel never starts again.

Link 3–5 live in `storage/db.py`, which is **out of this slice's write scope** and is registered as
open question `U24` (see §7). Link 1–2 is the reachable window this slice fixes.

## 3. The ordering invariant (D1)

> **D1** — `server.json` MUST NOT exist before `create_app()` has returned, i.e. before every store
> constructor's `migrate()` has committed `state.db` to `SCHEMA_VERSION`. Readiness means "database
> migrated **and** listener bound", not "process is alive".

Exact new order inside `_run` (unchanged outside this block): install signal handlers → `write_token`
→ `_prepare_kernel_log` → **`create_app()` (= migration)** → **`write_server_info()`** → prints →
`uvicorn.Config/Server` → `server.run(sockets=[sock])`. Cleanup in `finally` is unchanged.

Rejected alternative (allowed by the slice brief only if ordering could not be fixed cleanly):
make the marker's consumer "tolerate or repair a half-migrated DB". Rejected because the marker's
consumers include the browser page and `doctor`; repairing a half-migrated schema is a data-layer
operation (needs v1–v6 postconditions, see `U24`) and would let a kernel start on a database it
cannot trust. Ordering is one statement move and removes the reachable entry to the window entirely.

## 4. Decisions

- **D1 — readiness only after migration** (above). Enforced by two tests (§5) and one reverse
  injection.
- **D2 — the marker keeps its meaning, its fields do not change.** No schema change, no new table,
  no new error code, no new flag. `server.json` is still written exactly once per boot, still
  `0600`, still removed in `finally`.
- **D3 — `write_token()` stays before `create_app()`.** The token file is already written before the
  marker in both orders; moving the marker does not change token lifetime/cleanup. (A client that
  sees the marker can always find the token it needs.)
- **D4 — crash-in-migration robustness is a separate slice (`U24`).** This slice removes the window a
  *readiness consumer* can enter. An arbitrary `kill -9`/OOM landing inside a legacy
  `executescript` step can still leave a half-migrated database; that needs postconditions for the
  v1–v6 steps (or explicit transactions), which is `storage/db.py` work.
- **D5 — do not weaken `tests/test_recovery.py`.** The flaky test is unchanged: with D1 its harness
  (`Kernel.__init__` waits for `server.json`) can no longer kill mid-migration, so the same test
  becomes deterministic without any edit.

## 5. Acceptance → test map

| # | Acceptance criterion | Test |
|---|---|---|
| 1 | While the DB cannot be migrated (external write lock), the kernel does **not** publish `server.json`; after the lock is released it migrates, becomes ready, and the DB is at `SCHEMA_VERSION` with all tables | `tests/test_server_boot.py::test_readiness_marker_waits_for_schema_migration` (deterministic; red before the fix) — run by `evidence.py c01` cmd 1 |
| 2 | `create_app()` (and therefore migration) is called before `write_server_info()`, and `state.db` is already `SCHEMA_VERSION` when the marker is written | `tests/test_server_boot.py::test_readiness_marker_is_published_after_create_app` (red before the fix; reverse-injected) — run by `evidence.py c01` cmd 1 |
| 3 | The reverse-injection harness can turn criterion 2 red by restoring the old order | `tests/test_reverse_checks.py` C01 entry → `test_readiness_marker_is_published_after_create_app` — `evidence.py c01` cmd 2 |
| 4 | The regression that exposed the flake keeps passing under repetition | `tests/test_recovery.py::test_real_kernel_restart_interrupts_half_done_task` (unchanged; 20/20, §6) |
| 5 | No lifecycle regression (signals, cleanup, boot, fixed-port restart) | `tests/test_server_boot.py` in full — `evidence.py c01` cmd 1 |
| 6 | Nothing else regressed | `bash scripts/check.sh all` (full suite; not pasted, C07 D8) |

Boundary matrix (states this slice touches, not just the happy path):

| State | Covered by |
|---|---|
| fresh `state.db` (v0 → v10) | criterion 1 (DB starts as an empty locked file) |
| legacy DB that migration must upgrade | existing `test_migration_is_idempotent_when_version_lags`, `test_old_db_migration_is_reentrant` (unchanged) |
| DB write-locked by someone else → migration cannot commit | criterion 1 (the liveness half: after release it must become ready) |
| SIGTERM during the (now longer) startup window | existing `test_interrupted_startup_exits_zero_and_cleans_up`, `test_sigterm_*`, `test_garbage_lock_*` |
| second kernel while first is boot-migrating | single-instance lock, unchanged (criterion 5) |
| stale `server.json` from a previous SIGKILL | `serve()` deletes it before acquiring the lock, unchanged |
| `SIGKILL` **during** migration (arbitrary, not via readiness) | **not fixed** → `U24` |

## 6. Evidence (commands actually run; outputs pasted from the terminal)

**Red before the fix** (baseline `origin/main` + the two new tests only):

```text
$ uv run pytest tests/test_server_boot.py::test_readiness_marker_waits_for_schema_migration \
    tests/test_server_boot.py::test_readiness_marker_is_published_after_create_app -q
E       AssertionError: server.json 先于 state.db 迁移发布（C01）：客户端在这条窗口里 SIGKILL 内核，
下一任内核会读到半套 schema（CI 实测 no such table: worktree_leases）
E       assert not True
tests/test_server_boot.py:392: AssertionError
E       AssertionError: 就绪标记必须是 `create_app()`（内含 schema 迁移）之后的一步（C01），
实际顺序：[('marker', 0), ('create_app', 10)]
2 failed in 0.65s
```

**Green after moving `create_app()` before `write_server_info()`** — re-runnable, no pasted counts
(C07: 见 [`C07`](C07-gate-and-evidence.md) D8；同一棵树上连跑两次摘要逐字节相同，真变了才变):

```bash
uv run python scripts/evidence.py c01
```

```text
evidence · c01 — readiness marker is published after the schema migration
spec: docs/design/issues/C01-kernel-readiness-order.md
registry: scripts/evidence/c01.toml

[1/2] slice-tests — PASS
      21 passed in <t>
[2/2] reverse-injection — PASS
      1 passed in <t>

digest sha256:0e3303ad3c308551 · commands 2 · failed 0
```

`slice-tests` 是 `tests/test_server_boot.py` 整个文件（21 条，含验收 1/2/5 与生命周期回归）；
`reverse-injection` 是下面的 C01 注入。两条都必须 PASS，任一条失败 `evidence.py` 退出码非零。

**The previously flaky regression, 20 consecutive runs (unchanged test; re-run on the rebased tip):**

```text
$ for i in $(seq 1 20); do uv run pytest \
    "tests/test_recovery.py::test_real_kernel_restart_interrupts_half_done_task" \
    -p no:cacheprovider --no-cov -o addopts="" -q | tail -1; done
1: 1 passed in 0.71s     6: 1 passed in 0.71s    11: 1 passed in 0.71s   16: 1 passed in 0.72s
2: 1 passed in 0.70s     7: 1 passed in 0.71s    12: 1 passed in 0.71s   17: 1 passed in 0.71s
3: 1 passed in 0.71s     8: 1 passed in 0.72s    13: 1 passed in 0.71s   18: 1 passed in 0.70s
4: 1 passed in 0.70s     9: 1 passed in 0.71s    14: 1 passed in 0.70s   19: 1 passed in 0.70s
5: 1 passed in 0.72s    10: 1 passed in 0.71s    15: 1 passed in 0.71s   20: 1 passed in 0.70s
```

**Reverse injection (C01 entry in `tests/test_reverse_checks.py`):**

```text
$ REVERSE_SHOW_RED=1 uv run pytest tests/test_reverse_checks.py -q -k C01 -s
--- injected: C01：就绪标记恢复成「先发布、后迁移」（窗口回来：标记已在、schema 还是 v0） ---
E       AssertionError: 就绪标记必须是 `create_app()`（内含 schema 迁移）之后的一步（C01），
实际顺序：[('marker', 0), ('create_app', 10), ('marker', 10)]
tests/test_server_boot.py:453: AssertionError
1 passed in 0.40s
```

**Full gates**: `bash scripts/check.sh all` must print `质量门禁全部通过`. The counts, coverage
percentage and timings are deliberately **not** pasted here (C07 D8) — they move on every rebase and
carrying them in this file produced "refresh the evidence" commits with no product change. Re-run it;
the digest above is the part that is stable enough to cite.

## 7. Not done / not verified

- **Not done — migration robustness for arbitrary crashes** (`U24`): a `SIGKILL` that lands *inside*
  a legacy `executescript` step (not via a readiness consumer) can still leave a half-migrated
  `state.db`, and `migrate()`'s "already exists → advance" fallback can still mislabel it. This is
  recorded in `06-pitfalls U24` with a proposed fix (postconditions for v1–v6, or explicit
  transactions) and a due slice. It is out of C01's write scope.
- **Not verified — pre-fix flake rate in this worktree.** The flake is a race (~2/80 in CI); we did
  not re-run the baseline 80× to re-measure it. The red evidence above is the deterministic
  reproduction instead (external write lock), which does not depend on kill timing.
- **Not done — `02b-protocol.md` wording.** §2.1 already says the kernel writes `server.json` at
  startup; the invariant in §3 makes that sentence true rather than changing it, so no design-doc
  edit. The contract is indexed in `docs/codemap/04-capabilities.md` (C1) and `01-overview §4`.
- **Not done — `scripts/check-spec-first.py` slice prefixes.** Its whitelist is
  `S` + wave-1 `R/G/D/V/U/Q` (with an optional lowercase slice suffix); it does not know a chore
  prefix `C`, so it reports a violation for this branch's `docs(c01):` first commit even though the
  spec *is* the first commit. The guard is a read-before-push command, not part of `check.sh all` or
  CI. Widening a gate is not in this slice's write scope — flagging it instead of silently editing
  the gate.

## 8. Contract summary

- New / changed fields: **none**.
- Error codes: **none** (no new code, no changed code).
- DOM ids: **none** (no page change).
- New hard constraint: `server.json` must postdate `create_app()`'s `migrate()` (D1) — reverse
  injection added for it (`09 §2.1`).
