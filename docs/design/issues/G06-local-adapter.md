# G06 · Local git adapter (offline)

- **Milestone** M3 · **Depends on** G01 ([G01](G01-prp-adapter.md), [17 §2–§4](../17-remote-protocol.md)) · **Lane** B / remote
- **User path**: the user binds a repository that only exists on this machine, opens the code view and
  sees the real tree / README / commits / branches read from git itself — **with no network and no
  fake data**; the PR / issue / review / comment surfaces degrade to honest empty states because a
  local repository has no such objects, and every write action is refused with `forbidden` instead of
  pretending to succeed (doc 15 §4 E4: "same contract; no network; UI degrades honestly").

## 0. Spec-first ordering

This file is the **first commit** of branch `feat/g06-local-adapter` (09 §1.1), enforced by
`scripts/check-spec-first.py` (wave-1 slice prefixes `R/G/D/V/U/Q`). Executable evidence is pasted in
a follow-up `docs(g06):` commit **after** the numbers were actually produced (09 §3.4: never from
memory).

## Background

G01 froze the PRP seam: normalised types (17 §2), the `RemoteAdapter` interface (17 §3), the closed
7-kind error taxonomy and the deterministic fake adapter with its contract suite. G06 is the first
**real** adapter and the first one that is not allowed to touch the network at all:

1. it reads a local git repository through the **real `git` executable** (subprocess, never a
   library re-implementation);
2. it satisfies the same `RemoteAdapter` contract the fake satisfies, where the platform has the
   concept at all;
3. where a local repository has no such concept (pull requests, issues, reviews, comments) it says
   so honestly — empty pages / `not_found` / `forbidden`, never fabricated objects;
4. it proves all of that with **real subprocess tests against real temporary repositories**, with the
   `git` CLI as ground truth (09 §1.3, CONTRIBUTING "真实行为优先").

Explicitly out of scope: any network, GitHub/Gitee (G02–G04), marker parsing/rendering/serialisation
(G05), the cross-adapter conformance runner (G07), the code page itself (V01), caching, and app/WS
wiring.

## Acceptance criteria

1. `src/postel_studio/remote/local.py` defines `LocalGitAdapter`, a full implementation of G01's
   `RemoteAdapter` for a repository on this machine: `get_repo`, `list_refs`, `get_tree`, `get_file`,
   `get_readme`, `list_commits` (paginated), and the PR/issue/comment/review reads (honest empty
   state), plus the three write operations (capability-gated refusals).
2. `getRepo` reports the repository name, the default branch and the head commit (see D2/D3: the
   head sha has no `RepoRef` field in 17 §2, so it is the sha of the default-branch `Ref` returned by
   `listRefs`; the test compares that sha to `git rev-parse HEAD`).
3. `getTree` is a recursive **flat** list equivalent to the CLI's tree listing, including directory
   entries (G01 D6) and submodule entries; `getFile` returns the blob text at the ref and treats
   binary content explicitly; `getReadme` performs the documented root-file lookup.
4. `listCommits` returns newest-first commits with real pagination (first / middle / last page,
   foreign and malformed cursors).
5. **Capability honesty**: local repositories advertise `read` only.
   `postComment` / `createPullRequest` / `submitReview` raise the normalised `forbidden` error
   (`PERMISSION_DENIED`) — never a silent success, never fake data.
6. **No network, no writes**: a frozen allowlist of local-only git subcommands, no write subcommand
   is ever invoked, the adapter never mutates the repository, and neither the source nor a
   PATH-instrumented run can reach the network.
7. **Normalised 7-kind errors**: missing repo/ref/path → `not_found`; bad/foreign cursor →
   `conflict`; git spawn/timeout/decode failures and unexpected git failures → `platform` with a
   **safe** message (no absolute repository path, no stderr dump, no environment).
8. **Same contract as the fake** where applicable, with the deliberate divergence asserted
   explicitly (writes succeed on the fully-capable fake and are `forbidden` locally).
9. `bash scripts/check.sh all` green; codemap gets the new module file registered (module page, line
   counts table, `02-layers.md`, `scripts/gate-layers.py`); 09 §2.1 reverse injections cover
   capability honesty, ref validation, path validation, the subcommand allowlist and the git
   environment; `tests/test_reverse_checks.py` keeps every existing entry.

## Rulings D1…D16 (frozen; implementers must not change them unilaterally)

### D1 One file, one boundary: `remote/local.py` is the only git-subprocess site in the package

`LocalGitAdapter` lives in **one** new source file, `src/postel_studio/remote/local.py`. It is
self-contained: it imports the standard library and `postel_studio.remote.{types,errors,pagination,
adapter}` only. `subprocess` / `pathlib` / `os` appear in this file and nowhere else in `remote/`
(G01 D13's "IO-free leaf" stays true for the other six files, and the codemap/layer-gate records the
new exception explicitly).

Why not reuse `postel_studio.gitops.repo`'s subprocess shell? The PRP package must stay independent
of the kernel's git layer: G02's GitHub adapter shares this package and has no use for a local
subprocess shell, and the seam's portability is the reason the package exists (17 §1). The cost is
~15 duplicated lines of environment hardening; the mitigation is a test that compares this adapter's
environment invariants with `gitops.repo.git_env()` so the two cannot drift silently.

### D2 Local `RepoRef`: path hash identity, no platform account, private by default

| Field | Value | Why |
|---|---|---|
| `id` | `"local:" + sha256(resolved absolute root path)[:16]` | 17 §2 wants an opaque adapter-assigned id (D5). Hashing the path keeps it stable per checkout without echoing the user's absolute path into frames/logs (05 §4.2). |
| `owner` | `"local"` | git commits have no accounts; inventing an owner from the directory tree would be fake data. |
| `name` | repository root directory basename | the only honest "name" a local checkout has. |
| `default_branch` | D3 | — |
| `private` | `True` | the repository has no published copy; `False` would claim a public platform object that does not exist. |
| `capabilities` | `frozenset({Capability.READ})` | D11. |

### D3 `default_branch`: HEAD's branch when attached; the literal rev `"HEAD"` when detached

`git symbolic-ref --quiet --short HEAD` gives the branch name (it also works for an unborn branch in
a fresh `git init`, so empty repositories still report `"main"`/`"master"`). A detached HEAD has no
default branch; PRP's `RepoRef.default_branch` is a non-optional `str`, so the adapter reports the
literal rev `"HEAD"` (which every read operation accepts) instead of guessing `"main"` — inventing a
branch name the repository does not have would be fake data (17 §4 "never fake data", 09 §1.3).

Consequences, stated so callers do not have to discover them: for a detached HEAD, `default_branch`
is **not** a member of `listRefs()`; `get_tree("HEAD")` / `list_commits("HEAD")` work.

### D4 Repository resolution at construction; not-a-repository is `not_found`

Construction probes the path with real git:
`git -C <path> rev-parse --is-inside-work-tree --is-bare-repository --absolute-git-dir`.

| Probe result | Resolved root |
|---|---|
| inside a work tree | `rev-parse --show-toplevel` (a subdirectory input therefore resolves to its worktree root — git's own discover semantics; documented, not corrected heuristically) |
| bare repository | `rev-parse --absolute-git-dir` (a bare repository is **supported**, D15) |
| neither (plain directory, file, `…/.git` directory, deleted path, non-zero exit) | `RemoteError(not_found)` — construction fails with the normalised error, not `ValueError` |

`page_size < 1` is a programmer error and raises `ValueError`, like the fake adapter (G01 D12).

### D5 Ref argument grammar: refs and object ids, never rev expressions

`getTree` / `getFile` / `getReadme` / `listCommits` accept exactly:

- a full object id (40 hex SHA-1 or 64 hex SHA-256),
- the literal `HEAD`,
- a short ref name as returned by `listRefs()` (branch or tag),
- a full refname (`refs/heads/...`, `refs/tags/...`).

Everything else is refused as `not_found` ("ref is not a branch, tag or object id"). In particular
rev expressions (`main~1`, `HEAD^`, `HEAD@{1}`, `refs/heads/x:y`) are **not** accepted: PRP's `ref` is
a ref (17 §2), and accepting arbitrary rev syntax would make `ref` a second, untyped query language
inside the seam. The accepted value is then resolved with
`git rev-parse --verify --end-of-options <ref>^{commit}` and the resulting object id shape is
validated by the adapter (never trusting `rev-parse`'s echo). Non-zero exit or a non-commit object
(tree/tag/blob id) → `not_found`.

### D6 Path argument grammar: repository-relative, no `.`/`..` segments

`getFile` accepts a repository-relative blob path: non-empty, not absolute, no empty / `.` / `..`
segment (so `a//b`, `./README.md`, `README.md/`, `../x`, `/etc/passwd` are refused), UTF-8. Invalid
paths raise `not_found` ("path is not repository-relative"). Note that git itself contains `rev:path`
lookups (a traversal string can never escape the tree); validation exists so invalid arguments fail
as documented instead of turning into a different git error, and so callers get the same honest
answer on every platform.

A **valid but missing** path is also `not_found`, and so is a path that resolves to a tree or a
submodule entry (only blobs are files in PRP).

### D7 `getTree`: `git ls-tree -r -t`, flat recursive, git order, raw modes

`git ls-tree -r -t -l -z <commit>` is the exact ground truth:

- `-r -t`: recursive **and** include tree entries, which is G01 D6's "recursive flat list" (a plain
  `-r` would drop directories, so a directory and its children would stop both being entries).
- `-l`: per-entry size; git prints `-` for trees and gitlinks, which the adapter maps to `None`
  (`size is None` for `tree`/`commit` entries, G01 D6).
- `-z`: NUL-delimited, paths unquoted — otherwise `core.quotePath` would turn non-ASCII paths into
  `"\346\226\207..."` and the adapter would report a path that does not exist.
- `mode` is passed through as git prints it (`100644`, `040000`, `120000`, `160000`), and the entry
  type is mapped to `TreeEntryType` (blob/tree/commit). A submodule entry therefore appears as
  `type=commit`, `size=None`, `mode=160000`, and `getFile` on that path is `not_found` (not a blob).
- Order is git tree order (deterministic per object id); it is **not** re-sorted.

### D8 `getFile` / `getReadme`: blob content at the ref, text only, binary handled explicitly

- The content is the **blob object at that ref** — not the worktree file: no smudge/textconv
  filters, no CRLF/autocrlf conversion, no line-ending normalisation (17 §4 raw content; G01 D3).
- Size is read first (`git cat-file -s <commit>:<path>`), then refused if it exceeds
  `MAX_FILE_BYTES = 4 MiB` (`platform`, "file exceeds the text limit") so a large blob cannot be
  pulled into memory and then into a frame.
- Binary is explicit: a NUL byte in the first 8000 bytes (git's own heuristic) **or** bytes that are
  not valid UTF-8 make the operation `platform` ("content is binary; PRP getFile returns text").
  Silent decoding with replacement characters would corrupt data (G01 D3/17 §4); mojibake is not an
  option either.
- `getReadme` looks up the repository **root** for these names, in this order (G06 defines the order
  because 17 does not):

  `README`, `README.md`, `README.markdown`, `README.rst`, `README.txt`, `README.adoc`,
  `README.1st`, `README.mdown`, `README.mkd`, `readme`, `readme.md`, `readme.rst`, `readme.txt`

  First exact (case-sensitive) match wins; only blob entries count. No README → `not_found`.
  `docs/README.md` is not a root README (17 §2 `Readme.path` is the root file).

### D9 `listRefs`: branches then tags, deterministic order, annotated tags peeled

`git for-each-ref` over `refs/heads` + `refs/tags` with a NUL-separated format
(`%(refname:lstrip=2)`, `%(objectname)`, `%(*objectname)`, `%(objecttype)`, `%(*objecttype)`):

- branch: `sha = objectname`, `kind = branch`;
- lightweight tag: `sha = objectname`, `kind = tag`;
- annotated tag: `sha = *objectname` (the **commit** it resolves to — 17 §2 says `Ref.sha` is the
  commit; reporting the tag object id would be a different object type under the same field);
- a tag whose dereferenced object is not a commit (e.g. a tag pointing at a blob) is **skipped**:
  PRP has no `Ref` shape for it and inventing one is worse than omitting a non-ref. Documented, not
  silent — the adapter's module docstring says it.

Order: branches sorted by name, then tags sorted by name (deterministic; 17 does not pin an order).

### D10 `listCommits`: newest first, real pagination, git identity normalised

- `git log --skip=<offset> --max-count=<page_size + 1> <commit>` gives a real page (no full-history
  load) and the `+1` asks "is there a next page?" — pagination uses G01 D8's cursor codec
  (`query_fingerprint` / `resolve_offset` / `encode_cursor`).
- The cursor's query fingerprint is bound to the **resolved commit sha**, so if the ref moves between
  pages the next call is `conflict` (the client restarts from page one) instead of silently serving
  a shifted window.
- Fields: `parents` from `%P`; `author` from `%an` / `%ae` with
  `Actor(platform_id=email, login=email-local-part, display_name=name)` — git has no accounts, so the
  commit identity is the only honest actor and is never parsed for authorisation; `date` is the
  author timestamp (`%at`) normalised to `YYYY-MM-DDTHH:MM:SSZ` (G01 D4); `message` is `%B` with
  exactly one trailing newline removed (the commit object's terminator, not content — a deliberately
  authored extra blank line survives).
- Record framing is NUL-field based so multi-line messages cannot be split (see evidence §7).

### D11 Local repositories have no PR/issue/comment/review data: honest empty states, no fake data

17 §4 sketches a local adapter backed by "the local repo and local comment store" with capability
`read + comment`. This slice delivers the **repository** half only — there is no local comment store
yet — so it advertises `read` and says so:

| Operation | Behaviour | Why |
|---|---|---|
| `list_pull_requests` / `list_issues` | `Page.empty()` (cursors still decoded/validated → `conflict` for bad ones) | a local repository genuinely has zero of them; an empty page is the honest answer (09 E4 "UI degrades honestly") |
| `get_pull_request` / `get_issue` / `list_comments` / `list_reviews` | `not_found` | the addressed object does not exist in this repo |
| `post_comment` / `create_pull_request` / `submit_review` | `forbidden` (D12) | no local backing store; never silent success |

The deviation from 17 §4's `read + comment` is **deliberate and now recorded in the frozen design**:
the G06 amendment in [17 §4.1](../17-remote-protocol.md#41-amendment-g06-2026-11-30-the-local-adapter-ships-repository-reads-only)
states that the shipped local adapter is repository-reads-only, that `comment` / `pull_request` /
`review` stay off, and that writes are `forbidden` rather than silently succeeding. Local review
comments are review-domain data (`review_comments`, doc 18 §3.2) served by the V04 review path — not
an adapter-owned comment store. Q2 is closed by that amendment; the adapter implements no local
comment storage and no signature here changes.

### D12 Errors: only the closed 7 kinds, everything normalised

| Failure | Kind | Message rule |
|---|---|---|
| repo path missing / not a git repository / `.git` directory / deleted after construction | `not_found` | generic; never the absolute path |
| ref invalid, missing, non-commit | `not_found` | may name the requested ref (it is the caller's own value, like the fake) |
| path invalid or missing, or not a blob (tree / submodule) | `not_found` | may name the requested relative path |
| cursor malformed / foreign / version mismatch | `conflict` | from G01's cursor codec; restart from page one |
| git executable missing or cannot start | `platform` | generic, no stderr, no path |
| git timeout (5 s) | `platform` | generic |
| git output is not valid UTF-8 | `platform` | generic ("output could not be decoded"); never mojibake |
| unexpected non-zero exit on an already-validated object (ls-tree / log / for-each-ref) | `platform`, or `not_found` if the repository vanished meanwhile | generic; **stderr is never copied** (it can contain absolute paths and locale-dependent text) |
| binary / oversized file | `platform` | generic |

`auth`, `rate_limited` and `network` are **unreachable** by construction (no credentials, no remote,
no rate limits) — documented rather than faked; the taxonomy is closed by G01, so a test asserts the
adapter only ever produces the reachable subset. No new codes are invented (09 §2.2).

### D13 No network, no writes: subcommand allowlist + hardened environment

- The adapter's git invocations are built as a literal array (`shell=False`), rooted at the resolved
  repository path, with a 5 s timeout and stdin closed.
- Every invocation must pass a frozen allowlist of **local-only, read-only** subcommands:
  `rev-parse`, `for-each-ref`, `ls-tree`, `cat-file`, `log`, `symbolic-ref`. A runtime guard refuses
  anything else (`platform`), so a future edit cannot quietly add `fetch`/`push`/`clone`/`submodule`.
- The child environment drops `GIT_DIR`, `GIT_WORK_TREE`, `GIT_INDEX_FILE`, `GIT_OBJECT_DIRECTORY`,
  `GIT_ALTERNATE_OBJECT_DIRECTORIES`, `GIT_NAMESPACE` (an inherited `GIT_DIR` would silently point
  every command at another repository — 06-pitfalls T25's class of bug), and sets
  `GIT_TERMINAL_PROMPT=0` (never wait for a password), `GIT_CONFIG_NOSYSTEM=1` and
  `GIT_OPTIONAL_LOCKS=0`.
- Proof that this is real: a test puts an instrumented `git` shim first on `PATH`, runs every read
  operation against a real repository and asserts every logged subcommand is in the allowlist; a
  second test asserts the repository is byte-identical (status + refs + HEAD) after the full read
  surface ran.

### D14 No marker rendering / normalisation

There is no comment surface here yet (D11), and the text that *is* returned (README / file /
commit message) comes back verbatim: no Markdown rendering, no HTML escaping, no marker stripping,
no line-ending rewriting. The test fixture's README contains a marker-shaped string and a fenced
block; it must come back byte for byte (G01 D3, G05 owns rendering).

### D15 Bare repositories are supported

A bare repository is a legitimate local repository for this adapter: every read operation in D4–D10
is object/ref based and needs no worktree. The test suite covers a bare clone explicitly. Refusal
cases are therefore not "bare" but "not a repository at all" (D4) and "a path that is no longer a
repository" (D12).

### D16 Determinism and side effects

Reads are pure with respect to the repository (D13) and deterministic for a fixed repository state;
they depend on git's own orderings (tree order, `git log` order), which are the ground truth the
tests compare against. The adapter holds no cache in this slice (17's ETag/caching is G02/G04).

## Boundary matrix (enumerated from the data model/protocol, not the happy path)

| Dimension | States that must be covered | Assertion covering it |
|---|---|---|
| repository | normal worktree / subdirectory of one / linked worktree / bare / **empty (no commits)** / **detached HEAD** / non-repository directory / file path / `.git` directory / deleted after construction | `tests/test_local_adapter.py::test_get_repo_*`, `::test_construction_*`, `::test_subdirectory_*`, `::test_linked_worktree_*`, `::test_deleted_repository_*` |
| ref | branch / tag (lightweight) / tag (annotated) / commit sha / `HEAD` / `HEAD` when detached / missing / rev expression / tree id / non-commit tag target | `::test_list_refs_*`, `::test_get_tree_accepts_*`, `::test_get_tree_missing_ref_*`, `::test_rev_expression_*`, `::test_list_refs_skips_*` |
| path | file / tree / submodule gitlink / symlink blob / unicode / binary / invalid-UTF-8 / missing / `.`-segment / absolute / empty / oversized | `::test_get_file_*`, `::test_get_readme_*`, `::test_get_tree_is_flat_*` |
| README | each documented candidate / no README / `docs/README.md` only / non-normalised marker text | `::test_get_readme_*` |
| commits | 0 (empty repo) / 1 / many with pagination; page = first / middle / last / past-end; malformed + foreign cursor; moved ref | `::test_list_commits_*` (incl. `::test_list_commits_moved_ref_between_pages_is_conflict`), `tests/test_local_contract.py::test_local_shares_the_fake_cursor_semantics` |
| capability | `read` only; each of the 3 write ops | `::test_write_ops_are_forbidden_*`, `tests/test_local_contract.py::test_local_write_ops_differ_from_the_fake` |
| errors | not_found / conflict / platform reachable; safe messages; auth/network/rate_limited unreachable | `::test_git_failure_*`, `::test_not_found_messages_*`, `tests/test_local_contract.py::test_local_only_produces_reachable_error_kinds` |
| offline / no writes | allowlist, PATH shim, repository unchanged | `::test_only_local_git_subcommands_*`, `::test_every_read_operation_uses_an_allowed_subcommand`, `::test_reads_leave_the_repository_untouched` |
| environment | dropped `GIT_*`, prompt disabled, system config ignored | `::test_git_environment_is_hardened` |

## Acceptance → test mapping

| Acceptance | Test |
|---|---|
| 1 · full `RemoteAdapter` implementation | `tests/test_local_contract.py::test_local_covers_every_adapter_op`, `::test_local_adapter_is_a_remote_adapter` |
| 2 · name / default branch / head sha | `tests/test_local_adapter.py::test_get_repo_for_a_normal_worktree` (head sha = default-branch `Ref.sha` from `listRefs`, compared to `git rev-parse HEAD`), `::test_get_repo_of_an_empty_repository`, `::test_get_repo_of_a_detached_head`, `::test_get_repo_of_a_bare_repository` |
| 3 · tree / file / README | `::test_get_tree_is_flat_recursive_and_matches_git_ls_tree`, `::test_get_file_returns_blob_text`, `::test_get_readme_finds_root_readme_in_documented_order` |
| 4 · commits + pagination | `::test_list_commits_matches_git_rev_list_order`, `::test_list_commits_fields_match_the_commit_object`, `::test_list_commits_pagination_visits_each_commit_once`, `::test_list_commits_foreign_cursor_is_conflict`, `::test_list_commits_malformed_cursor_is_conflict`, `::test_list_commits_moved_ref_between_pages_is_conflict` |
| 5 · capability honesty | `::test_write_ops_are_forbidden_with_permission_denied` (parametrised over the 3 write ops), `::test_capabilities_are_read_only`, `tests/test_local_contract.py::test_local_write_ops_differ_from_the_fake` |
| 6 · no network / no writes | `::test_only_local_git_subcommands_are_allowed`, `::test_every_read_operation_uses_an_allowed_subcommand` (PATH shim), `::test_reads_leave_the_repository_untouched`, `::test_source_imports_are_local_only` |
| 7 · normalised errors + safe messages | `::test_get_tree_missing_ref_is_not_found`, `::test_get_file_missing_path_is_not_found`, `::test_git_failure_maps_to_platform_without_leaking_paths`, `::test_not_found_messages_do_not_contain_the_repository_root`, `::test_deleted_repository_reads_are_not_found`, `::test_get_file_binary_is_platform`, `::test_get_file_non_utf8_text_is_platform` |
| 8 · same contract as the fake, divergence asserted | `tests/test_local_contract.py::test_local_op_contract` (one structural check per operation, same table keys as G01's `OP_CONTRACT`), `::test_local_shares_the_fake_cursor_semantics`, `::test_local_write_ops_differ_from_the_fake` |
| 9 · gates / codemap / layers / reserve injections | `bash scripts/check.sh all` + evidence §7; `tests/test_reverse_checks.py` G06 rows; `tests/test_gate_layers.py::test_real_repository_is_clean` |

## Files touched

- new `src/postel_studio/remote/local.py`
- new `tests/test_local_adapter.py`, `tests/test_local_contract.py`
- edit `tests/test_remote_contract.py` (file-set / IO-scan / outside-import assertions now account for
  the one documented exception)
- edit `tests/test_bind.py` (the project-wide "only these files spawn subprocesses" guard registers
  `remote/local.py`; the AST assertions apply to it too)
- edit `tests/test_reverse_checks.py` (append-only: 5 G06 injections)
- edit `docs/design/17-remote-protocol.md` (new §4.1 amendment for the local adapter's shipped
  shape; the GitHub rows of §4 are untouched)
- new this document
- edit `docs/codemap/03-modules/remote.md`, `docs/codemap/03-modules/README.md`,
  `docs/codemap/README.md`, `docs/codemap/02-layers.md`, `docs/codemap/06-pitfalls.md`
- edit `scripts/gate-layers.py` (one `LAYERS` registration + one forbidden-tuple)

## Prohibitions

- No network, no `fetch`/`push`/`pull`/`clone`/`remote`/`submodule` subcommands, no credential
  prompts (D13).
- No write to the repository (D13/D16).
- No fake PR/issue/review/comment data and no silent success on write operations (D11/D12).
- No new error kinds and no change to 07 §1.3 (09 §2.2).
- No rendering, escaping, marker parsing or line-ending normalisation (D14).
- Do not touch `runtime/`, `storage/`, `web/`, `pyproject.toml`, `uv.lock`; the only `src/` change is
  the new adapter file, the only `scripts/` change is the layer-gate registration.
- Do not loosen G01's assertions to make the new file fit: the six other `remote/` files stay IO-free
  and have their scans narrowed to "all files except `local.py`", never deleted.

## Not done / not verified

- **Not done**: local comment storage and a `comment` capability — deliberately **not** an adapter
  op: 17 §4.1 (the G06 amendment) records that local review comments are review-domain data
  (`review_comments`, doc 18 §3.2) served by the V04 review path, not a PRP comment store (Q2
  closed); G06 delivers the repository half and the adapter declares no `comment`, so writes are
  `forbidden` and there is no fake success. Also not done: GitHub adapter / HTTP (G02–G04), marker
  parse/render (G05), cross-adapter conformance runner (G07), ETag/caching (G02/G04), app/WS wiring
  (no caller in this slice), code page (V01).
- **Not done**: a `head_sha` field on `RepoRef` — 17 §2 has none, so the head commit is exposed as
  the default-branch `Ref.sha` from `listRefs` (open question Q1).
- **Not verified**: behaviour under a `git` that hangs (the timeout path is implemented and mapped
  to `platform`, but there is no test that spends 5 s sleeping on purpose); non-UTF-8 ref/path names
  (mapped to `platform` by the decode guard; the boundary belongs to G07's cross-platform matrix and
  06 U15's follow-up); linked-worktree + submodule combination (each is tested separately).

## Open questions

| # | Question | Owner | Default in this slice |
|---|---|---|---|
| Q1 | Should `RepoRef` gain `head_sha` (17 §2 has no head field, but "getRepo returns head sha" is a natural expectation)? | 17/G07 | no field change; head = default-branch `Ref.sha` from `listRefs`, verified against `git rev-parse HEAD` |
| Q2 | 17 §4 sketches a local adapter with `read + comment` backed by a local comment store — when does the store land? | ✅ **closed (G06 amendment in 17 §4.1)** | repository reads only; `comment`/`pull_request`/`review` off; writes `forbidden`; local review comments are review-domain data (`review_comments`, doc 18 §3.2) served by V04, not an adapter op |
| Q3 | Should a moved ref invalidate an in-flight commit page (current answer: yes, `conflict`) or pin the page to the first page's commit? | G07 | sha-bound cursor → `conflict`, matching G01 D8's "restart from page one"; `::test_list_commits_moved_ref_between_pages_is_conflict` pins it |
| Q4 | Root README candidate order: G06 defines 13 names; if a later slice needs `docs/README` fallback or case-insensitive matching, amend 17 first | G07/V01 | documented list in D8, root only, case-sensitive |

## 7. Executable evidence

> Every number below is pasted from a real run of the command above it (09 §3.4), from the worktree
> root, after rebasing onto `main` = `0f72246` (G02 GitHub auth/vault/read adapter merged). The spec itself is the first
> commit of the branch (09 §1.1, the spec-first run below proves it); this evidence section was
> filled from runs made before the merge request, never from memory.

```bash
# 1) 09 §1.1: the repo's own guard accepts this slice as spec-first
python3 scripts/check-spec-first.py; echo "rc=$?"
```

```text
base: 0f72246669842ad3c8c9425d0192e1d716abb7e6  head: 68da8b7466a06f454ad63ce3636319c47bb1a718
first commit: b7f0ad1e67 docs(g06): spec for the offline local git adapter
spec files in first commit: ['docs/design/issues/G06-local-adapter.md']
✅ 09 §1.1 spec-first OK
rc=0
```

```bash
# 2) the subprocess adapter tests (real temp git repos; the git CLI is the ground truth)
uv run python -m pytest --no-cov -o addopts= -q tests/test_local_adapter.py tests/test_local_contract.py
```

```text
105 passed in 4.62s
```

```bash
# 3) 09 §2.1: the five G06 reverse injections (each must turn its named test red)
uv run python -m pytest --no-cov -o addopts= -q tests/test_reverse_checks.py -k "G06"
```

```text
5 passed, 115 deselected in 1.64s
```

```bash
# 4) every pre-existing reverse injection is still standing (append-only file)
uv run python -m pytest --no-cov -o addopts= -q tests/test_reverse_checks.py
```

```text
120 passed in 41.93s
```

```bash
# 5) the full gate
bash scripts/check.sh all; echo "rc=$?"
```

```text
Required test coverage of 60.0% reached. Total coverage: 89.34%
1354 passed, 1 skipped in 230.86s (0:03:50)
✅ test
=== docs ===
✅ 文档门禁通过（md 文件 87 / 内联行号 94 / 模块符号行 700 / 模块符号跳过 93 / 符号行 15 / 行数表 46 / 链接 453 / 页面 id 1）
✅ docs
=== layers ===
✅ 层依赖门禁通过（57 个模块，57 条登记）
✅ layers
=== codemap ===
✅ 代码与代码地图同时改动
✅ codemap
=== secrets ===
未发现凭据
✅ secrets

质量门禁全部通过
rc=0
```

```bash
# 6) layer gate alone (the seventh remote registration and its third forbidden tier)
uv run python scripts/gate-layers.py
```

```text
✅ 层依赖门禁通过（57 个模块，57 条登记）
```
