# G07 · Adapter conformance suite + Gitee/GitCode seam

- **Milestone** M3 · **Depends on** G01, G02, G04, G05, G06 · **Lane** B / remote
- **User path**: nothing new is visible yet — this slice is the **gate that keeps the invisible part
  honest**. When a user binds a GitHub repository, a repository that exists only on this machine, or
  (later) a Gitee/GitCode repository, every platform goes through the same normalised PRP seam and the
  same conformance checks. A platform that cannot do something says so with a normalised error
  instead of silently faking success; a new platform is "done" when the same suite is green for it.
  The user-visible payoff lands in the slices that wire these adapters (V01, D04, U04): one set of
  behaviours, no per-platform surprises.

## 0. Spec-first ordering

This file is the **first commit** of branch `feat/g07-conformance` (09 §1.1), enforced by
`scripts/check-spec-first.py` (wave-1 slice prefixes `R/G/D/V/U/Q`). Executable evidence is pasted in
a follow-up `docs(g07):` commit **after** the numbers were actually produced (09 §3.4: never from
memory).

## Background

G01 froze the PRP seam (normalised types + `RemoteAdapter` + closed 7-kind error taxonomy + opaque
query-bound cursors + a deterministic fake adapter and its contract suite). G02/G04 built the GitHub
adapter against a real loopback fake server, G05 owns marker serialisation/parsing and G06 built the
first offline adapter (local git, read-only). What is still missing is the thing doc 15 §3.2 calls
the completion criterion for a PRP adapter:

> "Conformance suite: the fake adapter and GitHub adapter pass the same contract tests; a new adapter
> is done when it passes them."

Today each adapter has its **own** test file, each with its own wording of the same invariants. That
is how three implementations drift: they agree today only because a human read them side by side.
G07 turns the shared expectations into **one reusable runner** and runs it against every shipped
adapter, including the stateful GitHub adapter over real HTTP against the loopback server. The
second half of the slice is the seam for the platforms that are *not* implemented yet: Gitee and
GitCode are future PRP adapters (doc 17 §1), not new UI paths, and the contract a new adapter must
satisfy should be written down before someone writes one.

Explicitly out of scope: writing real Gitee/GitCode adapters, the UI, storage, MCP server wiring,
and any change to the PRP types/interface/error taxonomy.

## Acceptance criteria

1. **One runner, three adapters.** `tests/conformance/` exposes a reusable runner
   (`run_conformance(profile) -> ConformanceReport`) plus the descriptors (profiles) for the shipped
   adapters. `tests/test_conformance.py` runs it against **the fake adapter**, **the local git adapter
   on a real temporary repository**, and **the GitHub adapter against the real loopback fake GitHub
   server** (reads and, where the capability exists, writes). All three reports are green.
2. **The shared check set** (the 12 checks of D5) runs identically for every adapter:
   7-kind error normalisation, query-bound cursors (foreign and malformed → `conflict`), pagination
   (no repeats / no drops / deterministic), raw-body byte preservation (markers intact), capability
   gating (writes `forbidden` before any request when the capability is absent), write honesty
   (a declared capability must have an observable effect) and write idempotency by marker.
3. **Capability-aware, no false universal.** Unsupported operations are asserted *honestly* against
   each adapter's declared capabilities: absent capability → `forbidden`; platform without the object
   → empty page / `not_found`, never fabricated data. The documented exceptions are encoded as data:
   the local adapter is read-only (G06/17 §4.1) and the GitHub adapter has no `review` capability
   (G04/U31). A **deviation from the declared exception set fails the run** (unexpected skip *and*
   stale declaration are both failures), so the suite cannot quietly weaken with time.
4. **The runner is not decoration.** Deliberately broken adapter doubles — claims `comment` but never
   posts, mutates markers on the way out, raises a non-`RemoteError`, returns the wrong error kind,
   ignores the query a cursor was issued for, claims a capability it refuses — each fail the runner
   in a **named check** with a reason that names the lie (`tests/test_conformance.py`).
5. **A new-adapter seam doc** ([`21-prp-adapter-seam.md`](../21-prp-adapter-seam.md)) states what a
   Gitee/GitCode adapter must implement (12 reads + 3 writes, capabilities, closed error kinds,
   cursor contract, raw bodies/markers, write idempotency), what the conformance runner enforces
   check by check, and the steps to add one (design note only, no implementation).
6. **Additive protocol amendment**: doc 17 §4.2 records that the conformance suite is the acceptance
   gate and names its two documented exceptions; every original line of 17 is preserved.
7. `bash scripts/check.sh all` green; codemap updated (`remote.md` test table, codemap README coverage,
   `02-layers.md` note that the runner is a test-only module and does not add a layer edge);
   09 §2.1 reverse injections cover "runner detects a lying adapter" and "runner detects a
   marker-mutating adapter"; `tests/test_reverse_checks.py` keeps every existing entry (append-only).

## Rulings D1…D15 (frozen; implementers must not change them unilaterally)

### D1 The runner is test-level: `tests/conformance/`, not a shipped module

The runner exists to *verify* adapters, not to be called by the product. Putting it in `tests/`:

- keeps `src/postel_studio/remote/` the frozen seam (no new public module, no new layer registration,
  no wheel surface to keep compatible);
- lets the runner use the expensive fixtures the suite already owns (temporary git repositories,
  real loopback HTTP servers);
- makes it importable by a future adapter slice's own test file (`from tests.conformance import
  run_conformance, ...`) without shipping test code to users.

`scripts/gate-layers.py` is therefore **unchanged** (the write-scope note in the slice task allows a
registration "only if a new source module appears"; none does). The reverse-injection harness can
only patch `src/`, which is why D14's injections break the adapter under test rather than the runner.

### D2 The runner collects failures: `run_conformance` returns a report, never stops at the first

A runner that raises on the first divergence tells you one thing. A report tells you *which kinds* of
lie an adapter is capable of: "claims comment but never posts" must fail `write_honesty:post_comment`
while the cursor/pagination checks stay green. The report is frozen data:

| Field | Meaning |
|---|---|
| `adapter` | the profile name (`fake`, `local`, `github`, `lying-comment`, …) |
| `outcomes` | one `CheckOutcome(check, status, detail)` per registered check, in registry order |
| `failures` | `ConformanceFailure(check, detail)`; empty ⇒ conforming |
| `ok` | `failures == ()` |

`detail` on a failure is `"<ExceptionType>: <message>"` so an assertion names the violated rule, and a
skip's `detail` is the documented reason.

### D3 The adapter profile is the seam descriptor

One `AdapterProfile` (frozen dataclass) is everything the runner needs from a platform:

```text
name                  # stable label used in the report
make_adapter()        # fresh adapter, declared capabilities
make_gated_adapter()  # (adapter advertising gated_capabilities, request counter | None)
capabilities          # the capability set the adapter must declare (doc 17 §2)
gated_capabilities    # usually {read}: what the gated instance advertises
facts                 # ConformanceFacts: fixture identifiers/texts the checks compare against
object_support        # which of PR / issue / review / comment this platform really has
error_scenarios       # RemoteErrorKind → callable that must raise that kind
unreachable_kinds     # RemoteErrorKind → why this adapter can never produce it
expected_skips        # check name → why the skip is documented (see D4)
marker_idempotency    # True when retry-by-marker is part of the platform's write contract
read_back(adapter)    # how to observe a write: same instance (in-memory) or a fresh one (server)
```

`ConformanceFacts` also names a `write_number`: the object the write checks post to, chosen on a
thread with page-one headroom so a write-then-read does not depend on cache invalidation (see Q6).

A new adapter slice writes one profile and calls the same runner; it does not fork checks. Profile
validation is structural (D6/D10): the error-kind split must be total and disjoint, `expected_skips`
reasons must be non-empty, and the fixture commit list must be longer than one page (otherwise
pagination would be vacuously green).

### D4 Documented exceptions are data, and the runner polices them

The same suite must run for a read-only adapter and for one without `review`. That is encoded as:

- `capabilities` / `gated_capabilities` — what the adapter honestly advertises;
- `object_support` — whether a platform has PR/issue/review/comment objects at all (the local
  adapter has none: reads degrade to empty pages / `not_found`, 17 §4.1);
- `expected_skips` — the checks allowed *not* to run, with the reason.

After running, the runner compares the checks that actually skipped with `expected_skips`:

- an **unexpected skip** (a check silently did not run) is a failure — the suite must not weaken by
  accident;
- a **stale declaration** (a declared skip that did not happen) is a failure — the exception list
  must describe reality, not history.

This is how "local = read-only" and "GitHub lacks `review`" stay explicit instead of turning into a
false universal.

### D5 The shared check set

| # | Check id | Enforces |
|---|---|---|
| 1 | `capabilities` | declared set == profile; `read` always present; `get_repo().capabilities` agrees |
| 2 | `read_surface` | every read op returns normalised types; present objects exist; absent objects degrade honestly (empty page / `not_found`) |
| 3 | `error_normalisation` | each reachable kind → `RemoteError` of exactly that kind; app code from 07 §1.3; `retry_after` invariants; reachable ∪ unreachable = all 7 |
| 4 | `cursor_query_binding` | valid cursor accepted; same-op-different-query / cross-op / malformed cursor → `conflict` (never a silently different window) |
| 5 | `pagination` | full traversal: exact expected items and order, no repeats, no drops, deterministic across two adapters, non-last pages full |
| 6 | `raw_body_preservation` | read surface is byte-for-byte text: expected comment body (or repository README text when the platform has no comments), markers/fences/CRLF intact, no HTML escaping, `body == raw_body` |
| 7 | `raw_body_preservation:write` | a posted body is stored and returned byte-for-byte (skip when no `comment`) |
| 8 | `capability_gating` | declared adapter: each write whose capability is absent → `forbidden`; gated adapter: every write → `forbidden` **and zero requests** (counter where the adapter has a transport) |
| 9 | `write_honesty:post_comment` | a declared `comment` capability has an observable effect: the created comment is visible via `list_comments` with its raw body |
| 10 | `write_honesty:create_pull_request` | a declared `pull_request` capability has an observable effect: `get_pull_request` returns the created PR |
| 11 | `write_honesty:submit_review` | a declared `review` capability has an observable effect: `list_reviews` returns the submitted review |
| 12 | `write_idempotency:post_comment` | retry by marker returns the same comment, adds no duplicate, the first body wins |

Checks 7/9/10/11/12 are skipped (with a reason) when the capability/object is absent — that is the
only legal skip source, and `expected_skips` must match it exactly (D4).

### D6 Error normalisation is proven by scenario, and the split is total

The 7-kind taxonomy is closed (17 §3). No single adapter can produce all seven — the offline local
adapter cannot produce `auth`/`rate_limited`/`network` because it has no credentials and no remote —
so the profile maps each kind to either a reproducible scenario or a documented unreachable reason.
The runner asserts, for every one of the seven:

- reachable ⇒ invoking the scenario raises `RemoteError` whose `kind` is exactly that kind;
- unreachable ⇒ a non-empty reason exists (and the check reports it, so it is visible in the report);
- the two sets partition the taxonomy; nothing is left unaccounted for.

A raw `RuntimeError`, a wrong kind or a missing `retry_after` is a failure naming the check and the
offending kind. Scenarios build their own adapter so one failure cannot poison the next.

### D7 Cursor contract: opaque, query-bound, fail-closed

Checked concretely, not by inspecting the cursor's bytes:

1. the cursor returned by page 1 of `list_commits(ref)` is accepted by `list_commits(ref, cursor)` and
   yields the next page;
2. the same cursor passed to **the same op with different parameters** (`list_commits(other_ref)`)
   raises `conflict`;
3. the same cursor passed to a **different paginated op** (`list_issues(page=cursor)`) raises
   `conflict`;
4. a malformed cursor (`"not-a-cursor"`) raises `conflict`.

The reason is doc 17 §3/ G01 D8: a remote platform happily serves a different window for a stale
cursor, which is the worst silent failure in pagination. A cursor that ignores its query is a
conformance failure, not a style issue.

### D8 Pagination: exact traversal, deterministic, bounded

The runner walks `list_commits(ref)` to exhaustion and asserts:

- the item sequence equals the profile's expected SHA order (so both repeats and drops fail);
- no item repeats;
- every non-last page has exactly `page_size` items (a short middle page means the adapter lost
  items or mis-advanced the cursor);
- the walk terminates within `pages(expected) + 1` pages (an adapter that returns the same cursor
  forever fails here instead of hanging the suite);
- two fresh adapters produce the same sequence (the codec is deterministic, not clock/random based).

### D9 Raw bodies are bytes, not Markdown

Comments are matched by id and compared with `==` against the fixture body: markers
(`<postel-b-…>`, `<postel-m-…>`), fenced code, CRLF and non-ASCII must survive. `&lt;`/`&amp;` in the
result means the adapter escaped the body (D3 of G01: rendering belongs to G05). The same byte-exact
rule applies to the README text, which is the honest text surface for adapters with no comment data.
The write path is a separate check (7) so "can post but mangles the body" is distinguishable from
"cannot read raw bodies".

### D10 Capability gating happens **before** the request

Two arms:

1. **declared adapter** — for every write whose capability the adapter does not advertise, the call
   raises `forbidden` with the documented app code (`PERMISSION_DENIED`);
2. **gated adapter** — the profile can build an instance advertising only `{read}`; every one of the
   three writes raises `forbidden`, and where the adapter has a transport the runner asserts the
   request counter did not move. This is the difference between "refused" and "posted, then refused".

Adapters without a transport (fake, local git) return `None` for the counter: for them "no request"
is structural (no socket exists), not a claim to be tested.

### D11 A declared capability must have an observable effect — no fake success

For each of the three writes the runner requires **either** the capability is absent (⇒ D10's
`forbidden`) **or** the operation works and the effect is visible through the read surface:
a posted comment appears in `list_comments`, a created PR is returned by `get_pull_request`, a
submitted review appears in `list_reviews`. A returned object that nothing can read back is the
"claims it but never posts" class of bug and fails the run.

**Read-back owner.** The observation uses `profile.read_back(adapter)` because "where the state
lives" differs: the fake adapter keeps its dataset *inside* the instance (read-back must reuse it),
while a server-backed adapter (GitHub) reads back through a **fresh** instance. Doc 17 §3 makes the
read cache adapter-owned and never requires a write to invalidate it, so cache coherence is not part
of this check — the check is about the platform state. The same-instance behaviour on GitHub is a
real, separately tracked question (Q6).

### D12 Write idempotency by marker is part of the contract where the platform can look a comment up

The fake and GitHub adapters implement 17 §4 "comment lookup by marker before posting on retry". The
runner proves it: post with a fresh marker, then post again with a different body and the same
marker; the returned comment id is unchanged, `list_comments` grew by zero, and the stored raw body
is the **original** (the retry's body does not overwrite what the first attempt created). Adapters
whose platform has no `comment` capability skip this check with a reason.

### D13 Broken doubles are minimal one-lie subclasses of the fake adapter

The doubles live in `tests/conformance/doubles.py`, subclass `FakeRemoteAdapter`, and change exactly
one behaviour each (the rest of the base contract stays intact so the failure is attributable). Each
is exercised by `tests/test_conformance.py`, which asserts the **named check** failed with a reason
that names the lie:

| Double | Lie | Expected failing check |
|---|---|---|
| `LyingCommentAdapter` | claims `comment`, returns a fabricated comment it never stored | `write_honesty:post_comment` |
| `MarkerMutatingAdapter` | returns marker text with HTML entity escaping | `raw_body_preservation` |
| `UnnormalisedErrorAdapter` | raises `RuntimeError` instead of `RemoteError` | `error_normalisation` |
| `WrongKindErrorAdapter` | raises `PLATFORM` where the contract says `NOT_FOUND` | `error_normalisation` |
| `QueryIgnoringCursorAdapter` | accepts any cursor and always serves page 1 | `cursor_query_binding` (+ `pagination`) |
| `ClaimedButRefusedAdapter` | claims `review` but always refuses with `forbidden` | `write_honesty:submit_review` |

### D14 The 09 §2.1 injections break the adapter under test, not the runner

The reverse-check harness (`tests/test_reverse_checks.py`) patches a copy of `src/` and reruns a named
test; it cannot patch `tests/`. So the two G07 injections inject the two lies **into the real fake
adapter** and require the conformance test to go red:

1. `remote/fake.py::post_comment` stops storing the comment it claims to have created → the runner's
   `write_honesty:post_comment` must reject the adapter ("lying adapter detected");
2. `remote/fake.py::list_comments` returns raw bodies with markers HTML-escaped → the runner's
   `raw_body_preservation` must reject it ("marker-mutating adapter detected").

Both target `tests/test_conformance.py::test_fake_adapter_passes_the_conformance_suite`. This is the
honest direction of the proof: the runner's job is to catch defects in implementations, and the
injection is a defect in a real implementation. The in-test doubles (D13) prove the check logic
itself; the injections prove the same checks are wired to real adapter code and cannot silently stop
running.

### D15 The Gitee/GitCode seam is documented before it is needed

[`21-prp-adapter-seam.md`](../21-prp-adapter-seam.md) is the implementer-facing contract: the ops a
new adapter implements, the capability model, the closed error taxonomy and how each kind is
produced, the cursor semantics, raw bodies/markers, write idempotency, the conformance checks it must
pass, and the ordered steps to add one (profile, fixtures, expected exceptions, reverse injection).
It is a design note: G07 ships **no** Gitee/GitCode code.

## Boundary matrix (enumerated from the protocol, not the happy path)

| Dimension | States that must be covered | Assertion covering it |
|---|---|---|
| adapter | fake / local git (real temp repo) / GitHub (real loopback server, read+write) / 6 deliberately broken doubles | `tests/test_conformance.py` (one green report per shipped adapter + one rejection per double) |
| capability | advertised vs required for each of the 3 writes; gated instance advertising `{read}`; adapter with a transport vs without | `capability_gating`, `write_honesty:*`, `raw_body_preservation:write` |
| data support | PR/issue/review/comment present (fake, GitHub) vs absent (local: empty page, `not_found`) | `read_surface` |
| error kind | each of the 7 reachable on fake/GitHub; only 4 reachable locally; **each unreachable kind documented** | `error_normalisation` + profile `unreachable_kinds` |
| cursor | valid / same-op-different-query / cross-op / malformed / chain determinism | `cursor_query_binding`, `pagination` |
| pagination | 5 items, page size 2 ⇒ 3 pages; non-last pages full; exact order; no repeat; no drop; two runs agree | `pagination` |
| raw body | leading bot marker + inline mention + fenced marker sample + CRLF (GitHub) / no marker data at all (local ⇒ README text) | `raw_body_preservation`, `raw_body_preservation:write` |
| write | not advertised (forbidden) / advertised and observable / retried by marker (idempotent) / body byte-exact | `capability_gating`, `write_honesty:*`, `write_idempotency:post_comment` |
| lie double | fabricated comment / mutated marker / raw exception / wrong kind / query-ignoring cursor / refused declared capability | `test_a_broken_adapter_is_rejected_for_the_right_reason` (parametrised) |
| injection | lying post_comment / marker-mutating list_comments in `src/` | `tests/test_reverse_checks.py` G07 rows |

## Acceptance → test mapping

| Acceptance | Test |
|---|---|
| 1 · one runner, fake + local + GitHub green | `tests/test_conformance.py::test_fake_adapter_passes_the_conformance_suite`, `::test_local_adapter_passes_the_conformance_suite`, `::test_github_adapter_passes_the_conformance_suite` |
| 1 · local fixture is a real repository; GitHub fixture is the real loopback server | `tests/test_conformance.py::conformance_repo` (real `git` through the existing `tests/test_local_adapter.py` helpers), `::github_server` (real `FakeGitHub` HTTP server) |
| 2 · the 12 shared checks run everywhere | `::test_every_adapter_runs_the_same_checks`, `tests/conformance/checks.py::CHECKS` |
| 2 · errors / cursors / pagination / raw bodies / gating / idempotency | checks 3, 4, 5, 6, 8, 12 in `tests/conformance/checks.py`, exercised by the three green reports |
| 3 · capability-aware, no false universal | `::test_local_read_only_shape_is_the_documented_exception`, `::test_github_review_absence_is_the_documented_exception`, `::test_every_documented_exception_is_declared_and_exercised` |
| 4 · lying/broken doubles are rejected for the right reason | `::test_a_broken_adapter_is_rejected_for_the_right_reason` (6 doubles) |
| 5 · Gitee/GitCode seam doc | [`21-prp-adapter-seam.md`](../21-prp-adapter-seam.md) (design note; no test can prove prose, the doc gate proves its links) |
| 6 · additive doc-17 amendment | `docs/design/17-remote-protocol.md` §4.2 (new section; §1–§4.1 unchanged) |
| 7 · gates / codemap / reverse injections | `bash scripts/check.sh all` + evidence §7; `tests/test_reverse_checks.py` G07 rows; `::test_every_adapter_runs_the_same_checks` keeps the registry total |

## Files touched

- new this document
- new `tests/conformance/__init__.py`, `model.py`, `checks.py`, `runner.py`, `profiles.py`,
  `doubles.py`, `report.py` (human-readable report; the evidence command)
- new `tests/test_conformance.py`
- new `docs/design/21-prp-adapter-seam.md` (Gitee/GitCode seam, design note)
- edit `tests/test_reverse_checks.py` (append-only: 2 G07 injections)
- edit `docs/design/17-remote-protocol.md` (additive §4.2 amendment, original text preserved)
- edit `docs/design/README.md` (row for doc 21)
- edit `docs/codemap/03-modules/remote.md`, `docs/codemap/README.md`, `docs/codemap/02-layers.md`
  (test-level module note; no `scripts/gate-layers.py` change — no new source module, D1)

## Prohibitions

- No new `src/` module, no change to `RemoteAdapter` / `READ_OPS` / `WRITE_OPS` / the error taxonomy /
  07 §1.3 (09 §2.2), no `scripts/gate-layers.py` change.
- No new marker grammar or marker parsing: raw bodies stay raw (G05 owns markers); the runner only
  compares bytes.
- No weakening of the existing per-adapter tests or of `tests/test_reverse_checks.py`; the two new
  injections are appended, every existing entry is kept.
- No network outside loopback in tests; no credentials; no real GitHub calls.
- No Gitee/GitCode implementation — the seam doc is prose (D15).
- Do not edit the main checkout; work only in the slice worktree.

## Not done / not verified

- **Not done**: real Gitee/GitCode adapters (design note only, D15); MCP tool surface over PRP (doc 17
  §5, a later slice); UI consumption of capabilities; any storage of conformance results.
- **Not done**: an adapter **registry/probe** ("given a bound repo, pick the adapter") — the profile
  descriptors are test data, not a runtime factory; that belongs to the slice that wires remotes.
- **Not verified**: Gitee/GitCode semantics (their REST APIs have not been inspected; doc 21 says so
  and treats the doc-17 contract as authoritative); a platform whose cursor is not offset-based (the
  runner only asserts opacity + query binding, which is what 17 §3 requires); concurrency between
  two writes (explicitly out of M3's scope).
- **Not verified**: write→read coherence on one long-lived GitHub adapter instance (Q6): the suite
  observes writes through a fresh instance, so a stale per-instance page cache cannot make a write
  look lost; the strict same-instance case needs a G02/G04 ruling first.
- **Not verified**: CI-only wheel build is run on the PR, not locally in the slice's gate run.

## Open questions

| # | Question | Owner | Default in this slice |
|---|---|---|---|
| Q1 | Should the conformance runner eventually live in `src/` and be callable by the app (e.g. diagnostics "test my binding")? | G07/U-later | **No** — test-level (D1); a diagnostics surface is a different feature and would need its own slice + layer ruling |
| Q2 | Should a new adapter be allowed to *not support* one of the 12 reads (e.g. a platform without issues)? | 17/D-later | No: 17 §3 makes the 12 reads universal; a platform lacking an object returns empty pages / `not_found` (local is the shipped precedent, 17 §4.1). A read-set change amends 17 first |
| Q3 | Should `submitReview` be added to GitHub once U31 closes? | G04/M3 | Not in G07: the GitHub profile documents `review` as absent and the runner asserts the refusal; closing U31 updates the profile + expected skip and the suite keeps it honest (D4) |
| Q4 | Offset-based cursors are what all three shipped adapters use; is an opaque platform cursor (e.g. GitHub `Link` URL) allowed? | 17/G07 | Yes — the runner checks opacity + query binding, never the payload; a cursor codec is adapter-owned (G01 D8), the seam doc repeats this |
| Q5 | Where does the Gitee/GitCode adapter's token/vault handling live? | G02 seam | Out of scope; the seam doc says the adapter takes a `token_provider` like GitHub and never touches the vault (17 §4/§8) |
| Q6 | **Found while building this suite**: the GitHub adapter's ETag cache returns the cached *headers* on a 304, so `list_comments` can miss a comment appended to page 2 when page 1 is unchanged (post-then-read on the same instance, e.g. the marker-idempotency lookup). Is write→read coherence part of G02's contract, or should writes invalidate the cache? | G02/G04 (new U item) | Out of G07's write scope (no `src/` change). The runner reads writes back through a fresh instance (D11) and posts to a thread with page-one headroom; the strict same-instance case is recorded here, not silently hidden. Fixing it means either invalidating the cache on writes or merging fresh 304 headers — a G02/G04 decision with its own test |

## 7. Executable evidence

> Every number below is pasted from a real run of the command above it (09 §3.4), from the worktree
> root, after the code was implemented and the docs were synced. The spec itself is the first commit
> of the branch (09 §1.1); this evidence section was filled from runs made before the merge request,
> never from memory.

> Verified after rebasing onto `main` = `a989da7` (R05 + C01 merged). Every number below is the tail
> of a command run in this worktree; nothing is quoted from memory. The docs-only commit that carries
> this section is one commit after the `head` printed below, so the numbers are unchanged.

```bash
# 1) 09 §1.1: the repo's own guard accepts this slice as spec-first
python3 scripts/check-spec-first.py
```

```text
base: a989da791a7915a3e724dbf419b6b05032ebcde8  head: c2eca771734e7ceccd82fc3281acc60ee3db7af3
first commit: 241ab5f5c6 docs(g07): spec for the adapter conformance suite and Gitee/GitCode seam
spec files in first commit: ['docs/design/issues/G07-adapter-conformance.md']
✅ 09 §1.1 spec-first OK
```

```bash
# 2) the conformance suite itself (3 green adapters, parity/exceptions, 6 lies, skip contract)
uv run python -m pytest --no-cov -o addopts= -q tests/test_conformance.py
```

```text
17 passed in 3.12s
```

```bash
# 3) the runner over all three adapters + the six deliberately broken doubles
#    (`tests/conformance/report.py` builds the same fixtures as the tests; no pytest session)
uv run python -m tests.conformance.report
```

```text
fake  : ok=True checks=12 passed=12 skipped=[]
local : ok=True checks=12 passed=7 skipped=['raw_body_preservation:write', 'write_honesty:create_pull_request', 'write_honesty:post_comment', 'write_honesty:submit_review', 'write_idempotency:post_comment']
github: ok=True checks=12 passed=11 skipped=['write_honesty:submit_review']

-- deliberately broken adapters (the runner must reject each one) --
broken:LyingCommentAdapter: ok=False write_honesty:post_comment -> AssertionError: a declared comment capability produced no readable comment (id '999999'); the adapter claimed succe...
broken:MarkerMutatingAdapter: ok=False raw_body_preservation -> AssertionError: comment 1001 HTML-escaped the body; PRP returns raw text
broken:UnnormalisedErrorAdapter: ok=False error_normalisation -> AssertionError: scenario for the not_found kind: raised RuntimeError (adapter blew up instead of normalising the fa...
broken:WrongKindErrorAdapter: ok=False error_normalisation -> AssertionError: the not_found scenario raised platform: a missing pull request is reported as a platform failure
broken:QueryIgnoringCursorAdapter: ok=False cursor_query_binding -> AssertionError: cursor from list_commits(ref) used on list_commits(other_ref): did not raise RemoteError
broken:ClaimedButRefusedAdapter: ok=False write_honesty:submit_review -> RemoteError: submit_review: forbidden: the review write path is advertised but not implemented
```

```bash
# 4) 09 §2.1: the two G07 reverse injections (each must turn the conformance test red for the right reason)
REVERSE_SHOW_RED=1 uv run python -m pytest --no-cov -o addopts= -q -s tests/test_reverse_checks.py -k "G07"
```

```text
--- injected: G07 #1 / D11：假适配器不再存储它声称创建成功的评论 → conformance runner 必须变红 ---
E       AssertionError: fake: 3 conformance failure(s)
E         - write_honesty:post_comment: AssertionError: a declared comment capability produced no readable comment (id '9001'); the adapter claimed success without posting
--- injected: G07 #2 / D9：list_comments 把 marker 转义后再返回（逐字节原文被破坏） ---
E       AssertionError: fake: 4 conformance failure(s)
E         - raw_body_preservation: AssertionError: comment 1001 HTML-escaped the body; PRP returns raw text
2 passed, 141 deselected in 0.48s
```

```bash
# 5) every pre-existing reverse injection is still standing (append-only file; +2 G07 rows)
uv run python -m pytest --no-cov -o addopts= -q tests/test_reverse_checks.py --collect-only
```

```text
143 tests collected in 0.01s
```

```bash
# 6) the full gate (1831 tests, coverage, docs/layers/codemap/secrets)
bash scripts/check.sh all
```

```text
1834 passed, 1 skipped in 284.67s (0:04:44)
Required test coverage of 60.0% reached. Total coverage: 90.81%
✅ test
=== docs ===
✅ 文档门禁通过（md 文件 101 / 内联行号 95 / 模块符号行 998 / 模块符号跳过 162 / 符号行 15 / 行数表 69 / 链接 553 / 页面 id 1）
✅ docs
=== layers ===
✅ 层依赖门禁通过（80 个模块，80 条登记）
✅ layers
=== codemap ===
✅ 代码与代码地图同时改动
✅ codemap
=== secrets ===
未发现凭据
✅ secrets

质量门禁全部通过
```

```bash
# 7) packaging smoke test (not part of `all`: slow, needs dist/)
bash scripts/check.sh build
```

```text
0.2.0
✅ build
```

## 8. In-slice discovery (recorded, not fixed — Q6)

The conformance suite surfaced one real GitHub-adapter divergence it does **not** fail the adapter
for, because it is outside PRP's stated contract and outside this slice's write scope: a 304 response
reuses the **cached** response headers, so `list_comments` on one long-lived adapter instance can
miss a comment appended to page 2 when page 1 is unchanged (post-then-read, e.g. the marker lookup
inside a retry). The runner observes writes through `profile.read_back(adapter)` — a fresh instance
for server-backed adapters — and posts to a thread with page-one headroom, so the check is about
platform state, not cache coherence. The strict same-instance case is Q6 with a G02/G04 owner.

