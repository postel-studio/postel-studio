# U07 · Settings dialog — five real settings, `M5`-disabled rest, live `system` theme

- **Milestone** M4 · **Slice** U07 (doc 15 §4 E6) · **Depends on** U01b (merged `909e3f3`),
  D04 (merged `4b32a5d`, incl. `settings.get` / `settings.set`), U00 (checklist merged `858c579`)
- **Timeline**: tree `tree-92eb356242ea5b26`, task `task-37`
- **User path**: the user clicks the gear in the rail footer → a **centered 7-pane settings panel**
  opens on the prototype's language (`232px + 1fr`, `1040×700`, radius 20). They change the
  **provider/model**, the **approval mode**, a **repository's review policy**, read the
  **memory/workspace** facts of the running kernel, and switch **appearance** to 浅色 / 深色 / 系统.
  Every one of those five is a real value: provider/model and approval mode round-trip through
  `settings.set` → `settings.json` → `settings.get` (and the provider/model a **new run** uses is
  the one just saved), a review policy round-trips through `repo.update` → `repo.get`, appearance
  survives a reload and `系统` follows the OS **live**. Everything else that *looks* interactive is
  `disabled` and carries an `M5` tag — never a silent no-op, never a placeholder toast.
- **Baseline**: `docs/design/prototype/postel-studio-proto-v3.html` (D29). Markup, class names,
  metrics, durations and copy below are copied from `#settings-modal` (`P:1946–2061`), `.st-*`
  (`P:806–849`), the theme JS (`P:2069–2094`) and the nav JS (`P:2367–2380`).
- **Rulings honoured**: §17 **Q13** (only model/provider, approvals, repositories, memory/workspace
  and appearance may work; everything else is `M5`-disabled) and **Q14** (`system` must follow live
  OS changes through a `matchMedia` listener, not a one-shot resolve).

## 1. Scope, and what this slice deliberately does not do

In scope (24 checklist rows `U07-S01…S24`, [`22-ui-parity-checklist.md`](../22-ui-parity-checklist.md) §12):

1. **Entry point** (§2 D1): the rail footer (`#open-settings`) — the only entry, as the checklist
   row U07-S21 requires. Two sibling footer items come with it (`.crail-me`, `连接应用`); the
   latter has no frame and ships **disabled** with an `M5` title (U01a-S10 owns its look).
2. **The dialog** (§2 D1/D2): `.modal` mask + `.st-panel`, 7 nav items in the prototype's order and
   copy, `.st-head` with `#st-title` / `#st-desc`, seven `.st-pane` sections, the prototype's
   `.st-card` / `.st-row` / `.st-seg` / `.st-switch` / `.st-tag` / `.st-mono` / `.st-btn` / `.st-select`
   metrics, and the shared dialog close paths (mask / `✕` / `Escape`, ~140ms exit, focus back to the
   gear).
3. **Five real settings** (§2 D3): appearance, model/provider, approvals, repositories,
   memory/workspace — mapped onto the frames that actually exist (§4.14.1) or, where the kernel
   only *reads* (memory/workspace), onto the real read frames.
4. **`M5` discipline** (§2 D4): 侧栏密度, 语言, 时区, the four chat switches, 本机账户 编辑,
   备用模型 / 模型提供商 添加, 添加规则, 检查更新 and the 导出 / 导入 row are `disabled` (real
   `disabled`, no handler, not focusable) and each carries an `M5` tag with the honest copy.
5. **Theme** (§2 D5): 系统 / 浅色 / 深色 writes `document.documentElement.dataset.theme` through the
   existing token scheme, persists to `localStorage["postel.theme"]`, is applied by a `<head>`
   bootstrap **before first paint**, and `系统` follows `matchMedia("(prefers-color-scheme: dark)")`
   **live** (Q14).
6. **Save semantics** (§2 D6): server truth re-render, in-flight lock, mapped error text, and a
   distinguishable `已断开：设置未知` state (settings are *not* silently kept or silently lost).

Out of scope, and where it lands:

| Not here | Why, and where it lands |
|---|---|
| A **server-side** appearance/density/language/timezone/chat-pref key | `SETTINGS_KEYS` is exactly `{defaultProvider, defaultModel, defaultApprovalMode}` ([`07-api-contract.md`](../07-api-contract.md) §4.14.1, D04 §3 D17). Adding a key is a **contract change** owned by a D-slice, not by a web slice; inventing one here would be a schema/key lie. Appearance therefore persists where the prototype keeps it (`localStorage`, U07-S09/S10) and the row that asks for server-side appearance (U07-S19) stays `todo` — reported in §7. |
| 侧栏密度 actually changing row height | Q13 excludes it. A density that changed the rail would also be a **server-less** preference touching U01a's frozen rail rules; U07-S22 allows "or the control is `disabled` with an M5 tag". |
| 语言 / 时区 as selects | i18n is out of scope (doc 15 §1.2). U07-S23 says: if only one option exists, render it as a read-only value. |
| Opening `MEMORY.md` in an OS editor | The kernel has no shared `MEMORY.md`; memory is per-Bot (`<state root>/bots/<bot>/charter.md`). The product's honest equivalent is **opening the charter text inside the pane** (`memory.charter.get`, read-only `<pre>`), which is what ships (§2 D3). The prototype's shared-note feature is recorded as `M5`. |
| 受保护路径 rule editing | `repo.update` accepts `protectedPaths` **per repo**, and the integration gate already enforces the domain default list. The app-level rule editor has no frame → `M5`; the row states the real source of truth. |
| 检查更新 / 自动更新 | Out of this phase (doc 15 §1.2). Stays the prototype's own `disabled` + `已是最新`. |
| Bot-scoped settings tab inside the Bot page (U02) | U02 owns it. U07-S21 asserts the **global** dialog is app-scoped and has exactly one entry; the Bot tab, when U02 lands, is bot settings and must not be folded into this dialog. |
| Any edit under `api/` | Write scope is `src/postel_studio/web/`. The files/gaps this slice would need from the kernel are reported in §7 instead of patched. |

## 2. Decisions (contract — implementation may change shape, not these names)

### D1 · Entry, ids and geometry

Rail footer (prototype `P:1078–1085`, `.crail-foot` `P:881–886`):

```html
<div class="crail-foot">
  <button class="crail-me" type="button" title="本地用户"><span class="me-av">毛</span><span class="me-t">毛</span></button>
  <button class="crail-connect" type="button" disabled aria-disabled="true"
          title="连接应用属于 M5"><svg …></svg>连接应用<span class="m5">M5</span></button>
  <button class="crail-ibtn" id="open-settings" type="button" title="设置" aria-label="设置"
          aria-haspopup="dialog" aria-expanded="false"><svg …></button>
</div>
```

`.crail-me` shows the local identity the kernel actually has: `local` (a loopback-only kernel has no
remote account), and the label is the single character `本` — **not** a fabricated user name (the
prototype's `毛` is its own fixture). `连接应用` is disabled with an `M5` tag: there is no frame for
"connect this app to something", and the prototype's button has no handler.

Panel geometry, verbatim (`P:806`):

```css
.st-panel{position:relative;width:1040px;max-width:calc(100vw - 40px);height:700px;
  max-height:calc(100vh - 60px);display:grid;grid-template-columns:232px minmax(0,1fr);
  overflow:hidden;background:var(--bg);border:1px solid var(--line);border-radius:20px;
  box-shadow:0 24px 60px rgb(0 0 0 / 35%)}
```

The panel reuses the slice's existing `.modal` (both dialogs and settings are `place-items:center`,
mask `rgb(0 0 0 / 50%)` + `fadeIn .18s`). **U07-S02 deviation (deliberate, recorded):** the
prototype's `.st-panel` carries **no** animation while the four create dialogs `popIn .2s`; the
checklist allows "match the dialogs or record the exception" — this slice **matches the dialogs**
(one panel language, one motion language) and records it in §8 D-a.

### D2 · Control styles, verbatim (plus two additions)

`.st-nav` / `.st-nav-item` / `.st-nav-foot`, `.st-head` / `.st-x`, `.st-panes` / `.st-pane.on`,
`.st-sec` / `.st-sec-h` / `.st-card` / `.st-row` / `.st-lab` / `.st-sub`, `.st-seg` / `.st-seg button`,
`.st-switch` (`40×24`, knob `20px` at `2px`, `translateX(16px)`, `.15s ease`), `.st-select`,
`.st-btn` (`30px`, radius 8, `disabled{opacity:.5}`), `.st-tag` / `.st-tag.ok`, `.st-mono`,
`.st-empty` — every value from `P:807–849`.

Two **additions**, both forced by "the five must actually work":

| Addition | Why |
|---|---|
| `.st-input` — the same box as `.st-select` (`height:30px;border-radius:8px;border:1px solid var(--line);background:var(--bg)`) | The model/provider control must accept a value that `model.list` does not advertise (production's registry is empty until a config loader exists, §7). A `<select>` with zero options cannot express "type the model id". Same look, same row rhythm. |
| `.st-pre` — `mem:0;padding:10px 12px;border:1px dashed var(--line);border-radius:10px;font-family:var(--mono);font-size:11.5px;line-height:17px;white-space:pre-wrap;max-height:220px;overflow:auto` | The 记忆 pane opens the charter **in place** (§1); it needs a read-only text surface with a token border. Content is `textContent` only (charter is user-editable = untrusted). |

`M5` tagging: a disabled control keeps `.st-btn`/`.st-seg`/`.st-switch` styling, gets the real
`disabled` attribute (or `aria-disabled="true"` on the segmented buttons, which are real
`<button disabled>`), and its row carries `<span class="st-tag">M5</span>` **and** a `title` that
says why. No handler is bound; nothing fires a toast.

### D3 · The five settings → the frames that own them

| Area | Control (pane) | Frame | Persistence | Verified by |
|---|---|---|---|---|
| appearance | 外观 `.st-seg` 系统/浅色/深色 (通用) | — (client preference) | `localStorage["postel.theme"]` + `documentElement.dataset.theme` | U07-S09/S10 |
| model / provider | 提供商 `.st-input` + 主模型 `.st-select`/`.st-input` (模型) | `settings.get` / `settings.set {defaultProvider, defaultModel}` | `<state root>/settings.json` (D17) | U07-S12/S19 |
| approvals | 审批模式 `.st-seg` 从不询问/自动/询问 (审批) | `settings.set {defaultApprovalMode}` | `settings.json` | U07-S13/S19 |
| repositories | 已绑定 count + one 评审策略 `.st-seg` per bound repo (仓库) | `repo.list` / `repo.get` + `repo.update {repoId, reviewPolicy}` | `repos` row (V01) | U07-S14 |
| memory / workspace | charter text + `memory.context.preview` budget + state root + `worktree.list` count | `bot.list`, `memory.charter.get`, `memory.context.preview`, `worktree.list` | read-only (kernel facts) | U07-S15/S16 |

The model/provider control has three shapes, chosen from **real** data, in this order:

1. `model.list` non-empty → `.st-select` with one `<option>` per descriptor (`value` is the model id,
   `data-provider` the provider) and the provider row shows the descriptor's provider. Choosing a
   model writes **both** keys (a model id belongs to a provider).
2. `model.list` empty (production today: no config loader populates the registry) → `.st-input`
   for provider and `.st-input` for model, seeded from `settings.get`. Saving writes them verbatim.
   The row's `.st-sub` states the consequence honestly: "运行时会在启动前按这个组合解析；组合错了
   这一跑会以 ADAPTER_UNAVAILABLE 失败，不会编一个模型。"
3. A saved pair that `model.list` does not contain (non-empty registry) → the same inputs, with the
   `.st-sub` warning `内核没有登记这个模型` (the value is still saved: the kernel stores the user's
   declaration, D04 §3 D17).

Approval mode: the three segments map to `never` / `auto` / `ask`; `.on` follows
`settings.defaultApprovalMode` from the server, and the copy under the row is the prototype's
(`自动：符合任务的动作直接执行，越界或不可逆时询问。`). **Contract note (reported, §7):** the
kernel stores and returns this value (`settings.get`) but a **run** takes its approval mode from the
Bot row (`runs.py: _spec_for` → `bot.approval_mode`), not from the app default, so "the approval
mode is visible to a run" is only true per-Bot today. This slice therefore proves *persistence +
kernel visibility* for approval mode and *run visibility* for provider/model, and says so.

Repositories: `repo.list` gives the count; each bound repo row carries its **own** `.st-seg`
`manual / assisted / auto` because D04's `reviewPolicy` is a **per-repo** column (`repo.get` /
`repo.update`). This is a deliberate deviation from the prototype's single "默认评审策略" segmented
(§8 D-b): an app-wide default has no key, and Q13 requires repositories to *work*, not to pretend.
`repo.list`'s M3 payload has no `reviewPolicy`, so each row is filled from `repo.get` (capped at 20
rows; beyond that the pane says `只显示前 20 个仓库`).

Memory: `bot.list` (global roster) → the Bot is the rail selection when it is a Bot, else the first
row. `memory.charter.get` gives the charter text (shown in `.st-pre` after 打开), and
`memory.context.preview` gives `totalBytes` against the kernel's own budget (`64 KiB`,
`memory/inject.py: INJECT_BUDGET_BYTES`) — the prototype's `12.4 / 64 KiB` with a real numerator.
An empty roster says `还没有 Bot` (honest empty), never a fabricated `12.4`.

Workspace: 状态根 is the **real absolute** state root (injected, not `~/.postel` pretending);
每个 Bot shows the structural fact `1 个 worktree`; 当前工作区 shows the real count summed over
`worktree.list` of the bound repos; `checkout 上限` and `受控 reset` carry the kernel's honest status
(`M5` / `仅 Bot 工作区`, the latter a domain fact — `release` never forces).

### D4 · `M5` copy, one source

| Row | Rendered | Copy / tag |
|---|---|---|
| 侧栏密度 | `.st-seg` 舒适/紧凑, both `disabled` | `M5` + title `侧栏密度属于 M5（Q13）` |
| 语言 | `.st-mono` `简体中文` | `M5` (i18n out of scope, doc 15 §1.2) |
| 时区 | `.st-mono` `Asia/Shanghai` | `M5` |
| 聊天 4 switches | `.st-switch` with `input disabled` | one `M5` tag per row + `M5` in the pane's section head? **No**: one tag per row, title `聊天偏好属于 M5（U02 之后由会话层决定）` |
| 本机账户 编辑 | `.st-btn disabled` | `M5` |
| 备用模型 / 模型提供商 添加 | `.st-btn disabled` | `M5` (prototype's own sub copy already says `（M5）`) |
| 受保护路径 | `.st-tag` `永远询问` (not a control) | real: domain default list |
| 添加规则 | `.st-btn disabled` | `M5` |
| 检查更新 | `.st-btn disabled` | `已是最新` (the prototype's own disabled state) |
| 导出 / 导入 | `.st-tag` `M5`, row `.st-sub` `本地数据打包与恢复，M5 落地。` | U07-S24's exact copy, **no button** |
| 连接应用 (footer) | `.crail-connect disabled` | `M5` |

### D5 · Theme: resolved `data-theme`, live listener, no first-paint flash

Three pieces, one source of truth:

1. **Head bootstrap** (first `<script>`, inside `<head>`, before any body markup):
   reads `localStorage["postel.theme"]` (default `dark`, the prototype's default), resolves
   `system` against `matchMedia("(prefers-color-scheme: dark)")`, writes
   `document.documentElement.dataset.theme = resolved` — so the first paint already uses the
   stored choice (U07-S10). Every access is `try`/`catch`: a blocked `localStorage` degrades to
   `dark`, never a console error.
2. **Tokens**: the dark palette stays on `:root`; the light palette is declared in
   `@media (prefers-color-scheme: light) { :root:not([data-theme="dark"]) { … } }` (the no-JS
   fallback and the `system` path) **and** in `:root[data-theme="light"] { … }` (the explicit
   choice). The two blocks are byte-identical; `tests/test_u07_settings.py` asserts it so they cannot
   drift (a duplicated palette with no guard is how themes rot).
3. **Live `system`** (Q14): the settings module keeps
   `matchMedia("(prefers-color-scheme: dark)")` and its `change` listener; while the mode is
   `system` the listener re-resolves and re-applies. Flipping the OS while the dialog is open
   repaints immediately (boundary B5).

`applyTheme(mode)` always stores `mode` (not the resolved value) and writes the **resolved** value
to `dataset.theme`; the segmented control's `.on` follows `mode`.

### D6 · Save semantics

`settings.get` runs on every `connected` transition (next to `loadRepos()`); the response is
**server truth**: `currentSettings` and the controls are re-rendered from it.

A change sends one frame:

| Control | Frame |
|---|---|
| 外观 segments | none (localStorage) |
| 提供商 / 主模型 | `settings.set {defaultProvider?, defaultModel?}` |
| 审批模式 | `settings.set {defaultApprovalMode}` |
| 仓库 评审策略 | `repo.update {repoId, reviewPolicy}` |

While a write is in flight the pane's controls are `disabled` (`设置保存中…` in `#st-note`), so two
writes cannot interleave. On `ok` the reply **replaces** the state (no optimistic divergence); on an
error the mapped `ERROR_TEXT` code text is shown in `#st-note[data-tone="error"]` and the control is
re-rendered from `currentSettings` (rollback). When the socket is not open `request()` returns
`null` → the pane shows `已断开：设置未知` and disables every wired control; the `disconnected`
transition does the same proactively (no silent keep, no silent loss).

## 3. Acceptance → test mapping

Artefacts: `tools/acceptance/u07_settings.mjs` (real Chrome + real kernel; `CHECK` labels carry the
row id, `dom:u07_settings.mjs#U07-Sxx` = the CHECK labelled `Sxx`), `tests/test_u07_settings.py`
(text contract + real frames over a real kernel) and `docs/design/shots/u07/*.png`.

| Checklist row | Acceptance (what the artefact proves) | Proof artefact |
|---|---|---|
| U07-S01 | Gear opens `#settings-modal`; panel `232px + 1fr`, `1040×700`, `max-width:calc(100vw-40px)`, `max-height:calc(100vh-60px)`, radius 20, centred ±1px at 1440×900 and 1280×800 | `dom:u07_settings.mjs#U07-S01` |
| U07-S02 | Mask `fadeIn .18s`; panel animates with the dialogs (`popIn .2s`, deviation §8 D-a) then identity | `css:u07_settings.mjs#U07-S02` |
| U07-S03 | Exactly 7 nav items, prototype order + copy, each with an inline `<svg>`, footer `Postel Studio · 0.2.0` | `dom:u07_settings.mjs#U07-S03` |
| U07-S04 | Nav click swaps `.st-pane.on`, sets `#st-title` / `#st-desc` from `data-title`/`data-desc`, moves `.on` | `dom:u07_settings.mjs#U07-S04` |
| U07-S05 | `.st-row` min-height 52 / padding 12px 16px / label 13px·19px / `.st-sub` 11.5px muted / `.st-card` radius 14 / `.st-sec-h` 12px 600 muted | `css:u07_settings.mjs#U07-S05` |
| U07-S06 | `.st-seg` track `--bg-muted`, padding 3, gap 2; active `--bg` + `0 1px 2px rgba(0,0,0,.12)` + 500; button 26px / 12px | `css:u07_settings.mjs#U07-S06` |
| U07-S07 | `.st-switch` 40×24, knob 20px at 2px, `translateX(16px)`, track/knob transition `.15s ease` | `css:u07_settings.mjs#U07-S07` |
| U07-S08 | 通用 pane: 本机账户(编辑 disabled M5), 外观(real), 侧栏密度(M5), 语言/时区 mono+M5, 4 chat switches (M5), 仅本地回环 已启用, 导出/导入 M5 | `dom:u07_settings.mjs#U07-S08` |
| U07-S09 | 系统/浅色/深色 writes `dataset.theme`, persists `postel.theme`, `system` follows an **emulated OS flip while open** | `dom:u07_settings.mjs#U07-S09` |
| U07-S10 | Theme survives reload; the head bootstrap applies it before the app renders | `dom:u07_settings.mjs#U07-S10` |
| U07-S11 | Contrast ≥4.5:1 for 13px body and 11.5px `.st-sub`, ≥3:1 for the focus ring, in **both** themes, measured on the rendered dialog | `css:u07_settings.mjs#U07-S11` |
| U07-S12 | 模型 pane: provider + main model are real controls seeded from `settings.get`; 备用模型/提供商 添加 are M5 | `dom:u07_settings.mjs#U07-S12` |
| U07-S13 | 审批 pane: 3 segments ↔ never/auto/ask, `.on` from the server, `settings.set` round trip; 添加规则 M5 | `dom:u07_settings.mjs#U07-S13` |
| U07-S14 | 仓库 pane: real 已绑定 count, per-repo 评审策略 writing `repo.update`, upstream card | `dom:u07_settings.mjs#U07-S14` |
| U07-S15 | 记忆 pane: charter opens in-pane (`memory.charter.get`), 注入 已启用, real budget vs 64 KiB | `dom:u07_settings.mjs#U07-S15` |
| U07-S16 | 工作区 pane: real absolute state root, 1 worktree per Bot, real worktree count, 上限 M5 / 受控 reset tag | `dom:u07_settings.mjs#U07-S16` |
| U07-S17 | 更新 pane: real version + `· M4`, 本地构建, 检查更新 disabled `已是最新` | `dom:u07_settings.mjs#U07-S17` |
| U07-S18 | Every interactive-looking control in the dialog is either wired (`data-wired`) or `disabled` with an `M5` tag; no control fires a toast | `dom:u07_settings.mjs#U07-S18` |
| U07-S19 | Provider/model/approval mode persist **server-side** and come back after reload; a **new run** uses the saved provider/model (`run.started`) | `run:u07_settings.mjs#U07-S19` + `tests/test_u07_settings.py` |
| U07-S20 | `Escape`, mask, `✕` close; focus returns to `#open-settings` | `dom:u07_settings.mjs#U07-S20` |
| U07-S21 | Exactly one entry (the rail footer gear); the dialog is app-scoped (`aria-label="设置"`, 7 app panes) | `dom:u07_settings.mjs#U07-S21` |
| U07-S22 | 侧栏密度 renders `disabled` with an `M5` tag (Q13) — not a silent no-op | `dom:u07_settings.mjs#U07-S22` |
| U07-S23 | 语言 / 时区 render as `.st-mono` values with an `M5` tag, not one-option `<select>`s | `dom:u07_settings.mjs#U07-S23` |
| U07-S24 | 导出 / 导入 is an `M5` tag with `本地数据打包与恢复，M5 落地。` and no button | `dom:u07_settings.mjs#U07-S24` |

## 4. Boundary matrix

| # | Boundary | Expected |
|---|---|---|
| B1 | `settings.json` **absent** | `settings.get` answers the defaults (provider/model `null`, approval `ask`); the dialog renders `未配置` + `询问`, no error |
| B2 | `settings.json` **corrupt** (`{` on disk) | Kernel degrades to defaults (D17); the dialog renders defaults, never a crash or a 500 |
| B3 | **Unknown provider / unsupported model** saved | Accepted and persisted (the kernel stores declarations); the row shows the `内核没有登记这个模型` warning; a run then fails honestly with `ADAPTER_UNAVAILABLE` (no invented model) |
| B4 | **Approval mode** changed to `never` then reloaded | Segment `.on` = 从不询问, `settings.get` = `never` (kernel-visible) |
| B5 | **Theme flipped while the dialog is open** (and an OS flip under `system`) | Dialog repaints in place, pane/nav state untouched, `.on` follows the mode |
| B6 | **Tiny viewport** (`1024×600`) | Panel fits `calc(100vw-40px)`/`calc(100vh-60px)`, nav scrolls, panes scroll, nothing clipped |
| B7 | **Keyboard only** | Tab reaches the gear → Enter opens → Tab reaches nav items and controls → `Escape` closes with focus back on the gear; the disabled controls are skipped by Tab |
| B8 | **Reload while saving** | Server truth wins: the reloaded dialog shows the kernel's stored value (saved or not — never a half-applied UI) |
| B9 | **Disconnected while saving** | `已断开：设置未知` + every wired control disabled; no fabricated success, nothing kept silently |
| B10 | **0 bound repos / 0 Bots** | 仓库 pane says `还没有绑定仓库`; 记忆 pane says `还没有 Bot`; no fabricated counts (honest empty) |
| B11 | **Many bound repos** (>20) | First 20 review-policy rows + `只显示前 20 个仓库` note; the count still shows the real total |
| B12 | **`localStorage` blocked** | Theme falls back to `dark`, no console error; the rest of the dialog works |

## 5. Executable evidence

Filled in by the implementation commit of this branch (09 §3.4: numbers are pasted from the command
that produced them, never remembered).

```text
$ uv run pytest tests/test_u07_settings.py -q
23 passed                                        # 文本契约 20 + 真帧/坏文件 3

$ node tools/acceptance/u07_settings.mjs
浏览器：Google Chrome 157.0.8103.78（/home/postel/.local/bin/google-chrome）
✅ U07 浏览器验收全部通过（32 项 CHECK：居中/几何两档视口 / 7 项导航与切换 / 控件度量 /
   五个真设置 / system 跟着 OS 当场变 / 两套对比度 / M5 真 disabled / 刷新后仍在 /
   断连=设置未知 / 三条关闭路径 / 纯键盘）
截图：docs/design/shots/u07/01…11.png（11 张：暗/浅/系统 1440×900、模型、审批、仓库、记忆、
      更新、断连、1280×800、1024×600）

$ uv run pytest tests/test_reverse_checks.py -q
175 passed    # 含新增的 U07 #1/#2：拆掉 settings.set 与摘掉 M5 的 disabled 都会让目标测试变红

$ bash scripts/check.sh all
（见 PR 的 CI；本地 lint/format/types/test/docs/layers/codemap/secrets/build 全绿）
```

关键数字（都是命令输出里抄的，不是回忆）：面板 `1040×700`、网格 `232px + 806px`
（含 1px 边框，`232 + 806 = 1038`）、1440×900 与 1280×800 都居中 ±1px、1024×600 收成
`984×540`；两套主题的正文对比度 `15.8:1`（浅）/ `15.5:1`（暗），11.5px 元数据 `6.1:1` /
`6.3:1`，焦点环 `7.5:1`；面板内 26 个控件里 `15` 个接线、`11` 个真 `disabled`，**0 个静默无效**；
`system` 下 OS 翻转后 `body` 背景当场从 `rgb(255,255,255)` 变 `rgb(15,17,21)`（两种都验）。

## 6. Reverse injections

| # | Claim | Injection | Test that must go red |
|---|---|---|---|
| U07 #1 | "settings persist through the frame" | replace the `settings.set` request in the save path with a local assignment (`currentSettings = …` only) | `tests/test_u07_settings.py::test_page_saves_through_settings_set` |
| U07 #2 | "`M5` controls are disabled, not silent" | drop `disabled` from the 侧栏密度 segmented buttons (leaving the `M5` tag) | `tests/test_u07_settings.py::test_page_m5_controls_are_really_disabled` |

Both are text-contract tests; the *behaviour* claims are proven in the browser (real disabled state,
Tab skipping, no toast), the injections prove the tests cannot stay green once the claim is removed.
`tests/test_reverse_checks.py` is append-only — the two rows go at the end of `INJECTIONS`.

## 7. Missing frames / gaps (reported, not faked)

1. **No app-level settings keys beyond three.** `SETTINGS_KEYS` = `defaultProvider`,
   `defaultModel`, `defaultApprovalMode` (07 §4.14.1, D04 D17). Appearance (and any density /
   language / timezone / chat preference) has **no server key**, so U07-S19's "appearance … persist
   server-side" cannot be satisfied without a contract change. Shipped alternative: the prototype's
   own `localStorage` theme, plus `settings.set` for the three keys that exist. Proposed (for a
   D-slice): `appearance`, `density`, `locale`, `timezone`, `chatPrefs` as additional keys, or a
   dedicated `ui.prefs` method.
   — **Landed in M5** by [`U07s19-settings-keys.md`](U07s19-settings-keys.md): `density`, `locale`,
   `timezone`, `chatPreferences` are real keys, the page renders them on `<html>` before first
   paint, and the two chat switches with a consumer are wired. The theme half had already landed as
   `settings.theme` (D04b D11).
2. **`defaultApprovalMode` has no run-level consumer.** `runs.py::_spec_for` reads
   `bot.approval_mode`; nothing reads `settings.default_approval_mode` except `settings.get`. The
   dialog persists and re-reads it, and says so; wiring it (e.g. as the default for `bot.create`, or
   as a fallback in `_spec_for`) is an `api/` change outside this slice's write scope.
3. **`model.list` is empty in production.** `create_app` builds `ModelsService` over
   `ProviderRegistry.from_mappings([])` and `server.py` passes no registry, so the model pane cannot
   offer a real dropdown until a config loader exists. Shipped: seeded text inputs + the `model.list`
   select when a registry *is* injected.
4. **No shared `MEMORY.md`.** Memory is per-Bot `charter.md` (`storage/paths.py`), and there is no
   frame to open a file in an OS editor. Shipped: the charter text opens **in the pane**; the
   shared-note feature is `M5`.
5. **No app-wide review-policy default and no `checkout` cap setting.** `reviewPolicy` is a `repos`
   column (`repo.update` per repo); `worktree` has no "max concurrent" setting. Shipped per-repo
   (real) and `M5` / structural-fact copy respectively.
6. **`repo.list`'s M3 payload has no `reviewPolicy`**, so each policy row costs one `repo.get`
   (capped at 20 rows + a note). A `reviewPolicy` field on `repo.list` would remove the fan-out.
7. **Rail footer sibling `连接应用`** has no frame; it ships disabled with an `M5` tag rather than as
   a dead button (U01a-S10's row still owns its look).

## 8. Deviations from the prototype (deliberate, each with a reason)

| # | Prototype | Shipped | Why |
|---|---|---|---|
| D-a | `.st-panel` has no animation rule (`P:806` vs `.modal-panel`'s `popIn` at `P:992`) | the panel uses the shared `.modal-panel` language (`popIn .2s`) | U07-S02 explicitly allows "match the dialogs or record the exception"; one panel language beats two. Recorded here. |
| D-b | one 默认评审策略 segmented for the whole app (`P:2019`) | one segmented **per bound repo** | `reviewPolicy` is a per-repo column in the frozen contract; an app default has no key, and Q13 requires the repositories setting to be real (§7.1/§7.5). |
| D-c | 主模型 is a read-only `.st-mono` (`P:1996`), 提供商 shows `DeepSeek 已连接` | editable provider/model controls + the **real** configured provider with `已连接`/`未配置` from `agent.list` | Q13 requires model/provider to work; a read-only display cannot. No brand is invented (the kernel's provider id is `openai_chat`). |
| D-d | `语言` / `时区` are single-option `<select>`s | `.st-mono` values + `M5` tag | U07-S23; a one-option select is a lie about a choice. |
| D-e | `MEMORY.md` + 打开 opens an editor | `charter.md` + 打开 renders the text in `.st-pre` | The kernel has no shared `MEMORY.md` and a browser cannot open a local file; showing the real text is the honest equivalent (§7.4). |
| D-f | rail footer chip shows `毛` / `毛` (the prototype's fixture) | chip shows `本` / `local` | The kernel is loopback-only (`05 §1.1`); a fabricated user name would be worse than the truth. |
| D-g | 检查更新 disabled `已是最新` | kept exactly | No auto-update in this phase (doc 15 §1.2). |
| D-h | `.st-select` is the only input box | `.st-input` + `.st-pre` added (§2 D2) | The five must be real; the two additions reuse the same tokens/metrics. |
