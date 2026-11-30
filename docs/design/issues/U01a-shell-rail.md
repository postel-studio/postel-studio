# U01a · Shell part A — rail sections, folders, collapse, selection, keyboard

- **Milestone** M4 · **Slice** U01a (doc 15 §4 E6, as amended 2026-11-30) · **Depends on** D04 (merged `4b32a5d`), U00 (in flight)
- **User path**: open the kernel → the left rail shows three sections — **Bots** (grouped in collapsible
  folders), **群聊**, **仓库** — on real D04 data; clicking / Enter / Space on a row selects it and the
  main pane switches to that row's surface (Bot → chat page shell, group → group chat shell, repo →
  repo view whose **first and default tab is Bots**); a folder collapses and stays collapsed after a
  reload; loading / empty / error / disconnected are four different screens.
- **Baseline**: `docs/design/prototype/postel-studio-proto-v3.html` (D29). This slice copies its
  markup, classes, tokens, rail width, folder styles and motion; it does not invent a layout.

## 1. Scope, and what this slice deliberately does not do

In scope (this slice):

1. The rail as the product surface: three sections fed by `bot.list` (no `repoId` → global roster),
   `folder.list`, `group.list`, `repo.list` — **no placeholder rows, no mock data**.
2. Bot folders from `folder.list`, bots filed by `bot.folderId`, folder collapse/expand with the
   prototype's motion, and collapsed state that survives a reload.
3. A selection model that drives the main pane; keyboard-only path complete; visible focus ring.
4. Per-section `data-state` machine with **loading / ready / empty / error / disconnected** and a
   registered error code → `ERROR_TEXT` mapping (own fallback per section).
5. Rail tokens from the prototype (`--rail: 300px`, `--sel`, folder/hover/radius/motion), light and
   dark via the existing `prefers-color-scheme` token scheme.

Out of scope, and where it lands (so the next slice does not have to guess):

| Not here | Why, and where it lands |
|---|---|
| The chat itself (turns, streaming, composer, stop) | U02. This slice ships the **shell** of each chat view plus an honest empty state. |
| Drag reorder / drag-across-folders, FLIP, `+` menu, create dialogs, right-panel collapse | U01b (doc 15 §4 amendment), U07 (dialogs) |
| Repo tabs other than **Bots** (Code / Issues / … / Insights content) | U04. The tab bar is present with the 8 contract names and the Bots tab is real; a non-Bots tab shows an honest "this page is not built yet" state **inside the shell**, never fake data. |
| Per-Bot run state (green/yellow status dot, elapsed) | U02 (needs `run.*`); the rail row shows only data D04 actually returns (permission, folder), and **omits** the dot rather than faking it. |
| Repo "N 待审" badge (`.cnt`) | U06 (inbox counts). The rail repo row omits the badge — no count exists in `repo.list`. |
| Moving / deleting the M3 panels (`#bots`, `#charter`, `#branches`, `#diff`, `#workspace`, `#task`, `#candidate`, `#inbox`, `#audit`, `#context`, `#repos`, `#agent`) | They stay, byte-for-byte, inside a labelled **内核工作台** region (§6 D9). They are the M3 acceptance surface (S3–S18 scripts) and are absorbed by U02–U07/U09; deleting them here would be a feature regression outside this slice. |
| Collapsed state stored on the server | §6 D5: the server has no field for it (`settings.json` has exactly three keys, D04 §4.14.1). Order comes from the server (`folder.position`); the collapsed set is a pure view preference and is stored client-side. When D04b/D05 grows a settings key, `railStateKey` is the one place to swap. |

## 2. Decisions (contract — implementation may change shape, not these names)

### D1 · Rail ids and classes (the prototype's vocabulary)

The rail is `<aside class="rail crail" id="rail">`. Sections in this order, each with a stable id:

| Section | Heading id | List id | State text | Empty | Error |
|---|---|---|---|---|---|
| Bots | `sec-bots` | `bots-list` | `bots-state` | `bots-empty` | `bots-error` |
| 群聊 | `sec-groups` | `groups-list` | `groups-state` | `groups-empty` | `groups-error` |
| 仓库 | `sec-repos` | `repos-list` | `repos-state` | `repos-empty` | `repos-rail-error` |

Row markup is the prototype's (`postel-studio-proto-v3.html:1036-1075`, `:961-968`):

```html
<div class="bot-folder" data-rail-folder-id="<id>">
  <button class="folder-h" type="button" aria-expanded="true">
    <span class="caret">▾</span><span class="fn">核心</span><span class="fcnt">2</span>
  </button>
  <div class="folder-body">
    <button class="cbot" type="button" data-rail-bot-id="<botId>" tabindex="0" aria-current="true">
      <span class="rkb-av" style="--av:#6A6BF5"><i class="e"></i><i class="e"></i></span>
      <span class="mid"><span class="nm">Builder</span><span class="snip">权限 L1 · 核心</span></span>
    </button>
  </div>
</div>
```

- Group row: `button.cgroup[data-rail-group-id]` with `.gav` (two stacked `.rkb-av`).
- Repo row: `button.crepo[data-rail-repo-id]` with `.gav` (bots of that repo, by `originRepoId`) or a
  single `.rt` tile with the repo's initial when the repo has no bots.
- Every rail row is a **native `<button type="button">`** (the prototype uses buttons too, `:867`):
  focus, `Enter` and `Space` come from the platform instead of a hand-rolled `keydown`. The folder
  header is a `<button>` with `aria-expanded`.

The **section wrapper** (`#sec-bots` / `#sec-groups` / `#sec-repos`) carries `data-state`;
`#bots-list` / `#groups-list` / `#repos-list` are plain containers of rows. **Visibility is decided by
CSS** (`.rail-sec[data-state="loading"] .rail-list { display:none }` …), JS only writes the attribute
(T8) — the same shape as `#branches[data-state=…]`.

### D2 · Main pane: one `data-view`, CSS decides

`<div class="main" id="main-pane" data-view="none">` contains `#view-empty`, `#view-bot`,
`#view-group`, `#view-repo`. The only thing JS writes is `#main-pane.dataset.view`
(`none` / `bot` / `group` / `repo`); `#main-pane[data-view="bot"] #view-group { display:none }` style
rules do the rest.

- `#view-bot`: `#rkc-av`, `#rkc-name`, `#rkc-sub`, `#rkc-perm`, `#rkc-empty` (honest empty state).
- `#view-group`: `#grp-name`, `#grp-sub`, `#grp-empty`.
- `#view-repo`: `#rp-title`, `#rp-meta`, `#repo-tabs` (8 buttons, first = `data-tab="bots"`, `.on`),
  panes `#pg-bots` … `#pg-insights`; gated by `#view-repo[data-tab=…]` (JS writes
  `#view-repo.dataset.tab` only). Bots is the default tab, both in markup (`.tab.on`) and in JS.
- `#view-empty` is the initial view: with nothing selected the shell says so and shows no fake data.

### D3 · Selection model

One variable: `selection = {kind, id} | null` with `kind ∈ {bot, group, repo}`.

| Row | Rail side effect | Main pane |
|---|---|---|
| `.cbot` | exactly one rail row gets `.sel` + `aria-current="true"` | `data-view="bot"`, pill filled from the roster (name, permission, folder name) |
| `.cgroup` | same | `data-view="group"`, name + 「N 个成员」 |
| `.crepo` | same | `data-view="repo"`, `#rp-title`=name, `#rp-meta`=`仓库 · <defaultBranch>`, tab = `bots`; **and** it calls the shipped `selectRepo()` so the M3 workbench panels follow the same repo (one selection, two surfaces) |

Re-render rule: every rail re-render (refresh / reconnect) re-applies the `.sel` marker
(`applyRailSelection()`), exactly like `applyRepoSelection()` does for `#repo-list` — otherwise a
`bot.list` refresh silently drops the selection styling.

Collapsed folder holding the selected row (§4 B6): the selection is **kept**, the row stays
`aria-current="true"` but is visually hidden by the collapsed folder, and the main pane keeps showing
the selected object. Collapsing never clears a selection (that would be the page deciding for the
user).

### D4 · Collapse + motion (copied verbatim from the prototype)

| Rule | Value | Prototype line |
|---|---|---|
| `.folder-body` | `max-height:900px; overflow:hidden; opacity:1; transition:max-height .22s cubic-bezier(.2,.8,.2,1), opacity .18s ease` | `:962` |
| `.bot-folder.closed .folder-body` | `max-height:0; opacity:.55` | `:967` |
| `.folder-h .caret` | `transition: transform var(--tr)`; `--tr:200ms cubic-bezier(.25,.46,.45,.94)` | `:965`, `:14` |
| `.bot-folder.closed .caret` | `transform: rotate(-90deg)` | `:966` |
| reduced motion | the prototype's global `@media (prefers-reduced-motion: reduce)` block | `:1008` |

Collapse is a class toggle on the `.bot-folder` element (`classList.toggle("closed")`), never inline
`max-height` from JS: the animation is a CSS transition, so it must not be re-implemented in JS.

### D5 · Collapsed-state persistence

- Key: `postel.rail.folders` (one key; value = JSON array of collapsed `folderId`s). Written on every
  toggle; read **once** at rail render time and applied to the folders that exist in that render.
- Order is **not** persisted: `folder.list` returns `ORDER BY position, created_at, folder_id` and the
  rail renders that order. A folder that disappears from the server is simply not restored; a stale id
  in the stored array is inert (harmless), and the array is rewritten on the next toggle.
- `localStorage` can throw (private mode / disabled): every access is wrapped in `try/catch` and the
  failure degrades to "everything expanded". A storage failure must never break the rail.
- Why client-side: §1 table (the server owns order, not collapse). This is **not** a
  localStorage-only fake of server state — the *data* (folders, bots, order) is WS-only; only the
  view preference is local.

### D6 · Per-section states

Each list gets `data-state ∈ {loading, ready, empty, error, disconnected}`:

`#sec-*[data-state]` drives everything; the state/empty/error nodes are hidden by default and
only the matching state shows one of them. | state | what is shown | what must **never** be shown |
|---|---|---|
| `loading` | 「正在加载…」 | empty copy |
| `ready` | rows | state/empty/error copy |
| `empty` | empty copy (「还没有 Bot。」/「还没有群聊。」/「还没有绑定仓库。」) | rows, error |
| `error` | the section's own error line, text = `ERROR_TEXT[code]` or the section fallback | empty copy (a failed read is not "no data") |
| `disconnected` | 「已断开：<section> 未知」 | rows (stale data), empty copy, error copy |

Section fallbacks (never the bind form's 「绑定失败」): `读取 Bot 列表失败` / `读取群聊列表失败` /
`读取仓库列表失败`.

On `disconnect` the three lists are cleared and moved to `disconnected` — stale rows never survive a
dropped socket (same discipline as `#branches`/`#diff`). On `connect` all three are refetched.

### D7 · Focus ring

The prototype has **no** focus style (it is a click prototype), so this slice derives one from its
tokens and says so here rather than inventing a colour:

```css
.crail :is(button, [tabindex]):focus-visible {
  outline: 2px solid var(--link); outline-offset: 2px; border-radius: var(--r6);
}
```

`--link` is the prototype's own link token (`#4D9BFF` dark / `#0B6DD3` light). Focus is visible on
folder headers and on every row; the marker is `:focus-visible`, so a mouse click does not leave a ring.

### D8 · Keyboard

| Key | Where | Effect |
|---|---|---|
| `Tab` | rail | native order: folder header, its rows, next folder, groups, repos |
| `Enter` / `Space` | row (`role=button`) | select (same code path as `click`); `Space` is `preventDefault`-ed so the page does not scroll |
| `Enter` / `Space` | folder header | toggle collapse (native `<button>` click) |
| `ArrowDown` / `ArrowUp` | any rail row / folder header | move focus to the next/previous rail control (`.cbot`, `.cgroup`, `.crepo`, `.folder-h`), clamped at both ends, no wrap |

The keyboard path is *only* navigation + activation: no shortcut invents state that a mouse cannot.

### D9 · Transitional layout (explicit, and why)

The M3 page (one centred card with 12 stacked panels) is not the M4 shell. This slice adds the shell
**above** the shipped panels instead of rewriting them:

```
body (grid)
├── aside#rail              ← new product surface (this slice)
└── div#main-pane
    ├── section#view-empty / #view-bot / #view-group / #view-repo   ← new shell (this slice)
    └── section#workbench   ← the shipped M3 card, unchanged, labelled 内核工作台
```

`#workbench` is **not** gated by `#main-pane[data-view]`: the S3–S18 browser scripts assert the M3
panels' visibility in their own states, and gating them behind a view would make them fail while the
product feature they prove still exists. The region is labelled and carries the M3 `内核存活` heading;
U02–U07 move its panels into the views and U09 deletes what is left. Consequences, stated honestly:

- repo rows appear twice (rail = product; workbench = M3 console). They are fed by the **same**
  `repo.list` response and the **same** `renderRepos()` call — one fetch, two renders, so they cannot
  disagree about data.
- `#repo-list`'s existing DOM contract (`li[data-repo-id]`, `.repo-name`, `.repo-meta`, the
  `变更收件箱` link, `data-selected`) is untouched; the rail's rows are new ids.

## 3. Acceptance → test mapping

| # | Acceptance (what the user sees) | Test |
|---|---|---|
| A1 | The rail renders three sections in order Bots → 群聊 → 仓库, from real D04 frames | `tests/test_rail_shell.py::test_page_has_the_rail_section_contract`, `::test_rail_loads_all_four_lists_over_ws`; browser `u01a_shell.mjs` CHECK 1 |
| A2 | Bots are grouped into the server's folders, in server order; unfiled bots follow | `::test_rail_renders_folders_in_server_order`; browser CHECK 2 |
| A3 | A folder collapses/expands with the prototype's transition values | `::test_page_rail_folder_motion_matches_the_prototype`, `::test_page_rail_collapse_is_a_class_toggle`; browser CHECK 3 |
| A4 | Collapsed state and server order survive a reload | `::test_page_rail_folders_persist_collapse_state`; browser CHECK 4 (reload + assert the same folder is closed) |
| A5 | Clicking a Bot row selects it and shows the Bot chat shell | `::test_page_rail_selection_drives_the_main_pane`; browser CHECK 5 |
| A6 | Clicking a group row shows the group chat shell | same; browser CHECK 6 |
| A7 | Clicking a repo row shows the repo view with **Bots** as the first/default tab | `::test_page_repo_view_first_tab_is_bots`; browser CHECK 7 |
| A8 | Keyboard-only: Tab → Enter on a row selects it; arrows move focus in the rail | `::test_page_rail_rows_are_keyboard_reachable`; browser CHECK 8 |
| A9 | Focus ring is visible on a focused rail control | `::test_page_rail_focus_ring`; browser CHECK 9 (computed `outline-width` > 0) |
| A10 | Each section shows loading → ready, and empty only when the server really returned `[]` | `::test_page_rail_states_are_css_driven`, `::test_rail_empty_is_not_disconnected`; browser CHECK 10 |
| A11 | Disconnected shows 「已断开：… 未知」, never the empty copy | `::test_page_rail_disconnected_is_not_empty`; browser CHECK 11 (real `SIGKILL`) |
| A12 | A failing list shows the section's own fallback, not 「绑定失败」 | `::test_page_rail_error_text_per_section`; browser CHECK 12 (unknown method injected over the socket) |
| A13 | Light and dark both render the rail (tokens, not hard-coded colours) | `::test_page_rail_uses_tokens_only`; browser CHECK 13 + screenshots (light/dark) |
| A14 | Long names (server-max 32 chars) ellipsize; many rows scroll; the rail keeps its 300px width | `::test_page_rail_long_names_and_many_rows`; browser CHECK 14 (computed width + `text-overflow`) |
| A15 | Zero innerHTML on the page (all user data via `textContent`) | `::test_page_has_no_inner_html` |
| A16 | No new HTTP route; no `web/` → `api/` import | `::test_page_makes_no_new_http_route`; `scripts/gate-layers.py` |
| A17 | Existing heartbeat / reconnect / ticket invariants intact | `tests/test_gateway.py` (unchanged, re-run) |

## 4. Boundary matrix

Enumerated from the data model (`bot.folderId`, `folder.position`, `group.memberIds`, `repo.list`) and
the connection machine — not from the happy path.

| # | Boundary | Expected |
|---|---|---|
| B1 | 0 bots | `bots-list[data-state="empty"]`, 「还没有 Bot。」 visible, no folder shells left behind |
| B2 | 0 folders | no `.bot-folder` header; all bots rendered flat in the list (not in a synthetic "未分组" folder) |
| B3 | 0 groups | `groups-list[data-state="empty"]`, 「还没有群聊。」 |
| B4 | 0 repos | `repos-list[data-state="empty"]`, 「还没有绑定仓库。」; the M3 `#repo-empty` keeps its own copy |
| B5 | Folder with 0 bots | header + `.grp-hint` 「空分组」 inside the body (prototype `:2681`), count `0` |
| B6 | Collapsed folder holding the selected row | selection kept, `.sel`/`aria-current` still on the hidden row, main pane unchanged, folder stays collapsed |
| B7 | Bot whose `folderId` points at a missing folder | rendered flat (unfiled), never dropped from the list |
| B8 | Long name (32 chars = the server's `BOT_NAME_RE` cap) / long repo path | `.nm` / `.snip` ellipsize (`text-overflow: ellipsis`), row height unchanged |
| B9 | Many rows (60 bots / 10 folders) | list scrolls inside the rail (`overflow:auto`), page does not grow, sections stay reachable |
| B10 | Disconnected mid-render | in-flight responses discarded (per-list request token); lists cleared to `disconnected` |
| B11 | Reconnect | all four lists refetched; `.sel` re-applied; collapsed set restored from the key |
| B12 | Error code not in `ERROR_TEXT` | section fallback, never the raw code or the server `message` |
| B13 | Duplicate refresh (`bot.list` twice) | no duplicated rows (list rebuilt from scratch), selection preserved |
| B14 | Keyboard-only from a cold load | Tab reaches the first folder header, arrows walk the rail, Enter selects |
| B15 | `localStorage` throws / is empty / holds garbage | rail renders expanded; no exception; a later toggle writes a valid array |

## 5. Executable evidence

Each command below is expected to be runnable by the reviewer as written.

```bash
# 1. Gate (lint / format / types / test / docs / layers / codemap / secrets)
bash scripts/check.sh all

# 2. The slice's own pytest file (page contract, text assertions; browser does the DOM)
uv run pytest tests/test_rail_shell.py -q

# 3. Reverse injections: breaking persistence / "disconnected ≠ empty" must turn the guard red
REVERSE_SHOW_RED=1 uv run pytest tests/test_reverse_checks.py -q -k "U01a" -s

# 4. Real browser: real Chrome + real kernel + real DOM (+ screenshots into docs/design/shots/u01a)
node tools/acceptance/u01a_shell.mjs

# 5. The shipped front-end scripts must still pass (the M3 panels are untouched but the page moved)
for s in 3_bind 4_branches 5_diff 6_bots 7_worktree 8_create_bot 10_dispatch 11_candidate 12_inbox 13_review 15_recovery 17_context 18_states; do
  node "tools/acceptance/s${s}.mjs" || echo "FAILED s${s}"
done

# 6. Spec-first guard (09 §1.1)
uv run python scripts/check-spec-first.py --base origin/main
```

Expected: (1) `质量门禁全部通过`; (2) all tests pass; (3) 2 injected defects → 2 red; (4)
`✅ U01a … 全部通过` with N/N CHECKs and no `CHECK ✗`; (5) only the **pre-existing** front-end
failures listed below, none introduced here; (6) `✅ 09 §1.1 spec-first OK`.

### 5.1 Shipped-script status on this slice (read before blaming U01a)

`tools/acceptance/u01a_shell.mjs` is the only front-end script **this slice** owns; the other
thirteen predate it and are re-run because the page moved (09 §3.2). On the rebased tree
(`origin/main` = `c130086`):

| script | U01a branch | untouched `origin/main` | why |
|---|---|---|---|
| s3_bind, s4_branches, s5_diff, s7_worktree, s8_create_bot, s15_recovery, s17_context, s18_states | ✅ pass | ✅ pass | — |
| s6_bots | ❌ | ❌ | the script's second `createBot` needs the **same name in a second repo**, but Bot names are globally unique since v10 |
| s10_dispatch, s11_candidate, s12_inbox, s13_review | ❌ | ❌ | these drive a **real model turn**; they were written against the ACP adapter that A01 deleted, so they time out before the UI states they assert |

**These five are pre-existing, not regressions from U01a.** They were verified red on a pristine
`origin/main` worktree (`git worktree add /tmp/mainwt origin/main && uv sync && node
tools/acceptance/s6_bots.mjs` …), fail at the same step with the same timeout, and **U09 owns
re-pointing s10–s13 at the native runtime** (and reworking s6's duplicate-name premise). A reader
who only sees "five red" on this PR must not attribute them to the rail work: the rail did not
touch those code paths, and the same five are red without this branch at all.

## 6. Reverse injections (09 §2.1)

Added to `tests/test_reverse_checks.py` (append-only):

| # | Injected defect | Target test must go red |
|---|---|---|
| 1 | drop the `localStorage.setItem` write in the folder toggle (collapse silently stops persisting) | `test_page_rail_folders_persist_collapse_state` |
| 2 | make `setRailState()` treat `disconnected` as `ready` (the socket drop renders as an empty list) | `test_page_rail_disconnected_is_not_empty` |

Both are `src/postel_studio/web/assets.py` string injections, like the S5/S6/S12 front-end entries: the
pytest side proves the guard text is present, and `tools/acceptance/u01a_shell.mjs` proves the *behaviour*
in a real browser (T9: pytest must not pretend to cover DOM behaviour).

## 7. Interpretation of the prototype (and where I had to decide)

| # | Prototype says | Decision here |
|---|---|---|
| I1 | Rows show a per-Bot status dot + last-message time (`:1042-1047`) | No such data exists in D04 for this slice → the dot and time are **omitted**, not faked (U02 adds the dot from `run.*`). |
| I2 | Repo rows carry a `.cnt` review badge (`:1073`) | No count in `repo.list` → omitted (U06, inbox counts). |
| I3 | `.rkb-av` gets its colour inline (`--av:#6A6BF5`) | `bot.color` when the server has one, otherwise a deterministic colour derived from `botId` over the prototype's own six identity colours (so the same Bot is the same colour after a reload). |
| I4 | Group/repo rows stack two member avatars | Derived from real data: groups use their first two `memberIds`; repos use bots whose `originRepoId` is that repo; a repo with no bots gets the prototype's `.rt` initial tile. |
| I5 | `#new-folders` sentinel div (`:1061`) | Kept out: it exists for drag-and-drop insertion (U01b). Folders and unfiled rows are rendered from data only. |
| I6 | Focus ring | The prototype has none; D7 derives it from `--link`. |
| I7 | Brand block says the product name; the shipped page's `<h1>` says 内核存活 | Rail brand = product (`Postel Studio`); the M3 `内核存活` `<h1>` stays, inside `#workbench` (an existing assertion in `tests/test_server_boot.py`). |
| I8 | Default view is a chat | With nothing selected the shell shows `#view-empty` (honest "nothing selected") instead of impersonating a conversation. |

## 8. Contract summary (for the PR body)

- New DOM ids: `rail`, `sec-bots`, `bots-list`, `bots-state`, `bots-empty`, `bots-error`,
  `sec-groups`, `groups-list`, `groups-state`, `groups-empty`, `groups-error`,
  `sec-repos`, `repos-list`, `repos-state`, `repos-empty`, `repos-rail-error`,
  `main-pane`, `view-empty`, `view-bot`, `view-group`, `view-repo`, `rkc-av`, `rkc-name`, `rkc-sub`,
  `rkc-perm`, `rkc-empty`, `grp-name`, `grp-sub`, `grp-empty`, `rp-title`, `rp-meta`, `repo-tabs`,
  `pg-bots`, `pg-code`, `pg-issues`, `pg-pulls`, `pg-actions`, `pg-projects`, `pg-security`,
  `pg-insights`, `repo-chat-empty`, `workbench`.
- New data attributes (contract): `#bots-list|#groups-list|#repos-list[data-state]`,
  `#main-pane[data-view]`, `#view-repo[data-tab]`, `.cbot[data-rail-bot-id]`,
  `.cgroup[data-rail-group-id]`, `.crepo[data-rail-repo-id]`, `.bot-folder[data-rail-folder-id]`,
  `.folder-h[aria-expanded]`.

  **Why `rail-` in the attribute names**: the M3 workbench keeps `li[data-repo-id]` /
  `li[data-bot-id]`, and several shipped acceptance scripts select those **unqualified**
  (`document.querySelector(`[data-bot-id="${id}"]`)` in `s15_recovery.mjs`). Reusing the bare
  names on rail rows would make those selectors resolve to a rail `.cbot` first — a silent
  regression in another slice's proof. The prefix makes the rail selectors unambiguous.
- New storage key: `postel.rail.folders` (client view preference only).
- No new RPC method, no new error code, no new HTTP route, no change to `REQUIRED_PARAMS`.
- Amended existing assertion: the "left rail: Bots above 仓库" ordering check now reads the rail's own
  ids (`tests/test_bot_charter.py`, `tests/test_diff.py`), because the rail — not the card — is the
  left column now. Same intent, new ids.
