"""D04 · pure protocol vocabulary: caps, validation, payload shapes and settings merge.

Real behaviour, no mocks: every assertion is about a pure function, so the test is exactly the
contract. The caps here are the numbers doc 18 §5 / the D04 spec freeze; changing one without the
doc is what this file catches.
"""

from __future__ import annotations

import pytest

from postel_studio.domain import protocol
from postel_studio.domain.models import Permission
from postel_studio.domain.repos import BoundRepo, RepoBinding, ReviewPolicy
from postel_studio.domain.state import BotIdentity


def test_caps_are_the_frozen_numbers() -> None:
    assert protocol.PAGE_SIZE_MAX == 100
    assert protocol.PAGE_SIZE_DEFAULT == 50
    assert protocol.MESSAGE_MAX_CHARS == 200_000
    assert protocol.MENTIONS_MAX == 10
    assert protocol.TOOL_OUTPUT_MAX_BYTES == 1024 * 1024
    assert protocol.TREE_MAX_ENTRIES == 1000
    assert protocol.README_MAX_BYTES == 256 * 1024


def test_page_size_is_refused_not_clamped() -> None:
    assert protocol.page_size({}) == 50
    assert protocol.page_size({"limit": 1}) == 1
    assert protocol.page_size({"limit": 100}) == 100
    for bad in ({"limit": 0}, {"limit": 101}, {"limit": True}, {"limit": "50"}, {"limit": 50.0}):
        with pytest.raises(protocol.ProtocolError) as caught:
            protocol.page_size(bad)
        assert caught.value.code == "INVALID_PARAMS"


def test_require_text_enforces_caps_and_rejects_surrogates() -> None:
    assert protocol.require_text({"body": "hi"}, "body", max_chars=10) == "hi"
    with pytest.raises(protocol.ProtocolError) as caught:
        protocol.require_text({"body": "x" * 11}, "body", max_chars=10)
    assert caught.value.code == "INVALID_PARAMS"
    with pytest.raises(protocol.ProtocolError):
        protocol.require_text({"body": "   "}, "body", max_chars=10)
    with pytest.raises(protocol.ProtocolError):
        protocol.require_text({"body": "a\udcffb"}, "body", max_chars=10)


def test_require_list_of_ids_bounds_mentions() -> None:
    assert protocol.require_list_of_ids({"m": ["a"]}, "m", max_items=2) == ["a"]
    with pytest.raises(protocol.ProtocolError):
        protocol.require_list_of_ids({"m": []}, "m", max_items=2)
    with pytest.raises(protocol.ProtocolError):
        protocol.require_list_of_ids({"m": ["a", "b", "c"]}, "m", max_items=2)
    with pytest.raises(protocol.ProtocolError):
        protocol.require_list_of_ids({"m": ["a", 3]}, "m", max_items=2)


def test_permission_boundary_uses_the_registered_codes() -> None:
    assert protocol.require_permission({"permission": "L2+"}) == "L2+"
    for name in ("L3", "L4"):
        with pytest.raises(protocol.ProtocolError) as caught:
            protocol.require_permission({"permission": name})
        assert caught.value.code == "NOT_SUPPORTED"
    with pytest.raises(protocol.ProtocolError) as caught:
        protocol.require_permission({"permission": "l1"})
    assert caught.value.code == "INVALID_PARAMS"
    assert Permission.L2.value == "L2"


def test_thread_target_is_exactly_one_and_kind_bound() -> None:
    assert protocol.thread_target({"kind": "bot", "botId": "b1"}, "bot") == ("botId", "b1")
    with pytest.raises(protocol.ProtocolError):
        protocol.thread_target({"botId": "b1", "groupId": "g1"}, "bot")
    with pytest.raises(protocol.ProtocolError):
        protocol.thread_target({"kind": "nope"}, "nope")
    with pytest.raises(protocol.ProtocolError):
        protocol.thread_target({"kind": "bot"}, "bot")


def test_bounded_bytes_truncates_on_a_character_boundary() -> None:
    text, truncated = protocol.bounded_bytes("abc", 10)
    assert (text, truncated) == ("abc", False)
    # 2-byte scalars: a naive byte cut would split one and break the JSON.
    text, truncated = protocol.bounded_bytes("é" * 100, 20)
    assert truncated is True
    assert text.endswith(protocol.TRUNCATION_MARKER)
    assert len(text.encode("utf-8")) <= 20
    # A limit smaller than the marker itself cannot hold the marker: cut only, still flagged.
    tiny, tiny_truncated = protocol.bounded_bytes("é" * 100, 11)
    assert tiny_truncated is True
    assert len(tiny.encode("utf-8")) <= 11
    assert protocol.TRUNCATION_MARKER not in tiny


def test_bot_payload_has_exactly_the_frozen_fields() -> None:
    identity = BotIdentity(
        bot_id="bot_01J8Z3K4M5N6P7Q8R9S0T1V2W3",
        name="builder",
        permission="L2",
        created_at=1.0,
        color="#112233",
        avatar_seed="seed",
        provider="openai_chat",
        model="m1",
        approval_mode="auto",
        origin_repo_id="adec6540a725",
        folder_id="fld_1",
    )
    payload = protocol.bot_payload(identity)
    assert tuple(payload) == protocol.BOT_PAYLOAD_FIELDS
    assert payload["botId"] == identity.bot_id
    assert payload["deletedAt"] is None


def test_repo_payload_has_exactly_the_frozen_fields() -> None:
    from postel_studio.domain.models import Repo

    bound = BoundRepo(
        repo=Repo(
            repo_id="adec6540a725",
            path="/tmp/proj",
            origin_url=None,
            default_branch="main",
            added_at=1.0,
        ),
        binding=RepoBinding(),
        review_policy=ReviewPolicy.ASSISTED,
    )
    payload = protocol.repo_payload(bound, ("read",))
    assert tuple(payload) == protocol.REPO_PAYLOAD_FIELDS
    assert payload["reviewPolicy"] == "assisted"
    assert payload["capabilities"] == ["read"]


def test_settings_parse_fails_soft_and_merge_is_strict() -> None:
    parsed = protocol.settings_from_mapping({"defaultProvider": " ", "defaultApprovalMode": "x"})
    assert parsed.default_provider is None
    assert parsed.default_approval_mode == "ask"
    # D04b D11: `theme` is the fourth (and only new) key. `None` = "the user never chose", which the
    # dialog distinguishes from an explicit `system`; a stored garbage value degrades to `None`.
    assert parsed.to_payload() == {
        "defaultProvider": None,
        "defaultModel": None,
        "defaultApprovalMode": "ask",
        "theme": None,
        # D08: the fifth key (the reasoning 档位 selected by the user).
        "defaultReasoning": None,
        # U07-S19: the four keys the M4 dialog hard-disabled, with their documented defaults.
        "density": "comfortable",
        "locale": "zh-CN",
        "timezone": "Asia/Shanghai",
        "chatPreferences": {
            "enterToSend": True,
            "showToolActivity": True,
            "streamReplies": True,
            "autoLoadImages": False,
        },
        # U28: the custom approval rules are always part of the payload (default: none).
        "approvalRules": [],
        # U27: the local account (settings.json only) and the global checkout cap.
        "localIdentity": {"name": "local", "color": "#3ec5a8"},
        "checkoutLimit": 8,
    }
    assert protocol.settings_from_mapping({"theme": "purple"}).theme is None
    assert protocol.settings_from_mapping({"theme": "light"}).theme == "light"
    merged_theme = protocol.merge_settings(parsed, {"theme": "system"})
    assert merged_theme.theme == "system"
    assert protocol.merge_settings(merged_theme, {"theme": None}).theme is None
    with pytest.raises(protocol.ProtocolError) as caught_theme:
        protocol.merge_settings(parsed, {"theme": "LIGHT"})
    assert caught_theme.value.code == "INVALID_PARAMS"
    merged = protocol.merge_settings(
        parsed, {"defaultProvider": "openai_chat", "defaultModel": "m1"}
    )
    assert merged.default_provider == "openai_chat"
    assert merged.default_model == "m1"
    cleared = protocol.merge_settings(merged, {"defaultProvider": None})
    assert cleared.default_provider is None
    for bad in (
        {"unknown": 1},
        {"defaultProvider": ""},
        {"defaultModel": 3},
        {"defaultApprovalMode": "sometimes"},
        {"theme": "auto"},
        {"theme": 7},
    ):
        with pytest.raises(protocol.ProtocolError) as caught:
            protocol.merge_settings(merged, bad)
        assert caught.value.code == "INVALID_PARAMS"


def test_approval_mode_and_review_policy_vocabularies() -> None:
    assert protocol.ensure_approval_mode({"approvalMode": "never"}) == "never"
    with pytest.raises(protocol.ProtocolError):
        protocol.ensure_approval_mode({"approvalMode": "sometimes"})
    assert protocol.require_review_policy({"reviewPolicy": "manual"}) == "manual"
    with pytest.raises(protocol.ProtocolError):
        protocol.require_review_policy({"reviewPolicy": "review"})
