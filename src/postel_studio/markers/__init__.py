"""Agent comment markers (doc 14): tokens, serializer, parser, trust boundary, Bot identity model.

Bots speak through the user's own remote account, so their identity travels as invisible HTML tags
in the raw Markdown body (doc 14 §1/§2). This package is the executable form of that contract, split
by responsibility and by layer:

- :mod:`postel_studio.markers.tokens` — ULID primitives + the
  ``<postel-b-ULID>`` / ``<postel-m-ULID>`` grammar (pure);
- :mod:`postel_studio.markers.serializer` — :class:`MessageDoc` → raw body; the bot marker is the
  body's **first bytes** (G04's idempotency depends on it), a mention is a visible name immediately
  followed by the invisible marker, no ``@`` is ever emitted, code is emitted byte-for-byte;
- :mod:`postel_studio.markers.parser` — raw body → ordered, positional segments; fenced and inline
  code are literal and opaque; marker-shaped garbage is inert (pure);
- :mod:`postel_studio.markers.trust` — the injected :class:`TrustedCommentLookup` seam: only a
  comment recorded with ``trusted = 1`` has its markers honoured, everything else renders as plain
  text (pure);
- :mod:`postel_studio.markers.render` — ``active`` / ``deleted`` / ``unresolved`` Bot states and the
  pure render model (no user-facing copy; U08 owns labels, doc 14 §5);
:mod:`postel_studio.markers.view` — the same model as **JSON for the page** (U08): the one seam
  between the pure pipeline and ``web/assets.py``, so the page has no marker grammar of its own.

:mod:`postel_studio.markers.store` is **deliberately not re-exported**: it is the package's only
storage boundary (it opens ``state.db`` to read the D03 tables) and importing this package must stay
free of SQLite. Pages that need the real lookup import it explicitly, exactly like
``remote/github/service.py``'s default factory is imported explicitly.

Rulings, boundary matrix and evidence live in ``docs/design/issues/G05-markers.md``.
"""

from __future__ import annotations

from postel_studio.markers.parser import (
    BotHeaderSegment,
    CodeSegment,
    MentionSegment,
    ParsedBody,
    TextSegment,
    parse_body,
)
from postel_studio.markers.render import (
    BotIdentity,
    BotResolver,
    BotState,
    RenderedBody,
    RenderedBotHeader,
    RenderedCode,
    RenderedMention,
    RenderedText,
    render,
)
from postel_studio.markers.serializer import (
    CodePart,
    MentionPart,
    MessageDoc,
    TextPart,
    serialize,
)
from postel_studio.markers.tokens import (
    BOT_MARKER_PREFIX,
    BOT_TAG,
    CROCKFORD_ALPHABET,
    MARKER_LIKE_RE,
    MARKER_RE,
    MENTION_MARKER_PREFIX,
    MENTION_TAG,
    ULID_LENGTH,
    bot_marker,
    is_ulid,
    mention_marker,
    new_ulid,
    ulid,
    ulid_timestamp_ms,
)
from postel_studio.markers.trust import (
    CommentRef,
    TrustedCommentLookup,
    markers_honoured,
    parse_comment,
)
from postel_studio.markers.view import (
    KIND_CODE,
    KIND_MENTION,
    KIND_TEXT,
    BotLookup,
    body_model,
    bot_ids,
    identity,
    page_models,
)

__all__ = [
    "BOT_MARKER_PREFIX",
    "BOT_TAG",
    "CROCKFORD_ALPHABET",
    "GLOBAL_BOT_PREFIX",
    "KIND_CODE",
    "KIND_MENTION",
    "KIND_TEXT",
    "MARKER_LIKE_RE",
    "MARKER_RE",
    "MENTION_MARKER_PREFIX",
    "MENTION_TAG",
    "ULID_LENGTH",
    "BotHeaderSegment",
    "BotIdentity",
    "BotLookup",
    "BotResolver",
    "BotState",
    "CodePart",
    "CodeSegment",
    "CommentRef",
    "MentionPart",
    "MentionSegment",
    "MessageDoc",
    "ParsedBody",
    "RenderedBody",
    "RenderedBotHeader",
    "RenderedCode",
    "RenderedMention",
    "RenderedText",
    "TextPart",
    "TextSegment",
    "TrustedCommentLookup",
    "body_model",
    "bot_ids",
    "bot_marker",
    "global_bot_id",
    "identity",
    "is_ulid",
    "markers_honoured",
    "mention_marker",
    "new_ulid",
    "page_models",
    "parse_body",
    "parse_comment",
    "render",
    "serialize",
    "ulid",
    "ulid_timestamp_ms",
]
