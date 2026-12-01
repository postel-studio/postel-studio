"""D08 · the run resolution order and the reasoning consumer (issue #124).

The order is the contract (spec D5): **Bot columns → the user's default → the environment**, applied
identically to chat runs (`RunsService`) and Bot tasks (`NativeSession`). The last test is the
end-to-end acceptance: a real HTTP provider, a vault-only key, an empty environment and a selected
reasoning 档位 — the run succeeds and the captured request body proves the parameter reached the
wire.

No mocks: real SQLite, the real `Vault`, the real `LoopRuntime` and R02's loopback provider server.
"""

from __future__ import annotations

import json
from pathlib import Path

import pytest

from postel_studio import run_spec
from postel_studio.domain import providers as vocab
from postel_studio.domain.protocol import ProtocolError, Settings, merge_settings
from postel_studio.provider_service import ProviderService
from postel_studio.run_spec import END_TURN
from postel_studio.runner import NativeSession, ProviderConfig
from postel_studio.security.vault import Vault
from postel_studio.storage.db import Provider, ProviderModel, ProviderStore
from postel_studio.storage.paths import VAULT_DIR
from tests.openai_stub import OpenAIChatStub, StubResponse, sse_chunks

API_KEY = "sk-d08-resolution-secret-abcdef"
FINISH_STOP = {"choices": [{"delta": {}, "finish_reason": "stop"}]}


class _SettingsFile:
    def __init__(self, path: Path) -> None:
        self._path = path

    def read(self) -> Settings:
        try:
            raw = json.loads(self._path.read_text(encoding="utf-8"))
        except (FileNotFoundError, json.JSONDecodeError):
            return Settings()
        return Settings(
            default_provider=raw.get("defaultProvider"),
            default_model=raw.get("defaultModel"),
            default_approval_mode=raw.get("defaultApprovalMode", "ask"),
            theme=raw.get("theme"),
            default_reasoning=raw.get("defaultReasoning"),
        )

    def write(self, settings: Settings) -> None:
        self._path.write_text(json.dumps(settings.to_payload()), encoding="utf-8")


def _registry(
    tmp_path: Path,
    *,
    env: ProviderConfig | None = None,
) -> tuple[ProviderService, ProviderStore, Vault, _SettingsFile]:
    store = ProviderStore(tmp_path / "state.db")
    vault = Vault(tmp_path / VAULT_DIR, keyring_enabled=False)
    settings = _SettingsFile(tmp_path / "settings.json")
    service = ProviderService(
        store,
        vault,
        settings,
        env=env
        or ProviderConfig(
            provider="openai_chat",
            model="env-model",
            base_url="http://127.0.0.1:9/v1",
            api_key="",
        ),
    )
    return service, store, vault, settings


def _add_provider(
    service: ProviderService,
    provider_id: str,
    *,
    base_url: str = "https://gateway.example/v1",
    key: str = API_KEY,
) -> None:
    now = 1.0
    service._store.insert_provider(
        Provider(
            provider_id=provider_id,
            display_name=provider_id,
            protocol="openai_chat",
            base_url=base_url,
            api_key_ref=vocab.vault_ref(provider_id),
            created_at=now,
            updated_at=now,
        )
    )
    service._vault.put(vocab.vault_ref(provider_id), key)


def _add_model(service: ProviderService, provider_id: str, model_id: str, **kwargs: object) -> None:
    service._store.insert_model(
        ProviderModel(
            provider_id=provider_id,
            model_id=model_id,
            display_name=model_id,
            context_window=kwargs.get("context_window", 1000),  # type: ignore[arg-type]
            max_output_tokens=kwargs.get("max_output_tokens", 100),  # type: ignore[arg-type]
            input_types=("text",),
            reasoning=kwargs.get("reasoning"),  # type: ignore[arg-type]
            created_at=1.0,
        )
    )


# ---------------------------------------------------------------------------
# The order itself
# ---------------------------------------------------------------------------


def test_resolution_order_bot_then_default_then_environment(tmp_path: Path) -> None:
    service, _store, _vault, settings = _registry(tmp_path)
    _add_provider(service, "acme")
    _add_provider(service, "beta")
    settings.write(Settings(default_provider="beta", default_model="b-model"))

    from_bot = service.resolve("acme", "a-model")
    assert (from_bot.provider, from_bot.model, from_bot.source) == ("acme", "a-model", "bot")

    from_default = service.resolve(None, None)
    assert (from_default.provider, from_default.model, from_default.source) == (
        "beta",
        "b-model",
        "default",
    )

    # A Bot pinned to a provider that no longer exists falls through to the default (D5).
    from_fallthrough = service.resolve("deleted-provider", None)
    assert (from_fallthrough.provider, from_fallthrough.source) == ("beta", "default")


def test_environment_is_the_last_resort(tmp_path: Path) -> None:
    env = ProviderConfig(
        provider="openai_chat",
        model="env-model",
        base_url="http://127.0.0.1:9/v1",
        api_key="env-secret",
    )
    service, _store, _vault, _settings = _registry(tmp_path, env=env)
    resolved = service.resolve(None, None)
    assert (resolved.provider, resolved.model, resolved.source) == (
        "openai_chat",
        "env-model",
        "environment",
    )
    assert resolved.api_key == "env-secret"
    assert "env-secret" not in repr(resolved)


def test_acp_legacy_is_history_not_a_hint(tmp_path: Path) -> None:
    service, _store, _vault, settings = _registry(tmp_path)
    _add_provider(service, "acme")
    settings.write(
        Settings(default_provider="acme", default_model="a-model", default_reasoning="low")
    )
    _add_model(service, "acme", "a-model", reasoning=(("low", "low"),))
    resolved = service.resolve("acp-legacy", None)
    assert (resolved.provider, resolved.model) == ("acme", "a-model")


def test_nothing_configured_and_unreadable_key_are_different_errors(tmp_path: Path) -> None:
    service, _store, vault, _settings = _registry(tmp_path)
    with pytest.raises(vocab.ProviderUnavailableError) as empty:
        service.resolve(None, None)
    assert empty.value.code == vocab.ADAPTER_UNAVAILABLE
    assert "没有登记任何模型提供商" in empty.value.message

    _add_provider(service, "acme")
    _add_model(service, "acme", "a-model")
    vault.delete(vocab.vault_ref("acme"))
    with pytest.raises(vocab.ProviderUnavailableError) as missing:
        service.resolve("acme", "a-model")
    assert missing.value.code == vocab.ADAPTER_UNAVAILABLE
    assert "密钥 missing" in missing.value.message

    # An unreadable vault is a different code: the next step is "re-enter the key", not "configure".
    (tmp_path / VAULT_DIR / "vault.json").write_text("{not json", encoding="utf-8")
    with pytest.raises(vocab.ProviderUnavailableError) as unreadable:
        service.resolve("acme", "a-model")
    assert unreadable.value.code == vocab.PROVIDER_AUTH
    assert "unreadable" in unreadable.value.message


def test_availability_distinguishes_the_three_states(tmp_path: Path) -> None:
    service, _store, vault, settings = _registry(tmp_path)
    assert service.availability().state == "empty"

    _add_provider(service, "acme")
    assert service.availability().configured is True
    assert service.availability().state == "provider"

    settings.write(Settings(default_provider="acme", default_model="a-model"))
    assert service.availability().model == "a-model"

    vault.delete(vocab.vault_ref("acme"))
    missing = service.availability()
    assert missing.configured is False
    assert missing.state == "missing"
    assert "1 个模型提供商已登记" in missing.detail

    (tmp_path / VAULT_DIR / "vault.json").write_text("{not json", encoding="utf-8")
    assert service.availability().state == "unreadable"


def test_default_reasoning_is_a_validated_settings_key() -> None:
    merged = merge_settings(Settings(), {"defaultReasoning": "high"})
    assert merged.to_payload()["defaultReasoning"] == "high"
    assert merge_settings(merged, {"defaultReasoning": None}).default_reasoning is None
    with pytest.raises(ProtocolError):
        merge_settings(Settings(), {"defaultReasoning": "HIGH"})
    with pytest.raises(ProtocolError):
        merge_settings(Settings(), {"defaultReasoning": ""})


# ---------------------------------------------------------------------------
# Acceptance: a real run, vault key, empty environment, reasoning on the wire
# ---------------------------------------------------------------------------


def test_a_real_run_succeeds_from_a_vaulted_provider_with_empty_env(tmp_path: Path) -> None:
    service, _store, _vault, settings = _registry(tmp_path)
    chunks = sse_chunks({"choices": [{"delta": {"content": "hello"}}]}, FINISH_STOP)
    with OpenAIChatStub(StubResponse(chunks=chunks)) as stub:
        _add_provider(service, "acme", base_url=stub.base_url)
        _add_model(
            service,
            "acme",
            "gpt-4o",
            context_window=1_000_000,
            max_output_tokens=131_072,
            reasoning=(
                ("off", "\u5173\u95ed\u601d\u8003"),
                ("low", "low"),
                ("medium", "medium"),
                ("high", "high"),
            ),
        )
        settings.write(
            Settings(default_provider="acme", default_model="gpt-4o", default_reasoning="medium")
        )

        workspace = tmp_path / "worktree"
        workspace.mkdir()
        spec = run_spec.RunSpec(
            run_id="run_" + "a" * 20,
            thread_id="bot_" + "b" * 24,
            bot_id="bot_" + "b" * 24,
            workspace=str(workspace),
            prompt="say hello",
            stored_provider=None,
            stored_model=None,
            permission="L1",
            approval_mode="auto",
        )
        # `ProviderConfig.from_env({})`: no key in the environment at all. The vault is the source.
        outcome = NativeSession(spec, config=ProviderConfig.from_env({}), resolver=service).prompt()

        assert outcome.stop_reason == END_TURN, outcome
        assert len(stub.requests) == 1
        captured = stub.requests[0]
        assert captured.path == "/v1/chat/completions"
        assert captured.headers["Authorization"] == f"Bearer {API_KEY}"
        body = captured.json_body()
        assert body["model"] == "gpt-4o"
        assert body["reasoning_effort"] == "medium"


def test_no_selected_level_sends_no_reasoning_parameter(tmp_path: Path) -> None:
    service, _store, _vault, settings = _registry(tmp_path)
    chunks = sse_chunks({"choices": [{"delta": {"content": "hello"}}]}, FINISH_STOP)
    with OpenAIChatStub(StubResponse(chunks=chunks)) as stub:
        _add_provider(service, "acme", base_url=stub.base_url)
        _add_model(service, "acme", "gpt-4o", reasoning=(("low", "low"),))
        settings.write(Settings(default_provider="acme", default_model="gpt-4o"))

        workspace = tmp_path / "worktree"
        workspace.mkdir()
        spec = run_spec.RunSpec(
            run_id="run_" + "a" * 20,
            thread_id="bot_" + "b" * 24,
            bot_id="bot_" + "b" * 24,
            workspace=str(workspace),
            prompt="say hello",
            stored_provider=None,
            stored_model=None,
            permission="L1",
            approval_mode="auto",
        )
        NativeSession(spec, config=ProviderConfig.from_env({}), resolver=service).prompt()
        body = stub.requests[0].json_body()
        assert "reasoning_effort" not in body
