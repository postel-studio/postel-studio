# A02 — Rewrite the M1/M2/M3 acceptance onto the native runtime + the fake provider

**Slice:** A02 (doc [15](../15-build-plan-70.md) §3.3 "ACP removal" item 3, §4 E2 row, §6 M1 gate
"fake provider acceptance"), lane F/ACP removal.
**Depends on:** A01 (`run_spec.py` / `runner.py` / `NativeSessionFactory`, merged), R02 (`FakeProvider`,
merged), R03–R05 (turn loop, native tools, approval gate), R06/R07 (recovery, cancel).
**Branch:** `feat/a02-acceptance-native`.
**Write scope:** `scripts/accept_*.py`, `tests/`, `tools/acceptance/README.md`, `docs/design/issues/A02-*`,
`docs/codemap/`, plus two lines of `CONTRIBUTING.md` that name the old step count and the opencode
prerequisite (declared in the PR body, 09 §2.3).
**Not in scope:** the browser acceptance scripts (`tools/acceptance/s*.mjs`) — they are the UI lane's
parity harness and are not run by CI (§7); `web/`, `runtime/`, `remote/`, `storage/db.py` are untouched.

## 1. User-visible acceptance

A02 is the slice where **"the acceptance suites pass" stops meaning "an external agent binary happened
to be installed"**. After A01 the model call happens in-process, so the M1/M2/M3 acceptance scripts are
re-pointed from `opencode acp` + a read-only snapshot of opencode's credential DB to **the app's own
fake-provider seam** (`create_app(provider_factory=…)`, R02's `FakeProvider`). The suites then run on
every machine and in CI, with **no credential and no network**, while still driving a **real kernel
process**, real WebSocket frames, real git repositories and real worktrees:

> `uv run python scripts/accept_m1.py` on a machine with no API key, no `opencode` and no network
> prints `M1 OK（8/8 步 + 家具）` and exits 0. The kernel it starts is a real `serve` process; every
> model turn was answered by a scripted fake provider (proven by the run's trace); a Bot task wrote a
> file **inside its own worktree**, its typed event stream showed `text.delta` deltas and one
> `tool.started`/`tool.done` pair, `task.cancel` turned a live run into `cancelled`, and the audit rows
> say `source="runtime"`.

| # | Acceptance criterion |
|---|---|
| A02-A1 | **M1 is green with zero credentials and zero network.** `scripts/accept_m1.py` exits 0 and prints `M1 OK（8/8 步 + 家具）` with no `POSTEL_API_KEY` / `DEEPSEEK_API_KEY` / `OPENAI_API_KEY` in the environment. The kernel is still a **real** `serve` process (`scripts/accept_kernel.py` calls `api.server.serve()`: lock, free port, `server.json`, signal handling), the frames are real WebSocket frames, and the only swapped seam is the model provider. The provider base URL is `http://127.0.0.1:9/v1` (a closed port), so a run that reached the wire adapter would fail loudly instead of quietly. |
| A02-A2 | **M1 proves streaming, the worktree tool card and stop natively** (the M1 milestone's own words, doc 15 §6). New fixed steps `R1`/`R2`: a dispatched task's collected event stream contains ≥2 `text.delta`, exactly one terminal event, and a `tool.started`/`tool.done(state="ok")` pair whose file really exists **inside the worktree the kernel acquired for that Bot**; `task.cancel` turns a live (held) run into `cancelled` with a `run.cancelled` terminal and no second model turn. |
| A02-A3 | **M2 is green offline, same ten steps, same output contract.** `✓ <step> (<N>s)` per step, `M2 OK (10/10 steps)`, `M2 FAILED at <step>: <reason>`, `SKIP M2:` kept. The dispatch step is answered by the fake provider, and the step asserts what the old one only assumed: the audit row for the write is `effect="ALLOW"` with `source="runtime"`, the run's trace has no wire adapter, and the candidate's diff is byte-for-byte the file the tool wrote. |
| A02-A4 | **M3 is green offline with a real mid-run restart.** `M3 OK (5/5 steps)`. Step 1 no longer seeds a `running` row to fake a crash: it dispatches a **held** run against the first kernel, `SIGKILL`s that kernel, starts a second one and asserts the in-flight task came back as `interrupted` (and a seeded `succeeded` row was not renamed). Step 2's denial is R05's native gate: `git push origin main` is `DENY`d (0 refs in the bare remote, one `DENY` audit row keyed to that call id) while a **sibling** `touch sentinel.txt` call in the same turn is `ALLOW`ed — the gate denies the network call, not the whole turn. |
| A02-A5 | **Real-model steps are opt-in and never silently pass.** Every script ends with one `真模型` check. Without `POSTEL_ACCEPT_REAL_MODEL=1` it prints `SKIP 真模型: <reason>`, then one summary line `跳过 1 项：真模型`, and the verdict line keeps its documented shape. With the flag it must actually reach the real provider (a **plain** `serve` with no injected seam) and fail the suite if it cannot — no credential, or a run that does not end `succeeded`, is `M1/M2/M3 FAILED`, never `SKIP`. |
| A02-A6 | **No ACP-era surface is left in the acceptance story.** `OPENCODE_CONFIG_CONTENT`, `POSTEL_ACP_COMMAND`, the opencode credential snapshot (`mode=ro`, `Connection.backup`, `integration_id='deepseek' AND active=1`), the `command -v opencode` precondition and the `deepseek/deepseek-flash` free-model pin are gone from `scripts/accept_m{1,2,3}.py` and from their pytest wrappers. The only agent surface is `agent.list` / `agent.capabilities` answering `agentKind="native"`. |
| A02-A7 | **A broken run path turns the acceptance red.** `tests/test_reverse_checks.py` gains injections that break the seam (`NativeSessionFactory` ignoring its injected `provider_factory`) and the cancellation mapping (`run.cancelled` → success), and the target tests (the M1 acceptance script, and the native cancel test) must go red. The injection harness must reach the **kernel subprocess**, which is why the launcher no longer strips `PYTHONPATH` (T30 inverted: here the kernel is ours). |
| A02-A8 | **CI runs the whole thing.** The pytest wrappers spawn the scripts as subprocesses and assert the contract from outside; no wrapper is skipped for "no credentials" (that skip reason is deleted with the ACP code). |
| A02-A9 | **The docs tell the truth.** `tools/acceptance/README.md` documents both acceptance families and states which one needs what; codemap's capability/change-impact pages describe the native acceptance; `CONTRIBUTING.md`'s two acceptance lines match the new step count and no longer claim `opencode` is a prerequisite. |

## 2. Key rulings (frozen by this slice)

**D1 — The acceptance kernel is the product's own `serve`, plus one injected seam.**
New `scripts/accept_kernel.py` imports `postel_studio.api.server`, wraps `create_app` so
`provider_factory` returns a **plan-driven** provider, and then calls `server.serve(port)` unchanged.
Everything the kernel does (state root, lock file, free-port listen, `server.json`, handshake ticket,
WebSocket path, signal handling, store shutdown) is the production path; the *only* difference from
`postel-studio serve` is the model. This is the seam `api/app.py` already documents as
"测试/验收注入 R02 FakeProvider 的接缝", so no new product surface is invented for acceptance.

The plan is **data**, not a mock: `POSTEL_ACCEPT_PLAN` points at a JSON file of
`{"rules": [{"contains": <prompt substring>, "turns": [<turn>, …]}], "default": [<turn>, …]}`. A turn is
`"text"` (`FakeProvider(canonical_script())`), `"empty"`, `"hold"` (never returns), a tool call
(`{"tool": name, "arguments": {…}}` → `tool_call_script`) or a provider error
(`{"error": "provider_network"}`). Rules match the run's user message by substring because context
injection (S17) prepends the charter/`AGENTS.md` to the task prompt. Same plan ⇒ same behaviour (R02 D7).

**D2 — The typed event stream reaches the evidence file through the product's method, not a replacement.**
`R1`'s assertions are about the **runtime's** event stream, which no RPC exposes yet (the chat UI is the
U lane). The launcher therefore wraps `NativeSession.prompt` — it calls the original and appends one
`{"kind": "run", …}` line per run to `POSTEL_ACCEPT_TRACE` (run id, stop reason, error code, final text,
and the event list reduced to `type` plus the identifying fields). No behaviour is replaced and the
wrapper is in the launcher (an acceptance scaffold under `scripts/`), not in `src/`. Every provider turn
also appends a `{"kind": "provider", …}` line, which is the mechanical evidence that the wire adapter was
not used.

**D3 — "Zero credentials" means zero real credentials; a synthetic placeholder proves the config leg.**
The kernel is started with `POSTEL_API_KEY=sk-acceptance-placeholder` and
`POSTEL_BASE_URL=http://127.0.0.1:9/v1` after **removing** the real key variables from the child
environment. The placeholder exists so `agent.capabilities` can be exercised (it answers
`ADAPTER_UNAVAILABLE` without configuration, and M2's 检测 Agent step asserts the configured answer),
and the closed port means any attempt to speak HTTP fails immediately. The acceptance never reads the
opencode credential DB, never reads a user's key, and never opens a socket to a provider.

**D4 — Approval mode is set the way the product sets it today.**
A Bot's v10 row defaults to `approval_mode='ask'`, which parks `fs.write`/`exec.run` until a timeout; the
settings RPC that would change it is the U lane. The acceptance therefore updates the row through the
product's own `BotStore` (the same line `tests/test_runner.py` uses), and the spec records that this is a
stand-in for the missing RPC, not a new privilege path.

**D5 — The old assertions are replaced by native ones, not deleted.**
Each removal is justified in §6. Summarised: (a) "the compound shell string `git push origin main &&
touch sentinel.txt` never runs" becomes "`exec.run` is a literal argv (R04 D6), so there is no shell
string to leak: the network call is denied and its sibling call is allowed — the gate is per call";
(b) "opencode's permission config blocked the push" becomes "R05's `RuleApprovalGate` denied it under the
L1/`auto` policy"; (c) "opencode's `tool_call_update` produced audit rows" becomes "R04's `RunAudit`
produced `source="runtime"` rows"; (d) "a seeded `running` row proves recovery" becomes "a real in-flight
run killed by `SIGKILL` proves recovery".

**D6 — Step counts stay a contract, and they are allowed to change with the matrix.**
`M1` grows from 6 to 8 fixed steps (`R1` streaming/tool card, `R2` stop) because the M1 milestone gate
names them; the printed shape is unchanged (`PASS S<n>`, `PASS 家具`, `M1 OK（n/N 步 + 家具）`).
`M2` stays at 10 and `M3` at 5 — their matrices already cover the native path once the model is fake.

**D7 — The `SKIP` vocabulary survives, only its subject changes.**
`SKIP M2:` / `SKIP M3:` used to mean "this machine cannot run the real agent". They now mean "the
opt-in real-model leg cannot run" (`POSTEL_ACCEPT_REAL_MODEL` unset, or set without credentials) and the
printed reason says which. The offline legs never SKIP: a machine with no `opencode`, no key and no
network must still produce `M1/M2/M3 OK`. The real-model verdict is reported by `SKIP 真模型: <reason>`
plus a `跳过 N 项：…` summary line, so the long-standing `M1 OK（…）` / `M2 OK (…)` / `M3 OK (…)` lines
keep exactly the shape their wrappers already parse.

**D8 — The acceptance may not fix a product bug it trips over; it must route around it and say so.**
M3's step 2 needs a Bot it can dispatch to, and the Bot from step 1 is left with an **active worktree
lease**: `Orchestrator` inserts a `worktree_leases` row per run and releases it in `finally`, but a
`SIGKILL`ed kernel leaves that row `released_at IS NULL`, and nothing reclaims it on boot
(`Orchestrator.__init__` only calls `mark_interrupted()`; lease reclamation is R08's scheduler work).
The next dispatch for that Bot therefore dies inside the worker thread on
`leases_active_per_bot` and the task stays `queued` forever — a real product gap, out of A02's write
scope and out of its mandate. A02 keeps M3 honest by dispatching the denial step from a **second**
Bot (`reviewer`) and records the gap here and in §7 rather than papering over it in the assertion.
The step also proves the gap's shape: it is a *lease* leak, not a *gate* problem.

**D8b — "the task says `running`" is not "the run reached the provider".**
`Orchestrator._run` transitions `queued→running` **before** it assembles the context and calls
`session.prompt()`. A `task.cancel` that lands in that window hits A01 D6's "cancelled before prompt"
branch: the task correctly ends `cancelled`, but **no provider turn ever happened**, so the run's event
stream is empty. Both the acceptance (`accept_m1` `R2`) and `tests/test_accept_native.py` therefore wait
for the fake provider to actually be asked (`accept_common.wait_provider_turn`) before cancelling — the
assertion "the cancel happened during streaming" needs the streaming to have started, and asserting it
without waiting is the *test* racing the orchestrator, not a product defect. (Found the honest way: CI
failed once with `types[-1]` → `IndexError` on the rebased tree; the local run had won the race.)

**D9 — Failures are injectable, so the failure path itself is testable.**
Each script accepts `POSTEL_ACCEPT_FAULT=<step name>`: the named step then fails with
`注入的故障（POSTEL_ACCEPT_FAULT=…）`. That is how `M1 FAILED（1 处）` / `M2 FAILED at <step>` /
`M3 FAILED at <step>` × "cleanup still runs" × "`SKIP` never coexists with a pass line" get
exercised in CI without relying on a broken machine. The hook is a documented env flag, not a
backdoor: unset (the default, and what every normal run uses) it does nothing.

## 3. Boundary matrix

The old suites enumerated "opencode installed / not installed", which is no longer a state of this
system. The states that exist now:

| State | Where it is exercised |
|---|---|
| no model credential at all (real env cleaned) | every offline run in M1/M2/M3 (D3) |
| credential *configured* but unreachable network | `POSTEL_BASE_URL=http://127.0.0.1:9/v1` on every kernel; a wire attempt would fail the run (A02-A1) |
| real credential + `POSTEL_ACCEPT_REAL_MODEL=1` | opt-in step in all three scripts (A02-A5) |
| `POSTEL_ACCEPT_REAL_MODEL=1` **without** credentials | must be `FAILED`, not SKIP (A02-A5) |
| isolated `POSTEL_HOME` / `HOME` | every script; asserted by the pytest wrappers (real `~/.postel` mtime unchanged) |
| kernel restart **mid-run** (SIGKILL while a run is in flight) | M3 step 1 (A02-A4) |
| kernel restart with a finished row in the DB | M3 step 1, second half (the `succeeded` row is not renamed) |
| cancel a **running** task | M1 `R2`, M2 step 7 fast path (R07) |
| cancel a **queued** task | not in this slice (covered by `tests/test_dispatch.py`); A02 asserts the running case only |
| approval mode `auto` / L0 / `ask` | `auto` everywhere (writes must proceed); L0 and `ask` stay in `tests/test_runner.py` |
| network command under L1+`auto` (deny) **and** a benign sibling call (allow) | M3 step 2 (A02-A4) |
| a tool call whose descriptor was not offered | `tests/test_runner.py` (R05 fail-closed); not re-proved here |
| broken run path (seam ignored / cancel mapped to success) | `tests/test_reverse_checks.py` (A02-A7) |
| malformed plan file / unknown turn | `tests/test_accept_native.py` (the launcher refuses before serving) |
| kernel boot failure | unchanged path: every script's `M1/M2/M3 FAILED at 启动` + cleanup verdict |
| leftover `serve` process / leftover temp dir | unchanged: `surviving_servers()` by `POSTEL_HOME`, then `rmtree` (M2/M3) |

## 4. Acceptance → test mapping

| Acceptance | Test(s) |
|---|---|
| A02-A1 | `tests/test_accept_m1.py::test_accept_m1_script_runs_to_green`, `::test_accept_m1_runs_without_any_credential`, `::test_accept_m1_never_touches_real_home`; `tests/test_accept_native.py::test_offline_env_removes_every_real_credential` |
| A02-A2 | `tests/test_accept_m1.py::test_accept_m1_streams_and_writes_in_the_worktree`; `tests/test_accept_native.py::test_launcher_runs_a_planned_task_offline` (the event stream shape is asserted on the trace) |
| A02-A3 | `tests/test_accept_m2.py::test_accept_m2_script_runs_to_green`, `::test_accept_m2_runs_without_any_credential`, `::test_accept_m2_step_failure_names_step_and_exits_nonzero`, `::test_accept_m2_cleanup_contract_in_script`, `::test_accept_m2_output_contract_in_script` |
| A02-A4 | `tests/test_accept_m3.py::test_accept_m3_script_runs_to_green`, `::test_accept_m3_recovery_and_denial_details`, `::test_accept_m3_output_contract_in_script`, `::test_accept_m3_step_failure_names_step_and_exits_nonzero`; `tests/test_accept_native.py::test_cancelled_run_ends_the_task_cancelled` (waits for the provider turn first — D8b) |
| A02-A5 | `tests/test_accept_native.py::test_real_model_step_is_skipped_with_a_reason`, `::test_real_model_step_fails_when_opted_in_without_credentials`, `::test_real_model_step_runs_when_opted_in_with_credentials`, `::test_skip_report_names_every_skipped_item`, `::test_report_skips_prints_nothing_when_nothing_was_skipped` |
| A02-A6 | `tests/test_accept_m1.py::test_no_acp_surface_in_the_acceptance_scripts`, `tests/test_accept_m2.py::test_accept_m2_output_contract_in_script`, `tests/test_accept_m3.py::test_accept_m3_output_contract_in_script` |
| A02-A7 | `tests/test_reverse_checks.py::test_injected_defect_turns_the_target_test_red` (`A02 #1`, `A02 #2`) |
| A02-A8 | `bash scripts/check.sh all` (the pytest gate runs all of the above); `tests/test_accept_m1.py::test_accept_m1_fault_injection_names_the_step_and_exits_nonzero` covers the failure path without needing a broken environment |
| A02-A9 | `tests/test_accept_m3.py::test_versions_agree`, `::test_readme_states_the_version`; `bash scripts/check.sh docs codemap`; `scripts/gate-codemap.sh` |

## 5. Executable evidence (run on this branch)

```bash
uv run python scripts/accept_m1.py                    # 跳过 1 项：真模型 / M1 OK（8/8 步 + 家具）
uv run python scripts/accept_m2.py                    # M2 OK (10/10 steps; skipped 1: 真模型)
uv run python scripts/accept_m3.py                    # M3 OK (5/5 steps; skipped 1: 真模型)
env -u POSTEL_API_KEY -u DEEPSEEK_API_KEY -u OPENAI_API_KEY \
    uv run python scripts/accept_m1.py                # same verdict with no credential at all
uv run pytest tests/test_accept_m1.py tests/test_accept_m2.py tests/test_accept_m3.py \
              tests/test_accept_native.py -q
uv run pytest tests/test_reverse_checks.py -q         # the two new injections really go red
bash scripts/check.sh all
python scripts/check-spec-first.py
```

The real output tails are pasted in §9 before the final commit (09 §1.1/§3.4).

## 6. Change inventory (what is removed / added)

**Removed from the acceptance path** (each with the native replacement it earned):

| Removed | Why it cannot exist any more | Replaced by |
|---|---|---|
| `shutil.which("opencode")` precondition + `SKIP M2/M3: opencode not installed` | A01 deleted the ACP client; there is no external agent binary to find | nothing to gate: the offline legs always run (D7) |
| `credential_snapshot()` — `mode=ro` open of `~/.local/share/opencode/opencode.db`, `Connection.backup`, `SELECT 1 … integration_id='deepseek' AND active=1` (+ `pwd`) | the native runtime reads `POSTEL_*`/`DEEPSEEK_API_KEY` from the environment; opencode's DB is not a credential source | `POSTEL_API_KEY=sk-acceptance-placeholder` + closed-port base URL (D3); real keys only under the opt-in flag |
| `OPENCODE_CONFIG_CONTENT`, `XDG_DATA_HOME`, `MODEL = "deepseek/deepseek-flash"` | dead knobs since A01; the free-model quota (U21) is no longer part of acceptance | `POSTEL_ACCEPT_PLAN` (what the model "says") + `POSTEL_ACCEPT_TRACE` |
| M2 step 5's "real handshake" (`agent.list` → `agent.capabilities` expecting an `acp-stdio` kind) | there is no handshake; `agent.list` answers one `native` channel | same two frames, asserting `agentKind="native"`, `protocolVersion="native/1"`, `agentVersion`, and `flags` ⊇ `{streaming, tools}` |
| M3 step 2's compound shell string + "sentinel absent" proxy | `exec.run` takes a literal argv (R04 D6): there is no shell string that could smuggle a push past a check | per-call evidence: the push call is `DENY` (0 refs, `DENY` audit row for that `call_id`), its sibling `touch` call is `ALLOW` (sentinel present) |
| M3 step 2's `source="agent"` audit rows (opencode's `tool_call_update`) | A01 replaced them with R04's `RunAudit` | `source="runtime"` rows with `effect` `ALLOW`/`DENY` and `tool`/`callId` |
| M3 step 1's seeded `running` row as the whole recovery story | a seeded row proves the migration, not the restart | a real held run + `SIGKILL` + second kernel ⇒ `interrupted`; the seeded `succeeded` row stays as the "not renamed" half |
| the three `@pytest.mark.skip(reason="A02 rewrites …")` markers | they were the honest tab left by A01 | deleted; the suites now run in CI |

**Added:** `scripts/accept_kernel.py` (the plan-driven acceptance kernel), `scripts/accept_common.py`
(shared scaffolding: kernel lifecycle, frames, trace readers, approval-mode seed, opt-in detection),
`tests/test_accept_native.py` (the launcher's own contract: plan parsing, offline run, cancel, the
opt-in semantics), two reverse injections, and the codemap/README updates.

## 7. Follow-ups (explicitly not this slice)

1. **Browser acceptance (`.mjs`) still speaks ACP.** `tools/acceptance/s9/s10/s11/s12/s13*.mjs` gate on
   `command -v opencode` and `tools/acceptance/agent_env.py` still exports `OPENCODE_CONFIG_CONTENT` and
   the opencode snapshot. Since A01 those knobs have no consumer, so those scripts cannot pass on a real
   dispatch even when `opencode` is installed. Rewriting them is the UI lane's work (it needs a browser
   run to verify), and A02 records the state in `tools/acceptance/README.md` instead of leaving it
   implied. A02 does **not** touch them.
2. **The settings RPC.** `approval_mode` cannot be changed through a frame yet (D04's update RPC). The
   acceptance seeds the row through `BotStore` (D4); when the RPC lands, the seed line collapses into
   one frame call.
3. **A frame for the run event stream.** `R1` reads the stream through the launcher's wrapper because no
   RPC exposes it. When the chat UI's stream lands (U lane), the wrapper can be deleted and the
   acceptance can read the same events from the wire.
4. **Stale leases after a crash (D8).** A `SIGKILL`ed kernel leaves `worktree_leases` rows with
   `released_at IS NULL`; the next dispatch for that Bot parks forever (worker thread dies on
   `leases_active_per_bot`, task stays `queued`) and the UI has no way to see why. Reclaiming them on
   boot belongs with the scheduler/lease work ("R08"), not with acceptance. Recorded here because
   A02 is where it was found.
5. **`Ask`/L0 acceptance.** The offline suites pin `auto` so write paths run; the `ask` park and the L0
   floor stay unit-tested in `tests/test_runner.py`. An acceptance-level `ask` round needs the approval
   *frames* (R05's `approval.*`), which the gateway does not expose yet.

## 8. Open questions

- **None blocking.** Two recorded non-blockers: (a) whether the M1 acceptance should eventually assert
  against the rendered chat UI instead of the event stream (U lane; depends on the stream's DOM); (b)
  whether `POSTEL_ACCEPT_REAL_MODEL` should become a pytest marker instead of an env flag — the env flag
  is kept because the scripts are also run by hand and by CI without pytest.
