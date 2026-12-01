# U09 · The D29 parity gate — one command that proves all 260 rows

- **Milestone** M4 · **Slice** U09 (the exit gate; not a feature) · **Depends on**
  U00b (checklist + coverage gate), U01a/U01b/U01c, U02–U08, U10 — all merged on `main` at
  `c5b874b5b`.
- **Timeline**: tree `tree-92eb356242ea5b26`, task `task-61`
- **Baseline**: the frozen prototype (`docs/design/prototype/postel-studio-proto-v3.html`, 2813
  lines) and [`22-ui-parity-checklist.md`](../22-ui-parity-checklist.md) §0.1, §1, §14, §17.
- **Acceptance standard** (user, verbatim): **"这次全做完，我们的前端要100%像我们的设计原型，功能齐全，这是验收标准"**.
  D29 ([`20-design-freeze.md`](../20-design-freeze.md) Amendment A1) turns that sentence into a hard
  gate: the prototype is the acceptance baseline, and "fully functional" means no placeholder pages
  and no "coming soon".
- **Deliverable**: `bash scripts/check.sh parity` — an **opt-in** (Chrome-dependent) target that
  runs every slice's acceptance script, re-derives every checklist status from its artefact,
  re-runs the screenshot parity across the shot rows, exercises reduced motion and a keyboard-only
  path, scans for placeholder language and prototype mock strings, and re-audits the checklist.

## 0. Why this slice exists

At `c5b874b5b` the checklist reads **244 done / 14 todo / 2 n/a**, and every proof cell names an
artefact — but nothing **runs** them as one gate. A row can be flipped to `done` by editing a
Markdown cell, a screenshot can be deleted, and a mock string can be pasted into the served page
without a single command going red. That is not a gate; it is a document.

U09 is the consumer of the checklist. It owns no fidelity rows. It owns the **harness** and the
**mechanics** that make a fake `done` fail.

## 1. Scope

In scope:

1. `tools/acceptance/u09_gate.mjs` — the orchestrator and the static checks
   (`no-todo`, `artefact-proof`, `no-placeholders`, `no-mock-leak`, `reaudit`) plus `--selftest`.
2. `tools/acceptance/u09_all.mjs` — runs one acceptance script per slice, keeps going after a red
   row so one run lists every failure, and emits the run-record the gate re-derives statuses from.
3. `tools/acceptance/u09_shots.mjs` — the shot-row parity matrix (frozen prototype vs the real app,
   same browser/viewport/DPR/fonts) with the 0.5 % threshold and named deviations.
4. `tools/acceptance/u09_motion.mjs` — every animation row **exercised** under
   `prefers-reduced-motion: reduce`.
5. `tools/acceptance/u09_keyboard.mjs` — a keyboard-only run through the rail, the `+` menu, the
   dialogs and every repo tab, recording the focus path.
6. `scripts/check.sh parity` — the opt-in target (not part of `all`), with a graceful SKIP.
7. The checklist re-audit: the 12 `U09-*` rows flipped to `done`, §1 recomputed, and any stale
   proof pointer re-pointed at the artefact that actually asserts the row.
8. `tests/test_u09_parity_gate.py` + a `_U09_INJECTIONS` section — the static gate is green on the
   tree, and three seeded defects each turn a named test red.

Not in scope: fixing product deviations the gate surfaces beyond the acceptance harness (a red
fidelity row is the owning slice's bug, not a licence to widen a threshold), and the two rows the
checklist itself rules as unfinished (`U04-S44`, `U05-S20`).

## 2. The gate's contract

`bash scripts/check.sh parity` prints one `CHECK <id> ✓/✗` line per gate check, prints the summary
line, and exits `0` only when every check is green **or** the environment cannot run the browser
half (then it prints `SKIP` with the reason and exits `0`; skipping is never silent).

| Checklist row | Gate check | What makes it red |
|---|---|---|
| **U09-S01** | `all-scripts` | any **live** acceptance script is missing, exits non-zero, or prints `CHECK ✗` (27 scripts: M1–M3 + Q03 + U00–U10; the four retired ones are not counted) |
| **U09-S02** | `coverage` | `u00_coverage.mjs` exits non-zero (a row/surface/motion/count/id check fails) |
| **U09-S03** | `no-todo` | any row is `todo` other than the two allowed gaps; an `n/a` has no reason |
| **U09-S04** | `artefact-proof` | a `done` row's artefact does not resolve, or an unfinished row's artefact resolves |
| **U09-S05** | `shots` | a `shot:` row has no parity case, an image is missing, or the prototype image was not rendered from the frozen file |
| **U09-S06** | `threshold` | a screenshot's masked pixel diff exceeds 0.5 %, or a text-region diff exists |
| **U09-S07** | `reduced` | an animation row still moves (transition/animation > 0.01 ms) under reduce, or its state does not change |
| **U09-S08** | `keyboard` | a control is unreachable by Tab, a focus ring is missing, focus escapes a modal, or Escape does not close it |
| **U09-S09** | `no-placeholders` | a placeholder-language hit is outside the explicit allowlist |
| **U09-S10** | `no-mock-leak` | a prototype mock string appears in the served `INDEX_HTML` |
| **U09-S11** | `target` | `scripts/check.sh parity` is absent, or listed in `all` (it must stay opt-in) |
| **U09-S12** | `reaudit` | the checklist's §1 counts disagree with the tables, or a `done` row no longer resolves |

### 2.1 What "derived from the artefact" means

The gate never trusts the Status cell. It builds a **run-record** first:

1. every `run:`/`dom:`/`css:` script named by any row is executed (S01); a script is green only if
   its exit code is 0 **and** it printed no `CHECK ✗`;
2. every `shot:` artefact is opened; for parity cases the diff ratio is read from the manifest
   produced by `u09_shots.mjs` in **this** run;
3. every `test:` node is resolved in its pytest file;
4. a `css:` label is resolved against the `u00_coverage`-style computed-style harness that owns it
   (`u_tokens.mjs`, `u_motion.mjs`, or the slice script's own label namespace).

A row is `done` iff **all** of its declared artefacts resolve, plus it is in the accepted set for
its proof kind. A row that declares `dom:x#label` and whose script is green but whose label is not
emitted is unresolved: the **label** is part of the proof, otherwise "run the script" would be the
whole proof and any row could cite any script.

## 3. Thresholds, with provenance

| Threshold | Value | Provenance |
|---|---|---|
| Pixel diff per screenshot | **≤ 0.5 %** of unmasked pixels | U09-S06 (this slice). Measured with the U01c method: per-pixel `|ΔR|+|ΔG|+|ΔB| > 24`, each pixel matched against the other image's 3×3 neighbourhood, per-band vertical search **±2 CSS px** (4 device px) to absorb the prototype's own DOM artifacts. |
| Text regions | **0 %** | U09-S06: text boxes are masked (they carry fixture-vs-real data); the copy is proven by the `dom:`/`test:` rows. The mask is reported per screenshot, so a growing mask is visible. |
| DPR / browser / fonts | 2, same Chrome launch, same font stack | U09-S05: "rendered at the same time as the app image (same browser, same DPR, same font set)". Both images are element/page screenshots taken in the same Chrome process. |
| Reduced motion | `transition-duration`/`animation-duration` ≤ **0.01 ms** | U01a-S31 (`P:1008–1010`), exercised by U09-S07. |
| Parity case coverage | **2 viewports × 2 themes** for every `shot:` row (4 cases/surface) | U09-S05: "both viewports × both themes"; §0.1: `1440×900`/`1280×800`, `dark`/`light`. |

### 3.1 Accepted deviations — named, not thresholded

The gate applies **named masks** (rectangles or bands) and prints each one with its reason and the
checklist citation. A deviation is accepted only for one of these categories:

| # | Category | Why it is not a fidelity bug | Where it is stated |
|---|---|---|---|
| D1 | **Content regions** (text runs, inline icon glyphs, avatars) | the prototype renders fixtures; the product renders real rows. Component geometry and copy are asserted by `dom:`/`test:` rows; masking text is the U01c method (`docs/design/issues/U01c-rail-completeness.md` §4.3). | §0.1 "structural assertions are primary; pixel diff is second" |
| D2 | **Proto DOM artifact**: the empty `#new-folders` gap pushes later rail sections 2 px down | the frozen file's own artifact; ±2 px band alignment absorbs it, and the row still asserts the shipped geometry (`U01a-S12`). | U01c §7.4 (1) |
| D3 | **Dead prototype selector**: `.crepo .grp` matches no markup, so the prototype renders the repo subtitle at 14 px while the product implements the declared 11.5 px | implementing the prototype's broken selector would be a bug; the row's bar is the declared value. | U01c §7.4 (2), §17 Q23 |
| D4 | **Palette by design**: the product keeps the S18 semantic token table; the dark palette differs from the prototype by < 24 per-channel sum, which the pixel comparator already treats as equal | S18 is the single source of colour tokens (U00b ruling); visual parity is measured on layout/spacing/radii, not by copying a palette that was deliberately superseded. | S18 spec, U01c §7.4 (3) |
| D5 | **Spec-derived states**: `disconnected`, `error`, `empty`, `unsupported` have no prototype counterpart (Q1, closed by U10) | the prototype draws no such state; the row is spec-derived. The shot proves the shipped state renders (banner + retained shell); parity runs on the surrounding chrome. | §17 Q1, U10 §2 |
| D6 | **Real data where the row is data-shaped**: the parity screenshot of a list page masks the data rows' interior and compares the chrome/grid/empty-state geometry | identical to D1 but applied at the row level; every masked band names the `dom:` row that asserts the data. | §0.1, U04/U05 rows |

**No numeric threshold is widened.** A screenshot above 0.5 % fails even if it is "close"; the fix
is either a fidelity fix or a new named deviation in this table (which is a spec edit, reviewed).

## 4. Allowed gaps — the only two unfinished rows

The gate prints this list on every run so it cannot grow silently:

```
ALLOWED-GAPS U04-S44 (forks: the frozen RemoteAdapter has no listForks; todo+gap)
ALLOWED-GAPS U05-S20 (chat-side approval.requested producer; todo+gap)
```

Any other `todo` row fails `no-todo`. An `n/a` row must carry a reason in the `Flag` cell, and its
reason is printed too.

## 5. Acceptance → seed mapping (the three reds)

`node tools/acceptance/u09_gate.mjs --selftest` seeds three defects in throw-away copies and
asserts the gate goes red **for that check**:

| # | Seeded defect | Where it is seeded | Expected red |
|---|---|---|---|
| **G1** | a row flipped to `done` without a resolvable artefact | checklist copy: `U05-S20` → `done`, proof left pointing at `run:u05_submission.mjs#from-chat` (no such label) | `CHECK ✗ artefact-proof` |
| **G2** | an artefact file deleted | a copy of the `shot:` manifest / image tree with `u02/01-bot-chat.png` removed | `CHECK ✗ artefact-proof` |
| **G3** | a mock string reintroduced into the served bytes | a copy of `assets.py` with `build · chore(release): 0.1.2` injected into `INDEX_HTML` | `CHECK ✗ no-mock-leak` |

`tests/test_u09_parity_gate.py` performs the same three seeds at pytest level plus a fourth
(`TODO` outside the allowlist), and `tests/test_reverse_checks.py::_U09_INJECTIONS` proves that a
mock string / placeholder injected into a copy of the **real** `src/postel_studio/web/assets.py`
turns the static-gate test red.

## 6. Re-audit (S12)

The re-audit is mechanical, not a reread:

1. Recompute §1 from the §4–§13 tables (`u00_coverage.mjs#counts` already does this).
2. Re-derive each row's status from its artefacts (§2.1). A `done` row whose artefact no longer
   resolves is **demoted to `todo`** and printed; the PR must either fix the pointer (if the
   artefact exists under another name) or leave the row `todo` with the gap named.
3. Re-confirm the two ruled gaps still have no artefact and still carry `gap`.
4. Any prototype surface added after the checklist freeze needs a row **before** the gate can pass
   (`u00_coverage.mjs#surface-coverage` + `motion-coverage`).
5. The gate writes `reaudit.json` (row → status → artefact → verdict) so the next run can diff it.
   Since U09b it writes into a temporary run directory by default; `--evidence` refreshes
   `docs/design/shots/u09/` and prints a `WROTE …` line
   ([U09b-gate-reliability.md](U09b-gate-reliability.md) §3).

## 7. What the gate deliberately does **not** prove

- **Not a product-quality proof.** It proves the listed artefacts resolve and the listed screenshots
  match; it cannot prove the product is *useful*, that a flow is *fast*, or that the copy is *good*.
- **Not a backend proof.** Protocol behaviour is `scripts/accept_m1/2/3.py` and `pytest`; the browser
  gate consumes the served page and real frames but does not re-test git/DB semantics.
- **Not cross-browser.** One Chrome, one DPR, one font set. Safari/Firefox, zoom levels, and
  different font stacks are out of scope (`tools/acceptance/README.md` "它不覆盖什么").
- **Not every pixel of every row.** Only `shot:` rows get pixels; `dom:`/`test:` rows prove
  structure and copy. Text regions are masked by design.
- **Not a performance or accessibility audit.** Focus order and press-scale are covered, but WCAG
  contrast is `u_tokens.mjs`, not this gate.
- **Not a fixer.** It fails; it does not edit the product or the checklist.
- **Not CI-default, but the assertion half is.** `parity` (screenshots) needs Chrome + a stable
  font/DPR and stays opt-in; `parity-assert` (all live scripts + reduced motion + keyboard + static
  gate) runs in CI's `ui-assertions` job with Chrome + puppeteer-core installed. `q03_ui`'s
  performance budgets are a **wall-clock** measurement, so since U09b the sweep invokes it with
  `--no-budgets`: a miss prints `CHECK ⚠` and does not fail the correctness gate, while a standalone
  `node tools/acceptance/q03_ui.mjs` still exits 1 on a miss and `tests/test_perf_budgets.py`
  (a same-test baseline) stays the authoritative guard in `check.sh all`
  ([U09b-gate-reliability.md](U09b-gate-reliability.md) §2). `check.sh all` never calls either.
  A gate run also writes its evidence outside the working tree unless `--evidence` is passed
  (U09b §3), so running it cannot dirty a checkout.

## 8. Results on this tree

`bash scripts/check.sh parity` on the final tree:

| Check | Result |
|---|---|
| `no-todo` | 260 rows: **256 done / 2 todo / 2 n/a**; the two todo are the allowed gaps |
| `artefact-proof` | 256/256 done rows resolve (script + label, test node, or `shot:` file/case) |
| `no-placeholders` | 32 hits, all inside the 4 explicit allowlist rules |
| `no-mock-leak` | 9 mock shapes, 0 hits; 1 explicit allow (`postel-studio/postel-studio`, U07-S14) |
| `reaudit` | §1 counts match the tables; 0 rows demoted; both gaps still `todo` |
| `all-scripts` | **27/27 live browser scripts** green (M1–M3 + Q03 + U00–U10; four superseded scripts are in `retired/`) |
| `shots` | 32 parity cases (8 surfaces × 2 viewports × 2 themes), worst **0.18 %** ≤ 0.5 % |
| `reduced` | 18/18 checks (17 animation rows + the reduce-media probe) |
| `keyboard` | 17/17 checks; focus path recorded in `keyboard.json` |
| `target` | `check.sh parity` + `parity-assert` exist, not in `fast`/`all`, both have SKIP branches; `parity-assert` runs in CI `ui-assertions` |

Screenshot matrix (`docs/design/shots/u09/parity.json`; masked % is named in §3.1, not a threshold):

| surface | viewport(s) | theme(s) | diff | masked |
|---|---|---|---|---|
| rail | 1440x900, 1280x800 | dark, light | 0.156 % / 0.157 % / 0.181 % / 0.182 % | 20.5 % |
| newmenu | both | dark, light | 0.001 % | 27.1 % |
| bot-chat | both | dark, light | 0.002 % / 0.003 % | 76.8 % / 87.0 % |
| repo-bots | both | dark, light | 0.001 % | 45.3 % / 51.6 % |
| code | both | dark, light | 0.003 % | 87.5 % / 86.8 % |
| projects | both | dark, light | 0.160 % / 0.192 % | 43.8 % / 49.0 % |
| disconnected | both | dark, light | 0.003 % / 0.004 % | 90.2 % / 88.9 % |
| submission | both | dark, light | 0.003 % / 0.004 % | 83.9 % / 83.4 % |

The data-shaped surfaces mask most pixels because the prototype renders fixtures and the product
renders real submissions/messages/trees; their content is proven by the `dom:`/`test:` rows named
in D1/D6. Only the chrome, gutters, column widths, radii and empty-state boxes are compared — and
those are exactly what the U04/U05 shot rows are about.

### 8.1 By-products: product defects the gate surfaced (fixed here, outside the twelve rows)

**These are not part of the twelve U09 rows.** They are by-products of making the gate runnable:
the gate is not allowed to rewrite the product silently, but four defects blocked a green run, so
they are fixed in the same PR and listed in `06-pitfalls` (T111–T116):

1. **U04-S14** — the Bots tab was `display:block`, so `.repo-chat{flex:1}` did nothing and the
   composer floated mid-page; `#pg-bots` is now `display:flex; flex-direction:column; padding:0`.
2. **U01b-S22/Q6** — `openNewBotDialog` wrote `titleNode.textContent = …`, deleting the `.modal-x`
   close button; it now updates the first text node only (T113).
3. **U01b-S23** — closing a dialog opened from the `+` menu restored focus to the hidden menu item;
   it now falls back to `#new-menu` when the invoker is invisible (T114).
4. **Acceptance-script drift** — `u01a_shell.mjs` A13 assumed `prefers-color-scheme` still switches
   the theme (U07 made `localStorage["postel.theme"]` the single door), A7 counted the PR pill in
   the tab label, and `u01b_shell.mjs` S35 still expected the dead rule's `0.12s`; all three now
   assert the shipped semantics.

### 8.2 Script triage: the 11 reds U09 inherited

Q05 ran all 32 browser scripts on main pre-U09: 21 green / 11 red. U09 re-ran them on the rebased
tree and **verified each subject against the live page** (`#id` in `assets.py`, method in
`gateway.py`) instead of trusting the label "drift" or "obsolete":

| Script | Verdict | Evidence / action |
|---|---|---|
| `s3`, `s4`, `s5`, `s8`, `s15`, `s17`, `q03_ui` | green already | keep; `q03_ui` now measures 0 ms (the C11 batching fix landed), so the budget is resolvable |
| `s6_bots` | **live, drift** | D03/D04a made Bot names global; second repo's Bot is `builder-two`; kept strict (repo isolation via `botId`) |
| `s7_worktree` | **live, drift** | branch shape is `bot/<bot>/<ULID>` (V02/D04a); assertion is now a ULID-shaped regex |
| `s9_agent` | **live, drift** | `#agent` is on the page and `agent.*` routes exist; A01 replaced `acp-stdio` with the native runtime → positive expects `native`/`native/1`/`streaming,tools,approvals`, negative is "no provider → `ADAPTER_UNAVAILABLE`" (panel copy corrected, T116) |
| `s18_states` | **live, drift** | U07 made `localStorage["postel.theme"]` the single theme door; light contrast sets it |
| `u01a_shell` | **live, drift** | count pill in the PR tab label; U07 theme door; both re-baselined earlier in this PR |
| `u01b_shell` | **live, bug** | `#newbot-modal .modal-x` was deleted by U10's `titleNode.textContent` (T113); product fixed, script then green |
| `s10_dispatch` | **superseded** | drives the M2 workbench dispatch → `#task done`; after repo selection `#workbench` is `display:none`, and the run needs the ACP agent A01 removed; replacement `u06_dispatch` + `u02_chat` |
| `s11_candidate` | **superseded** | same run dependency; the candidate card is in the hidden workbench; replacement `u05_submission` |
| `s12_inbox` | **superseded** | `#inbox` is candidate-fed and unreachable; the M4 inbox is `#view-inbox` fed by `submission.list`; replacement `u06_inbox` |
| `s13_review` | **superseded** | `#candidate-detail` review flow is unreachable; review/decide moved to the submission page; replacement `u05_submission` |

The four superseded scripts are **moved to `tools/acceptance/retired/`** with a README naming the
replacement and the evidence; they are not skipped. The live ones stay strict. `u09_all.mjs` now runs
all 27 live scripts, so a re-rot fails `S01` the next time anyone runs the gate or CI's UI lane.

## 9. Evidence

- `docs/design/shots/u09/` — the parity matrix (`parity.json`, per-case `prototype/shipped/diff`
  PNGs, a side-by-side contact sheet), motion/keyboard transcripts, and `reaudit.json`
  (refreshed with `bash scripts/check.sh parity --evidence`; a plain run writes them to a temp
  directory, U09b §3).
- `docs/design/shots/parity/<viewport>/<theme>/<surface>.png` — the canonical side-by-side tree the
  checklist's `shot:` vocabulary points at.
- `tools/acceptance/README.md` §U09 — how to run it, what each mode does, the SKIP contract.
- `tests/test_u09_parity_gate.py` (6 tests) + `tests/test_reverse_checks.py` `_U09_INJECTIONS`
  (2 injections) — the three seeded reds at pytest level and on the real `assets.py` copy.