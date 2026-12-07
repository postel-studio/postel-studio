"""D08 · the provider registry: persistence + vault + settings + probe + run-time resolution.

Why this module is not in `api/` or `runner.py`
-----------------------------------------------
Three callers need the *same* answer and none of them owns the other two:

* the eight `provider.*` frames (crud, key state, probe),
* the two run paths (`api/runs.py` for chat, `NativeSession` for Bot tasks) — both must resolve
  "which endpoint, which key, which model, which reasoning level" identically,
* `doctor` / `agent.list` — the kernel-level "is anything usable" answer, which must distinguish
  "nothing configured" from "configured but the key cannot be read".

Putting it in `runner.py` would make the composition root own CRUD; putting it in `api/` would make
the resolver unimportable from `runner` without a cycle. This module is L2 (service): it imports the
store (`storage.db`), the vault (`security.vault`), the pure vocabulary (`domain.providers`) and the
env-backed :class:`~postel_studio.runner.ProviderConfig`, and it is wired by `api/app.py`.

The one thing it never does is **read the key into anything but a request**: no log line, no
payload, no exception message and no `repr` contains it. `provider.list` reports three derived
states (`ok` / `missing` / `unreadable`) and nothing else.
"""

from __future__ import annotations

import json
import logging
import time
import urllib.error
import urllib.parse
import urllib.request
from typing import Final, Protocol

from postel_studio.domain import providers as vocab
from postel_studio.domain.protocol import Settings
from postel_studio.runner import API_KEY_FALLBACKS, ENV_KEY_NAMES, ProviderConfig
from postel_studio.security.vault import Vault, VaultError
from postel_studio.storage.db import Provider, ProviderModel, ProviderStore

logger = logging.getLogger(__name__)

#: The vault ref state vocabulary `provider.list` reports (D3/D6).
KEY_OK: Final = "ok"
KEY_MISSING: Final = "missing"
KEY_UNREADABLE: Final = "unreadable"

#: Probe budget and response cap. A `/models` listing is bounded on purpose: an endpoint that
#: streams megabytes is not a model list, and the frame must fit the 1 MiB envelope anyway.
PROBE_TIMEOUT_SECONDS: Final = 10.0
PROBE_MAX_BYTES: Final = 2 * 1024 * 1024

#: The `acp-legacy` history value is **not** a hint (D04a D4): a historical Bot means "the
#: configured provider", not "a provider called acp-legacy".
PROVIDER_ACP_LEGACY: Final = "acp-legacy"

#: What one probe returns: `[{modelId, displayName, ownedBy}]` (already normalised, no raw body).
type ProbeResult = list[dict[str, object]]


class Probe(Protocol):
    """The injected HTTP seam (tests pass a stub; production uses :func:`probe_models`)."""

    def __call__(self, base_url: str, api_key: str) -> ProbeResult: ...


def environment_host(base_url: str) -> str:
    """The **host only** of an env-supplied base URL, or `""` (U24 §2 D4).

    `POSTEL_BASE_URL` is user data and a proxy URL can carry `user:password@` (C05): the same rule
    every other URL egress follows applies here — drop the userinfo, the path and the query and
    keep `host[:port]`. A value the parser cannot read becomes `""` rather than the raw string: the
    model pane may say less, never leak more.
    """
    raw = base_url.strip()
    if not raw:
        return ""
    parsed = urllib.parse.urlsplit(raw if "//" in raw else f"//{raw}")
    try:
        host = parsed.hostname or ""
        port = parsed.port
    except ValueError:  # a malformed port is `ValueError` on `.port`
        return ""
    if not host:
        return ""
    return f"{host}:{port}" if port else host


def environment_payload(config: ProviderConfig) -> dict[str, object]:
    """`provider.list.environment` — the env level of D08 D5, read-only and key-free.

    `configured` is the very predicate a run uses (:attr:`ProviderConfig.available`), so the pane
    cannot call the environment usable when the run would refuse it. The key appears only as a
    boolean plus the **name** of the variable that supplied it; `names` lets the page print the full
    resolution order without a second copy in JS (U24 §2 D4, D5 #2).
    """
    return {
        "configured": config.available,
        "provider": config.provider,
        "model": config.model,
        "host": environment_host(config.base_url),
        "keyPresent": bool(config.api_key),
        "keySource": config.key_source,
        "names": list(ENV_KEY_NAMES),
        "fallbacks": list(API_KEY_FALLBACKS),
    }


class ProviderService:
    """CRUD + key state + probe + resolution over a store, a vault and the settings file."""

    def __init__(
        self,
        store: ProviderStore,
        vault: Vault,
        settings: object,
        *,
        env: ProviderConfig | None = None,
        prober: Probe | None = None,
    ) -> None:
        self._store = store
        self._vault = vault
        self._settings = settings
        self._env = env if env is not None else ProviderConfig.from_env()
        self._prober = prober or probe_models

    # -- read frames ---------------------------------------------------------------------------
    def list_providers(self) -> dict[str, object]:
        """`provider.list`: every row (with its models), the protocols, and the env level.

        U24 §2 D4: `environment` is a **projection** of the same :class:`ProviderConfig` the run
        paths resolve against — never a row, never a write. The pane needs it to stop answering
        「还没有模型提供商」 while a run is happily using `POSTEL_API_KEY`.
        """
        settings = self._read_settings()
        models: dict[str, list[ProviderModel]] = {}
        for model in self._store.list_models():
            models.setdefault(model.provider_id, []).append(model)
        return {
            "providers": [
                self._provider_payload(row, settings, models.get(row.provider_id, []))
                for row in self._store.list_providers()
            ],
            "protocols": sorted(vocab.PROVIDER_PROTOCOLS),
            "environment": environment_payload(self._env),
        }

    # -- provider writes -----------------------------------------------------------------------
    def create(self, params: dict[str, object]) -> dict[str, object]:
        provider_id = vocab.validate_provider_id(params.get("providerId"))
        if self._store.get_provider(provider_id) is not None:
            raise vocab.ProviderValidationError(
                "ALREADY_EXISTS", "这个 providerId 已经存在，换一个再试"
            )
        display_name = vocab.validate_display_name(params.get("displayName"))
        protocol = vocab.validate_protocol(params.get("protocol"))
        base_url = vocab.validate_base_url(params.get("baseUrl"))
        api_key = _require_api_key(params.get("apiKey"))
        now = time.time()
        row = Provider(
            provider_id=provider_id,
            display_name=display_name,
            protocol=protocol,
            base_url=base_url,
            api_key_ref=vocab.vault_ref(provider_id),
            created_at=now,
            updated_at=now,
        )
        self._store.insert_provider(row)
        try:
            self._vault.put(row.api_key_ref, api_key)
        except (VaultError, OSError, ValueError):
            # Nothing half-created: a row without its key would be a permanent "missing" state the
            # user did not ask for. The message never contains the value.
            self._store.delete_provider(provider_id)
            raise vocab.ProviderValidationError(
                "INTERNAL", "写入本地 vault 失败，提供商没有创建"
            ) from None
        return self._provider_payload(row, self._read_settings(), [])

    def update(self, params: dict[str, object]) -> dict[str, object]:
        provider_id = vocab.validate_provider_id(params.get("providerId"))
        row = self._store.get_provider(provider_id)
        if row is None:
            raise vocab.invalid("找不到这个模型提供商")
        clear_key = params.get("clearApiKey")
        if clear_key is not None and not isinstance(clear_key, bool):
            raise vocab.invalid("clearApiKey 必须是布尔值")
        new_key = params.get("apiKey")
        if clear_key is True and new_key not in (None, ""):
            raise vocab.invalid("clearApiKey 与 apiKey 不能同时给")
        display_name = (
            vocab.validate_display_name(params["displayName"])
            if "displayName" in params
            else row.display_name
        )
        protocol = (
            vocab.validate_protocol(params["protocol"]) if "protocol" in params else row.protocol
        )
        base_url = (
            vocab.validate_base_url(params["baseUrl"]) if "baseUrl" in params else row.base_url
        )
        # The vault write goes first: if it fails, the row still describes the old, working pair.
        if clear_key is True:
            self._delete_vault_entry(row.api_key_ref)
        elif new_key not in (None, ""):
            self._put_vault_entry(row.api_key_ref, _require_api_key(new_key))
        updated = Provider(
            provider_id=row.provider_id,
            display_name=display_name,
            protocol=protocol,
            base_url=base_url,
            api_key_ref=row.api_key_ref,
            created_at=row.created_at,
            updated_at=time.time(),
        )
        self._store.update_provider(updated)
        models = self._store.list_models(provider_id)
        return self._provider_payload(updated, self._read_settings(), models)

    def delete(self, params: dict[str, object]) -> dict[str, object]:
        provider_id = vocab.validate_provider_id(params.get("providerId"))
        row = self._store.get_provider(provider_id)
        if row is None:
            raise vocab.invalid("找不到这个模型提供商")
        models_removed = len(self._store.list_models(provider_id))
        vault_cleared = self._delete_vault_entry(row.api_key_ref)
        removed = self._store.delete_provider(provider_id)  # models go with it (FK cascade)
        default_cleared = self._clear_default_if_pointing_at(provider_id)
        return {
            "removed": removed,
            "providerId": provider_id,
            "modelsRemoved": models_removed,
            "vaultCleared": vault_cleared,
            "defaultCleared": default_cleared,
        }

    # -- model writes --------------------------------------------------------------------------
    def model_create(self, params: dict[str, object]) -> dict[str, object]:
        provider_id = vocab.validate_provider_id(params.get("providerId"))
        if self._store.get_provider(provider_id) is None:
            raise vocab.invalid("找不到这个模型提供商")
        model_id = _require_model_id(params.get("modelId"))
        if self._store.get_model(provider_id, model_id) is not None:
            raise vocab.ProviderValidationError(
                "ALREADY_EXISTS", "这个提供商下已经有同名的模型，换一个再试"
            )
        row = ProviderModel(
            provider_id=provider_id,
            model_id=model_id,
            display_name=_optional_text(params.get("displayName"), "displayName"),
            context_window=vocab.normalize_context_window(params.get("contextWindow")),
            max_output_tokens=vocab.normalize_max_output_tokens(params.get("maxOutputTokens")),
            input_types=(
                vocab.normalize_input_types(params["inputTypes"])
                if "inputTypes" in params
                else (vocab.REQUIRED_INPUT_TYPE,)
            ),
            reasoning=(
                vocab.normalize_reasoning(params["reasoning"]) if "reasoning" in params else None
            ),
            created_at=time.time(),
        )
        self._store.insert_model(row)
        return self._model_payload(row)

    def model_update(self, params: dict[str, object]) -> dict[str, object]:
        provider_id = vocab.validate_provider_id(params.get("providerId"))
        model_id = _require_model_id(params.get("modelId"))
        current = self._store.get_model(provider_id, model_id)
        if current is None:
            raise vocab.invalid("找不到这个模型")
        updated = ProviderModel(
            provider_id=current.provider_id,
            model_id=current.model_id,
            display_name=(
                _optional_text(params["displayName"], "displayName")
                if "displayName" in params
                else current.display_name
            ),
            context_window=(
                vocab.normalize_context_window(params["contextWindow"])
                if "contextWindow" in params
                else current.context_window
            ),
            max_output_tokens=(
                vocab.normalize_max_output_tokens(params["maxOutputTokens"])
                if "maxOutputTokens" in params
                else current.max_output_tokens
            ),
            input_types=(
                vocab.normalize_input_types(params["inputTypes"])
                if "inputTypes" in params
                else current.input_types
            ),
            reasoning=(
                vocab.normalize_reasoning(params["reasoning"])
                if "reasoning" in params
                else current.reasoning
            ),
            created_at=current.created_at,
        )
        self._store.update_model(updated)
        return self._model_payload(updated)

    def model_delete(self, params: dict[str, object]) -> dict[str, object]:
        provider_id = vocab.validate_provider_id(params.get("providerId"))
        model_id = _require_model_id(params.get("modelId"))
        if self._store.get_model(provider_id, model_id) is None:
            raise vocab.invalid("找不到这个模型")
        removed = self._store.delete_model(provider_id, model_id)
        return {"removed": removed, "providerId": provider_id, "modelId": model_id}

    # -- probe ---------------------------------------------------------------------------------
    def probe(self, params: dict[str, object]) -> dict[str, object]:
        """`provider.models.probe` — a real `GET {baseUrl}/models`, D8.

        `{providerId}` uses the stored base URL and the vaulted key; `{baseUrl, apiKey}` probes the
        dialog's unsaved fields; both may be combined (the fields override the saved values).
        An empty model list is a **success** (the endpoint answered); every failure is an error.
        """
        raw_provider = params.get("providerId")
        raw_base_url = params.get("baseUrl")
        raw_key = params.get("apiKey")
        if raw_provider is not None:
            provider_id = vocab.validate_provider_id(raw_provider)
            row = self._store.get_provider(provider_id)
            if row is None:
                raise vocab.invalid("找不到这个模型提供商")
            if row.protocol not in vocab.PROVIDER_PROTOCOLS:
                raise vocab.unsupported(f"协议 {row.protocol!r} 不支持探测模型列表")
            base_url = (
                vocab.validate_base_url(raw_base_url)
                if raw_base_url not in (None, "")
                else row.base_url
            )
            if raw_key in (None, ""):
                state, key, _detail = self._key_for(row)
                if state != KEY_OK or key is None:
                    raise vocab.ProviderUnavailableError(
                        vocab.PROVIDER_AUTH,
                        f"无法读取 {provider_id} 的密钥（{state}），重新填一次再探测",
                    )
            else:
                key = _require_api_key(raw_key)
        else:
            if not raw_base_url or not raw_key:
                raise vocab.invalid("探测需要 providerId，或同时给 baseUrl 与 apiKey")
            base_url = vocab.validate_base_url(raw_base_url)
            key = _require_api_key(raw_key)
        models = self._prober(base_url, key)
        return {"models": models, "count": len(models), "baseUrl": base_url}

    # -- run-time resolution (D5) --------------------------------------------------------------
    def resolve(self, provider_hint: object, model_hint: object) -> vocab.ResolvedProvider:
        """Resolve one run's endpoint: Bot columns → settings default → environment.

        A hint that cannot be resolved **falls through** to the next level (a Bot pinned to a
        deleted provider uses the default, then env). If nothing resolves, the error names the
        states it saw — never a secret, never just "failed".
        """
        settings = self._read_settings()
        candidates: list[tuple[str, str, str | None]] = []
        if (
            isinstance(provider_hint, str)
            and provider_hint.strip()
            and provider_hint.strip() != PROVIDER_ACP_LEGACY
        ):
            candidates.append(
                (
                    "bot",
                    provider_hint.strip(),
                    model_hint if isinstance(model_hint, str) and model_hint.strip() else None,
                )
            )
        if settings.default_provider:
            candidates.append(("default", settings.default_provider, settings.default_model))
        candidates.append(("environment", self._env.provider, self._env.model or None))

        notes: list[str] = []
        auth_problem = False
        seen: set[str] = set()
        for source, hint, model in candidates:
            if hint in seen:
                continue
            seen.add(hint)
            row = self._store.get_provider(hint)
            if row is not None:
                state, key, _detail = self._key_for(row)
                if state != KEY_OK or key is None:
                    notes.append(f"{hint}: 密钥 {state}")
                    auth_problem = auth_problem or state == KEY_UNREADABLE
                    continue
                if not model:
                    notes.append(f"{hint}: 没有选择模型")
                    continue
                reasoning = self._reasoning_for(row.provider_id, model, settings)
                return vocab.ResolvedProvider(
                    provider=hint,
                    protocol=row.protocol,
                    base_url=row.base_url,
                    model=model,
                    api_key=key,
                    reasoning_effort=reasoning,
                    source=source,
                )
            if hint in vocab.PROVIDER_PROTOCOLS:
                if not self._env.api_key:
                    notes.append(f"{hint}: 环境里没有凭据")
                    continue
                resolved_model = model or self._env.model or None
                if not resolved_model:
                    notes.append(f"{hint}: 没有选择模型")
                    continue
                return vocab.ResolvedProvider(
                    provider=hint,
                    protocol=hint,
                    base_url=self._env.base_url,
                    model=resolved_model,
                    api_key=self._env.api_key,
                    reasoning_effort=None,
                    source=source,
                )
            notes.append(f"{hint}: 没有登记这个提供商")
        code = vocab.PROVIDER_AUTH if auth_problem else vocab.ADAPTER_UNAVAILABLE
        if not self._store.list_providers() and not self._env.api_key:
            # D6: the "nothing configured" state must not read like "something is broken".
            detail = "没有登记任何模型提供商，环境变量里也没有凭据"
        else:
            detail = "；".join(notes[:3]) or "没有可用的模型提供方"
        raise vocab.ProviderUnavailableError(code, f"没有可用的模型提供方（{detail}）")

    def availability(self) -> vocab.ProviderAvailability:
        """Kernel-level "is a run possible" answer for `doctor` / `agent.list` (D6)."""
        settings = self._read_settings()
        rows = self._store.list_providers()
        states = [(row, *self._key_for(row)) for row in rows]
        preferred = settings.default_provider
        ordered = sorted(states, key=lambda item: 0 if item[0].provider_id == preferred else 1)
        for row, state, _key, _detail in ordered:
            if state == KEY_OK:
                model = settings.default_model if row.provider_id == preferred else None
                return vocab.ProviderAvailability(
                    configured=True,
                    state="provider",
                    provider=row.provider_id,
                    model=model,
                    detail="",
                )
        if self._env.available:
            detail = ""
            if rows:
                detail = f"已登记的 {len(rows)} 个提供商没有可用密钥，正在使用环境变量"
            return vocab.ProviderAvailability(
                configured=True,
                state="environment",
                provider=self._env.provider,
                model=self._env.model,
                detail=detail,
            )
        if rows:
            unreadable = sum(1 for _row, state, _key, _d in states if state == KEY_UNREADABLE)
            missing = sum(1 for _row, state, _key, _d in states if state == KEY_MISSING)
            state_name = "unreadable" if unreadable else KEY_MISSING
            return vocab.ProviderAvailability(
                configured=False,
                state=state_name,
                detail=(
                    f"{len(rows)} 个模型提供商已登记，但没有可用的密钥"
                    f"（missing={missing}, unreadable={unreadable}）"
                ),
            )
        return vocab.ProviderAvailability(
            configured=False,
            state="empty",
            detail="没有登记任何模型提供商，环境变量也没有凭据",
        )

    # -- internals -----------------------------------------------------------------------------
    def _read_settings(self) -> Settings:
        read = getattr(self._settings, "read", None)
        value = read() if callable(read) else None
        return value if isinstance(value, Settings) else Settings()

    def _write_settings(self, settings: Settings) -> None:
        write = getattr(self._settings, "write", None)
        if callable(write):
            write(settings)

    def _key_for(self, row: Provider) -> tuple[str, str | None, str | None]:
        """`(state, value, detail)` — the **only** place a stored key is read. Never logged."""
        try:
            value = self._vault.get(row.api_key_ref)
        except VaultError as exc:
            return KEY_UNREADABLE, None, exc.__class__.__name__
        if value is None:
            return KEY_MISSING, None, None
        return KEY_OK, value, None

    def _put_vault_entry(self, ref: str, key: str) -> None:
        try:
            self._vault.put(ref, key)
        except (VaultError, OSError, ValueError):
            raise vocab.ProviderValidationError("INTERNAL", "写入本地 vault 失败") from None

    def _delete_vault_entry(self, ref: str) -> bool:
        try:
            return self._vault.delete(ref)
        except (VaultError, OSError) as exc:
            # The vault itself is unreadable: the row deletion still proceeds (the user asked for
            # the provider to go), and the result says the key was not cleared.
            logger.warning("vault entry could not be deleted (%s)", exc.__class__.__name__)
            return False

    def _reasoning_for(self, provider_id: str, model_id: str, settings: Settings) -> str | None:
        model = self._store.get_model(provider_id, model_id)
        if model is None:
            return None
        return vocab.reasoning_value(model.reasoning, settings.default_reasoning)

    def _clear_default_if_pointing_at(self, provider_id: str) -> bool:
        settings = self._read_settings()
        if settings.default_provider != provider_id:
            return False
        self._write_settings(
            Settings(
                default_provider=None,
                default_model=None,
                default_approval_mode=settings.default_approval_mode,
                theme=settings.theme,
                default_reasoning=settings.default_reasoning,
            )
        )
        return True

    def _provider_payload(
        self,
        row: Provider,
        settings: Settings,
        models: list[ProviderModel],
    ) -> dict[str, object]:
        state, _key, detail = self._key_for(row)
        is_default = settings.default_provider == row.provider_id
        return {
            "providerId": row.provider_id,
            "displayName": row.display_name,
            "protocol": row.protocol,
            "baseUrl": row.base_url,
            "configured": state == KEY_OK,
            "keyState": state,
            "keyDetail": detail,
            "isCustom": True,
            "isDefault": is_default,
            "defaultModel": settings.default_model if is_default else None,
            "modelCount": len(models),
            "models": [self._model_payload(model) for model in models],
            "createdAt": row.created_at,
            "updatedAt": row.updated_at,
        }

    @staticmethod
    def _model_payload(model: ProviderModel) -> dict[str, object]:
        return {
            "modelId": model.model_id,
            "displayName": model.display_name,
            "contextWindow": model.context_window,
            "maxOutputTokens": model.max_output_tokens,
            "inputTypes": list(model.input_types),
            "reasoning": (
                None
                if model.reasoning is None
                else [{"level": level, "apiValue": value} for level, value in model.reasoning]
            ),
            "createdAt": model.created_at,
        }


# ---------------------------------------------------------------------------
# Helpers (pure except the probe)
# ---------------------------------------------------------------------------


def _require_api_key(raw: object) -> str:
    if not isinstance(raw, str) or not raw.strip():
        raise vocab.invalid("apiKey 必须是非空字符串（只在创建/更新时提供，永不回显）")
    if len(raw) > 4096:
        raise vocab.invalid("apiKey 过长")
    return raw.strip()


def _require_model_id(raw: object) -> str:
    if not isinstance(raw, str) or not raw.strip():
        raise vocab.invalid("modelId 必须是非空字符串")
    model_id = raw.strip()
    if len(model_id) > 200:
        raise vocab.invalid("modelId 不能超过 200 个字符")
    return model_id


def _optional_text(raw: object, field: str) -> str | None:
    if raw is None:
        return None
    if not isinstance(raw, str):
        raise vocab.invalid(f"{field} 必须是字符串或 null")
    text = raw.strip()
    if len(text) > 200:
        raise vocab.invalid(f"{field} 不能超过 200 个字符")
    return text or None


def probe_models(base_url: str, api_key: str) -> ProbeResult:
    """`GET {base_url}/models` with the key in the Authorization header (D8).

    Normalised failure: `ProviderUnavailableError` with a registered code and a message that
    carries the status/reason but never the key or the response body. `urllib` is the standard
    library — no new dependency (the repo's rule since S3).
    """
    url = base_url.rstrip("/") + "/models"
    request = urllib.request.Request(
        url,
        headers={"Authorization": f"Bearer {api_key}", "Accept": "application/json"},
        method="GET",
    )
    try:
        with urllib.request.urlopen(request, timeout=PROBE_TIMEOUT_SECONDS) as response:
            raw = response.read(PROBE_MAX_BYTES + 1)
    except urllib.error.HTTPError as exc:
        if exc.code in (401, 403):
            raise vocab.ProviderUnavailableError(
                vocab.PROVIDER_AUTH, f"GET /models 被拒绝：HTTP {exc.code}（检查 API 密钥）"
            ) from None
        raise vocab.ProviderUnavailableError(
            vocab.ADAPTER_UNAVAILABLE, f"GET /models 失败：HTTP {exc.code}"
        ) from None
    except TimeoutError:
        raise vocab.ProviderUnavailableError(
            vocab.ADAPTER_TIMEOUT, f"GET /models 超时（{PROBE_TIMEOUT_SECONDS:.0f}s）"
        ) from None
    except urllib.error.URLError as exc:
        reason = exc.reason
        if isinstance(reason, TimeoutError):
            raise vocab.ProviderUnavailableError(
                vocab.ADAPTER_TIMEOUT, f"GET /models 超时（{PROBE_TIMEOUT_SECONDS:.0f}s）"
            ) from None
        detail = str(reason)[:200] if reason is not None else exc.__class__.__name__
        raise vocab.ProviderUnavailableError(
            vocab.ADAPTER_UNAVAILABLE, f"GET /models 连不上：{detail}"
        ) from None
    except OSError as exc:
        raise vocab.ProviderUnavailableError(
            vocab.ADAPTER_UNAVAILABLE, f"GET /models 失败：{exc.__class__.__name__}"
        ) from None
    if len(raw) > PROBE_MAX_BYTES:
        raise vocab.ProviderUnavailableError(
            vocab.ADAPTER_UNAVAILABLE, "GET /models 的响应超过 2 MiB，拒绝解析"
        )
    try:
        parsed = json.loads(raw.decode("utf-8"))
    except (UnicodeDecodeError, json.JSONDecodeError):
        raise vocab.ProviderUnavailableError(
            vocab.ADAPTER_UNAVAILABLE, "GET /models 返回的不是 JSON"
        ) from None
    return _normalise_models(parsed)


def _normalise_models(parsed: object) -> ProbeResult:
    """OpenAI-compatible `{"data": [...]}` (and `{"models": [...]}`) → the frame's model rows."""
    if not isinstance(parsed, dict):
        raise vocab.ProviderUnavailableError(
            vocab.ADAPTER_UNAVAILABLE, "GET /models 返回的不是对象"
        )
    entries = parsed.get("data")
    if entries is None:
        entries = parsed.get("models")
    if not isinstance(entries, list):
        raise vocab.ProviderUnavailableError(
            vocab.ADAPTER_UNAVAILABLE, "GET /models 的返回里没有 data 数组"
        )
    rows: ProbeResult = []
    for entry in entries[:1000]:
        model_id: str | None
        if isinstance(entry, str):
            model_id, owned_by = entry, None
        elif isinstance(entry, dict):
            raw_id = entry.get("id", entry.get("name"))
            model_id = raw_id if isinstance(raw_id, str) else None
            raw_owner = entry.get("owned_by")
            owned_by = raw_owner if isinstance(raw_owner, str) else None
        else:
            continue
        if not model_id:
            continue
        rows.append({"modelId": model_id, "displayName": None, "ownedBy": owned_by})
    if entries and not rows:
        # The endpoint answered a list-shaped body we cannot read: that is a malformed response,
        # not "zero models". Claiming success with [] would be the exact lie D8 forbids.
        raise vocab.ProviderUnavailableError(
            vocab.ADAPTER_UNAVAILABLE, "GET /models 的 data 里没有可识别的模型"
        )
    return rows


__all__ = [
    "KEY_MISSING",
    "KEY_OK",
    "KEY_UNREADABLE",
    "PROBE_MAX_BYTES",
    "PROBE_TIMEOUT_SECONDS",
    "ProviderService",
    "probe_models",
]
