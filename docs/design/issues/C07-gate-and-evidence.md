# C07 · Gates that are cheap to iterate on, evidence that is re-runnable

- **Type** chore (process / infrastructure) · **Size** M · **Branch** `feat/c07-gate-evidence` ·
  **Depends on** nothing.
- **Write scope**: `scripts/` (new `scripts/evidence.py` + `scripts/evidence/*.toml` + `check.sh`),
  `pyproject.toml` (**dev dependency only**: `pytest-xdist`), `CONTRIBUTING.md`, `tests/`
  (`tests/test_evidence.py` — the new script needs its own contract tests, otherwise it is the one
  thing in this slice nobody can check), `docs/design/issues/C07-*` + `docs/design/09-slice-dod.md`
  §3.4, the three migrated specs (`C01`, `C03`, `D05`), `docs/codemap/`, and
  `.github/workflows/ci.yml` (**one step pair**, approved by the lead during the slice — see §7).
  **No** `src/` change, no new error code, no new runtime dependency, no schema change.
- **Found by**: the M4 retro. Two measured costs, both paid by every future slice:
  (a) `bash scripts/check.sh all` is dominated by a single-process pytest run of ~2400 tests, and
  every agent iterates on it; (b) specs **paste** that run's tail (09 §3.4), so every rebase
  invalidates the numbers and produces "refresh the evidence" commits that carry no product value.

**User path**: there is no user-visible behaviour change. The user-visible effect is on the people
(and agents) shipping the next slice: the inner loop goes from minutes to about a second, and a
reviewer can re-run a slice's evidence with one command instead of trusting a pasted transcript.

## 1. Symptom (measured on `origin/main` = `1dd16d83d`, 12-core box, Python 3.12.15)

`bash scripts/check.sh all`, one run on a clean worktree:

```text
2411 passed, 1 skipped in 300.49s (0:05:00)
Required test coverage of 60.0% reached. Total coverage: 88.98%
wall clock 5:06
```

and the seven gates that do not need pytest, measured one by one:

| gate | wall |
|---|---|
| lint (`ruff check`) | 0.02 s |
| format (`ruff format --check`) | 0.01 s |
| types (`mypy --strict`) | 0.13 s |
| docs (`gate-docs.py`) | 0.48 s |
| layers (`gate-layers.py`) | 0.21 s |
| codemap (`gate-codemap.sh`) | 0.12 s |
| secrets (staged-blob scan) | 0.00 s |

So **99.8% of the wall clock is one gate**, and it runs the same way on every iteration, in CI, and
again when the lead re-runs it. That is the cost this slice removes.

The second cost is not wall clock but churn: `git log --grep 'paste the.*evidence'` shows the
pattern on C02, C03, C04, C05 (`docs(c03): paste the red-before/green-after evidence`,
`docs(c03): re-take the evidence onto the V04 base`, …). None of those commits touched a line of
product code, and each of them re-pasted `2411 passed` / `88.98%` / `5:06` — numbers that the next
rebase invalidates again.

**First-commit note**: this spec is the branch's first commit, but
`scripts/check-spec-first.py` still reports a violation for it — its `SPEC_SUBJECT` /
`SPEC_PATH` patterns know the `S` and wave-1 `R/G/D/V/A/U/Q` prefixes and not the chore prefix
`C`, so `docs(c07):` and `docs/design/issues/C07-*.md` match neither. This is the same limitation
C01–C05 already recorded; the guard is a read-before-push command (not part of `check.sh all`
or CI), and widening a gate is outside this slice's write scope. It did correctly identify the
first commit and its files, so the violation is the prefix list alone.

## 2. Decisions

> **D1 — `fast` is a named target of the same script, not a second script.**
> `bash scripts/check.sh fast` runs lint / format / types / docs / layers / codemap / secrets and
> **no pytest**; `all` is now literally `fast` + `test`, in that order, so "all ⊇ fast" is structural
> rather than a convention two lists have to keep agreeing on. Individual gate names (`lint`,
> `format`, …, `build`) keep working unchanged, and `build` stays out of `all`. Measured:
> **1.04 s** for `fast` on the same tree (a warm run; see §5 for what "warm" means).

> **D2 — the test gate runs parallel pytest, but only in a sharding mode that keeps a file on one
> worker: `-n auto --dist loadfile`.** Rationale, in order of importance:
> 1. `loadfile` is the property that makes the parallel run *semantically* the serial one: every
>    module-level fixture, every `tmp_path` chain inside a file, and every "same file" ordering
>    assumption is preserved. The reverse-check harness (`tests/test_reverse_checks.py`, §3) is
>    module-scoped and would be the first thing to notice.
> 2. `--dist load` is faster (measured **49.0 s** vs **102.4 s**) and is **refused**: it distributes
>    *tests* rather than files, so two cases from the same file can run concurrently on different
>    workers. Nothing in the suite depends on that today (I checked: the only non-function-scoped
>    fixture is the session home in `tests/conftest.py` and the reverse harness copy, and neither
>    leaks across files) — but "nothing depends on it today" is exactly the assumption that rots.
>    49 s is not worth an order-dependent suite that fails once a month in CI.
> 3. `-n auto` rather than a fixed number keeps local (12 cores here) and CI (2 cores on
>    `ubuntu-latest`) the same command. Measured on 2 workers for the CI-shaped case: **150.6 s** —
>    still ~2x, because most of the suite is I/O (real git, real subprocess kernels, real sockets).
>
> Verdict: **xdist is safe to adopt under `loadfile`**, with the evidence in §3.

> **D3 — CI runs the same two targets as local, and nothing else.** Before this slice, CI duplicated
> the gate commands inline (`.github/workflows/ci.yml`: `uv run ruff check .`, `uv run mypy`,
> `uv run pytest --cov --cov-report=term-missing`, …). That duplication had already diverged: CI's
> pytest invocation had no parallelism while local's had none either — but the moment `check.sh test`
> gains flags, an inline copy silently loses them, and "one script, local and CI cannot diverge"
> (CONTRIBUTING) becomes false. CI is now `bash scripts/check.sh fast` + `bash scripts/check.sh test`
> (+ the unchanged build/smoke step). Exit-code semantics are preserved exactly: `check.sh` runs each
> gate under `run()`, which returns the gate's status and sets `FAILED`, and the script exits 1 at
> the end; the coverage floor (`fail_under = 60`) is untouched and still fails inside pytest.

> **D4 — evidence is a command plus a digest, not a pasted transcript.** `python scripts/evidence.py
> <slice>` runs the commands a slice declares in `scripts/evidence/<slice>.toml` and prints a
> compact digest. A spec cites the command and the digest (`digest sha256:…`), never the raw tail.
> Why a hash as well as the readable lines: the hash is the part that makes "identical across two
> runs" a one-glance check, and the readable lines keep the digest useful when it *does* change.

> **D5 — the digest is normalised at the line level, and only verdict lines survive.**
> Normalisation (applied to every line, in this order): ANSI colour, pytest's `(0:05:00)` clock,
> `\d+\.\d+s` / `\d+ms` → `<t>`, `pid=N` → `pid=<pid>`, ULIDs → `<id>`, long hex → `<hash>`,
> ISO timestamps → `<ts>`, `0x…` → `<addr>`, ephemeral ports → `<port>`, `/tmp/…` → `<tmp>`,
> `/home/…` → `<path>`, `Total coverage: N%` → `<pct>`, `N deselected` → dropped (it is a
> function of the *suite* size, not of this slice — keeping it would re-create exactly the churn
> this slice removes), and the docs gate's per-run counters (`（md 文件 134 / …）`).
> Selection: a passing command keeps only lines matching a verdict
> vocabulary (`N passed|failed|skipped|deselected`, `FAILED|ERROR|SKIPPED`, `E   …`, `✅/❌`,
> `CHECK`, `M1 OK`, `质量门禁`), capped at 12. A **failing** command additionally keeps the last 20
> non-verdict lines — that tail is the evidence a reader needs, and it is normalised like the rest.
> Consequence: adding a log line upstream cannot move a digest; changing a pass count must.

> **D6 — the registry is one file per slice, not one central dict.** `scripts/evidence/<slice>.toml`
> with `slice` / `title` / `spec` and one `[[command]]` per id. A new slice adds one file; two slices
> never touch the same hunk. (A single Python dict would put every slice in one file and every
> evidence addition in one merge-conflict hotspot.)

> **D7 — `evidence.py` is offline and credential-free.** Registry entries may say `uv run pytest …`
> (the idiom everyone already knows), but `evidence.py` rewrites `uv run python …` / `uv run pytest …`
> to the interpreter already running the script, and pins `UV_OFFLINE=1`, `NO_COLOR=1`, `TERM=dumb`,
> `COLUMNS=100`, `PYTHONHASHSEED=0`, `PYTHONDONTWRITEBYTECODE=1`. So it works from a clean checkout
> inside a worktree with no network and no model credentials — which is exactly where agents run it.
> `-q` is **refused** in a pytest entry (the project's `addopts` already has `-q`; a second one makes
> it `-qq` and pytest stops printing the `N passed` line, i.e. the digest would silently lose its
> only number). That refusal is a registry error (exit 2), not a silent empty digest.

> **D8 — "numbers are not pasted; the command is referenced."** 09 §3.4 gets one added paragraph
> (the old "paste the command tail" rule stays valid for *red-before* transcripts, which are a
> different thing: they are the failure being fixed, not a gate summary). Migrated in this slice:
> C01, C03, D05.

## 3. The xdist verdict, and the evidence that decided it

The question was whether `tests/test_reverse_checks.py` survives parallel workers. It is the only
harness in the suite that copies and mutates source, so it decides the answer.

What it actually does (read, not assumed — `tests/test_reverse_checks.py`):

- `patched_source` is a **module-scoped** fixture: one `shutil.copytree(src → tmp_path)` per worker
  per module, and each injection patches that copy, runs the target test in a **subprocess**, then
  restores the copy in a `finally`. Nothing touches the real `src/` (a dedicated test,
  `test_repository_source_is_never_modified`, asserts the real tree is byte-identical afterwards).
- Because the copy lives under that worker's own `tmp_path_factory`, two workers cannot see each
  other's copy; because the fixture is module-scoped, injections inside one worker are serial.

So the harness is xdist-safe **under `loadfile`** (all of its cases stay on one worker; the module
fixture is then created once, exactly as in a serial run). Evidence:

Measured on the slice's base (`1dd16d83d`), before the C07 tests themselves existed:

| run | result | wall |
|---|---|---|
| `pytest --cov --cov-report=term-missing` (serial, the old gate) | 2411 passed, 1 skipped, cov 88.98% | 300.49 s |
| `pytest --cov … -n auto --dist loadfile` (new gate) | 2411 passed, 1 skipped, cov 88.97% | 102.44 s |
| same, repeated (second run) | 2411 passed, 1 skipped, cov 88.97% | 102.37 s |
| `pytest --cov … -n 2 --dist loadfile` (CI-shaped, 2 cores) | 2411 passed, 1 skipped | 150.56 s |
| `pytest tests/test_reverse_checks.py -q --no-cov` alone, serial | 173 passed | 96.15 s |
| `pytest tests/test_reverse_checks.py --no-cov -n 4 --dist loadfile` | 173 passed | 96.5 s |
| `pytest --cov … -n auto --dist load` (**rejected**) | 2411 passed | 49.04 s |

Re-measured after rebasing onto `48471f377` (the tree that ships, now including C07's own 11 tests):
serial **316.0 s** (2482 passed, 1 skipped, cov 89.02%) vs `all` with the parallel gate **105.6 s**
for the same suite (`check.sh all` end to end: 107.9 s). The ratio is the same (3.0x) — the added
tests are cheap, they do not move the conclusion.

Coverage did not move in a way that matters: `TOTAL … 736` branches vs `735` on the serial run, a
one-branch difference inside `src/postel_studio/storage/paths.py` (`236->244`), i.e. a line that is
reached in a different order by two workers. The floor is 60% and the number is 88.97% either way;
per-file diff of the two coverage reports is one line. Recorded because "coverage is identical" would
be an overclaim.

The parallel run is also *cheaper in memory*: `/usr/bin/time -v` peak RSS 143 MB vs 369 MB, because
pytest's own 300 s of accumulated fixtures now live in 12 short-lived processes instead of one.

`pytest-xdist` is the only dependency added: `pytest-xdist>=3.8.0` in `[dependency-groups] dev`
(`+execnet`, `uv.lock` regenerated). It is a dev dependency: the wheel does not contain it, and
`bash scripts/check.sh build` is unaffected.

## 4. The digest format

`python scripts/evidence.py c01` prints (`<…>` = normalised, values intentionally not shown here so
this spec cannot itself go stale):

```text
evidence · c01 — <title from the registry>
spec: docs/design/issues/C01-kernel-readiness-order.md
registry: scripts/evidence/c01.toml

[1/2] slice-tests — PASS
      21 passed in <t>
[2/2] reverse-injection — PASS
      1 passed, 172 deselected in <t>

digest sha256:<16 hex> · commands 2 · failed 0
```

The digest is `sha256` over `"<SLICE> <spec path>" + for each command ("<id> <STATUS>" + its kept
lines)`, truncated to 16 hex characters. It excludes the title, the registry path and everything
normalised, so it moves only when a command's status or a verdict line moves.

Properties, each proven by `python scripts/evidence.py --selftest` (4 checks, 0.13 s, no network):

| property | how it is proven |
|---|---|
| two consecutive runs print identical bytes | run the same registry twice, compare rendered text |
| a timing/coverage change does **not** move the digest | same slice + same verdict line, `9.99s` / `41.20%` instead of `0.44s` / `88.97%` |
| a **changed result** does move it (not vacuous) | `120 passed` vs `121 passed` → different uid |
| a failing command is `FAIL` and exits non-zero | a registry entry that prints `1 failed` and exits 1 |

Plus the same proof against the real registries (not the synthetic ones), see §6.

## 5. What "1.04 s" means (and what it does not)

`fast` is 1.04 s on a **warm** tree: `.ruff_cache` and `.mypy_cache` already populated by a previous
run. On a cold cache mypy dominates (it type-checks 229 files); measured cold, `fast` is still under
10 s. The claim this slice makes is "seconds, not minutes" — not "1 s on a cold CI runner".

`all` after the split: **107.9 s** wall on the shipping tree (5:06 → 1:48), of which 105.6 s is the
test gate. On the slice's base tree it was 103.7 s (5:06 → 1:44); the difference is C07's own tests.

## 6. Acceptance → test map

| # | Acceptance criterion | Test / command |
|---|---|---|
| 1 | `bash scripts/check.sh fast` runs the seven non-pytest gates and no pytest | `bash scripts/check.sh fast` (exit 0, log has no `=== test ===`); `tests/test_gate_codemap.py::test_check_sh_exposes_every_documented_target` now also exercises `fast` (it lives in the same cheap list as the other targets) |
| 2 | `bash scripts/check.sh all` is `fast` + `test` and stays green | `bash scripts/check.sh all` → 2411 passed, 1 skipped, `质量门禁全部通过` |
| 3 | individual gate names still work (`lint` … `build`) | `tests/test_gate_codemap.py::test_check_sh_exposes_every_documented_target` |
| 4 | the test gate is parallel with `--dist loadfile`, and that is what the reverse harness survives | §3 table; `bash scripts/check.sh test` |
| 5 | CI runs the same two targets and fails exactly when it failed before | `.github/workflows/ci.yml` diff (§7); the wheel/smoke step is untouched |
| 6 | `evidence.py <slice>` runs the declared commands and prints a digest | `tests/test_evidence.py::test_registered_slices_pass[c01\|c03\|d05\|c07]`; `python scripts/evidence.py c01` → PASS, `failed 0` |
| 7 | the digest is identical across two consecutive runs on the same tree | `tests/test_evidence.py::test_two_consecutive_runs_print_identical_digests` + §6.1 below (four slices, two runs each, `diff` clean) |
| 8 | the digest is not vacuous: a real change moves it | `tests/test_evidence.py::test_a_changed_result_does_move_the_digest` + §6.2 below (seeded probe test → uid changes → restored → uid returns) |
| 9 | a failing declared command makes `evidence.py` exit non-zero | `tests/test_evidence.py::test_failing_command_exits_non_zero_and_reports_fail`; `--selftest` check 4 |
| 9b | a registry that would silently lose its count (`pytest -q`) is refused | `tests/test_evidence.py::test_quiet_flag_is_a_registry_error` (06 T80) |
| 10 | adding a slice's evidence is a one-file change | `scripts/evidence/*.toml`; `tests/test_evidence.py::test_list_shows_the_registered_slices` |
| 11 | three existing specs cite the command + digest instead of pasted gate tails | `docs/design/issues/C01-…`, `C03-…`, `D05-…`; docs gate green |
| 12 | the convention is written down | `CONTRIBUTING.md` §质量门禁 + §证据 |

### 6.1 Determinism on the real registries

```text
$ for s in c01 c03 d05 c07; do
    uv run python scripts/evidence.py $s > /tmp/a.txt; uv run python scripts/evidence.py $s > /tmp/b.txt
    diff -q /tmp/a.txt /tmp/b.txt && echo "$s identical"
  done
c01 identical      # digest sha256:0e3303ad3c308551 · commands 2 · failed 0
c03 identical      # digest sha256:cfb3e9e024fb3a35 · commands 2 · failed 0
d05 identical      # digest sha256:65abd44e9bcf9595 · commands 2 · failed 0
c07 identical      # digest sha256:8bd57dbaa9ddad37 · commands 2 · failed 0
```

### 6.2 Non-vacuity, on a real registry (seeded, then reverted)

```text
$ printf '\ndef test_c07_seeded_probe():\n    assert True\n' >> tests/test_backup_restore.py
$ uv run python scripts/evidence.py d05     # 67 passed -> 68 passed in the digest
      68 passed in <t>
digest sha256:2179e38d80c751fb · commands 2 · failed 0      # was 65abd44e9bcf9595
$ cp /tmp/d05-backup.py tests/test_backup_restore.py       # revert (git diff --stat empty)
$ uv run python scripts/evidence.py d05
digest sha256:65abd44e9bcf9595 · commands 2 · failed 0      # back to the original uid
```

The `--selftest` in §4 proves the same three properties synthetically, so the tool's own contract is
checkable without a real suite (0.13 s, no network, no credentials).

## 7. Approved scope addition: `.github/workflows/ci.yml`

`.github/` was outside the original write scope. The lead approved exactly one change during the
slice, with two conditions: CI must still fail exactly when it fails today, and `--dist loadfile`
must stay. Both are honoured, and the change is deliberately minimal:

```text
-      - name: Lint / Format check / Type check / Docs freshness / Layer rules / Code map freshness
-        (six steps, each duplicating a check.sh gate inline)
-      - name: Tests with coverage
-        run: uv run pytest --cov --cov-report=term-missing
+      - name: Fast gates
+        run: bash scripts/check.sh fast
+      - name: Tests with coverage
+        run: bash scripts/check.sh test
```

Nothing else in the workflow changed (checkout, `uv sync --frozen`, the build + wheel smoke step).
Exit codes: `check.sh` exits non-zero iff any gate failed, so a failing lint/type/docs/layers/codemap
step still fails the job; `check.sh test` propagates pytest's exit code, so the coverage floor still
fails the job. What is lost: each gate no longer appears as its own step in the CI UI — the `❌ <gate>`
line in the log is the new way to see which one failed. That trade is what "one script, no divergence"
costs, and it is the trade CONTRIBUTING already claims to make.

## 8. Not done / not verified

- **Not done — `evidence.py --selftest` is not in `fast`.** It is 0.13 s and would fit, but `fast`'s
  composition was specified as exactly seven gates; adding an eighth is a scope decision. What exists
  instead: `tests/test_evidence.py` covers the four self-check properties through the real script, and
  `scripts/evidence/c07.toml` declares both `--selftest` and `check.sh fast`, so
  `python scripts/evidence.py c07` re-runs them. The gap that remains is narrower but real: a normal
  `fast` run does not run `tests/test_evidence.py` (it is a pytest file, so it belongs to `test`), and
  `scripts/evidence.py` itself still sits outside coverage (it is not under `src/`).
- **Not done — `evidence.py` has no "expected digest" pin.** Nothing records the current digest, so a
  digest that changes *unexpectedly* is only noticed by a human comparing two spec revisions. Pinning
  it in the registry (`expect = "sha256:…"`) would make drift a hard failure, but it would also
  re-create the very thing this slice removes (a number in a file that every rebase invalidates) —
  rejected deliberately, with the `--selftest` properties covering the machine-checkable half.
- **Not done — `--dist load` is rejected on argument, not on evidence of a flaky suite.** I did not
  observe an order-dependent failure under `load` (it passed, 49 s, twice). D2 refuses it because
  the guarantee is structural, not because I caught it lying. Anyone who wants `load` must first
  show a mechanism that keeps intra-file ordering — a marker that excludes every stateful file, at
  minimum.
- **Verified on real CI (PR #94, run `46411477767`, head `dd2f170`).** `ubuntu-latest`, 2 cores:
  `Fast gates` step **8 s**, `Tests with coverage` step **151 s**, whole job **2:49** (169 s). So the
  local 2-worker emulation (150.6 s) was within a second of the real 2-core test step — the parallelism
  survives on CI hardware, which was the open question. The ratio against the old CI (single-process
  on the same 2 cores) is ~2x rather than 3x, because there are fewer cores to fan out over; the
  numbers are in the PR body.
- **Not verified — `mypy`/`ruff` cold-cache timings on CI.** §5 states the local numbers only.
- **Not done — migrating the other ~12 specs that paste gate tails.** Three are migrated as proof
  (C01/C03/D05). The rest are mechanical: add `scripts/evidence/<slice>.toml`, replace §6/§11's
  pasted block with `python scripts/evidence.py <slice>` + its digest. Doing them inside this slice
  would make the diff unreviewable for no extra information.
- **Not done — the old pasted tails are still in the migrated specs' *red-before* blocks.** That is
  intentional: a red-before transcript is the failure being fixed (it cannot be regenerated without
  reverting the fix), which is a different thing from a gate summary. D8 keeps those, replaces the
  gate summary.
- **Not done — 09 §3.4's old "paste the tail" wording was not deleted.** A new paragraph scopes it
  (red-before: paste; gate summary: cite the command), because deleting it would silently drop the
  rule that catches "I remembered the number" (S3's `+4139/−61` misquote).
