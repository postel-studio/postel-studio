# 19 · Repo domain: worktrees, workstreams, submissions, review (P05)

**Status:** design freeze draft, 2026-11-30. Review policy decision: **default `auto`**, with the
protected-path list below; dirty-worktree policy follows D10 (WIP checkpoint, explicit reset).
Slices V01–V06 in [15](15-build-plan-70.md).

## 1. Worktree lifecycle

> **Amended by V09 (issue #127).** Until v13 a Bot's workspace was a real git worktree **one per
> `(repo, bot)`**, and the checkout *was* the workspace. V09 splits the two: a Bot may own **N
> checkouts** (across repos, each a `worktrees` row addressed by `worktreeId`) and **moves its
> workspace** — the pointer in `workspaces` — to whichever one it is working in. `worktrees_repo_bot`
> is gone, replaced by `UNIQUE(repo_id, branch) WHERE branch IS NOT NULL` and `UNIQUE(path)` (the
> two facts git actually enforces); the on-disk leaf gained `<bot-token>-wt-<n>` next to the
> primary `<bot-token>` and the fix `<bot-token>-fix-<n>`. A move needs a per-`(bot, repo)` grant
> (`bot_repo_grants`, `min(ladder, grant)`), checkpoints a dirty source best-effort, and is recorded
> in `workspace_moves`. The bullets below still describe the checkout lifecycle, with the V09
> differences marked; the authority is
> [V09-workspace-plan](issues/V09-workspace-plan.md) and its §11 implementation record.

**Pre-v13 rule (kept for history):** a Bot's workspace was a real git worktree, one per `(repo,
bot)`.

A Bot's workspace is a real git worktree (one checkout per live workstream; **V09** lifts the
one-per-`(repo, bot)` restriction):

```
absent ──acquire──▶ ready(clean|dirty) ──lease──▶ leased ──release──▶ ready
   ▲                    │                         │
   └────remove──────────┴─────reset (explicit)─────┘
```

- `acquire`: create the worktree from the repo's default branch at the recorded base sha; path
  `<state root>/worktrees/<repo-id>/<bot-slug>/`; branch `bot/<bot-slug>/<workstream-ulid>`.
  **V07:** the workstream is the branch's owner and is allocated on demand when the Bot has none
  (`worktree.acquire` = "give this Bot a workspace in the repo"), so one acquisition produces the
  row *and* the branch a submission can carry. The workspace row follows the Bot's **current**
  workstream: after an integration (which merges the workstream) the next acquisition hands the
  same checkout to the new workstream — refusing while the tree is dirty, moving it at the new
  base otherwise. A pre-V07 checkout left on `bot/<bot>/workspace` is moved onto the workstream
  branch at the same HEAD (uncommitted files ride along). See
  [V07](issues/V07-worktree-wiring.md) §2 D2/D4/D6.
- `lease`: one active lease per Bot; a run holds it; a second acquire returns `WORKTREE_BUSY`.
  **V09:** the lease is still per *Bot* (`worktrees_active_lease_per_bot` is unchanged) and still
  attached to a *checkout* — but it is now one of **two** namespaces (`worktree_leases` is the M3
  task lease). A move and a run start ask both, and refuse while the other is held.
  **V07:** the lease is taken over the RPC (`worktree.acquire {runId}`, a real `runs` row)
  and handed back by `worktree.release`. The M3 task flow does not lease:
  `worktrees.lease_run_id` references `runs(run_id)` and a task is a `tasks` row (V07 Q1).
- Dirty state: a worktree with uncommitted changes is `dirty`; the run records a **WIP checkpoint
  commit** (`wip(<task>): …`) before any branch switch/rebase. WIP commits are local-only, never
  pushed, and squashed before the next submission (D10). No automatic reset: `reset` is explicit and
  requires the lease to be free; it records the discarded diff hash in the audit log.
- `release`: clears the lease, leaves the worktree on disk (`ready`), keeps `dirty` as-is.
  **V07:** that is what `worktree.release` does while the row is leased (`removed:false`);
  with no lease it keeps S7's meaning (remove the checkout, dirty is `WORKTREE_CONFLICT`).
- Fix checkouts: at most **2** per workstream (the main worktree + one fix checkout); more returns
  `WORKTREE_LIMIT`.
- Removal: only when no lease and no unpushed branch (or after explicit abandon).

## 2. Workstream

- Allocation: `workstream_id`, `repo_id`, `bot_id`, `branch`, `base_sha`, `state`.
- Branch: `bot/<bot-slug>/<ulid>`; unique per repo; if the branch exists with a different base, refuse
  and return the existing workstream (idempotent allocate).
- States: `active → abandoned | merged`; abandoned keeps the branch and audit trail.
- Rebases: only onto the recorded base/main; WIP checkpoint first; progress events
  `workspace.rebase.started/finished`.

## 3. Submission

```
open ──review.start──▶ in_review ──decide(changes)──▶ changes_requested
  │                        │                              │
  │                        └────decide(accept)──▶ accepted ──integrate──▶ merged
  └──abandon──▶ abandoned                        │
                                                 └──decide(reject)──▶ rejected
```

- Created from a workstream head + base sha; diff stats are snapshots, the full diff is read from
  git, never stored in SQLite.
- One open/in-review submission per workstream; re-submission after changes opens the next round.
- Review rounds: round 1 starts on submit; each new head sha after `changes_requested` opens
  `round_no + 1`. Max 10 rounds, then the submission is `rejected` with reason `ROUNDS_EXCEEDED`
  (manual override allowed with audit).
- Round cap + stale rule: if main moved, integration returns `MAIN_MOVED`; the worker must rebase and
  open a new round.

## 4. Review policy: auto / assisted / manual

| Mode | Who decides | Gates |
|---|---|---|
| `auto` (default) | maintainer Bot | reviewer capability `review` + `integrate`; worker permission ≤ L1; every changed path outside protected paths; review decision `accept`; main unchanged since base |
| `assisted` | maintainer Bot recommends, human integrates | reviewer comments only; human clicks integrate |
| `manual` | human reviews/integrates; Bot advisory | no reviewer capability, or protected path touched |

**Default protected paths** (repo setting `protected_paths`, editable; auto falls back to
`assisted` when a path matches):

```
.github/workflows/**
.github/actions/**
LICENSE
LICENSE.*
NOTICE
release/**
scripts/release*
migrations/**
**/*.pem
**/*.key
**/secrets/**
.env*
```

- Protected path match uses repo-relative POSIX globs; case-sensitive on Linux; directories match
  recursively.
- Worker permission > L1 or missing `review` capability always forces `assisted`.
- Auto integration additionally requires: no open review comments flagged `blocking`, submission
  state `accepted`, base ancestor of main, ff-only possible.
- The human is notified after an auto integration and can revert (`M5` UI); the audit event records
  the rule id and the gate results.

## 5. Integration

- ff-only: `git merge --ff-only <head>` on main; never create merge commits. If not ff-only, return
  `MAIN_MOVED` / `NOT_FAST_FORWARD` with the current main sha and require a rebase + new round.
- Protected-path gate runs on the final diff, not on individual commits.
- After integration: workstream `merged`, submission `merged`, worktree released; the worker's
  branch is kept for history (no delete until explicit cleanup).
- Failure is atomic: if the update of main fails after merge, re-run the recorded rollback
  (`git reset --keep <old-main>`); the audit records both shas.

## 6. Conflicts and sync

- Fetch before review/integration; `remote_kind=local` skips network.
- `MAIN_MOVED` → worker rebase path (WIP checkpoint → rebase → new head → new round).
- Remote push rejected (non-ff) → fetch, report divergence, never force-push. Force-push is denied by
  policy.
- Candidate branch push failures are surfaced as submission `blocked` with reason and retry action.

## 7. Events

`workspace.acquired/released/reset/dirty`, `workstream.allocated/abandoned/merged`,
`submission.created/updated/review_started/changes_requested/accepted/merged/rejected/abandoned`,
`review.round_started/comment_added/decided`, `integration.started/succeeded/failed/reverted`.
All events include repo/workstream/submission/run ids and are idempotent on replay by `(type, id)`.

## 8. Acceptance (V01–V06)

| Slice | Proof |
|---|---|
| V01 | bind remote/local repo; tree/readme/commits/branches match git/API |
| V02 | acquire/release/reset; dirty WIP checkpoint; second lease rejected; limit 2 fix checkouts |
| V03 | allocate branch; collision returns existing workstream; abandon keeps branch |
| V04 | submit → rounds → changes/accept/reject; round cap; diff correct; events emitted |
| V05 | auto integration succeeds only when all gates pass; protected path forces assisted; ff-only enforced; revert works |
| V06 | fetch/push/divergence/conflict states; no force-push; blocked submission surfaces reason |

## 9. Open questions

- Whether `auto` may integrate when the maintainer Bot is the same Bot that produced the submission
  (default: **no**, distinct reviewer required; separate maintainer Bot).
- Retention of merged branches (default: keep until explicit cleanup).
