# R05 — Permission gate and approvals

**Slice:** R05 (doc [15](../15-build-plan-70.md) §4, E1 — native runtime), lane A/runtime.
**Depends on:** R03 (`LoopRuntime`'s injected `ApprovalGate` seam and its named gap "ask/park",
merged in `931336f`'s history) and R04 (`ToolRegistry` descriptors, worktree confinement and its two
named gaps **network egress policy** and **TOCTOU re-validation**); design
[16 §3, §5, §8, §10](../16-runtime-design.md), schema [18 §3.1](../18-schema-v8.md).
**Branch:** `feat/r05-approvals`.
**Write scope:** `src/postel_studio/runtime/`, `tests/`, `docs/design/issues/R05-*`,
`docs/codemap/`, `scripts/gate-layers.py`.
**Not in scope:** review-policy modes (V04 / doc 19 §4), sessions and transcript persistence (R06),
scheduler / DB wiring of `approvals` and `audit_log` (R08), UI approval cards (U lane), and any
change to `storage/`, `remote/`, `web/`.

## 1. User-visible acceptance

R05 is the slice where the runtime stops relying on "the caller's test gate says allow" and gets a
**real permission boundary**: a `never | auto | ask` policy with ordered rules, rule matching by
tool / category / path glob / command pattern, built-in deny classes for network egress and
privileged commands, a live `ask` event that **parks** a run until a human answers, a decision that
resumes the parked run **exactly once**, and a frozen decision object that a later slice can persist
into the `approvals` table without the runtime ever importing storage.

Nothing is clickable yet (the UI arrives with U02/U-lane), so the observable proof is the event
stream of `postel_studio.runtime.LoopRuntime` driving the real `postel_studio.runtime.tools`
registry inside a real temporary worktree:

> A `RunRequest` with `approval_policy.mode="ask"` is run through `LoopRuntime` with the real
> `RuleApprovalGate` and a `ApprovalPark`. The model calls `fs.write`; the loop emits `ask` and
> **pauses** (no `tool.started`, the file does not exist yet). The caller resolves the ask with
> `allow`; the loop resumes, emits `tool.started` / `tool.done(ok)` **once**, writes the file, feeds
> the result back, and ends with exactly one `run.done`. A second call under
> `mode="never"` is refused before execution (`tool.done(denied)`, audit sink empty); a network
> command (`curl`) is denied in `never`/`auto` by default; an `always allow this tool for this run`
> decision suppresses the next ask for the same tool but never overrides a `deny` rule.

| # | Acceptance criterion |
|---|---|
| R05-A1 | **A real gate implements the three modes.** `RuleApprovalGate.check(call, policy) -> ApprovalEffect` (R03 D5's seam, unchanged) implements `never | auto | ask`: `never` refuses anything that is not explicitly allowed by an `always_allow` rule (read-only tools included); `auto` allows read-only tools and resolves writes / dangerous exec to **deny** (an `auto` run never asks); `ask` allows read-only tools and returns `require_approval` for writes / dangerous exec so the loop can park. An unclassifiable call (the model called a tool that is not in `RunRequest.tools`) is denied in every mode. |
| R05-A2 | **Ordered rules, first match wins.** `ApprovalPolicy.rules` are evaluated in order; the first matching rule's `effect` decides. There is no "most specific rule wins" rule; a later, narrower rule can only take effect when no earlier rule matched. A rule's non-`None` selectors (`tool`, `category`, `path_glob`, `command_pattern`) are **AND**-ed. Conflicting rules are resolved by order, not by effect strength. |
| R05-A3 | **Rule matching covers all four selectors.** `tool` matches the tool name; `category` matches `ToolDescriptor.category` (fs/exec/git); `path_glob` matches the **resolved relative path** produced by R04's `resolve_workspace_path` (injected resolver, see R05-A7); `command_pattern` is a regular expression searched in the literal argv signature of an `exec` call (`" ".join(argv)`). A `command_pattern` on a non-exec call never matches. An invalid regular expression fails closed (deny), never silently skips the rule. |
| R05-A4 | **`ask` parks and a decision resumes exactly once.** On `require_approval` with a park seam injected, the loop emits exactly one `ask` event (`call_id`, `tool`, `risk`, static `question`, `approval_id`) **before** `tool.started`, then awaits the decision. `allow` resumes the run and executes the call **once**; `deny` feeds a denied tool result back and the run **continues** (the model can recover). A second decision for the same ask is an explicit `UnknownApprovalError`, never a second execution. The resumed run still ends with exactly one terminal event. |
| R05-A5 | **Abort / timeout while parked end cleanly.** `abort(run_id)` while a run is parked ends it with exactly one terminal `run.cancelled(reason="aborted")`; the park's approval timeout ends it with exactly one `run.cancelled(reason="approval_timeout")`. In both cases the tool never executes and no partial tool result is fed back. |
| R05-A6 | **Network egress policy (R04 named gap).** Built-in command classes deny network commands (`curl`, `wget`, `nc`, `ssh`, `scp`, `git push|fetch|clone|…`, package installers such as `pip install`) in `never` **and** `auto`; in `ask` they require approval. An explicit `always_allow` rule that matches the call overrides the built-in network class ("unless allowed"); a plain `require_approval` rule cannot bypass it outside `ask` (mode normalisation turns it into `deny`). Privileged/dangerous commands (`sudo`, `mount`, `shutdown`, …) are a **hard deny floor**: denied in every mode, not overridable by a rule, and never asked, because `exec.run`'s own deny-list refuses them anyway. |
| R05-A7 | **Path rules use the resolved path; the path is re-validated after the decision (TOCTOU).** Path globs match the **resolved relative posix path**, not the raw argument: the gate receives an injected `PathResolver` that the composition root binds to R04's `resolve_workspace_path`, so `..`, absolute paths and symlink escapes resolve to `None` and are **denied before any rule** can approve them. When a human decision is what unblocks a call, the loop re-resolves the path **after** the decision and before execution (`ApprovalDescriber.confirm`); if the approved subject changed (symlink swapped while parked), the call is denied and never executed. |
| R05-A8 | **Persistable decision + injected store, no storage import.** `ApprovalDecision` is a frozen, JSON-native dataclass carrying exactly the facts of schema v8's `approvals` row (`approval_id`, `run_id`, `tool_call_id`, `mode`, `decision`, `rule_id`, `requested_at`, `decided_at`, `decided_by`) plus the `scope` (`once|run`) the decision was taken with, and a `to_row()` mapping that names those columns. Decisions are recorded through an injected `ApprovalStore.record(decision)` protocol; `approvals.py` imports no storage, network or tool module, and `import postel_studio.runtime` still does not load the tools package. |
| R05-A9 | **Real round trip through the R03 loop + R04 tools; reverse injections.** In a real temporary worktree with the real `ToolRegistry`: a denied call never executes (audit sink empty, file absent, `tool.done(denied)`, run continues), `auto`/read-only proceeds, `ask`→allow executes exactly once, `ask`→deny continues, path escape and network commands are denied end to end, and every scenario ends with exactly one terminal event. `tests/test_reverse_checks.py` gains two injections (denied-never-executes, ask-resumes-exactly-once) that turn the named tests red, append-only. |

## 2. Key rulings (frozen by this slice)

**D1 — `approvals.py` is a pure runtime module; the gate, the park and the store seam live there.**
Layout: `runtime/approvals.py` (new, pure: `asyncio`/`fnmatch`/`re`/`time`/`dataclasses` only — no
storage, no network, no `runtime.tools` import, no path resolution of its own) holds the decision
algorithm, the parking channel and the decision types. `runtime/loop.py` keeps owning the two seams
it already declared (`ToolExecutor`, `ApprovalGate`) and gains **one new injected seam**,
`ApprovalPark`; it imports the *types* from `approvals.py`, so the dependency edge is
`loop.py -> approvals.py -> contract.py/events.py` (downwards, no cycle). `scripts/gate-layers.py`
registers `runtime/approvals.py` with `_RUNTIME_PURE_FORBIDDEN`, and
`tests/test_runtime_purity.py` classifies it as pure.

**D2 — The decision algorithm is: hard floor → ordered rules → built-in command classes → mode
default → mode normalisation.**

```text
1. call has no descriptor (not offered by the request)          -> deny  (rule_id=None)
2. exec call whose argv signature is a DANGEROUS command class   -> deny  (rule_id="builtin-dangerous")
3. call carries a path argument but no resolver / unresolved:
     a. no injected resolver and a path_glob rule exists         -> deny  (rule_id="path-unavailable")
     b. resolver returned None (escape/absolute/..)              -> deny  (rule_id="path-unavailable")
4. first matching rule in ApprovalPolicy.rules (order matters)   -> that rule's effect (rule_id="rule-<i>")
5. exec call whose argv signature is a NETWORK command class     -> deny | require_approval
                                                                    (deny outside ask; "builtin-network")
6. mode default:
     never -> deny
     auto  -> allow when ToolDescriptor.risk == "low", else deny
     ask   -> allow when ToolDescriptor.risk == "low", else require_approval
7. mode normalisation (fail closed):
     never -> always_allow stays allow, everything else is deny
     auto  -> require_approval becomes deny (an auto run has nobody to ask)
     ask   -> unchanged
```

`risk == "low"` is the read-only proxy: R04 D3 marks the read-only trio (`fs.read`, `git.status`,
`git.diff`) `low`, the file writes `medium` and `exec.run` `high`; the gate consumes metadata that
already exists instead of inventing a second capability vocabulary. The two asymmetries are
deliberate and tested: **network** is overridable by an earlier `always_allow` rule (doc 16 §5
"network unless allowed"), **dangerous** is not (R04 refuses it at execution anyway, so approving it
would be theatre).

**D3 — Mode semantics table (the executable truth).**

| Call | `never` | `auto` | `ask` |
|---|---|---|---|
| `fs.read` / `git.status` / `git.diff` (risk `low`) | deny (unless an allow rule) | allow | allow |
| `fs.write` / `fs.patch` (risk `medium`) | deny (unless an allow rule) | deny (unless an allow rule) | `require_approval` → park |
| `exec.run` (risk `high`) | deny (unless an allow rule) | deny (unless an allow rule) | `require_approval` → park |
| unknown tool (`call.tool is None`) | deny | deny | deny |
| network command (any risk) | deny (unless an allow rule) | deny (unless an allow rule) | `require_approval` |
| dangerous command (any mode) | deny | deny | deny |

**D4 — Rules are ordered data; there is no specificity ranking and no implicit rule.**
`ApprovalRule` (R01 D-shape, unchanged) is `tool | category | path_glob | command_pattern | effect`;
all non-`None` selectors must match. Precedence is **positional**: `[deny(category=fs),
always_allow(tool=fs.read)]` denies `fs.read` because the earlier rule matched, while
`[always_allow(tool=fs.read), deny(category=fs)]` allows it. This is stated in the spec because two
reasonable readers can disagree about "most specific wins" — the ruling is first-match, and the
operator controls order. `rule_id` is positional (`rule-<index>`) because R01's `ApprovalRule` has
no id field; the built-in classes use named ids (`builtin-dangerous`, `builtin-network`,
`path-unavailable`) and mode defaults use `None`. A rule with an invalid `command_pattern` regular
expression denies (fail closed) instead of being skipped.

**D5 — Path matching needs an injected resolver; the gate never resolves paths itself.**
Path confinement is R04's job (`resolve_workspace_path` uses `pathlib.resolve`, i.e. real IO), and
`approvals.py` must stay pure, so the gate takes a `PathResolver` callable
(`raw -> resolved relative posix path | None`) as constructor state. The composition root binds it
to R04 through the helper `postel_studio.runtime.tools.approval_path_resolver(root)`; tests bind
the same helper against a real temporary worktree. A `path_glob` rule whose call has no path
argument never matches (documented: path rules describe file/cwd arguments, not "any call"). A
resolver that returns `None` (escape) is denied **at step 3, before rules**, so no rule — not even a
blanket `always_allow` — can approve an escaping path. A policy that contains a `path_glob` rule
but was constructed without a resolver denies a call that has a path argument
(`path-unavailable`): silently ignoring the rule would be a policy upgrade bug.

**D6 — `ask`/park is a third injected seam; the loop owns the event, the park owns the wait.**
R03 D5 froze `ApprovalGate.check(call, policy) -> ApprovalEffect` and required the
`require_approval` branch to become `ask` + park without changing that shape. So `check` stays a
pure decision; the loop parks through a separate `ApprovalPark`:

```python
class ApprovalPark(Protocol):
    def request(self, request: ApprovalRequest) -> None: ...
    async def wait(self, approval_id: str) -> ApprovalDecision: ...
    def cancel_run(self, run_id: str) -> None: ...
```

The concrete `ApprovalPark` (in `approvals.py`) is the one-shot in-memory channel: it stores one
future per pending ask, `decide()` resolves it, `wait()` returns the decision, and every other
outcome is a typed error. `approval_id` is deterministic — `f"{run_id}/{call_id}"` — so the caller
can answer `ask` with the ids the event already carries and the persisted row is stable across a
replay. The loop's branch, in order: `require_approval` + park present → `park.request` → emit
`ask` → `await park.wait` → resume/deny; `require_approval` + **no park** → denied (exactly R03
D5's fail-closed rule, so R03's `test_require_approval_fails_closed_until_r05` still holds).

**D7 — Resume semantics: allow executes once, deny is fed back, nothing executes before a decision.**
`allow` resumes the call: the loop emits `tool.started`, executes **once**, emits
`tool.done(ok|error)`, appends the tool message and continues the run. `deny` does **not** start the
tool: one `tool.done(state="denied")` answers the call and a denied tool message is fed back, so the
model can recover and the run still ends normally. `scope="run"` on an allow decision means "always
allow **this tool** for this run": the loop remembers the tool name for the rest of the run,
`require_approval` results for that tool skip the ask, but a `deny` effect is never overridden and
the memory is per-run only (persisting a run-scoped grant across runs is R08's job, not this
slice's). Double execution on resume is the failure mode this ruling exists to prevent: the ask is
await-ed once, the future resolves once, and the executor is called once.

**D8 — Decisions are frozen, persistable data; persistence is an injected seam.**
`ApprovalDecision` is `@dataclass(frozen=True, slots=True, kw_only=True)` with
`approval_id`, `run_id`, `call_id` (schema's `tool_call_id`), `tool`, `mode`,
`decision` (`allow|deny`), `scope` (`once|run`), `rule_id`, `requested_at`, `decided_at`,
`decided_by`; `to_row()` returns the `approvals` column names so R06/R08 can write the row without
reinterpreting the dataclass. `ApprovalStore.record(decision)` is async and injected into
`ApprovalPark`; a store that raises does **not** grant the decision (fail closed — the decide call
propagates, the ask stays pending), and `approvals.py` imports no storage module
(D01's table is wired by R06/R08).

**D9 — `ask` gains one additive field: `approval_id`.**
R01's `ask` event carries `call_id / question / tool / risk`; a consumer cannot answer a park
without knowing which approval to resolve. `AskEvent` gains
`approval_id: str = ""` (additive, defaulted, exactly the R03 `Message.tool_calls` pattern): old
constructions keep working, `EVENT_TYPES` and the event union are unchanged, and consumers that
ignore unknown fields are unaffected. `question` is a **static** phrase built from the tool name and
risk (`Approve fs.write (medium risk) for this run?`); it never echoes arguments or paths, because
tool arguments can contain file contents and secrets (05 §4.2).

**D10 — Path re-validation after a human decision is the TOCTOU mitigation (R04 named gap).**
R04 D5 named the gap: confinement is `realpath`-checked at resolve time, and a same-user process
racing a rename/symlink swap between resolve and open is out of scope. R05 closes the part it can:
the gate implements the optional `ApprovalDescriber` protocol
(`approval_subject(call)` + `confirm(request, call)`); the loop fills `ApprovalRequest.subject` from
`approval_subject`, and after an `allow` decision re-resolves through `confirm` **before**
executing. If the subject changed (`src/a.py` → `src/b.py`, or now escapes), the call is denied and
never executes. The residual window (between `confirm` and the registry's own open) is still
`realpath`-based; closing it fully needs `O_NOFOLLOW`/`dir_fd` opens (future slice). A gate without
`ApprovalDescriber` gets no re-validation (R03's one-method gates keep working).

**D11 — Network and dangerous command classes are deny-lists, not a sandbox.**
`command_pattern`/built-in classes match the **literal argv signature** (`" ".join(argv)`); the
runtime does not parse shells, so `sh -c "curl …"` is only caught if a token matches a pattern.
That is stated plainly instead of pretending the policy is an egress sandbox: the real boundary for
network isolation is OS/container-level and out of this slice's scope (doc 16 §8). The built-in
dangerous class mirrors R04's `DENIED_EXECUTABLES`; a test asserts the two lists agree so they
cannot drift into two sources of truth.

**D12 — No new error code, no new HTTP route or WS frame.**
The only new error *types* are tool-local exceptions in `approvals.py`
(`ApprovalError` → `UnknownApprovalError | ApprovalTimeout | ApprovalAborted`); they never become
`07 §1.3` frame codes and no `07` table changes. `run.error.code` stays R02/R03's `provider_*`
namespace. Park outcomes use the existing `run.cancelled.reason` free-form string
(`aborted` / `approval_timeout`), so `RunCancelledEvent` does not grow either.

## 3. Boundary matrix

Enumerated from the approval data model (mode × descriptor metadata × rules × call arguments ×
parking state), not from the happy path.

| Surface | States that must be covered | Covered by |
|---|---|---|
| Mode | `never` with no rules / `never` with one allow / `auto` read-only / `auto` write / `auto` exec / `ask` read-only / `ask` write / `ask` exec / unknown tool | `test_never_denies_everything_without_an_explicit_allow_rule`, `test_never_allows_only_what_an_explicit_rule_allows`, `test_auto_allows_read_only_tools_and_denies_writes`, `test_auto_never_asks`, `test_ask_requires_approval_for_writes_and_exec`, `test_ask_allows_read_only_without_asking`, `test_unknown_tool_is_denied_in_every_mode` |
| Rules | no rules / one rule / conflicting rules / first-match vs specific / multi-field AND / tool only / category only / path only / command only / invalid regex | `test_no_rules_falls_back_to_the_mode_default`, `test_first_matching_rule_wins_not_the_most_specific`, `test_a_narrower_later_rule_only_applies_when_no_earlier_rule_matched`, `test_rule_conditions_are_anded`, `test_rule_matches_by_tool_name`, `test_rule_matches_by_category`, `test_rule_matches_by_resolved_path_glob`, `test_rule_matches_by_command_pattern`, `test_a_rule_with_an_invalid_pattern_denies` |
| Path | inside / nested / `..` escape / absolute / symlink escape / glob exact / `*` across dirs / case sensitivity / no path argument / no resolver | `test_path_glob_matches_the_resolved_relative_path`, `test_path_glob_does_not_match_an_absolute_or_escaping_path`, `test_parent_directory_escape_is_denied_before_any_rule`, `test_symlink_escape_is_denied_before_any_rule`, `test_glob_star_crosses_directories_and_is_case_sensitive`, `test_path_rule_does_not_match_a_call_without_a_path_argument`, `test_path_rule_without_a_resolver_fails_closed` |
| Commands | direct network client / git network verb / package installer / privilege command / non-network command / non-exec tool with command pattern | `test_network_commands_are_denied_in_never_and_auto` (parametrised), `test_network_commands_require_approval_in_ask`, `test_network_deny_is_overridable_by_an_explicit_allow_rule`, `test_dangerous_commands_are_denied_in_every_mode` (parametrised), `test_dangerous_commands_cannot_be_allowed_by_a_rule`, `test_non_network_commands_are_not_denied_by_the_builtin_classes`, `test_a_command_pattern_on_a_non_exec_call_never_matches` |
| Ask / park | allow once / allow scope=run / deny / second decision / unknown id / expired ask / abort / timeout | `test_park_resolves_an_allow_once`, `test_scope_run_is_carried_on_the_decision`, `test_a_second_decision_for_the_same_ask_is_an_explicit_error`, `test_unknown_approval_id_is_an_explicit_error`, `test_a_decision_for_an_expired_ask_is_an_explicit_error`, `test_abort_while_parked_ends_with_one_cancelled_event`, `test_timeout_while_parked_ends_with_one_cancelled_event` |
| Decision / store | frozen + JSON-native / D01 column mapping / store records once / store raises | `test_approval_decision_is_frozen_and_json_native`, `test_decision_to_row_matches_the_approvals_columns`, `test_store_records_the_decision_once`, `test_store_failure_does_not_grant_the_decision` |
| Loop integration | denied never executes / auto read-only proceeds / ask→allow executes once / ask→deny continues / always-allow scope suppresses the second ask / no park keeps R03 fail-closed / TOCTOU swap / path escape / network command / exactly one terminal | `test_denied_write_never_executes_and_the_loop_continues`, `test_auto_allows_read_only_tools_and_the_run_proceeds`, `test_ask_parks_and_allow_resumes_exactly_once`, `test_ask_deny_feeds_a_denied_result_and_the_loop_continues`, `test_always_allow_for_the_run_suppresses_the_second_ask`, `test_require_approval_without_a_park_is_denied`, `test_parked_path_is_revalidated_after_the_decision`, `test_path_escape_is_denied_through_the_loop`, `test_network_command_is_denied_through_the_loop`, `test_every_approval_path_ends_with_exactly_one_terminal_event` |
| Purity / layers | approvals.py pure / no tools import / gate-layers registration / package import does not load tools | `tests/test_runtime_purity.py::test_every_runtime_file_is_classified`, `::test_pure_modules_import_no_io`, `::test_gate_layer_registration_covers_every_runtime_file`; `tests/test_runtime_approvals.py::test_approvals_module_is_pure_and_does_not_import_the_tools_package` |

## 4. Acceptance → test map

| Acceptance | Test |
|---|---|
| R05-A1 | `tests/test_runtime_approvals.py::test_never_denies_everything_without_an_explicit_allow_rule`, `::test_never_allows_only_what_an_explicit_rule_allows`, `::test_auto_allows_read_only_tools_and_denies_writes`, `::test_auto_never_asks`, `::test_ask_requires_approval_for_writes_and_exec`, `::test_ask_allows_read_only_without_asking`, `::test_unknown_tool_is_denied_in_every_mode` |
| R05-A2 | `tests/test_runtime_approvals.py::test_first_matching_rule_wins_not_the_most_specific`, `::test_a_narrower_later_rule_only_applies_when_no_earlier_rule_matched`, `::test_rule_conditions_are_anded`, `::test_no_rules_falls_back_to_the_mode_default` |
| R05-A3 | `tests/test_runtime_approvals.py::test_rule_matches_by_tool_name`, `::test_rule_matches_by_category`, `::test_rule_matches_by_resolved_path_glob`, `::test_rule_matches_by_command_pattern`, `::test_a_command_pattern_on_a_non_exec_call_never_matches`, `::test_a_rule_with_an_invalid_pattern_denies` |
| R05-A4 | `tests/test_runtime_approvals_loop.py::test_ask_parks_and_allow_resumes_exactly_once`, `::test_ask_deny_feeds_a_denied_result_and_the_loop_continues`, `::test_always_allow_for_the_run_suppresses_the_second_ask`; `tests/test_runtime_approvals.py::test_a_second_decision_for_the_same_ask_is_an_explicit_error` |
| R05-A5 | `tests/test_runtime_approvals_loop.py::test_abort_while_parked_ends_with_one_cancelled_event`, `::test_timeout_while_parked_ends_with_one_cancelled_event`; `tests/test_runtime_approvals.py::test_park_timeout_raises_approval_timeout`, `::test_abort_run_raises_approval_aborted` |
| R05-A6 | `tests/test_runtime_approvals.py::test_network_commands_are_denied_in_never_and_auto`, `::test_network_commands_require_approval_in_ask`, `::test_network_deny_is_overridable_by_an_explicit_allow_rule`, `::test_dangerous_commands_are_denied_in_every_mode`, `::test_dangerous_commands_cannot_be_allowed_by_a_rule`, `::test_the_dangerous_class_mirrors_the_r04_deny_list`; `tests/test_runtime_approvals_loop.py::test_network_command_is_denied_through_the_loop` |
| R05-A7 | `tests/test_runtime_approvals.py::test_path_glob_matches_the_resolved_relative_path`, `::test_parent_directory_escape_is_denied_before_any_rule`, `::test_symlink_escape_is_denied_before_any_rule`, `::test_path_rule_without_a_resolver_fails_closed`; `tests/test_runtime_approvals_loop.py::test_parked_path_is_revalidated_after_the_decision`, `::test_path_escape_is_denied_through_the_loop` |
| R05-A8 | `tests/test_runtime_approvals.py::test_approval_decision_is_frozen_and_json_native`, `::test_decision_to_row_matches_the_approvals_columns`, `::test_store_records_the_decision_once`, `::test_store_failure_does_not_grant_the_decision`, `::test_approvals_module_is_pure_and_does_not_import_the_tools_package` |
| R05-A9 | `tests/test_runtime_approvals_loop.py::test_denied_write_never_executes_and_the_loop_continues`, `::test_auto_allows_read_only_tools_and_the_run_proceeds`, `::test_every_approval_path_ends_with_exactly_one_terminal_event`; `tests/test_runtime_purity.py::test_every_runtime_file_is_classified`, `::test_gate_layer_registration_covers_every_runtime_file` |
| type-checked at build time | `mypy --strict`: `assert_type` on `RuleApprovalGate` against `LoopRuntime`'s `ApprovalGate` seam, `ApprovalPark` against its protocol, `ApprovalStore` structural assignment |
| reverse checks (09 §2.1) | `tests/test_reverse_checks.py` `R05 #1–#2` (§6) |

## 5. Executed evidence

The first commit of this branch is this spec (§1–§4, §6–§8). The blocks below are filled by the
implementation/evidence commits that follow, with numbers pasted from the real commands
(09 §3.4), never from memory.

### 5.1 Approval unit tests (gate + park + decision)

```bash
uv run pytest tests/test_runtime_approvals.py -q --no-cov
```
```text
TBD
```

### 5.2 Ask/park through the real R03 loop + real R04 tools in a real worktree

```bash
uv run pytest tests/test_runtime_approvals_loop.py -q --no-cov
```
```text
TBD
```

### 5.3 A live ask→allow trace (script, not a test)

```bash
TBD
```
```text
TBD
```

### 5.4 Reverse checks

```bash
uv run pytest tests/test_reverse_checks.py -q --no-cov -k "R05"
```
```text
TBD
```

### 5.5 Full gate (`bash scripts/check.sh all`)

```text
TBD
```

### 5.6 Spec-first guard (`build` is not part of `all`)

```bash
uv run python scripts/check-spec-first.py
```
```text
TBD
```

## 6. Reverse checks (09 §2.1)

Two injected defects in `tests/test_reverse_checks.py` `INJECTIONS`; each must turn exactly the
named test red. All earlier entries stay untouched (append-only).

| # | Injected defect | Must turn red |
|---|---|---|
| R05 #1 | the loop's `deny` branch is disabled, so a call the gate refused executes anyway | `tests/test_runtime_approvals_loop.py::test_denied_write_never_executes_and_the_loop_continues` |
| R05 #2 | the resume path executes the approved call once **before** the normal execution (double execution on resume) | `tests/test_runtime_approvals_loop.py::test_ask_parks_and_allow_resumes_exactly_once` |

## 7. Decisions, named gaps and open questions

- **R03's named gap "ask/park" is closed**: the `require_approval` branch now emits `ask` and parks
  when a park seam is injected, and keeps R03 D5's fail-closed denial when it is not. The
  `ApprovalGate.check` shape did not change.
- **R04's named gap "network egress policy" is closed at the policy layer** (built-in network
  command classes, overridable by an explicit allow rule). It is a deny-list over the literal argv
  signature, not an egress sandbox (D11); OS-level isolation stays out of scope.
- **R04's named gap "TOCTOU re-validation" is closed for the approval window**: the approved path is
  re-resolved after the human decision (`ApprovalDescriber.confirm`). The residual window between
  `confirm` and the registry's `open` is still `realpath`-based; `O_NOFOLLOW`/`dir_fd` opens remain
  a future slice (R04 D5's named gap, narrowed).
- **Named gap: run-scoped grants are in-memory only.** `scope="run"` suppresses further asks for the
  same tool for the rest of the run; persisting grants across runs / across process restarts is
  R08's scheduler + `approvals` wiring.
- **Named gap: the decision store is a protocol, not a table.** `ApprovalStore.record` and
  `ApprovalDecision.to_row()` are frozen here; D01's `approvals` table is wired by R06/R08.
  `tests/` uses a recording implementation of the protocol.
- **Named gap: `ask` is answered out-of-band.** This slice delivers the event + the one-shot
  channel; the `run.approve` RPC (doc 18 §5), the UI approval card (U lane) and restart-while-parked
  behaviour (R06) are later slices. Parking needs no persistence to be safe: a parked run that is
  never answered hits the approval timeout and ends cancelled.
- **Named gap: `rule_id` is positional.** R01's `ApprovalRule` has no id; `rule-<index>` is stable
  for a given policy tuple and is what the persisted row gets. If R08 wants DB ids, it can extend
  `ApprovalRule` additively and put them in the policy it builds.
- **Named gap: timeout value.** The approval timeout is constructor state of `ApprovalPark`
  (`timeout_seconds=None` = wait forever; the composition root supplies the value). Making it a
  frozen field of `Limits` would change R01's request contract for a configuration detail; left to
  the composition root.
- **No new HTTP route, WS frame or `07 §1.3` error code**, so `07-api-contract.md`,
  `01-overview.md` and `04-capabilities.md` are unchanged; the runtime still has no caller outside
  tests.

## 8. Not done / not verified

- Not done: review-policy modes (V04 / doc 19 §4 — a review run's policy is composed by its caller;
  this slice only implements `never|auto|ask`), sessions/transcript persistence and restart while
  parked (R06), DB wiring of `approvals`/`audit_log` and the run-scoped grant store (R08), the
  `run.approve` RPC + UI card (U lane / R08), OS-level network isolation (out of scope, D11), and
  the full TOCTOU fix (`O_NOFOLLOW`/`dir_fd`).
- Not verified: no UI-facing surface exists in this slice, so no `tools/acceptance/*.mjs` run applies
  (09 §3.2 is n/a — `web/` untouched). No live provider is called: the loop tests use the real R02
  fake provider, and no network command is actually executed (the policy refuses it first).
- `conftest.py`, CI workflow and dependencies (`pyproject.toml` / `uv.lock`) are unchanged
  (09 §2.3): the approval module uses the standard library only.
