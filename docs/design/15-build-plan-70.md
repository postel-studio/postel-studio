# 15 · Build plan: 70–80% of the complete product

**Status:** build plan, 2026-11-30. **Goal:** a single-user, locally installed Postel Studio that is
70–80% of the complete product — not a demo, not a prototype. This document is the execution
contract for the next phase: it fixes the target, the architecture the plan assumes, the slice
breakdown and the dependency DAG. It supersedes the fork plan in [13](13-rakazo-protocol.md) and the
"small diff" line budget in `04 §1`.

**Fixed input from review (2026-11-30):**

1. The native agent runtime **ports Rakazo's design** (behaviour, contracts, event model, tool and
   approval semantics), implemented in Python. Verbatim code only with Apache-2.0 attribution.
2. The git platform is an **adapter**: GitHub adapter → Postel's own normalized remote protocol
   (compatibility layer) → the app. Gitee / GitCode are later adapters on the same seam.
3. The `src/` ≤ 1000-line / ≤ 12-file budget is **retired** (`04 §1`).
4. ACP is deleted and rewritten onto the native runtime.
5. Comment markers and deleted-Bot handling follow [14](14-agent-comment-markers.md).
6. This plan is the "what to build in which order"; each slice still gets its own issue + DoD.

> **A03 note (2026-11-30):** every "ACP is deleted / removed" line below is a **plan step**, and
> A01 (`e03152c`) executed it — read those lines as the plan's own wording plus the status notes
> added in §3.3 and §4 E2, not as a description of an ACP path that still runs.

---

## 1. Definition: what 70–80% means

Percentages are not lines of code. A capability counts only when a user can do it end to end on a
clean install, with tests, and it survives restart.

### 1.1 Must work (the 70–80%)

| Area | Acceptance |
|---|---|
| Install & run | `uvx postel-studio` (or `uv run`) starts the loopback app; settings, data and logs live under the app home; clean uninstall/backup documented |
| Accounts & remote | connect GitHub with a local token; bind a remote repo; read tree/README/commits/branches/PRs/issues; post comments and PRs from the app; token stored locally, never logged |
| Chat-first shell | three rail sections (Bots in folders / 群聊 / 仓库); folders collapse, rows drag and reorder; Bot, group and repo-Bots-tab chats; streaming replies; stop button; message history after restart |
| Bots | create/edit/delete (tombstone), model + tools + approval settings, folders, mentions; deleted Bots remain readable in history |
| Native runtime | model provider, turn loop, streaming events, tool calls in a worktree, permission/approval gate, sessions/transcripts persisted, interrupt/retry, usage accounting; no ACP code path remains |
| Repos & worktrees | bind repo, acquire/release/reset a Bot worktree (dirty/WIP handling), branch allocation, per-Bot workstreams |
| Submissions & review | Bot produces a candidate/submission; review rounds with comments; review policy (manual/assisted/auto); maintainer integrates to main ff-only; rejected work returns to the Bot |
| Remote write path | Bot comments are posted through the user's account with invisible `<postel-…>` markers; mentions render only inside the app; deleted-Bot markers degrade safely |
| Repo views | Code (tree/README/commits/branches), Pull requests, Issues, Actions, Projects, Security and quality, Insights: real data or honest empty/error states |
| Settings | model/provider, approvals, repositories, memory/workspace, appearance; centered dialogs from the prototype |
| **UI parity (hard gate)** | **the prototype is the acceptance baseline:** every screen, state, dialog, menu, empty/error state, animation and interaction in `prototype/postel-studio-proto-v3.html` exists in the real app, on real data, with the same layout/spacing/typography; no placeholder pages and no "coming soon"; each state has a scripted browser check + screenshot parity |
| Quality | `check.sh all` green, browser acceptance for every user path, docs/codemap current, marker/token trust tested |

### 1.2 Explicitly out of this phase (the remaining 20–30%)

Routines scheduler, third-party integrations/messaging/calls, multi-space/orgs/billing, mobile and
desktop shells, non-GitHub adapters in production, cloud computers/sandboxes, marketplace/plugins,
i18n, auto-update, always-on sessions across reboots. They must not block the 70–80% path; the
architecture keeps their seams (adapters, event topics, capability flags).

---

## 2. Locked decisions

| # | Decision | Consequences |
|---|---|---|
| D24 | Native runtime is a **port of Rakazo's design** to Python (contracts, events, tool loop, sessions, approvals) | We own the implementation and tests; no Node/Pi dependency; the port map is §3.1; verbatim code carries Apache-2.0 headers + NOTICE |
| D25 | Remote platforms are reached through **PRP**: GitHub adapter → compat layer → app; a built-in loopback **MCP server** exposes git operations to the runtime/external clients; GitHub uses account OAuth + vault tokens | App never calls GitHub directly; adapters normalise types/errors/pagination; MCP is the tool seam; Gitee/GitCode are new adapters + conformance suite |
| D26 | `src/` line/file budget **retired**; reviewability is the only size rule | Slices may be large when cohesive; the DoD still requires one visible result, test mapping, evidence and a reviewable diff |
| D27 | Markers `<postel-b-ULID>` / `<postel-m-ULID>` in raw bodies; deleted Bots keep tombstones | See [14](14-agent-comment-markers.md); markers never render on GitHub, trust is scoped to integration-created comments |
| D28 | 70–80% completion is defined by §1.1 and gated at M5; no feature without a browser-acceptance path counts | Scope changes require amending §1.1, not redefining "80%" after the fact |
| D29 | **The prototype is the UI acceptance baseline, at 100% parity** (user directive after sign-off). Every screen, state, dialog, menu, empty/error state, animation and interaction in `prototype/postel-studio-proto-v3.html` must exist and work on real data | U09 grows from "screenshot parity" into a per-screen/per-state checklist; U01–U08 cannot close with placeholders; M4/M5 gates fail on any prototype state that is missing or inert; deviations need explicit sign-off, not reviewer taste |

---

## 3. Architecture the plan assumes

### 3.1 Native runtime — port map

| Rakazo source (design + code shape) | Python target | Disposition |
|---|---|---|
| `packages/adapter-kit/src/interfaces.ts` (`AgentRuntime`, `AgentRuntimeEvent`) | `runtime/contracts.py`, `runtime/events.py` | port contract; async iterator + abort |
| `packages/adapter-kit/src/types.ts` (event union) | `runtime/events.py` (text/thinking/turn/tool/ask/usage/checkpoint/subagent/done) | port fields; add run/thread ids |
| `packages/adapters/src/runtime/pi/*` (loop, session, model call, tools) | `runtime/loop.py`, `runtime/providers/`, `runtime/tools/`, `runtime/session.py` | reimplement loop; no Pi dependency |
| `packages/adapters/src/runtime/pi/session` + transcript/history | `runtime/transcript.py` | port storage shape (JSONL + DB index) |
| Tool definitions, deferred `use_tool`, tool schemas | `runtime/tools/registry.py`, `runtime/tools/worktree.py` | port schema conventions; local worktree tools |
| `packages/core/src/runs/action-approval.ts` and approval contracts | `runtime/approvals.py` + permission gate | port semantics (`never/auto/ask`, rule effects) |
| `packages/contracts/.../realtime` event names (`run.*`, `thread.message.*`, `agent.tool.*`) | protocol events (`07` addendum) | port naming; single-user subset |
| `docs/run-execution.md` leases/fences/drain | `scheduler/runs.py` | simplify: one process, transactional claim, no leases; keep run states/checkpoints for parity |
| Model catalog / provider registry | `runtime/models.py` | OpenAI-compatible + DeepSeek first; capability flags |
| Computers / sandbox providers / home snapshots / takeover | — | **not ported**; replaced by local git worktree provider |

Module shape: `runtime/{contracts,events,loop,providers,tools,session,transcript,approvals,usage}.py`,
`scheduler/runs.py`. Acceptance: a fake provider streams text/thinking/tool/usage events; a tool call
runs in a worktree behind the permission gate; interrupt stops within one turn; transcript reload
resumes a session; no `acp` import remains.

### 3.2 Remote platform compatibility layer (PRP)

```
app core  ──RPC──▶  Postel services  ──PRP──▶  adapters  ──HTTPS──▶  GitHub
                                      ├─ local git adapter (offline)
                                      └─ future Gitee / GitCode adapters
```

PRP is a **normalised domain protocol**, not a mirror of the GitHub API:

- Types: `RepoRef`, `Ref`, `TreeEntry`, `CommitSummary`, `Readme`, `PullRequest`, `Review`, `Issue`,
  `Comment`, `Actor`, `Page<T>`, `Capability`.
- Operations (read): `getRepo`, `listBranches`, `getTree`, `getFile`, `getReadme`, `listCommits`,
  `listPullRequests`, `getPullRequest`, `listComments`, `listIssues`, `getIssue`.
- Operations (write): `postComment`, `createPullRequest`, `submitReview` (capability-gated).
- Errors normalize to `auth | forbidden | not-found | conflict | rate-limited | network | platform`;
  retries only for idempotent reads / rate-limited writes; pagination is adapter-owned.
- Comment envelope: adapter returns **raw body + platform comment id + author**; the compat layer
  parses/serialises markers (14) and only trusts comments recorded by our integration. Local adapter
  keeps the same shape with no markers.
- Auth: PAT first (device flow later); local secret store (OS keyring or encrypted file), minimal
  scopes, redaction in logs. Token never crosses into the UI or docs.
- Caching/limits: ETag/If-None-Match for reads, per-adapter rate-limit budget, one retry budget per
  request, no unbounded fan-out.
- Capability flags per adapter so UI can hide unsupported tabs (e.g., Actions on a platform without
  it) instead of faking data.
- Conformance suite: the fake adapter and GitHub adapter pass the same contract tests; a new adapter
  is done when it passes them.

### 3.3 ACP removal

1. Inventory: every `acp` import, config key, fake harness, acceptance script and doc reference.
2. Replace the ACP client/session factory with the native runtime (`runtime/loop.py`); keep external
   protocol compatibility only where it is still a documented surface (none planned).
3. Rewrite M2/M3 acceptance scripts to drive the native runtime; replace fake ACP with the fake model
   provider fixture.
4. Remove dead docs/codemap entries; grep gate must be clean (`grep -ri '\bacp\b' src tests tools docs`
   shows only historical design notes).
5. Reverse checks: a test proves no ACP import and that a session cannot be created through it.

**Status (2026-11-30):** 1 and 2 are done by A01 (`e03152c`); 3 is A02 (in flight); 4 and 5 are
A03, which is this document's own sweep — it closes the doc half of 4 and leaves the code half to
A02 (`scripts/accept_*.py`, `tools/acceptance/`). The re-runnable form of 4 lives in the
[A03 spec §4](issues/A03-acp-doc-sweep.md).

### 3.4 Data model (schema v8+)

Single-user SQLite; one migration chain with backup/restore:

- runtime: `threads`, `messages`, `events`, `runs`, `tool_calls`, `approvals`, `sessions`,
  `transcripts`, `usage`.
- identity: `bots`, `bot_folders`, `chat_groups`, `chat_group_members`, `bot_tombstones`;
  marker→comment references live in `remote_comment_refs` (comment id, thread, trust flag).
- repo: `repos`, `worktrees`, `workstreams`, `submissions`, `review_rounds`, `review_comments`,
  `review_decisions`.
- remote: `remote_accounts`, `remote_tokens` (encrypted), `remote_cache` (etag).
- settings: single-row settings + audit log.

No Postgres, no leases; the scheduler uses a single transactional claim. Every table has a
created/updated timestamp and a migration test.

### 3.5 Protocol additions

RPC groups: `runtime.*` (start/stop/status/sessions), `threads.*`/`messages.*`/`events.*` (subscribe),
`bots.*`/`folders.*`/`groups.*`, `repos.*` (bind/tree/readme/commits/branches), `worktrees.*`,
`workstreams.*`, `submissions.*`/`reviews.*`, `remote.*` (accounts/connect/pull requests/comments),
`settings.*`. Events reuse `07`'s envelope; new error codes require a `07` update in the same slice.
Caps and limits (page size, body limits, max mention count) are part of the contract.

### 3.6 UI

The prototype (`docs/design/prototype/postel-studio-proto-v3.html`) is the visual/IA contract. The
real UI keeps static HTML/CSS/JS served by the kernel (no bundler), with component modules, server
data and event-stream wiring. Loading / empty / error / disconnected states are per-page states, not
afterthoughts. Animations, drag, folders and modals documented in 11 §7 are part of the contract.

---

## 4. Slice breakdown

Sizes: S ≤ 1 day, M ≤ 3 days, L ≤ 5 days, XL split before starting. Every slice gets an issue and a
DoD (09); "acceptance" below is the user-visible proof.

### E0 — Plan and design freeze

| ID | Slice | Deps | Acceptance |
|---|---|---|---|
| P01 | Retire `src/` budget in docs/PR template | — | docs green; no budget checks remain |
| P02 | Runtime port design: module map, event contract, tool/approval/session semantics | P01 | design doc merged; fake-provider acceptance named |
| P03 | PRP + adapter interface design (types, ops, errors, marker envelope, auth) | P01 | doc merged; contract tests list frozen |
| P04 | Schema v8 + protocol addendum design | P01 | migration/table/RPC/event tables reviewed |
| P05 | Repo/worktree/workstream/submission/review state machines | P04 | every state + transition + reverse case documented |
| P06 | 70–80% acceptance checklist + gate definitions (browser + API) | P02–P05 | checklist maps each §1.1 row to an acceptance command |

### E1 — Native runtime

| ID | Slice | Deps | Acceptance |
|---|---|---|---|
| R01 | Runtime contracts + event types | P02 | typed events emitted by a stub runtime |
| R02 | Provider adapter + fake provider | R01 | fake provider streams text/usage; provider capabilities surfaced |
| R03 | Turn loop + streaming + model call | R02 | one prompt streams to UI/debug; errors normalized |
| R04 | Tool registry + worktree tools (read/write/patch/run/git) | R03 | tool call reads/edits/runs in a worktree; audit row written |
| R05 | Permission gate + approvals (`never/auto/ask`, rules) | R04 | denied tool never executes; ask pauses; auto proceeds |
| R06 | Sessions/transcripts + compaction | R03, D01 | restart resumes a session; transcript reload matches |
| R07 | Interrupt/cancel/retry/usage | R03 | stop ends within a turn; retry is idempotent; usage recorded |
| R08 | Single-process run scheduler (claim, state, checkpoint) | R03, D01 | restart-safe run states; no double dispatch |
| R09 | Runtime conformance suite | R02–R08 | **shipped as a test-only slice (M5)**: one parameterised fake provider, one runner, one case table and one printed report (`tests/test_r09_runtime_conformance.py`, 26 cases over seven families); spec + findings in [R09-runtime-conformance](issues/R09-runtime-conformance.md). No production behaviour changed. |

### E2 — ACP removal

| ID | Slice | Deps | Acceptance |
|---|---|---|---|
| A01 | Remove ACP client/session factory; route to native runtime | R03, R05 | app still starts; no ACP import in runtime path |
| A02 | Rewrite M2/M3 tests + acceptance onto fake provider | A01 | acceptance suites green; reverse checks updated |
| A03 | Docs/codemap sweep for ACP | A01 | grep shows only historical notes; docs/codemap green — **done 2026-11-30**: only dated records (banner-marked), the `acp-legacy` data value and the A02-owned harness still match ([A03](issues/A03-acp-doc-sweep.md) §4) |

### E3 — Data and protocol

| ID | Slice | Deps | Acceptance |
|---|---|---|---|
| D01 | Schema v8 runtime tables + migration | P04 | migration up/down test; old DB upgrades |
| D02 | Repo/worktree/workstream/submission/review schema | P05 | migration + state constraints tested |
| D03 | Bots/folders/groups/tombstones/remote refs schema | P04, P05 | deletion/rename/marker refs tested |
| D04a | State normalization: global bot ids, tombstones, account store, review vocabularies | D03 | legacy+ULID bot ids, account JSON→`remote_accounts`, closed review vocabularies; real-DB tests |
| D04 | RPC core: bots/threads/runs/repos/remote/settings methods, events, caps, error codes | D01–D03, D04a | contract test per shipped method; caps enforced |
| D04b | Worktree/workstream/submission/review RPCs + integrate | D04, V02–V05 | contract tests for the deferred method groups |
| D05 | Backup/restore + migration safety | D01–D03 | restore round-trip; failed migration rolls back |
| D06 | Protocol conformance suite | D04, D04b | every method/event covered by fixtures |
| D07 | Read frames: `repo.file` / `repo.stats` / `remote.issue.list` / `task.list` / `audit.list` | D04, V01, G02 | **added mid-M4** (U04/U01c found the blocked rows): five read frames with caps + contract tests; spec [D07](issues/D07-read-frames.md) |

**Plan amendment 2026-11-30 (wave 1, lead).** **D04 is split**: D03's review left state decisions
that D04's RPC must not invent mid-protocol — global bot identity (new ULID ids while legacy
`{repo}/{name}` ids keep working), tombstone lifecycle, the G02 account JSON → D03
`remote_accounts` migration, the closed `review_rounds.state`/`review_decisions.decision`
vocabularies, and `permission` validation. Those live in **D04a** (state normalization, real-DB
tests, no WS surface). **D04** then defines RPC methods/events/caps/error codes over normalized
state. D04a appends no migration unless a genuinely additive column is unavoidable (v10 stays the
final M4 schema). This is a scheduling/ownership split, not a frozen-shape change.

**Plan amendment 2026-11-30 (wave 2, lead).** **D04 is split once more**: the worktree / workstream /
submission / review RPC groups need V02–V05's services, which land after D04. Shipping placeholder
handlers for them would put fake success on the protocol. So **D04** is the RPC core over the merged
services (bots, folders, groups, threads, runs, repos, remote account/write, settings; events, caps,
error codes) and **D04b** adds the worktree/workstream/submission/review groups once V02–V05 are in.
U01/U02 only need D04; U05 needs D04b. D06 conformance covers both. Scheduling/ownership split only;
no frozen shape change (the method list in doc 18 §5 already names both halves).

**Plan amendment 2026-11-30 (wave 2, lead).** Two UI-lane changes, both scheduling/ownership only:

1. **U00 added**: a docs slice that turns the prototype into an itemised parity checklist
   (`docs/design/22-ui-parity-checklist.md`) — every view, state, dialog, interaction, animation and visual
   token as a row with an owner slice and a proof method. D29 makes the prototype the acceptance
   baseline; without an exhaustive list, "100% parity" is judged from memory at the end, which is
   how rework happens. U09 consumes the checklist as its gate.
2. **U01 split into U01a/U01b**: U01 carried the whole shell (rail + folders + collapse + drag/FLIP +
+ menu + dialogs + right-panel collapse). That is two screens' worth of frontend work in one slice
and cannot be reviewed honestly. U01a = rail sections, folders, collapse, selection, keyboard;
U01b = drag reorder/across-folder with FLIP, the + menu and create dialogs, right-panel collapse
stretching the chat. U02 depends on U01a, the repo/inbox/submission pages on U01b.

The frozen decisions (D1–D29) are untouched: the prototype stays the baseline and the parity gate
gets stricter, not looser.

### E4 — Remote platform

| ID | Slice | Deps | Acceptance |
|---|---|---|---|
| G01 | PRP types + adapter interface + fake adapter | P03 | fake adapter passes contract tests |
| G02 | GitHub auth + read: repo/refs/tree/readme/commits/branches | G01 | real repo renders in UI/API |
| G03 | GitHub read: PRs/issues/reviews/comments (raw bodies) — **absorbed into G02** (plan amendment 2026-11-30; ID stays reserved) | — | G02's service already reads all 12 ops; page/RPC surface lands in D04 + U04, so no separate read slice |
| G04 | GitHub write: comments with markers + PR creation + retry/rate limit | G02 | comment/PR created; marker body byte-checked |
| G05 | Marker serializer/parser + trust + deleted-Bot rendering | G02, D03 | marker round-trip; spoofed marker ignored; deleted/unresolved chips |
| G06 | Local git adapter (offline) | G01 | same contract; no network; UI degrades honestly |
| G07 | Adapter conformance + future Gitee/GitCode seam doc | G02–G06 | contract suite runs for fake + local + GitHub |

**Plan amendment 2026-11-30 (wave 1, lead).** G03 is **absorbed into G02**: G02's service already
delivers the 12 PRP read operations (repo/refs/tree/file/readme/commits/PRs/issues/comments/reviews),
its adapter is the only place platform reads happen, and the user-visible PR/issue/review surfaces are
U04 (pages) + D04 (RPC methods). A separate read-only slice would have been bookkeeping, not work —
so the ID stays reserved with no separate implementation, G04/G05 now depend on G02 directly, and U04
consumes G02. This changes scheduling only: no frozen shape (schemas, protocol types, event model)
is affected.

### E5 — Repo domain

| ID | Slice | Deps | Acceptance |
|---|---|---|---|
| V01 | Repo bind/list/tree/readme/commits/branches | D02, G02/G06 | bind remote/local; code page real |
| V02 | Worktree provider: acquire/release/reset, dirty/WIP handling | D02 | allocate/release/reset proven; dirty state preserved |
| V03 | Workstreams: branch allocation + Bot assignment | V02, D02 | workstream shows branch/base/status; no branch collisions |
| V04 | Submission/review rounds + review policy | V03, D02 | submit → review rounds → accept/reject with events |
| V05 | Maintainer integration (ff-only, protected paths) | V04 | integrate succeeds only ff-only; protected path blocks |
| V06 | Remote sync: fetch/push, divergence/conflict cases | V01, G04 | push/PR path works; conflicts surface as states |
| V07 | Worktree-row wiring: one acquisition path, so submit → review → integrate has an RPC happy path | V02, V03, D04b | **added mid-M4** (D06 finding F2): `worktree.acquire/release` go through the provider + lease; spec [V07](issues/V07-worktree-wiring.md) |
| V08 | Comment idempotency keys on the **attempt**, not the Bot; align the reference fake with G04 D3 | G04, Q02 | **added mid-M4** (Q02 audit G1/G3): a Bot's second review-round comment is no longer suppressed; spec [V08](issues/V08-comment-idempotency.md) |

### E6 — UI

| ID | Slice | Deps | Acceptance |
|---|---|---|---|
| U00 | **UI parity checklist** (`docs/design/22-ui-parity-checklist.md`): every prototype view/state/dialog/interaction/animation/metric as checkable rows | P06 | docs gate green; each row has ID, owning slice and proof method |
| U01a | Shell part A: rail sections (Bots+folders / 群聊 / 仓库), folder collapse, selection, keyboard | D04, U00 | rail renders real data; collapse persists; keyboard reachable |
| U01b | Shell part B: drag reorder + drag-across-folders with FLIP, + menu and create dialogs, right-panel collapse | D04, U00 | drag persists order/folder; FLIP moves; panel collapse stretches chat |
| U02 | Chat: Bot, group, repo Bots tab; streaming turns; stop | R03, D04, U01a | stream renders tokens/tools; stop works; history reload |
| U03 | Composer mentions → markers; interrupt; queue rules | U02, G05 | mention serializes to marker; GitHub mentions never render |
| U04 | Repo views: Code/PRs/Issues/Actions/Projects/Security/Insights | U01b, V01, G02 | real data or honest empty/error state per tab |
| U05 | Submission page: rounds, comments, decision, integrate | U01b, V04, D04b | review flow complete in one page |
| U06 | Inbox/dispatch/hand-to-maintainer | U01b, V03, V04 | inbox counts/actions match server state |
| U07 | Settings + new Bot/group/folder/repo dialogs | U01b, D03, D04 | all prototype dialogs functional; settings persist |
| U08 | Marker + deleted-Bot rendering across pages | U02, G05, D03 | tombstone/unresolved states render without breakage |
| U09 | Browser acceptance + screenshot parity for all §1.1 paths | U01a, U01b, U02–U08 | every prototype screen/state has a scripted check **and** a side-by-side screenshot diff; any missing or inert prototype interaction fails |
| U00b | Backfill the U00/U01a parity rows; build `u00_coverage.mjs` (the D29 gate's first gate) | U00, U01a, U01b, U02 | **added mid-M4** (wave 2): rows flipped only where an artefact exists; the coverage script has a self-test that goes red for each seeded violation; spec [U00b](issues/U00b-checklist-coverage.md) |
| U01c | Rail completeness: the 24 prototype rail features never implemented + 3 measured defects | U00b, U01a | **added mid-M4**: every row `done` with an artefact or `n/a` with a reason; `u_tokens.mjs` / `u_motion.mjs` catch seeded wrong values; spec [U01c](issues/U01c-rail-completeness.md) |
| U10 | Closing sweep: wire the D07 read frames, rule S21/S23, close U02-S08/U07-S19 | D07, U05, U06, U08, V07 | **added mid-M4**: ten rows closed or ruled; G2 href sink fixed; spec [U10](issues/U10-closing-sweep.md) |

### E7 — Quality and release

| ID | Slice | Deps | Acceptance |
|---|---|---|---|
| Q01 | Full acceptance run (API + browser) | U09, A02 | `check.sh all` + all acceptance scripts green |
| Q02 | Security: token storage, trust boundary, sanitizer, no `@` leakage | G05, U03 | review + tests; redaction proven |
| Q03 | Performance/streaming: p95 turn latency, browser memory | U02, R08 | budgets met on fixture repo; no UI stall |
| Q04 | Docs/codemap/DoD sync + migration guide | Q01 | docs gates green; upgrade guide tested |
| Q05 | Packaging/release: uvx install, versioning, backup/restore | Q01, Q03 | clean install → 70–80% checklist passes |

### E8 — Stretch (not part of the gate)

`X01` routines; `X02` multi-space; `X03` Gitee/GitCode adapters; `X04` session resume/always-on.
Each starts only after M5 and requires amending §1.1.

**Q01 has no spec of its own.** Its acceptance is the combined run — `bash scripts/check.sh all` plus
the 27 live browser scripts — recorded in [U09](issues/U09-parity-gate.md) §8 (27/27 scripts, 260
rows) and in [Q05](issues/Q05-packaging-release.md)'s harness. There is no separate Q01 artefact to
point at; that is stated here rather than papered over.

### 4.1 Process chores folded into M4 (not in the 2026-11-30 epic list)

These were opened from the execution ledger as the wave exposed contention, not planned as product
slices. Each has its own spec except C06; `C10` was never opened (the chore ledger jumps C09 → C11).

| ID | Slice | Status at `0.3.0` |
|---|---|---|
| C01 | Kernel readiness order (marker only after `state.db` migration) | shipped ([C01](issues/C01-kernel-readiness-order.md)) |
| C02 | GitHub ETag/cache staleness (304 must not serve stale) | shipped ([C02](issues/C02-etag-staleness.md)) |
| C03 | Reclaim stale worktree leases on boot | shipped ([C03](issues/C03-lease-reclaim.md)) |
| C04 | Queued-cancel race (two windows) | shipped ([C04](issues/C04-cancel-race.md)) |
| C04b | C04's cancel-test barrier: order, not a race | shipped ([C04b](issues/C04b-barrier-order.md)) |
| C05 | One shared URL-redaction helper (userinfo passwords) | shipped ([C05](issues/C05-url-redaction.md)) |
| C06 | Split the three append-only shared files (reverse checks, pitfalls, layer table) | **NOT DONE** — see §4.2 |
| C07 | `fast`/`full` gate split, xdist `loadfile`, re-runnable evidence digests | shipped ([C07](issues/C07-gate-and-evidence.md)) |
| C08 | Spec-first guard accepts `chore`; close the remaining redaction side doors | shipped ([C08](issues/C08-redaction-and-guard-hygiene.md)) |
| C09 | Two pre-existing test races (teardown cancel, frame ordering) | shipped ([C09](issues/C09-test-races.md)) |
| C11 | Debt sweep: `audit.list` streaming, `system.echo` row, dead topic, unknown-id rule | shipped ([C11](issues/C11-debt-sweep.md)) |
| C12 | `scripts/docfix.py` (seed/refs/tables) + `scripts/spec.py` (new/render evidence blocks) | shipped ([C12](issues/C12-doc-generators.md)) |

### 4.2 M4 accounting — every slice, one bucket

The rule this table establishes (Q04): a slice that exists is **in the plan**, and it is in exactly
one bucket. "Absorbed" keeps its ID reserved; "not done" states why. No slice disappears by being
left out of a table.

**Shipped** (merged with a spec or a named design artefact): P01–P06 (docs
[16](16-runtime-design.md)–[20](20-design-freeze.md) plus the budget retirement), R01–R08, A01–A03,
D01–D06, **D07**, G01, G02, G04–G07, V01–V06, **V07, V08**, U00 (the checklist itself,
[22](22-ui-parity-checklist.md)), U00b, U01a/U01b/U01c, U02–U09, U10, Q02, Q03, Q05 and the chores
C01–C05, C07–C09, C11, C12. Q01 is shipped as the combined acceptance run (no spec; see above).

**Absorbed**: **G03** (GitHub read of PRs/issues/reviews/comments) → G02; the ID stays reserved.
**U00** has no issue doc because the checklist *is* the artefact. **R09** was never absorbed: it
shipped in M5 as a test-only slice (spec + findings below and in
[R09-runtime-conformance](issues/R09-runtime-conformance.md)).

**Added mid-flight** (the amendment that added it): G03 was absorbed (E4 note), D04 split into
D04a/D04/D04b (E3 notes), U01 split into U01a/U01b and U00 added (E6 note), then D07, V07, V08,
U00b, U01c, U10 and C01–C12. The epic tables above carry one row per slice, so a reader can diff
this section against them.

**Deferred to M5** (explicitly not in `0.3.0`):

| Item | Reason | Recorded |
|---|---|---|
| U31 `submitReview` (PR review/approve on the remote) | doc 20 U31 default: M5; comments + PR creation only | [20 §2](20-design-freeze.md) |
| `U04-S44` forks (`listForks`) | G01's frozen `RemoteAdapter` has 15 operations and no fork read; extending the adapter interface is an M5 change, not a page change — **landed**: G08 added the read + `forks_read`, U04s44 added `repo.forks` and flipped the row to `done` | [22](22-ui-parity-checklist.md) row `U04-S44`, [G08](issues/G08-adapter-surface.md), [U04s44](issues/U04s44-forks.md) |
| `U05-S20` chat-side `approval.requested` producer | the submission page exists; the one-click entry from the chat approval card needs a producer in the run event path — U05's follow-on | [22](22-ui-parity-checklist.md) row `U05-S20`, parity gate allowed list |
| `U07-S19` density / language / timezone / chat preferences | no server key exists in the v10 settings schema; controls stay disabled with an `M5` tag (Q13 ruling) — **landed in M5**: four keys added, density/language/timezone/chat prefs are real, the two chat switches without a consumer stay `M5` | [U07](issues/U07-settings.md), [U07s19](issues/U07s19-settings-keys.md), [22](22-ui-parity-checklist.md) |
| 导入智能体 (import an existing agent) | disabled entry with an `M5` tag (U01b user ruling) — no importer, no silent no-op | [U01b](issues/U01b-shell-motion.md) |
| U32 external MCP OAuth | local bearer token only until a non-local client exists | [20 §2](20-design-freeze.md) |
| Gitee/GitCode production adapters | the seam + conformance runner are documented; no production adapter is in scope | [21](21-prp-adapter-seam.md) |
| E8 X01–X04 (routines, multi-space, adapters, always-on sessions) | stretch; each starts only after M5 and amends §1.1 | §11 |

**Not done at M4** (C06 has no M5 plan; R09 was picked up by M5 and shipped there):

- **C06 — split the append-only shared files.** Approved 2026-11-30, queued as the first process
  chore; it was never started. Reason: it touches exactly the three files every in-flight wave was
  appending to (`tests/test_reverse_checks.py`, `docs/codemap/06-pitfalls.md`,
  `scripts/gate-layers.py`), so landing it mid-wave would have conflicted with the branches it was
  meant to de-conflict; it was deferred to the endgame and the endgame is this slice, whose write
  scope is docs. The contention it targeted is measurable on the base tree
  (`git log --oneline --no-merges -- <path> | wc -l`): **87** commits touching
  `tests/test_reverse_checks.py`, **98** touching `docs/codemap/06-pitfalls.md`, **40** touching
  `scripts/gate-layers.py`. Re-measure, do not trust those numbers after another wave — they move.
  Owner: first M5 chore.
- **R09 — runtime conformance suite.** Shipped in M5 as a **test-only** slice: it never had a spec
  until then, and the M4 reading ("acceptance distributed across the per-slice suites") stays true
  — what was missing was the single runner. `tests/test_r09_runtime_conformance.py` is that runner:
  one parameterised fake provider, one finite case table (turn / tool / approval / interrupt /
  context / usage / failure), one non-fail-fast report line per case. It found two named gaps
  (provider usage not validated; the loop has no context/history rule) recorded in
  [R09-runtime-conformance](issues/R09-runtime-conformance.md) §5; no runtime code was changed.
- **C10** was never opened; the chore ledger goes C09 → C11.

---

## 5. DAG

Rendered version: [15-build-plan-70-epics.drawio](15-build-plan-70-epics.drawio) · [PNG](15-build-plan-70-epics.png).

Epic-level:

```mermaid
flowchart LR
  P[E0 design freeze] --> R[E1 native runtime]
  P --> D[E3 data & protocol]
  P --> G[E4 remote platform]
  P --> V[E5 repo domain]
  R --> A[E2 ACP removal]
  D --> R
  G --> V
  V --> U[E6 UI]
  R --> U
  D --> U
  A --> Q[E7 quality & release]
  V --> Q
  G --> Q
  U --> Q
```

Slice-level (arrows mean "depends on"):

```mermaid
flowchart TD
  subgraph E0[E0 design freeze]
    P01[P01 budget retired] --> P02[P02 runtime design]
    P01 --> P03[P03 PRP design]
    P01 --> P04[P04 schema+protocol design]
    P04 --> P05[P05 repo domain states]
    P02 --> P06[P06 70% checklist]
    P03 --> P06
    P05 --> P06
  end
  subgraph E1[E1 native runtime]
    R01[R01 contracts] --> R02[R02 provider+fake]
    R02 --> R03[R03 turn loop]
    R03 --> R04[R04 tools]
    R04 --> R05[R05 approval gate]
    R03 --> R06[R06 sessions]
    R03 --> R07[R07 interrupt/retry]
    R03 --> R08[R08 scheduler]
    R02 --> R09[R09 conformance]
    R03 --> R09
    R04 --> R09
    R05 --> R09
    R06 --> R09
    R07 --> R09
  end
  subgraph E2[E2 ACP removal]
    A01[A01 remove ACP path] --> A02[A02 rewrite tests]
    A01 --> A03[A03 docs sweep]
  end
  subgraph E3[E3 data and protocol]
    D01[D01 runtime schema] --> D04[D04 RPC+events]
    D02[D02 repo schema] --> D04
    D03[D03 identity schema] --> D04a[D04a state normalization]
    D04a --> D04
    D01 --> D05[D05 backup]
    D02 --> D05
    D03 --> D05
    D04[D04 RPC core] --> D04b[D04b worktree/submission RPCs]
    D04b --> D06[D06 protocol conformance]
  end
  subgraph E4[E4 remote]
    G01[G01 PRP+fake] --> G02[G02 GitHub auth+vault+read]
    G02 --> G04[G04 GitHub write]
    G02 --> G05[G05 markers+deleted bots]
    G01 --> G06[G06 local adapter]
    G02 --> G07[G07 conformance+seam]
    G03[G03 absorbed into G02] -.-> G02
    G04 --> G07
    G05 --> G07
    G06 --> G07
  end
  subgraph E5[E5 repo domain]
    V01[V01 repo read] --> V06[V06 sync/conflicts]
    V02[V02 worktree] --> V03[V03 workstream]
    V03 --> V04[V04 submission/review]
    V04 --> V05[V05 maintainer integrate]
  end
  subgraph E6[E6 UI]
    U00[U00 parity checklist] --> U01a[U01a rail/collapse]
    U01a --> U01b[U01b drag/FLIP/menu/panel]
    U01b --> U02[U02 chat]
    U02 --> U03[U03 mentions/interrupt]
    U01 --> U04[U04 repo views]
    U01 --> U05[U05 submission page]
    U01 --> U06[U06 inbox]
    U01 --> U07[U07 settings/dialogs]
    U02 --> U08[U08 marker/deleted render]
    G05 --> U08
    U01 --> U09[U09 browser acceptance]
    U02 --> U09
    U03 --> U09
    U04 --> U09
    U05 --> U09
    U06 --> U09
    U07 --> U09
    U08 --> U09
  end
  subgraph E7[E7 quality]
    Q01[Q01 full acceptance] --> Q04[Q04 docs/DoD]
    Q01 --> Q05[Q05 release]
    Q02[Q02 security] --> Q01
    Q03[Q03 performance] --> Q05
  end
  P02 --> R01
  P03 --> G01
  P04 --> D01
  P05 --> D02
  R03 --> A01
  R05 --> A01
  R03 --> U02
  D01 --> R06
  D01 --> R08
  D04 --> U01
  D04b --> U05
  D03 --> G05
  D03 --> U07
  D02 --> V01
  D02 --> V02
  G02 --> V01
  G02 --> U04
  G06 --> V01
  A02 --> Q01
  U09 --> Q01
  G05 --> Q02
  U03 --> Q02
  U02 --> Q03
  R08 --> Q03
```

**Critical path:** P01 → P02 → R01 → R02 → R03 → R04 → R05 → A01 → A02 → U02 → U03 →
U09 → Q01 → Q05, with the data branch P04 → D01 → D03 → D04a → D04 → U01 and the remote/repo branch
P03 → G01 → G02 → G04 → V01 → V04 → V05 → U05 feeding Q01.

---

## 6. Milestones and gates

| Milestone | User-visible result | Gate |
|---|---|---|
| **M0 — design frozen** (signed off 2026-11-30) | docs 14–20 approved; runtime/PRP/schema/state designs merged | P01–P06 done; no open design blocker for wave 1; wave-1 scheduling by the user |
| **M1 — runtime vertical** | a Bot answers with streaming text and a worktree tool card, stop works | R01–R05, R07, R09, D01, A01; fake provider acceptance |
| **M2 — local full loop** | bind local repo → dispatch Bot → worktree → tools → artifact → submission → review → integrate main | R06, R08, V01–V05, D02, A02; API acceptance |
| **M3 — remote + markers** | connect GitHub, read repo/PRs, post comment/PR with invisible markers, render bot identity & tombstones | G01–G07, D03, U03, U08; marker trust tests |
| **M4 — UI parity** | every prototype screen/state/interaction works on real data, 100% parity | U01–U09; browser acceptance for §1.1; **prototype-parity checklist all green** (D29) |
| **M5 — 70–80% release** | §1.1 checklist passes on a clean install, UI at 100% prototype parity; security/perf/docs gates green | Q01–Q05; release notes + upgrade guide; parity checklist re-run on the clean install |

---

## 7. Execution lanes

| Lane | Owns | Can start after | Writes |
|---|---|---|---|
| A — runtime | R01–R09 | P02 | `src/postel_studio/runtime/`, `scheduler/` |
| B — remote | G01–G07 | P03 | `src/postel_studio/remote/` |
| C — data/protocol | D01–D06 | P04 | `domain/`, `storage/`, `api/` migrations |
| D — repo domain | V01–V06 | P05, D02 | `gitops/`, repo/submission services |
| E — UI | U01–U09 | D04, R03 | `web/` assets/templates |
| F — ACP removal | A01–A03 | R03/R05 | runtime + tests/docs |
| G — quality | Q01–Q05 | continuously | `tests/`, `tools/acceptance/`, docs |

Max concurrent agents is 8: run waves as {A, B, C} → {A, D, E-first, F} → {E, G}. Each slice has a
single owner, a write scope recorded on its task, and merges only when its DoD evidence is green.
Runtime (A) and data (C) are the critical pair; UI (E) must not invent data contracts — it consumes
D04's protocol.

**Execution model (from 2026-11-30).** The lead agent owns review and integration; it does not implement
slices. Each slice runs in its **own agent + own git worktree + own feature branch**, opens its own PR
against `main` with the DoD evidence, then notifies the lead. The lead reviews the diff and the
evidence, decides merge/rework, and replies on the PR (merge commit or review message with concrete
required changes). Agents never push to `main` and never merge their own PR. Parallelism follows the
DAG frontier only: a slice starts when every dependency is merged, and the write scopes of concurrent
slices stay disjoint (§7 lane column).

---

## 8. Estimate

Assumptions: one driver agent with subagents, review overhead included, GitHub API behaves; no
multi-tenant/Postgres work.

| Epoch | Slices | Estimate |
|---|---|---|
| E0 design freeze | 6 | 1–1.5 weeks |
| E1 runtime | 9 | 3–4 weeks |
| E2 ACP removal | 3 | 1 week |
| E3 data/protocol | 6 | 2–3 weeks |
| E4 remote | 7 | 2–3 weeks |
| E5 repo domain | 6 | 2–3 weeks |
| E6 UI | 9 | 3–4 weeks |
| E7 quality/release | 5 | 1.5–2 weeks |

With parallel lanes: **~10–13 weeks** to M5 (calendar), assuming no scope change. Critical path is
runtime → chat UI → browser acceptance; remote/repo can run in parallel but gate M3/M4.

---

## 9. Risks

| Risk | Impact | Mitigation |
|---|---|---|
| Runtime port becomes a rewrite in disguise | Critical path slips | Port contracts/events first, fake-provider suite before real providers; slice R09 is the gate |
| GitHub API limits/sanitizer behaviour changes | Remote write path breaks | Adapter capability + normalized errors; marker renderer tested; fixtures not live-CI dependent |
| Marker spoofing / `@` leakage | Identity spoof, pings real users | Trust only recorded comments; serializer never emits `@name`; Q02 tests |
| ff-only integration conflicts | Review loop stuck | V05 state machine + conflict reason surfaced; V06 fetch/push paths |
| Removing budget invites mega-PRs | Review quality drops | §1 reviewability rule + DoD; slice issues still one user path |
| UI diverges from prototype | Rework | D29: prototype is the acceptance baseline; U09 per-screen checklist + screenshot diff; missing state = failed gate |
| Schema churn after M2 | Migration pain | D05 backup/restore in every migration; schema frozen at M2 except additive tables |
| Single-maintainer bus factor | Stalls | Each slice has design + tests + docs; codemap and DoD keep state reproducible |

---

## 10. 70–80% release checklist (copy into M5 issue)

- [ ] clean `uvx` install; loopback only; backup/restore documented
- [ ] GitHub token connect + repo bind; token never in logs/UI/docs
- [ ] rail: Bots (folders) / 群聊 / 仓库; drag, collapse, motion; persisted after restart
- [ ] Bot/group/repo-Bots chats stream, stop, reload history
- [ ] mentions serialize to markers; GitHub body has no visible marker and no `@Bot`
- [ ] deleted Bot renders tombstone; unknown marker degrades without losing text
- [ ] native runtime: fake + real provider; tools in worktree; approval gate; interrupt; usage
- [ ] `grep -ri '\bacp\b' src` empty; M2/M3 acceptance on native runtime (A01 did `src`; A02 owes the acceptance rewrite; docs are A03's [re-runnable grep](issues/A03-acp-doc-sweep.md#4-re-runnable-acceptance-commands))
- [ ] local full loop: dispatch → worktree → artifact → submission → review → integrate main
- [ ] remote: comments/PR created; real tree/README/commits/PR/issues pages
- [ ] repo tabs: Code/PRs/Issues/Actions/Projects/Security/Insights honest states
- [ ] settings + create-Bot/group/folder/repo dialogs functional
- [ ] `check.sh all` green + all browser acceptance paths green
- [ ] 70–80% sign-off recorded against §1.1

---

## 11. Non-goals and follow-on

Out for M5: routines, integrations, multi-space/orgs, mobile/desktop, voice/meetings, cloud
computers, third-party adapters in production, marketplace, i18n, auto-update, always-on sessions.
Follow-on work starts by amending §1.1 and adding E8 slices; the architecture seams (PRP adapters,
event topics, capability flags, tombstone identity) are the extension points.
