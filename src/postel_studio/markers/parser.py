"""Parse a raw comment body into ordered, positional segments (doc 14 §4, G05 D4/D5).

The parser answers one question: *what does this raw string mean as a message?* It never decides
whether to trust the markers it finds — that is :mod:`postel_studio.markers.trust`'s job, and the
``honoured`` argument is **keyword-only and required** so a caller cannot honour markers by accident
(G05 D5).

Two properties shape the output:

1. **Code is opaque.** A marker inside a fenced block or an inline code span is literal text (doc 14
   §3). Fences are consumed whole (including their lines and backticks) so the code segment is
   byte-identical to the source; an unclosed fence makes the rest of the body literal, which is
   CommonMark's own behaviour.
2. **Positions are exact.** Every mention records the offsets of its ``<postel-m-…>`` tag in the
   raw body, so a caller (or a test) can prove marker positions did not move. A mention's
   ``visible_name`` is the contiguous non-whitespace run immediately before the tag — exactly what
   :func:`postel_studio.markers.serializer.serialize` writes there (G05 D3/D4).

Marker-shaped but invalid tags (short ids, bad Crockford characters, uppercase tag names, trailing
junk) are treated like any unknown HTML tag: dropped from the visible text, never a mention, never
an error. Unknown non-``postel`` tags are ordinary text; HTML sanitisation is the page layer's job.
"""

from __future__ import annotations

import re
from dataclasses import dataclass
from typing import Final

from postel_studio.markers.tokens import BOT_TAG, MARKER_LIKE_RE, MARKER_RE


@dataclass(frozen=True, slots=True)
class TextSegment:
    """A run of ordinary text (verbatim)."""

    text: str


@dataclass(frozen=True, slots=True)
class CodeSegment:
    """A code span/block, kept verbatim (backticks/fence lines included).

    ``fenced=True`` is a fenced code block (````` ````` / ``~~~``); ``fenced=False`` is an inline
    code span. Both are literal as far as markers are concerned.
    """

    text: str
    fenced: bool


@dataclass(frozen=True, slots=True)
class MentionSegment:
    """A mention: the invisible marker plus the visible name snapshot that precedes it."""

    marker: str
    bot_id: str
    visible_name: str
    marker_start: int
    marker_end: int


@dataclass(frozen=True, slots=True)
class BotHeaderSegment:
    """The Bot-authored body marker, present **only** when it is the first bytes of the body.

    ``attempt_id`` is V08's additive suffix (doc 14 §2.1): ``None`` for the frozen
    ``<postel-b-ULID>``, the second ULID for ``<postel-b-ULID-ATTEMPT_ULID>``. It is identity
    evidence for the write path's idempotency lookup, never rendered.
    """

    marker: str
    bot_id: str
    marker_start: int
    marker_end: int
    attempt_id: str | None = None


#: Segments that can appear inside :attr:`ParsedBody.segments`. The Bot header is separate.
type Segment = TextSegment | CodeSegment | MentionSegment

_FENCE_OPEN_RE: Final = re.compile(r" {0,3}(?P<fence>`{3,}|~{3,})(?P<info>[^\n]*)")


@dataclass(frozen=True, slots=True)
class ParsedBody:
    """A parsed raw body: an optional Bot header plus ordered segments.

    ``visible_text()`` is what a reader sees when each mention chip renders as its *visible name*
    (the Bot header renders as nothing): it is the text the marker machinery is invisible in.
    """

    bot: BotHeaderSegment | None
    segments: tuple[Segment, ...]

    def visible_text(self) -> str:
        """The body with every marker (and the Bot header) removed, visible names kept."""
        pieces: list[str] = []
        for segment in self.segments:
            if isinstance(segment, MentionSegment):
                pieces.append(segment.visible_name)
            elif isinstance(segment, TextSegment | CodeSegment):
                pieces.append(segment.text)
        return "".join(pieces)


def _line_end(raw: str, start: int) -> int:
    """Index just past the next newline at/after ``start`` (or ``len(raw)``)."""
    newline = raw.find("\n", start)
    return len(raw) if newline < 0 else newline + 1


def _match_fence(raw: str, start: int) -> re.Match[str] | None:
    """Match an opening fence at a line start; ``None`` means "this backtick run is not a fence".

    The second condition (a backtick fence's info string may not contain a backtick) is
    CommonMark's, and it is what keeps an inline span like `````x``` `` from being mistaken for a
    fence.
    """
    if start != 0 and raw[start - 1] != "\n":
        return None
    match = _FENCE_OPEN_RE.match(raw, start)
    if match is None:
        return None
    fence = match.group("fence")
    if fence[0] == "`" and "`" in match.group("info"):
        return None
    return match


def _fenced_block_end(raw: str, start: int, fence: str) -> int:
    """Index just past the closing fence (or ``len(raw)`` when the block is never closed)."""
    char = fence[0]
    minimum = len(fence)
    index = _line_end(raw, start)
    while index < len(raw):
        end = _line_end(raw, index)
        line = raw[index:end].rstrip("\r\n")
        stripped = line.lstrip(" ")
        indent = len(line) - len(stripped)
        closing = stripped.rstrip()
        # A closing fence is >= the opening length, the same character, indented at most 3 spaces,
        # and carries nothing after it (CommonMark).
        if indent <= 3 and closing.startswith(char * minimum) and set(closing) <= {char}:
            return end
        index = end
    return len(raw)


def _backtick_run(raw: str, start: int) -> int:
    """Length of the backtick run starting at ``start``."""
    index = start
    while index < len(raw) and raw[index] == "`":
        index += 1
    return index - start


def _inline_code_end(raw: str, start: int) -> int | None:
    """End offset of an inline code span opened at ``start``, or ``None`` if it never closes.

    The closing run must be exactly as long as the opening run (CommonMark); a longer run is
    content, so the scan continues past it.
    """
    run = _backtick_run(raw, start)
    index = start + run
    while index < len(raw):
        if raw[index] != "`":
            index += 1
            continue
        length = _backtick_run(raw, index)
        if length == run:
            return index + length
        index += length
    return None


def _visible_name_start(raw: str, text_start: int, marker_start: int) -> int:
    """Start of the visible-name snapshot immediately before a mention marker.

    The rule is "the contiguous run of non-whitespace characters immediately before ``<``", with
    ``<``/``>``/backtick also stopping the run (they are hard boundaries of a name snapshot; the
    serializer refuses names containing them, G05 D3).
    """
    index = marker_start
    while index > text_start:
        char = raw[index - 1]
        if char.isspace() or char in "<>`":
            break
        index -= 1
    return index


def parse_body(raw_body: str, *, honoured: bool) -> ParsedBody:
    """Parse ``raw_body``; ``honoured=False`` makes every marker-shaped tag visually inert (D5).

    The flag is required so an untrusted body can never silently become trusted by forgetting it.
    """
    if not isinstance(raw_body, str):
        raise TypeError("a raw comment body is a str")
    segments: list[Segment] = []
    bot: BotHeaderSegment | None = None
    text_start = 0
    index = 0
    length = len(raw_body)

    def flush(end: int) -> None:
        if end > text_start:
            segments.append(TextSegment(raw_body[text_start:end]))

    while index < length:
        char = raw_body[index]
        if char == "`":
            fence = _match_fence(raw_body, index)
            if fence is not None:
                end = _fenced_block_end(raw_body, index, fence.group("fence"))
                flush(index)
                segments.append(CodeSegment(text=raw_body[index:end], fenced=True))
                index = text_start = end
                continue
            code_end = _inline_code_end(raw_body, index)
            if code_end is not None:
                flush(index)
                segments.append(CodeSegment(text=raw_body[index:code_end], fenced=False))
                index = text_start = code_end
                continue
            # An unmatched backtick run is literal text, not a code span.
            index += _backtick_run(raw_body, index)
            continue
        if char != "<":
            index += 1
            continue
        marker = MARKER_RE.match(raw_body, index)
        if marker is not None:
            tag_name, bot_id, attempt_id = marker.group(1), marker.group(2), marker.group(3)
            end = marker.end()
            if tag_name == BOT_TAG:
                if honoured and index == 0 and bot is None:
                    flush(index)
                    bot = BotHeaderSegment(
                        marker=marker.group(0),
                        bot_id=bot_id,
                        marker_start=index,
                        marker_end=end,
                        attempt_id=attempt_id,
                    )
                else:
                    # A body marker anywhere but the first bytes is not a header (doc 14 §3).
                    flush(index)
            elif attempt_id is not None:
                # doc 14 §2.1: the attempt suffix exists on bot markers only; a suffixed mention
                # is marker-shaped garbage, not a mention (inert, like any unknown tag).
                flush(index)
            elif honoured:
                name_start = _visible_name_start(raw_body, text_start, index)
                flush(name_start)
                segments.append(
                    MentionSegment(
                        marker=marker.group(0),
                        bot_id=bot_id,
                        visible_name=raw_body[name_start:index],
                        marker_start=index,
                        marker_end=end,
                    )
                )
            else:
                flush(index)
            index = text_start = end
            continue
        inert = MARKER_LIKE_RE.match(raw_body, index)
        if inert is not None:
            # Marker-shaped garbage behaves like an unknown HTML tag: invisible, not a chip.
            flush(index)
            index = text_start = inert.end()
            continue
        index += 1
    flush(length)
    return ParsedBody(bot=bot, segments=tuple(segments))
