"""Repo-domain vocabulary and typed results for the V01 repo read service.

Why this is a separate module instead of an edit to :mod:`postel_studio.domain.models`:
``Repo`` is the M3 entity whose identity rules are frozen (S3.5 D1) and it is imported by
``api/repository.py``/``diagnostics.py``; the v9 remote/review vocabulary (doc 18 §2.1, doc 19 §4)
is new and belongs to the repo read path. Keeping it here gives the storage and service layers one
definition of ``remote_kind`` / ``review_policy`` / protected paths without touching the frozen
entity or the concurrently-edited ``storage/`` module (V01 D1).

Pure module (L0): no IO, no imports from the rest of the package except the entity.
"""

from __future__ import annotations

import json
from dataclasses import dataclass, field
from enum import StrEnum
from typing import Final

from postel_studio.domain.models import Repo


#: The remote adapters a repo can be bound with (doc 18 §2.1's ``CHECK`` vocabulary). The choice is
#: **explicit** at bind time and stored; reads never sniff it from a URL (V01 D2).
class RemoteKind(StrEnum):
    """Which PRP adapter this repo reads through."""

    LOCAL = "local"
    GITHUB = "github"


#: The review modes of doc 19 §4 (the v9 ``CHECK`` vocabulary).
class ReviewPolicy(StrEnum):
    """Who decides on a submission: the maintainer Bot, the human, or fully manual review."""

    AUTO = "auto"
    ASSISTED = "assisted"
    MANUAL = "manual"


#: Doc 19 §4's default protected-path list, in the document's order. This is the value a repo with
#: the stored sentinel ``'[]'`` resolves to at read time (doc 18 §2.1 defers that rule to V01).
DEFAULT_PROTECTED_PATHS: Final[tuple[str, ...]] = (
    ".github/workflows/**",
    ".github/actions/**",
    "LICENSE",
    "LICENSE.*",
    "NOTICE",
    "release/**",
    "scripts/release*",
    "migrations/**",
    "**/*.pem",
    "**/*.key",
    "**/secrets/**",
    ".env*",
)


def resolve_protected_paths(raw: str | None) -> tuple[str, ...]:
    """Turn the stored ``protected_paths_json`` into the effective list (V01 D8).

    ``'[]'`` (the v9 default, also used for historical rows), ``NULL`` and every corrupt shape
    resolve to :data:`DEFAULT_PROTECTED_PATHS`: the fail-safe direction for a security setting is
    "protect more". A custom list is returned verbatim, so a future update path can round-trip it.
    """
    if raw is None or not raw.strip():
        return DEFAULT_PROTECTED_PATHS
    try:
        parsed = json.loads(raw)
    except ValueError:
        return DEFAULT_PROTECTED_PATHS
    if not isinstance(parsed, list) or not parsed:
        return DEFAULT_PROTECTED_PATHS
    if not all(isinstance(item, str) and item.strip() for item in parsed):
        return DEFAULT_PROTECTED_PATHS
    return tuple(parsed)


def encode_protected_paths(paths: tuple[str, ...] | None) -> str:
    """The ``protected_paths_json`` to persist: ``'[]'`` means "not customised" (V01 D8)."""
    if not paths:
        return "[]"
    return json.dumps(list(paths))


@dataclass(frozen=True, slots=True)
class RepoBinding:
    """The eight v9 ``repos`` remote columns as one value (doc 18 §2.1).

    A local binding leaves every remote field ``None``: "not known" is not the empty string.
    """

    remote_kind: RemoteKind = RemoteKind.LOCAL
    remote_owner: str | None = None
    remote_name: str | None = None
    remote_id: str | None = None
    default_remote_branch: str | None = None


@dataclass(frozen=True, slots=True)
class BoundRepo:
    """A persisted repo: the entity plus its binding and review configuration.

    ``protected_paths`` is the **effective** list (``'[]'`` already resolved, V01 D8);
    ``protected_paths_json`` is the raw stored value so a later update path can tell "defaulted"
    from "customised".
    """

    repo: Repo
    binding: RepoBinding = field(default_factory=RepoBinding)
    review_policy: ReviewPolicy = ReviewPolicy.AUTO
    protected_paths: tuple[str, ...] = DEFAULT_PROTECTED_PATHS
    protected_paths_json: str = "[]"
    updated_at: float | None = None

    @property
    def repo_id(self) -> str:
        """The 12-hex stable identity (S3.5 D1)."""
        return self.repo.repo_id

    @property
    def path(self) -> str:
        """The resolved repository root this binding is anchored at."""
        return self.repo.path

    @property
    def name(self) -> str:
        """Display name: the root directory name (unchanged from S3)."""
        return self.repo.name

    @property
    def origin_url(self) -> str | None:
        """The raw ``origin`` URL read from the checkout, if any."""
        return self.repo.origin_url

    @property
    def default_branch(self) -> str | None:
        """The **local** checkout's HEAD branch (``None`` on a detached HEAD)."""
        return self.repo.default_branch

    @property
    def default_ref(self) -> str:
        """The ref reads use when the caller passes none (V01 D4).

        GitHub bindings read the remote's default branch; local bindings read the local HEAD
        branch; a detached local HEAD is the literal rev ``HEAD`` (G06 D3 — a valid state, not an
        error).
        """
        if self.binding.remote_kind is RemoteKind.GITHUB:
            return self.binding.default_remote_branch or "HEAD"
        return self.repo.default_branch or "HEAD"


@dataclass(frozen=True, slots=True)
class BindOutcome:
    """``RepoService.bind`` result: the persisted row and whether it already existed (V01 D5)."""

    repo: BoundRepo
    reused: bool


@dataclass(frozen=True, slots=True)
class InspectOutcome:
    """U15 D2: what `repo.inspect` found at a path. Read-only; "not a repo" is data, not an error.

    The caller is a dialog whose path field is being typed into, so every field is optional and
    `reason` carries the one human sentence that belongs under the input. `root` is the corrected
    repository root (a pasted subdirectory or a bare repo is reported as its real root, S3 D2).
    """

    exists: bool
    is_repo: bool = False
    root: str | None = None
    name: str | None = None
    origin_url: str | None = None
    default_branch: str | None = None
    already_bound: bool = False
    reason: str = ""


@dataclass(frozen=True, slots=True)
class UnbindOutcome:
    """``RepoService.unbind`` result: the 07 §2.2 ``{removed:bool}`` shape plus the blocker list.

    ``blocked_by`` names the tables whose rows reference this repo when the delete was refused
    (V01 D6); it is empty for a successful or idempotent delete.
    """

    removed: bool
    blocked_by: tuple[str, ...] = ()
