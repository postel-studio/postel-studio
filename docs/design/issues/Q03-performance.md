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
| **T2** | `thread.send` → `run.updated{state:"done"}` (short answer) p95, 20 turns | ≤ 2000 ms | P | One provider round + transcript/event persistence; 2× the 1 s band because a turn legitimately does more than one thing (stream, persist, checkpoint). |
| **T3** | tool round-trip (`fs.read` + `fs.write`, two provider rounds) p95, 20 turns | ≤ 3000 ms | P | Two model rounds + two local tool executions; still well inside the 10 s attention band. |
| **T4** | `thread.events` replay of a **200-event** thread (paged to the end, 100-event pages) p95, 20 replays | ≤ 150 ms | P + S | A reload is a direct-manipulation event; 200 rows is two pages at `PAGE_SIZE_MAX`, so 150 ms leaves room for the WS frame, not for the query. |
| **B1** | `repo.stats` on a **1 000-commit** repository p95 | ≤ 500 ms | P + S | The Insights tab may show a skeleton once, but a bounded walk (`STATS_WINDOW_COMMITS = 200`) must not turn into a second of blank pane. |
| **B2** | `repo.file` on a **1 MiB** text file (truncated at the shipped 512 KiB `FILE_MAX_BYTES`) p95 | ≤ 150 ms | P + S | Clicking a file is direct manipulation; the shipped cap is the worst honest case, and it is the cap that a pathological file must not escape. |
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

Two commands produce everything below; the numbers are **this machine's** (12 logical cores, warm
page cache, local `tmpfs` state root — §8) and the re-runnable verdict is the evidence digest:

The evidence command, its digest, the slice's commit range and its diffstat are rendered into the
block below (C07's `evidence.py` + C12's `spec.py render`); the UI harness is run by hand:

```text
$ node tools/acceptance/q03_ui.mjs          # Chrome + puppeteer-core only; SKIPs without them
```

<!-- evidence:begin -->
<!-- 由 `python scripts/spec.py render Q03 --base c5b874b5bd --head 6da3fd4e0` 生成；不要手改（09 §3.4）。 -->
```text
$ uv run python scripts/evidence.py q03
[1/2] backend-latency — PASS
      CHECK ✓ Q03 T1 thread.send → first thread.message.delta (time to first token), 20 turns (budget <t>)
      CHECK ✓ Q03 T2 thread.send → run.updated{done} (full short turn), 20 turns (budget <t>)
      CHECK ✓ Q03 T3 tool round-trip (fs.read + fs.write, two provider rounds), 20 turns (budget <t>)
      CHECK ✓ Q03 T4 thread.events replay of 200 events, 20 replays (budget <t>)
      CHECK ✓ Q03 B1 repo.stats on a 1000-commit repository, 10 reads (budget <t>)
      CHECK ✓ Q03 B2 repo.file of a 1 MiB text file truncated at the shipped 512 KiB cap, 10 reads (budget <t>)
      CHECK ✓ Q03 B3 audit.list (limit=50) on a 100 000-line audit log, 20 reads (budget <t>)
[2/2] budget-guard — PASS
      5 passed in <t>
digest sha256:20225d3ad60563e6 · commands 2 · failed 0

$ git log --oneline c5b874b5bd..6da3fd4e0
6da3fd4e0 test(perf): Q03 measured turn latency, UI responsiveness and leak budgets (#112)
90c5619b3 fix(q03): coalesce streaming deltas per animation frame (measured 69ms stall -> 0 long tasks)
7c7fa59a6 test(q03): measurement harnesses for turn latency, UI responsiveness and memory
849e9912e docs(q03): performance budget spec with provenance and measurement method

$ git diff --stat c5b874b5bd...6da3fd4e0
docs/codemap/01-overview.md           |   4 +-
 docs/codemap/03-modules/README.md     |   2 +-
 docs/codemap/03-modules/assets.md     | 242 ++++++++---------
 docs/codemap/04-capabilities.md       |  40 +--
 docs/codemap/06-pitfalls.md           |  28 ++
 docs/design/issues/Q03-performance.md | 285 ++++++++++++++++++++
 scripts/evidence/q03.toml             |  15 ++
 src/postel_studio/web/assets.py       |  75 +++++-
 tests/test_perf_budgets.py            | 209 +++++++++++++++
 tests/test_u02_chat.py                |  13 +-
 tools/acceptance/q03_budgets.json     | 101 +++++++
 tools/acceptance/q03_perf.py          | 570 +++++++++++++++++++++++++++++++++++++++
 tools/acceptance/q03_provider_stub.py | 211 +++++++++++++++
 tools/acceptance/q03_seed.py          | 293 ++++++++++++++++++++
 tools/acceptance/q03_ui.mjs           | 789 ++++++++++++++++++++++++++++++++++++++++++++++++++++++
 15 files changed, 2722 insertions(+), 155 deletions(-)
checklist: 8/8 ✓ from tools/acceptance/u00_coverage.mjs（exit 0）
reverse-injection: 186 entries in tests/test_reverse_checks.py
```
<!-- evidence:end -->

Backend rows (`q03_perf.py`, 20 turns / 10–20 reads each, first sample per distribution discarded):

| # | Budget | p50 | p95 | Verdict |
|---|---|---|---|---|
| T1 | TTFT p95 ≤ 500 ms | 41.0 ms | **42.0 ms** | met (≈ 8 % of budget) |
| T2 | full turn p95 ≤ 2000 ms | 41.0 ms | **42.0 ms** | met |
| T3 | tool round-trip p95 ≤ 3000 ms | 41.0 ms | **42.9 ms** | met |
| T4 | 200-event replay p95 ≤ 150 ms | 2.6 ms | **3.0 ms** | met |
| B1 | `repo.stats` p95 ≤ 500 ms | 23.3 ms | **25.3 ms** | met |
| B2 | `repo.file` p95 ≤ 150 ms | 12.1 ms | **12.8 ms** | met |
| B3 | `audit.list` p95 ≤ 250 ms | 0.5 ms | **0.7 ms** | met (**fixed by C11**, §4.2) |

UI rows (`q03_ui.mjs`, real Chrome 157, one streaming turn of 3 000 deltas / 60 018 chars):

| # | Budget | Before the fix (§4.1) | After | Verdict |
|---|---|---|---|---|
| U1 | longest task ≤ 50 ms | **69 ms** (8 tasks, 62–69 ms) | **0 ms** (no long task at all) | met |
| U2 | input p95 ≤ 100 ms | **144 ms** | **32 ms** | met |
| U3 | input p95 ≤ 100 ms (2 000 messages) | — | 0 reported events ≥ 16 ms | met |
| U4 | longest task ≤ 200 ms (3 000-line diff) | — | 0 long tasks, 401 lines rendered | met |
| U5 | longest task ≤ 200 ms (100-message page) | — | 0 long tasks, 19 pages → 2 000 messages | met |
| M1 | post-GC heap ≤ 200 MB | — | **1.9 MB** heap with the 2 000-message thread + 401 diff lines + repo view held in one document | met |
| M2 | leak ≤ 20 MB / 10 cycles | — | **+0.2 MB** total, 0.02 MB/cycle mean slope | met |

## 4. What the measurement found, and what was done about it

### 4.1 U1/U2: a real main-thread stall in the streaming path — fixed

The first run of `q03_ui.mjs` failed both streaming rows: the 60 KB stream produced **eight**
main-thread tasks of 62–69 ms, and p95 input delay was **144 ms** — typing during a stream visibly
waited. Every cost was per *delta*:

1. `onAssistantDelta` re-ran the marker guard over the **whole accumulated buffer** each delta
   (`streamSurfaceText(buffer)`), so the work grew quadratically (3 000 deltas × up to 60 KB);
2. it wrote `Text.data` each delta, then read `thread.scrollHeight` to pin the bottom — a forced
   layout of the growing thread, per delta;
3. `onChatEvent` refreshed `surface.pinned` with another `scrollHeight` read **per delta**, before
   any handler ran.

Fix (in `src/postel_studio/web/assets.py`, the delta append path only — three small edits, no
behaviour change):

* deltas are **queued** per message (`__u08Chunks`) instead of `buffer + delta` per event — the
  concatenation was O(received text), i.e. a quadratic copy per turn;
* the queue is drained into the text node **once per `requestAnimationFrame`** per surface, together
  with **one** scroll pin (`onAssistantDelta` + new `flushStreamDeltas` / `requestFrame` /
  `cancelFrame`), instead of a text write and a `scrollHeight` read on every delta;
* `streamSurfaceText` returns its input unchanged when the text contains no `<` (every alternative
  of the marker regex starts with `<`), so a frame with no marker candidate skips the regex entirely;
* the new streaming bubble pins the view **when it is created** (the text lands a frame later, so the
  bubble's own height must not be mistaken for the user having scrolled up);
* `clearThread` cancels a pending frame so it cannot paint into removed nodes, and
  `finishAssistant` retires both the buffer and the queue.

`finishAssistant` is untouched: it still replaces the streaming text with the server's render model.
The same 3 000-delta stream afterwards produces **zero** long tasks (U1) and p95 input delay
**32 ms** (U2). The `codemap` records the new symbols and the pitfall (06 T108).

**This is the one place Q03 touched a file U10 owns in this wave**; it is confined to the four
functions above and no other surface, DOM id, class or string changed.

### 4.2 B3: `audit.list` on a 100 000-line log — missed here, **fixed by C11**

Measured **392 ms p50 / 442 ms p95** against a 250 ms budget when this slice shipped. The cause was
structural, not incidental: `AuditService.list` read the **whole** `audit.jsonl` and `json.loads`
every line before filtering and stopping at `limit` (`_numbered_rows`). The design's `seq` is a
1-based line ordinal (D07 D5), so a paged read only needs a forward line scan that stops after
`limit` matching rows — the same frame contract, a fraction of the work.

It was **not fixed in Q03** because `src/postel_studio/api/audit_rpc.py` is outside that slice's
write scope; the row carried `accepted_miss: true` + its plan in
`tools/acceptance/q03_budgets.json`, the harness printed `CHECK − … recorded miss`, and
`tests/test_perf_budgets.py` compared the read against the full-file scan it performed.

**C11 (the follow-up owner) fixed it:** the handler now opens the file, numbers the lines and stops
as soon as `limit` rows matched (still a lazy scan, so a page deep in the file reads only up to its
offset — that is what a line-ordinal cursor means). Measured on this machine with the same harness
and fixture: **0.5 ms p50 / 0.7 ms p95** (20 reads), so the row is `CHECK ✓` and the
`accepted_miss`/`plan` pair is gone. The unit guard is
`tests/test_perf_budgets.py::test_audit_list_on_a_large_log_does_not_regress`: it still compares
against the same-test full-file baseline (no wall-clock ceiling, §5) and fails if the reader goes
back to reading the file.

### 4.3 Diagnostics that are not budgets

* **A turn's milliseconds are dominated by run bootstrap, not by the stream.** On this fixture the
  persisted user message lands in **0.6 ms**, the runtime's first event at **≈ 41 ms**, the first
  delta at **≈ 41 ms** and the terminal event ~1 ms later: the streamed body is essentially free and
  the 40 ms is the per-run hand-off (`execute` → `_spec_for` → provider build → `asyncio.run`).
  Within budget, un-investigated here, and recorded so nobody reads "41 ms" as SSE cost.
* **The JS heap is the wrong instrument for DOM memory.** M1's 1.9 MB post-GC heap holds a
  2 000-message thread *and* a 401-line diff because DOM nodes live in Blink's C++ heap, not in the
  JS heap — the renderer's RSS for the same document is ~386 MB. A DOM-memory budget would have to
  be an RSS budget with a Chrome-version-specific ceiling; that is proposed as a follow-up (U item
  in §9) rather than retro-fitted onto a number that was published before the measurement.
* The rail briefly renders empty while a `bot.list` refresh is in flight after a long stream (state
  "正在读取 Bot…"); the harness waits for the row instead of failing. Recorded as an observation,
  not a verdict — nothing in §1 covers it.

## 5. Regression guard

The re-runnable verdict is the evidence digest in §3 (rendered, not pasted).

- **Backend**: `tools/acceptance/q03_perf.py` exits non-zero when any §1 row is missed, and
  `scripts/evidence/q03.toml` registers it as the `backend-latency` command. Every row prints one
  `CHECK` line naming **the budget, never the measured value** — so the digest moves when a verdict
  moves, not when the machine is 3 ms slower; the timings are printed in the table above the
  verdicts and never enter the digest (C07).
- **Recorded miss**: a row with `accepted_miss: true` prints `CHECK − … recorded miss` instead of
  failing, and its `plan` lives in the same JSON. The line is kept by the digest, so the miss cannot
  quietly disappear; the moment the read is fixed the line becomes `CHECK ✓`. **No row carries it
  today** — B3 was the only one and C11 fixed it (§4.2); the mechanism stays for the next honest
  miss.
- **Unit-level guard**: `tests/test_perf_budgets.py` runs the cheap rows in-process (no subprocess,
  no browser) with the **same** budget constants read from `tools/acceptance/q03_budgets.json`, and
  fails when a budget is exceeded. It also asserts the spec's table (§1) and the JSON agree — a
  budget cannot be silently changed in code without changing the document that justifies it.
- **UI**: `tools/acceptance/q03_ui.mjs` follows the repo's acceptance convention: it `SKIP`s (exit
  0) when Chrome/puppeteer-core is absent. Since U09b it **is** wired into the D29 sweep
  (`check.sh parity` / `parity-assert`) with `--no-budgets`: the sweep is a correctness gate, so a
  wall-clock miss prints `CHECK ⚠` and does not fail it, while a standalone run still exits 1 on a
  miss and this slice's `tests/test_perf_budgets.py` remains the authoritative guard
  ([U09b-gate-reliability.md](U09b-gate-reliability.md) §2). A skipped run is printed as skipped,
  never as passed (09 §3.2).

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

Found and fixed — §4.1. Summary: **one file**, `src/postel_studio/web/assets.py`, four functions in
the chat delta path (`onAssistantDelta`, new `flushStreamDeltas` + `requestFrame`/`cancelFrame`,
`streamSurfaceText`, `onChatEvent`'s pinned refresh, and `clearThread`'s pending-frame cancel).
Nothing else in that file changed: no DOM id, no class, no user-visible string, no behaviour that
`u02_chat.mjs` / `u03_mentions.mjs` / `u08_markers.mjs` assert. Those three acceptance scripts were
re-run after the change (§9).

## 8. What is machine-dependent (do not read as a universal promise)

- **All timings.** This machine: 12 logical cores, warm page cache, local `tmpfs` state root, no
  container CPU quota. A 2-core CI runner or a cold cache can be 3–10× slower on B1/B3.
- **The backend rows are the same order on any machine** (they are dominated by git/HTTP/JSON, not
  by CPU count), but the absolute values are not portable; the budgets are calibrated to be met
  with margin on this machine and the margins are printed by the harness.
- **M1/M2** depend on the Chrome build, its allocator, and when it chooses to GC. The harness forces
  `gc()` (twice) before each read; there is no averaging, so a single unlucky GC timing can move a
  cycle by a few hundred KB. M1's **JS heap** number says nothing about DOM memory (§4.3): the same
  document's renderer RSS was ~386 MB on this machine, and RSS is what a DOM budget would have to
  measure.
- **U1–U5** depend on Chrome's task scheduling and on the machine's single-core speed. They are
  measured on the same machine as the backend rows, in a headful-less Chrome with the default
  renderer flags plus `--js-flags=--expose-gc`.
- **The browser rows require Chrome + puppeteer-core** on the measuring machine; without them the
  harness skips (and says so) rather than passing.

## 9. Open items recorded, not fixed

| # | Item | Owner | Why it is not in Q03 |
|---|---|---|---|
| ~~Q03-U1~~ | ~~`audit.list` should scan the append-only file forward and stop after `limit` rows~~ — **closed by C11** (`feat/c11-debt-sweep`): the read streams and stops, 392 ms p50 → **0.5 ms p50**, `accepted_miss` removed (§4.2) | C11 (was: next slice owning `src/postel_studio/api/audit_rpc.py`) | fixed, not re-scoped |
| Q03-U2 | A **DOM memory** budget (renderer RSS, not JS heap) for a 2 000-message thread + a large diff | next UI/perf slice | the instrument G1/M1 chose (JS heap) turned out not to measure DOM memory; a published budget is not retro-fitted onto another instrument (§4.3) |
| Q03-U3 | Attribute the ≈ 41 ms per-run bootstrap (§4.3): it is 97 % of TTFT on this fixture and independent of the stream | runtime slice | within budget; chasing it is a runtime change, not a measurement |
| Q03-U4 | The rail renders empty while a `bot.list` refresh is in flight after a long stream ("正在读取 Bot…") | UI slice (U01c/U10) | observed, not measured against any §1 row — reported rather than asserted |

**Acceptance scripts re-run after the front-end change** (09 §3.2's rule: a front-end change re-runs
the acceptance scripts that touch it):

```text
node tools/acceptance/u02_chat.mjs      # streaming / tool cards / approvals / stop / history
node tools/acceptance/u08_markers.mjs   # 18 CHECK, 0 failed — the stream guard path
node tools/acceptance/q03_ui.mjs        # this slice's own rows
```
