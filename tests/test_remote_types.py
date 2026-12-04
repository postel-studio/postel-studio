"""G01: PRP types must match doc 17 §2 field by field (spec 验收 1, D1/D2/D3).

The interesting assertion is :func:`test_doc17_type_fields_match_the_dataclasses`: it **parses**
``docs/design/17-remote-protocol.md`` §2 and reconciles it against the dataclasses, so a rename on
either side (doc or code) turns red instead of drifting. Every other test here guards a ruling from
the slice spec: camelCase→snake_case normalisation (D1), the registered extra types (D2), the
body/raw_body identity (D3), enum values (D10) and frozen value semantics.
"""

from __future__ import annotations

import dataclasses
import re
from enum import StrEnum
from pathlib import Path
from typing import Any, cast

import pytest

from postel_studio import remote
from postel_studio.remote import (
    Actor,
    Capability,
    Comment,
    Commit,
    CreatePullRequestInput,
    FileContent,
    ForkSummary,
    Issue,
    IssueState,
    MarkerEnvelope,
    Page,
    PullRequest,
    PullRequestState,
    Readme,
    Ref,
    RefKind,
    RepoRef,
    Review,
    ReviewEvent,
    ReviewState,
    ReviewSubmission,
    TreeEntry,
    TreeEntryType,
)

REPO_ROOT = Path(__file__).resolve().parents[1]
DOC17 = REPO_ROOT / "docs" / "design" / "17-remote-protocol.md"

#: doc 17 §2 type name → the class that must implement it.
PRP_DOC_TYPES: dict[str, type] = {
    "RepoRef": RepoRef,
    "Ref": Ref,
    "TreeEntry": TreeEntry,
    "Commit": Commit,
    "Readme": Readme,
    "ForkSummary": ForkSummary,
    "PullRequest": PullRequest,
    "Review": Review,
    "Issue": Issue,
    "Comment": Comment,
    "Actor": Actor,
    "Page": Page,
    "Capability": Capability,
}

#: Types the interface needs but doc 17 §2 does not name — registered in spec D2, never implicit.
EXTRA_TYPES: dict[str, tuple[type, set[str]]] = {
    "FileContent": (FileContent, {"path", "text"}),
    "MarkerEnvelope": (MarkerEnvelope, {"marker", "mentions"}),
    "CreatePullRequestInput": (CreatePullRequestInput, {"head", "base", "title", "body", "draft"}),
    "ReviewSubmission": (ReviewSubmission, {"event", "body"}),
}

#: Enum → the exact value set the spec froze (D10).
ENUM_VALUES: dict[type[StrEnum], set[str]] = {
    RefKind: {"branch", "tag"},
    TreeEntryType: {"blob", "tree", "commit"},
    PullRequestState: {"open", "closed"},
    IssueState: {"open", "closed"},
    ReviewState: {"approved", "changes_requested", "commented", "pending", "dismissed"},
    ReviewEvent: {"approve", "request_changes", "comment"},
}

_TYPE_LINE = re.compile(r"`([A-Za-z][A-Za-z0-9]*)(?:<T>)? \{([^}]*)\}`")
_CAPABILITY_LINE = re.compile(r"`Capability = ([^`]+)`")


def _doc17_section() -> str:
    """The ``## 2. PRP types`` section of doc 17 (between §2 and §3)."""
    text = DOC17.read_text(encoding="utf-8")
    section = text.split("## 2. PRP types", 1)[1]
    return section.split("## 3. PRP operations", 1)[0]


def _snake(name: str) -> str:
    """camelCase → snake_case (D1), the only normalisation allowed on field names."""
    return re.sub(r"(?<!^)(?=[A-Z])", "_", name).lower()


def _documented_fields() -> dict[str, set[str]]:
    """doc 17 §2 → {type name: expected snake_case field names}."""
    return {
        name: {_snake(field.strip()) for field in fields.split(",") if field.strip()}
        for name, fields in _TYPE_LINE.findall(_doc17_section())
    }


def fields_and_properties(cls: type) -> set[str]:
    """Every publicly readable attribute the dataclass exposes: stored fields + properties.

    ``Comment.body`` is a property over ``raw_body`` (D3), so it counts as part of doc 17 §2's field
    list without being a second stored field.
    """
    stored = {field.name for field in dataclasses.fields(cls)}
    properties = {name for name in dir(cls) if isinstance(getattr(cls, name, None), property)}
    return stored | {name for name in properties if not name.startswith("_")}


def test_doc17_section_lists_the_expected_types() -> None:
    """The parser itself is the gate: if doc 17 changes shape, this fails loudly, not silently."""
    documented = _documented_fields()
    assert set(documented) == set(PRP_DOC_TYPES) - {"Capability"}
    assert len(documented) == 12


def test_doc17_type_fields_match_the_dataclasses() -> None:
    """验收 1: every documented type exists and its fields match, after the D1 rename."""
    documented = _documented_fields()
    for name, expected in documented.items():
        cls = PRP_DOC_TYPES[name]
        stored = {field.name for field in dataclasses.fields(cls)}
        readable = fields_and_properties(cls)
        assert stored <= expected, (
            f"{name}: stored field(s) missing from doc 17 §2: {stored - expected}"
        )
        assert expected <= readable, (
            f"{name}: documented field(s) not readable: {expected - readable}"
        )


def test_doc17_capability_values_match_the_enum() -> None:
    """doc 17 §2's Capability line is the enum's value set."""
    match = _CAPABILITY_LINE.search(_doc17_section())
    assert match is not None, "doc 17 §2 no longer states the Capability values"
    assert {part.strip() for part in match.group(1).split("|")} == {
        member.value for member in Capability
    }


def test_extra_types_are_registered_and_not_in_doc17() -> None:
    """D2: the shapes doc 17 does not name are explicit, and exactly the three we register."""
    documented = _documented_fields()
    assert not (set(EXTRA_TYPES) & set(documented)), "an extra type crept into doc 17 §2"
    for name, (cls, expected) in EXTRA_TYPES.items():
        assert dataclasses.is_dataclass(cls)
        assert {field.name for field in dataclasses.fields(cls)} == expected, name


def test_all_doc_types_are_exported_from_the_package_root() -> None:
    """The 12 doc types are the package's public surface (spec acceptance 1)."""
    for name in PRP_DOC_TYPES:
        assert getattr(remote, name) is PRP_DOC_TYPES[name]


@pytest.mark.parametrize("name", sorted(EXTRA_TYPES))
def test_extra_types_are_exported_from_the_package_root(name: str) -> None:
    assert getattr(remote, name) is EXTRA_TYPES[name][0]


@pytest.mark.parametrize("cls", list(ENUM_VALUES), ids=[cls.__name__ for cls in ENUM_VALUES])
def test_enum_values_are_exactly_the_frozen_set(cls: type[StrEnum]) -> None:
    """D2/D10: enums are closed; an extra member changes the protocol, not just a string."""
    members = cls.__members__.values()
    assert {member.value for member in members} == ENUM_VALUES[cls]
    assert all(isinstance(member, str) for member in members), "StrEnum members are JSON-ready"


@pytest.mark.parametrize(
    "cls",
    [cls for cls in PRP_DOC_TYPES.values() if dataclasses.is_dataclass(cls)]
    + [cls for cls, _ in EXTRA_TYPES.values()],
    ids=lambda cls: cls.__name__,
)
def test_types_are_frozen(cls: type) -> None:
    """Value semantics: a caller cannot mutate what an adapter returned (no aliasing bugs)."""
    assert dataclasses.is_dataclass(cls)
    params = cast(Any, cls).__dataclass_params__
    assert params.frozen is True


def test_comment_stores_one_body_and_the_property_is_its_alias() -> None:
    """D3: one stored field, one read-only alias — the two can never drift."""
    stored = {field.name for field in dataclasses.fields(Comment)}
    assert "body" not in stored, "body must not be a second writable field"
    assert "raw_body" in stored
    author = Actor(platform_id="1", login="bot", display_name="Bot")
    comment = Comment(
        id="1", raw_body="<postel-b-X>hi", author=author, created_at="2026-11-30T00:00:00Z"
    )
    assert comment.body == comment.raw_body
    with pytest.raises(dataclasses.FrozenInstanceError):
        comment.raw_body = "other"  # type: ignore[misc]


def test_marker_envelope_defaults_to_no_mentions() -> None:
    envelope = MarkerEnvelope(marker="<postel-b-X>")
    assert envelope.mentions == ()


def test_page_has_more_and_empty() -> None:
    assert Page(items=(1, 2), next_cursor="c").has_more is True
    assert Page(items=(), next_cursor=None).has_more is False
    assert Page.empty() == Page(items=(), next_cursor=None)
    assert Page.empty().has_more is False


def test_actor_identifies_by_platform_id_not_login() -> None:
    """D5: logins change (rename), platform ids are the stable identity."""
    actor = Actor(platform_id="42", login="old-name", display_name="Display")
    assert actor.platform_id == "42"
    assert actor.login != actor.platform_id
