# 18 · Schema v8 and protocol addendum (P04)

**Status:** design freeze draft, 2026-11-30. Single-user SQLite (no Postgres). Builds on the shipped
schema **v7** (`storage/db.py`): `repos`, `bots`, `tasks`, `worktree_leases`, `candidates`.
Slices D01–D06 in [15](15-build-plan-70.md).

## 1. Principles for v8

1. **Additive first.** New domains get new tables. Two existing tables must change shape:
   `bots` (become global, not repo-bound, per the chat-first IA) and `candidates` (superseded by
   submissions). Both are rebuilt with explicit column lists, not `SELECT *`.
2. **No user-data loss.** `bots` rows are preserved (repo binding becomes nullable legacy
   `origin_repo_id`); `candidates` rows are migrated into `submissions` and the old table stays
   read-only for history.
3. **One migration, re-entrant.** v8 runs in a single transaction per step, backs up the DB first,
   and is safe to re-run after a crash (each step checks its postcondition).
4. **SQLite ≥ 3.15 only** (no `ALTER TABLE DROP COLUMN`); table rebuild + column add only.
5. **Events are append-only.** `events.seq` is per thread, assigned inside the write transaction.

## 2. Existing tables that change

### 2.1 `repos` (add columns, no rebuild)

`remote_kind TEXT NOT NULL DEFAULT 'local'` (`local|github`),
`remote_owner TEXT`, `remote_name TEXT`, `remote_id TEXT`, `default_remote_branch TEXT`,
`review_policy TEXT NOT NULL DEFAULT 'auto'`, `protected_paths_json TEXT NOT NULL DEFAULT '[]'`,
`updated_at REAL`. `path` remains unique; `origin_url`/`origin_hash` stay. Existing rows become
`remote_kind='local'` with default protected paths applied at read time when `protected_paths_json`
is `[]`.

### 2.2 `bots` (rebuild → global identity)

New shape:

| Column | Type / constraint |
|---|---|
| `bot_id` | TEXT PK |
| `name` | TEXT NOT NULL, unique case-insensitive (`UNIQUE INDEX bots_name_nocase`) |
| `folder_id` | TEXT REFERENCES `bot_folders(folder_id)` ON DELETE SET NULL |
| `origin_repo_id` | TEXT REFERENCES `repos(repo_id)` ON DELETE SET NULL — legacy hint only |
| `color` | TEXT NOT NULL DEFAULT '#6A6BF5' |
| `avatar_seed` | TEXT |
| `provider` | TEXT, `model` TEXT |
| `permission` | TEXT NOT NULL DEFAULT 'L1' |
| `approval_mode` | TEXT NOT NULL DEFAULT 'ask' (`never|auto|ask`) |
| `deleted_at` | REAL NULL (tombstone; renderer includes deleted bots, roster excludes) |
| `created_at` | REAL NOT NULL |

Migration: copy `(bot_id, name, permission, agent_kind, created_at, repo_id)`; `origin_repo_id =
repo_id`; duplicate names across repos get a suffix (`name`, `name (2)`, …) in deterministic order,
logged in the migration report. `agent_kind` is folded into the `provider`/`model` pair (old ACP-era kind
maps to `provider='acp-legacy'`, model NULL, readable history only).

#### Amendment (D04a, 2026-11-30): id shape and the permission boundary

Two state decisions D03 deferred are now contractual ([D04a](issues/D04a-state-normalization.md)):

- **New Bot ids** are `bot_` + uppercase ULID (`bot_01J8Z3K4M5N6P7Q8R9S0T1V2W3`); ids written by
  the v10 migration stay the legacy `{repo_id}/{name}` strings **verbatim**. The column is opaque
  and never reused; `deleted_at` keeps the tombstoned name occupied.
- **`permission` stays CHECK-free** (same reason as v3: the ladder is `domain/models.py`'s
  `Permission`). The domain boundary freezes the M4 **create** set to `L1|L2|L2+`, refuses
  `L0|L3|L4` with `NOT_SUPPORTED` and anything else with `INVALID_PARAMS` (both already in
  07 §1.3); the **update** path additionally accepts `L0` so legacy Bots stay editable. No new
  error code. A later appended step may add a CHECK once the vocabulary is provably stable.

### 2.3 `candidates` → `submissions`

New `submissions` table (below). Migration copies each candidate:
`state` mapping `proposed|pending → open`, `approved → accepted`, `rejected → rejected`,
`merged → merged`; `branch`, `base_sha`, `head_sha`, diff stats, `created_at` preserved; `title` =
branch, `body` = empty. `candidates` is then frozen: new writes go to `submissions`, reads of old
rows remain possible through a view or direct table. `candidates.candidate_id` is recorded on the
submission as `legacy_candidate_id`.

### 2.3.1 Amendment (D02, 2026-11-30): the vocabulary M3 actually wrote

The mapping above is the contract this document intended, but **the shipped M3 kernel never wrote
`proposed`, `pending` or `merged`**: `REVIEW_STATES` in `domain/models.py` is
`local_only | pushed | pr_open | approved | rejected` (and `REVIEW_TRANSITIONS` only moves between
those). A migration that followed the paragraph above alone would leave every real `local_only` /
`pushed` / `pr_open` candidate without a target state — history silently lost behind a green
migration.

The v9 migration (D02, ruling D6 in
[D02-repo-schema](issues/D02-repo-schema.md)) therefore maps the **union** of both vocabularies:

| `candidates.review_state` | `submissions.state` | why |
|---|---|---|
| `proposed`, `pending`, `local_only`, `pushed` | `open` | review not started / local work only (doc 18's vocabulary + M3's two pre-PR states) |
| `pr_open` | `in_review` | a pull request is open ⇒ review is in progress |
| `approved` | `accepted` | doc 18 |
| `rejected` | `rejected` | doc 18 |
| `merged` | `merged` | doc 18 |
| anything else | `abandoned` | fail-safe: not an active submission; the distinct values are recorded in the migration report's `unmapped` list |

`candidates` itself stays **byte-for-byte frozen** as the paragraph above requires: the migration
copies, never rewrites it, the one-to-one link is `submissions.legacy_candidate_id`, and a count
guard aborts the upgrade if a copy join would drop a row. The original state of every historical
candidate can always be read back from the untouched table.

### 2.4 `tasks`, `worktree_leases`

Kept as-is for the dispatch queue and historical checkout leases. New work uses `runs` and
`worktrees`; `tasks` gains `thread_id TEXT REFERENCES threads(thread_id)` (nullable) so a dispatch
can be traced to its conversation. `worktree_leases` is legacy audit only after v8.

## 3. New tables

### 3.1 Conversation / runtime

- `bot_folders(bot_folder_id PK, name, position INTEGER, created_at)`.
- `chat_groups(chat_group_id PK, name, created_at, updated_at)`.
- `chat_group_members(chat_group_id FK, bot_id FK, position, PRIMARY KEY(group_id, bot_id))`.
- `threads(thread_id PK, kind TEXT NOT NULL CHECK(kind IN ('bot','group','repo')), bot_id FK,
  group_id FK, repo_id FK, title, created_at, updated_at, last_message_at, CHECK(one target))`.
- `messages(message_id PK, thread_id FK, seq INTEGER NOT NULL, role TEXT NOT NULL,
  author_kind TEXT NOT NULL ('user|bot|system'), bot_id FK NULL, body TEXT NOT NULL,
  content_json TEXT, created_at, UNIQUE(thread_id, seq))`.
- `events(event_id PK, thread_id FK, seq INTEGER NOT NULL, run_id FK NULL, type TEXT NOT NULL,
  payload_json TEXT NOT NULL, created_at, UNIQUE(thread_id, seq))`.
- `runs(run_id PK, thread_id FK, bot_id FK, state TEXT NOT NULL, origin TEXT NOT NULL,
  provider TEXT, model TEXT, parent_run_id FK NULL, checkpoint_json TEXT, error_code TEXT,
  created_at, started_at, finished_at)`.
  States: `queued|running|waiting_approval|done|failed|cancelled|interrupted`.
  Partial unique index: one active run per bot (`WHERE state IN ('queued','running','waiting_approval')`).
- `tool_calls(tool_call_id PK, run_id FK, call_id TEXT NOT NULL, name TEXT NOT NULL,
  input_json TEXT NOT NULL, result_json TEXT, state TEXT NOT NULL, approval_id FK NULL,
  started_at, finished_at, output_bytes INTEGER, UNIQUE(run_id, call_id))`.
- `approvals(approval_id PK, run_id FK, tool_call_id FK, mode TEXT, decision TEXT,
  rule_id TEXT, requested_at, decided_at, decided_by TEXT)`.
- `sessions(session_id PK, thread_id FK, bot_id FK, state TEXT, transcript_path TEXT,
  last_checkpoint_json TEXT, created_at, updated_at)`.
- `usage(usage_id PK, run_id FK, prompt_tokens INTEGER, completion_tokens INTEGER,
  cached_tokens INTEGER, cost_micros INTEGER, created_at)`.
- `audit_log(audit_id PK, actor TEXT, action TEXT, subject TEXT, payload_json TEXT, created_at)`.

### 3.2 Repos / worktrees / submissions / review

- `worktrees(worktree_id PK, repo_id FK, bot_id FK, path TEXT NOT NULL, branch TEXT,
  base_sha TEXT, state TEXT NOT NULL ('absent|ready|dirty|leased|released'),
  lease_run_id FK NULL, created_at, updated_at, UNIQUE(repo_id, bot_id))`.
- `workstreams(workstream_id PK, repo_id FK, bot_id FK, branch TEXT NOT NULL,
  base_sha TEXT NOT NULL, state TEXT NOT NULL ('active|abandoned|merged'),
  created_at, updated_at, UNIQUE(repo_id, branch))`.
- `submissions(submission_id PK, repo_id FK, workstream_id FK, bot_id FK, head_sha TEXT NOT NULL,
  base_sha TEXT NOT NULL, title TEXT NOT NULL, body TEXT, state TEXT NOT NULL,
  legacy_candidate_id TEXT, created_at, updated_at)`.
  States: `open|in_review|changes_requested|accepted|merged|rejected|abandoned`.
- `review_rounds(round_id PK, submission_id FK, round_no INTEGER NOT NULL, state TEXT NOT NULL,
  reviewer_bot_id FK, started_at, finished_at, decision TEXT, UNIQUE(submission_id, round_no))`.
- `review_comments(comment_id PK, round_id FK, path TEXT, line INTEGER, body TEXT NOT NULL,
  author_kind TEXT NOT NULL, bot_id FK NULL, severity TEXT, created_at)`.
- `review_decisions(decision_id PK, round_id FK, decision TEXT NOT NULL, body TEXT,
  decided_by TEXT NOT NULL, created_at)`.

#### Amendment (D04a, 2026-11-30): the two review vocabularies D02 left open

D02 D3 left `review_rounds.state` and `review_decisions.decision` unconstrained because doc 18 gave
no value list, deferring the vocabulary to D04. D04a freezes both as **domain constants** (no
rebuild, no CHECK — a migration is the wrong place to invent an enum):

| Column | Closed set | Lifecycle |
|---|---|---|
| `review_rounds.state` | `open`, `decided`, `abandoned` | `open → decided` on a decision; `open → abandoned` when the submission is abandoned/integrated before a decision; `decided`/`abandoned` are terminal |
| `review_decisions.decision` | `accepted`, `changes_requested`, `rejected` | deliberately the **submission target states** of doc 19 §3, so no second translation table exists |

Cross-column invariant enforced by the write path (`storage/db.py:ReviewStore`), not by a CHECK:
`state='decided'` ⇔ `decision IS NOT NULL` and `finished_at IS NOT NULL`; `open`/`abandoned` carry
no decision; one round can be decided once. Values outside the sets are refused with
`INVALID_PARAMS`, before any row is written.

### 3.3 Remote / identity

- `remote_accounts(account_id PK, platform TEXT NOT NULL, login TEXT NOT NULL, display_name TEXT,
  avatar_url TEXT, scopes TEXT, token_ref TEXT NOT NULL, created_at, last_used_at,
  UNIQUE(platform, login))`.
- `remote_comment_refs(ref_id PK, account_id FK, repo_id FK, platform_comment_id TEXT NOT NULL,
  thread_id FK, run_id FK, body_hash TEXT NOT NULL, trusted INTEGER NOT NULL DEFAULT 0,
  created_at, UNIQUE(account_id, platform_comment_id))`.
- Secrets themselves never live in SQLite rows; `token_ref` points into the local vault (doc 17).

#### Amendment (D04a, 2026-11-30): `token_ref` is the vault entry name

D04a migrates G02's token-free `account.json` onto `remote_accounts` as a mirror
([D04a](issues/D04a-state-normalization.md) D5). The reference shape is fixed:

- `token_ref` is the **vault entry name itself** (`github.access_token`), the exact key
  `security/vault.py:Vault.get` accepts — no `vault://` scheme until a second platform needs one.
- `account_id` is deterministic (`acct_` + `sha256("github\0" + login)[:24]`) so the startup
  migration is idempotent; `UNIQUE(platform, login)` remains the real guard.
- `avatar_url`/`last_used_at` stay `NULL` (not in the token-free JSON / not knowable by a
  migration). `auth_kind`/`expires_at`/`client_id`/`platform_id` are **not representable** in v10
  and stay in the JSON file, which the migration never deletes or rewrites; a later appended step
  may add an expiry column if D04 needs it.
- The migration is a mirror, not a cut-over: G02's file remains the runtime truth until D04
  switches the read path, so a corrupt/partial file fails closed (`LegacyAccountError`, no write)
  instead of being silently reset.

### 3.4 Settings

`settings(key TEXT PK, value_json TEXT NOT NULL, updated_at)`; the existing file-based config remains
the source for bootstrap values, DB wins after first launch.

## 4. Indices (minimum)

`messages(thread_id, seq)` unique; `events(thread_id, seq)` unique; `events(run_id)`;
`runs(state)`; partial `runs_active_per_bot`; `threads(kind, last_message_at DESC)`;
`worktrees(repo_id, bot_id)` unique; `worktrees(lease_run_id)`; `workstreams(repo_id, branch)`
unique; `submissions(repo_id, state, updated_at DESC)`; `review_rounds(submission_id, round_no)`
unique; `remote_comment_refs(platform_comment_id)`; `bots(deleted_at)`.

## 5. Protocol addendum (D04)

RPC methods (names follow the existing `api/*` style; one method = one PRP/domain operation):

| Group | Methods |
|---|---|
| bots/folders/groups | `bot.list/get/create/update/delete`, `folder.list/create/rename/delete`, `group.list/get/create/update/delete`, `group.members.add/remove` |
| threads/messages | `thread.list/get/create`, `thread.messages`, `thread.read`, `thread.send`, `thread.interrupt`, `thread.subscribe` (events) |
| runtime | `run.status`, `run.approve`, `run.cancel`, `run.retry`, `session.get`, `model.list` |
| repos | `repo.list/get/bind/unbind/update`, `repo.tree/readme/commits/branches` |
| worktrees/workstreams | `worktree.list/get/acquire/release/reset`, `workstream.list/get/allocate/abandon` |
| submissions/review | `submission.list/get/create`, `submission.diff`, `review.start/comment/decide`, `submission.integrate` |
| remote | `remote.account.list/connect/disconnect`, `remote.pr.list/get/create`, `remote.comment.post` |
| settings | `settings.get/set` |

Events reuse the existing envelope; new topics: `run.*`, `thread.message.*`, `agent.tool.*`,
`approval.*`, `workspace.*`, `submission.*`, `remote.*`. Error codes reuse `07 §1.3`; new codes
(`RUN_BUSY`, `WORKTREE_DIRTY`, `PROTECTED_PATH`, `REVIEW_PENDING`, `REMOTE_AUTH`) must be added to
the contract table in the same slice. Caps: page size ≤ 100, message body ≤ 200k chars, tool output
≤ 1 MiB per call, max 10 mentions per message.

#### Amendment (D04, 2026-11-30): what D04 actually ships

The table above is the full M4 surface; D04 ships its **core** and the rest is deferred to D04b
(plan amendment 2026-11-30, wave 2). Frozen by the D04 spec
([D04-rpc-core](issues/D04-rpc-core.md)) and listed method-by-method with payloads in
[07 §4.14](07-api-contract.md#414-d04-rpc-core方法--事件--caps全部为新增行):

- **Shipped by D04**: bots, folders, groups, threads/messages, runs (status/cancel/retry/approve),
  session.get, model.list, repo (get/bind/unbind/update/tree/readme/commits; `repo.list`,
  `repo.branches`, `repo.diff` stay the shipped S3–S5 handlers), remote account/PR/comment,
  settings. Events `run.*`, `thread.message.*`, `agent.tool.*`, `approval.*`, `workspace.*`,
  `remote.*`.
- **Already shipped before D04 (unchanged)**: `worktree.list/get?` — `worktree.acquire`,
  `worktree.list`, `worktree.release` are S7's; D04b adds `worktree.get` / `worktree.reset`.
- **Deferred to D04b**: `worktree.get/reset`, `workstream.*`, `submission.*`, `review.*` (V02–V05
  services do not exist yet; D04 registers **no** placeholder — they answer `UNKNOWN_METHOD`).
- **New error codes are exactly two**: `RUN_BUSY` and `REMOTE_AUTH`. The other three names in the
  sentence above (`WORKTREE_DIRTY`, `PROTECTED_PATH`, `REVIEW_PENDING`) stay **unregistered** until
  the slices that need them land in the same PR as their contract row.
- **`run.approve`** is wired to R05's merged `InMemoryApprovalPark` (D04 owns the frame↔park
  channel: decision validation, cross-thread decision on the executor's loop, `approvals` row
  persistence, `approval.resolved`, `waiting_approval ↔ running`). The gate itself stays R05's;
  D04 adds no approval rule and no decision shortcut.

#### Amendment (D04b, 2026-11-30): the deferred groups ship, and the schema stays v10

D04b registers the four groups this section left deferred (`worktree.get/reset`,
`workstream.*`, `submission.*`, `review.*`) plus the events read frame
([D04b spec](issues/D04b-rpc-groups.md); payloads in
[07 §4.14.3](07-api-contract.md#4143-d04b-追加deferred-四组--threadevents--两个-settings-消费者全部为新增行)).
**No migration.** Every row the new methods read or write already exists in v10:

| Method group | Tables read/written (all v9/v10) |
|---|---|
| `thread.events` | `events` (read only) |
| `worktree.get/reset`, `acquire{purpose:"fix"}` | `worktrees` (V02's store) + `workstreams` (read) + git's own registry for the fix checkout |
| `workstream.*` | `workstreams`, plus `repos`/`bots` (read) |
| `submission.*`, `review.*` | `submissions`, `review_rounds`, `review_comments`, `review_decisions`, `audit_log` (the round ledger) |
| `submission.integrate` | `audit_log` (the integration ledger) + `submissions`/`workstreams` state |

Two questions D02/V02 left for this slice, answered **without** a new version:

- **V02 Q1 (does the second/fix checkout need a `purpose`/`workstream_id` column?)** — **No.** The
  fix checkout is derivable from git's linked-worktree registry (V02's `checkouts()`), which is what
  `worktree.get` returns; a column would duplicate a fact git already owns and would need a backfill
  for every existing checkout. `worktrees.UNIQUE(repo_id, bot_id)` therefore stays the row key.
- **V04 Q3 (no per-round `head_sha` column)** — unchanged: the round head stays in `audit_log`, and
  `submission.get`/`submission.diff` mark it as derived (`RoundRecord.head_sha` may be `None`, and
  the diff then answers `available:false` + a fixed `reason` rather than guessing).

So the final M4 schema version remains **10** (§6.1), and the next slice that genuinely needs a
column appends v11 with the same discipline (its own transaction, a previous-version backup first, a
re-entrant postcondition, one `audit_log` report).

## 6. Migration plan (v7 → v8)

1. Backup `state.db` to `state.db.v7.bak` (checksum + size recorded in audit).
2. Create new tables (3.x) and indices; add `repos`/`tasks` columns.
3. Rebuild `bots` (global shape; name dedupe report).
4. Copy `candidates` → `submissions` with state mapping; leave `candidates` intact.
5. Create a default bot folder for existing bots? No — bots with no folder render at the root of the
   Bots rail; folders are optional.
6. Set `user_version = 8`; validate foreign keys; write migration report.
7. Rollback on any error; on success keep the backup for one release.

Acceptance: v7 fixture upgrades with bots/tasks/candidates intact; a downgrade attempt refuses
cleanly (`diagnostics.py` already guards newer schema); re-running v8 is a no-op.

### 6.1 Amendment (D02, 2026-11-30): one step per slice, append-only

Steps 1–7 above are the **D01** step (v7 → v8) and stay as written: a database that ran it is
history and the step is never edited again. The wave-1 lead's ruling on D01 Q2 is that the
remaining M4 schema slices **append new versions** instead of extending `_MIGRATIONS[7]`:

| Slice | Version | Objects |
|---|---|---|
| D01 (merged) | **v8** | §3.1 conversation/runtime tables + `tasks.thread_id` |
| D02 | **v9** | §2.1 `repos` remote/review columns, §2.3 `candidates → submissions`, §3.2 worktrees/workstreams/submissions/review; backup `<state.db>.v8.bak` |
| D03 | **v10** | §2.2 `bots` rebuild + tombstones, §3.3 remote/identity tables |
| D08 | **v11** | model providers + models (`providers` / `provider_models`, issue #124); backup `<state.db>.v10.bak` |
| D09 | **v12** | `bots.role` (`manager` / `worker`, orthogonal to `permission`, issue #128); backup `<state.db>.v11.bak` |

The M4 wave closed at **v10**; D08 (issue #124, the settings 模型 panel) appends **v11** with the
same contract. Each appended step repeats the contract of v8: its own
`BEGIN IMMEDIATE` transaction (function step), a re-entrant postcondition, a previous-version
backup written first (`.v8.bak` for v9, `.v9.bak` for v10) that is never overwritten, structural
FK validation plus `PRAGMA foreign_key_check`, and one `audit_log` migration report. Append-only
means: never rewrite or reorder a merged step, never reuse a version number, and never edit the
DDL or constraints of an older step — a later slice that needs a different shape adds a new step.
Slice-specific rulings for v9 live in
[D02-repo-schema](issues/D02-repo-schema.md).

#### Amendment (D08, 2026-12-02): v11 — provider/model persistence

`providers(provider_id PK, display_name, protocol, base_url, api_key_ref, created_at, updated_at)`
and `provider_models(provider_id FK, model_id, display_name, context_window, max_output_tokens,
input_types, reasoning, created_at, PK(provider_id, model_id))`. **No plaintext key column exists**:
`api_key_ref` names an entry in the G02 vault, exactly like `remote_accounts.token_ref`. The step
only creates tables (no rebuild, no data copy), so it needs no FK suspension; it keeps the v10
discipline of `.v10.bak` first, `BEGIN IMMEDIATE`, a re-entrant postcondition and one report
(`schema.migrate.v11`, subject `v10->v11`). Contract:
[D08-provider-models](issues/D08-provider-models.md).

#### Amendment (D09, 2026-12-02): v12 — `bots.role`

One additive column on an existing table:

```sql
ALTER TABLE bots ADD COLUMN role TEXT NOT NULL DEFAULT 'worker'
    CHECK (role IN ('manager', 'worker'))
```

- **No rebuild.** D03 rebuilt `bots` because keys, uniqueness and the column set changed together;
  here there is one column with a constant default and nothing to copy. Rebuilding would suspend
  the foreign keys of twelve child tables for no data movement.
- **The closed set is a real `CHECK`**, proved by a migration test that inserts `'boss'` and
  expects `sqlite3.IntegrityError`.
- **Backfill is the `DEFAULT`**: every pre-v12 row reads back `worker` (D09 D4: a manager is an
  explicit promotion). The report records the bot count.
- Discipline copied from v11: `.v11.bak` first (first-run-wins, atomic, `0600`), own
  `BEGIN IMMEDIATE`, re-entrant postcondition, `PRAGMA foreign_key_check`, one report
  (`schema.migrate.v12`, subject `v11->v12`). Contract:
  [D09-bot-roles](issues/D09-bot-roles.md).

#### Amendment (V09, 2026-12-02): v13 — the workspace/worktree split (issue #127)

Three tables, three indices, one dropped index and one column. The DDL is reproduced verbatim from
the plan (`docs/design/issues/V09-workspace-plan.md` §2 D7.1 is the authority; §11 records what the
implementation changed):

```sql
-- the pointer: one row per Bot, NO ROW = the Bot's memory directory
CREATE TABLE workspaces (
    bot_id      TEXT PRIMARY KEY REFERENCES bots(bot_id) ON DELETE CASCADE,
    worktree_id TEXT NOT NULL UNIQUE REFERENCES worktrees(worktree_id) ON DELETE CASCADE,
    updated_at  REAL NOT NULL
);
-- append-only history: the pointer says "now", this says "then"
CREATE TABLE workspace_moves (
    move_id          TEXT PRIMARY KEY,
    bot_id           TEXT NOT NULL REFERENCES bots(bot_id) ON DELETE CASCADE,
    run_id           TEXT REFERENCES runs(run_id) ON DELETE SET NULL,
    from_worktree_id TEXT REFERENCES worktrees(worktree_id) ON DELETE SET NULL,
    to_worktree_id   TEXT NOT NULL REFERENCES worktrees(worktree_id) ON DELETE CASCADE,
    reason           TEXT NOT NULL CHECK (reason IN
                        ('run_start','tool','dispatch','human','recovery')),
    actor            TEXT NOT NULL,
    at               REAL NOT NULL
);
CREATE INDEX workspace_moves_bot_at ON workspace_moves (bot_id, at DESC);
CREATE INDEX workspace_moves_run    ON workspace_moves (run_id);
-- the per-(bot, repo) ceiling: a missing row means NO REACH
CREATE TABLE bot_repo_grants (
    bot_id         TEXT NOT NULL REFERENCES bots(bot_id) ON DELETE CASCADE,
    repo_id        TEXT NOT NULL REFERENCES repos(repo_id) ON DELETE CASCADE,
    max_permission TEXT NOT NULL CHECK (max_permission IN ('L0','L1','L2','L2+')),
    granted_at     REAL NOT NULL,
    granted_by     TEXT NOT NULL,
    PRIMARY KEY (bot_id, repo_id)
);
-- one Bot, N checkouts: replace "one row per (repo, bot)" with the two facts git enforces
DROP INDEX worktrees_repo_bot;
CREATE UNIQUE INDEX worktrees_repo_branch ON worktrees (repo_id, branch)
    WHERE branch IS NOT NULL;
CREATE UNIQUE INDEX worktrees_path ON worktrees (path);
-- the run records the checkout it used
ALTER TABLE runs ADD COLUMN workspace_worktree_id TEXT
    REFERENCES worktrees(worktree_id) ON DELETE SET NULL;
```

- **`DROP INDEX worktrees_repo_bot` is the one-way door.** Everything else is reversible by
  dropping the new objects; once a Bot owns a second checkout, recreating that index fails. The
  rollback is the shipped `postel-studio restore` from `.v12.bak`, and
  `tests/test_schema_v13.py::test_v12_snapshot_is_written_and_opens_at_v12` proves the snapshot is a
  real v12 database.
- **The step is re-entrant at the *object* level** (`_v13_apply_object_level`): it contains
  `CREATE`, `DROP INDEX` and `ALTER TABLE` statements, so a SIGKILL can land between any two of
  them. Each statement is skipped when its object is already in the postcondition's shape, which is
  why a half-applied step is repaired rather than mistaken for "done".
- **The grant backfill is part of the step, not optional**
  (`INSERT OR IGNORE … FROM (worktrees ∪ workstreams ∪ bots.origin_repo_id)`), at
  `min(bots.permission, 'L2+')`, `granted_by='migration:v13'`. Without it the fail-closed grant
  table would lock every pre-existing checkout out of its own runs. A historical permission value
  outside the ladder is backfilled as `L0`.
- **v13 also made one v9 postcondition tolerant.** `_v9_postcondition_met` now accepts
  `worktrees_repo_branch` in place of the dropped `worktrees_repo_bot`; the v9 DDL itself is
  untouched. Without that, rewinding `user_version` to a pre-v9 value and reopening would re-run
  v9's `ALTER TABLE`s and die on `duplicate column name`.
- Discipline copied from v11/v12: `.v12.bak` first (first-run-wins, atomic, `0600`), own
  `BEGIN IMMEDIATE`, `PRAGMA foreign_key_check` plus an explicit FK-parent scan, one report
  (`schema.migrate.v13`, subject `v12->v13`).
- Evidence: `tests/test_schema_v13.py` (13 tests, a **real v12 root** built by replaying
  `_MIGRATIONS[:12]`). Contract: [V09-workspace-plan](issues/V09-workspace-plan.md).

### 6.2 Amendment (D05, 2026-11-30): backed up first, restorable through a command, and kept

D01/D02/D03 each wrote a previous-version snapshot before their first DDL and each proved that
snapshot is an *openable* database. D05 closes the two halves that were still missing:

- **Restorable through the shipped tooling.** `postel-studio restore` accepts a raw `.vN.bak` as a
  first-class source (`storage/backup.py`, D05 D8): the file must be a real SQLite database,
  `PRAGMA integrity_check = ok`, contain the `repos` table, and have `user_version <= SCHEMA_VERSION`.
  It is restored with the same move-aside + atomic-write discipline as a manifest backup, so rolling
  back an upgrade no longer means hand-copying a file from a spec paragraph.
- **A written retention policy, reported and never enforced automatically** (D05 D9):

  | File | Written when | Keep until | May be deleted |
  |---|---|---|---|
  | `state.db.vN.bak` (newest) | the first boot of a newer kernel | the new version has booted normally **and** a verified `postel-studio backup` exists | yes, after that |
  | `state.db.vN.bak` (older ones) | earlier upgrades | — | yes, once the newest one and a backup exist |
  | `state.db.vN.bak.tmp` | a crash while writing a snapshot | — | yes, immediately (never a complete snapshot) |

  `postel-studio backup` lists every snapshot it finds (version, size, incomplete `.tmp` flagged)
  and prints the condition under which it may be removed; **nothing deletes a snapshot
  automatically**. Snapshots are *not* part of a backup: they are upgrade history, not current
  state. The user-facing procedure (with real command output) is
  [`docs/upgrade-guide.md`](../upgrade-guide.md).

The append-only rule above is unchanged: §6.1's step table stays exactly as written, and D05 adds no
migration step (v10 remains the final M4 schema).

## 7. Tests

- Migration: v7 fixture → v8; bot names deduped deterministically; candidate state mapping;
  FK check; backup exists.
- Uniqueness: active run per bot; thread seq; event seq; worktree per (repo, bot); branch uniqueness.
- Cascade: deleting a repo doesn't delete global bots; deleting a bot keeps threads/messages,
  sets tombstones; deleting a group keeps messages (thread target nullable).
- Protocol: one test per RPC method; event fixtures for every new topic; new error codes mapped.
