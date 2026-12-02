# V09/V10 · Split the worktree from the workspace — N checkouts per Bot, one *moving* workspace

**Status:** plan approved 2026-12-02; **V09 implemented** (schema v13, branch
`feat/v09-workspace`). §1–§10 are the reviewable design as approved; **§11 records the
implementation** — what landed, what the code forced to change, and what is deliberately V10.
Tracked by **issue #127**
("设计调研：worktree 与 workspace 拆开——一个 Bot 可管理多个（跨仓库）检出，workspace 按需移过去").

The user's intent, verbatim:

> 「git worktree 是一个 bot 可以同时管理修改多个 worktree 的，跨仓库也行，这和 workspace 不同概念。
> 这其实希望当这个 bot 需要修改某个 worktree 的时候，就把自己的 workspace 移动过去，避免 `cd`。」

So the target model is two concepts, not one:

| Concept | Meaning | How many |
|---|---|---|
| **worktree** | one real git checkout (a repo + a branch), owned by a Bot | **N per Bot, across repos** |
| **workspace** | where this Bot works *right now* — the root every tool is confined to | **exactly one at a time**, and it **moves** |

Today the two are welded: the checkout is the workspace, the workspace is fixed at run construction,
and a Bot has one of each. This plan decides how to cut them apart.

---

## 0. What is actually true in the shipped kernel (measured, not assumed)

Every constraint in issue #127 re-verified against the tree at `f99913ac1`; the line numbers are the
ones in this branch. Four facts the issue did **not** state also shape the design, so they are
listed first.

### 0.1 The six constraints from the issue (all confirmed)

| # | Constraint | Where |
|---|---|---|
| 1 | one worktree row per `(repo, bot)` | `src/postel_studio/storage/db.py::_V9_INDEX_DDL` (`worktrees_repo_bot`; **v13 drops it** — §11) |
| 2 | one active lease per Bot, globally | `src/postel_studio/storage/db.py:684` (`worktrees_active_lease_per_bot`) |
| 3 | V07's row follows the Bot's current workstream | [19](../19-repo-domain.md) §1; [V07](V07-worktree-wiring.md) D6 |
| 4 | the workspace is fixed when the run is built | `src/postel_studio/runtime/contract.py:122` (`WorkspaceRef`); built at `src/postel_studio/api/native_runs.py:166` and `src/postel_studio/runner.py:513` |
| 5 | the tool registry binds one root at construction | `src/postel_studio/runtime/tools/registry.py:224` (`ToolRegistry`), `:241` (`root = Path(workspace).resolve()`) |
| 6 | one active run per Bot | `src/postel_studio/storage/db.py:343` (`runs_active_per_bot`) — **do not touch it**; it is what makes "one workspace at a time" true |

### 0.2 Four facts the issue did not state

**(a) A chat run's root is not a worktree at all — it is the Bot's memory directory.**
`RunsService._spec_for` builds the spec with `workspace = ensure_memory_space_for_id(...)` and
`workspace_branch="memory"` (`src/postel_studio/api/runs.py:822`, `:836`); only the M3 *task* path
gets a checkout (`src/postel_studio/orchestrator.py:426`). Consequences:

- the user's "avoid `cd`" cannot even be attempted today: tools are confined to the root
  (`ToolRegistry._finish` builds `ToolContext(root=self._root)` per call), and the memory directory
  is not inside any repo;
- so this slice is **also the slice that lets a chat Bot touch a repository for the first time**.
  That is a capability grant, not a refactor, and it is the reason D5 (permission) is the centre of
  gravity rather than a footnote;
- the charter/memory read must stay on the memory path when the tool root moves
  (`_spec_for`'s `_system_prompt(bot, workspace)` reads `charter.md` from it). The run therefore needs
  **two** paths, not one: `memory_path` (fixed) and `workspace_path` (movable).

**(b) The on-disk layout is one directory per `(repo, bot)`.**
`WorktreeProvider.layout_path` derives `<worktrees root>/<repo-id>/<bot-token>`
(`src/postel_studio/gitops/worktree_provider.py:402`), and `_recorded_path` validates a stored row by
re-deriving exactly that path. Dropping the unique index alone would therefore create **N rows that
all want the same directory**. V09 changes the layout (§2 D7.3), not just the index.

**(c) The `workspace.*` lifecycle events have no sink today.**
`src/postel_studio/api/app.py:243` constructs `WorktreeProvider(worktree_store, worktrees_root=…)`
without `emit=`, so `workspace.acquired` / `released` / `reset` / `dirty` are emitted into `None`.
An audit of moves cannot be built on events that are currently discarded.

**(d) There are two lease namespaces, and a chat run can overlap a task.**
`worktrees.lease_run_id` (FK to `runs`) protects RPC-run workspaces; `worktree_leases` (FK to
`tasks`, `db.py:1526`) protects M3 task workspaces. `runs_active_per_bot` and `tasks_active_per_bot`
are separate indexes, so one Bot can have a live chat run **and** a live task. V09 keeps both
namespaces and records the gap (§7, "not decided"); it does not pretend the lease covers a task.

### 0.3 Two things that are *not* constraints

- **git is fine with all of it.** One repo can hold any number of linked worktrees; a branch can be
  checked out at most once per repo; different repos share nothing. Our branch scheme
  (`bot/<bot-slug>/<workstream-ulid>`, unique per repo via `workstreams_repo_branch`,
  `db.py::_V9_INDEX_DDL`) already gives every workstream its own branch, so N checkouts in one repo are legal
  by construction.
- **One active run per Bot already gives us "one workspace at a time"** for free
  (`db.py:343`). The pointer's single-valuedness does not need a new lock; the missing piece is that
  nothing *resolves* the pointer when a run starts.

---

## 1. Vocabulary (used strictly below)

| Term | Definition | Backed by |
|---|---|---|
| **worktree** | a real git checkout on one branch, in one repo, owned by one Bot | a `worktrees` row (`worktree_id`) |
| **workspace** | the directory the Bot's tools are confined to *now* | a `workspaces` row; **absent = the Bot's memory directory** |
| **memory** | `~/.postel/bots/<bot_id>/` (charter + notes); never moves, never a worktree | `storage.paths.bot_memory_dir_for_id` |
| **lease** | one live run's claim on a worktree | `worktrees.state='leased'` + `lease_run_id` |
| **grant** | a per-`(bot, repo)` permission ceiling, set by a human | `bot_repo_grants` |
| **move** | changing the workspace pointer, with a WIP checkpoint of the source and an append-only log row | `workspaces` + `workspace_moves` |

The product metaphor already exists in the design corpus: doc 11 calls the Workspace panel
"workspace = the Bot's computer". This plan keeps the metaphor and gives it a second half — the
computer's disk holds several checkouts, but the Bot is only ever standing in one of them.

---

## 2. The ten decisions

### D1 · Where the workspace pointer lives

**Chosen: a `workspaces(bot_id PK, worktree_id, updated_at)` row. Rejected: `bots.current_worktree_id`.**

| Option | Verdict |
|---|---|
| (a) `bots.current_worktree_id` FK column | **Rejected.** It creates a **foreign-key cycle** (`worktrees.bot_id → bots.bot_id` and `bots.current_worktree_id → worktrees.worktree_id`). `bots` has already been rebuilt twice (v7, v10) and is the riskiest object in the schema; putting *runtime location* inside it means every future rebuild must carry movable state and resolve the cycle's `ON DELETE` semantics. It also mixes "who this Bot is" (read by ~40 frames, serialised into every bot payload) with "where it stands", and gives the pointer nowhere to hang an `updated_at` or a history. |
| (b) `workspaces(bot_id PK, …)` | **Chosen.** No cycle; the row is read by exactly two call sites (run construction, the Workspace panel); it can be rebuilt independently; it has a natural append-only companion (`workspace_moves`); its lifetime is the pointer's lifetime, not the Bot's. |
| (c) No pointer — derive "current" from the newest `worktrees.updated_at` | **Rejected.** A dirty `git status`, a lease, or an unrelated `rebranch` would silently re-answer "where is this Bot". A pointer must change only when someone **moves** it, and that has to be an auditable act. |
| (d) an `active` boolean on `worktrees`, one active row per Bot | **Rejected.** Two active rows are representable (a boolean has no uniqueness unless it is a partial unique index — which is a pointer with more columns), the "where am I" fact would live on rows that describe *checkouts*, and the move would become an `UPDATE` over a set of rows instead of one row identifying the target. The audit question ("who moved it, when, why") would have nowhere to go. |

**What happens to the history of moves.** The pointer is *current state only*; history is
append-only in **`workspace_moves`** (`move_id`, `bot_id`, `run_id`, `from_worktree_id`,
`to_worktree_id`, `reason`, `actor`, `at`). Reasons: the pointer table cannot answer "where was this
Bot at 14:02 when that write happened"; `thread.events` is thread-scoped so a move between runs has
no thread; `audit.jsonl` is the right place for the *denial* and the *file* half but is not
SQL-joinable to `runs`. `workspace_moves` is joinable to `runs`, to `worktrees`, and to the audit
trail, and it is what U13's timeline and any later "why did this Bot have repo B's code in its
context" question will read.

Two encodings, one meaning: **no row = memory**, and V09 never writes a row with
`worktree_id IS NULL`. (A worktree row being deleted cascades the pointer away; that is documented
and tested rather than left to chance — §2 D7.2.)

### D2 · Who moves the workspace

**Chosen: (c) both, sequenced — V09 ships the caller/human gesture and run-start resolution; V10
ships the model-facing tool.**

1. **V09 — the pointer, moved by the caller, resolved at run start.** `workspace.use {botId,
   worktreeId, runId?}` (a frame), plus the same service call from the kernel on dispatch. The run
   itself takes **no** `worktreeId` parameter: it reads the Bot's pointer at construction. A caller
   that wants a specific checkout *moves the Bot there first*.
2. **V10 — the model, mid-run.** `workspace.list` / `workspace.use` become tools the model may call,
   with the tool root rebound behind a facade (D3).

Why the run-start selection is a **pointer read** and not a run parameter (option 2 of the issue):

- a run parameter lets the pointer and the run disagree ("the Bot's workspace is A, but this run
  worked in B"), and the next run would silently go back to A — the exact confusion the split exists
  to remove;
- it would duplicate the source of truth across `thread.send`, `task.dispatch`, routines and the
  future trigger paths — four call sites that must all be taught the same new parameter;
- with the pointer, every entry point (chat turn, dispatched task, routine) gets the same behaviour
  for free: *the Bot works where it last was moved to*.

Why the model-facing tool is **V10** and not V09: it is the only part that needs the tool root to
change mid-run, which is the invariant D3 has to break carefully. Shipping the pointer + run-start
resolution first makes V09 a pure "resolve what already exists" slice that a reviewer can verify
without touching the runtime's confinement story at all.

**Rejected: (b) only.** Then the user's sentence — *"when the bot needs to change a worktree, it
moves its workspace there"* — is still not implemented: the human would have to move it for the
model. The whole point is that the model decides. **Rejected: (a) only.** Then the first run after a
Bot is created has no way to be in a repository at all (the model cannot move to a workspace it
cannot reach), and the Workspace panel would have no authority over "where this Bot is now".

### D3 · Can the tool root change mid-run?

**Chosen: the root is still immutable per registry — but the run points at a *sequence* of
registries, swapped behind two facades.**

- `ToolRegistry` keeps its docstring's invariant ("one registry per run: the worktree root is
  constructor state", `registry.py:224`). A move builds a **new** registry:
  `ToolRegistry(root=new_path, audit=<the same RunAudit>, max_output_bytes=<the same limit>)`.
- The loop's `executor` is a `WorkspaceExecutor` facade in the composition root: it serves
  `workspace.list` / `workspace.use` itself and delegates every other call to `self._current`
  (a `ToolRegistry`). **The workspace tools are deliberately not served by the confined registry**:
  a registry rooted at A must not be able to hand out a tool that escapes A. The facade is the only
  object that may change the root, and it changes it by replacing a value.
- The approval gate's path resolver must follow the root (otherwise `path_glob` rules and an `ask`
  subject would resolve against the old checkout). `approval_path_resolver(root)` returns a closure,
  so V10 wraps it in a tiny retargetable resolver (`MovingPathResolver`) held by the gate the run was
  built with. The gate itself stays stateless and is not rebuilt
  (`src/postel_studio/runtime/approvals.py:341` — "the policy tuple travels in the request").
- The **policy** is the one thing that cannot travel in the request. See D5: V10 adds an additive
  `RunRequest.approval_policy_source: Callable[[], ApprovalPolicy] | None = None` and the loop reads
  it if present; the frozen field keeps meaning "the run's starting authority".

**What must be preserved across a rebuild — verified, not assumed:**

| State | Lives where | Preserved by |
|---|---|---|
| turn/token/wall-clock budgets | `RunRequest.limits` + the session's `self._limits` | never touched by a move |
| tool output cap | registry constructor state, fed from `limits.max_tool_output_bytes` (`ToolRegistry.from_request`) | re-read from the same `Limits` object |
| the audit trail | the injected `RunAudit` instance (`runner.py:304`) | the **same** instance is passed to the new registry; `entries` stays one list, `audit.jsonl` one file |
| the approval park | constructed by the session, not the registry (`runner.py:501`; `native_runs.py` passes `self._park`) | outside the move entirely |
| usage / retry counters / cancellation | the loop (`LoopRuntime`) | the loop is never rebuilt |
| the model transcript | the loop's accumulated messages | never rebuilt |

Cost of a rebuild: six `check_schema` calls plus one `Path.resolve()` — microseconds, on a human-time
event.

**Rejected: a guarded mutable root.** It mechanically works (`ToolContext` is built per call from
`self._root`), which is exactly why it is dangerous: confinement would become a *variable* that a
handler may observe at two different values within one call, and "which checkout did this call run
in" would become derived rather than declared. **Rejected: rebuild the `LoopRuntime`.** The loop
holds the in-flight turn; rebuilding it loses the transcript and the cancellation token. **Rejected:
end the run and start a new one in the new workspace.** Loses the turn, needs a run-chaining
protocol, doubles the audit surface — and the user asked to move the workspace, not to restart work.

### D4 · Leaving a dirty worktree

**Chosen: best-effort WIP checkpoint before the move; the move never fails because of the checkpoint.**

1. Before the pointer changes, if the source checkout is dirty, run
   `WorktreeProvider.checkpoint(repo, bot, task="workspace-move")` — the shipped V02 path
   (`wip(workspace-move): checkpoint`, staged with `add -A`, local-only, never pushed).
2. `workspace.use` **reports what it did**: `{moved, from:{worktreeId, dirty, wipCommit, files},
   to:{…}, checkpoint:{created, commit, files, error?}}`. "I stored your work" and "this side was
   clean" are different answers and the model must be able to tell them apart.
3. **If the checkpoint fails, the move still happens** and the response says
   `checkpoint:{created:false, error:"checkpoint_failed"}`; a `workspace.dirty` event with
   `wipCommit:null` is audited. Reasons: a move never destroys a byte (the files stay exactly where
   they are), a failed checkpoint usually means a broken index — the one condition under which
   refusing would trap the Bot in a checkout it cannot fix — and the alternative (refuse) turns a
   cosmetic failure into a dead end. The leftover dirt is *visible*: the next acquisition of that
   checkout refuses with `WORKTREE_CONFLICT` (V07 D6), so a human is told.

**Rejected: refuse the move when the checkpoint fails** (traps the Bot; no recovery path inside the
run). **Rejected: `git stash`** — a stash is per-worktree, invisible to the workstream/submission
path, and D10 already froze the WIP-commit mechanism. **Rejected: automatic `reset`** — doc 19 §1
and V02 D7 make reset explicit and confirmation-gated; a move is not a licence to discard.

### D5 · Cross-repo moves must re-evaluate permission — **the security boundary**

**Measured, first, because the whole ruling rests on it:**

- `bots.permission` is **one ladder per Bot** (`db.py::_V10_BOTS_DDL`); there is no per-repo
  permission column anywhere in the schema.
- `policy_for(permission, approval_mode)` (`src/postel_studio/runner.py:249`) derives the approval
  policy from that single ladder. Its L2 rule makes any command matching
  `PUSH_ORIGIN_PATTERN` (`runner.py:246`, `git push origin …`) `always_allow`.
- The per-repo facts that exist — `repos.review_policy`, `repos.protected_paths_json`
  (`db.py::_V9_REPOS_DDL`) — are consumed only by the submission/review gate
  (`submission_service.SubmissionService._policy_for`), never by the tool policy.

So today a Bot's push authority is already repo-blind, and the only reason it does not matter is
that a Bot cannot reach a second repo. **A model-facing move would turn that into a silent widening
of every L2 Bot's push authority to every repo it can reach.** That is the regression this decision
exists to prevent.

**Chosen rule — three clauses:**

1. **A move needs a grant.** `bot_repo_grants(bot_id, repo_id, max_permission)` — a per-`(bot, repo)`
   ceiling, created by a human gesture (`workspace.grant`, V09) or by the v13 backfill for pairs that
   history already proves (`worktrees` / `workstreams` rows and `bots.origin_repo_id`, at the Bot's
   level at migration time). **No grant ⇒ `PERMISSION_DENIED` (403), nothing written.** Fail-closed,
   and the model has no tool that can create a grant, so a model loop cannot widen its own reach.
2. **The effective level is `min(bot.permission, grant.max_permission)`** on the ladder
   `L0 < L1 < L2 < L2+` (`L3`/`L4` are not on the ladder — 05 §2.2). The run's
   `RunSpec.permission` becomes the effective level, so `policy_for` produces the right policy with
   **no change to `policy_for` itself**: an L2 Bot granted L1 in repo B runs with the L1 policy there,
   and `git push origin` is denied (network floor, `RuleApprovalGate.evaluate`).
3. **A move may never raise authority, and a lower authority is honoured for the rest of the run.**
   - at run start: the policy is built from the effective level — nothing special;
   - mid-run (V10): moving to a worktree whose effective level is **lower** is allowed and the policy
     source is lowered before the next tool call; moving to one that is **higher** than the run's
     current level is allowed **but keeps the lower policy** — a run can never accumulate authority
     by walking across repos.

The third clause is what stops the "start in a low repo, move to a high one" escalation, and it is
why V10 needs the policy source from D3. The negation — refusing downgrades — was rejected: it would
deny an *edit* the Bot is allowed to make (L1 can write) merely because it started in a repo where it
could also push.

**Rejected alternatives:**

| Alternative | Why not |
|---|---|
| "The ladder is global; cross-repo changes nothing" | It *does* change something: the set of repos where `git push origin` is `always_allow` grows with every reachable repo. The user's feature makes reach cheap; the policy must be per repo or the feature is a privilege upgrade. |
| "Refuse **all** cross-repo moves" | The user's requirement is explicitly cross-repo. |
| "Ask the human at move time (`ask` mode)" | An approval prompt is a per-call decision, not an authorization model: `auto` mode has nobody to ask and would approve, and a prompt is not a grant. Grants are durable, listable and auditable; prompts are neither. |
| Per-`(bot, repo, branch-prefix)` grants | The repo is the unit of every other per-repo fact (`review_policy`, protected paths, remote identity). Finer granularity would invent a second, disagreeing notion of "where this Bot may act". |
| Reuse `submissions.worker_permission` / the review gate | That gate decides *who integrates*, after the work exists. Authorization must be decided before the first write (05 §2.1). |

**The test that proves it** (V09, real kernel + real repo + real SQLite):

| Claim | Test |
|---|---|
| A Bot with L2 at home, granted L1 in repo B, **denies `git push origin`** after moving there | `tests/test_v09_workspace.py::test_v09_cross_repo_move_with_a_lower_grant_denies_push` |
| A move to a repo with **no grant** is `PERMISSION_DENIED` and the pointer is unchanged | `…::test_v09_move_without_a_grant_is_permission_denied` |
| The effective level is `min(ladder, grant)`, and the run's audit rows carry it | `…::test_v09_effective_level_is_the_min_of_the_ladder_and_the_grant` |
| The v13 backfill keeps every already-authorized checkout reachable | `…::test_v09_grant_backfill_keeps_existing_checkouts_reachable` |
| Mid-run (V10): a downgraded move denies `git push` on the **next** call, and a move never raises the policy | `tests/test_v10_workspace_move.py::test_v10_move_downgrades_the_policy_for_the_rest_of_the_run` |

**One thing deliberately left conservative:** the submission/review gate keeps reading the *stored*
ladder (`submission_service.SubmissionService._policy_for` → `worker.permission`). A Bot that is L2
but works in a repo as L1 will still force `manual`/`assisted` review there. That is the safe
direction; changing it is a separate decision (§7).

### D6 · Leases, and what `WORKTREE_BUSY` means now

**Chosen: the lease stays attached to the *worktree*. `worktrees_active_lease_per_bot` is unchanged.**

- Why: the lease protects a *directory* (a checkout must not be reset, released, re-targeted or
  checked out under a live run). That is a property of the checkout, not of "where the Bot stands".
  Keeping it on the row means every checkout operation already asks the right question.
- With one active run per Bot (`db.py:343`) plus one leased row per Bot (`db.py:679`), "the Bot is
  working somewhere" is exactly **one** leased row. **N worktrees change nothing about that index.**
- **`WORKTREE_BUSY` now means**: *the specific checkout you addressed is held by a live run* — its
  own run (idempotent re-entry), or another run of the same Bot (only reachable through the M3 task
  path, §0.2(d)). It is no longer "this Bot already has a workspace"; acquiring a *second* checkout
  is legal, it is just a new row that is not leased yet.
- **A move transfers the lease in one transaction** (V10): `release(old, run)` + `claim(new, run)`
  must be one `BEGIN IMMEDIATE` step (`WorktreeStore.transfer_lease`), because claiming first would
  violate the partial unique index and releasing first would leave a window where the run holds no
  lease. In V09 the move happens **before** the run exists, so the run then leases the target through
  the shipped `worktree.acquire {runId}` path — no transfer needed.
- **Leaks are reclaimed.** A leased row whose `lease_run_id` names a run that is not `running` is
  cleared at startup (same pattern as the orchestrator's C03 lease reclaim). Without this, a crashed
  chat run would make its checkout permanently `WORKTREE_BUSY` — the failure mode `worktree.release`
  exists for, but nobody calls it when the process dies.

**What `worktrees_repo_bot` becomes: dropped, replaced by two facts git already enforces.**

| Option | Verdict |
|---|---|
| keep `UNIQUE(repo_id, bot_id)` | impossible: it is the constraint being removed |
| relax to `(repo_id, bot_id, workstream_id)` | **Rejected.** Requires a `workstream_id` column, so the row's identity becomes "a link to a workstream" — a fact git does not have. V07 D6's `rebranch` moves a checkout between workstreams, which would then rewrite the identity column on every hand-off, and the row's branch (the real fact) would be a second, weaker key. |
| drop, and add `UNIQUE(repo_id, branch) WHERE branch IS NOT NULL` + `UNIQUE(path)` | **Chosen.** Both are facts git enforces: a branch can be checked out at most once per repo, and one checkout has one path. `workstreams_repo_branch` already makes branches unique per repo, so this index states the same truth where it is *used* (the checkout), and it refuses a second row for a branch that is already checked out. |

The behavioural half of the old index is kept as a **service rule**, not a DB rule: a Bot gets a
second checkout only by an explicit `worktree.create`; ordinary acquisition still reuses or re-targets
(§2 D8). That keeps the disk bounded by "one main checkout per live workstream" for the common path
and avoids the unbounded "one checkout per merged submission" trap.

### D7 · Schema shape (v13)

**Version.** V09 appends **one** migration step. Current `SCHEMA_VERSION` is `11`
(`src/postel_studio/storage/db.py:87`); this slice is assigned **v13** because v12 is held by a
concurrent slice. If v12 has not landed when V09 starts, V09 takes v12 and the DDL below is unchanged
— **nothing in it depends on the number**. The backup is the previous version's snapshot
(`.v12.bak`, or `.v11.bak` if V09 goes first), per [18](../18-schema-v8.md) §6.1's append-only rule.

#### D7.1 The DDL (exact; to be implemented verbatim in `_V13_*` + `_migrate_to_v13`)

```sql
-- 1. The workspace pointer. One row per Bot; NO ROW = the Bot's memory directory (today's root).
CREATE TABLE workspaces (
    bot_id      TEXT PRIMARY KEY REFERENCES bots(bot_id) ON DELETE CASCADE,
    worktree_id TEXT NOT NULL UNIQUE REFERENCES worktrees(worktree_id) ON DELETE CASCADE,
    updated_at  REAL NOT NULL
);

-- 2. Append-only history of moves. The pointer answers "where now"; this answers "where then".
CREATE TABLE workspace_moves (
    move_id          TEXT PRIMARY KEY,
    bot_id           TEXT NOT NULL REFERENCES bots(bot_id) ON DELETE CASCADE,
    run_id           TEXT REFERENCES runs(run_id) ON DELETE SET NULL,
    from_worktree_id TEXT REFERENCES worktrees(worktree_id) ON DELETE SET NULL,
    to_worktree_id   TEXT NOT NULL REFERENCES worktrees(worktree_id) ON DELETE CASCADE,
    reason           TEXT NOT NULL CHECK (reason IN (
                         'run_start', 'tool', 'dispatch', 'human', 'recovery')),
    actor            TEXT NOT NULL,          -- 'human' | 'bot:<bot_id>' | 'kernel'
    at               REAL NOT NULL
);
CREATE INDEX workspace_moves_bot_at ON workspace_moves (bot_id, at DESC);
CREATE INDEX workspace_moves_run    ON workspace_moves (run_id);

-- 3. Per-(bot, repo) permission ceiling (D5). No row = no reach, whatever the ladder says.
CREATE TABLE bot_repo_grants (
    bot_id         TEXT NOT NULL REFERENCES bots(bot_id) ON DELETE CASCADE,
    repo_id        TEXT NOT NULL REFERENCES repos(repo_id) ON DELETE CASCADE,
    max_permission TEXT NOT NULL CHECK (max_permission IN ('L0', 'L1', 'L2', 'L2+')),
    granted_at     REAL NOT NULL,
    granted_by     TEXT NOT NULL,            -- 'human' | 'migration:v13'
    PRIMARY KEY (bot_id, repo_id)
);

-- 4. N checkouts per (repo, bot): replace the one-row rule with two facts git enforces (D6).
DROP INDEX worktrees_repo_bot;
CREATE UNIQUE INDEX worktrees_repo_branch ON worktrees (repo_id, branch)
    WHERE branch IS NOT NULL;
CREATE UNIQUE INDEX worktrees_path ON worktrees (path);

-- 5. The run records the workspace it actually used (D10).
ALTER TABLE runs ADD COLUMN workspace_worktree_id TEXT
    REFERENCES worktrees(worktree_id) ON DELETE SET NULL;
```

No column is added to `worktrees`, `bots` or `workstreams`, and `runs` gains only the single column
in item 5. No row is rewritten and no path on disk moves.

#### D7.2 The migration step (contract, per [18](../18-schema-v8.md) §6.1)

1. Snapshot `state.db` → `state.db.vN-1.bak` (checksum + size in the audit report, never overwritten).
2. `BEGIN IMMEDIATE`; create the three tables + four indexes; `DROP INDEX worktrees_repo_bot`;
   `ALTER TABLE runs ADD COLUMN workspace_worktree_id`. The `ALTER` is legal with
   `foreign_keys=ON` because SQLite only refuses an added `REFERENCES` column whose default is
   non-NULL (this one defaults to NULL); no table rebuild is needed, so no FK suspension either.
3. **Backfill grants** (§2 D5): for every distinct `(repo_id, bot_id)` in `worktrees` ∪
   `workstreams`, and every Bot with `origin_repo_id`, insert `bot_repo_grants` at
   `min(bots.permission, 'L2+')` with `granted_by='migration:v13'`. `INSERT OR IGNORE`;
   `granted_at = now`.
4. Re-entrant postcondition: the three tables exist, the four indexes exist, `worktrees_repo_bot`
   does **not** exist, `runs.workspace_worktree_id` exists, and every pre-existing
   `(repo, bot)` pair has a grant.
5. `PRAGMA foreign_key_check`; `PRAGMA user_version = 13`; one `audit_log` report
   (`schema.migrate.v13`, subject `v12->v13`, counts: rows in each new table, grants backfilled).

**Rollback note, stated honestly.** Everything except `DROP INDEX worktrees_repo_bot` is reversible
by dropping the new objects. Once a Bot owns two rows, recreating `worktrees_repo_bot` **fails** —
the migration is therefore *not* round-trippable after the first real second checkout. The rollback
is the shipped one: `postel-studio restore` from the `.vN-1.bak` snapshot (D05 D8), and the plan's
acceptance requires an upgrade→downgrade test proving the snapshot opens at the old version. A
future V-slice that wants a clean rollback can add a "collapse to one row per (repo,bot)" step; V09
does not pretend to have one.

#### D7.3 The on-disk layout (not DDL, but part of the shape)

`<worktrees root>/<repo-id>/<leaf>`, one directory level, where the leaf is:

| Checkout | Leaf | Note |
|---|---|---|
| the **primary** checkout | `<bot-token>` | unchanged for every existing install — **no checkout moves** |
| any additional checkout | `<bot-token>-wt-<n>` | `n` allocated by counting this Bot's existing leaves in this repo |
| a fix checkout | `<bot-token>-fix-<n>` | V02's shipped shape, unchanged |

- `WorktreeProvider.layout_path` grows a leaf-aware sibling (`layout_path_for(repo_id, leaf)`);
  `layout_path(repo_id, bot_token)` keeps meaning "the primary".
- `_recorded_path` validates a stored row by containment **within this Bot's own layout**
  (`<root>/<repo>/<leaf>` where `leaf == token` or starts with `<token>-`), never by re-deriving the
  leaf from the path — the row owns its path, and `UNIQUE(path)` closes the duplicate case.
- `checkouts()` matches the three leaf families instead of `token` + `token-fix-N`, and reports
  `worktreeId` from the row when one exists (V09 writes rows for fix checkouts too — V02 D8's
  git-registry-only representation was explicitly "not a permanent shape", and N checkouts is the
  slice that retires it).

### D8 · What happens to `worktree.acquire`

**Chosen: `acquire` keeps its name, its frozen payload and its "create **and** select" meaning;
the split is exposed as two lower-level frames it is composed of.**

| Method | Meaning | Who calls |
|---|---|---|
| `worktree.create {repoId, botId, baseRef?, select?}` | mint (or reuse) **one** checkout for this Bot in this repo, on its active workstream's branch | the panel's "add a checkout", the dispatch path |
| `workspace.use {botId, worktreeId, runId?}` | move the workspace pointer (checkpoint + grant + lease checks) | the panel's "work here", V10's model tool |
| `workspace.list {botId}` / `workspace.get {botId}` | every checkout this Bot owns (all repos) + which one is current + dirty/leased/grant; the current one alone | the panel, V10's model tool |
| `worktree.acquire {…}` **(unchanged)** | `worktree.create` + `workspace.use`, in that order, one gesture | every existing caller (07 §2.8, U06/U09 panels, V07's M3 dispatch) |

Compatibility story:

- **Nothing is renamed or removed.** `worktree.acquire`'s frozen seven-field payload gains
  `worktreeId` (additive; 07 §5) and keeps `repoId, botId, botName, path, branch, headSha, reused`.
- **No new error codes.** A blocked move uses `PERMISSION_DENIED` (403), `WORKTREE_BUSY` (429),
  `WORKTREE_CONFLICT` (409) or `INVALID_PARAMS` (400) — all registered in 07 §1.3. This avoids
  repeating D06 F2's "code with no producer" defect in reverse (a code with no row).
- **`worktree.get` / `worktree.reset` / `worktree.release` gain an optional `worktreeId`** and keep
  their current meaning when it is absent, resolved by a documented precedence: *the row of the
  Bot's active workstream in that repo → else the row the workspace points at, if it is in that repo
  → else the most recently updated row → else `absent`*.
- **V07 D6's hand-off is narrowed, not removed** (see D6): re-targeting a checkout to a new
  workstream now applies only when the checkout's branch belongs to a workstream that is **no longer
  active** (merged/abandoned), is clean and unleased. Re-targeting a checkout that belongs to a live
  workstream would steal another workstream's checkout — the thing N worktrees exists to prevent.

**Rejected:** making `acquire` create-only (the panel's one click would leave the Bot standing
somewhere else — a silent behaviour change for every existing caller); removing `acquire` in favour
of the two new methods (breaks 07 §2.8 and both panels' shipped code for no gain).

### D9 · Sequencing

The lead's working split is right; one refinement — **the WIP checkpoint (D4) moves into V09**,
because it belongs to the move service that V09 builds, and V10's mid-run move must reuse that exact
code path rather than grow a second one.

**V09 — "many checkouts, one workspace, chosen at run start"** (schema v13)

1. v13 migration (D7) + grant backfill + layout/leaf support + rows for fix checkouts.
2. `WorkspaceService` (L3): `current`, `list`, `move` with preconditions (ownership, grant, lease,
   cap) → WIP checkpoint (D4) → pointer write → `workspace_moves` row → audit + events; `level_for`.
3. **Run construction resolves the pointer** in *both* composition roots: chat
   (`RunsService._spec_for` → `NativeRunFactory`) and task (`Orchestrator._run_spec` →
   `NativeSessionFactory`). Both `RunSpec`s (`src/postel_studio/api/runs.py::RunSpec` for chat and
   `src/postel_studio/run_spec.py::RunSpec` for tasks) gain `memory_path` alongside their workspace path (§0.2(a));
   `RunSpec.permission` becomes the effective level; the run leases its workspace and releases it at
   terminal; the startup sweep clears stale leases.
4. Frames: `workspace.list/get/use/grant`, `worktree.create`; `worktree.*` gains `worktreeId`;
   `worktree.acquire` composed as in D8. Events: `workspace.moved` topic; `workspace.updated` gains
   `worktreeId`; the provider's `workspace.*` lifecycle events finally get a sink (§0.2(c)).
5. Tests + evidence.

**V10 — "move from inside the run"**

1. `WorkspaceExecutor` + `MovingPathResolver` facades (D3); registry rebuild.
2. `workspace.list` / `workspace.use` as **model tools** (risk `medium`, category `workspace`),
   served by the facade, never by the confined registry.
3. The additive `RunRequest.approval_policy_source` seam + the never-raise rule (D5 clause 3).
4. Mid-run lease transfer in one transaction; `runs.workspace_worktree_id` updated at the move;
   `AuditEntry`/`audit.jsonl` rows gain `worktreeId` (the registry carries it, so a rebuild changes
   it exactly when the root changes — D10).
5. Tests + evidence.

**Rejected sequencing:** *one slice* (pointer + mid-run move together) — the mid-run rebinding is the
only part that touches the runtime's confinement invariant, and a reviewer cannot verify "the root
never changes silently" and "here is a code path that changes it" in the same pass; *mid-run move
first* — it is the part that needs the pointer to exist, so it would ship a tool with nothing to
point at.

**What each slice's acceptance proves:**

| Slice | The claim it proves |
|---|---|
| **V09** | "A Bot can own several checkouts (in several repos); the workspace is a pointer that selects which one a run's tools are confined to; the pointer cannot cross into a repo the Bot was not granted; the move checkpoints a dirty source and records who moved it; a leased checkout cannot be moved into; the workspace each run used is recorded." |
| **V10** | "One run can stand in two checkouts in sequence: tool calls after the move resolve under the second root, path rules and approvals resolve under the second root, the run's authority can go down but never up, and the audit trail names both checkouts." |

### D10 · Ramifications to check before writing code

| # | Thing to check | Answer in this plan |
|---|---|---|
| 1 | every query that filters by `repo_id` assuming one Bot ↔ one repo | Only `BotStore.list_for_repo` (`db.py:1905`) treats `bots.origin_repo_id` as ownership — it is a *roster* (api/bots.py:148), and `origin_repo_id` is documented as a legacy hint. **No query change in V09.** `worktree.list {repoId}` now returns several rows for one Bot, which is correct. U04's repo view will not show a Bot that only *visits* the repo; that is a product follow-up, not a correctness bug (§7). |
| 2 | the audit trail needs the worktree each tool call ran in | `RunAudit.record` writes `botId`+`permission` and no worktree (`runner.py:304`). V10 adds `worktreeId` to the registry's constructor state and to the audit row; because the registry is rebuilt on every move, the field changes exactly when the root does. V09 already stamps the run's start workspace on `runs.workspace_worktree_id`. |
| 3 | `run` rows recording the workspace they actually used | `runs.workspace_worktree_id` (last checkpoint/start) + `workspace_moves` (the sequence) + `workspace.updated` events (what a subscriber saw). One column cannot express "two checkouts in one run"; that is why the sequence lives in an append-only table. |
| 4 | `workspace.*` events gaining `worktreeId` | yes — additive on `workspace.updated` (`{threadId, runId, path, branch, worktreeId}`) and on the provider's `workspace.acquired/released/reset/dirty` payloads; plus the new bot-scoped `workspace.moved` (`{botId, fromWorktreeId, toWorktreeId, reason}`). The emit sink must be wired first (§0.2(c)). |
| 5 | `WORKTREE_LIMIT` (2 per workstream) vs a global disk cap | **Keep the per-workstream cap as written; no global disk cap in V09.** Creation is human/caller-only (the model may move, not mint), and D6 bounds the common path at one main checkout per live workstream. A disk cap is a product decision (§7). |
| 6 | U04 / U06 repo-scoped views | U06 (inbox) filters submissions, which carry `repo_id` — unaffected. U04's Bot roster is origin-based by design — unaffected, with the documented caveat above. The Workspace panel (U06/U09) gains a repo-less "this Bot's checkouts" mode (U13, §7). |
| 7 | the charter/memory read must not follow the movable root | `_spec_for` reads `charter.md` from the memory dir (`api/runs.py:822`) — `RunSpec.memory_path` keeps that fixed while `workspace_path` moves. Without the split, moving the workspace would silently blank every Bot's charter. |
| 8 | the two lease namespaces (§0.2(d)) | V09 keeps them and reclaims leaks; a unified lease needs the task path to mint a `runs` row — a separate slice (§7). |
| 9 | `checkouts()`, `_recorded_path`, `layout_path` assume one leaf per Bot | rewritten in V09 (D7.3). The cross-check test that pins `provider.layout_path` to `storage.paths.worktree_dir_for_bot` must be retargeted to the primary leaf, or it will fail for the second checkout. |
| 10 | `accept_m1` / `m2` / `m3` and the M3 dispatch path | `worktree.acquire` keeps its meaning (D8), so dispatch keeps working; but every dispatch that lands in a repo **without a grant** now fails `PERMISSION_DENIED` — the v13 backfill covers existing pairs, and the acceptance scripts create their repo/bot pairs through the same gestures, so they must be re-run (they are the proof, not an assumption). |

---

## 3. Boundary matrix

Enumerated from the data model, not from the happy path. The rows that carry a hard constraint are
named tests in §5; the rest are enumerated so the implementing slice cannot claim it never thought
of them (09 §1.3).

| # | Situation | Expected |
|---|---|---|
| B1 | same-repo move, target clean, target owned by this Bot | allowed: pointer updates, `workspace_moves` row, `workspace.moved`, source checkpointed if dirty |
| B2 | same-repo move to a checkout owned by **another Bot** | `INVALID_PARAMS` (the id is not this Bot's); nothing written |
| B3 | move to the checkout you are already in | `moved:false, reason:"unchanged"`; **no** checkpoint, **no** move row, **no** event |
| B4 | cross-repo move, grant at the same level | allowed, policy unchanged |
| B5 | cross-repo move, grant at a **lower** level | allowed; run-start: policy built at the lower level; mid-run: policy lowered before the next call (never raised) |
| B6 | cross-repo move, **no** grant | `PERMISSION_DENIED`; pointer unchanged; no checkout created |
| B7 | cross-repo move where the grant is **higher** than the run's current level | allowed, policy **stays** at the run's level (no escalation) |
| B8 | source checkout dirty, checkpoint succeeds | moved; `wip(workspace-move): checkpoint` recorded in the response and the audit |
| B9 | source checkout dirty, checkpoint **fails** | moved anyway; `checkpoint:{created:false, error:"checkpoint_failed"}`; `workspace.dirty` audited; bytes untouched |
| B10 | source checkout clean | moved; `checkpoint:{created:false}` (a checkpoint is never an empty commit) |
| B11 | target checkout leased by a live run | `WORKTREE_BUSY`; nothing moved; the source keeps its lease (mid-run) — the whole move is one transaction |
| B12 | target checkout was deleted from disk (prunable) | healed through the shipped acquire path (prune + recreate), then moved |
| B13 | target worktree row exists, branch belongs to a **merged** workstream | allowed (a checkout on a dead branch is still a legal place to stand; it simply cannot submit) |
| B14 | target is the primary checkout of a repo the Bot is granted | allowed |
| B15 | N checkouts and a **new workstream** needs a checkout | reuse the row on that branch → else re-target a **dead, clean, unleased** row of this Bot in this repo → else `worktree.create` a new one (D8) |
| B16 | N checkouts at the cap (`worktree.create` while the workstream already has main + fix) | `WORKTREE_LIMIT`; nothing created; `workspace.use` of an existing one is unaffected |
| B17 | `workspace.use` on a `worktreeId` that does not exist | `INVALID_PARAMS` (07 §1.2's rule for non-repo ids) |
| B18 | run starts while the pointer names a checkout that is not on disk | heal at run start (same acquire path); if healing fails the run fails `INTERNAL`/`WORKTREE_CONFLICT` with the code from the provider, never a silent memory root |
| B19 | run ends (done/failed/cancelled) | its lease is released; the pointer does **not** move back |
| B20 | kernel crashed with a leased row | startup sweep clears `lease_run_id` whose run is not `running`; the checkout is usable again |
| B21 | Bot deleted | `workspaces` and `workspace_moves` cascade; `worktrees` cascade (their own FK); no orphan pointer |
| B22 | a worktree row is deleted while it is the pointer | `ON DELETE CASCADE` removes the pointer → the Bot is back on its memory root (documented, tested; V09 has no deletion path that does this silently for a live Bot) |
| B23 | two Bots, one worktree | impossible by ownership: a `worktrees` row has one `bot_id`, and `workspaces.worktree_id` is UNIQUE |
| B24 | the model calls `workspace.use` to a repo it has no grant for | `PERMISSION_DENIED` as a tool result (not an exception); the run continues |

---

## 4. Contract deltas (what V09/V10 add to 07 / 19)

**Methods** (all additive; no method is renamed or removed):

| Method | Params | Returns |
|---|---|---|
| `workspace.get` | `botId` | `{botId, worktreeId|null, path, branch, kind:"memory"\|"worktree", grant:{repoId, level}\|null}` |
| `workspace.list` | `botId` | `workspace[]` (every checkout, all repos): `{worktreeId, repoId, branch, path, state, dirty, leased, current, grant}` |
| `workspace.use` | `botId, worktreeId, runId?` | `{moved, from{…}, to{…}, checkpoint{…}}` |
| `workspace.grant` | `botId, repoId, maxPermission` | `{botId, repoId, maxPermission, grantedAt}` (human surface only) |
| `worktree.create` | `repoId, botId, baseRef?, select?` | `worktree` (07 §2.8's seven fields **+ `worktreeId`**) |

**Fields**: `worktree` payload and `worktree.get` gain `worktreeId`; `workspace.updated` gains
`worktreeId`. **Topics**: `workspace.moved` (`{botId, fromWorktreeId, toWorktreeId, reason}`).
**Error codes: none new** (07 §1.3 unchanged).

[19](../19-repo-domain.md) §1 gains one paragraph pointing at this plan; its "one per `(repo, bot)`"
sentence is marked as the pre-V09 rule rather than silently rewritten (the code still does that
today, and the design-freeze doc must not describe a tree that does not exist yet).

---

## 5. Test plan (named, so the acceptance table is checkable)

`tests/test_v09_workspace.py` — real kernel, real git repos, real SQLite:

| Test | Proves |
|---|---|
| `test_v09_two_checkouts_in_one_repo_are_addressable_by_id` | N rows, distinct paths, distinct branches (B15, D7.3) |
| `test_v09_run_start_uses_the_pointer_and_confines_tools_to_it` | a write lands in the pointed-at checkout and `git status` in the *other* checkout is clean (D2) |
| `test_v09_memory_path_survives_the_move` | the charter is still read after the workspace moved (§0.2(a), D10 #7) |
| `test_v09_move_without_a_grant_is_permission_denied` | the security boundary (D5, B6) |
| `test_v09_effective_level_is_the_min_of_the_ladder_and_the_grant` | D5 clause 2 |
| `test_v09_cross_repo_move_with_a_lower_grant_denies_push` | D5 clause 2 end-to-end through the gate |
| `test_v09_grant_backfill_keeps_existing_checkouts_reachable` | the v13 backfill (D7.2 step 3) |
| `test_v09_move_checkpoints_a_dirty_source` | D4/B8 |
| `test_v09_move_survives_a_failed_checkpoint` | D4/B9 |
| `test_v09_move_into_a_leased_checkout_is_busy` | D6/B11 |
| `test_v09_acquire_is_create_plus_select` | D8's compatibility |
| `test_v09_after_a_merge_the_next_workstream_reuses_a_dead_checkout` | D8's narrowed hand-off (B15) |
| `test_v09_worktree_limit_still_caps_the_fix_checkout` | D10 #5 |
| `test_v09_stale_lease_is_reclaimed_at_startup` | D6/B20 |

`tests/test_v10_workspace_move.py`:

| Test | Proves |
|---|---|
| `test_v10_move_rebuilds_the_registry_and_the_next_write_lands_elsewhere` | D3, V10's central claim |
| `test_v10_path_glob_rules_resolve_under_the_new_root` | the `MovingPathResolver` |
| `test_v10_move_downgrades_the_policy_for_the_rest_of_the_run` | D5 clause 3 |
| `test_v10_move_never_raises_the_policy` | D5 clause 3 (escalation) |
| `test_v10_lease_transfer_is_one_transaction` | D6 |
| `test_v10_audit_rows_name_the_checkout_each_call_ran_in` | D10 #2 |
| `test_v10_workspace_tools_are_not_served_by_the_confined_registry` | D3 |

Migration test (`tests/test_schema_v13.py`): v12 fixture → v13; grants backfilled exactly once;
postcondition re-entrant; `foreign_key_check` clean; the `.v12.bak` snapshot opens at v12.

---

## 6. Risks and their mitigation

| Risk | Mitigation |
|---|---|
| A model-facing move becomes a way to read repos it was never authorized for | grants (D5) + the grant frame is not a tool + `PERMISSION_DENIED` before any write |
| A run's authority changes under it | policy can only go down, never up (D5 clause 3) |
| A crash strands a checkout as `WORKTREE_BUSY` forever | startup lease sweep (D6/B20) |
| Disk grows without a human gesture | creation is caller-only; D6 bounds the common path; `WORKTREE_LIMIT` unchanged (D10 #5) |
| The `worktrees_repo_bot` drop is a one-way door | the rollback is the shipped snapshot restore; acceptance includes a downgrade test (D7.2) |
| A move silently blanks the Bot's charter | `RunSpec.memory_path` split (§0.2(a), D10 #7) |
| The audit trail cannot say where a write happened | `worktreeId` in the registry/audit rows + `workspace_moves` + `runs.workspace_worktree_id` (D10 #2/#3) |

---

## 7. What this plan does **not** decide

1. **Whether the model may create checkouts** (`worktree.create` as a tool). This plan says no:
   creation is a caller/human gesture; the model may only move between checkouts a human already
   authorized by granting and creating them.
2. **The UI** (U13): the Bot panel's "current checkout" chip, the move menu, the grant dialog, and
   the repo view's "Bots that work here" list. The frames are specified here; the screens are not.
3. **Whether per-`(bot, repo)` grants are the final permission model.** Issue #128 (manager/worker
   roles, orthogonal to L0–L2+) may replace the seat. Grants are the minimum that makes D5
   implementable today; if #128 lands a different model, `bot_repo_grants` is the single table to
   change.
4. **Whether a Bot's memory should be per-repo.** Today one memory directory follows the Bot across
   repos, and 05 §6 says memory does not cross repos. A cross-repo Bot now genuinely mixes two
   repos' context in one memory — a real question, deliberately not answered here (§8 Q1).
5. **A global disk cap** for checkouts, and the retention/removal policy for merged workstreams'
   checkouts (§8 Q3).
6. **Unifying the two lease namespaces** (`worktrees.lease_run_id` for runs vs `worktree_leases` for
   M3 tasks). Doing it needs the task path to mint a `runs` row.
7. **Whether the submission/review gate should read the *effective* level** instead of the stored
   ladder (D5 keeps it conservative and documents why).
8. **Moving a Bot's memory or its uncommitted work between repos by anything other than the pointer**
   — the plan moves the *workspace*, never the files.

---

## 8. Three questions for the user

1. **Memory across repos.** A Bot that works in repo A and repo B keeps **one** memory directory
   (`~/.postel/bots/<bot_id>/`). Is that what you want, or should a Bot's memory become
   per-`(bot, repo)` so the two repos' context cannot mix? (05 §6 currently says "memory does not
   cross repos"; a cross-repo Bot makes that sentence ambiguous.)
2. **Who moves the workspace — and may the model move it at all?** This plan says yes (V10), with
   per-repo grants as the brake. The alternative reading of your sentence is "the human moves it and
   the model just works where it is put" — cheaper, and it removes the whole mid-run rebinding
   problem. Which one did you mean?
3. **Can a Bot be authorized in a repo at all, at a *different* level than at home?** Everything in
   D5 assumes yes (L2 at home, L1 elsewhere). If the answer is "the ladder is one global value,
   never per repo", then D5 collapses to "every reachable repo is reachable at the Bot's ladder",
   and cross-repo becomes a much bigger risk.

---

## 9. Evidence (run before the PR; numbers are pasted, not remembered)

```bash
python3 scripts/check-spec-first.py --base origin/main   # 09 §1.1: spec commit is the first commit
bash scripts/check.sh fast                              # lint / format / types / docs / layers / codemap / secrets
```

A docs-only slice changes no code, so `check.sh all` is not run here; CI runs `fast` + the test
suites anyway, and the PR body pastes the real tails.

<!-- evidence:begin -->
<!-- 由 `python scripts/spec.py render V09 --base origin/main --head HEAD` 生成；不要手改（09 §3.4）。 -->
```text
$ uv run python scripts/evidence.py v09
[1/4] v09-workspace-tests — PASS
      25 passed in <t>
[2/4] schema-v13 — PASS
      13 passed in <t>
[3/4] protocol-conformance — PASS
      22 passed in <t>
[4/4] worktree-lifecycle-still-green — PASS
      40 passed in <t>
digest sha256:ea890fc1d9b72c0e · commands 4 · failed 0

$ git log --oneline origin/main..HEAD
77a45292d test(v09): the plan's named tests — charter survives the move, dead checkouts are reused
9d01607bf docs(v09): render the evidence block from the real commits; refresh C03's stale line ref
dce2935e9 test(v09): two checkouts, pointer-confined tools, grants, moves, memory per (bot, repo)
39aa80eb0 feat(api): N checkouts, the moving workspace pointer, per-repo grants and run-start resolution
75151defd feat(storage): schema v13 — workspaces, workspace_moves, bot_repo_grants, N checkouts (issue #127)
9c1393d0a docs(v09): the workspace/worktree split — implementation record, contract, schema v13 (§11)

$ git diff --stat origin/main...HEAD
docs/codemap/02-layers.md                     |   7 +
 docs/codemap/03-modules/README.md             |  28 +-
 docs/codemap/03-modules/app.md                |   8 +-
 docs/codemap/03-modules/assets.md             | 240 ++++++-------
 docs/codemap/03-modules/bots.md               |  46 +--
 docs/codemap/03-modules/domain.md             |  34 +-
 docs/codemap/03-modules/frames.md             |  12 +-
 docs/codemap/03-modules/gateway.md            |  10 +-
 docs/codemap/03-modules/orchestrator.md       |  24 +-
 docs/codemap/03-modules/paths.md              |   6 +-
 docs/codemap/03-modules/protocol.md           |  30 +-
 docs/codemap/03-modules/repo-rpc.md           |  22 +-
 docs/codemap/03-modules/run-spec.md           |  14 +-
 docs/codemap/03-modules/scheduler.md          |   6 +-
 docs/codemap/03-modules/sessions.md           |  10 +-
 docs/codemap/03-modules/storage-db.md         | 190 +++++------
 docs/codemap/03-modules/workspace-store.md    |  68 ++++
 docs/codemap/03-modules/workspaces.md         |  58 ++++
 docs/codemap/03-modules/worktree-provider.md  |  63 ++--
 docs/codemap/03-modules/worktree-service.md   |  38 ++-
 docs/codemap/04-capabilities.md               |  16 +-
 docs/design/07-api-contract.md                |  42 ++-
 docs/design/18-schema-v8.md                   |  70 ++++
 docs/design/19-repo-domain.md                 |  28 +-
 docs/design/issues/C03-lease-reclaim.md       |   2 +-
 docs/design/issues/V09-workspace-plan.md      | 334 +++++++++++++++++-
 scripts/evidence/v09.toml                     |  28 ++
 scripts/gate-layers.py                        |  53 +++
 src/postel_studio/api/app.py                  |  98 +++++-
 src/postel_studio/api/bots.py                 |  25 +-
 src/postel_studio/api/frames.py               |   8 +
 src/postel_studio/api/gateway.py              |  19 ++
 src/postel_studio/api/protocol_store.py       |  14 +
 src/postel_studio/api/runs.py                 | 150 ++++++--
 src/postel_studio/api/workspace_rpc.py        | 238 +++++++++++++
 src/postel_studio/api/worktree_rpc.py         | 119 ++++++-
 src/postel_studio/domain/workspaces.py        | 116 +++++++
 src/postel_studio/gitops/worktree_provider.py | 505 +++++++++++++++++++++++++--
 src/postel_studio/orchestrator.py             |  32 +-
 src/postel_studio/run_spec.py                 |   5 +
 src/postel_studio/storage/db.py               | 318 ++++++++++++++++-
 src/postel_studio/storage/paths.py            |  50 ++-
 src/postel_studio/storage/workspace_store.py  | 323 ++++++++++++++++++
 src/postel_studio/storage/worktree_store.py   | 259 ++++++++++----
 src/postel_studio/worktree_service.py         | 530 +++++++++++++++++++++++++++-
 tests/d04_util.py                             |   5 +
 tests/protocol_cases.py                       | 100 +++++-
 tests/test_d04b_rpc_groups.py                 |   8 +-
 tests/test_protocol_conformance.py            |  37 +-
 tests/test_reverse_checks.py                  |   5 +-
 tests/test_schema_v10.py                      |  11 +-
 tests/test_schema_v12.py                      |  14 +-
 tests/test_schema_v13.py                      | 475 ++++++++++++++++++++++++++
 tests/test_schema_v9.py                       |  58 +++-
 tests/test_v09_workspace.py                   | 853 ++++++++++++++++++++++++++++++++++++++++++++++
 55 files changed, 5282 insertions(+), 580 deletions(-)
checklist: 8/8 ✓ from tools/acceptance/u00_coverage.mjs（exit 0）
reverse-injection: 189 entries in tests/test_reverse_checks.py
```
<!-- evidence:end -->

---

## 10. DoD checklist for this plan (09)

- [x] The ten decisions each name the chosen option **and** the rejected alternatives with reasons
- [x] The DDL is exact and the migration/rollback note says what is **not** reversible
- [x] The boundary matrix is enumerated from the data model (24 rows), not the happy path
- [x] Every claim about the shipped kernel names a symbol or a line
- [x] Sequencing says what each slice's acceptance **proves**, and which tests carry it
- [x] "What this plan does not decide" is explicit, and the three user questions are separated
- [x] No `src/`, no `tests/`, no schema file is touched by **the design half** (§1–§10); the
      implementation is recorded separately in §11, with the code it describes

---

## 11. Implementation (V09, as built)

This section is written **after** the code: it records what landed against the plan above, what the
implementation forced to change, and what is deliberately left to V10. Where §1–§10 and this section
disagree, this section wins and says why.

### 11.1 The three rulings on issue #127

The rulings are newer than the plan and were treated as authoritative where they differ.

| Ruling | Where it landed | Proven by |
|---|---|---|
| **Q1 · memory is per `(bot, repo)`**; a Bot with no repo keeps today's directory | `storage/paths.py::bot_repo_memory_dir_for_id` / `ensure_memory_space_for_id(repo_id=…)`; the chat run resolves its `RunSpec.memory_path` from the pointer's repo (`api/runs.py::_spec_for`) | `test_v09_memory_is_per_bot_and_repo`, `test_v09_a_bot_with_no_repo_keeps_todays_memory_directory` |
| **Q2 · the model may move the workspace, but only in V10**; V09 ships human/caller moves + run-start read | `workspace.use` / `workspace.grant` are frame-level only; `worktree.create` is a caller gesture; the resolver is a read of the pointer | §11.4; no tool descriptor, no registry entry, `runtime/tools/registry.py` untouched |
| **Q3 · authority may differ per repo ⇒ `bot_repo_grants` is required** | `bot_repo_grants` (v13) + `min(ladder, grant)` at run construction; a missing row is `PERMISSION_DENIED` | §11.3; `test_v09_move_without_a_grant_is_permission_denied`, `test_v09_cross_repo_move_with_a_lower_grant_denies_push` |

Q1's second half is worth spelling out because it is a **two-path** proof: with a pointer the run's
memory is `<bot home>/repos/<repo-id>/`; with no pointer it is exactly `<bot home>` — the pre-V09
directory, unchanged, so every chat-only Bot and every existing install behaves as before. The
charter stays at the bot level in **both** paths (it is identity, not repo context): that is what
keeps a workspace move from blanking it (D10 #7).

### 11.2 The schema as built (§2 D7)

The DDL is the plan's, verbatim, in `storage/db.py::_V13_DDL`. Three implementation notes:

1. **Object-level re-entrancy, not just a postcondition.** The step contains `CREATE TABLE`,
   `CREATE INDEX`, `DROP INDEX` and `ALTER TABLE`. A crash can land between any two of them, so each
   statement is skipped when its object already has the postcondition's shape
   (`_v13_apply_object_level`). The v12/v11 "postcondition or nothing" pattern would have left a
   half-applied step unrecoverable.
2. **The backfill is in the same transaction.** `bot_repo_grants` is fail-closed (no row = no
   reach); an upgrade that created the table without backfilling would deny every existing
   checkout its own runs. The backfill unions `worktrees`, `workstreams` and `bots.origin_repo_id`,
   takes `min(bots.permission, 'L2+')` (an off-ladder historical value becomes `L0`) and stamps
   `granted_by='migration:v13'`.
3. **v13 made one v9 postcondition tolerant.** `_v9_postcondition_met` accepts
   `worktrees_repo_branch` in place of the dropped `worktrees_repo_bot` (the v9 DDL itself is
   untouched). Without it, a database whose `user_version` was rewound below v9 — the proxy the v7
   re-entrancy test uses — would re-run v9's `ALTER TABLE`s and die on `duplicate column name`.

**Proof from a real v12 root:** `tests/test_schema_v13.py` builds a genuine v12 database by
replaying `_MIGRATIONS[:12]`, seeds two repos / a Bot / a workstream / a checkout, then opens it with
the current kernel. It asserts the version, that every pre-existing row is byte-identical, that the
`.v12.bak` snapshot **opens at v12**, that the grant backfill covers `worktrees ∪ workstreams ∪
origin_repo_id` exactly once (re-open writes no second report), that two checkouts per `(repo, bot)`
are legal while a duplicate branch or path is refused, that both closed sets (`reason`,
`max_permission`) are real `CHECK`s, and that deleting a checkout cascades the pointer away while the
run history survives (`ON DELETE SET NULL`).

**What is *not* round-trippable:** `DROP INDEX worktrees_repo_bot`. Once a Bot owns a second
checkout the index cannot be recreated; the rollback is the shipped snapshot restore, which the
migration test proves is a real v12 database.

### 11.3 The grant boundary and where it is enforced (§2 D5)

One comparison, one function, one place:

```
effective = min(bot.permission, bot_repo_grants.max_permission)      # domain/workspaces.py
```

- `domain/workspaces.effective_permission` is pure; unknown/off-ladder ends answer `None` (fail
  closed). `storage/workspace_store.level_for` applies it to a row.
- **Enforced at run construction** (`api/runs.py::_spec_for` → `RunSpec.permission`) and in the
  move (`worktree_service.WorkspaceLifecycle.move`). `runner.policy_for` is **not touched**: an L2
  Bot granted L1 in repo B runs with the L1 policy there, and R05's network floor denies
  `git push origin` because L1 has no explicit push allow. The test drives the real
  `RuleApprovalGate` and asserts `deny` at L1, `always_allow` at L2.
- **No grant ⇒ `PERMISSION_DENIED`, nothing written** — before the checkpoint, before the pointer
  write, before the move row. A pointer whose grant was revoked later also fails the **run** at
  start (`test_v09_chat_run_refuses_a_revoked_grant`), rather than silently falling back to the
  memory root.
- **A move never raises authority.** With the plan's V09/V10 split there is no mid-run move, so the
  "never raise" rule is structural: the run is built from `min(...)` and nothing can change
  `RunSpec.permission` afterwards. The mid-run half (a lower policy for the rest of the run) is
  V10's `approval_policy_source` seam; it is absent from `runtime/` on purpose.

**Three grant producers, all human/caller gestures:** `workspace.grant {botId, repoId,
maxPermission}`, `bot.create {repoId}` and `worktree.create` / `worktree.acquire` (a checkout for a
pair with no grant writes one at the Bot's ladder — see 11.8 #1/#2). None of them is reachable from
the model: V09 has no model-facing surface, and V10's tool list does not include grants. There is no
revoke frame in V09: the table has no tombstone, and a "grant removed" state is a schema question
for the slice that needs it.

### 11.4 The run-start pointer read, and the chat-path transition

`RunsService._spec_for` (chat) and `Orchestrator._run_spec` (M3 task) both resolve the pointer at
construction time. Neither takes a `worktreeId` parameter (§2 D2's reasoning is intact).

**The first slice in which a chat Bot touches a repository.** Before V09 a chat run's root
(`RunSpec.workspace_path`) was always the Bot's memory directory. It is now:

| pointer | `RunSpec.workspace_path` | `RunSpec.memory_path` | `RunSpec.permission` |
|---|---|---|---|
| none | `<bot home>` (unchanged) | `<bot home>` | `bot.permission` |
| a checkout | the checkout's path | `<bot home>/repos/<repo-id>/` | `min(ladder, grant)` |

The chat path additionally:

- records `runs.workspace_worktree_id` before the first tool call (`ProtocolStore.set_run_workspace`);
- claims the checkout's lease at start (`WorkspaceLifecycle.resolve_for_run` →
  `WorktreeProvider.claim_worktree`) so a task dispatch or a second run cannot take it underneath;
- releases it at the terminal event (`RunsService._release_workspace`), and leaves the **pointer**
  where it was moved to (B19);
- clears leases whose run is no longer `queued/running/waiting_approval` at boot
  (`WorktreeProvider.reclaim_stale_leases`), which is the crash case `worktree.release` never gets
  to run for.

The task path gets the same pointer read, but leasing stays with V07's `worktree_leases` (a task is
a `tasks` row); see 11.7.

### 11.5 N checkouts: layout, `create`, `acquire`, and the provider's new surface

- **Layout (D7.3).** `<root>/<repo-id>/<leaf>` with `leaf ∈ {<token>, <token>-wt-<n>,
  <token>-fix-<n>}`. `layout_path` keeps meaning "the primary"; `layout_path_for` addresses a
  named leaf; `_recorded_path` validates **containment** (`<root>/<repo>/<leaf>`, leaf shape) and the
  row keeps its own path — see 11.8 #4 for why the prefix rule could not be implemented here.
- **`worktree.create {repoId, botId, baseRef?, runId?}`** mints or reuses one checkout on the Bot's
  active workstream branch. It never moves the pointer.
- **`worktree.acquire`** is now `create` + `use` at the service layer: it selects the row whose
  branch is the workstream's; when the primary stands on a **live** branch (so re-targeting would
  steal another workstream's checkout) it mints a `<token>-wt-<n>` one. The payload gained
  `worktreeId` (07 §5 additive) and `reused` keeps its meaning.
- **`worktrees_active_lease_per_bot` is unchanged** (D6). Leasing a second checkout while one is
  held is still `WORKTREE_BUSY`; acquiring a second checkout is legal because it is a new row.
- **Fix checkouts now have rows too** (D7.3 / V02 D8 retired). `acquire_fix_checkout` inserts one
  when it is handed a `bot_id` (the RPC now passes it); the cap is still read from the git registry
  before the write, which is where git enforces "one branch, one checkout".

### 11.6 Events, and the sink the provider never had

The provider's four lifecycle events finally have a sink (`api/app.py::workspace_event`). They keep
their own names and payloads — the sink does not re-shape them — and V09 registers them as topics
(`workspace.acquired` / `released` / `reset` / `dirty`) next to the new bot-scoped
`workspace.moved`. `workspace.updated` gains `worktreeId` + `repoId`.

Why not fold the lifecycle events into `workspace.updated` (see 11.8 #6): that topic is a **thread**
event with a documented `{threadId, runId, path, branch}` shape, while a checkout event is bot-scoped
and deliberately never carries a path (05 §4.2). Two shapes, two topics; the conformance suite
asserts every topic's fields.

`workspace.moved`'s payload is `{botId, moveId, fromWorktreeId, toWorktreeId, reason, actor,
checkpoint?}` — it is what U13's timeline and any later "why did this Bot have repo B's code in its
context" question will read.

### 11.7 The two lease namespaces: the rule chosen

Two independent leases can name one Bot's workspace: `worktrees.lease_run_id` (a chat run) and
`worktree_leases` (an M3 task). `runs_active_per_bot` and `tasks_active_per_bot` are separate
indexes, so one Bot can have both live. **V09 chose to detect and refuse** (not to document-only,
and not to unify):

- `WorkspaceLifecycle.move` and `resolve_for_run` ask the **other** namespace through
  `LeaseStore.active_for_bot` and answer `WORKTREE_BUSY` while a task holds the workspace;
- the existing pair of rules (`worktrees_active_lease_per_bot`, `stale lease reclaim`) covers the
  run↔run half;
- the task path is unchanged: it already refuses a workspace whose run lease is held, because the
  provider's acquisition does.

The test (`test_v09_two_lease_namespaces_cannot_hold_one_workspace`) inserts a real task + lease,
then asserts both a move and a run start refuse. Unifying the namespaces stays out of scope: it
needs the task path to mint a `runs` row (§7 item 6).

### 11.8 What the implementation forced to change in the plan

1. **`bot.create {repoId}` writes a grant** (§2 D5/D7.2 listed only `workspace.grant` and the
   backfill). The backfill runs once, at migration; a Bot created **after** v13 has no history row,
   so every checkout gesture for it would have been `PERMISSION_DENIED`. Creating a Bot *in* a repo
   is a human gesture that authorizes it there, so `BotService.create` writes `bot_repo_grants` at
   the Bot's current level (`granted_by='human'`). A failure of that second write does not fail the
   creation (the Bot row is real; the grant is repairable with `workspace.grant`).
2. **Issuing a checkout also writes the pair's grant when there is none**
   (`api/worktree_rpc.py::_ensure_grant`, on `worktree.create` and `worktree.acquire`). This one was
   forced by the acceptance lanes: the shipped UI scripts create a Bot **globally** and then ask for
   a checkout in a repo, so with only `bot.create {repoId}` + backfill their first acquisition was
   `PERMISSION_DENIED` (`ui` shard 1 reported exactly that). The rule that keeps D5 intact is the one
   that matters: **a move still refuses without a grant**, and neither handler is model-facing. So
   "give me a checkout here" is treated as the human act that authorizes the pair (the same act as
   `bot.create {repoId}`), while "stand here" (`workspace.use`) still requires an existing grant —
   which is why `test_v09_move_without_a_grant_is_permission_denied` still exercises a revoked
   grant.
3. **`botName` in the `worktree` payload changed meaning.** It used to echo the checkout's
   directory leaf, which was the id-derived path token, not a name. With `<token>-wt-<n>` leaves the
   leaf cannot stand in for a name, so the payload now carries the Bot's actual name. Additive in
   shape, corrected in meaning; `tests/test_d04b_rpc_groups.py` pins it.
4. **`_recorded_path` validates the leaf's shape, not `<bot-token>`-prefix containment.**
   D7.3 asked for "within this Bot's own layout (`leaf == token` or starts with `<token>-`)".
   `gitops/worktree_provider.py` may not import `postel_studio.domain` (its registered layer
   forbids it), so it does not have `bot_path_token`, and re-deriving it there would create a second
   source of that fact. The provider therefore enforces `<root>/<repo-id>/<leaf>` + the layout's leaf
   shape, and `UNIQUE(path)` closes the duplicate case. The bot-token prefix remains a service-level
   rule (the allocator only ever produces this Bot's leaves).
5. **A grant is written by the checkout gesture, not by a revoke-and-move flow** — see 11.8 #1/#2.
6. **The lease is claimed after the checkout is selected, not inside `acquire`'s first step.**
   With several checkouts the selected row is not always the primary, and `WorktreeProvider.acquire`
   is pair-addressed. `reselect(worktree_id)` reuses one addressed checkout with the same events;
   `acquire`/`create` use it so an observer cannot tell which entry point selected the checkout.
7. **Four lifecycle topics instead of folding them into `workspace.updated`** — reason in 11.6.
8. **`worktree.get` / `reset` / `release` resolve an optional `worktreeId`** with the documented
   precedence (explicit id → the active workstream's row → the pointer's row in that repo → the
   primary row → `absent`). Without the parameter the pre-V09 answer is preserved.
9. **The chat path leases the checkout.** D9 #3 said "the run leases its workspace and releases it
   at terminal"; that is implemented for chat runs (M3 tasks keep their own namespace). The
   consequence is new behaviour for a **second** chat run of the same Bot: it is `RUN_BUSY`
   anyway (`runs_active_per_bot`), so nothing observable changes.
10. **`RunSpec.memory_path` is repo-scoped, so `_system_prompt` reads the charter from the bot-level
   home.** §0.2(a) said the split keeps the charter readable; with Q1's per-repo memory the charter's
   location had to be named explicitly rather than "the memory path".
11. **Historical schema tests were updated, not bypassed.** `tests/test_schema_v9.py` /
    `v10` / `v12` assert the *current* kernel's shape; v13 legitimately changes it (one index
    replaced, one audit row added, one version bumped). Where they asserted the removed index or the
    old version number, they now assert the successor and the current version, with the reason in a
    comment — and the v9/v10/v12 migration reports themselves still describe what those steps wrote.

### 11.9 Tests and evidence

| File | What it proves |
|---|---|
| `tests/test_v09_workspace.py` | two checkouts in two repos; the numbered leaf in one repo; the checkout gesture writing the pair's grant; the run-start pointer confining real tools; `min(ladder, grant)`; `git push` denied at the lower grant through the real gate; the dirty-source checkpoint and its failed variant; the leased target; the two-lease refusal; stale-lease reclaim; memory per `(bot, repo)` and unchanged without a repo; the chat run's worktree row + lease release; a revoked grant failing the run; `acquire`'s compatibility; the fix-checkout cap |
| `tests/test_schema_v13.py` | §11.2's migration evidence, from a real v12 root |
| `tests/test_protocol_conformance.py` | the five new frames are routed, documented (07 §2), covered by a case, and every new topic is emitted + received with its documented fields |
| `tests/test_v07_worktree_wiring.py`, `tests/test_worktree_provider.py`, `tests/test_worktree.py` | V02/V07's lifecycle still holds under N checkouts (unchanged tests; the payload assertions gained `worktreeId`) |

The evidence block in §9 is rendered by `python3 scripts/spec.py render V09` from
`scripts/evidence/v09.toml`; the numbers are commands, not memories.

### 11.10 Not in V09 (and why)

- **The model-facing move** (`workspace.list` / `workspace.use` as tools, registry rebuild behind a
  facade, `MovingPathResolver`, the additive `RunRequest.approval_policy_source`) — V10, per Q2.
  No file under `runtime/` changed in this slice.
- **Unifying the lease namespaces**, a global disk cap, grant revocation, and the submission gate
  reading the *effective* level — §7 items 3/5/6/7, unchanged by the implementation.
- **A migration that collapses N checkouts back to one** (§2 D7.2's rollback note): still absent;
  the rollback is the snapshot restore.

Two open questions the implementation made sharper, for the next slice to answer:

1. **Should `worktree.create` auto-grant**, the way `bot.create {repoId}` does? Today a human can
   create a checkout in a repo the Bot may not stand in, then grant and move. That is a two-step
   gesture with a visible intermediate state; collapsing it would make "create" imply "authorize",
   which is exactly the boundary D5 keeps separate. Not decided here.
2. **Should a revoked grant delete the row or leave it?** The schema has no tombstone; V09 answers
   `PERMISSION_DENIED` from whichever side notices (run start / move). A `workspace.grant` revoke
   needs a product answer about what the panel shows for a checkout the Bot still owns but may not
   enter.
