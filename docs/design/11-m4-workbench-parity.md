# 11 · M4 — Workbench parity, Bot collaboration, and review automation (design)

**Status:** draft for review (2026-11-29). This document is the design half of M4; the final
prototype (`postel-studio-proto-v3.html`) and the frozen contract (`prototype/CONTRACT.md`) land on
the same branch. No implementation code is part of this design.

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
- **Interrupt**: a new control action cancels the current turn (ACP `session/cancel`) and ends it
  with `cancelled`; the workstream, branch, and queued user messages are preserved.
- **M4 scope:** streaming and interruption operate on the existing per-task session; session
  lifetime does not change. **M5 scope:** one persistent session per Bot across tasks/turns
  (Rakazo-style continuity), including reconnect/resume policy.
- This design supersedes S10 D12; the reversal is recorded here rather than silently changed in
  code.
- **Agent-boundary direction (D16):** the embedded-runtime model studied in Rakazo replaces the
  ACP adapter layer. M4 keeps the current ACP-backed behavior and renders its states; the Python
  embedded runtime (threads, runs, tools, approvals, routines as slices) is M5 work, planned in
  issue #43. See [`12-rakazo-borrowing.md`](12-rakazo-borrowing.md).

## 7. UI information architecture

### 7.1 Focus model and navigation sync

Selection state is `(repoId, botId?, branch?)`.

- **The global rail lists repos only.** Bots are members of a repo; there is no global Bot
  destination and no Bot list in the rail. A repo is the space that owns code, branches, Bots,
  workstreams, and submissions.
- **The Bot tab is the repo's first tab and its default landing tab.** Opening a repo shows the
  Bot tab, not Code: the product's first question is "what are my Bots doing in this repo?", and
  the GitHub-shaped pages are the reference surface behind it. The seven reference tab names stay
  verbatim and in order after it.
- **Repo focus** — the GitHub-shaped pages in the main area; the rail selects the repo.
- **Bot tab** — the Rakazo-style Bot surface (inner Bot list + conversation + right panel). It is a
  sibling tab of Code, not a sub-page: breadcrumb stays `owner/repo`, the tab bar stays visible,
  and the selected Bot lives in the inner list. `botId` is part of the selection state, not the
  address bar.
- Clicking a Bot's workstream/submission branch on the Bot tab opens the repo's Code tab at that
  branch.
- Clicking a branch on a repo page does **not** hard-switch the main area: the branch row shows
  its owning Bot with an "Open in Bot tab" action, so users do not lose repo context.

### 7.2 Shell, Bot tab, and why the Bot surface exists

- 252px collapsible rail (64px collapsed): **repos only** — a monogram tile, name,
  `owner/repo`, pending-review badge — plus an environment footer (state root, kernel and
  agent-channel status). Collapsed mode keeps the tiles and a status dot; a round handle on the
  rail edge toggles it.
- Compact top bar: repo tile + breadcrumb `owner/repo` + visibility pill on the left, a quiet
  search pill on the right; no second explanatory line.
- **Settings** opens as a **right-side panel** (rail gear above the environment footer), following
  Rakazo's settings shape: a left nav (通用 / 模型 / 审批 / 仓库 / 记忆 / 工作区 / 更新) over
  grouped rows with segmented controls, switches and selects. It is a drawer anchored to the right
  edge, not a centered dialog. Routines are **per Bot**, so 例程 is not a global settings page. 通用 holds appearance
  (theme: follow system / light / dark, persisted), density, language/timezone and chat toggles;
  模型 / 审批 / 仓库 / 记忆 / 工作区 describe the real protocol-backed state; 例程 and data
  export stay honest M5 placeholders. Theme control lives here, not in the header.
  Tab bar with **Bot** first (a live dot when a Bot is running), then Code, Issues, Pull requests,
  Actions, Projects, Security and quality, Insights. Fork/upstream metadata lives in the About
  sidebar as a small block instead of a full-width banner.
- **Bot tab** is the Bots entry point; the former right-column team panel is gone. The inner list
  carries the DSH-style member information instead:
  - each Bot row: avatar, name, last activity snippet, relative time, status dot;
  - a summary line above the list (`N running · M waiting · K done`) and an environment strip
    (state root, kernel / agent-channel status);
  - workstreams and submissions are attached to the selected Bot's right panel, not duplicated in
    the list.
- **Right-sidebar toggle** lives where the old repo button was: in the Bot conversation header it
  collapses the details panel; the Code page carries the same control at the end of its branch row
  for the About sidebar. Collapsing widens the main area; the icon state reflects it.
- **Bot surface** follows Rakazo's chat-first shape: an inner Bot list on the left, the conversation
  as the primary surface, and a right-hand panel of Bot details. It uses the Rakazo-derived tokens
  (D17) — one design system, not a second skin. Its **signature element** is the conversation
  where agent turns meet git-native review: tool cards and diff cards are the Bot's work, and
  submission / review-round events from the maintainer appear in the same stream.

### 7.3 Bot tab

Three columns, all inside the repo's Bot tab. The surface uses the Rakazo-derived tokens
(§13 D17, dark by default); the reference area shares the same palette but keeps its GitHub-shaped
layout and information architecture.

1. **Inner Bot list** — this repo's Bots: avatar, name, last activity snippet, relative time,
   status dot; select one. Creating a Bot is the `+` in the list header (Rakazo's pattern), not a
   full-width row; it opens the new-Bot dialog: name, a shape grid and identity-colour swatches
   with a live preview, permission, then cancel/create. A created Bot appears in the list. This list exists only inside the Bot surface; the global rail never grows a Bot
   list.
2. **Conversation** — header: avatar, name, status chip, permission, agent channel, workstream
   branch (no action buttons: the repo is reachable from the rail and breadcrumb, and stop lives in
   the composer). Body: turn stream — user and Bot messages, tool
   cards (read / edit / run), diff cards, submission and review-round event cards, policy system
   chips. Footer: one Rakazo-style composer pill — `+` on the left, the input in the middle, and
   one circular control on the right that sends when there is text and turns into stop when the
   box is empty during a running turn (the DSH pattern); no separate interrupt button. Messages
   typed during a turn queue ("queued in the current turn").
3. **Right panel** with tabs (collapsible with the top-bar right-sidebar toggle):

| Tab | Content | Data source |
|---|---|---|
| Workspace | checkouts: workstream (path, branch, clean/dirty, lease) and optional fix checkout; open path / release; "workspace = the Bot's computer" | `worktree.list` |
| Submissions | review requests from this Bot: round, state, decision, open on the submission page | submission data |
| Memory | charter full text (read-only; editing is a later slice); `AGENTS.md` / `README.md` injection status; context budget | `memory.charter.get`, `memory.context.preview` |
| Routines | **this Bot's** routines: empty state, create entry and run history (M5); routines are bound to the Bot, not the repo or the app | — |
| Apps | agent channel status; git-platform adapters / MCP are M5 design work | `agent.list` |
| Settings | permission change (`bot.set_permission`), review policy, review/integrate capability toggles (human-only), audit link | `bot.set_permission`, policy |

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
| **Bot** (product, first tab, default) | Rakazo-style Bot surface: inner Bot list, conversation, right panel (Workspace / Submissions / Memory / Routines / Apps / Settings) | `bot.roster`, turn events, `worktree.list`, submission data |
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

1. **`postel-studio-proto-v3.html`** — the final clickable prototype: repo-only rail, the product
   Bot tab (first tab, default landing) followed by the 7 reference tabs, all 11 Insights subpages, Code page with README/About, team panel, submission (PR) page with review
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
| Agent runtime | current ACP-backed behavior unchanged; UI rendered | embedded Python runtime replaces ACP adapters (D16) |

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

- **Prototype parity checklist** (`03-ui-spec.md` §7, amended by D14): the product **Bot** tab is
  first and the default landing tab; the 7 reference tab names follow verbatim and in order; 11
  Insights subpages switchable with real empty-state copy; light/dark readable; every inbox action
  traceable to a protocol method. Plus the shell elements in §7.2.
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
| D5 | Bot↔repo model | (a) repo-scoped Bots; rail groups by repo |
| D6 | Naming | **Bot** (not Agents) |
| D7 | Screenshot acceptance | 1440×900 + 1280×800, dark + light, local/acceptance only; structural assertions primary |
| D8 | Repo read APIs | U16-style caps and `truncated` flags; shapes in §9 |
| D9 | Review automation | three modes (auto / assisted / manual) driven by granted capabilities + worker permission + protected paths; `assisted` is the default and M4 renders it |
| D10 | Rework model | workstream + optional fix branch; WIP checkpoint before rebase; delta review round; ff-only integration; worker rebases afterwards |
| D11 | Worktree policy | bot checkout only; two checkouts max; `reset --hard` allowed only in the Bot's own checkout after a verified submission/integration, audited; user working tree never reset |
| D12 | Real-time | turn events + interrupt in M4; persistent sessions in M5; S10 D12 is superseded by this decision |
| D13 | Shell ownership | the global rail lists **repos only**; Bots are repo members |
| D14 | Bot tab | the repo gets a **Bot tab before Code, and it is the default landing tab**; the Bot surface uses Rakazo's chat-first shape (inner Bot list, conversation, right panel) with our git review events; the former right-column team panel is removed, and the seven reference tab names stay verbatim after Bot |
| D15 | Stay Python | no TypeScript/Node/Postgres pivot and no fork of Rakazo; its design language and agent-core architecture are reimplemented in our Python/HTML/CSS stack (see [`12-rakazo-borrowing.md`](12-rakazo-borrowing.md)) |
| D16 | Retire ACP | the embedded in-process agent runtime replaces ACP adapters; M4 renders current behavior, the runtime replacement is M5 and sliced in issue #43 |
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
