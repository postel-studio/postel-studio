# U09b · Gate reliability: diagnosable, load-insensitive, non-mutating

- **Type** test-infrastructure fix (no product change) · **Size** S · **Branch**
  `feat/u09b-gate-reliability` · **Depends on** U09 (the D29 gate, merged as `d0a5d898`) and Q03
  (`tests/test_perf_budgets.py`, the authoritative perf guard) — both on `main`.
- **Timeline**: tree `tree-92eb356242ea5b26`, task `task-92` (this slice).
- **Write scope**: `tools/acceptance/`, `scripts/check.sh`, `tests/test_u09_parity_gate.py`,
  `docs/design/issues/U09b-*`, `docs/codemap/06-pitfalls.md`. No product code, no RPC, no schema.
- **Why this exists** (user, verbatim): a gate that flakes gets ignored, and a gate whose failure
  does not say *what* failed costs an hour of guesswork.

This slice does **not** add a check. It makes the existing gate's verdicts trustworthy: one
undiagnosable failure mode, one load-sensitive budget inside a correctness sweep, and one silent
rewrite of the committed tree.

## 0. Four measured defects

### D1 — the failure did not say what failed

On `main` (`d0a5d898`), one full `check.sh parity` run in six failed with only this line:

```text
CHECK ✗ artefact-proof  256 个 done 行的 artefact 全部可解析（3 行有未解析项）
  - U09-S01 是 done，但 artefact 解析不了：run:u09_all.mjs → u09_all.mjs 这次是红的（exit 1）
CHECK ✗ reaudit          - U09-S01：artefact 不再解析 → 应降为 todo
```

`u09_all.mjs` had already printed `SCRIPT ✗ <name> …` and the inner `CHECK ✗ …` line, but neither
reached the gate. Two independent causes:

1. `resolveRef` only had `${ref.script} 这次是红的（exit ${run.exitCode}）` — the run-record was
   available, `failedLines` were in it, and they were not printed.
2. **`q03_ui.mjs`'s `CHECK` lines were invisible to the parser.** Its format is
   `CHECK ✓ Q03 U1 <label> …` (the mark comes *first*); the slice parser accepted
   `CHECK ✓ <n> <label>` and the u00/`u09_*` parser accepted `CHECK <name> ✓ …`. So a red
   `q03_ui` was recorded as `checks=0 failed=0 exit=1`: the record itself denied that anything
   had failed. That is why the lead's failure could only say "exit 1".

### D2 — a wall-clock budget gated a correctness sweep

Same run, same machine: `q03_ui.mjs` measured **U1 = 51.0 ms** against its **50 ms** long-task
budget (`q03_budgets.json`) and exited 1. Reproduced on purpose under CPU load:

```text
CHECK ✗ Q03 U1 longest main-thread task while deltas stream (one turn) (budget 50ms) MISSED  {"measuredMs":75,"longTaskCount":1,"longest":[75],"typedDuringLongTasks":1,"streamedChars":60018}
```

Standalone on an idle machine the same row measures 0–2 ms; under load it measured 75 ms and
135 ms in two runs. The number is dominated by the machine, which is exactly why Q03 built
`tests/test_perf_budgets.py` to compare against a **same-test baseline** instead of a wall clock
(`docs/design/issues/Q03-performance.md` §2/§9). A family of load-shaped **sampler races** in the
same sweep is fixed too — `u01b_shell.mjs` S22, and `s18`/`s6`/`s7`/`s8`/`u07` sampling a state
before it settles — see §2.3/§2.4. On `main` (`a79cbda9b`) two of them were red in CI's
`ui-assertions` job, so this part is also a CI fix.

### D3 — running the gate rewrote the committed tree

One `node tools/acceptance/u09_all.mjs` on a clean checkout left **98 modified files**, all
`docs/design/shots/**`: 12 slice scripts archive screenshots in place, and `u09_shots` /
`u09_gate` rewrote `u09/{parity,motion,keyboard,gate-report,reaudit}.json` plus every parity PNG.
Two full `parity` runs → 143 changed files (the lead's measurement). Consequences: the next person
commits 100+ binaries by accident, and a diff after a gate run means nothing.

### D4 — the flake the gate could not explain was **disk exhaustion**, not timing

The 1-in-6 failure that started this slice, and the runs that produced
`SCRIPT ✗ x.mjs exit=1 checks=0 failed=0 (0.1s)`, were not a race: `/tmp` is a **16 GB tmpfs**, it
was at 80 % with **1677 leftover `/tmp/postel-*` state roots** (every acceptance script creates one
and most never removed it; each parity case also writes three 2× PNGs), and at that point the kernel
refuses to create a state root:

```text
CHECK ✗ 1 正例跑到 ready  "Error: Unknown system error -122: Unknown system error -122, write"
CHECK ✗ 1 场景执行中断  {"error":"内核启动失败：STATE_ROOT_UNAVAILABLE: 状态根不可用（/tmp/postel-s15-…）：Disk quota exceeded"}
```

`-122` is `EDQUOT`. A script that dies this way exits in ~0.1 s with **no `CHECK` line at all**, which
is exactly the `checks=0 failed=0 exit=1` shape D1 could not describe — so the first fix (D1) is what
makes this class legible at all. The second half is §4: **prove the disk before running, clean up
after running**.

The load-shaped races in §2.3/§2.4 are **real latent bugs** found while chasing this (each was
reproduced with the DOM values it asserts, not with an error string), and they are fixed. They are
**not** the explanation for the observed flake, and this document does not claim they were.


## 1. What changed for diagnosability (D1)

- `u09_all.mjs` writes a machine-readable summary (`--summary`, default a temp path; the gate passes
  `<run-dir>/all-scripts.json`) with per-script
  `{script, slice, exit, checks, failed, seconds, skipped, firstFailLine}` plus `loadAverage`, and
  the **third `CHECK` format** (`CHECK ✓ Q03 U1 …`) is now parsed, so a red q03 contributes its
  real `CHECK ✗` lines to the record instead of `checks=0 failed=0`.
- `u09_gate.mjs`'s `artefact-proof` failure now cites, from the run-record up to **8** failing
  inner lines (`<script> → <first fail line>` / `SCRIPT ✗ …` / `CHECK ✗ …`), or the stderr/tail
  when the script died without printing a `CHECK ✗`. A run that fails now reads:

  ```text
  - U09-S01 是 done，但 artefact 解析不了：run:u09_all.mjs → u09_all.mjs 这次是红的（exit 1，2 条 CHECK ✗，17.4s）：q03_ui.mjs → CHECK ✗ Q03 U1 … MISSED {…}；u01b_shell.mjs → CHECK ✗ 57 S22 … {"closing":false}
  ```

  (The exact seeded-failure text is quoted in §5.)
- `reaudit` no longer prints the hard-coded `0 行需要降级`; it prints the real count and the
  artefact + reason for each demoted row.

## 2. What changed for load sensitivity (D2)

### 2.1 Ruling

**Perf budgets must not gate the correctness sweep.** `q03_ui.mjs` stays in the sweep for its
functional path, but when `u09_all.mjs` invokes it, it is invoked with `--no-budgets`:

- a missed budget prints `CHECK ⚠ Q03 <row> … MISSED` and is counted as `budgetMisses`, not
  `failures`; the script still exits 1 on a crash, a timeout, or a page that will not boot;
- `node tools/acceptance/q03_ui.mjs` (standalone, no flag) keeps **exit 1** on a miss — the
  measurement is still available and still red when you ask for it;
- the authoritative, machine-independent perf guard stays `tests/test_perf_budgets.py` in
  `check.sh all` (T4/B3 compare against a same-test baseline, not a wall clock).

No threshold is raised, no timeout is raised, and nothing is retried: with `--no-budgets` a miss
is *visible* as `CHECK ⚠` plus a `BUDGETS ⚠ n 项超预算` line, so the number is still in the log.

### 2.2 Why not retry

A retry would hide all three defects: the flake, the invisible `CHECK` format, and the tree
mutation. A budget that misses because the box is loaded must not turn a *correctness* verdict red;
a functional failure must stay red on the first try. Retrying would also double a 12-minute run.

### 2.3 The second, rarer race in the same sweep

`u01b_shell.mjs` (S22) probed the 140 ms `popOut` exit animation like this:

```js
const exitProbe = page.evaluate(() => new Promise(…));   // not awaited
await page.keyboard.press("Escape");                     // races the installation
const exitState = await exitProbe;
```

`page.evaluate` installs the `MutationObserver` over the **Runtime** channel; `keyboard.press`
sends the key over the **Input** channel. There is no ordering guarantee between the two, so on a
busy renderer the keydown can arrive first: `.closing` is added and removed 140 ms later, the
observer was never installed, and the probe resolves `{closing:false}`. Reproduced in the same
sweep that hit D2:

```text
CHECK ✗ 57 S22 / Q5 Escape 关闭时补 ~140ms 的退出动画（.closing + popOut .14s）  {"closing":false}
```

The fix awaits the observer installation before pressing Escape (two-phase ready/result); it does
not relax the assertion. Product verified first (the assignment's rule): the dialog still animates —
`.modal.closing .modal-panel { animation: popOut .14s … }` is in `assets.py`, and the fixed probe
observes `{"closing":true,"animation":"popOut 0.14s"}`. The failure was the sampler, not a
regression.

### 2.4 The "sample before it settles" family: `s18`, `s6`, `s7`, `s8`, `u07`

CI's `ui-assertions` lane on `main` (`a79cbda9b`) was red with:

```text
SCRIPT ✗ s18_states.mjs exit=1 checks=18 failed=2 (3.1s)
CHECK ✗ 1 1 无仓库时空态可见  {"repoEmptyText":"还没有绑定仓库…","repoEmptyVisible":false,
                              "branchState":"正在连接内核…",…,"status":"connected"}
CHECK ✗ 2 1 没选仓库时分支面板说「从左侧选择一个仓库」，不显示空态  {"state":"正在连接内核…"}
```

`ready(page)` waited for `#status[data-state=connected]` — the **WebSocket handshake** — and then
snapshotted. The panels settle one round-trip later: `loadRepos()` has to return before
`#branches-state` leaves 「正在连接内核…」 and becomes 「从左侧选择一个仓库」 (product:
`setRepoState`/`resetBranches`). So the snapshot was of the instant after connect, not of the state
under test.

Under a loaded sweep the same shape appeared four more times:

| Script | Assertion that sampled too early | Observed |
|---|---|---|
| `s6_bots.mjs` | initial `#bots`/`#charter` idle copy | `{"state":"idle","text":"正在连接内核…"}` |
| `s7_worktree.mjs` | initial `#workspace` idle copy | `{"state":"idle","text":"正在连接内核…"}` |
| `s8_create_bot.mjs` | initial (and post-reload) `#bots` idle copy | `{"state":"idle","text":"正在连接内核…"}` |
| `u07_settings.mjs` S14 | each repo row's current policy | `{"policy":undefined,"buttons":["manual","assisted","auto"]}` |

`u07` is the same bug in a different disguise: the row is created synchronously, but its
`button.on` is set by that repo's `repo.get` reply (`loadRepoPolicy`), so "two rows exist" is not
"two rows are rendered".

**Not a product regression.** The copy and the policy segmentation are exactly what the product
renders once the data returns (the same pages passed in `u09_all.mjs` most runs, and the product
markup/copy is unchanged by this slice).

One helper now owns the two waits ([`settle.mjs`](../../../tools/acceptance/settle.mjs)):

- `waitReposRendered(page)` — the first `renderRepos` landed: an empty list makes `#repo-empty`
  visible (product: `repoEmpty.hidden = list.length !== 0` is its last step), a non-empty list has
  rows in the rail;
- `waitStateSettled(page, ids)` — the named `#*-state` nodes no longer read
  「正在连接内核…」/「正在加载…」.

**A wait never relaxes an assertion**: a product that never renders times the wait out, and the
script still fails — red, but honest ("it never settled" instead of "I looked in between"). Measured:
the old `s18` sampler went red 1 in 4 runs under the load in §5; the fixed scripts were green in
every run. This is the same class as T118/T120: **wait for the event the assertion is about**, do
not sample the state and do not raise the timeout.

## 3. What changed for tree mutation (D3)

- Every acceptance script that archives screenshots now asks
  [`archive.mjs`](../../../tools/acceptance/archive.mjs) for its root: `POSTEL_SHOTS_ROOT` when
  set, else `docs/design/shots` (standalone behaviour unchanged).
- `u09_all.mjs`, `u09_shots.mjs`, `u09_motion.mjs`, `u09_keyboard.mjs` and `u09_gate.mjs` default
  their evidence **outside the working tree** (a `mktemp` directory, printed), and spawn children
  with `POSTEL_SHOTS_ROOT` pointed at that run directory. One exception is explicit and named:
  `--evidence` writes back into `docs/design/shots` and prints a `WROTE …` line (with the number of
  changed evidence files).
- `check.sh parity` / `parity-assert` therefore write nothing into the checkout; CI's
  `ui-assertions` job is assertion-only, as its name says.

## 4. The temp-disk guard (the actual flake fix, D4)

`tools/acceptance/tmp_guard.mjs` owns three things, and every 27-script sweep now depends on them:

1. **Preflight — fail loudly before anything runs.** `u09_all.mjs` and `u09_gate.mjs` (both modes)
   check the free bytes on the temp filesystem *and* really create + write + delete a probe state
   root. If that fails they print one line and stop with exit 2, before a single script runs:

   ```text
   PREFLIGHT ✗ U09 静态门禁：临时目录 /tmp 只剩 42.0 MiB（需要 ≥ 512.0 MiB）。多半是历史状态根/截图攒满了：`rm -rf /tmp/postel-* /tmp/pytest-of-*` 后重跑；盘满时内核会报 Disk quota exceeded（EDQUOT），别把它当随机竞态
   ❌ 临时盘不可用，本次没有跑任何检查（不是竞态，先清盘）
   ```

   (Reproduce with `POSTEL_TMP_MIN_MB=999999 node tools/acceptance/u09_gate.mjs --static`; the
   threshold defaults to 512 MiB and is overridable for small runners.)

2. **Cleanup — a green sweep leaves nothing behind.** Every script creates its state root through
   `tmpRoot(prefix)` instead of `mkdtemp`, which removes the directory **on a successful exit** and
   keeps it on a failure (a red run still has its kernel log and screenshots). Every
   `puppeteer.launch` also passes `userDataDir: chromeProfile()`, so Chrome's profile lives inside a
   `postel-chrome-profile-*` root with the same rule — leaving
   `/tmp/puppeteer_dev_chrome_profile-*` behind was part of what filled the tmpfs. `u09_gate` /
   `u09_shots` / `u09_motion` / `u09_keyboard` do the same for their temporary evidence directory
   when they made it themselves; an explicit `--out` / `--evidence` directory is never touched.

3. **A crash must say *why*.** `firstFailLine` no longer hands back the top of a stack trace
   (`at wrappedFn (node:internal/errors:537:14)`): it skips `    at …` frames and prefers the line
   carrying `EDQUOT` / `Disk quota exceeded` / `Unknown system error -122` /
   `STATE_ROOT_UNAVAILABLE` / `Error` / `TIMEOUT`. The sweep prints that line itself, the gate's
   fallback does the same, and the record keeps it as `firstFailLine` for the machine-readable
   summary.

4. **Accounting — say how much temp the run used.** The sweep and the full gate print

   ```text
   TEMP 本次扫描：≈ 361.4 MiB（/tmp 现可用 14.2 GiB；成功退出会删掉本次的状态根与截图归档）
   ```

   so a growing `≈` number is visible long before the disk is full.

Before/after on the same command:

| | Output |
|---|---|
| before | `SCRIPT ✗ s3_bind.mjs exit=1 checks=0 failed=0 (0.1s)` … `STATE_ROOT_UNAVAILABLE … Disk quota exceeded` |
| after | `PREFLIGHT ✗ …只剩 42.0 MiB（需要 ≥ 512.0 MiB）… EDQUOT，别把它当随机竞态` (exit 2, nothing run) |

## 5. What this slice deliberately does **not** do

- **No retries, no raised timeouts, no raised thresholds, no `--skip` of a red script.** The one
  budget that moved out of the sweep stays visible as `CHECK ⚠`, and its authoritative guard
  (`tests/test_perf_budgets.py`) is untouched.
- **It does not weaken the gate.** `artefact-proof` still fails a `done` row whose artefact does not
  resolve; it now says which script and which assertion.
- **It does not hide the tree writes behind `.gitignore`.** Evidence goes outside the tree or is
  refreshed with an explicit flag; nothing is committed silently.
- **It does not touch product code** (`src/`), the checklist rows, or the pixel thresholds.

## 6. Evidence

All counts below are from the merged tree (`89b768e`, merged as #121), on a 12-core box with `/tmp`
at 6–13 % of its 16 GB tmpfs, three concurrent lanes, load average 1.3–6.1 and **no artificial CPU
hogs**.

| Claim | Result |
|---|---|
| `parity-assert` green ×5 consecutive | **5/5 exit 0** — lanes `A-1`, `A-2`, `B-1`, `B-2`, `C-1`; 27/27 scripts each, 396–400 s per lane |
| `parity` green ×2 | **2/2 exit 0** — 611 s each; 9/9 checks; shots 32 cases, worst **0.192 %** ≤ 0.5 %; `reduced` 18/18; `keyboard` 39 stops |
| Tree clean after a full `parity` run | `git status --short docs/design/shots` → **0 lines** (the working tree was clean before and after) |
| State roots do not accumulate | a lane logs `PREFLIGHT ✓ … /tmp 可用 13.7 GiB` and, at the end, `TEMP 本次扫描：≈ 375.5 MiB（/tmp 现可用 13.4 GiB；成功退出会删掉本次的状态根与截图归档）` — with several lanes sharing `/tmp` that delta is a shared-disk delta, so read it as "hundreds of MB, not gigabytes" rather than a per-lane figure |
| Preflight aborts a starved box | `POSTEL_TMP_MIN_MB=999999 node tools/acceptance/u09_gate.mjs --static` → `PREFLIGHT ✗ …（需要 ≥ 976.6 GiB）… EDQUOT，别把它当随机竞态`, exit 2, **0 checks run** |
| Static gate / selftest | `--static` 5/5; `--selftest` 3/3 |
| Seeded failure names script + line | below |
| Diagnosability regression test | `tests/test_u09_parity_gate.py::test_a_red_inner_script_names_the_script_and_its_first_failing_line` |

Seeded failure — one inner script forced to `exit 1`, full `check.sh parity`:

```text
- U09-S01 是 done，但 artefact 解析不了：run:u09_all.mjs → u09_all.mjs 这次是红的（exit 1，1 条 CHECK ✗，408.5s：u08_markers.mjs → CHECK ✗ 99 S99 种子（U09b 演示）：故意失败的一行）
```

Before this slice the same run printed `→ u09_all.mjs 这次是红的（exit 1）` and nothing else.

The sampled-state races (§2.4) were reproduced and then cleared under the same load: `s18` with the
old sampler went red **1 in 4** runs (`{"branchState":"正在连接内核…","status":"connected"}`); `s3`
went red **3/3 lanes** at the reconnect wait before the network-restore check, and 6 concurrent
`s3_bind` runs were green after it.

## 7. Not in scope

`q03_ui`'s browser rows are still not asserted in CI (no browser in pytest — T9); the budgets keep
their numbers and are still measured by a standalone run of the script. The parity screenshot
matrix keeps its 0.5 % threshold; evidence refresh stays a manual, explicit act.