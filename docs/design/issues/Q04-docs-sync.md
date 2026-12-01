# Q04 · Docs ↔ the artefact: DoD, codemap front door, plan accounting and an executable upgrade guide

- **Type** docs + one execution test · **Size** M · **Branch** `feat/q04-docs-sync` · **Depends on**
  Q05 (merged: `0.3.0`, the half-written guide, `scripts/accept_q05.py`), U09 (merged: the D29 gate,
  checklist final at 256 done / 2 todo / 2 n/a), D01/D02/D03 (schema v7 → v10).
- **Timeline**: tree `tree-92eb356242ea5b26`, task `task-65`, base `d0a5d8981`.
- **Write scope**: `docs/` (design, codemap, user guide), `tests/test_upgrade_guide.py`,
  `scripts/evidence/q04.toml`, `docs/design/issues/Q04-*`. **No** `src/`, no schema, no protocol, no
  new dependency, no `tools/acceptance/` (U09's harness), no `src/postel_studio/web/`.
- **User path**: a reader who has never seen this repository opens `docs/codemap/README.md`, learns
  in one screen what M4/`0.3.0` is and where the request path starts (in ≤3 hops); a user on
  `0.2.0` follows `docs/upgrade-guide.md` and every command in it has been executed on this tree;
  a reviewer opens `15-build-plan-70.md` and can account for every slice — shipped, absorbed,
  added mid-flight, deferred to M5, or **not done** — and opens `09-slice-dod.md` to find the
  process that actually produced this tree, not the one that was planned on 2026-11-27.

## 0. Why this slice exists (measured, not asserted)

The codebase doubled during M4: `find src/postel_studio -name '*.py' | wc -l` **121** on the base.
The documents that are supposed to route a reader through it did not:

- `docs/codemap/README.md` "当前覆盖范围" is an M2-era list: it still says settings tables do not
  exist, that the task scheduler is "not yet", and its reading tree omits **10** of the 43 module
  pages (`agents`, `bots`, `candidates`, `diagnostics`, `errors`, `logging`, `native-runs`,
  `orchestrator`, `state`, `worktrees`).
- `docs/codemap/01-overview.md` opens "截至 S20（`v0.2.0`）" and its §5 "现在还没有的东西" lists
  D04b, the provider `RunFactory`, real `run.approve`, topics and the scheduler — all shipped
  during M4. Its §3 constant table and §6 reading list carry line numbers from the M2 tree
  (`assets.py` is quoted at 6677 lines; the file is larger now).
- `docs/design/09-slice-dod.md` is the standard every slice was held to, and it was last
  calibrated before C07 (evidence digests), C12 (generated docs), D29 (100% UI parity) and U09 (the
  parity gate). Its §3.4 was amended twice; its §3.1, §3.2 and §4 were not, so §4 still asks a PR
  body to paste the gate tail, coverage and acceptance counts — the exact thing §3.4 forbids.
- `docs/design/15-build-plan-70.md` froze 70 slices on 2026-11-30. M4 added D07, V07, V08, U00b,
  U01c, U10 and C01–C12; it absorbed G03 into G02 and split D04 twice. R09 never got a spec and
  C06 was approved, queued and never started. None of that is in the plan as an accounting.
- `docs/upgrade-guide.md` (Q05) states the version pair but not **what migrates at each step**,
  and not **what cannot be undone** (no down-migration; the vault key is machine-bound). Its
  commands are executed by `scripts/accept_q05.py`; nothing tied the prose to that harness, so the
  guide could cite a `CHECK` id that no longer exists.

A DoD nobody re-reads is a museum piece. The audit in §1 is the diff between the process the
documents describe and the process that produced 670 commits (113 of them merges).

## 1. Audit: claim → reality → change

Measured on `d0a5d8981` unless stated. "Change" is the edit this slice makes; nothing is recorded
as a deviation without the command that shows it.

| # | Document claim | Reality on this tree | Change |
|---|---|---|---|
| 1 | 09 §1.1: the spec is the branch's **first commit** and contains the executable evidence | Holds for the first half: all **61** M4+ specs (`docs/design/issues/{R,A,D,G,V,U,Q,C}*`) were added by a `docs(<id>):` commit (`git log --diff-filter=A`). It fails for the second: **60 of 61** specs are amended after implementation (evidence block, and sometimes acceptance text — U10/U04/U07). | DoD: the first commit is the **contract** (decisions, acceptance→test map, boundaries); the evidence block is appended last and **rendered** (C07/C12), never part of the "spec first" claim. |
| 2 | 09 §1.2: acceptance→test mapping is written **before** code, test-first | The mapping is in the spec before code; the tests themselves usually land with or after the implementation. U10: spec `40606fe8d`, `feat(api)` `e92f2f493`, `feat(web)` `1184b58f9`, tests `c19ae7c93`. The red proof is a **reverse injection**, not an initially-red suite. | DoD: name the actual rule — mapping first, tests may land with the implementation, and a hard constraint needs an injection that makes a named test red (09 §2.1), not a claim of test-first. |
| 3 | 09 §2.1: a new hard constraint gets a line in **`INJECTIONS`**, one tuple | The main tuple holds **189** entries; seven later slices appended a section at EOF instead of merging (`_U05`, `U06`, `_U08`, `_Q02`, `_V08`, `_U10`, `_U09` — 21 more entries; plus 9 composite = **219** total). Each section has its own test function. | DoD: record the append-only section convention (and that it is the *reason* C06 exists); point at C06 as the unshipped fix. |
| 4 | 09 §3.4: paste the original tail of the gate / pytest output | C07 replaced counts with `scripts/evidence.py <slice>` + digest; C12 made the block **rendered** (`scripts/spec.py render`). U08 still says "paste the evidence" because it shipped before C07; V08's pasted block was later rendered. | DoD §3.4: paste only **red-before** failures; cite the evidence command and digest; the block is generated. §4's evidence row changes from "paste the tail" to "cite the digest / rendered block". |
| 5 | 09 §3.1: delivery = `bash scripts/check.sh all` green | Still true, but C07 split the gate into `fast` / `test` / `all` (seconds vs minutes), CI runs `fast` + `test` + the wheel build, and U09 added **opt-in** `parity` / `parity-assert` targets that are deliberately **not** in `all` (they need Chrome). | DoD: name the split and which target each claim belongs to; `all` once at the end is unchanged. |
| 6 | 09 §3.2: after a frontend change run **all** `tools/acceptance/*.mjs` by hand; SKIP must be written down | U09 replaced this with `bash scripts/check.sh parity` (27 live scripts, artefact-derived checklist, screenshots) and moved four superseded scripts to `tools/acceptance/retired/`; the assertion half runs in CI as `parity-assert`. | DoD: the command is `check.sh parity` (local) / `parity-assert` (CI); "SKIP is not a pass" stays; add the D29 checklist rule (§3.5). |
| 7 | 09 has no D29 / parity rule | D29 (design freeze A1) makes the prototype a 100% acceptance baseline: `22-ui-parity-checklist.md` has 260 rows; U09's gate derives every status from an artefact, and only `U04-S44` / `U05-S20` may stay `todo+gap`. | DoD §3.5: a UI slice flips its checklist rows with a resolving artefact; `u00_coverage.mjs` green; a gate that cannot fail is not a gate (U09 seeds three reds). |
| 8 | 09 §4: PR body must paste `check.sh` tail, coverage, acceptance counts | Contradicts §3.4 since C07; PR bodies now cite `evidence.py` digests and the rendered spec block. | DoD §4: evidence = command + digest + rendered block; diffstat stays full but is also rendered. |
| 9 | 09 §1.4: every open U item has a "due slice" | Still true for `06-pitfalls` U items, but the two **checklist** gaps (`U04-S44` forks: the frozen adapter has no `listForks`; `U05-S20` chat-side `approval.requested` producer) are not U items — they are allowed `todo+gap` rows the parity gate prints on every run. | DoD: a slice may close with a named gap only if the owning gate lists it; "not done" is written in the plan and the checklist, not hidden. |
| 10 | `codemap/README.md` "当前覆盖范围" + reading tree | M2-era. 10 of 43 module pages are not in the tree; the coverage table calls shipped things "尚未存在"; the module inventory is never stated (121 files). | Rewrite the front door: what M4/`0.3.0` is, the five product lanes, the ≤3-hop route, the current inventory, the full page index; keep the maintenance rules and add the `docfix` rule. |
| 11 | `01-overview.md` "截至 S20（`v0.2.0`）…" + §3 constants + §5 "没有的东西" + §6 line counts | The system is `0.3.0` / schema v10: 85 WS methods, 17 topics, 3 HTTP routes, native runtime in-process, worktrees, vault, backup/restore, doctor; D04b's methods, `RunFactory`, `run.approve`, topics and the scheduler all exist. Constant line refs and `assets.py` line counts are M2-era. | Rewrite §1/§2/§3/§4/§5/§6 against the tree; line numbers are symbol-first (`path.py::symbol`) or regenerated by `docfix refs`. |
| 12 | `upgrade-guide.md`: version pair + snapshot table + rollback | Accurate but incomplete: no per-step "what migrates"; no "what is not reversible" (downgrade is refused with `SCHEMA_TOO_NEW`; the vault master key is HKDF-bound to the machine id, so a copied vault fails closed on another host); the prose is not tied to the harness it cites. | Finish the guide with §2.1 (what each step adds), §4.1 (irreversible list), and a checked list of the `CHECK` ids it cites; execute the guide itself in `tests/test_upgrade_guide.py`. |
| 13 | `15-build-plan-70.md` slice list | The 70-slice plan is missing D07, V07, V08, U00b, U01c, U10 and C01–C12; R09 has no spec/artefact; Q01 has no spec (its acceptance is the combined run recorded in U09 §8 + Q05); C06 was approved (wave-a, task-44) and never started. | Add the missing rows, a process-chore table, and an **accounting** section: shipped / absorbed / added / deferred to M5 / not done, with reasons. |
| 14 | `docs/design/README.md`: "当前基线：v2" | The frozen acceptance baseline is `prototype/postel-studio-proto-v3.html` (D29 / U09). | Point the baseline at v3. |
| 15 | `CONTRIBUTING.md` gate table | Current (fast/test/all, docs/layers/codemap/secrets, evidence digest, docfix). | No change; the DoD now links to it instead of restating it. |

## 2. The front door: ≤3 hops from "what is this" to the request path

The route is stated on the front door itself and asserted by the docs gate (relative links and
anchors), so it cannot rot silently:

| Hop | Where | What the reader gets |
|---|---|---|
| 0 | [`codemap/README.md`](../../codemap/README.md) §0 | what M4 / `0.3.0` is, the five product lanes, and the current module inventory |
| 1 | same page, "按目的跳转 → 一个请求怎么走到头" | `01-overview.md` |
| 2 | [`01-overview.md`](../../codemap/01-overview.md) §2.3 | the frame round trip: browser → gateway → dispatch → provider → response (HTTP `GET /` is §2.1, WS handshake §2.2) |

Three hops, no intermediate index. The module page for the protocol (`03-modules/protocol.md`) is a
**fourth** hop for depth, not a required step.

## 3. Plan accounting (the rule this slice establishes)

Every slice that exists must be in one of five buckets, and the plan must say which:

| Bucket | Meaning |
|---|---|
| **shipped** | merged with a spec/artefact and a proof pointer |
| **absorbed** | its acceptance landed inside another slice; the ID stays reserved (G03 → G02) |
| **added mid-flight** | not in the 2026-11-30 plan; recorded with the amendment that added it (D07, V07, V08, U00b, U01c, U10, C01–C12) |
| **deferred to M5** | explicitly not in `0.3.0`, with the reason and the owner (U31, forks, chat approval producer, density/language/timezone, import-bot, E8) |
| **not done** | no artefact and no M5 plan; the reason is written down (C06; R09 as a separate suite) |

The accounting lives in `15-build-plan-70.md` §4 "M4 accounting". C06 gets its own paragraph: it
was approved and queued, it kept colliding with the branches it was meant to de-conflict, and the
contention it targeted is measurable — `git log --oneline --no-merges -- tests/test_reverse_checks.py
| wc -l` = **87**, `… -- docs/codemap/06-pitfalls.md | wc -l` = **98**, `… -- scripts/gate-layers.py
| wc -l` = **40** (the numbers move every wave, which is the point).

## 4. Acceptance → test mapping

| # | Acceptance criterion | Proof |
|---|---|---|
| 1 | The DoD describes the process that produced the tree, with the deviations named and the replacement rules written | `docs/design/09-slice-dod.md`; this spec §1; `bash scripts/check.sh docs` |
| 2 | A new reader reaches the request path in ≤3 hops, and the hops are stated | `docs/codemap/README.md` §0.1 → `01-overview.md` §2.3; link/anchor gate (`scripts/gate-docs.py`) |
| 3 | The front door states the current inventory (121 modules) and indexes every module page | `docs/codemap/README.md` §0.2/§0.3; `find src/postel_studio -name '*.py' \| wc -l`; `ls docs/codemap/03-modules/*.md` |
| 4 | The upgrade guide covers `0.2.0 → 0.3.0`, v7→v10, the `.vN.bak` per step, rollback, and what is not reversible | `docs/upgrade-guide.md` §2.1/§4.1; `tests/test_upgrade_guide.py::test_guide_names_what_migrates_and_what_is_not_reversible` |
| 5 | The guide's commands are **executed**, not just quoted | `tests/test_upgrade_guide.py` (source tree) + `scripts/accept_q05.py --only upgrade-v7 upgrade-v8 upgrade-v9 rollback-v9 backup-restore` (built wheel), registered in `scripts/evidence/q04.toml` |
| 6 | The plan accounts for every slice (shipped / absorbed / added / deferred / not done) and records C06 + the two checklist gaps | `15-build-plan-70.md` §4 "M4 accounting"; `bash scripts/check.sh docs` |
| 7 | Docs gates green; `all` once | `bash scripts/check.sh docs`, `bash scripts/check.sh all` |

## 5. Boundary matrix

| Area | Boundary of this slice |
|---|---|
| `src/` | untouched (the gate `codemap` will see only docs; `test_upgrade_guide.py` is the one `tests/` addition) |
| schema / protocol / errors | untouched; the guide documents v10, it does not change it |
| dependencies | none added; the test uses stdlib + the existing CLI |
| published artefact | not proven here: PyPI `0.3.0`, `uvx --from postel-studio`, Windows/macOS, cross-machine vault. Q05 proves the built wheel; the guide says the vault is machine-bound rather than claiming a portable restore |
| `tools/acceptance/` | read-only (U09 owns it) |
| old wheel | the v7 root is built with the **shipped migration chain** (`db._MIGRATIONS`), not by installing `0.2.0` (Q05 D5, offline) — what that cannot catch is a 0.2.0 packaging bug, stated in Q05 §9 |
| numbers in docs | module counts are dated measurements with their command; line numbers are generated by `docfix`, never hand-edited (CONTRIBUTING) |

## 6. Red-before

The execution test is written **before** the guide sections it asserts exist; on the Q05 guide it
fails for the missing migrations/irreversibility contract (captured on the base, before the edit):

```text
$ uv run pytest tests/test_upgrade_guide.py -q --no-cov -k names_what_migrates
FAILED tests/test_upgrade_guide.py::test_guide_names_what_migrates_and_what_is_not_reversible
>       assert "what migrates" in lowered, "the guide must have a 'what migrates' section"
E       AssertionError: the guide must have a 'what migrates' section
E       assert 'what migrates' in '# backup, upgrade, restore and rollback\n…'
1 failed
```

The rest of the test (boot → `.v7.bak`/`.v8.bak`/`.v9.bak` → doctor → backup → restore --check →
rollback) passes on the same tree: Q05's guide was executable, it just did not describe the
contract it executes.

## 7. Evidence

<!-- evidence:begin -->
<!-- 由 `python scripts/spec.py render Q04 --base d0a5d8981 --head HEAD` 生成；不要手改（09 §3.4）。 -->
```text
$ uv run python scripts/evidence.py q04
[1/3] docs-gates — PASS
      ✅ 文档门禁通过
      ✅ docs
      质量门禁全部通过
[2/3] guide-execution — PASS
      6 passed in <t>
[3/3] upgrade-matrix — PASS
      CHECK ✓ build
      CHECK ✓ install
      CHECK ✓ manifest
      CHECK ✓ upgrade-v7
      CHECK ✓ upgrade-v8
      CHECK ✓ upgrade-v9
      CHECK ✓ rollback-v9
      CHECK ✓ backup-restore
digest sha256:9f9419b8c57601bb · commands 3 · failed 0

$ git log --oneline d0a5d8981..HEAD
80db2b291 test(q04): execute the upgrade guide on a v7 root and cite the wheel-level matrix
74f87b10e docs(q04): make the DoD, the plan and the codemap describe the 0.3.0 tree
e6ec70651 docs(q04): audit the DoD, the front door, the plan and the upgrade guide against the 0.3.0 tree

$ git diff --stat d0a5d8981...HEAD
docs/codemap/.refs.json             |  16 +--
 docs/codemap/01-overview.md         | 352 +++++++++++++++++++++++++++++-----------------------
 docs/codemap/03-modules/README.md   |   1 +
 docs/codemap/03-modules/domain.md   |  19 ++-
 docs/codemap/README.md              | 220 ++++++++++++++++++++-------------
 docs/design/09-slice-dod.md         | 149 ++++++++++++++++------
 docs/design/15-build-plan-70.md     |  85 ++++++++++++-
 docs/design/README.md               |   9 +-
 docs/design/issues/Q04-docs-sync.md | 159 ++++++++++++++++++++++++
 docs/design/prototype/README.md     |  13 +-
 docs/upgrade-guide.md               |  53 +++++++-
 scripts/evidence/q04.toml           |  24 ++++
 tests/test_upgrade_guide.py         | 375 ++++++++++++++++++++++++++++++++++++++++++++++++++++++++
 13 files changed, 1179 insertions(+), 296 deletions(-)
checklist: 8/8 ✓ from tools/acceptance/u00_coverage.mjs（exit 0）
reverse-injection: 189 entries in tests/test_reverse_checks.py
```
<!-- evidence:end -->

## 8. Not done / open questions

- **C06 (append-only split) is still not done.** This slice records it in the plan; it does not do
  it (tests/ + scripts/ + codemap are exactly the files C06 must restructure, and the record is
  worth more than a last-minute refactor). Owner: first M5 chore.
- **R09** never got a spec. Its acceptance (fake-provider suite incl. interrupt/approval/compaction)
  exists across `tests/test_runtime_*.py`, but there is no single runtime conformance runner like
  D06's. Recorded as "not done as a slice; acceptance distributed".
- **`U04-S44` / `U05-S20`** stay `todo+gap`; the plan and the parity gate both name them; neither is
  fixed here.
- The "121 modules" figure in the front door is a measurement, not a gate: it is written with the
  command that produces it and should be re-measured, not trusted, after the next module lands.
- The upgrade-guide test executes the **source tree**; the wheel-level proof stays Q05's. Duplicating
  the wheel build in every pytest run would buy nothing (same migration code) and cost ~20 s.
