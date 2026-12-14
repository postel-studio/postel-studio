# U28 · Custom approval rules — settings-backed rules the next run obeys

- **Milestone** M5 · **Slice** U28 (issue
  [#167](https://github.com/postel-studio/postel-studio/issues/167), "自定义审批规则") ·
  **Depends on** R05 (the approval gate: ordered rules, first match wins), A01 / U02
  (`runner.policy_for`, `NativeRunFactory`, `NativeSessionFactory`), U07 (the settings pane and
  `settings.get` / `settings.set`), D17 (the JSON settings file).
- **Timeline**: tree `tree-0d4b93099bf6f5f3`, task `u28-approvals`.
- **Baseline**: `main` at `c0749dc`.
- **Why**: the 审批 pane shows a disabled `添加` button with an `M5` tag (one of the seven
  issue-#167 dead controls). `ApprovalPolicy.rules` is only ever filled by `runner.policy_for`
  from `permission × approval_mode`; a user cannot add a rule of their own. The settings file has
  no place to put one, and the runtime has no seam that reads one.

## 1. Scope

| # | Surface | Today | This slice |
|---|---|---|---|
| 1 | `settings.json` / `settings.set` | `defaultApprovalMode` only; any other key is rejected | one new key **`approvalRules`** (array of rule objects), strict validation on write, persisted |
| 2 | the composed run policy | `runner.policy_for(permission, mode)` → built-in rules only | the next run's policy also contains the custom rules; a rule added to settings applies to the **next run** of the same kernel process — no restart |
| 3 | 设置 → 审批 | a disabled `添加` button with an `M5` tag | a real rule list (add / delete), an inline add form, and an explicit error surface; the `M5` tag and `disabled` go away |

Out of scope, deliberately:

- **per-Bot / per-repo rules** — the settings file is global; one list applies to every following
  run of every Bot. A scope field would need a second store or schema.
- **reordering / editing a rule in place** — the UI only adds and deletes. `settings.set` replaces
  the whole array, so a hand-written client can rewrite it.
- **new RPC methods or error codes** — `settings.get` / `settings.set` already carry the value;
  every rejection is the registered `INVALID_PARAMS`. `run.approve` is untouched.
- **changing the approval-mode semantics or the bot.create seeding of `defaultApprovalMode`** —
  the mode still comes from the Bot column; U28 only adds rules.
- **a new protected-path list in the approval gate** — see D6; protected paths stay the
  repository integration gate's job.
- **hot reload of an in-flight run** — the policy travels in `RunRequest.approval_policy`; a run
  that already started is not rewritten.

## 2. Decisions

### D1 · Rule schema — effect + at least one matcher, all fields closed

`approvalRules` is a JSON array (default `[]`, at most **50** entries). One rule:

```json
{ "effect": "allow", "tool": "fs.write", "pathGlob": "docs/**" }
```

| key | required | value |
|---|---|---|
| `effect` | yes | `allow` \| `deny` \| `ask` (the user-facing side of `always_allow` / `deny` / `require_approval`) |
| `tool` | no | exact tool name, e.g. `exec.run`; `[A-Za-z][A-Za-z0-9_.-]*`, ≤ 80 chars |
| `category` | no | the descriptor category: `fs` \| `exec` \| `git` |
| `pathGlob` | no | an `fnmatch.fnmatchcase` glob matched against the **resolved relative posix path** (R05 D5); ≤ 240 chars |
| `commandPattern` | no | a Python regex **searched** in the literal argv signature (`" ".join(argv)`); must compile at write time; ≤ 240 chars |

- At least **one** matcher is required; a rule with none is rejected (it would match every call).
- Non-`None` matchers are **AND**-ed — the same matching semantics as R05 D4; the four selectors
  are the gate's own, no new matcher language is invented.
- **Unknown keys are rejected** (a typo must not be silently ignored).
- No `id`: the array is the unit of update; order in the array is preserved and is the only
  ordering the evaluator sees. `approvalRules: []` clears the list. `null` is not accepted.
- Strings are rejected when empty, longer than the cap, or containing a control character.
- Errors are readable Chinese sentences naming the index and the field, e.g.
  `approvalRules[2]：effect 必须是 allow、deny 或 ask`.

### D2 · Precedence — the composed policy is ordered, first match wins (R05 A2)

`runner.policy_for(permission, approval_mode, custom_rules=())` builds the run's
`ApprovalPolicy.rules` in this order. The gate still evaluates only "first matching rule's
effect"; there is no new evaluation branch.

| step | rules | can a custom rule change it? |
|---|---|---|
| 1 | gate hard floors, before any rule: unknown tool, `DANGEROUS_EXECUTABLES`, an unresolvable / escaping path | **no** |
| 2 | ladder denials: `L0` → `fs.write`, `fs.patch`, `exec.run` denied | **no** (a custom allow never matches before them) |
| 3 | custom **`deny`** rules, in stored order | tightening only |
| 4 | custom **`ask`** rules, in stored order | tightening only |
| 5 | custom **`allow`** rules **with** a `commandPattern`, in stored order | explicit command grant: the only custom rule that can open network egress (R05 A6) |
| 6 | built-in allow rules: `L2` → `git push origin`; `auto` → category `fs`, `exec.run` | a custom deny / ask (steps 3–4) already matched if it applied |
| 7 | custom **`allow`** rules **without** a `commandPattern`, in stored order | fills a gap the built-ins left (i.e. overrides the **mode default**, not a built-in rule) |
| 8 | no rule matched → network floor → mode default → `_normalise` | — |

Consequences, all tested:

- **A custom `allow` can never override a built-in ladder denial.** Read-only `L0` plus
  `{effect:"allow", tool:"fs.write"}` is still denied.
- **A custom `deny` or `ask` tightens a built-in allow.** `auto` (or `L2`) plus
  `{effect:"deny", tool:"exec.run"}` denies; `{effect:"ask", tool:"fs.write"}` makes `auto` ask.
- **A blanket custom `allow` does not open network egress.** `{effect:"allow", tool:"exec.run"}`
  is narrowed like any blanket allow; only an allow carrying a `commandPattern` is explicit.
- **A dangerous command is denied even under a matching custom `allow`** (hard floor, step 1).
- **An unparsable / unknown permission still fails closed**: `policy_for` returns
  `ApprovalPolicy(mode="never")` with **no** rules (custom rules included), as before.
- **`never` normalisation is unchanged**: a custom `ask` becomes `deny` in `never`; a custom
  `allow` is an explicit grant and still yields `always_allow` (the mode default is not a floor).
- Within one effect group, stored order decides (first match wins); across effects the table
  order decides, so a `deny` always beats an `ask`, which beats an `allow` for the same call.

### D3 · Consumed per run — the next run, not the next restart

The rule source is one injected callable: `Callable[[], tuple[ApprovalRuleSpec, ...]]`.
`api/app.py` builds it as a closure over the existing `SettingsStore`:

```python
def approval_rules_for_next_run() -> tuple[ApprovalRuleSpec, ...]:
    return approval_rules_for_run(settings_store.read())   # reads settings.json every call
```

It is passed to **both** runtime composition roots (`NativeRunFactory` for chat runs,
`NativeSessionFactory` for scheduler tasks) and called once per run build
(`NativeRunFactory.build`, `NativeSession._drive`); `policy_for(..., custom_rules)` then composes
it into the `RunRequest.approval_policy`. Nothing caches the list at boot, so a rule added via
`settings.set` is in the policy of the very next run on the same process. The no-argument default
of both factories is `None` (no custom rules), so embedded and old tests are unchanged.

The `RunRequest.approval_policy.rules` that the trajectory snapshot (`run_inputs`) records is the
**composed** list, so the snapshot shows the policy the run actually saw.

### D4 · Bad rules are refused at write time and are never silently ignored at read time

- **Write path** (`domain.protocol.merge_settings`, reached by `settings.set`): any schema
  violation raises `INVALID_PARAMS` with the readable message and **nothing is written**
  (`SettingsService.set` writes only after the merge returned).
- **Read path** (`settings_from_mapping`): a hand-edited or corrupt `approvalRules` value does
  **not** degrade to "no rules". It produces `approval_rules == ()` **and**
  `approval_rules_error == "<message>"`. All-or-nothing: one bad entry disables the whole custom
  list (valid entries are not partially applied).
- **The wire says so**: the `settings` payload always carries `approvalRules` and, only while the
  stored value is invalid, an additive **`approvalRulesError`** string. It is derived, not
  stored: `Settings.to_storage()` strips it before `SettingsStore.write` writes the file.
- **A broken persisted rule cannot be silently erased**: while `approvalRulesError` is set, a
  `settings.set` patch that does not include `approvalRules` is itself refused with
  `INVALID_PARAMS` (name the reason). A valid `approvalRules` patch — including `[]` — replaces
  the value and clears the error. Other keys stay at their stored values.
- **Runtime fails closed and explicitly**: `approval_rules_for_run(settings)` raises
  `ApprovalRulesInvalidError` when the error is set. Both composition roots turn that into a run
  that fails before any event, with the registered code **`INVALID_PARAMS`** and
  `run.error.message = MSG_APPROVAL_RULES_INVALID` (no new code). No tool call is evaluated under
  the default or a partial policy. (Chat path: `api/runs.py::execute` now maps a
  `RunStartError` to that run's `errorCode` / `error` message instead of the generic
  "no provider" catch; the missing-provider code is unchanged.)

### D5 · UI — a real add / delete surface in the 审批 pane

In `web/assets/settings.py`, the 审批 pane's 规则 card gains:

- `#st-approval-rules` — the list (each row: effect tag, matcher text, a delete button
  `[data-rule-remove]`, `data-wired="approval"`). Empty list → `#st-approval-rules-empty` says
  `还没有自定义规则。`
- `#st-rule-add` — the old disabled `添加` button, now wired (`data-wired="approval"`), with the
  `M5` tag and `disabled` removed. It reveals the inline form `#st-rule-form`.
- `#st-rule-form` (hidden initially) — `#st-rule-effect` (`<select>`: 拒绝 `deny` / 询问 `ask` /
  允许 `allow`), `#st-rule-kind` (`<select>`: 工具名 `tool` / 工具类别 `category` / 路径通配
  `pathGlob` / 命令正则 `commandPattern`), `#st-rule-value` (text), `#st-rule-save`,
  `#st-rule-cancel`. One matcher per rule from the UI; extra matchers can be written through
  `settings.set`.
- `#st-approval-rules-error` — set when the payload carries `approvalRulesError`; shows the
  server's message via `textContent`; `#st-rule-clear` (`清空无效规则`) is shown only then and
  sends `{approvalRules: []}`.
- A hint says the order: 内置规则与安全底线先于自定义规则；「拒绝 / 询问」能收紧内置放行，
  「允许」只在没有内置规则决定时生效。
- Add/delete both send **the whole next array** through `saveSettings({ approvalRules: next })`
  (server truth re-render; failure shows `保存失败：…` in `#st-note` and no optimistic row).
  All rule controls join `setSettingsBusy` (disabled while disconnected / saving). All new
  controls carry `data-wired="approval"` so the U07-S18 enumeration stays mechanical.
- `grep -c 'st-tag m5' src/postel_studio/web/assets/settings.py` drops **6 → 5** (this slice's
  cut; the other slices of issue #167 take the rest).

### D6 · Protected paths: the approval gate is not the enforcement point

The old 审批 pane row `受保护路径 … 永远询问` described the prototype; the approval gate
(`runtime/approvals.py`) has never held a protected-path list. Protected paths are the
**repository integration gate's** input (doc 19 §4; `domain.submissions.protected_paths_touched`,
V04/V05 `PROTECTED_PATH_TOUCHED`), and a submission touching one cannot be auto-integrated in any
review mode. U28 does not add a second list to the gate. Instead:

- the pane's copy is corrected to name the real enforcement point (the 仓库 integration gate, with
  the default list's examples) and says a custom approval rule cannot change it; the tag reads
  `集成时人工` instead of `永远询问`;
- custom approval rules may allow a tool call that edits a protected path (that is what an
  explicit `allow … pathGlob` asks for), but they cannot make the resulting submission
  auto-integrable: the integration gate evaluates the final diff independently and still reports
  `PROTECTED_PATH_TOUCHED`. The spec and tests say this out loud so nobody reads the approval
  allow as a merge permission.

### D7 · Limits (stated, not hidden)

- 50 rules max; 80 chars for `tool`, 240 for `pathGlob` / `commandPattern`; 50-entry arrays are
  the cap for the settings frame budget.
- `category` is the closed R04 vocabulary `fs | exec | git`; a new category would have to be added
  to `APPROVAL_RULE_CATEGORIES` (not inferred from the descriptor list, because the validator is
  pure L0).
- `pathGlob` is `fnmatchcase` (case-sensitive, no `**` semantics beyond fnmatch's `*` matching
  everything including `/`); document what the gate really does, do not promise gitignore.
- The whole array is one settings value: two clients that edit concurrently get last-writer-wins
  (the same as every other settings key). No per-rule id / CAS.
- `rule_id` in the `approvals` table stays caller-supplied (R05 D4 / U24 Q1): the gate's output is
  still only an `ApprovalEffect`, so a decision still cannot say *which* custom rule matched.
- `approvalRulesError` is a human-readable message, not a stable code (the code is
  `INVALID_PARAMS`).

## 3. Acceptance → tests

| # | Acceptance | Test |
|---|---|---|
| U28-A1 | a valid rule (effect + one or more matchers) round-trips through `settings.set` → `settings.get` and lands in `settings.json`; it appears in the `settings` payload as `approvalRules`; `[]` clears | `test:tests/test_u28_approval_rules.py#test_settings_approval_rules_round_trip_and_strict_writes`, `test:tests/test_u28_approval_rules.py#test_settings_set_frame_rejects_bad_rules_and_persists_good_ones` |
| U28-A2 | invalid rules (effect, missing matcher, unknown key, bad category, bad regex, non-array, too many, empty) are rejected with `INVALID_PARAMS` and a readable message; nothing is written | `test:tests/test_u28_approval_rules.py#test_settings_approval_rules_round_trip_and_strict_writes`, `test:tests/test_u28_approval_rules.py#test_settings_set_frame_rejects_bad_rules_and_persists_good_ones` |
| U28-A3 | a malformed persisted `approvalRules` is an explicit error (`approvalRulesError` in the payload, `approval_rules_error` on `Settings`), not an empty list; an unrelated `settings.set` is refused; a valid array clears it; the error field is never written to the file | `test:tests/test_u28_approval_rules.py#test_a_malformed_persisted_rule_is_an_explicit_error`, `test:tests/test_u28_approval_rules.py#test_a_bad_persisted_rule_stops_the_next_run_explicitly` |
| U28-A4 | the next run on the **same factory** picks up an added rule, then a deleted rule, with the real `LoopRuntime` + `RuleApprovalGate` + `ToolRegistry` + real files under a temp state root (no restart, no mock gate) | `test:tests/test_u28_approval_rules.py#test_the_next_run_uses_the_rule_added_in_settings` |
| U28-A5 | precedence: custom allow cannot override an L0 ladder denial; custom deny / ask tighten built-in allows; a blanket custom allow does not open network; an explicit `commandPattern` allow does; dangerous commands stay denied; unknown permission stays fail-closed | `test:tests/test_u28_approval_rules.py#test_custom_rules_precedence_document`, `test:tests/test_u28_approval_rules.py#test_a_dangerous_command_and_the_network_floor_survive_custom_allow` |
| U28-A6 | protected paths are enforced by the integration gate independently — an approval allow does not change `protected_paths_touched` / the integration refusal; the pane says the real enforcement point | `test:tests/test_u28_approval_rules.py#test_protected_paths_stay_with_the_integration_gate`, `test:tests/test_u28_approval_rules.py#test_page_approval_pane_has_the_rule_editor` |
| U28-A7 | the 审批 pane really adds / deletes a rule, shows a bad-rule error from the server and a persisted-rule error, and has no `M5` left for 添加规则; the M5 tag count in `settings.py` drops 6 → 5 | `dom:u07_settings.mjs#U28-S01`, `dom:u07_settings.mjs#U28-S02`, `dom:u07_settings.mjs#U28-S03`, `test:tests/test_u28_approval_rules.py#test_page_approval_pane_has_the_rule_editor` |
| U28-A8 | the contract is registered: `SETTINGS_KEYS` gains `approvalRules`; 07 §4.14.1's settings payload line names `approvalRules` / `approvalRulesError`; the `INVALID_PARAMS` run-failure path is written down; protocol conformance stays two-way | `test:tests/test_domain_protocol.py#test_settings_approval_rules_are_a_registered_key`, `bash scripts/check.sh fast` |
| U28-A9 | reverse injections: removing the custom-rule splice, swallowing the invalid-rule error, or letting a custom allow precede the ladder denial each turns a named test red | `tests/test_reverse_checks.py::test_u28_injected_defect_turns_the_target_test_red` |
| U28-A10 | the page pins are recomputed for this intentional page cut (C13) and `u00_coverage.mjs` stays 8/8 with the new spec-derived rows | `tests/test_c13_page_assembly.py`, `node tools/acceptance/u00_coverage.mjs` |

## 4. Proof / commands

- Unit + engine tests: `uv run pytest tests/test_u28_approval_rules.py -q`
- Fast gates: `bash scripts/check.sh fast` (on Linux CI; the local Windows baseline has the known
  mypy POSIX-only failures and the layers path-separator false positives recorded in the PR body)
- Full gates on CI: `bash scripts/check.sh fast`, `bash scripts/check.sh test-shard 1/2`,
  `test-shard 2/2`, `coverage-floor`, `test-injections`, build, UI static + parity shards.
- Static UI: `node tools/acceptance/u00_coverage.mjs` (8/8), `node tools/acceptance/u09_gate.mjs --static`,
  `node tools/acceptance/u07_settings.mjs` (browser; Chrome + puppeteer-core in CI only).

## 5. Known limits / open questions

- Q1: no per-Bot scoping (D1 / out of scope). The next run of *any* Bot sees the global list.
- Q2: no rule ordering UI; the evaluator's order is effect-grouped (D2), not the array order
  across effects. Array order matters only inside one effect group.
- Q3: `rule_id` is still unpopulated (R05 D4). A denied call names the mode, not the rule.
- Q4: `approvalRulesError` is a display string; a client that wants to branch on the failure uses
  `INVALID_PARAMS`, not the message.
- Q5: the browser lane (Chrome + puppeteer-core) is not installed on the Windows development
  machine; the `dom:` proofs run in the PR's GitHub Actions UI lane. Local evidence is the pytest
  engine tests, the static gates and `u00_coverage.mjs`.
