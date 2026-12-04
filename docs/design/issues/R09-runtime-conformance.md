# R09 — Runtime conformance suite (one runner, one case table)

**Slice:** R09 (doc [15](../15-build-plan-70.md) §3/§4, E1 — native runtime), lane A/runtime.
**Depends on:** R01 (contract + event union), R02 (the scripted `FakeProvider` and the normalised
provider-error namespace), R03 (`LoopRuntime`, the terminal-event discipline), R04 (`ToolExecutor`
seam + descriptors), R05 (`RuleApprovalGate` / `InMemoryApprovalPark`), R06 (deterministic
`compact()` planner), R07 (interrupt, retry policy, usage accounting).
**Design:** [16 §2, §3, §4, §6, §10](../16-runtime-design.md) is authoritative.
**Write scope:** `tests/`, `docs/design/issues/R09-*`, `docs/codemap/`.
**Not in scope:** any change to production behaviour. If the suite finds a defect it is written up
below (§5) and pinned by an expected-failure case; the runtime is **not** fixed here.

## 1. What "conformance" means here

R09 is not a second copy of the per-slice tests. Each of R01–R08 already proves its own slice with
a dedicated suite; R09 answers a different question:

> Driven through **one shared, parameterised fake provider**, does the runtime keep the *cross-cutting*
> contract that no single slice owns — the invariants that only hold if the loop, the approval park,
> the tool seam, the usage accountant and the compaction planner agree with each other?

Two consequences follow, and they shape the whole suite:

1. **Every case names a contract statement, not an implementation detail.** The case table (§2)
   carries the doc/slice ruling each case pins (`doc 16 §2`, `R03 D6`, `R05 A4`, …). A reviewer can
   check a case against the spec without reading `loop.py`.
2. **The case table is finite and enumerated.** `tests/test_r09_runtime_conformance.py` runs the
   table with one runner and prints one report line per case. A new invariant means a new named
   case; it cannot hide inside a 60-assertion function.

The parallel to D06 is deliberate. D06 checks the **protocol surface** (methods, frame codes,
topics) by deriving it from `07` and the routing table; R09 checks the **runtime contract** (event
order, terminals, approval-once, cancellation, accounting) by driving the same loop the product
ships. D06 answers "did a method ship without a case?"; R09 answers "can the runtime still be
described by one contract?" — the property the M4 ledger named as missing (15 §4.2).

Terminology used below:

* **shared provider** — one `ConformanceProvider`: a `FakeProvider` script per model round, request
  recording, optional hold points, and the declared capabilities. Every case parameterises it; no
  case invents its own chunk vocabulary.
* **run** — one `LoopRuntime.run(request)` iterator, drained to exhaustion (or aborted through the
  real `abort()`).
* **terminal** — `run.done` / `run.error` / `run.cancelled`. The loop's frozen discipline is
  *exactly one terminal, always last* (R03 D6, R07 A6).

## 2. The case table

`family` is the report column; `invariant` is what the case pins; `contract` is the statement it
pins it against.

| # | Case | Family | Invariant pinned | Contract |
|---|---|---|---|---|
| 1 | `turn/event-order` | turn | One prompt produces `run.started` → `turn.started` → thinking/text deltas → `text.done` → (`usage`) → `turn.done` → `run.done`, every event carries the request's ids, exactly one `run.started` and one terminal. | doc 16 §2, R03 D2/D6 |
| 2 | `turn/text-accumulation` | turn | Concatenated `text.delta` equals `text.done.text` per completed round; thinking deltas are relayed once, never duplicated; one `text.done` per round. | R03 D2, R07 D3 |
| 3 | `turn/terminal-on-every-path` | turn | A 15-branch matrix (stop, tool ok, tool error, denied, provider error, partial error, abort mid-stream, max_turns, max_tokens, wall_clock, `length`, `error` finish, `cancelled` finish, `tool_calls` with no chunk) ends with **exactly one** terminal event and nothing after it. | R03 D6, R07 A6 |
| 4 | `tool/round-trip` | tool | A tool call yields `tool.started` → `tool.done(ok)` in that order; the executor's content reaches the **next round's** history as an assistant `tool_calls` message (raw arguments) + a `tool` message (same call id); the run continues. | R03 D3/D4 |
| 5 | `tool/error-result-continues` | tool | A tool returning `state="error"` produces `tool.done(error)`, is fed back once, and the run continues to its normal terminal (a tool failure is a result, never a crash). | R03 D4, R05 A4 |
| 6 | `tool/raised-failure-continues` | tool | An executor that **raises** on a non-idempotent tool produces `tool.done(error)` and the run still terminates normally (no retry, no crash). | R07 D9, R03 D4 |
| 7 | `tool/invalid-arguments` | tool | Arguments that are not a JSON object produce `tool.started(input={})` + `tool.done(error)` without entering the executor body, and the run continues. | R03 D4 |
| 8 | `tool/unknown-tool-denied` | tool | A call naming a tool the request did not offer is denied by the real gate: `tool.done(denied)`, body count 0, run continues. | R05 A1/A4 |
| 9 | `approval/park-then-allow-once` | approval | At `ask` the run parks with exactly **one** `ask`, no `tool.started` before the decision and body count 0; `allow` executes the body **exactly once** and ends with one `run.done`. | R05 A4, R03 D5 |
| 10 | `approval/deny-never-executes` | approval | `deny` produces `tool.done(denied)`, body count 0, and the run continues (the model gets a denied result and can recover). | R05 A4 |
| 11 | `approval/second-decision-refused` | approval | A second decision on the same approval is refused (`UnknownApprovalError`) and the body still ran exactly once. | R05 D6/D7 |
| 12 | `approval/foreign-run-refused` | approval | A decision naming another run's approval id is refused and leaves the real ask pending; the real decision then works. | R05 D6/D7 |
| 13 | `approval/run-scope-suppresses-ask` | approval | An `allow` with `scope="run"` executes once and suppresses the next `ask` for the same tool in the same run (two calls, two executions, one `ask`). | R05 D7 |
| 14 | `approval/abort-while-parked` | approval | Aborting a parked run ends with one `run.cancelled("aborted")`, the body never runs, the park holds nothing afterwards, and a late decision is refused. | R05 A5, R07 A2 |
| 15 | `interrupt/hold-before-first-token` | interrupt | A provider that never returns is interrupted cleanly: one `run.cancelled("aborted")` as the last event, no `text.done`/`turn.done`, the provider generator is closed, exactly one provider request. | R07 A1/D1/D2 |
| 16 | `interrupt/hold-mid-stream` | interrupt | Aborting a provider blocked after one delta keeps the streamed text exactly once, emits no `text.done`/`turn.done` for the interrupted round, and ends with one `run.cancelled("aborted")`. | R07 A1 |
| 17 | `interrupt/no-tool-after` | interrupt | Aborting while the **first** of two parallel tool calls runs: only that body was entered, no `tool.done`, no tool result fed back, one cancelled terminal. No tool executes after the interrupt lands. | R07 A1 |
| 18 | `context/loop-has-no-compaction` | context | The turn loop forwards the caller's history **verbatim** and appends exactly `assistant(tool_calls)` + `tool` per round; it applies no context-window/compaction rule of its own (see finding F2). | doc 16 §6, R06 D9 |
| 19 | `context/compaction-lossless` | context | The rule that *does* exist (R06 `compact()`) keeps every stored message exactly once (retained ⊕ dropped = all seqs), is deterministic, fits its budget, never splits a tool round, and its prompt is forwarded verbatim by the loop. | R06 D9/D10 |
| 20 | `usage/per-turn-sums-to-run` | usage | Each completed round reports its own `turn.done.usage`; the cumulative `usage` event equals the per-turn sum (prompt/completion/cached and cost from the injected `ModelCost`); cached ≤ prompt for well-formed provider reports. | R07 A5, doc 16 §2 |
| 21 | `usage/failed-attempt-not-counted` | usage | A retried round's failed attempt commits no usage: only the successful round is counted once (no double count). | R07 A5 |
| 22 | `usage/zero-output-accounted` | usage | A round with no text still emits `text.done("")`, `turn.done.usage` and a `usage` event when the provider reported tokens. | R07 A5 |
| 23 | `usage/cached-exceeds-prompt` | usage | **Expected failure (F1):** a provider reporting `cached_tokens > prompt_tokens` is surfaced verbatim; the advertised invariant does not hold. The case fails if the runtime starts clamping (then the finding is stale). | R07 A5 |
| 24 | `failure/codes-normalised` | failure | Each of the five `provider_*` codes ends the run as `failed` with that exact code, exactly one `run.error`, terminal last; non-retryable codes make exactly one provider request, retryable ones are bounded at three. | R03 D7, R07 A3/A4 |
| 25 | `failure/partial-text-kept` | failure | A mid-stream provider error keeps the assistant text relayed so far exactly once (not lost, not duplicated), emits no `text.done`, and ends with one `run.error` carrying the normalised code. | R03 D7, R07 D3 |
| 26 | `failure/error-finish-normalised` | failure | A provider finish reason of `error` is normalised (not invented as `stop`): `text.done` + `turn.done(error)` + one `run.error("provider_invalid")`, text kept. | R02 D3, R03 D6 |

The table is the specification of the report: `tests/test_r09_runtime_conformance.py` fails if a case
is missing from the table, if a table entry has no runner case, or if an expected failure becomes an
unexpected pass (§3).

## 3. The runner, the report, and the expected-failure discipline

One runner (`run_cases`) executes the table in order. Like D06's runner it **does not fail fast**:
each case's verdict is recorded, and the report names the failing case and its detail. The pytest
module then has three assertions:

* every case reached its expected verdict (a failed case fails the module with the report in the
  message);
* the report names **every** case in the table, exactly once, in table order (the checklist
  property);
* the table covers all seven families, and every case declares a non-empty invariant and contract
  reference.

Expected failures are *declared in the table* (`Case.expected_failure`), not hidden behind a pytest
marker, for the same reason D06 declares its skip contract: an unexpected **pass** of an
expected-failure case is a failure too ("the finding is stale"), and a skip/failure that nobody
declared must go red.

The report is printed to the terminal reporter at the end of the module, one line per case plus a
summary line (`passed=… expected-failure=… failed=…`), so a CI log reads as a checklist:

```text
R09 runtime conformance · 26 cases
  turn      turn/event-order                    PASS
  …
  usage     usage/cached-exceeds-prompt         XFAIL  F1: provider usage is not validated
  summary   passed=25 expected-failure=1 failed=0
```

## 4. Deliberately excluded (and why)

| Excluded | Why |
|---|---|
| Real network provider (`openai_chat`) | R09 is the **runtime** contract over the provider seam; wire parsing/error mapping is R02's own suite (and D06 drives the shipped composition root). A real socket here would add flake, not coverage of the contract. |
| Real tool subprocesses / filesystem effects | The tool *implementations* are R04's conformance surface. R09 drives the `ToolExecutor` seam with a recording executor so "the body ran exactly N times" is observable; "inside-once" is asserted in R04/R05. |
| Store, transcript, session resume, scheduler | R06/R08 own persistence; R09 exercises the pure runtime and the pure `compact()` planner. Adding SQLite would make this suite test the store twice. |
| Wall-clock **durations** (event latency, how long a retry sleeps) | Timing-sensitive. The wall-clock *limit* is still covered deterministically: `LoopRuntime` takes an injected `clock`, so `turn/terminal-on-every-path` drives the limit with a scripted clock. Sleeping is never observed (the retry `sleep` seam is injected as a recorder). |
| A real HTTP/WebSocket frame surface | That is D06's suite; R09 speaks the typed event objects directly. |
| Fixing the findings in §5 | This slice is test-only by written instruction; the cases pin the current contract and the findings name an owner. |

## 5. Findings

**F1 — `usage.cached_tokens` is not validated against `prompt_tokens`.**
`loop._round_usage` copies the provider's `Usage` verbatim into `turn.done.usage` and the cumulative
`usage` event; only the *cost estimate* clamps `cached = min(cached, prompt)`
(`loop.py` `_cost_estimate`). A provider that over-reports cached tokens makes the accounting
internally inconsistent (`cached > prompt`), while the two numbers that a client displays are the
unclamped ones. Pinned by `usage/cached-exceeds-prompt` as an expected failure.
*Suggested owner:* R02/R07 — normalise/validate `UsageChunk` at the seam (clamp cached to prompt and
drop negatives) where the wire adapter already normalises everything else. Severity: low (the
provider is a trusted seam; a wrong provider is a provider bug), but the reported invariant is
currently unenforced.

**F2 — the turn loop has no history-growth/context-window rule.**
`loop._turn_loop` takes `request.messages` as given, appends the assistant/tool messages each round,
and re-sends the whole list; it never consults `provider.capabilities.max_context`, never compacts,
never trims, and there is no `checkpoint`/compaction event. The only growth stop is the cumulative
`max_tokens` limit, which counts **reported usage**, not prompt size — so a long run can exceed the
model window without the loop noticing. The bounds that do exist are the caller's (R06 `compact()`
before a run, R06's resume plan) and are not enforced by the loop. This is the same division of
responsibility R06 documents (compaction only changes what is *sent*, not the transcript), so it is
recorded as a **named gap**, not silently invented here.
*Suggested owner:* R06 (the planner's owner) to decide whether the composition root must always pass
a `CompactionPlan` to `LoopRuntime`, or R03 to accept a planner seam. Until then
`context/loop-has-no-compaction` pins the current contract and would go red if either lands.

No other defect was found: the terminal-event discipline, approval-once, cancellation and failure
normalisation all held under the matrix.

## 6. Relation to D06

| | D06 (protocol conformance) | R09 (runtime conformance) |
|---|---|---|
| Contract source | `07-api-contract.md` tables + `api/gateway.py` AST | doc 16 §2/§3/§4/§6 + the R01–R07 rulings |
| What it drives | a real in-process kernel (WS, SQLite, git) | the shipped `LoopRuntime` + R05 gate/park + R06 planner over the scripted provider |
| What "coverage" means | every documented method/frame code has a case | every cross-cutting runtime invariant has a named case (the seven families) |
| Failure mode it catches | a method ships without a case / a lying payload | a terminal duplicated or missing, an approval executed twice, usage double-counted, an abort that hangs |
| Report | per-method/per-code problem lists + named checks | one line per named case + a summary line |

Neither suite subsumes the other: D06 would pass with a runtime that emits one extra terminal
(the frame layer never sees a second terminal), and R09 would pass with a gateway that never
forwards events. Both are needed.

## 7. Acceptance mapping

| Requirement | Where |
|---|---|
| one runner, one case table, every case named | §2 + `tests/test_r09_runtime_conformance.py` |
| turn shape / exactly one terminal | cases 1–3 |
| tool round trip + error rule | cases 4–8 |
| approval exactly-once, refusals, abort-while-parked | cases 9–14 |
| interrupt within one turn, no tool after it lands | cases 15–17 |
| compaction / context limit: the rule as found, named | cases 18–19, finding F2 |
| usage sums, cached ≤ prompt, zero output | cases 20–23 |
| failure normalisation + text kept | cases 24–26 |
| conformance report at the end of the run | §3, `Report.table()` printed by the module |
| no production behaviour change | write scope: `tests/`, this doc, `docs/codemap/` only |