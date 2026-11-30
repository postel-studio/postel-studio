# V06 · Remote sync — fetch, push, divergence states, never force

- **Milestone** M4 · **Lane** D (repo domain) · **Depends on** V01 (repo service, merged `c01c1b3`),
  V03 (workstreams, merged `c130086`), V02 (worktrees, merged `787f2aa`), G02 (GitHub
  service/vault, merged), G04 (GitHub write, merged `…`), D02 (schema v9 `repos`/`workstreams`,
  merged).
- **User path**: a Bot has commits on `bot/<slug>/<ulid>`; the user presses **push** and the branch
  appears on `origin` — with honest preconditions (commits exist, remote reachable, not diverged,
  never the default branch) and **no force, ever**; the same panel fetches and tells the user, as
  data, "3 new commits on main", "your branch and the remote branch have both moved (local `a1b2`,
  remote `c3d4`) — rebase before pushing", "the remote branch was deleted", "the remote is
  unreachable", or "your GitHub account needs re-authorising".

This slice is the **sync service only**: no WS method, no HTTP route (`D04b` owns the frames), no
web page (U05/U06), no schema change, no rebase, no PR creation (`remote.pr.create` is G04's
operation and a later UI slice's button; this slice reports **PR readiness** as data).

## 1. In scope

1. **fetch** (`SyncService.fetch`): update `refs/remotes/origin/*` for a bound repo from its
   `origin` — a URL for a GitHub-bound repo or a **local path** for a local-bound repo — by running
   a real `git fetch` with explicit refspecs, and report the new commits on the **default branch**
   and on the **workstream branch**. It never mutates the working tree, the index, or local
   branches.
2. **push** (`SyncService.push`): push a **workstream** branch with honest preconditions (the
   branch has commits over its recorded base, the remote is reachable, the push is a
   fast-forward, the branch is not the default branch), **never force**, and report whether the
   branch already existed remotely before the call (PR readiness) plus whether the checkout is
   dirty (uncommitted work is *not* part of the push).
3. **States as data**: `UP_TO_DATE`, `UPDATED`, `PUSHED`, `NO_COMMITS`, `DIVERGED` (with local and
   remote shas + the commit counts on each side), `REMOTE_GONE`, `BRANCH_MISSING`,
   `DEFAULT_BRANCH`, `AUTH`, `UNREACHABLE`, `NO_REMOTE` — a typed, frozen result the UI renders.
   Remote outcomes are **never** exceptions; only bad input / a broken repo row / a missing `git`
   binary raise, and those use existing 07 §1.3 codes.
4. **Credential boundary**: the only credential path is G02's service/vault. The sync service
   receives an injected `RemoteAuthSource` and passes the *child-environment additions* to the
   `git` subprocess; the token never appears in argv, a result, an event, an exception or a log.
   Every failure message is a fixed constant (no git text, no URL, no path); a remote URL that
   reaches a result goes through `security.redact.redact`.
5. **Events** `sync.started` / `sync.finished` / `sync.failed` and
   `remote.push.started` / `remote.push.finished` / `remote.push.failed` through the injected
   publisher. Payloads carry ids, branch names, shas, counts and the state — no path, no URL, no
   credential.
6. Real-git, real-bare-remote tests (a bare repo on disk is `origin`, no network) including a real
   loopback HTTP server for the credential-transport proof; codemap; layer registration; two
   reverse injections; this spec.

## 2. Out of scope

- WS methods / payload casing / `ERROR_TEXT` rows / gateway wiring (`D04b`). The service raises a
  typed error with an existing 07 §1.3 code and never imports `api/`.
- `remote.pr.create` itself (G04) — this slice only answers "is the branch there, and does it have
  commits the default branch does not" (`pr_ready`).
- Rebase, merge, WIP checkpoint, `reset`, branch deletion, PR comment/review (V04/V05, V02, G04).
- Fetching *tags*, submodules, or every branch: only the refs this repo needs (default branch +
  workstream branch) are fetched; tags/submodules are disabled (`--no-tags`,
  `--no-recurse-submodules`).
- SSH-authenticated remotes: the injected credential is an HTTP header; an `ssh://` / `git@`
  remote runs without any injected credential (the user's own agent decides), and a failure there
  is `UNREACHABLE` unless the auth source positively says `AUTH`. Documented in D6.
- Any schema change: no columns, no tables, no migration. Sync state is **derived**, never stored.

## 3. Rulings (contracts; implementers must not change them unilaterally)

### D1 — Four new files, one additive token accessor

| File | Layer | Job |
|---|---|---|
| `src/postel_studio/domain/sync.py` | L0 (pure) | `SyncState` closed set + per-state fixed messages, `AuthAvailability`, `BranchSync` / `FetchResult` / `PushResult`, pure helpers (default-branch guard, divergence predicate, porcelain-flag → state) |
| `src/postel_studio/gitops/sync.py` | L0 (subprocess) | the **only** network git surface: `ls-remote` probe, `fetch`, `push` — literal argv, `shell=False`, timeout, hardened env, `--porcelain` parsing, `PUSH_FLAGS` with **no force token ever** |
| `src/postel_studio/sync_service.py` | L3 (orchestration) | `fetch` / `push`, preconditions, state mapping, redaction, events, `RemoteAuthSource` Protocol |
| `src/postel_studio/remote/github/git_credentials.py` | L0 (GitHub leaf) | `GitHttpCredential` (repr-hidden) + `GitHubCredentials`: G02 `status()` → availability, G02 token → `GIT_CONFIG_*` header env, G02 normalised errors → `AUTH` / `NETWORK` |

`gitops/repo.py` gains **one new function** (`divergence`), additive, no existing line touched: the
same single "read-only probe" surface V03/V04 already use (the assignment allows exactly this).
`remote/github/service.py` gains **one additive method** (`git_credential`) so the vault → token
path stays single: the credential is built from `_token_for_request()` (which already refreshes on
expiry), never from a second vault read. `gitops/worktree_provider.py`, `storage/worktree_store.py`
and `orchestrator.py` are **not touched** (another slice owns them).

### D2 — Fetch is a `git fetch` over explicit refspecs, and the working tree is frozen

Order (each step can only *observe*, until the fetch itself writes tracking refs):

1. resolve the repo root and refuse a non-usable repo (`REPO_NOT_BOUND`);
2. resolve the remote URL: `git config --get remote.origin.url` (through `gitops.origin_url`), else
   the binding (§ D6) — no origin and no binding ⇒ **state `NO_REMOTE`** (not an error: a local repo
   without a remote is normal);
3. probe the remote once with `git ls-remote --symref <url> HEAD refs/heads/<default>
   refs/heads/<workstream>`: this single call answers "reachable?", "which refs exist?", "where do
   they point?", and "what is the remote's default branch". A failure here is classified
   `AUTH` / `UNREACHABLE` (D6) — no fetch is attempted;
4. `git fetch --no-tags --no-recurse-submodules <url> +refs/heads/<d>:refs/remotes/origin/<d>
   [+refs/heads/<w>:refs/remotes/origin/<w>]` — only refs the probe says exist (fetching an absent
   ref is exit 128; measured). The `+` forces the **local tracking ref** to follow the remote even
   after a remote rewrite: it never pushes anything and never touches a local branch;
5. re-read the local branch tips and compute the per-branch state + counts.

The working tree, index and local branches are byte-identical before and after (asserted by a test
that snapshots `git status --porcelain`, `rev-parse HEAD` and `for-each-ref refs/heads/`). Fetching
while the checkout is dirty is allowed and changes nothing.

### D3 — Push: preconditions are checks, the push is the only write, and there is no force

`push(repo_id, workstream_id)`:

| # | Check (in this order) | Refusal state |
|---|---|---|
| A | repo row exists + usable | `REPO_NOT_BOUND` (error) |
| B | workstream row exists and belongs to the repo | `INVALID_PARAMS` (error) |
| C | remote resolves | `NO_REMOTE` |
| D | the workstream branch exists in git | `BRANCH_MISSING` |
| E | the branch is **not** the recorded default branch nor the remote's default branch | `DEFAULT_BRANCH` |
| F | the branch has commits over its recorded base (`rev-list --count base..head > 0`) | `NO_COMMITS` |
| G | credential availability (`NEEDS_AUTH` ⇒ refuse before any network call) | `AUTH` |
| H | remote probe (`ls-remote`) | `AUTH` / `UNREACHABLE` |
| I | remote branch absent ⇒ new branch; equal tip ⇒ `UP_TO_DATE`; remote tip is an ancestor of local ⇒ fast-forward ⇒ push; otherwise | `PUSHED` / `UP_TO_DATE` / `DIVERGED` |
| J | before pushing, re-assert `DEFAULT_BRANCH` against the **remote** default | `DEFAULT_BRANCH` |
| K | `git push --porcelain --no-follow-tags --no-recurse-submodules <url> refs/heads/<b>:refs/heads/<b>`; git itself refuses a non-fast-forward (belt and braces behind I) | `PUSHED` / `DIVERGED` |
| L | re-probe `ls-remote` to report the remote tip the server actually accepted | — |

`PUSH_FLAGS`/refspec construction are **tested invariants**: no `--force`, `-f`, `--mirror`,
`--delete`, `--prune`, and no `+` prefix on the push refspec — asserted on the argv the module
builds *and* statically over the module's source. The force-free refspec is also what makes git
refuse a non-fast-forward instead of overwriting somebody's commits.

Ordering note: E and J are deliberately the same rule at two moments — before any network call (so
a default-branch push never leaves the machine) and again after the probe (the remote's default
branch may differ from the recorded one, and a remote that renamed `master`→`main` must not be
force-updated by a stale local guess).

### D4 — A dirty checkout does not block a push, and the result says so

A push sends a **commit**, not the working tree, so uncommitted work is simply not included. The
honest answer is a successful push with `dirty=True` (and a test proving the uncommitted file never
reaches the remote and stays uncommitted locally). Refusing would be a worse lie: it would suggest
the branch is unpushable when it is perfectly pushable. `NO_COMMITS` (F) is what protects the user
from pushing an empty branch, not dirtiness.

### D5 — States are data; only input/repo/git-integrity failures raise

The closed state set (frame strings are these `snake_case` values):

| state | fetch | push | fields the UI needs |
|---|---|---|---|
| `up_to_date` | yes | yes | — |
| `updated` | yes (new commits fetched) | — | `remote_only` count |
| `pushed` | — | yes | `local_sha`, `remote_sha_after`, `remote_branch_existed`, `pr_ready` |
| `no_commits` | — | yes | `local_sha == base_sha` |
| `diverged` | yes (both sides moved) | yes (non-fast-forward) | `local_sha`, `remote_sha_before`, `local_only`, `remote_only` |
| `remote_gone` | yes (tracking ref existed, remote ref is gone) | — | `local_sha`, `remote_sha_before` (last known) |
| `branch_missing` | yes / yes | `local_sha=None` |
| `default_branch` | — | yes (refused before any network call) | `branch` |
| `auth` | yes | yes | `detail` = fixed message |
| `unreachable` | yes | yes | `detail` = fixed message |
| `no_remote` | yes | yes | — |

`SyncServiceError` is raised **only** for: malformed ids / unknown repo row / unknown workstream row
(`INVALID_PARAMS`), an unusable repo path (`REPO_NOT_BOUND`), `git` missing (`ADAPTER_UNAVAILABLE`),
`git` timed out (`INTERNAL`), non-UTF-8 git output (`NOT_SUPPORTED`). No new 07 §1.3 code is added
(09 §2.2): every remote outcome is data.

### D6 — The credential boundary is G02's, and `AUTH` is decided by G02's taxonomy

`RemoteAuthSource` (Protocol, injected):

```python
def availability(self, url: str) -> AuthAvailability        # connected | needs_auth | not_required | unknown
def credential(self, url: str) -> Mapping[str, str]         # child-env additions; {} when not required
def classify_failure(self, url: str) -> AuthAvailability    # asked only after a failed git command
```

- A URL that is not an HTTP(S) URL (a **local path**, `file://`, `ssh://`, `git@host:path`) is
  `not_required`: no header is injected, and a failure is `UNREACHABLE` unless the source says
  `AUTH`. SSH credential handling is deliberately out of scope (D2/§2): the user's agent owns it.
- For an `http(s)` URL the shipped implementation is `remote/github/git_credentials.GitHubCredentials`
  over G02's `GitHubService`: availability = `service.status()` (`connected` ⇒ `CONNECTED`,
  `needs_reauth` / `disconnected` ⇒ `NEEDS_AUTH`, unreadable account ⇒ `NEEDS_AUTH`); the
  credential is `Authorization: Basic base64("x-access-token:" + token)` delivered as
  `GIT_CONFIG_COUNT/KEY_0/VALUE_0` (`http.<url>.extraHeader`) in the **child environment** — never
  in argv, never in a file, never in a message. `classify_failure` calls one G02 read
  (`service.get_repo()`, itself refresh-on-401) and maps `RemoteErrorKind.AUTH` → `AUTH`,
  `NETWORK` → `UNREACHABLE`, anything else → `UNREACHABLE`.
- `NEEDS_AUTH` refuses **before** any network call: attempting an unauthenticated request against a
  private repo burns rate limit and produces a worse message than "reconnect your account".
- `security.redact.redact` runs over any remote URL that reaches a result (`remoteUrl`), **plus**
  `sync_service.scrub_remote_url`, which also drops URL *userinfo* (`https://user:pw@host/r.git`). The
  shared redactor only knows token *shapes*, and a plain password is not one — so at the one place
  where we know we are looking at a URL, the userinfo is removed outright rather than masked (a mask
  still leaks length and shape). Every message this slice produces is a module constant (no user
  input at all).
- **What the child-env transport does and does not promise** (stated honestly — a wrong threat model
  is worse than none): the header lives in `GIT_CONFIG_VALUE_0`, so it never appears in
  `/proc/<pid>/cmdline` (`ps -o args`), in a `.git/config` write, in a log line, in a crash report,
  in shell history, or in an error message. It **is** readable from `/proc/<pid>/environ` by the
  **same user** while the child lives — same-user access already reads process memory and the vault
  keyfile, so that is not the boundary this defends. The boundary is: one credential source (G02),
  one transport (env, `GIT_CONFIG_*` keys only, single-line values), one helper policy
  (`-c credential.helper=`), one redactor at the exit.
- **401 vs unreachable**: git's stderr is **discarded inside `_run_sync`** and never becomes a
  message (it is localized — measured in zh_CN — and can quote the URL). A failed command is
  classified by asking the injected source (`classify_failure`), whose `AUTH` answer becomes
  `SyncState.AUTH` ("reconnect the account") and whose `unknown` answer becomes
  `SyncState.UNREACHABLE` ("could not get through"). A 401 therefore never degrades into a generic
  "unreachable", and no git text — token-shaped or otherwise — reaches a result, an event or an
  exception. The `git` child gets
  `-c credential.helper=` so no stored helper/prompt can answer on our behalf, and
  `GIT_TERMINAL_PROMPT=0` (inherited from `gitops.git_env`) so it can never hang on a prompt.

### D7 — Only `origin` is fetched into, and only the two refs that matter

Tracking refs are written under `refs/remotes/origin/…` for both a real `origin` and a
binding-derived URL. Rationale: the UI, V01's readers and `git status` all agree that
`origin/<branch>` is "the remote's view"; writing under a second remote name would create two
truths. A repo whose remote is not named `origin` is not supported by this slice (`NO_REMOTE`) —
documented, not guessed.

### D8 — Divergence counts come from `rev-list --left-right --count`

`gitops.divergence(root, left, right)` returns `(left_only, right_only)` — commits reachable from
`left` but not `right`, and vice versa — or `None` when git cannot answer (missing object, unrelated
histories are *not* an error: an unrelated pair answers `(n, m)`). These two numbers are what the UI
needs to say "you are 2 ahead, they are 3 ahead" instead of a bare "diverged". The probe is
exit-code + two integers, never parsed prose (locale-proof), and it never writes.

## 4. Boundary matrix (enumerated from the data model and the protocol, not the happy path)

Entities: `repos` row (exists / path gone / no default branch), binding (`local` / `github` with
owner+name / github without owner), git repo (branch exists / missing / 0 commits / dirty),
remote (a real local bare repo / a missing path / an http URL that answers 401 / an http URL that
refuses the connection / no `origin` at all), credential (connected / needs re-auth / not required).

| # | Situation | Expected |
|---|---|---|
| B1 | fetch, remote has new commits on the default branch | `updated`, `remote_only > 0`, tracking ref moved, local branch + HEAD untouched |
| B2 | fetch, remote has new commits on the workstream branch | workstream `updated`, `remote_only > 0` |
| B3 | fetch, nothing new | `up_to_date`, both counts 0 |
| B4 | fetch with a dirty checkout (untracked + modified file, staged hunk) | succeeds, `git status --porcelain`/HEAD/index byte-identical afterwards |
| B5 | fetch, remote branch deleted after a previous push | workstream `remote_gone`, `remote_sha` = last known tip, tracking ref left alone |
| B6 | fetch, workstream branch never pushed | workstream `remote_gone`? **no**: `branch_missing` when the local branch does not exist, `remote_gone` when the *tracking* ref existed; a local branch that exists but was never pushed is `up_to_date` with `remote_sha=None` |
| B7 | fetch, no `origin` and no binding owner/name | `no_remote` |
| B8 | fetch, `origin` is a path that does not exist | `unreachable`, `detail` = fixed message |
| B9 | fetch, `origin` is an http URL answering 401 | `auth` (G02 classifier) |
| B10 | fetch, http URL refusing the connection | `unreachable` |
| B11 | fetch, GitHub binding with no connected account | `auth`, **no git command runs** |
| B12 | fetch, local and remote both moved | workstream `diverged`, both shas + both counts |
| B13 | fetch, local branch ahead only (`local_only > 0`, `remote_only = 0`) | `up_to_date` with `local_only > 0` (nothing new arrived; the UI shows "unpushed") |
| B14 | fetch, unknown repo / unusable repo path | `INVALID_PARAMS` / `REPO_NOT_BOUND` (errors) |
| B15 | fetch, malformed repo id | `INVALID_PARAMS`, no git command |
| B16 | push, new branch | `pushed`, `remote_branch_existed=False`, `pr_ready=True`, `ls-remote` shows the exact local sha |
| B17 | push, remote branch already at the same sha | `up_to_date`, `remote_branch_existed=True`, no push command needed |
| B18 | push, remote tip is an ancestor (fast-forward) | `pushed`, remote tip = local tip |
| B19 | push, diverged | `diverged`, **remote untouched** (before/after `ls-remote` equal), both shas + counts |
| B20 | push, branch == recorded default branch | `default_branch`, no git network command at all |
| B21 | push, branch != recorded default but == the remote's default (renamed upstream) | `default_branch` after the probe, remote untouched |
| B22 | push, branch tip == recorded base (no commits) | `no_commits`, remote untouched |
| B23 | push, branch not in git | `branch_missing` |
| B24 | push, dirty checkout | `pushed` + `dirty=True`; the uncommitted file is absent from the remote and still dirty locally |
| B25 | push, remote branch was deleted after a previous push | `pushed`, `remote_branch_existed=False` (the push recreates it), `pr_ready=True` |
| B26 | push, no `origin` | `no_remote` |
| B27 | push, unreachable / 401 remote | `unreachable` / `auth` |
| B28 | push, GitHub binding without an account | `auth`, no git command |
| B29 | push, unknown workstream / workstream of another repo | `INVALID_PARAMS` / `WORKTREE_CONFLICT`-free: `INVALID_PARAMS` (it is an id problem, not a state) |
| B30 | push, `git` binary missing | `ADAPTER_UNAVAILABLE` (error), remote untouched |
| B31 | any push | the argv contains no force token: `--force`, `-f`, `--mirror`, `--delete`, `--prune`, `+refspec` |
| B32 | any fetch/push | no event, result or exception contains a path, a raw remote URL with credentials, or a token |
| B33 | workstream branch pushed, then `fetch` on a repo whose checkout is on another branch | the fetch still reports both branches and does not switch the checkout |
| B34 | workstream in an abandoned state | push still allowed (commits are kept by design, doc 19 §2) |
| B35 | empty repository (0 commits, no default-branch ref) | `branch_missing` / `no_remote` as applicable — never a fabricated sha |

## 5. Acceptance → test mapping

Test file `tests/test_sync.py` — real `git` executable, a real **bare repository on disk** as
`origin` (no network), real directories, real `repos`/`workstreams` rows in a real SQLite file. The
credential transport is proven against a real loopback `http.server` (D6/B9/B10).

| Acceptance | Test |
|---|---|
| A1 · push a workstream branch and see it appear on the remote | `::test_push_sends_the_branch_and_it_appears_on_the_remote` |
| A2 · new branch ⇒ PR readiness reported honestly | `::test_push_reports_pr_readiness_for_a_new_branch` |
| A3 · push of an already-pushed branch is `up_to_date` and sends nothing | `::test_push_of_an_already_pushed_branch_is_up_to_date` |
| A4 · fast-forward push moves the remote tip | `::test_push_fast_forwards_the_remote_branch` |
| A5 · fetch after a remote-side commit reports the new commits | `::test_fetch_reports_new_commits_on_the_default_branch`, `::test_fetch_reports_new_commits_on_the_workstream_branch` |
| A6 · fetch never mutates the working tree | `::test_fetch_does_not_mutate_the_working_tree` |
| A7 · fetch with nothing new is `up_to_date` | `::test_fetch_reports_up_to_date_when_nothing_changed` |
| A8 · diverged branch reports `DIVERGED` with both shas and refuses to push | `::test_diverged_branch_reports_diverged_and_refuses_to_push`, `::test_fetch_reports_divergence_on_both_sides` |
| A9 · deleted remote branch reports `REMOTE_GONE` | `::test_fetch_reports_remote_gone_after_the_branch_is_deleted` |
| A10 · up-to-date / empty branch / default-branch push attempt / dirty worktree | `::test_push_refuses_a_branch_with_no_commits`, `::test_push_refuses_the_default_branch`, `::test_push_refuses_the_remote_default_branch`, `::test_push_with_a_dirty_checkout_pushes_only_commits` |
| A11 · no remote / unreachable remote / auth | `::test_fetch_reports_no_remote`, `::test_fetch_reports_unreachable_remote`, `::test_fetch_reports_auth_without_touching_the_network`, `::test_push_reports_auth_and_unreachable` |
| A12 · the force flag never appears in the argv | `::test_push_never_builds_a_force_command`, `::test_push_module_has_no_force_token` |
| A13 · the credential is a child-env header, and a rejected one is `AUTH` with nothing leaked | `::test_authenticated_fetch_sends_the_header_and_never_leaks_it`, `::test_rejected_credential_is_auth_and_redacted` |
| A14 · states are data, errors are registered codes | `::test_remote_states_are_data_not_exceptions`, `::test_every_code_this_slice_raises_is_registered` |
| A15 · events carry ids/shas/state only | `::test_events_carry_no_paths_urls_or_credentials`, `::test_sync_failed_event_precedes_the_raised_error` |
| A16 · abandoned workstream can still be pushed | `::test_abandoned_workstream_can_still_be_pushed` |
| A17 · closure of the state vocabulary and immutability of the results | `::test_state_vocabulary_is_closed_and_snake_case`, `::test_typed_results_are_immutable` |
| A18 · gates / layers / codemap / reverse injections | `bash scripts/check.sh all`, `tests/test_reverse_checks.py` V06 rows |
| A19 · the flag tuple and its guard, separately from the argv | `::test_push_flags_have_no_force_flag` |
| A20 · the credential triple itself (URL scope, single header, newline refused) | `::test_credential_environment_is_a_scoped_single_header`, `::test_credential_availability_matches_the_domain_enum`, `::test_credentials_source_classifies_with_g02_taxonomy` |
| A21 · the pure predicates D3/D5 stand on | `::test_pure_helpers_are_the_documented_rules` |
| A22 · git's own non-fast-forward lock (the second "never force") | `::test_push_diverged_branch_is_refused_by_git_too` |
| A23 · re-push after an upstream deletion recreates the branch | `::test_push_recreates_a_deleted_remote_branch` |
| A24 · missing local branch / no remote on the push path | `::test_fetch_reports_branch_missing`, `::test_push_reports_no_remote` |
| A25 · the default-branch refusal does not even ask the credential source | `::test_default_branch_push_never_runs_git` |
| A26 · ids: malformed / unknown / foreign / broken repo | `::test_unknown_and_foreign_workstreams_are_rejected`, `::test_unknown_and_broken_repos_are_rejected` |
| A27 · infrastructure failures are typed, not swallowed | `::test_git_missing_is_adapter_unavailable`, `::test_gitops_env_is_shared_with_the_network_commands` |
| A28 · a never-pushed branch, and a detached checkout | `::test_fetch_of_a_branch_the_remote_never_had`, `::test_fetch_from_a_detached_worktree_reports_both_branches` |
| A29 · the panel's "remote" row (origin first, redacted) and the binding fallback | `::test_remote_url_prefers_origin_and_redacts_it`, `::test_github_binding_supplies_the_url_when_origin_is_absent` |
| A30 · the counts the UI renders, and idempotence of a fetch | `::test_push_result_reports_the_counts_the_ui_needs`, `::test_fetch_result_is_the_same_twice` |
| A31 · the additive `gitops.divergence` helper in isolation | `::test_gitops_divergence_helper_is_exact` |

## 6. Typed surface

```python
# domain/sync.py (pure)
class SyncState(StrEnum): up_to_date | updated | pushed | no_commits | diverged | remote_gone |
                          branch_missing | default_branch | auth | unreachable | no_remote
class AuthAvailability(StrEnum): connected | needs_auth | not_required | unknown
STATE_MESSAGES: dict[SyncState, str]          # fixed, user-facing, no user input
@dataclass(frozen=True, slots=True) class BranchSync:
    branch: str; state: SyncState
    local_sha: str | None; remote_sha: str | None
    local_only: int; remote_only: int
    remote_branch_existed: bool; default_branch: bool
@dataclass(frozen=True, slots=True) class FetchResult:
    repo_id: str; state: SyncState; remote_url: str | None
    default: BranchSync; workstream: BranchSync | None
    fetched_at: float; detail: str | None
@dataclass(frozen=True, slots=True) class PushResult:
    repo_id: str; workstream_id: str; branch: str; state: SyncState
    pushed: bool; dirty: bool; pr_ready: bool
    local_sha: str | None; remote_sha_before: str | None; remote_sha_after: str | None
    remote_branch_existed: bool; local_only: int; remote_only: int
    base_sha: str; detail: str | None
def is_default_branch(branch: str, *defaults: str | None) -> bool
def is_diverged(local_only: int, remote_only: int) -> bool
def is_push_ready(local_sha, remote_sha, branch, *defaults) -> bool

# gitops/sync.py (subprocess: the only network git surface)
SYNC_TIMEOUT_SECONDS = 30.0
FETCH_FLAGS: tuple[str, ...]        # --no-tags --no-recurse-submodules
PUSH_FLAGS: tuple[str, ...]         # --porcelain --no-follow-tags --no-recurse-submodules
FORBIDDEN_PUSH_TOKENS: frozenset[str]   # --force -f --mirror --delete --prune +
UNTRACKED / TRACKING_PREFIX = "refs/remotes/origin/"
@dataclass(frozen=True, slots=True) class RemoteRefs: refs: Mapping[str,str]; default_branch: str | None
@dataclass(frozen=True, slots=True) class PushReport: new_branch: bool; up_to_date: bool;
                                                     rejected: bool; forced: bool; ref: str
def remote_refs(root, url, refs, *, env=None) -> RemoteRefs | None       # ls-remote, None = failed
def fetch_refs(root, url, refspecs, *, env=None) -> bool
def push_ref(root, url, src, dst, *, env=None) -> PushReport | None      # argv built here, no force
def tracking_tip(root, branch) -> str | None

# sync_service.py (L3)
class SyncServiceError(Exception): code, message
class RepoFactsSource(Protocol)      # get(repo_id) -> Repo | None        (RepoStore)
class RepoPolicySource(Protocol)     # get(repo_id) -> BoundRepo | None   (RepoBindingStore)
class WorkstreamFactsSource(Protocol)  # get(workstream_id) -> WorkstreamRecord | None (V03 store)
class RemoteAuthSource(Protocol)     # availability / credential / classify_failure
class SyncService:
    def __init__(self, *, repos, bindings, workstreams, auth=None, clock=time.time, emit=None)
    def fetch(self, repo_id, *, workstream_id=None) -> FetchResult
    def push(self, repo_id, *, workstream_id) -> PushResult
    def remote_url(self, repo_id) -> str | None     # resolved + redacted, for the panel's "remote" row
```

## 7. Files touched

- new `src/postel_studio/domain/sync.py`, `src/postel_studio/gitops/sync.py`,
  `src/postel_studio/sync_service.py`, `src/postel_studio/remote/github/git_credentials.py`
- edit `src/postel_studio/gitops/repo.py` (**one additive function** `divergence`)
- edit `src/postel_studio/remote/github/service.py` (**one additive method** `git_credential`)
- new `tests/test_sync.py`
- edit `tests/test_reverse_checks.py` (append-only: 2 V06 rows)
- edit `scripts/gate-layers.py` (4 registrations)
- edit `docs/codemap/`: new `03-modules/sync.md`, rows in `03-modules/README.md`,
  `README.md` reading tree, `02-layers.md` (files + edges), `01-overview.md` (no request path —
  no frame is added), `05-change-impact.md` (security rows)
- new this document
- **nothing** in `gitops/worktree_provider.py`, `storage/worktree_store.py`, `orchestrator.py`,
  `storage/db.py`, `api/`, `web/`, `runtime/`

## 8. Reverse injections (09 §2.1)

Appended to `tests/test_reverse_checks.py` (append-only; earlier waves' rows are kept).

| # | Injected defect (file / snippet) | Must turn red |
|---|---|---|
| V06 #1 | `gitops/sync.py`: `PUSH_FLAGS` grows `--force` — the one command that could rewrite somebody's history | `tests/test_sync.py::test_push_never_builds_a_force_command` |
| V06 #2 | `sync_service.py`: the default-branch guard (check E/J) is removed — a push to `main` reaches the remote | `tests/test_sync.py::test_push_refuses_the_default_branch` |

Both must fail on an **assertion**, not on a breakage-style red. #1 is the only enforcement of
"never force" outside git's own non-fast-forward refusal (a forced push *succeeds*, so no other
test can catch it); #2 is the only enforcement of "never push the default branch" — and it is the
dangerous one, because `git push origin main` is a happy path for git.

## 9. Prohibitions

- No WS method / HTTP route / frame payload / page/DOM change (D04b/U05/U06 own those).
- No new 07 §1.3 code; no `ERROR_TEXT` edit; no 07/17/18/19 contract change.
- No edit to `storage/db.py`, `api/`, `web/`, `runtime/`, `gitops/worktree_provider.py`,
  `storage/worktree_store.py`, `orchestrator.py`; schema stays v10.
- No force push, no `--mirror`, no `--delete`, no `--prune`, no `+` on a push refspec; no pushing
  the default branch; no pushing a branch that is not the recorded workstream branch.
- No rebase / merge / reset / checkout / branch deletion / working-tree write anywhere in the slice.
- No credential in argv, a result, an event, an exception, a log line or a file; the only credential
  path is G02's service/vault, and the child git process receives it as environment only.
- No absolute path, no raw remote URL and no git stderr text in an exception message or an event
  payload (05 §4.2); remote URLs in results pass through `security.redact.redact`.
- No `shell=True`, no string-built command; `git` only through literal argv with a timeout and the
  hardened shared environment.

## 10. Not done / not verified

- **Not done**: `sync.*` / `remote.push.*` frames and their payload casing (D04b); the push button
  and the PR-create button (U05/U06 + G04); PR creation itself; ssh credential handling (D6/§2);
  tag/submodule/other-branch fetching (D2/§2); multi-remote repos (D7).
- **Not done**: any persisted sync state (no schema change, §2); the panel re-derives on read.
- **Not verified**: a real GitHub remote over the network (the credential transport is proven
  against a real loopback HTTP server and G02's fake GitHub service, not against github.com);
  ssh remotes; repositories whose remote is not named `origin` (refused as `NO_REMOTE`).
- **Not verified**: two processes pushing the same branch concurrently — git's own
  non-fast-forward refusal is the second lock (K) and is exercised by B19; no two-process race is
  executed.
- **Not verified**: git versions other than the CI one (`ls-remote --symref`, `--porcelain` push
  flags and `rev-list --left-right --count` are parsed by numeric/flag fields only, never prose).

## 11. Open questions

| # | Question | Owner | Default in this slice |
|---|---|---|---|
| Q1 | Should a repo whose `origin` is not named `origin` be supported (fetch into `refs/remotes/<name>/*`)? | D04b / V07 | no: `NO_REMOTE` (D7), one tracking-ref namespace |
| Q2 | `remote.pr.create` readiness includes "does the branch exist remotely" — should the *push* also create the PR? | G04/U05 | no: push reports readiness; creation is G04's operation behind a separate user action |
| Q3 | Should `NEEDS_AUTH` fall back to an unauthenticated attempt (public repos)? | G02/U07 | no: refusing before the network keeps the message honest and the rate limit intact (D6) |
| Q4 | Should fetch also update the local default branch (fast-forward it)? | V05/D04b | no: fetch writes tracking refs only; integration (V05) is the only writer of `main` |

## 12. Executable evidence (raw tails, 09 §3.4)

All commands run in `wt/v06` with `uv` (Python 3.12.15, git 2.53.0).

### 12.1 The two "never" rules, against a real bare remote

`uv run python /tmp/ev/demo.py` — a real work repo, a real bare remote on disk, a real SQLite row,
a real event sink (the script is a thin driver over the shipped service; the same assertions live in
`tests/test_sync.py`, this run exists to paste the *values*):

```
1) push a new workstream branch
  push: state=pushed pushed=True pr_ready=True remote_branch_existed=False dirty=False
   remote refs: refs/heads/bot/bot_01m8nsstvc9x85x7qre9szjx2b/01m8nsstvc4f6h1nck8zdmxx2w 74d5bbdfbbe7ca756189d813b3e56beac1bca418 | refs/heads/main 4aad9f38ea1fc11b24cae4426505428f9fe1fff4
   argv built: ['push', '--porcelain', '--no-follow-tags', '--no-recurse-submodules', '/tmp/v06-tree-n66q9vxp/remote.git', 'refs/heads/bot/…:refs/heads/bot/…']
   force tokens present: []
2) fetch after a remote-side commit on main
  fetch: state=updated remote_url='/tmp/v06-tree-n66q9vxp/remote.git' fetched_at=42.0
   default: state=updated local_only=0 remote_only=1
   working tree unchanged: True {'head': '74d5bbdfbbe7ca756189d813b3e56beac1bca418', 'status': ''}
3) diverged: both sides move on the workstream branch
   fetch: workstream state=diverged local_only=1 remote_only=1
  push: state=diverged pushed=False local_only=1 remote_only=1
   remote untouched by the refused push: True
4) default branch refusal
  push: state=default_branch pushed=False branch='main'
   remote untouched: True
5) remote branch deleted -> REMOTE_GONE
   workstream state=remote_gone remote_sha=9d655f79…
6) events: ['remote.push.started', 'remote.push.finished', 'sync.started', 'sync.finished', …]
```

Read it as five facts: the argv has **no** force token; a fetch moved a tracking ref and left HEAD and
`status` identical; a diverged push returned `DIVERGED` and the **remote's refs are byte-identical
before/after**; a `main` workstream row was refused with the remote untouched; and a deleted upstream
branch is `REMOTE_GONE` carrying its last known tip.

### 12.2 The suite

```
$ uv run pytest tests/test_sync.py -q
.....................................................                      [100%]
53 passed
```

### 12.3 The reverse injections (09 §2.1)

```
$ uv run pytest tests/test_reverse_checks.py -q -k "V06"
..                                                                       [100%]
2 passed
```

#1 removed the "never force" proof by adding `--force` to `PUSH_FLAGS`; #2 removed the "never push the
default branch" proof by making `_default_branch_state` return `None`. Both went red on an
**assertion** (the harness rejects `NameError`/`ImportError`-style reds).

### 12.4 The full gate

```
$ bash scripts/check.sh all
=== lint ===   ✅ lint
=== format === ✅ format
=== types ===  ✅ types
=== test ===   2322 passed, 1 skipped in 282.52s (0:04:42)
               ✅ test
=== docs ===   ✅ 文档门禁通过（md 文件 127 / 内联行号 130 / 模块符号行 1461 / 行数表 96 / 链接 803）
=== layers === ✅ 层依赖门禁通过（108 个模块，108 条登记）
=== codemap === ✅ 代码与代码地图同时改动
=== secrets === 未发现凭据 ✅ secrets
质量门禁全部通过
```

```
$ uv run python scripts/check-spec-first.py --base origin/main
first commit: 46f9425f91 docs(v06): remote sync spec — fetch/push, divergence states, never force
spec files in first commit: ['docs/design/issues/V06-remote-sync.md']
✅ 09 §1.1 spec-first OK
```

## 13. DoD checklist (09 §1–§4)

| # | Requirement | State |
|---|---|---|
| 1 | Spec is the first commit, `docs(v06):` subject, `docs/design/issues/V06-*.md` path | ✅ (`46f9425`, `check-spec-first.py` green) |
| 2 | Acceptance → test mapping exists and every row names a real test | ✅ §5 (A1–A31, 51 tests) |
| 3 | Boundary matrix derived from the data model/protocol, not the happy path | ✅ §4 (B1–B35, 35 rows incl. every state) |
| 4 | One reverse injection per new hard constraint | ✅ §8 (2 rows: never force / never the default branch) |
| 5 | Only registered 07 §1.3 codes; no new code, no `ERROR_TEXT` edit | ✅ `test_every_code_this_slice_raises_is_registered` |
| 6 | `bash scripts/check.sh all` green | ✅ §12.4 |
| 7 | Raw command tails pasted | ✅ §12 |
| 8 | Codemap: new page + tree + index rows + layer paragraph/edges | ✅ `03-modules/sync.md`, `README.md`, `03-modules/README.md`, `02-layers.md` |
| 9 | Layer gate registration for every new file | ✅ `scripts/gate-layers.py` (4 rows, 108/108) |
| 10 | Subprocess AST whitelist extended for the new spawning module | ✅ `tests/test_bind.py` (6 files) |
| 11 | English PR body, no merge, no push to `main` | ✅ `/tmp/v06-pr.md` |
| 12 | "Not done / not verified" is honest | ✅ §10 |
