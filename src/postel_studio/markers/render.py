"""Deleted / unresolved Bot rendering model (doc 14 §5, G05 D6).

Deleting a Bot must not break history: remote comments keep their markers and may be read years
later. This module turns a parsed body plus an injected identity resolver into a **pure render
model** — no HTML, no page code, no strings the user reads:

- ``active`` — the resolver returns the Bot; the chip uses the Bot's **current** display name (the
  marker id is the identity, so a rename is reflected) and is actionable;
- ``deleted`` — the resolver returns a tombstone; the chip keeps the tombstone name, is **not**
  actionable, and every word of the body is preserved;
- ``unresolved`` — the resolver does not know the id (purged, wrong scope, or never a real Bot); the
  visible name from the raw text is kept verbatim, no name is guessed, the chip is neutral.

Doc 14 §5.2 also describes labels/tooltips ("已删除", "未知 Bot"): those are **page copy**, and
``web/assets.py`` is the only L4 module allowed user-facing strings (02-layers §6). U08 maps
:class:`BotState` to copy; G05 guarantees only the state, the display name and the actionable flag.
Rendering never writes anything: remote history is immutable (doc 14 §5.1).
"""

from __future__ import annotations

from dataclasses import dataclass
from enum import StrEnum
from typing import Protocol

from postel_studio.markers.parser import (
    CodeSegment,
    MentionSegment,
    ParsedBody,
    TextSegment,
)


class BotState(StrEnum):
    """The three rendering states of doc 14 §5.2."""

    ACTIVE = "active"
    DELETED = "deleted"
    UNRESOLVED = "unresolved"


@dataclass(frozen=True, slots=True)
class BotIdentity:
    """A Bot the resolver knows.

    ``state`` is ``active`` or ``deleted``; an unknown id is ``None`` from the resolver, never an
    ``unresolved`` identity (the renderer owns that state).
    """

    bot_id: str
    display_name: str
    state: BotState


class BotResolver(Protocol):
    """The injected identity seam. The store binding includes tombstoned rows (D03 D9)."""

    def resolve(self, bot_id: str) -> BotIdentity | None:
        """Return the active/tombstoned Bot or ``None`` (renderer degrades to ``unresolved``)."""
        ...


@dataclass(frozen=True, slots=True)
class RenderedText:
    """A run of text, unchanged."""

    text: str


@dataclass(frozen=True, slots=True)
class RenderedCode:
    """A code span/block, unchanged and literal."""

    text: str
    fenced: bool


@dataclass(frozen=True, slots=True)
class RenderedMention:
    """A mention chip: the state decides the copy/styling; ``actionable`` gates click/dispatch.

    ``display_name`` is the resolved name for ``active``/``deleted`` and ``None`` for
    ``unresolved`` (in which case ``visible_name`` is the only name that may be shown).
    """

    bot_id: str
    visible_name: str
    state: BotState
    display_name: str | None
    actionable: bool


@dataclass(frozen=True, slots=True)
class RenderedBotHeader:
    """The header of a Bot-authored body, degraded by the same three states."""

    bot_id: str
    state: BotState
    display_name: str | None


@dataclass(frozen=True, slots=True)
class RenderedBody:
    """The render model of one body: an optional Bot header plus ordered parts."""

    bot: RenderedBotHeader | None
    parts: tuple[RenderedPart, ...]

    def visible_text(self) -> str:
        """What a reader sees (an active/renamed chip shows its resolved name)."""
        pieces: list[str] = []
        for part in self.parts:
            if isinstance(part, RenderedMention):
                pieces.append(
                    part.display_name if part.display_name is not None else part.visible_name
                )
            elif isinstance(part, RenderedText | RenderedCode):
                pieces.append(part.text)
        return "".join(pieces)


#: Parts of a rendered body. The Bot header is separate (there is at most one).
type RenderedPart = RenderedText | RenderedCode | RenderedMention


def _resolve(resolver: BotResolver, bot_id: str) -> tuple[BotState, str | None]:
    identity = resolver.resolve(bot_id)
    if identity is None:
        return BotState.UNRESOLVED, None
    if identity.state is BotState.UNRESOLVED:
        raise ValueError(
            "a BotResolver must return an active or deleted BotIdentity; "
            "an unknown id is represented by None (G05 D6)"
        )
    return identity.state, identity.display_name


def render(parsed: ParsedBody, resolver: BotResolver) -> RenderedBody:
    """Resolve every identity in ``parsed`` and return the render model (never writes anything)."""
    header: RenderedBotHeader | None = None
    if parsed.bot is not None:
        state, display_name = _resolve(resolver, parsed.bot.bot_id)
        header = RenderedBotHeader(bot_id=parsed.bot.bot_id, state=state, display_name=display_name)
    parts: list[RenderedPart] = []
    for segment in parsed.segments:
        if isinstance(segment, TextSegment):
            parts.append(RenderedText(text=segment.text))
        elif isinstance(segment, CodeSegment):
            parts.append(RenderedCode(text=segment.text, fenced=segment.fenced))
        else:
            assert isinstance(segment, MentionSegment)
            state, display_name = _resolve(resolver, segment.bot_id)
            parts.append(
                RenderedMention(
                    bot_id=segment.bot_id,
                    visible_name=segment.visible_name,
                    state=state,
                    display_name=display_name,
                    actionable=state is BotState.ACTIVE,
                )
            )
    return RenderedBody(bot=header, parts=tuple(parts))
