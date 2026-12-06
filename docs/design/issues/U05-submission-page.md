# U05 · Submission page — round diff (full/delta), review flow, integrate with real refusals

- **Milestone** M4/M5 bridge · **Slice** U05 (doc 15 §4 E6) · **Depends on** V07 (the
  `worktree.acquire → … → submission.integrate` happy path, merged at `e0b5dd7ee`), V04
  (`submission_service`), V05 (`integration_service`), D04b (`submission.*` / `review.*` frames),
  U01b (centered dialogs + toast), U02 (diff card styling / `agent.tool.*`), U04 (repo chrome,
  `data-source`, request-token discipline).
- **Timeline**: tree `tree-92eb356242ea5b26`, task `task-55`
- **User path**: a Bot's workstream submits (`submission.create`) → the submission appears in the
  repo's **Pull requests** list → click it (or open `/?submission=<id>`) → this page: back link,
  head, policy line, **round diff**, review thread with rounds + comments, and the
  decision / checks / audit sidebar → start review, comment, request changes, accept → the worker
  pushes a new round → accept → **integrate** → `merged` with the integration sha. Every refusal
  (`MAIN_MOVED` / `NOT_FAST_FORWARD` / `PROTECTED_PATH_TOUCHED` / `REVIEWER_IS_WORKER`) is rendered
  as an actionable blocker with its next step, not a generic error toast.
- **Baseline**: `docs/design/prototype/postel-studio-proto-v3.html` `#pg-submission`
  (`P:1456–1567`). Every class, metric and copy string below is copied from it; §10 of
  [`22-ui-parity-checklist.md`](../22-ui-parity-checklist.md) is the gate (rows `U05-S01…S20`).
- **Rulings honoured**: **Q7** (the header says `全量 diff 可切换` with no control → the switch is
  implemented, and the two views are **genuinely different patches**, asserted), **Q20**
  (`data-source` on every data-bearing element), **Q22** (state text comes from run/submission
  state, never from a name).

## 1. Scope, and what this slice deliberately does not do

In scope (20 checklist rows):

1. **The page** (§2 D1): back link, head (state label, title, `#short-id`, `local · not pushed`),
   meta line (submitter, branch → base, round, Bot page link, workspace link), and the policy line
   whose mode/next-actor are computed from the real `policy` payload.
2. **Round diff with the full/delta switch** (§2 D2, Q7): both views come from `submission.diff`
   (`roundNo` for the delta, no `roundNo` for the full patch), are rendered from the **real patch
   text** with add/remove/context/hunk styling, capped with an explicit truncation marker.
3. **Review thread** (§2 D3): rounds from `submission.get.rounds`, comments grouped by round from
   `submission.get.comments`, decision tags, reply indentation, file:line anchors **carrying the
   round's recorded head sha** (a force-push of the branch cannot silently re-anchor them).
4. **Review actions through real frames** (§2 D4): `review.start`, `review.comment` (including a
   reply anchored to a round/path/line), `review.decide` with `accepted` /
   `changes_requested` / `rejected`. After every action the page **re-reads** `submission.get` +
   `submission.diff` — there is no optimistic local state.
5. **Integrate with honest refusals** (§2 D5): `submission.integrate` from the sidebar; success
   moves the page to `merged` with the integration sha; a refusal renders each blocker code + its
   detail + the mapped next step.
6. **States** (§2 D6): loading skeleton, error block with retry, disconnected banner (kept render),
   empty repo (no submissions), unavailable diff (`available:false` + `reason`), round cap.

Not in scope:

| Not here | Why, and where it lands |
|---|---|
| Creating a submission from the page | `submission.create` is the **Bot's** frame (it has `workstreamId` + a real checkout). The human side reviews/integrates; the page never fabricates a submission. |
| Opening a new round after `changes_requested` | `submission.resubmit` exists in V04 (`SubmissionService.resubmit`) but **no RPC row** exists in D04b's method table. The worker drives it; the page re-reads and shows round *k+1* (§5 frame gap 1). |
| Per-round diff stats in the thread | No frame returns a per-round stat; the page shows the round's recorded `headSha` instead of inventing `+N −M`. |
| Chat-side `查看提交` card (U05-S20) | **Delivered by the next slice**: [U05s20](U05s20-approval-link.md) adds `repoId` / `submissionId` to `approval.requested` and the card's entry, which uses the deep link's `u05Open(id)` in-page. This slice still ships the page and the deep link it needs. |
| A CI verdict in the checks card | No CI frame exists in this kernel. The row renders `—` with the missing-frame sentence, never `success` (§2 D7). |
| Human identity / per-viewer capability | M4 has no human account frame. The acting label is the literal `human:web-ui`; capability gating therefore keys off `policy.effective` and the submission state, not a viewer record (§4 deviation 3). |

## 2. Decisions (contract — implementation may change shape, not these names)

### D1 · The page is a sub-view of the repo, not a ninth tab
`#view-repo[data-tab="submission"] #pg-submission { display: block; }` — the tab bar keeps its
**eight** labels (U01a/U04 pin them), and `applyRepoTab("submission")` keeps the **Pull requests**
tab visually active (a submission lives under Pull requests, like the prototype's back link says).
Entry points: a real submission row in the Pull requests list, and `/?submission=<id>` (honoured
once a repo is selected, same posture as U04's `?page=` deep link).

### D2 · Full vs delta come from one frame, and must differ
Two labelled controls (`data-diff-mode="delta" | "full"`, prototype copy
`相对上次评审的增量` / `全量 diff`). Delta = `submission.diff {roundNo: k}` where *k* is the round
being viewed; full = `submission.diff {}`. The delta for round 1 **is** the full patch (V04: round 1
has no previous head) and the page says so instead of pretending two views exist. From round 2 on
the two patches are different values read from git — `u05_submission.mjs` asserts
`delta.patch !== full.patch` and that the delta does not contain a round-1 file. The patch is
rendered line by line (`div.l.add/del/h/meta`), capped at `DIFF_LINE_CAP`; both the line cap and the
kernel's `truncated` flag are marked in the box.

### D3 · The thread is the server's rounds + comments, projected
`submission.get` returns `rounds[]` (ascending `roundNo`) and `comments[{roundNo, comments[]}]`.
The page renders one `.rv-round` per round, one `.rv-c` per comment, replies (comments whose body
starts with `回复` or that are written through the reply control) indented. A comment's anchor
(`.rv-anchor`) shows `path:line` and its `title` carries the **round's recorded head sha** — the
round value is immutable, so a later force-push cannot move it. Author names come from
`bot.list {repoId}`; an unknown bot id is printed as its short id, never as a guessed name.

### D4 · Actions are frames; the page re-reads after each one
| Control | Frame | Re-read |
|---|---|---|
| 开始评审 (only when `open`) | `review.start {submissionId}` | `submission.get` |
| 提交评论 / 回复 | `review.comment {submissionId, body, authorKind:"user", roundNo, path?, line?}` | `submission.get` |
| 要求修改 / 拒绝 / 通过评审 | `review.decide {submissionId, decision, decidedBy:"human:web-ui", body?}` | `submission.get` + `submission.diff` + `submission.list` (so the PR list/counts agree) |
| 集成到 main（ff-only） | `submission.integrate {submissionId, integratedBy:"human:web-ui"}` | `submission.get` (→ `merged` + `integration`) |

`要求修改` / `拒绝` are disabled **with a visible reason** until a comment exists on the current
round or the decision box has text: the kernel accepts an empty body, but a human asking for
changes without saying what must change is not an actionable review. The decision body is sent as
`body` and shows up in the round header.

### D5 · A refusal is data, not an error
`submission.integrate` answers `ok` with `integrated:false`, `refusalCode:"INTEGRATION_BLOCKED"`,
`blockers[{code, detail}]`, `matchedPaths`, and `nextStep`. The sidebar renders:

- every blocker as `.refusal` with `<code>` + its detail verbatim (kernel text, escaped);
- `nextStep` → one sentence each (`rebase_and_resubmit` → `让 Worker 在最新 main 上 rebase 后开新一轮`;
  `clean_checkout` → `清理工作区后再试`; `human_review` → `需要人工评审（受保护路径 / 自审）`;
  `none` → `这一单不能再集成（状态不允许）`);
- the page **does not** switch to `merged`, and it re-reads `submission.get` so the shown state is
  the server's.

### D6 · States
`#pg-submission[data-state] ∈ idle | loading | ready | empty | error`. `empty` covers "this repo
has no submissions" (shown when the page is opened without an id); `error` shows the mapped Chinese
message + 重试 and leaves the chrome intact; `available:false` from `submission.diff` renders the
kernel's `reason` inside the diff box (a gone branch is a terminal state with a reason, not a broken
page). Disconnected: U04's banner stays, the last render is kept, and a reconnect re-reads the page.

### D7 · The checks card tells the truth row by row
Four rows, each with `data-source`: `CI 质量门禁` = `—`（无 CI 帧）, `受保护路径` = `无` or the
matched paths from `policy.blockers` / `integration.matchedPaths`, `工作区状态` = `worktree.get`'s
`state/dirty` (`clean`/`dirty`), `基线` = `main @ <baseSha 7>`. The audit card lists the submitter
Bot's real `audit.list` rows (latest 3) plus the prototype's sentence.

### D8 · Round cap is visible, not discovered
The thread header reads `N 轮 · M 条评论 · K 条回复` and the meta line carries `第 N / 10 轮`. When
the submission is `rejected` with 10 recorded rounds the page says `已达到 10 轮上限（ROUNDS_EXCEEDED）`
instead of showing a live-looking decision sidebar.

## 3. Acceptance → test mapping

`dom:` = `tools/acceptance/u05_submission.mjs` (real Chrome + real kernel + real git repo; SKIPs
when Chrome/puppeteer/kernel are absent). `test:` = `tests/test_u05_submission_page.py`.

| Row | Proof artefact | What the artefact actually asserts |
|---|---|---|
| U05-S01 | `dom:#U05-S01` | Back link is `.breadcrumb-back`, 12px, muted; clicking returns to Pull requests with its filter state intact |
| U05-S02 | `dom:#U05-S02` + `shot:u05/01-submission.png` | State label, `h2` 20px/500/1.35, mono `#shortid`, `local · not pushed` pill |
| U05-S03 | `dom:#U05-S03` | Avatar + `Builder 提交`, `branch → main` in `<code>`, `第 N 轮`, separators, Bot-page + workspace links |
| U05-S04 | `dom:#U05-S04` | Policy line: mode label = `policy.effective`, verdict sentence, `下一步`, `受保护路径`, right-aligned `policy: <mode>` |
| U05-S05 | `dom:#U05-S05` | `.diffbox` mono 12/1.6, `max-height:420px`, `padding:10px 0`, real hunk/add/del/meta classes and colours |
| U05-S06 | `dom:#U05-S06` | Delta is default; full is one click; from round 2 on `delta.patch !== full.patch` (**reverse injection #1**) |
| U05-S07 | `dom:#U05-S07` | `.rv-card` header with `N 轮 · M 条评论 · K 条回复`; each round has `第 N 轮`, a decision tag, right-aligned author |
| U05-S08 | `dom:#U05-S08` + `test:…#test_review_thread_css` | Comment anatomy: 28×28 avatar, 12.5px bold author, role pill, `path:line` anchor, 13/20 body, quiet actions |
| U05-S09 | `dom:#U05-S09` | Replies: `margin-left:44px`, 24×24 avatar, no top border |
| U05-S10 | `dom:#U05-S10` | `回复` posts `review.comment` and the thread grows **without a reload**; `查看增量` loads that round's delta |
| U05-S11 | `dom:#U05-S11` | `.team.decide` stacked full-width buttons (primary / 要求修改 / 拒绝) + the prototype hint |
| U05-S12 | `dom:#U05-S12` | Integrate succeeds ff-only; page shows `merged`; `git rev-parse main` equals the shown sha; **MAIN_MOVED renders the blocker + next step** (**reverse injection #2**) |
| U05-S13 | `dom:#U05-S13` | `要求修改`/`拒绝` need a comment/body, move the state, and the PR list counts change |
| U05-S14 | `dom:#U05-S14` | Integrate disabled **with a visible reason** when not `accepted`, when `merged`, or when `policy.effective == "auto"` |
| U05-S15 | `dom:#U05-S15` | Four check rows; CI says `—`（无 CI 帧）; protected/workspace/base rows carry real values |
| U05-S16 | `dom:#U05-S16` | Audit card: the sentence + real `audit.list` rows for the submitter |
| U05-S17 | `dom:#U05-S17` | A submission touching `.github/workflows/**` → policy line names the path; auto integration unavailable; a human attempt renders `PROTECTED_PATH_TOUCHED` + `human_review` |
| U05-S18 | `dom:#U05-S18` | Round 2's delta excludes round-1 files; comment anchors keep their round's recorded sha after the branch moved on |
| U05-S19 | `dom:#U05-S19` | 0 comments → `还没有评论` + decision buttons; an unavailable diff shows the kernel `reason` |
| U05-S20 | `dom:u05_submission.mjs#from-chat` | Delivered by [U05s20](U05s20-approval-link.md): the real approval card's `查看提交` lands on the run's submission, `查看提交列表` on the repo's Pull requests, and no button when there is no repo |

## 4. Deviations (and why they are not silently absorbed)

| # | Deviation | Reason |
|---|---|---|
| 1 | `查看增量` on a **round 1** comment loads the full patch and the box says `第 1 轮没有上次评审，增量就是全量` | V04: round 1 reviews the submission itself; there is no previous head to diff against. Two identical views labelled differently would be a lie. |
| 2 | The audit card lists the submitter Bot's audit rows, not a per-submission feed | `audit.list` is bot-scoped; a submission-scoped audit frame does not exist. The card names its source. |
| 3 | Integrate gating uses `policy.effective` + submission state, not a viewer capability | No human identity/capability frame exists in M4. The acting label `human:web-ui` is displayed, so nobody mistakes it for an authenticated principal. |
| 4 | With protected paths touched the human integrate button stays **enabled** and the *kernel* refuses (`PROTECTED_PATH_TOUCHED`) | U05-S17's "unavailable in every mode" is honoured for **auto** integration (the mode cannot be `auto` with a protected path, and auto is disabled on screen). Disabling the human button too would hide the refusal the slice must render — and the client would be re-implementing a kernel gate. |
| 5 | The checks card's CI row is `—`（无 CI 帧） rather than `success` | There is no CI producer in this kernel; `success` would be an invented fact (Q20/§16). |
| 6 | The Pull requests list shows **submission rows** (real M4 objects) alongside the legacy candidate rows, and its counts are the union | `candidate.list` is the M2/M3 read U04 shipped (and its acceptance pins those rows); `submission.list` is the M4/5 object this page is about. Hiding submissions from the list would make the page unreachable from the product; relabelling candidates as submissions would be a lie. Both carry their real state labels. |
| 7 | A new round requires a worker-side `SubmissionService.resubmit` (no frame) | D04b has no `submission.resubmit` row; the acceptance drives it through the real service (like `u04_seed.py` drives production stores) and the page proves it re-reads round *k+1* through frames. |

## 5. Missing frames (reported, not faked)

| Frame the UI needs | State on this tree | What the page does instead |
|---|---|---|
| `submission.resubmit {submissionId}` | service method exists (`submission_service.resubmit`), **no RPC row** in 07 §4.14.3 | the worker side is driven by the service in acceptance; the page only ever *reads* the new round (§4 deviation 7) |
| a submission-scoped audit read (`submission.audit` / `audit.list {submissionId}`) | none | the audit card lists the submitter Bot's rows and says so (§4 deviation 2) |
| a CI status frame (`submission.checks` / `run.checks`) | none | the CI row renders `—`（无 CI 帧） (§4 deviation 5) |
| a chat-side submission card (`查看提交`) | this slice: `approval.requested` has no submission producer | [U05s20](U05s20-approval-link.md) adds `repoId` / `submissionId` and the card's entry; the deep link stays the entry point |
| per-round diff stat | none (`submission.diff` has a stat for the whole submission / one round, but no list endpoint) | the thread shows the round's recorded `headSha`, not an invented `+N −M` |

## 6. Boundary matrix

| # | Boundary | How it is exercised | Expected |
|---|---|---|---|
| B1 | No submission in the repo | browser: open the page without an id | `data-state="empty"`, honest copy, back link works |
| B2 | Round cap reached (10) | browser: 10-round fixture (store + git), open the page | thread header `10 轮`, `第 10 / 10 轮`, `ROUNDS_EXCEEDED` sentence, decision buttons disabled |
| B3 | Refused integration (`MAIN_MOVED`) | browser: rewrite `main`, click integrate | `.refusal` with `MAIN_MOVED` + kernel detail + `rebase_and_resubmit`; page stays unmerged |
| B4 | Refused integration (`NOT_FAST_FORWARD`) | browser: advance `main` normally, click integrate | `NOT_FAST_FORWARD` + `rebase_and_resubmit` |
| B5 | Refused integration (`PROTECTED_PATH_TOUCHED`) | browser: submission touches `.github/workflows/**` | policy line names the path; refusal lists the path + `human_review` |
| B6 | Refused integration (`REVIEWER_IS_WORKER`) | browser: the worker Bot self-approves (frame), human clicks integrate | `REVIEWER_IS_WORKER` + `human_review` |
| B7 | Disconnected mid-review | browser: SIGTERM the kernel while the page is open | banner, last render kept, the page re-reads after reconnect |
| B8 | Already merged | browser: integrate twice / open the merged submission | `merged` state + integration sha; button disabled with `已集成` |
| B9 | Huge diff | browser: 3000-line patch | `DIFF_LINE_CAP` marker, no browser stall |
| B10 | Binary file in the diff | browser: PNG added | `Binary files … differ` rendered as a meta line, no mojibake |
| B11 | Unavailable diff (branch gone) | browser: delete the workstream branch, reload | `available:false` reason rendered in the diff box; rest of the page intact |
| B12 | No comments yet | browser: fresh submission | `还没有评论`, decision buttons present |
| B13 | Delta vs full genuinely differ | browser: round 2 | the delta omits round-1 paths; asserted unequal |

## 7. Executable evidence

```bash
bash scripts/check.sh fast                       # lint/format/types/docs/layers/codemap/secrets
uv run pytest -q tests/test_u05_submission_page.py
node tools/acceptance/u00_coverage.mjs           # checklist counts agree with the rows
node tools/acceptance/u05_submission.mjs         # real Chrome + real kernel + real repo
bash scripts/check.sh all                        # once, on the final tree
python scripts/check-spec-first.py --base origin/main
```

Observed on `feat/u05-submission`:

| Artefact | Result |
|---|---|
| `u05_submission.mjs` | **43/43 CHECK**, 9 screenshots archived to `docs/design/shots/u05/` |
| `tests/test_u05_submission_page.py` | 12 passed（文本契约 / CSS 度量 / 真帧：两轮增量 vs 全量、拒绝是 `ok` 帧、没有 `submission.resubmit` 行） |
| `u00_coverage.mjs` | 8/8 checks；`U05` 19 done / 1 todo，Total 34 todo / 224 done |
| reverse injections | `test_reverse_checks.py` 的 U05 #1/#2 红在各自的靶子测试上 |
| `bash scripts/check.sh all` | lint / format / types / test / docs / layers / codemap / secrets 全绿 |

**从页面上驱动出来的帧序列**（一次真实运行；sha 为 `git rev-parse` 输出，已截断）：

```
worktree.acquire   → bot/bot_01m8rr2vnq…/01m8rr2w0f… · checkout /tmp/…/worktrees/<repo>/<bot>
worker commit      → （worker 自己的编辑，未记入页面）
submission.create  → sub_01M8RR2W1YG9NM98ANWJJ6QGV6 · round 1 · head e2e093cffb
review.start       → in_review      （页面按钮「开始评审」之前的 Bot 帧，见下）
review.comment     → round 1 · path src/app.py · line 2   （主 Bot 的锚点评论）
页面：评论 / 回复   → 线程不刷新地长出 2 条评论 + 1 条回复（`U05-S10`/`S09`）
review.decide      → changes_requested（页面「要求修改」+ 说明）
submission.resubmit→ round 2 · head 82a9b3c2b4   （V04 service；D04b 无此帧，见 §5）
submission.diff    → round 2 增量 only round-*.txt ≠ 全量 base..head（含 feature.txt）
review.decide      → accepted（页面「通过评审」）
submission.integrate → integrated:true · mainBefore a1e0763 → mainAfter 82a9b3c2b49c
git rev-parse main → 82a9b3c2b49c2173795b2fda0c93221deae37ab0（与页面显示的 sha 相同）
```

四种拒绝各被页面渲染成 blocker 明细 + 下一步（同一次运行）：

```
MAIN_MOVED             → 「MAIN_MOVED：the recorded base is not contained by main (…)」 + 下一步：rebase 后开新一轮
NOT_FAST_FORWARD       → 「NOT_FAST_FORWARD：main is at …, head is at …」            + 下一步：rebase 后开新一轮
PROTECTED_PATH_TOUCHED → 命中 .github/workflows/ci.yml（策略行也早已写出）            + 下一步：需要人工评审
REVIEWER_IS_WORKER     → 「the submitting Bot accepted its own submission」           + 下一步：需要人工评审
```

## 8. Row results

See §10 of [`22-ui-parity-checklist.md`](../22-ui-parity-checklist.md) — all 20 rows are `done`
(the artefact is in the browser run and/or the pytest file above). `U05-S20` — the chat-side
`查看提交` card — is delivered by [U05s20](U05s20-approval-link.md) and proved by the
`from-chat` section of `tools/acceptance/u05_submission.mjs`; the deep link this slice implemented
(`/?submission=<id>`) is what that card's navigation reuses. The summary counts are recomputed
there and asserted by `tools/acceptance/u00_coverage.mjs#counts`.

Reverse injections (§8 of `tests/test_reverse_checks.py`, appended at the end):

| # | Injection | Must fail |
|---|---|---|
| 1 | Make the delta view request the full patch (`roundNo` dropped in the delta branch) | `test:test_u05_submission_page.py::test_the_delta_view_requests_a_round_and_the_full_view_does_not`（浏览器侧同一处会让 `#U05-S06` 的两份补丁相等） |
| 2 | Collapse the refusal renderer to a generic `集成失败` message | `test:test_u05_submission_page.py::test_refusals_are_rendered_as_data_not_as_a_generic_error`（浏览器侧同一处会让 `#U05-S12` 的 blocker 列表消失） |

## 9. Split decision

One PR, committed in four steps so it can be read in order: (1) this spec; (2) page skeleton + the
full/delta diff view; (3) review actions + integrate with refusal rendering; (4) browser evidence +
screenshots. The page and the sidebar share one `submission.get` render pass, so splitting them
would duplicate the read/refresh discipline twice.
