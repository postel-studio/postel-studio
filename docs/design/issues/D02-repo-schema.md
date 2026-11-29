# D02 · Schema v9 — repo/worktree/workstream/submission/review tables

- **Milestone** M4 · **Deps** P05 (design freeze, merged), D01 (schema v8, merged) · **Priority** P0
- **User path**: an installation built by the shipped v8 kernel (D01) opens the M4 kernel and gains
  the repo domain: the eight `repos` remote/review-policy columns, `worktrees`, `workstreams`,
  `submissions`, `review_rounds`, `review_comments`, `review_decisions` — without losing a single
  row (the five v7 tables *and* D01's twelve v8 tables survive), with every historical candidate
  copied into `submissions` under a mapped state. A fresh installation is created directly at v9;
  every v9 upgrade leaves a **restorable v8 backup** behind; a database written by a *newer* kernel
  is refused, never silently migrated downwards. The SQLite constraints reject the illegal states
  of [19 §1–§5](../19-repo-domain.md) that a database can reject at all.

This document is the contract for the slice. Field names, constraints and migration semantics
below are fixed once this commit lands (09 §1.1). Open questions are listed in §11.

## 1. Background

D01 shipped schema **v8** (conversation/runtime, [18 §3.1](../18-schema-v8.md)) and left three
doc-18 sections to D02: the `repos` remote columns (§2.1), the `candidates → submissions` copy
(§2.3) and the six repo/worktree/workstream/submission/review tables (§3.2). The assignment is
explicit in [D01 §3](D01-schema-v8.md#3-scope) ("§2.1 → D02", "§2.3 → D02", "§3.2 → D02") and in
the code map (`docs/codemap/03-modules/storage-db.md`: "`repos` 远程列、`worktrees`/`workstreams`/
`submissions`/review、`candidates → submissions` 属于 D02"). The state machines these constraints
must enforce are [19 §1–§5](../19-repo-domain.md): worktree lifecycle + leases, workstream
allocation, the submission/review-round machine, the review-policy modes and the ff-only
integration preconditions.

D01's Q2 asked where D02/D03 objects land (extend `_MIGRATIONS[7]` vs append). The wave-1 lead
decided **append**: D01 = v8, D02 = v9, D03 = v10, final M4 schema version = 10; every step is
append-only from now on ([18 §6](../18-schema-v8.md#6-migration-plan-v7--v8), amended by this slice). The
v8 step is history and is **not** edited (ruling D2).

## 2. Acceptance criteria

Each criterion is behaviour the user (or the next kernel boot) can observe. Test names map in §8.

| # | Acceptance |
|---|---|
| AC1 | A **v8 database built by the shipped v8 migration code** upgrades on the next open: `user_version` becomes 9, every v7 row (`repos`/`bots`/`tasks`/`worktree_leases`/`candidates`) and every v8 row (`threads`/`messages`/`runs`/`events`/`audit_log`) is still there byte-for-byte, and `repos` has exactly the eight §2.1 columns with the defaults applied to historical rows (`remote_kind='local'`, `review_policy='auto'`, `protected_paths_json='[]'`, `updated_at IS NULL`). |
| AC2 | A **fresh install** (no `state.db`) is created directly at v9: the six §3.2 tables, the ten repo-domain indices and the eight `repos` columns exist, `foreign_keys=ON` is in force, and **no** backup file is produced (nothing to preserve). The `candidates` table exists and is empty. |
| AC3 | Re-opening any v9 database is a **no-op**: version stays 9, the full `sqlite_master` schema and the rows are unchanged, no duplicate-object error, no second migration report. |
| AC4 | A v9 step that fails leaves the database at **v8 unchanged**: `user_version` stays 8, no partial v9 table/column exists, all v8 rows are intact, `.v8.bak` was already written (the restore point), and the error propagates (the kernel does not boot on a half-migrated database). |
| AC5 | **Crash-point reentrancy**: a database whose v9 objects were committed but whose `user_version` was not advanced (SIGKILL between `COMMIT` and the version write) re-opens successfully, advances to 9, does not try to re-create objects, and does not overwrite the pristine `.v8.bak`. |
| AC6 | The **v8 backup** is written before the first v9 DDL to `<state.db>.v8.bak`: openable at `user_version=8`, containing the same rows as the pre-upgrade database, mode `0600`, written atomically (`.tmp` + rename), and **never overwritten** by a later re-run. Its `sha256` and size are recorded in the migration report row of `audit_log`. A database with no user data (fresh install / in-memory) skips the backup and records that fact instead. |
| AC7 | **Worktree constraints are real**: `state` refuses anything outside `absent\|ready\|dirty\|leased\|released`; a row in state `leased` must carry `lease_run_id` and a non-leased row must not (doc 19 §1 "a run holds the lease"); a second `leased` worktree for one Bot is refused (invariant "one active lease per Bot"); a second worktree for one `(repo_id, bot_id)` is refused (doc 18 §3.2). |
| AC8 | **Workstream constraints are real**: `state` refuses anything outside `active\|abandoned\|merged`; a second `active`-or-not workstream with the same `(repo_id, branch)` is refused (doc 18 §3.2 — a branch is allocated once per repo, §2 "unique per repo"). |
| AC9 | **Submission constraints are real**: `state` refuses anything outside `open\|in_review\|changes_requested\|accepted\|merged\|rejected\|abandoned`; `head_sha` and `base_sha` are the **ff-only precondition data** and cannot be NULL (§5 — without both, `git merge --ff-only` cannot be proven); a second **active** submission (`open`/`in_review`/`changes_requested`) for one workstream is refused (doc 19 §3 "one open/in-review submission per workstream"); two legacy rows with `workstream_id IS NULL` are allowed (SQLite NULL-distinct; migrated candidates predate workstreams). |
| AC10 | **Review constraints are real**: `round_no` below 1 is refused (doc 19 §3 "round 1 starts on submit"); a duplicate `(submission_id, round_no)` is refused; `review_decisions.decision` and `.decided_by` are mandatory; a comment or decision cannot reference a missing round, a round cannot reference a missing submission (foreign keys enforced). |
| AC11 | **`repos` remote columns are constrained**: `remote_kind` refuses anything outside `local\|github` (doc 18 §2.1 spells the pair); `review_policy` refuses anything outside `auto\|assisted\|manual` (doc 19 §4 mode table). `protected_paths_json` keeps its `'[]'` default and is **not** JSON-CHECKed (ruling D6). |
| AC12 | **Historical candidates are copied**: every `candidates` row becomes exactly one `submissions` row — `submission_id='legacy:<candidate_id>'`, `legacy_candidate_id=<candidate_id>`, `title`=branch, `body` NULL, `workstream_id` NULL, `repo_id`/`bot_id` resolved through `tasks → bots`, `created_at` preserved, `updated_at` = `created_at`. State mapping covers **both** doc 18 §2.3's vocabulary and the shipped M3 vocabulary (`local_only\|pushed\|pr_open\|approved\|rejected`): `proposed\|pending\|local_only\|pushed → open`, `pr_open → in_review`, `approved → accepted`, `rejected → rejected`, `merged → merged`, anything else → `abandoned` **and recorded in the report** (`unmapped`). The `candidates` table itself is left byte-for-byte intact (frozen history, doc 18 §1.2). The copy is count-guarded: a join that drops a candidate aborts the migration. |
| AC13 | The **indices are used**, not just declared: the documented access paths (`worktree` by `(repo,bot)`, by `lease_run_id`; `workstream` by `(repo,branch)`; a repo's submissions by `(repo_id, state, updated_at DESC)`; the latest review round by `(submission_id, round_no)`) are proven with `EXPLAIN QUERY PLAN` against the real v9 database, and the partial-unique index definitions are read back from `sqlite_master`. |
| AC14 | Downgrade is **not attempted**: a database with `user_version > 9` is reported as `fail` by `doctor` (`diagnostics.check_db`) and the kernel never alters it. The documented recovery is restoring the `.v8.bak` (§7). |
| AC15 | `bash scripts/check.sh all` is green, the code map is updated, `docs/design/18-schema-v8.md` §6 records the v8/v9/v10 split (append-only), and `tests/test_reverse_checks.py` registers three injections that turn named v9 tests red when a v9 constraint is removed. |

## 3. Scope

**In scope**

- `src/postel_studio/storage/db.py`: `SCHEMA_VERSION = 9`, the appended v9 function step
  (`_migrate_to_v9`) with its DDL/indices/report/backup/validation helpers, the
  `candidates → submissions` copy.
- `tests/test_schema_v9.py` (new), version-pin updates in `tests/test_schema_v8.py`,
  `tests/test_reverse_checks.py` (D02 #1–#3).
- `docs/codemap/03-modules/storage-db.md`, `docs/codemap/03-modules/README.md` (line count),
  `docs/codemap/01-overview.md` (`SCHEMA_VERSION` row), `docs/codemap/05-change-impact.md`.
- `docs/design/18-schema-v8.md` **§6 only**.

**Out of scope (owned by other slices)**

| Doc-18 section | Slice |
|---|---|
| §2.2 `bots` rebuild → global identity, tombstones, `folder_id` | D03 |
| §3.3 `remote_accounts` / `remote_comment_refs` | D03 |
| §3.4 `settings` | D04 |
| §5 RPC methods, events topics, error codes, caps | D04 |
| Migration tooling (restore command, backup retention) | D05 |
| Worktree/workstream/submission/review **behaviour** (acquire, allocate, rounds, integrate) | V02–V05 |

## 4. Key rulings (D1…D11, fixed by this commit)

### D1 — D02 owns doc-18 §2.1, §2.3 and §3.2; one appended step

The three sections are a single domain and a single migration: `submissions` (§3.2) is the
destination of the §2.3 copy, and the review-policy columns in §2.1 are what `submissions`/review
read. D01 §3 already assigns all three here. D02 must **not** re-create any v8 table and must not
touch `bots` (§2.2 → D03) or the remote/identity tables (§3.3 → D03).

### D2 — v9 is appended; the shipped v8 step is history and is not edited

`_MIGRATIONS[8]` is `_migrate_to_v9(conn)`; `SCHEMA_VERSION = 9`. `_migrate_to_v8` and its
constants are untouched (the D01 reverse-injection anchors in `tests/test_reverse_checks.py` match
exact snippets of that step — editing it would silently disarm two shipped locks). Lead decision on
D01 Q2: D01 = v8, D02 = v9, D03 = v10; final M4 schema version is 10. [18 §6] records the split;
§1–§5 contracts are not rewritten.

### D3 — Columns follow doc 18 verbatim; CHECKs only where doc 18 spells the value list

Per D01's convention (D2/D3): surrogate identity and required timestamps are `NOT NULL`; everything
else is nullable, meaning "not set / not known". `CHECK`s are added only for closed vocabularies doc
18 itself spells out: `worktrees.state`, `workstreams.state`, `submissions.state`,
`repos.remote_kind`, plus `repos.review_policy` (doc 19 §4's three modes). `review_rounds.state`,
`review_decisions.decision`, `review_comments.author_kind`/`severity` have **no** closed list in doc
18 and are left unconstrained — a migration is the wrong place to invent an enum (D01 D3). D04 makes
those vocabularies contractual.

**Key columns of a stated uniqueness are `NOT NULL`.** Doc 18 states `worktrees UNIQUE(repo_id,
bot_id)` and `workstreams UNIQUE(repo_id, branch)`; SQLite treats NULLs as distinct, so a nullable
key column would make the stated invariant unenforceable (two `(NULL, bot)` worktrees). Therefore
`worktrees.repo_id/bot_id` and `workstreams.repo_id/bot_id` are `NOT NULL`. `submissions.workstream_id`
stays nullable on purpose: migrated candidates predate workstreams, and the partial unique index must
exempt them (SQLite NULL-distinct does exactly that).

### D4 — The doc-19 state invariants a database can enforce are enforced here

| Invariant (doc 19) | Encoding | Why SQLite can enforce it |
|---|---|---|
| worktree states §1 | `CHECK (state IN ('absent','ready','dirty','leased','released'))` | closed list in doc 18 §3.2 |
| "a run holds the lease" §1 | `CHECK ((state = 'leased') = (lease_run_id IS NOT NULL))` | single-row invariant: a leased worktree without its run, or a non-leased one holding a lease, is an illegal state |
| "one active lease per Bot" §1 | `CREATE UNIQUE INDEX worktrees_active_lease_per_bot ON worktrees (bot_id) WHERE state = 'leased'` | partial unique index matches the exact string set (same technique as D01's `runs_active_per_bot`) |
| workstream states §2 | `CHECK (state IN ('active','abandoned','merged'))` | closed list in doc 18 |
| "branch unique per repo" §2 | `CREATE UNIQUE INDEX workstreams_repo_branch ON workstreams (repo_id, branch)` | named unique index (D01 D5: uniqueness as named index) |
| submission states §3 | `CHECK (state IN ('open','in_review','changes_requested','accepted','merged','rejected','abandoned'))` | closed list in doc 18 |
| "one open/in-review submission per workstream" §3 | `CREATE UNIQUE INDEX submissions_active_per_workstream ON submissions (workstream_id) WHERE state IN ('open','in_review','changes_requested')` | `changes_requested` is included: the same submission continues with the next round, so it is still the workstream's one submission |
| "round 1 starts on submit; next head opens round n+1" §3 | `CHECK (round_no >= 1)` + `UNIQUE(submission_id, round_no)` | rounds are 1-based and a round number is allocated once per submission |
| ff-only precondition §4/§5 | `head_sha`/`base_sha`/`workstreams.base_sha` `NOT NULL` | an integration that cannot even name both hashes can never pass `--ff-only`; make it unrepresentable |
| "candidates copied once" §2.3 | `CREATE UNIQUE INDEX submissions_legacy_candidate ON submissions (legacy_candidate_id) WHERE legacy_candidate_id IS NOT NULL` | one-to-one mapping can never duplicate |

**What is not encodable here, by design.** Transition legality (`active → abandoned|merged`,
`open → in_review → …`) needs the old value; SQLite `CHECK` sees only the new row. Those transitions
are enforced by V02–V05 in the write path. Likewise the 10-round cap has a documented manual
override (doc 19 §3) so it is not a `CHECK`; the "no blocking comment", protected-path glob and
ff-only ancestor gates are computed from git + comments, not from a single row.

### D5 — Migration mechanics are cloned from v8, step for step

The v9 step is a **function** step with the same contract as `_migrate_to_v8`:

- reentrant **postcondition** (`_v9_postcondition_met`: six tables + ten indices + eight `repos`
  columns), never "already exists → success";
- explicit `BEGIN IMMEDIATE` / `COMMIT` / `ROLLBACK` on any failure;
- **backup before the first DDL**: `<state.db>.v8.bak` via the SQLite backup API, `.tmp` + rename,
  mode `0600`, **first run wins**, skipped when there is no user data; sha256 + size into the report;
- **structural FK validation** for every v9 table (`PRAGMA foreign_key_list` parent must exist —
  `PRAGMA foreign_key_check` is vacuous on empty child tables) plus a whole-database
  `PRAGMA foreign_key_check` before `COMMIT`;
- one `audit_log` report row (`audit_id='schema.migrate.v9'`, `subject='v8->v9'`, payload with
  versions, tables, indices, `repos_columns`, the candidate-copy result and the backup metadata);
- failure leaves the database at v8 and re-raises.

Rationale for keeping the backup even though v9 only adds objects: it is the established
property of these steps ("every upgrade leaves a restorable previous-version backup"), and the
`.v8.bak` is the only way a user can return from v9 to the v8 kernel. D05 owns retention.

### D6 — `candidates → submissions` mapping supersets doc 18 §2.3

Doc 18 §2.3 maps `proposed|pending → open`, `approved → accepted`, `rejected → rejected`,
`merged → merged`. **The shipped M3 kernel never writes `proposed`/`pending`/`merged`** — its
`REVIEW_STATES` are `local_only|pushed|pr_open|approved|rejected` (`domain/models.py:387`). A mapping
that only follows doc 18 would silently leave every real `local_only`/`pushed`/`pr_open` candidate
without a state. So the migration maps the union and records the decision:

| `candidates.review_state` | `submissions.state` | Source |
|---|---|---|
| `proposed`, `pending` | `open` | doc 18 §2.3 |
| `local_only`, `pushed` | `open` | shipped M3 vocabulary (no PR yet) |
| `pr_open` | `in_review` | shipped M3 vocabulary (a PR is open ⇒ review in progress) |
| `approved` | `accepted` | doc 18 §2.3 |
| `rejected` | `rejected` | doc 18 §2.3 |
| `merged` | `merged` | doc 18 §2.3 |
| anything else | `abandoned` | fail-safe: not an active submission; the distinct values are recorded in the report's `unmapped` list, and the untouched `candidates` row keeps the original value |

Other copy rules: `submission_id = 'legacy:' || candidate_id` (a namespace distinct from future
ULIDs — `legacy_candidate_id` already carries the identity, and reusing it as PK would collide on
the first re-submission under the same id); `workstream_id` NULL (no workstream existed in M3);
`repo_id`/`bot_id` resolved through `candidates → tasks → bots` (v7 `bots` is still repo-bound until
D03); `title = branch`; `body` NULL; `updated_at = created_at` (the state mapping is a vocabulary
translation, not a user-visible transition). The copy is **count-guarded**: if the join yields fewer
rows than `SELECT COUNT(*) FROM candidates`, the migration raises and rolls back — a copy that
silently drops history is worse than a failed upgrade. `candidates` is not modified; new writes go to
`submissions` (doc 18 §2.3 freezes the old table).

`protected_paths_json` is **not** `CHECK(json_valid(...))`: JSON1 is only guaranteed built into
SQLite ≥ 3.38 while this repo only requires ≥ 3.15 (D01 D6's portability rule). The read path
applies doc 18's "default paths when `[]`" rule (V01), not the schema.

### D7 — Indices: doc 18 §4 minimum plus what the review queries need

Ten indices: `worktrees_repo_bot` (unique, doc 18 §4), `worktrees_lease_run` (doc 18 §4),
`worktrees_active_lease_per_bot` (partial unique, doc 19 §1), `workstreams_repo_branch` (unique,
doc 18 §4), `submissions_repo_state_updated` (doc 18 §4), `submissions_active_per_workstream`
(partial unique, doc 19 §3), `submissions_legacy_candidate` (partial unique, §2.3 one-to-one),
`review_rounds_submission_round` (unique, doc 18 §4), `review_comments_round` and
`review_decisions_round` (child-side lookups: "list this round's comments/decisions"). Doc 18 §4 is
labelled a minimum, and an unindexed FK child column is a full scan on every review page.

### D8 — Existing version-pinning tests are relaxed, historical-step tests stay exact

`tests/test_schema_v8.py` is the v8 step's proof. Where it pins *the current version* it now accepts
v9 the way D01 relaxed `tests/test_bot_charter.py`'s v6 pin (`>= 8` / `== SCHEMA_VERSION`); where it
pins the v8 step's own objects/behaviour (twelve tables, seven indices, `tasks.thread_id`, the v7
fixture replay at `user_version=7`, the `.v7.bak` contents) it stays exact. The audit-log assertions
select the **v8 report row by `audit_id`** instead of assuming `COUNT(*) == 1`, because a v9 database
now legitimately carries two reports. `test_newer_schema_is_refused...` uses
`SCHEMA_VERSION + 1` (= v10) instead of the literal `9`, which v9 now claims for itself.

### D9 — No new module, no new dependency, no read API

The migration lives in `storage/db.py` (standard-library `sqlite3` only). No tables are exposed
through a store yet: V01–V05 add the queries/behaviour. `scripts/gate-layers.py` is unchanged (no
new module); `runtime/`, `remote/`, `web/` are untouched.

### D10 — Reverse injections (09 §2.1)

| # | Injected defect | Must turn red |
|---|---|---|
| D02 #1 | remove the worktree lease-coupling `CHECK` | `test_worktree_states_and_leases_are_constrained` |
| D02 #2 | remove `submissions_active_per_workstream` from `_V9_INDICES` | `test_submission_states_ff_only_data_and_active_uniqueness` |
| D02 #3 | skip the `candidates → submissions` copy (insert nothing) | `test_candidates_are_copied_into_submissions_with_mapped_states` |

Each injection must fail with an **assertion**, not an unexpected exception (the harness at
`tests/test_reverse_checks.py` enforces this).

### D11 — What "tested on a real v8 DB" means

The v9 fixture replays the **shipped** migration code (`_MIGRATIONS[:8]`, v8 included) on a real
temp SQLite file, seeds v7-shaped rows and v8 runtime rows, stamps `user_version=8`, and only then
opens it with `open_state_db`. No hand-written v8 DDL in the test; no mocks anywhere.

## 5. Schema (authoritative DDL)

Executed in this order inside the v9 transaction (parents before children; `worktrees.lease_run_id`
references v8's `runs`, which already exists).

`repos` (§2.1) — `ALTER TABLE … ADD COLUMN`, no rebuild, existing rows take the defaults:

```sql
ALTER TABLE repos ADD COLUMN remote_kind TEXT NOT NULL DEFAULT 'local'
    CHECK (remote_kind IN ('local', 'github'));
ALTER TABLE repos ADD COLUMN remote_owner TEXT;
ALTER TABLE repos ADD COLUMN remote_name TEXT;
ALTER TABLE repos ADD COLUMN remote_id TEXT;
ALTER TABLE repos ADD COLUMN default_remote_branch TEXT;
ALTER TABLE repos ADD COLUMN review_policy TEXT NOT NULL DEFAULT 'auto'
    CHECK (review_policy IN ('auto', 'assisted', 'manual'));
ALTER TABLE repos ADD COLUMN protected_paths_json TEXT NOT NULL DEFAULT '[]';
ALTER TABLE repos ADD COLUMN updated_at REAL;
```

```sql
CREATE TABLE worktrees (
    worktree_id  TEXT PRIMARY KEY,
    repo_id      TEXT NOT NULL REFERENCES repos(repo_id),
    bot_id       TEXT NOT NULL REFERENCES bots(bot_id),
    path         TEXT NOT NULL,
    branch       TEXT,
    base_sha     TEXT,
    state        TEXT NOT NULL CHECK (state IN ('absent', 'ready', 'dirty', 'leased', 'released')),
    lease_run_id TEXT REFERENCES runs(run_id),
    created_at   REAL NOT NULL,
    updated_at   REAL NOT NULL,
    CHECK ((state = 'leased') = (lease_run_id IS NOT NULL))
);

CREATE TABLE workstreams (
    workstream_id TEXT PRIMARY KEY,
    repo_id       TEXT NOT NULL REFERENCES repos(repo_id),
    bot_id        TEXT NOT NULL REFERENCES bots(bot_id),
    branch        TEXT NOT NULL,
    base_sha      TEXT NOT NULL,
    state         TEXT NOT NULL CHECK (state IN ('active', 'abandoned', 'merged')),
    created_at    REAL NOT NULL,
    updated_at    REAL NOT NULL
);

CREATE TABLE submissions (
    submission_id       TEXT PRIMARY KEY,
    repo_id             TEXT REFERENCES repos(repo_id),
    workstream_id       TEXT REFERENCES workstreams(workstream_id),
    bot_id              TEXT REFERENCES bots(bot_id),
    head_sha            TEXT NOT NULL,
    base_sha            TEXT NOT NULL,
    title               TEXT NOT NULL,
    body                TEXT,
    state               TEXT NOT NULL CHECK (state IN ('open', 'in_review', 'changes_requested',
                                                       'accepted', 'merged', 'rejected', 'abandoned')),
    legacy_candidate_id TEXT,
    created_at          REAL NOT NULL,
    updated_at          REAL NOT NULL
);

CREATE TABLE review_rounds (
    round_id        TEXT PRIMARY KEY,
    submission_id   TEXT NOT NULL REFERENCES submissions(submission_id),
    round_no        INTEGER NOT NULL CHECK (round_no >= 1),
    state           TEXT NOT NULL,
    reviewer_bot_id TEXT REFERENCES bots(bot_id),
    started_at      REAL,
    finished_at     REAL,
    decision        TEXT,
    UNIQUE (submission_id, round_no)
);

CREATE TABLE review_comments (
    comment_id  TEXT PRIMARY KEY,
    round_id    TEXT NOT NULL REFERENCES review_rounds(round_id),
    path        TEXT,
    line        INTEGER,
    body        TEXT NOT NULL,
    author_kind TEXT NOT NULL,
    bot_id      TEXT REFERENCES bots(bot_id),
    severity    TEXT,
    created_at  REAL NOT NULL
);

CREATE TABLE review_decisions (
    decision_id TEXT PRIMARY KEY,
    round_id    TEXT NOT NULL REFERENCES review_rounds(round_id),
    decision    TEXT NOT NULL,
    body        TEXT,
    decided_by  TEXT NOT NULL,
    created_at  REAL NOT NULL
);

CREATE UNIQUE INDEX worktrees_repo_bot ON worktrees (repo_id, bot_id);
CREATE INDEX worktrees_lease_run ON worktrees (lease_run_id);
CREATE UNIQUE INDEX worktrees_active_lease_per_bot ON worktrees (bot_id) WHERE state = 'leased';
CREATE UNIQUE INDEX workstreams_repo_branch ON workstreams (repo_id, branch);
CREATE INDEX submissions_repo_state_updated ON submissions (repo_id, state, updated_at DESC);
CREATE UNIQUE INDEX submissions_active_per_workstream ON submissions (workstream_id)
    WHERE state IN ('open', 'in_review', 'changes_requested');
CREATE UNIQUE INDEX submissions_legacy_candidate ON submissions (legacy_candidate_id)
    WHERE legacy_candidate_id IS NOT NULL;
CREATE UNIQUE INDEX review_rounds_submission_round ON review_rounds (submission_id, round_no);
CREATE INDEX review_comments_round ON review_comments (round_id);
CREATE INDEX review_decisions_round ON review_decisions (round_id);
```

(`UNIQUE (submission_id, round_no)` in the table is additionally expressed as the named unique
index `review_rounds_submission_round`, per D01 D5 — the table clause is kept because doc 18 spells
it there.)

The candidate copy (§2.3, ruling D6):

```sql
INSERT INTO submissions
    (submission_id, repo_id, workstream_id, bot_id, head_sha, base_sha, title, body, state,
     legacy_candidate_id, created_at, updated_at)
SELECT 'legacy:' || c.candidate_id, b.repo_id, NULL, t.bot_id, c.head_sha, c.base_sha, c.branch,
       NULL,
       CASE c.review_state
           WHEN 'proposed' THEN 'open'
           WHEN 'pending' THEN 'open'
           WHEN 'local_only' THEN 'open'
           WHEN 'pushed' THEN 'open'
           WHEN 'pr_open' THEN 'in_review'
           WHEN 'approved' THEN 'accepted'
           WHEN 'rejected' THEN 'rejected'
           WHEN 'merged' THEN 'merged'
           ELSE 'abandoned'
       END,
       c.candidate_id, c.created_at, c.created_at
FROM candidates AS c
JOIN tasks AS t ON t.task_id = c.task_id
JOIN bots AS b ON b.bot_id = t.bot_id;
```

## 6. Boundary matrix (enumerated from the state machines, not the happy path)

| Entity / machine | Boundary (doc 19) | What must happen |
|---|---|---|
| worktree | `state` outside the five values | refused (CHECK) |
| worktree | `leased` without `lease_run_id` | refused (lease-coupling CHECK) |
| worktree | `lease_run_id` set on a non-`leased` state (`ready`/`dirty`/`absent`/`released`) | refused (same CHECK — release must clear the lease) |
| worktree | a second `leased` worktree for one Bot (another repo) | refused (`worktrees_active_lease_per_bot`) |
| worktree | a second worktree for one `(repo_id, bot_id)` | refused (`worktrees_repo_bot`) |
| worktree | `path` NULL | refused (`NOT NULL`, doc 18) |
| worktree | no `repo_id` / no `bot_id` / no `lease_run_id` parent | refused (FK) |
| workstream | `state` outside the three values | refused (CHECK) |
| workstream | `branch` reused in the same repo (any state: `active`/`abandoned`/`merged`) | refused (`workstreams_repo_branch` — "unique per repo, abandoned keeps the branch") |
| workstream | same `branch` in a *different* repo | allowed (uniqueness is per repo) |
| workstream | `base_sha` NULL (rebases are "onto the recorded base") | refused (`NOT NULL`) |
| submission | `state` outside the seven values | refused (CHECK) |
| submission | second active (`open`/`in_review`/`changes_requested`) for one workstream | refused (partial unique) |
| submission | second `changes_requested` together with a fresh `open` for the same workstream | refused (same index) |
| submission | terminal (`accepted`/`merged`/`rejected`/`abandoned`) + a new `open` for the same workstream | allowed (the previous submission is settled) |
| submission | two legacy rows, `workstream_id IS NULL` | allowed (pre-workstream history) |
| submission | `head_sha` or `base_sha` NULL (ff-only data) | refused (`NOT NULL`) |
| submission | `legacy_candidate_id` reused | refused (`submissions_legacy_candidate`) |
| submission | `workstream_id` pointing at a missing workstream | refused (FK) |
| review round | `round_no = 0` / negative | refused (CHECK) |
| review round | duplicate `(submission_id, round_no)` | refused (unique index) |
| review round | `round_no` 2 for a submission with no round 1 | **allowed by the schema** — ordering across rounds needs history; V04 enforces "round n+1 only after changes_requested" |
| review round | `round_no` 11 (cap) | **allowed by the schema** — doc 19 §3 allows a manual override; V04 enforces the cap + reason |
| review comment / decision | `round_id` pointing at a missing round | refused (FK) |
| review comment | `body` NULL | refused (`NOT NULL`) |
| review decision | `decision` / `decided_by` NULL | refused (`NOT NULL`) |
| review round | `state` arbitrary string | **allowed** — no closed vocabulary in doc 18 (D3); D04 defines it |
| repos | `remote_kind` not `local`/`github` | refused (CHECK) |
| repos | `review_policy` not `auto`/`assisted`/`manual` | refused (CHECK) |
| repos | historical row after upgrade | `remote_kind='local'`, `review_policy='auto'`, `protected_paths_json='[]'`, `updated_at IS NULL` |
| repos | `protected_paths_json` not JSON | **allowed** (no JSON1 dependency, D6); V01 validates at the read/write boundary |
| migration | fresh install | v9 directly, no `.bak` |
| migration | real v8 DB | upgrade keeping every v7+v8 row, `.v8.bak` written first |
| migration | re-open at v9 | no-op |
| migration | failure mid-step | roll back to v8, `.v8.bak` already on disk, error propagates |
| migration | SIGKILL after `COMMIT`, before version write | re-enter, detect postcondition, advance version, keep the untouched `.v8.bak` |
| migration | `user_version = 10` | `doctor` fail, file untouched |
| candidates | `local_only` / `pushed` / `pr_open` / `approved` / `rejected` (shipped M3) | mapped (D6), one submission each |
| candidates | a state outside the union | `abandoned` + recorded in the report's `unmapped` |
| candidates | candidate whose `task`/`bot` chain is missing (FK-corrupt legacy DB) | migration aborts (count guard + FK check) |

## 7. Recovery / rollback path (documented, not automated)

There is no down-migration (D01 D9). To return to the v8 kernel:

```bash
# 1. stop the kernel (never copy a live SQLite database)
# 2. keep the v9 database for forensics, restore the v8 snapshot
mv ~/.postel/state.db ~/.postel/state.db.v9-kept
cp ~/.postel/state.db.v8.bak ~/.postel/state.db
rm -f ~/.postel/state.db-wal ~/.postel/state.db-shm
```

If the backup is missing (fresh install: there was no data to back up) there is nothing to go back
to. D05 owns the user-facing restore tooling; this slice only guarantees the file is a genuine,
openable v8 database (AC6).

## 8. Acceptance → test mapping

All tests are real-file SQLite databases under `tmp_path`; nothing is mocked. The v8 fixture is
built by replaying the **shipped** `_MIGRATIONS[:8]`.

| Acceptance | Test |
|---|---|
| AC1 | `tests/test_schema_v9.py::test_v8_database_upgrades_to_v9_and_keeps_every_row` |
| AC2 | `tests/test_schema_v9.py::test_fresh_database_is_created_at_v9_with_all_repo_tables` |
| AC3 | `tests/test_schema_v9.py::test_reopening_a_v9_database_is_a_no_op` |
| AC4 | `tests/test_schema_v9.py::test_failed_v9_step_leaves_the_v8_database_unchanged` |
| AC5 | `tests/test_schema_v9.py::test_crash_between_v9_commit_and_version_write_is_reentrant` |
| AC6 | `tests/test_schema_v9.py::test_upgrade_leaves_a_restorable_v8_backup_with_a_checksum_report` |
| AC7 | `tests/test_schema_v9.py::test_worktree_states_and_leases_are_constrained` |
| AC8 | `tests/test_schema_v9.py::test_workstream_branch_collision_is_refused` |
| AC9 | `tests/test_schema_v9.py::test_submission_states_ff_only_data_and_active_uniqueness` |
| AC10 | `tests/test_schema_v9.py::test_review_round_ordering_and_decisions_are_constrained` |
| AC11 | `tests/test_schema_v9.py::test_repos_remote_columns_get_defaults_and_enums` |
| AC12 | `tests/test_schema_v9.py::test_candidates_are_copied_into_submissions_with_mapped_states` |
| AC13 | `tests/test_schema_v9.py::test_repo_domain_indices_exist_and_are_used` |
| AC14 | `tests/test_schema_v9.py::test_newer_schema_is_refused_by_doctor_and_left_untouched` |
| AC15 | `bash scripts/check.sh all`; `tests/test_reverse_checks.py` injections `D02 #1..#3` |

Reverse injections (09 §2.1), each must turn its named test **red** for an assertion reason:

| # | Injected defect | Must turn red |
|---|---|---|
| D02 #1 | drop the `worktrees` lease-coupling `CHECK` | `test_worktree_states_and_leases_are_constrained` |
| D02 #2 | drop `submissions_active_per_workstream` from the v9 indices | `test_submission_states_ff_only_data_and_active_uniqueness` |
| D02 #3 | skip the `candidates → submissions` copy | `test_candidates_are_copied_into_submissions_with_mapped_states` |

## 9. Executable evidence (commands the author ran)

Every behaviour assertion above has a runnable command. The tail is quoted next to the command;
actual outputs are appended to the PR body (09 §3.4 — numbers copied from the command, never from
memory).

```bash
# The slice's own acceptance tests (real temp SQLite files, real v8 fixture).
uv run pytest tests/test_schema_v9.py
# expected: 14 passed

# The v8 suite whose version pins this slice relaxed (must stay green).
uv run pytest tests/test_schema_v8.py
# expected: 11 passed

# The other version-agnostic migration/recovery tests.
uv run pytest tests/test_bot_charter.py tests/test_bind.py tests/test_recovery.py tests/test_doctor.py
# expected: all passed

# The reverse locks (09 §2.1): each injected defect turns its named test red.
uv run pytest tests/test_reverse_checks.py -k "D02"
# expected: 3 passed

# 09 §1.1 spec-first: the branch's first commit is this document.
uv run python scripts/check-spec-first.py
# expected: ✅ 09 §1.1 spec-first OK

# Quality gates.
bash scripts/check.sh all
# expected tail: 质量门禁全部通过
```

## 10. DoD checklist (09)

- [ ] Spec is the **first commit** of the branch (`docs(d02): …`), branch
      `feat/d02-repo-schema`, one PR.
- [ ] `bash scripts/check.sh all` green; tail quoted in the PR body.
- [ ] Each new hard constraint has a reverse injection (D02 #1–#3).
- [ ] Code map updated: `03-modules/storage-db.md` (header line count, symbol table line numbers,
      v9 DDL section, migration rules, test table), `03-modules/README.md` row,
      `01-overview.md` `SCHEMA_VERSION` row, `05-change-impact.md` migration/impact rows.
- [ ] `docs/design/18-schema-v8.md` §6 records D01=v8, D02=v9, D03=v10, append-only. §1–§5 are
      not rewritten.
- [ ] No new module → `scripts/gate-layers.py` unchanged; no `runtime/`, `remote/`, `web/` edits.
- [ ] No new dependency; standard-library `sqlite3` only.
- [ ] Migration failure rollback-tested (AC4) and the downgrade refusal documented (§7/AC14).
- [ ] Existing version-pinning tests relaxed to "current" without weakening any historical-step
      assertion (D8).

## 11. Open questions / notes for the wave-1 lead

1. ~~**Doc 18 §2.3 vocabulary is wrong against the shipped kernel**~~ — **closed in this PR** at
   the lead's review request: [18 §2.3.1](../18-schema-v8.md#231-amendment-d02-2026-11-30-the-vocabulary-m3-actually-wrote)
   is an amendment paragraph recording (a) the vocabulary M3 actually wrote
   (`local_only|pushed|pr_open|approved|rejected`), (b) the union mapping this slice implements
   (`proposed|pending|local_only|pushed → open`, `pr_open → in_review`, `approved → accepted`,
   `rejected → rejected`, `merged → merged`, anything else → `abandoned` + reported), and
   (c) that `candidates` stays byte-for-byte frozen. §2.3's original rows are untouched, so §1–§5
   contracts were not rewritten — the correction is recorded additively, like §6.1.
2. ~~**Spec-first guard** only accepted `docs(sN):` + `S<N>-*.md`~~ — **closed on main**: #49
   (`chore(gates): accept wave-1 slice names in the spec-first guard`) widened the prefixes to
   `S/R/G/D/V/U/Q`, which this branch merged before publishing. `scripts/check-spec-first.py` now
   reports `✅ 09 §1.1 spec-first OK` for the first commit (`docs(d02): …` +
   `docs/design/issues/D02-repo-schema.md`). Nothing left for this slice to do.
3. **Review vocabularies** (`review_rounds.state`, `review_decisions.decision`,
   `review_comments.author_kind`/`severity`) are deliberately unconstrained (D3). D04 must define
   them when the RPC contract lands; after a release adding a `CHECK` needs a table rebuild.
4. **Round cap / transition legality** are not schema-enforceable (D4/§6); V04 owns them. If V04
   wants the cap in SQLite it must add it as a new column constraint in a later appended step — the
   cost is a table rebuild, so deciding now is cheaper.
5. **`.v8.bak` retention** (how many releases it survives) belongs to D05; this slice only guarantees
   it is written correctly and never overwritten.
