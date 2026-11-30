"""V06 · remote sync service: fetch, push, divergence — and never force.

Layer **L3** orchestration, the same discipline as :mod:`postel_studio.repo_service` (V01) and
:mod:`postel_studio.workstream_service` (V03): it knows the repo domain, reads bound rows through
injected sources, and reaches git through two declared surfaces — the read-only probes of
:mod:`postel_studio.gitops.repo` and the network surface of :mod:`postel_studio.gitops.sync`. It
never imports ``api/``: D04b maps :class:`SyncServiceError` onto frames.

The four decisions that shape this module (the argument lives in the V06 spec, §3):

1. **Remote outcomes are data, not exceptions** (D5). "The remote is unreachable", "your account
   needs re-authorising", "the branch diverged", "the branch is gone" are normal situations with a
   screen; :class:`SyncServiceError` is reserved for malformed input, a broken repo row and a
   missing/hung git binary — cases where there is nothing to render.
2. **Never force, never the default branch** (D3). Both rules are checked *before* the first
   network call and again after the remote probe (a remote may have renamed its default branch),
   and the command builder in ``gitops/sync.py`` cannot emit a force flag at all. A rejected
   non-fast-forward is reported as ``DIVERGED`` with both shas — never retried with force.
3. **The credential is G02's, and it is only ever offered as a child environment** (D6). This
   module asks an injected :class:`RemoteAuthSource` three questions and never touches the vault.
   ``NEEDS_AUTH`` refuses *before* the first git command: an unauthenticated attempt would burn
   rate limit and turn "reconnect your account" into "the remote is unreachable".
4. **Fetch writes tracking refs and nothing else** (D2). No checkout, no branch move, no index
   change; a dirty worktree is fetched and pushed from without being touched (D4), because a push
   sends commits, not files.

Nothing here is persisted: sync state is derived on read (no schema change, §2).
"""

from __future__ import annotations

import re
import time
from collections.abc import Callable, Mapping
from dataclasses import dataclass, replace
from pathlib import Path
from typing import Final, Protocol

from postel_studio.domain.models import Repo
from postel_studio.domain.repos import BoundRepo, RemoteKind
from postel_studio.domain.sync import (
    STATE_MESSAGES,
    AuthAvailability,
    BranchSync,
    FetchResult,
    PushResult,
    SyncState,
    aggregate_state,
    is_default_branch,
    is_push_ready,
)
from postel_studio.domain.workstreams import WorkstreamRecord, normalize_workstream_id
from postel_studio.gitops import repo as gitops
from postel_studio.gitops import sync as git_sync
from postel_studio.remote.errors import RemoteError, RemoteErrorKind
from postel_studio.security.redact import redact_url

#: 07 §1.3 codes this module can raise. **No new code**: D04b maps them to ``error.code`` verbatim.
INVALID_PARAMS: Final = "INVALID_PARAMS"
REPO_NOT_BOUND: Final = "REPO_NOT_BOUND"
ADAPTER_UNAVAILABLE: Final = "ADAPTER_UNAVAILABLE"
NOT_SUPPORTED: Final = "NOT_SUPPORTED"
INTERNAL: Final = "INTERNAL"

MSG_INVALID_REPO_ID: Final = "repo id is missing or not a 12-character lowercase hex id"
MSG_INVALID_WORKSTREAM_ID: Final = "workstream id is not a ws_ + ULID id"
MSG_MISSING_WORKSTREAM: Final = "no workstream is recorded for this id"
MSG_WORKSTREAM_MISMATCH: Final = "the workstream does not belong to this repository"
MSG_REPO_NOT_BOUND: Final = "the repository is not bound or no longer a usable git repository"
MSG_GIT_UNAVAILABLE: Final = "the git executable is not available"
MSG_GIT_TIMEOUT: Final = "the git command timed out"
MSG_GIT_REFUSED: Final = "git refused to answer"
#: A forced push is a code defect, not a user situation: `PUSH_FLAGS` cannot produce one.
MSG_FORCED_PUSH: Final = "the push command reported a forced update; refusing to report it as done"

#: Repo ids are 12 lowercase hex (the shape `domain.models.repo_id` mints); checked here so a
#: malformed id never reaches a store query.
_REPO_ID_SHAPE: Final = re.compile(r"^[0-9a-f]{12}$")
#: The GitHub URL a binding is turned into when the checkout has no `origin` (V01 D5 pairs the two).
_GITHUB_URL: Final = "https://github.com/{owner}/{name}.git"


def scrub_remote_url(url: str) -> str:
    """The display form of a remote URL: token shapes redacted, URL userinfo dropped (V06 D6).

    Kept as the **call site's** name — V06's surface, its events and its tests speak in terms of
    "the scrubbed remote URL" — but it owns no rule any more (C05 D3): the implementation is
    :func:`postel_studio.security.redact.redact_url`, which every other URL egress in the kernel
    now shares. Two kinds of credential can hide in a remote URL and they are different:

    1. *token-shaped* text anywhere (``ghp_…``, ``Bearer …``, a 40-hex OAuth token) — the shared
       shape pass (:func:`postel_studio.security.redact.redact`);
    2. *URL userinfo* — ``https://user:hunter2@host/r.git``. A password is not token-shaped, so a
       text redactor leaves it alone (correctly: it cannot know the string is a URL). Anything that
       does know calls :func:`redact_url`, which drops the userinfo outright rather than masking it.

    ``strip()`` stays here: V06 reads URLs out of `git config`, which can carry stray whitespace.
    """
    return redact_url(url.strip())


class SyncServiceError(Exception):
    """A typed failure with an existing 07 §1.3 code (spec D5/§9).

    Only the cases with nothing to render: bad ids, a repo row that is not a usable repository, and
    a git binary that is missing or hung. Every *remote* outcome is a ``SyncState`` instead.
    """

    def __init__(self, code: str, message: str) -> None:
        super().__init__(f"{code}: {message}")
        self.code = code
        self.message = message


class RepoFactsSource(Protocol):
    """What this service needs from the repo table; ``RepoStore`` satisfies it directly."""

    def get(self, repo_id: str) -> Repo | None: ...


class RepoPolicySource(Protocol):
    """What this service needs from V01's binding store: `remote_kind` + owner/name for the URL."""

    def get(self, repo_id: str) -> BoundRepo | None: ...


class WorkstreamFactsSource(Protocol):
    """What this service needs from V03's store (read-only): branch + recorded base."""

    def get(self, workstream_id: str) -> WorkstreamRecord | None: ...


class RemoteAuthSource(Protocol):
    """The credential boundary, G02-shaped (V06 D6).

    ``availability`` is asked **before** any git command; ``credential`` returns child-environment
    additions only (never argv, never a file); ``classify_failure`` is asked only after a git
    command failed, because git's own text is localized and untrusted.
    """

    def availability(self, url: str) -> str: ...

    def credential(self, url: str) -> Mapping[str, str]: ...

    def classify_failure(self, url: str) -> str: ...


@dataclass(frozen=True, slots=True)
class _Channel:
    """One resolved remote channel: the URL, the child environment, and any blocking state.

    ``state`` is ``None`` when the channel is usable. ``AUTH`` means "the credential source says
    this cannot work" (so no git command runs); ``UNREACHABLE`` means "the previous attempt failed
    and the source could not attribute it to the credential".
    """

    url: str | None
    env: Mapping[str, str] | None = None
    state: SyncState | None = None

    def __repr__(self) -> str:
        """A debug form that carries **no credential** (C05 D6).

        Two secrets meet in this object and the generated dataclass `repr` printed both:

        * ``env["GIT_CONFIG_VALUE_0"]`` is an ``Authorization: Basic …`` header — that base64 *is*
          the credential. Only the key names are shown, matching ``GitCredential.__repr__``.
        * ``url`` may carry ``user:password@``. It is scrubbed here, so ``logger.debug("%r", …)``
          and a traceback's locals are both safe without the caller remembering to scrub.

        Defining ``__repr__`` in the class body makes ``@dataclass`` keep it instead of generating
        one (that is the documented rule, not an accident).
        """
        url = None if self.url is None else redact_url(self.url)
        keys = sorted(self.env) if self.env else []
        return f"_Channel(url={url!r}, keys={keys!r}, state={self.state!r})"


class SyncService:
    """Fetch and push one bound repository; report every remote outcome as a frozen value.

    ``repos``/``bindings``/``workstreams``/``auth`` are injected (the service has no SQLite of its
    own and no credential access); ``clock`` and ``emit`` are injectable so tests can pin the
    timestamp and record the event stream.
    """

    def __init__(
        self,
        *,
        repos: RepoFactsSource,
        bindings: RepoPolicySource,
        workstreams: WorkstreamFactsSource,
        auth: RemoteAuthSource | None = None,
        clock: Callable[[], float] | None = None,
        emit: Callable[[str, Mapping[str, object]], None] | None = None,
    ) -> None:
        self._repos = repos
        self._bindings = bindings
        self._workstreams = workstreams
        self._auth = auth
        self._clock = clock if clock is not None else time.time
        self._emit_sink = emit

    # -- public reads ------------------------------------------------------
    def remote_url(self, repo_id: object) -> str | None:
        """The remote URL this repo would sync with (redacted), or ``None`` for "no remote"."""
        repo = self._require_repo(repo_id)
        return self._redacted(self._resolve_remote(repo))

    # -- fetch -------------------------------------------------------------
    def fetch(self, repo_id: object, *, workstream_id: object = None) -> FetchResult:
        """Refresh tracking refs for the default branch (and one workstream branch).

        Never mutates the working tree, the index or a local branch (D2): only
        ``refs/remotes/origin/<branch>`` moves, and only when the remote has something new. The
        result covers both branches because one round-trip answers both.
        """
        repo = self._require_repo(repo_id)
        workstream = self._optional_workstream(workstream_id, repo_id=repo.repo_id)
        default_branch = self._default_branch(repo)
        self._emit(
            "sync.started",
            {
                "repoId": repo.repo_id,
                "workstreamId": None if workstream is None else workstream.workstream_id,
                "defaultBranch": default_branch,
                "workstreamBranch": None if workstream is None else workstream.branch,
                "operation": "fetch",
            },
        )
        try:
            result = self._fetch(repo, default_branch, workstream)
        except SyncServiceError as exc:
            self._emit(
                "sync.failed",
                {
                    "repoId": repo.repo_id,
                    "workstreamId": None if workstream is None else workstream.workstream_id,
                    "operation": "fetch",
                    "code": exc.code,
                },
            )
            raise
        self._emit(
            "sync.finished",
            {
                "repoId": repo.repo_id,
                "workstreamId": None if workstream is None else workstream.workstream_id,
                "operation": "fetch",
                "state": result.state.value,
                "defaultState": result.default.state.value,
                "workstreamState": (
                    None if result.workstream is None else result.workstream.state.value
                ),
                "remoteOnly": result.default.remote_only,
                "localOnly": result.default.local_only,
                "fetchedAt": result.fetched_at,
            },
        )
        return result

    def _fetch(
        self, repo: Repo, default_branch: str, workstream: WorkstreamRecord | None
    ) -> FetchResult:
        root = Path(repo.path)
        url = self._resolve_remote(repo)
        if url is None:
            return self._fetch_remote_state(
                repo, default_branch, workstream, None, SyncState.NO_REMOTE
            )
        channel = self._channel(url)
        if channel.state is not None:
            return self._fetch_remote_state(repo, default_branch, workstream, url, channel.state)
        branches = (default_branch,) if workstream is None else (default_branch, workstream.branch)
        probe = self._probe(root, url, branches, channel)
        if probe is None:
            return self._fetch_remote_state(
                repo, default_branch, workstream, url, self._failure_state(url)
            )
        to_fetch = tuple(branch for branch in branches if branch in probe.refs)
        if to_fetch and not self._fetch_refs(root, url, to_fetch, channel):
            return self._fetch_remote_state(
                repo, default_branch, workstream, url, self._failure_state(url)
            )
        default = self._fetch_branch(root, default_branch, probe.refs, default=True)
        workstream_state = (
            None
            if workstream is None
            else self._fetch_branch(root, workstream.branch, probe.refs, default=False)
        )
        states = [default.state]
        if workstream_state is not None:
            states.append(workstream_state.state)
        state = aggregate_state(tuple(states))
        return FetchResult(
            repo_id=repo.repo_id,
            state=state,
            default=default,
            workstream=workstream_state,
            remote_url=scrub_remote_url(url),
            fetched_at=self._clock(),
            detail=None if state is SyncState.UP_TO_DATE else STATE_MESSAGES[state],
        )

    def _fetch_branch(
        self,
        root: Path,
        branch: str,
        remote_refs: Mapping[str, str],
        *,
        default: bool,
    ) -> BranchSync:
        """One branch's fetch state from the facts that decide it (D2/D5).

        ``UPDATED`` is a statement about the two **branches**, not about when we last fetched:
        "the remote has commits this branch does not" (``remote_only > 0``, ``local_only == 0``).
        That is what makes a fetch a pure read — running it twice reports the same facts, and it
        keeps reporting ``UPDATED`` until the local branch actually catches up (V05's
        integration). ``REMOTE_GONE`` is decided by the **tracking ref**, which this slice never
        prunes: after an upstream deletion it still holds the last known tip, and its presence is
        the evidence that the branch used to exist remotely.
        """
        local_sha = self._safe_tip(root, branch)
        remote_sha = remote_refs.get(branch)
        if local_sha is None:
            return BranchSync(
                branch=branch,
                state=SyncState.BRANCH_MISSING,
                remote_sha=remote_sha,
                remote_branch_existed=remote_sha is not None,
                default_branch=default,
            )
        if remote_sha is None:
            # The remote has no such ref. If we *had* a tracking ref, the branch was deleted
            # upstream (REMOTE_GONE, B5); if we never pushed it, there is nothing to report (B6).
            tracking = self._safe_tracking(root, branch)
            if tracking is not None:
                return BranchSync(
                    branch=branch,
                    state=SyncState.REMOTE_GONE,
                    local_sha=local_sha,
                    remote_sha=tracking,
                    remote_branch_existed=True,
                    default_branch=default,
                )
            return BranchSync(
                branch=branch,
                state=SyncState.UP_TO_DATE,
                local_sha=local_sha,
                default_branch=default,
            )
        local_only, remote_only = self._divergence(root, local_sha, remote_sha)
        if remote_only == 0:
            # Nothing arrived from the remote. `UPDATED` would be a lie about a fetch that changed
            # nothing; a local-only lead is "unpushed", which the counts already say.
            state = SyncState.UP_TO_DATE
        elif local_only == 0:
            state = SyncState.UPDATED
        else:
            state = SyncState.DIVERGED
        return BranchSync(
            branch=branch,
            state=state,
            local_sha=local_sha,
            remote_sha=remote_sha,
            local_only=local_only,
            remote_only=remote_only,
            remote_branch_existed=True,
            default_branch=default,
        )

    def _fetch_remote_state(
        self,
        repo: Repo,
        default_branch: str,
        workstream: WorkstreamRecord | None,
        url: str | None,
        state: SyncState,
    ) -> FetchResult:
        """The remote could not be used (or does not exist): report it, invent no facts (B7–B11)."""
        root = Path(repo.path)
        return FetchResult(
            repo_id=repo.repo_id,
            state=state,
            default=BranchSync(
                branch=default_branch, state=state, local_sha=self._safe_tip(root, default_branch)
            ),
            workstream=(
                None
                if workstream is None
                else BranchSync(
                    branch=workstream.branch,
                    state=state,
                    local_sha=self._safe_tip(root, workstream.branch),
                )
            ),
            remote_url=None if url is None else scrub_remote_url(url),
            fetched_at=self._clock(),
            detail=STATE_MESSAGES[state],
        )

    # -- push --------------------------------------------------------------
    def push(self, repo_id: object, *, workstream_id: object) -> PushResult:
        """Push one workstream branch with honest preconditions, and never with force (D3).

        The check order is the contract (spec §3 table A–L): identity, branch presence, the
        default-branch refusal **before** the network, "has commits", credential availability, the
        remote probe (which may reveal a *remote* default branch we must not touch), the
        fast-forward test, then the push, then one re-probe to report what the server accepted.
        """
        repo = self._require_repo(repo_id)
        workstream = self._require_workstream(workstream_id, repo_id=repo.repo_id)
        self._emit(
            "remote.push.started",
            {
                "repoId": repo.repo_id,
                "workstreamId": workstream.workstream_id,
                "branch": workstream.branch,
                "baseSha": workstream.base_sha,
            },
        )
        try:
            result = self._push(repo, workstream)
        except SyncServiceError as exc:
            self._emit(
                "remote.push.failed",
                {
                    "repoId": repo.repo_id,
                    "workstreamId": workstream.workstream_id,
                    "branch": workstream.branch,
                    "code": exc.code,
                },
            )
            raise
        self._emit(
            "remote.push.finished",
            {
                "repoId": repo.repo_id,
                "workstreamId": workstream.workstream_id,
                "branch": workstream.branch,
                "state": result.state.value,
                "pushed": result.pushed,
                "prReady": result.pr_ready,
                "remoteBranchExisted": result.remote_branch_existed,
                "localSha": result.local_sha,
                "remoteShaAfter": result.remote_sha_after,
                "dirty": result.dirty,
            },
        )
        return result

    def _push(self, repo: Repo, workstream: WorkstreamRecord) -> PushResult:
        root = Path(repo.path)
        branch = workstream.branch
        local_sha = self._safe_tip(root, branch)
        dirty = self._safe_dirty(root)
        base = PushResult(
            repo_id=repo.repo_id,
            workstream_id=workstream.workstream_id,
            branch=branch,
            state=SyncState.BRANCH_MISSING,
            base_sha=workstream.base_sha,
            dirty=dirty,
            local_sha=local_sha,
        )
        if local_sha is None:  # D: nothing to push
            return replace(base, detail=STATE_MESSAGES[SyncState.BRANCH_MISSING])
        # E: never the recorded default branch — refused before any network call.
        defaults = (self._default_branch(repo), self._recorded_remote_default(repo))
        if self._default_branch_state(branch, defaults) is not None:
            return replace(
                base,
                state=SyncState.DEFAULT_BRANCH,
                detail=STATE_MESSAGES[SyncState.DEFAULT_BRANCH],
            )
        # F: the branch must have commits over its recorded base (left = local, right = base:
        # the first number is "local commits the base does not have").
        local_only, _ = self._divergence(root, local_sha, workstream.base_sha)
        if local_only == 0:
            return replace(
                base, state=SyncState.NO_COMMITS, detail=STATE_MESSAGES[SyncState.NO_COMMITS]
            )
        base = replace(base, local_only=local_only)
        # C: no remote at all.
        url = self._resolve_remote(repo)
        if url is None:
            return replace(
                base, state=SyncState.NO_REMOTE, detail=STATE_MESSAGES[SyncState.NO_REMOTE]
            )
        # G: the credential, before the network.
        channel = self._channel(url)
        if channel.state is not None:
            return replace(base, state=channel.state, detail=STATE_MESSAGES[channel.state])
        # H: probe the remote once; this is also where the remote's default branch appears.
        probe = self._probe(root, url, (branch,), channel)
        if probe is None:
            state = self._failure_state(url)
            return replace(base, state=state, detail=STATE_MESSAGES[state])
        # J: the remote's own answer wins — a renamed upstream must not be fast-forwarded either.
        if self._default_branch_state(branch, (probe.default_branch,)) is not None:
            return replace(
                base,
                state=SyncState.DEFAULT_BRANCH,
                detail=STATE_MESSAGES[SyncState.DEFAULT_BRANCH],
            )
        remote_before = probe.refs.get(branch)
        if remote_before == local_sha:
            return replace(
                base,
                state=SyncState.UP_TO_DATE,
                remote_sha_before=remote_before,
                remote_sha_after=remote_before,
                remote_branch_existed=True,
                pr_ready=is_push_ready(
                    local_sha=local_sha, remote_sha=remote_before, branch=branch
                ),
            )
        remote_only = 0
        local_ahead = local_only
        if remote_before is not None:
            remote_only, local_ahead = self._divergence(root, remote_before, local_sha)
            if remote_only > 0:  # a non-fast-forward: refreshing is the user's decision (B19)
                return replace(
                    base,
                    state=SyncState.DIVERGED,
                    local_only=local_ahead,
                    remote_only=remote_only,
                    remote_sha_before=remote_before,
                    remote_branch_existed=True,
                    detail=STATE_MESSAGES[SyncState.DIVERGED],
                )
        # K: the only write. No force flag can be in this argv (gitops.sync.push_argv).
        report = self._push_ref(root, url, branch, channel)
        if report.forced:  # pragma: no cover - argv cannot produce it; refuse to lie if it happens
            raise SyncServiceError(INTERNAL, MSG_FORCED_PUSH)
        if report.rejected:  # the server refused: git's non-fast-forward lock behind our check
            return replace(
                base,
                state=SyncState.DIVERGED,
                local_only=local_ahead,
                remote_only=remote_only,
                remote_sha_before=remote_before,
                remote_branch_existed=remote_before is not None,
                detail=STATE_MESSAGES[SyncState.DIVERGED],
            )
        # L: report the tip the server actually accepted, not the one we hoped it took.
        after = self._remote_tip(root, url, branch, channel)
        if after is not None and after != local_sha:
            after = None  # the remote changed under us; do not claim a tip we did not observe
        pushed = not report.up_to_date
        return replace(
            base,
            state=SyncState.PUSHED if pushed else SyncState.UP_TO_DATE,
            pushed=pushed,
            remote_sha_before=remote_before,
            remote_sha_after=after,
            remote_branch_existed=remote_before is not None,
            local_only=local_ahead,
            remote_only=0,
            pr_ready=is_push_ready(local_sha=local_sha, remote_sha=after, branch=branch),
        )

    def _default_branch_state(
        self, branch: str, defaults: tuple[str | None, ...]
    ) -> SyncState | None:
        """The **single** default-branch guard (V06 D3 checks E and J).

        One function, called twice (before the network with the recorded default, and after the
        probe with the remote's own answer). Keeping it in one place is what makes "never push the
        default branch" a single lock: a defect here disables both moments at once, which is exactly
        what the reverse injection (`V06 #2`) demonstrates. ``is_default_branch`` is fail-closed on
        an empty/unknown branch name.
        """
        return SyncState.DEFAULT_BRANCH if is_default_branch(branch, *defaults) else None

    # -- remote resolution -------------------------------------------------
    def _resolve_remote(self, repo: Repo) -> str | None:
        """The URL to sync with: the checkout's `origin`, else a GitHub binding's URL (V06 D7)."""
        url = self._safe_origin(Path(repo.path))
        if url:
            return url
        binding = self._safe_binding(repo.repo_id)
        if binding is None or binding.binding.remote_kind is not RemoteKind.GITHUB:
            return None
        owner = binding.binding.remote_owner
        name = binding.binding.remote_name
        if not owner or not name:
            return None
        return _GITHUB_URL.format(owner=owner, name=name)

    def _safe_origin(self, root: Path) -> str | None:
        try:
            return gitops.origin_url(root)
        except gitops.GIT_ERRORS as exc:
            raise self._git_error(exc) from exc

    def _safe_binding(self, repo_id: str) -> BoundRepo | None:
        """The binding, or ``None``: a broken binding store must not break a read of git facts."""
        try:
            return self._bindings.get(repo_id)
        except Exception:
            return None

    def _recorded_remote_default(self, repo: Repo) -> str | None:
        binding = self._safe_binding(repo.repo_id)
        return None if binding is None else binding.binding.default_remote_branch

    def _default_branch(self, repo: Repo) -> str:
        """The branch fetch/push treats as "the default": recorded, else git's HEAD, else `main`."""
        recorded = repo.default_branch
        if recorded and recorded.strip():
            return recorded
        try:
            detected = gitops.default_branch(Path(repo.path))
        except gitops.GIT_ERRORS:
            detected = None
        return detected or "main"

    # -- credential plumbing -----------------------------------------------
    def _channel(self, url: str) -> _Channel:
        """Resolve the credential for one URL: env when usable, a blocking state otherwise (D6)."""
        if self._auth is None:
            return _Channel(url=url)
        try:
            answer = self._auth.availability(url)
        except RemoteError:
            return _Channel(url=url, state=SyncState.AUTH)
        availability = self._coerce_availability(answer)
        if availability is AuthAvailability.NEEDS_AUTH:
            return _Channel(url=url, state=SyncState.AUTH)
        try:
            env = self._auth.credential(url)
        except RemoteError as exc:
            # A source that cannot produce the header is an authorisation problem, not a caller
            # bug: report it as a state so the UI says "reconnect" (V06 D5/D6). Nothing from the
            # RemoteError is echoed — only the fixed sentence for the state.
            state = SyncState.AUTH if exc.kind is RemoteErrorKind.AUTH else SyncState.UNREACHABLE
            return _Channel(url=url, state=state)
        return _Channel(url=url, env=env or None)

    def _failure_state(self, url: str) -> SyncState:
        """After a failed git command: AUTH when the source says so, UNREACHABLE otherwise (D6)."""
        if self._auth is not None:
            try:
                answer = self._auth.classify_failure(url)
            except RemoteError:
                return SyncState.UNREACHABLE
            if self._coerce_availability(answer) is AuthAvailability.NEEDS_AUTH:
                return SyncState.AUTH
        return SyncState.UNREACHABLE

    @staticmethod
    def _coerce_availability(value: object) -> AuthAvailability:
        """Map the source's answer onto the closed set; anything unrecognised is ``UNKNOWN``."""
        for candidate in AuthAvailability:
            if candidate.value == value:
                return candidate
        return AuthAvailability.UNKNOWN

    # -- validation --------------------------------------------------------
    @staticmethod
    def _checked_repo_id(value: object) -> str:
        if not isinstance(value, str) or _REPO_ID_SHAPE.fullmatch(value) is None:
            raise SyncServiceError(INVALID_PARAMS, MSG_INVALID_REPO_ID)
        return value

    def _require_repo(self, repo_id: object) -> Repo:
        checked = self._checked_repo_id(repo_id)
        repo = self._repos.get(checked)
        if repo is None:
            raise SyncServiceError(REPO_NOT_BOUND, MSG_REPO_NOT_BOUND)
        if not self._usable(Path(repo.path)):
            raise SyncServiceError(REPO_NOT_BOUND, MSG_REPO_NOT_BOUND)
        return repo

    def _optional_workstream(
        self, workstream_id: object, *, repo_id: str
    ) -> WorkstreamRecord | None:
        if workstream_id is None:
            return None
        return self._require_workstream(workstream_id, repo_id=repo_id)

    def _require_workstream(self, workstream_id: object, *, repo_id: str) -> WorkstreamRecord:
        canonical = normalize_workstream_id(workstream_id)
        if canonical is None:
            raise SyncServiceError(INVALID_PARAMS, MSG_INVALID_WORKSTREAM_ID)
        record = self._workstreams.get(canonical)
        if record is None:
            raise SyncServiceError(INVALID_PARAMS, MSG_MISSING_WORKSTREAM)
        if record.repo_id != repo_id:
            raise SyncServiceError(INVALID_PARAMS, MSG_WORKSTREAM_MISMATCH)
        return record

    # -- git helpers (every gitops exception becomes a registered code) -----
    def _usable(self, root: Path) -> bool:
        try:
            return gitops.is_usable_repo(root)
        except gitops.GIT_ERRORS as exc:
            raise self._git_error(exc) from exc

    def _probe(
        self,
        root: Path,
        url: str,
        branches: tuple[str, ...],
        channel: _Channel,
    ) -> git_sync.RemoteRefs | None:
        try:
            return git_sync.remote_refs(root, url, branches, env=channel.env)
        except gitops.GIT_ERRORS as exc:
            raise self._git_error(exc) from exc
        except git_sync.SyncCommandError as exc:
            raise SyncServiceError(INVALID_PARAMS, MSG_INVALID_WORKSTREAM_ID) from exc

    def _fetch_refs(
        self, root: Path, url: str, branches: tuple[str, ...], channel: _Channel
    ) -> bool:
        try:
            return git_sync.fetch_refs(
                root, url, git_sync.fetch_refspecs(branches), env=channel.env
            )
        except gitops.GIT_ERRORS as exc:
            raise self._git_error(exc) from exc
        except git_sync.SyncCommandError as exc:
            raise SyncServiceError(INVALID_PARAMS, MSG_INVALID_WORKSTREAM_ID) from exc

    def _push_ref(
        self, root: Path, url: str, branch: str, channel: _Channel
    ) -> git_sync.PushReport:
        try:
            return git_sync.push_ref(root, url, branch, env=channel.env)
        except gitops.GIT_ERRORS as exc:
            raise self._git_error(exc) from exc
        except git_sync.SyncCommandError as exc:
            raise SyncServiceError(INVALID_PARAMS, MSG_INVALID_WORKSTREAM_ID) from exc

    def _remote_tip(self, root: Path, url: str, branch: str, channel: _Channel) -> str | None:
        """Re-probe one ref after the push (B/L). ``None`` when the probe could not answer."""
        try:
            probe = git_sync.remote_refs(root, url, (branch,), env=channel.env)
        except gitops.GIT_ERRORS as exc:
            raise self._git_error(exc) from exc
        return None if probe is None else probe.refs.get(branch)

    def _divergence(self, root: Path, left: str, right: str) -> tuple[int, int]:
        try:
            counts = gitops.divergence(root, left, right)
        except gitops.GIT_ERRORS as exc:
            raise self._git_error(exc) from exc
        if counts is None:
            raise SyncServiceError(INTERNAL, MSG_GIT_REFUSED)
        return counts

    def _safe_tip(self, root: Path, branch: str) -> str | None:
        """The branch tip, or ``None`` when the branch does not exist (a fact, not a failure).

        ``None`` for a missing branch is git's own answer (``rev-parse`` exit non-zero). An
        *infrastructure* failure (no git binary, a hung child) is **not** folded into ``None``: it
        is raised as a typed error, because "this branch is missing" would be a lie about a broken
        install (V06 D5, B30).
        """
        try:
            return git_sync.branch_tip(root, branch)
        except gitops.GIT_ERRORS as exc:
            raise self._git_error(exc) from exc
        except git_sync.SyncCommandError as exc:  # a kernel-derived branch name failed its shape
            raise SyncServiceError(INVALID_PARAMS, MSG_INVALID_WORKSTREAM_ID) from exc

    def _safe_tracking(self, root: Path, branch: str) -> str | None:
        """The recorded tracking tip, or ``None`` (a never-pushed branch is a normal state)."""
        try:
            return git_sync.tracking_tip(root, branch)
        except gitops.GIT_ERRORS as exc:
            raise self._git_error(exc) from exc
        except git_sync.SyncCommandError as exc:
            raise SyncServiceError(INVALID_PARAMS, MSG_INVALID_WORKSTREAM_ID) from exc

    def _safe_dirty(self, root: Path) -> bool:
        """Whether the checkout is dirty; an unanswerable question raises rather than guessing."""
        try:
            return git_sync.is_dirty(root)
        except gitops.GIT_ERRORS as exc:
            raise self._git_error(exc) from exc

    @staticmethod
    def _redacted(url: str | None) -> str | None:
        """The display form of a remote URL: token shapes redacted, userinfo dropped (D6)."""
        return None if url is None else scrub_remote_url(url)

    def _git_error(self, exc: BaseException) -> SyncServiceError:
        """Translate the gitops exception family into this service's registered codes."""
        if isinstance(exc, gitops.GitUnavailableError):
            return SyncServiceError(ADAPTER_UNAVAILABLE, MSG_GIT_UNAVAILABLE)
        if isinstance(exc, gitops.GitTimeoutError):
            return SyncServiceError(INTERNAL, MSG_GIT_TIMEOUT)
        return SyncServiceError(NOT_SUPPORTED, MSG_GIT_REFUSED)

    def _emit(self, event: str, payload: Mapping[str, object]) -> None:
        """One doc-19 §7 event: ids/branch/sha/state only — never a path, URL or credential."""
        if self._emit_sink is not None:
            self._emit_sink(event, payload)


__all__ = [
    "ADAPTER_UNAVAILABLE",
    "INTERNAL",
    "INVALID_PARAMS",
    "MSG_FORCED_PUSH",
    "NOT_SUPPORTED",
    "REPO_NOT_BOUND",
    "RemoteAuthSource",
    "RepoFactsSource",
    "RepoPolicySource",
    "SyncService",
    "SyncServiceError",
    "WorkstreamFactsSource",
]
