# U01b · Shell part B — drag/FLIP, `+` menu, create dialogs, right-panel collapse, toast

- **Milestone** M4 · **Slice** U01b (doc 15 §4 E6, wave-2 amendment 2026-11-30) · **Depends on**
  U01a (merged `d460c29`), D04 (merged `4b32a5d`), U00 (checklist merged)
- **Timeline**: tree `tree-92eb356242ea5b26`, task `task-33`
- **User path**: with the rail populated from real frames, the user **drags a Bot from one folder to
  another** (rows shift with the prototype's FLIP, counts update, the move survives a reload), opens
  the **`+` menu** (five entries, search filters them, `导入智能体` is a disabled `M5` entry), opens
  any of the four **centered create dialogs** (`新建 Bot` / `新建群聊` / `新建分组` / `添加仓库`),
  creates the thing through the real D04 frames, sees a **toast** confirming it, and can **collapse
  the right panel** so the chat column grows (state survives reload).
- **Baseline**: `docs/design/prototype/postel-studio-proto-v3.html` (D29). Every class, duration,
  easing, copy string and geometry below is copied from it; the rows of
  [`22-ui-parity-checklist.md`](../22-ui-parity-checklist.md) §6 are the gate.

## 1. Scope, and what this slice deliberately does not do

In scope (37 checklist rows `U01b-S01…S37`):

1. **Drag reorder + drag-across-folders with FLIP** (§2 D1, D2): rows are `draggable`, the dragged row
   gets `.dragging` (excluded from FLIP), drop targets get `.drop-hover`, a collapsed folder opens on
   drag-over, insertion point follows the pointer's row midpoint, every shifted row animates
   `transform .18s cubic-bezier(.2,.8,.2,1)` with clean-up at `260ms`, and a **keyboard alternative**
   exists (`Alt+↑/↓` within a list, `Alt+Shift+↑/↓` across folders).
2. **Persistence through real frames** (§2 D3): a Bot dropped into another folder is persisted with
   `bot.update {botId, folderId}`; folder counts and the rail are re-read with `bot.list` after the
   write, and a reload returns the post-drag folder assignment. What D04 cannot express is **not**
   faked locally — see §2 D3 and §7 "missing frames".
3. **`+` menu** (§2 D4): `#new-menu` toggles `#newmenu`, the five entries in the prototype's order and
   copy, `popIn .16s` enter, focus to `.newmenu-search`, `↑/↓` + `Enter`, `Escape`, outside click;
   the search **filters** the entries (Q4 ruling); `导入智能体` is **disabled** with an `M5` tag,
   not a placeholder toast (Q12 ruling).
4. **Centered create dialogs** (§2 D5): new Bot (avatar preview, 10 shapes, 8 colours, 3 permission
   levels), new group (member picker with folder tri-state, filter, `(n)` count, `显示已选`,
   2–10 validation), new folder, add repo (name/path/upstream + member picker). Same centered modal
   language (`fadeIn .18s` mask, `popIn .2s` panel), `✕`/mask/Escape all close (Q6), plus the **~140ms
   exit animation** the prototype lacks (Q5), focus to the first field at ~30ms, focus trapped, focus
   returned to the invoker.
5. **Right-panel collapse stretches the chat** (§2 D6): `.side-toggle` adds `side-hidden` to the shell;
   `#view-bot .rkb` goes `minmax(0,1fr) 344px → minmax(0,1fr) 0px` over
   `.22s cubic-bezier(.2,.8,.2,1)`, the panel's content fades `.16s ease` and stops taking pointer
   events, the toggle's `on` class and `title` stay in sync, the state persists per surface
   (`bot` / `code`) across reload, `?side=hidden` is the demo hook; on the Code page the About
   sidebar disappears and the page becomes one column.
6. **Toast** (§2 D7): bottom-centre pill, `slideUp .2s ease`, auto-dismiss after `2400ms`, used for
   create confirmations and for the one honest refusal the missing frames force.
7. **No local-only fake state**: every mutation is a frame call and the UI reflects the response
   (`bot.create`, `folder.create`, `group.create` + `group.members.add`, `repo.bind`, `bot.update`).
   Where a frame is missing the UI says so and reverts — it never writes a lie into the DOM (§7).

Out of scope, and where it lands:

| Not here | Why, and where it lands |
|---|---|
| Chat itself (turns, streaming, composer, stop) | U02. `#view-bot` keeps the honest shell U01a shipped; the right panel's *content* is U02's. |
| Settings dialog, theme switch, rename/delete dialogs | U07 (the settings modal is `P:1980+`; this slice only builds the four create dialogs). |
| Repo Code/Issues/… pages | U04. `#pg-code` gets only the `.repo-layout` + `.side` skeleton that U01b-S33 measures; its content stays an honest "not built yet" state. |
| Folder rename/delete, bot rename/delete | U07's dialogs + D04 `folder.rename/delete`, `bot.update(name)`, `bot.delete`; no surface for them exists in this slice's prototype screens. |
| Server-side per-row ordering (Bots inside a folder, list order of groups/repos) | **Missing frame**, reported in §7 / the PR: D04 has `folder.create(position)` but no `folder.update(position)`, and the `bot` payload has **no position field** at all. |
| Un-filing a Bot (drag to rail root) | **Missing frame**, reported in §7 / the PR: `bot.update` ignores `folderId: null` (`if params.get("folderId") is not None`), so a Bot can be moved *between* folders but not out of one. |
| `#repo-upstream` of the add-repo dialog | **Missing frame**: `repo.bind` accepts `path` / `remoteKind` / `reviewPolicy` only — it has no upstream parameter. The dialog captures the value and the UI states it could not be sent (§7). |

## 2. Decisions (contract — implementation may change shape, not these names)

### D1 · Drag vocabulary, copied from the prototype

Rows: `.cbot`, `.cgroup`, `.crepo` are `draggable="true"`; while dragging the source carries
`.dragging` (`opacity:.4`); a hovered drop container carries `.drop-hover`:

```css
.cbot,.cgroup,.crepo{cursor:grab}
.cbot.dragging,.cgroup.dragging,.crepo.dragging{opacity:.4}
.folder-body.drop-hover,.crail-list.drop-hover{background:var(--bg-muted);border-radius:10px}
.bot-folder.drop-hover .folder-h{background:var(--bg-muted)}
```

(`P:981–984`.) Drop containers: each `.folder-body` (Bots only), the rail-root list
`#rail-bots-list` (folders + unfiled rows), `#rail-groups-list` (groups only),
`#rail-repos-list` (repos only). Type guards are the prototype's: a container only accepts rows of
its own class (`P:2796–2805`). `cursor:grabbing` on the source while dragging is the **deliberate
addition** recorded in U01b-S08 (the prototype never states it).

Insertion point: `dragAfterElement(container, y, selector)` (`P:2704–2711`) — the dragged row goes
before the first row whose vertical midpoint is below the pointer. A collapsed `.bot-folder` opens
on drag-over (`P:2788–2790`).

### D2 · FLIP, verbatim

```
capture rects for every .cbot/.cgroup/.crepo
move the node
for every captured node that moved ≥0.5px and is connected and is not the drag source:
    transition:none; transform:translate(dx,dy); void offsetWidth
raf:
    transition:'transform .18s cubic-bezier(.2,.8,.2,1)'; transform:''
setTimeout(260ms):
    clear inline transition/transform
```

(`P:2719–2741`.) The animation is a **class-free, inline-style** effect: the FLIP must not be
reimplemented in CSS, or the prototype's timings would have two sources.

### D3 · What persists, and through which frame

| Gesture | Frame | Persisted? |
|---|---|---|
| Bot dropped into a **different folder** | `bot.update {botId, folderId}` | **yes** (reload returns it in that folder) |
| Bot dropped into the **same** folder at another position | — (no per-bot position field in D04) | no → revert + toast |
| Bot dropped at rail root (unfile) | — (`bot.update` ignores `folderId:null`) | no → revert + toast |
| Group / repo row reordered | — (no position in the payload) | no → revert + toast |
| Folder row reordered | — (`folder.create` takes `position`, `folder.rename` does not) | no → revert + toast |

After every write the rail is **re-read** (`bot.list`) so the DOM shows the kernel's answer, not the
optimistic one. The revert path is visible to the user (toast) and is the only "no" the slice ships;
it exists because faking the other four rows would be local-only state (D29/D4).

### D4 · `+` menu

Markup (prototype `P:1025–1033`): a `.crail-ibtn#new-menu` in the rail brand row, and
`#newmenu.newmenu[hidden]` absolutely positioned inside the rail (`left:8px; top:52px; width:270px`,
`radius 14px`, `z-index:30`, `padding:8px`, shadow `0 16px 40px rgba(0,0,0,.22)`, `P:931`). Five
entries, in this order, with this copy and these glyphs (`P:1027–1031`):

| # | `data-new` | glyph `.mi` | label |
|---|---|---|---|
| 1 | `bot` | `+` | 新建 Bot |
| 2 | `import` | `⇩` | 导入智能体 · `M5` |
| 3 | `group` | `◎` | 新建群聊 |
| 4 | `folder` | `▣` | 新建分组 |
| 5 | `repo` | `▤` | 添加仓库 |

Enter: `popIn .16s cubic-bezier(.2,.8,.2,1) both`, `transform-origin: top left` (`P:993`); item hover
`background .12s ease` (`P:1004`). Behaviour: `#new-menu` click toggles (and focuses
`.newmenu-search`), outside click and `Escape` close; `↑/↓` move through **visible** entries and
`Enter` activates; the search input filters entries by substring (Q4 ruling) and shows a
`没有匹配的条目` row when nothing matches. `导入智能体` is `disabled` + `.m5` tag with
`aria-disabled="true"` and no handler (Q12 ruling: not a placeholder toast).

### D5 · Centered create dialogs

Shared language (`P:717–726`, `P:969–975`, `P:772–795`): `.modal{position:fixed;inset:0;z-index:60;
display:grid;place-items:center}` + `.modal[hidden]{display:none}`, `.modal-mask{background:
rgba(0,0,0,.5)}`, `.modal-panel{width:540px;max-width:calc(100vw - 32px);
max-height:calc(100vh - 80px);overflow:auto;border-radius:20px;box-shadow:0 24px 60px rgba(0,0,0,.35)}`.
Variants: `.grp-panel` 460px (group, folder), `.nb-panel` 460px (new Bot, add repo).
Mask `fadeIn .18s ease both`, panel `popIn .2s cubic-bezier(.2,.8,.2,1) both` (`P:991–992`).
**Addition (Q5)**: closing plays `popOut .14s cubic-bezier(.2,.8,.2,1) both` on the panel + a
`.14s` mask fade, then the dialog gets `hidden`; a close requested while already closing is ignored.

Open: reset fields, focus the first field after `~30ms` (`P:2254`, `P:2484`, `P:2588`, `P:2664`),
remember the invoker, trap `Tab`/`Shift+Tab` inside the panel, `Escape` and mask click and `✕` all
close (`Q6`), and closing returns focus to the invoker.

| Dialog | id | panel | fields / behaviour |
|---|---|---|---|
| 新建 Bot | `#newbot-modal` | `.nb-panel` | avatar preview `#nb-preview`, name `#nb-name` `maxlength=40`, 10 shapes (`#nb-shapes .nb-shape[data-shape=sh1…sh10]`), 8 colours (`.nb-color[data-color]`), permission `#nb-perm` with 3 levels (L1/L2/L2+ — L0 is not grantable at create, D04a), `✕`, 取消/创建. Create → `bot.create {name, permission, color, avatarSeed}` |
| 新建群聊 | `#group-modal` | `.grp-panel` | name `#grp-name` `maxlength=40`, `#grp-filter`, `#grp-count`, folder tri-state rows, `显示已选` (`#grp-show-selected`), `#grp-create` disabled unless name non-empty **and** 2 ≤ n ≤ 10, `✕`. Create → `group.create` then `group.members.add` |
| 新建分组 | `#folder-modal` | `.grp-panel` | name `#folder-name` `maxlength=30`, blank create is a no-op, `✕`. Create → `folder.create {name, position: max+10}` |
| 添加仓库 | `#addrepo-modal` | `.nb-panel` | `#repo-name` `maxlength=60`, `#repo-path`, `#repo-upstream`, member picker `#repo-members` + `#repo-count`, hint copy `按分组选，或一个个选；之后也可以改` and the `仓库 = 一个群聊 + 代码视图…` explainer, `✕`. 添加 → `repo.bind {path}` |

Bots are rendered with `textContent` only (zero `innerHTML`, doc 11 §12): the created row's name is the
literal input even for `<img src=x onerror=…>` (U01b-S29).

### D6 · Right-panel collapse

`body.shell` carries `id="app"`; `.side-toggle` buttons toggle `side-hidden` on it:

```css
#view-bot .rkb{display:grid;grid-template-columns:minmax(0,1fr) 344px;
  transition:grid-template-columns .22s cubic-bezier(.2,.8,.2,1)}
body.side-hidden #view-bot .rkb{grid-template-columns:minmax(0,1fr) 0px}
.rkb-panel{min-width:0;overflow:hidden;transition:opacity .16s ease}
body.side-hidden #view-bot .rkb-panel{opacity:0;pointer-events:none;border-left-color:transparent}
#pg-code .repo-layout{display:grid;grid-template-columns:minmax(0,1fr) 300px}
body.side-hidden #pg-code .repo-layout{grid-template-columns:minmax(0,1fr)}
body.side-hidden #pg-code .repo-layout>.side{display:none}
```

(`P:748–753`, `P:890–891`.) The chat column **grows by the panel's 344px** (asserted as ≥340px to
absorb the 1px border). `syncSideToggles()` keeps `.on` and the `title`
(`收起右侧栏` / `展开右侧栏`) in sync (`P:2349–2364`). The collapsed state is a **view preference**
per surface (`bot` / `code`) in `localStorage` key `postel.side.hidden` (the prototype has no server
field either), `?side=hidden` forces it on load, and rapid toggling must settle on the last state.
The dead `#side-toggle` id rule from `P:755` is **not** copied (U01b-S35: the elements carry a class;
the transition lives on `.side-toggle`).

### D7 · Toast

`toast(text)` appends `div.toast` (prototype `P:949`, `P:2552–2557`) — fixed bottom-centre
(`left:50%; bottom:36px; translateX(-50%)`), `--fg` on `--bg`, radius `999px`, `padding:8px 16px`,
`12.5px`, `z-index:100`, shadow `0 10px 30px rgba(0,0,0,.2)`, enter `slideUp .2s ease both`, removed
after **2400ms**. Several toasts in a row are allowed; each carries its own timer. Text is always
`textContent`.

## 3. Acceptance → test mapping

Every row is a gate item in [`22-ui-parity-checklist.md`](../22-ui-parity-checklist.md) §6. `dom:` /
`run:` / `css:` / `shot:` refer to the artefact named in the row; this slice's artefacts are
`tools/acceptance/u01b_shell.mjs` (browser, real Chrome + real kernel; each `CHECK` line carries the
row id, so `dom:u01b_shell.mjs#U01b-S31` = the CHECK labelled `S31`), `tests/test_u01b_shell.py`
(text contract + real frames) and `docs/design/shots/u01b/*.png` (U01b-S15's shot).

| Checklist row | Acceptance (what the artefact proves) | Proof artefact |
|---|---|---|
| U01b-S01 | Rows are `draggable`; a cross-folder drop persists; the rail shows the kernel's order after a reload | `run:u01b_shell.mjs#reorder-persist` |
| U01b-S02 | Bot dropped into another folder → destination `.fcnt` +1, source −1, move survives reload | `run:u01b_shell.mjs#cross-folder` |
| U01b-S03 | Drag over a collapsed folder opens it before the drop | `dom:u01b_shell.mjs#auto-open` |
| U01b-S04 | First frame translated, last frame identity, `transform .18s cubic-bezier(.2,.8,.2,1)`, clean at 260ms | `css:u01b_shell.mjs#flip` |
| U01b-S05 | `.dragging` on the source, excluded from FLIP, cleared with every `.drop-hover` on `dragend` | `dom:u01b_shell.mjs#dragging-state` |
| U01b-S06 | `.drop-hover` background `--bg-muted`, radius `10px`; folder header highlight | `dom:u01b_shell.mjs#drop-hover` |
| U01b-S07 | Drop at 25% inserts before, at 75% inserts after the row | `run:u01b_shell.mjs#insertion-point` |
| U01b-S08 | `cursor:grab` on rows, `grabbing` while dragging (deliberate addition) | `css:u01b_shell.mjs#grab-cursor` |
| U01b-S09 | Cross-type drops rejected (group into Bots list, bot into repos list) | `run:u01b_shell.mjs#type-guard` |
| U01b-S10 | Post-drag folder assignment is server-side: reload returns it; the write is a real frame | `run:u01b_shell.mjs#server-persist` |
| U01b-S11 | A drag does not select; the selection stays where it was | `run:u01b_shell.mjs#no-click-on-drag` |
| U01b-S12 | `Alt+↑/↓` (same list) and `Alt+Shift+↑/↓` (across folders) perform the same move + FLIP | `dom:u01b_shell.mjs#keyboard-move` |
| U01b-S13 | `#new-menu` toggles; outside click and `Escape` close | `dom:u01b_shell.mjs#menu-open-close` |
| U01b-S14 | Exactly five entries, order + copy + 18px `.mi` glyph column | `dom:u01b_shell.mjs#five-entries` |
| U01b-S15 | Geometry: `left:8px; top:52px; width:270px`, radius 14, z-index 30, padding 8, shadow; overlays the rail | `shot:u01b/02-newmenu-dark.png` |
| U01b-S16 | `popIn .16s cubic-bezier(.2,.8,.2,1) both`, origin top left; item hover `.12s ease` | `css:u01b_shell.mjs#menu-enter` |
| U01b-S17 | Focus to `.newmenu-search`; `↑/↓`+`Enter`; search filters entries (Q4) | `dom:u01b_shell.mjs#menu-keyboard` |
| U01b-S18 | Entry → surface wiring (4 dialogs); `导入智能体` disabled + `M5` tag, no toast (Q12) | `dom:u01b_shell.mjs#entry-wiring` |
| U01b-S19 | Modal is `position:fixed; inset:0; place-items:center`; panel centre = viewport centre ±1px at 1440×900 and 1280×800 | `dom:u01b_shell.mjs#centered` |
| U01b-S20 | Widths 540 / 460 / 460, `max-width:calc(100vw - 32px)`, `max-height:calc(100vh - 80px)`, internal scroll | `css:u01b_shell.mjs#dialog-widths` |
| U01b-S21 | Mask `fadeIn .18s ease`, panel `popIn .2s cubic-bezier(.2,.8,.2,1)`; exit animation ~140ms (addition, Q5) | `css:u01b_shell.mjs#dialog-enter` |
| U01b-S22 | `Escape`, mask, and `✕` close every dialog (group `✕` included), focus returns to invoker | `dom:u01b_shell.mjs#close-paths` |
| U01b-S23 | Focus lands in the first field after ~30ms, trapped inside, returned on close | `dom:u01b_shell.mjs#focus` |
| U01b-S24 | Group dialog: `maxlength=40`, filter hides emptied folder rows, `(n)` count, folder tri-state, create disabled unless name + 2–10 | `dom:u01b_shell.mjs#group-validation` |
| U01b-S25 | Create appends a `.cgroup` row, opens it (`群聊 · n 个成员`); cancel creates nothing | `run:u01b_shell.mjs#group-create` |
| U01b-S26 | Folder `maxlength=30`, blank is a no-op, new folder appears last with count `0` and `空分组` | `run:u01b_shell.mjs#folder-create` |
| U01b-S27 | Add-repo dialog fields + member picker + both hint copies; 添加 binds a real repo which appears in the rail; upstream has no frame (§7) | `run:u01b_shell.mjs#repo-create` |
| U01b-S28 | New-Bot dialog: preview, `maxlength=40`, 10 shapes, 8 colours, 3 levels; created row appears with permission snippet and is selected | `run:u01b_shell.mjs#newbot-create` |
| U01b-S29 | Created row's text is the literal `<img src=x onerror=…>`; page has zero `innerHTML` | `run:u01b_shell.mjs#no-innerhtml` |
| U01b-S30 | `显示已选` filters the member list to checked rows (Q6) | `dom:u01b_shell.mjs#show-selected` |
| U01b-S31 | Collapsing the panel grows the chat column by ≥340px, measured in the browser | `dom:u01b_shell.mjs#chat-stretch` |
| U01b-S32 | `.22s cubic-bezier(.2,.8,.2,1)` grid transition, panel opacity `.16s`, pointer-events none, reversible, rail untouched | `css:u01b_shell.mjs#panel-collapse` |
| U01b-S33 | Code page: collapsed removes the About sidebar, content becomes one column, toggle `on`/`title` in sync | `dom:u01b_shell.mjs#code-about` |
| U01b-S34 | Collapsed state persists per surface across reload; `?side=hidden` hook | `run:u01b_shell.mjs#panel-persist` |
| U01b-S35 | The dead `#side-toggle` CSS rule is not shipped; the transition lives on `.side-toggle` | `css:u01b_shell.mjs#side-toggle-rule` |
| U01b-S36 | Toast: geometry/colours/`slideUp .2s`; auto-dismiss at 2400ms | `dom:u01b_shell.mjs#toast` |
| U01b-S37 | `.grp-mrow`/`.grp-frow` hover `background .12s ease`; 15×15 checkbox `accent-color:var(--text)` | `css:u01b_shell.mjs#picker-hover` |

`--input` (Q18, U01a-T05) is defined in both themes as part of this slice's dialog work; the value
is the one `--rk-input` uses in the prototype (`#F5F5F538` dark / `#1C1C1C3D` light).

## 4. Boundary matrix

Every row below is exercised by the browser script unless it says "text contract".

| # | Boundary | Expected |
|---|---|---|
| B1 | Drag a row onto **itself** | no DOM move, no FLIP, no frame call, no toast |
| B2 | Drag a row to **the last position** of its list | either it is the same position (no-op) or the revert path; never a duplicated row |
| B3 | Drop a Bot into an **empty folder** | folder opens if collapsed, `.fcnt` becomes `1`, `空分组` hint disappears, `bot.update` sent |
| B4 | **Across sections** (Bot onto the 群聊 or 仓库 list) | rejected by the type guard; no frame call; source returns to its place |
| B5 | Drag **during panel collapse** | both settle independently; the rail's drag state is not lost, the grid transition finishes |
| B6 | Dialog **cancel** button | closes, nothing created (`bot.list`/`group.list`/`folder.list` unchanged) |
| B7 | Dialog **Escape** | same as cancel, focus back on the invoker |
| B8 | Dialog **mask** click | same as cancel; clicking inside the panel does **not** close |
| B9 | Dialog **`✕`** on all four dialogs (group included) | closes, focus returns |
| B10 | **Rapid** `+`-menu toggling / panel toggling | ends in the state of the last action; exactly one menu visible; `.on` and `title` agree |
| B11 | **Reload during a drag** | the page reloads to the server's order; no `.dragging` / `.drop-hover` survives; no half-applied write (the frame is sent on `drop`, not during `dragover`) |
| B12 | Drop a Bot at the **rail root** (unfile) | reverted + honest toast (no frame exists; §2 D3) |
| B13 | Reorder a group / repo / folder row | FLIP plays, then the revert path + honest toast (§2 D3) |
| B14 | Create a Bot named `<img src=x onerror=alert(1)>` | row text is the literal string, no script runs, dialog closes |
| B15 | Group dialog with 1 member / 11 members | `#grp-create` stays disabled |
| B16 | Folder name blank / spaces only | create is a no-op, dialog stays open |
| B17 | `Escape` while no dialog is open | nothing happens (no swallowing of the rail's keys) |
| B18 | Toast while another toast is visible | both exist; each dismisses on its own timer |
| B19 | `?side=hidden` on load | panel starts collapsed **without** an animation flash, toggle shows `展开右侧栏` |
| B20 | Frame failure during create (e.g. duplicate Bot name) | the dialog stays open and shows the mapped Chinese error; no toast claims success |

## 5. Executable evidence

```bash
# text contract + real frames (CI, no browser)
uv run pytest tests/test_u01b_shell.py -q

# real Chrome + real kernel + real frames (SKIPs with a reason when unavailable)
node tools/acceptance/u01b_shell.mjs

# the two reverse injections that guard this slice's unique claims
uv run pytest tests/test_reverse_checks.py -q -k "u01b"

# full gate
bash scripts/check.sh all
```

The browser script prints `CHECK ✓ <n> <label>` per assertion and `CHECK ✗` on failure, writes
screenshots to `docs/design/shots/u01b/`, and exits `0` only when every check passes (or when
Chrome/puppeteer/`uv sync` are unavailable — then it prints `SKIP` and exits `0`, per
`tools/acceptance/README.md`).

## 6. Reverse injections

| # | Claim | Injection | Test that must go red |
|---|---|---|---|
| U01b #1 | "drag order/folder persists through a real frame" | remove the `bot.update` request from the drop path | `tests/test_u01b_shell.py::test_page_drag_persists_through_the_bot_update_frame` |
| U01b #2 | "panel collapse stretches the chat" | remove the `body.side-hidden #view-bot .rkb{...0px}` rule | `tests/test_u01b_shell.py::test_page_panel_collapse_stretches_the_chat` |

Both are text-contract tests: the *behaviour* claim is proven in the browser (`u01b_shell.mjs`), the
injection proves the test cannot go green once the claim is removed.

## 7. Deviations from the prototype (deliberate, each with a reason)

| # | Prototype | Shipped | Why |
|---|---|---|---|
| D-a | toast centres with `transform:translateX(-50%)` **and** `animation: slideUp … both` (`P:949`, `P:994`) | `.toast` uses `toastIn` keyframes that carry `-50%` in every frame | `both` keeps the keyframe's `transform:none`, which cancels the centring shift the moment the animation ends — the prototype's toast is half a width off-centre. Same duration/easing/look; measured centre ±1px (06 T63). |
| D-b | group dialog's name input is `#grp-name`, the same id as the group-chat header (`P:1848` vs the view header) | dialog input is `#grp-name-input`; the header keeps `#grp-name` | one document cannot have two elements with one id — `getElementById` returns the first, so the dialog field would never take focus (06 T65). |
| D-c | `.side-toggle` (`P:1092`) sits inside the chat column; on the Code page a second toggle sits in the branch bar (`P:1347`) | Bot-surface toggle inside `.rkb-chat`; Code-surface toggle in `#pg-code .repo-bar`, **outside** `.side` | the Code toggle must stay clickable after the sidebar collapses, otherwise "collapsed" becomes a trap; the prototype's own placement (branch bar) is outside its sidebar too. |
| D-d | rows carry `cursor:grab` only | `.dragging` adds `cursor:grabbing` | U01b-S08's ruled addition. |
| D-e | no keyboard reorder | `Alt+↑/↓`, `Alt+Shift+↑/↓` | U01b-S12 (spec-derived: drag must not be the only path). |
| D-f | closing a dialog removes it instantly | `.closing` plays `popOut .14s` before `hidden` | Q5 ruling; `prefers-reduced-motion` skips the wait. |
| D-g | no `--input` token (referenced, never defined) | defined in both themes (`#f5f5f538` / `#1c1c1c3d`) | Q18 / U01a-T05. |
| D-h | menu rows still look clickable when filtered to nothing | `没有匹配的条目` row (`.newmenu-empty[hidden]`) | Q4's filtering needs an honest "no result" state, not an empty white box. |

## 8. Missing frames / open questions (reported, not faked)

1. **Per-row ordering.** `folder` has `position` (`folder.create(position)`) but no update path;
   `bot` has no position field at all. Consequence: reordering *within* a list is a view-level
   interaction that reverts; only cross-folder Bot moves persist. Proposed frame (not invented here,
   D04 owns the contract): `bot.update` with a `position` field, or `folder.reorder {folderIds}` +
   `bot.reorder {botIds}`.
2. **Un-filing a Bot.** `bot.update` skips `folderId: null` (`protocol_rpc.BotsService.update`:
   `if params.get("folderId") is not None`), so "drag a Bot out of a folder" cannot be persisted.
   Proposed: treat an explicit `null` as "clear the folder" (one-line change in the D04 handler).
3. **`#repo-upstream`** has no parameter in `repo.bind` (§4.14.1) and **repo members** have no frame
   (`bot.create` can set `originRepoId`, but that creates a Bot). The add-repo dialog captures both
   and says what it could not send.
4. **Group creation is two frames** (`group.create` then `group.members.add`). If the second fails the
   group exists without members — the dialog reports the failure and keeps the created group visible
   in the rail (the group is real; the UI does not pretend the members were added).
5. **Code-page About sidebar** is a skeleton (U04 owns the page content); only its collapse behaviour
   is in this slice.
