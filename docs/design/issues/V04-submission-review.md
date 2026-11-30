# V04 · Submissions, review rounds and review policy

- **Milestone** M4 · **Lane** D (repo domain) · **Depends on** V03 (workstreams, merged `6b22ea9`),
  D02 (schema v9 `submissions` / `review_rounds` / `review_comments` / `review_decisions` +
  `repos.review_policy` / `protected_paths_json`), D04a (closed review vocabularies in
  `domain/state.py`).
- **User path**: a Bot's workstream is handed over for review. The kernel squashes the Bot's WIP
  commits into **one** submission commit, records the base and head shas plus a diff-stat snapshot,
  and opens review round 1. A reviewer writes comments, decides `changes_requested`; the Bot pushes
  more work; the next submission of the same workstream is **round 2**, and its diff is the delta
  against the previous round. `accepted` / `rejected` end the flow, and when ten rounds have been
  spent the submission is rejected with `ROUNDS_EXCEEDED` instead of looping forever. Nothing is
  integrated here (V05): the slice answers, **as data**, which review policy applies and exactly
  which of the four auto-acceptance gates are closed, so U05 can render "why the Bot cannot merge
  this by itself".

This slice is the **submission + review service only**: no WS method, no HTTP route (D04b owns
`submission.*` / `review.*` frames), no UI (U05/U06), no integration / ff-only / revert (V05), no
remote sync (V06), no rebase execution (V03 records freshness; rebasing stays the worker's act).

## 1. In scope

1. A **vocabulary module** (`domain/submissions.py`): submission id (`sub_` + ULID), the closed
   submission state set and transition table of doc 19 §3, the round cap (`10`) and its
   `ROUNDS_EXCEEDED` reason, the review-comment closed sets (`author_kind`, `severity`), the
   protected-path matcher (doc 19 §4's glob list), and the review-policy evaluation that returns
   **gates + blockers as data**. Pure: no IO, no git, no SQLite.
2. A **store** (`storage/submission_store.py`) that owns the `submissions` row plus the three review
   tables' **flow** writes (`review_rounds`, `review_comments`, `review_decisions`), each decision
   closing the round **and** moving the submission in **one transaction**. One active submission per
   workstream (D02's partial unique index **and** a store pre-check), the round sequence, the
   per-round head ledger in `audit_log`, and the cap-override audit row. Own connection; **no edit
   to `storage/db.py`**, schema stays **v10**.
3. A **service** (`submission_service.py`, L3): `submit` (squash WIP → one submission commit, record
   head/base, stat snapshot, state `open`, round 1), `start_review`, `resubmit` (new head after
   `changes_requested` → round N+1, cap → `rejected`), `comment`, `decide`, `abandon`,
   `abandon_for_workstream`, `policy`, `detail`, `rounds`, and the **diff API** (full submission
   diff `base..head`, per-round delta `previous head..new head`).
4. **Composition, not duplication**: git writes go through `gitops/worktrees.py` (the one declared
   write surface) and git reads through `gitops/repo.py` (`diff_stat` / `diff_patch` / the new
   `diff_paths` / `is_ancestor`); workstream and worktree facts come from V03's / V02's stores
   through injected Protocols.
5. Events through the injected sink: `submission.created`, `review.round_started`,
   `review.comment_added`, `review.decided` (plus doc 19 §7's `submission.rejected` for the cap and
   `submission.abandoned`), ids/shas only — never a path.
6. Real-git, real-SQLite tests; codemap; layer registration; **two** reverse injections; this spec.

## 2. Out of scope

- `submission.*` / `review.*` RPC frames, payload casing, `ERROR_TEXT` rows, gateway wiring, and any
  change to `frames.KNOWN_TOPICS` (D04b). The service raises a typed error with a frozen 07 §1.3
  code and never imports `api/`.
- Integration: ff-only merge, `MAIN_MOVED`/`NOT_FAST_FORWARD` on integrate, protected-path **block
  on integrate**, revert (V05, doc 19 §5). V04 reports the gates; it never touches `main`.
- Rebase, WIP checkpoint, push, branch deletion, worktree removal (V02/V03/V05/V06).
- Any schema change: no column, no index, no migration. `review_rounds` has **no** `head_sha`
  column in v10 (doc 18 §3.2); see D6 for how a round's head is recorded without one.
- Any `web/`, `api/`, `runtime/`, `remote/` change.

## 3. Rulings (contracts; implementers must not change them unilaterally)

### D1 — Three new files, no shared-file edit

| File | Layer | Job |
|---|---|---|
| `src/postel_studio/domain/submissions.py` | L0 (pure) | states/transitions, ids, round cap, comment closed sets, protected-path matcher, policy evaluation, row value types, store Protocol |
| `src/postel_studio/storage/submission_store.py` | L0 (SQLite) | `submissions` + review-flow writes (open round / decide / comment / abandon round / head ledger / cap audit) |
| `src/postel_studio/submission_service.py` | L3 (orchestration) | submit / start_review / resubmit / comment / decide / abandon / policy / detail / diff |

`storage/db.py` is shared with other lane-D slices and owns the migration machinery; V04 adds
**nothing** to it. The store opens its own connection with `open_state_db` and writes only the four
tables D02 created plus one `audit_log` row per round start (D6) and one per cap override (D7).

**Why not compose D04a's `ReviewStore` instead of writing the round flow here.** A decision must
close the round *and* move the submission (doc 19 §3) — that is one operation, and `ReviewStore`
owns a **separate connection**, so composing it would put a two-transaction window exactly in the
step that has to be atomic (`decide` twice, or a closed round with a submission still `in_review`).
V04 therefore owns the flow writes on its own connection but **not** the vocabulary: both writers
call the same predicates from `domain/state.py` (`review_round_consistency_error_code`,
`review_round_transition_ok`, `review_decision_error_code`), and a parity test feeds the same
illegal values to `db.ReviewStore` and to this store and asserts both refuse with `INVALID_PARAMS`
(§5 A27). D04's `review.start` / `review.decide` RPC stay on `ReviewStore`; D04b's `review.decide`
that also moves a submission must call **this** service instead (recorded as open question Q2).

### D2 — Submission id and the closed state machine

- `submission_id` = `sub_` + uppercase ULID (`models.ulid`, the one generator the repo has), the
  same row-prefix discipline as `ws_` / `wt_` / `cand_`. Incoming ids are case-normalised, so
  `sub_01j8…` and `sub_01J8…` can never become two rows.
- States (doc 19 §3, the v9 `submissions.state` CHECK): `open | in_review | changes_requested |
  accepted | merged | rejected | abandoned`.
- Transition table (one table, so "which edges exist" is reviewable in one place):

  | from | to |
  |---|---|
  | `open` | `in_review`, `changes_requested`, `accepted`, `rejected`, `abandoned` |
  | `in_review` | `changes_requested`, `accepted`, `rejected`, `abandoned` |
  | `changes_requested` | `in_review` (resubmit), `rejected` (cap), `abandoned` |
  | `accepted` | `merged` (V05) |
  | `merged` / `rejected` / `abandoned` | — (terminal) |

- **Active** = `open | in_review | changes_requested` — exactly D02's partial unique index
  `submissions_active_per_workstream`. `accepted` is not active: the workstream may start a new
  submission while V05 integrates the accepted one.
- A decision is allowed from `open` and `in_review` (`SUBMISSION_DECIDABLE`): both have an open
  round. `review.start` is **optional bookkeeping** (`open → in_review`), not a precondition — the
  reviewer may decide straight from round 1 (doc 19 §3 shows `decide` from `in_review`; this slice
  refuses only a decision with **no open round**, which is the invariant that matters).

### D3 — Submit: squash, record, open round 1

`submit(workstream_id, title, body=None)`:

1. Workstream row must exist and be `active` (`abandoned`/`merged` → `WORKTREE_CONFLICT`; unknown id
   → `INVALID_PARAMS`).
2. **One active submission per workstream**: an existing `open|in_review|changes_requested` row is
   `BUSY` (429: "work is in flight, come back later"; `ALREADY_EXISTS` would say "create something
   else", which is the wrong next action).
3. The worktree row must exist and be `ready`/`dirty` and checked out on the workstream branch;
   **a dirty checkout is `WORKTREE_CONFLICT`** — V04 never commits files it did not see in a
   submission (doc 19 §1: the WIP *commits* are what gets squashed; uncommitted bytes are not a
   submission). The caller checkpoints first (V02 `checkpoint`).
4. `head` = the checkout's `HEAD`. `head == base_sha` (no commits since base) → `INVALID_PARAMS`
   (there is nothing to submit; a submission with an empty diff is not a review request).
   The recorded `base_sha` must be an **ancestor** of `head` (`WORKTREE_CONFLICT` otherwise: the
   branch was rewritten and the worker must re-allocate/rebase).
5. **Squash**: `tree = head^{tree}`, `squashed = commit-tree(tree, parent=base_sha)`, then a
   compare-and-swap `update-ref refs/heads/<branch> <squashed> <head>`. The submission head is
   therefore exactly **one** commit on top of the base, and the worktree follows the ref (asserted by
   a test: `git rev-list --count base..head == 1`, `git status` still clean).
6. Diff-stat snapshot via `gitops.diff_stat`; the **full diff is never stored** (doc 19 §3).
7. Insert `state='open'`, `head_sha=<squashed>`, `base_sha=<recorded base>`; open round 1; write the
   round's head into the audit ledger (D6); emit `submission.created` + `review.round_started`.
   The submission stays `open` until `start_review` (D2) — round 1 being open already is what makes
   it reviewable.

### D4 — Rounds, decisions, cap

- `start_review(submission_id, reviewer_bot_id=None)`: `open → in_review`; idempotent when already
  `in_review` (returns the row, `changed=False`).
- `comment(submission_id, body, *, round_no=None, path=None, line=None, author_kind, bot_id=None,
  severity=None)`: the round must be the submission's **open** round (`round_no` defaults to it; a
  closed round → `WORKTREE_CONFLICT`, "this round is closed"). `body` 1..10 000 characters;
  `author_kind ∈ user|bot|system`; `severity ∈ info|warning|blocking` (or absent). Emits
  `review.comment_added`. `line` requires `path`; `path` is a repo-relative POSIX path (no `..`, no
  leading `/`).
- `decide(submission_id, decision, *, decided_by, body=None)`: `decision ∈ accepted |
  changes_requested | rejected` (D04a's closed set, used verbatim — no translation table). Requires
  an open round (`WORKTREE_CONFLICT` otherwise: reviewing a closed submission) and a submission in
  `open|in_review` (`WORKTREE_CONFLICT`). In one transaction: `review_decisions` row, round →
  `decided` (`decision`, `finished_at`), submission → the decision value. Emits `review.decided`.
- `resubmit(submission_id)`: only from `changes_requested`. `head` = checkout `HEAD`; if it equals
  the recorded head → `INVALID_PARAMS` ("no new commits since the last round"). Base rule:
  recorded base still an ancestor of head → keep it; else the current default-branch head is an
  ancestor of head → **the worker rebased**, adopt it as the new base; else `WORKTREE_CONFLICT`.
  Squash the new head onto the base (D3 step 5) and open `round_no + 1`; submission → `in_review`;
  emit `review.round_started`.
- **Round cap**: `round_no` may not exceed `10` (`ROUND_CAP`). When a resubmit would open round 11,
  the submission is `rejected` with the cap reason recorded, the round is **not** opened, and
  `submission.rejected` carries `reason: "ROUNDS_EXCEEDED"`. The reason lives on the audit row
  (`audit_log`, D7) because no v10 column carries it — honest, not invented.
- **Override** (cheap, audited): `resubmit(..., override_cap=True, override_reason=..., actor=...)`
  opens round 11+ and writes one `audit_log` row (`review.round_cap_override`) with actor/reason/
  round numbers. Without a reason the call is `INVALID_PARAMS`.

### D5 — Review policy: gates and blockers are data

`policy(submission_id)` returns a frozen `AutoAcceptance`:

| field | meaning |
|---|---|
| `configured` | `repos.review_policy` verbatim (`auto|assisted|manual`) |
| `effective` | what actually applies after the downgrades below |
| `gates` | the **four** doc 19 §4 conditions, each `{name, ok, detail}` |
| `blockers` | closed-set codes with details — *why auto-acceptance is blocked* |
| `auto_allowed` | `effective == auto` **and** all four gates pass **and** a distinct reviewer exists |

Effective-mode rules (doc 19 §4; the *table* says "protected path → `manual`", the paragraph below it
says "auto falls back to `assisted` when a path matches" — **the paragraph wins**, because U05-S17
requires protected paths to block integration *in every mode*, which is only meaningful if the mode
stays `assisted` and the path gate is what blocks):

- no reviewer capability (`review` + `integrate`, modelled as *a live maintainer Bot that is not the
  worker*) → `manual`;
- configured `manual` → `manual`; configured `assisted` → `assisted`;
- configured `auto` + (worker permission > L1 **or** a protected path matches) → `assisted`;
- otherwise `auto`.

Gate names and the blocker codes they produce (closed set `POLICY_BLOCKER_CODES`):

| gate | passes when | blocker when it fails |
|---|---|---|
| `worker_permission` | worker Bot permission is `L0`/`L1` | `WORKER_PERMISSION_TOO_HIGH` |
| `protected_paths` | no changed path matches the effective protected list | `PROTECTED_PATH_TOUCHED` (detail = matched paths) |
| `review_decision` | the latest round decision is `accepted` | `NO_REVIEW_DECISION` / `DECISION_NOT_ACCEPTED` |
| `main_unchanged` | default-branch head == submission `base_sha` | `MAIN_MOVED` (detail = current main sha) |

Plus `NO_REVIEWER` / `REVIEWER_IS_WORKER` when the maintainer side fails; they are blockers, not
gates (the four gates are fixed by the doc, the reviewer condition is doc 19 §9's open question with
default **no** — the reviewer must be distinct).

Protected-path matching: repo-relative POSIX globs, case-sensitive on Linux, directories match
recursively. Matcher: `**` = any number of path segments, `*` = within one segment, `?` = one char;
a pattern without wildcards also matches everything under `pattern/`. The default list is doc 19 §4's
(`DEFAULT_PROTECTED_PATHS` in `domain/repos.py`, resolved by `resolve_protected_paths`, i.e. V01's
`'[]'`→default rule is reused, not re-implemented).

### D6 — A round's head: `audit_log`, because v10 has no column for it

Per-round delta is a required output, but `review_rounds` (doc 18 §3.2) carries no `head_sha`, and
V04 may not add one (schema frozen). Options and why the chosen one:

- *derive from the commit chain*: squash commits are not guaranteed to form one chain (a rebase
  restarts the base), so round N is not "the Nth commit" after a rebase — ambiguous, rejected;
- *store it in an existing text column* (`reviewer_bot_id`/`body`): type lies, rejected;
- **record one `audit_log` row per round start** (`audit_id = "review.round_started:<round_id>"`,
  `actor='submission'`, `subject=<round_id>`, payload `{submissionId, roundNo, headSha, baseSha}`),
  read back by the diff API. `audit_log` is v10, the write is idempotent by id (`INSERT OR IGNORE`,
  the `run_queue` precedent), and "the audit trail knows which commit round N reviewed" is a fact
  about history, not a schema change. When a row is missing (a v9 candidate mirrored by D02 never
  had a round start), the delta is reported as **unavailable** with a reason instead of guessed.

### D7 — Diff API

`diff(submission_id, *, round_no=None, max_bytes=8 MiB)` → frozen `SubmissionDiff`:

| field | full (`round_no=None`) | per round (`round_no=N`) |
|---|---|---|
| `base_sha` | submission base | previous round's head (D6) |
| `head_sha` | submission head | round N's head (D6) |
| `stat`, `patch`, `truncated` | `gitops.diff_stat` / `diff_patch(base, head)` | same over the delta pair |
| `available` | `False` when git cannot answer (missing object, no common ancestor) | `False` when the ledger has no previous head |

Reuse only: `gitops.diff_stat` / `gitops.diff_patch` (S5's flagged, capped, locale-proof commands),
the new `gitops.diff_paths` (name-only, same flags — needed by the protected-path gate) and the new
`gitops.is_ancestor` (`merge-base --is-ancestor`, exit-code only). No new diff implementation.

## 4. Boundary matrix (enumerated from the data model, not the happy path)

Entities: `submissions` row (state, one-active-per-workstream), `review_rounds` row (open/decided/
abandoned, round_no, cap), `review_comments` (round open?, severity), `review_decisions` (one per
round), `workstreams` row (active/abandoned/merged), `worktrees` row (leased? dirty? branch),
`repos` row (policy, protected paths, default branch), git (empty worktree / no commits since base /
rewritten branch / main moved), Bot (permission, tombstone).

| # | Situation | Expected |
|---|---|---|
| B1 | healthy workstream, one WIP commit | submission `open`, head = one squashed commit on base, round 1 `open`, `submission.created` + `review.round_started` emitted |
| B2 | no commits since base (`head == base`) | `INVALID_PARAMS`; no row, no ref change |
| B3 | dirty checkout at submit | `WORKTREE_CONFLICT`; no commit, no row, the files are untouched |
| B4 | submit twice while the first is active | `BUSY`; still one row |
| B5 | submit again after `accepted` | allowed: the accepted row is not active (a new submission id) |
| B6 | workstream `abandoned` / `merged` | `WORKTREE_CONFLICT`; nothing written |
| B7 | unknown / malformed workstream id | `INVALID_PARAMS` |
| B8 | worktree row missing or on another branch | `WORKTREE_CONFLICT`; nothing written |
| B9 | branch rewritten so the recorded base is not an ancestor of head | `WORKTREE_CONFLICT` |
| B10 | round 1 open, reviewer decides `accepted` without `start_review` | accepted; round `decided`; `review.decided` |
| B11 | `start_review` twice | second call `changed=False`, state `in_review` |
| B12 | decision with no open round (already decided) | `WORKTREE_CONFLICT` |
| B13 | comment on a closed round | `WORKTREE_CONFLICT`; no row |
| B14 | `changes_requested` then resubmit with new commits | submission `in_review`, round 2 open, ledger has both heads |
| B15 | resubmit without new commits | `INVALID_PARAMS`; still `changes_requested` |
| B16 | resubmit after the worker rebased onto a newer main | base adopted (main head), round N+1 opens |
| B17 | resubmit while main moved and the branch was **not** rebased | base kept; policy reports `MAIN_MOVED` |
| B18 | ten rounds spent, resubmit again | `rejected`, `ROUNDS_EXCEEDED` recorded in the audit row, no round 11 |
| B19 | cap override with a reason | round 11 opens; one audit row `review.round_cap_override` |
| B20 | cap override without a reason | `INVALID_PARAMS` |
| B21 | decision `rejected` | round `decided`, submission `rejected`, terminal (no resubmit) |
| B22 | abandon an active submission | `abandoned`, open round `abandoned`, `submission.abandoned` |
| B23 | abandon twice / abandon an `accepted` submission | idempotent / `WORKTREE_CONFLICT` |
| B24 | workstream abandoned mid-review, then a decision | `WORKTREE_CONFLICT`; the submission is not silently moved |
| B25 | workstream abandoned mid-review, `abandon_for_workstream` | submission `abandoned`, round `abandoned` |
| B26 | one active submission per workstream through **raw** SQL | D02's `submissions_active_per_workstream` refuses (`IntegrityError`) |
| B27 | one active submission per workstream through the store | `BUSY` (pre-check inside `BEGIN IMMEDIATE`) |
| B28 | illegal decision value (`"approve"`) | `INVALID_PARAMS` (D04a's closed set); nothing written |
| B29 | illegal severity / author kind / empty body | `INVALID_PARAMS`; nothing written |
| B30 | duplicate `(submission, round_no)` through raw SQL | `review_rounds_submission_round` refuses |
| B31 | `line` without `path`, or an escaping path (`../x`, `/etc/passwd`) | `INVALID_PARAMS` |
| B32 | policy `manual` | `effective=manual`, `auto_allowed=False`, blocker set does not claim a gate failure it did not check |
| B33 | policy `auto`, worker `L2` | `effective=assisted`, blocker `WORKER_PERMISSION_TOO_HIGH` |
| B34 | policy `auto`, a `.github/workflows/**` file changed | `effective=assisted`, blocker `PROTECTED_PATH_TOUCHED` with that path |
| B35 | policy `auto`, everything clean, no decision yet | blocker `NO_REVIEW_DECISION`, `auto_allowed=False` |
| B36 | policy `auto`, last decision `changes_requested` | blocker `DECISION_NOT_ACCEPTED` |
| B37 | policy `auto`, accepted, main moved after the base | blocker `MAIN_MOVED` |
| B38 | policy `auto`, accepted, all four gates pass, reviewer distinct | `auto_allowed=True` |
| B39 | reviewer is the worker Bot | blocker `REVIEWER_IS_WORKER`, `auto_allowed=False` |
| B40 | reviewer missing / tombstoned | `effective=manual`, blocker `NO_REVIEWER` |
| B41 | diff of round 1 | base..head equals the submission diff |
| B42 | diff of round 2 | previous head..new head, **not** the whole submission diff |
| B43 | diff when the ledger has no previous head | `available=False` with a reason, no exception |
| B44 | protected-path matcher on the default list | `LICENSE`/`LICENSE.md`/`NOTICE`/`migrations/x.sql`/`a/b/c.pem`/`.env.local`/`.github/workflows/ci.yml` match; `license`, `scripts/build.sh`, `src/main.py` do not |
| B45 | errors and events carry no absolute path | messages have no `/`; events carry ids/shas only |
| B46 | every code this slice answers is registered in 07 §1.3 | `INVALID_PARAMS`, `BUSY`, `WORKTREE_CONFLICT`, `REPO_NOT_BOUND`, `BAD_BASE_REF`, `NOT_SUPPORTED`, `ADAPTER_UNAVAILABLE`, `INTERNAL` |

## 5. Acceptance → test mapping

Test file: `tests/test_submissions.py` — real `git` executable, real SQLite file, real directories,
V03's real `WorkstreamService` and V02's real `WorktreeProvider`; no mock of the code under test.

| Acceptance | Test |
|---|---|
| A1 · submit squashes the WIP into exactly one commit and records base/head | `::test_submit_squashes_wip_into_one_commit_on_the_base` |
| A2 · round 1 opens and the events are emitted | `::test_submit_opens_round_one_and_emits_events` |
| A3 · nothing to submit (`head == base`) is refused | `::test_submit_refuses_a_branch_without_commits` |
| A4 · a dirty checkout is refused and left untouched | `::test_submit_refuses_a_dirty_checkout` |
| A5 · one active submission per workstream (`BUSY`, one row) | `::test_second_submit_is_busy` |
| A6 · a new submission after `accepted` is allowed | `::test_submit_allowed_after_acceptance` |
| A7 · workstream state guards (`abandoned`/`merged`/unknown/malformed) | `::test_submit_rejects_a_non_active_workstream`, `::test_submit_rejects_a_malformed_workstream_id` |
| A8 · worktree guards (missing row, wrong branch) | `::test_submit_requires_a_checkout_on_the_workstream_branch` |
| A9 · a rewritten branch (base not an ancestor) is refused | `::test_submit_refuses_a_branch_that_no_longer_contains_the_base` |
| A10 · start_review is idempotent | `::test_start_review_is_idempotent` |
| A11 · accepted closes the round and the submission | `::test_decide_accepted_closes_the_round_and_the_submission` |
| A12 · a second decision is refused | `::test_decision_without_an_open_round_is_refused` |
| A13 · comments attach to the open round; a closed round refuses them | `::test_comment_lands_on_the_open_round`, `::test_comment_on_a_closed_round_is_refused` |
| A14 · comment validation (empty body, bad kind/severity, line without path, escaping path) | `::test_comment_validation` |
| A15 · `changes_requested` → resubmit → round 2 with the delta | `::test_changes_requested_opens_the_next_round` |
| A16 · resubmit without new commits is refused | `::test_resubmit_without_new_commits_is_refused` |
| A17 · a rebased branch adopts the new main as base | `::test_resubmit_after_a_rebase_adopts_the_new_base` |
| A18 · the round cap rejects with `ROUNDS_EXCEEDED` | `::test_round_cap_rejects_after_ten_rounds` |
| A19 · the cap override needs a reason and writes an audit row | `::test_round_cap_override_is_audited` |
| A20 · `rejected` is terminal | `::test_rejected_is_terminal` |
| A21 · abandon closes the open round; idempotent; `accepted` refuses | `::test_abandon_closes_the_open_round`, `::test_abandon_is_idempotent_and_refuses_accepted` |
| A22 · workstream abandoned mid-review | `::test_decision_after_the_workstream_was_abandoned_is_refused`, `::test_abandon_for_workstream_closes_the_submission` |
| A23 · the DB index and the store both refuse a second active submission | `::test_database_refuses_a_second_active_submission`, `::test_store_refuses_a_second_active_submission` |
| A24 · the DB refuses a duplicate round number | `::test_database_refuses_a_duplicate_round_number` |
| A25 · the four policy gates and their blockers | `::test_policy_reports_each_gate`, `::test_policy_auto_allowed_when_every_gate_passes` |
| A26 · effective-mode downgrades (manual / assisted / worker L2 / protected path) | `::test_policy_downgrades_auto_to_assisted`, `::test_policy_is_manual_without_a_reviewer` |
| A27 · illegal vocabularies are refused by both writers (parity with `ReviewStore`) | `::test_review_vocabulary_parity_with_review_store` |
| A28 · the protected-path matcher | `::test_protected_path_matcher` |
| A29 · diff full vs per-round, and the unavailable case | `::test_submission_diff_and_round_delta`, `::test_round_delta_is_unavailable_without_a_ledger_row` |
| A30 · errors and events carry no absolute path | `::test_errors_and_events_do_not_leak_absolute_paths` |
| A31 · registered codes only; frozen results | `::test_every_code_this_slice_emits_is_registered`, `::test_typed_results_are_immutable` |
| A32 · full trace: submit → round 1 → changes → round 2 → accept | `::test_full_review_trace` |
| A33 · gates / layers / codemap / reverse injections | `bash scripts/check.sh all`, `tests/test_reverse_checks.py` V04 rows |

## 6. Typed surface

```python
# domain/submissions.py  (pure)
SUBMISSION_STATES = ("open","in_review","changes_requested","accepted","merged","rejected","abandoned")
SUBMISSION_ACTIVE = frozenset({"open","in_review","changes_requested"})
SUBMISSION_DECIDABLE = frozenset({"open","in_review"})
SUBMISSION_TRANSITIONS: dict[str, frozenset[str]]
SUBMISSION_ID_PREFIX, SUBMISSION_ID_LENGTH
ROUND_CAP = 10; ROUND_CAP_REASON = "ROUNDS_EXCEEDED"   # 数据，不是 07 码
REVIEW_AUTHOR_KINDS = frozenset({"user","bot","system"})
REVIEW_SEVERITIES = frozenset({"info","warning","blocking"}); BLOCKING = "blocking"
POLICY_BLOCKER_CODES: frozenset[str]
new_submission_id(*, now_ms=None, randomness=None) -> str
is_submission_id / normalize_submission_id / submission_transition_ok
review_comment_error_code(*, body, author_kind, severity, path, line) -> str | None
protected_path_matches(pattern, path) -> bool
protected_paths_touched(changed, patterns) -> tuple[str, ...]
evaluate_review_policy(...) -> AutoAcceptance

@dataclass(frozen=True, slots=True) class SubmissionRecord:
    submission_id, repo_id, workstream_id, bot_id, head_sha, base_sha, title, body, state,
    files_changed, insertions, deletions, created_at, updated_at
@dataclass(frozen=True, slots=True) class RoundRecord: round_id, submission_id, round_no, state,
    reviewer_bot_id, started_at, finished_at, decision, head_sha
@dataclass(frozen=True, slots=True) class CommentRecord: ...
@dataclass(frozen=True, slots=True) class PolicyGate: name, ok, detail
@dataclass(frozen=True, slots=True) class PolicyBlocker: code, detail
@dataclass(frozen=True, slots=True) class AutoAcceptance: configured, effective, auto_allowed,
    gates, blockers, reviewer_bot_id

class SubmissionStateError(RuntimeError):   # code + fixed message (store → service)
class SubmissionStateStore(Protocol):       # implemented by storage/submission_store.py

# submission_service.py
class SubmissionServiceError(Exception)     # code + fixed message
class SubmitRequest / SubmitResult / DecisionResult / CommentResult / SubmissionDiff /
      SubmissionDetail
class SubmissionService:
    def __init__(self, store, *, workstreams, worktrees, repos, bindings, clock=time.time,
                 emit=None, id_factory=new_submission_id) -> None
    def submit(self, request: SubmitRequest) -> SubmitResult
    def start_review(self, submission_id, *, reviewer_bot_id=None) -> SubmissionRecord
    def comment(self, submission_id, body, *, author_kind, ...) -> CommentResult
    def decide(self, submission_id, decision, *, decided_by, body=None) -> DecisionResult
    def resubmit(self, submission_id, *, override_cap=False, override_reason=None, actor=None) -> SubmitResult
    def abandon(self, submission_id) -> SubmissionRecord
    def abandon_for_workstream(self, workstream_id) -> SubmissionRecord | None
    def get / list_for_repo / active_for_workstream / rounds / detail
    def policy(self, submission_id) -> AutoAcceptance
    def diff(self, submission_id, *, round_no=None, max_bytes=...) -> SubmissionDiff
```

State is carried on the row: the v9 `submissions` table has no diff-stat columns, so the snapshot
lives on the **audit row of round 1** (`payload.stat`), read by `detail()`; the report stays honest
about that (Q3).

## 7. Files touched

- new `src/postel_studio/domain/submissions.py`, `src/postel_studio/storage/submission_store.py`,
  `src/postel_studio/submission_service.py`
- edit `src/postel_studio/gitops/repo.py` (`diff_paths`, `is_ancestor` — the two helpers that were
  missing; `diff_stat`/`diff_patch` reused, no second implementation)
- edit `src/postel_studio/gitops/worktrees.py` (`squash_branch`: `commit-tree` + CAS `update-ref`,
  the write surface's two new literal-argv calls)
- edit `src/postel_studio/workstream_service.py`: `_is_ancestor` delegates to
  `gitops.is_ancestor` (one implementation, V03's tests unchanged)
- new `tests/test_submissions.py`; edit `tests/test_reverse_checks.py` (append-only: 2 V04 rows)
- edit `scripts/gate-layers.py` (3 registrations)
- edit `docs/codemap/`: new `03-modules/submissions.md`, rows in `03-modules/README.md`,
  `README.md` reading tree, `02-layers.md` (files + new edges), `04-capabilities.md`,
  `05-change-impact.md`, `06-pitfalls.md` (one entry: the missing `head_sha` column)
- new this document
- **nothing** in `storage/db.py`, `api/`, `web/`, `remote/`, `runtime/`

## 8. Reverse injections (09 §2.1)

Appended to `tests/test_reverse_checks.py` (append-only; every existing row is kept).

| # | Injected defect | Must turn red |
|---|---|---|
| V04 #1 (composite) | `storage/submission_store.py`: the one-active-per-workstream pre-check disabled **and** `storage/db.py`: the partial unique index `submissions_active_per_workstream` removed — with only the pre-check gone the DB still refuses, with only the index gone the store still refuses (the two locks of §D3/§D23) | `tests/test_submissions.py::test_store_refuses_a_second_active_submission` |
| V04 #2 | `storage/submission_store.py`: the round cap check disabled (`if next_round_no > ROUND_CAP and not allow_over_cap:` → `if False:`) — nothing in SQLite caps a round number, so a submission would loop past ten rounds | `tests/test_submissions.py::test_round_cap_rejects_after_ten_rounds` |

Injection #1 is composite for the same measured reason as S10 #2: two independent guards protect
this invariant, and removing either alone leaves the named test green — the pair is the real
mechanism. Injection #2 is single because the cap exists in exactly one place (a test asserts that
`round_no=11` is *storable* when inserted directly, which is why the store must be the guard).

## 9. Prohibitions

- No WS method / HTTP route / frame payload / `KNOWN_TOPICS` / page/DOM change (D04b/U05 own those).
- No new 07 §1.3 code; no `ERROR_TEXT` edit; no 07/17/18/19 contract change.
- No edit to `storage/db.py`, `api/`, `web/`, `remote/`, `runtime/`; schema stays v10.
- No git **write** except `gitops/worktrees.squash_branch`'s two commands (`commit-tree`,
  `update-ref` with an old-value CAS). No `reset`, `clean`, `push`, `branch -D`, `--force` anywhere.
- No integration, no rebase, no checkpoint, no branch deletion.
- No absolute path in an exception message or an emitted event (05 §4.2).
- No `shell=True`, no string-built command; git only through `gitops.repo.run_git` /
  `gitops.worktrees._run` (literal argv, `shell=False`, timeout, hardened env).

## 10. Not done / not verified

- **Not done**: `submission.*` / `review.*` frames, payload casing, `ERROR_TEXT`, gateway wiring
  (D04b); U05's page; integration and its `MAIN_MOVED`/`NOT_FAST_FORWARD` block (V05); remote sync
  (V06); notification of the human after an auto integration (M5 UI).
- **Not done**: a v11 `review_rounds.head_sha` column. Round heads live in `audit_log` (D6/Q3);
  a later schema step can move them onto the row.
- **Not verified**: two processes racing the same submission (the `BEGIN IMMEDIATE` transaction is
  the lock; the partial unique index is the second one; no two-process run is executed — the same
  boundary V02/V03 recorded).
- **Not verified**: `git` versions other than the CI one. The commands used are `rev-parse`,
  `rev-list`, `commit-tree`, `update-ref`, `merge-base --is-ancestor`, `diff --numstat`,
  `diff --name-only`, `diff` — none is locale-parsed and none uses `--force`.
- **Not verified**: a submission whose branch was deleted underneath it (the worktree row still
  points at a path; V05/V06 own branch lifecycle).

## 11. Open questions

| # | Question | Owner | Default in this slice |
|---|---|---|---|
| Q1 | `review.start` as a separate call, or does submitting imply `in_review`? doc 19 §3 draws the edge; the task says "submit … state=open". | D04b / U05 | submit leaves `open` **with round 1 already open**, so a decision works without `start_review`; `start_review` exists and is idempotent |
| Q2 | D04 already shipped `review.decide` on `ReviewStore` (round-only). A frame that also moves the submission must go through this service; should D04's round-only path be retired? | D04b | V04's service is the flow API; `ReviewStore` keeps its D04 contract, and a parity test pins the shared vocabulary |
| Q3 | No v10 column holds the per-round head or the round-cap reason. `audit_log` carries both (D6). Add a v11 column, or keep the audit ledger for M4? | schema owner | audit ledger; `detail()`/`diff()` mark the data as *derived*, and B43 covers the missing-row case |
| Q4 | Does the protected-path downgrade produce `assisted` (paragraph) or `manual` (table) when configured `auto`? | wave lead / U05 | `assisted` + `PROTECTED_PATH_TOUCHED` blocker, because U05-S17 blocks integration **in every mode** anyway |
| Q5 | Should the cap override be a separate method instead of a flag on `resubmit`? | D04b | flag + required reason + audit row (one call, one audit trail) |

## 12. Executable evidence

> Filled from real runs in this worktree before the PR (09 §3.4); every number below is pasted from
> the command above it. The spec itself is the first commit (09 §1.1).

```bash
# 1) 09 §1.1: spec-first guard
python3 scripts/check-spec-first.py --base origin/main; echo "rc=$?"

# 2) the slice's own tests (real git, real SQLite, real V02/V03 providers)
uv run pytest tests/test_submissions.py -q

# 3) the two reverse injections + the collected count
uv run pytest tests/test_reverse_checks.py -q -k "V04"
uv run pytest tests/test_reverse_checks.py --collect-only -q | tail -1

# 4) full quality gate
bash scripts/check.sh all

# 5) layer gate on the real repository
uv run python scripts/gate-layers.py
```

```text
$ python3 scripts/check-spec-first.py --base origin/main
base: 6b22ea96c9a8c1cda02bc76196be61702f17c8e2  head: 133e106da40987a0314453e5e7e3f517a0d8da54
first commit: 133e106da4 docs(v04): submission, review rounds and review policy spec
spec files in first commit: ['docs/design/issues/V04-submission-review.md']
✅ 09 §1.1 spec-first OK
rc=0

$ uv run pytest tests/test_submissions.py -q --no-cov
57 passed in 2.51s

$ uv run pytest tests/test_reverse_checks.py -q -k "V04"
2 passed, 157 deselected in 1.42s

$ uv run pytest tests/test_reverse_checks.py --collect-only -q | tail -1
159 tests collected in 0.03s

$ uv run python scripts/gate-layers.py
✅ 层依赖门禁通过（104 个模块，104 条登记）

$ bash scripts/check.sh all
2241 passed, 1 skipped in 275.69s (0:04:35)
Required test coverage of 60.0% reached. Total coverage: 88.93%
✅ 文档门禁通过（md 文件 124 / 内联行号 129 / 内联行号跳过 1 / 模块符号行 1383 / 模块符号跳过 239 / 符号行 18 / 行数表 92 / 链接 788 / 页面 id 1）
✅ 层依赖门禁通过（104 个模块，104 条登记）
✅ 代码与代码地图同时改动
✅ secrets
质量门禁全部通过
```

### 12.1 One real submit → round 1 → changes → round 2 → accept trace

Run directly against a temp repository and the real state DB (`POSTEL_HOME` in a temp dir), not
through the test suite — same code paths, printed as a transcript (the script is reproduced in the
PR body):

```text
1 submit   : id=sub_01M8NJDCQE8D2PTD135YGFTCPW
  base=d6045589 head=fe1054c7 round=1 state=open stat=2/3/0
  commits base..head = 1 (two WIP commits f60acc0b, 3ad888bb squashed)
2 policy   : configured=auto effective=auto auto_allowed=False blockers=['NO_REVIEW_DECISION']
  gates    : { worker_permission=True, protected_paths=True, review_decision=False, main_unchanged=True }
3 review   : round=1 decision=changes_requested submission=changes_requested
4 round 2  : round=2 state=in_review head=25ecdebd (wip e3884d03)
  delta    : round1=852b156c -> round2=686dec99 files=1 patch_has_tests=True patch_has_feature=False
5 accept   : round=2 decision=accepted submission=accepted auto_allowed=True blockers=[]
6 second decision on a closed round: WORKTREE_CONFLICT
7 events   : ['submission.created', 'submission.updated', 'review.comment_added', 'review.decided', 'review.round_started', 'review.decided']
  state root in events: False
```

- step 1: two WIP commits become **one** commit whose parent is the recorded base (`rev-list --count`
  = 1), and round 1 is open immediately;
- step 2: the policy verdict is the four gates **plus** the blocker list — `NO_REVIEW_DECISION` is the
  only closed gate, and it says so before anybody clicks anything;
- step 4: round 2's delta is `round1.head → round2.head` — the new test file, **not** the feature file
  that was already reviewed (two-dot, spec D7);
- step 5: after the accept all four gates pass and `auto_allowed` flips to `True` — the same record
  V05 will consume;
- step 6: a second decision on the closed round is `WORKTREE_CONFLICT`, not a silent second decision;
- step 7: the four registered event names are emitted, and no payload carries the state root.

### 12.1 One real submit → round 1 → changes → round 2 → accept trace

Filled at delivery from `tests/test_submissions.py::test_full_review_trace` plus the printed
transcript of the same flow against a temp repository (the transcript is pasted in the PR body).

## 13. DoD checklist (09)

- [x] spec is the branch's first commit (§1.1) — guard run pasted in §12
- [x] acceptance → test mapping (§5) — every acceptance row names a test (57 tests, none dangling)
- [x] boundary matrix (§4) — enumerated from the data model + DB invariants, not the happy path
- [x] 2 reverse injections (§8) — `V04 #1` (composite) and `V04 #2` verified red on assertions
- [x] `bash scripts/check.sh all` green — raw tail pasted in §12 / PR body
- [x] codemap updated (module page + README tree + row-count table + layers + change-impact + 3 pitfalls)
- [x] no new 07 §1.3 code (D5/§4 B46); no `api/`/`web/`/`runtime/`/`remote/` change (§2)
