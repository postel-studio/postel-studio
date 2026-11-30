# U00b · Backfill the D29 parity checklist and build its coverage gate

- **Milestone** M4 · **Slice** U00b (doc 15 §4 E6; the wave-2 amendment's U00 follow-up) · **Depends on**
  U00 (checklist merged, `22-ui-parity-checklist.md`), U01a (rail shell, merged), U01b (shell motion,
  merged), U02 (chat, merged)
- **Timeline**: tree `tree-92eb356242ea5b26`, task `task-43`
- **Docs + one node script; no product code.** Nothing under `src/` changes in this slice.
- **Gate**: [`22-ui-parity-checklist.md`](../22-ui-parity-checklist.md) §4 (U00) and §5 (U01a).

## 0. Why this slice exists

`22-ui-parity-checklist.md` is the D29 gate: 260 rows, each with a "what must be true", a proof
artefact, and a status. Two properties make it a gate that **cannot fail** today:

1. **Shipped slices never flipped their rows.** U01a merged long ago and its proof artefacts exist
   (`tools/acceptance/u01a_shell.mjs` with 52 `CHECK` lines, nine screenshots in
   `docs/design/shots/u01a/`, twenty tests in `tests/test_rail_shell.py`), yet all 39 `U01a-*` rows
   still said `todo`. The nine `U00-*` meta rows (the checks that the checklist covers the prototype)
   were `todo` too.
2. **The meta rows name a script that does not exist.** Every `U00-S*` row's proof reads
   `run:u00_coverage.mjs#…`, and `tools/acceptance/u00_coverage.mjs` was never written. So "the
   checklist covers every surface" is an assertion in a document, not a check that can go red.

A gate is only a gate if it can fail. This slice makes it fail when it should: it flips the rows
whose proof genuinely exists, leaves the rest `todo` **with the reason written down**, and ships the
mechanical checker the meta rows name — including a self-test that seeds one violation per check and
proves each one goes red.

## 1. Scope, and what this slice deliberately does not do

In scope:

1. **Backfill U00 (9 rows) and U01a (39 rows)** with a status derived from the shipped artefacts —
   §3 and §4 are the row-by-row table. `done` only where a named artefact asserts the row.
2. **`tools/acceptance/u00_coverage.mjs`** — the eight checks `U00-S01…S09` name (§5), exit `0` only
   when all pass, `CHECK <name> ✓/✗` output with the offending rows, `SKIP` only when the frozen
   prototype file is absent.
3. **A `--self-test` mode** that seeds one violation per check against a temporary copy and exits
   non-zero unless every one of the eight goes red (§6).
4. **Recompute §1** (per-slice counts + the `||` totals row) from the tables after the backfill.
5. **Wire the script into `tools/acceptance/README.md`** as the first gate of U09.

Out of scope, and where it lands:

| Not here | Why, and where it lands |
|---|---|
| Re-deriving the `U01b` / `U02` rows against their artefacts | They are already `done` and were flipped by the slices that shipped them; this slice only fixes what is stale (U00, U01a) and builds the checker. |
| Building `u_tokens.mjs` / `u_motion.mjs` (the shared computed-style harness) | U09. 24 `U01a-*` rows stay `todo` **because** that harness does not exist yet, even where the CSS already ships (§7 F1). |
| Fixing the product deviations the backfill surfaced (missing rail footer, missing row hover transition, `text-transform:uppercase`, absent `--font` / `--mono` tokens) | `src/` is out of scope for a docs slice. Each is recorded in §7 F2–F6 and handed to the owning slice / §8. |
| Enforcing "no `todo` rows" | That is `U09-S03`, the end-of-M4 gate. This slice deliberately leaves 160 rows `todo` — an honest gate is red. |
| Registering the checker in `scripts/check.sh` | It needs node **and** the frozen prototype; `check.sh` is Python-only and must stay runnable without a browser checkout. README documents it as U09's first gate. |

## 2. Decisions

### D1 · What counts as proof (the backfill rule)

A row may become `done` only when a **shipped, inspectable artefact asserts the row's checkable
core**. The artefacts available on this tree are:

| Artefact | What it is | What it can prove |
|---|---|---|
| `tools/acceptance/u01a_shell.mjs` (52 `CHECK` lines, groups `A1…A16`) | real Chrome + real kernel + real DOM, computed styles, real `SIGKILL` | DOM structure, computed geometry, transition values, focus ring, empty vs disconnected, real-frame data |
| `docs/design/shots/u01a/*.png` (9 files) | screenshots the browser script archives | that the surface renders (not a prototype-paired diff) |
| `tests/test_rail_shell.py` (20 tests) | text contract of the served page + real-frame data sources | that an id/class/copy/declaration is present in the page the kernel serves |
| `tests/test_u01b_shell.py`, `tools/acceptance/u01b_shell.mjs`, `u02_chat.mjs` | later slices' artefacts | cross-slice rows only (e.g. `U01a-S30` drag≠click) |

Rulings that follow from it:

- **"The slice merged" is not proof.** A row whose claim is about a surface that does not exist in
  the shipped page (per-section `+`, rail footer, status dot, `.cnt` badge, deep links, retry banner)
  stays `todo` no matter which slice "owned" it.
- **A declaration is not an assertion.** Where the CSS value shipped but nothing asserts it
  (radii, blob geometry, type ramp, press scales), the row stays `todo`: `U00-S04` (U09) derives
  status from artefacts, and a `git grep` hit is not an artefact.
- **Partial coverage does not flip a row** when the missing half is a *distinct surface or value*
  (status dot + time in `U01a-S06`, `+` affordances in `U01a-S03`, timestamps in `U01a-S32`). It does
  flip when the missing half is a refinement of a proven behaviour (first-paint animation in
  `U01a-S17`, contrast of a proven focus ring in `U01a-S26`); those are listed in §7 as weaker
  clauses.
- **Proof cells are rewritten to the artefact that actually exists**, keeping the `dom:` / `shot:` /
  `run:` / `css:` / `test:` prefix so `U00-S05` can parse them. `test:` is new — §0.1 gains that
  prefix because a pytest that asserts the exact page fragment *is* the shipped artefact for a
  text-contract row, and pretending it is a `css:` computed assertion would be a lie.

### D2 · The checker is a reader, not an interpreter

`u00_coverage.mjs` parses the checklist **and the frozen prototype** with fixed, documented rules
(§5). It never pattern-matches on wording it does not own, never edits the document, and never
guesses: every one of the eight checks has a rule that is written down in §5, is exercised by the
self-test in §6, and prints the offending row on failure.

### D3 · Exit codes

| Code | Meaning |
|---|---|
| `0` | all eight checks pass — **or** the frozen prototype is absent (`SKIP …`, printed reason) |
| `1` | at least one check failed (each failure prints `CHECK <name> ✗` plus offending rows) |
| `2` | usage error / a required file other than the prototype is missing |

`SKIP` on a missing prototype is deliberate: a checkout without the frozen baseline cannot run the
surface/motion/cite checks, and the repo's acceptance-script convention is "skip with a reason, exit
0" (`tools/acceptance/README.md` §退出码). `id-reachability` then validates the served page only and
says so in its summary, rather than pretending §3.1's prototype baseline was recomputed. Every
*other* missing input is a hard failure, because a silently-skipped check is a gate that cannot
fail.

### D4 · The self-test is part of the gate, not a demo

`--self-test` copies the checklist, the prototype and `web/assets.py` to a temp dir, asserts the
baseline is green, then seeds **one violation per check** (eight mutations), runs the same checks,
and requires each named check to be the one that goes red. If the baseline is not green, or a seeded
violation is not caught, it exits `1` — a checker whose own failure modes are untested is decoration
(06-pitfalls T23/T30).

### D5 · Document edits are limited to status, proof citation, counts and two vocabulary lines

§18 says the checklist changes by amendment. This slice amends: (a) `Status` cells, (b) `Proof`
cells *only* where the named artefact did not exist and a shipped one does, (c) the `Flag` column
with a one-line reason for every row that stays `todo`, (d) the §1 table + totals, (e) one new
`test:` prefix row in §0.1. Row ids, order, section structure, "what must be true" text and row
counts are untouched.

One citation is repaired because it pointed at a blank line and `U00-S03` now checks that
(§5.3): `U01b-S31` cited `P:1092` for the `chat-float` button; the button is on `P:1096`.

## 3. U00 — the nine meta rows

All nine flip to `done` **because the artefact they name now exists and passes**. Their proof cell
is unchanged (it already named the right thing); the status is what was wrong.

| Row | Check | Status | Artefact / note |
|---|---|---|---|
| U00-S01 | every §2.1 surface maps to ≥1 row | done | `u00_coverage.mjs#surface-coverage` — 24/24 surfaces covered |
| U00-S02 | every prototype motion declaration is cited by a row | done | `u00_coverage.mjs#motion-coverage` — 28/28 declaration sites mapped through §2.3 |
| U00-S03 | every `P:<n>` resolves in range and to a non-empty line | done | `u00_coverage.mjs#cite-range` — 512 citations, 0 out of range; one citation repaired (see §2 D5) |
| U00-S04 | §1 equals the actual per-slice/per-status counts | done | `u00_coverage.mjs#counts` — recomputed in this slice (§3.1) |
| U00-S05 | row ids, non-empty proof, status vocabulary | done | `u00_coverage.mjs#row-shape` — 260 rows conform |
| U00-S06 | row id prefix matches its slice | done | `u00_coverage.mjs#slice-prefix` — 260 rows conform |
| U00-S07 | every §3 dead-code entry carries a verdict | done | `u00_coverage.mjs#dormant-verdicts` — 15/15 entries ruled, cited row ids exist |
| U00-S08 | linked from the design + codemap indexes, `check.sh docs` green | done | [`design/README.md`](../README.md) line 28, [`codemap/README.md`](../../codemap/README.md) line 75; `bash scripts/check.sh docs` green on this branch |
| U00-S09 | id reachability across the served page | done | `u00_coverage.mjs#id-reachability` — served page 249 ids / 159 reads / 129 CSS id selectors, 0 misses; prototype misses limited to the two documented in §3.1 (`collapse`, `#side-toggle`) |

### 3.1 Recomputed §1 after the backfill

| Slice | Rows | `todo` | `done` |
|---|---|---|---|
| U00 | 9 | 0 | 9 |
| U01a | 39 | 24 | 15 |
| U01b | 37 | 0 | 37 |
| U02 | 40 | 1 | 39 |
| U03 | 12 | 12 | 0 |
| U04 | 47 | 47 | 0 |
| U05 | 20 | 20 | 0 |
| U06 | 10 | 10 | 0 |
| U07 | 24 | 24 | 0 |
| U08 | 10 | 10 | 0 |
| U09 | 12 | 12 | 0 |
| **Total** | **260** | **160** | **100** |

Prototype-derived / spec-derived columns are unchanged (176 / 75): this slice flips status only.

## 4. U01a — the 39 rail rows

15 `done` (a shipped artefact asserts the row), 24 `todo` (no artefact asserts it). The right-hand
column is exactly what went into the checklist's `Flag` cell, so the document and this table cannot
drift apart.

### 4.1 Structure and data (§5.1)

| Row | Claim (short) | Status | Shipped artefact, or why it stays `todo` |
|---|---|---|---|
| U01a-S01 | rail is 300px, one grid column, never scrolls as a whole | done | `dom:u01a_shell.mjs#A14` — CHECK 36 measured `#rail` 299px inside a `300px` body grid track |
| U01a-S02 | sections in order Bots → 群聊 → 仓库, label typography | done | `dom:u01a_shell.mjs#A1` CHECK 1 (order) + `test:test_rail_shell.py::test_page_has_the_rail_section_contract` (ids/order/initial `loading`). Weaker clause: `.crail-sec` type values are in the page but unasserted, and the page adds `text-transform:uppercase` (§7 F3) |
| U01a-S03 | Bots/群聊 headers carry a `+` (`#new-bot`, `#new-group-inline`) | todo | no per-section `+` in the shipped rail: the only create entry is the global `#new-menu` (U01b D4); `#new-bot` / `#new-group-inline` do not exist |
| U01a-S04 | folder anatomy `.folder-h` (`.caret`/`.fn`/`.fcnt`) + `.folder-body` rows | done | `dom:u01a_shell.mjs#A2` CHECK 7–9 (names/counts/empty folder) + `test:test_rail_shell.py::test_rail_renders_folders_in_server_order` |
| U01a-S05 | creating into / moving out of a folder updates `.fcnt` live | todo | `bot.create` has no `folderId`, so "create into a folder" is unreachable; the move half is proven by `dom:u01b_shell.mjs#S02` but the row's own proof does not exist |
| U01a-S06 | Bot row anatomy incl. time `10.5px` + status dot `7px` | todo | dot and time are deliberately omitted by U01a I1 (no frame data); name/snippet/avatar ship and CHECK 38 proves the ellipsis half only |
| U01a-S07 | status dot colours per state, never colour-only | todo | there is no status dot in the rail at all (I1); the status *text* lives in the chat pill (U02) |
| U01a-S08 | group row stacks two 24×24 avatars at `(0,0)` / `(14,8)` in a 40×32 box | todo | the CSS ships verbatim but nothing asserts it: `css:u_tokens.mjs#group-avatars` is U09's harness and does not exist |
| U01a-S09 | repo row carries the `.cnt` pill when it has pending items | todo | omitted by U01a I2 (`repo.list` has no count); U06 owns inbox counts |
| U01a-S10 | rail footer: user chip, `连接应用` pill, settings button | todo | no rail footer in the shipped page (no `#open-settings`; the brand block is the only chrome above the sections) |
| U01a-S11 | rail top row: search, notifications, `+` | todo | the shipped top row is brand + one `+` (`#new-menu`); there is no search or notification control |
| U01a-S12 | only the middle region scrolls; top row and footer stay put | todo | `docs/design/shots/u01a/01-rail-dark.png` is an app screenshot, not the prototype-paired diff this row names (`docs/design/shots/parity/…`, U09-S05); and the footer does not exist |
| U01a-S13 | rail renders real data from frames, never the mock list | done | `dom:u01a_shell.mjs#A1` CHECK 2–6 (real `bot.list`/`group.list`/`repo.list`, real `repo.bind`, letter tile for a bot-less repo) + `test:test_rail_shell.py::test_rail_loads_all_four_lists_over_ws` |
| U01a-S14 | long names ellipsize without breaking row height | done | `dom:u01a_shell.mjs#A14` CHECK 37–38 (32-char name, `text-overflow:ellipsis`, `scrollWidth > clientWidth`, row height `< 80px`) |

### 4.2 Collapse and selection (§5.2)

| Row | Claim (short) | Status | Shipped artefact, or why it stays `todo` |
|---|---|---|---|
| U01a-S15 | clicking `.folder-h` toggles `.closed`; body `900px→0`, `opacity 1→.55`; caret `-90deg` | done | `dom:u01a_shell.mjs#A3` CHECK 14–16 (class, `aria-expanded`, `max-height:0`, `opacity:.55`, `clientHeight 0`) |
| U01a-S16 | collapse runs `max-height .22s cubic-bezier(.2,.8,.2,1), opacity .18s ease`; caret `var(--tr)` | done | `dom:u01a_shell.mjs#A3` CHECK 11–13 (computed `transition`, `--tr` = `200ms cubic-bezier(.25,.46,.45,.94)`) + `test:test_rail_shell.py::test_page_rail_folder_motion_matches_the_prototype` |
| U01a-S17 | collapsed state survives reload | done | `dom:u01a_shell.mjs#A4` CHECK 17–19 (`postel.rail.folders`, reload keeps that one folder closed) + `test:test_rail_shell.py::test_page_rail_folders_persist_collapse_state`. Weaker clause: "must not animate on first paint" is not asserted |
| U01a-S18 | exactly one `.sel`; selecting a Bot clears group/repo | done | `dom:u01a_shell.mjs#A5`–`A7` CHECK 21/23/28 (unique `.sel` per kind) |
| U01a-S19 | empty states per section, honest and distinct, each offering its create action | todo | CHECK 39–40 prove the three honest copies (「还没有 …」, not 「已断开」) but no empty state offers 新建 Bot / 新建群聊 / 添加仓库 — that is `U01a-S03`'s missing affordance |
| U01a-S20 | loading state, never an empty state while a request is in flight | done | `test:test_rail_shell.py::test_page_rail_states_are_css_driven` (five states, CSS-driven) + `test:test_rail_shell.py::test_page_has_the_rail_section_contract` (initial `data-state="loading"`). The affordance is a text line `正在加载…`, not a skeleton (row permits "indeterminate") |
| U01a-S21 | disconnected: banner with reason + retry, rail keeps last rows | todo | `dom:u01a_shell.mjs#A11` proves the *opposite* of the last clause on purpose: rows are cleared («不拿旧数据装新鲜»), and there is no retry control. Needs a ruling (§8 Q1) |
| U01a-S22 | selection survives reload and deep-links | todo | no `?bot=`/`?group=` deep link in the page (only `?side=hidden`); reload returns to the empty view |
| U01a-S23 | collapsed rail (`--rail-min:64px`) — dormant, needs a verdict | todo | dormant and still unresolved (Q2): no toggle in the page, no `--rail-min` rule; neither implemented nor deleted |

### 4.3 Keyboard and interaction affordances (§5.3)

| Row | Claim (short) | Status | Shipped artefact, or why it stays `todo` |
|---|---|---|---|
| U01a-S24 | rows are native buttons; Tab order equals DOM order; no `tabindex>0` | todo | native buttons + arrow-key movement are proven (`dom:u01a_shell.mjs#A8`, `test:test_rail_shell.py::test_page_rail_rows_are_keyboard_reachable`) but no artefact walks the Tab order, and the footer step it names does not exist |
| U01a-S25 | Enter and Space activate exactly once, Space does not scroll | done | `dom:u01a_shell.mjs#A8` CHECK 33–34 (Enter selects, Space adds no second behaviour) |
| U01a-S26 | visible `:focus-visible` ring ≥2px, offset ≥1px, both themes, ≥3:1 | done | `dom:u01a_shell.mjs#A9` CHECK 35 (`outline-width ≥ 2px`, `solid`, `:focus-visible`) + `test:test_rail_shell.py::test_page_rail_focus_ring`. Weaker clause: the 3:1 contrast ratio is not measured (U07-S11 owns measured contrast) |
| U01a-S27 | icon-only buttons expose an accessible name (`aria-label`) | todo | the row names search / notification / `+` / settings; only `+` exists (and it has both `title` and `aria-label`) — the other three surfaces do not exist |
| U01a-S28 | row hover background transitions in `140ms ease` | todo | not shipped: `.cbot/.cgroup/.crepo` in `web/assets.py` have no `transition:background` at all, so hover snaps. Real fidelity gap (§7 F2) |
| U01a-S29 | `.crail-ibtn:active` `.92` / `.chat-float:active` `.94` over 140/150ms | todo | declarations ship (`web/assets.py` `.crail-ibtn` transition + `:active`, `.side-toggle:active`) but no artefact asserts the press values |
| U01a-S30 | rail selects by pointer and keyboard; a drag must not also click | done | `dom:u01a_shell.mjs#A5`/`A8` (pointer + keyboard) and `dom:u01b_shell.mjs#S11` (dragging does not change the selection) |
| U01a-S31 | `prefers-reduced-motion` collapses motion to `.01ms`, state still changes | todo | the global rule ships and `test:test_rail_shell.py::test_page_rail_folder_motion_matches_the_prototype` asserts its presence, but nothing exercises the rail under `reduce` — that is U09-S07 |
| U01a-S32 | both themes render the rail; light keeps ≥4.5:1 for 11px labels and 10.5px timestamps | todo | both themes are proven (`dom:u01a_shell.mjs#A13` CHECK 44–45 + `shots/u01a/07|08`), but the 4.5:1 ratio is measured on the M3 panels (`s18_states.mjs`), not on the rail, and the timestamps do not exist (I1) |

### 4.4 Rail tokens (§5.4)

| Row | Claim (short) | Status | Shipped artefact, or why it stays `todo` |
|---|---|---|---|
| U01a-T01 | `.crail` background `--bg`, right border `1px solid var(--border)` | done | `test:test_rail_shell.py::test_page_rail_uses_tokens_only` asserts `background: var(--bg)` + `border-right: 1px solid var(--line)` and forbids hex literals in rail declarations (the page's token is `--line`, same value as the prototype's `--border`) |
| U01a-T02 | row radius `12px`, padding `8px`, gap `10px`; list gap `2px`; folder header `8px`/`6px 8px` | todo | the values ship verbatim but no assertion reads them |
| U01a-T03 | blob avatar geometry (radius, eyes `3.5×5.5px`) and ten `.shN` shapes | todo | declarations ship and `test_u01b_shell.py` asserts `sh1/sh5/sh10` exist in the new-Bot picker, but nothing asserts the blob geometry (`css:u_tokens.mjs#blob-avatar` missing) |
| U01a-T04 | section label `11px/600/.05em`; name `13.5/19/500`; snippet `11.5/16`; time `10.5` | todo | declarations ship but no assertion; the time element does not exist (I1) |
| U01a-T05 | `--input` is referenced but never defined; define or delete | done | `test:test_u01b_shell.py::test_page_defines_the_input_token` — both theme values (`#f5f5f538` / `#1c1c1c3d`) defined and `border-color: var(--input)` used (shipped by U01b in answer to Q18) |
| U01a-T06 | font stack `--cjk` on body, `var(--font)` for the shell, `--mono` for ids | todo | the page defines **none** of `--font` / `--cjk` / `--mono`; the body uses a literal `-apple-system, "Noto Sans CJK SC", …` stack. Real deviation from the token contract (§7 F4) |
| U01a-T07 | control states: `.btn`, `.rkb-pillbtn`, `.st-btn`, `#rkb-send:disabled` | todo | only the `#rkb-send:disabled { opacity:.35 }` clause is asserted (`test_u02_chat.py`); `.btn` and `.st-btn` do not exist yet (U05/U07), and the pillbtn states are unasserted |

## 5. The coverage gate — `tools/acceptance/u00_coverage.mjs`

One node script, no dependencies (node ≥ 18, ESM). It reads four inputs, runs eight checks in this
order, prints one `CHECK` line each, and exits `0` only when all eight pass.

| Input | Default | Role |
|---|---|---|
| `--checklist` | `docs/design/22-ui-parity-checklist.md` | the document under test |
| `--prototype` | `docs/design/prototype/postel-studio-proto-v3.html` | the frozen baseline (surface/motion/cite/id checks) |
| `--assets` | `src/postel_studio/web/assets.py` | the served page (id reachability) |
| `--self-test` | off | seed one violation per check (§6), no files under the repo are touched |

Output line grammar: `CHECK <name> ✓ <summary>` / `CHECK <name> ✗ <summary>` followed by indented
offending items (`  ✗ <row-or-surface>  <why>`). Summary line: `u00_coverage: n/8 checks passed`.
Exit `1` when any check is red; `2` for a missing checklist/assets file or bad usage.

### 5.1 `#surface-coverage` (U00-S01)

Extract the §2.1 inventory table (surface name, `Where` line refs, description). For each surface,
collect the anchors the frozen prototype actually draws in those lines — `id="…"` → `#id`,
`class="…"` → `.cls`, CSS selector classes/ids, `P:` range → anchors. The surface passes when

- one of its anchors is cited as an anchor by ≥1 row (word-boundary match in the row tables §4–§13), **or**
- one of its prototype lines is inside a `P:` range cited by ≥1 row.

A surface with no anchor and no cited line fails, and so does one whose anchors and lines are all
uncited. **Granularity note:** the literal reading of S01 ("every anchor in §2 is cited") does not
hold for 17 inventory tokens that are qualifier fragments of a cited anchor (`.body`,
`.empty`, `.rail-toggle`, …) or siblings covered by another anchor of the same surface
(`.rkb-tabs` is cited through `.rkb-panel`, `.rkb-composer` through `.rkb-pill`). Making that pass would mean rewriting 17
"what must be true" cells, which §2 D5 forbids in this slice; the check therefore enforces it at
**surface** granularity, which is the property that fails when a new prototype surface gets no row.
The anchor coverage numbers are printed so the gap is visible (see §8 Q2).

### 5.2 `#motion-coverage` (U00-S02)

Parse the frozen prototype for every `transition:` / `animation:` declaration and every
`@keyframes` block (line-numbered), plus the JS-driven FLIP (`el.style.transition = 'transform …'`,
`P:2735`). Parse §2.3's motion table (declaration cell, `P:` refs, owning row ids). A declaration
site passes when a §2.3 entry covers its line **and** that entry cites ≥1 row id that exists in the
row tables. Failures: a new declaration with no §2.3 entry (the prototype moved on), an entry whose
owning row ids are unknown (renumbering), or an entry pointing outside the file. This is the check
that makes "a new declaration fails until a row exists" true.

### 5.3 `#cite-range` (U00-S03)

Every `P:<n>` and `P:<a>–<b>` in the document must resolve: `1 ≤ n ≤ lineCount`, `a ≤ b`, and the
**cited** line (the single number, or the range's first line) must be non-empty. Range ends are
allowed to land on a blank line — 20 do, because a range conventionally stops before the next
comment — and the count is printed as information. Rationale: a citation whose first line is blank
is a quote that no longer quotes anything (the `U01b-S31` case repaired in §2 D5).

### 5.4 `#counts` (U00-S04)

Parse §1 (per-slice `Rows` / `todo` / `done` / prototype-derived / spec-derived, plus the `||`
totals row) and recompute each number from the row tables (§4–§13): rows per slice, status counts,
and spec-derived = rows whose flag contains `spec-derived`; prototype-derived = `rows − spec-derived`
with `—` for U00 and U09 (the document's own convention). The totals row must equal the column sums.
Any mismatch names the slice and both numbers.

### 5.5 `#row-shape` (U00-S05)

For every row: id matches `^U\d{2}[a-z]?-[ST]\d{2}$`; `Surface` is in
`{view, dialog, state, interaction, animation, token}`; `Proof` is non-empty and starts with
`dom:` / `shot:` / `css:` / `run:` / `test:`; `Status` is one of `todo` / `done` / `n/a`; and an
`n/a` row carries a written reason (non-empty `Flag`). Duplicate ids fail too.

### 5.6 `#slice-prefix` (U00-S06)

The slice is taken from the `## N. Uxx —` heading a row's table lives under; the id must start with
`<slice>-`. This is what catches a row pasted into the wrong section.

### 5.7 `#dormant-verdicts` (U00-S07)

Every data row of §3 must carry a ruling containing one of `implement` / `delete` / `question` /
`gap` / `decorative` / `dormant`, every row id referenced inside §3 must exist in the row tables,
and any entry ruled `implement` must name the row that implements it. This is the mechanical form of
"dead code is ruled, not ignored": an unruled dead-CSS entry fails the gate.

### 5.8 `#id-reachability` (U00-S09)

Read the served page (`src/postel_studio/web/assets.py`): every `getElementById("X")` must have a
matching `id="X"`, and every CSS `#id` selector (hex colours filtered) must match an existing id.
Zero misses is the requirement. Then measure the same three sets on the frozen prototype and require
its misses to be **exactly** the two documented in §3.1 (`collapse` read by JS, `#side-toggle` in
CSS): a third miss means a new dead reference was introduced, and a disappearing one means the
document's baseline numbers went stale. Printed: the three counts per file.

## 6. Proving the gate can fail (`--self-test`)

`node tools/acceptance/u00_coverage.mjs --self-test` copies the three inputs to a temp directory,
runs the eight checks (baseline must be green), then for each check seeds exactly one violation and
requires that check — and only that check — to go red.

| # | Check | Seeded violation |
|---|---|---|
| 1 | `surface-coverage` | append a §2.1 inventory row whose line span is cited by no row (and whose lines draw no anchor) |
| 2 | `motion-coverage` | append `transition:opacity .3s` to the prototype's `<style>` block (a declaration no §2.3 entry covers) |
| 3 | `cite-range` | rewrite one `P:…` to `P:99999` |
| 4 | `counts` | change one `done` count in §1 by one |
| 5 | `row-shape` | rewrite one row id to `U1-S1` |
| 6 | `slice-prefix` | rewrite a `U02-S40` id to `U03-S40` |
| 7 | `dormant-verdicts` | append a §3 entry with an empty ruling |
| 8 | `id-reachability` | add `getElementById("phantom-id")` to the assets copy |

The command prints one line per seed (`SELFTEST ✓ <check> red as seeded`) and exits `0` only when
all eight are caught and the baseline was green; otherwise `1`. Captured output of the run on this
branch is in §6.1.

### 6.1 Captured output

```text
$ node tools/acceptance/u00_coverage.mjs
CHECK surface-coverage ✓  24 个 surface 全部被引用（锚点覆盖 311/855）
CHECK motion-coverage ✓  28 处声明 / 32 条 §2.3 条目全部对得上
CHECK cite-range ✓  512 处 P: 引用全部可解析（区间末尾落在空行 20 处，允许）
CHECK counts ✓  260 行 / todo 160 / done 100，§1 与表格一致
CHECK row-shape ✓  260 行的 id / surface / proof / status 全部合法
CHECK slice-prefix ✓  260 行的前缀与所在小节一致（U00 U01a U01b U02 U03 U04 U05 U06 U07 U08 U09）
CHECK dormant-verdicts ✓  15/15 条死代码都有裁决
CHECK id-reachability ✓  页面 249 id / 159 读 / 129 CSS 选择器，0 漏；原型 83 id / 59 读，仅登记的 2 处漏

u00_coverage: 8/8 checks passed
$ echo $?
0
```

```text
$ node tools/acceptance/u00_coverage.mjs --selftest
SELFTEST 基线：8/8 全绿 ✓
SELFTEST ✓ surface-coverage red as seeded（只有它红）
SELFTEST ✓ motion-coverage red as seeded（只有它红）
SELFTEST ✓ cite-range red as seeded（只有它红）
SELFTEST ✓ counts red as seeded（只有它红）
SELFTEST ✓ row-shape red as seeded（只有它红）
SELFTEST ✓ slice-prefix red as seeded（只有它红）
SELFTEST ✓ dormant-verdicts red as seeded（只有它红）
SELFTEST ✓ id-reachability red as seeded（只有它红）

SELFTEST: 8/8 seeded violations caught
$ echo $?
0
```

Each seed asserts **only** its own check goes red: the first draft of the self-test accepted "the
target is among the red ones", which would have hidden a check that fails for an unrelated reason.
The strict version caught two real defects in the seeds themselves (a `P:` fragment that appears
twice in the document, and a seed whose anchor line was itself cited by a row), and one real defect
in the script (the self-test passed raw text where `runChecks` expects parsed inputs, so every seed
"failed" for the same reason).

## 7. Findings — what the backfill exposed

These are the reasons 24 rows stay `todo`. They are handed to the owning slices; none is fixed here
(`src/` is out of scope).

| # | Finding | Rows | Owner |
|---|---|---|---|
| F1 | The shared computed-style harness (`u_tokens.mjs`, `u_motion.mjs#press-scale`) was never built, so CSS that **did** ship (radii, blob geometry, type ramp, press scales, hover transition, avatars) has no assertion and cannot be `done` | T02, T03, T04, T07, S08, S29 | U09 |
| F2 | `.cbot/.cgroup/.crepo` have **no** `transition:background` in the served page, so row hover snaps while the prototype animates `140ms ease` (row `U01a-S28` claims the transition) | S28 | U01a follow-up / U09 |
| F3 | `.crail-sec` adds `text-transform:uppercase`, which the prototype does not have (labels render `BOTS` vs `Bots`) | S02 (weaker clause) | U01a follow-up |
| F4 | The font tokens `--font` / `--cjk` / `--mono` are not defined in the page at all; the body uses a literal stack (prototype `P:11–13`, `P:46`, `P:618`) | T06 | U07 / U09 |
| F5 | Surfaces the prototype draws and the product does not have yet: rail footer (`U01a-S10`), rail top row search/notifications (`S11`), per-section `+` (`S03`), status dot + timestamp (`S06`, `S07`), repo `.cnt` (`S09`), selection deep link (`S22`) | S03, S06, S07, S09, S10, S11, S22 | U06/U07/U09 as each surface is built |
| F6 | `U01a-S21` contradicts the shipped behaviour on purpose: the row wants "keep last rows + retry" on disconnect, the page clears rows and shows no retry («不拿旧数据装新鲜», A11). One of the two must change | S21 | ruling needed (§8 Q1) |

## 8. Open questions

| # | Question | Default until ruled |
|---|---|---|
| Q1 | `U01a-S21`: should the disconnected rail keep the last known rows (as the row says) or clear them (as the page does, and as S3/S4/S5's panels do)? | Keep the shipped clear-on-disconnect behaviour; amend the row (or add a retry control) in a later amendment |
| Q2 | `U00-S01` granularity: per-surface (implemented) or literally per-anchor (17 inventory tokens are qualifiers or siblings of a cited anchor)? | Per-surface; the printed anchor coverage keeps the gap visible |
| Q3 | Which slice turns the 24 `U01a-*` CSS rows `done` — U09's shared token harness, or per-slice computed checks? | U09 (`u_tokens.mjs` / `u_motion.mjs`), matching the proof vocabulary in §0.1 |
| Q4 | F2/F3/F4 are small fidelity deviations found by the backfill. Fix now or when the slice that owns the surface is re-audited (U09-S12)? | Defer to U09-S12's re-audit; they are recorded here so they cannot be lost |

## 9. Executable evidence

```bash
# 1. The coverage gate (all eight checks) — must print 8/8 and exit 0
node tools/acceptance/u00_coverage.mjs

# 2. Proof that the gate can fail: eight seeded violations, each going red
node tools/acceptance/u00_coverage.mjs --self-test

# 3. Docs gate (links, anchors, #L refs, page ids) and the full local gate
bash scripts/check.sh docs
bash scripts/check.sh all

# 4. Spec-first guard (09 §1.1): the first commit of this branch is this file
uv run python scripts/check-spec-first.py --base origin/main
```

Expected: (1) `u00_coverage: 8/8 checks passed`; (2) `SELFTEST ✓ 8/8 seeded violations caught`;
(3) `质量门禁全部通过`; (4) `✅ 09 §1.1 spec-first OK`.

## 10. Contract summary (for the PR body)

- **New file**: `tools/acceptance/u00_coverage.mjs` (node, no deps) — the eight checks
  `U00-S01…S09` name, plus `--self-test`.
- **Changed document**: `22-ui-parity-checklist.md` — 9 × `U00-*` and 15 × `U01a-*` flipped to
  `done`; 24 × `U01a-*` kept `todo` with the missing artefact named; proof cells rewritten to the
  shipped artefact where the named one never existed; §1 recomputed (260 rows / 160 `todo` /
  100 `done`); one new `test:` proof prefix in §0.1; one citation repaired (`U01b-S31`: `P:1092` →
  `P:1096`).
- **New documentation**: this file; a U09 section in `tools/acceptance/README.md`.
- No `src/`, no `tests/`, no `scripts/check.sh` change; no new dependency; no new HTTP route; no new
  frame.
