# C06 · Split the append-only shared files

- **Type** chore (process / infrastructure) · **Size** M · **Branch**
  `chore/c06-split-append-only` · **Depends on** nothing.
- **Write scope**: `tests/reverse_checks/**` (new package), `tests/test_reverse_checks.py`
  (runner only), `tests/test_c06_assemblies.py` (new), `docs/codemap/06-pitfalls.md` (index)
  + `docs/codemap/06-pitfalls/**` (new pages), `scripts/gate-layers.py` + `scripts/layer_tables/**`
  (new package), `docs/codemap/` link fixes, this spec. **No** `src/` change, **no** test content
  or test count change, **no** `src/postel_studio/web/**` (C13 owns it right now).
- **Found by**: the M5 plan (`M5-release.md` §1). Three files are appended to by nearly every
  slice, so every pair of in-flight PRs conflicts. Their commit counts are the evidence.

**User path**: no user-visible change. The people (and agents) shipping the next slice get a
merge-conflict margin instead of a serialised queue behind three files.

## 1. Contention, re-measured on `origin/main` = `f16d8bb7a` (2026-12-05)

The plan's table was measured **2026-11-30** (`main = b69d4d4c1`). Re-measured before touching
anything, with `git log --oneline --no-merges -- <path> | wc -l`:

| File | Plan (11-30) | **Measured (12-05)** | Objects in it | What appends |
|---|---|---|---|---|
| `tests/test_reverse_checks.py` | 94 | **96** | `INJECTIONS` = **189**, `COMPOSITE_INJECTIONS` = **9**, 3,303 lines | every slice adds one injection to the big tuple |
| `docs/codemap/06-pitfalls.md` | 115 | **118** | 136 `### T…` headings, 41 `##` sections, 2,892 lines | every slice adds a `##` section at EOF |
| `scripts/gate-layers.py` | 44 | **45** | `LAYERS` = **131** registrations / 131 source modules | every new module adds a dict entry |

The direction is unchanged and slightly worse: +2 / +3 / +1 commits in five days, and every new
slice still appends at exactly the same place (EOF / end of the tuple / end of the dict).

## 2. Split scheme, and why this shape

### 2.1 `tests/test_reverse_checks.py` → `tests/reverse_checks/` + a thin runner

**Package, split by the slice family the injection belongs to.** The tuple is 189 entries long and
is ordered by *when* it was appended, not by what it tests; two PRs in different areas still fight
over the same last line. Families are the areas slices actually work in:

| Module | Slice families inside | Entries |
|---|---|---|
| `repo_domain.py` | S3 / S4 / S5 / S7 / S20, V01–V06 (repo, branches, diff, worktree, streams, submissions, integration, sync) | 42 |
| `web_ui.py` | S12, S18, U01a/b/c, U02, U03, U04, U07 (page/rail/chat/settings/insights) | 24 |
| `runtime.py` | A01, A02, R01–R08, S15, S17 (kernel seam, provider, loop, scheduler, context) | 33 |
| `remote.py` | G01, G02, G04, G05, G06, G07, C02 (PRP, credentials, markers, local adapter, cache) | 20 |
| `protocol.py` | D1/S3 methods, D04, D04b, D06, D07, C08, C11 (frames, caps, topics, serializers) | 18 |
| `storage_db.py` | D01–D05, C01 (schema v8–v10, backup, accounts, readiness) | 14 |
| `orchestration.py` | S10, S11, S13, C03, C04 (dispatch, candidates, review, leases, cancel) | 12 |
| `bot.py` | S6, S8 (lazy seeding, charter memory space, create constraints) | 10 |
| `misc.py` | `#38`, S19, C05, Q05 (debt, doctor/logging, URL userinfo, version) | 16 |

`tests/reverse_checks/__init__.py` concatenates `INJECTIONS` from the family modules and exposes
`INJECTION_FAMILIES` (`(name, tuple)` pairs) so the assembly test can assert
`len(INJECTIONS) == sum(len(part))` without parsing source. `tests/reverse_checks/common.py` holds
`_target_test()` and `_RUNTIME_VERSION_LITERAL` (both were defined at the top of the old file and
are used by entries in several families); the runner imports them from there.

**Why a package, not one file per slice:** a family module is one append point per *area*. Two
slices in different areas (the normal case) never touch the same file. Families are large enough
that a slice adding one case still edits one small file, not a 3,300-line one.

**What stays in `tests/test_reverse_checks.py`:** the harness itself — `patched_source`,
`_apply_patches` / `_restore_patches`, `_run_target_test`, `_assert_red_for_the_right_reason`, the
`test_injected_defect_turns_the_target_test_red[...]` parametrisation, `COMPOSITE_INJECTIONS`, and
the per-slice tuples that were *already* extracted (`U06`, `U05`, `Q02`, `V08`, `U10`, `U09`,
`D08`, `U11`, `U12`, `G08`, `U21a`). Those are one–six cases from a single slice; splitting them
would move lines without removing a conflict point, and they are deliberately left alone.

The runner's behaviour is unchanged: same list object type, same 189 ids (entry[4] ids are unique —
checked before and after), same target node ids. `test-injected-defect-turns-the-target-test-red`
keeps its exact id shape because the parametrisation stays in the same file.

### 2.2 `docs/codemap/06-pitfalls.md` → index + topic pages

The file is **topical, not chronological**: T numbers are non-monotonic (`T60` appears in 启动,
Bot/charter and 远端标记) and four numbers are *reused* by different entries (`T60`, `T63`, `T64`,
`T65`). A T-range split would therefore have to reorder 136 entries (and duplicate headings) to look
tidy — a bigger, riskier edit than the problem warrants, and it would destroy the topic grouping
readers navigate by.

So: **`06-pitfalls.md` becomes the index**, and the 41 `##` sections stay in file order, cut into
eight contiguous era pages at `##` boundaries. Each page keeps its headings verbatim, which is what
makes the anchors survive:

| Page | Sections | T numbers (unique) |
|---|---|---|
| `06-pitfalls/era-1-bootstrap.md` | 启动与退出 · 日志 · 前端 · 协议与帧 · 依赖与结构 · 测试 · 门禁 · 安全 | T1–T24, T39–T41, T60（28 条） |
| `06-pitfalls/era-2-repo-data.md` | 用户数据与子进程 · 审核退回 · 分支列表 · 差异视图 · Bot 与 charter | T25–T38, T42–T43, T60（17 条） |
| `06-pitfalls/era-3-orchestration.md` | 派活与编排 · 数据层 · 远端与凭据 · 远端兼容层 · 远端标记 | T44–T63（18 条） |
| `06-pitfalls/era-4-sessions.md` | 已知未决问题 · 会话与持久化 · 调度与运行 · 远端缓存 · 备份与恢复 | T61–T63, T65–T66（5 条） |
| `06-pitfalls/era-5-repo-domain.md` | 提交与评审 · 重启记账 · 集成 · 一条通用教训 · 文档与代码地图 | T64, T67–T72（7 条） |
| `06-pitfalls/era-6-ui.md` | 前端交互 · 并发与取消 · 前端主题与焦点陷阱 · 凭据出口 | T63–T65, T73–T83（14 条） |
| `06-pitfalls/era-7-gates.md` | 门禁与证据 · 帧 message 的脱敏 · 协议扩展 · 并发测试的闸门 · 仓库视图 · 并行测试 | T84–T99（16 条） |
| `06-pitfalls/era-8-parity.md` | 接线缺口 · U08 · U09（D29 对等门禁） | T100–T130（31 条） |

The index keeps the original intro, lists every page with its section names, and adds a
`T<n> → page` lookup table so a reader who remembers only `T73` can still jump. Every cross-file
link target is rewritten to the page that now owns the heading; the intra-page `[T108](#…)` link
follows its section. **No entry text is edited** — this is a move.

**Why eight pages, not 41:** one page per section would make the index the only stable file while
every appender still needs to pick the right micro-page; eight era pages split the append pressure
across roughly the same eras the slices ship in, and each is small enough to read in one go.

### 2.3 `scripts/gate-layers.py` → `scripts/layer_tables/` + assembly

The 1,137-line `LAYERS` literal is cut into data modules along the existing `# ---- L<n> ----`
markers: `l0.py` (the whole L0 block, including runtime / PRP / vault / markers / GitHub),
`l1.py`, `l2.py`, `l3.py` (including the D04 protocol block), `l4.py`, and `packages.py`
(the package entries). The shared forbidden-prefix tuples (`_RUNTIME_FORBIDDEN`,
`_PRP_PURE_FORBIDDEN`, …) move to `scripts/layer_tables/rules.py`; layer modules import them from
there, and `gate-layers.py` imports the layer dicts and merges them in the original order.

`gate-layers.py` keeps `imports_of` / `violations_for` / `run` / `main` unchanged. Because
`tests/test_runtime_purity.py` loads `scripts/gate-layers.py` with
`spec_from_file_location`, the sibling modules are loaded through a small `_load_sibling()`
helper (importlib + `Path(__file__)`, no reliance on `sys.path`), so both invocation modes work:
as `python scripts/gate-layers.py` and as an exec'd module. `LAYERS` is still a plain
`dict[str, tuple[str, ...]]`; there are no duplicate keys today (checked), so merging keeps the
exact set and values.

Behaviour invariant: the fast gate prints `131 个模块，131 条登记` before and after, and every
injected violation in `tests/test_gate_layers.py` still exits 1 with the same message shape.

## 3. Invariants (the part that is not negotiable)

Measured **before** the move, asserted **after** by `tests/test_c06_assemblies.py`:

| Invariant | Before |
|---|---|
| `len(INJECTIONS)` | **189** |
| duplicate injection ids | **0** (ids are entry[4], unique) |
| target node ids | unchanged set |
| `### T` headings in the pitfall pages | **136** |
| every `T\d+` anchor linked from other codemap docs resolves | **yes** (9 links, 1 T link) |
| `len(LAYERS)` | **131** |
| registered = modules under `src/postel_studio/` | **131 = 131** |
| `check.sh all` | **3109 passed** → 3109 + the new assembly tests |

The assembly test pins the *relations*, not the totals: it recomputes
`sum(len(family))` and the module count from disk, so a legitimately appended case keeps the test
green while a broken assembly (dropped module, duplicated entry, stale path) goes red.

## 4. Migration rule for the next slice that wants to append

1. **A reverse injection**: add the case to the family module that matches the slice's area
   (`repo_domain`, `web_ui`, `runtime`, `remote`, `protocol`, `storage_db`, `orchestration`,
   `bot`, `misc`). **Do not touch `tests/reverse_checks/__init__.py`** — it is assembly only.
   If the slice genuinely opens a new area, add a new family module **and** register it in
   `INJECTION_FAMILIES`; the assembly test will then include it.
2. **A pitfall**: add it to the era page whose sections match today's slice era (the newest is
   `era-8-parity.md`; a new era is a new page + one row in the index). Update the index table if
   the page's T range changes. Never renumber or rename an existing `### T…` heading.
3. **A layer entry**: add it to the data module for its layer (`l0`…`l4`, or `packages` for an
   `__init__.py`). Do not edit `gate-layers.py`'s assembly block.

## 5. Verification

- `bash scripts/check.sh fast` while iterating; `check.sh all` once; `check.sh layers` and
  `check.sh docs` after every move (both gates read paths that move here).
- Before/after evidence (same commands, recorded in the PR body):
  `uv run python -c "from tests.reverse_checks import INJECTIONS; print(len(INJECTIONS))"`,
  `grep -c '^### T' docs/codemap/06-pitfalls/*.md`,
  `uv run python -c "import runpy; ...; print(len(LAYERS))"` (the gate's own summary line).
- `git diff -M` must show the content as moves, not rewrites, for the pitfall pages and the
  `LAYERS` blocks.