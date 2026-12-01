"""U08 acceptance: the page-facing render model (``markers/view.py``).

The slice's contract is *"the server decides segments and trust; the page renders them"*
(:file:`docs/design/issues/U08-marker-rendering.md`). These tests are that contract at the only
layer where it can be tested without a browser: the JSON the page actually receives.

Three properties are asserted as **properties over a corpus**, not as examples, because they are the
ones that rot silently:

1. **No raw marker text can appear in the model** — concatenate every ``text`` and ``code`` field
   and assert the marker grammar is absent. This is the row's own words ("no raw marker text is
   ever visible"), lifted to where it can be checked on every body.
2. **An untrusted body produces no mention parts at all** — the page cannot paint a chip it was
   never handed, so trust cannot be "forgotten" by a renderer.
3. **Code is opaque** — a marker inside a fence comes out as one ``code`` part, byte-identical.

The boundary matrix rows (B1–B14) are named in each test's docstring so the spec and this file can
be diffed against each other.
"""

from __future__ import annotations

import re

import pytest

from postel_studio.markers import view
from postel_studio.markers.render import BotIdentity, BotState

# Fixed ULIDs: valid Crockford base32 (26 chars), readable in failure messages.
BOT_A = "01J8Z3K4M5N6P7Q8R9S0T1V2W3"
BOT_B = "01J8Z3K4M5N6P7Q8R9S0T1V2W4"
UNKNOWN = "01J8Z3K4M5N6P7Q8R9S0T1V9ZZ"

BOT_A_ID = f"bot_{BOT_A}"
BOT_B_ID = f"bot_{BOT_B}"
UNKNOWN_ID = f"bot_{UNKNOWN}"

ACTIVE = BotIdentity(bot_id=BOT_A_ID, display_name="Builder", state=BotState.ACTIVE)
TOMBSTONE = BotIdentity(bot_id=BOT_B_ID, display_name="Retired", state=BotState.DELETED)

MARKER_TEXT = re.compile(r"postel-[bm]-")


def lookup_for(*identities: BotIdentity) -> view.BotLookup:
    """A lookup over exactly these identities; every other id is unknown (``None``)."""
    table = {item.bot_id: item for item in identities}

    def lookup(bot_id: str):
        return table.get(bot_id)

    return lookup


def no_identity(bot_id: str) -> BotIdentity | None:
    assert bot_id
    return None


def model(
    raw_body: str, *, trusted: bool = True, identities: tuple[BotIdentity, ...] = ()
) -> dict[str, object]:
    return view.body_model(raw_body, trusted=trusted, lookup=lookup_for(*identities))


def parts(result: dict[str, object]) -> list[dict[str, object]]:
    value = result["parts"]
    assert isinstance(value, list)
    return value


def texts(result: dict[str, object]) -> str:
    """Everything the reader would see, prose **and** code (chips excluded — they are not text)."""
    return "".join(
        str(part.get("text", "")) for part in parts(result) if part["kind"] in {"text", "code"}
    )


def prose(result: dict[str, object]) -> str:
    """Only the prose parts: code is *supposed* to keep a marker literal (doc 14 §3)."""
    return "".join(str(part.get("text", "")) for part in parts(result) if part["kind"] == "text")


def mentions(result: dict[str, object]) -> list[dict[str, object]]:
    return [part for part in parts(result) if part["kind"] == "mention"]


# ---------------------------------------------------------------------------
# The two invariants the slice exists for
# ---------------------------------------------------------------------------


def test_no_raw_marker_text_is_ever_visible() -> None:
    """The row's headline: whichever state, the tag itself is never in the model's text."""
    corpus = [
        f"请 Reviewer<postel-m-{BOT_A}> 看一下这个提交。",
        f"<postel-b-{BOT_A}>收到，开始改。",
        f"unknown<postel-m-{UNKNOWN}> and retired<postel-m-{BOT_B}>",
        f"```\nfence<postel-m-{BOT_A}>\n```\n后文",
        f"`inline<postel-m-{BOT_A}>` 后文",
        f"<postel-m-{BOT_A}>",
        f"尾部的提及 Reviewer<postel-m-{BOT_A}>",
        # Marker-shaped garbage: inert in both modes, never a chip, never visible.
        "<postel-m-SHORT> <postel-M-01J8Z3K4M5N6P7Q8R9S0T1V2W3> <postel-m-BADULID>",
    ]
    for trusted in (True, False):
        for raw in corpus:
            result = model(
                raw,
                trusted=trusted,
                identities=(
                    ACTIVE,
                    TOMBSTONE,
                ),
            )
            # Prose never shows a marker (the row's own words). Code is the documented exception:
            # a fenced/inline marker is *literal* there (doc 14 §3, U03-S05) — B4/B5 pin that.
            assert not MARKER_TEXT.search(prose(result)), (trusted, raw, prose(result))
            for part in mentions(result):
                assert not MARKER_TEXT.search(str(part.get("name", ""))), (raw, part)


def test_untrusted_body_has_no_mention_parts() -> None:
    """B9 / D4.3: untrusted ⇒ inert. Nothing in the model can become a chip, ever."""
    raw = f"由我写的 <postel-m-{BOT_A}> 不是提及。"
    result = model(raw, trusted=False, identities=(ACTIVE,))
    assert result["trusted"] is False
    assert mentions(result) == []
    # The tag is *removed* like an unknown HTML tag (doc 14 §4), the prose survives around it.
    assert texts(result) == "由我写的  不是提及。"


def test_a_trusted_mention_carries_the_trusted_invariant() -> None:
    """D2: a mention part is always trusted — an untrusted body never produces one."""
    result = model(f"Reviewer<postel-m-{BOT_A}>", trusted=True, identities=(ACTIVE,))
    assert [part["trusted"] for part in mentions(result)] == [True]
    degraded = view.body_model(f"Reviewer<postel-m-{BOT_A}>", trusted=True, lookup=no_identity)
    assert mentions(degraded)[0]["state"] == "unresolved"
    assert mentions(degraded)[0]["trusted"] is True


# ---------------------------------------------------------------------------
# B1–B6 · positions, fences and code
# ---------------------------------------------------------------------------


def test_b1_bot_header_at_offset_zero_is_not_text() -> None:
    """B1: the header is identity, not prose; the author line comes from the Bot row."""
    result = model(f"<postel-b-{BOT_A}>收到，开始改。", identities=(ACTIVE,))
    assert result["bot"] == {"botId": BOT_A_ID, "name": "Builder", "state": "active"}
    assert texts(result) == "收到，开始改。"


def test_b1_bot_header_must_be_the_first_bytes() -> None:
    """B1 (negative): a bot marker anywhere else is not a header (doc 14 §3)."""
    result = model(f"先说一句。<postel-b-{BOT_A}>", identities=(ACTIVE,))
    assert result["bot"] is None
    assert texts(result) == "先说一句。"


def test_b2_mention_at_offset_zero_keeps_an_empty_visible_name() -> None:
    """B2: no text before the tag ⇒ the visible name is empty, and no name is invented."""
    result = model(f"<postel-m-{UNKNOWN}>", identities=(ACTIVE,))
    part = mentions(result)[0]
    assert part == {
        "kind": "mention",
        "botId": UNKNOWN_ID,
        "name": "",
        "state": "unresolved",
        "actionable": False,
        "trusted": True,
    }


def test_b3_mention_mid_prose_keeps_both_sides() -> None:
    """B3: the visible name is the contiguous run before ``<``; the prose is untouched."""
    result = model(f"请 Reviewer<postel-m-{BOT_A}> 看一下这个提交。", identities=(ACTIVE,))
    assert mentions(result) == [
        {
            "kind": "mention",
            "botId": BOT_A_ID,
            "name": "Builder",
            "state": "active",
            "actionable": True,
            "trusted": True,
        }
    ]
    assert texts(result) == "请  看一下这个提交。"


def test_b4_marker_inside_a_fence_is_one_code_part() -> None:
    """B4: fenced code is literal and byte-identical; no chip inside it."""
    raw = f"````\nfence<postel-m-{BOT_A}>\n````\n后文"
    result = model(raw, identities=(ACTIVE,))
    assert [part["kind"] for part in parts(result)] == ["code", "text"]
    code = parts(result)[0]
    assert code["fenced"] is True
    assert code["text"] == f"````\nfence<postel-m-{BOT_A}>\n````\n"  # byte-identical to the source
    assert mentions(result) == []


def test_b5_marker_inside_an_inline_span_is_code() -> None:
    """B5: an inline span is a ``code`` part with ``fenced: False``."""
    result = model(f"`inline <postel-m-{BOT_A}>` 后文", identities=(ACTIVE,))
    kinds = [part["kind"] for part in parts(result)]
    assert kinds == ["code", "text"]
    assert parts(result)[0]["fenced"] is False
    assert mentions(result) == []


def test_b6_unclosed_fence_swallows_the_rest() -> None:
    """B6: CommonMark's own behaviour — an unclosed fence is literal to end of body."""
    result = model(f"```\n<postel-m-{BOT_A}>\nnever closed", identities=(ACTIVE,))
    assert mentions(result) == []
    assert [part["kind"] for part in parts(result)] == ["code"]


# ---------------------------------------------------------------------------
# B7–B10 · the three identity states and the long name
# ---------------------------------------------------------------------------


def test_b7_unknown_id_is_unresolved_with_the_visible_name() -> None:
    """B7: unresolved keeps the visible name from the body; no guessing, not actionable."""
    result = model(f"Ghost<postel-m-{UNKNOWN}> 在吗", identities=(ACTIVE,))
    part = mentions(result)[0]
    assert part["state"] == "unresolved"
    assert part["name"] == "Ghost"
    assert part["actionable"] is False


def test_b8_tombstone_renders_the_deleted_state_with_the_row_name() -> None:
    """B8: deleted ⇒ the tombstone row's name (a rename before deletion still reads right)."""
    result = model(
        f"Retired<postel-m-{BOT_B}> 以前说过",
        identities=(
            ACTIVE,
            TOMBSTONE,
        ),
    )
    part = mentions(result)[0]
    assert part["state"] == "deleted"
    assert part["name"] == "Retired"
    assert part["actionable"] is False


def test_b8_tombstoned_bot_header_degrades_too() -> None:
    """B8 (author line): the same three states apply to a Bot-authored body's header."""
    result = model(f"<postel-b-{BOT_B}>历史消息", identities=(TOMBSTONE,))
    assert result["bot"] == {"botId": BOT_B_ID, "name": "Retired", "state": "deleted"}


def test_b9_untrusted_readme_shaped_body_is_inert() -> None:
    """B9: the README case — a tag a third party typed is dropped, not honoured."""
    raw = f"# 伪造\n\nEscaped<postel-m-{BOT_A}> here."
    result = model(raw, trusted=False, identities=(ACTIVE,))
    assert mentions(result) == []
    assert "postel" not in texts(result)


def test_b10_very_long_visible_name_is_not_truncated_in_the_model() -> None:
    """B10: the model never truncates; ellipsis is CSS, not data loss."""
    long_name = "N" * 200
    result = model(f"{long_name}<postel-m-{UNKNOWN}>", identities=(ACTIVE,))
    assert mentions(result)[0]["name"] == long_name


# ---------------------------------------------------------------------------
# B11–B14 · garbage, boundaries, duplicates, empty body
# ---------------------------------------------------------------------------


@pytest.mark.parametrize(
    "garbage",
    [
        "<postel-m-SHORT>",
        f"<postel-M-{BOT_A}>",
        "<postel-m-01J8Z3K4M5N6P7Q8R9S0T1V2WI>",  # I is not Crockford
        f"</postel-m-{BOT_A}>",
    ],
)
def test_b11_marker_shaped_garbage_is_inert_in_both_modes(garbage: str) -> None:
    """B11: *within the grammar* (`postel-[bm]-…`, any case) invalid tags are dropped like unknown
    HTML. A tag outside the grammar (`postel-x-…`) is ordinary text, exactly as G05's parser says —
    it is not a marker and nothing here may turn it into one.
    """
    for trusted in (True, False):
        result = model(f"前{garbage}后", trusted=trusted, identities=(ACTIVE,))
        assert mentions(result) == []
        assert result["bot"] is None
        assert not MARKER_TEXT.search(prose(result))
    outside = model(f"前<postel-x-{BOT_A}>后", identities=(ACTIVE,))
    assert mentions(outside) == []
    assert outside["bot"] is None
    assert texts(outside) == f"前<postel-x-{BOT_A}>后"


def test_b12_marker_at_the_end_of_the_body() -> None:
    """B12: the name is recovered with nothing after the tag."""
    result = model(f"最后是 Builder<postel-m-{BOT_A}>", identities=(ACTIVE,))
    assert mentions(result)[0]["name"] == "Builder"
    assert texts(result) == "最后是 "


def test_b13_two_mentions_of_the_same_bot_are_two_parts() -> None:
    """B13: one marker is one chip; no dedupe (the reader wrote it twice)."""
    raw = f"A<postel-m-{BOT_A}> 和 B<postel-m-{BOT_A}>"
    result = model(raw, identities=(ACTIVE,))
    assert len(mentions(result)) == 2
    assert {part["state"] for part in mentions(result)} == {"active"}


def test_b14_body_that_is_only_a_bot_marker() -> None:
    """B14: header only ⇒ the page has an author and an empty body, not an error."""
    result = model(f"<postel-b-{BOT_A}>", identities=(ACTIVE,))
    assert result["bot"] == {"botId": BOT_A_ID, "name": "Builder", "state": "active"}
    assert parts(result) == []
    assert result["trusted"] is True


# ---------------------------------------------------------------------------
# Batching (doc 14 §5.4) and the empty-body case
# ---------------------------------------------------------------------------


def test_page_models_resolve_each_id_once() -> None:
    """doc 14 §5.4: one batch per page — N bodies mentioning one Bot cost one lookup."""
    seen: list[str] = []

    def counting(bot_id: str) -> BotIdentity | None:
        seen.append(bot_id)
        return ACTIVE if bot_id == BOT_A_ID else None

    bodies = [f"m{i} Builder<postel-m-{BOT_A}>" for i in range(20)]
    models = view.page_models(bodies, trusted=True, lookup=counting)
    assert len(models) == 20
    assert seen == [BOT_A_ID]


def test_bot_ids_reports_the_header_and_each_mention_once() -> None:
    raw = f"<postel-b-{BOT_A}>a Builder<postel-m-{BOT_A}> b Ghost<postel-m-{UNKNOWN}>"
    assert view.bot_ids(raw, trusted=True) == (BOT_A_ID, UNKNOWN_ID)
    # Untrusted bodies need no identities at all — nothing will be asked of the lookup.
    assert view.bot_ids(raw, trusted=False) == ()


def test_empty_body_is_a_text_part_with_nothing_in_it() -> None:
    result = model("")
    assert result == {"trusted": True, "bot": None, "parts": []}


def test_identity_helper_maps_the_row_shape() -> None:
    """`identity()` is the one conversion from a Bot row to the renderer's type (U08 D4)."""
    assert view.identity(BOT_A_ID, "Builder", deleted=False).state is BotState.ACTIVE
    assert view.identity(BOT_B_ID, "Retired", deleted=True).state is BotState.DELETED
