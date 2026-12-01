"""Serialize a marker document into a raw comment body (doc 14 §3, G05 D3/D8).

This is the only place a marker token is **created**. Two things are non-negotiable and both exist
because of already-merged slices:

- a Bot-authored body starts with exactly one ``<postel-b-ULID>`` and nothing before it — G04's
  comment idempotency is ``raw_body.startswith(marker)`` (G04 D3, G05 D8), so moving the marker,
  adding a leading newline or a BOM would silently break comment dedupe;
- a mention is the visible plain name **immediately** followed by ``<postel-m-ULID>``, and no ``@``
  is ever emitted next to a Bot name (doc 14 §2): ``@`` is what renders a real GitHub user mention.

The serializer is **fail-closed** (G05 D3): rather than escaping or repairing an ambiguous document
it raises ``ValueError``. Ambiguity is detected twice — by the explicit checks below (clear
messages) and structurally by re-parsing the rendered body (``_verify_round_trip``): a document that
does not reproduce itself on parse cannot be serialized at all. That makes "serialize → parse
preserves text and marker positions" a property of the output, not a promise of the tests.

``CodePart.text`` is emitted **verbatim** — it must already contain its own backticks or fence
lines. The serializer never adds, strips or re-indents code (G04 sends the body byte-for-byte); the
``fenced`` flag only says which shape the caller claims, and the self-check proves the parser reads
it back as the same literal.
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import Final

from postel_studio.markers.parser import (
    CodeSegment,
    MentionSegment,
    ParsedBody,
    TextSegment,
    parse_body,
)
from postel_studio.markers.tokens import MARKER_LIKE_RE, bot_marker, is_ulid, mention_marker


@dataclass(frozen=True, slots=True)
class TextPart:
    """Ordinary text, emitted verbatim. Must not contain a marker-shaped token (G05 D3)."""

    text: str


@dataclass(frozen=True, slots=True)
class CodePart:
    """A code span/block, emitted verbatim (delimiters included). Markers inside are literal."""

    text: str
    fenced: bool = True


@dataclass(frozen=True, slots=True)
class MentionPart:
    """A mention: an optional visible-name snapshot + the invisible marker.

    ``visible_name=""`` means "no snapshot": the chip falls back to the resolved Bot name (doc 14
    §2's ``请 <marker> 看一下`` example). A non-empty name must be a plain name snapshot — no
    whitespace, ``<``, ``>``, backtick or ``@`` (G05 D3).
    """

    bot_id: str
    visible_name: str = ""


type Part = TextPart | CodePart | MentionPart

_FORBIDDEN_VISIBLE_NAME_CHARS: Final = frozenset("<>`@")

#: Characters that end a parser-recovered visible name; a mention may directly follow them.
_NAME_BOUNDARY_CHARS: Final = frozenset("<>`")


@dataclass(frozen=True, slots=True)
class MessageDoc:
    """A message about to become a raw body: an optional Bot author plus ordered parts.

    ``attempt_id`` (V08, doc 14 §2.1) is the idempotency identity of **this attempt** when the body
    is posted to a remote platform. Mint it once, when the comment is queued (the persisted queue
    row's ULID), and reuse it on every retry: :meth:`body_marker` is then the exact prefix both the
    body and the remote adapter's ``MarkerEnvelope.marker`` must carry. ``None`` keeps the frozen
    ``<postel-b-ULID>`` shape for local transcript bodies.
    """

    bot_id: str | None = None
    parts: tuple[Part, ...] = ()
    attempt_id: str | None = None

    def body_marker(self) -> str | None:
        """The body's leading bot marker (``None`` for a user body), attempt suffix included.

        This is the single source of the prefix: a producer that serializes this document and puts
        ``body_marker()`` in the ``MarkerEnvelope`` cannot have the two disagree (V08).
        """
        if self.bot_id is None:
            return None
        return bot_marker(self.bot_id, self.attempt_id)

    def visible_text(self) -> str:
        """The reader-visible text of the document (markers invisible, visible names kept)."""
        pieces: list[str] = []
        for part in self.parts:
            if isinstance(part, MentionPart):
                pieces.append(part.visible_name)
            elif isinstance(part, TextPart | CodePart):
                pieces.append(part.text)
        return "".join(pieces)


def _check_text(text: object) -> None:
    if not isinstance(text, str):
        raise TypeError("TextPart.text must be a str")
    if MARKER_LIKE_RE.search(text):
        raise ValueError(
            "plain text must not contain a marker-shaped token "
            "(<postel-b-…> / <postel-m-…>): the marker namespace is reserved for the serializer "
            "(a marker-shaped token is only allowed inside a CodePart, where it is literal)"
        )


def _check_mention(part: MentionPart, previous: Part | None) -> None:
    if not isinstance(part.bot_id, str) or not is_ulid(part.bot_id):
        raise ValueError(f"a mention Bot id must be a ULID: {part.bot_id!r}")
    name = part.visible_name
    if not isinstance(name, str):
        raise TypeError("MentionPart.visible_name must be a str")
    if isinstance(previous, TextPart) and previous.text:
        last = previous.text[-1]
        if not (last.isspace() or last in _NAME_BOUNDARY_CHARS):
            raise ValueError(
                "a mention must not be glued to plain text: the parser recovers the visible name "
                "as the token immediately before the marker, so put whitespace before the mention "
                "or use an empty visible name"
            )
    if not name:
        return
    if any(char.isspace() or char in _FORBIDDEN_VISIBLE_NAME_CHARS for char in name):
        raise ValueError(
            "a mention's visible name must be a plain name snapshot "
            "(no whitespace, '<', '>', '`' or '@')"
        )


def _render_parts(parts: tuple[Part, ...]) -> str:
    output: list[str] = []
    previous: Part | None = None
    for part in parts:
        if isinstance(part, TextPart):
            _check_text(part.text)
            output.append(part.text)
        elif isinstance(part, CodePart):
            if not isinstance(part.text, str):
                raise TypeError("CodePart.text must be a str")
            if not isinstance(part.fenced, bool):
                raise TypeError("CodePart.fenced must be a bool")
            output.append(part.text)
        elif isinstance(part, MentionPart):
            _check_mention(part, previous)
            output.append(part.visible_name + mention_marker(part.bot_id))
        else:
            raise TypeError(f"unknown message part: {type(part).__name__}")
        previous = part
    return "".join(output)


def _expected_signature(parts: tuple[Part, ...]) -> tuple[tuple[str, ...], ...]:
    """What the parser must produce from :func:`serialize`'s output (adjacent text merged)."""
    signature: list[tuple[str, ...]] = []
    for part in parts:
        if isinstance(part, TextPart):
            if not part.text:
                continue
            if signature and signature[-1][0] == "text":
                signature[-1] = ("text", signature[-1][1] + part.text)
            else:
                signature.append(("text", part.text))
        elif isinstance(part, CodePart):
            signature.append(("code", part.text, "fenced" if part.fenced else "inline"))
        else:
            signature.append(("mention", part.bot_id, part.visible_name))
    return tuple(signature)


def _parsed_signature(parsed: ParsedBody) -> tuple[tuple[str, ...], ...]:
    signature: list[tuple[str, ...]] = []
    for segment in parsed.segments:
        if isinstance(segment, TextSegment):
            if signature and signature[-1][0] == "text":
                signature[-1] = ("text", signature[-1][1] + segment.text)
            else:
                signature.append(("text", segment.text))
        elif isinstance(segment, CodeSegment):
            signature.append(("code", segment.text, "fenced" if segment.fenced else "inline"))
        else:
            assert isinstance(segment, MentionSegment)
            signature.append(("mention", segment.bot_id, segment.visible_name))
    return tuple(signature)


def _verify_round_trip(rendered: str, message: MessageDoc) -> None:
    """Prove the rendered body parses back to the same message; otherwise refuse to emit it."""
    parsed = parse_body(rendered, honoured=True)
    parsed_bot = None if parsed.bot is None else parsed.bot.bot_id
    if parsed_bot != message.bot_id:
        raise ValueError(
            "the document does not round-trip: its Bot header is not recoverable from the rendered "
            "body (a Bot body must start with exactly one <postel-b-…> marker)"
        )
    parsed_attempt = None if parsed.bot is None else parsed.bot.attempt_id
    if parsed_attempt != message.attempt_id:
        raise ValueError(
            "the document does not round-trip: its attempt id is not recoverable from the rendered "
            "body (doc 14 §2.1's additive bot-marker suffix)"
        )
    if _parsed_signature(parsed) != _expected_signature(message.parts):
        raise ValueError(
            "the document does not round-trip: parsing the rendered body does not reproduce the "
            "same text, code and mentions (check for unbalanced backticks or an ambiguous visible "
            "name adjacent to the marker)"
        )


def serialize(message: MessageDoc) -> str:
    """Render ``message`` as the raw body GitHub will store (doc 14 §2/§3).

    Raises ``ValueError`` for an invalid ULID, marker-shaped plain text, an ambiguous visible name
    or any document whose serialized form would not parse back to itself; ``TypeError`` for a
    non-:class:`MessageDoc` / bad part shape.
    """
    if not isinstance(message, MessageDoc):
        raise TypeError("serialize() takes a MessageDoc")
    if not isinstance(message.parts, tuple):
        raise TypeError("MessageDoc.parts must be a tuple of parts")
    if message.bot_id is not None and not is_ulid(message.bot_id):
        raise ValueError(f"a Bot body id must be a ULID: {message.bot_id!r}")
    body = _render_parts(message.parts)
    if message.bot_id is not None:
        body = bot_marker(message.bot_id, message.attempt_id) + body
    elif message.attempt_id is not None:
        raise ValueError(
            "an attempt id belongs to a Bot body: a document without a Bot id has no marker to "
            "scope (V08, doc 14 §2.1)"
        )
    _verify_round_trip(body, message)
    return body
