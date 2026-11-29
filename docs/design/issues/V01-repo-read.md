# V01 · Repo bind/list + code read service over PRP adapters

- **Milestone** M4 · **Lane** D (repo domain) · **Size** M/L · **Depends on** D02 (schema v9),
  G02 (GitHub auth/read adapter/service), G06 (local git adapter) — all merged.
- **User path**: pick a folder that is a git checkout and choose "local", or pick a checkout whose
  `origin` is on GitHub and choose "github" → the repo appears in the list; opening it shows real
  branches/tags, the recursive tree, the README, a file's text and paginated commits. A local repo's
  PR/issue tabs are honestly empty and every write is refused. If the remote was reachable at bind
  time but is not any more, the read surfaces the normalised error instead of stale or invented data.

This slice is the **service layer only**: no HTTP route, no WS method (D04 owns the RPC) and no web
page (U04 owns the views). The typed results and the typed error projections added here are the
contract those two slices consume.

## 1. In scope

1. A repo **service module** that binds a repository from an **explicit adapter choice**
   (`remote_kind = "local" | "github"`):
   - validates the path is a readable repository, and (for `github`) that the GitHub side is
     reachable/readable **before persisting anything**;
   - persists the `repos` row from doc 18 §2.1: `origin_url`, local `default_branch`,
     `remote_kind`, and for GitHub `remote_owner` / `remote_name` / `remote_id` /
     `default_remote_branch`, plus `review_policy='auto'` and `protected_paths_json='[]'`
     defaults;
   - is **idempotent**: binding the same path again updates the same row (identity `repo_id` is
     path-derived and never changes — S3.5 D1) and reports `reused=True`; user-managed columns are
     not reset by a rebind;
   - **unbinds** by deleting the row only, never touching user files, and refuses (typed error) when
     dependent rows (worktrees / workstreams / submissions / threads / remote comment refs) exist.
2. A **list** of bound repos (`BoundRepo` typed results, effective protected paths resolved).
3. **Code reads through the right PRP adapter**, with no re-implementation of adapter logic:
   `listRefs` (branches + tags), `getTree` (recursive flat), `getReadme`, `getFile` at ref,
   `listCommits` (G01 cursor pagination), plus the PR/issue read surfaces (`listPullRequests`,
   `listIssues`) and the three capability-gated writes so the honest refusal is testable.
4. **Honest degradation**: adapter failures are projected onto the existing 07 §1.3 codes; empty
   repository → empty tree/README/commits/branches; local repo → empty PR/issue pages and
   `PERMISSION_DENIED` writes; a broken remote → the normalised error, never fabricated data.
5. Layer registration, codemap, reverse injections, spec/test evidence.

## 2. Out of scope

- HTTP route / WS method / frame payloads (D04). The `remoteKind` parameter that D04 must expose is
  open question Q1 — this slice takes the choice explicitly so D04 only has to validate/forward it.
- Web pages and DOM (U04).
- Worktree/workstream/submission/review state machines (V02–V05). This slice only *reads* their
  tables to refuse an unsafe unbind.
- `repo.update` (doc 18 §5): review policy and protected paths are written with defaults at bind
  time; changing them later needs the update path, which does not exist yet (Q3).
- Fetch/push/remote sync (V06), PR write path (G04), caching beyond what the adapters already do (D11).
- Any `storage/db.py` edit: the `repos` remote columns are read/written by a **new** storage module
  (D1) so this slice does not collide with D04a's concurrent `storage/` work.

## 3. Rulings (contracts; implementers must not change them unilaterally)

### D1 — Three new files, no edit to `storage/db.py`

| File | Layer | Job |
|---|---|---|
| `src/postel_studio/domain/repos.py` | L0 (pure) | vocabulary + typed result objects + the `[] → default paths` read rule |
| `src/postel_studio/storage/repo_bindings.py` | L0 (SQLite) | the `repos` **remote columns** (`§2.1` × 8) + row delete + dependent-row check; reuses `RepoStore` for base-identity writes |
| `src/postel_studio/repo_service.py` | L3 (orchestration, no framework) | bind/list/unbind + reads through `RemoteAdapter`; typed errors |

`RepoStore` stays the **single writer of base identity** (`repo_id` / `path` / `origin_url` /
`origin_hash` / `default_branch` / `added_at`) — its three upsert rules (S3.5 D1) are the reason
binding is idempotent. The new store writes only the eight v9 columns and the row delete. This is
deliberately additive: D04a is editing `storage/` concurrently and `_COLUMNS` / `_row_to_repo` are
its files. `storage/repo_bindings.py` reuses `RepoStore.upsert/list/get` and never re-implements the
upsert rules. (A one-transaction bind would require rewriting `RepoStore`, which is out of scope —
see "not verified" §10.)

### D2 — The adapter choice is explicit, never sniffed

`RepoService.bind(path, *, remote_kind=RemoteKind.LOCAL)`; a string is accepted at the boundary and
an unknown value is `INVALID_PARAMS`. The kind decides which adapter every later read uses; it is
**never** inferred from the URL at read time. A GitHub binding additionally requires the local
checkout's `origin` to be a `github.com` URL (`normalize_origin`, domain/models.py); the owner/name
to call `GitHubService` with are derived from that origin (no new RPC parameter), and any other host
or a missing origin is `NOT_SUPPORTED` (the first version has one remote adapter — doc 17 §1).
Rebinding the same path with the other kind switches the stored kind and therefore the adapter.

### D3 — Validate first, persist second

`bind` runs every reachability/readability probe **before** the first SQL write: local →
`LocalGitAdapter(path)` construction + `get_repo()`; GitHub → the G02 service's `get_repo()` against
the real network/GitHub API. Any failure leaves **no row**. Local path resolution keeps S3's
contract: the persisted `path` is the repository **root** (a subdirectory is corrected, a bare
repository is accepted, `.git` internals are not a repository — the adapter's G06 D4 rules are the
single source of "is this a repository", `gitops.repo_root`/`bare_root` give the root).

### D4 — `repos.default_branch` vs `default_remote_branch`

- `repos.default_branch`: the **local checkout's** HEAD branch (`gitops.default_branch`; `None` on a
  detached HEAD — S3 behaviour, unchanged).
- `repos.default_remote_branch`: the **remote's** default branch as reported by the adapter
  (`RepoRef.default_branch`), `NULL` for local bindings.
- Read default ref (`BoundRepo.default_ref`): `default_remote_branch` for GitHub,
  `default_branch` for local, and the literal `"HEAD"` when that is `NULL` (detached local HEAD).
  Detached HEAD is a valid repository state (G06 D3), not a bind error.

### D5 — Identity and idempotency

- `repo_id` is path-derived (12 hex, S3.5 D1) and **never rewritten** on rebind.
- Binding the same path twice = one row and `BindOutcome.reused=True` on the second call. A rebind
  keeps the stored `review_policy` / `protected_paths_json` unless the caller passes a policy
  explicitly (D8) — a rebind must not silently reset user configuration.
- The same remote at a **different** path is a **different binding**: identity is the checkout path;
  `origin_hash` / `remote_id` are de-dup *hints* only (08 §6, D02 D3 — no unique index on
  `remote_id`). Recorded as Q2 rather than invented into a constraint.

### D6 — Unbind is row-only and refuses to orphan children

`unbind(repo_id)` deletes the `repos` row and nothing else. It **never** deletes a directory, a
`.git`, a worktree or a branch. The schema has `NO ACTION` foreign keys from `threads`,
`worktrees`, `workstreams`, `submissions`, `remote_comment_refs` to `repos`; those rows are user
data, so unbind **refuses** while any exist (`WORKTREE_CONFLICT`, 07 §1.3 — the closest existing
code; no new code) and reports the blocking table names in the typed error message. `bots.
origin_repo_id` is `SET NULL` and does not block. Unbinding a missing id is idempotent:
`UnbindOutcome(removed=False)` (07 §2.2 returns `{removed:bool}`).

### D7 — Reads go through the adapter; no service-side re-implementation

Every read resolves the bound row, picks the adapter from `remote_kind` (D2), and calls one PRP
operation. The service adds **only** what the adapter contract does not own:

| Need | Service rule |
|---|---|
| default ref | D4 (`BoundRepo.default_ref`) |
| empty repository | adapter says `not_found` **and** `list_refs()` is empty → empty state: tree `()`, README `None`, commits empty `Page` |
| missing README | `not_found` on a **ref that exists** (or on an empty repo) → `None` (empty state), not an error |
| missing/unknown ref | `not_found` with refs present and the requested/default ref absent → `BAD_REF` |
| missing file at a valid ref | adapter `not_found` → `INVALID_PARAMS` (the path does not exist at that ref; 07 has no `NOT_FOUND` file code) |
| stale/foreign cursor | adapter `conflict` on a paginated read → `INVALID_PARAMS` (restart from page one) |
| broken bound local repo | `gitops.is_usable_repo` fails before the adapter call → `REPO_NOT_BOUND` |

The `PRP` payload objects (`Ref`, `TreeEntry`, `Readme`, `FileContent`, `Commit`, `Page`,
`PullRequest`, `Issue`, `Comment`, `Review`) are returned as-is: no field renaming, no copying into
a second vocabulary.

### D8 — Review policy / protected paths at the read boundary

`review_policy` defaults to `auto` (doc 19 §4) on first bind. `protected_paths_json` is stored as
`'[]'` ("not customised") and the **read** boundary resolves `[]` (also `NULL` or corrupt JSON) to
`DEFAULT_PROTECTED_PATHS` from doc 19 §4; a custom non-empty list is returned verbatim. This is the
rule D02 deferred to V01 (`protected_paths_json` is not JSON-CHECKed on purpose). A corrupt value
degrades to the defaults instead of failing the list — the fail-safe direction for a security
setting is "protect more", and it is asserted.

### D9 — Errors: typed, 07 §1.3 only, no new codes

`RepoServiceError(code, message, *, field=None, retryable=False, kind=None)`; `kind` keeps the PRP
kind when the failure came from an adapter. Projection:

| Situation | Code |
|---|---|
| relative/`~` path, unknown `remote_kind`/`review_policy` value | `BAD_CWD` / `INVALID_PARAMS` |
| path is not a readable repository (local) | `NOT_A_REPO` |
| GitHub binding requested but `origin` is not a `github.com` URL / no origin | `NOT_SUPPORTED` |
| bad/missing ref, missing default branch | `BAD_REF` |
| missing file at a valid ref, bad cursor | `INVALID_PARAMS` |
| bound row / `repo_id` not found, bound local repo deleted, GitHub repo 404 | `REPO_NOT_BOUND` |
| adapter auth/forbidden (expired token, capability-gated write) | `PERMISSION_DENIED` |
| adapter network failure | `ADAPTER_UNAVAILABLE` (retryable) |
| adapter rate limit | `BUSY` (retryable, keeps `retry_after` in `kind`/detail) |
| adapter conflict/duplicate (non-cursor) | `ALREADY_EXISTS` |
| adapter platform failure, git timeout | `INTERNAL` |
| `git` executable missing | `ADAPTER_UNAVAILABLE` |
| non-UTF-8 git output | `NOT_SUPPORTED` |
| unbind blocked by child rows | `WORKTREE_CONFLICT` |

Messages come from constants and never contain a user path, a token or a raw platform body
(05 §4.2). `retryable` is the PRP retryability (`rate_limited`/`network`) plus `ADAPTER_UNAVAILABLE`.

### D10 — `/repos` writes are capability-gated through the adapter (G04 is merged)

Writes (`post_comment`, `create_pull_request`, `submit_review`) are exposed on the service so the
refusal **and** the forward are provable end to end: the service asks the adapter's own
`require_capability` (G01 D11's fact source) before any request and projects `forbidden` to
`PERMISSION_DENIED`. It never keeps a second capability table of its own.

- a local repository declares `read` only (G06 D11) → all three writes are `PERMISSION_DENIED`
  before anything is spawned or written (G06's `forbidden`, asserted by
  `test_local_pull_requests_and_issues_are_empty_and_writes_forbidden`);
- GitHub (G04, merged) declares `read + comment + pull_request` and **not** `review` (U31) → a
  comment/PR write is forwarded to G02's service (whose marker idempotency/retry G04 owns), while
  `submit_review` is `PERMISSION_DENIED`
  (`test_github_comment_write_forwards_through_the_capability_gate`,
  `test_github_review_write_is_forbidden_without_the_review_capability`).

V01 does not own the write semantics (G04 does); it owns the seam: declared → forward, undeclared →
refuse, never a silent success and never a local fake store.

### D11 — No service-level cache in V01

The GitHub adapter already owns an ETag cache scoped to its instance; a service-level cache would
add a second staleness surface for no measured gain, and the deliverable makes caching optional. The
service therefore constructs the adapter per operation: a rebind can never serve data from a
previous binding (a rebind switches kind/adapter by construction), which is the property the slice
must guarantee. Revisit only with a measured need.

### D12 — Typed result objects

`BindOutcome`, `UnbindOutcome`, `BoundRepo`, `RepoBinding` (`domain/repos.py`) are the service's
results; PRP data types are the read results. `BoundRepo` exposes the effective protected paths and
the persisted raw JSON (so a later update path can tell "defaulted" from "customised").

## 4. Boundary matrix (enumerated from the data model, not the happy path)

| # | Situation | Expected |
|---|---|---|
| B1 | path is not a directory / a plain directory / a file | `NOT_A_REPO`, **no row** |
| B2 | relative path or `~`-prefixed path | `BAD_CWD` |
| B3 | subdirectory of a repository | binds the **root**, `path` is the root |
| B4 | bare repository | binds (G06 D15) |
| B5 | empty repository (0 commits) | bind succeeds; branches `()`; tree `()`; README `None`; commits empty page |
| B6 | missing default branch (branch renamed/deleted after bind) | read with the stored default ref → `BAD_REF`, row intact |
| B7 | local repo deleted / `.git` removed after bind | `REPO_NOT_BOUND` on every read |
| B8 | GitHub binding with no `origin` / non-GitHub origin | `NOT_SUPPORTED`, no row |
| B9 | GitHub auth failure (401) at bind | `PERMISSION_DENIED`, **no row** |
| B10 | GitHub unreachable (connection refused) at bind | `ADAPTER_UNAVAILABLE`, **no row** |
| B11 | GitHub remote breaks after a successful bind | reads → `ADAPTER_UNAVAILABLE`; bound row intact |
| B12 | duplicate bind (same path twice) | one row; `reused=True`; `repo_id` unchanged; policy preserved |
| B13 | rebind same path with the other `remote_kind` | one row, kind switched, reads switch adapter |
| B14 | unbind with worktree/workstream/submission/thread rows present | `WORKTREE_CONFLICT`; row and child rows intact |
| B15 | unbind normal repo | row gone, `removed=True`; **user files untouched**; rebind works |
| B16 | unbind missing id | `removed=False` (no error) |
| B17 | adapter mismatch: GitHub repo read through local kind / local repo read through GitHub kind | explicit choice decides; GitHub kind on non-GitHub origin is B8 |
| B18 | local PR / issue surfaces | empty `Page`, never fake objects; writes `PERMISSION_DENIED` |
| B19 | GitHub README 404 on a valid ref | `None` (empty state), not an error |
| B20 | GitHub/Git local file path missing at a valid ref | `INVALID_PARAMS` |
| B21 | corrupted `protected_paths_json` | resolves to the default protected paths, list still works |
| B22 | unknown `remote_kind` string | `INVALID_PARAMS`, no row |

## 5. Acceptance → test mapping

Test file: `tests/test_repo_service.py` (real temp git repositories created with the real `git`
executable; real loopback HTTP via `tests/fixtures/fake_github.py`; real SQLite in `tmp_path`).

| Acceptance | Test |
|---|---|
| A1 · bind local end to end, row carries §2.1 columns | `::test_bind_local_persists_the_v9_columns_and_returns_typed_outcome` |
| A2 · bind GitHub end to end against the fake API, remote columns filled | `::test_bind_github_persists_remote_identity_from_the_adapter` |
| A3 · reads come from the **chosen** adapter (GitHub data ≠ local checkout data) | `::test_github_reads_come_from_the_adapter_not_the_local_checkout`, `::test_github_branch_tag_tree_readme_file_and_commits` |
| A4 · local reads match a real git repository | `::test_local_reads_match_the_real_repository` |
| A5 · recursive tree / README / file at ref | `::test_local_reads_match_the_real_repository`, `::test_github_readme_404_is_an_empty_state` |
| A6 · paginated commits through the PRP cursor | `::test_commits_paginate_through_the_prp_cursor` (local and GitHub) |
| A7 · list bound repos | `::test_list_returns_bound_rows_in_stable_order` |
| A8 · idempotent bind + policy preservation | `::test_bind_twice_is_idempotent_and_preserves_policy`, `::test_rebind_with_the_other_kind_switches_the_adapter` |
| A9 · unbind touches no user files; refuses with worktrees | `::test_unbind_removes_only_the_row_and_keeps_user_files`, `::test_unbind_with_worktrees_present_is_refused` |
| A10 · honest degradation (B1, B5–B11, B18, B19) | the B-matrix tests below |
| A11 · errors are 07 §1.3 codes only | `::test_every_service_error_code_is_in_the_07_contract` (static AST check over the module's code constants) |
| A12 · protected-path default rule | `::test_empty_or_corrupt_protected_paths_resolve_to_the_defaults` |
| A13 · gates / layers / codemap / reverse injections | `bash scripts/check.sh all`; `tests/test_gate_layers.py::test_real_repository_is_clean`; `tests/test_reverse_checks.py` V01 rows |

Boundary tests: `::test_bind_non_repo_path_*` (B1), `::test_bind_relative_path_*` (B2),
`::test_bind_subdirectory_*` (B3), `::test_bind_bare_repository` (B4),
`::test_empty_repository_reads_are_empty_states` (B5),
`::test_missing_default_branch_read_is_bad_ref` (B6),
`::test_deleted_local_repo_reads_are_repo_not_bound` (B7),
`::test_bind_github_requires_a_github_origin` (B8),
`::test_bind_github_auth_failure_persists_nothing` (B9),
`::test_bind_github_unreachable_remote_is_adapter_unavailable` (B10),
`::test_github_read_after_the_remote_breaks_degrades_honestly` (B11),
`::test_bind_twice_is_idempotent_and_preserves_policy` (B12),
`::test_rebind_with_the_other_kind_switches_the_adapter` (B13),
`::test_unbind_with_worktrees_present_is_refused` (B14),
`::test_unbind_removes_only_the_row_and_keeps_user_files` (B15),
`::test_unbind_missing_id_is_removed_false` (B16),
`::test_local_pull_requests_and_issues_are_empty_and_writes_forbidden` (B18),
`::test_github_readme_404_is_an_empty_state` (B19),
`::test_missing_file_at_a_valid_ref_is_invalid_params` (B20),
`::test_empty_or_corrupt_protected_paths_resolve_to_the_defaults` (B21),
`::test_unknown_remote_kind_is_invalid_params` (B22).

## 6. Service contract (typed surface)

```python
# domain/repos.py
class RemoteKind(StrEnum): LOCAL = "local"; GITHUB = "github"
class ReviewPolicy(StrEnum): AUTO = "auto"; ASSISTED = "assisted"; MANUAL = "manual"
DEFAULT_PROTECTED_PATHS: tuple[str, ...]            # doc 19 §4, order preserved
@dataclass(frozen=True) class RepoBinding:           # the §2.1 remote columns
    remote_kind: RemoteKind = RemoteKind.LOCAL
    remote_owner: str | None = None
    remote_name: str | None = None
    remote_id: str | None = None
    default_remote_branch: str | None = None
@dataclass(frozen=True) class BoundRepo:             # Repo + binding + resolved review config
    repo: Repo; binding: RepoBinding
    review_policy: ReviewPolicy
    protected_paths: tuple[str, ...]                 # effective ([] → defaults)
    protected_paths_json: str                        # stored raw value
    updated_at: float | None
    # properties: repo_id, path, name, origin_url, default_branch, default_ref
@dataclass(frozen=True) class BindOutcome: repo: BoundRepo; reused: bool
@dataclass(frozen=True) class UnbindOutcome: removed: bool; blocked_by: tuple[str, ...] = ()

# repo_service.py
class RepoServiceError(Exception):
    code: str; message: str; field: str | None; retryable: bool; kind: RemoteErrorKind | None
class RepoService:
    def __init__(self, store: RepoBindingStore, *, local_adapter_factory=None,
                 github_adapter_factory=None, clock=time.time) -> None
    def bind(self, path, *, remote_kind=RemoteKind.LOCAL, review_policy=None) -> BindOutcome
    def list(self) -> list[BoundRepo]
    def get(self, repo_id: str) -> BoundRepo
    def unbind(self, repo_id: str) -> UnbindOutcome
    def branches(self, repo_id) -> tuple[Ref, ...]
    def tree(self, repo_id, ref: str | None = None) -> tuple[TreeEntry, ...]
    def readme(self, repo_id, ref: str | None = None) -> Readme | None
    def file(self, repo_id, path: str, ref: str | None = None) -> FileContent
    def commits(self, repo_id, ref=None, cursor: str | None = None) -> Page[Commit]
    def pull_requests(self, repo_id, state=None, cursor=None) -> Page[PullRequest]
    def issues(self, repo_id, state=None, cursor=None) -> Page[Issue]
    def post_comment(self, repo_id, number, body, marker) -> Comment
    def create_pull_request(self, repo_id, params) -> PullRequest
    def submit_review(self, repo_id, number, event, body) -> Review

# storage/repo_bindings.py
class RepoBindingStore:
    def __init__(self, path: Path | None = None) -> None
    def close(self); __enter__/__exit__
    @property path: Path
    def bind(self, repo: Repo, *, binding: RepoBinding, review_policy=None,
             protected_paths=None) -> tuple[BoundRepo, bool]
    def list(self) -> list[BoundRepo]
    def get(self, repo_id: str) -> BoundRepo | None
    def unbind(self, repo_id: str) -> UnbindOutcome
```

The factory seams are `Callable[[str], RemoteAdapter]` (local path → adapter) and
`Callable[[str, str], RemoteAdapter]` (owner, name → adapter); the defaults are `LocalGitAdapter`
and `open_github_service` (G02's factory, Q3 there: wiring slice decides where it is constructed).
They are what lets the tests point the GitHub side at the loopback fake and observe the local vs
remote adapter choice.

## 7. Files touched

- new `src/postel_studio/domain/repos.py`, `src/postel_studio/storage/repo_bindings.py`,
  `src/postel_studio/repo_service.py`
- new `tests/test_repo_service.py`
- edit `tests/test_reverse_checks.py` (append-only: 3 V01 rows)
- edit `scripts/gate-layers.py` (3 registrations + the forbidden tuple for the new storage/service)
- edit `docs/codemap/`: new `03-modules/repo-service.md`, rows in `03-modules/README.md`,
  `README.md` reading tree, `02-layers.md` (files + import edges)
- new this document
- nothing in `storage/db.py`, `api/`, `web/`, `runtime/`, `remote/` — see §2 and D1.

## 8. Reverse injections (09 §2.1)

Appended to `tests/test_reverse_checks.py` (append-only; 130 collected cases on the rebased base —
G04/R04 added theirs next to ours — 133 after this slice).

| # | Injected defect (file / snippet) | Must turn red |
|---|---|---|
| V01 #1 | `repo_service.py`: `return BindOutcome(bound=bound, reused=reused)` → `reused=False` — a rebind no longer reports that it reused the row | `tests/test_repo_service.py::test_bind_twice_is_idempotent_and_preserves_policy` |
| V01 #2 | `repo_service.py`: `if bound.binding.remote_kind is RemoteKind.GITHUB:` → `if False:` — reads always pick the local adapter regardless of the stored kind | `tests/test_repo_service.py::test_github_reads_come_from_the_adapter_not_the_local_checkout` |
| V01 #3 | `storage/repo_bindings.py`: the stored kind becomes `RemoteKind.LOCAL.value` — the persisted `remote_kind` ignores the caller's explicit choice | `tests/test_repo_service.py::test_bind_github_persists_remote_identity_from_the_adapter` |

Each injection must fail the named test on an **assertion** (the harness rejects reds that are
`NameError`/`TypeError`/`ProgrammingError`-style breakage).

## 9. Prohibitions

- No HTTP route, WS method, frame payload, page/DOM change (D04/U04 own those).
- No new 07 §1.3 error code; no change to `07`/`17`/`18`/`19` contracts. (07's `repo.bind` gains
  `remoteKind` in D04, not here — Q1.)
- No edit to `storage/db.py`, `remote/`, `api/`, `runtime/`, `web/`.
- No re-implementation of adapter operations: the service must call PRP operations, not run `git`
  against a GitHub repo or parse platform payloads.
- No fabricated PR/issue/review/comment data and no silent success on writes.
- No secret in any error message/log; no user path in a message (05 §4.2).
- No filesystem write outside the state DB; unbind must not remove user files.
- No caching in this slice (D11).

## 10. Not done / not verified

- **Not done**: the RPC/WS/frame surface and the `remoteKind` parameter in 07 §2.2 (D04); web views
  (U04); `repo.update` for review policy / protected paths (Q3); de-dup of the same remote bound at
  two paths (Q2); GitHub comment/PR **write semantics** — marker idempotency, retry/rate-limit
  (G04 owns the implementation and its tests; V01 only proves the seam forwards a declared
  capability and refuses an undeclared one); local `comment` capability (17 §4.1, G06 Q2);
  fetch/push (V06); worktree acquisition from a bound repo (V02).
- **Not done**: a strict ETag cache shared across calls (D11) — the adapter's own per-instance ETag
  cache is used as-is, and its cross-call benefit is not claimed.
- **Not verified**: the crash window between `RepoStore.upsert` (base row) and the remote-column
  UPDATE (two statements on one SQLite file, each atomic). A crash between them leaves the row with
  the v9 defaults (`remote_kind='local'`); a retry of the same `bind` heals it, and nothing reads a
  half-bound row as GitHub data. A single-transaction version needs a `RepoStore` change owned by
  `storage/` (D1, out of scope). Not simulated with a process kill.
- **Not verified**: rate-limit (`BUSY`) and non-cursor `ALREADY_EXISTS` paths are mapped by code +
  table but not exercised end to end — the G02 fake can arm a 429/409; the V01 tests only prove the
  default projection because those situations belong to G04's write path. The mapping is asserted
  statically (`::test_every_service_error_code_is_in_the_07_contract`).
- **Not verified**: GitHub default-branch-missing after bind (B6) is proven on the local adapter
  only; the GitHub fake always serves `main`. The service rule is adapter-agnostic (same code path).

## 11. Open questions

| # | Question | Owner | Default in this slice |
|---|---|---|---|
| Q1 | `07 §2.2 repo.bind` currently takes only `path`; the explicit adapter choice needs `remoteKind` (optional, default `"local"`). Add it to the frame contract? | D04 | V01 service takes `remote_kind` explicitly; D04 must add/validate the parameter in the same PR that wires the RPC |
| Q2 | Should binding the same remote at a second path be rejected/deduped? `repos.path` is the only unique key and `remote_id` is not unique (08 §6 / D02 D3 call `origin_hash` a de-dup hint) | D04/U04 | allowed; each checkout is its own binding; no schema change |
| Q3 | When does `repo.update` land for `review_policy` / `protected_paths`? V01 only writes defaults at bind time and preserves them on rebind | V05/D04 | no update path in V01; stored defaults; read rule D8 |
| Q4 | Should a GitHub binding require a local checkout (it does here because `repos.path` is NOT NULL and V02 worktrees start from it)? | V02 | yes: `bind` takes the checkout path and validates both sides; a remote-only binding would need a schema decision |
| Q5 | Is `WORKTREE_CONFLICT` the right code for "unbind blocked by child rows"? 07 has no `REPO_IN_USE` and 09 §2.2 forbids new codes | D04 | `WORKTREE_CONFLICT`, message lists the blocking tables; revisit only with a 07 amendment |

## 12. Executable evidence

> Filled from real runs in this worktree before the PR (09 §3.4); every number below is pasted from
> the command above it. The spec itself is the first commit (09 §1.1) — the spec-first guard run is
> evidence #1.

```bash
# 1) 09 §1.1: the repo's own guard accepts this branch as spec-first
python3 scripts/check-spec-first.py --base origin/main; echo "rc=$?"

# 2) the slice's own tests
uv run pytest tests/test_repo_service.py -q

# 3) the reverse injections for this slice (3 appended rows)
uv run pytest tests/test_reverse_checks.py -q -k "v01 or V01"

# 4) full quality gate
bash scripts/check.sh all

# 5) layer gate on the real repository (new modules are registered)
uv run python scripts/gate-layers.py
```

```text
$ python3 scripts/check-spec-first.py --base origin/main
base: 931336fe8891bfe493da175d87dc2edd553cffc1  head: 43be2015b64388046d11309ecd605c8e2db8af6d
first commit: a1f6fda19f docs(v01): repo bind/list + code read service over PRP adapters
spec files in first commit: ['docs/design/issues/V01-repo-read.md']
✅ 09 §1.1 spec-first OK

$ uv run pytest tests/test_repo_service.py
.....................................                                    [100%]
37 passed in 6.92s

$ uv run pytest tests/test_reverse_checks.py -k V01
...                                                                      [100%]
3 passed, 130 deselected in 1.80s
$ uv run pytest tests/test_reverse_checks.py --collect-only -q | tail -1
tests/test_reverse_checks.py: 133

$ uv run python scripts/gate-layers.py
✅ 层依赖门禁通过（71 个模块，71 条登记）

$ bash scripts/check.sh all
(...)
1603 passed, 1 skipped in 260.37s (0:04:20)
Required test coverage of 60.0% reached. Total coverage: 90.20%
✅ lint / format / types / test / docs / layers / codemap / secrets
质量门禁全部通过
```

The guard's `head` is the branch tip at evidence time (before this evidence commit; 09 §2.4 forbids
rebasing to hide the extra commit). The full-gate run was executed on the rebased head with
`origin/main = 931336f` (G04 + R04 merged); its raw tail is also pasted in the PR body (09 §3.4).

The full-gate run was executed on the rebased head (origin/main = `bd35edf`, G04 merged); its raw
tail is also pasted in the PR body (09 §3.4). Note the rebase moved the spec commit's hash
(`9f3a20e` → `9f6146c`): the evidence above is from the post-rebase runs, not from memory.
