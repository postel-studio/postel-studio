# D03 · Schema v10 — global `bots` rebuild, tombstones, remote/identity tables

- **Milestone** M4 · **Deps** P04 (design freeze, merged), D01 (schema v8, merged), D02 (schema v9, merged) · **Priority** P0
- **User path**: an installation built by the shipped v9 kernel (D02) opens the M4 kernel and keeps
  working exactly as before for every Bot it already has — **no Bot row is lost and no conversation
  is orphaned** — while the Bot becomes a global identity: its name is unique across the whole
  installation (case-insensitively), it may live in a folder, it carries colour/avatar/provider/model
  settings, and it can be **tombstoned** (soft-deleted) so that history keeps rendering it as the Bot
  it was (doc [14 §5](../14-agent-comment-markers.md#5-deleted-bots)). The same upgrade creates the
  remote/identity tables: the user's connected GitHub account is stored as a row **without the
  token** (the vault keeps the secret; the row keeps an explicit reference), and every integration
  comment the app records gets a durable `remote_comment_refs` row so marker trust can be decided
  later (doc [14 §4](../14-agent-comment-markers.md#4-parsing-and-rendering-pipeline)). A fresh
  installation is created directly at v10; every v9 upgrade leaves a **restorable `.v9.bak`**; a
  database written by a *newer* kernel is refused, never silently migrated downwards.

This document is the contract for the slice. Field names, constraints and migration semantics
below are fixed once this commit lands (09 §1.1). Open questions are listed in §11.

## 1. Background

D01 shipped schema **v8** and D02 shipped schema **v9**; both are merged history. Doc
[18 §6.1](../18-schema-v8.md#61-amendment-d02-2026-11-30-one-step-per-slice-append-only) records the
append-only ruling: **D01 = v8, D02 = v9, D03 = v10, final M4 schema version = 10**. This slice
appends the v10 step and is explicitly assigned doc 18 §2.2 (`bots` rebuild → global identity) and
§3.3 (remote/identity). D02's spec §3 lists both as out of scope for v9, and D01's spec §3 does the
same.

Three facts make this slice different from v8/v9, and all three are load-bearing:

1. **`bots` is not a new table, it is a shape change of a table with many children.** Since v7 the
   children are `tasks` and `worktree_leases`; v8 added `chat_group_members`, `threads`, `messages`,
   `runs`, `sessions`; v9 added `worktrees`, `workstreams`, `submissions`, `review_rounds` and
   `review_comments`. Every one of them has a foreign key to `bots(bot_id)`. A naive rebuild that
   lets SQLite enforce foreign keys while the old table is dropped deletes/cascades child rows
   (`#38 #1` already proved that failure mode for `tasks`). The migration therefore has to rebuild
   the table with foreign keys suspended **outside** the transaction, then prove every child row
   survived and `PRAGMA foreign_key_check` is clean before committing.
2. **The old table has repo-scoped uniqueness, the new one has global uniqueness.** Two different
   repos could each own a bot called `builder`; the new shape has one case-insensitive unique index
   over the whole table. The migration must rename duplicates deterministically (`builder`,
   `builder (2)`, …) and record the rename in the migration report, otherwise the unique index
   insert fails and the upgrade dies — or worse, silently drops a row.
3. **Tombstones are a read-path contract, not just a column.** `deleted_at` is nullable and the
   renderer must still find deleted Bots (`get`), while the roster excludes them
   (doc 14 §5.2/§5.4). This slice owns the column, its index and the minimum store read/write
   surface that makes the contract testable; D04 owns the RPC (`bot.delete`) and U08/G05 own the
   rendering.

## 2. Acceptance criteria

Each criterion is behaviour the user (or the next kernel boot) can observe. Test names map in §8.

| # | Acceptance |
|---|---|
| AC1 | A **v9 database built by the shipped v9 migration code** upgrades on the next open: `user_version` becomes 10, every v7 row (`repos`/`tasks`/`worktree_leases`/`candidates`) and every v8 row (`threads`/`messages`/`runs`/`events`/`sessions`/`audit_log`) and every v9 row (`worktrees`/`workstreams`/`submissions`/`review_*`) is still there with identical values, and **all bots rows are preserved**: same `bot_id`, `permission`, `created_at`, and `origin_repo_id` = the old `repo_id`; `provider`/`model`/`folder_id`/`avatar_seed`/`deleted_at` are NULL unless §2.2 maps them; `color` and `approval_mode` take their defaults. |
| AC2 | A **fresh install** (no `state.db`) is created directly at v10: the new `bots` shape (12 columns), the two §3.3 tables, the seven new indices and `foreign_keys=ON` are in force, and **no** backup file is produced (nothing to preserve). The v10 report says `backup: null`. |
| AC3 | Re-opening any v10 database is a **no-op**: version stays 10, the full `sqlite_master` schema and the rows are unchanged, no duplicate-object error, no second migration report, no second Bot rename. |
| AC4 | A v10 step that fails leaves the database at **v9 unchanged**: `user_version` stays 9, `bots` still has its v9 shape (`repo_id`/`agent_kind`, no `deleted_at`), no v10 table/column exists, every v7/v8/v9 row is intact (**the rebuild rolled back together with the rest of the step**), `.v9.bak` was already written (the restore point), and the error propagates (the kernel does not boot on a half-migrated database). A repaired database still upgrades (the failed attempt left nothing behind). |
| AC5 | **Crash-point reentrancy**: a database whose v10 objects were committed but whose `user_version` was not advanced (SIGKILL between `COMMIT` and the version write) re-opens successfully, advances to 10, does not try to re-create or re-copy anything, does not rename the bots a second time, and does not overwrite the pristine `.v9.bak`. |
| AC6 | The **v9 backup** is written before the first v10 DDL to `<state.db>.v9.bak`: it is an **openable genuine v9 database** (`user_version=9`, `bots` still in the v9 shape, no `remote_accounts`/`remote_comment_refs`), containing the same rows as the pre-upgrade database, mode `0600`, written atomically (`.tmp` + rename), and **never overwritten** by a later re-run. Its `sha256` and size are recorded in the migration report row of `audit_log`. |
| AC7 | **Duplicate Bot names are renamed deterministically and reported.** Two bots called `builder` in two repos become `builder` and `builder (2)`; a case-only collision (`Builder`) is also renamed (the index is case-insensitive); the winner is chosen by a documented stable order (`created_at`, then `bot_id`), so the same database always produces the same names; the report lists every `{bot_id, from, to}`. The new `bots_name_nocase` unique index then refuses a second case-insensitive `builder` across repos. |
| AC8 | **Tombstones work as doc 14 §5 requires**: `deleted_at` can be set without deleting the row or touching history; the roster read path excludes tombstoned bots while the identity lookup used by the renderer **includes** them; a tombstoned Bot referenced by `threads`/`messages` keeps all its rows readable; the tombstoned name stays occupied (no id/name reuse); `bots(deleted_at)` is indexed. A Bot that history points at **cannot be hard-deleted** (FK) — the only deletion is the tombstone. |
| AC9 | **Child rows survive the rebuild.** On the same fixture every bot-referencing table keeps the exact rows it had before the upgrade: `tasks`, `worktree_leases`, `chat_group_members`, `threads`, `messages`, `runs`, `sessions`, `worktrees`, `workstreams`, `submissions`, `review_rounds`, `review_comments`. `PRAGMA foreign_key_check` is clean afterwards, every child reference resolves to a preserved bot, and the v10 step itself count-guards those tables (a rebuild that loses a child row aborts instead of committing). |
| AC10 | **Repo deletion does not delete global Bots.** `bots.origin_repo_id` is `ON DELETE SET NULL`: deleting a repo row keeps the bot row and its history, and only clears the legacy hint. (The M3 cascade from `repos` to `bots` is intentionally gone — doc 18 §7.) |
| AC11 | **Remote/identity schema is real and constrained** (doc 18 §3.3): `remote_accounts` with `UNIQUE(platform, login)` and `remote_comment_refs` with `UNIQUE(account_id, platform_comment_id)`; child rows require a real account/repo/thread/run; `trusted` only accepts 0/1; a comment reference cannot exist without its account; the same platform comment cannot be recorded twice for one account. |
| AC12 | **No secret material is required or representable by accident.** `remote_accounts.token_ref` is an explicit **vault reference** (`token_ref` is the only secret-adjacent column name; there is no `access_token`, `refresh_token`, `secret`, `password` or `api_key` column); a row is insertable with a reference-shaped value only, and the schema never asks for a token to satisfy a constraint. G02 owns the vault contents (doc [17 §8](../17-remote-protocol.md#8-security-and-redaction)). |
| AC13 | **The new indices are used**, not just declared: the name lookup (case-insensitive), the roster scan (`origin_repo_id` + `deleted_at IS NULL`), the tombstone scan (`deleted_at`), the account unique pair and the comment-id lookup are proven with `EXPLAIN QUERY PLAN`, and the unique/partial definitions are read back from `sqlite_master`. |
| AC14 | The migration writes **one** `audit_log` report row (`audit_id='schema.migrate.v10'`, `subject='v9->v10'`) with versions, tables, indices, the Bot count, the rename list, the folded `agent_kind` list, the tombstone count and the backup metadata; reopening does not write a second one. The v8 and v9 report rows survive next to it. |
| AC15 | **Downgrade is not attempted**: a database with `user_version > 10` is reported as `fail` by `doctor` (`diagnostics.check_db`) and the kernel never alters it. The documented recovery is restoring the `.v9.bak` (§7). |
| AC16 | `bash scripts/check.sh all` is green, the code map is updated, `docs/design/18-schema-v8.md` §6 keeps the append-only split (no object table is rewritten), and `tests/test_reverse_checks.py` gains two injections (D03 #1/#2) that turn named v10 tests red when a constraint is removed. |

## 3. Scope

**In scope**

- `src/postel_studio/storage/db.py`: `SCHEMA_VERSION = 10`, the appended v10 function step
  (`_migrate_to_v10`) with its DDL/indices/report/backup/validation helpers and the `bots` rebuild;
  the `BotStore` read/write surface retargeted at the new shape (`origin_repo_id` mapping,
  tombstone-aware roster, `tombstone()`), `CandidateStore.list_for_repo` join retargeted at
  `bots.origin_repo_id`.
- `tests/test_schema_v10.py` (new); version-pin retargets in `tests/test_schema_v8.py`,
  `tests/test_schema_v9.py`, `tests/test_bot_charter.py`, `tests/test_bot_create.py`;
  `tests/test_reverse_checks.py` (D03 #1–#2, appended — historical entries untouched).
- `docs/codemap/03-modules/storage-db.md`, `docs/codemap/03-modules/README.md` (line count),
  `docs/codemap/01-overview.md` (`SCHEMA_VERSION` row), `docs/codemap/05-change-impact.md`.
- This spec and `docs/design/18-schema-v8.md` §6.1 clarification only (the D01/D02/D03 table is
  already there; §2.2/§3.3 are *implemented*, not rewritten).

**Out of scope (owned by other slices)**

| Doc-18 section / behaviour | Slice |
|---|---|
| §3.4 `settings` | D04 |
| §5 RPC methods (`bot.create/update/delete`, `folder.*`, `remote.account.*`), event topics, error codes, caps | D04 |
| `bot.delete` orchestration: cancel active run, abandon submissions, release worktree (doc 14 §5.3) | D04 |
| Vault storage of tokens (the `token_ref` target) | G02 |
| Marker serializer/parser, trust decision from `remote_comment_refs`, tombstone rendering | G05 / U08 |
| Backup/restore tooling and retention (`.v9.bak` lifetime) | D05 |
| Migrating the M3 repo-scoped bot API to the chat-first global API (`api/bots.py`, `api/worktrees.py`, memory paths by ULID) | D04/U0x |

> `api/`, `runtime/`, `remote/` and `web/` are **not** edited by this slice. The M3 store-facing
> behaviour is preserved through `BotStore` (ruling D9), not by reaching into the API layer.

## 4. Key rulings (D1…D12, fixed by this commit)

### D1 — D03 owns doc-18 §2.2 and §3.3; one appended step

`_MIGRATIONS[9]` is `_migrate_to_v10(conn)`; `SCHEMA_VERSION = 10`. The merged v8 and v9 steps and
their constants are **never edited**: their reverse-injection anchors match exact source snippets
(`tests/test_reverse_checks.py`), and `_MIGRATIONS` is append-only from D01 Q2's ruling.

### D2 — `bots` follows doc 18 §2.2 verbatim

Columns, in the doc's order: `bot_id TEXT PK`, `name TEXT NOT NULL`, `folder_id TEXT REFERENCES
bot_folders(bot_folder_id) ON DELETE SET NULL`, `origin_repo_id TEXT REFERENCES repos(repo_id) ON
DELETE SET NULL` (legacy hint only), `color TEXT NOT NULL DEFAULT '#6A6BF5'`, `avatar_seed TEXT`,
`provider TEXT`, `model TEXT`, `permission TEXT NOT NULL DEFAULT 'L1'`, `approval_mode TEXT NOT NULL
DEFAULT 'ask'`, `deleted_at REAL`, `created_at REAL NOT NULL`. Uniqueness is the named case-insensitive
index `bots_name_nocase` (`UNIQUE ... (name COLLATE NOCASE)`), exactly as doc 18 spells it. The only
new `CHECK` is `approval_mode IN ('never','auto','ask')` — doc 18 spells that closed list. `permission`
keeps the same "no DB-level enum" treatment as v3 (the ladder lives in `domain/models.py`).

**Why the case-insensitive index is `COLLATE NOCASE` on an index, not a column collation:** the
index is the contract doc 18 names, and a column-level collation would silently change every read
path's comparison semantics. NOCASE folds ASCII only; the migration's own dedupe is stricter (it
uses Python `casefold`) so a non-ASCII pair can never collide at insert time of the *migration*, and
runtime duplicates are prevented for the ASCII names the API accepts (`BOT_NAME_RE`).

### D3 — The rebuild technique (the hard part), and its FK proof

The v10 step rebuilds `bots` with the **v7 technique extended**, because the column set changes
(`repo_id`/`agent_kind` disappear) and `ALTER TABLE ... DROP COLUMN` needs SQLite ≥ 3.35 while this
repo only promises ≥ 3.15 (D01 D6). Exact order inside `_migrate_to_v10`:

1. Backup `.v9.bak` (outside the transaction, first-run-wins).
2. Read `PRAGMA foreign_keys`, set it **OFF outside the transaction** (the pragma is a no-op inside
   one). This is the step that keeps child rows alive: with FK enforcement on, `DROP TABLE bots`
   runs an implicit `DELETE` and cascades `tasks`/`worktree_leases`/`chat_group_members` (and fails
   on `threads`/`messages`/… which have no `ON DELETE` action).
3. `BEGIN IMMEDIATE`.
4. Capture `COUNT(*)` of every bot-referencing child table.
5. `CREATE TABLE bots_v10 (...)` with the full new shape.
6. `INSERT INTO bots_v10` with an **explicit column list** (`bot_id, name, origin_repo_id, provider,
   permission, created_at`; every other column takes its default or NULL) — never `SELECT *`.
7. `DROP TABLE bots`; `ALTER TABLE bots_v10 RENAME TO bots`. Child FK clauses name `bots`, so after
   the rename they resolve against the new table without being rewritten (verified on SQLite: the
   `foreign_key_list` of every child still reads `bots`).
8. Create `bots_name_nocase`, `bots_deleted_at`, `bots_origin_repo`.
9. Create `remote_accounts` / `remote_comment_refs` + their indices.
10. **Prove the rebuild did not eat anything**: re-count every child table and compare with step 4;
    run the structural FK check (every declared parent table exists) and `PRAGMA foreign_key_check`
    on the whole database. Anything non-zero rolls the whole step back.
11. Write the `audit_log` report; `COMMIT`.
12. Restore the caller's `PRAGMA foreign_keys` value in `finally` (the test asserts it is `1`
    afterwards, and that enforcement works).

The count guard and `foreign_key_check` are the executable proof demanded by the slice: a rebuild
that forgets the copy, or runs with FK enforcement on, fails **inside the migration** with an
`IntegrityError` instead of silently corrupting history.

Reentrancy is decided by a **postcondition** (`_v10_postcondition_met`): the new `bots` columns are
present **and** the v9 columns (`repo_id`, `agent_kind`) are gone **and** the two remote tables and
five indices exist. "Table exists" alone is not enough — a residue table must make the step fail and
roll back, not be mistaken for success.

### D4 — Bot row mapping

`origin_repo_id = old repo_id`; `bot_id`/`permission`/`created_at` preserved; `name` preserved unless
deduped (D5); `agent_kind` is folded into the `provider`/`model` pair: non-NULL old values become
`provider='acp-legacy'`, `model=NULL` (doc 18 §2.2 "readable history only"), NULL stays NULL. The
folded values are recorded in the report (the raw kind has no home in the new shape, so the report is
where it stays auditable). `folder_id`/`avatar_seed`/`deleted_at` are NULL (no folders or tombstones
existed before v10); `color`/`approval_mode` take their defaults; `model` is NULL.

### D5 — Name dedupe is deterministic

Rows are processed in `ORDER BY created_at, bot_id` (oldest first, `bot_id` as the stable tie-break).
For each row the candidate name is the old name; while `candidate.casefold()` is already taken, append
` (2)`, ` (3)`, … to the **old** name (`name`, `name (2)`, `name (3)`). The winner keeps the plain name;
suffixed candidates are checked against the already-used set too, so a pre-existing literal `builder (2)`
cannot collide with a generated one. The report lists every rename as `{bot_id, from, to}` sorted by
`bot_id`. The algorithm is pure Python over rows read inside the transaction; it cannot be expressed as
a single `INSERT ... SELECT` and must not be replaced by one.

### D6 — Only closed vocabularies doc 18 spells are `CHECK`ed

`approval_mode` (doc 18 spells `never|auto|ask`) is checked. `remote_accounts.platform` is **not**
checked: doc 17 names GitHub as the first adapter and the local adapter exists; inventing an enum in a
migration is exactly what D01 D3/D02 D3 forbid. `remote_comment_refs.trusted` is a boolean flag
(`INTEGER NOT NULL DEFAULT 0`) and gets `CHECK (trusted IN (0, 1))` — that is the doc-14 trust bit's
whole vocabulary, not an invented state list. `scopes`, `remote_accounts.login`, `token_ref` and
`body_hash` are unconstrained text (formats belong to G02/G05).

### D7 — Migration mechanics cloned from v9, step for step

- reentrant postcondition (D3), never "already exists → success";
- `BEGIN IMMEDIATE` / `COMMIT` / `ROLLBACK` on any failure; failure leaves the DB at v9 and re-raises;
- `.v9.bak` before the first DDL via the SQLite backup API, `.tmp` + rename, mode `0600`,
  **first run wins**, skipped when there is no user data; sha256 + size in the report;
- structural FK validation (parents exist — `foreign_key_check` is vacuous on empty children) plus a
  whole-database `PRAGMA foreign_key_check` before `COMMIT`;
- one `audit_log` report row (payload in D8);
- foreign-keys pragma restored to its incoming value in `finally`.

### D8 — The v10 migration report

`audit_id='schema.migrate.v10'`, `actor='migration'`, `action='schema.migrate'`,
`subject='v9->v10'`, payload:

```json
{
  "from_version": 9,
  "to_version": 10,
  "tables": ["bots", "remote_accounts", "remote_comment_refs"],
  "indices": ["bots_name_nocase", "bots_deleted_at", "bots_origin_repo",
              "remote_accounts_platform_login", "remote_comment_refs_account_comment",
              "remote_comment_refs_platform_comment", "remote_comment_refs_thread"],
  "bots": {
    "total": 3,
    "renamed": [{"bot_id": "r2/builder", "from": "builder", "to": "builder (2)"}],
    "agent_kind_folded": [{"bot_id": "r3/legacy", "agent_kind": "opencode"}],
    "tombstoned": 0
  },
  "child_rows": {"tasks": 1, "threads": 1, "...": 1},
  "backup": {"path": "state.db.v9.bak", "size": 49152, "sha256": "…"}
}
```

`backup` is `null` when nothing was worth preserving (fresh install). `child_rows` is the before/after
count map that makes the FK-survival guard auditable.

### D9 — Existing consumers are retargeted at the new shape (never weakened)

`api/` is out of scope, so `BotStore` keeps its M3-facing surface and maps the new schema onto the old
entity: `Bot.repo_id` reads `origin_repo_id` (the legacy hint — `""` when a bot has no origin repo,
which only happens after a repo deletion or for a future global bot; repo-scoped reads never see it),
`Bot.agent_kind` reads `provider` (`NULL` for every bot the M3 API can create, `'acp-legacy'` for
history), `insert` writes `origin_repo_id`/`provider`, and `list_for_repo` filters on
`origin_repo_id` (plus `deleted_at IS NULL` by default, per doc 14 §5.4). New store surface:
`list_for_repo(..., include_deleted=False)` and `tombstone(bot_id, at=None)`. `CandidateStore`'s
repo-scoped query joins `bots.origin_repo_id` instead of the removed `bots.repo_id`.

Tests that pin the *current* shape are retargeted (v6→v7 fixture replay, v7/v8 fixtures and their
`bots` row reads, `table_info(bots)` column set, "same name in two repos" which is now a global
collision by contract); tests that replay a **historical step's** own input (the v6 fixture's INSERT
with `charter_rev`, the v7/v8 fixtures that run before v10) stay exact. No historical-step assertion
is deleted.

### D10 — No secret material in the DB

`remote_accounts.token_ref` is the **only** secret-adjacent column, and it is explicitly a reference
into G02's vault (doc 18 §3.3: "Secrets themselves never live in SQLite rows; `token_ref` points into
the local vault"). There is no `access_token`/`refresh_token`/`password`/`secret`/`api_key` column and
no constraint that requires a token-shaped value; the test inserts `vault:github:octocat` and asserts
the column-name scan finds nothing else. Encrypted tokens (`remote_tokens` in doc 15 §3.4) are G02's
table, not this slice's, and doc 18 §3.3 is the authoritative schema for v10.

### D11 — Reverse injections (09 §2.1)

| # | Injected defect | Must turn red |
|---|---|---|
| D03 #1 | `BotStore.list_for_repo` stops filtering `deleted_at IS NULL` | `test_tombstoned_bots_are_hidden_from_the_roster_but_kept_for_history` |
| D03 #2 | `_migrate_to_v10` no longer suspends `PRAGMA foreign_keys` around the rebuild | `test_child_rows_survive_the_bots_rebuild` |

Each injection must fail with an **assertion**, not an unexpected exception (the harness at
`tests/test_reverse_checks.py` enforces this, so the FK-survival test converts a migration exception
into its assertion message).

### D12 — No new module, no new dependency, no protocol surface

The migration lives in `storage/db.py` (standard-library `sqlite3` only). `scripts/gate-layers.py` is
unchanged (no new module); `runtime/`, `remote/`, `web/` and `api/` are untouched. RPCs/events/caps
land in D04.

## 5. Schema (authoritative DDL)

Executed in this order inside the v10 transaction (`PRAGMA foreign_keys=OFF` is set **before**
`BEGIN IMMEDIATE`, and restored afterwards).

The rebuild (D3): create, copy with explicit columns, drop, rename. Names are computed in Python
(D5); the SQL below shows the shape, not the literal generation.

```sql
CREATE TABLE bots_v10 (
    bot_id         TEXT PRIMARY KEY,
    name           TEXT NOT NULL,
    folder_id      TEXT REFERENCES bot_folders(bot_folder_id) ON DELETE SET NULL,
    origin_repo_id TEXT REFERENCES repos(repo_id) ON DELETE SET NULL,
    color          TEXT NOT NULL DEFAULT '#6A6BF5',
    avatar_seed    TEXT,
    provider       TEXT,
    model          TEXT,
    permission     TEXT NOT NULL DEFAULT 'L1',
    approval_mode  TEXT NOT NULL DEFAULT 'ask'
                   CHECK (approval_mode IN ('never', 'auto', 'ask')),
    deleted_at     REAL,
    created_at     REAL NOT NULL
);

-- for each old row, in the D5 order, with the deduped name:
INSERT INTO bots_v10 (bot_id, name, origin_repo_id, provider, permission, created_at)
VALUES (?, ?, ?, ?, ?, ?);

DROP TABLE bots;
ALTER TABLE bots_v10 RENAME TO bots;

CREATE UNIQUE INDEX bots_name_nocase ON bots (name COLLATE NOCASE);
CREATE INDEX bots_deleted_at ON bots (deleted_at);
CREATE INDEX bots_origin_repo ON bots (origin_repo_id);
```

New tables (doc 18 §3.3):

```sql
CREATE TABLE remote_accounts (
    account_id   TEXT PRIMARY KEY,
    platform     TEXT NOT NULL,
    login        TEXT NOT NULL,
    display_name TEXT,
    avatar_url   TEXT,
    scopes       TEXT,
    token_ref    TEXT NOT NULL,   -- vault reference, never the secret (D10)
    created_at   REAL NOT NULL,
    last_used_at REAL
);
CREATE UNIQUE INDEX remote_accounts_platform_login
    ON remote_accounts (platform, login);

CREATE TABLE remote_comment_refs (
    ref_id              TEXT PRIMARY KEY,
    account_id          TEXT NOT NULL REFERENCES remote_accounts(account_id),
    repo_id             TEXT REFERENCES repos(repo_id),
    platform_comment_id TEXT NOT NULL,
    thread_id           TEXT REFERENCES threads(thread_id),
    run_id              TEXT REFERENCES runs(run_id),
    body_hash           TEXT NOT NULL,
    trusted             INTEGER NOT NULL DEFAULT 0 CHECK (trusted IN (0, 1)),
    created_at          REAL NOT NULL
);
CREATE UNIQUE INDEX remote_comment_refs_account_comment
    ON remote_comment_refs (account_id, platform_comment_id);
CREATE INDEX remote_comment_refs_platform_comment
    ON remote_comment_refs (platform_comment_id);
CREATE INDEX remote_comment_refs_thread ON remote_comment_refs (thread_id);
```

> `account_id` is `NOT NULL` because it is a key column of the stated
> `UNIQUE(account_id, platform_comment_id)`; a nullable key column would make the invariant
> unenforceable (SQLite treats NULLs as distinct — same ruling as D02 D3).

## 6. Boundary matrix (enumerated from the data model, not the happy path)

| Entity / machine | Boundary | What must happen |
|---|---|---|
| bots migration | duplicate name across repos (`r1/builder`, `r2/builder`) | renamed deterministically: `builder` + `builder (2)`; report lists both |
| bots migration | case-only duplicate (`Builder` next to `builder`) | renamed too (case-insensitive index) |
| bots migration | old name is already suffixed (`builder (2)` exists literally) | generated suffix skips used names; no unique-index failure |
| bots migration | bot with `agent_kind = 'opencode'` | `provider='acp-legacy'`, `model=NULL`; raw kind in the report |
| bots migration | bot with `agent_kind IS NULL` | `provider` stays NULL |
| bots migration | bot with `threads`/`messages`/`runs`/`events`/`sessions` | rows survive, still readable through the thread; count-guarded |
| bots migration | bot with `tasks`/`worktree_leases` (v7 children) | rows survive (the FK cascade must not fire) |
| bots migration | bot with `worktrees`/`workstreams`/`submissions`/`review_rounds`/`review_comments` (v9 children) | rows survive; reviewer/comments FKs still resolve |
| bots migration | bot in `chat_group_members` | row survives |
| bots migration | child row whose parent bot would be lost by a buggy copy | `PRAGMA foreign_key_check`/count guard aborts the migration |
| bots migration | `config`/DDL failure mid-step | roll back to v9, bots still v9 shape, `.v9.bak` on disk, error propagates |
| bots migration | SIGKILL after `COMMIT`, before version write | re-enter, postcondition met, advance version, no re-copy, backup untouched |
| bots migration | fresh install | v10 directly, no `.bak`, report `backup: null` |
| bots names | second `builder` in another repo (runtime) | refused by `bots_name_nocase` |
| bots names | second `Builder` (case variant, runtime) | refused by `bots_name_nocase` |
| bots tombstone | `deleted_at` set | row + history stay; roster excludes; `get` includes; name stays taken |
| bots tombstone | hard `DELETE` of a bot referenced by history | refused (FK) |
| bots tombstone | tombstoned bot referenced by `review_rounds.reviewer_bot_id` / `review_comments.bot_id` | still resolves (identity survives deletion) |
| bots origin | repo deleted | `origin_repo_id` becomes NULL, bot survives with history |
| bots origin | `folder_id` pointing at a missing folder | refused (FK) |
| bots origin | `folder_id` folder deleted | `ON DELETE SET NULL`, bot survives |
| remote account | duplicate `(platform, login)` | refused (unique index) |
| remote account | `token_ref` missing | refused (`NOT NULL`) — the reference, not the secret, is mandatory |
| remote account | no token-shaped value supplied anywhere | insert succeeds (D10/D12) |
| remote ref | duplicate `(account_id, platform_comment_id)` | refused (unique index) |
| remote ref | same platform comment id for a *different* account | allowed |
| remote ref | missing account / repo / thread / run | refused (FK) |
| remote ref | `trusted=2` | refused (CHECK) |
| remote ref | untrusted record (remote content not created by us) | `trusted=0` default; row still records body hash |
| migration | `user_version = 11` | `doctor` fail, file untouched |
| candidates | candidate whose `tasks → bots` chain the migration needs (v9 copy) | v9 step already ran; v10 does not touch `candidates`/`submissions` |

## 7. Recovery / rollback path (documented, not automated)

No down-migration exists (D01 D9). To return to the v9 kernel:

```bash
# 1. stop the kernel (never copy a live SQLite database)
# 2. keep the v10 database for forensics, restore the v9 snapshot
mv ~/.postel/state.db ~/.postel/state.db.v10-kept
cp ~/.postel/state.db.v9.bak ~/.postel/state.db
rm -f ~/.postel/state.db-wal ~/.postel/state.db-shm
```

If the backup is missing (fresh install: there was no data to back up) there is nothing to go back
to. D05 owns the user-facing restore tooling; this slice guarantees the file is a genuine, openable
v9 database.

## 8. Acceptance → test mapping

All tests use real SQLite files under `tmp_path`; nothing is mocked. The v9 fixture is built by
replaying the **shipped** `_MIGRATIONS[:9]` (v7 rebuild + v8 tables + v9 repo domain included).

| Acceptance | Test |
|---|---|
| AC1 | `tests/test_schema_v10.py::test_v9_database_upgrades_to_v10_and_keeps_every_row` |
| AC2 | `tests/test_schema_v10.py::test_fresh_database_is_created_at_v10_with_identity_and_remote_tables` |
| AC3 | `tests/test_schema_v10.py::test_reopening_a_v10_database_is_a_no_op` |
| AC4 | `tests/test_schema_v10.py::test_failed_v10_step_leaves_the_v9_database_unchanged` |
| AC5 | `tests/test_schema_v10.py::test_crash_between_v10_commit_and_version_write_is_reentrant` |
| AC6 | `tests/test_schema_v10.py::test_upgrade_leaves_a_restorable_v9_backup_with_a_checksum_report` |
| AC7 | `tests/test_schema_v10.py::test_duplicate_bot_names_are_renamed_deterministically_and_reported` |
| AC8 | `tests/test_schema_v10.py::test_tombstoned_bots_are_hidden_from_the_roster_but_kept_for_history` |
| AC9 | `tests/test_schema_v10.py::test_child_rows_survive_the_bots_rebuild` |
| AC10 | `tests/test_schema_v10.py::test_deleting_a_repo_keeps_global_bots` |
| AC11 | `tests/test_schema_v10.py::test_remote_accounts_and_comment_refs_are_constrained` |
| AC12 | `tests/test_schema_v10.py::test_remote_accounts_need_no_secret_material` |
| AC13 | `tests/test_schema_v10.py::test_identity_indices_exist_and_are_used` |
| AC14 | `tests/test_schema_v10.py::test_migration_report_records_bots_and_backup` |
| AC15 | `tests/test_schema_v10.py::test_newer_schema_is_refused_by_doctor_and_left_untouched` |
| AC16 | `bash scripts/check.sh all`; `tests/test_reverse_checks.py` injections `D03 #1..#2` |

Reverse injections (09 §2.1), each must turn its named test **red for an assertion reason**:

| # | Injected defect | Must turn red |
|---|---|---|
| D03 #1 | `list_for_repo` keeps tombstoned bots in the roster | `test_tombstoned_bots_are_hidden_from_the_roster_but_kept_for_history` |
| D03 #2 | the rebuild runs with `foreign_keys` enforced | `test_child_rows_survive_the_bots_rebuild` |

## 9. Executable evidence (commands the author ran)

Every behaviour assertion above has a runnable command. The tail is the **actual** output pasted
from the command (09 §3.4 — numbers copied from the command, never from memory).

```bash
# The slice's own acceptance tests (real temp SQLite files, real v9 fixture).
$ uv run pytest tests/test_schema_v10.py
15 passed in 0.15s

# The v8/v9 suites whose version pins and Bot-shape reads this slice retargeted.
$ uv run pytest tests/test_schema_v8.py tests/test_schema_v9.py
25 passed in 0.18s

# The M3 consumers retargeted at the new Bot shape.
$ uv run pytest tests/test_bot_charter.py tests/test_bot_create.py
83 passed in 1.25s

# Everything that stores Bots through BotStore (no direct SQL of the old shape).
$ uv run pytest tests/test_dispatch.py tests/test_recovery.py tests/test_inbox_list.py       tests/test_review.py tests/test_worktree.py
79 passed in 5.24s

# The reverse locks (09 §2.1): each injected defect turns its named test red.
$ uv run pytest tests/test_reverse_checks.py -k "D03"
2 passed, 120 deselected in 0.38s

# Every historical reverse lock still works (the v10 anchors did not disarm any of them).
$ uv run pytest tests/test_reverse_checks.py
122 passed in 42.75s

# 09 §1.1 spec-first: the branch's first commit is this document.
$ uv run python scripts/check-spec-first.py
✅ 09 §1.1 spec-first OK

# Quality gates.
$ bash scripts/check.sh all
Required test coverage of 60.0% reached. Total coverage: 89.39%
1371 passed, 1 skipped in 229.45s (0:03:49)
质量门禁全部通过
```

## 10. DoD checklist (09)

- [x] Spec is the **first commit** of the branch (`docs(d03): …`), branch `feat/d03-bots-v10`,
      one PR.
- [x] `bash scripts/check.sh all` green; tail quoted in the PR body.
- [x] Each new hard constraint has a reverse injection (D03 #1–#2); historical entries kept.
- [x] Code map updated: `03-modules/storage-db.md` (header line count, symbol table line numbers,
      v10 DDL section, migration rules, test table), `03-modules/README.md` row,
      `01-overview.md` `SCHEMA_VERSION` row, `05-change-impact.md` migration/impact rows.
- [x] `docs/design/18-schema-v8.md` §6.1 still records D01=v8, D02=v9, D03=v10, append-only; §1–§5
      are not rewritten (a clarification may be added to §2.2/§3.3 only if implementation found a
      contradiction).
- [x] No new module → `scripts/gate-layers.py` unchanged; no `runtime/`, `remote/`, `web/`, `api/`
      edits.
- [x] No new dependency; standard-library `sqlite3` only.
- [x] Migration failure rollback-tested (AC4), reentrancy crash-tested (AC5), and the downgrade
      refusal documented (§7/AC15).
- [x] Existing shape-pinning tests retargeted to the current shape without weakening any
      historical-step assertion (D9).

## 11. Open questions / notes for the wave-1 lead

1. **M3 `bot.create` is now globally name-unique.** `api/bots.py` pre-checks by the repo-scoped
   `bot_id` and only then inserts; with `bots_name_nocase` a same-name bot in *another* repo is
   refused by the insert (`ALREADY_EXISTS`, the documented code) **after** its memory directory was
   created — an empty directory can be left behind. This slice does not edit `api/` (D12); D04
   replaces `bot.create` with the global RPC and should make the pre-check global (or move the
   directory creation after the insert). The M3 test that asserted the old per-repo namespacing was
   retargeted to the doc-18 contract (D9).
2. **`Bot.repo_id` has no home in the new schema.** `BotStore` maps `origin_repo_id` onto the old
   entity so `api/`, `orchestrator.py` and memory paths keep working (D9). A bot created after repo
   deletion (or a future global bot with no origin) reads `repo_id=""`; repo-scoped reads never see
   it, and the renderer's `memoryPath` for such a bot is a legacy-only artifact. The long-term fix is
   D04's global Bot API + ULID memory paths; recording it here so it is not rediscovered as a bug.
3. **Bot ids stay the M3 `{repo_id}/{name}` strings.** Doc 14 assumes ULIDs for new bots, but
   rewriting `bot_id` would break every child FK and every marker/history reference. Migration keeps
   ids byte-for-byte; D04 mints ULIDs for *new* bots. The old id format is therefore not a v10
   invariant — only "ids are opaque and never reused" is.
4. **`permission` has no DB-level CHECK.** Same as v3 (the ladder is `domain/models.py`'s
   `Permission`). D04 should decide whether the new ladder needs a CHECK in a later appended step.
5. **Tombstone orchestration is not in this slice.** `BotStore.tombstone` only writes `deleted_at`
   (idempotent, first timestamp wins). Doc 14 §5.3's "cancel run / abandon submissions / release
   worktree / audit" is D04's `bot.delete`. Hard purge (doc 14 §5.3) would violate the FKs of
   history; a future purge slice must decide between `ON DELETE SET NULL` on every child (a new
   appended step) or a reference scan + soft purge.
6. **`remote_tokens` (doc 15 §3.4) is not created here.** Doc 18 §3.3 is authoritative for v10 and
   says secrets never live in SQLite; G02 owns the vault and may add its own appended step if it
   needs an encrypted-token table. `token_ref` is the seam.
7. **`.v9.bak` retention** belongs to D05; this slice only guarantees it is written correctly, is a
   real v9 database, and is never overwritten.
