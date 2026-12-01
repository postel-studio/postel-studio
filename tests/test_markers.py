"""G05 acceptance: marker tokens, serializer, parser, trust boundary and Bot-identity rendering.

Pure tests (no database, no network, no files): the slice's contract is a pure pipeline, so the
proof is a pure pipeline plus a corpus. The storage binding has its own file
(``tests/test_markers_store.py``) because it is the package's only IO boundary.

Doc 14 is authoritative for the marker format; :file:`docs/design/issues/G05-markers.md` freezes the
rulings (D1–D13) and maps every acceptance criterion to one of these tests. The three properties
most likely to rot silently are asserted here as properties, not examples: the round-trip corpus
(serialize → parse → identical bytes), "no ``@`` anywhere in serializer output", and the
code-fence/literal rule.
"""

from __future__ import annotations

import re

import pytest

from postel_studio.domain.models import ulid as kernel_ulid
from postel_studio.markers import (
    BotIdentity,
    BotState,
    CodePart,
    CodeSegment,
    CommentRef,
    MentionPart,
    MentionSegment,
    MessageDoc,
    ParsedBody,
    RenderedMention,
    RenderedText,
    TextPart,
    TextSegment,
    bot_marker,
    is_ulid,
    markers_honoured,
    mention_marker,
    new_ulid,
    parse_body,
    parse_comment,
    render,
    serialize,
    ulid,
    ulid_timestamp_ms,
)
from postel_studio.markers.tokens import CROCKFORD_ALPHABET, ULID_LENGTH
from postel_studio.remote import MarkerEnvelope

# Fixed ULIDs: valid Crockford base32 (26 chars), readable in failure messages.
BOT_A = "01J8Z3K4M5N6P7Q8R9S0T1V2W3"
BOT_B = "01J8Z3K4M5N6P7Q8R9S0T1V2W4"
BOT_C = "01J8Z3K4M5N6P7Q8R9S0T1V2W5"
ACCOUNT = "acct-github-1"
COMMENT = "platform-comment-1"


class DictLookup:
    """The smallest possible ``TrustedCommentLookup`` (the pure seam of D5)."""

    def __init__(self, trusted: set[tuple[str, str]] | None = None) -> None:
        self.trusted = trusted or set()
        self.calls: list[dict[str, str]] = []

    def is_trusted(self, *, account_id: str, platform_comment_id: str) -> bool:
        self.calls.append({"account_id": account_id, "platform_comment_id": platform_comment_id})
        return (account_id, platform_comment_id) in self.trusted


class DictResolver:
    """A dict-backed ``BotResolver``; ids not present resolve to ``None`` (unresolved)."""

    def __init__(self, bots: dict[str, BotIdentity] | None = None) -> None:
        self.bots = bots or {}

    def resolve(self, bot_id: str) -> BotIdentity | None:
        return self.bots.get(bot_id)


def _corpus() -> list[MessageDoc]:
    """Documents the serializer must accept; used for the round-trip and no-``@`` properties."""
    return [
        MessageDoc(bot_id=BOT_A, parts=(TextPart("收到，开始改。"),)),
        MessageDoc(
            bot_id=BOT_A,
            parts=(TextPart("请 "), MentionPart(BOT_B, "Reviewer"), TextPart(" 看一下这个提交。")),
        ),
        MessageDoc(
            bot_id=BOT_A,
            parts=(
                TextPart("hello\r\nworld\r\n"),
                MentionPart(BOT_C, ""),
                TextPart("tail"),
            ),
        ),
        MessageDoc(
            bot_id=BOT_A,
            parts=(
                TextPart("用户 "),
                MentionPart(BOT_B, "评审员"),
                TextPart(" 和 "),
                MentionPart(BOT_C, "builder-2"),
                TextPart(" 都看"),
            ),
        ),
        MessageDoc(
            bot_id=BOT_A,
            parts=(
                TextPart("示例：\n"),
                CodePart(f"```python\nprint('<postel-m-{BOT_B}>')\n```\n", fenced=True),
                TextPart("结束"),
            ),
        ),
        MessageDoc(bot_id=None, parts=(TextPart("用户消息 "), MentionPart(BOT_B, "Reviewer"))),
        MessageDoc(parts=(TextPart("no marker at all"),)),
        MessageDoc(
            bot_id=BOT_A,
            parts=(
                TextPart("inline "),
                CodePart(f"`<postel-b-{BOT_A}>`", fenced=False),
                TextPart(" 然后 "),
                MentionPart(BOT_B, "Reviewer"),
            ),
        ),
    ]


def _recompose(parsed: ParsedBody) -> str:
    """Rebuild the raw body from parsed segments: byte-identical means nothing was lost."""
    pieces: list[str] = []
    if parsed.bot is not None:
        pieces.append(parsed.bot.marker)
    for segment in parsed.segments:
        if isinstance(segment, MentionSegment):
            pieces.append(segment.visible_name + segment.marker)
        else:
            pieces.append(segment.text)
    return "".join(pieces)


def _doc_from_parsed(parsed: ParsedBody) -> MessageDoc:
    parts: list[TextPart | CodePart | MentionPart] = []
    for segment in parsed.segments:
        if isinstance(segment, MentionSegment):
            parts.append(MentionPart(segment.bot_id, segment.visible_name))
        elif isinstance(segment, CodeSegment):
            parts.append(CodePart(segment.text, fenced=segment.fenced))
        else:
            parts.append(TextPart(segment.text))
    return MessageDoc(bot_id=None if parsed.bot is None else parsed.bot.bot_id, parts=tuple(parts))


def _mentions(parsed: ParsedBody) -> list[tuple[str, str]]:
    return [
        (segment.bot_id, segment.visible_name)
        for segment in parsed.segments
        if isinstance(segment, MentionSegment)
    ]


# ---------------------------------------------------------------------------
# ULIDs (acceptance 1)
# ---------------------------------------------------------------------------


def test_ulid_is_26_crockford_characters_and_encodes_its_timestamp() -> None:
    value = ulid(now_ms=1733000000000, randomness=bytes(range(10)))
    assert len(value) == ULID_LENGTH
    assert set(value) <= set(CROCKFORD_ALPHABET)
    assert is_ulid(value)
    assert ulid_timestamp_ms(value) == 1733000000000
    assert ulid(now_ms=1733000000000, randomness=bytes(range(10))) == value


def test_ulid_rejects_invalid_lengths_and_alphabet() -> None:
    valid = ulid(now_ms=1733000000000, randomness=bytes(range(10)))
    for bad in ("", "short", valid[:-1], valid + "0", valid.lower(), "I" * 26, "L" * 26, "O" * 26):
        assert not is_ulid(bad), bad
    assert not is_ulid(12345678901234567890123456)  # not a str
    with pytest.raises(ValueError):
        bot_marker("not-a-ulid")
    with pytest.raises(ValueError):
        mention_marker("not-a-ulid")
    with pytest.raises(ValueError):
        ulid(now_ms=1 << 48)
    with pytest.raises(ValueError):
        ulid(now_ms=0, randomness=b"too-short")


def test_ulid_is_monotonic_within_a_process() -> None:
    values = [new_ulid() for _ in range(500)]
    assert values == sorted(values)
    assert len(set(values)) == len(values)
    assert all(is_ulid(value) for value in values)


def test_ulid_matches_the_kernel_ulid_for_the_same_parts() -> None:
    # The marker dialect owns its encoder (G05 D7) but must not drift from the kernel's format.
    for now_ms, randomness in (
        (0, b"\x00" * 10),
        (1733000000000, bytes(range(10))),
        ((1 << 48) - 1, b"\xff" * 10),
    ):
        assert ulid(now_ms=now_ms, randomness=randomness) == kernel_ulid(now_ms, randomness)


# ---------------------------------------------------------------------------
# Serializer (acceptance 2, 3, 4)
# ---------------------------------------------------------------------------


def test_bot_body_starts_with_the_body_marker_and_g04_prefix_holds() -> None:
    body = serialize(MessageDoc(bot_id=BOT_A, parts=(TextPart("收到，开始改。"),)))
    marker = bot_marker(BOT_A)
    assert body.startswith(marker)
    assert body[: len(marker)] == marker
    assert body.count("<postel-b-") == 1
    # G04 looks comments up by prefix identity; the marker a caller hands the adapter is this one.
    envelope = MarkerEnvelope(marker=marker)
    assert body.startswith(envelope.marker)


def test_an_attempt_suffix_is_additive_and_parses_back() -> None:
    """V08 / doc 14 §2.1: the bot marker may carry an attempt id; the frozen token is unchanged."""
    attempt = "01J8Z3K4M5N6P7Q8R9S0T1V2X1"
    # Additivity: without an attempt the token is byte-identical to the frozen §2 form.
    assert bot_marker(BOT_A) == f"<postel-b-{BOT_A}>"
    # With one, it is the same bot id plus a second ULID inside the same tag.
    assert bot_marker(BOT_A, attempt) == f"<postel-b-{BOT_A}-{attempt}>"

    document = MessageDoc(bot_id=BOT_A, attempt_id=attempt, parts=(TextPart("收到。"),))
    assert document.body_marker() == bot_marker(BOT_A, attempt)
    body = serialize(document)
    assert body == f"{bot_marker(BOT_A, attempt)}收到。"
    parsed = parse_body(body, honoured=True)
    assert parsed.bot is not None
    assert parsed.bot.bot_id == BOT_A
    assert parsed.bot.attempt_id == attempt
    # The visible text is unchanged: the suffix is invisible identity, not content.
    assert parsed.visible_text() == "收到。"


def test_an_invalid_or_misplaced_attempt_id_is_refused() -> None:
    """An attempt id is a ULID and it scopes a Bot body — neither rule may be skipped."""
    with pytest.raises(ValueError):
        bot_marker(BOT_A, "not-a-ulid")
    with pytest.raises(ValueError):
        serialize(MessageDoc(attempt_id="01J8Z3K4M5N6P7Q8R9S0T1V2X1", parts=()))
    # A malformed suffix is marker-shaped garbage: inert, and the Bot body is not recoverable.
    parsed = parse_body(f"<postel-b-{BOT_A}-short>hi", honoured=True)
    assert parsed.bot is None


def test_a_suffixed_mention_marker_is_inert() -> None:
    """Doc 14 §2.1: the attempt suffix belongs to bot markers only."""
    parsed = parse_body(
        f"Reviewer<postel-m-{BOT_B}-01J8Z3K4M5N6P7Q8R9S0T1V2X1> 看一下", honoured=True
    )
    assert parsed.bot is None
    assert not any(isinstance(segment, MentionSegment) for segment in parsed.segments)


def test_serializer_emits_visible_name_immediately_before_the_mention_marker() -> None:
    body = serialize(
        MessageDoc(
            bot_id=BOT_A,
            parts=(TextPart("请 "), MentionPart(BOT_B, "Reviewer"), TextPart(" 看")),
        )
    )
    tag = mention_marker(BOT_B)
    assert f"Reviewer{tag}" in body
    assert body.count(tag) == 1
    assert "Reviewer " not in body  # no space between the name and the invisible marker


def test_serializer_never_emits_an_at_sign() -> None:
    for doc in _corpus():
        body = serialize(doc)
        assert "@" not in body, body
        assert "<@" not in body


def test_serializer_leaves_code_fences_byte_for_byte() -> None:
    code = f"```text\n<postel-m-{BOT_B}>\n```\n"
    body = serialize(MessageDoc(bot_id=BOT_A, parts=(TextPart("看：\n"), CodePart(code, True))))
    assert code in body
    # A marker-shaped token inside code stays exactly where the code was; it is not rewritten.
    assert body.count(f"<postel-m-{BOT_B}>") == 1


def test_serializer_refuses_a_marker_shaped_token_in_plain_text() -> None:
    for marker in (
        f"<postel-m-{BOT_B}>",
        f"<postel-b-{BOT_A}>",
        f"<postel-m-{BOT_B} junk>",
    ):
        with pytest.raises(ValueError, match="marker-shaped"):
            serialize(MessageDoc(parts=(TextPart(f"quote {marker} here"),)))
    # ... but inside code it is literal content and therefore allowed.
    body = serialize(MessageDoc(parts=(CodePart(f"`<postel-m-{BOT_B}>`", fenced=False),)))
    assert f"<postel-m-{BOT_B}>" in body


def test_serializer_refuses_an_ambiguous_visible_name() -> None:
    for bad_name in ("Re viewer", "a<b", "a>b", "a`b", "a@b", "na\nme", "a\tb"):
        with pytest.raises(ValueError, match="visible name"):
            serialize(MessageDoc(parts=(TextPart("请 "), MentionPart(BOT_B, bad_name))))


def test_serializer_refuses_a_mention_glued_to_plain_text() -> None:
    for name in ("Reviewer", ""):
        with pytest.raises(ValueError, match="glued"):
            serialize(MessageDoc(parts=(TextPart("请"), MentionPart(BOT_B, name))))
    # Whitespace before the mention is the supported spelling.
    assert serialize(MessageDoc(parts=(TextPart("请 "), MentionPart(BOT_B, "Reviewer")))).endswith(
        f"Reviewer{mention_marker(BOT_B)}"
    )


def test_serializer_refuses_an_invalid_bot_id() -> None:
    with pytest.raises(ValueError, match="ULID"):
        serialize(MessageDoc(bot_id="not-a-ulid", parts=(TextPart("hi"),)))
    with pytest.raises(ValueError, match="ULID"):
        serialize(MessageDoc(parts=(TextPart("hi "), MentionPart("not-a-ulid", "X"))))
    with pytest.raises(TypeError):
        serialize("not a doc")  # type: ignore[arg-type]
    with pytest.raises(TypeError):
        serialize(MessageDoc(parts=(object(),)))  # type: ignore[arg-type]


# ---------------------------------------------------------------------------
# Parser (acceptance 4, 5, 6)
# ---------------------------------------------------------------------------


def test_a_body_without_markers_is_one_text_segment() -> None:
    parsed = parse_body("hello 世界", honoured=True)
    assert parsed.bot is None
    assert parsed.segments == (TextSegment("hello 世界"),)
    assert parsed.visible_text() == "hello 世界"


def test_empty_body_has_no_segments() -> None:
    for honoured in (True, False):
        parsed = parse_body("", honoured=honoured)
        assert parsed.bot is None
        assert parsed.segments == ()
        assert parsed.visible_text() == ""


def test_parser_extracts_the_visible_name_from_the_token_before_the_marker() -> None:
    tag = mention_marker(BOT_B)
    body = f"请 Reviewer{tag} 看"
    parsed = parse_body(body, honoured=True)
    assert len(parsed.segments) == 3
    mention = parsed.segments[1]
    assert isinstance(mention, MentionSegment)
    assert mention.visible_name == "Reviewer"
    assert mention.bot_id == BOT_B
    assert body[mention.marker_start : mention.marker_end] == tag
    assert body[mention.marker_start - len("Reviewer") : mention.marker_start] == "Reviewer"
    assert parsed.visible_text() == "请 Reviewer 看"


def test_mention_without_a_visible_name_parses_with_an_empty_name() -> None:
    tag = mention_marker(BOT_B)
    parsed = parse_body(f"请 {tag} 看", honoured=True)
    assert _mentions(parsed) == [(BOT_B, "")]
    assert parsed.visible_text() == "请  看"


def test_a_marker_inside_a_fenced_block_is_literal_text() -> None:
    tag = mention_marker(BOT_B)
    code = f"```text\n<postel-m-{BOT_B}>\n```\n"
    parsed = parse_body(f"看这个：\n{code}", honoured=True)
    assert parsed.bot is None
    assert _mentions(parsed) == []
    codes = [segment for segment in parsed.segments if isinstance(segment, CodeSegment)]
    assert len(codes) == 1
    assert codes[0].fenced is True
    assert codes[0].text == code
    assert tag in codes[0].text
    assert tag not in parsed.visible_text().replace(code, "")


def test_an_unclosed_fence_makes_the_rest_literal() -> None:
    parsed = parse_body(f"```\n<postel-m-{BOT_B}>\n", honoured=True)
    assert _mentions(parsed) == []
    assert len(parsed.segments) == 1
    segment = parsed.segments[0]
    assert isinstance(segment, CodeSegment)
    assert segment.fenced is True


def test_a_marker_inside_inline_code_is_literal_text() -> None:
    parsed = parse_body(f"`<postel-m-{BOT_B}>`", honoured=True)
    assert _mentions(parsed) == []
    segment = parsed.segments[0]
    assert isinstance(segment, CodeSegment)
    assert segment.fenced is False
    assert segment.text == f"`<postel-m-{BOT_B}>`"


def test_malformed_and_uppercase_marker_tags_are_inert() -> None:
    for bad in (
        f"<postel-m-{BOT_B[:-1]}>",  # 25-character id
        f"<postel-m-{'I' * 26}>",  # invalid Crockford alphabet
        f"<POSTEL-M-{BOT_B}>",  # uppercase tag name is not a marker (doc 14 §3)
        f"<postel-m-{BOT_B} extra>",  # trailing junk
        f"</postel-m-{BOT_B}>",  # closing form
    ):
        parsed = parse_body(f"before {bad} after", honoured=True)
        assert parsed.bot is None, bad
        assert _mentions(parsed) == [], bad
        # An unknown HTML tag is invisible on GitHub; keeping its text would show the raw tag.
        assert bad not in parsed.visible_text(), bad
        assert parsed.visible_text() == "before  after", bad


def test_a_bot_marker_is_a_header_only_at_the_start_of_the_body() -> None:
    tag = bot_marker(BOT_A)
    at_start = parse_body(f"{tag}hello", honoured=True)
    assert at_start.bot is not None
    assert at_start.bot.bot_id == BOT_A
    assert at_start.visible_text() == "hello"

    for body in (f"x{tag}hello", f" {tag}hello", f"<postel-m-{BOT_B}>{tag}hello"):
        parsed = parse_body(body, honoured=True)
        assert parsed.bot is None, body
        assert tag not in parsed.visible_text(), body


def test_parser_tolerates_unknown_html_tags_as_text() -> None:
    parsed = parse_body("<span>hi</span>", honoured=True)
    assert parsed.visible_text() == "<span>hi</span>"


def test_parser_keeps_crlf_and_unicode_text_exactly() -> None:
    raw = "第一行\r\n第二行 émoji 🚀\r\n"
    parsed = parse_body(raw, honoured=True)
    assert parsed.segments == (TextSegment(raw),)
    assert parsed.visible_text() == raw


def test_code_fence_quoting_a_marker_does_not_swallow_the_real_mention() -> None:
    quoted = mention_marker(BOT_A)
    real = mention_marker(BOT_B)
    body = f"```\n{quoted}\n```\n\n 真的 {real} 在这"
    parsed = parse_body(body, honoured=True)
    assert _mentions(parsed) == [(BOT_B, "")]


def test_parse_body_requires_the_trust_flag() -> None:
    with pytest.raises(TypeError):
        parse_body("hello")  # type: ignore[call-arg]


# ---------------------------------------------------------------------------
# Round-trip property (acceptance 5)
# ---------------------------------------------------------------------------


def test_round_trip_preserves_visible_text_segments_and_marker_positions() -> None:
    for doc in _corpus():
        body = serialize(doc)
        parsed = parse_body(body, honoured=True)
        assert (None if parsed.bot is None else parsed.bot.bot_id) == doc.bot_id
        assert parsed.visible_text() == doc.visible_text()
        assert _mentions(parsed) == [
            (part.bot_id, part.visible_name) for part in doc.parts if isinstance(part, MentionPart)
        ]
        for segment in parsed.segments:
            if isinstance(segment, MentionSegment):
                assert body[segment.marker_start : segment.marker_end] == segment.marker
                start = segment.marker_start - len(segment.visible_name)
                assert body[start : segment.marker_start] == segment.visible_name
        # Strongest form: rebuilding the raw body from the parse is byte-identical.
        assert _recompose(parsed) == body


def test_reserializing_a_parsed_trusted_body_is_byte_identical() -> None:
    for doc in _corpus():
        body = serialize(doc)
        assert serialize(_doc_from_parsed(parse_body(body, honoured=True))) == body


def test_trusted_false_makes_every_marker_inert() -> None:
    body = serialize(
        MessageDoc(
            bot_id=BOT_A,
            parts=(
                TextPart("请 "),
                MentionPart(BOT_B, "Reviewer"),
                TextPart(" 看\n"),
                CodePart(f"```\n<postel-m-{BOT_C}>\n```\n", fenced=True),
            ),
        )
    )
    parsed = parse_body(body, honoured=False)
    assert parsed.bot is None
    assert _mentions(parsed) == []
    # No marker tag survives outside code; prose and the literal code block do.
    visible = parsed.visible_text()
    assert bot_marker(BOT_A) not in visible
    assert mention_marker(BOT_B) not in visible
    assert "请 Reviewer 看" in visible
    assert f"<postel-m-{BOT_C}>" in visible


# ---------------------------------------------------------------------------
# Trust boundary (acceptance 7)
# ---------------------------------------------------------------------------


def test_markers_are_honoured_only_when_the_lookup_says_trusted() -> None:
    body = serialize(
        MessageDoc(
            bot_id=BOT_A,
            parts=(TextPart("hi "), MentionPart(BOT_B, "Reviewer"), TextPart(" end")),
        )
    )
    lookup = DictLookup({(ACCOUNT, COMMENT)})
    trusted = parse_comment(lookup, CommentRef(ACCOUNT, COMMENT), body)
    assert trusted.bot is not None and trusted.bot.bot_id == BOT_A
    assert _mentions(trusted) == [(BOT_B, "Reviewer")]

    untrusted = parse_comment(lookup, CommentRef(ACCOUNT, "another-comment"), body)
    assert untrusted.bot is None
    assert _mentions(untrusted) == []


def test_spoofed_marker_in_an_unrecorded_comment_is_inert() -> None:
    # A third party pasted a well-formed marker into a comment we did not create.
    body = f"look at <postel-m-{BOT_B}> this"
    lookup = DictLookup(set())
    parsed = parse_comment(lookup, CommentRef(ACCOUNT, COMMENT), body)
    assert parsed.bot is None
    assert _mentions(parsed) == []
    assert mention_marker(BOT_B) not in parsed.visible_text()
    assert parsed.visible_text() == "look at  this"
    assert len(lookup.calls) == 1  # exactly one trust decision per body


def test_a_recorded_untrusted_comment_renders_as_plain_text() -> None:
    body = f"<postel-b-{BOT_A}>hello <postel-m-{BOT_B}> world"
    lookup = DictLookup(set())  # the pair is recorded with trusted = 0 in the store; not trusted
    parsed = parse_comment(lookup, CommentRef(ACCOUNT, COMMENT), body)
    assert parsed.bot is None
    assert _mentions(parsed) == []
    assert parsed.visible_text() == "hello  world"


def test_trust_lookup_is_asked_with_the_account_and_the_platform_comment_id() -> None:
    lookup = DictLookup(set())
    comment = CommentRef(ACCOUNT, COMMENT)
    assert markers_honoured(lookup, comment) is False
    assert lookup.calls == [{"account_id": ACCOUNT, "platform_comment_id": COMMENT}]

    blank = DictLookup({("", "")})
    assert markers_honoured(blank, CommentRef("", "")) is False
    assert markers_honoured(blank, CommentRef(ACCOUNT, "")) is False
    assert blank.calls == []  # a malformed ref is never a licence to honour markers


# ---------------------------------------------------------------------------
# Deleted / unresolved rendering (acceptance 8)
# ---------------------------------------------------------------------------


def _mention_parsed(visible_name: str = "old-name") -> ParsedBody:
    body = f"ping {visible_name}{mention_marker(BOT_B)} please"
    return parse_body(body, honoured=True)


def test_active_mention_resolves_renames_by_marker_id() -> None:
    resolver = DictResolver({BOT_B: BotIdentity(BOT_B, "new-name", BotState.ACTIVE)})
    rendered = render(_mention_parsed(), resolver)
    chips = [part for part in rendered.parts if isinstance(part, RenderedMention)]
    assert len(chips) == 1
    chip = chips[0]
    assert chip.state is BotState.ACTIVE
    assert chip.display_name == "new-name"  # the marker id wins over the visible snapshot
    assert chip.visible_name == "old-name"
    assert chip.actionable is True
    assert rendered.visible_text() == "ping new-name please"


def test_deleted_bot_renders_a_tombstone_chip_without_dropping_text() -> None:
    resolver = DictResolver({BOT_B: BotIdentity(BOT_B, "gone-bot", BotState.DELETED)})
    parsed = _mention_parsed()
    rendered = render(parsed, resolver)
    chip = next(part for part in rendered.parts if isinstance(part, RenderedMention))
    assert chip.state is BotState.DELETED
    assert chip.display_name == "gone-bot"
    assert chip.visible_name == "old-name"
    assert chip.actionable is False
    # Every word of the body survives; the chip is not actionable and nothing was rewritten.
    assert rendered.visible_text() == "ping gone-bot please"
    assert [part.text for part in rendered.parts if isinstance(part, RenderedText)] == [
        "ping ",
        " please",
    ]


def test_unresolved_bot_keeps_the_visible_name_and_is_not_actionable() -> None:
    rendered = render(_mention_parsed(), DictResolver())
    chip = next(part for part in rendered.parts if isinstance(part, RenderedMention))
    assert chip.state is BotState.UNRESOLVED
    assert chip.display_name is None
    assert chip.visible_name == "old-name"
    assert chip.actionable is False
    assert rendered.visible_text() == "ping old-name please"


def test_a_deleted_bot_message_header_degrades_but_keeps_its_text() -> None:
    body = serialize(MessageDoc(bot_id=BOT_A, parts=(TextPart("历史消息"),)))
    parsed = parse_body(body, honoured=True)
    rendered = render(
        parsed, DictResolver({BOT_A: BotIdentity(BOT_A, "gone-bot", BotState.DELETED)})
    )
    assert rendered.bot is not None
    assert rendered.bot.state is BotState.DELETED
    assert rendered.bot.display_name == "gone-bot"
    assert rendered.visible_text() == "历史消息"


def test_rendering_an_untrusted_body_has_no_chips() -> None:
    body = serialize(
        MessageDoc(
            bot_id=BOT_A,
            parts=(TextPart("hi "), MentionPart(BOT_B, "Reviewer"), TextPart(" end")),
        )
    )
    parsed = parse_body(body, honoured=False)
    rendered = render(
        parsed,
        DictResolver(
            {
                BOT_A: BotIdentity(BOT_A, "builder", BotState.ACTIVE),
                BOT_B: BotIdentity(BOT_B, "Reviewer", BotState.ACTIVE),
            }
        ),
    )
    assert rendered.bot is None
    assert [part for part in rendered.parts if isinstance(part, RenderedMention)] == []


def test_resolver_must_not_return_an_unresolved_identity() -> None:
    resolver = DictResolver({BOT_B: BotIdentity(BOT_B, "x", BotState.UNRESOLVED)})
    with pytest.raises(ValueError, match="BotResolver"):
        render(_mention_parsed(), resolver)


def test_visible_name_snapshot_is_never_guessed_from_an_unresolved_id() -> None:
    rendered = render(_mention_parsed("name-from-history"), DictResolver())
    chip = next(part for part in rendered.parts if isinstance(part, RenderedMention))
    assert chip.display_name is None
    assert chip.visible_name == "name-from-history"


def test_marker_token_regex_does_not_match_arbitrary_text() -> None:
    from postel_studio.markers import MARKER_RE

    assert MARKER_RE.fullmatch(f"<postel-m-{BOT_B}>") is not None
    assert MARKER_RE.fullmatch(f"<postel-x-{BOT_B}>") is None
    assert re.fullmatch(r"<postel-[bm]-[0-9A-HJKMNP-TV-Z]{26}>", f"<postel-m-{BOT_B}>")
