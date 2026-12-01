# U01c · Rail completeness — the 24 drawn-but-missing rail rows, three measured defects, the shared token/motion harness

- **Milestone** M4 · **Slice** U01c (the gap U00b's backfill exposed) · **Depends on** U01a (rail
  shell), U01b (dialogs, `+` menu, footer source), U02 (real run state), U07 (settings modal, footer)
- **Timeline**: tree `tree-92eb356242ea5b26`, task `task-48`
- **Docs + one page string + acceptance scripts.** No new HTTP route, no bundler, no new dependency.
- **Gate**: [`22-ui-parity-checklist.md`](../22-ui-parity-checklist.md) §5 (U01a) rows
  `S03 S06 S07 S08 S09 S10 S11 S12 S19 S22 S24 S27 S28 S29 S31 S32` and tokens
  `T02 T03 T04 T06 T07`; §1 counts recomputed; `node tools/acceptance/u00_coverage.mjs` green.

## 0. Why this slice exists

U00b measured the rail against the frozen prototype and found **24 rows `todo` for one of two
reasons**: (a) the prototype draws a surface the page never built (per-section `+`, status dot,
timestamp, `.cnt` pill, search/notification affordances, deep links), or (b) the CSS already ships
but **no artefact asserts it** (`u_tokens.mjs` / `u_motion.mjs` — the shared computed-style harness
U09 owns — does not exist). Three of those rows are not "missing feature" but **measured defects**:
hover snaps instead of animating, section labels render `BOTS`, and the type tokens are undefined.

This slice closes the rows it can prove and says out loud which ones it deliberately leaves
(`S05`, `S21`, `S23` — see §6), so the gate stays red where it should be red.

## 1. Row-by-row mapping

`done` = a shipped artefact named in the row's Proof cell now asserts the checkable core.
`n/a` = the prototype has nothing to copy; the reason is written down (and lands in the row's Flag
cell, which is what `u00_coverage.mjs#row-shape` requires).

| Row | Claim (short) | Before | After | Artefact |
|---|---|---|---|---|
| U01a-S03 | Bots / 群聊 headers carry a trailing `+` (`#new-bot`, `#new-group-inline`), 仓库 has none; both `<button>` with `title`, `#new-bot` also `aria-label` | todo — no per-section `+`; only the global `#new-menu` | done | `dom:u01c_rail.mjs#section-adds` (each `+` opens the matching U01b dialog) + `test:tests/test_u01c_rail.py#test_page_has_per_section_create_buttons` |
| U01a-S06 | `.cbot` anatomy: blob 32×32, name 13.5/19/500, snippet 11.5/16 muted, right column time 10.5 faint + dot 7px | todo — dot/time deliberately omitted (U01a I1) | done | `css:u_tokens.mjs#cbot-anatomy`（行解剖另由 `dom:u01c_rail.mjs#row-anatomy` 证） |
| U01a-S07 | dot colours: `run`→`--rk-working`, `wait`→`--rk-warning`, `idle`→`--rk-faint`; never colour-only | todo — no dot in the rail at all | done | `dom:u01c_rail.mjs#status-dots` (real run: `run` → `idle`) + `css:u_tokens.mjs#status-dot-colours` |
| U01a-S08 | group row stacks two 24×24 avatars at `(0,0)` / `(14,8)` inside 40×32 | todo — CSS ships, nothing asserts it | done | `css:u_tokens.mjs#group-avatars` |
| U01a-S09 | repo row `.cnt` pill when the repo has pending items, none when 0 | todo — omitted (U01a I2, `repo.list` has no count) | done | `dom:u01c_rail.mjs#repo-count` — count from real `candidate.list` |
| U01a-S10 | footer: 26px user chip + `连接应用` 28px pill + settings button, top border `--border`, pinned | todo — no footer in the page (U07 shipped it after the row was written) | done | `dom:u01c_rail.mjs#rail-foot` (settings opens U07's modal) |
| U01a-S11 | top row: search, notifications, `+` in that order, 32×32 circular `.crail-ibtn` with `title` | todo — top row was brand + one `+` | done | `dom:u01c_rail.mjs#rail-top` + `dom:u01c_rail.mjs#rail-search` |
| U01a-S12 | only the middle scrolls; top and footer stay at 1280×800 and 1440×900 | todo — app shot only, no prototype-paired diff | done | `shot:u01c/parity/1440x900/dark/rail` (+ `1280x800`, `light`) |
| U01a-S19 | one honest empty state per section, each offering its create action | todo — copies exist, no action offered | done | `dom:u01c_rail.mjs#empty-sections` |
| U01a-S22 | selection survives reload and re-selects; URL reflects it | todo | **n/a** | the frozen prototype has **no** rail-selection deep link: its only URL state is `?rail=collapsed` (`P:2068`), `?side=hidden` (`P:2362`), `?theme=` (`P:2088`), `?settings=1` (`P:2091`), `?newbot=1` (`P:2273`) and `?page=<repo tab>` (`P:2422`) — none names a bot/group/repo, so there is no state to copy and inventing one would be a deviation, not parity. Evidence: `test:tests/test_u01c_rail.py#test_page_declares_no_rail_deep_link` (the page invents no `?bot=`/`?group=`/`?repo=` and no `history.pushState`) |
| U01a-S24 | every row a `<button>`; Tab order = DOM order; no `tabindex>0` | todo — no script walked the order, and the footer step did not exist | done | `dom:u01c_rail.mjs#tab-order` |
| U01a-S27 | icon-only buttons expose an accessible name | todo — three of the four surfaces did not exist | done | `dom:u01c_rail.mjs#accessible-names` |
| U01a-S28 | row hover background transitions `140ms ease` | todo — **no** `transition:background`, so hover snapped (defect F2) | done | `css:u_motion.mjs#row-hover` |
| U01a-S29 | `.crail-ibtn:active` `.92` over 140ms; `.chat-float:active` `.94` over 150ms | todo — declarations ship, nothing asserted | done | `css:u_motion.mjs#press-scale` |
| U01a-S31 | `prefers-reduced-motion: reduce` collapses motion to `.01ms`, state still changes | todo — rule ships, nothing exercised the rail under `reduce` | done | `css:u_motion.mjs#reduced-motion` |
| U01a-S32 | both themes render the rail; light keeps ≥4.5:1 for 11px labels and 10.5px timestamps | todo — contrast measured on M3 panels only; timestamps did not exist | done | `css:u_tokens.mjs#rail-contrast` (measured, both themes) |
| U01a-T02 | row radius 12 / padding 8 / gap 10; list gap 2; folder header 8 / `6px 8px` | todo — values ship, nothing reads them | done | `css:u_tokens.mjs#rail-radii` |
| U01a-T03 | blob geometry + eyes `3.5×5.5px` + `.sh1`–`.sh10` | todo — no geometry assertion | done | `css:u_tokens.mjs#blob-avatar` |
| U01a-T04 | label 11/600/.05em; name 13.5/19/500; snippet 11.5/16; time 10.5 | todo — no assertion; time element did not exist | done | `css:u_tokens.mjs#rail-type` |
| U01a-T06 | `--font` / `--cjk` / `--mono` defined and used; no page falls back to a different family | todo — **none of the three was defined**; `body` used a literal stack (defect F4) | done | `css:u_tokens.mjs#font-stack` |
| U01a-T07 | control states: `.btn`, `.rkb-pillbtn`, `.st-btn`, `#rkb-send:disabled` | todo — two of the four did not exist in the page | done | `css:u_tokens.mjs#button-states`（`.btn` 由 U04 的仓库视图引入，harness 连同 `var(--r-md)` 一起按原型验） |

Rows deliberately **not** flipped (they are in the same 24 but are not this slice's scope, and the
gate must stay honest):

| Row | Why not |
|---|---|
| U01a-S05 | `bot.create` still has no `folderId`; the "create into a folder" half is unreachable until D04 adds it (`S05` stays `todo`, half proven by `u01b_shell.mjs#S02`). |
| U01a-S21 | contradicts the shipped clear-on-disconnect behaviour on purpose; §8 Q1 of the U00b report is still unruled. |
| U01a-S23 | Q2 (collapsible 64px rail) is still unruled; §17 Q2 of the checklist remains open. |

## 2. The three measured defects (before → after)

Measurements are taken by the two new harnesses against the **served page** in real Chrome, before
the fix and after it, on this branch. "Before" numbers are from the run archived in §7.

### F2 · row hover snaps instead of animating (U01a-S28)

| | measured |
|---|---|
| before | `.cbot` computed `transition-duration: 0s` (no `transition` in the `.cbot,.cgroup,.crepo` rule) → hover is a hard cut; prototype declares `transition:background .14s ease` (`P:998`) |
| after | `.cbot/.cgroup/.crepo` computed `transition-property: background`, `transition-duration: 0.14s`, `transition-timing-function: ease` (`u_motion.mjs#row-hover`) |

### F3 · section labels render `BOTS` (U01a-S02 weaker clause)

| | measured |
|---|---|
| before | `.crail-sec` computed `text-transform: uppercase`, rendered `innerText` `BOTS` vs `textContent` `Bots`; the prototype has no `text-transform` (`P:863`) |
| after | computed `text-transform: none`, `innerText === textContent === "Bots"` (`u_tokens.mjs#rail-type`) |

### F4 · the type tokens are undefined (U01a-T06)

| | measured |
|---|---|
| before | `getComputedStyle(document.documentElement).getPropertyValue("--font")` → `""`, same for `--cjk` / `--mono`; `body` font-family is a literal stack that is **not** either stack |
| after | `--font: -apple-system,BlinkMacSystemFont,"Segoe UI","Noto Sans",Helvetica,Arial,sans-serif`, `--cjk: "Noto Sans SC",var(--font)`, `--mono: ui-monospace,SFMono-Regular,"SF Mono",Menlo,Consolas,monospace` — byte-identical to the prototype's `:root` (`P:11–13`); `body` computes to the `--font` family list, ids/`code` compute to `--mono` |

### S32 · rail contrast, measured both themes (not a defect, a missing measurement)

| surface | dark | light |
|---|---|---|
| `.crail-sec` 11px labels (`--muted`) | 6.26:1 | 6.11:1 |
| `.cbot .t` 10.5px timestamps (`--muted-2`) | 8.85:1 | 7.56:1 |

All four are ≥ 4.5:1. For reference the prototype's own values are 8.04:1 (dark `--fg-muted`
`#F5F5F5A8` on `#0A0A0A`) and 5.83:1 (light `#1C1C1CAD` on `#FFFFFF`) — our palette is *less*
contrasted than the prototype on the label and *more* on the timestamp, which is what "≥4.5:1"
needs to catch; the harness computes the ratio from the live computed colours, not from this table.

## 3. What is built

1. **Rail top row** (`.crail-top`) replaces U01a's brand block: right-aligned search,
   notifications, `+`, each `32px` circular `.crail-ibtn` with `title` **and** `aria-label`
   (S11, S27). The brand block was U01a's stand-in chrome; the prototype has none there.
2. **Search really filters** (S11): the button toggles an inline `.crail-search` input; typing
   filters every `.cbot` / `.cgroup` / `.crepo` by name + snippet, sets `#rail[data-filtering="1"]`,
   and each section shows an honest `.rail-nomatch` line ("没有匹配的 …") instead of pretending to
   be empty. Escape clears and closes. The filter never lies about state: `data-state` is untouched.
3. **Notifications are a real count or an honest empty** (S11): the badge is the number of
   `local_only` candidates across the bound repos (`candidate.list {repoId, reviewState:"local_only"}`,
   one request per repo — the frame has no global form). No rows ⇒ no badge and the popover says
   "没有待审变更". Clicking a row selects that repo.
4. **Per-section `+`** (S03): `#new-bot` → U01b's new-Bot dialog, `#new-group-inline` → its group
   dialog; 仓库 has none, exactly like the prototype.
5. **Status dot + timestamp from real state** (S06/S07, Q22): for each bot the rail reads the
   bot's newest thread (`thread.list {kind:"bot", botId}`) and its session (`session.get
   {threadId}`), plus `task.latest {botId}` for dispatched tasks. Mapping, in this order:
   session `active` → `run`; task `running` → `run`; task `queued` → `wait`; otherwise `idle`.
   **No branch reads the bot's name** — that is the prototype's own bug (`selectRailBot`,
   `P:2390`) and the reverse injection in §5 pins it. Timestamps are the thread's `lastMessageAt`
   rendered with the page's existing relative-time helper; a bot with no thread gets no time text
   (`title` explains why) rather than an invented clock.
6. **`.cnt` on repo rows** (S09): pending count from the same `candidate.list` read as the badge;
   hidden when 0.
7. **Footer proven** (S10): the U07 footer already ships; this slice adds the acceptance that
   `#open-settings` really opens U07's modal and that the footer does not scroll with the body.
8. **Empty states offer their action** (S19): each `.rail-empty` gains a button wired to the same
   dialog as its section `+`.
9. **Type tokens** (T06): `--font` / `--cjk` / `--mono` defined with the prototype's exact values,
   `body` uses `--cjk`, `body.shell` overrides to `--font` (the prototype does exactly this at
   `P:46` / `P:618`), and every literal `ui-monospace, "SF Mono", …` in the page becomes `--mono`.
10. **Row hover transition** (S28) and **no uppercase** (F3).

## 4. The two shared harnesses (and how they can fail)

| script | what it asserts | can it fail? |
|---|---|---|
| `tools/acceptance/u_tokens.mjs` | computed CSS of the shipped page against **values parsed out of the frozen prototype**: `#cbot-anatomy`, `#group-avatars`, `#rail-radii`, `#blob-avatar`, `#rail-type`, `#font-stack`, `#button-states`, `#rail-contrast`, `#status-dot-colours` | yes — `--self-test` re-runs every check with one seeded wrong value per check (a CSS override injected into the live page) and requires the matching check to go red |
| `tools/acceptance/u_motion.mjs` | transition duration/easing values from the same parse: `#row-hover`, `#press-scale`, `#reduced-motion` | yes — `--self-test` seeds `transition:none`, `scale(.5)` and a `reduce` override, and requires red |

Both SKIP (exit 0, printed reason) when Chrome/puppeteer-core is absent, like every script in
`tools/acceptance/`. Both print `CHECK ✓/✗` and `SEED ✓/✗`; exit 1 if any check is red **or** a
seeded wrong value is not caught.

The oracle is the prototype file, not a hard-coded copy: a helper parses the frozen `<style>` block
for a selector and returns its declarations, so "the prototype says 140ms" and "the page computes
140ms" are compared directly. Where the page's token names differ from the prototype's (`--line` vs
`--border`, `--muted` vs `--fg-muted`), the harness compares the **resolved** values (computed
colour / length), not the token names — that is the only comparison that can be wrong in a way users
can see.

## 4b. One test outside this slice had to change (`tests/test_u01b_shell.py`)

`U01a-S29` requires `.chat-float:active` to scale to `.94` **over 150 ms**, and `u_motion.mjs` now
measures exactly that against the prototype's declaration (`P:999–1002`). The shipped page got the
press-scale shape from `.side-toggle:active` (U01b's ruling: the prototype's `#side-toggle` id rule
is dead, so the page hangs it on the class), but U01b's transition had `color/background .12s` —
the `.rkb-icobtn` value — so the button changed colour in 120 ms and scaled in 150 ms. That is a
measurable fidelity defect, so U01c sets all three to the prototype's `.15s`. U01b's page-contract
test asserts that exact declaration string, so it moves with it:

- `tests/test_u01b_shell.py`: `.side-toggle { transition: color .12s ease, background .12s ease,
  transform .15s ease; }` → `… color .15s ease, background .15s ease, transform .15s ease; }`
  (one line + a comment pointing at `P:999` and U01a-S29).

Nothing else in that file changed: the assertion's *shape* is untouched, only the value the
prototype actually declares.

## 5. Reverse injections (append-only, `tests/test_reverse_checks.py`)

| # | injected defect | target test | why it must go red |
|---|---|---|---|
| U01c #1 | status dot derived from the **bot name** (the prototype's own bug) | `test_rail_status_dot_comes_from_frame_state` | Q22: "Builder" must never be `run` because of its name |
| U01c #2 | `--font` / `--cjk` / `--mono` removed from `:root` | `test_page_defines_the_type_scale_tokens` | T06: an undefined token silently falls back to a different family |

Both are single-line text replacements in `src/postel_studio/web/assets.py`, run against a copy of
the tree in a subprocess (`tests/test_reverse_checks.py`'s existing mechanism), so the real file is
never modified.

## 6. Decisions

- **D1 · The prototype's name-derived status is a bug, not a baseline.** Q22 already ruled the
  product must read run state; the rail dot therefore has no `wait` state for "reviewer" bots and
  does not reuse the prototype's `data-switch` strings.
- **D2 · No `.cnt` without a frame.** The prototype's `2` is fixture data; ours comes from
  `candidate.list`. A repo whose read fails shows no pill (an unknown count is not zero) and the
  notification popover says the read failed instead of "0 待审".
- **D3 · Search filters the DOM, it does not re-query.** All three lists are already in memory; a
  filter that re-issued frames would add a second truth. `data-state` keeps owning empty/loading/
  error; filtering is a separate attribute so the two axes cannot disagree.
- **D4 · `S22` is `n/a`, not "implement a new deep link".** The prototype has no bot/group/repo
  URL state; the only rail URL state is `?rail=collapsed`, which belongs to the dormant collapse
  feature (`S23`, Q2) — not to selection.
- **D5 · The brand block goes.** The prototype's rail has no brand; keeping it would make S11's
  "top row is search/notification/+" impossible. The page title still names the product.

## 7. Executable evidence

### 7.1 Browser acceptance — `node tools/acceptance/u01c_rail.mjs`

**36 `CHECK`, 0 failed**（真 Chrome 157 + 真内核 + 真 provider stub）。每条检查的锚点与清单里的
`dom:` 引用一一对应：`rail-top` / `accessible-names` / `section-adds` / `row-anatomy` /
`status-dots` / `live-run` / `timestamps` / `repo-count` / `notifications` / `rail-search` /
`rail-foot` / `scroll-contained` / `tab-order` / `empty-sections` / `parity`。

关键证据（原样摘录）：

```
C05 status-dots builder=run（会话 active）/ reviewer=wait（排队任务）/ maintainer=idle
     {"builder":"rkb-dot run","reviewer":"rkb-dot wait","maintainer":"rkb-dot idle"}
C05 status-dots 点色来自 token：run=--rk-working / wait=--rk-warning / idle=--muted
     {"run":"rgb(63, 185, 80)","working":"rgb(63, 185, 80)","wait":"rgb(210, 153, 34)",...}
C06 live-run 发一条消息 → maintainer 的状态点由 run.started 变成 run
     {"snip":"运行中 · 权限 L1 · 维护","dotClass":"rkb-dot run","dotBg":"rgb(63, 185, 80)"}
C07 timestamps ["builder=刚刚","reviewer=3 分钟前","maintainer=1 天前"]
C08 repo-count [{"name":"postel-studio","cnt":"2"},{"name":"hermes-agent","cnt":"1"},
                {"name":"LinkStudio","cnt":null}]
C09 notifications {"badge":"3","items":["postel-studio2 待审","hermes-agent1 待审"]}
C10 rail-search {"rows":{"bots":["reviewer"],...},"nomatch":{"bots":"0",...},"state":{"bots":"ready"}}
C10 rail-search 筛不到 [...] "botsText":"没有匹配的 Bot"、"emptyVisible":{"bots":false}
C13 tab-order {"tabOrder":["rail-search-btn","rail-notify","new-menu","new-bot"],"positiveTabindex":0}
C12 scroll-contained {"overflow":"auto","canScroll":true,"scrollTop":120,"topMoved":false,"footMoved":false}
合计 36 项检查，失败 0 项
```

### 7.2 共享 harness 的两个 seeded-red 证明

```
$ node tools/acceptance/u_tokens.mjs --self-test
CHECK ✓ … 9 项（#cbot-anatomy / #group-avatars / #rail-radii / #blob-avatar / #rail-type /
        #font-stack / #button-states / #rail-contrast / #status-dot-colours）
SEED ✓ #cbot-anatomy  种错值后变红（#rail-bots-list .cbot .rkb-av { width: 40px !important; }）
SEED ✓ #group-avatars 种错值后变红（#sec-groups .cgroup .gav .rkb-av:last-child { left: 0 !important; }）
SEED ✓ #rail-radii    种错值后变红（#rail-bots-list .cbot { border-radius: 0 !important; }）
SEED ✓ #blob-avatar   种错值后变红（.rkb-av { border-radius: 0 !important; }）
SEED ✓ #rail-type     种错值后变红（.crail-sec { text-transform: uppercase !important; }）
SEED ✓ #font-stack    种错值后变红（:root { --font: serif !important; }）
SEED ✓ #button-states 种错值后变红（.rkb-pillbtn { height: 44px !important; }）
SEED ✓ #rail-contrast 种错值后变红（.cbot .t { color: #0b0b0b !important; }）
SEED ✓ #status-dot-colours 种错值后变红（.rkb-dot.run { background: red !important; }）
u_tokens：合计 9 项检查，失败 0 项

$ node tools/acceptance/u_motion.mjs --self-test
SEED ✓ #row-hover      种错值后变红（.cbot, .cgroup, .crepo { transition: none !important; }）
SEED ✓ #press-scale    种错值后变红（.crail-ibtn:active { transform: scale(.5) !important; }）
SEED ✓ #reduced-motion 去掉 reduce 后变红
u_motion：合计 3 项检查，失败 0 项
```

`u_tokens.mjs` 的每个检查都是"原型声明 vs 页面 computed"：错值是通过 `page.addStyleTag` **种进
活页面**再重新测量的，不是改一份期望值——所以它证明的是"这条断言真的能红"，不是"比较函数能
返回 false"。

### 7.3 对比度实测（S32）

| 面 | dark | light |
|---|---|---|
| `.crail-sec` 11px（`--muted`） | 6.26:1 | 6.11:1 |
| `.cbot .t` 10.5px（`--muted-2`） | 8.85:1 | 7.56:1 |
| `.cbot .nm` 13.5px（`--text`） | 15.54:1 | 15.80:1 |
| `.rkb-dot.run` / `.wait` / `.idle` 对轨道底色 | 7.44 / 7.49 / 6.26 : 1 | — |

### 7.4 与原型配对（S12）

`docs/design/shots/u01c/parity/{1440x900,1280x800}/{dark,light}/{prototype,shipped,diff}.png` +
`parity.json`。方法与阈值见 §4；实测：

| 视口/主题 | 结构几何 Δ | top | bots | groups | repos | footer | 整条 |
|---|---|---|---|---|---|---|---|
| 1440×900 dark | 0（段位置 2px） | 13.18% / 16% | 1.03% / 3% | 2.66% / 4% | 9.62% / 12% | 9.31% / 12% | 5.66% |
| 1280×800 dark | 0（段位置 2px） | 13.18% | 1.03% | 2.66% | 9.62% | 9.30% | 5.66% |
| 1440×900 light | 0（段位置 2px） | 0.34% | 0.90% | 2.98% | 8.07% | 3.90% | 3.27% |
| 1280×800 light | 0（段位置 2px） | 0.34% | 0.90% | 2.98% | 8.07% | 3.90% | 3.27% |

三个"预期内的差异"，都写在这里而不是拿阈值盖掉：

1. **原型的空 folder 占位**（`P:1087` 的空 `#new-folders`）让它的 `gap:2px` 把群聊/仓库推下
   2px —— 所以 `secTop[1..2]` 是 2px，两侧都按 ±2px 对齐比较；
2. **仓库副标题**：原型的 `.crepo .grp` 匹配不到自己的 markup（仓库行写的是 `.snip`），
   所以它按 14px/21px 渲染、行高 56px；本页按**声明的** 11.5/16 实现（行高 51px）。因此
   repos 段的阈值是 12%，其余段 3–4%；
3. **配色**：本页有自己的语义 token 表（S18 那套，U00b 已裁定它是唯一来源），所以顶行的
   `.crail-ibtn` 底（`--bg-muted`）与原型 `#141414` 在暗色下不同 → top 段阈值 16%（那三颗
   圆钮约占该段 16% 的面积）。light 下两者几乎一致（0.34%），可以作为"这套方法确实在量
   版式而不是调阈值"的旁证。

### 7.5 门禁

`bash scripts/check.sh fast` 全绿；`bash scripts/check.sh all` 在最终树跑一次（结果见 PR）；
`node tools/acceptance/u00_coverage.mjs` 8/8（`counts` 与 §1 一致：260 行 / todo 75 /
done 184）；`pytest tests/test_reverse_checks.py -k U01c` 2/2（两条注入都把目标测试打红）。
