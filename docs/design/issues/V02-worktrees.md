# V02 · Worktree provider — acquire / release / reset, dirty & WIP handling

- **Milestone** M4 · **Lane** D (repo domain) · **Depends on** D02 (schema v9: `worktrees` /
  `workstreams`, merged), D04a (id-derived paths, merged).
- **User path**: a Bot gets a real git worktree under the kernel's state root; when the Bot leaves
  changes uncommitted the kernel keeps them (a local `wip(...)` checkpoint commit is the only write
  it ever makes there), the workspace shows `dirty`, and nothing is thrown away until a human/Bot
  explicitly resets it with a confirmation flag. One run holds the workspace at a time; a second
  run is told the workspace is busy instead of clobbering the first one's files. The user's own
  working tree is never touched.

This slice is the **provider layer only**: no WS method, no HTTP route (D04b owns the
`worktree.list/get/acquire/release/reset` RPC after the wave-2 plan split, `15-build-plan-70.md`), no web page (U06/U09 own the Workspace panel), no
workstream allocation (V03 owns the branch), no submission/review (V04). The typed surface added
here is what those slices consume.

## 1. In scope

1. A **worktree provider** (`gitops/worktree_provider.py`) implementing doc 19 §1's lifecycle on
   top of real `git` subprocesses and the v9 `worktrees` table:
   - `acquire`: create the checkout at `<state root>/worktrees/<repo-id>/<bot-token>/` from a
     kernel-computed base sha; reuse an existing checkout; lease it to a run when a `run_id` is
     given; adopt/heal a checkout that exists in git but not in the table (crash window); recreate
     a checkout whose directory was removed; refuse to touch anything that is not ours.
   - `release`: clear the lease, leave the directory and every uncommitted byte in place.
   - `checkpoint`: commit the working tree as a local-only `wip(<task>): checkpoint` commit.
   - `reset`: explicit, confirmation-gated discard of uncommitted work — WIP checkpoint first,
     hard reset second, audit record third.
   - `acquire_fix_checkout` / `checkouts`: doc 19 §1's "at most 2 per workstream (the main worktree
     + one fix checkout)" and the checkout list the Workspace panel needs.
2. A **DB store** (`storage/worktree_store.py`) that owns the `worktrees` row: lease coupling
   (`state='leased'` ⇔ `lease_run_id`), the one-active-lease-per-Bot invariant (D02's partial unique
   index) and the `(repo_id, bot_id)` upsert-free insert. No edit to `storage/db.py`.
3. **Layout safety**: paths are derived from ids only (`storage.paths.worktree_dir_for_bot` shape),
   the derived path must stay inside the state root, and symlinked roots/directories are refused.
4. **Lease coupling**: a second acquire while a lease is held returns `BUSY`; the DB's
   `CHECK`/partial unique index make an illegal row unrepresentable even if the provider is wrong.
5. **Dirty safety**: dirty is derived from `git status --porcelain` (git is the fact source); no
   read path writes; `reset --hard` exists in exactly one place, behind `confirm=True`; release
   never deletes uncommitted work.
6. Layer registration, codemap, real-git tests, reverse injections, spec/test evidence.

## 2. Out of scope

- `worktree.*` / `workstream.*` RPC frames, error-envelope mapping and `ERROR_TEXT` (D04b). The
  provider raises a typed error with the frozen doc-19 code; it never imports `api/`.
- Workstream allocation, branch naming policy, rebase (V03/V04). V02 accepts an
  already-allocated branch + base sha and validates their **shape**, not their provenance.
- `worktree_leases` (the M3 table) and `api/worktrees.py` (the M3 S7 handler). Both keep working
  unchanged; V02 adds the M4 state-machine provider next to them, it does not replace them.
- Submission / review / integration gates that authorize a reset (V04/V05). V02 implements the
  explicit confirmation parameter; the caller owns the "after a verified submission/integration"
  precondition of doc 11 D11 (open question Q4).
- Removal / unbind (V01 keeps its row-only unbind; the worktree removal path is the explicit
  `reset` + the future abandon flow).
- Push, fetch, remotes, credentials. The provider has **no network capability**: no push, no
  fetch, and `GIT_TERMINAL_PROMPT=0` keeps git from asking for one.
- Any change to `storage/db.py`, `api/`, `web/`, `remote/`, `runtime/`.

## 3. Rulings (contracts; implementers must not change them unilaterally)

### D1 — Two new files; `storage/db.py` is not edited

| File | Layer | Job |
|---|---|---|
| `src/postel_studio/gitops/worktree_provider.py` | L0 (git + filesystem) | the doc-19 lifecycle, layout, dirty/WIP/reset, typed errors/events |
| `src/postel_studio/storage/worktree_store.py` | L0 (SQLite) | `worktrees` row: insert / get / list / claim / release / set_state; lease coupling |

`storage/db.py` is shared with other lane-D slices and already ships the v9 `worktrees` DDL and
indexes (D02). V02 adds **nothing** to it: the new store opens its own connection with
`open_state_db` and writes only the `worktrees` table. The one cross-layer edge is
`storage/worktree_store.py → gitops/worktree_provider.py` for the row **value type** and the store
**Protocol** — storage peers are allowed by 02-layers, gitops keeps its "never imports storage"
rule, and `gate-layers.py` registers this edge explicitly (it forbids the subprocess modules, not
the value module).

### D2 — The layout is owned by the provider; paths come from ids only

`worktrees_root` is injected (`storage.paths.worktrees_root()` in production). The checkout path is
`<root>/<repo_id>/<bot_token>`:

- `repo_id` must match `^[0-9a-f]{12}$` (06 §2.1), `bot_token` must match
  `^[a-z0-9][a-z0-9_-]{0,63}$` — the exact shape `storage.paths.bot_path_token` produces (D04a D1).
  Anything else is `INVALID_PARAMS` **before** a path exists; user input never reaches a path
  segment.
- The root must be absolute. If the root itself is a symlink or not a directory → `PATH_OUTSIDE_ROOT`.
- The resolved checkout path must be exactly `<resolved root>/<repo_id>/<bot_token>`: a symlinked
  `<root>/<repo_id>`, a symlinked checkout, or any `..` escape → `PATH_OUTSIDE_ROOT`, and nothing
  is created.
- A cross-check test asserts `provider.layout_path(repo_id, bot_token(bot_id))` equals
  `storage.paths.worktree_dir_for_bot(repo_id, bot_id)` so the two derivations cannot drift.

### D3 — State machine mapping (doc 19 §1, D02's five values)

| Operation | Row state written | Notes |
|---|---|---|
| `acquire(run_id=None)` — new checkout | `ready` (clean) / `dirty` | checkout created from `base_sha` |
| `acquire(run_id=…)` — new checkout | `leased`, `lease_run_id=run_id` | one acquire call = acquire + lease, because doc 18 §5 has no separate `worktree.lease` |
| `acquire` — existing row, not leased | `ready` / `dirty` | git is the fact source; nothing is written in the checkout |
| `acquire` — existing row, same `run_id` | `leased` (unchanged) | idempotent; no git write |
| `acquire` — existing row, other lease | *(unchanged)* | `BUSY`, nothing written anywhere |
| `release` | `ready` / `dirty` / `absent` | lease cleared; **no git write at all** |
| `checkpoint` | `ready` if it was `ready`/`dirty`; `leased` unchanged | local commit only |
| `reset(confirm=True)` | `ready` | checkout kept on disk, now clean |
| `released` | never written by V02 | reserved for the abandon/removal flow (V04+); documented, not invented |

`dirty` is **derived** from `git status --porcelain` on every path that has the checkout, never
trusted from the row: a row claiming `ready` with uncommitted files is healed by the next
acquire/release. While leased, the row keeps `leased` (D02 couples it to `lease_run_id`) and
dirtiness is still derivable from git; the lease outranks the cosmetic state.

### D4 — Lease coupling and the one-lease-per-Bot invariant

- The DB already enforces both (D02): `CHECK ((state='leased') = (lease_run_id IS NOT NULL))` and
  `CREATE UNIQUE INDEX worktrees_active_lease_per_bot ON worktrees (bot_id) WHERE state='leased'`.
- The provider never writes a `leased` row without a run id and never clears one without
  `lease_run_id=NULL`; `release` always clears both halves in one UPDATE.
- Claims go through `WorktreeStore.claim`, which maps the partial-unique violation to
  `BUSY`. A second acquire of a **different repo** for the same Bot is therefore
  `BUSY` too (the index is per Bot, not per repo) — tested.
- The store pre-checks the `runs` FK and raises `INVALID_PARAMS` for an unknown `run_id` (a caller
  bug, not a user state), so a failed insert leaves neither a row nor a checkout.

### D5 — Dirty is not an error, and it is never silently discarded

- `acquire` on a dirty checkout **succeeds** and preserves the files; the result reports
  `dirty=True`. A dirty worktree does *not* block an acquire by the Bot that owns it.
- A **second run** is blocked by the lease (`BUSY`), not by dirtiness; the dirty files are
  untouched (this is the doc-19 "one active lease per Bot" line, and the acceptance for V02).
- `release` clears the lease and writes `dirty`/`ready`; it makes no git write.
- No provider path runs `git reset`, `git clean`, `git checkout --` or `git worktree remove
  --force` implicitly. `reset` is the only destructive path and it is explicit (D8).

### D6 — WIP checkpoint: local-only commit

`checkpoint(task)` stages everything (`git add -A`) and commits with the kernel identity
(`-c user.email=kernel@localhost -c user.name=postel -c commit.gpgsign=false`) and the message
`wip(<task>): checkpoint`. `task` is kernel-generated and must match `^[A-Za-z0-9][A-Za-z0-9._-]{0,63}$`
(never user prose). Rules:

- Local only: the provider cannot push (no network capability, no remote command), and the test
  proves the branch never appears in a real bare remote, even when one is configured.
- `add -A` covers untracked files but **not** ignored ones: ignored files are the user's, and a
  checkpoint must not turn them into repo content. `reset` therefore never uses `git clean -x`.
- The result carries the commit sha, the changed-file count and `sha256` of the staged diff
  (recorded for the audit/UI; no file contents, no paths).
- A clean checkout is a no-op (`created=False`) — a checkpoint is never an empty commit.
- If the commit fails (broken index, missing identity, hook refusal), the checkout is left exactly
  as it was: the provider raises, it does not reset.

### D7 — Reset: explicit, confirmation-gated, recoverable

`reset(repo_id, bot_id, *, confirm: bool)`:

1. Row must exist and be on disk; a missing row/checkout is an idempotent `reset=False` (nothing to
   discard). A **leased** row is `BUSY` even with `confirm=True` (doc 19 §1: reset requires
   the lease to be free).
2. `confirm=False`: dirty → `WORKTREE_CONFLICT` (doc 18's pending code, freezes the refusal as a code,
   not as a message); clean → `INVALID_PARAMS` (a reset is destructive by contract, so it always
   needs the flag).
3. `confirm=True`: if dirty, stage-all + hash the diff + create the WIP checkpoint (D6). Then
   `git reset --hard <pre-checkpoint HEAD>` so the working tree and branch tip are back to where
   they were before the checkpoint. The WIP commit is reachable by its sha (recorded in the audit
   record) until gc — "the work is recoverable, the working tree is clean".
4. Record the audit event `workspace.reset` with the discarded diff sha256, the WIP commit sha and
   the file count; **no absolute path** and no file content (05 §4.2).
5. Failure before the hard reset leaves the checkout untouched (checkpoint commit may exist on the
   branch); failure after it is still recoverable from the audited WIP sha. There is no
   `reset --hard` anywhere else in the provider.

### D8 — Fix checkouts: schema limit becomes a git-registry limit

Doc 18 §3.2's `worktrees` has `UNIQUE(repo_id, bot_id)`, so v9 cannot store the second checkout
doc 19 §1 allows; doc 19's "at most 2 per workstream (the main worktree + one fix checkout)" is
therefore implemented where the second checkout can actually live — the **git registry**:

- The main checkout is the tracked row at `<root>/<repo_id>/<bot_token>`.
- A fix checkout for an allocated workstream branch is
  `<root>/<repo_id>/<bot_token>-fix-<n>` on branch `<workstream-branch>-fix-<n>`, created from a
  kernel-computed base sha.
- The count is derived from `git worktree list --porcelain` (branch prefix
  `<workstream-branch>-fix-`), so it survives restarts without a schema change; `n >= 2` (the
  second fix checkout on top of the main one) → `WORKTREE_CONFLICT`.
- Fix checkouts are intentionally **not** rows: v9's key makes them unrepresentable. **This is an
  M4 decision, not a permanent shape**: the schema owner must decide at D04b whether an additive
  migration (v11) is genuinely needed (Q1); until then `checkouts()` lists them from git so the
  Workspace panel can show them. Do not let the git-registry representation become permanent by
  silence.

### D9 — Error vocabulary: registered 07 codes only (frozen names wait for D04b)

V02 exposes no frame and `07 §1.3` is a frozen contract owned by the RPC slices, so this PR uses
**only registered codes**. The doc-19/doc-18 names are recorded as the vocabulary D04b will
register when it exposes `worktree.*` (Q2); V02 maps onto the closest registered code:

| Code used by V02 | 07 §1.3 | Used for |
|---|---|---|
| `INVALID_PARAMS` | 400 | non-string/empty ids, bad token shape, bad `task`, unknown `run_id`, clean reset without `confirm` |
| `REPO_NOT_BOUND` | 404 | repo path missing / `.git` broken / not a usable repo |
| `BAD_BASE_REF` | 422 | base sha is not a full object id or not a commit |
| `PATH_OUTSIDE_ROOT` | 403 | root is a symlink / checkout resolves outside the state root |
| `WORKTREE_CONFLICT` | 409 (S7) | target occupied, branch checked out elsewhere, stale row path, **dirty reset without `confirm`**, **fix-checkout cap** |
| `BUSY` | 429 | one active lease per Bot (the lease *is* a run) |
| `ADAPTER_UNAVAILABLE` / `INTERNAL` | 503 / 500 | git missing / git timed out |

Doc 19 §1's `WORKTREE_BUSY`, doc 18 §5's `WORKTREE_DIRTY` and doc 19 §1's `WORKTREE_LIMIT` are
**frozen names with no 07 rows yet**. `tests/test_states.py::test_no_undocumented_code_is_used`
mechanically refuses a `NAME: Final = "NAME"` constant that is not in 07 + `ERROR_TEXT`, and this
slice may not edit `07`/`api/` (write scope), so the provider uses the registered codes above and
keeps the frozen mapping in this spec. D04b adds the three rows + `ERROR_TEXT` in the PR that
exposes the RPC (Q2); the V02 tests assert the registered codes so the mapping cannot drift silently.

### D10 — Subprocess discipline, no network, safe messages

Every git call goes through one module-private shell: literal argv list, `shell=False`, 30 s
timeout (checkout-sized work, the S7 D5 value), `stdin=DEVNULL`, `git_env()` (the single source of
`GIT_TERMINAL_PROMPT=0` / `GIT_CONFIG_NOSYSTEM=1` / `GIT_OPTIONAL_LOCKS=0`), non-zero exit → a
typed refusal without git's stderr in it. The only executable is `git_executable()`; nothing in
this module opens a socket or runs a remote command, and commit identity/config is pinned with `-c`
flags so a user's `commit.gpgsign` or `user.name` cannot change the result.

Errors carry `code` + a fixed message. No exception message contains an absolute path, a file
content, or git's localized text. Emitted events/audit payloads carry ids, branch names, counts and
sha256 digests only (a test scans the payloads for the state-root path).

### D11 — Crash windows are healed or refused, never guessed

| Crash window | Next call |
|---|---|
| checkout created, row insert not yet done | `acquire` adopts the registered checkout: reads branch/HEAD from git and inserts the row |
| row inserted, checkout already gone (directory deleted) | `acquire` prunes the stale git metadata and recreates the checkout |
| row exists, git has no such worktree, directory exists | `WORKTREE_CONFLICT`: a directory we do not own is never deleted |
| row path does not match the id-derived layout | `WORKTREE_CONFLICT`; no operation runs on the recorded path |
| checkout created but row insert fails (lease/per-bot conflict) | the just-created clean checkout is removed again (it was created by this call), then the typed error is raised |

## 4. Boundary matrix (enumerated from the data model, not the happy path)

| # | Situation | Expected |
|---|---|---|
| B1 | no row, no checkout | acquire creates from `base_sha`; row `ready`/`dirty` or `leased` |
| B2 | no row, checkout registered in git and present (crash window) | acquire adopts it (branch/HEAD read from git), `reused=True` |
| B3 | row + checkout present | acquire reuses; nothing written in the checkout |
| B4 | row, directory removed (`prunable`) | acquire prunes metadata and recreates; old row updated in place |
| B5 | row, git has no worktree, directory present with files | `WORKTREE_CONFLICT`; files untouched |
| B6 | row.path ≠ id-derived layout | `WORKTREE_CONFLICT`; no git call on that path |
| B7 | leased row, same `run_id` acquires again | idempotent reuse (`reused=True`), state still `leased` |
| B8 | leased row, different `run_id` acquires | `BUSY`; row and files unchanged |
| B9 | another repo holds this Bot's lease | `BUSY`; the new repository gets no row and no checkout |
| B10 | `run_id` that does not exist in `runs` | `INVALID_PARAMS`; no row, no checkout |
| B11 | repo path moved/deleted / `.git` removed after the row exists | `REPO_NOT_BOUND` before any write |
| B12 | repo path is a plain directory / a file | `REPO_NOT_BOUND` |
| B13 | `base_sha` not a full object id / not a commit | `BAD_BASE_REF`; nothing created |
| B14 | branch checked out in another worktree | `WORKTREE_CONFLICT`; nothing created |
| B15 | target directory exists, non-empty or a file | `WORKTREE_CONFLICT`; never deleted |
| B16 | target directory exists, empty | created into it (git accepts an existing empty directory) |
| B17 | state-root worktrees dir is a symlink | `PATH_OUTSIDE_ROOT`; nothing created outside |
| B18 | `<root>/<repo_id>` is a symlink to elsewhere | `PATH_OUTSIDE_ROOT`; nothing created |
| B19 | token/repo id with separators, empty, or `..` | `INVALID_PARAMS`; no path is built |
| B20 | dirty checkout, `release` | row `dirty`, lease cleared, files untouched |
| B21 | clean checkout, `release` | row `ready` |
| B22 | release with no row | `released=False`, no row created |
| B23 | reset dirty, `confirm=False` | `WORKTREE_CONFLICT`; nothing changed |
| B24 | reset clean, `confirm=False` | `INVALID_PARAMS`; nothing changed |
| B25 | reset dirty, `confirm=True` | WIP commit created, then hard reset to the pre-checkpoint HEAD; row `ready`; audit has diff sha + WIP sha; file gone; WIP sha still readable |
| B26 | reset clean, `confirm=True` | succeeds (`reset=True`), no commit, no diff sha |
| B27 | reset while leased | `BUSY` even with `confirm=True`; files untouched |
| B28 | reset with no row/checkout | `reset=False` (idempotent) |
| B29 | reset with a broken checkout (git cannot answer) | typed refusal; never deletes files |
| B30 | checkpoint on a clean checkout | `created=False`, no commit |
| B31 | checkpoint on a dirty checkout with a remote configured | local commit only; branch absent from the remote |
| B32 | checkpoint task with path/space/`..`/empty | `INVALID_PARAMS`; nothing committed |
| B33 | second fix checkout for the same workstream | `WORKTREE_CONFLICT`; first fix checkout untouched |
| B34 | fix checkout when the main checkout is not registered | `WORKTREE_CONFLICT` |
| B35 | two store claims racing on one Bot (DB level) | one `leased` row; the loser gets `BUSY` (partial unique index) |

## 5. Acceptance → test mapping

Test file: `tests/test_worktree_provider.py` — **real** `git` executable, **real** SQLite file and
**real** directories in `tmp_path`; no mock of the code under test.

| Acceptance | Test |
|---|---|
| A1 · acquire creates the id-derived checkout and leases it | `::test_acquire_creates_id_derived_checkout_and_leases` |
| A2 · acquire is idempotent for the same run | `::test_acquire_is_idempotent_for_the_same_run` |
| A3 · a second acquire while leased is `BUSY` and dirty work survives | `::test_second_acquire_while_leased_is_busy_and_keeps_dirty_work` |
| A4 · one active lease per Bot across repositories | `::test_one_active_lease_per_bot_across_repositories` |
| A5 · release keeps a dirty checkout and records `dirty` | `::test_release_keeps_dirty_checkout_and_records_dirty_state` |
| A6 · checkpoint is a local-only commit | `::test_checkpoint_commits_locally_and_never_pushes` |
| A7 · checkpoint on a clean checkout is a no-op | `::test_checkpoint_is_a_noop_on_a_clean_checkout` |
| A8 · reset requires explicit confirmation | `::test_reset_requires_explicit_confirmation` |
| A9 · reset checkpoints, discards and stays recoverable | `::test_reset_checkpoints_then_discards_and_is_recoverable` |
| A10 · reset is refused while leased | `::test_reset_is_refused_while_leased` |
| A11 · reset on a clean checkout succeeds with confirmation | `::test_reset_with_no_dirty_state_succeeds_after_confirmation` |
| A12 · acquire → dirty → checkpoint → reset → acquire cycle | `::test_acquire_release_reset_acquire_cycle` |
| A13 · outside-state-root paths are refused | `::test_outside_state_root_paths_are_refused` |
| A14 · occupied directories are never deleted | `::test_occupied_worktree_directory_is_never_deleted` |
| A15 · moved/deleted repo and broken `.git` are `REPO_NOT_BOUND` | `::test_repo_deleted_or_git_broken_is_repo_not_bound` |
| A16 · branch checked out elsewhere is a conflict | `::test_branch_checked_out_elsewhere_is_a_conflict` |
| A17 · base sha must be a real commit | `::test_base_sha_must_be_a_real_commit` |
| A18 · fix checkout limit (main + one) | `::test_fix_checkout_limit_is_two_total` |
| A19 · provider layout agrees with `storage.paths` | `::test_layout_agrees_with_storage_paths` |
| A20 · errors and events do not leak absolute paths | `::test_errors_and_events_do_not_leak_absolute_paths` |
| A21 · crash-window adoption | `::test_acquire_heals_a_checkout_without_a_row` |
| A22 · pruned checkout is recreated | `::test_acquire_recreates_a_pruned_checkout` |
| A23 · release never creates a row | `::test_release_clears_the_lease_and_never_upserts_a_row` |
| A24 · checkout list includes main and fix checkouts | `::test_checkout_list_includes_main_and_fix_checkouts` |
| A25 · gates / layers / codemap / reverse injections | `bash scripts/check.sh all`; `python scripts/gate-layers.py`; `tests/test_reverse_checks.py` V02 rows |

## 6. Typed surface

```python
# gitops/worktree_provider.py
WORKTREE_STATES = ("absent", "ready", "dirty", "leased", "released")
INVALID_PARAMS, REPO_NOT_BOUND, BAD_BASE_REF, PATH_OUTSIDE_ROOT = ...
WORKTREE_CONFLICT, BUSY = ...
ADAPTER_UNAVAILABLE, INTERNAL = ...

@dataclass(frozen=True) class WorktreeRecord:      # one `worktrees` row
    worktree_id: str; repo_id: str; bot_id: str; path: str; branch: str | None
    base_sha: str | None; state: str; lease_run_id: str | None
    created_at: float; updated_at: float

@dataclass(frozen=True) class AcquireRequest:
    repo_id: str; bot_id: str; bot_token: str; repo_root: Path
    base_sha: str; branch: str; run_id: str | None = None
@dataclass(frozen=True) class AcquireResult:
    record: WorktreeRecord; reused: bool; created: bool; dirty: bool; wip_commit: str | None
@dataclass(frozen=True) class ReleaseResult:
    record: WorktreeRecord | None; released: bool; dirty: bool
@dataclass(frozen=True) class CheckpointResult:
    record: WorktreeRecord; created: bool; commit: str | None; files: int
    diff_sha256: str | None
@dataclass(frozen=True) class ResetResult:
    record: WorktreeRecord | None; reset: bool; discarded_files: int
    discarded_diff_sha256: str | None; wip_commit: str | None
@dataclass(frozen=True) class CheckoutEntry:
    path: str; branch: str | None; head_sha: str | None; tracked: bool; name: str
@dataclass(frozen=True) class FixCheckoutResult:
    path: str; branch: str; base_sha: str; index: int

class WorktreeProviderError(Exception):    # code + fixed message
class WorktreeStateError(RuntimeError):  # raised by the store; code + message

class WorktreeStateStore(Protocol):         # implemented by storage/worktree_store.py
    def get(self, repo_id: str, bot_id: str) -> WorktreeRecord | None: ...
    def list_for_repo(self, repo_id: str) -> list[WorktreeRecord]: ...
    def leased_for_bot(self, bot_id: str) -> WorktreeRecord | None: ...
    def insert(self, *, repo_id, bot_id, path, branch, base_sha, state, lease_run_id,
               now) -> WorktreeRecord: ...
    def claim(self, repo_id, bot_id, *, run_id, now) -> WorktreeRecord: ...
    def release(self, repo_id, bot_id, *, state, now) -> WorktreeRecord: ...
    def set_state(self, repo_id, bot_id, *, state, now) -> WorktreeRecord: ...

class WorktreeProvider:
    def __init__(self, store: WorktreeStateStore, *, worktrees_root: Path,
                 clock: Callable[[], float] = time.time,
                 emit: Callable[[str, Mapping[str, object]], None] | None = None) -> None
    def layout_path(self, repo_id: str, bot_token: str) -> Path
    def get(self, repo_id, bot_id) -> WorktreeRecord | None
    def list(self, repo_id) -> list[WorktreeRecord]
    def checkouts(self, *, repo_id, bot_token, repo_root) -> list[CheckoutEntry]
    def acquire(self, request: AcquireRequest) -> AcquireResult
    def release(self, repo_id, bot_id) -> ReleaseResult
    def checkpoint(self, repo_id, bot_id, *, task, run_id=None) -> CheckpointResult
    def reset(self, repo_id, bot_id, *, confirm, task="reset") -> ResetResult
    def acquire_fix_checkout(self, *, repo_id, bot_token, repo_root,
                             workstream_branch, base_sha) -> FixCheckoutResult

# storage/worktree_store.py
class WorktreeStore:                        # own connection, own lock, context manager
    def __init__(self, path: Path | None = None) -> None
    def close(self); __enter__/__exit__
```

## 7. Files touched

- new `src/postel_studio/gitops/worktree_provider.py`, `src/postel_studio/storage/worktree_store.py`
- new `tests/test_worktree_provider.py`
- edit `tests/test_reverse_checks.py` (append-only: 2 V02 rows)
- edit `scripts/gate-layers.py` (2 registrations + forbidden tuples)
- edit `docs/codemap/`: new `03-modules/worktree-provider.md`, rows in `03-modules/README.md`,
  `README.md` reading tree, `02-layers.md` (files + the one peer edge), `04-capabilities.md`
  (workspace lifecycle pointer), `05-change-impact.md` (path/dirty rules)
- new this document
- **nothing** in `storage/db.py`, `api/`, `web/`, `remote/`, `runtime/` (see §2, D1)

## 8. Reverse injections (09 §2.1)

Appended to `tests/test_reverse_checks.py` (append-only; 143 collected cases on the rebased base
after R05's, C01's and G07's rows, 145 after this slice).

| # | Injected defect (file / snippet) | Must turn red |
|---|---|---|
| V02 #1 | `worktree_provider.py`: the dirty classifier returns `"ready"` unconditionally — a dirty checkout is reported clean after release/acquire (the row looks as if the uncommitted work vanished) | `tests/test_worktree_provider.py::test_release_keeps_dirty_checkout_and_records_dirty_state` |
| V02 #2 | `worktree_provider.py`: the containment check is bypassed (`if False:`) — a symlinked `<root>/<repo_id>` escapes the state root and the provider would create the checkout outside it | `tests/test_worktree_provider.py::test_outside_state_root_paths_are_refused` |

Each injection must fail the named test on an **assertion** (the harness rejects breakage-style
reds). Both are "hard constraint without a test would be a decoration" rows per 09 §2.1.

## 9. Prohibitions

- No WS method / HTTP route / frame payload / page/DOM change (D04/U06/U09 own those).
- No change to `07` / `17` / `18` / `19` contracts, no new 07 §1.3 row (D9, Q2).
- No edit to `storage/db.py`, `api/`, `web/`, `remote/`, `runtime/`.
- No `shell=True`, no string-built command, no `--force`, no implicit `reset --hard`, no `clean -x`.
- No network call, no push/fetch, no credential helper use, no secret in a message/log/event.
- No absolute path or user file content in an exception message, an emitted event or the audit row.
- No deletion of user files: a directory the provider did not create is never removed; only a
  clean checkout this call created is rolled back.
- No schema change and no new table/index (D02's v9 is frozen); no `worktree_leases` write.

## 10. Not done / not verified

- **Not done**: RPC/frames + `ERROR_TEXT` for the three pending codes (D04b, Q2); Workspace panel
  (U06/U09); workstream allocation and branch policy (V03); rebase (V04); submission-gated reset
  authorization (V04/V05, Q4); worktree removal/abandon (V04+); the `released` row state.
- **Not done**: an event bus. The provider takes an injected `emit` sink; the orchestrator's
  `EventHub` wiring is D04b's job (V02 only proves the event names/payloads of doc 19 §7).
- **Not done**: `worktree_leases` (M3) migration/cleanup — the M3 table stays audit-only per doc
  18 §2.4.
- **Not verified**: a real process kill between `git worktree add` and the row INSERT or between
  the WIP commit and the hard reset. The crash windows are simulated by deleting the row / the
  directory (B2, B4, D11), not by `SIGKILL`.
- **Not verified**: concurrent provider instances racing on the same Bot. The DB partial unique
  index is the lock (B35 is asserted at the store level); no two-process race is executed.
- **Not verified**: git versions other than the CI one; the commands used are `worktree add`,
  `worktree list --porcelain`, `worktree prune`, `worktree remove`, `status --porcelain`,
  `add -A`, `commit`, `rev-parse`, `cat-file -e`, `diff --cached`, `reset --hard` and
  `check-ref-format` (all long-stable, none locale-parsed).
- **Not verified**: behavior on case-insensitive filesystems / Windows (the repo is Linux-first;
  the id-derived token is lowercased by D04a for that reason).

## 11. Open questions

| # | Question | Owner | Default in this slice |
|---|---|---|---|
| Q1 | v9's `UNIQUE(repo_id, bot_id)` cannot represent doc 19 §1's second (fix) checkout. Does the schema need a `purpose`/`workstream_id` column (additive, D02 change control) or should fix checkouts stay git-registry-only? **Lead ruling (V02 review): accepted for M4; the schema owner decides at D04b — additive v11 only if genuinely needed; not a permanent shape.** | D04b schema owner | git-registry-only; `checkouts()` lists them from git; no schema change here |
| Q2 | doc 19 §1 names `WORKTREE_BUSY`, doc 18 §5 names `WORKTREE_DIRTY`, doc 19 §1 names `WORKTREE_LIMIT`; none are in 07 §1.3 yet. V02 may not edit `07`/`api/`, so it reuses `BUSY` / `WORKTREE_CONFLICT` / `WORKTREE_CONFLICT` (D9). Add the frozen names + `ERROR_TEXT` when D04b exposes `worktree.*`? | D04b | registered codes only; no 07 edit; the mapping is recorded in D9 |
| Q3 | Who reads the discarded-diff/WIP audit record? doc 19 §1 says "the audit log"; `storage.paths.append_audit` is the JSONL sink. Wiring is the caller's (D04b) job or should V02 append to `audit.jsonl` itself? | D04b | injected `emit` sink; the provider never writes the audit file directly (keeps gitops free of storage IO) |
| Q4 | doc 11 D11 allows `reset --hard` only in the Bot checkout "after a verified submission/integration". V02 cannot see submissions; who enforces that precondition? | V04/V05 | `confirm=True` is the explicit human/Bot confirmation; the semantic precondition is the caller's gate |
| Q5 | Should `acquire` require a `run_id` (i.e. only a run may acquire)? The doc-19 diagram has acquire→ready then lease, but doc 18 §5 has no `worktree.lease` method. | D04b | both forms supported: with a run it writes `leased` atomically; without it writes `ready`/`dirty` (M3-style callers) |

## 12. Executable evidence

> Filled from real runs in this worktree before the PR (09 §3.4); every number below is pasted from
> the command above it. The spec is the branch's first commit (09 §1.1). Evidence runs were taken on
> the final rebased head (`origin/main = d75dc76`, G07 merged; head `e397210` before this evidence
> commit).

```bash
# 1) 09 §1.1: spec-first guard
python3 scripts/check-spec-first.py --base origin/main; echo "rc=$?"

# 2) the slice's own tests (real git, real SQLite)
uv run pytest tests/test_worktree_provider.py

# 3) the two reverse injections
uv run pytest tests/test_reverse_checks.py -k "V02"
uv run pytest tests/test_reverse_checks.py --collect-only | tail -1

# 4) full quality gate
bash scripts/check.sh all

# 5) layer gate on the real repository
uv run python scripts/gate-layers.py
```

```text
$ python3 scripts/check-spec-first.py --base origin/main
base: d75dc7641861d444a6649c09998be6e158e439a2  head: e3972107677216994406104c8bd338d39c824aa0
first commit: 3f26c0940d docs(v02): worktree provider spec — acquire/release/reset, dirty/WIP handling
spec files in first commit: ['docs/design/issues/V02-worktrees.md']
✅ 09 §1.1 spec-first OK

$ uv run pytest tests/test_worktree_provider.py
..............................                                           [100%]
30 passed in 0.98s

$ uv run pytest tests/test_reverse_checks.py -k "V02"
..                                                                       [100%]
2 passed, 143 deselected in 0.48s

$ uv run pytest tests/test_reverse_checks.py --collect-only | tail -1
145 tests collected in 0.01s

$ uv run python scripts/gate-layers.py
✅ 层依赖门禁通过（82 个模块，82 条登记）

$ bash scripts/check.sh all
✅ lint / format / types
1866 passed, 1 skipped in 310.51s (0:05:10)
Required test coverage of 60.0% reached. Total coverage: 90.35%
✅ 文档门禁通过（md 文件 103 / 内联行号 95 / 模块符号行 1032 / 模块符号跳过 167 / 符号行 15 / 行数表 71 / 链接 564 / 页面 id 1）
✅ 层依赖门禁通过（82 个模块，82 条登记）
✅ 代码与代码地图同时改动
✅ secrets
质量门禁全部通过
```

### 12.1 One real acquire → dirty → checkpoint → reset → acquire cycle

Run directly against a temp repository and the real state DB (`POSTEL_HOME=/tmp/v02-evidence-home`),
not through the test suite — the same code path the tests exercise, printed as a transcript:

```text
1 acquire : state=leased lease=run-1 path=worktrees/73f055bcb1dd/bot_01m8mhrrt7f1118dn66ne2g6m4
2 release : state=dirty dirty=True lease=None
3 checkpoint: created=True commit=195a230f files=1 sha=621edcb6ebf6
4 reset   : reset=True discarded_files=1 wip=10765d5d discarded_sha=8c060040fb1c
5 acquire : reused=True state=leased same_worktree=True
events    : ['workspace.acquired', 'workspace.released', 'workspace.reset', 'workspace.acquired']
absolute paths in event names: False
```

- step 2: `release` cleared the lease but left the uncommitted file on disk and wrote `dirty`;
- step 3: the WIP checkpoint is a local commit (`wip(t1): checkpoint`), no network involved;
- step 4: `reset` required `confirm=True`, recorded `discarded_files=1`, the WIP sha and the
  discarded-diff sha256 in the event; the working tree is clean and the WIP commit object is still
  readable by its sha (recoverable);
- step 5: the next acquire reuses the same worktree row and row id.

## 13. DoD checklist (09)

- [x] spec is the branch's first commit (§1.1) — guard run pasted in §12
- [x] acceptance → test mapping (§5) — every acceptance row names a test
- [x] boundary matrix (§4) — enumerated from the state machine + DB invariants, not the happy path
- [x] 2 reverse injections (§8) — each verified to turn its named test red on an assertion
- [x] `bash scripts/check.sh all` green — raw tail pasted in §12 / PR body
- [x] codemap updated (module page + README tree + row-count table + layers)
- [x] file-size budget: n/a (retired, doc 04 §1); full `git diff --stat` in the PR body
- [x] no new 07 §1.3 code (D9); no `api/`/`web/`/`runtime/`/`remote/` change (§7)
