# V07 · Wire the M4 worktree row so submit → review → integrate has an RPC happy path

**Status:** implementation spec, 2026-12-01. Found by [D06](D06-protocol-conformance.md) §6 **F2**;
blocks [U05](../15-build-plan-70.md) (the submission page) and M5's §1.1 acceptance.

Every V02–V05 service is real, tested against a real `git` and a real SQLite file, and correct on
its own. The **product path** they were built for was dead anyway: `WorktreeProvider.acquire` — the
only writer of a `worktrees` row (v9/v10) — was never called by the shipped kernel. This slice
connects the row (M4's lifecycle) to the checkout (S7's git mechanics) and to the workstream branch
(V03), so the four RPC groups the UI drives (`worktree.*`, `workstream.*`, `submission.*`,
`review.*`) have one reachable happy path.

## 1. The defect, measured over the real frame layer

[07 §4.14.3](../07-api-contract.md) documents nine methods of the submit→review→integrate path.
All nine answered `ok:true` with their documented payload — every one of them was, in the shipped
kernel, either a no-op or a refusal:

| # | Call (over a real WS frame, real kernel, real repo) | Shipped answer | Why |
|---|---|---|---|
| 1 | `worktree.acquire {repoId, botId}` | `origin/main` + a git checkout… | delegates to S7's `WorktreeService` (D04b D6), which is **git-only**: `D4 不落库` |
| 2 | `worktree.get {repoId, botId}` | `state:"absent"`, `worktreeId:null` | no `worktrees` row exists, and no shipped method writes one |
| 3 | `worktree.reset {confirm:true}` | `reset:false`, `discardedFiles:0` | it returns before reading dirtiness — there is no row to read |
| 4 | `submission.create {workstreamId, title}` | `WORKTREE_CONFLICT` | `SubmissionService._checkout_of` needs that row **and** the row's branch to be the workstream's branch |
| 5 | `review.start/comment/decide` | unreachable (no submission) | — |
| 6 | `submission.integrate` | unreachable (no submission) | — |

D06's own summary of the same measurement (§6 F2):

> `WorktreeProvider.acquire` (the only writer of a `worktrees` row, v10) is **never called in the
> shipped kernel**: the only two call sites of any worktree acquisition are the orchestrator's
> (`WorktreeService.acquire`, git-only, no row) and `WorktreeRpc.acquire`, which delegates `main` to
> S7 (`D04b D6`) and `purpose:"fix"` creates a git checkout without a row. […] `submission.create`
> answers `WORKTREE_CONFLICT` […] The whole V04/V05 write path therefore has no reachable happy path
> through the RPC surface.

Three registered codes had the same status — **no reachable producer** (`07 §1.3`, D06 §4 #17):
`WORKTREE_BUSY`, `WORKTREE_DIRTY`, `WORKTREE_LIMIT`. V02 could not even use the first two (it
answers the coarse `BUSY` / `WORKTREE_CONFLICT` instead — V02 spec D9/Q2), and the D04b handler that
classified them was itself unreachable for `main` worktrees.

### The second half: two branch schemes

Even inserting the row would not have connected the path. S7 assigns each Bot **one placeholder
branch**, `bot/<bot>/workspace` (`gitops/worktrees.py:50`), while V03 records
`bot/<bot-slug>/<workstream-ulid>` (`domain/workstreams.py:154`). Those are different refs, so:

* `submission.create` would still answer `WORKTREE_CONFLICT` — with a row whose `branch` is the
  placeholder, it refuses on `MSG_WRONG_BRANCH` rather than `MSG_NO_CHECKOUT`;
* `worktree.reset` would "work" but the commits it preserved would be on a branch nobody allocates,
  so `submission.diff` (which reads the workstream branch) would be empty;
* the Workspace panel and the Workstream/Submission panels would describe two different worlds.

So the fix is **both halves in one wiring**: the row, and one branch per Bot that V03 allocated.

## 2. The chosen wiring

**`worktree.acquire` is served by V02's `WorktreeProvider`; the branch and the base come from V03's
workstream, allocated on demand; S7's `git` module stays the low-level implementation and keeps
serving `worktree.list` / `worktree.release`.**

```
worktree.acquire ──▶ WorktreeLifecycle.acquire (new, L3)
                        │
                        ├─ V03 WorkstreamService: active workstream, or allocate one
                        │    (baseRef → explicit base sha; else the recorded default branch)
                        │
                        ├─ adoption: an S7 placeholder checkout with no row is switched
                        │    onto the workstream branch (gitops.worktrees.checkout_branch)
                        │
                        └─ V02 WorktreeProvider.acquire(AcquireRequest(branch=workstream.branch))
                             └─ gitops.worktrees.add_worktree / list_worktrees / prune_worktrees
                             └─ storage.worktree_store: the `worktrees` row (+ lease)
```

### D1 · One acquisition service, not one per caller

`src/postel_studio/worktree_service.py::WorktreeLifecycle` (L3, registered in
`scripts/gate-layers.py`) owns acquisition. It is the **only** caller of
`WorktreeProvider.acquire` in `src/`. Both the RPC handler (`worktree.acquire`) and the M3
orchestrator (see D5) go through it, so there is exactly one place that decides which branch a
Bot's checkout is on.

Why a service module and not 60 lines inside `api/worktree_rpc.py`: the orchestrator may not import
`api/*` (S10 D13's ring rule), and the wiring must be reachable from a worker thread as well as from
the frame layer. The handler keeps its job — params in, payload out.

### D2 · The workstream owns the branch; acquire allocates one on demand

`WorktreeProvider.acquire` takes an explicit `branch`, so *somebody* has to know it. V03 is that
somebody: `WorkstreamService.acquire_request(workstream_id)` already assembles the exact
`AcquireRequest` (V03 D9), and this slice reuses it instead of rebuilding the triple.

When the Bot has no active workstream, `worktree.acquire` **allocates one first** (`V03.allocate`,
idempotent by id, one active per `(repo, bot)`). This is what makes the user gesture "give this Bot a
workspace" produce the state the submission path needs, without a second click; a Bot that has one
gets it back (`reused:true`) instead of a second branch.

`baseRef` (S7's frozen parameter) is kept and now **seeds the allocation**: it is shape-checked at
the boundary (`INVALID_PARAMS` for `-x`), resolved to a commit through S5's single ref→sha entry
point (`gitops.repo.resolve_commit`), and that sha becomes the workstream's base (`BAD_BASE_REF`
when it does not resolve). On a re-acquire the **recorded** base wins — the same rule as V03's
idempotent `allocate` (D4) and S7's reuse row: a workspace does not silently move its base.

### D3 · The lease is exposed, because doc 19 §1's `WORKTREE_BUSY` needs a holder

`07 §1.3` says `WORKTREE_BUSY` is "该 Bot 的工作区租约被一个 run 持有：`worktree.acquire` /
`worktree.reset` 在租约未释放时拒绝". That sentence needs a way to take a lease. `worktree.acquire`
gains one **additive** parameter, `runId`: a real `runs` row (R01/R06) that leases the workspace
while it works. `worktrees.lease_run_id` is an FK to `runs(run_id)` (doc 18 §3.2), so the id is
validated by the store — an unknown run is `INVALID_PARAMS` before anything is written.

`worktree.release` gains the matching half, without breaking its frozen payload:

| state of the row | `worktree.release` | payload |
|---|---|---|
| leased | clears the lease, **keeps every byte on disk** (doc 19 §1's release) | `{removed:false, path, released:true}` |
| ready / dirty / absent | S7's removal, unchanged (dirty is `WORKTREE_CONFLICT`, bytes kept); the row is then refreshed to `absent` | `{removed:…, path, released:true}` |
| no row | S7's removal, byte-identical to today | `{removed:…, path, released:true}` |

`released` is a new payload field — allowed by `07 §5` (new fields are additive). Refusing the
release of a leased row would deadlock the only way out of the lease, so the lease is dropped and
the directory stays.

### D4 · A pre-V07 checkout is adopted, not abandoned

An existing install has checkouts made by S7 on `bot/<bot>/workspace`. After this change the
provider correctly refuses to adopt a checkout whose branch is not the workstream's
(`MSG_STALE_RECORD`), which would have stranded every upgraded user. So acquisition first performs
one narrow migration: when there is **no row**, the checkout is registered in git, and its branch is
exactly S7's placeholder, the checkout is switched onto the workstream branch at the same HEAD
(`git checkout -b`, or `git checkout` when the ref already exists). Uncommitted files ride along —
git carries them across a same-commit branch switch — and nothing is reset, stashed or deleted.
`gitops.worktrees.checkout_branch` is that one command; a dirty tree that git refuses to switch is
`WORKTREE_CONFLICT` with the bytes untouched.

### D5 · The M3 task flow moves onto the same path (one worktree path, not two)

The orchestrator's `WorktreeAcquirer` seam is filled with `worktree_rpc.acquire` in the composition
root instead of S7's git-only service. The orchestrator already treats acquisition as an opaque
`dict → dict` call and already forwards its `FrameError` codes (`orchestrator.py:383`), so this is a
one-line wiring change with no new protocol.

**Fallout, stated:**

* A dispatch on a Bot with no workspace now **allocates its workstream** as a side effect (one row
  per `(repo, bot)`, visible in `workstream.list`). That is the point: the task's commits land on the
  branch a submission can carry, instead of on a placeholder nobody can submit.
* `task.dispatch {baseRef}` still means "start from this commit" — it now becomes the workstream's
  base rather than a one-off `git worktree add` start point.
* A dispatch no longer creates a second, differently-branched checkout at the same directory: the
  previous scheme could leave a Bot with a task-written placeholder branch and an M4 row that
  refused to adopt it (D4 exists for the installs that already have one).
* The dispatch failure codes are unchanged (`REPO_NOT_BOUND` / `BAD_BASE_REF` / `INVALID_PARAMS` /
  `WORKTREE_CONFLICT`), because S7 and this path resolve the same facts through the same gitops.
* **The one real fallout**, and why D6 exists: a task dispatched *after* an integration used to get
  a checkout on the placeholder branch (and worked). Now the merged workstream leaves the row on a
  branch nobody can submit to, and the next dispatch allocates a new workstream — so the row has to
  follow it (D6), or every post-merge task would fail with `WORKTREE_CONFLICT`.
* `worktree.list` / `worktree.release` stay S7's (frozen 07 §2.8 payload over git); only the
  acquisition path moved. See §5 for the three acceptance scripts, which are the proof the M1–M3
  user flows did not change.

### D6 · The row follows the Bot's current workstream (the post-integration hand-off)

A Bot has **one** row (v9's `UNIQUE(repo_id, bot_id)`) but works through several workstreams over
time, and `submission.integrate` moves the workstream to `merged`. Without a hand-off, the very next
acquisition — the worker's next task, the next Workspace click — would answer `WORKTREE_CONFLICT`
forever: the row still points at the merged branch, and a new workstream has a different one.

So acquisition first asks whether the row's branch belongs to **one of this Bot's own workstreams**
(the record of what this Bot really worked on); if it does and it is not the current one, V02's
`rebranch` hands the same checkout to the current workstream:

* leased row → `WORKTREE_BUSY` (never move a tree under a live run);
* dirty tree → `WORKTREE_CONFLICT`, every byte kept (no stash, no reset: the user decides);
* checkout gone → the row is bookkeeping only, so it follows the workstream (`absent`) and the next
  acquire recreates the checkout;
* otherwise → one `git checkout -b <branch> <base_sha>` (`gitops.worktrees.checkout_branch`) and one
  row update (`storage.worktree_store.retarget`, which refuses a leased row and can never write
  `leased` — only `claim` may take a lease).

A row pointing anywhere else is *not* touched: the provider's `MSG_STALE_RECORD` refusal stays, so a
corrupt or foreign row is a conflict a human looks at, not something this code silently rewrites.

## 3. Rejected alternatives

| # | Alternative | Why not |
|---|---|---|
| A1 | Write the `worktrees` row from inside S7's `WorktreeService.acquire` | S7's whole decision is "git + filesystem are the source of truth, **不落库**" (S7 D4). A second writer of the row would re-create the drift V02/`storage/worktree_store.py` exists to prevent, and the row's branch would still be the placeholder → `submission.create` would still refuse (`MSG_WRONG_BRANCH`) |
| A2 | Keep the placeholder branch and teach `SubmissionService` to accept it | The squashed branch, the integration CAS and the round replay would target a ref V03 never recorded; doc 19 §2's "branch is unique per repo, allocated by the workstream" would become a lie, and `workstream.get`'s `branch` would disagree with the checkout forever |
| A3 | Allocate the workstream inside the submission path instead | Submission would become the second place that guesses which branch a Bot works on; the Workspace panel would still show `absent` and `worktree.reset` would stay a no-op — the defect, one layer down |
| A4 | Put the wiring in `api/worktree_rpc.py` and leave the orchestrator on S7 | Two branch schemes stay alive: a task can create a placeholder checkout that the provider then refuses to adopt. Acceptable only with D4's migration, which is why D4 is *additional* to this, not instead of it |
| A5 | `worktree.acquire {runId}` replaced by a new `worktree.lease` / `worktree.remove` pair | Two new methods to document, route and conformance-test for one state transition each; D04b already chose "one method, one additive parameter" for `purpose`. Doc 19 §1's lease is a property of acquire ("a run holds it") |
| A6 | Migrate the M3 task flow in a later slice (keep S7 behind an adapter now) | Then this slice ships a happy path that the UI's *dispatch* button does not use: the same Bot would get a submittable checkout from one gesture and an unsubmittable one from the other. D5 is the smaller change and the acceptance scripts measure it |
| A7 | Refuse after an integration and make the user remove the workspace before working again | The next dispatch would fail with `WORKTREE_CONFLICT` after every merge — the exact shape of the defect this slice removes, moved one click later. D6's hand-off is narrower (only a branch this Bot really worked on, only when the tree is clean) |
| A8 | Let the row's `branch` be rewritten by whoever notices, without the git switch | The row would claim a branch the checkout is not on; `submission.create` refuses on `MSG_WRONG_BRANCH`, and a reviewer would be looking at a workspace whose bytes belong to another workstream |
| A9 | New M4 error codes instead of `WORKTREE_BUSY` / `WORKTREE_DIRTY` / `WORKTREE_LIMIT` | All three are already registered in `07 §1.3` and have UI copy; the defect was that nothing produced them (D06 §4 #17) |

## 4. Amendment to D04b's D6 (allowed, with reason)

[D04b](D04b-rpc-groups.md) D6 froze `worktree.acquire {purpose:"main"}` = "delegate to S7
byte-identically". This slice **amends** that decision:

* the reason for the freeze was "S7 is the M3 surface and V02–V05 do not need the RPC yet" — F2
  showed the M4 surface *does* need it, and that the frozen answer made V04/V05 unreachable;
* what is preserved: S7's `worktree.list` / `worktree.release` payloads and its refusal rules
  (`WORKTREE_CONFLICT` for an occupied directory / a dirty checkout), the seven fields of the
  acquire payload, and `baseRef`'s shape;
* what changes: the branch of the acquired checkout (`bot/<bot>/<workstream-ulid>` instead of
  `bot/<bot>/workspace`), the existence of the `worktrees` row behind it, and the new optional
  `runId` parameter.

`07 §2.8` / §4.14.3 and [doc 19](../19-repo-domain.md) §1 are updated additively in this same PR.

## 5. The three codes, each from a real flow

| code | flow over the frame layer (real kernel, real repo, real SQLite) | test |
|---|---|---|
| `WORKTREE_BUSY` | `worktree.acquire {runId}` leases the row to a live run → a second `worktree.acquire` (no run) and `worktree.reset {confirm:true}` both answer `WORKTREE_BUSY`, with the checkout untouched | `test_v07_busy_lease_blocks_acquire_and_reset` |
| `WORKTREE_DIRTY` | write a file in the checkout, then `worktree.reset` **without** `confirm` → `WORKTREE_DIRTY`; every byte still on disk; `confirm:true` then checkpoints to a `wip(...)` commit and resets | `test_v07_dirty_reset_without_confirm_is_refused`, `test_v07_confirm_reset_checkpoints_then_resets` |
| `WORKTREE_LIMIT` | `worktree.acquire {purpose:"fix"}` once (ok), twice → `WORKTREE_LIMIT` (doc 19 §1's two-checkout cap), counted before any write | `test_v07_second_fix_checkout_hits_the_limit` |

## 6. Acceptance → test mapping

| # | Claim | Where |
|---|---|---|
| 1 | acquire → `worktree.get` = `ready` → commit → `submission.create` ok → `submission.diff` non-empty → `review.start/comment/decide(accepted)` → `submission.integrate` ff-only → `main` advances to the submission head — **all over real WS frames, a real kernel, a real repo** | `tests/test_v07_worktree_wiring.py::test_v07_submit_review_integrate_happy_path_over_ws` |
| 2 | The acquisition writes the row on the **workstream's** branch, and `worktree.get` reports it | `…::test_v07_acquire_writes_the_row_on_the_workstream_branch` |
| 3 | An existing S7 placeholder checkout is adopted onto the workstream branch, with its uncommitted bytes | `…::test_v07_legacy_placeholder_checkout_is_adopted` |
| 4 | `WORKTREE_BUSY` / `WORKTREE_DIRTY` / `WORKTREE_LIMIT` each produced by a real flow | §5 (four tests) |
| 5 | The M3 task flow still acquires, runs and succeeds through the wired path; `baseRef` seeds the workstream base | `…::test_v07_dispatch_uses_the_same_worktree_path`, `tests/test_v07_worktree_wiring.py::test_v07_base_ref_seeds_the_workstream_base` |
| 6 | D06's conformance suite no longer needs its "adopt the row by hand" effect, and the two codes are no longer declared producer-less | `tests/protocol_cases.py`, `tests/protocol_contract.py` (`NO_PRODUCER`) |
| 7 | After an integration the next acquisition hands the same checkout to the new workstream — and refuses while the tree is dirty | `…::test_v07_after_integration_the_next_workstream_reuses_the_checkout` |
| 8 | `accept_m1` / `m2` / `m3` still pass | §7 |

### The measured frame sequence (one real run)

`tests/test_v07_worktree_wiring.py::test_v07_submit_review_integrate_happy_path_over_ws`, a real
kernel + a real repo (ids verbatim from one run; every sha below is `git rev-parse` output):

```
worktree.acquire   → branch bot/builder/01m8rpdn5n6z2zww0g2t5vh45q · headSha 0f5d146e
                     worktreeId wt_01M8RPDN66KYK1TVAP18WD3H98
worktree.get       → state:"ready" · baseSha 0f5d146e27dddf8a772ca38090ea96c226981bbb
worker commit      → fef6ae0b95d1aff33c877736a064298390c40ccf
submission.create  → headSha ff199f9e3bf26875dace072691b99f6145b69396 (the squashed head;
                     parent = 0f5d146e…; the linked checkout follows the ref)
submission.diff    → stat {filesChanged:1, insertions:1, deletions:0} · patch contains "+feature"
review.start       → in_review
review.comment     → round 1
review.decide      → accepted
submission.integrate → integrated:true · mainBefore 0f5d146e… · mainAfter ff199f9e…
git rev-parse main → ff199f9e3bf26875dace072691b99f6145b69396
```

## 7. Executable evidence

```bash
uv run python scripts/evidence.py v07     # digest sha256:… · commands 3 · failed 0
bash scripts/check.sh fast                # lint / format / types / docs / layers / codemap / secrets
bash scripts/check.sh all                 # once, on the final tree (xdist, --dist loadfile)
uv run python scripts/accept_m1.py        # must print `M1 OK（8/8 步 + 家具）`
uv run python scripts/accept_m2.py        # must print `M2 OK (10/10 steps)`
uv run python scripts/accept_m3.py        # must print `M3 OK (5/5 steps)`
```

No schema change: v10 stays final. The row, its five states, the lease coupling and the
`UNIQUE(repo_id, bot_id)` that this slice relies on all shipped in v9/v10 (doc 18 §3.2); the lease
`runId` is a value the existing column already models.

## 8. Open questions

| # | Question | Current answer |
|---|---|---|
| Q1 | Should the M3 task dispatch also *lease* the row (so `WORKTREE_BUSY` protects a task run)? | Not in this slice: `worktrees.lease_run_id` references `runs(run_id)` (doc 18 §3.2) and an M3 task is a `tasks` row, so a task cannot be a lease holder without a schema change (v11). The M3 `leases` table still protects the directory against a second task; the doc-19 lease is produced by the RPC (`runId`) |
| Q2 | What should happen when a Bot's workstream is abandoned and a new one is allocated — the row still points at the old branch (`UNIQUE(repo_id, bot_id)`) | Out of scope here (V03/V02 pre-date it), and it is a **conflict, not a silent rewrite**: the next acquire answers `WORKTREE_CONFLICT` instead of moving a checkout with somebody's work in it. Follow-up: a `worktree.remove` for the abandon flow |
| Q3 | Should `worktree.get` grow a `workstreamId` field? | Not yet: the payload is D04b's and `workstream.list {botId}` already answers it. Additive field, one-line change when U05 asks |
| Q4 | Is auto-allocating the workstream on acquire the right product gesture? | Yes for now: the Workspace panel's "分配工作区" and the submission page need the same state, and V03's allocate is idempotent and free of git writes (D3). If the UI later separates "reserve a workstream" from "create the checkout", `workstream.allocate` is already exposed |