# V05 · Maintainer integration: ff-only, protected paths, atomic main update

- **Milestone** M4 · **Lane** D (repo domain) · **Depends on** V04 (submissions / review rounds /
  review policy, merged `119f0f2`), V02 (`release`, merged `da19b3b`), V03 (workstreams, merged),
  V01 (`BoundRepo.protected_paths`), D02 (schema v9 `submissions` / `workstreams`), D04a (closed
  vocabularies), doc 19 §4–§5, doc 20 U35 + D10.
- **User path**: a maintainer clicks **集成到 main（ff-only）** on an accepted submission. The
  kernel advances the repository's default branch to **exactly** the submission head — one commit,
  no merge commit, no force — and only when every gate holds: the submission is `accepted`, the
  recorded base is still in `main`, `main` is an ancestor of the head (so the update really is a
  fast-forward), no protected path is touched by the final diff, and the person/Bot integrating is
  **not** the Bot that wrote it (doc 20 U35). Afterwards the submission is `merged` with the
  integration sha, the workstream is `merged`, and the worker's worktree is released **without
  deleting a single uncommitted byte** (doc 19 §1 / D10). If `main` has moved, the answer is
  `NOT_FAST_FORWARD` (or `MAIN_MOVED`) as **data the worker can act on** — rebase and open a new
  round — never an automatic rebase, never a rewrite of `main`. If anything fails after the ref
  update, the recorded state is rolled back and `main` is byte-identical to what it was.

This slice is the **integration service only**: no WS method, no HTTP route (D04b owns
`submission.integrate`), no UI (U05), no remote sync / push (V06), no revert UI (M5 renders
`integration.reverted` later), no schema change.

## 1. In scope

1. A **vocabulary module** (`domain/integration.py`, L0 pure): the closed set of integration
   blocker codes, the two gate-shaped value types, the `IntegrationRecord` value type, the store
   Protocol and the store's typed error. It **reuses** V04's policy blocker codes rather than
   re-deriving them (`MAIN_MOVED` / `PROTECTED_PATH_TOUCHED` / `REVIEWER_IS_WORKER` are literally
   the same strings, imported and asserted equal) and reuses
   `domain.submissions.protected_paths_touched` as the protected-path matcher — this slice owns no
   glob logic.
2. A **write surface** (`gitops/branch_advance.py`, L0): four literal-argv commands and nothing
   else — `symbolic-ref` (which branch is checked out here), `rev-parse --is-bare-repository`,
   `update-ref <ref> <new> <old>` (**compare-and-swap**, the atomic main update) and
   `read-tree (-n) -u -m <sha>` (make the primary checkout follow the ref, refusing rather than
   overwriting local work). No `--force`, no `reset --hard`, no `checkout -f`, no `push`.
3. A **store** (`storage/integration_store.py`, L0 SQLite): the `integration.started` /
   `integration.succeeded` / `integration.failed` audit rows plus **one transaction** that moves
   `submissions.accepted → merged` and `workstreams.active → merged` (v10 has no integration
   columns; the integration sha is the submission head and is recorded on the audit row — the same
   honest workaround V04 used for per-round heads, spec D6). Own connection; **no edit to
   `storage/db.py`**, schema stays **v10**.
4. A **service** (`integration_service.py`, L3): the ordered gates, the CAS update, the primary
   checkout reconciliation, the rollback, the single-transaction state move, the V02 worktree
   release, and doc 19 §7's events through the injected publisher.
5. Real-git, real-SQLite tests (real temp repos, real commits, real `worktree add`, V02's real
   provider, V03's real service, V04's real service); codemap; layer registration; three reverse
   injections; this spec.

## 2. Out of scope

- `submission.integrate` / any RPC frame, payload casing, gateway wiring (D04b). The service
  returns a frozen outcome that carries the registered code D04b will map onto a frame error.
- Rebase, WIP checkpoint, push, branch deletion, remote fetch (V03/V04/V06). `NOT_FAST_FORWARD` and
  `MAIN_MOVED` are returned as **states**, never acted on.
- Revert *as a user action* (doc 19 §5's `git reset --keep <old-main>` re-run is M5's revert
  button; this slice only uses rollback for its own failed attempt, and records both shas).
- Any schema change; any `web/`, `api/` handler; any `runtime/`, `remote/` change. The one
  `api/` edit is the additive `ERROR_TEXT` row for the single new code (§D4), which 09 §2.2
  requires in the same PR as the 07 §1.3 row.
- `submission_service.py` is **not modified**: V05 composes the stores directly. Nothing in V04's
  contract is relaxed (V04's own test asserting `merged` is unreachable from `decide` still holds;
  `merged` is reachable only through this slice).

## 3. Rulings (contracts; implementers must not change them unilaterally)

### D1 — Four new files, one additive table row, no shared-file edit

| File | Layer | Job |
|---|---|---|
| `src/postel_studio/domain/integration.py` | L0 (pure) | blocker codes (reusing V04's), gate/record value types, store Protocol, typed store error |
| `src/postel_studio/gitops/branch_advance.py` | L0 (git write) | `update-ref` CAS, `read-tree` reconciliation, two read probes |
| `src/postel_studio/storage/integration_store.py` | L0 (SQLite) | the three audit rows + the one `accepted → merged` transaction |
| `src/postel_studio/integration_service.py` | L3 | gates, CAS, rollback, state move, release, events |

`storage/db.py` is **not** edited. `gitops/worktrees.py` is **not** edited: its allow-list (S7 D5 +
S11 D5) stays "worktree/candidate operations only", and V05's three git writes live in their own
auditable module. `04-capabilities.md` records the second write surface.

**Why a new write module instead of extending `gitops/worktrees.py`.** That file's docstring is the
write allow-list for M3 (worktree add/remove/prune, commit, branch, HEAD) plus V04's `squash_branch`.
V05 needs "advance `refs/heads/<default>` with a compare-and-swap, and make the checkout follow".
Folding it in would make one file own two unrelated lifecycles (Bot workspace vs. main), and the
reviewer of either slice would have to re-read the other. Two modules, one rule each.

### D2 — The gates, in this order, all **before** any write

| # | Gate | Passes when | Blocker when it fails |
|---|---|---|---|
| 1 | `submission_state` | state is `accepted` | `SUBMISSION_NOT_ACCEPTED` (detail = state) / `ALREADY_MERGED` (detail = the recorded integration sha) |
| 2 | `workstream_state` | the submission's workstream is `active` | `WORKSTREAM_NOT_ACTIVE` (detail = state / missing) |
| 3 | `distinct_maintainer` | `integrated_by` ≠ submitting Bot **and** the accepting decision's actor ≠ submitting Bot (doc 20 U35) | `REVIEWER_IS_WORKER` (detail names the side: self-integration / self-approval) |
| 4 | `client_view` | `expected_main_sha` absent or equal to `main`'s head | `MAIN_MOVED` (detail = both shas) |
| 5 | `base_contained` | `is_ancestor(base_sha, main_head) is True` | `MAIN_MOVED` (detail = current main sha) |
| 6 | `non_empty` | the submission diff (`base..head`) touches ≥ 1 path | `EMPTY_DIFF` |
| 7 | `ff_possible` | `is_ancestor(main_head, head_sha) is True` | `NOT_FAST_FORWARD` (detail = main sha + head sha) |
| 8 | `protected_paths` | no path of the **final diff** (`main_head..head`, two-dot) matches the effective protected list | `PROTECTED_PATH_TOUCHED` (detail = up to 5 matched paths; `matched_paths` carries all of them) |

Every gate is evaluated in every attempt (no short-circuit), so the returned outcome shows the whole
picture and an auditor can see that, say, `ff_possible` was fine while `protected_paths` blocked.
The gates deliberately do **not** include `worker_permission` or `review_decision`: those are V04's
auto-acceptance gates and the decision is already `accepted` (that is gate 1). The protected-path
and reviewer conditions are the two doc-19 §4 conditions that keep applying **after** acceptance
(U05-S17: "集成到 main is unavailable in every mode"; doc 20 U35: distinct maintainer required).

`next_step` is data: `rebase_and_resubmit` for `MAIN_MOVED` / `NOT_FAST_FORWARD` (task 5: the worker
has an action, the kernel does not perform it), `clean_checkout` for `CHECKOUT_DIRTY`,
`human_review` for `REVIEWER_IS_WORKER` / `PROTECTED_PATH_TOUCHED`, `none` otherwise.

### D3 — The main update is a compare-and-swap, and rollback is the only unwind

```
gates → audit(integration.started) → update-ref refs/heads/<default> <head> <main_before>
      → read-tree -u -m <head>   (only when this checkout has <default> checked out)
      → re-read <default> == <head>
      → ONE transaction: submissions accepted→merged + workstreams active→merged + audit row
      → V02 release (dirty bytes preserved) → audit/event integration.succeeded
```

- `update-ref <ref> <new> <old>` **is** the atomicity: it either moves the ref or refuses because
  the expected old value is not there. A concurrent integration loses this race with a refusal
  instead of overwriting the winner (`MAIN_MOVED`).
- No `merge`, no `commit`, no `--force`, no `reset --hard`: after the CAS the only object that
  changed is one ref (plus the index/worktree of the checkout that already had it).
- If **anything** after the CAS fails (reconciliation refused, re-read disagrees, store transaction
  fails), the service runs the recorded unwind: `update-ref <ref> <main_before> <head>` +
  `read-tree -u -m <main_before>`, then proves `main == main_before`. Doc 19 §5 sanctions exactly
  this ("re-run the recorded rollback … the audit records both shas").
- Reconciliation is done with `read-tree -u -m`, **not** `checkout -f`/`reset --hard`: it refuses
  when local work would be overwritten (measured, §7 E2). A refusal is a failed integration with
  `CHECKOUT_DIRTY`, `main` untouched, and the user's local edits untouched — the same answer git
  itself gives to `git pull` in that situation.

### D4 — One new error code: `INTEGRATION_BLOCKED`

Refusals are **data** (a state the worker/human can act on) but a frame still needs one stable code,
so this slice registers exactly one:

| code | HTTP | meaning | retry |
|---|---|---|---|
| `INTEGRATION_BLOCKED` | 409 | the integration was refused by a gate; `blockers` names which (`MAIN_MOVED` / `NOT_FAST_FORWARD` / `PROTECTED_PATH_TOUCHED` / …) | after rebase / new round / human |

It is added to `docs/design/07-api-contract.md` §1.3 and to `api/errors.ERROR_TEXT` in this PR
(09 §2.2: a new code needs both sides in the same PR; `tests/test_states.py` reconciles them).
Hard failures keep the existing codes: `REPO_NOT_BOUND` (unbound / no default branch),
`INVALID_PARAMS` (ids/args), `WORKTREE_CONFLICT` (the store refused the state move),
`ADAPTER_UNAVAILABLE` (git missing), `INTERNAL` (git timeout / rollback could not be proven).
`MAIN_MOVED` / `NOT_FAST_FORWARD` / `PROTECTED_PATH_TOUCHED` are **not** registered as error codes:
V04 froze them as policy **data** (`POLICY_BLOCKER_CODES`, and `test_submissions.py` asserts that
set is disjoint from `ERROR_TEXT`). Registering them would break that contract for no gain — the
blocker list carries them verbatim, so a client reads the actionable state from data and the code
from the frame.

### D5 — `integration_sha` is the submission head, and it is recorded where it can be read back

`ff-only` means `main` becomes **exactly** `submission.head_sha`; there is no third commit. So
`IntegrationRecord.integration_sha == submission.head_sha` and `submissions.head_sha` needs no
update. The value is recorded on the `integration.succeeded` audit row (v10 has no column for it —
the same D6 decision V04 took for per-round heads), and a second `integrate` call reads that row to
answer `ALREADY_MERGED` with the sha. A check asserts the equality so a future squash-integration
slice cannot silently reuse this field for a different meaning.

### D6 — The worker's checkout is released, never cleaned

After a successful integration the service calls **V02's** `release` (injected, no import of the
provider's internals). `release` clears the lease, makes **no git write**, and writes the truthful
`ready`/`dirty` state — uncommitted bytes and the `wip(...)` commits stay exactly where they were
(doc 19 §1 / D10). A release failure does **not** undo the integration (main is already correct and
`main` must never be rewritten for bookkeeping); the outcome says `worktree_released: False` with a
reason, because that is the truth.

### D7 — The submission's branch survives

Doc 19 §5: "the worker's branch is kept for history (no delete until explicit cleanup)". Nothing
here deletes a ref other than the rollback of our own `main` update.

## 4. Boundary matrix (enumerated from the data model, not the happy path)

Entities: `submissions` row (accepted / merged / every other state), `workstreams` row
(active/abandoned/merged/missing), `worktrees` row (leased? dirty? missing), `repos` row (bound?
protected list? default branch?), git (`main` moved / rewritten / equal / absent, branch rebased or
not, diff empty / protected / renamed), the primary checkout (clean / dirty-overlapping / detached /
bare), the acting identity (worker Bot / distinct maintainer), and concurrency (one winner, one
loser).

| # | Situation | Expected |
|---|---|---|
| B1 | accepted, `main` unchanged, ff possible, clean checkout | integrated; `main` == submission head; no merge commit; submission `merged`; workstream `merged`; worktree released; events `started` + `succeeded` |
| B2 | accepted, `main` unchanged, primary checkout clean | the primary working tree follows the ref (`git status` clean, the submitted file is on disk) |
| B3 | primary checkout on another branch / detached / bare repo | integrated; reconciliation skipped and reported as such (no index write) |
| B4 | `main` advanced with commits the branch does not contain | `NOT_FAST_FORWARD`, `main` byte-identical, `next_step=rebase_and_resubmit` |
| B5 | branch rebased onto the new `main` (ff possible again) | integrated; `main` advances to the rebased head |
| B6 | `main` rewritten so the recorded base is gone | `MAIN_MOVED`, `main` byte-identical |
| B7 | caller's `expected_main_sha` does not match | `MAIN_MOVED` (both shas in the detail), `main` byte-identical |
| B8 | protected path in the final diff (`.github/workflows/**`, `LICENSE`, `.env*`, `**/*.pem`) | `PROTECTED_PATH_TOUCHED` with **all** matched paths; `main` byte-identical |
| B9 | the protected path is reached by a **rename** (`src/x` → `LICENSE`) | refused: `--no-renames` reports both names, so the addition is visible |
| B10 | submission `open` / `in_review` / `changes_requested` / `rejected` / `abandoned` | `SUBMISSION_NOT_ACCEPTED` (detail = state), `main` byte-identical |
| B11 | submission already `merged` (a second click) | `ALREADY_MERGED` with the recorded integration sha; `main` byte-identical |
| B12 | submission head has an empty diff (`base` tree == head tree) | `EMPTY_DIFF`; `main` byte-identical |
| B13 | `integrated_by` is the submitting Bot | `REVIEWER_IS_WORKER` ("self-integration"); `main` byte-identical |
| B14 | the accepting decision's actor is the submitting Bot (self-approval) | `REVIEWER_IS_WORKER` ("self-approval"); `main` byte-identical |
| B15 | workstream abandoned / merged before integration | `WORKSTREAM_NOT_ACTIVE`; `main` byte-identical |
| B16 | concurrent integration: `main` moves between the gate read and the CAS | the loser refuses with `MAIN_MOVED`; `main` keeps the **winner's** sha (never the loser's head) |
| B17 | local edits in the primary checkout overlap the diff | `CHECKOUT_DIRTY`; `main` byte-identical; the local edit intact |
| B18 | the store refuses the state move **after** the ref update | unwind: `main` byte-identical, checkout back to the old tree, typed error; `integration.failed` emitted |
| B19 | release fails after a successful integration | integration stands (`merged`, `main` advanced); outcome reports `worktree_released=False` + reason |
| B20 | worker checkout is dirty (uncommitted file) at integration time | integration succeeds; the release keeps the file and the row says `dirty` |
| B21 | unknown / malformed submission id | `INVALID_PARAMS`; nothing read or written |
| B22 | repo unbound or default branch unreadable | `REPO_NOT_BOUND`; nothing written |
| B23 | every emitted event / error message | no absolute path (repo-relative paths only, like V04's review anchors) |
| B24 | every code this slice answers | registered in 07 §1.3 (`INTEGRATION_BLOCKED` + the existing five) |
| B25 | the submission's branch after integration | still points at the integrated head (kept for history) |
| B26 | a competitor lands **between** the gates and the CAS | our `update-ref` refuses, `MAIN_MOVED` is returned, the winner's commit survives (real interleaving, not a simulated one) |
| B27 | the checkout is dirtied **between** the dry run and the update | unwind → `CHECKOUT_DIRTY`, `main` back to its value, the user's bytes intact |
| B28 | a bare repository as the bound repo | integrates; `reconciled=False` (no working tree to reconcile) |

## 5. Acceptance → test mapping

Test file: `tests/test_integration.py` — real `git` executable, real commits, real temp SQLite under
an isolated `POSTEL_HOME`, V02's real `WorktreeProvider`, V03's real `WorkstreamService`, V04's real
`SubmissionService`. No mock of the code under test; the only injected fakes are the *store wrapper*
and the *release source* used to force the two post-write failure paths.

| Acceptance | Test |
|---|---|
| A1 · an accepted submission integrates ff-only and `main` becomes the exact head | `::test_integrate_fast_forwards_main_to_the_exact_head` |
| A2 · integration is ff-only: one commit, never a merge commit | `::test_integration_creates_no_merge_commit` |
| A3 · the primary checkout follows the ref | `::test_primary_checkout_follows_the_advanced_ref` |
| A4 · detached / bare primary: integration stands, reconciliation reported as skipped | `::test_detached_and_bare_primary_skip_reconciliation`, `::test_integration_works_on_a_bare_origin` |
| A5 · `main` moved, branch not rebased → `NOT_FAST_FORWARD`, untouched | `::test_diverged_main_refuses_with_not_fast_forward`, `::test_main_moving_before_the_gates_is_a_plain_refusal` |
| A6 · rebased branch integrates | `::test_rebased_branch_integrates` |
| A7 · rewritten `main` → `MAIN_MOVED`, untouched | `::test_rewritten_main_refuses_with_main_moved` |
| A8 · caller's expected sha mismatch → `MAIN_MOVED` | `::test_expected_main_sha_mismatch_is_refused` |
| A9 · protected path → refused with the matched list | `::test_protected_path_refuses_with_the_matched_paths`, `::test_protected_path_via_rename_is_caught` |
| A10 · not-accepted states are refused | `::test_non_accepted_states_are_refused` |
| A11 · already merged is refused with the integration sha | `::test_second_integration_reports_already_merged` |
| A12 · empty diff is refused | `::test_empty_diff_is_refused` |
| A13 · author == reviewer (both sides) | `::test_author_equal_reviewer_is_refused` |
| A14 · workstream not active | `::test_inactive_workstream_is_refused` |
| A15 · concurrent attempt loses the CAS and does not force | `::test_concurrent_integration_loses_the_compare_and_swap` |
| A16 · store failure after the ref update rolls `main` back byte-identically | `::test_store_failure_after_the_ref_update_rolls_main_back` |
| A17 · local edits overlapping the diff roll `main` back (before and after the dry run) | `::test_dirty_primary_checkout_rolls_main_back`, `::test_checkout_dirtied_after_the_dry_run_is_unwound` |
| A18 · release failure does not undo the integration | `::test_release_failure_does_not_undo_the_integration` |
| A19 · dirty worker checkout survives the release | `::test_dirty_worktree_is_released_without_losing_bytes` |
| A20 · the audit row carries the gates; ids/shas only | `::test_audit_trail_records_the_gates` |
| A21 · no absolute path in any message or event | `::test_errors_and_events_do_not_leak_absolute_paths` |
| A22 · registered codes only; the blocker vocabulary is data | `::test_every_code_this_slice_emits_is_registered`, `::test_blocker_codes_reuse_policy_vocabulary` |
| A23 · outcomes are frozen; the branch survives | `::test_outcome_is_immutable`, `::test_the_submission_branch_survives` |
| A24 · malformed / unknown submission id, unbound repo | `::test_invalid_and_unknown_ids_are_refused`, `::test_unbound_repo_is_refused` |
| A25 · the store refuses a state move it cannot justify; attempt rows are idempotent | `::test_store_refuses_a_state_move_it_cannot_justify`, `::test_store_attempt_rows_are_validated_and_idempotent`, `::test_store_reads_return_none_for_unknown_rows`, `::test_service_get_is_case_insensitive_and_rejects_malformed_ids` |
| A26 · the write surface itself: CAS refusal, branch/object-id validation, checkout probes | `::test_branch_advance_compare_and_swap`, `::test_branch_advance_rejects_abbreviated_object_ids` |
| A27 · the pure gate evaluation (no IO): healthy matrix, fail-closed author, no short-circuit | `::test_pure_gates_pass_the_whole_matrix`, `::test_pure_gates_fail_closed_on_an_unknown_author`, `::test_pure_gates_report_every_closed_gate_at_once` |
| A28 · gates / layers / codemap / reverse injections | `bash scripts/check.sh all`, `tests/test_reverse_checks.py` V05 rows |

## 6. Typed surface

```python
# domain/integration.py  (pure; no IO, no git, no SQLite)
INTEGRATION_BLOCKED = "INTEGRATION_BLOCKED"          # the one new 07 §1.3 code
SHARED_POLICY_BLOCKERS = frozenset({"MAIN_MOVED", "PROTECTED_PATH_TOUCHED", "REVIEWER_IS_WORKER"})
INTEGRATION_BLOCKER_CODES: frozenset[str]            # SHARED_POLICY_BLOCKERS | {NOT_FAST_FORWARD, ...}
NEXT_REBASE_AND_RESUBMIT / NEXT_CLEAN_CHECKOUT / NEXT_HUMAN_REVIEW / NEXT_NONE
AUDIT_INTEGRATION_STARTED / _SUCCEEDED / _FAILED

@dataclass(frozen=True, slots=True) class IntegrationGate: name, ok, detail
@dataclass(frozen=True, slots=True) class IntegrationBlocker: code, detail
@dataclass(frozen=True, slots=True) class IntegrationRecord:
    submission_id, repo_id, workstream_id, integration_sha, main_before, main_after,
    integrated_by, created_at
class IntegrationStateError(RuntimeError):           # code + fixed message (store → service)
class IntegrationStateStore(Protocol):               # implemented by storage/integration_store.py

# gitops/branch_advance.py
checked_out_branch(root) -> str | None
is_bare_repository(root) -> bool
advance_branch(root, branch, new_sha, *, expected_old) -> None        # CAS update-ref
reconcile_checkout(root, sha) -> bool                                 # read-tree -u -m; False = refused
dry_run_reconcile(root, sha) -> bool                                  # read-tree -n; False = would refuse

# integration_service.py
class IntegrationServiceError(Exception)             # code + message + main_before/main_after
@dataclass(frozen=True, slots=True) class IntegrateRequest:
    submission_id, integrated_by, expected_main_sha=None
@dataclass(frozen=True, slots=True) class IntegrationOutcome:
    integrated, submission_id, repo_id, workstream_id, integration_sha,
    main_before, main_after, blockers, matched_paths, next_step, refusal_code,
    worktree_released, worktree_dirty, rolled_back, reconciled, gates
class SubmissionFactsSource / WorkstreamFactsSource / RepoFactsSource /
      RepoPolicySource / WorktreeReleaseSource                     # injected reads
class IntegrationService:
    def __init__(self, store, *, submissions, workstreams, repos, bindings, worktrees,
                 clock=time.time, emit=None) -> None
    def integrate(self, request: IntegrateRequest) -> IntegrationOutcome
    def get(self, submission_id) -> IntegrationRecord | None
```

Refusals are **returned** (`Integrated is False`, `refusal_code == INTEGRATION_BLOCKED`,
`blockers` non-empty); hard failures are **raised** (`IntegrationServiceError`). Both carry
`main_before` / `main_after`, so "main did not move" is assertable from the value itself rather than
from a log.

## 7. Executable evidence (run by the author, pasted from the commands)

E1 · the CAS is what makes the update atomic — a stale expected old value is refused, `main` keeps
its value (`/tmp/gitlab/repo`, real git):

```text
$ git update-ref refs/heads/main $NEW $OLD          # OLD is the current value
rc=0                                                # main == NEW
$ git update-ref refs/heads/main $NEW <wrong-old>
fatal: cannot lock ref 'refs/heads/main': is at ae42b2e but expected aeecbce
main still: ae42b2e vs OLD ae42b2e
```

E2 · `read-tree -u -m` makes the checkout follow the ref **and refuses** instead of overwriting local
work (`/tmp/exp3/repo`, real git):

```text
$ git read-tree -n -u -m $NEW     # untracked src/b.txt would be overwritten
error: Untracked working tree file 'src/b.txt' would be overwritten by merge.
rc=128
$ git read-tree -n -u -m $NEW     # local edit in src/a.txt, which the ff touches
error: Entry 'src/a.txt' not uptodate. Cannot merge.
rc=128
$ git read-tree -n -u -m $NEW     # clean checkout, unrelated untracked file
rc=0
```

E3 · rollback leaves both the ref and the working tree where they were (`/tmp/gitlab/repo`):

```text
$ git update-ref refs/heads/main $OLD $NEW ; git read-tree -u -m $OLD
rc=0 ; rc=0
$ git status --porcelain
?? dirty.txt        # only the pre-existing untracked file
main=ae42b2e        # == the pre-integration sha
```

E4 · gates: `bash scripts/check.sh all` — output pasted in §9 and in the PR body.

E5 · the acceptance contract itself: `uv run pytest tests/test_integration.py -q` (§9).

## 8. Reverse injections (09 §2.1)

Appended to `tests/test_reverse_checks.py` (append-only; every existing row is kept).

| # | Injected defect | Must turn red |
|---|---|---|
| V05 #1 | `integration_service.py`: the protected-path gate disabled (`if matched:` → `if False:`) — nothing else in the pipeline re-checks the final diff, so a protected path would be integrated | `tests/test_integration.py::test_protected_path_refuses_with_the_matched_paths` |
| V05 #2 | `integration_service.py`: the unwind removed (`_unwind()` becomes a no-op) — `main` would stay advanced after a post-write failure, i.e. a half-updated default branch | `tests/test_integration.py::test_store_failure_after_the_ref_update_rolls_main_back` |
| V05 #3 | `gitops/branch_advance.py`: the CAS expected-old value dropped (`update-ref <ref> <new>` instead of `… <new> <old>`) — a concurrent integration would silently overwrite the winner's commit | `tests/test_integration.py::test_concurrent_integration_loses_the_compare_and_swap` |

## 9. Files touched

- new `src/postel_studio/domain/integration.py`, `src/postel_studio/gitops/branch_advance.py`,
  `src/postel_studio/storage/integration_store.py`, `src/postel_studio/integration_service.py`
- new `tests/test_integration.py`; edit `tests/test_reverse_checks.py` (append-only: 3 V05 rows)
- edit `docs/design/07-api-contract.md` §1.3 (one new code `INTEGRATION_BLOCKED`) and
  `src/postel_studio/api/errors.py` (its `ERROR_TEXT` row — 09 §2.2 requires both in one PR)
- edit `scripts/gate-layers.py` (4 registrations)
- edit `docs/codemap/`: new `03-modules/integration.md`, rows in `03-modules/README.md`,
  `README.md` reading tree, `02-layers.md` (files + new edges), `04-capabilities.md` (the second git
  write surface), `05-change-impact.md` (three red lines), `06-pitfalls.md` (two entries),
  `01-overview.md` (the new code row)
- new this document
- **nothing** in `storage/db.py`, `web/`, `api/` handlers, `runtime/`, `remote/`,
  `submission_service.py`

## 10. Rulings on questions the assignment left open

| Q | Question | Decision |
|---|---|---|
| Q1 | Is `MAIN_MOVED` an error code or data? | **Data.** V04 froze it as a policy blocker (and asserts the set is disjoint from `ERROR_TEXT`); registering it now would either break that contract or make the same string mean two things. The refusal carries `INTEGRATION_BLOCKED` as the frame code and `MAIN_MOVED` in `blockers`. D04b/U05 read the actionable state from `blockers` + `next_step`. |
| Q2 | Should a submission whose `main` moved but whose branch was rebased still integrate? | **Yes.** Doc 11 §4.4 states the rule as "integrate only if `main` is an ancestor of it"; `base` only has to be *contained* by `main` (the review base is not stale in the "rewritten" sense). `base..head` staying the review's diff is V04's business. |
| Q3 | Does integration update the user's primary checkout? | **Yes, and only when it already has the default branch checked out**, via `read-tree -u -m` (refuses rather than overwrite). Leaving `HEAD` ahead of the index would make the user's `git status` show phantom deletions — measured in E2's setup. A checkout on another branch / a bare repo is left alone and reported. |
| Q4 | What if the worker's checkout is dirty? | Integrate, then V02 `release` keeps every byte (D10). Dirtiness is a fact on the row, not a blocker: uncommitted bytes never reach a submission (V04 refuses a dirty checkout at submit time). |
| Q5 | Should a failed integration move the submission back to the worker? | **No** — it stays `accepted`. The worker's action (rebase + new round) is expressed by `next_step`; silently changing the review state would fabricate a decision nobody made (doc 19 §3's machine has no `accepted → changes_requested` edge). |
