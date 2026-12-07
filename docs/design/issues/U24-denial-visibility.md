# U24 · a refusal is not a failure; a settled card is a line; env credentials are visible

- **Milestone** M5 · **Slice** U24 (the three defects dogfooding found, issue
  [#145](https://github.com/postel-studio/postel-studio/issues/145)) · **Depends on** D04b
  (`agent.tool.done` / `agent.tool.done.output`), R05 (the approval gate), D08 D5 (provider
  resolution order), U02 / U17 / U12 / U11 (the surfaces this slice corrects)
- **Timeline**: tree `tree-bc46d358dd66ab7b`, task `w3-u24`
- **Why these three and not more**: they are **not** in the prototype checklist, because the
  checklist was written from the frozen prototype and nobody had *used* the product long enough to
  hit them. They are the class of defect that only dogfooding produces: each one is a place where
  the page tells the user something **true but useless**, or something **false**.
- **User paths**
  1. The Bot tries `ls`, the approval gate refuses, and the transcript shows a red 「失败」 with no
     reason — or, for a call that never started, no row at all. The user cannot tell "the tool
     broke" from "policy refused this", so they conclude the tool is broken (and stop trusting it).
  2. A thread with two 「已失效」 approval cards above the answer: each one the size of a live
     request, with dead buttons and no information beyond "this was once a question".
  3. `POSTEL_API_KEY` / `POSTEL_BASE_URL` / `POSTEL_PROVIDER` are exported, runs succeed, and
     Settings → 模型 says 「还没有模型提供商」 — the pane denies the configuration the kernel is
     actually using.
- **Baseline**: the shipped page (`web/assets/chat.py`, `web/assets/settings.py`) and the frozen
  prototype's card shapes (`P:551–576`). The prototype has no denied-tool row, no settled-card
  treatment and no env-provider row, so the three new rows in the checklist are `spec-derived`.

## 1. Scope

One surface per defect, no fourth change:

| # | Surface | Today | This slice |
|---|---|---|---|
| 1 | the tool row inside `.rkb-act` | one `.res` chip; `denied` is only distinguishable by its text, the denial carries **no** reason and no mode, and a call that was denied before it started draws **no row at all** | three kinds get three rows: **审批策略拒绝** (policy, amber, + mode + one-line hint), **失败** (the tool ran and broke, red, + the tool's own error line), **已取消** (muted). A denied call always draws a row, even though the kernel emits no `tool.started` |
| 2 | the approval card `.rkb-approval` | settled and expired cards keep the full live layout (`opacity:.72`) and dead buttons | a settled (decided **or** expired) card collapses to **one line** — tag · tool · decision/expiry reason · when — expandable back to the original body. The live card is untouched |
| 3 | 设置 → 模型 (`.st-providers`), and the Bot panel's 模型 row | `{{providers: [], protocols: [...]}}` ⇒ 「还没有模型提供商」 even when a run resolves from the environment | `provider.list` reports a read-only `environment` block (host only, no key); the pane draws an **environment row**; 「还没有模型提供商」 survives **only** when neither a row nor an env credential exists |

Out of scope (deliberately): a new frame for the denial reason, persisting the env provider,
migrating existing rows, and any edit under `api/runs.py`, `web/assets/repo.py`,
`submission.py`, `trace.py`, `importer.py`, `storage/**`, `remote/**` (the wave's write-scope
split).

## 2. Decisions

### D1 · A denial is a third kind of row, and it is not red

The wire is already unambiguous: the turn loop answers a refused call with exactly one
`agent.tool.done` whose `state` is `denied` and whose `output`/`result.error` is the gate's static
message `tool call denied by the approval policy` (`runtime/loop.py::DENIED_MESSAGE`; R05 D7:
*no `tool.started` — it never started*). Three states therefore exist on the wire and must not
share a rendering:

| `agent.tool.done.state` | row tag | tone (token) | second line | why this one |
|---|---|---|---|---|
| `ok` | 完成 | `--rk-success` | — (the 已截断 mark is unchanged, U02-S22) | the tool ran and answered |
| `error` | **失败** | `--rk-destructive` | the tool's own first error line, when the frame carries one | the tool is what failed |
| `denied` | **审批策略拒绝** | `--rk-warning` | 「内核的审批门拒绝了这次调用，工具本身没有报错」 + the Bot's approval mode + one mode-specific hint (D2) | policy is what refused; nothing ran |
| `cancelled` | 已取消 | `--rk-muted-fg` | — | the user stopped the turn |
| `running` | 运行中 | `--rk-working` | — | unchanged |

Two consequences that are the actual fix:

- **A denied call draws a row even with no `tool.started`.** Before this slice the renderer looked
  the row up in `surface.entries["tool:" + callId]` and returned early when it was absent — which
  is *always* the case for a denial (the kernel emits no `started`). So the honest state of the
  shipped page is worse than the report: the denied call is usually **invisible**, and when the
  model narrates it the user reads prose with no row under it. `onToolEvent` now materialises the
  row on `done` when it is missing, labelled `调用 <name>` (the args are not in the `done` frame,
  so the label does not invent an input).
- **A cancelled turn stops showing 运行中.** A `run.updated{cancelled|interrupted|failed}` marks any
  still-open row in that run `已取消` / `已中断` instead of leaving it spinning forever
  (`tool.done` is not emitted for the interrupted call — R07 A1).

The tone matters as much as the words: red is the "something broke" channel, and a policy refusal
is not a breakage.

### D2 · The row says **which** mode refused it, from the one place the page really knows it

The `tool.done` frame does not carry the policy mode, so the page must not impersonate a kernel
fact. It carries the next best thing, and the spec says exactly what it is:

- the `run.started` frame names the run's `botId`; the page keeps `runId → botId` for the thread;
- the Bot row the page already holds (`bots.list`) carries `approvalMode` — the same column
  `api/runs.py::_run_spec` copies into `RunRequest.approval_policy.mode` when the run starts.

So the hint is derived from **the Bot's approval mode as this page knows it**, and the label says
so (`BOT_APPROVAL_TEXT`, already in `chat.py` for U17's Bot panel — one label table, not a second
copy):

| mode | hint |
|---|---|
| `never` | 「这个 Bot 的审批模式是「从不询问」：不问、直接拒绝。要授权这类动作，把审批模式改成「询问」。」 |
| `auto` | 「「自动」模式也会拦这条：它撞的是安全底线（危险命令 / 越界路径），不是工具坏了。改成「询问」也只能逐次确认。」 |
| `ask` | 「「询问」模式：这个回合没有人批准这次调用（被拒绝，或等待超时）。」 |
| unknown | 「内核的审批策略拒绝了这次调用（工具本身没有报错）。审批模式在 设置 → 审批。」 |

When the Bot row is not in the page's roster (deleted Bot, replayed thread from another session),
the row says the generic sentence and **does not name a mode** — an unknown mode is not "ask".

### D3 · A settled card is one line; a live card is untouched

`approval.requested` → the full card, unchanged (buttons, title, meta, the U05-S20 nav entry).
Once the card is **settled** — decided via `approval.resolved`, or expired by `expireApprovalsForRun`
(run ended / kernel restart) — it collapses:

```
[已允许] fs.write   允许（这一次）            3 分钟前   ›
```

| settled how | tag | middle | when |
|---|---|---|---|
| `approval.resolved` allow | 已允许 | 允许（这一次 / 本回合） | the moment the decision frame arrived |
| `approval.resolved` deny | 已拒绝 | 拒绝（这一次 / 本回合） | same |
| expired, run terminal / interrupted | 已失效 | the reason, verbatim (`这个回合已经结束，这条审批不再有效` …) | the ask's own `createdAt` (the only timestamp this page has for it) |

Rules:

1. **Nothing is deleted.** The original body (`.title`, `.meta`, the nav entry) moves into a
   collapsed `.cbody`; the line is a `<button class="ctop">` with `aria-expanded`, so the tombstone
   is still readable — "this was a question about `fs.write`" is information.
2. **The line never claims a decision it does not have.** After a reload the page replays
   `approval.requested` only (`approval.resolved` is not a persisted event), so a settled-from-
   replay card shows `已失效` + the reason and **no** decision. Showing 「已允许」 there would be a
   guess; the `approvals` row that holds the real answer is not exposed to the chat frames
   (D5 #2).
3. **One line means one line**: `padding: 8px 12px`, `font-size: 12.5px`, no `15px/600` title,
   `.acts` stays in the collapsed body. The live card keeps its `14px 16px` / 16px radius.

### D4 · `provider.list` reports the environment **without the key**, and the pane believes it

D08 D5 already fixes the order (**Bot columns → settings default → environment**) and
`runner.ProviderConfig.from_env()` is the only reader of those variables. This slice adds a
**read-only projection** of that same object to `provider.list`:

```json
"environment": {
  "configured": true,
  "provider": "openai_chat",
  "model": "deepseek-chat",
  "host": "api.deepseek.com",
  "keyPresent": true,
  "keySource": "DEEPSEEK_API_KEY",
  "names": ["POSTEL_API_KEY", "DEEPSEEK_API_KEY", "OPENAI_API_KEY"]
}
```

- `configured` is `ProviderConfig.available` — the same predicate a run uses, so the pane cannot say
  "usable" about an endpoint the run would refuse.
- `host` is **host only** (`C05`: a `POSTEL_BASE_URL` may carry `user:password@`; every other URL
  egress in the kernel goes through the same rule). No path, no userinfo, no query.
- `keyPresent` is a boolean; `keySource` is the **name** of the variable that supplied it
  (`ProviderConfig` gains a `key_source` field, `repr=False`, filled by `from_env` — one reader, so
  the name cannot drift from the value). `names` lets the page name the variables it did not
  receive without a second copy of the list in JS.
- Nothing else leaves the kernel. The key itself never enters a frame, a log, a `repr` or the page
  (U11-S07's rule, re-asserted for this field in the tests).

The pane's states:

| registered rows | `environment.configured` | 设置 → 模型 |
|---|---|---|
| ≥1 | any | as today; the env row is appended **after** them with a 「只读」 tag and a note that it is the fallback level (D08 D5) |
| 0 | `true` | an **environment row** (name 环境变量, `ok` dot, 只读 tag, `model · protocol · host`) + the note; **no** 「还没有模型提供商」 |
| 0 | `false` | 「还没有模型提供商」 (unchanged) + the env variable names as the other way to make a run possible |
| read failed | — | unchanged (D08 D6's "nothing" vs "unreadable" distinction keeps its own copy) |

The Bot panel's 模型 row (U12) reads the same field: `mpEffective()` grows the third level of the
documented order (`bot → default → env`), so 「还没有模型提供商」 is not printed while a run has a
model.

### D5 · What this slice deliberately does **not** do

1. **No env provider row in the database.** Writing `POSTEL_PROVIDER` into `providers` would make a
   restart-owned environment look like user data, and a `providers.delete` on it would be a lie
   (the next boot would resurrect it). The env level stays a projection; the row is marked 只读 and
   has no 编辑/删除.
2. **No key, ever, in the payload.** `keyPresent` is the only thing about the key that crosses the
   frame boundary.
3. **No new frame for the denial reason.** The mode is derived from the Bot the page knows (D2);
   putting the rule id in `tool.done` is a runtime + `api/runs.py` change, and both are outside this
   slice's write scope. Recorded as an open question (§5 Q1).
4. **No decision for a replayed card.** See D3 #2; the `approvals` row is not in the chat frames.
5. **No change to the gate.** A refusal is the product working; this slice only stops the page from
   calling it a breakage.

## 3. Proof

| What | Where |
|---|---|
| three row kinds, from one pure function (`toolRowKind` / `toolRowRes`) | `tests/test_u24_denial_visibility.py#test_the_three_tool_outcomes_are_three_kinds` (node-run) |
| the denied row exists even without `tool.started` (source shape + acceptance) | `test:tests/test_u24_denial_visibility.py#test_a_denied_call_draws_its_own_row` ; `dom:tools/acceptance/u02_chat.mjs#U24-S01` |
| the denial names the mode and a hint, and never says 失败 | `test:…#test_the_denial_row_names_the_mode_and_a_hint` ; `dom:…#U24-S02` |
| a settled card is compact, a live one is not | `test:…#test_settled_cards_collapse_and_live_cards_do_not` ; `dom:…#U24-S03` |
| `provider.list` carries the environment and **no** key material | `test:tests/test_u24_denial_visibility.py#test_environment_projection_names_the_host_and_never_the_key` |
| the pane shows the env row, and keeps the empty state when neither exists | `test:…#test_model_pane_draws_the_environment_row_and_keeps_the_honest_empty_state` ; `dom:tools/acceptance/u11_model_panel.mjs#U24-S04` / `#U24-S05` |
| the parity gate still passes with the new CSS in `chat.STYLE` | `bash scripts/check.sh parity` |

## 4. Open questions / limits

- **Q1** — the frame does not say *which rule* refused (`rule_id` exists in the `approvals` schema
  but is not populated or published). The row names the **mode**, not the rule. Filling `rule_id`
  at `AskEvent`/denial time is a runtime slice.
- **Q2** — a replayed settled card cannot show its decision (§2 D3 #2). The honest fix is a
  persisted `approval.resolved` event or a decision field on the ask frame; both are protocol
  changes outside this write scope.
- **Q3** — the mode shown is the page's current `approvalMode` for that Bot. If the user changes the
  mode while a run is parked, the hint describes the **new** mode. The alternative (a mode field on
  `tool.done`) is Q1's fix.