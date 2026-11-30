# V03 · Workstreams — branch allocation and Bot assignment

- **Milestone** M4 · **Lane** D (repo domain) · **Depends on** V02 (worktree provider, merged
  `da19b3b`), D02 (schema v9 `workstreams`, merged), D04a (id-derived paths/ULIDs, merged).
- **User path**: a Bot is handed a repo → it gets exactly one branch to work on, named after itself
  and its workstream (`bot/<bot-slug>/<ulid>`) and cut from the repo's default branch at a recorded
  base commit; a second Bot (or a second attempt for the same Bot) cannot silently grab a second
  branch in the same repo; abandoning a workstream keeps its branch and every commit on it, and
  tells the caller honestly whether main has since moved so the reviewer can ask for a rebase
  instead of the kernel rewriting history behind their back.

This slice is the **workstream service only**: no WS method, no HTTP route (`D04b` owns
`workstream.allocate/list/get/abandon` frames), no web page (U06/U09 own the Inbox), no submission /
review / integration (V04/V05), no rebase. The typed surface added here is what those slices consume.

## 1. In scope

1. A **branch policy** (`domain/workstreams.py`): `bot/<bot-slug>/<ulid>` (doc 19 §2), the
   workstream id (`ws_` + ULID), the closed state set `active|abandoned|merged`, the transition
   table, and the row value type + store Protocol. **Pure**: no IO, no git, no SQLite.
2. A **store** (`storage/workstream_store.py`) that owns the `workstreams` row: `get` / list by
   repo / list by bot / one-active lookup / insert / abandon, the **one active workstream per
   (repo, bot)** pre-check inside a `BEGIN IMMEDIATE` transaction, and the mapping of the DB's
   `UNIQUE(repo_id, branch)` violation onto the frozen 07 vocabulary. Own connection; **no edit to
   `storage/db.py`**, schema stays **v10**.
3. A **service** (`workstream_service.py`, L3): `allocate` (`(repo, bot)` → branch + `base_sha`
   from the default branch + state `active`), idempotent re-allocation for the same workstream id,
   `abandon` (`active → abandoned`, never deletes the branch/commits/checkout), queries (`get`,
   list by repo/bot, resolve the branch for a run), and `main_moved` / `advanced` freshness **as
   data** for V04/V05 — never an automatic rebase.
4. **Composition with V02**, not a copy: the service builds the `AcquireRequest` V02 needs from the
   recorded workstream (branch, base, D04a bot token, repo root), and asks V02's own store whether
   the Bot holds a lease instead of re-implementing the lease rule.
5. Real-git, real-SQLite tests; codemap; layer registration; two reverse injections; this spec.

## 2. Out of scope

- `workstream.*` RPC frames, payload casing, `ERROR_TEXT` rows and the gateway wiring (D04b). The
  service raises a typed error with a frozen doc-19 / 07 §1.3 code; it never imports `api/`.
- Rebase, WIP checkpoint, branch deletion, worktree removal, submission integration (V04/V05/V06,
  doc 19 §3–§5). V03 records *facts*; it never rewrites the branch.
- Any schema change: no columns, no indices, no migration. `workstreams` is D02's v9 shape.
- Any `repos` / `bots` write. The service reads those rows and refuses on a missing/tombstoned
  parent; it does not create or rename anything.
- Any `web/`, `api/`, `runtime/`, `remote/` change.

## 3. Rulings (contracts; implementers must not change them unilaterally)

### D1 — Three new files, no shared-file edit

| File | Layer | Job |
|---|---|---|
| `src/postel_studio/domain/workstreams.py` | L0 (pure) | id shape, branch policy, state machine, row value type, store Protocol, typed store error |
| `src/postel_studio/storage/workstream_store.py` | L0 (SQLite) | the `workstreams` row: get/list/active/insert/abandon + parent reads |
| `src/postel_studio/workstream_service.py` | L3 (orchestration) | `allocate` / `abandon` / queries / freshness / V02 request builder |

`storage/db.py` is shared with other lane-D slices and owns the migration machinery; V03 adds
**nothing** to it. The new store opens its own connection with `open_state_db` and writes only the
`workstreams` table (plus read-only parent lookups, the same way V02's store pre-checks `repos` /
`bots` / `runs`). The value type lives in `domain/`, not in the service, so the store never imports
an upper layer — V02 had to register a `storage → gitops` peer edge because its Protocol lived in
the provider; V03 avoids that edge entirely.

### D2 — Branch format and the id-derived Bot slug

`bot/<bot-slug>/<workstream-ulid>` per doc 19 §2, with:

- **bot-slug** = `bot_path_token(bot_id)` **lowercased**, i.e. exactly the token V02 uses for the
  worktree directory (`<state root>/worktrees/<repo-id>/<bot-token>/`). Global Bot ids give
  `bot_<26 lowercase Crockford chars>`; v10-migrated legacy ids give their embedded name. The
  branch and the checkout therefore name the Bot the same way, and a **rename cannot move either**
  (D04a D1: paths derive from the id only).
- **workstream-ulid** = the 26-character ULID body of `workstream_id`, lowercased. `workstream_id`
  is `ws_` + ULID (uppercase, `models.ulid`, the one generator the repo has); the `ws_` prefix is the
  row prefix (like `wt_` / `cand_`), the branch carries the ULID itself, which is what doc 19
  spells.
- The full branch must match
  `^bot/[a-z0-9][a-z0-9_-]{0,63}/[0-9a-hjkmnp-tv-z]{26}$` — asserted in `workstream_branch`, so a
  pathological token can never produce a ref git would reject (and `check-ref-format` agreement is
  tested).
- Incoming ids are **case-normalised** (`ws_` + upper body) so `ws_01j8…` and `ws_01J8…` can never
  become two rows; the branch always uses the lower form.

### D3 — Allocation is a reservation, not a git write

`allocate` never creates, moves or deletes a ref. The single creator of `refs/heads/bot/...` stays
**V02's `acquire`** (`git worktree add -b <branch> <path> <base_sha>`, S7 T40's already-paid-for
lesson). Allocation records `branch` + `base_sha` and returns; V02's branch creation from that base
is what makes the pair true. Consequences, all tested:

- after `allocate` the branch does **not** exist in git (the ref snapshot is byte-identical);
- the first `acquire` creates it at the recorded `base_sha`;
- if the branch **already exists** in git when we allocate (a manual branch, or a crashed previous
  kernel), allocation adopts it only when the recorded base is an **ancestor of the branch tip**;
  otherwise the branch has a different base and allocation refuses (D4).

`base_sha` is resolved with `gitops.resolve_commit(repo_root, "refs/heads/<default_branch>")` — the
same single "user ref → commit id" entry point S5 established — from the **stored**
`repos.default_branch`, never from HEAD. A detached HEAD therefore does not change the answer, and
an empty repository (no commit) is `BAD_BASE_REF`, not a fabricated base.

### D4 — Idempotency and collisions (the code is the contract)

`allocate(repo_id, bot_id, workstream_id=None)`. A caller that retries must pass the same
`workstream_id`; a caller that allocates "a new workstream" passes `None` and gets a fresh ULID.
With `record = store.get(workstream_id)`:

| # | Situation | Result |
|---|---|---|
| A | no row, no git branch | insert `active`, `created=True`, `branch_existed=False` |
| B | no row, git branch exists **and** `base_sha` is an ancestor of its tip | insert `active` for that branch, `created=True`, `branch_existed=True` |
| C | no row, git branch exists with a different base | `WORKTREE_CONFLICT`; nothing written |
| D | row exists with the same `(repo, bot, branch)` **and** the same `base_sha` | return it, `created=False` — idempotent re-allocation |
| E | row exists with the same id but a different `base_sha` (main moved between attempts) | `WORKTREE_CONFLICT`; row unchanged |
| F | row exists but for another `(repo, bot)` | `WORKTREE_CONFLICT`; row unchanged |
| G | no row, but a **different** `active` workstream holds this `(repo, bot)` | `BUSY`; nothing written |
| H | previous rows are `abandoned` / `merged` | a new allocation is allowed (new ULID, new branch) |

Row D is the "same branch, same base → return the existing workstream" rule of doc 19 §2; row G is
the lead's "competing active workstream" refusal. `BUSY` (429) is the registered code that means
"this Bot already has work in flight"; `WORKTREE_CONFLICT` (409) is the registered code for "the
branch/identity you would create already exists and does not match".

### D5 — `main_moved` is data, and its definition is the ancestor test

`freshness(workstream_id)` returns a frozen record:

| field | meaning |
|---|---|
| `default_branch` | the recorded default branch (`None` when the repo row has none) |
| `head_sha` | current head of that branch, `None` when it cannot be resolved |
| `base_sha` | the workstream's recorded base |
| `main_moved` | `base_sha` is **not** an ancestor of `head_sha` — main's history no longer contains the base (a rewrite / force-push / reset) |
| `main_advanced` | `head_sha != base_sha` — main gained commits (the base is stale but still contained) |
| `checked` | `False` when the head could not be resolved; then `main_moved` and `main_advanced` are `False` and mean **nothing** |

Truth table (all three rows are tests):

| main | `head_sha` | `main_moved` | `main_advanced` |
|---|---|---|---|
| unchanged | `base_sha` | `False` | `False` |
| fast-forward commit on top | new sha (base is an ancestor) | `False` | `True` |
| rewritten (base no longer reachable) | other sha | `True` | `True` |

`main_moved` deliberately uses the definition the slice assignment fixed ("recorded `base_sha` not
an ancestor of the current default-branch head"): it detects a **rewritten** main. "Main gained a
commit" is the separate `main_advanced` flag so V05 can demand a rebase for a fast-forward
integration while still knowing the base is contained. Neither flag causes a write: V03 never
rebases, checkpoints or pushes (doc 19 §2 "Rebases: only onto the recorded base/main" is V04/V05's
flow). Q1 below records this split for the wave lead.

### D6 — One active workstream per `(repo, bot)`; branch uniqueness

- **Branch unique per repo** is D02's named index `workstreams_repo_branch` — the **database**
  refuses a duplicate `(repo_id, branch)`. The store maps that `IntegrityError` onto
  `WORKTREE_CONFLICT`, and a test proves the raw `INSERT` is refused (constraint, not service
  code).
- **One active workstream per `(repo, bot)` is NOT expressible in v10.** D02 froze the v9 index set
  and v10 is the final M4 version; there is no partial unique index on
  `workstreams (repo_id, bot_id) WHERE state = 'active'`. Adding one is a schema change this slice
  may not make. The invariant is therefore enforced by the **store** inside one `BEGIN IMMEDIATE`
  transaction (pre-check + insert, the same single-writer technique `BotStore.create` uses for the
  global name rule), and the slice is honest about the boundary: a test shows that a **raw** SQL
  insert of a second active row is accepted by SQLite, which is exactly why the service must never
  bypass the store. Q2 records the migration that would move this rule into the schema.

### D7 — `abandon`: bookkeeping only

`abandon(workstream_id)`:

1. unknown id → `INVALID_PARAMS` (the registered code the existing handlers use for "id does not
   resolve", S8's precedent).
2. already `abandoned` → idempotent, `changed=False`; the row is not touched again.
3. `merged` → `WORKTREE_CONFLICT`: an integrated workstream cannot be abandoned (doc 19 §2's state
   machine is `active → abandoned | merged`, terminal afterwards).
4. **leased** worktree → `BUSY`: a run holds the workspace, and abandoning underneath a live run
   would change the workstream out from under it (the same reason V02's `reset` refuses while
   leased). The caller releases or finishes the run first; V03 never clears V02's lease.
5. otherwise `active → abandoned` in one `UPDATE ... WHERE state = 'active'`, `updated_at` bumped,
   `workstream.abandoned` emitted.
6. **No git write at all.** The branch, every commit on it, the checkout directory and any dirty
   files stay exactly as they were (doc 19 §2 "abandoned keeps the branch and audit trail"; D10's
   WIP rules are V02's, untouched). A dirty but unleased checkout does **not** block an abandon.

### D8 — Error vocabulary: registered 07 §1.3 codes only

| Code | 07 §1.3 | Used for |
|---|---|---|
| `INVALID_PARAMS` | 400 | non-string/empty/malformed ids, unknown or deleted Bot, repo row with no recorded default branch, unknown workstream id |
| `REPO_NOT_BOUND` | 404 | repo row missing / path gone / `.git` broken / not a usable repo |
| `BAD_BASE_REF` | 422 | the default branch has no commit (empty repo) or its ref cannot be resolved |
| `WORKTREE_CONFLICT` | 409 | branch exists with a different base; `workstreams_repo_branch` violation; workstream id reused for another `(repo, bot)`; re-allocation with a different base; abandoning a `merged` workstream |
| `BUSY` | 429 | a competing `active` workstream for this `(repo, bot)`; abandoning while a run holds the worktree lease |
| `ADAPTER_UNAVAILABLE` / `INTERNAL` / `NOT_SUPPORTED` | 503 / 500 / 400 | git missing / git timed out or answered garbage / non-UTF-8 ref output |

No new code. The frozen doc-19 names (`WORKSTREAM_*`) are **not** invented here; D04b registers any
it needs in the same PR that exposes the frames (V02 settled the same question in its D9/Q2).

### D9 — Composition with V02 (no duplication)

- `acquire_request(workstream_id, run_id=None)` returns the exact `AcquireRequest` V02's provider
  takes, built from the recorded row: `branch`, `base_sha`, `repo_id`, `bot_id`,
  `bot_token=bot_path_token(bot_id)` and the repo's root. This is the only place the triple
  (branch, base, token) is assembled, so the two slices cannot drift.
- The lease guard in `abandon` asks **V02's** `WorktreeStore.leased_for_bot()` through a structural
  `Protocol` (`WorktreeLeaseSource`) instead of reading the `worktrees` table or re-deriving the
  lease rule. The service never imports `storage/worktree_store.py`.
- V03 does not create/release leases, does not checkpoint, does not reset, does not remove
  worktrees: those stay V02's.

## 4. Boundary matrix (enumerated from the data model, not the happy path)

Entities: `workstreams` row (state, branch uniqueness, id), `repos` row (existence, path, default
branch), git repository (empty / detached HEAD / branch present / branch absent), `bots` row
(existence, tombstone), `worktrees` row (lease held / dirty / absent), `runs` row (exists / not).

| # | Situation | Expected |
|---|---|---|
| B1 | healthy repo + bot, nothing allocated | `active` row, branch `bot/<slug>/<ulid>`, `base_sha` = default-branch head, no git ref created |
| B2 | same `workstream_id` allocated twice, main unchanged | second call returns the same row, `created=False`, still one row |
| B3 | same `workstream_id` re-allocated after a new commit on main | `WORKTREE_CONFLICT`; the row keeps its original base |
| B4 | second allocation for the same `(repo, bot)`, new id | `BUSY`; still one active row; no second branch |
| B5 | previous workstream abandoned | a new allocation succeeds with a new ULID/branch |
| B6 | previous workstream merged | a new allocation succeeds (new ULID must be passed) |
| B7 | branch already in git, tip contains `base_sha` | allocated onto that branch, `branch_existed=True`, no git write |
| B8 | branch already in git, tip does not contain `base_sha` | `WORKTREE_CONFLICT`; nothing written |
| B9 | `workstream_id` reused for another `(repo, bot)` | `WORKTREE_CONFLICT`; the original row untouched |
| B10 | `repo_id` missing / non-string | `INVALID_PARAMS`; no row |
| B11 | `repo_id` well-formed but unknown | `REPO_NOT_BOUND`; no row |
| B12 | repo path deleted / `.git` removed after binding | `REPO_NOT_BOUND` before any write |
| B13 | bound path is a plain directory / a file | `REPO_NOT_BOUND` |
| B14 | empty repository (0 commits) | `BAD_BASE_REF`; no row |
| B15 | `repos.default_branch` is `NULL` (bound while detached) | `INVALID_PARAMS`; no row |
| B16 | recorded default branch ref missing | `BAD_BASE_REF`; no row |
| B17 | HEAD is detached but the recorded default branch exists | allocation succeeds from the **branch** head, not HEAD |
| B18 | `bot_id` unknown / non-string | `INVALID_PARAMS`; no row |
| B19 | `bot_id` is tombstoned (`deleted_at` set) | `INVALID_PARAMS` (a deleted Bot cannot be assigned work) |
| B20 | malformed `workstream_id` (`""`, `ws_short`, path chars, non-string) | `INVALID_PARAMS` before any read/write |
| B21 | lowercase `workstream_id` passed for an existing row | normalised to the stored id: idempotent hit, not a second row |
| B22 | duplicate branch through a raw `INSERT` (service bypassed) | SQLite raises on `workstreams_repo_branch` |
| B23 | second `active` row for one `(repo, bot)` through the store | `BUSY` (pre-check inside `BEGIN IMMEDIATE`) |
| B24 | second `active` row for one `(repo, bot)` through **raw** SQL | accepted by SQLite (no v10 index) — documented limitation of D6 |
| B25 | abandon an `active` workstream | state `abandoned`, `updated_at` bumped, branch + commits kept, event emitted |
| B26 | abandon twice | second call `changed=False`, no write |
| B27 | abandon a `merged` workstream | `WORKTREE_CONFLICT`; state unchanged |
| B28 | abandon an unknown id | `INVALID_PARAMS` |
| B29 | abandon while a run holds the worktree lease | `BUSY`; workstream still `active`, worktree untouched |
| B30 | abandon with a dirty (unleased) checkout | succeeds; dirty files still on disk; the `worktrees` row untouched |
| B31 | main gains a commit (fast-forward) | freshness `checked=True`, `main_moved=False`, `main_advanced=True`; branch tip unchanged |
| B32 | main rewritten so the base is unreachable | freshness `main_moved=True` |
| B33 | repo gone / no default branch / head unresolvable | freshness `checked=False`, both flags `False`, `head_sha=None` |
| B34 | resolve the branch for a run: run exists | the Bot's active workstream branch |
| B35 | resolve the branch for a run: unknown run, or no active workstream | `None` |
| B36 | one Bot with active workstreams in two repos, both listed for a run | the most recently updated wins (documented; one lease per Bot is V02's rule) |
| B37 | list by repo / by bot / get by id | stable order, empty list is not an error, unknown id is `None` |
| B38 | Bot renamed after allocation | the branch is unchanged (id-derived slug); a later allocation reuses the same slug |
| B39 | V02 acquire from the built request, then abandon | checkout on disk, branch at the recorded base, `worktrees` row still `ready`/`dirty` |

## 5. Acceptance → test mapping

Test file: `tests/test_workstreams.py` — real `git` executable, real SQLite file, real directories
and V02's real `WorktreeProvider`; no mock of the code under test.

| Acceptance | Test |
|---|---|
| A1 · allocate records branch/base/state and writes nothing to git | `::test_allocate_records_the_branch_and_the_default_branch_base` |
| A2 · re-allocation with the same id is idempotent | `::test_allocate_is_idempotent_for_the_same_workstream_id` |
| A3 · same id after main moved is refused | `::test_allocate_refuses_the_same_id_with_a_different_base` |
| A4 · a competing active workstream is `BUSY` | `::test_second_allocate_for_the_same_bot_is_busy` |
| A5 · abandoned / merged workstreams do not block a new allocation | `::test_allocate_after_abandon_uses_a_new_branch` |
| A6 · a pre-existing branch at the same base is adopted | `::test_existing_branch_at_the_same_base_is_adopted` |
| A7 · a pre-existing branch at a different base is refused | `::test_existing_branch_with_a_different_base_is_refused` |
| A8 · a workstream id cannot be reused for another `(repo, bot)` | `::test_workstream_id_reused_for_another_bot_is_refused` |
| A9 · repo errors (`INVALID_PARAMS` / `REPO_NOT_BOUND` / `BAD_BASE_REF`) | `::test_allocate_rejects_unknown_and_missing_repos`, `::test_allocate_rejects_a_repo_whose_path_is_gone`, `::test_allocate_rejects_an_empty_repo` |
| A10 · default branch must be recorded and resolvable | `::test_allocate_requires_a_recorded_default_branch`, `::test_allocate_rejects_a_missing_default_branch_ref` |
| A11 · detached HEAD does not change the base | `::test_allocate_uses_the_default_branch_when_head_is_detached` |
| A12 · Bot identity: unknown / deleted / malformed id | `::test_allocate_rejects_unknown_and_deleted_bots`, `::test_allocate_rejects_a_malformed_workstream_id` |
| A13 · branch uniqueness is the database's | `::test_database_refuses_a_duplicate_branch`, `::test_store_maps_the_branch_index_violation` |
| A14 · one active workstream per `(repo, bot)` at the store | `::test_store_refuses_a_second_active_workstream`, `::test_database_alone_does_not_block_two_active_workstreams` |
| A15 · abandon keeps the branch, the commits and the checkout | `::test_abandon_keeps_the_branch_and_the_commits` |
| A16 · abandon is idempotent, refuses `merged`, refuses unknown ids | `::test_abandon_is_idempotent`, `::test_abandon_refuses_a_merged_workstream`, `::test_abandon_refuses_an_unknown_workstream` |
| A17 · abandon while leased is `BUSY` | `::test_abandon_is_busy_while_a_run_holds_the_lease` |
| A18 · abandon keeps a dirty checkout | `::test_abandon_keeps_a_dirty_checkout` |
| A19 · allocate → acquire (V02) → abandon cycle | `::test_allocate_acquire_abandon_cycle` |
| A20 · `main_moved` / `main_advanced` after a new commit and after a rewrite | `::test_freshness_reports_main_moved_and_advanced`, `::test_freshness_reports_a_rewritten_main` |
| A21 · freshness is honest when it cannot be checked, and listed per repo | `::test_freshness_is_unchecked_without_a_repo_or_base`, `::test_freshness_is_listed_for_a_repo` |
| A22 · resolve the branch for a run | `::test_resolve_branch_for_run` |
| A23 · lists are stable and complete | `::test_lists_by_repo_and_bot_are_stable` |
| A24 · the slug is id-derived, not name-derived | `::test_branch_is_stable_across_a_bot_rename` |
| A25 · the V02 request carries exactly the recorded triple | `::test_acquire_request_matches_the_workstream` |
| A26 · errors and events carry no absolute path | `::test_errors_and_events_do_not_leak_absolute_paths` |
| A27 · the pure vocabulary (branch format, id normalisation, closed state machine, frozen results, registered codes) | `::test_branch_format_matches_the_documented_policy`, `::test_workstream_id_normalisation_is_case_insensitive`, `::test_lowercase_workstream_id_hits_the_same_row`, `::test_state_machine_is_closed`, `::test_typed_results_are_immutable`, `::test_every_code_this_slice_emits_is_registered` |
| A28 · gates / layers / codemap / reverse injections | `bash scripts/check.sh all`, `tests/test_reverse_checks.py` V03 rows |

## 6. Typed surface

```python
# domain/workstreams.py  (pure)
WORKSTREAM_STATES = ("active", "abandoned", "merged")
WORKSTREAM_TRANSITIONS: dict[str, frozenset[str]]      # active → {abandoned, merged}
WORKSTREAM_ID_PREFIX, WORKSTREAM_ID_LENGTH
BRANCH_PREFIX = "bot"
new_workstream_id(*, now_ms=None, randomness=None) -> str
is_workstream_id(value) -> bool
normalize_workstream_id(value) -> str | None
workstream_ulid(workstream_id) -> str | None
workstream_transition_ok(current, target) -> bool
bot_slug(bot_id) -> str
workstream_branch(bot_id, workstream_id) -> str        # raises ValueError on bad input

@dataclass(frozen=True, slots=True) class WorkstreamRecord:
    workstream_id: str; repo_id: str; bot_id: str; branch: str
    base_sha: str; state: str; created_at: float; updated_at: float

class WorkstreamStateStore(Protocol):   # implemented by storage/workstream_store.py
    get / list_for_repo / list_for_bot / active_for / active_for_bot
    bot_for_run / bot_state
    insert(*, workstream_id, repo_id, bot_id, branch, base_sha, state, now)
    abandon(workstream_id, *, now)

class WorkstreamStateError(RuntimeError):   # code + fixed message (store → service)

# workstream_service.py
class WorkstreamServiceError(Exception):    # code + fixed message
class RepoFactsSource(Protocol):            # get(repo_id) -> Repo | None  (RepoStore satisfies)
class WorktreeLeaseSource(Protocol):        # leased_for_bot(bot_id) -> object | None (V02 store)

@dataclass(frozen=True, slots=True) class AllocationRequest:
    repo_id: str; bot_id: str; workstream_id: str | None = None
@dataclass(frozen=True, slots=True) class AllocationResult:
    record: WorkstreamRecord; created: bool; branch_existed: bool; base_sha: str
@dataclass(frozen=True, slots=True) class AbandonResult:
    record: WorkstreamRecord; changed: bool
@dataclass(frozen=True, slots=True) class WorkstreamFreshness:
    workstream_id: str; repo_id: str; bot_id: str; branch: str
    base_sha: str; default_branch: str | None; head_sha: str | None
    main_moved: bool; main_advanced: bool; checked: bool

class WorkstreamService:
    def __init__(self, store, repos, *, worktrees, clock=time.time,
                 emit=None, id_factory=new_workstream_id) -> None
    def allocate(self, request: AllocationRequest) -> AllocationResult
    def abandon(self, workstream_id) -> AbandonResult
    def get(self, workstream_id) -> WorkstreamRecord | None
    def list_for_repo(self, repo_id) -> list[WorkstreamRecord]
    def list_for_bot(self, bot_id) -> list[WorkstreamRecord]
    def active_for(self, repo_id, bot_id) -> WorkstreamRecord | None
    def resolve_branch_for_run(self, run_id) -> str | None
    def freshness(self, workstream_id) -> WorkstreamFreshness | None
    def freshness_for_repo(self, repo_id) -> list[WorkstreamFreshness]
    def acquire_request(self, workstream_id, *, run_id=None) -> AcquireRequest
```

## 7. Files touched

- new `src/postel_studio/domain/workstreams.py`, `src/postel_studio/storage/workstream_store.py`,
  `src/postel_studio/workstream_service.py`
- new `tests/test_workstreams.py`
- edit `tests/test_reverse_checks.py` (append-only: 2 V03 rows)
- edit `scripts/gate-layers.py` (3 registrations)
- edit `docs/codemap/`: new `03-modules/workstreams.md`, rows in `03-modules/README.md`,
  `README.md` reading tree, `02-layers.md` (files + the two new edges), `04-capabilities.md`,
  `05-change-impact.md`
- new this document
- **nothing** in `storage/db.py`, `api/`, `web/`, `remote/`, `runtime/`

## 8. Reverse injections (09 §2.1)

Appended to `tests/test_reverse_checks.py` (append-only; the wave's rows are all kept).

| # | Injected defect (file / snippet) | Must turn red |
|---|---|---|
| V03 #1 | `storage/workstream_store.py`: the one-active-per-`(repo, bot)` pre-check is disabled (`if False:`) — nothing in SQLite refuses the second row, so a Bot ends up with two active workstreams in one repo | `tests/test_workstreams.py::test_store_refuses_a_second_active_workstream` |
| V03 #2 | `workstream_service.py`: `abandon` deletes the branch (`git update-ref -d refs/heads/<branch>`) instead of leaving git alone — the commits become unreachable | `tests/test_workstreams.py::test_abandon_keeps_the_branch_and_the_commits` |

Each must fail on an **assertion** (the harness rejects breakage-style reds). Both are hard
constraints of doc 19 §2 with no other test that would catch a silent regression: the store's
pre-check is the only enforcement of the one-active rule (B24 shows SQLite will not), and "abandon
does not touch git" is a promise only a ref snapshot can prove.

Injection #1 is aimed at the **store** test on purpose. The service has a second, cheaper guard in
front of it (the competing-active check in `allocate`, D4 row G); with both removed
`test_second_allocate_for_the_same_bot_is_busy` also goes red, but removing only one leaves it green
— measured, and the reason the store test is the named target: it isolates the layer that actually
enforces the invariant (the same "two locks, name the lock that matters" discipline as S10 #2).

## 9. Prohibitions

- No WS method / HTTP route / frame payload / page/DOM change (D04b/U06/U09 own those).
- No new 07 §1.3 code; no `ERROR_TEXT` edit; no `07` / `17` / `18` / `19` contract change.
- No edit to `storage/db.py`, `api/`, `web/`, `remote/`, `runtime/`; schema stays v10.
- No git **write** anywhere in V03: no `branch`, `update-ref`, `reset`, `clean`, `worktree`
  subcommand. V02 owns every write; `allocate` and `abandon` only read.
- No automatic rebase / checkpoint / push; `main_moved` is data.
- No absolute path in an exception message or an emitted event (05 §4.2).
- No deletion of a branch, a commit, a row or a checkout.
- No `shell=True`, no string-built command; git only through `gitops.repo.run_git` (literal argv,
  `shell=False`, timeout, hardened env).

## 10. Not done / not verified

- **Not done**: `workstream.*` frames, payload casing, `ERROR_TEXT`, gateway wiring (D04b);
  Inbox page (U06); rebase / WIP flow (V04); integration gates (V05); branch cleanup after merge
  (doc 19 §5, later slice).
- **Not done**: a partial unique index for "one active workstream per `(repo, bot)`" — needs a
  schema step after v10 (Q2). Until then D6's store-level pre-check is the enforcement, and B24
  documents that raw SQL can bypass it.
- **Not verified**: two processes allocating concurrently. The `BEGIN IMMEDIATE` transaction is the
  lock (B23 is asserted in one process, mirroring V02's B35 and S10's two-lock precedent); no
  two-process race is executed.
- **Not verified**: git versions other than the CI one; the commands used are `rev-parse`,
  `merge-base --is-ancestor`, `check-ref-format`, `symbolic-ref`, `branch` and `worktree` (V02's),
  none of which is locale-parsed (`--is-ancestor` is judged by exit code only).
- **Not verified**: case-insensitive filesystems / Windows (Linux-first; ids are lowercased for
  that reason).

## 11. Open questions

| # | Question | Owner | Default in this slice |
|---|---|---|---|
| Q1 | `main_moved` per the assignment is the **ancestor** test ("base no longer contained by main"), which is `False` after a fast-forward commit on main. V05's ff-only integration also needs "main advanced". This slice ships both (`main_moved`, `main_advanced`, plus `head_sha`). Should D04b expose both in the frame, or rename one? | wave lead / D04b | both are data; `main_moved` keeps the assignment's definition verbatim |
| Q2 | "One active workstream per `(repo, bot)`" cannot be a v10 `CHECK`/index (D02's index set is frozen; no partial unique index on `(repo_id, bot_id) WHERE state='active'`). Add a v11 step, or keep the store pre-check for M4? | schema owner / D04b | store pre-check + `BEGIN IMMEDIATE`; B24 documents the gap |
| Q3 | Should `allocate` accept an explicit base (a caller-chosen branch point) instead of always the default branch? doc 19 §2 says "the recorded base/main". | V04/V05 | default branch only; a base parameter would need a 07 contract line first |
| Q4 | Does `abandon` need to release a *far-future* lease (e.g. bot deletion in doc 14 §5.3)? | D04b | V03 refuses `BUSY` and leaves lease handling to the caller / V02 |

## 12. Executable evidence

> Filled from real runs in this worktree before the PR (09 §3.4); every number below is pasted from
> the command above it. The spec itself is the first commit (09 §1.1).

> Every number below is pasted from the command above it, on the final rebased head
> (`origin/main = f92c16df6`, head `0ff8c2619`).

```bash
# 1) 09 §1.1: spec-first guard
python3 scripts/check-spec-first.py --base origin/main; echo "rc=$?"

# 2) the slice's own tests (real git, real SQLite, real V02 provider)
uv run pytest tests/test_workstreams.py -q

# 3) the two reverse injections + the collected count
uv run pytest tests/test_reverse_checks.py -q -k "V03"
uv run pytest tests/test_reverse_checks.py --collect-only -q | tail -1

# 4) full quality gate
bash scripts/check.sh all

# 5) layer gate on the real repository
uv run python scripts/gate-layers.py
```

```text
$ python3 scripts/check-spec-first.py --base origin/main
base: f92c16df65f3b50bd8e9f6c79fa024e403daaad0  head: 0ff8c26195c8e64c8fa96f5c7a55919fe2627ad2
first commit: 66adc3e3b3 docs(v03): workstream spec — branch allocation, Bot assignment, abandon, main_moved
spec files in first commit: ['docs/design/issues/V03-workstreams.md']
✅ 09 §1.1 spec-first OK
rc=0

$ uv run pytest tests/test_workstreams.py
42 passed in 1.15s

$ uv run pytest tests/test_reverse_checks.py -k "V03"
2 passed, 148 deselected in 0.47s

$ uv run pytest tests/test_reverse_checks.py --collect-only -q | tail -1
150 tests collected in 0.02s

$ uv run python scripts/gate-layers.py
✅ 层依赖门禁通过（100 个模块，100 条登记）

$ bash scripts/check.sh all
2105 passed, 5 skipped in 224.04s (0:03:44)
Required test coverage of 60.0% reached. Total coverage: 89.14%
✅ 文档门禁通过（md 文件 116 / 内联行号 126 / 内联行号跳过 1 / 模块符号行 1297 / 模块符号跳过 216 / 符号行 18 / 行数表 88 / 链接 687 / 页面 id 1）
✅ 层依赖门禁通过（100 个模块，100 条登记）
✅ 代码与代码地图同时改动
✅ secrets
质量门禁全部通过
```

### 12.1 One real allocate → acquire → abandon cycle against a temp repo

Run directly against a temp repository and the real state DB (`POSTEL_HOME` in a temp dir), not
through the test suite — the same code paths, printed as a transcript:

```text
1 allocate : id=ws_01M8MRSD1ZC6T0TWMEP5VMKY39 branch=bot/bot_01m8mrsd1ydsjghqn7t3eyna97/01m8mrsd1zc6t0twmep5vmky39 base=38b0f3d1 state=active created=True
  branch in git right after allocate: no
2 reallocate: created=False same_row=True
3 duplicate : WorkstreamServiceError code=BUSY
4 acquire  : created=True state=ready checkout=worktrees/01fa2c4ea8de/bot_01m8mrsd1ydsjghqn7t3eyna97
  branch tip == base: True
5 freshness (main +1): checked=True main_moved=False main_advanced=True head=77b054f9
6 freshness (main rewritten): main_moved=True main_advanced=True
7 abandon  : state=abandoned changed=True branch_kept=True checkout_on_disk=True
8 events   : ['workstream.allocated', 'workspace.acquired', 'workspace.released', 'workstream.abandoned']
  state root in events: False
```

- step 1: allocation records `(branch, base_sha)` and creates **no ref** — V02's `acquire` is the
  only creator (spec D3);
- step 2: the same `workstream_id` returns the same row (`created=False`), step 3: a competing
  allocation is `BUSY` — one active workstream per `(repo, bot)` (spec D6);
- step 4: V02 creates the branch at the recorded base and leases/creates the checkout at the D04a
  layout path;
- step 5: a fast-forward commit on main is `main_advanced` with `main_moved=False`; step 6: a
  rewritten main flips `main_moved=True` — the two booleans of spec D5, as data only;
- step 7: `abandon` changes the row and leaves the branch tip and the checkout untouched;
- step 8: the events carry ids/branch/sha only — no state-root path (05 §4.2).

## 13. DoD checklist (09)

- [x] spec is the branch's first commit (§1.1) — guard run pasted in §12
- [x] acceptance → test mapping (§5) — every acceptance row names a test (42 named, none dangling)
- [x] boundary matrix (§4) — enumerated from the data model + DB invariants, not the happy path
- [x] 2 reverse injections (§8) — each verified to turn its named test red on an assertion
- [x] `bash scripts/check.sh all` green — raw tail pasted in §12 / PR body
- [x] codemap updated (module page + README tree + row-count table + layers)
- [x] file-size budget: n/a (retired, doc 04 §1); full `git diff --stat` in the PR body
- [x] no new 07 §1.3 code (D8); no `api/`/`web/`/`runtime/`/`remote/` change (§2)
