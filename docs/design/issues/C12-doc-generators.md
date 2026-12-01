# C12 · The docs gate gets its generator

- **Type** chore (process / infrastructure) · **Size** L · **Branch** `feat/c12-docgen` ·
  **Depends on** [C07](C07-gate-and-evidence.md) (the evidence digest this spec reuses).
- **Write scope**: `scripts/docfix.py` (new), `scripts/spec.py` (new), `scripts/gate-docs.py`
  (one new accepted form), `scripts/evidence.py` (reused, not changed), `CONTRIBUTING.md`,
  `tests/test_docfix.py` + `tests/test_spec.py` (new; the scripts need their own contract tests or
  they are the one thing in this slice nobody checks), `docs/codemap/.refs.json` (the seeded
  sidecar) and the **generated output** of `docfix tables` on this branch, plus `docs/design/issues/C12-*`
  and the three migrated specs. **No** `src/` change, no new error code, no dependency.
- **User path**: no runtime behaviour changes. The reader of `docs/codemap/` gets numbers that are
  regenerated instead of retyped — so the map stops lying between slices, and the next agent stops
  spending a slice on renumbering.

## 1. Symptom (measured on `origin/main` = `6da3fd4e0`)

`scripts/gate-docs.py` verifies six classes of fact. Three of them are **derived from source** —
nobody can author them, yet nothing produced them:

| derived fact | producer today | measured size | verifier |
|---|---|---|---|
| inline `` `file.py:NNN` `` refs | a human, by hand | **197** refs in 15 docs, 12 of them ranges, 50 distinct target files | `check_inline_refs` (lands on a non-empty, non-punctuation line) |
| `03-modules/README.md` line counts | a human, by hand | **105** rows | `check_module_table` |
| module-page symbol tables | a human, by hand | **1,634** rows across 42 pages | `check_module_symbol_tables` (the symbol must appear on the cited line) |

The consequence is not theoretical. Every `src/` edit that moves a symbol invalidates the derivation,
and the only repair today is a human re-reading the diff and retyping digits:

```text
# git log -300, classified by changed paths + subject
docs-only commits ....................... 135
  refresh/renumber/evidence-shaped ....... 58
  genuine content (specs, pitfalls, …) ... 77
```

Those 58 commits change no product behaviour. They exist because the numbers were **authored** while
being **derived**; the same slice that added the code has to re-paste the numbers. And the gate can
only check what it is given: it can prove `gateway.py:604` lands on a real line, **not** that the
line is the one the sentence is about. A renumber pass that fixes 76 of 77 refs still passes as long
as the 77th lands somewhere non-empty.

The second half of the problem is the same shape in the design specs: gate/pytest tails are pasted
into specs (09 §3.4), so every rebase invalidates them (C07 built `scripts/evidence.py` for the
counts, but **nothing writes the block**, so agents still paste by hand — and the three specs
migrated here still carry hand-pasted numbers).

**What this slice is not:** a repo-wide conversion. U09 and C11 are editing `docs/` concurrently, so
the tools ship proven on a scratch copy and the lead runs the one-shot conversion once, after those
branches land (§10).

## 2. The contract: what is generated, what stays authored

| fact | owner | write path | can a human edit it? |
|---|---|---|---|
| line number of an existing inline ref | generator | `docfix refs` (from `.refs.json`) | no — it is overwritten |
| symbol-first refs `` `file.py::symbol` `` | author | hand | **yes** — that is the new way to write one |
| expanded refs `` `file.py:NNN::symbol` `` | generator | `docfix refs --expand` | no (the digit is output) |
| `03-modules/README.md` 行数 column | generator | `docfix tables` | no |
| module-page symbol table 行 column + row order | generator | `docfix tables` | no (the number); prose columns stay authored |
| a symbol table **row** (which symbols are worth listing, why, who uses it) | author | hand | yes |
| decisions, rejected alternatives, red-before output, open questions | author | hand | yes — and only a human can |
| the evidence block in a spec (`<!-- evidence:begin -->`) | generator | `spec.py render` | no |

The dividing line is deliberately narrow: **the generator owns what a machine can derive from the
tree; the author owns what requires a judgement about the product.** §8 lists what is intentionally
left alone.

## 3. Decisions

> **D1 — a sidecar mapping, not a smarter heuristic at rewrite time.** `docfix refs` cannot invent
> the anchor for an arbitrary `file.py:NNN`: the gate only checks that the line exists, so the
> intended line is unknowable from the doc alone. `docfix seed` resolves each ref **once**, on a tree
> where the numbers are still correct (the gate is green), and records *what the line belonged to* in
> `docs/codemap/.refs.json`. `refs` then only re-resolves from the sidecar. Guessing at rewrite time
> would silently mis-point refs — the exact failure the gate cannot catch.

> **D2 — the recorded anchor is a symbol plus intra-symbol offset plus the line text, and identity is
> a fingerprint of the doc line.** For a ref inside a top-level binding: `symbol`, `offset`
> (`N - start_line`), and `anchor` (the exact stripped source line). "Top-level binding" includes
> **module-level assignments**, not only def/class: `web/assets.py`'s whole page is a 15k-line
> module-level string, and the refs into it can only be anchored on that assignment (the line
> `} else {` occurs 45 times inside it). Resolution prefers a unique `anchor` match **inside the
> binding's AST span** (so an insertion *inside* the function is survived too), falls back to
> `start_line + offset` inside the span, and **fails loudly** if neither lands — it never moves a ref
> to a line it cannot justify. For a ref outside any binding with a unique line text: a text anchor;
> for a blank line whose text cannot be an anchor: the nearest definition above/below plus its
> offset, or a loud failure. Identity in the sidecar is
> `(doc, fingerprint of the doc line with all refs masked, ordinal within that line)`: adding or
> deleting refs elsewhere in a doc cannot corrupt another ref's mapping, while **editing a line that
> contains refs** is detected and reported as "re-seed", never silently applied.

> **D3 — symbol-first refs are the authoring format; digits are output.** New references are written
> `` `path.py::symbol` `` (`gate-docs.py` resolves them through the AST — no line number at all).
> `docfix refs --expand` may append the definition line as `` `path.py:NNN::symbol` `` for human
> navigation; the gate verifies that `NNN` **is** the symbol's definition line, so the expanded form
> cannot drift either. Documented in `CONTRIBUTING.md`: *new references use `::symbol`; line numbers
> are generated output, never hand-edited.*

> **D4 — `docfix tables` regenerates only the cells it can derive, and sorts by line.** The 行数
> column of the module index (and of the page-level 文件 tables, same fact class) comes from the real
> file length; a symbol table's 行 column comes from the AST, and rows are stably sorted by that
> number. Prose columns (做什么 / 谁在用 / 一句话) are **never** rewritten; rows whose symbol is not
> a top-level AST binding (a method, a DOM id, a curated alias) keep their claimed line and are
> reported, not deleted; AST symbols that are not listed are reported (they are a curation question,
> not a generated cell). Every rewrite is a no-op the second time.

> **D5 — `spec.py render` owns exactly the marker block and reads every number from a command.** The
> evidence digest comes from `scripts/evidence.py` when `scripts/evidence/<slice>.toml` exists (absent
> → said so, never invented); the log/diffstat come from `git`; the reverse-injection count is read
> from `tests/test_reverse_checks.py`; the acceptance checklist count is read from
> `tools/acceptance/u00_coverage.mjs` when that file exists. Text outside
> `<!-- evidence:begin -->` / `<!-- evidence:end -->` is untouched byte-for-byte, and two runs on the
> same tree produce identical bytes.

> **D6 — no repo-wide conversion in this PR.** `docfix seed` and the conversion of 197 refs are
> **one** command the lead runs on the final tree (§10). Running it here would (a) rewrite 15 files
> that U09/C11 are also editing, and (b) make every later rebase of those branches a conflict. This
> branch ships the tools, the seeded sidecar for the docs **it** writes, and the proof.

### Rejected alternatives

| option | why not |
|---|---|
| Have the gate auto-fix refs when they miss | the gate has no anchor information; its only option is "leave it", i.e. guess |
| Rewrite line refs to `#L` links in the source repo | a doc link to source is a network fetch in review and a broken link after a rename; the codemap is read offline |
| Store a full copy of each referenced line / file snapshot in the sidecar | the sidecar becomes a second source tree that itself rots; the AST span + text anchor is the smallest identity that survives edits |
| Re-derive the line by "nearest symbol of the same name" at rewrite time | that is the guess D1 rejects — it silently picks the *first* match |
| Generate symbol-table rows for every AST symbol | 做什么 / 谁在用 are prose; a generated table of 3,000 rows would be a worse map than a curated 1,634 |
| Parse the evidence block back out of the spec (or keep a second copy) | two sources of truth for one digest; the block is rendered from the tree every time |
| Make `docfix` part of `check.sh fast` | it would rewrite the tree inside a gate. `docfix check` delegates to the gate; the generator is run explicitly, per 09 §3.4 |

## 4. `scripts/docfix.py` — the generator

```bash
uv run python scripts/docfix.py seed      # one pass: resolve every ref, write .refs.json
uv run python scripts/docfix.py refs      # re-resolve from the sidecar, rewrite digits in place
uv run python scripts/docfix.py refs --expand   # also expand `path.py::symbol` → `path.py:NNN::symbol`
uv run python scripts/docfix.py refs --check    # report drift without writing (exit 1 if it would change)
uv run python scripts/docfix.py tables    # regenerate 行数 cells + symbol-table 行 columns, sorted by line
uv run python scripts/docfix.py tables --check  # same, report-only
uv run python scripts/docfix.py check     # delegate to scripts/gate-docs.py (one verification path)
```

Exit codes: `0` = nothing to do / everything resolved; `1` = an unresolvable ref or a failed
rewrite (each one printed with the doc path **and** the symbol); `2` = usage error.

**Sidecar** (`docs/codemap/.refs.json`, committed — it is the mapping, not a cache):

```json
{
  "version": 1,
  "generator": "scripts/docfix.py",
  "entries": [
    {
      "doc": "docs/codemap/01-overview.md",
      "doc_line": 160,
      "in_line": 0,
      "fingerprint": "| `TICKET_TTL_SECONDS` | 60.0 | `gateway.py:«N»` | 一次性握手票有效期 |",
      "target": "src/postel_studio/api/gateway.py",
      "ref": "`gateway.py:45`",
      "kind": "enclosing",
      "symbol": "TICKET_TTL_SECONDS",
      "offset": 0,
      "anchor": "TICKET_TTL_SECONDS: Final = 60.0",
      "anchor_shift": 0,
      "span": 0,
      "last_line": 45
    }
  ]
}
```

`kind: "text"` entries carry no `symbol`/`offset`: `anchor` is the exact stripped line and the only
resolution path; `kind: "offset"` carries only the symbol and offset (no usable line text);
`kind: "skip"` is an ambiguous target, recorded but never rewritten. `last_line` is the line the
generator last wrote (diagnostics and "is the tree converted?", never an input).

Algorithm (identical for `seed` and `refs`; the only difference is where the anchor comes from):

1. Parse each resolved target with `ast`, collecting **top-level** `def`/`async def`/`class` spans
   and module-level `Assign`/`AnnAssign` bindings. Parse failures are a hard error, not a skip.
2. For a line `N`: find the top-level binding whose span contains `N` (spans are disjoint at top
   level, so this is unambiguous). Record `symbol`, `offset = N - node.lineno`,
   `anchor = source[N-1].strip()` — or, for a range whose first line is blank, the first usable
   line inside the range plus `anchor_shift` (how far the anchor sits from the ref's start).
3. Otherwise, if the line text is unique in the file: a text anchor (`kind: "text"`). Otherwise the
   nearest definition above/below plus the offset (`kind: "offset"`), or a loud failure.
4. Ambiguous targets (two files with the same name) become `kind: "skip"` — recorded so `refs`
   recognises them, never rewritten (the gate skips them too).
5. `refs`: resolve an entry to `(target, line)` — unique `anchor` inside the binding span, else
   `start + offset` if it is still inside the span, else **fail** with
   `doc:line → ref → symbol`. Text entries: the anchor must occur **exactly once** in the file.
6. Rewrite only the digits of the matched ref (for `NNN-MMM` ranges, keep the span length); write
   the file only if the bytes changed; print `unchanged` / `N 处更新`.

## 5. `scripts/gate-docs.py` — symbol-first is a first-class form

`INLINE_REF` today accepts one shape. It now accepts three, verified with the same one path:

| form | example | verified by |
|---|---|---|
| line ref (legacy, sidecar-generated) | `` `api/gateway.py:604` `` | file resolves, line in range, lands on a non-empty non-punctuation line (unchanged) |
| symbol-first (authoring format) | `` `api/gateway.py::TicketRegistry.issue` `` | AST: the symbol resolves (qualified names walk class bodies; a bare name is looked up at top level and in class bodies) |
| expanded (generated for navigation) | `` `api/gateway.py:65::TicketRegistry.issue` `` | the symbol resolves **and** `65` is its definition line |

**Lenient on purpose.** `path.py::name` already has a de-facto meaning in this repo: pytest node ids
(`tests/test_bind.py::test_x`) and method names (`` `remote/fake.py::post_comment` ``). A `::` ref
that resolves is verified; one that does not is **skipped and counted**, never failed — hard-failing
them would turn 600+ correct existing references red, and a gate that cries wolf gets bypassed (the
same boundary the module docstring already draws for ambiguity). The loud failure lives in
`docfix refs`, where a line ref's recorded symbol is missing (proof 3 below).

The existing low-false-positive boundaries are kept: ambiguity is skipped and counted, never failed
(the docstring's "刻意不检查的东西" section is extended, not rewritten).

## 6. `scripts/spec.py` — the spec harness

```bash
uv run python scripts/spec.py new C13 "title of the next chore"   # scaffold docs/design/issues/C13-title-of-the-next-chore.md
uv run python scripts/spec.py render C13                            # fill only between the evidence markers
```

`new` refuses an ID that already exists (any `docs/design/issues/<ID>-*.md` or `<ID>.md`) and writes
the mandatory sections: header block, §1 symptom, §2 decisions table, §3 acceptance → test mapping,
§4 boundary matrix, §5 red-before block, §6 evidence block (markers included), §7 not done. The
scaffold is a **shape**, not an answer: every section is a placeholder that the author fills.

`render` writes, between the markers:

```text
$ uv run python scripts/evidence.py c13
evidence · c13 — …            (or "no registry: scripts/evidence/c13.toml")
digest sha256:<16> · commands N · failed M
$ git log --oneline origin/main..HEAD
<hash> <subject>
…
$ git diff --stat origin/main...HEAD
 N files changed, … insertions(+), … deletions(-)
checklist: <n>/<m> ✓ from tools/acceptance/u00_coverage.mjs   (or: not present)
reverse-injection: <n> entries in tests/test_reverse_checks.py
```

and nothing else — no text outside the markers is read or written.

## 7. Proof (three ways, measured)

Each proof is a real run of the scripts against a **scratch copy** (`cp -a docs src scripts tests
CONTRIBUTING.md README.md README.zh.md NOTICE LICENSE tools /tmp/…` plus `--root`), so the worktree
itself is untouched. The commands are in §10.

| # | what was done | result |
|---|---|---|
| 1 | `docfix refs` on the unchanged tree | `docfix refs：没有漂移` — **zero files** changed (`git status` clean), and a second run is identical |
| 2 | 40 lines inserted at the top of `gitops/repo.py`, then `docfix refs` | `2 条引用更新（2 个文档）`: `repo.py:398 → repo.py:438` and `gitops/repo.py:38 → gitops/repo.py:78` — exactly +40 |
| 2b | the same scratch tree, `docfix refs` alone | the docs gate is **still red**: `行数过期：…repo.py 表里写 935，实际 975` and 40 symbol-table rows out of date — the two halves of the generator are both load-bearing |
| 2c | then `docfix tables` | 19 docs regenerated; `gate-docs.py` prints `✅ 文档门禁通过` **with no hand edit** |
| 3 | `DIFF_MAX_BYTES` renamed to `DIFF_CEILING_BYTES`, then `docfix refs` | exit 1, `FAIL docs/codemap/06-pitfalls.md：符号 \`DIFF_MAX_BYTES\` 在 src/postel_studio/gitops/repo.py 里已经不存在（被改名或删除）——先确认新名字，再跑 seed`; **no file written** |

Plus the two generator classes' own idempotency, covered by `tests/test_docfix.py` and
`tests/test_spec.py` (second run = `0 个文档更新` / `没有变化`), and the seed census on this tree:
**200 refs → 190 symbol anchors / 9 text anchors / 1 ambiguous skip** (`docs/codemap/.refs.json`).

## 8. Deliberately not automated

The 77 genuine docs-only commits of the last 300 are the part of this map that **should** stay
manual, and the generator must not grow into them:

- **decisions and rejected alternatives** — a choice and its counterfactual are judgement; rendering
  them from the tree would produce a plausible-looking history nobody wrote;
- **red-before blocks** — 09 §3.4's exception: the failing output is the evidence of a bug that was
  fixed, and cannot be regenerated after the fix;
- **which symbols are worth listing** in a module page, and their "做什么 / 谁在用" prose;
- **pitfall entries** (06-pitfalls) — a pitfall is a story with a cost, not a derivable cell;
- **anything requiring a network** — same boundary C07 drew for `evidence.py`.

`docfix check` also deliberately does **not** run `docfix refs`: a gate that edits the tree is not a
gate. The boundary is visible in `check.sh` — `docfix check` *is* `gate-docs.py` and nothing else.

## 9. Evidence (rendered, never pasted)

The block below is written by `python scripts/spec.py render C12` — digest from
`scripts/evidence/c12.toml` (`tests/test_docfix.py`, `tests/test_spec.py`, `tests/test_gate_docs.py`,
then the docs gate), plus this slice's commit range and diffstat. Do not hand-edit it.

<!-- evidence:begin -->
<!-- 由 `python scripts/spec.py render C12 --base origin/main --head HEAD` 生成；不要手改（09 §3.4）。 -->
```text
$ uv run python scripts/evidence.py c12
[1/2] generator-contract — PASS
      47 passed in <t>
[2/2] docs-gate — PASS
      ✅ 文档门禁通过
digest sha256:69743585ca4fb007 · commands 2 · failed 0

$ git log --oneline origin/main..HEAD
f099b8a17 feat(docs): spec.py (new/render) + migrate three specs to the rendered evidence block
6b111aeab feat(docs): docfix generator (seed/refs/tables/check) + symbol-first refs in the gate
18e6a81aa docs(c12): spec for the doc generators — measured problem, contract, boundaries

$ git diff --stat origin/main...HEAD
CONTRIBUTING.md                               |   42 +-
 docs/codemap/.refs.json                       | 3006 +++++++++++++++++++++++++++++++++++++++++++++
 docs/codemap/03-modules/domain.md             |   14 +-
 docs/codemap/03-modules/github.md             |   12 +-
 docs/codemap/03-modules/gitops.md             |   10 +-
 docs/codemap/03-modules/integration.md        |   24 +-
 docs/codemap/03-modules/markers.md            |    2 +-
 docs/codemap/03-modules/protocol.md           |   28 +-
 docs/codemap/03-modules/repo-rpc.md           |    6 +-
 docs/codemap/03-modules/repo-service.md       |   12 +-
 docs/codemap/03-modules/runtime.md            |    8 +-
 docs/codemap/03-modules/scheduler.md          |    2 +-
 docs/codemap/03-modules/security.md           |    4 +-
 docs/codemap/03-modules/submissions.md        |   34 +-
 docs/codemap/03-modules/sync.md               |    6 +-
 docs/codemap/03-modules/workstreams.md        |   22 +-
 docs/codemap/03-modules/worktree-provider.md  |   14 +-
 docs/codemap/03-modules/worktree-service.md   |    6 +-
 docs/design/issues/C09-test-races.md          |   24 +-
 docs/design/issues/C12-doc-generators.md      |  362 ++++++
 docs/design/issues/Q03-performance.md         |   52 +-
 docs/design/issues/V08-comment-idempotency.md |   70 +-
 scripts/docfix.py                             | 1120 +++++++++++++++++
 scripts/evidence/c12.toml                     |   23 +
 scripts/gate-docs.py                          |  123 +-
 scripts/spec.py                               |  359 ++++++
 tests/test_docfix.py                          |  265 ++++
 tests/test_gate_docs.py                       |   57 +
 tests/test_spec.py                            |  227 ++++
 29 files changed, 5793 insertions(+), 141 deletions(-)
checklist: 8/8 ✓ from tools/acceptance/u00_coverage.mjs（exit 0）
reverse-injection: 183 entries in tests/test_reverse_checks.py
```
<!-- evidence:end -->

## 10. What the lead runs at the end (one command, on the final tree)

```bash
uv run python scripts/docfix.py seed     # re-seed on the converged tree (lossless: the gate is green)
uv run python scripts/docfix.py refs     # rewrite all 197 refs; second run is a no-op
uv run python scripts/docfix.py tables   # line counts + symbol-table 行 cells
bash scripts/check.sh docs               # must be green
```

Run it **after** U09/C11 land, never before: `seed` reads today's digits, so it must run on a tree
whose docs gate is green (`docfix check` proves that first). The conversion commit is
`chore(docs): run docfix on the converged tree` and its diff should contain **only** digits and row
order — if it contains prose, something is wrong.

## 11. Acceptance → test mapping

| # | Acceptance criterion | Test / command |
|---|---|---|
| 1 | `docfix seed` writes a lossless sidecar (every ref resolves) | `tests/test_docfix.py::test_seed_resolves_every_ref_in_a_fixture_tree`; real tree: `docfix seed` → §8 |
| 2 | `docfix refs` is idempotent and a no-op on an unchanged tree | `tests/test_docfix.py::test_refs_is_a_no_op_on_an_unchanged_tree` |
| 3 | a 40-line insertion above a referenced function is recovered with no hand edit | `tests/test_docfix.py::test_refs_recovers_from_a_forty_line_insertion` (+ real scratch copy, §8) |
| 4 | a renamed symbol fails loudly, naming doc path and symbol | `tests/test_docfix.py::test_refs_fails_loudly_when_the_symbol_is_renamed` |
| 5 | a ref it cannot resolve never guesses (and `seed` refuses a red tree) | `tests/test_docfix.py::test_refs_fails_loudly_when_the_symbol_is_renamed`, `::test_seed_refuses_a_tree_whose_gate_is_red` |
| 6 | `docfix tables` regenerates 行数 cells and 行 columns, leaves prose alone | `tests/test_docfix.py::test_tables_rewrites_only_the_line_cells` |
| 7 | `docfix tables` twice is byte-identical | `tests/test_docfix.py::test_tables_is_idempotent` |
| 8 | `docfix check` delegates to `gate-docs.py` | `tests/test_docfix.py::test_check_delegates_to_the_docs_gate` |
| 9 | the gate accepts `::symbol` and expanded `:NNN::symbol`, rejects a wrong line | `tests/test_gate_docs.py::test_symbol_first_ref_resolves_through_the_ast`, `::test_expanded_symbol_ref_with_a_wrong_line_is_reported`, `::test_symbol_first_ref_that_does_not_resolve_is_skipped`, `::test_symbol_first_ref_to_an_ambiguous_file_is_skipped` |
| 10 | `spec.py new` scaffolds all mandatory sections and refuses an existing ID | `tests/test_spec.py::test_new_scaffolds_the_mandatory_sections`, `::test_new_needs_a_slug_for_a_non_ascii_title` |
| 11 | `spec.py render` fills only between the markers and is byte-identical twice | `tests/test_spec.py::test_render_is_idempotent_and_touches_only_the_block` |
| 12 | the digest is read from `evidence.py`, absent registry is stated not invented | `tests/test_spec.py::test_render_states_a_missing_registry`, `::test_render_reports_a_failing_evidence_command` |
| 12b | `render --check` reports drift without writing; no markers = structural error | `tests/test_spec.py::test_render_check_reports_drift_without_writing`, `::test_render_refuses_a_spec_without_markers` |
| 13 | three existing specs carry a rendered block | this spec's PR diff (`Q03`, `V08`, `C09`) + `bash scripts/check.sh docs` |
| 14 | `bash scripts/check.sh fast` while iterating, `all` once at the end | run log in the PR body |
| 15 | no new dependency | `pyproject.toml` unchanged (`ast` / `json` / `subprocess` are stdlib) |
| 16 | the generators' own contract is re-runnable as evidence | `uv run python scripts/evidence.py c12` (§9) |

## 12. Boundary matrix (what this slice does not touch)

| area | boundary |
|---|---|
| `src/` | untouched — the generator is stdlib-only and reads the tree |
| `pyproject.toml` / `uv.lock` | untouched — no new dependency |
| `check.sh` / CI | untouched — `docfix check` is a documented command, not a new gate |
| `docs/codemap/` prose | only generated cells; no page is rewritten, added or deleted |
| 197 refs outside this branch's own docs | **not converted here** (D6) — the lead runs it once |
| `.refs.json` | seeded on this branch; the final conversion re-seeds it (it is a mapping, so it must match the tree it was seeded on) |

## 13. Not done / open questions

- **`docfix seed` trusts the tree.** It is lossless only when the docs gate is already green; it
  refuses (exit 1, no sidecar) when a ref's target is missing or its line is out of range, and warns
  about anchors on blank/punctuation lines. Run `docfix check` first.
- **Anchor granularity is the top-level binding.** A ref inside a class anchors on the class plus an
  offset/text anchor, so an insertion *between two methods* shifts the offset; the recorded line text
  rescues it only while that text is unchanged. Splitting to nested (qualified) spans is a follow-up —
  it needs `qualname` stability, which Python does not give across renames. (Symbol-first refs *do*
  resolve qualified names: `path.py::Class.method`.)
- **`docfix tables` does not add rows.** 1,018 top-level symbols are not listed in the module pages'
  tables today; that is a curation decision, reported by the tool, never auto-filled (§8). 163 table
  rows name things that are not top-level AST bindings (methods, aliases, DOM ids) — they keep their
  claimed line and are reported too.
- **`::` refs are verified leniently.** 673 resolve through the AST and are checked; 25 do not and are
  skipped (pytest node ids whose test was renamed, bare names of methods in other classes). The gate
  cannot fail them without turning 600+ correct references red — the loud failure is in `docfix refs`,
  where a *line* ref's recorded symbol is missing.
- **The sidecar is seeded on this branch but the refs are converted later (D6).** Until then,
  `docfix refs` on a tree whose docs were not seeded (or were edited on a line containing refs)
  reports them as unmapped rather than rewriting them — the safe failure. `seed` fixes it in one pass.
- **`spec.py render` needs git and a registry.** It reads `<base>..<head>`; in a detached/temp checkout
  pass `--base`/`--head`, and in a non-git directory it prints the failure instead of inventing a log.
  The three migrated specs pin the range to their own history (`--head` at the slice's last commit), so
  their blocks still describe the slice rather than whatever came after it.
- **The rendered block is a snapshot of the tree it was rendered on.** After a rebase it is stale by
  construction; re-run `spec.py render <ID>` (that is the whole point — it is one command, and the
  diff can only be inside the markers).
