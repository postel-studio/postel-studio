# Q05 · Packaging/release: clean wheel install, manifest audit, version coherence, upgrade + backup round-trip

- **Type** release proof (one small behaviour change: `--version`, see D2) · **Size** M ·
  **Branch** `feat/q05-packaging` · **Depends on** Q03 (merged), D01/D02/D03 (schema v8/v9/v10),
  D05 (backup/restore) — all merged.
- **Write scope**: `pyproject.toml` (version + packaging config), `src/postel_studio/__init__.py`
  (version + the `--version` flag), `tests/`, `scripts/` (the harness + `scripts/evidence/q05.toml`),
  `docs/design/issues/Q05-*`, `docs/upgrade-guide.md`, `docs/codemap/`. **No** schema change, no new
  RPC, no new error code, no new runtime dependency.
- C12 is editing `scripts/docfix.py` / `scripts/spec.py` and U09 is editing `tools/acceptance/` in
  the same wave; this slice touches neither file except the one line D3 requires (see §8).

**User path**: `uv pip install postel_studio-0.3.0-py3-none-any.whl` in an empty environment →
`postel-studio --version` prints `0.3.0`, `postel-studio serve` serves the page, `postel-studio
doctor` is clean; an **old** state root (written by 0.2.0 / schema v7, or an intermediate v8/v9)
upgrades in place on first boot with `.vN.bak` snapshots and every entity still readable; a
`backup` → wipe → `restore` round-trip brings the state root, the repo binding, the threads **and
the stored token** back. That is the difference between "it works in the checkout" and "it is
released".

This slice adds **no feature**. What it adds is the ability to fail: every numbered item below has a
command whose exit code decides, run against the **built wheel in a fresh venv**, with `cwd` outside
the checkout and `PYTHONPATH` unset. Nothing here is allowed to pass because the source tree is
next to it (09 §1.1: evidence must be a command the author ran).

## 1. Version decision: M4 ships **0.3.0**

| Fact | Consequence |
|---|---|
| `0.2.0` is **already released** (tag `0.2.0` exists; `publish.yml` publishes on tag and a PyPI upload is immutable — the name+version pair cannot be reused) | M4 cannot ship as `0.2.0`: a second, different artefact under a released version is exactly the "two different things, one identity" bug version numbers exist to prevent |
| 0.2.0 = M3 shipped schema **v7**; M4 ships schema **v10** (three steps: v7→v8 D01, v8→v9 D02, v9→v10 D03) with a fail-closed `SCHEMA_TOO_NEW` refusal for older kernels | the release contains a change that **older builds refuse to open**: a breaking-on-downgrade change |
| SemVer, pre-1.0: the minor position carries both features and breaking changes; 0.x is "no compatibility promise yet" | **0.3.0** — not 0.2.1 (a patch must be a compatible fix), not 1.0.0 (E8 stretch is not shipped; 1.0 is a promise nothing here has earned) |

So the version story is: **0.2.0 = M3 (schema v7) → 0.3.0 = M4 (schema v10)**. The two numbers are
the two ends of the upgrade matrix in §4, which is why the version and the migration proof are one
slice and not two.

**Where the number lives** (D1): exactly **two** facts — `pyproject.toml:version` (decides the wheel
filename) and `src/postel_studio/__init__.py:__version__` (the runtime source of truth; the page, the
lock file and `server.json` all read it). Every other place that used to carry a copy is turned into
a **slot** that reads one of those two:

| Slot | Was | Now |
|---|---|---|
| page footer `#st-nav-foot` | literal `Postel Studio · 0.2.0` | `Postel Studio · %%VERSION%%` (rendered from `__version__`) |
| page JS `metaVersion` fallback | literal `0.2.0` | `%%VERSION%%` |
| page `#st-version` pane | `%%VERSION%% · M4` | unchanged (already injected) |
| `tests/test_u07_settings.py::_page()` | literal `version="0.2.0"` | `version=postel_studio.__version__` |
| `tools/acceptance/u07_settings.mjs` footer check | literal `"Postel Studio · 0.2.0"` | compares against the page's own `<meta name="postel-version">` (D3, one line) |

Tests `tests/test_q05_version.py` assert the two facts agree **and** that no stale copy of the
current version survives anywhere that claims to be current (D8: an allowlist of *historical*
mentions — specs, the prototype HTML, release notes — each with a reason; anything else fails).

## 2. Wheel manifest rules (mechanical, asserted from the wheel's own file list)

This package has **no data files**: the static page is a Python string constant
(`web/assets.py`) and the migration chain is Python (`storage/db.py`), which is deliberate
(S1's "no front-end build chain" ruling). So "the required runtime assets" are the **modules**, and
the failure mode a source tree hides is a **missing subpackage** (`ModuleNotFoundError` at the first
`import` — i.e. the first page load or the first database open), not a missing `.html`.

| Rule | Assertion |
|---|---|
| **R1 present, mechanically derived** | every `src/postel_studio/**/*.py` exists in the wheel as `postel_studio/**` — the list is computed from the source tree, **not** hand-written, so a new subpackage is covered the day it is added |
| **R2 page** | `postel_studio/web/assets.py` present (the page) and `render_index` importable from the installed wheel |
| **R3 migrations** | `postel_studio/storage/db.py` present, and the installed module's `SCHEMA_VERSION` is the version the release claims |
| **R4 entry point** | `*.dist-info/entry_points.txt` contains `postel-studio = postel_studio:main` |
| **R5 metadata** | `METADATA` `Version:` == `pyproject.toml:version`; `Requires-Python:` == pyproject; the `Requires-Dist:` set == pyproject's runtime dependency set (no dev dependency leaked in); `LICENSE` inside `*.dist-info/licenses/` |
| **R6 filename** | wheel name is `postel_studio-<version>-py3-none-any.whl` with `<version>` == the source version |
| **R7 RECORD** | every payload path in the wheel has a `RECORD` line, and `RECORD` lists nothing that is not in the archive |
| **F1 forbidden trees** | no path under `tests/`, `docs/`, `scripts/`, `tools/`, `.github/`, `src/` |
| **F2 forbidden artefacts** | no `__pycache__/`, `*.pyc`, `.pytest_cache/`, `.coverage`, `.env`, `uv.lock`, `pyproject.toml`, `README*`, `dist/` |
| **F3 forbidden names** | no absolute path, no `..` segment, no backslash |
| **F4 closed world** | every entry is under `postel_studio/` or `<name>-<version>.dist-info/` — anything else is a packaging mistake, not a feature |

## 3. Exact commands (the clean install, recorded)

Run from a **temporary directory that is not the checkout**, with `PYTHONPATH` unset and no
`uv run` — the interpreter is the venv's, the package is the wheel, the state is a temp
`POSTEL_HOME`:

```bash
uv build --wheel --out-dir "$T/dist"                       # 1. the artefact under test
uv venv --python 3.12 "$T/venv"                            # 2. fresh environment, nothing else in it
uv pip install --python "$T/venv/bin/python" "$T"/dist/postel_studio-0.3.0-py3-none-any.whl
cd "$T/elsewhere"                                          # 3. cwd outside the checkout
env -u PYTHONPATH POSTEL_HOME="$T/home" "$T/venv/bin/postel-studio" --version    # → 0.3.0
env -u PYTHONPATH POSTEL_HOME="$T/home" "$T/venv/bin/postel-studio" serve --port 0 &
#   $T/home/server.json appears → GET http://127.0.0.1:<port>/ (the page) and /api/health
env -u PYTHONPATH POSTEL_HOME="$T/home" "$T/venv/bin/postel-studio" doctor          # → exit 0, no fail rows
uvx --from "$T"/dist/postel_studio-0.3.0-py3-none-any.whl postel-studio --version  # the `uvx` runner path
```

`uvx` against the **published** package (`uvx --from postel-studio …`) is the same resolver path but
requires the network and tests a *different* artefact; this slice proves the runner with the wheel
built from this tree (D5). The fresh-venv install is the thing the release actually is.

## 4. Upgrade matrix (the releases' seam)

The old state root is built by running the **shipped historical migration steps**
(`db._MIGRATIONS[:N]`) against a real SQLite file — the same statements a 0.2.0 kernel executed —
then seeding rows with the shape that version wrote (the technique `tests/test_schema_v8.py`
established; no older wheel is installed because the harness is offline, D5). `user_version` is
stamped to `N`, then the **installed wheel's** kernel opens it.

| Start | What that root is | Rows seeded | Snapshots the first boot must write | Entities asserted readable afterwards |
|---|---|---|---|---|
| **v7** | exactly what 0.2.0 (M3) left on disk | `repos`, `bots`, `tasks`, `worktree_leases`, `candidates` | `state.db.v7.bak`, `state.db.v8.bak`, `state.db.v9.bak` | repo binding; bot as a **global identity** (`origin_repo_id` keeps the legacy repo as a hint); candidate → `submissions` copy |
| **v8** | an M4-preview root (D01 tables exist, repo domain does not) | v7 rows + `threads`, `messages`, `runs`, `events` | `state.db.v8.bak`, `state.db.v9.bak` | thread + its messages + run row still readable |
| **v9** | the last step before M4's final schema | v8 rows + `worktrees`, `submissions`, review rows | `state.db.v9.bak` | **every entity in the requirement**: repo, bot, thread, run, submission |

A **fresh** root writes no `.bak` at all (nothing to preserve) — that is a separate assertion, so
"backups appeared" cannot be satisfied by a fresh install. After each upgrade `doctor` must be clean
and the kernel must serve the page (the schema is not the only thing that has to survive).

**Rollback is part of the matrix**: the `.vN.bak` written for a step must be restorable with
`postel-studio restore <state.db.vN.bak> --force` and produce a vN database again (D05's raw
snapshot path). One step (v9) is proven end-to-end; the other two only have to exist and verify.

## 5. Backup/restore round-trip, with a real secret in the vault

| Step | Command | Assertion |
|---|---|---|
| 1 | state root with repo binding + thread + **token in the vault** (`Vault.put("github.access_token", …)` + an account row, i.e. what `connect_with_pat` leaves behind) | `status().state == connected` **before** the backup |
| 2 | `postel-studio backup` | exit 0; prints the payload + `sha256`; **no** vault/master.key in the backup (§6's rule) |
| 3 | copy `vault/` + the key file aside (this is what the guide tells a user to do); `rm -rf` the state root | the state root is gone |
| 4 | `postel-studio restore <backup>` | exit 0, verified payload checksums, `state.db` + transcripts restored |
| 5 | put `vault/` back, start the kernel | page serves, `doctor` clean, repo binding + threads readable **through the kernel's read path** |
| 6 | `status().state == connected` **and** `git_credential()` decodes to the same token | the token still **works**, not merely "the row is there" (D6) |

The vault is deliberately **not** in the backup (D05) — so step 3 is not a workaround, it is the
documented procedure, and this test is what keeps the guide honest about it. `git_credential()` is
the real consumer (V06): it fails closed with `AUTH` when the vault has no usable token, so a
decoding success after restore is evidence the secret survived, not that a file exists.

## 6. Fail-closed matrix

Every row: **clear message on stderr, non-zero exit, and no half-started kernel** (no
`server.json`, no listener, no lock left behind). "Half-started" is asserted by trying the port and
by looking for the files the kernel writes *before* it would fail.

| Case | How it is produced | Expected |
|---|---|---|
| bad `POSTEL_HOME` (parent is a regular file) | `POSTEL_HOME=<tmp>/afile/sub` | exit ≠ 0, the path appears on stderr, no `server.json` |
| `POSTEL_HOME` is a regular file | `POSTEL_HOME=<tmp>/afile` | same |
| read-only **parent** directory (the state root cannot be created at all) | `chmod 0500` on the parent, `POSTEL_HOME=<parent>/state` | `STATE_ROOT_UNAVAILABLE`, exit 1, no `server.json`; skipped with a reason under root |
| corrupt backup | flip one byte of the backed-up `state.db` (same length) | `restore --check` → exit 1, `BACKUP_CORRUPT`; plain `restore` → same, **state root untouched** |
| empty state root | `backup` on a root with no database | exit 1, `BACKUP_EMPTY_STATE` |
| backup destination inside the state root | `backup --out <root>/x` | exit 1, `BACKUP_INSIDE_STATE_ROOT` |

## 7. Acceptance → evidence map

`scripts/accept_q05.py` prints one `CHECK ✓/✗ <id>` line per row and exits non-zero if any fails;
`scripts/evidence.py q05` runs it by declaration (C07: cite the digest, paste no counts).

| # | Acceptance (task-64) | CHECK id / test |
|---|---|---|
| 1 | clean wheel install, `--version`, `serve` + page, `doctor` | `CHECK install`, `CHECK version-cli`, `CHECK serve-page`, `CHECK doctor` |
| 2 | wheel manifest audit (present/absent) | `CHECK manifest` + `tests/test_q05_packaging.py` (same rules, computed independently of the harness) |
| 3 | version coherence | `CHECK version-cli` + `tests/test_q05_version.py` |
| 4 | upgrade matrix v7/v8/v9 → v10 | `CHECK upgrade-v7`, `CHECK upgrade-v8`, `CHECK upgrade-v9`, `CHECK rollback-v9` |
| 5 | backup/restore round-trip with a token | `CHECK backup-restore` |
| 6 | fail-closed | `CHECK fail-home-file`, `CHECK fail-home-nested`, `CHECK fail-readonly`, `CHECK fail-corrupt-backup`, `CHECK fail-empty-backup`, `CHECK fail-backup-inside` |
| — | the `uvx` runner path | `CHECK uvx-runner` (SKIP when the index is unreachable — D10) |

The evidence declaration lives in `scripts/evidence/q05.toml` (two commands: the harness and the
pytest half), so the spec cites one command instead of pasting counts (C07):

```text
$ uv run python scripts/evidence.py q05
digest sha256:022d12540422bbd5 · commands 2 · failed 0
```

## 8. Decisions

- **D1** one number, two facts, everything else a slot (§1). A bump is a two-line change plus
  whatever the slot test catches — and the slot test is the thing that makes "bump cannot half-land"
  true rather than aspirational.
- **D2** `postel-studio --version` is **added** (the `version` subcommand stays). A release artefact
  is probed by version-checking tools and by humans typing the conventional flag; exit code 2 from
  argparse on `--version` would look like a broken install. Same output, same exit code, and it must
  not import fastapi/uvicorn (the existing function-local-import discipline).
- **D3** the acceptance script `tools/acceptance/u07_settings.mjs` stops comparing against a literal
  version and compares against the page's own `<meta name="postel-version">`. **One line**, in U09's
  file: without it, every future version bump silently breaks a browser acceptance script, which is
  the same class of bug as the footer literal. Flagged in the PR body; a rebase is expected.
- **D4** the manifest audit derives R1 from the source tree instead of listing modules by hand: a
  hand-written list cannot fail when a **new** subpackage is left out, which is the bug the rule
  exists to catch.
- **D5** "install the previous release and upgrade" is proven with the **shipped migration chain**
  on a real file, not by downloading 0.2.0 (the harness must run offline and with no credentials,
  like every other acceptance script here). What that loses is stated in §9.
- **D6** the token round-trip ends at `git_credential()`, not at the account row: D05's whole point
  is that a backup carries no secret, so the only honest claim is "the secret you kept still
  decrypts and is still the credential the sync path hands git".
- **D7** fail-closed cases are run against the **installed wheel**, not `main()` in-process: the
  failure a user meets is the CLI's, including its exit code.
- **D8** the "no stale version" scan is a test with an explicit allowlist of **historical** mentions
  (slice specs, the prototype HTML, release notes) — a blanket "no old version anywhere" rule would
  fail on history, and silencing it with a substring search would make it vacuous.
- **D9** a state root that cannot be created is a **named** refusal, not a traceback:
  `STATE_ROOT_UNAVAILABLE` (exit 1) is caught in the CLI layer (`__init__.py`, `OSError` only —
  other exceptions must keep their stack, they are bugs, not environments) and added to the
  process-boot error table in [07 §1.3](../07-api-contract.md#13-错误码). It is a CLI code, not a
  protocol frame error, so no `errors` map changes.
- **D10** the `uvx` runner is exercised **only** when the package index (or a warm cache) can
  resolve the tool environment; under `scripts/evidence.py` the resolver is pinned offline, so the
  check reports `CHECK SKIP` with the resolver's own words rather than a pass it did not earn. The
  fresh-venv install above is the claim that does not depend on a network.

## 9. What this slice does not prove (stated, not hidden)

- **That PyPI serves 0.3.0.** Tagging and publishing are irreversible external actions; `publish.yml`
  is tag-triggered and stays a human step (S20's ruling, unchanged).
- **An upgrade from the *published* 0.2.0 artefact.** §4 builds the old state root from the shipped
  historical migration code (§8 D5). What that cannot catch is a 0.2.0 **packaging** bug (e.g. a
  file 0.2.0 shipped but this tree does not); what it does catch is every schema/data question,
  because the statements are the same ones.
- **A restore onto a different machine.** The vault key is machine-bound (D05/05 §4); §5 restores on
  the same host, which is the case the guide documents as "expected to work".
- **Windows/macOS.** Everything here runs on the Linux CI target; path/permission behaviour (the
  `0500` case in particular) is Unix-shaped.
- **A state root that exists but is read-only for *file* writes.** The kernel re-perms its own state
  root (`0700`) and database (`0600`) on open — by design, so a bad `umask` cannot leak chats — which
  means `chmod` on an existing root is not a faithful way to simulate "read-only" as the owning
  user. §6 therefore tests the read-only case where it is real: creating the root at all.
- **`uvx --from postel-studio`.** Requires the network and the published package (§3, D5).

## 10. Open items

| # | Item | Owner | Why not here |
|---|---|---|---|
| Q05-U1 | `postel-studio --version` also printing the schema version it speaks (`0.3.0 (schema v10)`) | next release slice | changes a one-line machine-readable output other tools may parse; not needed to make the release provable |
| Q05-U2 | a `dist/*.whl` smoke on **every** PR (currently only CI's build step + this slice's harness) | CI | Q05 proves the artefact; wiring it into PR CI is a cost decision for the maintainer |
| Q05-U3 | an **in-place** `uv tool upgrade` transcript (vs the fresh-venv install proven here) | docs | `uv tool` state is machine-specific; the upgrade path that matters (schema migration) is §4 and is proven |