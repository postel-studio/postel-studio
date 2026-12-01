"""D08 · provider/model RPC, vault-held keys and the honest model probe (issue #124).

Real SQLite files, a real `Vault` (file-backed master key, no OS keyring in CI) and a real local
HTTP server for `provider.models.probe`. Nothing is mocked; the only scripted thing is the
provider's response, which is exactly the boundary D08 must map.

Covers `docs/design/issues/D08-provider-models.md` §6: CRUD, the three key states, the delete
cleanup, the probe's success/failure split, the never-echoed scan and `doctor`'s three messages.
"""

from __future__ import annotations

import json
import logging
import sqlite3
import threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

import pytest

from postel_studio.api import errors
from postel_studio.api.provider_rpc import ProviderRpc
from postel_studio.diagnostics import OK, WARN, check_agent
from postel_studio.domain import providers as vocab
from postel_studio.domain.protocol import Settings
from postel_studio.provider_service import KEY_MISSING, KEY_OK, KEY_UNREADABLE, ProviderService
from postel_studio.runner import ProviderConfig
from postel_studio.security.vault import Vault
from postel_studio.storage.db import ProviderStore
from postel_studio.storage.paths import VAULT_DIR
from postel_studio.web.assets import render_index

API_KEY = "sk-d08-top-secret-value-0123456789"
BASE_URL = "https://gateway.example/v1"


class _SettingsFile:
    """The same tiny JSON-file contract `api.protocol_store.SettingsStore` implements."""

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


class _ProbeStub:
    """A real HTTP server for `GET /models`; records the request and answers one scripted body."""

    def __init__(self, *, status: int = 200, body: bytes | None = None) -> None:
        self.status = status
        self.body = body if body is not None else json.dumps({"data": []}).encode()
        self.requests: list[tuple[str, dict[str, str]]] = []
        stub = self

        class Handler(BaseHTTPRequestHandler):
            def do_GET(self) -> None:
                stub.requests.append((self.path, dict(self.headers)))
                self.send_response(stub.status)
                self.send_header("Content-Type", "application/json")
                self.send_header("Content-Length", str(len(stub.body)))
                self.end_headers()
                self.wfile.write(stub.body)

            def log_message(self, *args: object) -> None:
                return

        self._server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
        self._thread = threading.Thread(target=self._server.serve_forever, daemon=True)

    @property
    def base_url(self) -> str:
        return f"http://127.0.0.1:{self._server.server_address[1]}/v1"

    def __enter__(self) -> _ProbeStub:
        self._thread.start()
        return self

    def __exit__(self, *exc_info: object) -> None:
        self._server.shutdown()
        self._server.server_close()
        self._thread.join(timeout=5.0)


@pytest.fixture
def world(tmp_path: Path, monkeypatch: pytest.MonkeyPatch):
    """A real state root: state.db (v11), vault, settings file and the service over them."""
    monkeypatch.setenv("POSTEL_HOME", str(tmp_path))
    for name in ("POSTEL_API_KEY", "DEEPSEEK_API_KEY", "OPENAI_API_KEY"):
        monkeypatch.delenv(name, raising=False)
    monkeypatch.setenv("POSTEL_VAULT_KEYRING", "0")
    store = ProviderStore()
    # No explicit `machine_id`: `doctor` constructs its own vault from the same directory, so the
    # fixture must derive the master key the same way production does.
    vault = Vault(tmp_path / VAULT_DIR, keyring_enabled=False)
    settings = _SettingsFile(tmp_path / "settings.json")
    service = ProviderService(
        store,
        vault,
        settings,
        env=ProviderConfig(
            provider="openai_chat", model="env-model", base_url="http://127.0.0.1:9/v1", api_key=""
        ),
    )
    rpc = ProviderRpc(service)
    try:
        yield service, rpc, store, vault, settings, tmp_path
    finally:
        store.close()


def _create(rpc: ProviderRpc, **overrides: object) -> dict[str, object]:
    params: dict[str, object] = {
        "providerId": "acme",
        "displayName": "Acme Gateway",
        "protocol": "openai_chat",
        "baseUrl": BASE_URL,
        "apiKey": API_KEY,
    }
    params.update(overrides)
    return rpc.create(params)


def _add_model(rpc: ProviderRpc, **overrides: object) -> dict[str, object]:
    params: dict[str, object] = {
        "providerId": "acme",
        "modelId": "gpt-4o",
        "displayName": "GPT-4o",
        "contextWindow": 1_000_000,
        "maxOutputTokens": 131_072,
        "inputTypes": ["text", "image"],
        "reasoning": [
            {"level": "off", "apiValue": "关闭思考"},
            {"level": "low", "apiValue": "low"},
            {"level": "medium", "apiValue": "medium"},
            {"level": "high", "apiValue": "high"},
        ],
    }
    params.update(overrides)
    return rpc.model_create(params)


def _state_bytes(root: Path) -> bytes:
    """`state.db` plus its WAL: an uncheckpointed page is still part of the database on disk."""
    data = (root / "state.db").read_bytes()
    wal = root / "state.db-wal"
    if wal.exists():
        data += wal.read_bytes()
    return data


# ---------------------------------------------------------------------------
# CRUD + the three key states
# ---------------------------------------------------------------------------


def test_create_provider_stores_the_key_only_in_the_vault(world) -> None:
    _service, rpc, _store, vault, _settings, tmp_path = world
    payload = _create(rpc)

    assert payload["providerId"] == "acme"
    assert payload["configured"] is True
    assert payload["keyState"] == KEY_OK
    assert payload["isCustom"] is True
    assert payload["modelCount"] == 0
    assert payload["models"] == []
    assert vault.get(vocab.vault_ref("acme")) == API_KEY
    # The row has the reference, never the secret.
    database = _state_bytes(tmp_path)
    assert API_KEY.encode() not in database
    assert vocab.vault_ref("acme").encode() in database


def test_provider_list_reports_models_capabilities_and_protocols(world) -> None:
    _service, rpc, _store, _vault, _settings, _tmp = world
    _create(rpc)
    _add_model(rpc)
    result = rpc.list({})
    assert result["protocols"] == ["openai_chat"]
    provider = result["providers"][0]
    assert provider["modelCount"] == 1
    model = provider["models"][0]
    assert model["contextWindow"] == 1_000_000
    assert model["maxOutputTokens"] == 131_072
    assert model["inputTypes"] == ["text", "image"]
    assert model["reasoning"][0] == {"level": "off", "apiValue": "关闭思考"}


def test_provider_list_distinguishes_missing_from_unreadable_keys(world) -> None:
    _service, rpc, _store, vault, _settings, tmp_path = world
    _create(rpc)
    reference = vocab.vault_ref("acme")

    # `missing`: the row exists, the vault entry does not.
    assert vault.delete(reference) is True
    missing = rpc.list({})["providers"][0]
    assert missing["configured"] is False
    assert missing["keyState"] == KEY_MISSING
    assert missing["keyDetail"] is None

    # `unreadable`: the entry exists but the envelope cannot be read (wrong key/corrupt).
    (tmp_path / VAULT_DIR / "vault.json").write_text("{not json", encoding="utf-8")
    unreadable = rpc.list({})["providers"][0]
    assert unreadable["configured"] is False
    assert unreadable["keyState"] == KEY_UNREADABLE
    assert unreadable["keyDetail"] == "VaultError"


def test_update_keeps_the_key_when_omitted_and_clears_it_on_request(world) -> None:
    _service, rpc, _store, vault, _settings, _tmp = world
    _create(rpc)
    reference = vocab.vault_ref("acme")

    renamed = rpc.update({"providerId": "acme", "displayName": "Renamed"})
    assert renamed["displayName"] == "Renamed"
    assert renamed["configured"] is True
    assert vault.get(reference) == API_KEY

    rotated = rpc.update({"providerId": "acme", "apiKey": "sk-rotated-999"})
    assert rotated["configured"] is True
    assert vault.get(reference) == "sk-rotated-999"

    cleared = rpc.update({"providerId": "acme", "clearApiKey": True})
    assert cleared["configured"] is False
    assert cleared["keyState"] == KEY_MISSING


def test_create_refuses_duplicates_unsupported_protocols_and_bad_urls(world) -> None:
    _service, rpc, *_ = world
    _create(rpc)
    from postel_studio.api.frames import FrameError

    with pytest.raises(FrameError) as duplicate:
        _create(rpc)
    assert duplicate.value.code == "ALREADY_EXISTS"
    with pytest.raises(FrameError) as unsupported:
        _create(rpc, providerId="other", protocol="anthropic_messages")
    assert unsupported.value.code == "NOT_SUPPORTED"
    with pytest.raises(FrameError) as userinfo:
        _create(rpc, providerId="other", baseUrl="https://user:pass@gateway.example/v1")
    assert userinfo.value.code == "INVALID_PARAMS"
    with pytest.raises(FrameError) as no_key:
        _create(rpc, providerId="other", apiKey="")
    assert no_key.value.code == "INVALID_PARAMS"


def test_model_update_delete_and_validation(world) -> None:
    _service, rpc, *_ = world
    _create(rpc)
    _add_model(rpc)
    from postel_studio.api.frames import FrameError

    updated = rpc.model_update(
        {"providerId": "acme", "modelId": "gpt-4o", "reasoning": None, "maxOutputTokens": 4096}
    )
    assert updated["reasoning"] is None
    assert updated["maxOutputTokens"] == 4096
    assert updated["contextWindow"] == 1_000_000

    with pytest.raises(FrameError) as duplicate:
        _add_model(rpc)
    assert duplicate.value.code == "ALREADY_EXISTS"
    with pytest.raises(FrameError) as bad_numbers:
        _add_model(rpc, modelId="m2", contextWindow=-1)
    assert bad_numbers.value.code == "INVALID_PARAMS"
    with pytest.raises(FrameError) as bad_inputs:
        _add_model(rpc, modelId="m2", inputTypes=["audio"])
    assert bad_inputs.value.code == "INVALID_PARAMS"
    with pytest.raises(FrameError) as bad_levels:
        _add_model(
            rpc,
            modelId="m2",
            reasoning=[{"level": "low", "apiValue": "a"}, {"level": "low", "apiValue": "b"}],
        )
    assert bad_levels.value.code == "INVALID_PARAMS"

    assert rpc.model_delete({"providerId": "acme", "modelId": "gpt-4o"})["removed"] is True
    assert rpc.list({})["providers"][0]["modelCount"] == 0


def test_deleting_the_default_provider_clears_settings_and_the_vault(world) -> None:
    _service, rpc, store, vault, settings, _tmp = world
    _create(rpc)
    _add_model(rpc)
    settings.write(Settings(default_provider="acme", default_model="gpt-4o"))
    reference = vocab.vault_ref("acme")
    assert vault.get(reference) == API_KEY

    result = rpc.delete({"providerId": "acme"})

    assert result == {
        "removed": True,
        "providerId": "acme",
        "modelsRemoved": 1,
        "vaultCleared": True,
        "defaultCleared": True,
    }
    assert store.get_provider("acme") is None
    assert store.list_models("acme") == []
    assert vault.get(reference) is None
    assert settings.read().default_provider is None
    assert settings.read().default_model is None
    assert rpc.list({})["providers"] == []


# ---------------------------------------------------------------------------
# Probe: a real request; failure is an error, empty is a success
# ---------------------------------------------------------------------------


def test_probe_really_calls_the_models_endpoint(world) -> None:
    _service, rpc, *_ = world
    body = json.dumps({"data": [{"id": "gpt-4o", "owned_by": "openai"}, {"id": "o3"}]}).encode()
    with _ProbeStub(body=body) as stub:
        _create(rpc, baseUrl=stub.base_url)
        result = rpc.probe({"providerId": "acme"})

    assert result["count"] == 2
    assert result["models"][0] == {"modelId": "gpt-4o", "displayName": None, "ownedBy": "openai"}
    assert result["models"][1]["modelId"] == "o3"
    assert result["baseUrl"] == stub.base_url
    path, headers = stub.requests[0]
    assert path == "/v1/models"
    assert headers["Authorization"] == f"Bearer {API_KEY}"


def test_probe_surfaces_the_real_code_and_reason(world) -> None:
    _service, rpc, *_ = world
    with _ProbeStub(status=401) as stub:
        _create(rpc, baseUrl=stub.base_url)
        from postel_studio.api.frames import FrameError

        with pytest.raises(FrameError) as rejected:
            rpc.probe({"providerId": "acme"})
    assert rejected.value.code == "PROVIDER_AUTH"
    assert "401" in rejected.value.message

    with _ProbeStub(status=500) as stub:
        rpc.update({"providerId": "acme", "baseUrl": stub.base_url})
        with pytest.raises(FrameError) as broken:
            rpc.probe({"providerId": "acme"})
    assert broken.value.code == "ADAPTER_UNAVAILABLE"
    assert "500" in broken.value.message


def test_probe_accepts_an_empty_model_list_as_success(world) -> None:
    _service, rpc, *_ = world
    with _ProbeStub(body=json.dumps({"data": []}).encode()) as stub:
        _create(rpc, baseUrl=stub.base_url)
        result = rpc.probe({"providerId": "acme"})
    assert result == {"models": [], "count": 0, "baseUrl": stub.base_url}


def test_probe_rejects_a_non_json_answer_instead_of_pretending_zero_models(world) -> None:
    _service, rpc, *_ = world
    with _ProbeStub(body=b"<html>not a model list</html>") as stub:
        _create(rpc, baseUrl=stub.base_url)
        from postel_studio.api.frames import FrameError

        with pytest.raises(FrameError) as malformed:
            rpc.probe({"providerId": "acme"})
    assert malformed.value.code == "ADAPTER_UNAVAILABLE"


def test_probe_requires_a_target(world) -> None:
    _service, rpc, *_ = world
    from postel_studio.api.frames import FrameError

    with pytest.raises(FrameError) as missing:
        rpc.probe({})
    assert missing.value.code == "INVALID_PARAMS"


# ---------------------------------------------------------------------------
# The key appears in no frame, database, log or page
# ---------------------------------------------------------------------------


def test_the_key_appears_in_no_frame_database_log_or_page(world, caplog) -> None:
    _service, rpc, _store, _vault, _settings, tmp_path = world
    with caplog.at_level(logging.DEBUG):
        created = _create(rpc)
        _add_model(rpc)
        listed = rpc.list({})
        updated = rpc.update({"providerId": "acme", "apiKey": API_KEY + "-rotated"})
        probe_failure = None
        try:
            rpc.probe({"baseUrl": "http://127.0.0.1:9/v1", "apiKey": API_KEY})
        except Exception as exc:  # the failure frame is part of the scan too
            probe_failure = exc

    frames = json.dumps([created, listed, updated], ensure_ascii=False)
    for payload in (frames, repr(_service)):
        assert API_KEY not in payload
        assert API_KEY + "-rotated" not in payload
    assert API_KEY not in caplog.text
    assert API_KEY not in str(probe_failure or "")
    database = _state_bytes(tmp_path)
    assert API_KEY.encode() not in database
    assert (tmp_path / VAULT_DIR / "vault.json").read_text(encoding="utf-8").find(API_KEY) == -1
    # Every error-code string the page renders is a static sentence (no per-request interpolation).
    messages = "\n".join(errors.ERROR_TEXT.values())
    assert "PROVIDER_AUTH" in errors.ERROR_TEXT
    assert API_KEY not in messages
    # The rendered page itself: the key is not in `INDEX_HTML`, the injected constant table or the
    # per-request ticket/frame. (U11 renders status from `keyState`, never from a value.)
    page = render_index(
        version="0.0.0",
        api_version="1",
        state_root=str(tmp_path),
        handshake_ticket="a" * 64,
        ws_path="/gateway/" + "b" * 8,
        error_text=errors.ERROR_TEXT,
        unknown_code_text=errors.UNKNOWN_CODE_TEXT,
    )
    assert API_KEY not in page
    assert API_KEY + "-rotated" not in page


# ---------------------------------------------------------------------------
# doctor: nothing configured vs configured-but-unreadable
# ---------------------------------------------------------------------------


def test_doctor_reports_nothing_configured_and_unreadable_differently(
    world, monkeypatch: pytest.MonkeyPatch
) -> None:
    _service, rpc, _store, vault, _settings, tmp_path = world

    empty = check_agent()
    assert empty.status == WARN
    assert "未配置模型凭据" in empty.detail

    _create(rpc)
    mona = check_agent()
    assert mona.status == WARN
    assert "还没有选默认模型" in mona.detail

    settings = _SettingsFile(tmp_path / "settings.json")
    settings.write(Settings(default_provider="acme", default_model="gpt-4o"))
    good = check_agent()
    assert good.status == OK
    assert "acme/gpt-4o" in good.detail
    assert API_KEY not in good.detail

    # Configured but unreadable is a different message (and a different action).
    (tmp_path / VAULT_DIR / "vault.json").write_text("{not json", encoding="utf-8")
    unreadable = check_agent()
    assert unreadable.status == WARN
    assert "读不出来" in unreadable.detail
    assert "unreadable" in unreadable.detail
    del vault  # `check_agent` read the file itself; the fixture object is irrelevant here


def test_doctor_stays_environment_only_on_a_pre_v11_database(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A v10 database has no `providers` table; `doctor` must not migrate it to find out."""
    monkeypatch.setenv("POSTEL_HOME", str(tmp_path))
    monkeypatch.delenv("POSTEL_API_KEY", raising=False)
    for name in ("DEEPSEEK_API_KEY", "OPENAI_API_KEY"):
        monkeypatch.delenv(name, raising=False)
    path = tmp_path / "state.db"
    with sqlite3.connect(path) as conn:
        conn.execute("CREATE TABLE repos (repo_id TEXT PRIMARY KEY)")
        conn.execute("PRAGMA user_version = 10")
    before = path.read_bytes()
    check = check_agent()
    assert check.status == WARN
    assert "未配置模型凭据" in check.detail
    assert path.read_bytes() == before
