# 11 · M4 — Workbench parity, Bot collaboration, and review automation (design)

**Status:** draft for review (2026-11-29). This document is the design half of M4; the final
prototype (`postel-studio-proto-v3.html`) and the frozen contract (`prototype/CONTRACT.md`) land on
the same branch. No implementation code is part of this design.

> **A03 note (2026-11-30):** two paragraphs below assumed the agent boundary would still be ACP
> during M4 (D16 was scheduled for M5). A01 landed the native runtime inside the M4 wave, so the
> interrupt path and the D16 timing are amended in place; every other paragraph is unchanged.

Upstream discussion: issue #42. Prototype baseline: [`prototype/README.md`](prototype/README.md)
(v2) and [`03-ui-spec.md`](03-ui-spec.md) §7.

## 1. Why this milestone exists

M1–M3 shipped the kernel, protocol, gates and acceptance harness (`v0.2.0` on PyPI), but the
workbench does not look or behave like the design prototype: it is one centered card with twelve
stacked panels, it has no left rail, no `owner/repo` breadcrumb, no GitHub-style tabs, no Code page,
no Bot surface, and no team view. The prototype (v2) and its screenshots have been the visual
baseline since 2026-11-26; `03-ui-spec.md` §7 already defined the acceptance bar, and none of it was
implemented.

At the same time the Bot↔repo model needs more than a visual port: a Bot team needs branches,
review, rework rounds, and permission-dependent automation. This document records that model so the
UI is designed against it instead of being re-laid-out later.

**The prototype becomes the contract.** Every screen in v3 is annotated with the protocol method
that feeds each data-bearing element and the honest empty-state copy for it
(`prototype/CONTRACT.md`). Parallel UI work after the freeze cites that contract instead of
inventing its own empty states.

## 2. Actors, terms, and the primary hierarchy

- **Human** — the owner of the machine and of the fork. Grants capabilities, sets the review policy,
  performs the final upstream PR.
- **Maintainer Bot (A)** — a repo-scoped Bot with the `review` and/or `integrate` capabilities; it
  reviews worker submissions and integrates approved ones into the fork's `main`.
- **Worker Bot (B)** — a repo-scoped Bot that does assigned work on its own branch.
- **Repo = space; Bot = actor.** Git data (branches, commits, files) belongs to the repo; actions
  belong to Bots. The UI therefore has a repo focus (GitHub-shaped pages) and a bot focus (Bot page
  and its turn stream), with a shared selection state.

| Term | Meaning |
|---|---|
| **Workstream** | One allocation of work to one worker Bot: a branch `bot/<bot>/<workstream-id>` cut from the current `main` tip when the maintainer allocates it. Tasks are internal steps on it. |
| **Task / turn** | A single prompt to the Bot and the turn(s) it runs; recorded for the timeline and audit, but **not** a merge unit. |
| **Submission** | A review request: a branch (usually the workstream, sometimes a prefix branch) submitted against `main`, with rounds, comments, and a decision. This replaces the per-task "candidate" as the review/integration unit. |
| **Fix branch** | A branch (`bot/<bot>/<workstream>-fix-<n>`) cut from a reviewed commit to address review comments without disturbing in-progress work on the workstream. |
| **Integration** | Fast-forward merge of an approved submission into `main`, performed by the maintainer Bot when its policy allows it, otherwise by the human. |

## 3. Branch topology

```
upstream (source repo, read-only)        ← PR from fork main (human-triggered, M5)
   ▲
fork/main                                ← integration branch, maintained by A
   ├── bot/<worker>/<workstream>         ← one workstream branch per allocation (from main tip)
   │     ├── task t1 commit(s)           ← internal steps, never merged directly
   │     ├── task t2 commit(s)
   │     └── bot/<worker>/<workstream>-fix-1   ← optional fix branch cut from a reviewed commit
   └── bot/<other>/<workstream>
```

Rules:

1. **New allocation → new branch from the current `main` tip.** A workstream never starts from
   another workstream branch.
2. **Only `main` may reach `upstream`.** Workstream and fix branches are local to the fork and are
   never pushed by any Bot; the upstream PR is a human action (M5 platform adapter).
3. **Review/integration unit = submission branch**, not an individual task. A submission is usually
   the workstream, but a fix branch may be submitted alone.
4. **Integration is fast-forward only.** A maintainer integrates a submission only if `main` is an
   ancestor of it; otherwise the submission goes back to the worker to rebase. Nobody rewrites
   `main` after integration.
5. **After integration the workstream rebases onto the new `main`.** When the workstream is closed
   (all its work integrated and no open submission), the branch is archived; the next allocation
   creates a fresh branch from `main`.
6. **Bot checkouts** live under `<state root>/worktrees/<repo-id>/<bot-name>/` (existing S7 layout).
   A worker may hold at most **two** checkouts during a review round: its workstream checkout and
   one fix-branch checkout.

## 4. Rework protocol (the t1/t2 scenario)

Scenario: the maintainer allocated two tasks (t1, t2) as one workstream; the worker finished t1,
submitted it, and continued on t2 while the submission was under review. The submission is rejected.

1. **WIP checkpoint.** Before switching the checkout to a fix branch or rebasing the workstream, the
   worker records in-progress work as a local commit (`wip(<task>)`). WIP commits are never pushed
   and are squashed before the next submission. Without a checkpoint a rebase cannot run over a
   dirty checkout.
2. **Fix branch.** The worker cuts a fix branch from the reviewed commit, fixes the comments there,
   and submits **that branch** as the next round. Fix branches are created inside the worker's
   namespace; the maintainer does not authorize each branch, because the allocation already granted
   the worker its branch namespace.
3. **Review delta.** Round 1 shows the full diff `main..submission`. Round *k* shows the delta
   against the last reviewed snapshot (full diff still available). Comments are anchored to a
   snapshot (commit sha + path + line), so a rewritten fix branch cannot silently invalidate a
   review thread.
4. **Integration.** Once approved, the maintainer integrates the fix branch fast-forward. If the
   branch is behind `main`, integration fails and the submission returns to the worker.
5. **Rebase back.** The worker rebases the workstream onto the new `main` (now containing the fix) and
   resolves conflicts there. The next submission's diff therefore contains only the remaining work.
6. **Rewriting is allowed only in the worker's private branches** (amend/rebase/`reset --hard` to a
   kernel-computed base in the Bot checkout). Every such action is audited. The user's working tree
   is never reset.

## 5. Review automation and permissions

Two independent axes:

- **Capabilities of the maintainer Bot** (granted by the human, visible in Bot settings):
  `review` (write comments and approve / request changes) and `integrate` (fast-forward merge into
  `main`). Neither is granted by default.
- **Review policy of the repo** (set by the human):

| Mode | Who reviews | Who integrates into `main` | Typical permission ratio |
|---|---|---|---|
| **auto** | maintainer Bot | maintainer Bot (human is notified and can revert) | Bot has `review` + `integrate`; worker permission ≤ L1; no protected path touched |
| **assisted** (default) | maintainer Bot | **human clicks "integrate"** | Bot has `review`; worker is L2 / L2+; medium risk |
| **manual** | maintainer Bot only comments (advisory) | human reviews and integrates | Bot lacks `review`, or a protected path is touched |

Hard rules that apply in every mode:

- **Protected paths are always `manual`**: `.github/`, `AGENTS.md`, security/permission modules, and
  the files listed in `05-security.md`. The maintainer may only comment there.
- **The higher the worker's permission, the higher the automation threshold.** `auto` requires the
  worker to be ≤ L1; L2/L2+ caps the repo at `assisted`.
- The human can force `manual` on a single submission at any time.
- Every decision is audited with its actor and mode, e.g.
  `Bot A (maintainer) · submission #n · approve · mode auto`; human decisions are recorded
  separately.
- No Bot ever pushes to `upstream`; the only upstream action is a human-triggered PR.

M4 renders the policy (settings page, submission header line, audit rows) and maps the existing
approve/reject to the simplest `assisted` form. Policy enforcement and the `integrate` capability are
M5 backend work.

## 6. Real-time turns and interruption

The current model is task-driven: dispatch a task, poll `task.status`, wait for the result. That is
what the code deliberately did in S10 D12 (`session/update` notifications were counted and dropped),
and it is not enough for a live Bot surface.

M4 adopts a **turn model** on the existing WebSocket subscription mechanism:

- Event kinds: `bot.turn` (start / end with `stopReason`), `bot.message` (agent output chunks and
  final messages), `bot.tool` (tool-call started / updated / finished). Topics ride the existing
  `subscribe` + `EventHub` path with per-connection sequencing.
- **Interrupt**: a new control action cancels the current turn — since A01 that is
  `runner.NativeSession.cancel()` → `LoopRuntime.abort(run_id)` (no agent subprocess, no
  `session/cancel` notification) — and ends it with `cancelled`; the workstream, branch, and queued
  user messages are preserved.
- **M4 scope:** streaming and interruption operate on the existing per-task session; session
  lifetime does not change. **M5 scope:** one persistent session per Bot across tasks/turns
  (Rakazo-style continuity), including reconnect/resume policy.
- This design supersedes S10 D12; the reversal is recorded here rather than silently changed in
  code.
- **Agent-boundary direction (D16 → D24):** the embedded runtime studied in Rakazo replaces the
  adapter layer. **Recorded amendment (A03):** this paragraph originally deferred the runtime
  replacement to M5; A01 landed it inside the M4 wave (ACP deleted, `runner.py` + `runtime/loop.py`
  in the dispatch path). What remains M5-shaped is the *product* surface around it (persistent
  per-Bot sessions, routines). See [`12-rakazo-borrowing.md`](12-rakazo-borrowing.md) and
  [`A01`](issues/A01-acp-removal.md).

## 7. UI information architecture

### 7.1 Shell and navigation

- **Default view is chat-first** (Rakazo's shape): the rail has three separate sections — **Bots**
  (grouped into folders), **群聊** and **仓库** — the main area shows the selected conversation, and
  a right panel carries that conversation's details. Bots are **global**; they are not bound to a
  repo. Bots can be managed in folders: a folder is collapsible and acts like a directory.
  Rows are draggable: a Bot can be reordered inside a folder or dragged into another folder;
  group-chat and repo lists reorder the same way.
- **Repos are chats too**: a repo entry sits in the same rail after Bots and groups, with stacked
  Bot avatars and a preview. Opening it shows the repo view whose **first and default tab is
  Bots** — the repo's group chat (centered pill, multi-Bot thread, composer) — followed by the
  GitHub-shaped tabs (Code / Issues / Pull requests / Actions / Projects / Security and quality /
  Insights).
- **`+` opens a menu**, Rakazo style: 新建 Bot / 导入智能体 / 新建群聊 / 新建分组 / 添加仓库.
  Adding a repo asks for a name, local path, optional upstream and the participating Bots; creating
  a group asks for a name and 2–10 Bots. Both open as **centered dialogs** with a member picker that
  can select a whole folder or individual Bots. Groups have no repo binding.
- **Workstreams still bind a Bot to a repo at work time**: a Bot is allocated a workstream branch
  in a repo, and its Workspace tab shows that checkout. The repo remains the space that owns code,
  branches, workstreams and submissions.
- **Group chats**: 新建群聊 creates a group — name, 2–10 members and a member filter. Groups
  appear in the rail with stacked avatars and open a multi-Bot thread. There is no separate
  "repo group" concept: a repo already is a group chat plus repo context.
- Right-sidebar toggles stay per surface: the Bot conversation header collapses the details panel;
  the Code branch row collapses About.

### 7.2 Visual language

The shell uses the Rakazo-derived tokens (§13 D17, dark by default): monochrome ink, bot identity
colours as the only hues, Rakazo radii, type scale and control sizes. The reference area shares the
palette but keeps GitHub's layout and information architecture.

**Motion** is part of the language: folders grow/collapse (max-height + opacity, ~220ms), the right
panel slides by animating the grid track (~220ms) while its content fades, dialogs and menus
fade/scale in (~160–200ms, `cubic-bezier(.2,.8,.2,1)`), pages fade on tab switch, and buttons/rows
have short hover/press transitions, and rows that shift during a drag animate to their new
position (FLIP, ~180ms). `prefers-reduced-motion` turns all of it off. The signature element is the
conversation where agent turns meet git-native review: tool cards and diff cards are the Bot's
work, and submission / review-round events from the maintainer appear in the same stream.

### 7.3 Bot conversation and group chat

**Bot view** — the same chat interface as a group: a centered pill (avatar, name, status) instead
of a header row; body: turn stream with user/Bot messages, tool cards, diff cards,
submission/approval cards and policy chips; footer: one composer pill (`+`, input, send/stop).
Right panel tabs:

| Tab | Content | Data source |
|---|---|---|
| Workspace | checkouts: workstream (path, branch, clean/dirty, lease) and optional fix checkout; open path / release; "workspace = the Bot's computer" | `worktree.list` |
| Submissions | review requests from this Bot: round, state, decision, open on the submission page | submission data |
| Memory | charter; `AGENTS.md` / `README.md` injection; context budget | `memory.charter.get`, `memory.context.preview` |
| Routines | **this Bot's** routines: empty state, create entry, per-Bot run history (M5) | — |
| Apps | runtime status; git-platform adapters / MCP are M5 | `agent.list` |
| Settings | permission, review policy, capabilities, audit | `bot.set_permission`, policy |

**Group view** — a centered header pill (stacked avatars + group name), messages from several Bots,
a composer addressed to the group, and a group-info panel: name, members, repo binding (optional).
While creating, the right panel becomes the new-group form instead (name, members with filter and
checkboxes, 2–10 validation, optional repo binding, cancel/create).

Status semantics (must not lie):

| Status | Meaning |
|---|---|
| `idle` | no active turn, no submission awaiting action |
| `running` | a turn is executing |
| `waiting review` | has an open submission or a review round awaiting the human/maintainer |
| `error` | the last turn or submission failed; needs attention |

### 7.4 Repository pages (git-remote shape)

The repo area stays GitHub-shaped. Tabs keep the reference names verbatim; content is real data or
an honest empty state.

| Tab | Real source | Notes |
|---|---|---|
| **Bots** (product, first tab, default) | the repo's group chat: centered pill, multi-Bot thread, composer; each Bot works in its own git worktree | thread/group data, turn events |
| Code | branch selector, file table, README, last commit, About sidebar | needs `repo.tree`, `repo.readme`, `repo.commits` |
| Pull requests | **submissions** (local review requests) | rows are labelled "local · not pushed"; never presented as remote PRs; the submission page presents review rounds as product-styled comment cards (identity avatars, file anchors, quiet actions) with the round diff on top |
| Issues | none today | honest empty state |
| Actions | task runs / turns | "runs" view over tasks |
| Projects | none today | honest empty state |
| Security and quality | `audit.list`, permission gate, path/secret redaction | real-ish |
| Insights | commit/contributor/language statistics where real | subpages without real data show the reference empty copy |
| About | fork header, description/topics, releases (tags), contributors, languages | read-only; fork/upstream derived from remotes |

Fork/upstream metadata (About block): derive `fork of owner/repo`, `main ↔ upstream/main`,
ahead/behind from a remote named `upstream`; if no such remote exists, show "upstream not
configured" (never guess). Display only in M4; sync/push is M5.

## 8. Prototype v3 and the frozen contract

Deliverables on this branch, in order:

1. **`postel-studio-proto-v3.html`** — the final clickable prototype: chat-first shell (global Bot
   and group rail, secondary repo list), Bot conversations, group chat + create form, repo view
   with the 7 reference tabs (no Bot tab), all 11 Insights subpages, Code page with README/About, team panel, submission (PR) page with review
   thread and rounds, the Rakazo-style Bot surface (inner Bot list + conversation + Workspace /
   Submissions / Memory / Routines / Apps / Settings), inbox, review policy + capabilities, fork/
   upstream header, dark and light themes, plus honest empty states.
2. **`prototype/CONTRACT.md`** — per-page table: element → protocol method (or "derived") → honest
   empty state. Data-bearing elements in the HTML carry machine-checkable annotations:
   `data-source="<method>"` and, where applicable, `data-empty="<copy>"`. A small completeness check
   in `tools/acceptance/` fails when a page has data elements without annotations.
3. **Frozen sha** recorded in `CONTRACT.md`; parallel page work cites it.
4. **State specification** — data and honest-empty are drawn per page; `loading` / `error` /
   `disconnected` are covered by one state table in the contract instead of being drawn per page.
5. **Screenshot baseline** — prototype rendered at 1440×900 and 1280×800, dark and light.

## 9. API additions (shapes, not implementations)

| Area | New methods (proposals) | Caps (U16 pattern) |
|---|---|---|
| Code page | `repo.tree`, `repo.readme`, `repo.commits` | tree ≤ 1000 entries, README ≤ 256 KiB, commits ≤ 100/page; `truncated: bool`; byte caps enforced inside `gitops` |
| Repo About | `repo.stats` (languages, contributors), `repo.tags` | bounded; derived from tracked files and commit log |
| Team panel | `bot.roster` (status, current turn elapsed, completed counts per repo) | one call per repo |
| Submissions | `workstream.*`, `submission.submit / review / integrate / comment`, `submission.list` | ≤ 3 methods per slice |
| Live turns | event kinds on existing subscriptions; `bot.interrupt` control | per-connection sequence already exists |

All new methods follow `07-api-contract.md` conventions: existing error codes only, camelCase payloads,
`truncated` flags, no user input echoed in errors.

## 10. M4 vs M5 boundary

| Area | M4 (this milestone) | M5 (separate design thread) |
|---|---|---|
| UI parity with prototype | full | — |
| Streaming turns + interrupt | yes (per-task session) | persistent per-Bot sessions |
| Submissions / review rounds UI | rendered, mapped to current candidates | real enforcement + `integrate` capability |
| Review automation modes | settings + badges rendered | policy enforcement |
| Fork/upstream header | read-only derived | remote sync, PR creation, platform adapter |
| Bot↔Bot messaging / delegation | not built | `send_message`-style inbox, delegation, maintainer `delegate` |
| Routines / integrations / identity proxy | reserved empty states | design + implementation |
| Agent runtime | embedded Python runtime replaces the adapters (A01 landed this; UI rendered) | persistent per-Bot sessions, routines |

## 11. Slices (serial contract work first, then parallel)

1. **Contract freeze** — this design + prototype v3 + CONTRACT (docs-only).
2. **Shell + static split** — rail, breadcrumb, tab bar, team panel, theme toggle; split inline
   CSS/JS into static files served by the kernel (no bundler); adapt the docs gate that reads page
   ids from `assets.py`.
3. **Screenshot harness** — fixed viewports, dark/light, structural assertions first, pixel diff
   second; local/acceptance only.
4. **Parallel page lines**, each citing the frozen contract sha: Code page; PR/submission page;
   Actions/Security/Insights; Bot page + team panel; inbox + dispatch; Issues/Projects empty states.
5. **Polish** — focus order, keyboard, contrast, density, copy; update `03-ui-spec.md` to match the
   shipped UI.

## 12. Acceptance

- **Prototype parity checklist** (`03-ui-spec.md` §7, amended by D18/D19): chat-first default with
  the global Bot/group rail; the repo view carries the 7 reference tab names verbatim and in order
  (no Bot tab); group creation validates 2–10 members and offers optional repo binding; 11 Insights
  subpages switchable with real empty-state copy; light/dark readable; every inbox action traceable
  to a protocol method.
- **Screenshot evidence per slice** at the fixed viewports, against the frozen prototype.
- **Real data only**: every displayed value comes from a protocol method; the prototype's mock data
  must never leak into the product. Missing data uses the honest empty state from the contract.
- **Invariants preserved**: `data-state` machines, per-panel request tokens, disconnect behavior,
  zero-`innerHTML` (single recorded exception: sanitized README output through one helper, see §13),
  no secret/path leakage, all gates green, per-slice DoD and budget.

## 13. Ruled decisions

| # | Decision | Ruling |
|---|---|---|
| D1 | Fidelity bar | (a) structure + verbatim text, component-level close; pixel clone not required |
| D2 | Frontend delivery | (b) static CSS/JS served by the kernel, **no bundler** |
| D3 | README rendering | (a) server-side markdown → HTML with a strict sanitizer and allowlist; two new dependencies; zero-`innerHTML` gets one recorded, tested exception |
| D4 | GitHub tab mapping | Code / PRs / Actions / Security / Insights real; Issues / Projects honest empty; candidates are "local submissions", never remote PRs |
| D5 | Bot↔repo model | **superseded by D18**: Bots are global; a repo binds a Bot only at work time through a workstream |
| D6 | Naming | **Bot** (not Agents) |
| D7 | Screenshot acceptance | 1440×900 + 1280×800, dark + light, local/acceptance only; structural assertions primary |
| D8 | Repo read APIs | U16-style caps and `truncated` flags; shapes in §9 |
| D9 | Review automation | three modes (auto / assisted / manual) driven by granted capabilities + worker permission + protected paths; **`auto` is the default** (2026-11-30, protected paths and worker permission still gate it) and M4 renders it |
| D10 | Rework model | workstream + optional fix branch; WIP checkpoint before rebase; delta review round; ff-only integration; worker rebases afterwards |
| D11 | Worktree policy | bot checkout only; two checkouts max; `reset --hard` allowed only in the Bot's own checkout after a verified submission/integration, audited; user working tree never reset |
| D12 | Real-time | turn events + interrupt in M4; persistent sessions in M5; S10 D12 is superseded by this decision |
| D13 | Shell ownership | the global rail lists **repos only**; Bots are repo members |
| D14 | Bot tab | the repo gets a **Bot tab before Code, and it is the default landing tab**; the Bot surface uses Rakazo's chat-first shape (inner Bot list, conversation, right panel) with our git review events; the former right-column team panel is removed, and the seven reference tab names stay verbatim after Bot |
| D18 | Chat-first shell | Bots and groups live in the global rail; the default view is the chat; repos are a secondary rail list and open the GitHub-shaped view without a Bot tab |
| D19 | Group chats | groups are first-class conversations: 2–10 Bots, a member filter, a centered group header; **no repo binding** (revised) |
| D20 | Repo = chat + repo context | a repo is added from the `+` menu (新建 Bot / 导入智能体 / 新建群聊 / 添加仓库) and lives in the rail as a chat entry; opening it shows the repo view with **Bots as the first/default tab** (the repo group chat), followed by the seven reference tabs; the Bot conversation uses the same chat interface as a group |
| D21 | Bot folders + create dialogs | Bots live in collapsible folders (folders act as directories); group and repo creation are centered dialogs whose member picker selects by folder or individually |
| D22 | Drag management | every rail row is draggable: reorder within a list, move a Bot between folders (folders open on drag-over); rows that shift animate with a FLIP transform (~180ms); folder counts update live |
| D23 | Motion | subtle Rakazo-style transitions for folders, the right panel, dialogs, menus, page switches and press states; disabled under prefers-reduced-motion |
| D24 | Native runtime | the agent runtime is a Python port of Rakazo's design (contracts, events, tool loop, sessions, approvals); ACP is removed | 
| D25 | Remote compatibility | GitHub adapter → Postel Remote Protocol (normalised domain) → app; Gitee/GitCode are later adapters on the same seam |
| D26 | Budget retired | `src/` ≤1000 lines / ≤12 files is no longer a rule; one reviewable user-path slice is |
| D27 | Markers | `<postel-b-ULID>` / `<postel-m-ULID>` invisible on GitHub, rendered by our app; deleted Bots keep tombstones |
| D28 | Build target | [15-build-plan-70.md](15-build-plan-70.md) defines the 70–80% product, slices, DAG and milestones |
| D15 | Stay Python | no TypeScript/Node/Postgres pivot and no fork of Rakazo; its design language and agent-core architecture are reimplemented in our Python/HTML/CSS stack (see [`12-rakazo-borrowing.md`](12-rakazo-borrowing.md)) |
| D16 | Retire ACP | the embedded in-process agent runtime replaces ACP adapters — **landed in A01 (M4 wave)**; the original "M5 work, issue #43" timing was overtaken by doc 15's build plan (D24) |
| D17 | Visual language | the **whole prototype** now uses a Rakazo-derived token set — monochrome ink, bot identity colours, Rakazo web palettes, dark default, Rakazo radii/type/control sizes. The GitHub-shaped reference area keeps GitHub's **layout, information architecture and component structure**, not its palette (supersedes the earlier product-area-only split) |

## 14. Non-goals

- No multi-user, no remote hosting, no cloud sandbox; the kernel stays loopback-only.
- No L4 merge for Bots; no Bot ever pushes to `upstream`; the upstream PR is human-triggered.
- No fake GitHub numbers (issues, projects, actions metrics); empty states must be honest.
- No group chat / voice / pages (Rakazo features outside this product's scope).
- M4 does not change the security model; identity proxy for upstream actions is M5.

## 15. References

- Prototype baseline: [`prototype/README.md`](prototype/README.md),
  [`prototype/postel-studio-proto-v2.html`](prototype/postel-studio-proto-v2.html), screenshots under
  [`shots/`](shots/).
- UI spec and acceptance: [`03-ui-spec.md`](03-ui-spec.md) §2, §6, §7.
- Process: [`04-task-breakdown.md`](04-task-breakdown.md) §1, [`09-slice-dod.md`](09-slice-dod.md),
  [`../LANGUAGE.md`](../LANGUAGE.md).
- Protocol conventions: [`07-api-contract.md`](07-api-contract.md), [`05-security.md`](05-security.md).
- Borrowed design/architecture reference and attribution: [`12-rakazo-borrowing.md`](12-rakazo-borrowing.md)
  and [`../../NOTICE`](../../NOTICE).
