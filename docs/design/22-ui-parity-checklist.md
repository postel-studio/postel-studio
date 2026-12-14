# 22 · UI parity checklist (D29 gate)

**Status:** checklist, 2026-11-30 (U00). **This document is the M4/M5 UI gate.** Authority:
[D29](15-build-plan-70.md#2-locked-decisions) and §1.1 of the [build plan](15-build-plan-70.md) —
*"the prototype is the UI acceptance baseline, at 100% parity"*, from the user's acceptance standard
verbatim: **"这次全做完，我们的前端要100%像我们的设计原型，功能齐全，这是验收标准"**.

Baseline under test: [`prototype/postel-studio-proto-v3.html`](prototype/postel-studio-proto-v3.html)
(2813 lines, frozen). Decisions it encodes: [`11-m4-workbench-parity.md`](11-m4-workbench-parity.md)
§7–§8 and D18–D23; marker/deleted-Bot rendering: [`14-agent-comment-markers.md`](14-agent-comment-markers.md) §5.2.
Slice ownership: [build plan §4 E6](15-build-plan-70.md#e6--ui) plus the 2026-11-30 wave-2 amendment
(U00 added, U01 split into U01a/U01b).

Nothing here is implementation code. Every row is a **future gate item**: it is `todo` until the
named proof artefact exists, and a row may only become `done` with that artefact present (§14, U09-S04).

---

## 0. How to read a row

Six columns, always in this order.

| Column | Meaning |
|---|---|
| **ID** | `U<slice>-S<n>`, one row id, stable across edits. Never renumber; append. |
| **Surface** | one of `view` / `dialog` / `state` / `interaction` / `animation` / `token`. |
| **What must be true** | the checkable statement: verbatim copy, DOM id/class, pixel metric, duration+easing, or state transition. |
| **Proof** | the artefact that proves it (vocabulary below). |
| **Status** | `todo` (default), `done` (artefact present), `n/a` (prototype has nothing; reason given). |
| **Flag** | optional: `decorative`, `dormant`, `spec-derived`, `gap`, `question` — see §0.2. |

### 0.1 Proof vocabulary

| Prefix | Meaning | Shape |
|---|---|---|
| `dom:` | Playwright/Puppeteer DOM assertion in an acceptance script | `dom:u01a_rail.mjs#rail-sections` → `tools/acceptance/u01a_rail.mjs`, `CHECK` label `rail-sections` |
| `shot:` | side-by-side screenshot diff of the real app against the frozen prototype | `shot:1440x900/dark/rail` → `docs/design/shots/parity/1440x900/dark/rail.png` |
| `css:` | computed-style assertion (token/metric) in one shared script | `css:u_tokens.mjs#--rail` |
| `run:` | whole script must exit 0 (behavioural sequence, not a single assertion) | `run:u01b_drag.mjs` |
| `test:` | pytest that asserts the exact page fragment / real frame (text contract; it does **not** prove DOM behaviour) | `test:tests/test_rail_shell.py#test_page_rail_focus_ring` |

Rules for `shot:` rows: both viewports (`1440x900`, `1280x800`) and both themes (`dark`, `light`)
unless the row names one; the diff is the prototype rendered in the same browser, same DPR, same
fonts — not a hand-made mock. Structural assertions (`dom:`) are primary; the pixel diff is the
second check (D7).

### 0.2 Flags

- **`decorative`** — present in the prototype but carries no product meaning (glyph, dot, spacing
  flourish). Keep the row so it is not silently dropped; the bar is "renders identically", not
  "does something".
- **`dormant`** — CSS/DOM exists in the prototype but no user can reach it (dead selector, unwired
  button, removed surface). The row records the verdict: `implement` (the product needs it),
  `delete` (drop it), or `question` (needs a ruling). §3 lists them all.
- **`spec-derived`** — not drawn in the prototype; required by a frozen document (build plan §1.1,
  doc 11, doc 14). These rows are still gate items because D29 says "fully functional", and §1.1
  says "no placeholder pages"; they are listed separately so nobody mistakes them for prototype
  fidelity work.
- **`gap`** — the prototype is the baseline *and* the prototype is subtly broken/incomplete here;
  the product must implement the intended behaviour, and the deviation is recorded in §17.
- **`question`** — needs a user ruling before the owning slice can be called done; collected in §17.

### 0.3 Citation shorthand

`P:962` = line 962 of the frozen `prototype/postel-studio-proto-v3.html` (2813 lines). Rows cite the
selector/id they were derived from; §2.1 is the map from surface to line range. `P:` references are
mechanically resolvable by `tools/acceptance/u00_coverage.mjs` (U00-S03).

### 0.4 Contents

| § | Section | Rows |
|---|---|---|
| [1](#1-summary-counts) | Summary counts | — |
| [2](#2-prototype-inventory-what-the-file-actually-contains) | Prototype inventory (surfaces, states, motion) | — |
| [3](#3-dormant-and-unreachable-prototype-code-must-be-ruled-not-ignored) | Dormant / dead prototype code | — |
| [4](#4-u00--the-checklist-itself-meta-rows) | **U00** — the checklist itself | 9 |
| [5](#5-u01a--rail-sections-folders-collapse-selection-keyboard) | **U01a** — rail, folders, collapse, selection, keyboard, rail tokens | 39 |
| [6](#6-u01b--drag--flip--menu-create-dialogs-right-panel-collapse) | **U01b** — drag + FLIP, `+` menu, create dialogs, panel collapse | 37 |
| [7](#7-u02--chat-bot-group-repo-bots-tab-send-stream-stop) | **U02** — Bot chat, group chat, repo Bots tab | 40 |
| [8](#8-u03--composer-mentions--markers-interrupt-queue) | **U03** — mentions → markers, interrupt, queue | 12 |
| [9](#9-u04--repo-view-chrome-and-the-eight-tabs) | **U04** — repo chrome + 8 tabs | 47 |
| [10](#10-u05--submission-page-rounds-comments-decision-integrate) | **U05** — submission page | 20 |
| [11](#11-u06--inbox-dispatch-hand-to-maintainer) | **U06** — inbox / dispatch | 10 |
| [12](#12-u07--settings-dialog-theme-persistence) | **U07** — settings, theme, persistence | 24 |
| [13](#13-u08--marker-and-deletedunresolved-bot-rendering) | **U08** — marker / deleted-Bot rendering | 10 |
| [14](#14-u09--how-the-gate-is-enforced) | **U09** — how the gate is enforced | 12 |
| [15](#15-visual-contract-screenshot-diffable) | Visual contract (tokens, metrics) | 9 token rows |
| [16](#16-status-semantics-what-the-ui-must-and-must-not-claim) | Status semantics | — |
| [17](#17-interpretations-gaps-and-open-questions) | Interpretations, gaps, open questions (Q1–Q29) | — |
| [18](#18-change-control-and-maintenance) | Change control | — |
| [19](#19-references) | References | — |
| [20](#20-u11--the-model-panel-issue-124) | **U11** — the model panel (appended; see §20's note) | 20 |
| [21](#21-u12--model-picker-in-the-bot-detail-panel) | **U12** — model picker in the Bot detail panel (appended; see §21's note) | 12 |

---

## 1. Summary counts

| Slice | Scope | Rows | `todo` | `done` | Prototype-derived | `spec-derived` |
|---|---|---|---|---|---|---|
| U00 | the checklist itself (meta) | 9 | 0 | 9 | — | — |
| U01a | rail sections, folders, collapse, selection, keyboard, rail tokens | 39 | 0 | 38 | 32 | 7 |
| U01b | drag+FLIP, `+` menu, create dialogs, right-panel collapse, toast | 37 | 0 | 37 | 33 | 4 |
| U02 | Bot chat, group chat, repo Bots tab, send/stream/stop/scroll | 40 | 0 | 40 | 29 | 11 |
| U03 | composer mentions → markers, interrupt, queue, retry | 12 | 0 | 12 | 0 | 12 |
| U04 | repo chrome + Code/Issues/PRs/Actions/Projects/Security/Insights | 47 | 0 | 47 | 38 | 9 |
| U05 | submission page: rounds, comments, decision, integrate | 20 | 0 | 20 | 15 | 5 |
| U06 | inbox / dispatch / hand-to-maintainer | 10 | 0 | 10 | 7 | 3 |
| U07 | settings dialog, theme, persistence | 24 | 0 | 24 | 18 | 6 |
| U08 | marker + deleted/unresolved Bot rendering | 10 | 0 | 9 | 1 | 9 |
| U09 | browser acceptance harness + gate mechanics | 12 | 0 | 12 | — | 12 |
| U11 | model panel: providers, per-model capabilities, real probe (issue #124) | 20 | 0 | 20 | 0 | 20 |
| U12 | model picker in the composer and the Bot panel (issue #124 follow-up) | 12 | 0 | 12 | 0 | 12 |
| U15 | add-repo dialog: system folder picker, path probe, block width | 18 | 0 | 18 | 0 | 18 |
| U21b | trajectory pane: run list, step timeline (`thinking` visible), JSONL export | 12 | 0 | 12 | 0 | 12 |
| U24 | refusal ≠ failure, settled cards collapse, env credentials visible (issue #145) | 5 | 0 | 5 | 0 | 5 |
| U30 | 检查更新: real opt-in button, three honest states, upgrade command | 3 | 0 | 3 | 0 | 3 |
| U28 | custom approval rules: settings key `approvalRules`, next-run policy, 审批 pane editor (issue #167) | 4 | 0 | 4 | 0 | 4 |
| U27 | local identity (name + colour) and the global checkout limit (issue #167) | 2 | 0 | 2 | 0 | 2 |
| U26 | export / import a verified state bundle (issue #167) | 5 | 0 | 5 | 0 | 5 |
| U29 | streaming replies off ⇒ one complete answer on done; https-only click-to-load images (issue #167) | 4 | 0 | 4 | 0 | 4 |
| **Total** | | **345** | **0** | **343** | **173** | **163** |

"Prototype-derived" counts exclude the U00 meta rows (which have no visual bar). "Prototype-derived" = the row's bar is something the frozen file draws; "spec-derived" = the row
comes from a frozen document (build plan §1.1, doc 11, doc 14, doc 19) because the prototype has no
such surface. Prototype-derived rows are *fidelity*; spec-derived rows are *completeness* — D29's
"fully functional" needs both.

Row counts are asserted against the tables in this file by `tools/acceptance/u00_coverage.mjs`
(U00-S04); a table edit without a summary edit fails.

**U10 (the closing sweep)** wired D07's read frames into Issues / Actions / Code and the single-file
view, ruled `U01a-S21`/`S23` to the shipped semantics, split `U07-S19`, closed `U02-S08`/`U04-S31`,
and fixed Q02's **G2** href sink. Row texts amended there are listed in
[`issues/U10-closing-sweep.md`](issues/U10-closing-sweep.md) §2. After it: **260 rows, 2 `todo`
(`U04-S44` forks `todo+gap`, `U05-S20` chat approval producer `todo+gap`), 256 `done`, 2 `n/a`. U09 (this gate) flipped the 12 gate-mechanics rows and re-derived every status from its artefact.** **U04s44 then flipped `U04-S44` to `done`** (the `repo.forks` frame exists, so its `dom:`/`test:` proofs resolve), which also retires its slot in the gate's `ALLOWED_GAPS`.** **U05s20 closed the last one:** `U05-S20` is `done` — `approval.requested` carries `repoId`/`submissionId`, the card's entry is proved by `u05_submission.mjs#from-chat` — so §1 now reads **322 rows, 0 `todo`, 320 `done`, 2 `n/a`** and the gate's `ALLOWED_GAPS` is empty. **U24 then added five `spec-derived` rows** for the three defects dogfooding found (§24) — nothing in the frozen prototype draws them — so §1 now reads **327 rows, 0 `todo`, 325 `done`, 2 `n/a`**. **U30 then added three `spec-derived` rows** for the wired update check (§25) — nothing in the frozen prototype draws a real check — so §1 now reads **330 rows, 0 `todo`, 328 `done`, 2 `n/a`**. **U28 then added four `spec-derived` rows** for the custom approval-rule editor (issue #167, §26) — §1 now reads **334 rows, 0 `todo`, 332 `done`, 2 `n/a`**.
**U27 then added two `spec-derived` rows** for the last two settings-pane M5 controls — 本机身份 editing and the global checkout cap (§27) — so §1 now reads **336 rows, 0 `todo`, 334 `done`, 2 `n/a`**.
**U29 then added four `spec-derived` rows (§29)** for the last settings-pane controls (the two chat
switches) and the Markdown image placeholder policy — so §1 now reads **345 rows, 0 `todo`, 343 `done`, 2 `n/a`**.

---

## 2. Prototype inventory (what the file actually contains)

Derived by reading the whole file — the CSS at `P:8–1012` and the inline JS at `P:2064–2810`, not
only the visible HTML. This is the coverage target for U00-S01.

### 2.1 Surfaces

| Surface | Where | What it is |
|---|---|---|
| App shell | `P:53`, `P:1018` | `.app` grid: `var(--rail) 1fr`, `height:100vh`, overflow hidden. |
| Left rail | `P:1018–1087` | `.crail` (`P:857`) with three sections: **Bots** (folders), **群聊**, **仓库**; top icon row; footer (user, 连接应用, settings). |
| Rail collapse | `P:54`, `P:84–94`, `P:2066` | `.app.collapsed` = 64px rail. `#collapse` does not exist in v3 → **dormant**; U01a-S23 + Q2. |
| `+` menu | `P:1025–1033`, `P:2560–2578` | `#newmenu` under `#new-menu`, five `.newmenu-item` entries, a search input. |
| Chat view | `P:1086–1286` | `#chat-view` (`P:1087`) → `#pg-bot` (`P:1089`) → `.rkb` (`P:1090`; CSS `P:497`, overridden `P:890`): `.rkb-chat` (thread + composer), `.rkb-panel` (6 tabs), `#grp-info`, `#repo-info`. |
| Bot chat thread | `P:1096–1135` | `chat-pill` header (avatar/name/status), day divider, user bubble, Bot message, `.rkb-act` tool card, `.rkb-diff` diff card, `.rkb-approval` submission card, `.rkb-sys` policy chip. |
| Group thread | `P:1137–1143` | `#grp-thread`: `.grp-headpill` (stacked avatars + name), three Bot messages, `#gp-meta` system chip. |
| Composer | `P:1145–1158`, `P:578–585`, `P:760`, `P:741` | `.rkb-composer > .rkb-pill`: `.rkb-plus`, `.rkb-input`, `.rkb-send` (send/stop swap). |
| Right panel | `P:1159–1262` | `.rkb-panel` (`P:1159`) with `.rkb-tabs` 6 tabs: 工作区 / 提交 / 记忆 / 例程 / 应用 / 设置 (`P:1160–1167`), then six `.rkb-pane` sections. |
| Group info panel | `P:1264–1271` | `#grp-info`: name + members. |
| Repo info panel | `P:1272–1281` | `#repo-info` + `#repo-open`. **Dormant**: `showRepoChat()` (`P:2517`) is never called; U01b/Q3. |
| Repo view | `P:1287–1844` | `#repo-view`: `.gtop` breadcrumb, 8-tab UnderlineNav, `.body` with 10 page sections. |
| Repo tabs | `P:1300–1312` | Bots (live dot) / Code / Issues 0 / Pull requests 3 / Actions / Projects / Security and quality 1 / Insights. |
| Code page | `P:1336–1395` | branch split button, Go to file, Add file, commit statline, files table (5 rows), README block, About sidebar. |
| Issues page | `P:1397–1407` | honest empty state `No issues found` (`P:1400`). |
| Pull requests page | `P:1409–1454` | side-nav, `local · not pushed` pill, policy line, 3-tab tabbar, filters, 3 submission rows. |
| Submission page | `P:1456–1567` | back link, head, policy line, round diff, review thread (2 rounds, 3 comments), decision/checks/audit sidebar. |
| Inbox page | `P:1569–1601` | side-nav with 4 counts, `派活给 Bot`, tabbar, 3 inbox rows. |
| Actions page | `P:1603–1653` | workflow side list, 6-item workflow list, 3 run rows, filters. |
| Projects page | `P:1655–1664` | empty `No projects found`. |
| Security page | `P:1666–1696` | SECURITY.md policy box, advisories row, Quality checklist (4 rows). |
| Insights | `P:1698–1839` | `#insNav` (`P:1699`) with 11 subpages: overview, pulse, contributors, community, commits, codefreq, deps, network, forks, usage, perf. |
| Dialogs | `P:1848–2062` | 5 modals: `#group-modal`, `#folder-modal`, `#addrepo-modal`, `#newbot-modal`, `#settings-modal` (7 panes). |
| Toasts | `P:949`, `P:2552` | `.toast`, bottom-center, 2400ms auto-dismiss. |

### 2.2 States the prototype can actually render

Only these; there is no `data-state` machine anywhere in v3 (the single `data-state` string at
`P:1492` is text inside a diff block, not an attribute).

| State | Rendered by | Row |
|---|---|---|
| selected rail row | `.cbot.sel` / `.cgroup.sel` / `.crepo.sel` (`P:869`) | U01a-S0x |
| collapsed folder | `.bot-folder.closed` (`P:966`) | U01a-S1x |
| active tab / pane / subpage | `.tab.on`, `.rkb-tab.on`, `.rkb-pane.on`, `.ins-page.on` | U02, U04 |
| open/closed dialog, menu, panels | `hidden` attribute toggles | U01b, U07 |
| drag in progress | `.dragging` (`P:982`), `.drop-hover` (`P:983`) | U01b |
| system note / toast | `.rkb-sys` (`P:549`), `.toast` (`P:949`) | U02, U01b |
| send vs stop affordance | `.rkb-send.stop` + `disabled` (`P:741–743`, `P:2290`) | U02 |
| honest empty copy | `.empty2` (`P:1400`, `P:1661`), `.empty` (`P:1787`, `P:1812`, `P:1837`), `.rkb-empty` (`P:1202`, `P:1227`, `P:1236`, `P:1240`) | U04, U02 |

**Loading, error, disconnected, long-content truncation: the prototype renders none of them.**
Doc 11 §8.4 puts those in one state table instead of drawing them per page; §1.1 requires them at
runtime. Rows for them are `spec-derived` and are called out per slice (§17 Q1).

### 2.3 Motion declarations (complete list — 32 declarations, each mapped to a row)

Every `transition:` / `animation:` declaration in the file (32, counting each selector group and the
JS-driven FLIP separately), with the row that owns it. A new
declaration in the prototype fails U00-S02 until a row exists.

| # | Declaration | Timing | Row |
|---|---|---|---|
| 1 | `.rail-toggle svg{transition:transform var(--tr)}` `P:63` | 200ms cb(.25,.46,.45,.94) | U01a-S23 (dormant: no toggle) |
| 2 | `.iss,.inbox-row,.sub-row,.rkb-subrow{transition:background}` `P:641` | 120ms linear | U04-S47 |
| 3 | `.rkb-send{transition:transform,background}` `P:741` | 120ms ease | U02-S36 |
| 4 | `#side-toggle{transition:color,background}` `P:755` | 120ms ease | U01b-S35 (dead id) |
| 5 | `.st-switch i{transition:background}` `P:837` | 150ms ease | U07-S07 |
| 6 | `.st-switch i::after{transition:transform}` `P:838` | 150ms ease | U07-S07 |
| 7 | `#chat-view .rkb{transition:grid-template-columns}` `P:890` | 220ms cb(.2,.8,.2,1) | U01b-S32 |
| 8 | `.rkb-panel,.grp-form,.grp-info{transition:opacity}` `P:891` | 160ms ease | U01b-S32 |
| 9 | `.folder-body{transition:max-height,opacity}` `P:962` | 220ms cb / 180ms ease | U01a-S16 |
| 10 | `.folder-h .caret{transition:transform}` `P:965` | 200ms cb | U01a-S16 |
| 11 | `@keyframes popIn` `P:988` | — | U01b-S21, U02-S23, U02-S40 |
| 12 | `@keyframes fadeIn` `P:989` | — | U01b-S21, U04-S07 |
| 13 | `@keyframes slideUp` `P:990` | — | U01b-S36 |
| 14 | `.modal-mask{animation:fadeIn}` `P:991` | 180ms ease | U01b-S21 |
| 15 | `.modal-panel{animation:popIn}` `P:992` | 200ms cb(.2,.8,.2,1) | U01b-S21 |
| 16 | `.newmenu{animation:popIn}` `P:993` | 160ms cb, origin top left | U01b-S16 |
| 17 | `.toast{animation:slideUp}` `P:994` | 200ms ease | U01b-S36 |
| 18 | `.page.on{animation:fadeIn}` `P:995` | 160ms ease | U04-S07 |
| 19 | `.chat-pill{animation:popIn}` `P:996` | 220ms cb | U02-S23 |
| 20 | `.grp-headpill{animation:popIn}` `P:997` | 220ms cb | U02-S40 |
| 21 | `.cbot,.cgroup,.crepo{transition:background}` `P:998` | 140ms ease | U01a-S28 |
| 22 | `.chat-float{transition:background,color,transform}` `P:999` | 150ms ease | U01a-S29 |
| 23 | `.chat-float:active{transform:scale(.94)}` `P:1000` | 150ms | U01a-S29 |
| 24 | `.crail-ibtn{transition:background,color,transform}` `P:1001` | 140ms ease | U01a-S29 |
| 25 | `.crail-ibtn:active{transform:scale(.92)}` `P:1002` | 140ms | U01a-S29 |
| 26 | `.folder-h{transition:background}` `P:1003` | 140ms ease | U01a-S28 |
| 27 | `.newmenu-item{transition:background}` `P:1004` | 120ms ease | U01b-S16 |
| 28 | `.grp-mrow,.grp-frow{transition:background}` `P:1005` | 120ms ease | U01b-S37 |
| 29 | `.btn,.rkb-pillbtn,.st-btn{transition:…transform}` `P:1006` | 140ms / 120ms ease | U01a-T07 |
| 30 | `.btn:active,.rkb-pillbtn:active{transform:scale(.97)}` `P:1007` | 120ms | U01a-T07 |
| 31 | `prefers-reduced-motion` override `P:1008–1010` | `.01ms !important` | U01a-S31, U09-S07 |
| 32 | FLIP, set from JS `playRowFlip()` `P:2729` | 180ms cb(.2,.8,.2,1) | U01b-S04 |

---

## 3. Dormant and unreachable prototype code (must be ruled, not ignored)

The v3 file carries two generations of UI: the abandoned Bot-page shell (`.rkb-list`, `.bbot`,
`.rkb-head`, `.bshell`) and the rail-first shell that replaced it. CSS and JS for the old one are
still present. D29 counts *user-visible* parity, so these are not fidelity work — but they are
hazards: a slice that "ports the prototype CSS" would port dead rules and call it done.

| Code | Where | Why unreachable | Ruling |
|---|---|---|---|
| `.app.collapsed` (+ `.rail-toggle`, `.rail-brand`, `.rail-sec`, `.rail-foot .env*`) | `P:54, 84–94`, `P:2066–2068` | no `#collapse` element in v3; the referenced `.rail-brand/.rail-sec/.repo` are v2 markup | **implement** (Q2 ruled; shipped by U10) → `U01a-S23`: toggle + `--rail-min:64px` + persisted state |
| `.bshell`, `.bbot`, `.rkb-list`, `.rkb-bot`, `.rkb-head`, `.rkb-status` | `P:391–407`, `P:501–506`, `P:528–534` | Bot page's inner Bot list replaced by the rail (D18) | **delete** on port |
| `.rkb-head`, `.rkb-status` JS (`selectBot`, `wireBot`) | `P:2214–2236` | no `.rkb-bot[data-switch]` remains (wired at `P:2236` against an empty selector) | **delete** on port |
| `#repo-info`, `showRepoChat()` | `P:1272–1281`, `P:2517–2543` | function never called | **delete** on port (repo chat = Bots tab, D20) |
| `.rail-set` | `P:712–716` | no `.rail-set` element (settings moved into rail foot as `#open-settings`) | **delete** |
| `.sec-head` handler, `.bp-name`, `.bot`, `.repo`, `.member` handlers | `P:2092`, `P:2160–2171`, `P:2127–2134` | v1/v2 selectors left in v3 | **delete** |
| `.bshell`/`.bpanel` older variants | `P:391–394` | superseded | **delete** (keep `.tab .live`, `P:393`, used at `P:1301`) |
| `.syschip`, `.empty3`, `.st-empty`, `.st-empty-t`, `.grp-form`, `.grp-repo`, `.grp-check`, `.grp-select`, `.grp-ffoot`, `.team-inbox`, `.btn.ghost`, `.chip*`, `.pill-wait` | various CSS | styled, never instantiated | **question**: `.grp-form` is the in-panel group form doc 11 §7.3 describes (superseded by `#group-modal`, D21); the rest are reusable states (`.chip`, `.empty3`) — decide keep-as-token vs delete |
| `--input` token | used at `P:664`, `P:791` | **never defined** in either theme → those two declarations are invalid and dropped | **gap** (U01a-T05): search focus border and `#nb-perm` border are currently invisible |
| Material Symbols stylesheet | `P:7` | no `.material-symbols*` element uses it | **decorative** (dead link); icons are inline Octicon SVG |
| `.newmenu-search` | `P:1026`, `P:2563` | focused on open, no filtering handler | **question** (Q4): the menu search filters nothing |
| `#grp-close`, `.grp-link` (显示已选), `.rv-act button` (回复 / 查看增量), `#repo-upstream`, `st-seg`/`st-btn`/`st-switch` in settings, `#side-toggle` CSS rule | `P:1851`, `P:1855`, `P:1506`/`P:1531`, `P:1891`, `P:1967–2044`, `P:755` | rendered but unwired (no handler, or id typo: elements carry `class="side-toggle"`, the CSS rule keys on `#side-toggle`) | **dormant**: each needs a row verdict (U01b/U05/U07 rows say `implement` or `decorative`) |
| `.repo-chat` height `calc(100vh - 92px)` | `P:953` | assumes a 92px header that v3 does not have | **gap** (U04-S14): measure real height |
| **125 CSS classes with no DOM node and no JS reference** | whole stylesheet | measured: `css_classes - (body_classes ∪ js_classes)` | **question** (Q23): the two-generation CSS is ~⅓ dead. Porting it wholesale ports dead rules; dropping it wholesale loses live styles that a future surface needs (`.chip`, `.empty3`, `.toolcard`, `.diffcard`, `.rtabs`, `.member`, `.team-*`). Ruling: port only classes the shipped surfaces use; keep the rest in a `_dormant.css` reference file, not in the product bundle. |
| 3 DOM classes with **no CSS rule** | `P:1037` (`fn`), `P:1096` / `P:1347` (`side-toggle`), `P:2294` (`stop`) | `.fn` and `.stop` are unstyled hooks (JS keys on them); `side-toggle` is the toggle hook whose CSS rule keys on `#side-toggle` instead | **gap**: style by class, not id; `.fn` needs no style but must survive the port |

### 3.1 Id and selector reachability (measured, not asserted)

`83` HTML ids exist; `59` are read by `getElementById`; one JS read targets a missing id (`collapse`)
and one CSS rule targets a missing id (`#side-toggle`). The full mapping is checked mechanically by
U00-S09.

| Set | Count | Verdict |
|---|---|---|
| HTML `id` attributes | 83 | every one must survive the port with the same name (CSS, JS and acceptance scripts key on them) |
| read by `getElementById` | 59 | must exist and be non-null at the moment the script runs; a null read is a silent no-op, so U00-S09 fails on `getElementById('X')` without a matching `id="X"` in the built page |
| JS reads with no element | 1 (`collapse`) | dead path; U01a-S23 governs whether it becomes real |
| CSS `#id` selectors with no element | 1 (`#side-toggle`) | dead rule; U01b-S35 |

---

## 4. U00 — the checklist itself (meta rows)

The checklist is not self-proving. These rows are the evidence that it really covers the prototype
and that its status column is honest.

| ID | Surface | What must be true | Proof | Status | Flag |
|---|---|---|---|---|---|
| U00-S01 | interaction | Every surface in §2.1 maps to ≥1 row: the script extracts `#id` / `.class` anchors from the frozen prototype and fails on a surface with no row citing it. | `run:u00_coverage.mjs#surface-coverage` | done | |
| U00-S02 | animation | Every `transition:`/`animation:` declaration in §2.3 (32 rows of the motion table) is cited by ≥1 row. New declarations in the prototype fail the check until a row exists. | `run:u00_coverage.mjs#motion-coverage` | done | |
| U00-S03 | interaction | Every `P:<n>` citation in this file resolves `1 ≤ n ≤ 2813`, and the cited line is non-empty (no drifting quotes). | `run:u00_coverage.mjs#cite-range` | done | |
| U00-S04 | token | §1 summary counts equal the actual row count per slice, per status, parsed from the tables below. | `run:u00_coverage.mjs#counts` | done | |
| U00-S05 | interaction | Every row has an ID matching `^U\\d{2}[ab]?-[ST]\\d{2}$` (e.g. `U01a-S07`, `U02-T03`), a non-empty proof, and a status in `{todo, done, n/a}`. | `run:u00_coverage.mjs#row-shape` | done | |
| U00-S06 | interaction | Every row's slice value is one of `U00 U01a U01b U02 … U09`, and matches the ID prefix. | `run:u00_coverage.mjs#slice-prefix` | done | |
| U00-S07 | interaction | Every dormant/dead code from §3 carries a verdict (`delete` / `implement` / `question`) in a row. | `run:u00_coverage.mjs#dormant-verdicts` | done | |
| U00-S08 | interaction | This document is linked from the design index and the codemap index, and `bash scripts/check.sh docs` is green. | `run:scripts/check.sh docs` | done | |
| U00-S09 | interaction | Id reachability: every `getElementById('X')` in the shipped frontend has a matching `id="X"` in the served page, and no CSS `#id` selector targets a missing id (the docs gate already does this for `web/assets.py`; the UI must keep it true across the split). Measured baseline: 83 ids, 59 reads, 2 misses (`collapse`, `#side-toggle`). | `run:u00_coverage.mjs#id-reachability` | done | |

---

## 5. U01a — rail sections, folders, collapse, selection, keyboard

Source: `.crail` (`P:857–886`), section markup (`P:1018–1087`), folder CSS (`P:961–968`), folder JS
(`P:2668–2688`), collapse CSS (`P:54, 84–94, 2066`).

### 5.1 Structure and data

| ID | Surface | What must be true | Proof | Status | Flag |
|---|---|---|---|---|---|
| U01a-S01 | view | Rail occupies `300px` (`:root{--rail:300px}` at `P:856`, `.crail{width:var(--rail)}` at `P:857`; the `252px` at `P:14` is overridden); `.crail` is one grid column; the rail never scrolls as a whole. | `dom:u01a_shell.mjs#A14` | done | weaker: 轨道宽度已实测；「整条左栏不滚」只有 `.crail-body{overflow:auto}` 在页面里，没有单独的计算断言 |
| U01a-S02 | view | Three sections in this order: **Bots**, **群聊**, **仓库** — `.crail-sec` labels at `P:1034`, `P:1063`, `P:1071`, styled at `P:863` (11px/600/`letter-spacing:.05em`/`--fg-muted`, `padding:10px 8px 4px`). | `dom:u01a_shell.mjs#A1` | done | weaker: 顺序已证；`.crail-sec` 的字体值未断言，且页面多一条 `text-transform:uppercase`（§7 F3） |
| U01a-S03 | view | Bots and 群聊 headers each carry a trailing `.csec-add` `+` (`#new-bot`, `#new-group-inline`); 仓库 has none. Both are `<button>` with `title`; `#new-bot` also has `aria-label="新建 Bot"`. | `dom:u01c_rail.mjs#section-adds` | done | done: Bots/群聊 段头各一颗 `+`（`#new-bot`/`#new-group-inline`，都是 `<button>` + `title`；`#new-bot` 另有 `aria-label`），仓库没有；两颗都真的打开 U01b 的对应弹窗（C02）。文本契约 `test_u01c_rail.py::test_page_has_per_section_create_buttons` |
| U01a-S04 | view | Each Bot folder renders `.folder-h` (`.caret` ▾, `.fn` name, `.fcnt` count) and a `.folder-body` containing `.cbot` rows; folder count = number of direct `.cbot` children. | `dom:u01a_shell.mjs#A2` | done | |
| U01a-S05 | view | Creating a Bot into a folder (that folder's `+` → `bot.create {folderId}`) updates `.fcnt` without a page reload; moving it to another folder (`bot.update {folderId}` via drag, U01b-S02) does too. Dragging to "unfiled" has no frame (U01b restores honestly), so it is outside this row. | `run:u10_sweep.mjs#U01a-S05`；`dom:u01b_shell.mjs#S02` | done | text amended in U10（「移出分组」改为跨分组移动） |
| U01a-S06 | view | Every Bot row (`.cbot`) shows: blob avatar 32×32, name 13.5px/19px/500, snippet 11.5px/16px muted, right column with time 10.5px faint + status dot 7px. | `css:u_tokens.mjs#cbot-anatomy` | done | done: 头像 32 / 名字 13.5-19-500 / 摘要 11.5-16 / 时间 10.5 / 状态点 7px 全部由 `u_tokens.mjs` 按原型声明逐值断言；行解剖同时由 `dom:u01c_rail.mjs#row-anatomy`（C04）证 |
| U01a-S07 | state | Status dot colours: `run` → `--rk-working` (`#0E9F5A` dark / `#10AB61` light), `wait` → `--rk-warning`, `idle` → `--rk-faint` (`P:517`). Status is never colour-only: the snippet text says the state. | `dom:u01c_rail.mjs#status-dots` | done | done: 点色取 `--rk-working`/`--rk-warning`/`--muted`（`u_tokens.mjs#status-dot-colours`，含对底色的 3:1）；状态来自真帧（C05：会话 active→run、排队任务→wait、其余 idle），活回合运行时点真的变（C06），**没有任何名字分支**（反向注入 U01c #1） |
| U01a-S08 | view | Group row (`.cgroup`) shows two stacked 24×24 avatars at offsets `left:0/top:0` and `left:14px/top:8px` inside a 40×32 `.gav` (`P:877–880`). | `css:u_tokens.mjs#group-avatars` | done | done: 40×32 盒、两个 24×24 头像、`(0,0)` 与 `(14,8)`、2px 边，逐值对原型 |
| U01a-S09 | view | Repo row (`.crepo`) shows the same stacked avatar treatment plus a `.cnt` pill on the right (`P:940`) when the repo has pending items; repos with 0 pending show no pill. | `dom:u01c_rail.mjs#repo-count` | done | done: `.cnt` 来自真实 `candidate.list {reviewState:local_only}`（C08：2/1/无），0 条不画胶囊；读失败是「未知」不是 0 |
| U01a-S10 | view | Rail footer (`P:1081–1085`): local user chip 26px circle + label, `连接应用` pill (28px, 11.5px), settings icon button; separated by a top border `--border`; pinned to the bottom (`.crail-foot`, `flex:none`). | `dom:u01c_rail.mjs#rail-foot` | done | done: 页脚钉底（`bottom` 与轨道底差 ≤1px）、26px 圆形身份、28px `连接应用`（M5 禁用）、上边框 `--line`；`#open-settings` 真的打开 U07 的弹窗（C11） |
| U01a-S11 | view | Rail top row (`P:1019–1024`): search, notifications, `+` in that order, each 32×32 circular `.crail-ibtn` with `title`; `+` has `id="new-menu"`. | `dom:u01c_rail.mjs#rail-top` | done | done: 顶行三颗 32px 圆钮（搜索/通知/新建，各有 `title`+`aria-label`）；搜索**真的筛行**（C10：按名字命中、其余段报「没有匹配」而 `data-state` 仍是 ready），通知是真实待审计数（C09：3 = 2+1，逐仓库条目；空内核不出数字、浮层说「还没有绑定仓库」） |
| U01a-S12 | view | Only the middle region scrolls (`.crail-body`, `overflow:auto`); the top row and the footer stay put at 1280×800 and 1440×900. | `shot:1440x900/dark/rail` | done | done: 原型 vs 实现逐像素（同视口/同 DPR/同主题，1440×900 与 1280×800 × dark/light，文字蒙版 + 按段 ±2px 对齐），并存 `parity.json`；结构几何（轨道宽/顶行高/段头高/行高/页脚高/段位置）全部 Δ≤2px，bots/groups 段像素差 ≤3%，repos 段 8–10%（原型 `.crepo .grp` 是死选择器，副标题按 14px 渲染，见 U01c 规格 §4.3） |
| U01a-S13 | view | Rail renders real data: every Bot, group and repo row comes from a protocol method, never from the prototype's mock list. Zero rows ⇒ the empty states of U01a-S19, not a blank region. | `dom:u01a_shell.mjs#A1` | done | spec-derived |
| U01a-S14 | state | Long names truncate with `text-overflow:ellipsis` on name and snippet without breaking row height (`.nm`, `.snip`, `P:873–874`); a 200-character Bot name is the fixture. | `dom:u01a_shell.mjs#A14` | done | |

### 5.2 Collapse and selection

| ID | Surface | What must be true | Proof | Status | Flag |
|---|---|---|---|---|---|
| U01a-S15 | interaction | Clicking `.folder-h` toggles `.bot-folder.closed`; the body's `max-height` goes `900px → 0` and `opacity 1 → .55`; the caret rotates `-90deg` (`P:962–967`). | `dom:u01a_shell.mjs#A3` | done | |
| U01a-S16 | animation | Collapse runs `max-height .22s cubic-bezier(.2,.8,.2,1), opacity .18s ease` and the caret `transform var(--tr)` = `200ms cubic-bezier(.25,.46,.45,.94)` (`P:962`, `P:965`, `P:14`). | `dom:u01a_shell.mjs#A3` | done | |
| U01a-S17 | interaction | Collapsed state persists across reload (doc 15 U01a: "collapse persists") — server-side or `localStorage`, and restoring it must not animate on first paint. | `dom:u01a_shell.mjs#A4` | done | spec-derived; weaker: 跨刷新已证，「首帧不动画」未断言 |
| U01a-S18 | interaction | Exactly one rail row carries `.sel` at a time; selecting a Bot deselects any group/repo (`P:2388` clears `.cbot,.cgroup`; `P:2411` clears `.cbot,.cgroup,.crepo`). Selected row background is `--sel`. | `dom:u01a_shell.mjs#A5` | done | |
| U01a-S19 | state | Empty states, one per section, honest and distinct: no Bots (offers 新建 Bot), no groups (offers 新建群聊), no repos (offers 添加仓库). Copy must not claim "no data" when the truth is "not loaded". | `dom:u01c_rail.mjs#empty-sections` | done | spec-derived；done: 三段空态各自带「新建 Bot / 新建群聊 / 添加仓库」动作（C03，且在空内核里真的打开弹窗）；空态文案仍是「还没有 …」 |
| U01a-S20 | state | Loading state: the rail shows a skeleton/indeterminate row set, and never an empty state while a request is in flight (distinguish *loading* from *empty* — doc 11 §7.3 "must not lie"). | `test:tests/test_rail_shell.py#test_page_rail_states_are_css_driven` | done | spec-derived; weaker: 初始 `loading` 与五态显隐已断言；形态是文本行「正在加载…」，不是骨架（行允许 indeterminate） |
| U01a-S21 | state | Disconnected state: an unreachable kernel **clears** the three sections' rows (stale data rendered as fresh is the S18 lesson) **and** shows an explicit offline row on the rail with the reason (`内核不可达` / `连接断了`) plus a working **重连** control; the sections stay `data-state="disconnected"`, so the page never claims "no Bots". | `dom:u10_sweep.mjs#U01a-S21` | done | spec-derived；text amended in U10 to the shipped semantics（Q1 ruled） |
| U01a-S22 | interaction | Selection survives a reload and re-selects the same conversation; the URL/route reflects it so a reload deep-links correctly. | `test:tests/test_u01c_rail.py#test_page_declares_no_rail_deep_link` | n/a | spec-derived；n/a: 冻结原型**没有**任何指向 bot/群聊/仓库的 URL 状态——它只有 `?rail=collapsed`（P:2068）、`?side=hidden`（P:2362）、`?theme=`（P:2088）、`?settings=1`（P:2091）、`?newbot=1`（P:2273）与 `?page=<repo tab>`（P:2422）。没有可抄的状态；发明一个不是对等，所以记 n/a（理由见 U01c 规格 §1/§6 D4） |
| U01a-S23 | state | Collapsed rail: `body.shell.collapsed` switches the grid to `--rail-min:64px` (`P:54`, `P:62`); the `.rail-toggle` at the rail's right edge rotates its caret `var(--tr)` (`P:60–64`, `P:84–94`); the state persists in `localStorage["postel.rail.collapsed"]` and is restored on reload. | `dom:u10_sweep.mjs#U01a-S23` | done | dormant；text amended in U10: implemented（Q2 ruled） |

### 5.3 Keyboard and interaction affordances

| ID | Surface | What must be true | Proof | Status | Flag |
|---|---|---|---|---|---|
| U01a-S24 | interaction | Every rail row is a `<button>` (native focusability); Tab order equals visual DOM order: top icons → section `+` → folders → rows → footer. No `tabindex>0`. | `dom:u01c_rail.mjs#tab-order` | done | done: Tab 前四站 = 搜索 → 通知 → 新建 → 段头 `+`（真键盘走出来的），左栏无 `tabindex>0`（C13）；行仍是原生 `<button>` |
| U01a-S25 | interaction | Enter and Space activate a focused row exactly once (no double-fire, no scroll on Space). | `dom:u01a_shell.mjs#A8` | done | |
| U01a-S26 | interaction | Focus is visible: a `:focus-visible` ring of at least 2px in `--link`/`--fg`, offset ≥1px, on every interactive element, in both themes, ≥3:1 against the adjacent background. **The prototype defines no focus ring at all** (`:focus` rules exist only for text inputs, `P:583/664/761/779/909`). | `dom:u01a_shell.mjs#A9` | done | spec-derived; weaker: 宽度/样式/`:focus-visible` 已实测，3:1 对比度未测（U07-S11 负责实测对比度） |
| U01a-S27 | interaction | Icon-only buttons expose an accessible name (`title` and/or `aria-label`): `#new-bot` has both (`P:1034`); search/notification/`+`/settings have `title` only — must gain `aria-label`. | `dom:u01c_rail.mjs#accessible-names` | done | gap；done: 搜索/通知/新建/设置四颗钮都有 `title` **和** `aria-label`（C01/C11） |
| U01a-S28 | animation | Row hover background transitions in `140ms ease` (`.cbot,.cgroup,.crepo{transition:background .14s ease}`, `P:998`); the section `+` hover is `140ms` (`P:864–865`, no transition declared — inherits none). | `css:u_motion.mjs#row-hover` | done | gap；done: `.cbot/.cgroup/.crepo` 计算出的 `background .14s ease` 与原型 P:998 逐值一致（缺陷 F2 已修，见 U01c 规格 §2） |
| U01a-S29 | animation | `.crail-ibtn:active` scales to `.92` over `140ms` (`P:1001–1002`); `.chat-float:active` scales to `.94` over `150ms` (`P:999–1000`). | `css:u_motion.mjs#press-scale` | done | done: `.crail-ibtn:active` 0.92 / `.chat-float`（本页挂在 `.side-toggle:active`）0.94，过渡 140/150ms 与原型 P:999–1002 一致；顺带把 `.side-toggle` 的 color/background 从 .12s 改回原型的 .15s |
| U01a-S30 | interaction | Rail selects by pointer *and* keyboard; pointer selection must not require a double click, and a drag must not also fire a click (see U01b-S11). | `dom:u01b_shell.mjs#S11` | done | |
| U01a-S31 | interaction | `prefers-reduced-motion: reduce` reduces every animation/transition to `.01ms` (`P:1008–1010`); the rail must still change state, just without motion. | `css:u_motion.mjs#reduced-motion` | done | done: `emulateMediaFeatures(reduce)` 下左栏三处过渡都被压到 .01ms，且折叠类仍照常切换（状态改变、只是没有动画） |
| U01a-S32 | state | Both themes render the rail: `[data-theme="dark"]` is the default (`P:2`), `[data-theme="light"]` must keep ≥4.5:1 for 11px `.crail-sec` labels (`P:863`) and 10.5px timestamps (`P:876`). | `css:u_tokens.mjs#rail-contrast` | done | done: 实测两套主题：11px 段头 6.26:1（dark）/ 6.11:1（light），10.5px 时间戳 8.85:1 / 7.56:1，全 ≥4.5:1（`u_tokens.mjs` 从活的 computed 颜色算，不是查表） |

### 5.4 Rail tokens

| ID | Surface | What must be true | Proof | Status | Flag |
|---|---|---|---|---|---|
| U01a-T01 | token | `.crail` background `--bg` (`#0A0A0A` dark / `#FFFFFF` light), right border `1px solid var(--border)` (`P:857`, `P:53–55`). | `test:tests/test_rail_shell.py#test_page_rail_uses_tokens_only` | done | |
| U01a-T02 | token | Rail row radius `12px`, padding `8px`, gap `10px` (`P:867`); list gap `2px` (`P:866`); folder header radius `8px`, padding `6px 8px` (`P:963`). | `css:u_tokens.mjs#rail-radii` | done | done: 行 12/8/10、列表 gap 2、分组头 8 与 `6px 8px` 全部对原型声明相等 |
| U01a-T03 | token | Blob avatar geometry: `border-radius:54% 46% 48% 52% / 50% 56% 44% 50%`, eyes `3.5×5.5px` radius `999px`, colour from `--av` (`P:522–525`); 10 named shapes `.sh1`–`.sh10` (`P:797–805`) selectable in the new-Bot dialog. | `css:u_tokens.mjs#blob-avatar` | done | done: blob 圆角、眼睛 3.5×5.5/999px、`.sh1`–`.sh10` 十个形状逐个与原型一致 |
| U01a-T04 | token | Section label: `11px`, `600`, `letter-spacing:.05em`, `--fg-muted`, `padding:10px 8px 4px` (`P:863`). Row name `13.5px/19px/500`; snippet `11.5px/16px`; time `10.5px` (`P:873–876`). | `css:u_tokens.mjs#rail-type` | done | done: 段头 11/600/.05em（letter-spacing 按 .05em×11px=0.55px 折算比对）、名字 13.5/19/500、摘要 11.5/16、时间 10.5（缺陷 F3 已修：渲染文本与 DOM 文本一致，不再大写） |
| U01a-T05 | token | `--input` is referenced (`P:664`, `P:791`) but **never defined**; the two rules that use it are invalid. Fix: define it in both themes (`dark #F5F5F538`, `light #1C1C1C3D` — the values `--rk-input` already uses at `P:480/490`) or delete the usages. | `test:tests/test_u01b_shell.py#test_page_defines_the_input_token` | done | gap |
| U01a-T06 | token | Font stack: `--cjk:"Noto Sans SC",var(--font)` applied to `body` (`P:46`), overridden to `var(--font)` for the shell (`P:618`); mono `--mono` for ids/`code` (`P:13`). No page may fall back to a different family. | `css:u_tokens.mjs#font-stack` | done | done: `--font`/`--cjk`/`--mono` 与原型 P:11–13 逐字一致，`body` 用 `--cjk`、壳用 `--font`，等宽一律 `--mono`（缺陷 F4 已修；反向注入 U01c #2） |
| U01a-T07 | token | Control states: `.btn` height `32px`, radius `var(--r-md)` 10px, 13px/500; hover `--btn-hover`; press `scale(.97)`; `.rkb-pillbtn` height `28px`, radius 999px; `.st-btn` height `30px`, radius 8px, disabled `opacity:.5`; `#rkb-send:disabled` `opacity:.35`, `cursor:default` (`P:620–626`, `P:535–538`, `P:842–847`, `P:743`). | `css:u_tokens.mjs#button-states` | done | done: `.rkb-pillbtn` 28/999、`.st-btn` 30/8、`.rkb-send:disabled` opacity .35 + `cursor:default` 都与原型一致；T07 点名的 `.btn` 由 U04 的仓库视图引入（`#code-ref` 等），`u_tokens.mjs` 也按原型声明（32/`var(--r-md)`→10px/13/500）逐值验它，`var()` 按原型的 `:root` 展开 |

---

## 6. U01b — drag + FLIP, `+` menu, create dialogs, right-panel collapse

Source: drag CSS (`P:981–984`), drag JS (`P:2704–2806`), menu (`P:931–935`, `P:2560–2578`), dialogs
(`P:717–726`, `P:969–975`, `P:772–795`, `P:1848–1945`), panel collapse (`P:748–755`, `P:890–891`,
`P:2346–2365`).

### 6.1 Drag and drop with FLIP

| ID | Surface | What must be true | Proof | Status | Flag |
|---|---|---|---|---|---|
| U01b-S01 | interaction | All Bot, group and repo rows are `draggable` (`P:2762`) and reorder within their list; the new order persists across reload. | `dom:u01b_shell.mjs#U01b-S01` | done | |
| U01b-S02 | interaction | A Bot can be dropped into another folder; the destination folder's `.fcnt` increments and the source's decrements, and the move persists. | `dom:u01b_shell.mjs#U01b-S02` | done | |
| U01b-S03 | interaction | Dragging a Bot over a **collapsed** folder opens it (`P:2788–2790` `folder.classList.remove('closed')`) so the drop target is visible. | `dom:u01b_shell.mjs#U01b-S03` | done | |
| U01b-S04 | animation | Every row that shifted animates to its new position: FLIP `transform .18s cubic-bezier(.2,.8,.2,1)`, clean-up after `260ms` (`P:2719–2741`). Measured: first frame is translated, last frame is identity. | `css:u01b_shell.mjs#U01b-S04` | done | |
| U01b-S05 | interaction | The dragged row gets `.dragging` (`opacity:.4`, `P:982`; class set at `P:2767`) and is excluded from the FLIP set; on `dragend` the class and all `.drop-hover` classes are removed. | `dom:u01b_shell.mjs#U01b-S05` | done | |
| U01b-S06 | state | Drop target highlight: `.folder-body.drop-hover` / `.crail-list.drop-hover` background `--bg-muted`, radius `10px`; `.bot-folder.drop-hover .folder-h` background `--bg-muted` (`P:983–984`). | `dom:u01b_shell.mjs#U01b-S06` | done | |
| U01b-S07 | interaction | Insertion point follows the pointer: the row goes before/after based on whether the pointer is above or below the row's vertical midpoint (`dragAfterElement`, `P:2704–2711`) — verified by dropping at 25% and 75% of a row. | `dom:u01b_shell.mjs#U01b-S07` | done | |
| U01b-S08 | interaction | Row `cursor:grab` (`P:981`); while dragging, `cursor:grabbing` is expected on the source **not specified in the prototype** — implement as a deliberate small addition and note it. | `dom:u01b_shell.mjs#U01b-S08` | done | gap |
| U01b-S09 | interaction | Cross-list drops are rejected: a group cannot be dropped into the Bots list and a Bot cannot be dropped into the repos list (`P:2796–2805` type-checks with `wireSortableList(list, cls)`). | `dom:u01b_shell.mjs#U01b-S09` | done | |
| U01b-S10 | interaction | Order and folder assignment persist server-side (doc 15 U01a/U01b: "folders/drag persist"), not only in the DOM. A reload returns the post-drag order. | `dom:u01b_shell.mjs#U01b-S10` | done | spec-derived |
| U01b-S11 | interaction | Dragging must not trigger the row's click/selection (`dragend` vs `click`); after a drag the selection stays where it was. | `dom:u01b_shell.mjs#U01b-S11` | done | |
| U01b-S12 | interaction | Keyboard alternative for reordering: with a row focused, a documented shortcut (e.g. `Alt+↑/↓`, `Alt+Shift+↑/↓` to cross folders) performs the same move and the same FLIP. Required by U01a's "keyboard reachable" acceptance; the prototype has no keyboard path. | `dom:u01b_shell.mjs#U01b-S12` | done | spec-derived |

### 6.2 The `+` menu

| ID | Surface | What must be true | Proof | Status | Flag |
|---|---|---|---|---|---|
| U01b-S13 | dialog | `#new-menu` toggles `#newmenu`; clicking outside or on the `+` again closes it (`P:2560–2578`); `Escape` closes it. | `dom:u01b_shell.mjs#U01b-S13` | done | |
| U01b-S14 | view | Exactly five entries in this order and this copy: `新建 Bot` (`+`), `导入智能体` (`⇩`), `新建群聊` (`◎`), `新建分组` (`▣`), `添加仓库` (`▤`) (`P:1027–1031`), each `.newmenu-item` with an 18px `.mi` glyph column (style `P:933–935`). | `dom:u01b_shell.mjs#U01b-S14` | done | |
| U01b-S15 | view | Menu geometry: absolutely positioned at `left:8px; top:52px; width:270px`, radius `14px`, `z-index:30`, `padding:8px`, shadow `0 16px 40px rgba(0,0,0,.22)` (`P:931`); it overlays the rail, it does not push it. | `shot:u01b/02-newmenu-dark.png`; `run:u09_shots.mjs#newmenu` | done | |
| U01b-S16 | animation | Menu enters with `popIn .16s cubic-bezier(.2,.8,.2,1) both`, `transform-origin: top left` (`P:993`); items hover `background .12s ease` (`P:1004`). | `css:u01b_shell.mjs#U01b-S16` | done | |
| U01b-S17 | interaction | On open, focus moves to `.newmenu-search` (`P:2563`, input at `P:1026`); `↑/↓` move through entries and `Enter` activates; the search input **filters nothing in the prototype** — either implement filtering or remove it (Q4). | `dom:u01b_shell.mjs#U01b-S17` | done | gap |
| U01b-S18 | interaction | Entry → surface wiring: `新建 Bot` → `#newbot-modal`; `新建群聊` → `#group-modal` (and switches to chat mode first); `新建分组` → `#folder-modal`; `添加仓库` → `#addrepo-modal`; `导入智能体` → **`#import-modal`** (U22: the real flow — source folder, detected `charter.md`/`AGENTS.md`, final name with collision suffix, size, preview, fixed worker/L1, 取消/导入). The prototype's placeholder toast (`P:2570–2573`) and the interim honest "M5" disabled entry are both retired: no importer, no silent no-op. | `dom:u01b_shell.mjs#U01b-S18`; `dom:u01b_shell.mjs#U22-S01` | done | question（U22 解禁：导入真流程，M5 标签移除） |

### 6.3 Centered create dialogs

| ID | Surface | What must be true | Proof | Status | Flag |
|---|---|---|---|---|---|
| U01b-S19 | dialog | All modals share `.modal` (`position:fixed; inset:0; place-items:center`), a `.modal-mask` at `rgba(0,0,0,.5)`, and a panel that is **centered** in the viewport (`P:717–722`). Verified by measuring the panel's centre against the viewport centre (±1px) at both viewports. | `dom:u01b_shell.mjs#U01b-S19` | done | |
| U01b-S20 | dialog | Panel widths: generic `540px` (`.modal-panel`), group/folder `460px` (`.grp-panel`), new Bot and add repo `460px` (`.nb-panel`), max `calc(100vw - 32px)`; max height `calc(100vh - 80px)` with internal scroll (`P:722`, `P:969`, `P:772`). | `css:u01b_shell.mjs#U01b-S20` | done | |
| U01b-S21 | animation | Mask fades `fadeIn .18s ease`; panel `popIn .2s cubic-bezier(.2,.8,.2,1)` (from `opacity:0; translateY(8px) scale(.985)`) (`P:991–992`). Closing removes the panel immediately (no exit animation in the prototype — Q5). | `dom:u01b_shell.mjs#U01b-S21` | done | gap |
| U01b-S22 | dialog | `Escape` closes every dialog; the mask closes every dialog; `✕` closes the group, folder and settings dialogs (`data-close-*`). **`#grp-close` has no handler** (`P:1851`; the close bindings at `P:2619` cover only `[data-close-group]` buttons) and `#newbot`/`#addrepo` panels have no `✕` — the group `✕` must work (Q6). | `dom:u01b_shell.mjs#U01b-S22` | done | gap |
| U01b-S23 | dialog | After open, focus lands in the first field (name input) with a ~30ms delay (`P:2254`, `P:2484`, `P:2588`, `P:2664`); focus is trapped inside the dialog while open and returns to the invoker on close. | `dom:u01b_shell.mjs#U01b-S23` | done | spec-derived |
| U01b-S24 | dialog | `#group-modal` (新建群聊): name input `maxlength=40`, `#grp-filter` filters Bot rows by substring and hides emptied folder rows (`P:2620–2627`), `#grp-count` shows `(n)`, folder tri-state checkbox selects/clears a whole folder, `#grp-create` is **disabled unless name non-empty and 2 ≤ n ≤ 10** (`syncGroupForm`, `P:2471–2476`). | `dom:u01b_shell.mjs#U01b-S24` | done | |
| U01b-S25 | dialog | Creating a group appends a `.cgroup` row with `刚刚`, opens it, and the thread header shows the name and `群聊 · n 个成员` (`P:2487–2505`, `P:2631–2653`). Cancel creates nothing. | `dom:u01b_shell.mjs#U01b-S25` | done | |
| U01b-S26 | dialog | `#folder-modal` (新建分组): name `maxlength=30`, create is a no-op on blank input (`P:2674–2686`); the new folder appears **before** `#new-folders` with count `0` and copy `空分组`; empty folders are created and visible. | `dom:u01b_shell.mjs#U01b-S26` | done | |
| U01b-S27 | dialog | `#addrepo-modal` (添加仓库): fields 名称 / 本地路径 / 上游（可选）, member picker with folder tri-state + `#repo-count`, hint copy `按分组选，或一个个选；之后也可以改` and the "仓库 = 一个群聊 + 代码视图…" explainer; 添加 appends a `.crepo` row and opens repo mode (`P:2593–2618`). `#repo-upstream` is captured but unused — it must be sent. | `dom:u01b_shell.mjs#U01b-S27` | done | gap |
| U01b-S28 | dialog | `#newbot-modal` (新建 Bot): avatar preview, name `maxlength=40` (default `新 Bot`), **10 shapes** `.sh1–.sh10`, **8 colours**, a **role** select with 2 presets (`manager` / `worker`, D09 — the prototype's 3 permission levels are replaced; options and labels come from `bot.presets`); selecting a shape/colour re-renders the preview and the mini shape colour (`renderNewBot`, `P:2245–2253`). Created row appears in the rail with a role badge + `权限 <level>`, and is selected (`P:2258–2272`). | `dom:u01b_shell.mjs#U01b-S28` | done | D09（issue #128）有意改变原型：创建界面收成两个角色预设 |
| U01b-S29 | dialog | New-Bot name is HTML-escaped (`P:2260`) and then written through `innerHTML` (`P:2264–2267`, re-set by `textContent` at `P:2268`) — and the product must **not** use `innerHTML` for this at all (doc 11 §12 "zero-innerHTML"); the acceptance check asserts the created row's text is the literal input for `<img src=x onerror=…>`. | `dom:u01b_shell.mjs#U01b-S29` | done | gap |
| U01b-S30 | dialog | The group's `显示已选` link (`.grp-link`, `P:1855`) filters the member list to checked rows — **no handler in the prototype**; implement or remove (Q6). | `dom:u01b_shell.mjs#U01b-S30` | done | dormant |

### 6.4 Right-panel collapse that stretches the chat

| ID | Surface | What must be true | Proof | Status | Flag |
|---|---|---|---|---|---|
| U01b-S31 | interaction | The panel toggle (`.side-toggle`, the `chat-float` button at `P:1096`) adds `.side-hidden` to `.app`, which sets `#chat-view .rkb{grid-template-columns:minmax(0,1fr) 0px}` — the chat column **grows** by the panel's 344px (`P:748`, `P:890`). Assert the chat column's measured width increases by ≥340px. | `dom:u01b_shell.mjs#U01b-S31` | done | |
| U01b-S32 | animation | The stretch animates `grid-template-columns .22s cubic-bezier(.2,.8,.2,1)`; the panel's content fades `opacity .16s ease` and becomes `pointer-events:none` (`P:890–891`, `P:749–751`). Toggling is reversible and does not reflow the rail. | `css:u01b_shell.mjs#U01b-S32` | done | |
| U01b-S33 | interaction | On the Code page the same toggle removes the About sidebar and widens the content to one column (`P:752–753`); the toggle's `on` class and `title` (`收起右侧栏` / `展开右侧栏`) stay in sync (`syncSideToggles`, `P:2349–2364`). | `dom:u01b_shell.mjs#U01b-S33` | done | |
| U01b-S34 | interaction | The collapsed state persists per surface (Bot chat vs Code) across reload; `?side=hidden` is the demo hook (`P:2363`). | `dom:u01b_shell.mjs#U01b-S34` | done | spec-derived |
| U01b-S35 | interaction | `#side-toggle` CSS rule (`P:755`) targets an **id that does not exist** (elements carry `class="side-toggle"`). Delete the dead rule; keep the transition on the class. | `dom:u01b_shell.mjs#U01b-S35` | done | dormant |
| U01b-S36 | animation | Toast (`.toast`): fixed bottom-centre (`left:50%; bottom:36px; translateX(-50%)`), `--fg` background on `--bg` text, radius 999px, `padding:8px 16px`, 12.5px, `z-index:100`, shadow `0 10px 30px rgba(0,0,0,.2)`; enters `slideUp .2s ease` (from `opacity:0; translateY(10px)`); auto-dismisses after `2400ms` (`P:949`, `P:994`, `P:2552–2557`). | `css:u01b_shell.mjs#U01b-S36` | done | |
| U01b-S37 | animation | Member/folder picker rows (`.grp-mrow`, `.grp-frow`) hover background transitions in `120ms ease` (`P:1005`); checked state uses `accent-color: var(--rk-fg)` on a 15×15 checkbox (`P:919`). | `css:u01b_shell.mjs#U01b-S37` | done | |

---

## 7. U02 — chat: Bot, group, repo Bots tab; send, stream, stop

Source: `.rkb` shell (`P:497`, `P:890`), thread markup (`P:1096–1143`), message/tool/diff/approval
components (`P:541–577`), composer (`P:760–767`, `P:2280–2330`), Bots tab (`P:1314–1334`),
group thread (`P:896–901`).

### 7.1 Bot chat page

| ID | Surface | What must be true | Proof | Status | Flag |
|---|---|---|---|---|---|
| U02-S01 | view | The Bot page is a chat-first column: thread scrolls, composer is fixed at the bottom, no page padding (`#chat-view #pg-bot{padding:0;height:100vh}`, `P:889`). | `shot:u02/01-bot-chat.png`; `run:u09_shots.mjs#bot-chat` | done | |
| U02-S02 | view | Header is a **centered pill**, not a header row: `.chat-pill` with avatar 22×22, name, and status text (`.st`, 11px, `--rk-working`), horizontally centred, `max-width:82%` (`P:941–945`). | `dom:u02_chat.mjs#U02-S02` | done | |
| U02-S03 | view | Day divider `.rkb-day` (11px, `--rk-faint`, centred) appears once per calendar day of the transcript. | `dom:u02_chat.mjs#U02-S03` | done | |
| U02-S04 | view | Bot message: author name 12px/600 above a 14px/21px text block, `max-width:620px`, left aligned (`.rkb-msg`, `.rkb-bname`, `.rkb-text`; `P:543–547`). | `dom:u02_chat.mjs#U02-S04` | done | |
| U02-S05 | view | User message: right-aligned (`margin-left:auto`), bubble background `--rk-chat-user` (`#3E3E3E` dark / `#1C1C1C` light), text `--rk-chat-user-fg`, radius `16px`, padding `10px 14px` (`.rkb-msg.user`, `.rkb-bubble`; `P:544`, `P:546`). | `dom:u02_chat.mjs#U02-S05` | done | |
| U02-S06 | view | Inline `code` inside messages: `--rk-mono`, `12.5px`, background `--rk-secondary`, radius `5px`, padding `1px 5px` (`P:548`). | `dom:u02_chat.mjs#U02-S06` | done | |
| U02-S07 | view | Tool activity card (`.rkb-act`): header with count (`3 个`), one row per call with icon, description, and result; result colour `--rk-success`, running result `--rk-working` (`.res.run`); card max-width 620px, radius 12px, `--rk-card` background (`P:551–560`). | `dom:u02_chat.mjs#U02-S07` | done | |
| U02-S08 | view | Diff card (`.rkb-diff`): file name + `+4 −0` stat in the header, monospace body 12px/19px, hunk lines `--rk-link`, additions `rgba(0,186,105,.14)` (`P:561–568`). Drawn from the real patch in `agent.tool.done.output`; on reload the card is rebuilt from `thread.events` (D04b) in event-time order; no patch text → no card. | `dom:u02_chat.mjs#U02-S08` | done |  |
| U02-S09 | view | Submission/approval card (`.rkb-approval`): stage tag (`待审`/`已通过`), submission id + round, title 15px/600, meta line, actions with a spacer (`P:569–576`). The primary action's effect depends on policy (U05). **Amended by U17**: the tool-approval variant carries **three** actions — `允许` (this once), `本回合不再问` (sends `run.approve {scope:"run"}`, so later calls of the same tool in that run do not ask again) and `拒绝` — because the prototype's two-action card is the *submission* variant and the tool ask needed the answer that stops the asking. All three share one decision site. | `dom:u02_chat.mjs#U02-S09` | done | spec-derived（U17 修订） |
| U02-S10 | view | System chip (`.rkb-sys`): 11px, `--rk-faint`, `--rk-secondary` background, radius 999px, centred, `max-width:82%` — used for policy notes (`本仓库策略 assisted …`) (`P:549`; instance at `P:1134`). | `dom:u02_chat.mjs#U02-S10` | done | |
| U02-S11 | state | Streaming: assistant text appends token-by-token without re-rendering the whole thread (no scroll jump, no duplicated nodes); tool cards appear when their event arrives and update in place (`started → finished`). | `dom:u02_chat.mjs#U02-S11` | done | spec-derived |
| U02-S12 | animation | Streaming text must not re-trigger entry animations; new messages do not animate in (the prototype defines none for `.rkb-msg`). | `css:u02_chat.mjs#U02-S12` | done | |
| U02-S13 | interaction | Scroll pinning: when the thread is at the bottom, new content keeps it pinned; when the user has scrolled up, new content must **not** yank the view down, and a "jump to latest" affordance appears. (The prototype always does `scrollTop = scrollHeight` in `appendSystemNote`/`sendMessage`, `P:2304`, `P:2327` — that is the pin-only case; the unpinned case is a genuine addition.) | `dom:u02_chat.mjs#U02-S13` | done | gap |
| U02-S14 | interaction | Sending: `Enter` sends when the input is non-empty (`P:2322`); the message appears as a user bubble immediately, the input clears, the turn switches to running, and the thread pins to the bottom (`P:2315–2327`). `Enter` with empty input does nothing. | `dom:u02_chat.mjs#U02-S14` | done | |
| U02-S15 | interaction | **Shift+Enter inserts a newline** — not in the prototype (single-line `<input>`); required because multi-line prompts are normal for an agent chat. If the composer stays single-line, this row becomes `n/a` with that reason. | `dom:u02_chat.mjs#U02-S15` | done | question |
| U02-S16 | state | One circular control (`#rkc-send`): with text → send icon, `title="发送"`; with no text while a turn runs → stop icon (`rect` in a 10×10 svg), `title="停止当前回合"` (`.stop` class); with no text and no turn → `disabled` at `opacity:.35` (`P:2288–2297`, `P:741–743`). | `dom:u02_chat.mjs#U02-S16` | done | |
| U02-S17 | interaction | Stop: clicking the stop control ends the turn, appends the system note `已停止当前回合 · 工作流与排队消息保留`, and the header status becomes `已停止` (`setRunning`, `P:2307–2313`, `P:2329–2332`). The queued user messages survive (doc 11 §6, doc 15 U03). | `run:u02_chat.mjs#U02-S17` | done | |
| U02-S18 | state | Status text states: `运行中 · t2` (`--rk-working`), `等待评审` (`--rk-warning`), `空闲` (`--rk-faint`), `已停止` (`--rk-muted-fg`) — driven by `selectRailBot`/`setRunning` (`P:2214`, `P:2388`, `P:2307`). Status must never contradict the turn stream. | `dom:u02_chat.mjs#U02-S18` | done | |
| U02-S19 | interaction | History reload: reopening a Bot after a restart restores the transcript (messages, tool cards, statuses) with no loss and no duplicate day dividers (`P:2274` `?bot=` deep link is the demo hook). | `run:u02_chat.mjs#U02-S19` | done | spec-derived |
| U02-S20 | state | Empty thread (new Bot, no messages): honest state naming the Bot and offering the first action; not a blank column. | `dom:u02_chat.mjs#U02-S20` | done | spec-derived |
| U02-S21 | state | Error/disconnected mid-turn: the turn row shows a failed state with the mapped error text (no stack, no absolute path — S18 D4), the composer returns to the send affordance, and retry is offered. | `dom:u02_chat.mjs#U02-S21` | done | spec-derived |
| U02-S22 | view | Long content: a 3000-character message wraps inside `max-width:620px` without horizontal overflow; a 200-file tool result is capped with an explicit "truncated" marker rather than free scroll of the whole page. | `dom:u02_chat.mjs#U02-S22` | done | spec-derived |
| U02-S23 | animation | `.chat-pill` enters with `popIn .22s cubic-bezier(.2,.8,.2,1)` (`P:996`) — it animates once per conversation switch, not on every render. | `css:u02_chat.mjs#U02-S23` | done | |

### 7.2 Group chat

| ID | Surface | What must be true | Proof | Status | Flag |
|---|---|---|---|---|---|
| U02-S24 | view | Group header is `.grp-headpill`: stacked 22×22 avatars at `left:0/top:0` and `left:12px/top:6px` inside 34×26, then the group name; centred, `max-width:80%` (`P:897–901`). | `dom:u02_chat.mjs#U02-S24` | done | |
| U02-S25 | view | Group thread shows messages from several Bots, each with its own name colour (`.rkb-bname` inline colour per Bot identity) and no user bubble unless the human spoke. | `dom:u02_chat.mjs#U02-S25` | done | |
| U02-S26 | view | Group meta chip `#gp-meta` reads `群聊 · n 个成员` and, when unbound, `群聊 · n 个成员 · 未关联仓库`; groups have **no repo binding** (D19). | `dom:u02_chat.mjs#U02-S26` | done | |
| U02-S27 | view | Group info panel `#grp-info`: name and members list (`·`-joined), replaces the Bot right-panel while a group is open (`P:2487–2504` hides `.rkb-panel`). | `dom:u02_chat.mjs#U02-S27` | done | |
| U02-S28 | interaction | Composer placeholder is `给 <名字> 发消息` and switches with the selected conversation (`P:2405`, `P:2503`). | `dom:u02_chat.mjs#U02-S28` | done | |
| U02-S29 | state | Sending to a group addresses the **group**, and the composer must say who will answer — never silently DM a single Bot. **Amended by U18**: the label has two honest forms, `发给 <Bot>` when a mention narrows it and `全员 N 个` (with the names in the title) when it does not, because a group message without an @ is a broadcast to every member (Rakazo's semantics; the user's rule). | `dom:u02_chat.mjs#U02-S29` | done | spec-derived（U18 修订） |

### 7.3 Repo Bots tab

| ID | Surface | What must be true | Proof | Status | Flag |
|---|---|---|---|---|---|
| U02-S30 | view | `#pg-bots` is the repo's group chat: `.repo-chat` with a `.grp-headpill` (`#rp-title` = repo name, `#rp-meta` = `仓库 · <path> · main`), the same thread components, and the same composer (`P:1314–1334`). Padding `0` on the page (`P:952`), `.repo-chat` height `calc(100vh - 92px)` (`P:953`), thread padding `16px 26px 8px` (`P:955`). | `shot:u02/12-repo-bots.png`; `run:u09_shots.mjs#repo-bots` | done | |
| U02-S31 | state | The repo's Bots thread is scoped to that repo: switching repos swaps the thread, and messages must not leak between repos. | `dom:u02_chat.mjs#U02-S31` | done | spec-derived |
| U02-S32 | view | Repo composer placeholder `给这个仓库的 Bot 发消息` (`P:1328`); a message sent here is attributed to the repo conversation, not to an individual Bot. | `dom:u02_chat.mjs#U02-S32` | done | |
| U02-S33 | view | The Bots tab is the **default** tab when a repo opens (D20): `showRepoMode()` clears and re-selects `data-page="bots"` (`P:2387`), and `#pg-bots` carries `.page.on` in the static markup (`P:1314`). | `dom:u02_chat.mjs#U02-S33` | done | |

### 7.4 Composer and panel mechanics shared by all chats

| ID | Surface | What must be true | Proof | Status | Flag |
|---|---|---|---|---|---|
| U02-S34 | view | Composer pill: `min-height:48px`, radius `999px`, `--rk-card` background, `1px solid --rk-border`, `padding:5px 6px 5px 8px`; `:focus-within` border becomes `--rk-input` (`P:760–761`). | `css:u02_chat.mjs#U02-S34` | done | |
| U02-S35 | view | `.rkb-plus` is 34×34 circular with no border, transparent background, `--rk-muted-fg`; hover `--rk-secondary` + `--rk-fg` (`P:762–763`). Clicking it opens an attachment/context menu — **not implemented in the prototype**; must either be implemented or rendered `disabled` with a `title` explaining why. | `dom:u02_chat.mjs#U02-S35` | done | question |
| U02-S36 | animation | Send button press: `transform:scale(.94)` over `.12s` (`.rkb-send:active`, `P:742`); the `#rkc-send` element also transitions `transform .12s ease, background .12s ease` (`P:741`; element at `P:1151`). | `css:u02_chat.mjs#U02-S36` | done | |
| U02-S37 | interaction | `aria-live="polite"` on the thread so screen readers announce new Bot messages (repo convention already used in `src/postel_studio/web/assets.py` panels); the prototype has none. | `dom:u02_chat.mjs#U02-S37` | done | spec-derived |
| U02-S38 | state | Composer keeps the draft per conversation: switching Bot/group and back restores the unsent text. | `dom:u02_chat.mjs#U02-S38` | done | spec-derived |
| U02-S39 | state | Long input: the composer grows to a bounded height (≥3 lines) and then scrolls internally; the send button stays reachable. | `dom:u02_chat.mjs#U02-S39` | done | spec-derived |
| U02-S40 | animation | Group header pill (`.grp-headpill`, also used by the repo Bots tab) enters with `popIn .22s cubic-bezier(.2,.8,.2,1)` (`P:997`) — once per conversation switch, not on every message. | `css:u02_chat.mjs#U02-S40` | done | |

---

## 8. U03 — composer mentions → markers, interrupt, queue

Source: none in the prototype beyond the composer (`P:760–767`); markers are **spec-derived** from
[doc 14](14-agent-comment-markers.md) §2–§4 and [build plan E6 U03](15-build-plan-70.md#e6--ui).
The prototype renders mentions as plain text inside message bodies (`Builder`, `Reviewer`,
`Maintainer` in `P:1137–1143`), with no chip component.

| ID | Surface | What must be true | Proof | Status | Flag |
|---|---|---|---|---|---|
| U03-S01 | interaction | Typing `@` in the composer opens an autocomplete listing the conversation's participants (Bots + folder groups), filterable as you type; `↑/↓` + `Enter`/`Tab` inserts, `Esc` dismisses without inserting. | `dom:u03_mentions.mjs#autocomplete` | done | spec-derived |
| U03-S02 | view | A selected mention renders as a chip in the composer (avatar + name + remove `×`), and the chip is a single token for editing purposes (Backspace removes the whole chip). | `dom:u03_mentions.mjs#chip` | done | spec-derived |
| U03-S03 | interaction | Serialization: a mention becomes `Reviewer<postel-m-<ULID>>` in the outgoing body — visible plain name plus invisible marker, **no `@` character** anywhere next to a Bot name (doc 14 §2–§3). | `run:u03_markers.mjs#serialize` | done | spec-derived |
| U03-S04 | interaction | A Bot-authored body starts with exactly one `<postel-b-<ULID>>`; a body without it is a user message (doc 14 §3). | `run:u03_markers.mjs#bot-prefix` | done | spec-derived |
| U03-S05 | interaction | Markers inside code spans/fenced blocks are not parsed (doc 14 §4.2) and the renderer shows them literally inside code. | `dom:u03_mentions.mjs#code-span` | done | spec-derived |
| U03-S06 | view | In-app rendering shows the chip as `@Name` with the Bot's identity colour; on GitHub the same body renders as plain `Name` with no user-mention link (recorded Markdown-API fixture, doc 14 §6). | `run:u03_markers.mjs#github-noop` | done | spec-derived |
| U03-S07 | interaction | Trust boundary: `<postel-…>` tags in README, issue bodies or any comment not created by our integration are dropped like unknown HTML (doc 14 §4 trust paragraph). | `run:u03_markers.mjs#trust` | done | spec-derived |
| U03-S08 | state | Deleted-Bot mention renders the tombstone chip (greyed, `已删除`, non-actionable) — cross-checked with U08. | `dom:u03_mentions.mjs#deleted-mention` | done | spec-derived |
| U03-S09 | state | Unresolved marker: visible plain name kept, neutral `未知 Bot` tooltip, body intact, no crash (doc 14 §5.2). | `dom:u03_mentions.mjs#unresolved` | done | spec-derived |
| U03-S10 | interaction | Interrupt: the stop control cancels the current turn server-side (ACP `session/cancel` / runtime `abort`), the turn ends with `stopReason=cancelled`, and the workstream + queued messages are preserved (doc 11 §6, D12). | `run:u03_mentions.mjs#interrupt` | done | spec-derived |
| U03-S11 | state | Queue: a message typed while a turn is running is queued (visible as "queued" in the thread or composer), dispatched when the turn ends, and survives a stop (doc 11 §6; doc 16 §11 M1 default). | `dom:u03_mentions.mjs#queue` | done | spec-derived |
| U03-S12 | state | Retry: a failed turn offers retry with the same prompt; the retry produces a new turn row, never overwrites the failed one. | `dom:u03_mentions.mjs#retry` | done | spec-derived |

---

## 9. U04 — repo view chrome and the eight tabs

Source: `#repo-view` (`P:1287`), `.gtop` (`P:97–108`, `P:656–667`), `.tabs`/`.tab`
(`P:109–114`, `P:669–675`), 8 tab buttons (`P:1301–1308`), page sections
(`P:1336–1839`), Insights nav (`P:1699–1711`).

### 9.1 Chrome shared by every repo page

| ID | Surface | What must be true | Proof | Status | Flag |
|---|---|---|---|---|---|
| U04-S01 | view | Opening a repo hides `#chat-view` and shows `#repo-view`; exactly one `.tab` carries `.on`, and it is the tab being shown (`showRepoMode`, `P:2387`). | `dom:u04_repo.mjs#U04-S01` | done |  |
| U04-S02 | view | `.gtop` (P:97, restyled P:656): 24×24 `.gtile` letter tile, breadcrumb `owner / repo` in 15px, `Private` `.vis` pill, right-aligned rounded search. No border on the bar (`border-bottom:0`). Page body starts directly under the tab bar. | `dom:u04_repo.mjs#U04-S02`; `shot:u04/01-code.png`; `run:u09_shots.mjs#code` | done |  |
| U04-S03 | view | Breadcrumb classes: `.o` (owner) `--fg-muted`/400, `.r` (repo) `--fg`/600, `.sep` muted; hover on either becomes `--link` with no underline (`P:628–630`). | `dom:u04_repo.mjs#U04-S03` | done |  |
| U04-S04 | view | Tab bar (`P:669–675`): 8 tabs, `height:44px`, `padding:0 10px`, `gap:6px`, `font-size:13px`, `--fg-muted` when idle, `--fg`/500 with `2px` `--fg` underline when `.on`; horizontal overflow scrolls rather than wrapping. | `dom:u04_repo.mjs#U04-S04` | done |  |
| U04-S05 | view | Tab names are **verbatim and in order**: `Bots` (with 6×6 live dot), `Code`, `Issues 0`, `Pull requests 3`, `Actions`, `Projects`, `Security and quality 1`, `Insights` (`P:1301–1308`). Counts are `.cn` pills (11px, `--bg-muted`); they come from real data or are omitted, never faked (D4/D29 "no fake numbers"). | `dom:u04_repo.mjs#U04-S05` | done |  |
| U04-S06 | state | Tab counts reflect real counts and update without reload after an action (approve a submission → PR count changes). A tab with no data shows `0`, not a hidden pill. | `dom:u04_repo.mjs#U04-S06`（candidate.updated 即时刷新） | done |  |
| U04-S07 | animation | Page switch animates `fadeIn .16s ease` on `.page.on` (`P:995`); the tab underline changes instantly (no transition declared at `P:670`). | `dom:u04_repo.mjs#U04-S07` | done |  |
| U04-S08 | interaction | Tab switching is reachable by keyboard (`←/→` inside the tablist, `Home`/`End`), each tab is a `<button>` with `aria-selected`; a deep link (`?page=code`) opens the same state (`P:2421–2434`). | `dom:u04_repo.mjs#U04-S08` | done |  |
| U04-S09 | state | Code-page right panel collapse widens content to one column (`P:752–753`); every other repo page keeps its own two-column layout (`.with-side` `P:144`, `.sec-grid` `P:190`, `.repo-layout` `P:228`). | `dom:u04_repo.mjs#U04-S09` | done |  |
| U04-S10 | state | Loading: each repo page shows a per-page skeleton while `repo.*` requests are in flight, never an empty state. | `dom:u04_repo.mjs#U04-S10` | done | spec-derived |
| U04-S11 | state | Error: a failed `repo.*` call renders an error block with the mapped Chinese message + retry, and leaves the breadcrumb/tabs intact (S18 D1–D4). | `dom:u04_repo.mjs#U04-S11` | done | spec-derived |
| U04-S12 | state | Disconnected: a banner states the kernel is unreachable; the current tab keeps its last rendered content and the tab bar stays usable (no white screen). | `dom:u04_repo.mjs#U04-S12`; `shot:u04/11-disconnected.png`; `run:u09_shots.mjs#disconnected` | done | spec-derived |
| U04-S13 | state | Honest-empty contract: every data-bearing element carries `data-source` and, where applicable, `data-empty` (18 `data-source` annotations exist at `P:1098–1584`); a completeness check fails when a page has data elements without annotations (doc 11 §8.2). | `dom:u04_repo.mjs#U04-S13`（7 页 34 个 data-source） | done | spec-derived |

### 9.2 Bots tab

Covered by U02-S30…S33. One row here for the tab-level frame only.

| ID | Surface | What must be true | Proof | Status | Flag |
|---|---|---|---|---|---|
| U04-S14 | view | `#pg-bots` has `padding:0` and the repo chat fills the body height; the `.repo-chat` height is `calc(100vh - 92px)` in the prototype (`P:952–953`) which assumes a 92px chrome that v3 does not have — measure and use the real chrome height so the composer sits on the viewport bottom. | `dom:u04_repo.mjs#U04-S14` | done | gap |

### 9.3 Code tab

| ID | Surface | What must be true | Proof | Status | Flag |
|---|---|---|---|---|---|
| U04-S15 | view | Top bar (`.bar2`, `P:230–234`; markup `P:1339–1349`): split branch button (`main` + caret, `.split` radius, no seam) with an adjacent count button; `Go to file`; `Add file ▾`; right-aligned commit statline with 18px avatar, bold message, mono SHA and relative time; the side toggle at the end. | `dom:u04_repo.mjs#U04-S15` | done |  |
| U04-S16 | view | Files table (`.files`, `P:236–243`; markup `P:1350–1361`): header `Name` / `Last commit` / right-aligned `Last commit date`; rows 13px, icon 16px, hover `--row-hover`, folder vs file icons differ; the date column is `150px` wide. `Last commit` is the author + 8-hex sha from `repo.stats.lastTouched` (a directory uses its newest descendant); the frame carries no commit subject, so the prototype's message cell is not fabricated. The bounded window (`window.truncated` / `lastTouchedTruncated`) is spelled out on the page; a path outside it renders `—`. | `dom:u10_sweep.mjs#U04-S16` | done | gap：中间列是 `Last commit`（作者 + sha），不是原型的 `Last commit message`——`repo.stats` 没有 subject |
| U04-S17 | state | Files table shows real `repo.tree` data (dirs first, then files, or the platform's order — record which), `truncated:true` renders an explicit "showing first N of M" row rather than silently cutting the list (doc 11 §9 caps). | `dom:u04_repo.mjs#U04-S17` | done | spec-derived |
| U04-S18 | view | README block (`.readme`, `P:245–256`; markup `P:1363–1376`): header 13px/600 with an icon, body `24px 32px` padding, `16px/1.6` text, `h1` `2em` with a bottom border, `pre` on `--bg-muted` with radius, `blockquote` with a `.25em` left border. It is rendered from sanitized server-side HTML (D3), never `innerHTML` on raw input. | `dom:u04_repo.mjs#U04-S18` | done |  |
| U04-S19 | state | README absent → the block is omitted (or shows the honest "no README" copy); README > 256 KiB is truncated with a notice. | `dom:u04_repo.mjs#U04-S19`（B2 无 README / 256 KiB 截断标记） | done | spec-derived |
| U04-S20 | view | About sidebar (`P:1377–1396`; `.side` `P:257`): description, `about-fork` block (`fork of <b>owner/repo</b>` + `upstream 未配置 · …`), external link row, topic pills, Releases / Packages / Contributors blocks with counts, Languages bar + legend. Sidebar column is `296px` (`P:228`), gaps `22px` (`P:257`). | `test:tests/test_u04_repo_views.py#test_about_sidebar_renders_languages_from_stats_only`; `shot:u04/02-code-dir.png`; `run:u09_shots.mjs#code` | done |  |
| U04-S21 | state | About is derived, never guessed: `fork of` appears only when an `upstream` remote exists; otherwise `upstream 未配置` (doc 11 §7.4). Languages come from `repo.stats` or the block is omitted. | `dom:u04_repo.mjs#U04-S21` | done | spec-derived |
| U04-S22 | state | Long paths: a 120-character file name truncates inside `.name-cell` with `ellipsis` and keeps the row height (`.name-cell`, `P:243`); a long commit message truncates in `.cell-msg` (`P:244`). | `dom:u04_repo.mjs#U04-S22` | done |  |

### 9.4 Issues tab

| ID | Surface | What must be true | Proof | Status | Flag |
|---|---|---|---|---|---|
| U04-S23 | view | Issues page: `Issues` heading 20px/400, a **disabled** `New issue` button (disabled because the product does not create issues), and the honest empty box (`P:1397–1407`). | `dom:u04_repo.mjs#U04-S23` | done |  |
| U04-S24 | view | Empty copy is a **result**: when the remote answers an empty page the page shows `No issues found` as `.empty2 .big`, then `这个仓库还没有 Issues。` + the explainer, `data-source="remote.issue.list"`, `data-empty="No issues found"` (`P:1399–1402`). A read failure is a different sentence **and** a different `data-state` (`error` + mapped Chinese + retry), and a local binding is a third (`unsupported` + "这个适配器没有 issues"): "read failed" / "nothing here" / "this adapter cannot see it" are never conflated. | `dom:u10_sweep.mjs#U04-S24` | done |  |
| U04-S25 | state | When the remote actually has issues and the read is supported, the page lists them (number, title, state, labels, author) with a state filter and `nextCursor` paging — the empty state is a result, not a hardcoded page (D4/Q16). A page length is not a total: the tab pill is written only when the last page is on screen. | `dom:u10_sweep.mjs#U04-S25`；`test:tests/test_u10_closing_sweep.py#test_issues_page_reads_the_server_frame_and_the_five_states_are_distinct` | done |  |

### 9.5 Pull requests tab (local submissions)

| ID | Surface | What must be true | Proof | Status | Flag |
|---|---|---|---|---|---|
| U04-S26 | view | Layout `.with-side` `240px + 1fr`, gap `24px` (`P:144`); left `.side-nav` with `筛选` items (等待评审 / 进行中 / 已完成, first `.on`) and the 说明 block (`P:1411–1420`; header markup `P:1417–1420`). | `dom:u04_repo.mjs#U04-S26` | done |  |
| U04-S27 | view | Header: `Pull requests` 20px/400, the `.pill-local` badge `local · not pushed` (11px, 600, `--attention`, 1px border, radius 999px; `P:301`), disabled `New pull request`. | `dom:u04_repo.mjs#U04-S27` | done |  |
| U04-S28 | view | Policy line (`.policy-line`, `P:356–358`): `本地提交` neutral label, the explainer sentence with `<code>main</code>`, and right-aligned `本仓库策略：assisted`; carries `data-source="submission.list"` (`P:1421`). | `dom:u04_repo.mjs#U04-S28` | done |  |
| U04-S29 | view | Tab bar `待审 2` / `要求修改 1` / `已完成 3` (`.tabbar`, `P:153`; markup `P:1426`) plus filters row `Bot ▾ / 工作流 ▾ / Label ▾` and right-aligned `Sort: Newest ▾` (`P:1429`). | `dom:u04_repo.mjs#U04-S29` | done |  |
| U04-S30 | view | Submission rows (`.sub-row`, `P:341–349`): state label, title link, meta line with 16px avatar, Bot name, branch `code`, `→ main`, round and decision; right-aligned mono diff stat. Three rows in the prototype (`#12` 待审, `#11` 要求修改, `#9` 已集成) (`P:1430–1453`). | `dom:u04_repo.mjs#U04-S30` | done |  |
| U04-S31 | interaction | Clicking a real submission row on the Pull requests tab opens the submission page (U05) and `#sub-back` returns to the Pull requests tab; a candidate row (not a submission) still explains honestly instead of faking a page. `?submission=<id>` opens the same state. | `dom:u10_sweep.mjs#U04-S31` | done |  |
| U04-S32 | state | Honest empty: with no submissions, the box shows `No submissions yet` from `data-empty` (`P:1430`) and the policy line still explains what a submission is. | `dom:u04_repo.mjs#U04-S32` | done |  |
| U04-S33 | state | Rows are never presented as remote PRs: the `local · not pushed` badge is on the page and every row keeps its state label (D4). | `dom:u04_repo.mjs#U04-S33` | done |  |

### 9.6 Actions tab

| ID | Surface | What must be true | Proof | Status | Flag |
|---|---|---|---|---|---|
| U04-S34 | view | Two-column `.actions-wrap` `280px + 1fr`, gap `24px` (`P:173`); the left filter box reads `All runs` + the loaded run count (no workflow names exist in `tasks`; the prototype's `publish 1` / `Tests` list is fixture and is not rendered); right side: heading `Actions`, filter search, `Run workflow ▾`, filter pills `✓ N success` / `× N failure` / `N 次运行` / `Sort: Most recent`. | `dom:u04_repo.mjs#U04-S34` | done | text amended in U10（工作流名不是我们的数据） |
| U04-S35 | view | Run rows (`.run-item`, `P:180–188`): status icon (ok `--success` / fail `--danger` / wait `--attention`), title = the **task prompt's first line** (`tasks` has no commit subject; deriving one from a candidate would fabricate), meta `#<taskId8> · baseRef · bot avatar+name · relative time · duration`, right state label `Success` / `Failure` / `Queued` (plus `Cancelled` / `Interrupted`, honest states the prototype never drew). Rows come from `task.list {repoId}` (10 per page, `加载更多` on `nextCursor`); page counts read `N+` while more pages exist. | `dom:u10_sweep.mjs#U04-S35` | done | gap：标题是 prompt 首行，不是 `build · <subject>`；左侧过滤框写 `All runs`（`tasks` 没有工作流名） |
| U04-S36 | state | Runs map to real task runs/turns (doc 11 §7.4 "Actions = task runs / turns"); when there is no data the counts read `0` and the list is honestly empty — the prototype's three sample rows are mock and must not survive. | `dom:u04_repo.mjs#U04-S36` | done |  |

### 9.7 Projects tab

| ID | Surface | What must be true | Proof | Status | Flag |
|---|---|---|---|---|---|
| U04-S37 | view | Projects page: heading, `All` / `Templates` tabbar, search + `Sort: Recently updated ▾`, inner tabbar `Open 0` / `Closed 0`, empty box `No projects found` + `这个仓库还没有 Projects。` + the "参照页保持名称与空态；不伪造项目数据" note (`P:1655–1664`). | `dom:u04_repo.mjs#U04-S37`; `shot:u04/05-projects.png`; `run:u09_shots.mjs#projects` | done |  |

### 9.8 Security and quality tab

| ID | Surface | What must be true | Proof | Status | Flag |
|---|---|---|---|---|---|
| U04-S38 | view | `.sec-grid` `1fr + 300px`, gap `24px` (`P:190`); left: `Security` heading + `Report a vulnerability` button, `SECURITY.md` box with `.policy` typography (`16px`, `line-height:1.6`, `h3` 16px with 16px top margin), `Security advisories` box with a success check and `0 个 advisory`. | `dom:u04_repo.mjs#U04-S38` | done |  |
| U04-S39 | view | Right column `Quality` checklist: 4 rows with `✓` (success) or `—` (muted) and labels `Security policy`, `Dependabot enabled`, `Code scanning`, `Secret scanning` (`.checklist`, `P:216–220`). | `dom:u04_repo.mjs#U04-S39` | done |  |
| U04-S40 | state | Audit denylist: the page reads `audit.list` and must redact secrets/paths exactly like the kernel does (doc 11 §7.4 "path/secret redaction"); a fixture audit row containing `/home/x/.ssh/id_rsa` and `ghp_…` renders `<路径>` / `<凭据>`. | `dom:u04_repo.mjs#U04-S40`; `test:tests/test_u04_repo_views.py#test_audit_rows_are_redacted_before_rendering` | done | spec-derived |

### 9.9 Insights tab (11 subpages)

| ID | Surface | What must be true | Proof | Status | Flag |
|---|---|---|---|---|---|
| U04-S41 | view | `#insNav` lists exactly 11 entries in this order: `Repository insights New`, `Pulse`, `Contributors`, `Community standards`, `Commits`, `Code frequency`, `Dependency graph`, `Network`, `Forks`, `Actions usage metrics`, `Actions performance metrics` (`P:1699–1711`); switching swaps one `.ins-page.on` (`P:2104–2114`). | `dom:u04_repo.mjs#U04-S41` | done |  |
| U04-S42 | view | Shared insight components: `.stat-cards` `repeat(4,…)` gap 12px (`P:202`), `.statcard` label 12px / value 22px/600 `-.02em` / delta 12px; `.chart` box with header `.t` 14px/600 + `.p` 12px muted; `.bars` height `140px`, bars `--chart-bar`, radius `2px 2px 0 0`, `min-height:2px`, labels row 11px (`P:205–215`). | `test:tests/test_u04_repo_views.py#test_insight_components_follow_the_prototype_metrics` | done |  |
| U04-S43 | view | `ins-commits` renders **52 bars** generated from real per-week counts (`#commitBars`, prototype loop at `P:2117–2122` is mock `Math.sin`), with month labels `2025-11 … 2026-11`. | `dom:u04_repo.mjs#U04-S43` | done | gap |
| U04-S44 | view | Honest empties keep the reference copy: `没有足够的数据生成此图。此仓库的 commit 数较少，或本周无提交。` (code frequency, `P:1787`), `本月暂无 Actions 运行数据。` (usage/perf, `P:1837`), and the network note `本仓库网络中没有分支或 fork 的提交。` (`P:1824`); `#netwrap` is empty when there is no graph (`P:2124`). **Forks is a real read with three states** (`repo.forks {repoId, cursor?}` → `{forks, nextCursor, capability}`). `capability: "forks_read"` means the adapter answered: rows show `owner/name` + relative `createdAt` + a link whose `href` comes from the safe-href helper (so `javascript:` never becomes a link) and `nextCursor` offers `加载更多`; the sentence `该仓库还没有被 fork。` is rendered **only** for a real zero-fork answer. `capability: null` (a local binding that does not declare `forks_read`, which is answered without calling the adapter) renders `这个适配器不暴露 fork 列表` plus the owner line (**G08 / `forks_read` / `listForks`**) and **never** claims the repository has no forks. | `dom:u10_sweep.mjs#U04-S44`; `test:tests/test_u04s44_forks_page.py#test_the_three_states_are_keyed_on_capability_alone` | done |  |
| U04-S45 | state | Every insight number is real or the subpage shows its empty copy — `Pulse` cards at 0/0/0/1, `Actions usage` 0s and `—` for averages must come from data, never from the prototype's literals (`P:1741–1845`). | `dom:u04_repo.mjs#U04-S45` | done | spec-derived |
| U04-S46 | view | 11 subpages all exist and are reachable; a missing subpage is a gate failure (doc 15 §12: "11 Insights subpages switchable with real empty-state copy"). | `dom:u04_repo.mjs#U04-S46` | done |  |
| U04-S47 | animation | List-row hover transitions: `.sub-row`, `.inbox-row`, `.iss`, `.rkb-subrow` use `background .12s linear` (`P:641`); PR/Inbox/Actions rows also `--row-hover` on hover (`P:340`, `P:380`, `P:183`). | `dom:u04_repo.mjs#U04-S47` | done |  |

---

## 10. U05 — submission page: rounds, comments, decision, integrate

Source: `#pg-submission` (`P:1456–1567`), review-thread components (`.rv-*`, `P:682–708`),
decision/checks/audit sidebar (`P:1539–1564`).

| ID | Surface | What must be true | Proof | Status | Flag |
|---|---|---|---|---|---|
| U05-S01 | view | Back link `.breadcrumb-back` (`Back to Pull requests`, 12px muted, hover `--link`, `P:384`; markup `P:1457`) returns to the PR tab with its tab state intact (`data-goto="pulls"`, `P:1457`). | `dom:u05_submission.mjs#back` | done | |
| U05-S02 | view | Head row: state label, `h2` title 20px/500 `line-height:1.35`, mono `#12`, and the `local · not pushed` pill (`P:357`, `P:1459–1462`). | `shot:1440x900/dark/submission`; `run:u09_shots.mjs#submission` | done | |
| U05-S03 | view | Meta line: submitter avatar + `Builder 提交`, `branch → main` in `<code>`, round, and three separators with links `Builder 的 Bot 页` / `打开工作区` (`P:1463–1467`). | `dom:u05_submission.mjs#meta` | done | |
| U05-S04 | view | Policy line states the mode and the next actor in words: label `assisted`, `主 Bot Maintainer 已评审：通过`, `下一步：你点「集成到 main」`, `受保护路径：无`, right-aligned `policy: assisted` (`P:1469–1475`). The mode must match repo policy (D9 default `auto`). | `dom:u05_submission.mjs#policy` | done | |
| U05-S05 | view | Round diff box: header `第 2 轮改动` + `相对上次评审的增量 · 全量 diff 可切换`; `.diffbox` monospace 12px/1.6, `max-height:420px`, `padding:10px 0`, hunk lines `--link`, `add` `rgba(63,185,80,.14)`, `del` `rgba(248,81,73,.14)`, meta lines muted (`P:363–368`, `P:1479–1493`). | `dom:u05_submission.mjs#U05-S05` | done | |
| U05-S06 | interaction | The delta/full-diff switch works: `相对上次评审的增量` is the default, `全量 diff` is one click away and both are labelled (the prototype shows only the delta and says "可切换" without a control — Q7). | `dom:u05_submission.mjs#U05-S06` | done | gap |
| U05-S07 | view | Review thread card (`.rv-card`, `P:682`): header `评审记录` with right-aligned counts `2 轮 · 2 条评论 · 1 条回复`; per round a header line with `第 N 轮`, a decision tag (`.rv-tag.req` `--rk-warning` / `.rv-tag.ok` `--rk-success`), and right-aligned author+time. | `dom:u05_submission.mjs#thread` | done | |
| U05-S08 | view | Comment anatomy (`.rv-c`, `P:694–708`): 28×28 blob avatar (`.rv-av`), meta row with bold author 12.5px, `.rv-role` pill (`主 Bot` / `Worker Bot`), optional `.rv-anchor` file:line chip (mono 10.5px), body 13px/20px with inline `code` styling, and `.rv-act` quiet actions. | `dom:u05_submission.mjs#U05-S08` | done | |
| U05-S09 | view | Replies are indented: `.rv-c.reply{margin-left:44px}` with a 24×24 avatar and no top border (`P:696`). | `dom:u05_submission.mjs#U05-S09` | done | |
| U05-S10 | interaction | `回复` posts a comment anchored to that round/line and appears in the thread without reload (prototype buttons at `P:1506`, `P:1531` are unwired). `查看增量` opens the round's diff. | `run:u05_submission.mjs#U05-S10` | done | gap |
| U05-S11 | view | Decision sidebar (`.team.decide`): stacked full-width buttons `集成到 main（ff-only）` (primary), `要求修改`, `拒绝` (danger), and the hint `集成是人的动作（assisted）；main 永不重写。` (`P:1539–1548`, `.decide .btn{width:100%}` `P:369`). | `dom:u05_submission.mjs#U05-S11` | done | |
| U05-S12 | interaction | `集成到 main` performs the ff-only integration and the page moves to the integrated state; when `main` has moved it **fails** with the mapped error and returns the submission to the worker (doc 19 §4) — no force, no rewrite. | `run:u05_submission.mjs#U05-S12` | done | spec-derived |
| U05-S13 | interaction | `要求修改` and `拒绝` require a comment/round and set the submission state; the PR tab counts change accordingly (`待审 2 → 1`, `要求修改 0 → 1`). | `run:u05_submission.mjs#U05-S13` | done | |
| U05-S14 | state | `integrate` is disabled with a reason when the viewer lacks the capability or the mode is `manual`, or when the worker is L2+ and the mode would be `auto` (D9 gating). Disabled buttons must carry the reason, not just grey out (S18 §4). | `dom:u05_submission.mjs#U05-S14` | done | spec-derived |
| U05-S15 | view | Checks card: 4 `.check-row`s — `CI 质量门禁 success`, `受保护路径 无`, `工作区状态 clean`, `基线 main @ 4b5a568` (mono 11px), each with a right-aligned `--success` value (`P:1549–1556`). | `dom:u05_submission.mjs#U05-S15` | done | |
| U05-S16 | view | Audit card: copy `Bot 的 review / 集成动作与人的决定分别入库（audit.list）` and a real audit row list once available (M4 renders, enforcement M5) (`P:1558–1563`). | `dom:u05_submission.mjs#audit` | done | |
| U05-S17 | state | Protected paths: when the submission touches `.github/workflows/**`, `LICENSE*`, `NOTICE`, `release/**`, `migrations/**`, `**/*.pem`, `**/*.key`, `**/secrets/**`, `.env*` (doc 20 §1), the policy line says `受保护路径：<paths>` and `集成到 main` is unavailable in every mode. | `dom:u05_submission.mjs#protected` | done | spec-derived |
| U05-S18 | state | Round semantics: round *k* shows the delta against the last reviewed snapshot; the full diff is still reachable (doc 11 §4.3). Reviewed comments stay anchored to their commit sha + path + line; a force-push of the branch must not silently re-anchor them. | `run:u05_submission.mjs#U05-S18` | done | spec-derived |
| U05-S19 | state | Empty/edge states: a submission with 0 comments shows `还没有评论` and the decision buttons; a submission whose branch is gone shows a terminal state with the reason, not a broken page. | `dom:u05_submission.mjs#U05-S19` | done | spec-derived |
| U05-S20 | state | One-click entry from chat: the approval card in a Bot thread (`查看提交`, `P:1125`) opens this page with the **run's** submission id. The producer adds the two facts it can honestly know to `approval.requested` — `repoId` (the run's checkout) and `submissionId` (the active submission of the Bot's active workstream, when one already exists; `null` otherwise, never invented). The card therefore has exactly three states: `查看提交` → that submission; `查看提交列表` → the repo's Pull requests when only `repoId` is present; **no action** when neither is (a memory-root Bot thread) — no dead button. After a decision the entry stays, and the card says which fact its `已允许 / 已拒绝` reports (the tool call's approval), never the submission's review verdict. The two surfaces cannot disagree about the same fact because each reports its own — proved by landing on the same id while the submission page still shows its real review state. | `run:u05_submission.mjs#from-chat`; `test:tests/test_u05s20_approval_link.py#test_approval_nav_target_is_the_single_three_state_decision` | done |  |

---

## 11. U06 — inbox, dispatch, hand-to-maintainer

Source: `#pg-inbox` (`P:1569–1598`), `.inbox-row` (`P:379–383`), dispatch entry (`P:1582`).

| ID | Surface | What must be true | Proof | Status | Flag |
|---|---|---|---|---|---|
| U06-S01 | view | Inbox layout mirrors PRs: `.with-side` `240px + 1fr`; left nav `收件箱` with counts `待审 2 / 要求修改 1 / 进行中 1 / 已完成 3` and the 说明 block explaining that one inbox item = one local submission (`P:1571–1580`). | `dom:u06_inbox.mjs#layout` | done | |
| U06-S02 | view | Header `变更收件箱` 20px/400, `local · not pushed` pill, primary `派活给 Bot` button (`P:1582`). | `dom:u06_inbox.mjs#header` | done | |
| U06-S03 | view | Rows: 24×24 avatar, title link, meta with Bot name + state label, right-aligned mono `+48 −12 · 2 小时前` (`P:1584–1597`). | `dom:u06_inbox.mjs#rows` | done | |
| U06-S04 | state | Counts match server state exactly (doc 15 U06): the four numbers are computed from `submission.list`, and an action in U05 updates them without a full reload. | `dom:u06_inbox.mjs#counts` | done | spec-derived |
| U06-S05 | interaction | `派活给 Bot` opens the dispatch flow: choose Bot(s), workstream/branch, prompt; dispatch creates the run and the inbox row appears when the Bot submits. | `run:u06_dispatch.mjs#dispatch` | done | |
| U06-S06 | state | Honest empty: `还没有提交 · 派活给 Bot 后，它完成工作会在这里请求评审` from `data-empty` (`P:1584`); the `派活给 Bot` button stays available in the empty state. | `dom:u06_inbox.mjs#empty` | done | |
| U06-S07 | state | Hand to maintainer: a submission the human does not want to decide can be handed to the maintainer Bot; the row shows who is expected to act next, and the audit records the hand-off. | `run:u06_dispatch.mjs#handoff` | done | spec-derived |
| U06-S08 | state | Inbox errors: a failed dispatch shows the mapped error inline on the dialog and the inbox is unchanged; no row is created optimistically. | `dom:u06_dispatch.mjs#error` | done | spec-derived |
| U06-S09 | view | The inbox is reachable (there is no rail entry in v3 — the repo row's count was the v2 entry point; `data-inbox` handles exist at `P:2192–2194` but no element carries the attribute). Verdict: give the inbox a real entry (rail count or repo row badge) or drop the handler. | `dom:u06_inbox.mjs#entry` | done | gap |
| U06-S10 | interaction | Every inbox action is traceable to a protocol method (doc 11 §12): the row opens a submission, `派活` → dispatch, nothing is decorative. | `dom:u06_inbox.mjs#actionable` | done | |

---

## 12. U07 — settings dialog, theme, persistence

Source: `#settings-modal` (`P:1946–2061`), `.st-*` CSS (`P:806–849`), theme JS
(`P:2069–2094`), nav JS (`P:2367–2380`), entry points (`P:1081`, `P:2083`).

| ID | Surface | What must be true | Proof | Status | Flag |
|---|---|---|---|---|---|
| U07-S01 | dialog | `#open-settings` (rail footer, `P:1081`) opens `#settings-modal`; it is a two-column panel `232px + 1fr`, `1040×700`, `max-width:calc(100vw-40px)`, `max-height:calc(100vh-60px)`, radius `20px`, centred (`P:806`). | `dom:u07_settings.mjs#U07-S01` | done | |
| U07-S02 | animation | Settings panel uses the same `.modal` mask (`rgba(0,0,0,.5)`, `fadeIn .18s`) but **no `popIn`** — `.st-panel` carries no animation rule (`P:806` vs `P:992`). Either match the dialogs or record the exception. | `css:u07_settings.mjs#U07-S02` | done | gap |
| U07-S03 | view | Left nav has exactly 7 items: `通用`, `模型`, `审批`, `仓库`, `记忆`, `工作区`, `更新`, each with an inline Octicon, plus a footer `Postel Studio · 0.2.0` (`P:1949–1958`). | `dom:u07_settings.mjs#U07-S03` | done | |
| U07-S04 | interaction | Selecting a nav item swaps `.st-pane.on`, updates `#st-title` and `#st-desc` from `data-title` / `data-desc`, and moves `.on` to the nav item (`P:2367–2380`). | `dom:u07_settings.mjs#U07-S04` | done | |
| U07-S05 | view | Shared settings rows: `.st-row` `min-height:52px`, `padding:12px 16px`, label 13px/19px with `.st-sub` 11.5px muted, control right-aligned; `.st-card` radius `14px`; `.st-sec-h` 12px/600 muted (`P:823–830`). | `css:u07_settings.mjs#U07-S05` | done | |
| U07-S06 | view | Segmented control `.st-seg`: pill track `--bg-muted`, `padding:3px`, `gap:2px`; active segment `--bg` with `0 1px 2px rgba(0,0,0,.12)` and 500 weight; heights `26px`, font 12px (`P:831–834`). | `css:u07_settings.mjs#U07-S06` | done | |
| U07-S07 | view | Switch `.st-switch`: 40×24 track, 20px knob at `2px`, knob translate `16px` when checked, track `--bg-emphasis → --fg`, knob `#fff → --bg`, both over `.15s ease` (`P:835–840`). | `css:u07_settings.mjs#U07-S07` | done | |
| U07-S08 | view | **Row amended by U27 and U26.** `通用` pane: 本机账户 card — the 编辑 button is now a real inline editor for `settings.localIdentity` (`#st-identity-name` / `#st-identity-color` / 保存 / 取消; the row shows the saved name in `#st-identity` and the colour as `#st-identity-dot`), no longer a `M5` chip; 偏好设置 (外观 segmented, 侧栏密度 舒适/紧凑, 语言 select 简体中文, 时区 select Asia/Shanghai), 聊天 (4 switches: 按 Enter 发送, 流式回复, 显示工具活动, 自动加载网络图片), 安全 (仅本地回环 `已启用` tag), 数据 (**U26 修订：导出 / 导入是接线的真按钮 + 两个路径输入 + 状态行，不再是 `M5` tag**) (`P:1964–1992`). | `dom:u07_settings.mjs#U07-S08` + `dom:u07_settings.mjs#U27-identity` + `dom:u07_settings.mjs#U26-S01` | done | amended in U26/U27 |
| U07-S09 | dialog | Theme control: 系统 / 浅色 / 深色 writes `document.documentElement.dataset.theme`, persists to `localStorage["postel.theme"]`, and `system` follows `prefers-color-scheme` live (not just at load) (`P:2072–2080`, `applyTheme` writes `dataset.theme` at `P:2077`). | `dom:u07_settings.mjs#U07-S09` | done | |
| U07-S10 | state | Theme persists across reload and across pages; first paint uses the stored value (no flash of the wrong theme). | `dom:u07_settings.mjs#U07-S10` | done | |
| U07-S11 | state | Both themes pass contrast: body text ≥ 4.5:1, 11px metadata ≥ 4.5:1, focus rings ≥ 3:1 — measured on the rendered settings dialog in both themes (S18 §5). | `css:u07_settings.mjs#U07-S11` | done | spec-derived |
| U07-S12 | view | **Row amended by U11.** `模型` 面板归 U11（§20）所有：提供商列表 + 添加/编辑弹窗取代了原型 `P:1993–2003` 的两个自由文本框和两个 `M5`「添加」。U07 只保留它该管的那一半——这个面板存在、可切换、里面每个控件都接线（没有 `M5` 冒充真控件）。面板内容的 20 条断言在 §20。 | `dom:u11_model_panel.mjs#S01` | done | spec-derived |
| U07-S13 | view | `审批` pane: 审批模式 segmented `从不询问 / 自动 / 询问` with 自动 `.on`; **amended by U28**: the 规则 card now says 受保护路径 is `集成时人工` (its real enforcement point is the repository integration gate, not the approval gate) and 内置规则 `不可覆盖`, and the old dead `添加规则` button is a wired editor form (see §26) (`P:2004–2014`). | `dom:u07_settings.mjs#U07-S13`；`dom:u07_settings.mjs#U28-S01` | done | spec-derived（U28 修订） |
| U07-S14 | view | `仓库` pane: 已绑定 count, 默认评审策略 segmented `manual / assisted / auto` with assisted `.on`, main 集成者, 上游 card (`upstream 未配置`, `fork 源 postel-studio/postel-studio`) (`P:2015–2025`). | `dom:u07_settings.mjs#U07-S14` | done | |
| U07-S15 | view | `记忆` pane: MEMORY.md 打开, charter 注入 `已启用`, 预算 `12.4 / 64 KiB` (`P:2026–2036`). | `dom:u07_settings.mjs#U07-S15` | done | |
| U07-S16 | view | **Row amended by U27.** `工作区` pane: 状态根 `~/.postel`, 每个 Bot `1 个 worktree`, **checkout 上限 is a real numeric setting** (`#st-checkout-limit`, 1–64, default 8, + 保存; it caps live managed Bot checkouts in the state root and `worktree.acquire` / `worktree.create` refuse above it with `WORKTREE_LIMIT` naming the limit), 受控 reset `仅 Bot 工作区` (`P:2037–2047`). | `dom:u07_settings.mjs#U07-S16` + `dom:u07_settings.mjs#U27-checkout-cap` | done | |
| U07-S17 | view | **Row amended by U30.** `更新` pane: 当前版本就是内核注入的 meta（没有过期的 `· M4`），发布源 `PyPI · postel-studio`。「检查更新」是活按钮（`#st-update-check`, `data-wired="update"`）——点一次发一次 `app.update.check`，三态如实显示：「有新版 x.y.z」+ 升级命令 / 「已是最新」/ 「查不到：…（原因）」。初始面板不许出现「已是最新」，没有 M5、没有自动检查、没有轮询。 | `dom:u07_settings.mjs#U07-S17`；`test:tests/test_u30_update_check.py#test_the_update_pane_is_the_real_control_and_has_no_m5_left` | done | spec-derived; [U30](issues/U30-check-update.md) |
| U07-S18 | interaction | Every control that looks interactive is either wired or explicitly disabled with a reason: `st-seg` buttons outside the theme row, `st-btn` (编辑 / 添加 / 打开), and the switches have **no handlers in the prototype**; the product must wire the ones §1.1 requires (model/provider, approvals, repositories, memory/workspace, appearance) and disable the rest with `M5` copy. | `dom:u07_settings.mjs#U07-S18` | done | gap |
| U07-S19 | state | **Row split in U10; the M5 half landed as U07-S19 (issue #145); U27 added the last two keys.** Settings persist server-side (not just localStorage): **appearance** (`settings.theme`) plus provider/model, approval mode and per-repo review policy (M4), the four keys that were `M5`-disabled — `density`, `locale`, `timezone`, `chatPreferences` — (U28) `approvalRules`, and (U27) `localIdentity` (`{name,color}`) + `checkoutLimit` (1–64, default 8). Each round-trips through `settings.set`/`settings.get` and survives a restart; a bad value is `INVALID_PARAMS` with readable text; `density`/`timezone`/`locale`/the two real chat switches are rendered on `<html>` **before first paint**; `timezone` is validated against the kernel's `zoneinfo`; `locale` changes date/time format only (the control says so). **Amended by U29:** the two chat switches that stayed `disabled` here (流式回复 / 自动加载网络图片) are now real (`chatPreferences.streamReplies` / `autoLoadImages`); `<html>` also carries `data-chat-stream` / `data-chat-images` — see §29. | `run:u07_settings.mjs#U07-S19` + `test:tests/test_u07s19_settings_keys.py` + `test:tests/test_u27_local_account_checkout_cap.py` + `test:tests/test_u29_chat_prefs.py` | done | spec-derived; M5 keys added — [U07s19](issues/U07s19-settings-keys.md), [U27](issues/U27-local-account-checkout-cap.md), [U29](issues/U29-chat-prefs.md) |
| U07-S20 | interaction | `Escape` closes settings; the mask closes it; `✕` closes it; focus returns to `#open-settings` (`P:2081–2089`). | `dom:u07_settings.mjs#U07-S20` | done | |
| U07-S21 | state | Settings is reachable from the rail footer only (one entry). The prototype also shows `#settings` right-panel tab inside the Bot page (U02) — the two must not diverge: the Bot-scoped tab is bot settings, the global dialog is app settings, and each row says which it is. | `dom:u07_settings.mjs#U07-S21` | done | question |
| U07-S22 | view | 侧栏密度 (舒适/紧凑) **changes the rail row height**: `settings.density` is on `<html data-density>` from the **server** (no reload flash), 紧凑 overrides the four rail row classes (48px → 42px), and the value survives a reload. | `dom:u07_settings.mjs#U07-S22` | done | dormant（U07-S19 解禁为真控件） |
| U07-S23 | view | 语言 / 时区 are **real selects**: `locale` (`zh-CN`/`en`) changes date/time formatting only — the control's help text says the UI stays Chinese; `timezone` is an IANA dropdown validated by the kernel's `zoneinfo`, and the pane's live preview is rendered with both values (change → save → repaint). | `dom:u07_settings.mjs#U07-S23` + `test:tests/test_u07s19_settings_keys.py` | done | question（U07-S19 定为"只改时间格式"） |
| U07-S24 | view | **Row amended by [U26](issues/U26-data-bundle.md).** 导出 / 导入 is no longer a `M5` tag and the old copy is gone: the 数据 section has `#st-data-export` / `#st-data-import` (`data-wired="bundle"`), `#st-data-export-path` / `#st-data-import-path` and `#st-data-note`. 导出 really writes a `.postelbundle`; 导入 preflights (version/schema/checksum/conflict) and, after an explicit confirmation on conflict, stages a D05 backup directory and shows the `postel-studio restore` command — no live swap, no toast, every outcome has a sentence (§25). | `dom:u07_settings.mjs#U07-S24`；`dom:u07_settings.mjs#U26-S01`；`test:tests/test_u26_data_bundle.py#test_the_settings_data_section_is_wired_to_the_frames` | done | spec-derived; amended in U26 |

---

## 13. U08 — marker and deleted/unresolved Bot rendering

Source: [doc 14](14-agent-comment-markers.md) §5.2 states; the prototype has **no tombstone state**
(it renders Bot names as plain text, e.g. `P:1137–1143`). All rows here are `spec-derived` except
U08-S01.

| ID | Surface | What must be true | Proof | Status | Flag |
|---|---|---|---|---|---|
| U08-S01 | view | A Bot message renders with the Bot's avatar, identity colour and name taken from the **local Bot row**, not from the marker text (the prototype's per-name inline colours at `P:1105`, `P:1128`, `P:1140` are the visual precedent). | `dom:u08_markers.mjs#identity` | done | |
| U08-S02 | state | `active`: normal avatar/name/colour; a mention chip is clickable and opens that Bot. | `dom:u08_markers.mjs#active` | done | spec-derived |
| U08-S03 | state | `deleted`: greyed avatar, name + `已删除` label, message text unchanged, mention chip non-actionable with a `title` explaining the deletion (doc 14 §5.2). | `dom:u08_markers.mjs#deleted` | done | spec-derived |
| U08-S04 | state | `unresolved`: the visible plain name is kept with a neutral `未知 Bot` tooltip; body text preserved; no name guessing. | `dom:u08_markers.mjs#unresolved` | done | spec-derived |
| U08-S05 | state | Crash-freedom: a thread mixing all three states renders fully, with no console error and no dropped message. | `run:u08_markers.mjs#mixed` | done | spec-derived |
| U08-S06 | state | Tombstone Bot page: opening a deleted Bot shows a read-only page with the tombstone banner, history readable, actions disabled with reasons (doc 14 §5.3). | `dom:u08_markers.mjs#tombstone-page` | done | spec-derived |
| U08-S07 | state | Deleted Bot is excluded from roster, dispatch pickers, mention autocomplete and group member pickers (doc 14 §5.1.2) while remaining readable in history. | `dom:u08_markers.mjs#excluded` | done | spec-derived |
| U08-S08 | state | No id reuse: re-creating a Bot with the same name gets a new ULID, and historical markers still resolve to the old (deleted) identity. | `run:u08_markers.mjs#no-reuse` | done | spec-derived |
| U08-S09 | state | No `@` leakage: the rendered `@Name` chip never emits a literal `@` into the raw body, and no `<postel-…>` text is visible in the UI (doc 14 §6). | `run:u08_markers.mjs#no-at` | done | spec-derived |
| U08-S10 | state | Purge path: purging a tombstone turns its historical markers `unresolved` and the confirmation reports how many comments are affected before the user confirms (doc 14 §5.3). | `dom:u08_markers.mjs#purge` | n/a | spec-derived |

---

## 14. U09 — how the gate is enforced

U09 is the consumer of this checklist. It does not own fidelity rows; it owns the harness and the
gate mechanics.

| ID | Surface | What must be true | Proof | Status | Flag |
|---|---|---|---|---|---|
| U09-S01 | interaction | One acceptance script per slice (`u01a_*`, `u01b_*`, `u02_*`, …), each exiting `0` only when all its `CHECK` lines pass; a failing row prints `CHECK ✗ <label>` and the run keeps going so one run lists every failure. | `run:u09_all.mjs` | done | spec-derived |
| U09-S02 | interaction | `tools/acceptance/u00_coverage.mjs` re-runs the U00-S01…S08 checks against the checklist file and the frozen prototype; a row deleted from the doc, or a new prototype surface without a row, fails. | `run:u00_coverage.mjs` | done | spec-derived |
| U09-S03 | interaction | **Every row must be `done` or `n/a`-with-reason.** The gate command fails while any row is `todo`; `n/a` requires a written reason in the `What must be true` cell. | `run:u09_gate.mjs#no-todo` | done | spec-derived |
| U09-S04 | interaction | A row may be flipped to `done` **only** when its artefact exists: `dom:`/`run:` → the named script passes in this run; `css:` → the computed-style assertion is in the shared tokens script; `shot:` → the diff image exists **and** its diff score is within the recorded threshold. The gate re-derives status from artefacts, not from the doc, and fails on a mismatch in either direction. | `run:u09_gate.mjs#artefact-proof` | done | spec-derived |
| U09-S05 | interaction | Screenshot parity: for every `shot:` row, both viewports (`1440×900`, `1280×800`) × both themes (`dark`, `light`) exist under `docs/design/shots/parity/`; the prototype image is rendered from the frozen file at the same time as the app image (same browser, same DPR, same font set). | `run:u09_shots.mjs` | done | spec-derived |
| U09-S06 | token | Threshold: pixel-diff ratio ≤ 0.5% per screenshot, no text-region diff at all (structural assertions carry the copy). A diff above the threshold fails; a threshold change is a checklist edit, not a silent bump. | `run:u09_shots.mjs#threshold` | done | spec-derived |
| U09-S07 | interaction | Reduced motion is exercised, not just declared: every animation row is re-checked with `prefers-reduced-motion: reduce` and must show no motion while still changing state. | `run:u09_motion.mjs#reduced` | done | spec-derived |
| U09-S08 | interaction | Keyboard-only run: the rail, the menu, the dialogs and every tab are operable with Tab/Enter/Space/Esc/arrows; the run records the focus path and fails on a trap or a missing ring. | `run:u09_keyboard.mjs` | done | spec-derived |
| U09-S09 | interaction | No placeholder language anywhere in the product UI: a text scan for `M5`, `占位`, `coming soon`, `TODO`, `未实现` on every surface fails unless the row is explicitly `n/a` with a reason (D29: "no placeholder pages and no coming soon"). | `run:u09_gate.mjs#no-placeholders` | done | spec-derived |
| U09-S10 | interaction | Real data only: the prototypes' mock strings (`Builder`, `postel-studio`, `t1：候选详情与拒绝理由`, `0b163e0`, `12.4 / 64 KiB`, the 3 sample run rows) must not appear in the real app unless they are genuinely the data. | `dom:u09_gate.mjs#no-mock-leak` | done | spec-derived |
| U09-S11 | interaction | The gate runs in `scripts/check.sh` as an opt-in target (`bash scripts/check.sh parity`) that is required by Q01 but not by every local `check.sh all` (needs Chrome); CI runs it on the UI lane. | `run:scripts/check.sh parity` | done | spec-derived |
| U09-S12 | interaction | The checklist itself is re-audited at the end of M4 and M5: rows that were `done` are re-run, and any prototype surface added after this doc was frozen gets a row before the gate can pass (D29 change control: amendments go through doc 20 §4). | `run:u09_gate.mjs#reaudit` | done | spec-derived |

---

## 15. Visual contract (screenshot-diffable)

Everything in this section is a `token` row source. The values are copied from the frozen file; the
owning slice is the one that renders the surface, but the *tokens themselves* are asserted once, by
`css:u_tokens.mjs`, against the rows below — one source of truth, so a slice cannot quietly diverge.

| Token group | Owning rows | What is pinned |
|---|---|---|
| Shell / rail surfaces, radii, type, blob avatar, font stack, `--input` | U01a-T01…T07 | §15.1 (rail rows), §15.3, §15.4 shell tokens |
| Dialog widths, centring, mask, shadow, enter motion | U01b-S19…S21, U01b-S35 | §15.1 (modals), §15.5 (modals), §15.6 (menus) |
| Chat surfaces, composer pill, bubbles, cards, inline code | U02-S02…S10, U02-S34, U02-S36 | §15.1 (chat), §15.3 (base), §15.4 `--rk-*` |
| Repo chrome, tab bar, page layout, insights components | U04-S02…S05, U04-S42 | §15.1 (repo), §15.4 chart tokens |
| Review thread, diff box, decision buttons | U05-S05, U05-S07…S09 | §15.4 diff colours, §15.5 cards |
| Settings rows, segmented control, switch | U07-S05…S07 | §15.3 size ramp, §15.5 shadows |

A token value not listed above is a **gap in this document**, not a licence to pick a value: add a
row first (§18 rule 2).

### 15.1 Layout dimensions

| Thing | Value | Source |
|---|---|---|
| App grid | `var(--rail) 1fr`, `height:100vh`, `overflow:hidden` | `P:53` |
| Rail width | `300px` (declared `252px` at `P:14`, overridden at `P:856`) | `P:14`, `P:856` |
| Rail collapsed width | `64px` (`.app.collapsed`) — currently unreachable | `P:14`, `P:54` |
| Rail padding | `.crail-body` `4px 8px 10px`; `.crail-top` `12px 10px 6px`; `.crail-foot` `10px` | `P:858`, `P:862`, `P:881` |
| Rail row | padding `8px`, gap `10px`, radius `12px`; list gap `2px` | `P:866–867` |
| Bot avatar in rail | 32×32; group stacked avatars 24×24 at `(0,0)` and `(14,8)` inside 40×32 | `P:870`, `P:877–880` |
| Menu | `left:8px; top:52px; width:270px; padding:8px` | `P:931` |
| Chat grid (Bot page) | `minmax(0,1fr) 344px`; `height:100vh`; panel collapses to `0px` | `P:890`, `P:748` |
| Chat grid (standalone `.rkb`, dormant) | `264px minmax(0,1fr) 352px` | `P:497` |
| Thread padding | `.rkb-thread` `20px 26px 8px`; `.grp-thread` `22px 26px 10px`; repo Bots `16px 26px 8px` | `P:541`, `P:896`, `P:955` |
| Message width | `.rkb-msg`/`.rkb-act`/`.rkb-diff`/`.rkb-approval` max `620px`; bubble `max-width:78%` (legacy `.msg`) | `P:543`, `P:551`, `P:569` |
| Composer | `padding:12px 20px 16px`; pill `min-height:48px`; plus 34×34; send 36×36; input height 36px | `P:759–766` |
| Right panel | 344px; `.rkb-tabs` `padding:10px 12px 0`; `.rkb-pane` `padding:14px` | `P:890`, `P:587`, `P:591` |
| Repo top bar | `.gtop` `padding:12px 20px 10px`, `border-bottom:0`; tile 24×24 radius 8px | `P:656–658` |
| Repo tabs | `.tabs` `padding:0 20px`; `.tab` `height:44px`, `padding:0 10px`, `gap:6px` | `P:669–670` |
| Repo body | `.page` `padding:16px 24px 60px`; Code `.repo-layout` `296px` side + `24px` gap; PRs/Inbox `.with-side` `240px` + 24px; Security `.sec-grid` `300px` + 24px; Actions `.actions-wrap` `280px` + 24px | `P:116`, `P:228`, `P:144`, `P:190`, `P:173` |
| Modals | generic `540px`; group/folder/newBot/addRepo `460px`; max-height `calc(100vh - 80px)`; settings `1040×700`; mask full-bleed | `P:722`, `P:969`, `P:772`, `P:806` |
| Insights | stat cards `repeat(4,1fr)` gap 12px; bars height 140px; chart padding 16px | `P:202–213` |

### 15.2 Spacing scale actually used

`2 · 4 · 6 · 8 · 9 · 10 · 12 · 14 · 16 · 18 · 20 · 22 · 24 · 26 · 32 · 44 · 48 · 60` px. It is not a
math scale; it is the set of values present in the file. **Do not normalise it to a 4/8-grid** — the
parity diff will show it. The recurring ones: `8` (row padding/gaps), `10` (rail gaps), `12` (card
gaps), `16` (page/card padding), `24` (page padding/gutters), `26` (thread padding).

### 15.3 Typography

| Token | Value | Source |
|---|---|---|
| UI family | `-apple-system, BlinkMacSystemFont, "Segoe UI", "Noto Sans", Helvetica, Arial, sans-serif` | `P:11` |
| CJK family | `"Noto Sans SC", var(--font)` on `body`; shell forced back to `var(--font)` | `P:12`, `P:46`, `P:618` |
| rk family | `-apple-system, BlinkMacSystemFont, "Segoe UI", var(--cjk), sans-serif` for `.rkb` | `P:496–498` |
| Mono family | `ui-monospace, SFMono-Regular, "SF Mono", Menlo, Consolas, monospace` | `P:13`, `P:496` |
| Base | `14px / 1.5` body; `.rkb` `14px / 20px` | `P:46`, `P:497` |
| Size ramp | 10 · 10.5 · 11 · 11.5 · 12 · 12.5 · 13 · 13.5 · 14 · 14.5 · 15 · 15.0(btn) · 16 · 17 · 20 · 22 px; headings `h1,h2,h3{letter-spacing:-.012em}` | `P:640` and per-selector |
| Weights | 400 body; 500 row name / active tab; 600 section labels, card headers, titles; 700 tile letter | per-selector |
| Numerals | no `font-variant-numeric` rule anywhere → default figures; mono for ids/SHAs/paths | — |
| Readme body | `16px / 1.6`, `h1 2em`, `h2 1.5em`, `pre` 85% | `P:249–256` |

### 15.4 Colour tokens (both themes, from `P:10–43` and `P:476–494`)

| Token | Dark (default) | Light | Used for |
|---|---|---|---|
| `--bg` | `#0A0A0A` | `#FFFFFF` | page/rails |
| `--bg-muted` | `#141414` | `#F5F5F5` | rows hover, tab pills, code bg |
| `--bg-inset` | `#0F0F0F` | `#FAFAFA` | diff box, composer input (legacy) |
| `--bg-emphasis` | `#2A2A2A` | `#E6E6E6` | count pills, switch track |
| `--fg` | `#F5F5F5` | `#1C1C1C` | primary text |
| `--fg-muted` | `#F5F5F5A8` | `#1C1C1CAD` | secondary text |
| `--fg-subtle` | `#F5F5F58A` | `#1C1C1C8F` | tertiary (placeholder, counts) |
| `--border` | `#F5F5F51A` | `#1C1C1C1F` | 1px borders |
| `--border-muted` | `#F5F5F50F` | `#1C1C1C0F` | inner hairlines |
| `--link` | `#4D9BFF` | `#0B6DD3` | links, hunk headers |
| `--link-hover` | `#7AB8FF` | `#0A5CB0` | link hover |
| `--success` | `#00BA69` | `#00854A` | ok dots, check marks |
| `--danger` | `#FF6463` | `#CD2834` | failures, destructive |
| `--attention` | `#E28600` | `#AA6300` | waiting, `local · not pushed` |
| `--prim` / `--prim-fg` | `#F5F5F5` / `#121212` | `#1C1C1C` / `#FCFCFC` | primary buttons |
| `--prim-hover` | `#DBDBDB` | `#363636` | primary hover |
| `--btn-bg` / `--btn-hover` / `--btn-border` | `#F5F5F514` / `#F5F5F51F` / `#F5F5F51A` | `#1C1C1C0F` / `#1C1C1C14` / `#1C1C1C1F` | secondary buttons |
| `--row-hover` / `--sel` | `#F5F5F50F` / `#F5F5F51A` | `#1C1C1C0A` / `#1C1C1C14` | list hover / selection |
| `--lbl-open` / `--lbl-bg` | `#00BA69` / `#00BA691F` | `#00854A` / `#00854A1F` | open/merged label |
| `--lbl-closed` / `--lbl-closebg` | `#FF6463` / `#FF64631F` | `#CD2834` / `#CD28341F` | closed/changes-requested |
| `--lbl-neutral` / `--lbl-neubg` | `#F5F5F5A8` / `#F5F5F514` | `#1C1C1CAD` / `#1C1C1C0F` | neutral label |
| `--chart-grid` / `--chart-bar` | `#F5F5F51A` / `rgba(245,245,245,.24)` | `#1C1C1C1F` / `rgba(28,28,28,.22)` | Insights |
| `--rk-bg/panel/card/card-2` | `#0A0A0A` / `#0A0A0A` / `#232323` / `#161616` | `#FFFFFF` / `#F5F5F5` / `#F2F2F2` / `#FFFFFF` | Bot surface |
| `--rk-chat-user` / `-fg` | `#3E3E3E` / `#F5F5F5` | `#1C1C1C` / `#FCFCFC` | user bubble |
| `--rk-working` | `#0E9F5A` | `#10AB61` | running dot / status |
| `--rk-input` | `#F5F5F538` | `#1C1C1C3D` | focused input border |
| `--rk-secondary` | `#F5F5F514` | `#1C1C1C0F` | chip/tool-card hover |
| `--rk-eye` | `#101014` | `#101014` | blob eyes |
| Bot identity colours | `#6A6BF5`, `#3EC5A8`, `#F5A03C`, `#9B5CF6`, `#3B82F6`, `#F2622A`, `#D9508A`, `#8E8E93` | same | avatars/name colours |
| diff add / del | `rgba(0,186,105,.14)` / `rgba(248,81,73,.14)` | same | diff cards and diffbox |
| `--input` | **undefined** | **undefined** | referenced at `P:664`, `P:791` — see U01a-T05 |

Rule: the product ships these tokens as CSS custom properties with the same names. A slice may not
introduce a new colour value; a needed colour becomes a token row here first.

### 15.5 Radii, borders, shadows

| Thing | Value | Source |
|---|---|---|
| Radius scale | `--r-sm 8px`, `--r6 10px`, `--r-md 10px`, `--r-lg 12px`, `--r-xl 16px` | `P:14` |
| Pills | `999px` (labels, tabs, menus, composer, tags, chat pill) | many |
| Cards | `.rkb-card`/`.rkb-approval`/`.rv-card` `16px`; `.card2`/`.rkb-diff`/`.rkb-act` `12px`; `.box`/`.files`/`.team` `--r-lg`; `.st-card` `14px` | `P:593`, `P:682`, `P:561`, `P:135` |
| Modals | `20px` (`.modal-panel`, `.st-panel`) | `P:722`, `P:806` |
| Buttons | `var(--r-md)` 10px; `.rkb-pillbtn` pill; `.btn.sm` height 28px | `P:620`, `P:535` |
| Borders | `1px solid var(--border)`; inner hairlines `--border-muted`; no multi-px borders anywhere | many |
| Shadows | `--shadow` light `0 1px 0 rgba(0,0,0,.03)` / dark `none`; modal `0 24px 60px rgba(0,0,0,.35)`; menu `0 16px 40px rgba(0,0,0,.22)`; toast `0 10px 30px rgba(0,0,0,.2)`; tile/seg/switch knobs `0 1px 2px rgba(0,0,0,.12–.25)` | `P:28`, `P:39`, `P:722`, `P:931`, `P:949` |
| Focus | **no global focus ring**; only text inputs change border (`P:583/664/761/779/909`) | U01a-S26 |

### 15.6 Icons

- All chrome icons are **inline Octicon SVG** (`viewBox="0 0 16 16"`, `fill="currentColor"`, sized
  13–16px, `flex:none`; `.oct` class, `P:48`). No icon font, no sprite, no external request.
- The Material Symbols stylesheet at `P:7` is loaded but unused — **decorative**; do not port it.
- Blob avatars are the identity mark (`.rkb-av`, 10 `.shN` border-radius variants `P:797–805`), not
  images. Bot colour comes from the Bot row; there are no avatar files.
- Text glyphs used as affordances: `▾` caret (folders, selects), `✕` close, `+` add, `⇩ ◎ ▣ ▤` menu
  glyphs, `·` separators, `—` absent, `✓` present. These are content, so they must match verbatim.

---

## 16. Status semantics (what the UI must and must not claim)

Doc 11 §7.3 fixes four Bot statuses; the checklist ties them to rows.

| Status | UI | Must not |
|---|---|---|
| `idle` | dot `--rk-faint`, status text `空闲` | show `运行中` |
| `running` | dot `--rk-working`, `运行中 · <task>` | show a stop control when no turn runs |
| `waiting review` | dot `--rk-warning`, `等待评审`, inbox/PR counts include it | show as `idle` |
| `error` | needs-attention state with the mapped error text | swallow it into `空闲` |
| `cancelled` | `已停止`, system chip `已停止当前回合 · 工作流与排队消息保留` | drop the queued messages |

**Honest-empty law** (D4, doc 11 §12): an empty state may only say "none" when the answer is known
to be none. `loading`, `error` and `disconnected` are three different states from `empty` and each has
its own rows (U01a-S20/S21, U02-S21, U04-S10/S11/S12).

---

## 17. Interpretations, gaps and open questions

Everything a U-slice cannot resolve by reading the prototype alone. These become questions for the
user; until ruled, the default in the last column applies.

| # | Where | What the prototype does | Interpretation / question | Default until ruled |
|---|---|---|---|---|
| Q1 | whole app | v3 draws **no** loading / error / disconnected / long-content states (no `data-state` machine; the only `data-state` string is diff text at `P:1492`) | Doc 11 §8.4 puts them in one state table; §1.1 requires them at runtime. Are the `spec-derived` state rows (10 rows) in scope for M4 parity, or M5? | In scope: D29 says "fully functional", and S18 already shipped the same states for M1–M3 panels. **Closed by U10** (rail offline row, Issues five states). |
| Q2 | rail collapse | `.app.collapsed` + `--rail-min:64px` CSS exists; **no control** (`#collapse` absent, `P:2066` guards null); the `.rail-brand/.rail-sec/.repo` rules it targets are v2 markup | Is a collapsible 64px rail a product feature (Rakazo has one) or dead CSS? | Implement the toggle (feature is real); **U10 implemented it** (`--rail-min:64px`, `.rail-toggle`, persisted); U01a-S23 |
| Q3 | repo group chat | `#repo-info` + `showRepoChat()` exist but the function is never called; the repo row opens the **repo view** instead | The in-chat repo panel is dead. Delete it, or is there a "open repo chat without leaving chat" mode? | Delete; the Bots tab is the repo chat (D20) |
| Q4 | `+` menu | `.newmenu-search` is focused on open (`P:2564`) but filters nothing | Does the `+` menu search filter the five entries? | Implement filtering (a focused input that does nothing is a lie); U01b-S17 |
| Q5 | dialogs | Opening animates (`popIn`), closing removes the node instantly — no exit animation | Should closing animate (reverse `popIn`)? | Implement a `~140ms` fade/scale-out; note the addition |
| Q6 | group dialog | `#grp-close` (`✕`) has no handler; `显示已选` link has no handler; newBot/addRepo have no `✕` | Add the missing `✕` handlers and either implement 显示已选 or remove it | Implement `✕` on all dialogs; implement 显示已选; U01b-S22/S30 |
| Q7 | submission | Header says `全量 diff 可切换` but no control exists | Add the delta/full switch | Implement; U05-S06 |
| Q8 | composer `+` | `.rkb-plus` (attach) appears in all three composers, does nothing | What does it attach — files? context? a mention picker? | Implement a context/attachment menu, or render it disabled with a `title`; U02-S35 |
| Q9 | dispatch | `派活给 Bot` exists on the inbox but the prototype shows no dispatch dialog | U06 owns the flow; the dialog is not drawn. Build it from the same centered-dialog language (U01b-S19) | Build minimal: Bot picker + workstream + prompt |
| Q10 | mentions | The prototype shows Bot names as plain text; no chip, no autocomplete component exists | U03 is spec-derived from doc 14. Chip visual must be designed (suggested: same `.rkb-tag`/pill language, identity colour) | Use the existing pill/tag tokens; U03-S02 |
| Q11 | inbox entry | No rail entry for the inbox in v3; `data-inbox` handler exists with no element | Where does the inbox live — rail count on the repo row (v2), a rail section, or a repo tab? | Rail count badge on the repo row + repo tab link; U06-S09 |
| Q12 | `导入智能体` | Entry shows a toast `导入智能体属于 M5，这里先占位` | Is import M4 or M5? A toast that says "placeholder" is exactly what D29 forbids on a shipped surface | Keep as **disabled** entry with `M5` tag until an importer exists (not a toast); U01b-S18. **Resolved in M5** by [U22](issues/U22-import-agent.md): the importer exists (local directory → `charter.md`, worker/L1, all-or-nothing), the entry is enabled and the `M5` tag is gone. |
| Q13 | settings wiring | Most `st-seg`/`st-btn`/`st-switch` controls have no handlers; 侧栏密度, 语言, 时区 are single-option | Which settings must actually work in M4? §1.1 lists model/provider, approvals, repositories, memory/workspace, appearance | Wire those five; everything else disabled with an `M5` tag |
| Q14 | theme `system` | `applyTheme('system')` resolves once at click/load; no `matchMedia` listener | Should `system` follow live OS changes? | Yes, live listener; U07-S09 |
| Q15 | Actions tab | Three sample run rows (`#1/#2/#3`, `Success/Failure/Queued`, durations) with mock data | Real runs or honest empty? Doc 11 §7.4 says Actions = task runs/turns | Real data; mock rows must not ship; U04-S36 |
| Q16 | Issues tab | Honest-empty page, but Issues is a supported remote read | If the remote has issues, does the tab list them or stay a reference page? | List them (D4 "real data or honest empty"); U04-S25 |
| Q17 | Insights | 11 subpages with mixed real/mock numbers; `#commitBars` is `Math.sin` mock; `#netwrap` cleared | Which subpages are real in M4 vs honest-empty? | Real where `repo.stats/commits` exists, honest empty otherwise; U04-S45 |
| Q18 | `--input` token | Used twice, never defined | Fix by defining it (values from `--rk-input`) | Define; U01a-T05 |
| Q19 | `.repo-chat` height | `calc(100vh - 92px)` assumes chrome height v3 does not have | Use the measured chrome height | Measure at runtime or use flex; U04-S14 |
| Q20 | `data-source` coverage | 18 annotations exist; many data elements have none (e.g. rail rows, Insights cards, Actions runs) | Annotation completeness is a contract requirement (doc 11 §8.2) | Full coverage before the gate; U04-S13 |
| Q21 | "群聊" rail entry | Groups are selected with `data-group`; the group's member list is hardcoded to `['Builder','Reviewer']` in the click handler (`P:2539`) | Member list must come from the group's stored members | **done** in U02: members come from `group.list.memberIds`, names/colours per Bot (U02-S25, `u02_chat.mjs#U02-S25`) |
| Q22 | Bot status truth | `selectRailBot` derives status text from the **name** (`Builder`→运行中, `Reviewer`→等待评审), not from data | Status must come from the turn/submission state, never from a name match | **done** in U02: `STATUS_TEXT` is keyed by run state; no name branch in the page (U02-S18, `u02_chat.mjs#U02-S18`) |
| Q23 | dead CSS | ~125 of the stylesheet's classes have no DOM node and no JS reference (two UI generations in one file) | Port only live classes; keep the rest out of the product bundle. Is a `_dormant.css` reference file acceptable, or must the dead half be deleted outright? | Port live only; reference file for the rest; §3 row |
| Q24 | settings persistence | `settings.json` only stores `defaultProvider` / `defaultModel` / `defaultApprovalMode` (`07 §4.14.1`, D04 D17); the prototype's 外观 / 侧栏密度 / 语言 / 时区 / 聊天偏好 have **no server key**, and the dashboard's `defaultApprovalMode` is not read by a run (`runs.py` takes `bot.approval_mode`) | U07-S19 as written asks for nine server-persisted surfaces. Add the keys (a D-slice contract change) or accept the split? | Split, ruled by Q13: provider/model + approval mode + per-repo review policy persist server-side; appearance persists in `localStorage` like the prototype; the rest are `M5`-disabled. U07-S19 stays `todo` until a D-slice adds the keys. **Resolved in M5** by [U07s19](issues/U07s19-settings-keys.md): the four keys exist (`density`, `locale`, `timezone`, `chatPreferences`), the two real chat switches are wired, and the other two stay `M5` with the owner named. |
| Q25 | U11 / DSH 参考图 02 | 参考图的「第三方模型提供商」页签是一份**厂商目录**，文案里提到 Anthropic / Gemini 协议；本产品的运行时只会说一种协议（`SUPPORTED_PROVIDERS == {"openai_chat"}`） | 抄那份文案等于在页面上承诺跑不起来的协议，不抄等于对不齐参考图。页签保留还是降级成单页签？ | **U11 采用**：页签保留，但内容降级为 OpenAI 兼容端点的**预填**（选中只填 显示名称 + API 地址，不产生内核语义），文案改成「OpenAI 兼容」；协议仍由 `provider.list.protocols` 决定。规格 `issues/U11-model-panel.md` §2 D1 |
| Q26 | U11 / DSH 参考图 01–02 | 参考图有「打开配置文件」和按提供商分组的「账号已登录」行（DSH 自己的 DeepSeek 账号体系）；本产品两者都没有对应的帧 | 这两个控件要不要做？ | **不做**（U11 §7）：没有帧就是没有数据源，建一个只会是假控件 |
| Q27 | U11 / D08 `settings.defaultReasoning` | D08 新加了这个设置键并在出网请求里消费它，但参考图里没有这个全局控件 | 这个键要不要在面板上有个入口？ | **U11 提供**：在「默认模型」行给一个「推理档位」下拉，选项**来自当前默认模型自己的** `reasoning` 数组；没选默认模型 / 该模型没有档位时禁用并说明原因 |
| Q28 | U12 / model selection storage | The prototype has no model picker; the user asked for one in the Bot panel (issue #124 follow-up) | A per-thread override or the two settings keys? Which surface owns the default? | **The settings keys** (`settings.set {defaultProvider, defaultModel}` = D08 D5 level 2) — no new frame; U11's 模型 pane owns **creating/repairing** providers and hosts the same `默认` badge + 推理档位 control (Q27), while U12's Bot-panel rows own the **quick selection** of the same two keys (plus `defaultReasoning`). One value, three entry points; recorded in [U12](issues/U12-model-picker.md) D1, pinned by U12-S05/S12. |
| Q29 | U12 / where the picker lives | The first cut put a DSH-shaped trigger in the Bot composer's bottom row; the user then ruled it out verbatim: 「我改主意了，单个bot模型选择彻底移动到右边详情界面，别留在对话框旁边」 | Keep the composer trigger, the panel rows, or both? | **Panel only.** Per-Bot model choice belongs to the Bot's own detail; two selectors invite the two surfaces to disagree about "the current model", and the composer is where a message is typed. U12-S01 asserts the composer has no model control, so re-adding one fails the gate. |

---

## 18. Change control and maintenance

1. This file is the **gate**, so it changes by amendment, not by edit-in-passing. A row's
   "what must be true" may be clarified in a PR that names the slice; the row count and IDs are
   append-only.
2. A new prototype surface (or a spec-derived surface) needs a row **before** the owning slice can be
   `done`. U00-S01/U00-S02 fail on an unmapped surface or motion declaration.
3. A deviation from the prototype (deliberate improvement, dead-code removal) is recorded in §3 or
   §17 with the ruling, and the affected row's flag names it. Silent deviations fail review.
4. `n/a` is only valid with a written reason; "we ran out of time" is not a reason.
5. When the prototype is amended (it is frozen, so this needs doc 20 §4 change control), the diff is
   re-derived: `u00_coverage.mjs` reports rows whose cited `P:` lines changed meaning.
6. Status is derived from artefacts by U09-S04. Editing a row to `done` without the artefact is the
   one thing this document cannot survive, so the gate checks it mechanically.

---

## 19. References

- Acceptance baseline: [`prototype/postel-studio-proto-v3.html`](prototype/postel-studio-proto-v3.html)
  (2813 lines; CSS `P:8–1012`, inline JS `P:2064–2810`).
- Decisions: [`11-m4-workbench-parity.md`](11-m4-workbench-parity.md) §7 (IA), §8 (prototype),
  §13 (D1–D29); [`20-design-freeze.md`](20-design-freeze.md) §1 (frozen) and A1 (parity amendment).
- Build plan: [`15-build-plan-70.md`](15-build-plan-70.md) §1.1 (acceptance), §2 D29, §4 E6 (slices),
  §6 (milestones), §7 (execution model), plus the wave-2 plan amendment (§4 E6 paragraph).
- Markers / deleted Bots: [`14-agent-comment-markers.md`](14-agent-comment-markers.md) §2–§6.
- Repo domain rules the UI renders: [`19-repo-domain.md`](19-repo-domain.md) §1, §4.
- Protocol methods behind the rows: [`07-api-contract.md`](07-api-contract.md),
  [`18-schema-v8.md`](18-schema-v8.md) §5.
- Harness conventions: [`tools/acceptance/README.md`](../../tools/acceptance/README.md)
  (Chrome + puppeteer-core, temp state root, `CHECK ✓/✗` lines, exit codes).
- Earlier state work this checklist inherits: [`issues/S18-empty-error-states.md`](issues/S18-empty-error-states.md)
  (error text single source, honest empty DOM contract, contrast).

## 20. U11 — the model panel (issue #124)

> **这一节是追加的（`§18` 第 1 条的 append-only），不是重排。** 门禁的行表解析只认
> `## <数字>.` 这种标题，所以在 §12（U07 的设置面板）旁边插一节 `12b` 会让这些行走错切片；
> 而把 §13–§19 整体后移会把别的文档里的 `§17` / `§13` 链接全部变旧。追加在最末尾是唯一
> 不撒谎的写法——**行 id 的切片前缀才是归属**，节号只是位置。

Source: 四张 **DSH 设置 → 模型页截图**（`prototype/dsh-model-reference/`，用户指定的对齐对象）
+ 它的 `README.md`。**原型里没有 provider 列表**，所以这 20 行全部记 `spec-derived`：它们的
bar 是「该有的东西有没有、状态有没有出处、失败说不说真话」，**不是**像素对等（DSH 是另一个
产品，字体/间距/配色都不同）。本仓自己的截图证据在 `docs/design/shots/u11/`。

行结构按参考图分组：`S01–S02` = 图 01（列表），`S03–S11` = 图 02（弹窗与探测），
`S12–S13` = 图 03/04（模型行与推理档位），`S14–S20` = 跨图的持久化 / 删除 / 键盘 / token。

| ID | Surface | What must be true | Proof | Status | Flag |
|---|---|---|---|---|---|
| U11-S01 | view | `模型` 面板是一张**提供商列表**：每行 `显示名称` · 状态圆点 · `自定义` 徽章 · `编辑`/`删除`，数据来自 `provider.list`；没有提供商时是诚实空态（「还没有模型提供商」），不是空白也不是假行。 | `dom:u11_model_panel.mjs#S01` | done | spec-derived |
| U11-S02 | view | 列表下方是虚线按钮 `＋ 添加模型提供商`（`1px dashed`，圆角 12px）；内核没有 `provider.*` 时它真 `disabled` 并带 `title`，不是「点了没反应」。 | `dom:u11_model_panel.mjs#S02` | done | spec-derived |
| U11-S03 | dialog | 点虚线按钮打开居中弹窗（`.modal` 遮罩 + `.grp-*` 面板 + 20px 圆角），两个页签 `第三方模型提供商` / `自定义模型 API`；页签**不是死的**——点任一条预填行都会把值填进表单并切到自定义页（参考图 02）。 | `dom:u11_model_panel.mjs#S03` | done | spec-derived |
| U11-S04 | view | 弹窗五个字段逐字对齐参考图 02：`Provider ID`（placeholder `acme-gateway`）· `显示名称` · `API 协议` · `API 地址`（placeholder `https://gateway.example/v1`）· `API 密钥`（`type=password`），下面 `模型` 区带两个动作。 | `dom:u11_model_panel.mjs#S04` | done | spec-derived |
| U11-S05 | interaction | `Provider ID` 的形状（小写字母开头 / 只含 `a-z0-9._-` / 最多 47 字符）在客户端先拦：内联错误、弹窗不关、输入不丢；内核的 `ALREADY_EXISTS` 也走同一条行内错误，不弹 toast。 | `dom:u11_model_panel.mjs#S05` | done | spec-derived |
| U11-S06 | view | **协议下拉只有一份来源**：`<option>` 由 `provider.list.protocols` 建出来（页面里没有第二份清单）；只有一个协议时仍渲染 `<select>` 但真 `disabled` 并说明原因；`protocols` 为空 → 一行错误 + 提交禁用，**不兜默认值**。 | `dom:u11_model_panel.mjs#S06` + `test:tests/test_u11_model_panel.py#test_protocol_options_come_only_from_the_frame` + `test:tests/test_u11_model_panel.py#test_protocols_empty_is_an_error_not_a_default` | done | spec-derived |
| U11-S07 | state | **API 密钥只写出站**：它只出现在 `provider.create` / `provider.update` / `provider.models.probe` 的请求参数里；页面里没有一处从帧读它（`.apiKey` 不存在）；编辑时密钥框恒空 + 「留空表示不修改」；空值**不发**这个键；整页文本里搜不到用户敲的那串。 | `dom:u11_model_panel.mjs#S07` + `dom:u11_model_panel.mjs#S07b` + `dom:u11_model_panel.mjs#S07c` + `dom:u11_model_panel.mjs#S07d` + `dom:u11_model_panel.mjs#S07e` + `test:tests/test_u11_model_panel.py#test_page_never_reads_api_key_out_of_a_frame` | done | spec-derived |
| U11-S08 | state | 状态圆点来自**保险库能不能解开这条凭据**（`configured` / `keyState`），不是「这行有个字符串」：`ok` = 绿（`--ok`）、`missing` = 黄（`--warn`）+「缺少密钥」、`unreadable` = 红（`--danger`）+「密钥无法解密，请重输」——后两者必须能区分（一个是没配，一个是配了但打不开）。 | `dom:u11_model_panel.mjs#S08` + `test:tests/test_u11_model_panel.py#test_key_state_copy_names_three_different_actions` | done | spec-derived |
| U11-S09 | view | `模型` 区有两个动作：`＋ 添加模型` 与 `获取可用模型`（参考图 02），都接线。 | `dom:u11_model_panel.mjs#S09` | done | spec-derived |
| U11-S10 | interaction | `获取可用模型` 真的发 `provider.models.probe`：成功时把返回的模型 id 渲染成**可添加的行**（点一下进表单）；端点正常但返回 0 个模型时说的是「端点正常，但没有返回任何模型」——**是成功的一种**，不是失败也不是空白。 | `dom:u11_model_panel.mjs#S10` + `dom:u11_model_panel.mjs#S10b` + `test:tests/test_u11_model_panel.py#test_zero_models_is_a_success_not_a_failure` | done | spec-derived |
| U11-S11 | state | 探测失败时把**内核的错误码 + 映射原因**写在弹窗里，并且**一个模型行都不渲染**：失败永远不会被伪装成一个空列表（空列表是「端点正常但没有模型」，是另一种事实）。 | `dom:u11_model_panel.mjs#S11` + `test:tests/test_u11_model_panel.py#test_probe_failure_never_renders_the_success_list` | done | spec-derived |
| U11-S12 | view | 模型行（参考图 03）收起时：`模型 ID` + `显示名称` 并排 + chevron + 删除；展开后 `上下文窗口` / `最大输出 token 数` / `输入类型`（`文本` / `图片` 两个复选）/ `推理等级` 开关。字段名与 D08 载荷一一对应，不漏一个。 | `dom:u11_model_panel.mjs#S12` + `test:tests/test_u11_model_panel.py#test_model_row_carries_every_capability_field` + `test:tests/test_u11_model_panel.py#test_blank_numbers_are_null_not_zero` | done | spec-derived |
| U11-S13 | view | `推理等级` 打开后（参考图 04）：`档位` ↔ `API 参数值` 成对行（缺省 `off`→`关闭思考` / `low` / `medium` / `high`），每行一个删除按钮，底部 `＋ 添加档位`；已登记的自定义档位编辑时原样保留、不被下拉改成 `off`；打开却一档都没有时客户端先拦。 | `dom:u11_model_panel.mjs#S13` + `test:tests/test_u11_model_panel.py#test_empty_reasoning_is_blocked_client_side` + `test:tests/test_u11_model_panel.py#test_custom_reasoning_levels_survive_an_edit` | done | spec-derived |
| U11-S14 | state | 模型的能力四项（上下文窗口 / 最大输出 / 输入类型 / 推理档位）保存后**刷新页面仍在**——面板从帧重画，读的不是内存里的残留。 | `dom:u11_model_panel.mjs#S14` + `dom:u11_model_panel.mjs#S14b` | done | spec-derived |
| U11-S15 | interaction | `删除` 先展开就地确认条（不用 `window.confirm`）：写明提供商名字、**它的模型个数**（与行上显示的数字一致）、保险库里的密钥会一起删；`取消` 收起确认条且不误删。 | `dom:u11_model_panel.mjs#S15` + `dom:u11_model_panel.mjs#S15b` + `test:tests/test_u11_model_panel.py#test_delete_confirmation_names_provider_and_model_count` | done | spec-derived |
| U11-S16 | state | 删掉的正好是当前默认提供商时，默认回退到「未设置」，并且**说出来**（用应答里的 `defaultCleared`，不是页面猜的）。 | `dom:u11_model_panel.mjs#S16` + `test:tests/test_u11_model_panel.py#test_default_fallback_is_reported_from_the_frame` | done | spec-derived |
| U11-S17 | interaction | 键盘：弹窗注册进 U01b/U07 的 `DIALOG_IDS` 机制（`data-close-provider`），`Escape` 只关**最上面那层**（设置面板不被带走、焦点回到面板里），`Tab` 在弹窗内夹取且只算**看得见**的控件（收起的模型行不在 Tab 序里）。 | `dom:u11_model_panel.mjs#S17` + `dom:u11_model_panel.mjs#S17b` + `test:tests/test_u11_model_panel.py#test_dialog_is_registered_in_the_shared_dialog_mechanism` | done | spec-derived |
| U11-S18 | view | 「默认模型」下拉列出所有已登记模型，选中写 `settings.set {defaultProvider, defaultModel}`（U07 已接的键，没有新增 RPC），「默认」徽章跟着换行；「推理档位」下拉的选项来自**当前默认模型自己的** `reasoning` 表，没选默认模型 / 该模型没有档位时说出来并禁用。 | `dom:u11_model_panel.mjs#S18` + `dom:u11_model_panel.mjs#S18b` + `dom:u11_model_panel.mjs#S18c` | done | spec-derived |
| U11-S19 | state | 这块面板里**一个 `M5` 都不剩**（接上线了就不该再挂阶段标签）；而内核还没有 `provider.*` 时也不装 `M5`、不画假空列表——只说「这个内核还没有 provider 表（D08）：provider.list 报 UNKNOWN_METHOD」，添加按钮真 `disabled`。两种「没有」是两句不同的话。 | `test:tests/test_u11_model_panel.py#test_unknown_method_degrades_honestly_without_m5` + `test:tests/test_u11_model_panel.py#test_pane_has_no_m5_tags_left` | done | spec-derived |
| U11-S20 | token | 度量沿用本仓 `.st-*` 语言而不是抄 DSH 的像素：提供商行 `min-height:52px` / `padding:12px 16px`，虚线按钮 `1px dashed` + 12px 圆角，三态圆点取 `--ok` / `--warn` / `--danger`（颜色来自 token，不是写死的色值），两套主题下都成立。 | `dom:u11_model_panel.mjs#S20` | done | spec-derived |

## 21. U12 — model picker in the Bot detail panel

Appended slice (issue #124 follow-up). The user first asked for the picker 「在对话框，也可以在 bot
右边设置界面」, then **narrowed it**: 「我改主意了，单个bot模型选择彻底移动到右边详情界面，别留在对话框旁边」
— so the composer carries **no** model control and the picker lives only in the Bot's right-hand
设置 pane (§17 Q29; [U12](issues/U12-model-picker.md) §0.1). The frozen prototype has no model
picker, so every row here is `spec-derived`; the reference is DSH's picker as described in
[U12](issues/U12-model-picker.md) §2. The selection is stored in the two settings keys D08 D5
already consumes (Q28); **no** team-collaboration affordance ships. U11's §20 owns provider CRUD and
the `默认` badge / 推理档位 control in the settings pane; U12 owns the quick selection in the Bot
panel, and both write the same keys (so they cannot disagree).

| ID | Surface | What must be true | Proof | Status | Flag |
|---|---|---|---|---|---|
| U12-S01 | view | **The composer has no model control.** `#view-bot .rkb-composer` contains only the `+` button, the textarea and send — no element with `aria-controls="model-picker"`, no `rkb-model*` / `mp-*` node, no 「模型」 text — and the page ships neither a model trigger id nor a model bar. Choosing a model is an action of the Bot's detail, not of the place where a message is typed (Q29). | `dom:u12_model_picker.mjs#composer-has-no-model-control`；`test:tests/test_u12_model_picker.py#test_page_composer_has_no_model_control` | done | spec-derived |
| U12-S02 | view | The Bot right panel's 设置 pane has exactly two model rows — `模型 <current> ›` and `推理等级 <current> ›` — whose values come from `provider.list` + `settings.get` (the panel says 「未选择」 when nothing is chosen, and the same `默认` marker U11's 模型 pane uses when a model is the persisted default). Both rows open the **same** popover; there is no `智能体团队协作` row and no team copy anywhere in the page. | `dom:u12_model_picker.mjs#panel-rows`；`test:tests/test_u12_model_picker.py#test_page_panel_rows_open_one_shared_popover`；`test:tests/test_u12_model_picker.py#test_no_team_collaboration_affordance_ships` | done | spec-derived |
| U12-S03 | view | The popover (opened from either row, one node, `position: fixed`, clamped into the viewport) has a `搜索模型…` box at the top, then the list **grouped by provider** with a muted header carrying `displayName` and a `keyState` chip when it is not `ok`; the current row is highlighted (`aria-selected`, ✓, `默认`) and provider order is the frame's order. | `dom:u12_model_picker.mjs#picker-groups` | done | spec-derived |
| U12-S04 | interaction | Typing filters the list by model display name **and** model id, case-insensitively; a provider group with no match disappears; no match at all says 「没有匹配的模型」 (not an empty box). | `dom:u12_model_picker.mjs#picker-search` | done | spec-derived |
| U12-S05 | interaction | Choosing a model writes `settings.set {defaultProvider, defaultModel}` (the D08 D5 level-2 default, not a per-thread store): the panel row's value, the highlighted popover row and the `默认` marker all repaint from the server's response. | `dom:u12_model_picker.mjs#picker-select-persists`；`test:tests/test_u12_model_picker.py#test_selecting_a_model_writes_the_two_settings_keys_and_never_a_third_store` | done | spec-derived |
| U12-S06 | state | The selection survives a page reload because it is server truth (`settings.json`), not page memory: after reload the panel row shows the same model with `默认`. | `dom:u12_model_picker.mjs#picker-persists-reload` | done | spec-derived |
| U12-S07 | interaction | `推理等级` lists only the levels the resolved model row's `reasoning` mapping defines (plus 「默认（不选）」 → `null`), writes `settings.defaultReasoning`, and the **next run's request body** carries `reasoning_effort` equal to the chosen level's API value; a model without a mapping offers no level and says so. | `dom:u12_model_picker.mjs#reasoning-menu-levels`；`dom:u12_model_picker.mjs#reasoning-wire` | done | spec-derived |
| U12-S08 | state | A provider with `keyState:"missing"` or `"unreadable"` keeps its group and its models visible, but every row is disabled (`aria-disabled`) with the reason (「密钥缺失 · 不能运行」 / 「密钥不可读 · 重新填一次」), the group header carries the chip, and clicking a disabled row explains where to fix the key instead of doing nothing. `configured:false` never looks selectable. | `dom:u12_model_picker.mjs#degraded-keys`；`dom:u12_model_picker.mjs#degraded-click-explains` | done | spec-derived |
| U12-S09 | state | With no usable provider the **panel row** is the honest surface: its value says 「还没有模型提供商」 and the card shows a 「打开 设置 → 模型」 link (only while nothing can run). Opening the row shows the same sentence, 「先去设置里添加一个模型提供商。」 and a button that opens the settings dialog on the 模型 pane. A read failure says so and offers 重试; a disconnected page refuses writes with 「内核未连接，设置不可写」. | `dom:u12_model_picker.mjs#empty-state-panel-row`；`dom:u12_model_picker.mjs#empty-state`；`dom:u12_model_picker.mjs#empty-state-opens-settings`；`test:tests/test_u12_model_picker.py#test_no_providers_state_points_at_settings_model_pane` | done | spec-derived |
| U12-S10 | interaction | Keyboard: opening focuses `#model-picker-search`, `↑`/`↓` move the active option (clamped at both ends), `Home`/`End` jump, `Enter` selects, `Escape` closes without writing and **returns focus to the row that opened it**, `Tab` out / outside click / page scroll / resize close without stealing focus. | `dom:u12_model_picker.mjs#picker-keyboard`；`dom:u12_model_picker.mjs#picker-escape-returns-focus` | done | spec-derived |
| U12-S11 | interaction | ARIA path for a screen reader: the search box is `role="combobox"` with `aria-expanded`/`aria-controls`/`aria-autocomplete`/`aria-activedescendant`; the list is `role="listbox"`; providers are `role="group"` with `aria-label`; rows are `role="option"` with `aria-selected`; disabled rows stay in the tree with their reason as text. | `dom:u12_model_picker.mjs#picker-aria` | done | spec-derived |
| U12-S12 | state | The picker writes **only** `settings.set` (no `localStorage`, no second frame, no invented model id — rows come from `providers[].models` and a model row without an id is skipped), `provider.list` failures use the registry-context copy (`MP_ERROR_TEXT`, not the run-path `ADAPTER_UNAVAILABLE` wording), and a failed/unreachable write keeps the popover open with 「保存失败：…」 / 「内核未连接，设置不可写」 instead of closing as if it worked. | `test:tests/test_u12_model_picker.py#test_the_picker_never_invents_a_model_id_the_provider_does_not_have`；`test:tests/test_u12_model_picker.py#test_degraded_rows_are_visible_disabled_and_explain_why` | done | spec-derived |

## 22. U15 — add-repo dialog: pick a folder, detect the repo, fix the width

Appended slice (append-only per §18 rule 1). Two user requests: 「用 browser 打开一个文件夹，然后软件
自动检测仓库|上游（或者没有上游）」 and 「下面那个选人的没有被拉宽，很窄，正常视觉效果肯定要和上面那些
输入框一样宽」. The frozen prototype has a text-only path field, so every row here is `spec-derived`;
the bar is "does the control do what it claims, does the state have a source, does a failure say
something true". Spec: [U15](issues/U15-repo-picker.md). Screenshots in `docs/design/shots/u15/`.

| ID | Surface | What must be true | Proof | Status | Flag |
|---|---|---|---|---|---|
| U15-S01 | view | The Bot multiselect block is **as wide as the field rows** (±1px, measured), and the path row (input + 「浏览…」 button) totals that same width: the dialog body centres its labels on purpose, so block children carry `align-self: stretch` while `.grp-l` stays centred, and the button may not squeeze the dialog. | `dom:u15_repo_picker.mjs#U15-S01`；`dom:u15_repo_picker.mjs#U15-S01b` | done | spec-derived |
| U15-S02 | view | The block and the inputs share a left edge (±1px) — the width fix must not shift the column. | `dom:u15_repo_picker.mjs#U15-S02` | done | spec-derived |
| U15-S03 | interaction | `浏览…` calls `repo.pick`, which asks the **operating system** for a directory: a browser cannot obtain an absolute path (`showDirectoryPicker` returns a handle, `webkitdirectory` returns relative paths) and `repo.bind` needs a real path. The chosen path lands in the field and detection starts immediately. | `dom:u15_repo_picker.mjs#U15-S03` | done | spec-derived |
| U15-S04 | state | Detection (`repo.inspect`) reports the repository root, its name and default branch in one muted line under the field; a pasted **subdirectory** reports the root, not the subdirectory. | `dom:u15_repo_picker.mjs#U15-S04`；`test:tests/test_repo_inspect.py#test_inspect_corrects_a_subdirectory_to_the_repository_root` | done | spec-derived |
| U15-S05 | state | The 上游 field stops being decorative: it shows the detected `origin` **read-only** and says where the value comes from; a repo without an origin disables it and says so. The kernel has no frame to *set* an upstream (07 §4.14.1), and the row says that rather than pretending. | `dom:u15_repo_picker.mjs#U15-S05` | done | spec-derived |
| U15-S06 | interaction | The name is filled from the directory name **only when the user has not typed one** — autofill never overwrites input. | `dom:u15_repo_picker.mjs#U15-S06` | done | spec-derived |
| U15-S07 | state | A directory that is not a repository is answered as **data**, not an error frame: the line under the field says 「这个目录不是 git 仓库（没有 .git）」 and no red toast appears (a path being typed is not a failure). | `dom:u15_repo_picker.mjs#U15-S07`；`test:tests/test_repo_inspect.py#test_inspect_answers_a_non_repository_as_data` | done | spec-derived |
| U15-S08 | interaction | Adding goes through the unchanged `repo.bind` (the picker only types for the user) and the repository appears in the rail; the probe never writes — `repo.list` is identical before and after an `inspect`. | `dom:u15_repo_picker.mjs#U15-S08`；`test:tests/test_repo_inspect.py#test_inspect_writes_nothing` | done | spec-derived |
| U15-S09 | state | No console error during the whole flow (opening the dialog, picking, probing a bad path, adding). | `dom:u15_repo_picker.mjs#U15-S09` | done | spec-derived |
| U15-S10 | state | A cancelled chooser is a **success** with no path (`ok` + `cancelled:true`, nothing on the page changes) — the user changing their mind is not a failure. | `test:tests/test_repo_inspect.py#test_cancel_is_an_ok_frame_with_no_path`；`test:tests/test_native_dialog.py#test_cancel_exit_code_one_is_a_cancel_not_an_error` | done | spec-derived |
| U15-S11 | state | A headless machine answers `NOT_SUPPORTED` with 「这台机器没有图形界面…请直接输入路径」 and **spawns no process** — a GUI child that hangs or dies is the worst possible answer. | `test:tests/test_native_dialog.py#test_headless_answers_not_supported_without_spawning`；`test:tests/test_repo_inspect.py#test_a_headless_machine_answers_not_supported` | done | spec-derived |
| U15-S12 | state | With no chooser binary installed the answer names what to install (`zenity` / `kdialog` on Linux) instead of "failed". | `test:tests/test_native_dialog.py#test_missing_chooser_binaries_name_what_to_install` | done | spec-derived |
| U15-S13 | state | A chooser that never returns is `ADAPTER_TIMEOUT` (180 s), and a chooser that errors quotes **one** sanitised stderr line — never a stack. | `test:tests/test_native_dialog.py#test_timeout_is_adapter_timeout`；`test:tests/test_native_dialog.py#test_a_broken_chooser_gives_one_safe_line_not_a_traceback` | done | spec-derived |
| U15-S14 | state | `repo.inspect` distinguishes five answers: a repo, a non-repo directory, a missing path, a relative path, and an empty field — each with its own sentence. | `test:tests/test_repo_inspect.py#test_inspect_distinguishes_missing_relative_and_empty` | done | spec-derived |
| U15-S15 | state | The detected origin is redacted at the egress: an `https://user:secret@host` remote never reaches the page verbatim (C05's rule, same as every other origin surface). | `test:tests/test_repo_inspect.py#test_inspect_redacts_credentials_in_the_origin` | done | spec-derived |
| U15-S16 | state | An already-bound repository is reported as such (`alreadyBound`), so adding it reads as "reuse", not as a silent duplicate. | `test:tests/test_repo_inspect.py#test_inspect_reports_an_already_bound_repository` | done | spec-derived |
| U15-S17 | interaction | The chooser subprocess gets a literal argv, `shell=False` and a timeout, and its environment carries the session variables a window needs but **no** credential-looking variable — it is under the same static guard as every other subprocess surface. | `test:tests/test_bind.py#test_git_subprocess_shell_is_disabled`；`test:tests/test_native_dialog.py#test_the_chooser_is_never_given_secrets_in_its_environment` | done | spec-derived |
| U15-S18 | interaction | Paths survive the round trip: spaces, blank lines and a `~` prefix are handled (a chooser prints one line, and a path with a space is normal). | `test:tests/test_native_dialog.py#test_a_path_with_spaces_comes_back_whole`；`test:tests/test_native_dialog.py#test_a_tilde_is_expanded` | done | spec-derived |

## 23. U21b — the trajectory pane and the JSONL export (issue #145)

Appended slice (append-only per §18 rule 1). The 轨迹 pane makes `run_inputs` + `events` readable
for the first time: `thinking.delta` had 1 304 rows in one real thread and **zero** pixels anywhere
in the product ([U21a](issues/U21a-trajectory.md) §0). Nothing here is frozen in the prototype, so
every row is `spec-derived`; the bar is §0.1's: does the value have a source, does a failure say
something true, can a step kind vanish without anyone noticing. Spec:
[U21b](issues/U21b-trajectory-ui.md).

| ID | Surface | What must be true | Proof | Status | Flag |
|---|---|---|---|---|---|
| U21b-S01 | view | The Bot's right panel gains exactly one tab (`轨迹`) and one empty pane; opening it renders the Bot's runs newest-first from `trajectory.list` (state · model · tokens · step count · relative time, and a load-more button only while `nextCursor` is non-null), then the selected run's timeline from `trajectory.get`. `chat.py` gains nothing but the tab, the pane and one dispatch branch. | `test:tests/test_u21b_pane.py#test_the_pane_is_wired_into_the_bot_panel` | done | spec-derived |
| U21b-S02 | view | One row per step kind: `model.request` shows provider/model/tool count/history count from the snapshot, `model.response` the completion characters/finish reason/usage, tool rows the name + ok/error + result first line, `ask` the question + risk + decision, `usage` the three counters. Consecutive `text.delta` collapse into **one** answer row. | `test:tests/test_u21b_pane.py#test_the_pane_declares_every_step_kind_the_kernel_can_send` | done | spec-derived |
| U21b-S03 | view | **`thinking.delta` is a visibly different row** (its own selector, not a recoloured shared row), collapsed by default and expandable — the first place reasoning is readable. The answer row shows the first 200 characters while collapsed and the full text when expanded. | `test:tests/test_u21b_pane.py#test_the_thinking_row_is_its_own_collapsed_row` | done | spec-derived |
| U21b-S04 | state | **No step kind can disappear.** The dispatcher's last statement is the generic renderer; an unknown kind renders under its own `type` name with its payload (and is labelled 未登记). `TRACE_STEP_KINDS` is compared with the kernel's closed `EVENT_TYPES` + the two synthetic kinds, so a new event type turns the test red instead of shipping invisibly. | `test:tests/test_u21b_pane.py#test_the_step_dispatcher_always_falls_back_to_a_generic_row`；`test:tests/test_u21b_pane.py#test_the_generic_row_renders_the_type_name_itself`；`test:tests/test_u21b_pane.py#test_the_pane_declares_every_step_kind_the_kernel_can_send` | done | spec-derived |
| U21b-S05 | state | Every honest state has its sentence and tests pin them: no runs (「这个 Bot 还没有回合」), `input: null` (「没有输入快照（v14 之前的运行）」, steps still drawn), empty steps, list/get frame errors, disconnected kernel, truncated export (「导出被截断：省略 N 步」). No blank panel anywhere. | `test:tests/test_u21b_pane.py#test_the_honest_states_are_written_down` | done | spec-derived |
| U21b-S06 | interaction | 导出 JSONL turns the frame's `jsonl` **text** into a Blob download named `trajectory-<bot>-<from>-<to>.jsonl` (`all` when the window is unbounded) and revokes the object URL; the page never names a directory and the frame never writes a file. | `test:tests/test_u21b_pane.py#test_the_export_reaches_the_page_as_a_blob_download`；`test:tests/test_u21b_export.py#test_export_writes_nothing_to_disk` | done | spec-derived |
| U21b-S07 | state | The export document is one `header` line, one `run` line per run (carrying that run's input snapshot) and **one line per step** — every line a parseable JSON object with a `kind`; persisted steps keep their `seq`, synthetic ones carry `synthetic: true` with `seq: null`. | `test:tests/test_u21b_export.py#test_export_is_a_header_then_one_line_per_run_and_one_line_per_step` | done | spec-derived |
| U21b-S08 | state | The response is capped at 5 MiB of UTF-8 and **never silently truncated**: the cut lands on a line boundary, `truncated` is true, `omitted.steps` is the true number left out (written + omitted == the run's steps), the text ends with a `{kind:"truncated"}` line, and a `limit` cut reports `omitted.runs: null` (「还有，但没数」) rather than a fabricated zero. | `test:tests/test_u21b_export.py#test_the_export_never_exceeds_the_cap_and_says_what_it_left_out`；`test:tests/test_u21b_export.py#test_more_runs_than_the_limit_is_truncated_with_an_unknown_count` | done | spec-derived |
| U21b-S09 | state | The `ask` row's decision comes from the `approvals` row (attached to the step, not rewritten into `payload`): 已允许/已拒绝 + who + when when it exists, 「还没有决定」 when it does not, and no key at all for a pre-R05 `ask`. | `test:tests/test_u21b_export.py#test_the_ask_step_carries_the_recorded_decision`；`test:tests/test_u21b_export.py#test_an_ask_without_an_approval_id_gets_no_decision_key` | done | spec-derived |
| U21b-S10 | state | Refusals are the contract's own: unknown `botId`, non-numeric/infinite `from`/`to`, an inverted window, and an out-of-range `limit` are all `INVALID_PARAMS` — never a clamped or silently-wrong window. | `test:tests/test_u21b_export.py#test_the_window_refuses_impossible_and_non_numeric_bounds`；`test:tests/test_u21b_export.py#test_the_time_window_is_closed_on_both_ends` | done | spec-derived |
| U21b-S11 | token | The pane's style block (its own `<style>`, `.tr-*` namespace, assembled from `web/assets/trace.py` right after the head) carries **no** hardcoded colour: every colour declaration takes a `:root` token, so both themes work. Collapse/expand is native `<details>` — no second expanded-state store. | `test:tests/test_u21b_pane.py#test_the_pane_style_uses_tokens_not_hardcoded_colours` | done | spec-derived |
| U21b-S12 | state | Model output is untrusted text: the pane uses `textContent` only (no HTML string sinks), and the download's `href` goes through `setAttribute`, so the page still has exactly one **data-driven** `.href` (C05's allowlist). | `test:tests/test_u21b_pane.py#test_the_page_never_builds_html_out_of_model_output`；`test:tests/test_q02_security_review.py#test_g2_a_hostile_origin_url_never_reaches_the_href_sink` | done | spec-derived |

## 24. U24 — refusal ≠ failure, settled cards, env credentials (issue #145)

Appended slice (append-only per §18 rule 1). These three rows are **not** prototype-parity work:
the frozen file has no denied-tool row, no settled-card treatment and no environment-provider row,
and the prototype checklist could not see them because nobody had dogfooded the product far enough
to hit them. The bar is §0.1's, applied to a *refusal*: does the state have a source, does the page
say which of the three things happened, and does a failure look different from a policy decision.
Spec: [U24](issues/U24-denial-visibility.md).

| ID | Surface | What must be true | Proof | Status | Flag |
|---|---|---|---|---|---|
| U24-S01 | view | **A denied call is its own row.** The kernel emits no `tool.started` for a refused call (R05 D7), so the row is materialised when `tool.done` arrives; it reads 「审批策略拒绝」 in the warning tone, never 「失败」 in red, and the three terminal outcomes (`denied` / `error` / `cancelled`) are three different kinds, sentences and colours. A run that ends `cancelled`/`interrupted`/`failed` never leaves a row spinning: the open row takes the run's terminal state. | `dom:u02_chat.mjs#U24-S01`；`test:tests/test_u24_denial_visibility.py#test_a_denied_call_draws_its_own_row`；`test:tests/test_u24_denial_visibility.py#test_the_three_tool_outcomes_are_three_kinds`；`test:tests/test_u24_denial_visibility.py#test_a_terminal_run_never_leaves_a_row_spinning` | done | spec-derived |
| U24-S02 | state | The denied row says **which** approval mode refused it and what to do about it (「从不询问」/「自动」/「询问」 each get their own sentence), derived from the Bot's `approvalMode` — the same column the run's policy is built from. An unknown mode gets the generic sentence and **no** mode name: unknown is not 「询问」. | `dom:u02_chat.mjs#U24-S02`；`test:tests/test_u24_denial_visibility.py#test_the_denial_row_names_the_mode_and_a_hint`；`test:tests/test_u24_denial_visibility.py#test_a_refusal_is_rendered_as_a_note_not_as_a_bare_chip` | done | spec-derived |
| U24-S03 | view | **A settled approval is one line, and only then.** `approval.resolved` or an expired run collapses the card to `tag · tool · decision/reason · when` in an expandable `<button>`; the original body moves into the collapsed `.cbody` (nothing is deleted — a tombstone is information) and the live card is untouched. A card that settles from a **replay** says 已失效 + the reason and never claims a decision it cannot know (the resolved event is not persisted). | `dom:u02_chat.mjs#U24-S03`；`test:tests/test_u24_denial_visibility.py#test_settled_cards_collapse_and_live_cards_do_not`；`test:tests/test_u24_denial_visibility.py#test_a_replayed_card_never_claims_a_decision_it_does_not_have` | done | spec-derived |
| U24-S04 | view | 设置 → 模型 is truthful about the environment level: `provider.list` grows a read-only `environment` projection (never a `providers` row, never a DB write) and the pane draws one 环境变量 row (只读 tag, model · protocol · host) with the D08 D5 precedence in its note. 「还没有模型提供商」 survives **only** when neither a registered row nor an env credential exists, and then it names the env variables as the other way in. The Bot panel's 模型 row takes the same third level. | `dom:u11_model_panel.mjs#U24-S04`；`test:tests/test_u24_denial_visibility.py#test_the_model_pane_draws_the_environment_row_and_keeps_the_honest_empty_state`；`test:tests/test_u24_denial_visibility.py#test_provider_list_carries_the_environment_and_adds_no_row` | done | spec-derived |
| U24-S05 | state | **No key crosses the frame.** `environment` carries `keyPresent` (boolean) and `keySource`/`names` (variable **names**) only; `host` is `host[:port]` so a `POSTEL_BASE_URL` with `user:password@` cannot reach the page (C05's rule); the page has no code path that reads a key out of that frame. The payload, the page text and the kernel log are all asserted to be free of the secret. | `dom:u11_model_panel.mjs#U24-S05`；`test:tests/test_u24_denial_visibility.py#test_environment_projection_names_the_host_and_never_the_key`；`test:tests/test_u24_denial_visibility.py#test_the_page_never_reads_a_key_out_of_the_environment_frame` | done | spec-derived |

## 25. U30 — 检查更新: real opt-in button, three honest states (issue #167)

Appended slice (append-only per §18 rule 1). The frozen prototype draws only a disabled
「已是最新」 button with the copy 「自动更新属于 M5。」 — a dead control pointing at a closed
milestone, and a claim nobody checked. U30 removes it: the pane now has a real 「检查更新」 button
that asks `app.update.check` exactly once per click and reports 「有新版 x.y.z」 + the documented
upgrade command, 「已是最新」 only after a confirmed well-formed answer, and 「查不到：…」 for
offline / timeout / blocked / HTTP error / malformed. Spec:
[U30](issues/U30-check-update.md).

| ID | Surface | What must be true | Proof | Status | Flag |
|---|---|---|---|---|---|
| U30-S01 | view | 设置 → 更新 is alive: `#st-version` is the meta-only version (no stale ` · M4`), 发布源 `PyPI · postel-studio`, and `#st-update-check` (`data-wired="update"`, enabled, Tab-reachable) is the only trigger. Clicking it once sends one `app.update.check` and the result (`#st-update-result`, `role=status`, `data-state`) is one of: 「有新版 x.y.z」 + the visible `#st-update-command` (`uv tool install --upgrade postel-studio`, not run), 「已是最新」 (command hidden), or 「查不到：…」 (command hidden). The initial pane never says 「已是最新」 and the pane has no `M5` text or tag. | `dom:u07_settings.mjs#U30-S01`；`test:tests/test_u30_update_check.py#test_the_update_pane_is_the_real_control_and_has_no_m5_left`；`test:tests/test_u30_update_check.py#test_the_shipped_update_script_is_opt_in_one_request_per_click_and_truthful` | done | spec-derived |
| U30-S02 | state | The three answers are truthful and distinguishable: only a well-formed answer whose SemVer `latest <= current` may say 「已是最新」; `offline` / `timeout` / `blocked` / `http-error` / `malformed` all answer `state: "unknown"` with their reason and the page says 「查不到」 (never 「已是最新」). A frame error or a disconnected kernel also says 「查不到」. The kernel logs only scheme/host/path, never a URL query string, fragment or userinfo. | `test:tests/test_u30_update_check.py#test_a_fetch_failure_is_unknown_with_its_reason_and_never_claims_to_be_current`；`test:tests/test_u30_update_check.py#test_semver_precedence_decides_whether_an_update_is_available`；`test:tests/test_u30_update_check.py#test_the_shipped_update_script_is_opt_in_one_request_per_click_and_truthful`；`test:tests/test_u30_update_check.py#test_the_log_never_contains_a_query_string_fragment_or_userinfo` | done | spec-derived |
| U30-S03 | interaction | The network is opt-in: nothing is sent on page load, opening settings, or switching to the update pane; one click = one frame = one HTTPS GET (in-flight button disabled + module guard drops a second call/render); no timer/polling/retry; no auto-install; an unknown frame payload or missing command still renders 「查不到」 and re-enables the button. The upgrade hint is the literal command from the upgrade guide; PyPI is the one source of truth; `POSTEL_UPDATE_URL` is a kernel-process-only override. | `test:tests/test_u30_update_check.py#test_the_kernel_never_checks_until_the_frame_arrives_and_then_once_per_call`；`test:tests/test_u30_update_check.py#test_one_check_is_one_fetcher_call_and_constructing_the_service_calls_none`；`test:tests/test_u30_update_check.py#test_the_page_has_one_opt_in_call_site_and_no_timer`；`test:tests/test_u30_update_check.py#test_the_real_http_fetcher_turns_every_malformed_answer_into_malformed` | done | spec-derived |
## 26. U28 — custom approval rules in 设置 → 审批 (issue #167)

Appended slice (append-only per §18 rule 1). The frozen prototype has no rule editor — only a dead
`添加规则` button — so these rows are `spec-derived`: the pane must really add and delete a rule,
the kernel must refuse a bad rule instead of ignoring it, and the **next run** must obey the rule.
Spec: [U28](issues/U28-custom-approval-rules.md).

| ID | Surface | What must be true | Proof | Status | Flag |
|---|---|---|---|---|---|
| U28-S01 | interaction | **Adding a rule is real.** The 审批 pane's `添加` (no longer `disabled`, no `M5`) opens `#st-rule-form`; one effect (`拒绝`/`询问`/`允许`) plus one matcher kind (`工具名`/`工具类别`/`路径通配`/`命令正则`) and a value save as one rule. A new `.st-rule-row` appears with the effect tag and matcher text (`允许` · `路径 = docs/**`), the form closes, the empty state hides, and `settings.json` carries the same object in `approvalRules`. Every new control is `data-wired="approval"`. | `dom:u07_settings.mjs#U28-S01`；`test:tests/test_u28_approval_rules.py#test_page_approval_pane_has_the_rule_editor` | done | spec-derived |
| U28-S02 | interaction | **A bad rule is refused, loudly.** Submitting a rule the validator rejects (the browser lane uses an unclosed `commandPattern` regex) shows `保存失败：…` in `#st-note`, writes nothing to `settings.json`, leaves the existing rows untouched and keeps the form open with the user's value. Server-side, every schema violation is `INVALID_PARAMS` with an index/field message; a malformed persisted `approvalRules` is `approvalRulesError` on `settings.get` (never "no rules"), and an unrelated `settings.set` is refused until the value is fixed or cleared with `[]`. | `dom:u07_settings.mjs#U28-S02`；`test:tests/test_u28_approval_rules.py#test_settings_approval_rules_round_trip_and_strict_writes`；`test:tests/test_u28_approval_rules.py#test_settings_set_frame_rejects_bad_rules_and_persists_good_ones`；`test:tests/test_u28_approval_rules.py#test_a_malformed_persisted_rule_is_an_explicit_error` | done | spec-derived |
| U28-S03 | interaction | **Deleting a rule is real.** The row's `删除` sends the whole next array (`settings.set {approvalRules: []}`), the row disappears, the empty state returns and `settings.json` reads `approvalRules: []` again. No optimistic row is left behind when the save fails. | `dom:u07_settings.mjs#U28-S03`；`test:tests/test_u28_approval_rules.py#test_settings_approval_rules_round_trip_and_strict_writes` | done | spec-derived |
| U28-S04 | state | **The next run obeys the rules, and the built-ins stay the floor.** `api/app.py` reads `settings.json` through `SettingsStore.read()` once per run build (both `NativeRunFactory.build` and `NativeSession._drive`), so a rule added in settings applies to the next run on the same process — no restart. `L0` ladder denials, dangerous commands, escaping paths and the network floor are never opened by a custom `allow`; custom `deny`/`ask` tighten built-in allows; an explicit `commandPattern` allow is the only custom form that opens egress. Protected paths stay the repository integration gate's (`PROTECTED_PATH_TOUCHED`) — approval rules cannot change the final-diff gate. | `test:tests/test_u28_approval_rules.py#test_the_next_run_uses_the_rule_added_in_settings`；`test:tests/test_u28_approval_rules.py#test_the_task_path_native_session_reads_the_rules_per_run`；`test:tests/test_u28_approval_rules.py#test_custom_rules_precedence_document`；`test:tests/test_u28_approval_rules.py#test_a_dangerous_command_and_the_network_floor_survive_custom_allow`；`test:tests/test_u28_approval_rules.py#test_protected_paths_stay_with_the_integration_gate`；`test:tests/test_u28_approval_rules.py#test_a_bad_persisted_rule_stops_the_next_run_explicitly` | done | spec-derived |

## 27. U27 — local account + checkout limit (issue #167)

Appended slice (append-only per §18 rule 1). These two rows are **spec-derived**: the frozen
prototype has a dead `编辑` button (本机身份) and a `checkout 上限 2 个` label with an `M5` chip, no
editor and no real setting. U27 turns both into real controls without inventing a second store or
a new error code; the global cap is consumed at the one worktree mint point in the provider. Spec:
[U27](issues/U27-local-account-checkout-cap.md).

| ID | Surface | What must be true | Proof | Status | Flag |
|---|---|---|---|---|---|
| U27-S01 | interaction | **本机身份 is editable, and the server is the only store.** The 通用 pane's `编辑` button (`#st-identity-edit`, no `disabled`, no `M5` chip) opens an inline editor with a name input (`#st-identity-name`, maxlength 32), a real colour input (`#st-identity-color`) and 保存 / 取消. 保存 writes one `settings.set {localIdentity:{name,color}}`; `#st-identity` then reads `<name> · 仅本机回环，没有远端账户。` and `#st-identity-dot` carries the saved colour; a page reload re-reads both from `settings.get` (no localStorage). Invalid input is refused by the kernel with `INVALID_PARAMS` and a message naming the field; the editor keeps the draft and shows the server sentence. | `dom:u07_settings.mjs#U27-identity`；`test:tests/test_u27_local_account_checkout_cap.py#test_page_identity_and_checkout_limit_are_real_controls`；`test:tests/test_u27_local_account_checkout_cap.py#test_frames_round_trip_and_survive_a_kernel_restart` | done | spec-derived |
| U27-S02 | interaction | **checkout 上限 is a true setting consumed by allocation.** The 工作区 pane's `M5` tag becomes `#st-checkout-limit` (`type="number"`, 1–64) + `#st-checkout-limit-save`; the input shows `settings.get.checkoutLimit` (default 8) and 保存 writes `settings.set {checkoutLimit}` (integer, 1–64; refused, never clamped, with the range in the server sentence shown in `#st-note` and the input rolled back). A live count at or above the limit makes the next `worktree.acquire` / `worktree.create` / fix checkout mint fail with `WORKTREE_LIMIT` whose message names the limit, before any directory, git entry or row is written; reuse is allowed; raising the limit applies to the next allocation without a restart; lowering it never deletes an existing checkout. | `dom:u07_settings.mjs#U27-checkout-cap`；`test:tests/test_u27_local_account_checkout_cap.py#test_checkout_cap_blocks_new_allocations_over_real_frames`；`test:tests/test_u27_local_account_checkout_cap.py#test_provider_checkout_limit_refuses_the_mint_before_any_write` | done | spec-derived |
## 28. U26 — 导出 / 导入：可校验的状态包 (issue #167)

Appended slice (append-only per §18 rule 1). The data row was the last settings `M5` control whose
surface could be built from shipped facts: D05 already owns the manifest, the per-file sha256 and
the verifier, so U26 only adds the single-file container (`bundle.export`), a structured preflight
(`bundle.import.inspect`) and a staged write (`bundle.import`). Nothing here is drawn in the frozen
prototype, so every row is `spec-derived`. Spec: [U26](issues/U26-data-bundle.md); contract:
[07 §4.14.11](07-api-contract.md).

| ID | Surface | What must be true | Proof | Status | Flag |
|---|---|---|---|---|---|
| U26-S01 | interaction | 设置 → 通用 → 数据 is a real section: `#st-data-export` / `#st-data-import` (buttons) and `#st-data-export-path` / `#st-data-import-path` (inputs) all carry `data-wired="bundle"`, plus a live `#st-data-note[role=status]`. The old `M5` tag and `本地数据打包与恢复，M5 落地。` are gone, the `st-tag m5` count drops by one, and the block never uses `toast`. | `dom:u07_settings.mjs#U26-S01`；`test:tests/test_u26_data_bundle.py#test_the_settings_data_section_is_wired_to_the_frames` | done | spec-derived |
| U26-S02 | interaction | Clicking 导出数据 calls `bundle.export` and really writes a non-empty `.postelbundle`: the note names the path, file count, bytes, sha256 prefix and says 不含 vault、密钥、日志与锁; the default destination is the sibling `<state-root>.bundles/` and an existing destination is a `BUNDLE_CONFLICT` (never overwritten). The archive holds exactly `manifest.json` + the D05 payload set, with `size`/`sha256` for every file; vault / keys / logs / lock / `.vN.bak` never enter it. | `dom:u07_settings.mjs#U26-S02`；`test:tests/test_u26_data_bundle.py#test_export_writes_a_verifiable_bundle_with_a_manifest`；`test:tests/test_u26_data_bundle.py#test_export_never_carries_the_vault_or_a_secret`；`test:tests/test_u26_data_bundle.py#test_export_destination_rules` | done | spec-derived |
| U26-S03 | state | 导入 always preflights first: `bundle.import.inspect` answers `valid` / `code` / `reason` / `conflicts` / `needsConfirm` as data, and a bad archive (traversal, absolute, backslash, duplicate, directory, symlink, unknown extra entry, tampered/missing payload, corrupt DB, newer format/schema, size caps) is refused with **zero bytes written** to the state root or `.imports`. On a conflict the page stops after the first click, lists the files and asks for a second click — nothing is staged before that confirmation. | `dom:u07_settings.mjs#U26-S03`；`dom:u07_settings.mjs#U26-S05`；`test:tests/test_u26_data_bundle.py#test_inspect_reports_a_valid_bundle_and_conflicts`；`test:tests/test_u26_data_bundle.py#test_inspect_reports_invalid_bundles_as_data`；`test:tests/test_u26_data_bundle.py#test_archive_attacks_are_refused_before_anything_is_written`；`test:tests/test_u26_data_bundle.py#test_zip_bomb_and_size_caps_are_refused` | done | spec-derived |
| U26-S04 | interaction | After the explicit confirmation `bundle.import` stages a real D05 backup directory under the sibling `<state-root>.imports/<stamp>/` (manifest last, collision `-2`, failure removes only its own dir) and the note shows 已校验并暂存 + the exact `postel-studio restore "<staged>" --force` command, saying to stop the kernel first. The state root is never hot-swapped; the unchanged `restore_backup` applies the staged dir and moves the old payload files aside. | `dom:u07_settings.mjs#U26-S04`；`test:tests/test_u26_data_bundle.py#test_import_requires_confirmation_and_stages_a_restorable_backup`；`test:tests/test_u26_data_bundle.py#test_a_staged_import_restores_through_the_unchanged_cli_path`；`test:tests/test_u26_data_bundle.py#test_staging_collisions_get_a_suffix` | done | spec-derived |
| U26-S05 | state | Every frame is in `07 §4.14.11`, routed through `gateway.Providers` with the three handlers and covered by `protocol_cases`; the four new codes are in `07 §1.3` + `errors.ERROR_TEXT`; a refused import of any class leaves the state root byte-identical with no `.imports`; reverse injections U26 #1–#4 (in `tests/reverse_checks/protocol.py`) turn the named tests red. | `test:tests/test_u26_data_bundle.py#test_frames_are_registered_and_documented`；`test:tests/test_u26_data_bundle.py#test_a_refused_import_writes_zero_bytes` | done | spec-derived |

## 29. U29 — streaming replies and click-to-load network images (issue #167)

Appended slice (append-only per §18 rule 1). The frozen prototype draws the two 聊天 switches but has
no notion of a streaming-off mode or of an image placeholder, so these four rows are
**spec-derived**. Spec: [U29](issues/U29-chat-prefs.md).

| ID | Surface | What must be true | Proof | Status | Flag |
|---|---|---|---|---|---|
| U29-S01 | state | 流式回复 is a real switch (`chatPreferences.streamReplies`, default on, `#st-stream-replies`). Off: an assistant answer paints nothing until `thread.message.done`; then the complete message appears once (no half-answer bubble, no partial text ever observed); on: deltas still paint and the done body replaces them. The choice persists across reload and the server writes `data-chat-stream` on `<html>`. | `dom:u29_chat_prefs.mjs#U29-S01`; `test:tests/test_u29_chat_prefs.py#test_stream_off_paints_nothing_until_done` | done | spec-derived |
| U29-S02 | view | 自动加载网络图片 (`chatPreferences.autoLoadImages`, default off, `#st-auto-load-images`): with it off, Markdown `![alt](https://host/x.png)` renders an inert placeholder showing the host, alt and 「网络图片已关闭」 — no `<img>` and no request. Turning the switch on makes existing and new placeholders click-to-load without a reload; the choice persists. | `dom:u29_chat_prefs.mjs#U29-S02`; `test:tests/test_u29_chat_prefs.py#test_images_off_show_a_placeholder_and_never_an_img` | done | spec-derived |
| U29-S03 | interaction | With the switch on, an https public image is a button showing its host + 「点击加载图片」 and nothing is requested until the click. One click makes exactly one request for the normalised https URL and, on load, one `<img referrerpolicy="no-referrer">`; a failed load shows 「图片加载失败」 and no broken-image icon. | `dom:u29_chat_prefs.mjs#U29-S03`; `test:tests/test_u29_chat_prefs.py#test_images_on_show_host_and_load_only_after_a_click`; `test:tests/test_u29_chat_prefs.py#test_a_failed_image_becomes_a_text_placeholder_not_a_broken_icon` | done | spec-derived |
| U29-S04 | token | Whatever the switch says, `data:`, `javascript:`, `http:`, protocol-relative, userinfo, backslash/control-character, `localhost` / `.local` / single-label names and every loopback / private / link-local / CGNAT / reserved IPv4 (decimal, hex, octal, integer spellings) or IPv6 outside global unicast (incl. `[::1]`, ULA, link-local, IPv4-mapped) are `blocked` text placeholders: never an `<img>`, never a request. | `dom:u29_chat_prefs.mjs#U29-S04`; `test:tests/test_u29_chat_prefs.py#test_image_urls_that_are_not_public_https_are_refused`; `test:tests/test_u29_chat_prefs.py#test_unsafe_image_urls_are_blocked_even_when_images_are_on` | done | spec-derived |
