# D01 · Schema v8 — conversation/runtime tables and the v7 → v8 migration

- **Milestone** M4 · **Deps** P04 (design freeze, merged) · **Priority** P0
- **User path**: an installation built by the shipped M3 kernel (schema **v7**) is opened by the M4
  kernel and gains threads / messages / events / runs / tool-calls / approvals / sessions without
  losing a single row (repos, bots, tasks, worktree leases, candidates all survive); a fresh
  installation is created directly at v8, and every v8 upgrade leaves a **restorable v7 backup**
  behind. A database written by a *newer* kernel is refused, never silently migrated downwards.

This document is the contract for the slice. Field names, constraints and migration semantics
below are fixed once this commit lands (09 §1.1). Open questions are listed in §10.

## 1. Background

The shipped kernel stores state in `state.db` at schema **v7** ([06 §7](../06-data-model.md)):
`repos`, `bots`, `tasks`, `worktree_leases`, `candidates`. M4 replaces the historical ACP agent plumbing with
a native runtime and moves the product to a chat-first information architecture, so the kernel now
has to persist conversations, append-only event logs, runs with checkpoints, tool calls, approval
decisions, sessions and token usage ([16](../16-runtime-design.md) §2/§5/§6/§7).

[18 §3.1](../18-schema-v8.md) is the authoritative table list. The slices that build schema v8 are
D01–D03 ([15 §4 E3](../15-build-plan-70.md)); **D01 owns §3.1 (conversation / runtime)** plus the
`tasks.thread_id` trace column from §2.4. D02 owns the repo/worktree/submission/review tables
(§3.2), D03 owns the `bots` rebuild + tombstones and the remote/identity tables (§2.2, §3.3);
neither may re-create a table that D01 already creates (§4, ruling D1).

## 2. Acceptance criteria

Each criterion is behaviour the user (or the next kernel boot) can observe. Test names map in §7.

| # | Acceptance |
|---|---|
| AC1 | A **v7 database built by the shipped v7 migration code** upgrades on the next open: `user_version` becomes 8 and every pre-existing row in `repos`, `bots`, `tasks`, `worktree_leases`, `candidates` is still there, byte-for-byte in each column (including `NULL`s). `tasks` gains `thread_id`, which is `NULL` for historical rows. `bots` keeps its v7 shape (the rebuild belongs to D03). |
| AC2 | A **fresh install** (no `state.db`) is created directly at v8: the twelve §3.1 tables and the seven indices exist, `foreign_keys=ON` is in force, and **no** v7 backup file is produced (there is no user data to preserve). |
| AC3 | Re-opening any v8 database is a **no-op**: version stays 8, schema and rows are unchanged, no duplicate-object error, no second migration-report row. |
| AC4 | A v8 migration step that fails leaves the database **unchanged**: `user_version` stays 7, no partial v8 table exists, all v7 rows are intact, and the error propagates (the kernel does not boot on a half-migrated database). |
| AC5 | **Crash-point reentrancy**: a database whose v8 objects were committed but whose `user_version` was not advanced (SIGKILL between `COMMIT` and the version write) re-opens successfully, advances to 8, and does not try to re-create objects. |
| AC6 | The **v7 backup** is written before the first v8 DDL to `<state.db>.v7.bak`: openable at `user_version=7`, containing the same rows as the pre-migration database, mode `0600`, written atomically (`.tmp` + rename), and **never overwritten** by a later re-run. Its `sha256` and size are recorded in the migration report row of `audit_log`. A database with no user data (fresh install / in-memory) skips the backup and records that fact instead. |
| AC7 | The constraints are real: `threads` refuses zero or two targets and an unknown `kind`; `runs` refuses an unknown `state`; a second active run for one bot is refused; duplicate `(thread_id, seq)` messages/events and duplicate `(run_id, call_id)` tool calls are refused; foreign keys are enforced (a child row needs its parent, and a bot referenced by a thread cannot be deleted). |
| AC8 | Downgrade is **not attempted**: a database with `user_version > 8` is reported as `fail` by `doctor` (`diagnostics.check_db`) and the kernel never alters it. The documented recovery is restoring the `.v7.bak` (§6). |
| AC9 | `bash scripts/check.sh all` is green, the code map is updated, and `tests/test_reverse_checks.py` registers an injection that turns a named schema test red when a v8 constraint is removed. |

## 3. Scope

**In scope**

- `src/postel_studio/storage/db.py`: `SCHEMA_VERSION = 8`, the v8 migration step, backup +
  migration report, `migrate()` hardening for function steps.
- `tests/test_schema_v8.py` (new), `tests/test_bot_charter.py` (version pin), `tests/test_reverse_checks.py`.
- `docs/codemap/03-modules/storage-db.md`, `docs/codemap/03-modules/README.md`,
  `docs/codemap/01-overview.md`, `docs/codemap/05-change-impact.md`, `docs/codemap/04-capabilities.md`.

**Out of scope (owned by other slices)**

| Doc-18 section | Slice |
|---|---|
| §2.1 `repos` remote columns | D02 |
| §2.2 `bots` rebuild → global identity, `bot_folders` FK | D03 |
| §2.3 `candidates` → `submissions` | D02 |
| §3.2 worktrees / workstreams / submissions / review | D02 |
| §3.3 remote accounts / comment refs | D03 |
| §3.4 `settings` | D04 (protocol slice) |
| §5 RPC methods, events topics, error codes | D04 |
| §6 backup/restore tooling (`D05`) | D05 (this slice creates the backup file only) |

## 4. Key rulings (D1…D10, fixed by this commit)

### D1 — D01 owns doc-18 §3.1 entirely, including folders and groups

`bot_folders`, `chat_groups` and `chat_group_members` are created here even though D03 implements
the folder/group UI. Reason: `threads.group_id` and (later) `bots.folder_id` are foreign keys, and
a migration that creates a child before its parent produces a schema whose FK targets do not exist
— writes then fail with `no such table` at the first insert, far from the migration. Creating the
parent tables in the same step is what makes the FK validation in D8 meaningful. D03 adds the
`bots` rebuild and the remote tables only; it must **not** re-create these three tables.

### D2 — The twelve new tables and their columns are exactly those in §5

Names, order and types follow [18 §3.1](../18-schema-v8.md) verbatim. Where doc 18 names a column
but not its nullability, the repo's existing conventions apply: surrogate identity and timestamp
columns every writer must supply are `NOT NULL`; ordering columns default to `0`; everything else
is nullable, meaning "not set / not known". The doc's explicit `CHECK` / `UNIQUE` / partial-index
clauses are implemented verbatim.

### D3 — Enumerated states are `CHECK`ed where the doc enumerates them

| Column | Constraint | Why |
|---|---|---|
| `threads.kind` | `IN ('bot','group','repo')` | doc 18 says so explicitly |
| `messages.author_kind` | `IN ('user','bot','system')` | doc 18 spells the three values out |
| `runs.state` | `IN ('queued','running','waiting_approval','done','failed','cancelled','interrupted')` | doc 16 §7 enumerates the states, and the partial unique index in D4 matches **exact strings**: a typo such as `runningg` would silently escape the "one active run per bot" guard. |

Other enumerable columns (`runs.origin`, `approvals.mode` / `decision`, `sessions.state`,
`tool_calls.state`) are **not** constrained here: doc 18 does not give a closed value list for them,
and the protocol slice (D04) is where their vocabularies become contractual. A migration is the
wrong place to invent an enum.

### D4 — `threads` has exactly one target; that check forbids `ON DELETE SET NULL`

`CHECK ((bot_id IS NOT NULL) + (group_id IS NOT NULL) + (repo_id IS NOT NULL) = 1)`.

A foreign key from a thread to its bot / group / repo therefore cannot be `ON DELETE SET NULL`:
nulling one target would immediately violate the one-target check. Consequence, accepted for
D01: **while a thread references a bot, deleting that bot (or a repo, which cascades to its bots in
the shipped v7 shape) is refused by the database.** That is the fail-closed answer — no shipped
code path deletes repos or bots today — and D03 resolves the ownership model by making bots global
and adding tombstones (`bots.deleted_at`). The one-target check deliberately does **not** couple
`kind` to which FK is set (doc 18 lists them as two independent constraints); D04's write layer
enforces that a `kind='bot'` thread is created with `bot_id`.

`chat_group_members` is the one place that uses `ON DELETE CASCADE`: it is a pure join table and a
membership row without its group or bot is meaningless.

### D5 — Uniqueness is expressed as named indices

Doc 18 §4 already names the indices; uniqueness that the table clause also states is created as a
**named** unique index (instead of an anonymous table constraint) so tests and future slices can
address it by name:

| Index | Definition | Doc-18 origin |
|---|---|---|
| `threads_kind_last_message` | `threads (kind, last_message_at DESC)` | §4 |
| `messages_thread_seq` | UNIQUE `messages (thread_id, seq)` | §3.1 + §4 |
| `events_thread_seq` | UNIQUE `events (thread_id, seq)` | §3.1 + §4 |
| `events_run` | `events (run_id)` | §4 |
| `runs_state` | `runs (state)` | §4 |
| `runs_active_per_bot` | UNIQUE `runs (bot_id) WHERE state IN ('queued','running','waiting_approval')` | §3.1 + §4 |
| `tool_calls_run_call` | UNIQUE `tool_calls (run_id, call_id)` | §3.1 |

Indices for tables that do not exist yet (`worktrees`, `submissions`, `remote_comment_refs`,
`bots(deleted_at)`) belong to D02/D03 and are out of scope.

### D6 — v8 is a **function** migration step with an explicit transaction

`_MIGRATIONS[7]` is `_migrate_to_v8(conn)`, not a SQL string. Two measured facts force this:

1. `migrate()` runs SQL-string steps through `conn.executescript`, which **commits before running**
   and keeps `sqlite3`'s legacy autocommit semantics: the statements are not atomic. v8 creates
   twelve tables and seven indices; a failure halfway would leave a half schema that the "object
   already exists" recovery would then mis-read as a finished step.
2. Python's `sqlite3` legacy isolation mode opens an *implicit* transaction before DML only, **not**
   before DDL, so even calling `conn.execute("CREATE TABLE …")` in a loop inside `with conn:`
   autocommits each statement. The migration therefore issues its own
   `BEGIN IMMEDIATE … COMMIT` and rolls back on any failure (same technique as the v7 rebuild).

Reentrancy is a **postcondition check**, not "ignore already exists": the step first verifies that
all twelve tables, seven indices and `tasks.thread_id` exist. If they do, the step returns
immediately. That is the SIGKILL window between the DDL commit and `PRAGMA user_version = 8`.

Because a function step owns its transaction, the generic *"already exists → advance the version"*
recovery in `migrate()` is now scoped to SQL-string steps only. For a function step an
`OperationalError` means the step rolled itself back, so swallowing it and advancing `user_version`
would mark a half-migrated database as done; `migrate()` re-raises instead.

### D7 — Backup: `<state.db>.v7.bak`, first run wins, written atomically

Before the first v8 DDL the step copies the database (SQLite backup API, so WAL content is
included) into `<state.db>.v7.bak`:

- **atomic**: a `.v7.bak.tmp` is written and then renamed, so a crash cannot leave a truncated file
  that a later run would trust;
- **first run wins**: an existing `.v7.bak` is never overwritten. The crash-point window of D6
  re-enters this step *after* the DDL commit; overwriting there would replace the pristine v7
  snapshot with an already-migrated database and destroy the only restore point;
- mode `0600` (the backup contains the same user data as `state.db`, 05 §4.1);
- skipped when there is nothing to preserve: an in-memory database, or a database whose
  `repos` / `bots` / `tasks` / `worktree_leases` / `candidates` tables are all empty (a fresh
  install).

The backup's file name, size and `sha256` are written to the migration report (D8).

### D8 — The migration report is an `audit_log` row, and FK validation is structural

On success the step inserts one `audit_log` row: `actor='migration'`, `action='schema.migrate'`,
`subject='v7->v8'`, `payload_json` = `{"from_version": 7, "to_version": 8, "tables": [...],
"backup": {"path": …, "size": …, "sha256": …} | null}`, `audit_id='schema.migrate.v8'`.

Foreign keys are validated twice before `COMMIT`:

1. **structurally** — for every FK declared by a v8 table, the referenced parent table must exist
   in `sqlite_master`. This catches a migration whose DDL references a table that D01/D02/D03
   forgot to create: an *empty* child table makes `PRAGMA foreign_key_check` silently return zero
   rows (measured), so the pragma alone would be vacuous here.
2. **row-level** — `PRAGMA foreign_key_check` over the whole database, which catches a corrupted
   legacy database before it is carried into v8.

Either failure raises inside the transaction, so the database stays v7 (AC4).

### D9 — Downgrade is refused, not implemented; the safety net is the backup

The kernel has no down-migration and this slice does not add one (repo convention: migrations are
append-only, 06 §7). A newer-schema database is reported as `fail` by `doctor`
(`diagnostics.check_db`, already shipped and tested): the message names the version and tells the
user to upgrade the app. The documented manual recovery for a user who must go back to the M3
kernel is §6's restore command: stop the kernel, move the v8 `state.db` aside, copy `.v7.bak` back.
The restore **works because the backup is a genuine v7 database** — that property is tested (AC6),
not assumed.

### D10 — Future slices extend v8 or append v9; they do not rewrite history

D02/D03 add objects after this slice merges. Until v8 ships in a release, extending `_MIGRATIONS[7]`
is allowed (no user database has re-run it), but every addition must keep D6's transaction and D8's
validation intact and register its indices in `_V8_INDICES`. After the first release of v8 the step
is history and later objects go into a new appended version. This is recorded as an open question
for the wave-1 lead (§10).

## 5. Schema (authoritative DDL)

This is the exact DDL the migration executes, in this order (single statement per `execute` call;
`approvals` is the one forward reference — SQLite accepts a `REFERENCES` to a table created later
in the same transaction, and D8 validates that the parent exists before commit).

```sql
CREATE TABLE bot_folders (
    bot_folder_id TEXT PRIMARY KEY,
    name          TEXT NOT NULL,
    position      INTEGER NOT NULL DEFAULT 0,
    created_at    REAL NOT NULL
);

CREATE TABLE chat_groups (
    chat_group_id TEXT PRIMARY KEY,
    name          TEXT NOT NULL,
    created_at    REAL NOT NULL,
    updated_at    REAL NOT NULL
);

CREATE TABLE chat_group_members (
    chat_group_id TEXT NOT NULL REFERENCES chat_groups(chat_group_id) ON DELETE CASCADE,
    bot_id        TEXT NOT NULL REFERENCES bots(bot_id) ON DELETE CASCADE,
    position      INTEGER NOT NULL DEFAULT 0,
    PRIMARY KEY (chat_group_id, bot_id)
);

CREATE TABLE threads (
    thread_id       TEXT PRIMARY KEY,
    kind            TEXT NOT NULL CHECK (kind IN ('bot', 'group', 'repo')),
    bot_id          TEXT REFERENCES bots(bot_id),
    group_id        TEXT REFERENCES chat_groups(chat_group_id),
    repo_id         TEXT REFERENCES repos(repo_id),
    title           TEXT,
    created_at      REAL NOT NULL,
    updated_at      REAL NOT NULL,
    last_message_at REAL,
    CHECK ((bot_id IS NOT NULL) + (group_id IS NOT NULL) + (repo_id IS NOT NULL) = 1)
);

CREATE TABLE messages (
    message_id   TEXT PRIMARY KEY,
    thread_id    TEXT NOT NULL REFERENCES threads(thread_id),
    seq          INTEGER NOT NULL,
    role         TEXT NOT NULL,
    author_kind  TEXT NOT NULL CHECK (author_kind IN ('user', 'bot', 'system')),
    bot_id       TEXT REFERENCES bots(bot_id),
    body         TEXT NOT NULL,
    content_json TEXT,
    created_at   REAL NOT NULL
);

CREATE TABLE runs (
    run_id          TEXT PRIMARY KEY,
    thread_id       TEXT NOT NULL REFERENCES threads(thread_id),
    bot_id          TEXT NOT NULL REFERENCES bots(bot_id),
    state           TEXT NOT NULL CHECK (state IN ('queued', 'running', 'waiting_approval',
                                                   'done', 'failed', 'cancelled', 'interrupted')),
    origin          TEXT NOT NULL,
    provider        TEXT,
    model           TEXT,
    parent_run_id   TEXT REFERENCES runs(run_id),
    checkpoint_json TEXT,
    error_code      TEXT,
    created_at      REAL NOT NULL,
    started_at      REAL,
    finished_at     REAL
);

CREATE TABLE events (
    event_id     TEXT PRIMARY KEY,
    thread_id    TEXT NOT NULL REFERENCES threads(thread_id),
    seq          INTEGER NOT NULL,
    run_id       TEXT REFERENCES runs(run_id),
    type         TEXT NOT NULL,
    payload_json TEXT NOT NULL,
    created_at   REAL NOT NULL
);

CREATE TABLE tool_calls (
    tool_call_id TEXT PRIMARY KEY,
    run_id       TEXT NOT NULL REFERENCES runs(run_id),
    call_id      TEXT NOT NULL,
    name         TEXT NOT NULL,
    input_json   TEXT NOT NULL,
    result_json  TEXT,
    state        TEXT NOT NULL,
    approval_id  TEXT REFERENCES approvals(approval_id),
    started_at   REAL,
    finished_at  REAL,
    output_bytes INTEGER
);

CREATE TABLE approvals (
    approval_id  TEXT PRIMARY KEY,
    run_id       TEXT NOT NULL REFERENCES runs(run_id),
    tool_call_id TEXT REFERENCES tool_calls(tool_call_id),
    mode         TEXT,
    decision     TEXT,
    rule_id      TEXT,
    requested_at REAL NOT NULL,
    decided_at   REAL,
    decided_by   TEXT
);

CREATE TABLE sessions (
    session_id           TEXT PRIMARY KEY,
    thread_id            TEXT NOT NULL REFERENCES threads(thread_id),
    bot_id               TEXT NOT NULL REFERENCES bots(bot_id),
    state                TEXT,
    transcript_path      TEXT,
    last_checkpoint_json TEXT,
    created_at           REAL NOT NULL,
    updated_at           REAL NOT NULL
);

CREATE TABLE usage (
    usage_id          TEXT PRIMARY KEY,
    run_id            TEXT NOT NULL REFERENCES runs(run_id),
    prompt_tokens     INTEGER NOT NULL DEFAULT 0,
    completion_tokens INTEGER NOT NULL DEFAULT 0,
    cached_tokens     INTEGER NOT NULL DEFAULT 0,
    cost_micros       INTEGER NOT NULL DEFAULT 0,
    created_at        REAL NOT NULL
);

CREATE TABLE audit_log (
    audit_id     TEXT PRIMARY KEY,
    actor        TEXT NOT NULL,
    action       TEXT NOT NULL,
    subject      TEXT,
    payload_json TEXT,
    created_at   REAL NOT NULL
);

CREATE INDEX threads_kind_last_message ON threads (kind, last_message_at DESC);
CREATE UNIQUE INDEX messages_thread_seq ON messages (thread_id, seq);
CREATE UNIQUE INDEX events_thread_seq ON events (thread_id, seq);
CREATE INDEX events_run ON events (run_id);
CREATE INDEX runs_state ON runs (state);
CREATE UNIQUE INDEX runs_active_per_bot ON runs (bot_id)
    WHERE state IN ('queued', 'running', 'waiting_approval');
CREATE UNIQUE INDEX tool_calls_run_call ON tool_calls (run_id, call_id);

ALTER TABLE tasks ADD COLUMN thread_id TEXT REFERENCES threads(thread_id);
```

`tasks.thread_id` is nullable and is **not** back-filled: a historical dispatch has no conversation
to point at, and inventing one would be a lie. New dispatches (D04) write it.

## 6. Recovery / rollback path (documented, not automated)

There is no down-migration (D9). To return to an M3 kernel that only knows v7:

```bash
# 1. stop the kernel (never copy a live SQLite database): Ctrl-C in the terminal running
#    `postel-studio serve`, or SIGTERM the pid recorded in kernel.lock.
# 2. keep the v8 database for forensics, restore the v7 snapshot
mv ~/.postel/state.db ~/.postel/state.db.v8-kept
cp ~/.postel/state.db.v7.bak ~/.postel/state.db
rm -f ~/.postel/state.db-wal ~/.postel/state.db-shm
```

If the backup is missing (fresh install: there was no data to back up) there is nothing to go back
to; the M3 kernel will simply create a new v7 database. This is why AC6 tests that the backup is a
genuine, openable v7 database with the pre-migration rows — the restore path is only as good as
that file.

## 7. Acceptance → test mapping

All tests are real-file SQLite databases under `tmp_path`; nothing is mocked.

| Acceptance | Test |
|---|---|
| AC1 | `tests/test_schema_v8.py::test_v7_database_upgrades_to_v8_and_keeps_every_row` |
| AC2 | `tests/test_schema_v8.py::test_fresh_database_is_created_at_v8_with_all_runtime_tables` |
| AC3 | `tests/test_schema_v8.py::test_reopening_a_v8_database_is_a_no_op` |
| AC4 | `tests/test_schema_v8.py::test_failed_v8_step_leaves_the_v7_database_unchanged` |
| AC5 | `tests/test_schema_v8.py::test_crash_between_v8_commit_and_version_write_is_reentrant` |
| AC6 | `tests/test_schema_v8.py::test_upgrade_leaves_a_restorable_v7_backup_with_a_checksum_report` |
| AC7 | `tests/test_schema_v8.py::test_thread_requires_exactly_one_target` · `test_one_active_run_per_bot` · `test_message_and_event_sequences_and_tool_calls_are_unique` · `test_foreign_keys_are_enforced` |
| AC8 | `tests/test_schema_v8.py::test_newer_schema_is_refused_by_doctor_and_left_untouched` (plus the shipped `tests/test_doctor.py::test_fails_on_newer_schema`) |
| AC9 | `bash scripts/check.sh all`; `tests/test_reverse_checks.py` injections `D01 #1..#3` |

Reverse injections (09 §2.1), each must turn its named test **red** for an assertion reason:

| # | Injected defect | Must turn red |
|---|---|---|
| D01 #1 | drop `runs_active_per_bot` from the v8 DDL | `test_one_active_run_per_bot` |
| D01 #2 | drop the one-target `CHECK` from `threads` | `test_thread_requires_exactly_one_target` |
| D01 #3 | let `migrate()` swallow the failed function step (advance the version) | `test_failed_v8_step_leaves_the_v7_database_unchanged` |

## 8. Executable evidence (commands the author ran)

Every behaviour assertion above has a runnable command. The expected tail is quoted next to the
command; the actual outputs are appended to the PR body (09 §3.4 — numbers are copied from the
command, never from memory).

```bash
# The slice's own acceptance tests (real temp SQLite files).
uv run pytest tests/test_schema_v8.py
# expected: 11 passed

# The two shipped migration tests that the version bump directly touches.
uv run pytest tests/test_bind.py::test_v1_database_upgrades_to_v2_without_rewriting_any_repo_id \
              tests/test_bot_charter.py::test_v6_database_upgrades_to_v7_and_drops_the_dead_charter_rev_column
# expected: 2 passed

# Manual, from-scratch proof of the user path: build a real v7 database with the shipped v7
# migrations, add one repo/bot/task, then open it with the current kernel.
uv run python - <<'PY'
import sqlite3, tempfile
from pathlib import Path
from postel_studio.storage import db

root = Path(tempfile.mkdtemp())
path = root / "state.db"
conn = sqlite3.connect(path)
for migration in db._MIGRATIONS[:7]:
    if isinstance(migration, str):
        conn.executescript(migration)
    else:
        migration(conn)
conn.execute("PRAGMA user_version=7")
conn.execute("INSERT INTO repos VALUES ('deadbeefcafe', ?, NULL, 'main', 1.0, NULL)", (str(root/'repo'),))
conn.execute("INSERT INTO bots VALUES ('deadbeefcafe/b', 'deadbeefcafe', 'b', 'L1', NULL, 2.0)")
conn.execute("INSERT INTO tasks (task_id, bot_id, trigger, prompt, state, created_at)"
             " VALUES ('t1', 'deadbeefcafe/b', 'manual', 'x', 'succeeded', 3.0)")
conn.commit(); conn.close()
conn = db.open_state_db(path)
print("user_version", conn.execute("PRAGMA user_version").fetchone()[0])
print("repos", conn.execute("SELECT COUNT(*) FROM repos").fetchone()[0],
      "bots", conn.execute("SELECT COUNT(*) FROM bots").fetchone()[0],
      "tasks", conn.execute("SELECT COUNT(*) FROM tasks").fetchone()[0])
print("thread_id", conn.execute("SELECT thread_id FROM tasks").fetchone()[0])
print("report", tuple(conn.execute("SELECT actor, action, subject FROM audit_log").fetchone()))
print("backup", sorted(p.name for p in root.iterdir() if p.name.endswith(".bak")))
PY
# expected: user_version 8 / repos 1 bots 1 tasks 1 / thread_id None / report ('migration', 'schema.migrate', 'v7->v8') / backup ['state.db.v7.bak']

# The reverse locks (09 §2.1): each injected defect turns its named test red.
uv run pytest tests/test_reverse_checks.py -k "D01"
# expected: 3 passed

# Quality gates.
bash scripts/check.sh all
# expected tail: 质量门禁全部通过
```

## 9. DoD checklist (09)

- [ ] Spec is the **first commit** of the branch (`docs(d01): …`), branch `feat/d01-schema-v8`, one PR.
- [ ] `bash scripts/check.sh all` green; tail quoted in the PR body.
- [ ] Each new hard constraint has a reverse injection in `tests/test_reverse_checks.py` (D01 #1–#3).
- [ ] Code map updated: `03-modules/storage-db.md` (header line count, symbol table line numbers,
      v8 DDL section, migration rules, test table), `03-modules/README.md` row,
      `01-overview.md` `SCHEMA_VERSION` row, `05-change-impact.md` migration/impact rows.
- [ ] No new module → `scripts/gate-layers.py` unchanged; no `runtime/`, `remote/`, `web/` edits.
- [ ] No new dependency; standard-library `sqlite3` only.
- [ ] Migration failure is rollback-tested (AC4) and the downgrade refusal is documented (D9/§6).

## 10. Open questions / notes for the wave-1 lead

1. **Spec-first guard**: `scripts/check-spec-first.py` only accepts `docs(sN):` + `docs/design/issues/S<N>-*.md`
   (an M1–M3 pattern). This slice's spec is `docs(d01): …` + `D01-schema-v8.md`, which the guard
   would report as a violation even though the ordering rule is followed. The guard is not part of
   CI, so nothing breaks; it needs a `D\d+` pattern once D-slices start landing. Left untouched
   (out of this slice's write scope).
2. **Where D02/D03 schema objects land**: until v8 is released, extending `_MIGRATIONS[7]` keeps one
   migration and one schema version; appending v9/v10 keeps `_MIGRATIONS` append-only but makes the
   final M4 schema version 9/10. Both are viable; D10 states the constraints either way. The lead
   should pick one before D02/D03 merge so their migrations do not collide.
3. **`runs.origin` values**: doc 16 §1 names `user|routine|review|resume`; doc 18 gives the column
   without a value list, so no `CHECK` is created here (D3). D04 should decide whether to add one —
   after release that needs a table rebuild, so deciding in D04 keeps the cost low.
4. **Session uniqueness**: doc 16 §6 says "one active session per thread", but neither doc defines
   session states, so no partial unique index is created in D01. R06/D04 should add it together
   with the session state machine.
