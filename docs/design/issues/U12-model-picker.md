# U12 · 模型选择进输入框与 Bot 右侧面板（issue #124 后续）

- **Milestone** M4 · **Slice** U12 · **Timeline** tree `tree-92eb356242ea5b26`, task `task-68`
- **Branch** `feat/u12-model-picker` · **Base** `main` `d1c5685ed` (D08 merged: the provider
  registry, `provider.list` and the `settings.defaultReasoning` consumer are real)
- **Issue**: [#124](https://github.com/postel-studio/postel-studio/issues/124) — 「模型选择可以在
  对话框，也可以在 bot 右边设置界面，模仿 dsh（那个启动团队协作按钮就算了）」
- **Upstream**: [D08](D08-provider-models.md) §2 D5 (the resolution order Bot → default →
  environment), §2 D7 (`defaultReasoning` → `reasoning_effort`), §4 (`provider.list` payload);
  [U02](U02-chat.md) (the composer + right panel this slice extends), [U03](U03-mentions.md)
  (the one existing popover + search + keyboard pattern, reused rather than re-invented),
  [U07](U07-settings.md) (the settings dialog this slice links into)
- **Sibling, not this slice**: U11 owns the **settings → 模型 pane** rewrite. U12 and U11 write the
  same two settings keys and nothing else; neither owns the other's surface.

## 0. What the user asked, and what this slice is

| User words | Surface this slice builds | Not this slice |
|---|---|---|
| 「模型选择可以在对话框」 | the Bot composer's bottom row: `模型  <current>  Default  ⌄` opening a searchable, provider-grouped picker | the settings dialog |
| 「也可以在 bot 右边设置界面」 | the Bot right panel's 设置 pane: rows `模型 <current> ›` and `推理等级 <current> ›` | `智能体团队协作` |
| 「模仿 dsh」 | the reference's shape: search box, muted provider section headers, current row highlighted, one shared popover | DSH's account/mode bookkeeping |
| 「那个启动团队协作按钮就算了」 | **no** team-collaboration affordance anywhere (asserted: `u12_model_picker.mjs#no-team-row`) | team feature |

The prototype (`prototype/postel-studio-proto-v3.html`, frozen) has no model picker, so every
`U12-*` row in [22 §20](../22-ui-parity-checklist.md) is `spec-derived`, not fidelity.

## 1. D1 — where the selection is stored: `settings.set {defaultProvider, defaultModel}`

**Decision: the picker writes the two settings keys; there is no per-thread override.**

Reasons, in the order they decided it:

1. **D08 D5 already defines the slot.** `settings.defaultProvider` / `settings.defaultModel` are
   level 2 of the documented resolution order, consumed identically by the chat path
   (`RunsService._spec_for` → `provider_service.resolve`) and the Bot-task path
   (`NativeSession`). Selecting a model there makes *that* endpoint with *that* key win for the
   next run — on both paths, with the same code. `defaultReasoning` is the same story for
   `reasoning_effort`.
2. **No new frame.** A per-thread override would need a frame plus a column plus a resolution
   level that D08 explicitly did not add; Q13's rule is that an affordance ships with its real
   consumer, and the real consumer already exists for the settings keys. Inventing a third
   storage location would also give the settings pane and the picker two truths about "which model
   is current".
3. **Bot columns stay level 1.** A Bot that pins `provider`/`model` still wins; the picker is
   honest about it (D3 below) instead of pretending to override it. No UI in this tree can pin a
   Bot — `bot.create` takes name/permission/folder — so the pinned branch is a documented edge,
   not the normal path.
4. **Not localStorage.** Appearance may live in `localStorage` (Q24), a model may not: the kernel
   would never see it, which is exactly the "saved row that only decorates the page" defect Q13
   forbids.

Consequences written into the UI (D4): selecting a model says *where* it applies — 「新一跑的默认
模型」 — and the Bot panel's row shows the same value, because it reads the same key. Selecting in
the composer and selecting in the Bot panel are the same action; that is the point.

### 1.1 The `Default` marker

`Default` marks **"this is the model new runs use by default"**, i.e. the row (or the trigger) whose
`(providerId, modelId)` equals `settings.defaultProvider` / `settings.defaultModel`. It moves with
the selection. With no explicit default the trigger says 「未选择」 and no row carries the marker;
the run then falls through to Bot columns / the environment, which the footer states verbatim:
「当前：跟随 Bot / 环境」.

## 2. D2 — reference → element mapping

| Reference (DSH) | Element here | Notes |
|---|---|---|
| composer bottom row `模型  deepseek-v4.1-flash-1017  Default  ⌄` | `#bot-model-trigger` (`.rkb-model-trigger`) under the composer pill | native `<button>`, `aria-haspopup="listbox"`, `aria-expanded`, `aria-controls="model-picker"` |
| the popover itself | one `#model-picker` (`.mp-pop`) appended to the page body, anchored to whichever trigger opened it (`position: fixed`) | shared by the composer and the Bot panel; one implementation, not two |
| `搜索模型…` input at the top | `#model-picker-search` (`role="combobox"`), autofocused on open | filters display name **and** model id, case-insensitive |
| provider section header (`DeepSeek 账号` / `DeepSeek API` / `commandcode`) | `.mp-group` with `role="group"` + a muted `.mp-group-h` | header text = `provider.displayName`; a chip carries `keyState` when it is not `ok` |
| one row per model, current highlighted | `.mp-opt` (`role="option"`, `aria-selected`), display name = `model.displayName || model.modelId` | the id is shown as a second line when a display name exists (the reference shows ids; ours are configured) |
| trailing `›` in the panel row `模型 <current> ›` | `.rkb-kv.v` text + `›` | the whole row is the button |
| `推理等级 Default ›` | `#rp-settings` row `推理等级 <current> ›` | `Default` = `settings.defaultReasoning` is `null` |
| `智能体团队协作 开启 ›` | **absent** | out of scope; `u12_model_picker.mjs#no-team-row` asserts no such text survives |

## 3. D3 — truthful states (no silent no-ops, no empty list pretending to be a picker)

| State (source) | What the user sees | What must not happen |
|---|---|---|
| `provider.list` → `providers: []` | the list is **not** empty: title 「还没有模型提供商」 + one sentence + a button 「打开 设置 → 模型」 that opens the settings dialog on the 模型 pane | an empty list, or a row that does nothing |
| `provider.list` errors | 「读取模型提供商失败：<code text>」 + 「重试」 | an empty list, or a fabricated provider |
| provider `keyState: "missing"` | its group and models **are listed** (the list is the truth about the registry), every row `aria-disabled="true"` + `disabled` + reason 「密钥缺失 · 不能运行」, group chip 「密钥缺失」, `title` says where to fix it | a row that looks selectable and then fails at run time: selecting it would persist a default D08 resolves to `ADAPTER_UNAVAILABLE` |
| provider `keyState: "unreadable"` | same, reason 「密钥不可读 · 重新填一次」, group chip 「密钥不可读」 | collapsing "unreadable" into "missing" (D08 D3/D6 keeps them distinct; the copy keeps them distinct) |
| provider `models: []` | the group header + 「这个提供商还没有模型」 | inventing a model id, or hiding the provider (an empty group is information) |
| a model whose provider is `configured: false` | listed, disabled (row above) | `configured:false` looking like a working option |
| current default names a provider/model not in the list (deleted / hand-edited settings) | the trigger shows the raw ids; the footer says 「当前：<provider> / <model>（不在已登记的清单里）」 | silently snapping the label to some registered model |
| settings not read yet / disconnected | trigger 「读取中…」/「设置未知」, rows disabled with 「内核未连接，设置不可写」 | accepting a click that goes nowhere (`request` would return `null` silently) |
| write fails (`settings.set` error) | footer 「保存失败：<code text>」, the popover stays open, the trigger keeps the old value | closing as if it worked |
| Bot pins `provider`/`model` (D08 D5 level 1) | the row/trigger show the pinned model with a `Bot` marker; the picker footer says 「这个 Bot 固定用 <provider> / <model>」 and that the choice here is the default for other runs | claiming the picker overrides the Bot |

## 4. D4 — keyboard, focus and ARIA

| Key / moment | Behaviour |
|---|---|
| `Enter` / `Space` on the trigger | opens the popover, loads fresh `settings.get` + `provider.list`, focuses `#model-picker-search` |
| `↑` / `↓` (search box, and the popover generally) | moves the active option across provider groups (no wrap; both ends clamp), updates `aria-activedescendant` |
| `Home` / `End` | first / last option |
| `Enter` | selects the active option (or the first enabled one when none is active) and closes |
| `Escape` | closes, **focus returns to the trigger**, no write |
| `Tab` out of the popover | closes without stealing focus back |
| click outside / `resize` / page scroll | closes |
| closing after a successful selection | focus returns to the trigger (the picker is not a trap) |
| trigger after close | `aria-expanded="false"`; the label and `Default` marker are repainted from the *server's* `settings.set` response, never from the click |

ARIA: the search box is `role="combobox"` with `aria-expanded`, `aria-controls="model-picker-list"`,
`aria-autocomplete="list"`, `aria-activedescendant`; the list is `role="listbox"`; each provider is
`role="group"` with `aria-label=<displayName>`; each row is `role="option"` with `aria-selected`
and `aria-disabled`. Disabled rows stay in the accessibility tree with their reason as text, so a
screen-reader user learns *why* they cannot be chosen — not just that they cannot.

## 5. D5 — reasoning level chooser

`推理等级` opens the same popover in `data-mode="reasoning"` (no search box): 「默认（不选）」 plus
the levels the **resolved model row** maps (`models[].reasoning`, D08 D7), labelled 关闭 / 低 / 中 /
高 with the raw level as `title`. Choosing one writes `settings.set {defaultReasoning: level}`;
「默认（不选）」 writes `null` (D08 removes the parameter rather than guessing a level).

When the resolved model row has **no** `reasoning` mapping, the menu lists only 「默认（不选）」 and a
note 「这个模型没有登记推理档位」 — because D08 omits `reasoning_effort` in that case, and offering a
level that can never reach the wire is the Q13 defect. The row still shows the stored selection (it
is a setting), the menu explains whether it can take effect.

## 6. What this slice does **not** touch

- the settings dialog's 模型 pane (U11) — the picker only *links* to it;
- the group-chat composer: one group turn fans out to several Bots, so a single model choice there
  would be a promise the kernel cannot keep; the picker is on the Bot composer and the Bot panel
  where a run has one Bot;
- team collaboration of any kind (`启动智能体团队协作`, member/role UI);
- the `provider.*` write frames: U12 only reads `provider.list` and writes `settings.set`.

## 7. Verbatim copy (pinned by `tests/test_u12_model_picker.py`)

| Where | String |
|---|---|
| trigger prefix / tag | `模型` · `Default` |
| trigger, no explicit default | `未选择` |
| picker, no providers | `还没有模型提供商` / `先去设置里添加一个模型提供商。` / `打开 设置 → 模型` |
| picker footer link | `管理提供商和模型（设置 → 模型）` |
| provider chip, missing / unreadable key | `密钥缺失` / `密钥不可读` |
| row reason | `密钥缺失 · 不能运行` / `密钥不可读 · 重新填一次` |
| provider, zero models | `这个提供商还没有模型` |
| picker error | `读取模型提供商失败：` + `ERROR_TEXT[code]` |
| write error | `保存失败：` + `ERROR_TEXT[code]` |
| disconnected rows | `内核未连接，设置不可写` |
| panel card title / note | `模型与推理` · `改的是新一跑的默认模型（Bot 自己固定的模型优先）。` |
| reasoning row, unset | `Default` |
| reasoning menu, unset option | `默认（不选）` |
| reasoning menu, no mapping | `这个模型没有登记推理档位` |

No placeholder vocabulary ships (`M5`, `占位`, `TODO`, `未实现`, `coming soon`): the picker's
degraded states say what is true and what to do, and `u09_gate.mjs#no-placeholders` scans them.

## 8. Acceptance → test mapping

Browser (real Chrome, real kernel, real WS, real local OpenAI-compatible stub):
`tools/acceptance/u12_model_picker.mjs`, seeded by `tools/acceptance/u12_seed.py`
(`deepseek-account` = `keyState:"ok"`, `commandcode` = `keyState:"missing"`, `broken` =
`keyState:"unreadable"`, models with and without a reasoning mapping).

| Acceptance | Proof |
|---|---|
| composer bottom row shows the current model + `Default` | `dom:u12_model_picker.mjs#composer-trigger` |
| popover: search box, provider-grouped list, current highlighted | `dom:u12_model_picker.mjs#picker-groups` |
| search narrows by display name and id, case-insensitive | `dom:u12_model_picker.mjs#picker-search` |
| selecting writes `settings.set` and repaints the trigger and the panel | `dom:u12_model_picker.mjs#picker-select-persists` + `test:tests/test_u12_model_picker.py#test_selecting_a_model_writes_the_two_settings_keys_and_never_a_third_store` |
| the selection survives a reload (server truth, not page memory) | `dom:u12_model_picker.mjs#picker-persists-reload` |
| Bot panel rows `模型` / `推理等级` open the same picker / the level menu | `dom:u12_model_picker.mjs#panel-rows` |
| `推理等级` writes `defaultReasoning` and the **next run's request body** carries `reasoning_effort` | `dom:u12_model_picker.mjs#reasoning-wire` |
| `keyState != ok` rows are visible, disabled, and explain why | `dom:u12_model_picker.mjs#degraded-keys` |
| no providers → copy + affordance into 设置 → 模型 (not an empty list) | `dom:u12_model_picker.mjs#empty-state` |
| keyboard: focus in search, ↑/↓, Enter, Escape, focus back on the trigger | `dom:u12_model_picker.mjs#picker-keyboard` |
| ARIA: combobox/listbox/group/option + `aria-activedescendant` | `dom:u12_model_picker.mjs#picker-aria` |
| no team-collaboration affordance; the panel has exactly the two rows | `dom:u12_model_picker.mjs#no-team-row` + `test:tests/test_u12_model_picker.py#test_no_team_collaboration_affordance_ships` |

Reverse injections (`tests/test_reverse_checks.py` §U12): "the selection is not persisted" and
"the picker offers a model the provider does not have" each turn a **named** pytest test red.

Text-contract floor (`tests/test_u12_model_picker.py`): the page ships the popover skeleton, the
trigger, the two panel rows, the degraded copy above, and the write path
`request("settings.set", {defaultProvider, defaultModel})`; it contains no `defaultModel`-shaped
key other than the two settings keys (no third store), and no team copy.

## 9. DoD

- [ ] Spec is the branch's **first commit** (`docs(u12): …`).
- [ ] Composer picker + Bot panel rows work against the real `provider.list` / `settings.set`.
- [ ] Degraded states take the D3 shape (no empty list, no selectable dead provider, no silent
      no-op on a disconnected page).
- [ ] Keyboard path + ARIA proven in the browser run (not only in the text contract).
- [ ] `reasoning_effort` proven on the wire from a level chosen **in the UI**.
- [ ] New `U12-*` rows in 22 §20 with recomputed §1 counts; `u00_coverage.mjs` 8/8.
- [ ] Screenshots under `docs/design/shots/u12/`.
- [ ] `check.sh fast` while iterating, `all` once, `parity` once; code map updated.
- [ ] One PR, issue #124 referenced, **never merged**.

## 10. Open questions / notes

1. **Per-Bot model choice is not offered.** The kernel has no frame that says "this Bot uses this
   model" other than `bot.update` (identity config) — and no UI creates a pinned Bot. If a future
   slice adds a Bot-level model control, it belongs in the Bot panel next to 权限, not here.
2. **The composer picker is the Bot composer only.** The group composer fans a turn out to several
   Bots; picking one model there would be false. Repo chats read the same default, so they inherit
   the choice without a second control.
3. **Trigger repaint sources.** The trigger paints from the server's `settings.set` response (or a
   fresh `settings.get` on open), never from the click. A change made in the settings dialog while
   a Bot page is already open shows up on the next panel render / picker open; there is no
   cross-surface event for settings (D08 ships none).