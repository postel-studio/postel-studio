# D04a · State normalization — global Bot ids, tombstones, account store, review vocabularies

- **Milestone** M4 · **Deps** D03 (schema v10, merged `0a97471`) · **Priority** P0 · **Lane** C (data/domain)
- **Plan amendment**: split from D04. D04 (RPC / events / capability wiring) follows this slice; this
  slice owns the **state decisions D03's review deferred** and that D04's RPC must not invent.
- **User path**: a Bot created after the M4 upgrade gets a **stable global id** and keeps its memory
  space even when it is not bound to a repo; a deleted Bot disappears from the roster but history
  (threads, messages, markers) still renders it and it can be restored; the user's existing GitHub
  connection is mirrored into the new `remote_accounts` table **without the token**; and illegal
  review/permission values are refused at the declaration boundary instead of being written as
  free-form strings that a later reviewer flow would have to guess about.

This document is the contract. Field names, error codes, id shapes and closed vocabularies below are
frozen once this commit lands (09 §1.1). Open questions are in §11.

## 1. Background

D03 shipped schema **v10** and deliberately left six state decisions to D04
([D03 §11](D03-bots-remote-schema.md#11-open-questions--notes-for-the-wave-1-lead)):

1. M3's `bot.create` pre-check is repo-scoped while `bots_name_nocase` is global — the unique index
   refuses a same-name Bot in *another* repo **after** the memory directory was created
   (D03 Q1).
2. `Bot.repo_id` has no home in v10; a Bot with no origin repo reads `repo_id=""` and the memory
   path would leak an empty segment (D03 Q2).
3. Bot ids are still M3's `{repo_id}/{name}` while doc 14 assumes ULIDs; D04 mints ULIDs for **new**
   bots (D03 Q3).
4. `permission` has no DB-level CHECK; D04 must decide where the ladder is enforced (D03 Q4).
5. Tombstone orchestration / rename / restore semantics are not in D03's store surface (D03 Q5).
6. The v10 remote tables exist but G02's token-free `account.json` is not migrated onto them, and
   review vocabularies are not yet contractual (D02 D3, D03 Q6).

D04a closes exactly those. It is **append-only against v10**: no table is rebuilt, no column is
added, and the final M4 schema version stays **10** (18 §6.1). Everything in this slice is a
domain constant, a store read/write surface, or a pure path/vocabulary decision — the WS/RPC
surface is D04's, and it must consume these names instead of re-deciding them.

## 2. Acceptance criteria

Each criterion is observable behaviour. Test names map in §7; every test uses a real SQLite file
under `tmp_path` (no mocks) and a real temporary state root for the filesystem assertions.

| # | Acceptance |
|---|---|
| AC1 | **New Bots get stable global ids.** `BotStore.create(name=...)` mints `bot_<ULID>` (31 chars: 4-char prefix + 26-char Crockford ULID, uppercase), inserts the row and creates the memory space at `<state root>/bots/bot_<ulid>/` (lowercase on disk). The same id survives reopen; ids are never reused. |
| AC2 | **Legacy ids keep working with no rebuild.** A pre-v10 `{repo_id}/{name}` id created by the shipped v10 migration is still resolvable (`get`, `get_global`), its memory path is unchanged (`<state root>/bots/<repo_id>/<name>`), and its rows are not rewritten by this slice. Path derivation for a malformed/empty legacy id falls back to a hashed token — **no empty path segment, no `repo_id=""` path**. |
| AC3 | **The global name is validated before any side effect.** Creating a Bot whose name collides globally (exact or case-only, regardless of origin repo) fails with `ALREADY_EXISTS` and leaves **no Bot row and no memory directory**. An invalid name (shape) fails with `INVALID_PARAMS` before the filesystem or the row. A name held by a **tombstoned** Bot is still occupied (`ALREADY_EXISTS`) — deletion does not release names. |
| AC4 | **Tombstones are a read-path contract.** `tombstone()` (already shipped) is joined by `list_global(include_deleted=False)` (roster) which excludes tombstones and `get_global()` which includes them; a tombstoned Bot keeps its rows and its name, `tombstone()` stays idempotent (first timestamp wins), and `restore()` clears `deleted_at`. |
| AC5 | **Rename semantics.** `rename(bot_id, new_name)` validates the new name, refuses a global collision with `ALREADY_EXISTS`, refuses a **tombstoned** Bot with `INVALID_PARAMS` (doc 14 §5.1: identity survives deletion unchanged), is idempotent when the name is unchanged, and keeps `bot_id` — historical markers keep pointing at the same Bot. |
| AC6 | **Hard purge is explicitly out of M4.** No purge/delete-row API exists in `BotStore`; the store docstring and this spec record that only explicit future tooling purges, never automatically (doc 14 §5.3). The tombstone is the only deletion path. |
| AC7 | **Provider migration for new runs.** `provider='acp-legacy'` (and `NULL`) resolve through `provider_for_new_run()` to the configured native provider/model; any other stored provider is kept. Historical rows are **not rewritten** (history keeps `acp-legacy`); the function is the documented seam A01 consumes. |
| AC8 | **The remote account is mirrored onto v10 without the token.** `migrate_legacy_github_account()` reads G02's token-free `account.json` shape, upserts one `remote_accounts` row (`platform='github'`, `UNIQUE(platform, login)`), sets `token_ref='github.access_token'` (the vault entry name, not a secret), is **idempotent** (a second run reports `unchanged` and does not duplicate/rewrite), and leaves the JSON file untouched as rollback material. |
| AC9 | **Corrupt / partial / absent account files fail closed.** Absent file → `absent` (no row, no error). Empty envelope (`{"version":1,"account":null}`) → `disconnected` (no write; an existing row is not deleted — disconnect is D04's RPC). Corrupt JSON, wrong envelope version, missing login, malformed scopes/timestamps → `LegacyAccountError` with **no DB write** (G02 D7's fail-closed rule, reused). |
| AC10 | **No secret material in the database.** After migrating an account whose access token is a known sentinel in the vault, the sentinel does not appear in `remote_accounts` (any column), in `sqlite_master`, or in the raw `state.db` bytes; `token_ref` is the vault entry name and the vault remains the only secret store. |
| AC11 | **Review vocabularies are closed and enforced at write time.** `review_rounds.state` ∈ `{open, decided, abandoned}` and `review_decisions.decision` ∈ `{accepted, changes_requested, rejected}` are domain constants; `ReviewStore` refuses anything else with `INVALID_PARAMS` **before** inserting, refuses illegal round transitions and a second decision for one round, and keeps `review_rounds.decision`/`finished_at` consistent with `state`. |
| AC12 | **Permission is validated at the domain boundary.** The M4 new-Bot set is frozen to `{L1, L2, L2+}` (the prototype's new-Bot dialog, D29 parity); `L0`/`L3`/`L4` are refused with `NOT_SUPPORTED`, any other value with `INVALID_PARAMS` — both codes already exist in 07 §1.3 (**no new code**). The update path additionally accepts `L0` (existing M3 Bots must stay editable). No DB CHECK is added (18 §2.2: the ladder stays in `domain/`). |
| AC13 | **Backward compatibility.** The shipped suites for schema v8/v9/v10, the M3 Bot API (`test_bot_create.py`, `test_bot_charter.py`), dispatch/recovery/review stay green; `tests/test_reverse_checks.py` gains **two** append-only injections (D04a #1/#2) and every historical lock still fires. |
| AC14 | `bash scripts/check.sh all` is green, the code map is updated, `docs/design/18-schema-v8.md` gains only additive amendments (§2.2 permission note, §3.2 review vocabularies, §3.3 account-store mapping), and no `runtime/`, `remote/`, `web/`, `api/` file is edited. |

## 3. Scope

**In scope**

- `src/postel_studio/domain/state.py` (new, L0, pure): global Bot id mint/parse, path token,
  permission write validation, review vocabularies + transitions, provider-for-new-run mapping.
- `src/postel_studio/storage/paths.py`: id-derived memory/workspace paths (legacy layout preserved,
  malformed ids hashed, containment asserted).
- `src/postel_studio/storage/db.py`: `BotStore` global surface (`create`, `get_global`,
  `find_by_name`, `list_global`, `rename`, `restore`), `RemoteAccountStore` + the legacy account
  migration, `ReviewStore`.
- `tests/` (new files + append-only `test_reverse_checks.py`), `docs/codemap/`,
  `docs/design/18-schema-v8.md` (additive amendments), `scripts/gate-layers.py` (one new module).
- `docs/design/issues/D04a-state-normalization.md` (this file).

**Out of scope**

- Any WS/RPC method, event topic, capability flag or page (D04 / U-lane).
- Any schema change: no rebuild, no new column, no v11. v10 stays the final M4 schema.
- Hard purge tooling, tombstone orchestration hooks (cancel run / abandon submission / release
  worktree / audit) — D04's `bot.delete` composes the store primitive shipped here.
- Rewiring `api/bots.py` (M3 handler) or `remote/github/service.py` (G02). Both keep working
  unchanged; D04 and G02's follow-up slice call the new seams.
- The remote-account JSON file is **not** deleted or rewritten: until D04 switches the read path,
  G02's file stays the runtime truth and the DB row is a mirror (a later slice removes the file
  only after its own backup/rollback story).

## 4. Decisions (contract)

### D1 — Global Bot id shape and the legacy id namespace

New ids are `bot_` + **uppercase** ULID: `bot_01J8Z3K4M5N6P7Q8R9S0T1V2W3` (4 + 26 = 34 chars;
`ULID` is `domain/models.py:ulid()`). Uppercase matches doc 14 §2's marker contract
(`<postel-b-<BOT_ULID>>`); G05 strips the `bot_` prefix and carries the bare 26-char ULID, so
**the marker body is `bot_id[4:]`** and no second id format exists.

The prefix is the discriminator:

| id | meaning | path token |
|---|---|---|
| `bot_<ULID>` | global identity (new Bots) | `bot_<ulid lowercased>` (already FS-safe) |
| `<12-hex>/<name>` | legacy M3 identity, preserved byte-for-byte by D03 | `<12-hex>/<name>` unchanged |
| anything else | malformed legacy / hand-edited DB | `legacy-<sha256(id)[:24]>` |

`bot_id` stays **opaque and never reused**. This slice does not rewrite any existing id — rewriting
would break every child FK and every marker reference (D03 Q3).

### D2 — The global name key is `casefold`, validated before side effects

The DB index `bots_name_nocase` uses SQLite `NOCASE` (ASCII case-insensitive). The domain pre-check
therefore compares `name.casefold()` in Python; for the Bot-name whitelist
(`^[a-z][a-z0-9-]{0,31}$`, ASCII only) `casefold` and SQLite `NOCASE` agree, so the pre-check and
the index cannot disagree on any name the whitelist admits. `create` order is fixed:

1. name shape (`bot_name_ok` → `INVALID_PARAMS`), 2. permission (`INVALID_PARAMS` /
`NOT_SUPPORTED`), 3. **global name pre-check inside `BEGIN IMMEDIATE`** (`ALREADY_EXISTS`),
4. memory directory, 5. row insert, commit.

Because the pre-check runs under the write lock, the check and the insert cannot interleave; an
`IntegrityError` from step 5 is therefore a bug, not a name race, and surfaces as `INTERNAL`
(a constraint violation is not silently re-labelled a user error). If step 4 fails, the transaction
is rolled back and no row exists (a leftover directory is removed best-effort).

### D3 — Tombstone semantics: rename only while alive, restore never renames

- `tombstone` is the **only** deletion path in M4; rows are never deleted (`purge` absent).
- `rename` refuses a tombstoned Bot (`INVALID_PARAMS`) — doc 14 §5.1 keeps the deleted Bot's name
  and colour so history renders "the Bot it was".
- `restore` clears `deleted_at` only; it never renames. The name cannot have been taken meanwhile:
  the tombstoned row still owns it under `bots_name_nocase` (D03 AC8), so restore cannot collide.
- The roster (`list_global`) excludes tombstones; `get_global` includes them (renderer identity
  lookup). This mirrors D03's `list_for_repo(include_deleted=False)` / `get` split at the global
  level.

### D4 — Provider migration is a read-time mapping, never a data rewrite

`provider_for_new_run(stored_provider, stored_model, *, configured_provider, configured_model)`
returns the native `(provider, model)` pair a **new run** uses. `NULL` and `"acp-legacy"` map to the
configuration; every other stored provider passes through unchanged. Rows are not rewritten: an old
run rendered from history must keep saying `acp-legacy` (A01 removes ACP as a live path but history
is immutable). The function is pure, so A01 can call it without a DB.

### D5 — `remote_accounts` mirror: `token_ref` is the vault entry name

The migration maps G02's account JSON onto v10 as follows (absent columns are **not** invented):

| `remote_accounts` | source |
|---|---|
| `account_id` | `acct_` + `sha256("github\0" + login)[:24]` — deterministic, so a re-run is idempotent |
| `platform` | `"github"` |
| `login` | `account.login` |
| `display_name` | `account.display_name` (G02 already defaults it to `login`) |
| `avatar_url` | `NULL` (not in the token-free JSON) |
| `scopes` | JSON array text (deterministic `json.dumps(..., sort_keys=True)`) |
| `token_ref` | `"github.access_token"` — **the vault entry name**, the exact key G02's `Vault.get` takes |
| `created_at` | `account.connected_at` |
| `last_used_at` | `NULL` (the migration cannot invent a use) |

Not representable in v10 and therefore left in the JSON file: `auth_kind`, `expires_at`,
`client_id`, `platform_id`. The file is not deleted; a future appended step may add an expiry
column if D04 needs it (recorded in §11).

### D6 — Review vocabularies

The round lifecycle follows doc 19 §3 (round 1 on submit, next round after `changes_requested`):

```
open ──decide──▶ decided
  └──abandon(submission abandoned/integrated)──▶ abandoned
```

- `REVIEW_ROUND_STATES = {open, decided, abandoned}`; terminal states are `decided`/`abandoned`.
- `REVIEW_DECISIONS = {accepted, changes_requested, rejected}`. These are deliberately the
  **submission target states** of doc 19 §3 (`decide(accept) → accepted`, …): recording the outcome
  in the same vocabulary the submission takes means V04 does **not** maintain a translation table
  (a second source of truth for the same three outcomes).
- `review_rounds.state='decided'` ⇔ `decision IS NOT NULL` and `finished_at IS NOT NULL`;
  `open`/`abandoned` have no decision. `ReviewStore.decide` writes the round and the decision row
  atomically and refuses a second decision for the same round.

Both columns stay CHECK-free at the DB level (D02 D3: a migration is the wrong place to invent an
enum). `ReviewStore` is the write boundary; D04/V04 must call the domain validators or this store.

### D7 — Permission: M4 create set is `{L1, L2, L2+}`, update additionally accepts `L0`

Frozen by the prototype's new-Bot dialog (`#nb-perm`: `L1 只读 / L2 可推送工作区 / L2+ 可合并`,
D29 parity) and by doc 11 §5's "worker permission ≤ L1 / L2 / L2+" vocabulary:

| value | create | update | code when refused |
|---|---|---|---|
| `L1`, `L2`, `L2+` | ✅ | ✅ | — |
| `L0` | ❌ | ✅ | `NOT_SUPPORTED` (recognised ladder value, not offered by M4's create dialog; existing `L0` Bots must stay editable) |
| `L3`, `L4` | ❌ | ❌ | `NOT_SUPPORTED` (doc 01 §4: different axis) |
| anything else | ❌ | ❌ | `INVALID_PARAMS` |

Both codes are already in 07 §1.3 — **no new code**. The M3 handler (`api/bots.py`) is untouched
(this slice does not edit `api/`); D04's global `bot.create`/`bot.update` must use these functions,
which is why they live in `domain/`, not in the handler.

## 5. Boundary matrix

Enumerated from the data model, not from the happy path (09 §1.3).

| Entity | States / cases that must be covered |
|---|---|
| Bot id | new `bot_<ULID>`; legacy `<12-hex>/<name>`; legacy with a bad repo segment; empty string; non-string; ULID wrong length; lowercase `bot_` prefix; 27-char body; id with `/` only |
| Bot name | valid 1/32 chars; 33 chars; uppercase; digit-leading; trailing hyphen; empty; non-string; exact duplicate; case-only duplicate; duplicate across different legacy origin repos; duplicate of a **tombstoned** name; rename to own name (no-op); rename to another Bot's name; rename a tombstoned Bot |
| Tombstone | active → tombstone (twice, first timestamp wins); roster excludes; `get_global` includes; restore; restore twice; rename after tombstone; delete a missing id; no purge path |
| Memory/workspace path | global id; legacy id (path unchanged); malformed id (hashed token, no `""` segment); `../` / absolute / NUL-shaped id; workspace `(repo_id, bot_id)` for both id shapes |
| Account JSON | absent; `{"version":1,"account":null}`; corrupt JSON; wrong version; missing login; login wrong type; scopes not a string list; `connected_at` bool; unknown `auth_kind`; valid → created; valid again → unchanged; changed display_name/scopes → updated; two different logins → two rows; token sentinel never in DB |
| Review round | legal `open`; illegal `OPEN`/`pending`/`""`/None; decide `open→decided`; decide twice; decide `abandoned`; abandon `open`; abandon `decided`; decision value illegal; decision row + round row written atomically; unknown round id |
| Permission | `L1`/`L2`/`L2+` create; `L0` create refused / update accepted; `L3`/`L4` refused; `l1`/`L9`/`""`/`None`/`42` refused; error codes exactly `INVALID_PARAMS` / `NOT_SUPPORTED` / `ALREADY_EXISTS` |

## 6. D03 open questions — resolutions

| D03 Q | Resolution in this slice |
|---|---|
| Q1 (repo-scoped pre-check; orphan memory dir) | Closed by D2: the pre-check is global, runs under the write lock **before** the memory directory, and `create` is the only place that mints a Bot row + memory space. D04's RPC calls `BotStore.create`; the M3 handler is unchanged until then. |
| Q2 (`repo_id=""` leaking into memory paths) | Closed by D1/D8 + `storage/paths.py`: memory/workspace paths derive from `bot_id`, never from `Bot.repo_id`; a legacy id with no usable repo segment hashes the whole id. |
| Q3 (ids stay `{repo}/{name}`) | Global ids for **new** Bots, legacy ids preserved verbatim; no id is rewritten, "opaque and never reused" holds for both shapes. |
| Q4 (no DB CHECK for permission) | Domain-boundary validation (D7) with existing 07 §1.3 codes; no CHECK, no rebuild. |
| Q5 (tombstone orchestration) | Store surface only: `tombstone` (shipped), `restore`, `rename`, roster/history reads. Orchestration (cancel run / abandon submissions / release workspace / audit) stays D04's `bot.delete`; hard purge is explicitly out of M4 (AC6). |
| Q6 (`remote_tokens` / vault seam) | No token table. `token_ref` = vault entry name (D5); secrets remain only in the vault; the DB mirror is proven secret-free (AC10). |

## 7. Acceptance → test mapping

All tests use real SQLite files (`tmp_path`) and a real temporary `POSTEL_HOME`; nothing is mocked.

| Acceptance | Test |
|---|---|
| AC1 | `tests/test_bot_identity.py::test_new_bot_gets_a_global_ulid_id_and_memory_space` |
| AC2 | `tests/test_bot_identity.py::test_legacy_bot_id_and_memory_path_are_preserved`; `::test_malformed_legacy_id_hashes_instead_of_leaking_an_empty_repo_segment` |
| AC3 | `tests/test_bot_identity.py::test_duplicate_global_name_is_refused_before_any_side_effect`; `::test_case_only_duplicate_across_origin_repos_is_refused`; `::test_tombstoned_name_stays_occupied`; `::test_invalid_name_is_refused_before_the_filesystem` |
| AC4 | `tests/test_bot_identity.py::test_tombstone_excludes_from_roster_and_keeps_history`; `::test_tombstone_is_idempotent_and_restore_clears_it` |
| AC5 | `tests/test_bot_identity.py::test_rename_keeps_the_id_and_refuses_global_collision`; `::test_rename_refuses_a_tombstoned_bot`; `::test_rename_to_the_same_name_is_a_no_op` |
| AC6 | `tests/test_bot_identity.py::test_bot_store_exposes_no_hard_delete` |
| AC7 | `tests/test_bot_identity.py::test_acp_legacy_provider_maps_to_the_native_provider_for_new_runs` |
| AC8 | `tests/test_remote_accounts.py::test_g02_account_json_is_mirrored_without_the_token`; `::test_migration_is_idempotent`; `::test_changed_account_updates_the_row` |
| AC9 | `tests/test_remote_accounts.py::test_absent_account_file_is_a_no_op`; `::test_disconnected_envelope_writes_nothing`; `::test_corrupt_or_partial_account_file_fails_closed_without_a_write` |
| AC10 | `tests/test_remote_accounts.py::test_token_never_reaches_the_database` |
| AC11 | `tests/test_review_vocabulary.py::test_review_round_state_vocabulary_is_closed`; `::test_review_decision_vocabulary_is_closed`; `::test_review_store_refuses_an_illegal_round_state`; `::test_review_store_refuses_an_illegal_decision`; `::test_round_transitions_are_enforced`; `::test_a_round_can_be_decided_once`; `::test_decide_writes_the_round_and_decision_atomically` |
| AC12 | `tests/test_permission_write.py::test_m4_create_set_is_frozen`; `::test_l0_is_refused_at_create_but_accepted_at_update`; `::test_l3_and_l4_map_to_not_supported`; `::test_unknown_permission_maps_to_invalid_params` |
| AC13 | `bash scripts/check.sh all`; `tests/test_reverse_checks.py` injections `D04a #1..#2` |
| AC14 | `bash scripts/check.sh all`; `python scripts/check-spec-first.py` |

## 8. Reverse injections (09 §2.1)

Each injected defect must turn the **named** test red for an assertion reason.

| # | Injected defect | Must turn red |
|---|---|---|
| D04a #1 | `BotStore.create` skips the global name pre-check (the insert's unique index is the only guard) | `tests/test_bot_identity.py::test_duplicate_global_name_is_refused_before_any_side_effect` — the refusal surfaces as `INTERNAL` instead of `ALREADY_EXISTS` |
| D04a #2 | the legacy account migration stores the token itself in `token_ref` instead of the vault entry name | `tests/test_remote_accounts.py::test_token_never_reaches_the_database` |

## 9. Executable evidence

Every assertion above has a runnable command; the tail is pasted from the command (09 §3.4), filled
in by the implementation commit of this branch.

```text
# The slice's own acceptance tests (real temp SQLite files, real POSTEL_HOME, no mocks).
$ uv run pytest tests/test_bot_identity.py tests/test_remote_accounts.py \
      tests/test_review_vocabulary.py tests/test_permission_write.py
60 passed in 0.27s

# The shipped schema/Bot suites this slice must not disturb.
$ uv run pytest tests/test_schema_v8.py tests/test_schema_v9.py tests/test_schema_v10.py \
      tests/test_bot_create.py tests/test_bot_charter.py
123 passed in 1.67s

# Every reverse lock. Before the main rebase this was 122 historical + D04a #1/#2 = 124;
# the rebased tree also carries G04's six, R04's two and V01's three.
$ uv run pytest tests/test_reverse_checks.py
135 passed in 49.26s

# 09 §1.1 spec-first: the branch's first commit is this document.
$ uv run python scripts/check-spec-first.py
✅ 09 §1.1 spec-first OK

# Quality gates.
$ bash scripts/check.sh all
Required test coverage of 60.0% reached. Total coverage: 90.26%
1667 passed, 1 skipped in 403.48s (0:06:43)
质量门禁全部通过
```

## 10. DoD checklist (09)

- [x] Spec is the **first commit** of the branch (`docs(d04a): …`), branch
      `feat/d04a-state-normalization`, one PR.
- [x] Acceptance → test mapping filled (§7); boundary matrix enumerated from the data model (§5).
- [x] `bash scripts/check.sh all` green; tail quoted in the PR body and §9
      (`1667 passed, 1 skipped` on the rebase onto current main, coverage `90.26%`,
      `质量门禁全部通过`).
- [x] Two reverse injections (D04a #1/#2) added append-only; historical entries untouched
      (`tests/test_reverse_checks.py`: 122 → 124 in this slice; 135 on the rebased tree,
      all green).
- [x] Code map updated: `03-modules/state.md` (new), module index row/line counts,
      `storage-db` symbol table/line numbers + D04a section, `paths` page, `domain` page,
      `02-layers`, `05-change-impact`, `01-overview`/`04-capabilities` line refs.
- [x] `docs/design/18-schema-v8.md` amended additively only (§2.2/§3.2/§3.3 notes); v10 stays final.
- [x] `scripts/gate-layers.py` registers the new module; `runtime/`, `remote/`, `web/`, `api/`
      untouched (`git diff --stat` in the PR body shows it).
- [x] No new dependency; `sqlite3` + stdlib only.
- [x] Every D03 open question answered in §6.

## 11. Open questions / notes for the wave-1 lead

1. **Account-expiry columns are not representable in v10.** `auth_kind` / `expires_at` / `client_id`
   / `platform_id` stay in G02's JSON file (which is not deleted). If D04's `remote.account.list`
   wants expiry, it needs an appended step — this slice deliberately does not add v11 for a mirror.
2. **The JSON file outlives the migration by design.** Deleting it is a destructive data migration
   with its own backup/rollback story (D05 owns backup/restore); until then the migration is a
   no-op on every later startup.
3. **Marker body = `bot_id[4:]`.** D04a mints uppercase `bot_<ULID>` so G05's marker body is the bare
   ULID with no re-encoding. If doc 14's marker ever needs prefixed ids, that is a G05 decision on
   top of this id shape, not a re-mint.
4. **`ReviewStore` is the minimal write boundary, not the review flow.** Round cap (10), stale
   round after `MAIN_MOVED`, submission state transitions and events stay V04/D04. This slice only
   guarantees that the two vocabulary columns cannot receive an invented value.
5. **The spec-first guard needed a one-character widening.** `scripts/check-spec-first.py` accepted
   `<PREFIX><digits>` only, so the *mandated* amendment-slice naming (`D04a-state-normalization.md`,
   first commit `docs(d04a): …`) was reported as a §1.1 violation by a shipped guard. The fix
   accepts a lowercase suffix (`[0-9]+[a-z]?`) and is covered by two new cases in
   `tests/test_spec_first.py` (the pass case and the still-fails-when-spec-is-late case). It is
   outside the six-deliverable list but is a **process prerequisite**, declared in the PR body.
