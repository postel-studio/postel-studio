# Q03 · Performance: turn latency, UI responsiveness, memory/leak budgets

- **Type** measurement + budget spec (+ minimal fixes only where a budget is missed) · **Size** M ·
  **Branch** `feat/q03-performance` · **Depends on** U02 (chat streaming), R03 (turn loop), R08
  (scheduler), D07 (`repo.file`/`repo.stats`/`audit.list`), U04/U05 (repo + submission views) — all
  merged.
- **Write scope**: `tests/`, `tools/acceptance/`, `scripts/evidence/q03.toml`,
  `docs/design/issues/Q03-*`, `docs/codemap/`, and `src/postel_studio/web/` **only** if a measured
  stall forces a fix (§7). U10 owns `web/assets.py` in this wave; §7 states exactly what Q03
  changed there and why, if anything.
- **No** schema change, no new RPC, no new error code, no new dependency (puppeteer-core and the
  standard library only).

**User path**: nothing new is clickable. What the user gets is a workbench that **provably** stays
usable while a Bot streams, after a long thread, and on a repository with a large diff; and a
number they can re-run — not a claim that it "feels fine".

This is a **measurement slice**: the budgets below are proposed here and then either met with a
measured number or recorded as missed with a dated plan. A number that was not measured by the
commands in §3 does not appear in this document.

## 1. Budgets and where they come from

The design set **names the acceptance** but sets **no numeric budget** ([15](../15-build-plan-70.md)
E7 Q03: "budgets met on fixture repo; no UI stall"), and the runtime design describes the streaming
mechanism without a latency target ([16](../16-runtime-design.md#3-turn-loop): "relay
`text`/`thinking` deltas as they arrive"). So Q03 proposes the numbers and states its provenance.
Three sources are used, and each row says which one:

- **P** — **perceptual**: Nielsen's classic response-time limits (0.1 s ≈ "instantaneous", 1 s ≈
  "flow of thought uninterrupted", 10 s ≈ "attention lost"). A workbench is a direct-manipulation
  UI, so the 0.1 s / 1 s bands are the ones that matter.
- **C** — **the browser's own definition**: Chrome reports a *long task* for any task that occupies
  the main thread for more than **50 ms** — the threshold past which an input can visibly wait, so
  "no long tasks while streaming" is a testable form of "no UI stall". Interaction-to-next-paint
  (INP) is "good" at **≤ 200 ms** in Core Web Vitals, which is the ceiling for the one-off renders.
- **S** — **the shipped protocol caps**, which make a bound measurable rather than unbounded:
  `PAGE_SIZE_MAX = 100` per page, `FILE_MAX_BYTES = 512 KiB`, `STATS_WINDOW_COMMITS = 200`,
  `STATS_FILES_MAX = 100`, and `repo.diff`'s default `maxChars = 100 000`.

All budgets are **p95** where a distribution exists (20 samples for turns, 20 paged reads for
backend reads) and a **max** where the user experiences a single event (one big render, one long
task). The provider is a **local SSE stub** (§2), so provider network time is ~0 and a miss is the
kernel's or the page's fault, not the internet's.

| # | Budget | Value | Source | Why this value |
|---|---|---|---|---|
| **T1** | `thread.send` → first `thread.message.delta` (TTFT) p95, 20 turns | ≤ 500 ms | P | Half the "flow" band: the first token must feel like a reaction, and with a local provider almost the whole number is kernel overhead the user is waiting on. |
| **T2** | `thread.send` → `run.updated{state:"done"}` (short answer) p95, 20 turns | ≤ 2 s | P | One provider round + transcript/event persistence; 2× the 1 s band because a turn legitimately does more than one thing (stream, persist, checkpoint). |
| **T3** | tool round-trip (`fs.read` + `fs.write`, two provider rounds) p95, 20 turns | ≤ 3 s | P | Two model rounds + two local tool executions; still well inside the 10 s attention band. |
| **T4** | `thread.events` replay of a **200-event** thread (paged to the end, 100-event pages) p95, 20 replays | ≤ 150 ms | P + S | A reload is a direct-manipulation event; 200 rows is two pages at `PAGE_SIZE_MAX`, so 150 ms leaves room for the WS frame, not for the query. |
| **B1** | `repo.stats` on a **1 000-commit** repository p95 | ≤ 500 ms | P + S | The Insights tab may show a skeleton once, but a bounded walk (`STATS_WINDOW_COMMITS = 200`) must not turn into a second of blank pane. |
| **B2** | `repo.file` on a **512 KiB** text file p95 | ≤ 150 ms | P + S | Clicking a file is direct manipulation; `FILE_MAX_BYTES` is the shipped cap, so this is the worst honest case. |
| **B3** | `audit.list` (`limit = 50`) on a **100 000-line** audit log p95 | ≤ 250 ms | P | Paged read of an append-only file, one click per page; above 250 ms a reviewer starts noticing the panel, but the read is a file scan, not an index lookup. |
| **U1** | longest main-thread task while deltas stream (1 turn) | ≤ 50 ms | C | That *is* the long-task threshold: at most zero long tasks in the streaming turn. |
| **U2** | input-event duration p95 while deltas stream (keys typed into the composer) | ≤ 100 ms | P + C | "Instantaneous" band, comfortably under the INP "good" ceiling. |
| **U3** | input-event duration p95 with a **2 000-message** thread in the DOM | ≤ 100 ms | P + C | Same ceiling; the point is that DOM size must not be what the user feels. |
| **U4** | longest main-thread task rendering one **3 000-line diff** (truncated at 100 000 chars by `maxChars`) | ≤ 200 ms | C | A one-off click; keep it inside INP "good". |
| **U5** | longest main-thread task loading one **100-message** history page (`thread.messages` page) | ≤ 200 ms | C | Same: one page is one user gesture. |
| **M1** | post-GC JS heap after repo view + 2 000-message thread + 3 000-line diff | ≤ 200 MB | — | A desktop workbench tab; the number is a ceiling chosen so a regression that materializes the transcript or the diff twice is visible, not a target. |
| **M2** | leak: post-GC heap growth across **10 navigation cycles** (navigate in → measure → navigate out → 9 more cycles) | ≤ 20 MB total, and no cycle-over-cycle mean slope ≥ 2 MB | — | "No unbounded growth": 10 cycles at ≤ 2 MB each is the largest drift that still amortises to nothing at 100 cycles. |

**M1/M2 are deliberately loose** and machine-dependent in a way T/U rows are not: JS heap number
and Chrome's GC timing vary with the Chrome build and its allocator (§8).

## 2. Method: how each number is obtained, and why it is trustworthy

Everything is measured against the **real** kernel, the **real** WebSocket protocol and a **real**
local SSE provider — no mocked transport in the measured path. That is the same discipline the U02
browser harness uses, and it is what makes a latency number mean something: the frame encode/decode,
the SQLite writes, the event publish path and the DOM update are all inside the measurement.

| Row | Harness | What is timed |
|---|---|---|
| T1–T3 | `tools/acceptance/q03_perf.py` — real `postel-studio serve --port 0` subprocess, real WS client (`websockets.sync.client`), real SSE stub (`q03_provider_stub.py`, a sibling of `u02_provider_stub.py`; §6 says why it exists) | client-side `time.monotonic()` around the `send` frame write and the matching delta / terminal event on the same socket |
| T4 | same harness, after the turn loops have produced the events | `thread.events` paged with `afterSeq` until `hasMore` is false, per replay |
| B1 | same kernel, `repo.stats` over WS | the whole RPC round trip (frame → git → frame) |
| B2 | same kernel, `repo.file` over WS | same |
| B3 | same kernel, `audit.list` over WS against a 100 000-line `audit.jsonl` in an isolated `POSTEL_HOME` | same, `limit = 50` |
| U1–U5 | `tools/acceptance/q03_ui.mjs` — real Chrome via the repo's puppeteer-core harness, real kernel, real stub | `PerformanceObserver` for `longtask` (installed before navigation) and for `event` with `durationThreshold: 16` (Event Timing API) |
| M1–M2 | same Chrome harness | `Runtime.getHeapUsage` + `performance.memory.usedJSHeapSize` after `gc()` (`--js-flags=--expose-gc`); renderer RSS from `SystemInfo.getProcessInfo` + `/proc/<pid>/status` |

Why these numbers can be trusted:

1. **Warm-up is explicit.** Every timed distribution discards its first sample (connection, first-run
   SQLite page cache, first git process). The discard is printed, not hidden.
2. **The provider is scripted, not variable.** The stub answers in a fixed number of fixed-size
   chunks with `--chunk-delay 0`; a delta arriving late is a kernel/DOM fact.
3. **Input latency is Chrome's own measure, not a stopwatch around `page.type`.** Event Timing
   entries carry *processing + presentation* delay for a real trusted input event dispatched through
   CDP.
4. **A budget breach fails the command** (exit 1, `CHECK ✗`), so the evidence digest in §3 changes
   when a budget stops being met — the number is pinned by the digest, not pasted (C07).
5. **The 3 000-line diff is real `git diff` output** between two refs, through `repo.diff` with its
   shipped `maxChars` cap — the page renders what a user would get, including the truncation.

## 3. Results

The numbers below are produced by the two harnesses in §2; they are **not** pasted here (C07). The
authoritative, re-runnable command is:

```text
$ uv run python scripts/evidence.py q03
digest sha256:…
```

| # | Budget | Measured | Verdict |
|---|---|---|---|
| T1 | TTFT p95 ≤ 500 ms | see `q03_perf.py` output | |
| T2 | full turn p95 ≤ 2 s | see `q03_perf.py` output | |
| T3 | tool round-trip p95 ≤ 3 s | see `q03_perf.py` output | |
| T4 | 200-event replay p95 ≤ 150 ms | see `q03_perf.py` output | |
| B1 | `repo.stats` p95 ≤ 500 ms | see `q03_perf.py` output | |
| B2 | `repo.file` p95 ≤ 150 ms | see `q03_perf.py` output | |
| B3 | `audit.list` p95 ≤ 250 ms | see `q03_perf.py` output | |
| U1–U5, M1–M2 | as in §1 | see `q03_ui.mjs` output | |

## 4. What the measurement found (and what was fixed)

See §7. This section is filled in only with findings that the harness produced; a budget that is
met is recorded as met, with the command that shows it.

## 5. Regression guard

- **Backend**: `tools/acceptance/q03_perf.py` exits non-zero when any §1 row is missed. It is
  registered as the `q03` evidence command, so its verdicts (not its timings) enter the digest.
- **Unit-level guard**: `tests/test_perf_budgets.py` runs the cheap rows in-process (no subprocess,
  no browser) with the **same** budget constants read from `tools/acceptance/q03_budgets.json`, and
  fails when a budget is exceeded. It also asserts the spec's table (§1) and the JSON agree — a
  budget cannot be silently changed in code without changing the document that justifies it.
- **UI**: `tools/acceptance/q03_ui.mjs` follows the repo's acceptance convention: it `SKIP`s (exit
  0) when Chrome/puppeteer-core is absent, and is **not** wired into CI — a skipped run is printed
  as skipped, never as passed (09 §3.2).

## 6. The fixture: what is measured on what

- **Fixture repository** (`q03_seed.py`): a real git repository with **1 000 commits**, a tracked
  tree that includes a **512 KiB** text file and a **binary** file, and two refs whose three-dot
  diff is **3 000 changed lines** (each ~40 chars, so `repo.diff` truncates it at 100 000 chars —
  the honest worst case, not a padded one).
- **Thread fixtures**: one thread that reaches **2 000 messages** through the production store, and
  one thread that accumulates **200 persisted events** through real runs (not by inserting rows by
  hand: the replay number must be about rows the executor actually writes).
- **Audit log**: 100 000 JSON lines in the isolated `POSTEL_HOME`'s `audit.jsonl`, written through
  the same shape `RunAudit` writes.
- **Provider stub**: `tools/acceptance/q03_provider_stub.py` is a sibling of `u02_provider_stub.py`
  rather than an edit to it: U02's stub is that slice's frozen fixture (its branches are asserted by
  `u02_chat.mjs`), and Q03 needs two shapes it deliberately does not script — a single turn with
  **`fs.read` then `fs.write`**, and a **long** stream (thousands of deltas) that actually stresses
  the append path. Same discipline: a real HTTP + SSE server the kernel's own `openai_chat` adapter
  connects to.

## 7. UI stall: findings and fixes

Pending measurement. If §2's browser harness finds a task over U1/U4/U5, the fix belongs in
`src/postel_studio/web/assets.py` (the delta append path and/or the diff renderer), and this section
states what changed. Because U10 owns that file in this wave, a change here is held to the minimum
that removes the measured stall and nothing else — no refactor, no rename, no behaviour change that
U02/U03/U08's acceptance scripts could see.

## 8. What is machine-dependent (do not read as a universal promise)

- **All timings.** This machine: 12 logical cores, warm page cache, local `tmpfs` state root, no
  container CPU quota. A 2-core CI runner or a cold cache can be 3–10× slower on B1/B3.
- **The backend rows are the same order on any machine** (they are dominated by git/HTTP/JSON, not
  by CPU count), but the absolute values are not portable; the budgets are calibrated to be met
  with margin on this machine and the margins are printed by the harness.
- **M1/M2** depend on the Chrome build, its allocator, and when it chooses to GC. The harness forces
  `gc()` and takes the minimum of five post-GC reads to reduce (not remove) that noise.
- **U1–U5** depend on Chrome's task scheduling and on the machine's single-core speed. They are
  measured on the same machine as the backend rows, in a headful-less Chrome with the default
  renderer flags plus `--js-flags=--expose-gc`.
- **The browser rows require Chrome + puppeteer-core** on the measuring machine; without them the
  harness skips (and says so) rather than passing.