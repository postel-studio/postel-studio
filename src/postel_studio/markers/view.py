"""The page-facing render model (U08): segments + identity state as JSON, and nothing else.

Why this module exists: doc 14 §4 defines a pipeline whose **decisions** (which bytes are markers,
whether they may be honoured, which Bot an id names) are server-side facts, while the **painting**
(chip geometry, colours, tooltips) is page copy. G05 built the first half as pure functions
(:func:`postel_studio.markers.parser.parse_body` + :func:`postel_studio.markers.render.render`).
This module is the seam between them: it composes those two into **one** JSON-serialisable model so
the page has exactly one thing to render and no grammar of its own — U03's JS mirror of
``markers.parse`` is deleted with this change (``docs/design/issues/U08-marker-rendering.md`` D1).

It deliberately contains **no user-facing copy**: ``web/assets.py`` is the only L4 module allowed
strings a user reads (02-layers §6). The model names a ``state``; the page owns the tooltip.

Four guarantees, each pinned by ``tests/test_markers_view.py``:

1. **No raw marker text can appear in the model** — not in ``text``, not in ``code``, nowhere. A
   marker becomes a ``mention`` part when honoured and is **removed** like an unknown HTML tag when
   not (doc 14 §4).
2. **An untrusted body has no mention parts at all**, so no page code path can paint a chip for it:
   trust is a property *of the model*, not a flag the renderer is trusted to honour (D4).
3. **Resolution is batched** (doc 14 §5.4): one lookup per distinct Bot id for a whole page of
   bodies, never one per mention per render.
4. **Code is opaque**: a fenced block or inline span is one ``code`` part, byte-identical to the
   source, and a marker inside it is text — inherited from G05, not re-decided here (D5).
"""

from __future__ import annotations

from collections.abc import Iterable
from typing import Final, Protocol

from postel_studio.markers.parser import MentionSegment, ParsedBody, parse_body
from postel_studio.markers.render import (
    BotIdentity,
    BotResolver,
    BotState,
    RenderedBotHeader,
    RenderedCode,
    RenderedMention,
    RenderedPart,
    RenderedText,
    render,
)

#: The three part kinds (``docs/design/issues/U08-marker-rendering.md`` D2).
KIND_TEXT: Final[str] = "text"
KIND_CODE: Final[str] = "code"
KIND_MENTION: Final[str] = "mention"

#: Global Bot ids are ``bot_<ULID>`` (D04a), but a marker can only carry the ULID — a legacy
#: ``{repo}/{name}`` id is not encodable at all (:func:`postel_studio.markers.tokens.bot_marker`
#: refuses it). The page needs the global id (it opens `bot.get`), so the model speaks global ids
#: and this module owns the one place the prefix is added. ``postel_studio.domain.state`` has the
#: same constant; ``tests/test_markers_view.py`` asserts the two are equal so they cannot drift.
GLOBAL_BOT_PREFIX: Final[str] = "bot_"


def global_bot_id(marker_id: str) -> str:
    """``01J8Z3…`` (what the marker carries) → ``bot_01J8Z3…`` (what the store and the page use)."""
    return GLOBAL_BOT_PREFIX + marker_id


class BotLookup(Protocol):
    """The page's identity seam: one row per id, **including tombstones** (G05 ``BotResolver``).

    ``None`` means "this machine does not know the id" — purged, wrong scope, or never a real Bot;
    the model degrades to ``unresolved`` and the visible name from the raw text is kept (doc 14
    §5.2). It must not raise for an unknown id: that is a normal state, not an error.
    """

    def __call__(self, bot_id: str) -> BotIdentity | None: ...


def identity(bot_id: str, display_name: str, *, deleted: bool) -> BotIdentity:
    """Build the renderer's identity from a Bot row (``deleted`` = ``deleted_at is not None``)."""
    return BotIdentity(
        bot_id=bot_id,
        display_name=display_name,
        state=BotState.DELETED if deleted else BotState.ACTIVE,
    )


class _IdentityCache:
    """``BotResolver`` over an injected lookup, memoised for one page (doc 14 §5.4)."""

    def __init__(self, lookup: BotLookup) -> None:
        self._lookup = lookup
        self._seen: dict[str, BotIdentity | None] = {}

    def resolve(self, bot_id: str) -> BotIdentity | None:
        """``bot_id`` here is the **marker id** (bare ULID) because that is what G05 hands over."""
        global_id = global_bot_id(bot_id)
        if global_id not in self._seen:
            self._seen[global_id] = self._lookup(global_id)
        return self._seen[global_id]


def bot_ids(raw_body: str, *, trusted: bool) -> tuple[str, ...]:
    """Every **global** Bot id this body needs resolved, de-duplicated, in document order.

    Callers use this to resolve a page's identities before building models (`markers.store` does the
    real lookup); the model builder batches internally too, so this exists for callers that want to
    prefetch. An untrusted body needs nothing resolved — it will have no mention parts at all.
    """
    parsed = parse_body(raw_body, honoured=trusted)
    ids: list[str] = []
    if parsed.bot is not None:
        ids.append(global_bot_id(parsed.bot.bot_id))
    for segment in parsed.segments:
        if isinstance(segment, MentionSegment):
            global_id = global_bot_id(segment.bot_id)
            if global_id not in ids:
                ids.append(global_id)
    return tuple(ids)


def _bot_payload(header: RenderedBotHeader) -> dict[str, object]:
    """The author header: identity from the local Bot row, degraded by the same three states."""
    return {
        "botId": global_bot_id(header.bot_id),
        "name": header.display_name,
        "state": header.state.value,
    }


def _mention_payload(mention: RenderedMention) -> dict[str, object]:
    """A mention chip. ``name`` is the resolved name, or the *visible* name for ``unresolved``.

    ``trusted`` is always ``True``: an untrusted body never produces a mention part at all, and
    writing the invariant into the payload makes it assertable instead of implied.
    """
    name = mention.display_name if mention.display_name is not None else mention.visible_name
    return {
        "kind": KIND_MENTION,
        "botId": global_bot_id(mention.bot_id),
        "name": name,
        "state": mention.state.value,
        "actionable": mention.actionable,
        "trusted": True,
    }


def _part_payload(part: RenderedPart) -> dict[str, object]:
    if isinstance(part, RenderedText):
        return {"kind": KIND_TEXT, "text": part.text}
    if isinstance(part, RenderedCode):
        return {"kind": KIND_CODE, "text": part.text, "fenced": part.fenced}
    assert isinstance(part, RenderedMention)
    return _mention_payload(part)


def _model(parsed: ParsedBody, *, trusted: bool, resolver: BotResolver) -> dict[str, object]:
    rendered = render(parsed, resolver)
    return {
        "trusted": trusted,
        "bot": None if rendered.bot is None else _bot_payload(rendered.bot),
        "parts": [_part_payload(part) for part in rendered.parts],
    }


def page_models(
    bodies: Iterable[str], *, trusted: bool, lookup: BotLookup
) -> list[dict[str, object]]:
    """Build one model per body, resolving every distinct Bot id at most once for the page.

    ``trusted`` is a property of the **surface**, not of the body (U08 D4): a thread page passes
    ``True`` because the kernel stored these bodies, a README/remote page passes ``False``. Mixing
    provenances in one call is not supported on purpose — one call, one provenance, no accidental
    upgrade.
    """
    resolver = _IdentityCache(lookup)
    return [
        _model(parse_body(raw_body, honoured=trusted), trusted=trusted, resolver=resolver)
        for raw_body in bodies
    ]


def body_model(raw_body: str, *, trusted: bool, lookup: BotLookup) -> dict[str, object]:
    """One body's model; the single-message case of :func:`page_models`."""
    return page_models([raw_body], trusted=trusted, lookup=lookup)[0]


__all__ = [
    "GLOBAL_BOT_PREFIX",
    "KIND_CODE",
    "KIND_MENTION",
    "KIND_TEXT",
    "BotIdentity",
    "BotLookup",
    "BotState",
    "body_model",
    "bot_ids",
    "global_bot_id",
    "identity",
    "page_models",
]
