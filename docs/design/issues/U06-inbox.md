# U06 · Inbox — real counts and rows, rail badge, dispatch dialog, hand-to-maintainer

- **Milestone** M4 · **Slice** U06 (doc 15 §4 E6) · **Depends on** U01a (rail shell), U01b (dialog
  language), U04 (repo chrome/tabs), D04b (`submission.*` / `review.*` / `workstream.*` /
  `task.dispatch`), V03/V04/V05 (merged services) — all merged at `1c3d2a350`.
- **Timeline**: tree `tree-92eb356242ea5b26`, task `task-53`
- **User path**: open a repo → click the **inbox count badge** on its rail row (or the `收件箱`
  link in the repo chrome) → the inbox page opens for **that repo only**. The side-nav shows the
  four counts from the server; the tab bar filters the rows; a row expands into its real detail and
  can be **handed to review** (`review.start`). `派活给 Bot` opens a centered dialog (Bot picker +
  workstream + prompt) that **really dispatches** (`task.dispatch`); the kernel's answer is the only
  source of the task id, and the dialog never invents a row.
- **Baseline**: `docs/design/prototype/postel-studio-proto-v3.html` `#pg-inbox` (`P:1569–1597`):
  `.with-side` (`240px + 1fr`), side-nav (`收件箱` + four counts + `说明`), header
  (`变更收件箱` 20px/400, `local · not pushed`, primary `派活给 Bot`), three-tab tabbar, rows with
  24×24 avatar / title link / meta / mono stat. Rulings **Q9** (design the dispatch dialog from
  U01b's centered-dialog language) and **Q11** (no rail inbox entry in v3 — put the entry on the
  repo row plus a repo link).
- **Gate**: rows `U06-S01…S10` in [`22-ui-parity-checklist.md`](../22-ui-parity-checklist.md) §13.
- **Frames (all merged in D04b)**: `submission.list`, `submission.get`, `review.start`, `bot.list`,
  `bot.get`, `workstream.list`, `workstream.allocate`, `task.dispatch`, plus the `task.updated`
  event topic.

## 1. Scope, and what this slice deliberately does not do

In scope:

1. **Inbox page** (D1/D2): a new top-level shell view `#view-inbox[data-state]` that mirrors the
   prototype's `#pg-inbox` layout: `.with-side` side-nav with the four counts and the `说明` block,
   header with the `local · not pushed` pill and the `派活给 Bot` button, the three-tab tabbar, and
   the rows.
2. **Real data only** (D3): rows come from `submission.list {repoId, limit}`; the **four counts come
   from the server's `counts` object** (computed over the repo's whole set, before the row cap) and
   are never recomputed from the rows the page happens to draw. A row's diff stat, round count,
   comment count and policy come from `submission.get {submissionId}` (the list row has no stat
   columns — proved by `tests/test_u04_repo_views.py::test_submission_list_shipped_but_its_row_lacks_the_cells_the_pr_row_draws`).
3. **Rail entry (Q11)** (D4): a count badge `.icnt[data-inbox]` on the rail repo row **and** a
   `收件箱` link with the same count in the repo chrome. Both select that repo and open its inbox;
   only one repo's inbox is shown at a time.
4. **`派活给 Bot` (Q9)** (D5/D6): a centered dialog built from U01b's `.modal` language — Bot
   picker (`bot.list`), workstream picker (`workstream.list`, plus `自动分配` →
   `workstream.allocate`), prompt — that dispatches through `task.dispatch`. The kernel's `queued`
   answer gives the task id; `task.updated` drives the live state on the page. Every failure is the
   mapped error, inline, with no row and no task created by the page.
5. **Hand-to-maintainer** (D7): a row action calls `review.start {submissionId}`. M4's
   `NoMaintainerRoster` answers `none`, so the policy record reports `NO_REVIEWER` and
   `effective:"manual"`; the row **says so** instead of naming a reviewer nobody assigned. The
   hand-off is persisted in the submission/round rows (state, `updatedAt`, `reviewerBotId:null`) and
   is verified from the same state root after the click.
6. **Honest states** (D8): `idle` (no repo selected) / `loading` (skeleton) / `ready` / `empty`
   (exact prototype copy) / `error` (mapped code + retry) and a `disconnected` banner that keeps the
   last render. Every loader owns a request token.
7. **Attribution** (D9): every data-bearing element carries `data-source`; elements with an empty
   state carry `data-empty` (Q20).

Out of scope, and where it lands:

| Not here | Why, and where it lands |
|---|---|
| The submission page (rounds, comments, decisions, integrate) | U05. A row expands an inline summary read from `submission.get` and says the full page is U05 — it never fakes a decision surface. |
| `submission.create` on the Bot's behalf | V07 wires the worktree row so submit→review→integrate has a happy path; the M4 runtime's run output is still a **candidate** (M2). U06 proves the inbox updates from a real submission (created through the real frame in acceptance), not that a run produces one. |
| Pushing / remote PR states | M5 (doc 11 §10). The page states `local · not pushed` for every row, as the prototype does. |
| A maintainer assignment field | Doc 19 §9's open question; M4's `ReviewerSource` is honestly empty (D7). |
| A 9th repo tab | U04-S04 freezes the eight-tab UnderlineNav; the repo entry is a chrome link, not a tab. |
| Deleting the M2 `#inbox` workbench panel | U04's codemap note: the M3 panels stay until U09 absorbs them. The legacy panel is untouched and its S12 tests stay green. |

## 2. Decisions (contract — implementation may change shape, not these names)

### D1 · The inbox is a top-level shell view, not a repo tab and not a rail section

`#main-pane[data-view="inbox"]` shows `#view-inbox`. Why not the alternatives Q11 lists:

- **A 9th repo tab** would break U04-S01/S04 (eight tabs, frozen order) and the tests that pin the
  tab count (`tests/test_inbox_list.py::test_no_new_top_level_tab_and_entry_uses_repo_row`).
- **A rail section** contradicts v3, which has no rail inbox section (Q11's premise).
- The prototype's inbox is a **page** (`#pg-inbox`, `P:1569`), sibling to the repo page — so a view
  is the faithful shape.

The view keeps `selectedRepoId` as its scope. Opening it never changes the repo selection; it shows
the repo whose badge/link was used (`#ix-repo` prints that repo's name from `repo.list`). Clicking
the rail row itself still opens the repo view (U01a/U04 unchanged).

### D2 · Side-nav, tab bar and the row anatomy are the prototype's

Copied from `P:1571–1597`:

- `.with-side { grid-template-columns: 240px minmax(0,1fr); gap: 24px }`.
- Side-nav: `收件箱` heading, then `待审 / 要求修改 / 进行中 / 已完成` (each `N`), then `说明` and the
  note *“收件箱是产品区：一单 = 一个本地提交。GitHub 的 Pull requests 是参照页，这里的语义不同。”*
- Header: `<h2>变更收件箱</h2>` at 20px/400, `.pill-local` `local · not pushed`, primary
  `派活给 Bot`.
- Tab bar: `待审 / 要求修改 / 已完成` with `.n` count pills.
- Row: `.inbox-row` (`padding:11px 16px`, top border, hover `--row-hover`), 24×24 `.avatar-mini`,
  `.title` link, `.meta` at 11.5px muted (Bot name + state label + detail), right-aligned mono
  `.stat` (`+48 −12 · 2 小时前`).

The row is a `div[role=button]` (not the prototype's `<button>`) because it carries the hand-off
action; a `<button>` inside a `<button>` is invalid. Title/meta/stat are inside `.mid`/`.stat` so the
anatomy the checklist names is unchanged.

### D3 · Counts are the server's; buckets are a documented mapping

`submission.list`'s `counts` covers all seven states and is **unfiltered**, so a count can never
disagree with the set it summarises. The UI maps it to the prototype's four items:

| Item | States | Meaning |
|---|---|---|
| `待审` | `open` + `in_review` | submitted, no decision yet |
| `要求修改` | `changes_requested` | the reviewer asked for changes |
| `进行中` | `in_review` (a **subset of `待审`**) | review already started |
| `已完成` | `accepted` + `merged` | decided in the submission's favour |

`rejected` and `abandoned` are terminal but not “completed”; rendering them inside `已完成` would
be a false label, so they get two **conditional** side-nav items (`已拒绝 N`, `已放弃 N`) that only
appear when non-zero. The sum of all six items therefore equals the repo's total submissions; `进行中`
is a cross-cutting subset, not a sixth bucket.

All six numbers are read from `counts` — never counted from `rows`, never incremented locally. The
tab bar's three counts are the same three numbers (the tab bar has no `进行中` tab, as in the
prototype). Filters are:

- `待审` tab → `open` + `in_review`
- `要求修改` tab → `changes_requested`
- `已完成` tab → `accepted` + `merged`
- side-nav `进行中` → `in_review` (the `待审` tab stays highlighted: it is a subset)

Rows are the server's list (newest first, capped by `limit ≤ 100`); when the counts imply more
submissions than the returned page, the page shows `显示前 N 条（共 M）` — never a silent truncation.

### D4 · Q11's entry: rail badge + repo-chrome link, one repo at a time

- Rail: `renderRailRepos` appends `<span class="icnt" role="button" tabindex="0" data-inbox>` only
  when the count is **known and > 0** — an unknown count (read failed) renders no number (an unknown
  count is not zero) and the element carries `data-inbox-state="unknown"` + a title saying so.
  Clicking/keying it stops propagation, selects the repo and opens the inbox.
- Repo chrome: `<button id="repo-inbox-link" class="repo-inbox-link" data-inbox>` placed **before**
  the search box (the search must stay flush right — U04-S02 measures that). It prints `收件箱` and
  the same count pill; it appears only for a selected repo and carries `data-source`.
- Both counts come from `submission.list {repoId, limit:1}` — the same frame the page uses, so the
  badge and the painted counts cannot drift. Refresh points: `repo.list` render, selecting a repo,
  an inbox action's response, and re-read on reconnect.

### D5 · Q9's dialog: Bot picker + workstream + prompt, dispatching for real

`#dispatch-modal` follows U01b's language exactly (`.modal > .modal-mask + .modal-panel`,
`popIn .2s` / `popOut .14s`, `.modal-h` with `✕`, `.modal-error`, footer `取消 / 派活`), and it is
added to the shared `DIALOG_IDS` / `openDialogElement` / Escape-Tab-trap machinery — not a second
dialog system.

| Control | Source | Behaviour |
|---|---|---|
| Bot | `bot.list {repoId}` | live roster only; options are `名字 · 权限`; no Bots → the dialog says so and disables 派活 (`data-empty`) |
| Workstream | `workstream.list {repoId}` filtered by the chosen Bot | options are `自动分配新工作流` + each **active** workstream's branch. When the Bot already has an active workstream it is **the default** — picking `自动分配` there would ask for a second active workstream and the kernel answers `BUSY`; `自动分配` is the path for a Bot with none. The list is read before 派活 enables (`dispatchWsLoading`), so nobody dispatches against a stale/empty list. A read error leaves only `自动分配` visible and says why. |
| Prompt | textarea | required, trimmed; `Enter` inserts a newline (`Ctrl/⌘+Enter` dispatches) |

Dispatch order (D6): if `自动分配` is selected, `workstream.allocate {repoId, botId}` first, then
`task.dispatch {botId, prompt}`. The **only** success signal is a `queued` task payload; the page
then closes the dialog, toasts `已派活给 <Bot>` and writes the kernel's answer into `#ix-note`
(`已派活 · 任务 <taskId> · 工作流 <branch> · 状态 queued`), which `task.updated` keeps current. No row
is added to the inbox by the page — a row appears only when the kernel has a submission (the page
re-reads `submission.list` on the next open/action).

### D6 · Dispatch errors and the run-active boundary

Any failure (`PERMISSION_DENIED` for an L0 Bot, `BUSY`/`RUN_BUSY` while a run is active,
`ALREADY_EXISTS`, `WORKTREE_CONFLICT`, `ADAPTER_UNAVAILABLE`, unknown `INVALID_PARAMS`) is rendered
**inline in the dialog** via the single `ERROR_TEXT` table, the button returns to enabled, and the
inbox rows/counts are untouched. When the workstream was allocated before the dispatch refusal, the
note says exactly that (`工作流 <branch> 已分配，但派活被拒：<原因>`) — the side effect is reported,
not hidden.

### D7 · Hand-to-maintainer surfaces `NO_REVIEWER` / `effective:"manual"`

The row action is `review.start {submissionId}` (no `reviewerBotId`: M4 has no maintainer). The
response is the updated submission; the row then re-reads `submission.get` for the policy and prints
`评审中 · 无维护者可指派（NO_REVIEWER）· 由你决定` (from `policy.effective` and
`policy.blockers[].code`). The row never names a reviewer, and the button becomes disabled with that
reason. `review.start` is idempotent (`in_review` → same row), so a second click cannot open a second
round. The hand-off's persisted record is the submission row (`state`, `updatedAt`) and the open
round (`reviewerBotId:null`); `audit.list` is the **permission** audit, not a review ledger, and V04
events have no sink in this kernel — so the page does not claim an audit entry it cannot read.
Recorded as a deviation in §5.

### D8 · States

`#view-inbox[data-state]` ∈ `idle | loading | ready | empty | error`; `loading` shows a skeleton (not
an empty state), `error` shows the mapped Chinese message plus `重试`, `empty` shows the prototype's
`还没有提交 · 派活给 Bot 后，它完成工作会在这里请求评审` from `data-empty` (the `派活给 Bot` button
stays enabled). On disconnect the page keeps the last render and shows `#ix-offline` — one banner,
no white screen. Every loader (`loadIx`, `refreshIxCounts`, the dialog's roster/workstream loads, the
per-row detail loads) owns a token so a late answer cannot paint a stale repo.

### D9 · `data-source` / `data-empty`

The rows box carries `data-source="submission.list"` + the prototype's `data-empty` copy; every
count span carries `data-source="submission.list#counts"`; the dispatch note carries
`data-source="task.dispatch"`; the hand-off button `data-source="review.start"`; the row's stat and
policy carry `data-source="submission.get"`; the rail badge and chrome link carry
`data-source="submission.list#counts"`. Nothing that shows a number is unannotated.

## 3. Boundary matrix

| # | Boundary | Expected (and where it is proved) |
|---|---|---|
| B1 | 0 submissions | `data-state="empty"`, exact copy, all six counts `0`, no rail badge, `派活给 Bot` still enabled (`#empty`) |
| B2 | many repos | badges are per repo and only appear for repos with pending (>0) submissions; opening repo A never paints repo B's rows/counts; switching repos clears the previous render (`#entry`, `#counts`) |
| B3 | kernel disconnected | `#ix-offline` banner + the last render kept (no empty state, no white screen); reconnect re-reads (`#entry`) |
| B4 | review already started | hand-off disabled with `评审中`; `review.start` called again is idempotent (one round, no state change) (`#handoff`) |
| B5 | no reviewer | `NO_REVIEWER` + `effective:"manual"` printed on the row from `submission.get.policy`; the hand-off still moves `open → in_review` with `reviewerBotId:null` (`#handoff`) |
| B6 | dispatch while a run is active | kernel answers `BUSY`/`RUN_BUSY` → inline mapped error, dialog stays open, no row/count change; a pre-allocated workstream is reported (`#error`) |
| B7 | deleted Bot in the picker | the picker lists live Bots only (`bot.list` excludes tombstones); a submission whose Bot is gone renders `已删除的 Bot`/`未知 Bot（<id 尾>）`, never a blank or an invented name (`#rows`) |
| B8 | > 100 submissions | counts remain exact (server `counts`); rows show the first 100 and the page prints `显示前 100 条（共 N）` (`#counts`) |
| B9 | unknown count (read failed) | no badge number; `data-inbox-state="unknown"` and a title saying the count could not be read — an unknown count is never drawn as 0 (`#entry`) |

## 4. Acceptance → test map

| Checklist row | Acceptance | Proof |
|---|---|---|
| U06-S01 | `.with-side` 240px + 1fr; side-nav `收件箱` with the four counts and the `说明` note | `dom:u06_inbox.mjs#layout`; `tests/test_u06_inbox.py::test_inbox_layout_follows_the_prototype` |
| U06-S02 | `变更收件箱` 20px/400, `local · not pushed` pill, primary `派活给 Bot` | `dom:u06_inbox.mjs#header`; `test_inbox_header_copy` |
| U06-S03 | row anatomy: 24×24 avatar, title link, Bot + state label meta, mono stat | `dom:u06_inbox.mjs#rows`; `test_row_anatomy_and_state_labels` |
| U06-S04 | the four counts equal the server's `counts` and change after an action without a reload | `dom:u06_inbox.mjs#counts`; `test_counts_come_from_submission_list_not_from_rows` |
| U06-S05 | `派活给 Bot` opens the dialog; dispatch creates a real task; no row is invented | `run:u06_dispatch.mjs#dispatch`; `test_dispatch_calls_task_dispatch_and_never_fabricates_a_task` |
| U06-S06 | honest empty copy from `data-empty`; the button stays available | `dom:u06_inbox.mjs#empty`; `test_empty_state_copy_is_the_prototype_string` |
| U06-S07 | hand-off calls `review.start`; the row names the next actor; `NO_REVIEWER`/`manual` surfaced | `run:u06_dispatch.mjs#handoff`; `test_handoff_uses_review_start_and_surfaces_no_reviewer` |
| U06-S08 | a failed dispatch maps the error inline and creates nothing | `dom:u06_dispatch.mjs#error`; `test_dispatch_error_is_inline_and_creates_no_task` |
| U06-S09 | a real inbox entry: rail badge + repo link; selecting a repo opens **its** inbox | `dom:u06_inbox.mjs#entry`; `test_rail_entry_uses_submission_counts` |
| U06-S10 | every action is traceable: row → `submission.get`, hand-off → `review.start`, `派活` → `task.dispatch` | `dom:u06_inbox.mjs#actionable`; `test_no_decorative_action_in_the_inbox` |

Real-frame evidence (pytest, real kernel + real git + real `state.db`):
`tests/test_u06_inbox.py::test_the_frames_this_page_reads_carry_the_fields_it_uses` (bind → bot →
workstream → adopt checkout → commit → `submission.create` → `submission.list` →
`review.start` → `submission.get`, asserting every row/count/policy field the page draws),
`::test_dispatch_answers_with_the_kernel_task_id` (`task.dispatch` → `queued` → `task.status`), and
the acceptance harnesses below. In the browser, `u06_probe.py` reads the **same state root** after
each action so "the page says it" and "the kernel has it" are two separate witnesses.

## 5. Executable evidence

```bash
# text contract + real frames (fast)
uv run pytest tests/test_u06_inbox.py -q

# browser: two runs, real Chrome + real kernel, screenshots into docs/design/shots/u06/
node tools/acceptance/u06_inbox.mjs      # layout / header / rows / counts / empty / entry / actionable
node tools/acceptance/u06_dispatch.mjs   # dispatch / handoff / error

# the checklist itself (counts recomputed)
node tools/acceptance/u00_coverage.mjs   # 8/8

# reverse injections (append-only, at the end of tests/test_reverse_checks.py)
uv run pytest tests/test_reverse_checks.py -q -k u06
```

The reverse injections prove the two properties this slice exists for:

- **counts come from the server**: replace the `counts` read with a local count over `rows` (or a
  hard-coded number) → `test_counts_come_from_submission_list_not_from_rows` goes red.
- **dispatch really dispatches**: replace the `task.dispatch` request with a locally minted task id
  (or drop the frame call) → `test_dispatch_calls_task_dispatch_and_never_fabricates_a_task` goes red.

### Deviations recorded (not silently shipped)

1. **`.icnt` is a nested interactive span inside the repo row's native `<button>`.** The prototype's
   `[data-inbox]` handler has no element, and the row must stay a native button (U01a/A8), so the
   badge is a `span[role=button][tabindex=0]` whose click/keydown stops propagation. It is the only
   way to have both "the row opens the repo" and "the badge opens the inbox" without adding a rail
   section or a 9th tab.
2. **The row's `+N −M` stat is loaded from `submission.get`, not from the list frame.** `submission.list`'s
   payload has no stat columns (U04 proved this). The page enriches up to 12 rows per load; a row
   whose detail has not arrived shows the short head sha instead of a fake `+0 −0`. `+N −M` never
   appears unless the kernel returned it.
3. **U06-S07's "audit records the hand-off"**: M4 has no review ledger readable by the page
   (`audit.list` is permission audit; V04's `submission.updated` events have no sink in this
   kernel). The hand-off is recorded in the submission/round rows and is verified from the same
   state root; the page does not invent an audit entry.
4. **The dispatched run's output is still a candidate.** `submission.create` has no Bot-side producer
   in this kernel (V07 wires the worktree row; U05 renders the submission page). So the acceptance
   proves two separate facts: `task.dispatch` really creates a run (with real `task.updated`
   transitions), and the inbox row appears when a submission exists (created through the real frame
   in the harness). The dialog never claims that a run *creates* a submission today — the note
   reports the task, not an inbox row.
5. **Duplication with U04's Pull requests tab is deliberate and documented**: that tab lists M2
   candidates (`candidate.list`), this page lists M4 submissions (`submission.list`). They are
   different domains and both are honest about their source; U05/U09 decide the final information
   architecture.