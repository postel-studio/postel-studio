# A01 — Remove the ACP client/session factory, route the app to the native runtime

> **Historical by nature:** this is the removal record — every ACP mention below describes what the
> slice deleted, not a live path. Current state: [02-architecture §6.1](../02-architecture.md) and
> [07 §4.11](../07-api-contract.md); the doc sweep that follows it is [A03](A03-acp-doc-sweep.md).

**Slice:** A01 (doc [15](../15-build-plan-70.md) §3.3 "ACP removal", §4 E2; doc [16 §1–§3](../16-runtime-design.md)),
lane F/ACP removal.
**Depends on:** R03 (turn loop, `LoopRuntime`, merged `7ebdf6d`'s history), R04 (`ToolRegistry` native tools),
R05 (`RuleApprovalGate` + `InMemoryApprovalPark`, merged `7ebdf6d`), D04a (`provider_for_new_run`).
**Branch:** `feat/a01-acp-removal`.
**Write scope:** `src/postel_studio/agent/` (delete), `src/postel_studio/run_spec.py` (new),
`src/postel_studio/runner.py` (new), `src/postel_studio/orchestrator.py` (wiring),
`src/postel_studio/api/` (wiring), `src/postel_studio/diagnostics.py` (the `agent` check only),
`tests/`, `docs/design/issues/A01-*`, `docs/codemap/`, `scripts/gate-layers.py`,
`scripts/check-spec-first.py` (accept the `A` slice prefix).
**Not in scope:** A02's full M2/M3 acceptance rewrite (the real-model paths stay opt-in/skip with a
recorded reason), A03's documentation sweep (07 §4.11 wording, codemap prose), the UI lane
(`web/` is untouched; the existing agent panel keeps working against the same two RPC names), the
run store / `approvals`/`audit_log` DB tables (R06/R08), and the scheduler (R08).

## 1. User-visible acceptance

A01 is the slice where **the app stops being a launcher for an external ACP agent process and becomes
a host for the native runtime**. Nothing new is clickable (the chat UI is the U lane); the observable
change is that the app boots and dispatches a Bot task **without any ACP surface**:

> `postel-studio serve` boots with no model credentials in the environment. A Bot task dispatched
> through the kernel is executed by `postel_studio.runtime.loop.LoopRuntime` through the provider
> seam, inside the Bot's worktree, behind the R05 approval gate, and its typed event stream is what
> decides the task's terminal state. `src/postel_studio/agent/` no longer exists; importing the app
> loads no ACP module.

| # | Acceptance criterion |
|---|---|
| A01-A1 | **The ACP client/session factory is gone.** `src/postel_studio/agent/` (the ACP stdio client, the pre-session permission gate that rewrote `OPENCODE_CONFIG_CONTENT`, the channel registry and the `opencode acp` default command) is deleted. No source file under `src/` imports `postel_studio.agent`, `acp_client`, or any module whose name contains `acp`; the `agent` RPC surface is served by the native composition instead of a subprocess handshake. |
| A01-A2 | **The app boots offline, without model credentials.** `create_app()` and the `serve` entry point construct the whole app (stores, services, orchestrator, gateway, page) with **no** `POSTEL_API_KEY`/`DEEPSEEK_API_KEY`/`OPENAI_API_KEY` and no network access. Provider resolution is lazy: a run, not boot, is what needs a key. `GET /api/health` answers `ok`. |
| A01-A3 | **A Bot run goes through `LoopRuntime`, not a session factory.** A dispatched task builds a `RunSpec` (run id, bot id, workspace, prompt, stored provider/model, permission, approval mode) and the injected session factory turns it into a native session that feeds `RunRequest` into `LoopRuntime`. The event stream (`run.started` → … → exactly one terminal) is collected; `run.done(reason="stop")` maps to `end_turn`/`succeeded`, `run.cancelled` to `cancelled`, `run.error` to `failed` + a 07 §1.3 code. Unknown terminal states fail closed to `failed`+`INTERNAL`. |
| A01-A4 | **The composition root wires the R03/R04/R05 seams.** Per run it builds: the provider from the registry-selected `(provider, model)` (`ProviderConfig.from_env()` + `provider_for_new_run`), a `ToolRegistry` rooted at **that run's worktree** with `max_output_bytes` from the run limits, a `RuleApprovalGate` whose path resolver is `approval_path_resolver(worktree)`, an `InMemoryApprovalPark`, and a per-run audit sink. A missing executor or park is not an error: R03's loop fails closed (tool `denied`), which A01 asserts. |
| A01-A5 | **`provider='acp-legacy'` history resolves to the native provider for new runs.** A row whose stored provider is `acp-legacy` (or `NULL`) runs on the configured native provider/model via D04a's `provider_for_new_run`; the stored value is never rewritten (history stays readable). A stored native provider id is kept verbatim. |
| A01-A6 | **Permission + approval mode become an R05 policy.** `permission` L0/L1/L2/L2+ and `approval_mode` `never|auto|ask` map to one `ApprovalPolicy` (D3 table): L0 always denies `fs.write`/`fs.patch`/`exec.run`; a write-authorized Bot in `auto` executes edits/exec, in `ask` parks them, in `never` refuses them; L2 gets an explicit `command_pattern` allow for `git push origin` which precedes any blanket exec allow (R05 A6: only an explicit command allow opens egress); unknown permission fails closed. |
| A01-A7 | **Audit stays real and explicitly scoped.** Executed tool calls are recorded through R04's `AuditSink`; gate denials (visible only as `tool.done(state="denied")` events) are recorded too. The sink appends the **existing** `audit.jsonl` rows (the file `audit.list` reads, S16) with `source="runtime"`, plus keeps the entries in memory. It does **not** pretend to be R06/R08's DB table; the follow-up is recorded in §7. |
| A01-A8 | **Tests and docs tell the truth.** The ACP-specific tests (`test_acp_detect.py`, the S16 gate-over-ACP tests, the fake ACP server fixture, the opencode dispatch integration test, the S20 ACP tool-call audit test) are removed with the code they tested; the dispatch/candidate/injection tests are rewritten against a fake native session; M2/M3 real-model acceptance tests are explicitly skipped with the A02 reason. Codemap gains/removes pages, the module index and layer table match the tree, and two reverse injections prove the new hard constraints (no ACP import in the runtime path; `acp-legacy` resolves to native). |

## 2. Key rulings (frozen by this slice)

**D1 — The seam between the kernel and the runtime is a project-owned `RunSpec`, not an ACP command.**
New pure module `src/postel_studio/run_spec.py` (no IO, no framework, no storage) holds:
`RunSpec` (frozen: `run_id`, `thread_id`, `bot_id`, `workspace`, `prompt`, `stored_provider`,
`stored_model`, `permission`, `approval_mode`), `RunOutcome` (`stop_reason` in
`end_turn|cancelled|error`, `text`, `error_code`, `events`), the `AgentSession` protocol
(`prompt()`, `cancel()`, `close()`) and the `SessionFactory` protocol (`__call__(spec) ->
AgentSession`), plus `RunStartError(code, message)` for pre-flight failures. `orchestrator.py` imports
only this vocabulary; the composition lives in `runner.py` and is injected by `api/app.py`. This is
what lets `Orchestrator` keep its "no workflow handler imports" charter while the runtime is a real
component.

**D2 — `runner.py` is the composition root; nothing above it resolves providers or credentials.**
`runner.ProviderConfig` is a frozen value read from the environment:
`POSTEL_PROVIDER` (default `openai_chat`), `POSTEL_MODEL` (default `deepseek-chat`),
`POSTEL_BASE_URL` (default `https://api.deepseek.com`), `POSTEL_API_KEY` (fallbacks,
in order: `DEEPSEEK_API_KEY`, `OPENAI_API_KEY`). `api_key` is `repr=False`. `native` — the only
implementation — is `openai_chat`. Building the provider happens **inside `NativeSession.prompt()`**,
so boot never touches wall-clock env or the network. The factory accepts an injected
`provider_factory(model, config)` for tests/acceptance.

**D3 — Permission × approval-mode → `ApprovalPolicy` (the executable truth).**

| permission | `never` | `auto` | `ask` |
|---|---|---|---|
| L0 | floor rules deny `fs.write`/`fs.patch`/`exec.run`; everything else denied by the mode | same floor; read-only tools allowed by `auto`'s low-risk default | same floor; read-only tools allowed; writes/exec denied before any ask |
| L1 | no rules → R05's `never` denies **everything** (read-only included, R05 A1) | allow `category=fs`, allow `exec.run`; read-only allowed by default | read-only auto-allowed; writes/exec `require_approval` → park |
| L2 | explicit allow `git push origin` only; everything else denied | explicit allow `git push origin`, then allow `category=fs`, allow `exec.run` | read-only auto-allowed + explicit allow `git push origin`; other writes/exec park |
| L2+ | no rules → everything denied | allow `category=fs`, allow `exec.run` | read-only auto-allowed; writes/exec park |
| unknown | no rules, mode `never` (everything denied) | no rules, mode `never` | no rules, mode `never` |

The rules are ordered: L2's `command_pattern` allow for `git push origin` is emitted **before** any
blanket `exec.run` allow, because R05 narrows a blanket allow on a network command. Read-only tools
(`fs.read`/`git.status`/`git.diff`, risk `low`) are auto-allowed in `auto`/`ask` and denied in
`never` by the mode default. Dangerous commands stay a hard deny floor in every mode (R05). Note the `never` column: R05's
`never` is "refuse anything not explicitly allowed", so a write-authorized Bot in `never` mode does
**not** get to edit files — that is the mode doing its job, not a bug. Conversely a rule can lift
`never`: L2's explicit `git push origin` allow executes in all three modes (rules override the mode
default; only the network floor and the dangerous floor cannot be lifted by a blanket allow).

**D4 — Approval mode comes from the Bot's v10 row, not from the M3 entity.**
`Orchestrator` keeps a `BotStore`; per run it reads `BotStore.get_global(bot_id)` (the D04a
`BotIdentity`) for `provider`, `model`, `approval_mode`. `None` (a pre-v10 row) means "no declared
approval mode" and resolves to `ask` (the DDL default). The M3 `Bot` entity is untouched.

**D5 — Terminal mapping is total and fail-closed.** One `run.done` is `end_turn` only when
`reason == "stop"`; the other done reasons (`max_turns`, `max_tokens`, `wall_clock`) become
`failed`+`INTERNAL` (the task did not finish, doc 16 §3 step 4). `run.cancelled` → `cancelled`.
`run.error` → `failed`; its code maps to the registered 07 §1.3 set: provider transport failures
(`provider_network`) → `ADAPTER_UNAVAILABLE`, every other provider error and every protocol anomaly
→ `INTERNAL` (07's table is not extended in this slice; A03/A04 may refine the mapping). A resolver
that raises (missing adapter, unsupported provider, missing credentials) raises `RunStartError` whose
code is one of `ADAPTER_UNAVAILABLE` / `INTERNAL`.

**D6 — Cancellation crosses the thread boundary through the loop, not a process kill.**
`NativeSession.cancel()` sets a flag and, when the run's event loop is live, schedules
`LoopRuntime.abort(run_id)` with `loop.call_soon_threadsafe`. A `cancel()` before `prompt()` makes
`prompt()` return `cancelled` without ever calling the provider (R03 D8's eager-registration rule
cannot help a run that has not started). The ACP-era `AcpTimeoutError`/`AcpProtocolError` branches
disappear; a worker that raises anything still ends the task (D15).

**D7 — `agent.list` / `agent.capabilities` remain the same two RPC methods, now answered natively.**
`api/agents.py` no longer spawns `opencode`: `agent.list` answers one channel
`{"agentKind": "native", "command": [], "available": <credentials configured>}` and
`agent.capabilities` answers the configured provider/model capabilities
(`protocolVersion: "native/1"`, `agentName: "Postel native runtime"`, `agentVersion`,
`flags`, `unsupported: []`, `elapsedMs: 0`) without any subprocess or network call. `target` stays
`NOT_SUPPORTED` (S9 D5's rule: the frame cannot choose an executable). Missing credentials make the
channel `available: false` and `capabilities` answer `ADAPTER_UNAVAILABLE` — the same codes the page
already renders. The gateway provider keys and the page are unchanged (`web/` out of scope).

**D8 — The doctor's `agent` check answers "is the native runtime configured", statically.**
`diagnostics.check_agent()` reads `ProviderConfig.from_env()` (no handshake, no process): configured →
OK with provider/model/base URL; not configured → WARN with the three env names and the fact that
only chat is unavailable. The old `POSTEL_ACP_COMMAND` override and the "install opencode" hint are
gone.

**D9 — "No ACP import in the runtime path" is a mechanical AST check, not a grep promise.**
`tests/test_a01_no_acp.py` parses every `.py` under `src/postel_studio/`, fails on any import of
`postel_studio.agent` / any module name containing `acp`, and additionally proves in a subprocess
that importing `postel_studio.api.app` leaves no `postel_studio.agent` / `acp_client` entry in
`sys.modules`. Two reverse injections (D10) make the check self-proving.

**D10 — Reverse injections (09 §2.1), append-only.**
1. `run_spec.py`'s fatal check is not a check: injecting `runner.py` so `provider_for_new_run` is
   bypassed (the stored `acp-legacy` is used verbatim) must turn
   `tests/test_runner.py::test_acp_legacy_bot_runs_on_the_configured_native_provider` red.
2. Re-introducing `import postel_studio.agent` into `runner.py` must turn
   `tests/test_a01_no_acp.py::test_runtime_path_source_has_no_acp_imports` red.
The two obsolete ACP injections (in `agent/acp_client.py`) are removed **with the file they inject
into**; the count is compared before/after below.

## 3. Boundary matrix

Enumerated from the entities/protocol this slice touches (09 §1.3), not from the happy path.

| # | Boundary | Expected behaviour | Test |
|---|---|---|---|
| B1 | `acp-legacy` bot (stored provider) | new run resolves to configured native provider; stored value untouched | `test_runner.py::test_acp_legacy_bot_runs_on_the_configured_native_provider` |
| B2 | stored native provider id (`openai_chat`) | kept verbatim | `test_runner.py::test_stored_native_provider_is_kept_verbatim` |
| B3 | stored model non-string/empty | `None` model from `provider_for_new_run`; run fails `ADAPTER_UNAVAILABLE` (no silent default) | `test_runner.py::test_invalid_stored_model_fails_the_run_not_the_boot` |
| B4 | no provider credentials configured | boot OK; run → `failed`+`ADAPTER_UNAVAILABLE`; no network attempt, message carries no key | `test_runner.py::test_missing_credentials_fail_the_run_not_the_boot`, `test_a01_no_acp.py::test_app_boots_without_model_credentials` |
| B5 | unsupported configured provider | run → `ADAPTER_UNAVAILABLE`; boot OK | `test_runner.py::test_unsupported_provider_fails_the_run` |
| B6 | permission L0/L1/L2/L2+/unknown × approval never/auto/ask | D3 table exactly | `test_runner.py::test_policy_table` + end-to-end cells |
| B7 | missing executor / missing park | fail closed: call `tool.done(denied)`, run continues, exactly one terminal | `test_runner.py::test_missing_executor_and_park_fail_closed` |
| B8 | `ask` with no decision arriving | park timeout ends the run `cancelled` (never "executed by default") | `test_runner.py::test_ask_mode_parks_and_times_out_cancelled` |
| B9 | cancel before / during a run | before: `cancelled` without provider call; during: `run.cancelled` | `test_runner.py::test_cancel_before_prompt_never_calls_provider`, `test_dispatch.py::test_cancel_running_sends_session_cancel` |
| B10 | unknown terminal / provider anomaly | `failed`+`INTERNAL`, never `succeeded` | `test_dispatch.py::test_unknown_session_outcome_fails_closed`, `test_run_outcome_rejects_an_unknown_stop_reason` |
| B11 | app boot with an empty environment | `create_app()` + `GET /api/health` OK; `sys.modules` has no ACP | `test_a01_no_acp.py::test_app_boots_without_model_credentials` |
| B12 | audit trail when the file is unwritable | in-memory sink still records; file write failure is logged, never crashes the run | `test_runner.py::test_audit_file_failure_does_not_kill_the_run` |
| B13 | browser page still asks `agent.list`/`agent.capabilities` | both RPC methods answer natively, same payload field names | `test_agents_native.py::test_list_reports_one_native_channel`, `test_capabilities_are_native_and_do_not_negotiate` |
| B14 | doctor `agent` check without credentials | WARN (not FAIL), names the env vars | `tests/test_doctor.py::test_warns_without_model_credentials`, `test_reports_the_configured_native_runtime` |

## 4. Acceptance → test mapping

| Acceptance | Test(s) |
|---|---|
| A01-A1 | `tests/test_a01_no_acp.py::test_agent_package_is_gone`, `test_runtime_path_source_has_no_acp_imports`, `test_app_boot_loads_no_acp_module` |
| A01-A2 | `tests/test_a01_no_acp.py::test_app_boots_without_model_credentials`; `tests/test_runner.py::test_config_from_env_never_requires_a_key` |
| A01-A3 | `tests/test_runner.py::test_fake_provider_run_streams_events_end_to_end`, `test_missing_credentials_fail_the_run_not_the_boot`, `test_unsupported_provider_fails_the_run`; `tests/test_dispatch.py::test_session_sees_the_acquired_worktree_and_native_spec` |
| A01-A4 | `tests/test_runner.py::test_auto_mode_writes_the_worktree`（真 registry/gate/park）, `test_missing_executor_and_park_fail_closed` |
| A01-A5 | `tests/test_runner.py::test_acp_legacy_bot_runs_on_the_configured_native_provider`, `test_stored_native_provider_is_kept_verbatim`; `tests/test_states.py`/`test_schema_v10.py` unchanged pass (history columns untouched) |
| A01-A6 | `tests/test_runner.py::test_policy_table`, `test_l0_bot_cannot_write_end_to_end`, `test_l2_origin_push_is_explicitly_allowed_but_other_networks_are_not`, `test_auto_mode_writes_the_worktree` |
| A01-A7 | `tests/test_runner.py::test_tool_calls_and_denials_reach_the_audit_sink`, `test_audit_file_failure_does_not_kill_the_run` |
| A01-A8 | `tests/test_a01_no_acp.py`, `tests/test_agents_native.py`, `tests/test_reverse_checks.py` (2 new injections), `bash scripts/check.sh all`, `python scripts/check-spec-first.py` |

## 5. Executable evidence (run on this branch)

Commands and their real output tails are pasted in §9 before the final commit; the required set is:

```bash
uv run pytest tests/test_a01_no_acp.py tests/test_runner.py tests/test_agents_native.py -q
uv run pytest tests/test_dispatch.py tests/test_candidate.py tests/test_injection.py tests/test_doctor.py -q
uv run python -c "import postel_studio.api.app"            # boots (imports) with an empty env
uv run pytest tests/test_reverse_checks.py -q               # 新注入真的会红
bash scripts/check.sh all
```

## 6. Change inventory (what is removed / added)

**Removed:** `src/postel_studio/agent/__init__.py`, `agent/acp_client.py` (ACP stdio JSON-RPC client,
handshake, capability flattening, child reaping), `agent/gate.py` (the pre-session permission gate
that rewrote `OPENCODE_CONFIG_CONTENT` and fail-closed on unknown permissions),
`agent/registry.py` (`acp-stdio` channel, `POSTEL_ACP_COMMAND`), `api/agents.py`'s subprocess
handshake body, `tests/test_acp_detect.py`, `tests/test_permission_gate.py`,
`tests/fixtures/fake_acp.py`, `orchestrator.audit_tool_calls` / `AUDITED_TOOL_STATUSES`
(ACP `tool_call_update` vocabulary), the real-opencode dispatch integration test, the S20 ACP
tool-call audit test, and the `POSTEL_ACP_COMMAND` doctor branch.

**Added:** `src/postel_studio/run_spec.py` (pure seam vocabulary), `src/postel_studio/runner.py`
(provider config/factory, policy mapping, `RunAudit`, `NativeSession`, `NativeSessionFactory`),
`tests/test_a01_no_acp.py`, `tests/test_runner.py`, `tests/test_agents_native.py`; codemap pages for
the two new modules and an A01 change-impact row.

**Kept, re-pointed:** `api/agents.py` (same two RPC methods, native answers), `api/app.py`
(composition), `orchestrator.py` (session seam), `diagnostics.check_agent`.

## 7. Follow-ups (explicitly not this slice)

- **A02**: rewrite `scripts/accept_m2.py` / `accept_m3.py` and their `tests/test_accept_m2.py` /
  `test_accept_m3.py` onto the fake provider; the real-model cases stay skipped here with
  `A02 rewrites the acceptance scripts onto the native runtime` as the reason.
- **A03**: docs sweep — 07 §4.11 (`agent.list`/`agent.capabilities` semantics), 07 §2.2 task failure
  table (provider error mapping), 15 §3.3 checklist tick, 18 schema wording that still says ACP.
- **R06/R08**: persist `AuditEntry` / `ApprovalDecision` into the `audit_log` / `approvals` tables;
  A01 wires only the existing `audit.jsonl` file (D7) and an in-memory sink.
- **U lane**: the agent panel's "握手（最多 30 秒）" wording is now inaccurate (the RPC is instant);
  `web/` is out of A01's scope and the payload is unchanged, so the page keeps working.
- **Approval consumer**: `ask` parks and times out because no RPC can answer an `ask` yet; the
  `InMemoryApprovalPark` is wired and the timeout is explicit (`POSTEL_APPROVAL_TIMEOUT_SECONDS`,
  default 120 s). Wiring a decision frame is the approvals UI slice's job (R05 D12 kept the frame
  surface closed).

## 8. Open questions

1. Provider error → task `errorCode` mapping is deliberately conservative (D5) until 07 gains a
   `provider_*` task-code row; A03/A04 decide whether to extend 07 §1.3 or keep the projection.
2. `POSTEL_PROVIDER`/`POSTEL_MODEL` env config is a placeholder for the settings table (doc 16 §4
   says `models` rows). The registry seam (`ProviderRegistry`) is used as the single lookup; the
   config loader that fills it from the DB is a later slice (settings/U lane).
3. Subagents: `LoopRuntime` accepts `limits.max_subagent_depth` but the session does not wire
   subagent starts; unchanged from R03/R05 and out of A01's acceptance.

## 9. Evidence (raw output tails, this branch)

**Full gate** — `bash scripts/check.sh all` (exit 0):

```text

6 empty files skipped.
Required test coverage of 60.0% reached. Total coverage: 90.12%
1835 passed, 5 skipped in 208.53s (0:03:28)
✅ test
✅ 文档门禁通过（md 文件 105 / 内联行号 93 / 模块符号行 1028 / 模块符号跳过 169 / 符号行 15 / 行数表 70 / 链接 573 / 页面 id 1）
✅ docs
✅ 层依赖门禁通过（80 个模块，80 条登记）
✅ layers
✅ 代码与代码地图同时改动
✅ codemap
未发现凭据
✅ secrets

质量门禁全部通过
```

**A01 suites** — `uv run pytest tests/test_a01_no_acp.py tests/test_runner.py tests/test_agents_native.py -q --no-cov`:

```text
...................................                                      [100%]
35 passed
```

**Boot offline + no ACP module loaded** (empty credential env, `POSTEL_HOME` in `/tmp`):

```text
$ env -u POSTEL_API_KEY -u DEEPSEEK_API_KEY -u OPENAI_API_KEY POSTEL_HOME=/tmp/a01-evidence-home \
    uv run python -c "from postel_studio.api.app import create_app; ..."
health: 200 ok
acp modules loaded: []
```

**Bot run through the kernel with the fake provider** — `pytest tests/test_runner.py -k "kernel_dispatch or fake_provider_run_streams" -q`:

```text
..                                                                       [100%]
```
`test_fake_provider_run_streams_events_end_to_end` asserts the stream is
`run.started` → text deltas → `tool.started`/`tool.done` → exactly one `run.done`, and
`test_kernel_dispatch_runs_through_the_native_session` dispatches through `Orchestrator` with a real
`NativeSessionFactory` (fake provider) and finds `hello.txt` written inside the acquired worktree.

**Reverse injections** — `uv run pytest tests/test_reverse_checks.py -q -k A01 -v`:

```text
2 passed, 130 deselected in 0.42s
```

Injection-case accounting (09 §2.1, append-only): `main` has 127 `INJECTIONS` + 9
`COMPOSITE_INJECTIONS` = 136 cases. This branch deletes 9 + 1 = 10 cases whose subject was deleted
with `agent/` (S9 #1/#2, S16 #1–#6, S16 #7 composite, S20 #3) and adds the two A01 cases, leaving
120 + 8 = 128 cases (the file's total test count is 132 including its four non-injection guards).
Deleting an injection whose target file no longer exists is not a weakening: the constraint itself
is gone, and the two new injections cover the two constraints A01 adds.

**Spec-first** — `uv run python scripts/check-spec-first.py`:

```text
first commit: 34d398c1cf docs(a01): spec for removing the ACP client/session factory
spec files in first commit: ['docs/design/issues/A01-acp-removal.md']
✅ 09 §1.1 spec-first OK
```

**Acceptance suites** — real-model M2/M3 cases are explicitly skipped with the A02 reason (A01 spec
§1 table, `tests/test_accept_m2.py` / `test_accept_m3.py`):

```text
SKIPPED [1] tests/test_accept_m2.py:42: A02 rewrites the M2/M3 acceptance scripts onto the native runtime (fake provider)
SKIPPED [1] tests/test_accept_m2.py:78: A02 rewrites the M2/M3 acceptance scripts onto the native runtime (fake provider)
SKIPPED [1] tests/test_accept_m2.py:106: A02 rewrites the M2/M3 acceptance scripts onto the native runtime (fake provider)
SKIPPED [1] tests/test_accept_m3.py:43: A02 rewrites the M2/M3 acceptance scripts onto the native runtime (fake provider)
```

`tests/test_accept_m1.py` (the one acceptance suite that does not need a model) still runs the real
kernel subprocess end to end and is green inside the full gate above.
