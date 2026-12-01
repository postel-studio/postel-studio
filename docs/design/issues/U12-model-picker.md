# U12 · 模型选择进 Bot 右侧详情面板（issue #124 后续）

- **Milestone** M4 · **Slice** U12 · **Timeline** tree `tree-92eb356242ea5b26`, task `task-68`
- **Branch** `feat/u12-model-picker` · **Base** `main` `46bd53ed2` (D08 merged: the provider
  registry, `provider.list` and the `settings.defaultReasoning` consumer are real; U11 merged:
  the settings 模型 pane is real, so this slice only adds the Bot-detail quick selection and
  reuses U11's `默认` marker, reasoning vocabulary and the same `settings.set` path)
- **Issue**: [#124](https://github.com/postel-studio/postel-studio/issues/124) — the picker the
  user asked for when they said 「模型选择可以在对话框，也可以在 bot 右边设置界面，模仿 dsh（那个启动
  团队协作按钮就算了）」, then narrowed (see §0.1)
- **Upstream**: [D08](D08-provider-models.md) §2 D5 (the resolution order Bot → default →
  environment), §2 D7 (`defaultReasoning` → `reasoning_effort`), §4 (`provider.list` payload);
  [U02](U02-chat.md) (the Bot right panel this slice extends), [U03](U03-mentions.md) (the one
  existing popover + search + keyboard pattern, reused rather than re-invented),
  [U11](U11-model-panel.md) (the settings 模型 pane: provider CRUD, the `默认` badge, the
  推理档位 select, `PROBE_ERROR_TEXT`)
- **Sibling, not this slice**: U11 owns the **settings → 模型 pane**. U12 owns the **Bot detail
  panel's quick selection**. Both write the same settings keys and nothing else.

## 0. What the user asked, and what this slice is

| User words | Surface this slice builds | Not this slice |
|---|---|---|
| 「也可以在 bot 右边设置界面」 | the Bot right panel's 设置 pane: rows `模型 <current> ›` and `推理等级 <current> ›`, opening one searchable, provider-grouped picker | the settings dialog (U11) |
| 「模型选择可以在对话框」 — **later withdrawn, see §0.1** | nothing: the composer carries no model control at all | — |
| 「模仿 dsh」 | the reference's picker shape: search box, muted provider section headers, current row highlighted, one shared popover | DSH's account/mode bookkeeping |
| 「那个启动团队协作按钮就算了」 | **no** team-collaboration affordance anywhere (`u12_model_picker.mjs#no-team-row`) | team feature |
| 「单个bot模型选择彻底移动到右边详情界面，别留在对话框旁边」 | the picker lives **only** in the Bot's own detail panel | any composer-side trigger, label or popover |

The prototype (`prototype/postel-studio-proto-v3.html`, frozen) has no model picker, so every
`U12-*` row in [22 §21](../22-ui-parity-checklist.md) is `spec-derived`, not fidelity.

### 0.1 Scope change (recorded so it is not silently re-added)

The first cut of this slice shipped a DSH-shaped trigger in the Bot composer's bottom row
(`模型 <current> 默认 ⌄`). The user then ruled it out, verbatim:

> 「我改主意了，单个bot模型选择彻底移动到右边详情界面，别留在对话框旁边」

**Decision: per-Bot model choice lives in the Bot's own detail panel, not in the composer.**
The reason to keep in mind before "improving" this: a model selector in two places invites the two
surfaces to disagree about "the current model", and the composer is where a message is typed — not
where a Bot's identity is configured. The picker popover itself is unchanged and is opened from the
panel rows; `U12-S01` asserts the composer has no model control, so re-adding one fails the gate.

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
   storage location would also give the settings pane and the Bot panel two truths about "which
   model is current".
3. **Bot columns stay level 1.** A Bot that pins `provider`/`model` still wins; the panel is
   honest about it (D3) instead of pretending to override it. No UI in this tree can pin a Bot —
   `bot.create` takes name/permission/folder — so the pinned branch is a documented edge.
4. **Not localStorage.** Appearance may live in `localStorage` (Q24), a model may not: the kernel
   would never see it, which is exactly the "saved row that only decorates the page" defect Q13
   forbids.

Consequences written into the UI (D4): the panel's note says the choice is 「新一跑的默认模型」,
and the settings 模型 pane reads the same keys — one value, three entry points (settings pane,
Bot panel's 模型 row, Bot panel's 推理等级 row).

### 1.1 The `默认` marker, and which surface owns the default

The reference draws an English `Default` tag; this page renders **`默认`**. The UI is Chinese and
U11's settings 模型 pane already puts the same `默认` badge on the selected default provider, so one
word carries one meaning on both surfaces (a second spelling of the same fact is the drift §17
exists to stop).

`默认` marks **"this is the model new runs use by default"**, i.e. the row whose
`(providerId, modelId)` equals `settings.defaultProvider` / `settings.defaultModel`. It moves with
the selection. With no explicit default the panel row says 「未选择」 and no row carries the marker;
the run then falls through to Bot columns / the environment, which the popover footer states
verbatim: 「当前：跟随 Bot / 环境」.

**Ownership (Q28):** the settings 模型 pane (U11) owns *creating and repairing* providers/models and
hosts the `默认` badge plus the 推理档位 select (Q27); this slice owns *selecting* the default from
the Bot's own detail. Both write `settings.defaultProvider` / `defaultModel` / `defaultReasoning`
through `settings.set` — one owner per verb, one value, so the Bot panel and the settings pane
cannot disagree.

## 2. D2 — reference → element mapping

| Reference (DSH) | Element here | Notes |
|---|---|---|
| composer bottom row `模型 deepseek-v4.1-flash-1017 Default ⌄` | **absent** (§0.1): `.rkb-composer` holds only plus / input / send, and the page ships no model trigger id at all | asserted by `u12_model_picker.mjs#composer-has-no-model-control` |
| the popover itself | one `#model-picker` (`.mp-pop`) anchored to whichever panel row opened it (`position: fixed`) | one implementation; both rows open the same node |
| `搜索模型…` input at the top | `#model-picker-search` (`role="combobox"`), autofocused on open | filters display name **and** model id, case-insensitive |
| provider section header (`DeepSeek 账号` / `DeepSeek API` / `commandcode`) | `.mp-group` with `role="group"` + a muted `.mp-group-h` | header text = `provider.displayName`; a chip carries `keyState` when it is not `ok` |
| one row per model, current highlighted | `.mp-opt` (`role="option"`, `aria-selected`), display name = `model.displayName || model.modelId` | the id is shown as a second line when a display name exists |
| `模型 <current> ›` in the Bot panel | `.rkb-rowbtn[data-mp-row="model"]` in `#rp-settings`, value from `provider.list` + `settings.get` | opens the popover |
| `推理等级 Default ›` | `.rkb-rowbtn[data-mp-row="reasoning"]`, value `默认` when `settings.defaultReasoning` is `null` | opens the level list |
| `智能体团队协作 开启 ›` | **absent** | out of scope; `u12_model_picker.mjs#no-team-row` asserts no such text survives |

## 3. D3 — truthful states (no silent no-ops, no empty list pretending to be a picker)

| State (source) | What the user sees | What must not happen |
|---|---|---|
| `provider.list` → `providers: []` | the panel's 模型 row says 「还没有模型提供商」 and the card shows a 「打开 设置 → 模型」 link; opening the row shows the same sentence, 「先去设置里添加一个模型提供商。」 and a button into the settings 模型 pane | an empty list, a row that does nothing, or the composer growing a replacement control |
| `provider.list` errors | the row says 「读取失败」; the popover says 「读取模型提供商失败：」 + a **registry-context** reason (`MP_ERROR_TEXT`: the shared table's `ADAPTER_UNAVAILABLE` copy is 「内核找不到 Git 或 Agent 命令」, which is false here — U11's `PROBE_ERROR_TEXT` is the same lesson) + 「重试」 | reusing the run-path wording, an empty list, or a fabricated provider |
| provider `keyState: "missing"` | its group and models **are listed** (the list is the truth about the registry), every row `aria-disabled="true"` + `disabled` + reason 「密钥缺失 · 不能运行」, group chip 「密钥缺失」, `title` says where to fix it | a row that looks selectable and then fails at run time: selecting it would persist a default D08 resolves to `ADAPTER_UNAVAILABLE` |
| provider `keyState: "unreadable"` | same, reason 「密钥不可读 · 重新填一次」, group chip 「密钥不可读」 | collapsing "unreadable" into "missing" (D08 D3/D6 keeps them distinct) |
| every provider unusable | the panel row still shows the selection and the card shows 「打开 设置 → 模型」 (nothing here can run) | a working-looking picker with no working option |
| provider `models: []` | the group header + 「这个提供商还没有模型」 | inventing a model id, or hiding the provider (an empty group is information) |
| a model whose provider is `configured: false` | listed, disabled (row above) | `configured:false` looking like a working option |
| current default names a provider/model not in the list (deleted / hand-edited settings) | the row shows the raw id; the popover footer says 「当前：<provider> / <model>（不在已登记的清单里）」 | silently snapping the label to some registered model |
| settings not read yet / disconnected | row 「读取中…」/「设置未知」, rows disabled with 「内核未连接，设置不可写」 | accepting a click that goes nowhere (`request` would return `null` silently) |
| write fails (`settings.set` error) | the popover stays open, footer 「保存失败：<code text>」, the row keeps the old value | closing as if it worked |
| Bot pins `provider`/`model` (D08 D5 level 1) | the row shows the pinned model with 「（Bot 固定）」; the popover footer says 「这个 Bot 固定用 <provider> / <model>」 and that the choice here is the default for other runs | claiming the picker overrides the Bot |

## 4. D4 — keyboard, focus and ARIA

| Key / moment | Behaviour |
|---|---|
| `Enter` / `Space` on a panel row | opens the popover, loads fresh `settings.get` + `provider.list`, focuses `#model-picker-search` (model) / the list (reasoning) |
| `↑` / `↓` | moves the active option across provider groups (clamped, skips disabled), updates `aria-activedescendant` |
| `Home` / `End` | first / last option |
| `Enter` | selects the active option (or the first enabled one) and closes |
| `Escape` | closes, **focus returns to the row that opened it**, no write |
| `Tab` out of the popover | closes without stealing focus back |
| click outside / `resize` / page scroll | closes |
| after a successful selection | the popover closes and focus returns to the row; the row's value is repainted from the *server's* `settings.set` response, never from the click |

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

- **the composer**: no model trigger, label or popover next to the input (§0.1). The composer only
  types and sends;
- the settings dialog's 模型 pane (U11) — the panel only *links* to it;
- the group-chat composer: one group turn fans out to several Bots, so a single model choice there
  would be a promise the kernel cannot keep;
- team collaboration of any kind (`启动智能体团队协作`, member/role UI);
- the `provider.*` write frames: U12 only reads `provider.list` and writes `settings.set`.

## 7. Verbatim copy (pinned by `tests/test_u12_model_picker.py`)

| Where | String |
|---|---|
| marker | `默认` |
| panel row, nothing selected | `未选择` |
| panel row, no providers | `还没有模型提供商` |
| panel card note | `改的是新一跑的默认模型（Bot 自己固定的模型优先）。` |
| panel card link (no usable provider) | `打开 设置 → 模型` |
| picker, no providers | `还没有模型提供商` / `先去设置里添加一个模型提供商。` / `打开 设置 → 模型` |
| picker footer link | `管理提供商和模型（设置 → 模型）` |
| provider chip, missing / unreadable key | `密钥缺失` / `密钥不可读` |
| row reason | `密钥缺失 · 不能运行` / `密钥不可读 · 重新填一次` |
| provider, zero models | `这个提供商还没有模型` |
| picker error | `读取模型提供商失败：` + `MP_ERROR_TEXT[code]`（未登记的码才回落 `ERROR_TEXT`） |
| write error | `保存失败：` + `ERROR_TEXT[code]` |
| disconnected rows | `内核未连接，设置不可写` |
| reasoning row, unset | `默认` |
| reasoning menu, unset option | `默认（不选）` |
| reasoning menu, no mapping | `这个模型没有登记推理档位` |
| load failure row | `读取失败` |

No placeholder vocabulary ships (`M5`, `占位`, `TODO`, `未实现`, `coming soon`): the picker's
degraded states say what is true and what to do, and `u09_gate.mjs#no-placeholders` scans them.

## 8. Acceptance → test mapping

Browser (real Chrome, real kernel, real WS, real local OpenAI-compatible stub):
`tools/acceptance/u12_model_picker.mjs`, seeded by `tools/acceptance/u12_seed.py`
(`deepseek-account` = `keyState:"ok"`, two models with/without a reasoning mapping;
`commandcode` = `keyState:"missing"`; `zbroken` = `keyState:"unreadable"`).

| Acceptance | Proof |
|---|---|
| the composer has **no** model control | `dom:u12_model_picker.mjs#composer-has-no-model-control` + `test:tests/test_u12_model_picker.py#test_page_composer_has_no_model_control` |
| the Bot panel has exactly the two rows, values from the frames | `dom:u12_model_picker.mjs#panel-rows` |
| popover: search box, provider-grouped list, current highlighted | `dom:u12_model_picker.mjs#picker-groups` |
| search narrows by display name and id, case-insensitive | `dom:u12_model_picker.mjs#picker-search` |
| selecting writes `settings.set` and repaints the row | `dom:u12_model_picker.mjs#picker-select-persists` + `test:tests/test_u12_model_picker.py#test_selecting_a_model_writes_the_two_settings_keys_and_never_a_third_store` |
| the selection survives a reload (server truth, not page memory) | `dom:u12_model_picker.mjs#picker-persists-reload` |
| `推理等级` writes `defaultReasoning` and the **next run's request body** carries `reasoning_effort` | `dom:u12_model_picker.mjs#reasoning-menu-levels` + `dom:u12_model_picker.mjs#reasoning-wire` |
| `keyState != ok` rows are visible, disabled, and explain why | `dom:u12_model_picker.mjs#degraded-keys` + `dom:u12_model_picker.mjs#degraded-click-explains` |
| no providers → the panel row says so and points at 设置 → 模型 | `dom:u12_model_picker.mjs#empty-state-panel-row` + `dom:u12_model_picker.mjs#empty-state` + `dom:u12_model_picker.mjs#empty-state-opens-settings` |
| keyboard: focus in search, ↑/↓, Enter, Escape, focus back on the row | `dom:u12_model_picker.mjs#picker-keyboard` + `dom:u12_model_picker.mjs#picker-escape-returns-focus` |
| ARIA: combobox/listbox/group/option + `aria-activedescendant` | `dom:u12_model_picker.mjs#picker-aria` |
| no team-collaboration affordance | `dom:u12_model_picker.mjs#no-team-row` + `test:tests/test_u12_model_picker.py#test_no_team_collaboration_affordance_ships` |

Reverse injections (`tests/test_reverse_checks.py` §U12): "the selection is not persisted" and
"the picker offers a model the provider does not have" each turn a **named** pytest test red.

Text-contract floor (`tests/test_u12_model_picker.py`): the page ships the popover skeleton, the two
panel rows, the degraded copy above, the write path
`request("settings.set", {defaultProvider, defaultModel})`, **no** composer model control, and no
team copy.

## 9. DoD

- [ ] Spec is the branch's **first commit** (`docs(u12): …`).
- [ ] The picker lives only in the Bot detail panel; the composer ships no model control.
- [ ] Degraded states take the D3 shape (no empty list, no selectable dead provider, no silent
      no-op on a disconnected page).
- [ ] Keyboard path + ARIA proven in the browser run (not only in the text contract).
- [ ] `reasoning_effort` proven on the wire from a level chosen **in the UI**.
- [ ] New `U12-*` rows in 22 §21 with recomputed §1 counts; `u00_coverage.mjs` 8/8.
- [ ] Screenshots under `docs/design/shots/u12/` (right panel only).
- [ ] `check.sh fast` while iterating, `all` once, `parity` once; code map updated.
- [ ] One PR, issue #124 referenced, **never merged**.

## 10. Open questions / notes

1. **Per-Bot model choice is not offered.** The kernel has no frame that says "this Bot uses this
   model" other than `bot.update` (identity config) — and no UI creates a pinned Bot. If a future
   slice adds a Bot-level model control, it belongs in the Bot panel next to 权限, not in the
   composer (§0.1 is the ruling that closed that door).
2. **The picker is reachable only through the Bot's 设置 pane.** That is one extra click for a
   frequent change; the alternative (a composer control) is what the user explicitly rejected, so
   the extra click is the accepted cost.
3. **Row repaint sources.** The row paints from the server's `settings.set` response (or a fresh
   `settings.get` on open), never from the click. A change made in the settings dialog while a Bot
   page is already open shows up on the next panel render / picker open; there is no cross-surface
   event for settings (D08 ships none).
4. **The reasoning row can show a stored level with no providers.** Deleting every provider clears
   `defaultProvider` / `defaultModel` (D08 D9) but not `defaultReasoning`; the row keeps saying what
   is stored instead of hiding it, and the card's 「打开 设置 → 模型」 link explains what to do.