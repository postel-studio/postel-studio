# U27 · Local account + checkout limit — the last two settings-pane M5 rows become real

- **Type** slice · **Branch** `feat/u27-local-account-checkout-cap` · **Depends on** U07 (settings
  dialog), U07-S19 (the four server-side preference keys), V02/V07/V09 (worktree lifecycle and the
  per-workstream cap), D04b (07 §1.3 error codes).
- **Timeline**: tree `tree-0d4b93099bf6f5f3`, task `u27-account`.
- **User path**: Settings → 通用 → 本机身份 → 编辑 → change the display name and colour → 保存 →
  the row shows the new name and colour dot, and a page refresh keeps them. Settings → 工作区 →
  checkout 上限 → type a number → 保存 → the value is stored in `settings.json`; the next
  `worktree.acquire` / `worktree.create` that would mint a checkout above it is refused with
  `WORKTREE_LIMIT` and a message that names the configured limit. Raising the limit takes effect
  on the next allocation with no restart.
- **Baseline**: `main` at `c0749dc`; issue #167 ("收尾：把最后 7 个「M5」死控件做成真东西").

## 1. Scope and non-goals

In scope:

1. **Two settings keys** in `domain/protocol.py`'s closed `SETTINGS_KEYS` vocabulary and in the
   `settings.get` / `settings.set` payload: `localIdentity` (an object `{name, color}`) and
   `checkoutLimit` (an integer). Both are validated on the write path, persisted in
   `<state root>/settings.json` by the existing `SettingsStore`, and read fail-soft like every
   other key.
2. **The 通用 pane's 本机身份 row** becomes a real editor: a name text input, a colour picker, 保存
   and 取消. The saved name is rendered into `#st-identity` and the saved colour into a visible
   swatch, both re-read from `settings.get` on every page load.
3. **The 工作区 pane's checkout 上限 row** becomes a real numeric control showing the stored value
   (input + 保存), with the server's range refusal shown in `#st-note`.
4. **`checkoutLimit` is consumed by the allocation path.** The worktree provider — the single
   place that runs `git worktree add` — counts the live managed checkouts of the state root before
   minting a new one, and refuses with the already-registered `WORKTREE_LIMIT` (429) when the
   count is at or above the configured cap. The frame error's message names the cap.
5. **Tests, protocol cases, contract/docs, parity checklist, page hashes, codemap** for the above;
   the M5-chip count in the settings page drops by two.

Not in scope (reported here, not faked):

| Not here | Why, and where it lands |
|---|---|
| A rail-footer avatar or any other surface showing the local identity | The prototype's rail user chip is static decoration; the issue's acceptance names the 通用 pane's 本机身份 row only. A second surface needs its own DOM/visual decision (and the rail is another slice's contract). |
| A per-repository or per-Bot checkout cap | The setting is one number in the 工作区 pane, beside "当前工作区". One global, state-root-wide cap is the smallest rule that matches that row. Per-repo / per-Bot quotas would be a new settings shape and a product decision of their own. |
| Auto-reclaiming (deleting) checkouts when the cap is lowered | The kernel never deletes a checkout without a human gesture. Lowering the cap below the current count is allowed; it only blocks new allocations until checkouts are released. |
| Changing the per-workstream `WORKTREE_LIMIT` (main + one fix, doc 19 §1) | That cap is frozen and stays exactly where it is (`_acquire_fix`). The new global cap is a second producer of the same registered code, not a replacement. |
| A new error code for "checkout limit reached" | `WORKTREE_LIMIT` is already registered in 07 §1.3 (429) and already means "the checkout count is at its limit"; a second code for the same user situation would be a protocol break. |
| OAuth / a remote account for the local identity | U32; there is no remote identity. The row says `仅本机回环，没有远端账户。` and that sentence stays true. |
| Moving `localIdentity` / `checkoutLimit` into a new store or schema | `settings.json` is the one settings store (D17); no schema change, no new file. |

## 2. Decisions (contract — the implementation may change shape, not these names)

### D1 · Two new keys in the closed settings vocabulary

`SETTINGS_KEYS` gains exactly `localIdentity` and `checkoutLimit`. The `settings` payload becomes:

```jsonc
{
  "defaultProvider": null, "defaultModel": null, "defaultApprovalMode": "ask",
  "theme": null, "defaultReasoning": null,
  "density": "comfortable", "locale": "zh-CN", "timezone": "Asia/Shanghai",
  "chatPreferences": {"enterToSend": true, "showToolActivity": true},
  "localIdentity": {"name": "local", "color": "#3ec5a8"},
  "checkoutLimit": 8
}
```

- `localIdentity` is one object with **exactly** the two keys `name` and `color` (same discipline
  as `chatPreferences`: a missing or extra key is `INVALID_PARAMS`, never silently dropped). The
  page always sends both fields.
- `checkoutLimit` is a JSON integer. It is the global upper bound on live managed Bot checkouts in
  the state root (D4).
- Defaults: `name = "local"` (the shipped `#st-identity` sentence started with it),
  `color = "#3ec5a8"` (the first colour of the shipped Bot avatar palette), `checkoutLimit = 8`.
  *(Amended during implementation: the default colour is lowercase because
  `<input type="color">` normalises its value to lowercase `#rrggbb` — a name-only save must not
  change the stored colour string's case. The rule is otherwise unchanged and any `#RRGGBB` is
  accepted in either case.)*
  The default cap is 8, not the prototype's literal `2`: `2` is the per-workstream cap (main + one
  fix) and stays; the largest existing real flow in the tree (the protocol-conformance run: the
  worker's fix checkout plus three task Bots' checkouts) already holds five live checkouts, so a
  default of 2 would break normal multi-Bot use. 8 leaves headroom for that flow while bounding
  disk growth. Range: **1–64** inclusive.
- `SettingsStore.write` writes these through the same `Settings.to_payload()` JSON, so no new file
  and no migration; an old `settings.json` without the keys reads as the defaults.

### D2 · Identity validation: non-empty name with no control characters; colour is `#RRGGBB`

`merge_settings` (the single write validator behind `settings.set`) refuses with
`INVALID_PARAMS` and a static sentence that names the field:

| Value | Rule |
|---|---|
| `localIdentity` | must be a JSON object with exactly `name` and `color` |
| `name` | string; 1–32 characters; non-empty after whitespace trim; **no** leading or trailing whitespace; no Unicode control characters (`Cc`, which includes `\n`, `\r`, `\t`, DEL and C1) |
| `color` | string matching `^#[0-9A-Fa-f]{6}$` — the format allowlist, not a fixed palette (the colour picker can produce any hex colour, and a hand-edited valid hex must still be accepted) |

No coercion and no silent trimming: a name sent with a trailing space is refused, not cleaned; a
colour sent as `red` / `#abc` / `#GGGGGG` / a number is refused. The stored value is exactly what
was sent (hex case is preserved). Messages are static and never echo the submitted value (05
§4.2).

Read path (`settings_from_mapping`) is **fail-soft per field**: an invalid stored name degrades to
`"local"`, an invalid stored colour to `"#3ec5a8"`, an invalid stored limit to `8`; a hand-edited
`settings.json` must never brick the kernel (D17).

### D3 · `checkoutLimit` validation: integer, 1–64, refused not clamped

`merge_settings` accepts only a real JSON integer (`bool` is refused even though Python's `bool`
is an `int`; floats such as `2.0`, strings, `null` and lists are refused) in `1..64`. The message
is `"checkoutLimit 必须是 1 到 64 之间的整数"` (static, names both bounds). Values outside the
range are `INVALID_PARAMS`, never clamped; a refused write leaves the file byte-for-byte untouched
(the handler only writes after `merge_settings` returns). `1` and `64` are accepted; `0`, `-1`,
`65`, `1.5`, `"8"`, `true` and `null` are refused.

### D4 · What the cap counts, and what it does not

The cap counts **live managed Bot checkouts of the whole state root**:

- one row per checkout in the `worktrees` table (`worktrees` is the kernel's one checkout
  registry); a row is live when its state is neither `absent` nor `released` **and** its recorded
  directory still exists on disk;
- this includes the Bot's primary checkout, additional `<token>-wt-<n>` checkouts and fix
  `<token>-fix-<n>` checkouts (all three are rows; a fix checkout counts like any other);
- it excludes the user's own working tree / bound repository directory (never one of our rows);
- it includes live checkouts of a repo that was later unbound or of a Bot that was later deleted,
  because the directory still occupies disk.

"当前工作区" above the setting stays the existing S7 `worktree.list` count: git-registered, existing
directories under `worktrees_root` in the currently bound repos. The two numbers can differ (a
legacy checkout with no row is listed by `worktree.list` but not counted by the cap; an unbound
repo's leftover checkout is counted by the cap but not listed). Both were already defined
surfaces; the setting does not redefine either.

Only **minting a new checkout** checks the cap. Reusing, adopting (a directory already on disk),
leasing or retargeting an existing checkout is never refused by this setting. Lowering the cap
below the current live count is allowed: existing checkouts stay, the next mint is refused.
Raising it takes effect on the next allocation because the limit is read from settings each time
(D5). `workstream.allocate` is a branch reservation and creates no checkout, so it is not gated.

### D5 · Enforcement point: `WorktreeProvider._add_checkout`, with the limit injected from settings

`WorktreeProvider` is the single place that runs `git worktree add` (V02 D1: every checkout
creation goes through `_add_checkout` — primary acquire, `create_checkout`, `acquire_fix_checkout`
and recreation all call it). It gets one optional injected callable
`checkout_limit: Callable[[], int] | None`; the composition root in `api/app.py` passes
`lambda: settings_store.read().checkout_limit`, so the value is read fresh per mint and a
`settings.set` applies with no restart. `None` (direct unit construction) means no cap; the app's
composition root always passes the reader.

Before `_add_checkout` writes anything it counts the live rows (D4) via a new
`WorktreeStateStore.list_all()` (implemented by `WorktreeStore` as one `SELECT`); if
`live >= limit` it raises `WorktreeProviderError(WORKTREE_LIMIT, "checkout limit <limit> reached;
release a checkout or raise the checkout limit in Settings")` **before** any git command, so no
directory, git registration or row is written. `WORKTREE_LIMIT` is the already-registered 07 §1.3
code; `WorktreeLifecycle._translated` passes it through (it only renames `BUSY`), and the existing
`worktree.acquire` / `worktree.create` / fix handlers forward it as a frame error. The frame
error's `message` always contains the configured limit value.

The issue text says "`worktree.allocate` consumes it". No such frame exists on this tree: the
allocation frames are `worktree.acquire` (create + select), `worktree.create` (mint one) and
`worktree.acquire {purpose:"fix"}`; `workstream.allocate` (V03) only records a branch and a base.
The word "allocate" is read as "the allocation path" and enforced at the one provider primitive
all three frames reach. Stated here so the deviation is visible, not hidden.

### D6 · The page: two real controls, two fewer M5 chips

**本机身份 (通用 pane)** — the dead `编辑 M5` button becomes a real `编辑` button
(`#st-identity-edit`, `data-wired="settings"`; no `disabled`, no M5 chip, `aria-expanded` +
`aria-controls`). It toggles an inline editor row (`#st-identity-form`, `hidden` when closed) with:

- `#st-identity-name` — `<input type="text" maxlength="32" data-wired="settings">`, prefilled from
  `settings.localIdentity.name`;
- `#st-identity-color` — `<input type="color" data-wired="settings">`, prefilled from
  `settings.localIdentity.color`;
- `#st-identity-save` (`保存`) and `#st-identity-cancel` (`取消`), both real buttons
  (`data-wired="settings"`).

`#st-identity` renders `<name> · 仅本机回环，没有远端账户。` from the saved value
(`settings.get.localIdentity.name`), and a swatch `#st-identity-dot` beside it carries the saved
colour as its `background-color`. Saving sends one `settings.set {localIdentity: {name, color}}`;
on `ok` the server's returned settings become the truth and the editor closes; on failure the
note shows the server's sentence and the editor stays open with the draft intact (other controls
roll back to server values). Neither field touches `localStorage` — the server is the only store.
The editor is closed when the settings dialog is opened (a re-open starts from the server value).

**checkout 上限 (工作区 pane)** — the dead `M5` tag becomes a number input
`#st-checkout-limit` (`type="number" min="1" max="64" step="1" data-wired="settings"`) plus a
`保存` button `#st-checkout-limit-save` (`data-wired="settings"`). `renderSettings` sets the input's
value to `String(settings.checkoutLimit)`. Saving reads the input as a number and sends
`settings.set {checkoutLimit: <number>}`; on failure `renderSettings` restores the server value
and `#st-note` shows the server's sentence. The row's help text states the range (`1–64`) and
that the value bounds live Bot checkouts in the state root.

Both controls join the existing `setSettingsBusy` gate: when the socket is disconnected or a save
is in flight they are `disabled` (no optimistic editing against an unknown server state).

**Showing the server's validation sentence.** `settings.set` already answers
`error.message` (static, range-bearing) and `onMessage` in `web/assets/boot.py` currently drops it
(`done(String(code), null)`). U27 passes it as an optional **third** callback argument
(`done(code, null, message)`), which every existing callback ignores; `saveSettings` uses it for
the failure note, falling back to the code-mapped text when absent. The code is still the branch
key; only the kernel-authored static sentence is displayed (via `textContent`), never user input —
so the note can say `checkoutLimit 必须是 1 到 64 之间的整数` instead of the generic
`参数不合法，检查一下再试`.

**M5 count.** U27 removes the two `st-tag m5` chips on its own rows and their `disabled`
attributes; every control in those rows is either `data-wired` or carries `disabled`. In the
integrated settings page (U28 wired 添加规则, U30 wired 检查更新, U27 wired 本机身份 / checkout
上限) the count goes from 6 before #167's slices to **3**: the remaining M5 rows are 流式回复,
自动加载网络图片 (U29) and 导出 / 导入 (U26).

### D7 · Contract, docs and gates

- `docs/design/07-api-contract.md`: the `settings` payload list in §4.14.1 gains
  `localIdentity` / `checkoutLimit`; a new §4.14.10 records the two keys, their validation, the cap
  semantics and its `WORKTREE_LIMIT` producer; the §1.3 `WORKTREE_LIMIT` row and
  `api/errors.ERROR_TEXT["WORKTREE_LIMIT"]` cover both producers (per-workstream and global).
- `tests/protocol_cases.py`'s exact `SETTINGS` payload gains the two keys, and a
  `settings.set` refusal for a bad `checkoutLimit` is added to the protocol cases.
- `docs/design/22-ui-parity-checklist.md`: U07-S08 / U07-S16 / U07-S19 are amended, and two new
  `spec-derived` rows `U27-S01` / `U27-S02` cite `dom:u07_settings.mjs#U27-identity` /
  `#U27-checkout-cap` in the U27 appendix (§27 after the U30/U28 appendices); the §1 summary gains
  the U27 row and the new total.
- `tests/test_c13_page_assembly.py` hashes are recomputed for this intentional page change (the
  cut is named in the comment).
- `tools/acceptance/u07_settings.mjs` gains the two real-behaviour checks (`U27-identity`,
  `U27-checkout-cap`) and its old "checkout 上限 is M5" claims are replaced.
- Codemap pages for `domain/protocol.py`, `web/assets/settings.py` (+ `boot.py`), the worktree
  provider/store and `api/app.py` are updated; model/line numbers come from `docfix tables`.

## 3. Boundary matrix

| # | Area | Boundary | Expected |
|---|---|---|---|
| B1 | identity write | name empty / whitespace-only / 33 chars / control char / leading or trailing space / number | `INVALID_PARAMS`; message names `localIdentity.name`; file unchanged |
| B2 | identity write | colour `red`, `#abc`, `#GGGGGG`, missing, number | `INVALID_PARAMS`; message names `localIdentity.color`; file unchanged |
| B3 | identity write | `localIdentity` not an object; missing `color`; extra key | `INVALID_PARAMS`; file unchanged |
| B4 | identity write | valid name with CJK / inner space / 32 chars, valid `#RRGGBB` both hex cases | accepted; stored exactly as sent; survives restart and page refresh |
| B5 | identity read | hand-edited bad name and/or bad colour | each invalid field degrades to its default independently (fail-soft) |
| B6 | limit write | `0`, `-1`, `65`, `1.5`, `"8"`, `true`, `null`, `[]` | `INVALID_PARAMS`; message names `1 到 64`; file unchanged |
| B7 | limit write | `1`, `64` | accepted; persisted; survives restart; payload returns the number |
| B8 | limit read | hand-edited `"checkoutLimit": "many"` / `0` / `999` / `true` | degrades to 8 (fail-soft), kernel boots |
| B9 | cap | live count < limit → new checkout | allowed; count becomes live+1 |
| B10 | cap | live count == limit → new checkout (`worktree.acquire` on another Bot, `worktree.create` that would mint, fix checkout) | `WORKTREE_LIMIT`; message names `<limit>`; no directory/git entry/row created |
| B11 | cap | at limit → re-acquire / reuse / adopt the existing checkout; `workstream.allocate`; `workspace.use` | allowed; count unchanged |
| B12 | cap | lower limit below current count | existing checkouts untouched; next mint refused until count drops |
| B13 | cap | raise limit via `settings.set` | next mint succeeds in the same kernel (no restart) |
| B14 | cap | the user's main working tree / bound repo directory | never counted |
| B15 | cap | a live checkout in an unbound repo or of a deleted Bot | counted (directory still on disk) |
| B16 | page | identity saved → reload → `#st-identity` text + `#st-identity-dot` colour | from `settings.get`, not `localStorage` |
| B17 | page | invalid cap value submitted → server refuses with range sentence | `#st-note` shows it; input rolls back to server value; settings.json unchanged |
| B18 | page | disconnected socket | 编辑 / name / colour / save / cap input / cap save all `disabled` |
| B19 | page | M5 chips | settings page has 4 `st-tag m5` left (was 6); none on 本机身份 or checkout 上限 |
| B20 | protocol | `settings.get` payload exact shape | 11 keys, `localIdentity` object + `checkoutLimit` integer; conformance suite green |

## 4. Acceptance → test mapping

| # | Acceptance criterion | Test / command |
|---|---|---|
| 1 | Local identity can be renamed and recoloured; values are stored in `settings.json` and survive a fresh store read / fresh kernel | `tests/test_u27_local_account_checkout_cap.py::test_identity_round_trip_and_survive_a_restart`, `::test_frames_round_trip_and_survive_a_kernel_restart` |
| 2 | Identity write validation (name non-empty / length / control chars; colour format; exact object) refuses with `INVALID_PARAMS`, static sentence, nothing written | `tests/test_u27_local_account_checkout_cap.py::test_bad_identity_is_refused_and_nothing_is_written` (parametrized), `::test_bad_identity_over_the_real_frame_is_invalid_params` |
| 3 | Read path is fail-soft per field for both new keys | `tests/test_u27_local_account_checkout_cap.py::test_read_path_is_fail_soft_for_the_new_keys` |
| 4 | `checkoutLimit` validation: integer 1–64, bool/float/string/null refused, not clamped, message names the range | `tests/test_u27_local_account_checkout_cap.py::test_bad_checkout_limit_is_refused_and_nothing_is_written`, `::test_checkout_limit_bounds_accept_1_and_64` |
| 5 | `checkoutLimit` is a true cap: real worktree allocation above it is refused with `WORKTREE_LIMIT` naming the limit, nothing created | `tests/test_u27_local_account_checkout_cap.py::test_checkout_cap_blocks_new_allocations_over_real_frames`, `::test_provider_checkout_limit_refuses_the_mint_before_any_write` |
| 6 | Raising the limit takes effect without a restart; reuse/re-acquire at the limit is allowed; lowering does not delete existing checkouts | `tests/test_u27_local_account_checkout_cap.py::test_cap_is_read_per_allocation_and_raising_it_takes_effect_without_restart`, `::test_reacquire_at_the_limit_is_allowed_and_lowering_never_deletes` |
| 7 | The fix checkout and additional checkouts count against the cap; per-workstream cap unchanged | `tests/test_u27_local_account_checkout_cap.py::test_fix_checkout_counts_against_the_global_cap`, `tests/test_v07_worktree_wiring.py::test_v07_second_fix_checkout_hits_the_limit` (unchanged) |
| 8 | Page: 编辑 is a real control, editor fields exist, no M5 on the two rows, 4 chips left; checkout cap row shows a number input with the stored value | `tests/test_u27_local_account_checkout_cap.py::test_page_identity_and_checkout_limit_are_real_controls`, `tests/test_u07_settings.py` (updated counts) |
| 9 | Page JS wires `settings.set {localIdentity}` and `{checkoutLimit}`, re-renders from server values, shows the server sentence, disables new controls when not writable | `tests/test_u27_local_account_checkout_cap.py::test_page_js_is_wired_to_settings_set_and_the_busy_gate`, `::test_page_js_shows_the_server_validation_sentence` |
| 10 | Settings payload is in the 07 contract and protocol cases; conformance gate green | `tests/test_protocol_conformance.py`, `tests/protocol_cases.py` (SETTINGS + refusal) |
| 11 | Real browser behaviour (edit → save → reload → persists; cap value saved; server range refusal) | `tools/acceptance/u07_settings.mjs` labels `U27-identity`, `U27-checkout-cap` (`bash scripts/check.sh parity`, CI UI lane) |
| 12 | Parity checklist rows amended/added; coverage gate 8/8 | `node tools/acceptance/u00_coverage.mjs`, `docs/design/22-ui-parity-checklist.md` |
| 13 | Hard constraints are reverse-checked | `tests/test_reverse_checks.py::test_u27_injected_defect_turns_the_target_test_red` |

## 5. Red-before

Measured on the baseline tree (`main` at `c0749dc`) before implementation: the two keys do not
exist, both writes are refused as unknown keys, the three page hooks are absent and the settings
page still carries 6 `st-tag m5` chips. Real output (run against `c0749dc` with the worktree venv;
the Chinese refusal sentence is the shipped `settings.set 里有未知的键`):

```text
SETTINGS_KEYS: ['chatPreferences', 'defaultApprovalMode', 'defaultModel', 'defaultProvider', 'defaultReasoning', 'density', 'locale', 'theme', 'timezone']
payload keys: ['chatPreferences', 'defaultApprovalMode', 'defaultModel', 'defaultProvider', 'defaultReasoning', 'density', 'locale', 'theme', 'timezone']
has valid_checkout_limit: False
has localIdentity key: False
has checkoutLimit key: False
merge_settings ['checkoutLimit'] -> INVALID_PARAMS settings.set 里有未知的键
merge_settings ['localIdentity'] -> INVALID_PARAMS settings.set 里有未知的键
st-tag m5 count: 6
identity edit disabled M5: True
has identity editor input: False
has checkoutLimit input: False
checkout M5 tag present: True
WorktreeProvider has live_checkout_count: False
```

## 6. Evidence

<!-- evidence:begin -->
<!-- evidence:end -->

## 7. Rejected alternatives

| Alternative | Why not |
|---|---|
| Top-level `localName` + `localColor` keys | Two keys for one object with one edit gesture; `chatPreferences` already set the precedent that a related group is one nested object and one exact-key check |
| Accept any CSS colour string (named colours, `rgb()`, 3-digit hex) | "Allowlisted formats" means one machine-checkable syntax; the native colour input always yields `#rrggbb`, and a hand-typed named colour would make two spellings for the same value |
| Restrict the colour to the 8-colour Bot palette | The colour picker can produce any hex; a fixed palette would refuse valid choices and make a hand-edited valid hex unloadable. The format regex is the allowlist |
| Trim the name silently / clamp the limit silently | The issue says reject, never coerce. A trimmed name is not what the user typed; a clamped limit makes the caller believe it asked for something else |
| Cap per Bot or per repo | The setting sits beside "当前工作区" (a state-root fact) and is one number; per-scope quotas are a different settings shape and a product decision not made here |
| Enforce in the frame handlers only | `worktree.acquire` is composed from the lifecycle, `worktree.create` and the fix path bypass each other; the one common point is the provider's `_add_checkout`. Enforcing at the handler would leave one of the three frames uncapped |
| Enforce in `worktree.acquire` only | `worktree.create` and `acquire_fix_checkout` also mint checkouts; a cap that one frame can bypass is decoration |
| Gate `workstream.allocate` | It creates no checkout (branch + base reservation only); counting it would refuse a bookkeeping gesture for a disk resource it does not consume |
| A new `CHECKOUT_LIMIT` error code | `WORKTREE_LIMIT` (429) already names exactly this condition; new codes are protocol breaks and 09 §2.2 says do not invent them |
| Reuse `WORKTREE_CONFLICT` (409) | It means "the target/branch is occupied or dirty"; a limit is not a conflict, and the existing UI copy distinguishes them |
| Delete the oldest checkout when the cap is reached | The kernel never deletes a checkout without an explicit human gesture; that is the whole lease/dirty rule (doc 19 §1) |
| Keep the static `WORKTREE_LIMIT` page text | It would say "this workstream already has a main + fix" for a *global* cap refusal — a lie. The by-code text is generalised to cover both producers; the dynamic cap value is in the frame message |
| Show only the generic `INVALID_PARAMS` text on the settings page | The lead's bar is a clear range error from the server; the static kernel sentence names 1–64. The code stays the branch key and nothing user-supplied is displayed |

## 8. Known limits / not done

- **Browser parity lane**: the two new `U27-*` checks live in `tools/acceptance/u07_settings.mjs`
  and are proven by CI's UI lane (`parity-assert`, Chrome + puppeteer-core). Where that lane is
  unavailable locally the PR says so; a local SKIP is not a pass.
- **"当前工作区" vs the cap count** can differ (D4): the count above the setting is the existing
  git-derived `worktree.list` sum over bound repos; the cap counts live rows in the state root
  including unbound-repo leftovers and excluding row-less legacy checkouts. Documented, not
  reconciled.
- **No warning when the cap is lowered below the current live count**: the save succeeds and the
  page shows the new value; the next mint is refused with `WORKTREE_LIMIT`. No dialog, no
  auto-reclaim.
- **Identity is rendered only in the 通用 pane**: the rail footer is unchanged (static prototype
  furniture). A rail avatar is not part of this slice.
- **The default cap (8, range 1–64) is a product judgment** made here because the prototype's `2`
  is the per-workstream number and the conformance flow already needs five live checkouts; it is
  recorded in D1 rather than tuned silently.
