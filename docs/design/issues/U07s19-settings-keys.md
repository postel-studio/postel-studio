# U07-S19 · density / language / timezone / chat preferences become real keys

- **Milestone** M5 · **Slice** U07-S19 (the row U10 split out of U07, issue
  [#145](https://github.com/postel-studio/postel-studio/issues/145)) · **Depends on** C13
  (`web/assets` package), D04b D11 (`settings.theme`)
- **Timeline**: tree `tree-bc46d358dd66ab7b`, task `w3-u07s19`
- **User path**: the user opens the gear → 通用 → changes 侧栏密度 (舒适 / 紧凑) and watches the
  left rail's rows get shorter without a reload; they pick a 语言 and a 时区 and the pane's own time
  display changes with them; they turn 按 Enter 发送 off and the composer's Enter key inserts a
  newline instead of sending; they turn 显示工具活动 off and the chat's tool cards disappear. All
  four survive a kernel restart (`settings.json` is the store).
- **Ruling honoured**: the U10 split (checklist row `U07-S19`) and **Q24** — the M4 answer was
  "split"; M5 is the D-slice that adds the keys, which is exactly what Q24 said would unblock it.
- **Baseline for the row's copy**: the frozen prototype `#settings-modal` (`P:1946–2061`) and the
  M4 shipped page (`web/assets/settings.py`); the control *copy* does not change, the control
  *state* does.

## 1. Scope

Four server keys (D1), one wired behaviour each or an honest `M5` reason (D2–D5):

| Control | M4 (shipped) | M5 (this slice) |
|---|---|---|
| 侧栏密度 舒适/紧凑 | `disabled` + `M5` tag | **real**: server key, `<html data-density>`, rail rows shorter |
| 语言 简体中文/English | `.st-mono` + `M5` tag | **real, narrowed**: `locale` changes **date/time formatting only** (D3) |
| 时区 | `.st-mono` + `M5` tag | **real**: `timezone` (IANA, `zoneinfo`-validated) drives the pane's time display |
| 按 Enter 发送 | `disabled` + `M5` tag | **real**: off ⇒ Enter inserts a newline in the composer (D5) |
| 显示工具活动 | `disabled` + `M5` tag | **real**: off ⇒ `.rkb-act` tool cards are hidden (D5) |
| 流式回复 | `disabled` + `M5` tag | **stays disabled** — the consumer is a buffering change in `web/assets/chat.py` (D5) |
| 自动加载网络图片 | `disabled` + `M5` tag | **stays disabled** — the chat renders no remote images (D5) |

Out of scope: translating the UI (i18n, doc 15 §1.2), streaming buffering, image proxying, and any
edit under `web/assets/chat.py` / `repo.py` / `submission.py` / `trace.py` / `api/runs.py` /
`storage/**` / `remote/**` (the wave's write-scope split).

## 2. Decisions

### D1 · The four keys, their closed sets and their defaults

Added to `SETTINGS_KEYS` (`domain/protocol.py`) and validated in `merge_settings`; the read path
(`settings_from_mapping`) stays **fail-soft** (a hand-edited file degrades per field to the default,
never bricks the kernel — same rule as D17).

| Key | Closed set | Default | Why the default | Consumer |
|---|---|---|---|---|
| `density` | `comfortable` \| `compact` | `comfortable` | the prototype's rail is the comfortable one (`P:867–880`); compact is the opt-in | `<html data-density>` → rail row padding |
| `locale` | `zh-CN` \| `en` | `zh-CN` | the shipped UI is Chinese; `zh-CN` is its date/time convention | `format_wall_time` (date/time only, D3) |
| `timezone` | any name in the kernel's `zoneinfo` database | `Asia/Shanghai` | the product's only locale today is Chinese (doc 15 §1.2); the default must be a real zone, not `UTC` pretending to be local | `format_wall_time` → the 时区 row's preview |
| `chatPreferences` | `{enterToSend: bool, showToolActivity: bool}` — **exactly** these two keys | `{enterToSend: true, showToolActivity: true}` | the prototype draws both switches on (`P:1980–1987`) | the page (D5) |

`timezone` is not a closed *literal* set; the closed set is "the names `zoneinfo` can resolve",
checked with `ZoneInfo(name)` (`ZoneInfoNotFoundError` → `INVALID_PARAMS`, readable message, no
silent coercion). The name is also capped at 64 chars and refused if it contains control
characters — a settings file is user data, but a frame is an input.

`chatPreferences` is **one object**, not four (or two) flat keys. Rationale, and the rejected
alternative the task asked for:

- **Chosen: one object.** `settings.set` replaces a value wholesale, so the four-field object is
  written atomically — there is no frame that can leave "Enter sends" updated and "tool activity"
  stale. It is also one concept with one consumer, and it keeps `SETTINGS_KEYS` at one entry for it.
  The nested-in-a-flat-key-space risk is handled by a real rule rather than an encoder: the write
  path requires **exactly** the closed key set with boolean values (an extra or missing key is
  `INVALID_PARAMS`, never dropped), and the read path is per-field fail-soft.
- **Rejected: `chat.enterToSend` / `chat.showToolActivity` as flat keys.** Same validation code,
  two frame fields, four more entries in a set that is the frozen contract's vocabulary, and a
  partial patch is representable — the exact half-applied preference the object rules out.
- **Rejected: a JSON string** (`chatPreferences: "{...}"`). It would need escaping both ways and a
  parser on every read; the settings file is already JSON, so a string would be a second encoding.

The two disabled chat switches (流式回复 / 自动加载网络图片) are **not** in the object: they have no
consumer (D5), and a stored value that nothing can ever change and nothing reads is the kind of
dead key the M4 §7 note already called out. Adding one later is one entry in
`CHAT_PREFERENCE_KEYS`; the shape does not change.

### D2 · Density: server-rendered attribute, zero-flash

`<html>` carries the stored density **from the server**, not from a script: `render_index` receives
the resolved `Settings` and renders `<html lang="zh-CN" data-density="…" data-timezone="…"
data-locale="…">` (one `%%UI_PREFS%%` placeholder, values `html.escape`d). A CSS-only first paint
means a reload can never flash the comfortable rail before a frame arrives — the same rule U07
already applies to the theme (D5 there), but stricter: **theme needs a script** because `system`
resolves against the OS; density is a plain stored enum, so the server can just write it.

The rule, in `settings.STYLE` (assembled into `<head>` by `sections.py`, next to `trace.STYLE`):

```css
html[data-density="compact"] .cbot,
html[data-density="compact"] .cgroup,
html[data-density="compact"] .crepo,
html[data-density="compact"] .folder-h { padding: 5px 8px; gap: 8px; }
```

The comfortable row is the shipped `padding: 8px; gap: 10px` (`shell.py` rail rules) and is **not**
redeclared — one source for the default, one override for the opt-in. 32px avatar + 2×8px padding =
48px row; compact is 42px, measurable in the browser (`getBoundingClientRect().height`).

Changing the segment writes `settings.set {density}` and sets `documentElement.dataset.density`
**immediately** (the appearance rule: a pure visual preference should not wait for a round-trip);
on a failed write `renderSettings()` restores the server value. `.on` always follows the server.

### D3 · Language: option (a) — date/time only, said in the control

Full i18n is out of scope (doc 15 §1.2: the product ships one UI language). Two honest shapes were
available:

- **(b) leave 语言 disabled** with a reason naming i18n. Cheaper, and it never claims anything.
- **(a) `locale` as a real key that changes only date/time formatting**, with the control's own
  `.st-sub` saying so.

**Chosen: (a).** The page already has a time display that has to pick a convention, and the
convention is genuinely the user's choice (`2026年12月7日 05:45` vs `Dec 7, 2026 05:45`). The
control's help text is part of the contract: **`只影响时间与日期的写法；界面文案仍是简体中文（i18n 不在这一版）。`**
That is a narrow, provable claim — and it is what makes the key honest instead of a language switch
that switches nothing. Option (b) stays in the spec as the rejected alternative because it is the
right answer the day the date/time display moves to a slice that does not own this row.

### D4 · Timezone: validated by the kernel's own database, displayed by the page

`timezone` is validated with `zoneinfo.ZoneInfo` — the **same database** the kernel uses, not a
hardcoded list that would drift from it. The 时区 row renders a live preview
(`现在：2026年12月7日 05:45（Asia/Shanghai）`) computed **server-side** by `web/walltime.py`:
`format_wall_time(epoch, timezone, locale)` is a pure function (explicit epoch in, string out), so
it is unit-tested without the wall clock. The preview is server-rendered into the pane for first
paint (no frame round-trip before the value is visible).

A change writes `settings.set {timezone}` / `{locale}` and repaints the preview **in place**: the
pattern is injected once (`<meta name="postel-time-patterns">`, from `walltime.TIME_PATTERNS`) and
the page assembles `Intl.DateTimeFormat(...).formatToParts()` with that *same* pattern. The server
(`zoneinfo` + `str.format`) and the page (`Intl` + `str.replace`) share one pattern table and two
small assemblers — no reload (which would drop the open dialog and the scroll position, and the
transport already has a rule against reloading itself) and no second format definition.

**Gap, stated in the pane and here:** the chat and trajectory panes format times in their own
scripts (`Date#getHours`, `toLocaleString`) and are outside this slice's write scope. The row
proves the **key exists, is validated, and is used by this page**; wiring the other panes is their
slices' work. The 时区 row's `.st-sub` says `本页的时间显示按它格式化`. No claim is made that the
whole app already follows it.

### D5 · Chat preferences: two real, two disabled with the owner named

The four switches were all `M5` because the consumers live in `web/assets/chat.py` (excluded from
this slice's write scope). Two of them can be made real **without touching that file**, by owning
the behaviour where it is applied:

1. **按 Enter 发送** — real. `chat.py` binds `keydown` on the composer itself; this module installs
   a **capture-phase** `keydown` listener on `document` for `#rkc-input` / `#grp-input`. When
   `enterToSend` is off, Enter (without Shift, outside IME composition) is stopped during capture,
   so the composer's handler never runs and the `<textarea>`'s default — a newline — happens. When
   it is on, the listener does nothing and the shipped behaviour is untouched. This is a deliberate
   seam, recorded as such: the preference is app-scoped and lives in this pane, and the consumer is
   one keydown away. **If `chat.py` later reads the preference directly, delete the seam** — two
   implementations of one rule is worse than a seam.
2. **显示工具活动** — real. Tool cards are `.rkb-act` (`chat.py::toolCardForRun`). When the
   preference is off, `<html data-tool-activity="off">` hides them
   (`html[data-tool-activity="off"] .rkb-act { display: none; }`). Same seam discipline: a CSS
   rule owned by the settings module, no chat code changed.
3. **流式回复** — **stays disabled** `M5`. Turning streaming off means buffering `thread.message.delta`
   in the session layer (`web/assets/chat.py`), which is a behaviour change in another slice's file,
   not a display toggle. Title: `流式回复要改会话层的缓冲策略（web/assets/chat.py，U02）`.
4. **自动加载网络图片** — **stays disabled** `M5`. The chat renders text and tool cards only; it
   never loads a remote image, so there is nothing to switch. Title:
   `会话目前不渲染网络图片，没有可切换的行为（U02）`.

A toggle that changed nothing stayed disabled — the row's whole point.

### D6 · What stays `M5`

Only the two chat switches above. Every other `M5` in the dialog (本机账户 编辑, 备用模型, 添加规则,
检查更新, 导出/导入, 连接应用) is untouched by this slice.

## 3. Acceptance → proof mapping

Existing artefacts are amended where the M4 row asserted the disabled state; new proofs are added
to the same files.

| Row | What must now be true | Proof |
|---|---|---|
| U07-S19 | The four keys round-trip through `settings.set`/`settings.get`, survive a store restart, refuse bad values with `INVALID_PARAMS` + readable text; the page writes them; the density attribute is on `<html>` before first paint | `test:tests/test_u07s19_settings_keys.py` + `run:u07_settings.mjs#U07-S19` |
| U07-S22 | 侧栏密度 is a real segment: clicking 紧凑 changes `html[data-density]`, the rail row height changes (measured), and the value comes back after reload | `dom:u07_settings.mjs#U07-S22` |
| U07-S23 | 语言 / 时区 are real controls with closed/validated values; a bad timezone typed through the frame is refused; the pane's time preview changes with them | `dom:u07_settings.mjs#U07-S23` + `test:tests/test_u07s19_settings_keys.py` |
| U07-S18 | (amended) every interactive-looking control is wired or disabled with a reason — the two disabled chat switches now name the owner | `dom:u07_settings.mjs#U07-S18` |

## 4. Boundary matrix

| # | Boundary | Expected |
|---|---|---|
| B1 | `settings.json` absent | all four defaults: comfortable / zh-CN / Asia/Shanghai / {true,true}; no error |
| B2 | `settings.json` corrupt | per-field defaults (fail-soft), never a crash |
| B3 | bad `density` / `locale` via the frame | `INVALID_PARAMS`, readable message, **nothing written** |
| B4 | `timezone: "Not/AZone"` | `INVALID_PARAMS` (zoneinfo), nothing written |
| B5 | `chatPreferences` missing a key / extra key / non-boolean | `INVALID_PARAMS`, readable message, nothing written |
| B6 | hand-edited `settings.json` with a bad `timezone` | read path degrades to `Asia/Shanghai`; `settings.set` still refuses the bad name |
| B7 | density compact + reload | `<html data-density="compact">` in the served HTML; no comfortable flash |
| B8 | Enter preference off + Enter in composer | newline, no `message.send` frame (capture listener stops the shipped handler) |
| B9 | tool-activity off | `.rkb-act` cards not displayed; the underlying DOM is untouched (nothing is deleted) |
| B10 | disconnected while saving | shipped S18 behaviour unchanged: controls disabled, `已断开：设置未知` |

## 5. Executable evidence

Filled in by the implementation commits; numbers are pasted from the command that produced them.

```text
$ uv run pytest tests/test_u07s19_settings_keys.py tests/test_u07_settings.py -q
46 passed                                        # M4 契约 24 + 新契约 22

$ node tools/acceptance/u07_settings.mjs
CHECK ✓ S22 侧栏密度：真控件 —— 紧凑改 html[data-density]、左栏行高变小、写进 settings.json
    {"before":{"attr":"comfortable","rows":[51,51],"on":"comfortable"},
     "after":{"attr":"compact","rows":[45,45],"on":"compact"},"file":"compact"}
CHECK ✓ S22 首帧：关掉 JS 也读到 data-density=compact  {"noJs":"compact","firstPaintAttr":"comfortable"}
CHECK ✓ S23 语言/时区是真控件 … {"locale":["SELECT",["zh-CN","en"],false],
    "tz":["SELECT","Asia/Shanghai",419],"preview":"现在：2026年12月7日 05:42（Asia/Shanghai）"}
CHECK ✓ S19 时区：存 UTC 后整页重画 … {"before":…Asia/Shanghai…,"after":…2026年12月6日 21:42（UTC）…}
CHECK ✓ S19 语言：存 en 后预览改成英文日期写法（只改时间/日期，界面文案仍是中文）
CHECK ✓ S19 按 Enter 发送：关掉后 composer 的发送处理器收不到 Enter（不再 preventDefault），且落盘
CHECK ✓ S19 显示工具活动：关掉后 .rkb-act 工具卡不显示（节点还留着），且落盘
✅ U07 浏览器验收全部通过（39 项 CHECK）

$ node tools/acceptance/u00_coverage.mjs
u00_coverage: 8/8 checks passed            # §1 计数不变：322 行 / 1 todo / 319 done

$ uv run pytest tests/test_reverse_checks.py -q -k "U07"
4 passed                                   # U07 #1/#2 + U07s19 #1/#2

$ bash scripts/check.sh fast
lint / format / types / docs / layers / codemap / secrets 全绿

$ bash scripts/check.sh parity
✅ U09 门禁全绿：9 项检查（no-todo 322 行：320 done / 0 todo / 2 n/a；
   artefact-proof 320 行全部可解析；shots 最差 0.253% ≤ 0.5%）
```

关键数字（命令输出里抄的）：紧凑行 `51px → 45px`（`getBoundingClientRect().height`，两行仓库都一样）；
时区下拉 `419` 个选项（常用 9 个在前 + `Intl.supportedValuesOf("timeZone")`，`UTC` 这个别名不在浏览器
列表里，所以由常用表补上）；语言两档；`data-density` 在**关掉 JS 的页面**里仍是 `compact`，
证明它来自服务端渲染而不是脚本补写；`Europe/Berlin` 与 `UTC` 的预览相差 8 小时（同一秒）。
全量 pytest 在合并 `origin/main`（U05-S20）之后：**3,261 passed, 1 skipped**。

## 6. Reverse injections

| # | Claim | Injection | Test that must go red |
|---|---|---|---|
| U07s19 #1 | "the density segment is not decoration" | remove `data-density` writes from the density handler | `tests/test_u07s19_settings_keys.py::test_page_density_is_wired_and_first_paint_is_server_rendered` |
| U07s19 #2 | "the timezone is validated against the tz database" | skip the `ZoneInfo` check in `merge_settings` | `tests/test_u07s19_settings_keys.py::test_bad_values_are_refused_and_nothing_is_written` |

## 7. Gaps reported, not faked

1. **Chat/trajectory time displays stay on the browser timezone** (D4): their scripts are outside
   this slice's write scope. The setting is real and used by the settings page; wiring the rest is
   the owning slices' change.
2. **The Enter preference is a capture-phase seam** (D5.1): correct today, but the day `chat.py`
   reads the preference itself the seam must go.
3. **`zoom` / UI scale** is not a key; the prototype has no such control.
