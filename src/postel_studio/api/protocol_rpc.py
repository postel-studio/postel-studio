"""D04 handler group 1: bots, folders, groups, settings, models and threads.

Same layer and discipline as every other `api/*.py` handler module: `dict in → dict/list out`, no
FastAPI, no gateway/app import (T14), errors are `frames.FrameError` with an **already registered**
07 §1.3 code. The pure validation/caps live in `domain/protocol.py`; this module decides *what to
call* and *what the payload is*.

`BotsService` is the **compatibility hinge** of the slice (spec D3): with `repoId` the shipped M3
`BotService` handles list/create unchanged; without it the v10 global identity is used. That keeps
every S6/S8 test and payload contract intact while giving the chat-first UI the roster it needs.
"""

from __future__ import annotations

import sqlite3
from collections.abc import Callable, Mapping
from typing import Final, Protocol

from postel_studio.api import frames, protocol_events
from postel_studio.api.protocol_errors import guarded
from postel_studio.api.protocol_payload import (
    folder_payload,
    group_payload,
    message_payload,
    thread_payload,
)
from postel_studio.api.protocol_store import (
    GroupRow,
    MessageRow,
    ProtocolStore,
    SettingsStore,
    ThreadRow,
)
from postel_studio.api.roles import require_manager
from postel_studio.domain import protocol
from postel_studio.domain.models import BOT_ROLE_DEFAULT, preset_for_role
from postel_studio.domain.state import BotIdentity, StateError
from postel_studio.markers import view as markers_view
from postel_studio.runtime.registry import ModelDescriptor, ProviderRegistry
from postel_studio.storage.db import BotStore, RepoStore

INVALID_PARAMS: Final = frames.INVALID_PARAMS
INTERNAL: Final = frames.INTERNAL
ALREADY_EXISTS: Final = "ALREADY_EXISTS"
NOT_SUPPORTED: Final = protocol.NOT_SUPPORTED
REPO_NOT_BOUND: Final = "REPO_NOT_BOUND"

MSG_NOT_FOUND: Final = "找不到这个对象"
MSG_SQLITE: Final = "内核存储失败"
MSG_BOT_DELETED: Final = "这个 Bot 已删除"
MSG_FOLDER_NOT_FOUND: Final = "找不到这个文件夹"
MSG_GROUP_NOT_FOUND: Final = "找不到这个群聊"
MSG_REPO_NOT_BOUND: Final = "仓库未绑定"
MSG_NAME_TAKEN: Final = "这个名字已经被占用"
MSG_GROUP_HAS_THREADS: Final = "群聊里还有会话，不能删除"
MSG_SETTINGS_UNKNOWN: Final = "settings.set 里有未知的键"
MSG_BOT_ROLE_INVALID: Final = "role 必须是 manager 或 worker"

THREAD_TOPICS: Final[tuple[str, ...]] = (
    "thread.message.created",
    "thread.message.delta",
    "thread.message.done",
    "run.started",
    "run.updated",
    "agent.tool.started",
    "agent.tool.updated",
    "agent.tool.done",
    "approval.requested",
    "approval.resolved",
    "workspace.updated",
)


def _fail(code: str, message: str) -> frames.FrameError:
    return frames.FrameError(code, message)


class LegacyBotApi(Protocol):
    """The shipped M3 `BotService` surface D04 delegates to for the `repoId` paths (spec D3)."""

    def list(self, params: dict[str, object]) -> list[dict[str, object]]: ...

    def create(self, params: dict[str, object]) -> dict[str, object]: ...


@guarded
class BotsService:
    """`bot.list/get/create/update/delete` over the v10 identity (spec D3/D4)."""

    def __init__(
        self,
        store: ProtocolStore,
        bots: BotStore,
        repos: RepoStore,
        legacy: LegacyBotApi,
        *,
        settings: SettingsStore,
        cancel_for_bot: Callable[[str], list[str]] | None = None,
    ) -> None:
        self._store = store
        self._bots = bots
        self._repos = repos
        self._legacy = legacy
        self._settings = settings
        # Composition root's "stop this Bot's in-flight work" (M3 task + D04 run cancellation).
        # Injected: a handler module must not import the orchestrator (same discipline as S10 D13).
        self._cancel_for_bot = cancel_for_bot

    def presets(self, params: dict[str, object]) -> dict[str, object]:
        """`bot.presets`: the server's role table (D09 D2 / §7.3).

        A read: no actor gate. The page renders the create dialog's two options and their labels
        from this frame, so the role → permission mapping has exactly one owner.
        """
        return protocol.bot_presets_payload()

    def list(self, params: dict[str, object]) -> list[dict[str, object]]:
        if params.get("repoId") is not None:
            return self._legacy.list(params)
        folder_id = protocol.optional_id(params, "folderId")
        identities = self._bots.list_global()
        if folder_id is not None:
            identities = [item for item in identities if item.folder_id == folder_id]
        return [protocol.bot_payload(item) for item in identities]

    def get(self, params: dict[str, object]) -> dict[str, object]:
        bot = self._require_bot(params, include_deleted=True)
        return protocol.bot_payload(bot)

    def create(self, params: dict[str, object], *, actor: str | None = None) -> dict[str, object]:
        # D09: an administrative action. The human (actor=None) is a manager; a Bot actor must be
        # a stored `manager` (D3). Refused before any repo/folder lookup or write.
        require_manager(actor, bots=self._bots)
        if params.get("repoId") is not None:
            return self._legacy.create(params)
        name = protocol.require_text(params, "name", max_chars=32)
        permission = (
            protocol.require_permission(params) if params.get("permission") is not None else None
        )
        role = protocol.optional_bot_role(params) or BOT_ROLE_DEFAULT.value
        if permission is None:
            # The preset is the single source of the expansion (D2). No preset for a role the
            # validator accepted cannot happen; fail closed rather than invent a level.
            preset = preset_for_role(role)
            if preset is None:  # pragma: no cover - validator and BOT_PRESETS share one enum
                raise _fail(INVALID_PARAMS, MSG_BOT_ROLE_INVALID)
            permission = preset.permission.value
        origin_repo_id = protocol.optional_id(params, "originRepoId")
        folder_id = protocol.optional_id(params, "folderId")
        if origin_repo_id is not None and self._repos.get(origin_repo_id) is None:
            raise _fail(REPO_NOT_BOUND, MSG_REPO_NOT_BOUND)
        if folder_id is not None and self._store.get_folder(folder_id) is None:
            raise _fail(INVALID_PARAMS, MSG_FOLDER_NOT_FOUND)
        # D04b D10: `defaultApprovalMode` finally has a consumer. `bots.approval_mode` is NOT NULL
        # with a closed CHECK, so "the Bot has none" cannot exist; the honest inheritance point is
        # creation. An explicit `approvalMode` still wins over the app default.
        approval_mode = (
            protocol.ensure_approval_mode(params) or self._default_approval_mode() or "ask"
        )
        color = protocol.optional_text(params, "color", max_chars=32)
        avatar_seed = protocol.optional_text(params, "avatarSeed", max_chars=64)
        provider = protocol.optional_text(params, "provider", max_chars=64)
        model = protocol.optional_text(params, "model", max_chars=128)
        try:
            identity = self._bots.create(
                name,
                permission=permission,
                role=role,
                provider=provider,
                model=model,
                origin_repo_id=origin_repo_id,
                folder_id=folder_id,
                avatar_seed=avatar_seed,
            )
        except Exception as exc:
            raise self._bot_write_error(exc) from exc
        if approval_mode != identity.approval_mode or color is not None:
            fields: dict[str, object] = {"approval_mode": approval_mode}
            if color is not None:
                fields["color"] = color
            self._store.update_bot_profile(identity.bot_id, fields)
            identity = self._bots.get_global(identity.bot_id) or identity
        return protocol.bot_payload(identity)

    def update(self, params: dict[str, object], *, actor: str | None = None) -> dict[str, object]:
        require_manager(actor, bots=self._bots)
        bot = self._require_bot(params, include_deleted=True)
        if bot.deleted:
            raise _fail(INVALID_PARAMS, MSG_BOT_DELETED)
        fields: dict[str, object] = {}
        if params.get("permission") is not None:
            fields["permission"] = protocol.require_permission(params)
        # D09 D2: `role` is orthogonal. It changes only the role; the preset is a **create-time**
        # bundle, so promoting a worker does not silently rewrite its permission level.
        role = protocol.optional_bot_role(params)
        if role is not None:
            fields["role"] = role
        if params.get("color") is not None:
            fields["color"] = protocol.require_text(params, "color", max_chars=32)
        if params.get("avatarSeed") is not None:
            fields["avatar_seed"] = protocol.optional_text(params, "avatarSeed", max_chars=64)
        if params.get("provider") is not None:
            fields["provider"] = protocol.optional_text(params, "provider", max_chars=64)
        if params.get("model") is not None:
            fields["model"] = protocol.optional_text(params, "model", max_chars=128)
        if params.get("approvalMode") is not None:
            fields["approval_mode"] = protocol.ensure_approval_mode(params)
        if params.get("folderId") is not None:
            folder_id = protocol.optional_id(params, "folderId")
            assert folder_id is not None
            if self._store.get_folder(folder_id) is None:
                raise _fail(INVALID_PARAMS, MSG_FOLDER_NOT_FOUND)
            fields["folder_id"] = folder_id
        new_name = protocol.optional_text(params, "name", max_chars=32)
        if new_name is not None:
            try:
                renamed = self._bots.rename(bot.bot_id, new_name)
            except Exception as exc:
                raise self._bot_write_error(exc) from exc
            if renamed is None:
                raise _fail(INVALID_PARAMS, MSG_NOT_FOUND)
            bot = renamed
        if fields:
            try:
                self._store.update_bot_profile(bot.bot_id, fields)
            except Exception as exc:
                raise _fail(INTERNAL, MSG_SQLITE) from exc
            bot = self._bots.get_global(bot.bot_id) or bot
        return protocol.bot_payload(bot)

    def delete(self, params: dict[str, object], *, actor: str | None = None) -> dict[str, object]:
        """Tombstone the Bot and stop its in-flight work (spec D3; the rest of doc 14 §5.3 needs
        R06/V02–V05 and is listed as deferred)."""
        require_manager(actor, bots=self._bots)
        bot = self._require_bot(params, include_deleted=True)
        try:
            tombstoned = self._bots.tombstone(bot.bot_id)
        except Exception as exc:
            raise _fail(INTERNAL, MSG_SQLITE) from exc
        if tombstoned is None:
            raise _fail(INVALID_PARAMS, MSG_NOT_FOUND)
        identity = self._bots.get_global(bot.bot_id)
        deleted_at = identity.deleted_at if identity is not None else None
        cancelled = [] if self._cancel_for_bot is None else self._cancel_for_bot(bot.bot_id)
        return {
            "removed": True,
            "botId": bot.bot_id,
            "deletedAt": deleted_at,
            "cancelledTaskIds": cancelled,
        }

    def _default_approval_mode(self) -> str | None:
        """The app-wide approval default a new Bot inherits (D04b D10).

        The settings file is the other half of `settings.get`; a corrupt/absent file already
        degrades to `DEFAULT_SETTINGS` in the store, so this read cannot fail either.
        """
        try:
            return self._settings.read().default_approval_mode
        except OSError:  # pragma: no cover - atomic_write's failure mode, not a user state
            return None

    def _require_bot(self, params: Mapping[str, object], *, include_deleted: bool) -> BotIdentity:
        bot_id = protocol.require_id(params, "botId")
        bot = self._bots.get_global(bot_id)
        if bot is None:
            raise _fail(INVALID_PARAMS, MSG_NOT_FOUND)
        if bot.deleted and not include_deleted:
            raise _fail(INVALID_PARAMS, MSG_BOT_DELETED)
        return bot

    @staticmethod
    def _bot_write_error(exc: Exception) -> frames.FrameError:
        """Map the store's typed refusals; anything else is internal, never a fake code."""
        if isinstance(exc, StateError):
            return _fail(exc.code, exc.message)
        if isinstance(exc, sqlite3.IntegrityError):
            return _fail(ALREADY_EXISTS, MSG_NAME_TAKEN)
        return _fail(INTERNAL, MSG_SQLITE)


# ---------------------------------------------------------------------------
# Folders / groups
# ---------------------------------------------------------------------------


@guarded
class FoldersService:
    """`folder.*` over `bot_folders` (spec D5)."""

    def __init__(self, store: ProtocolStore, bots: BotStore | None = None) -> None:
        self._store = store
        # D09: the role lookup for `require_manager`. Optional only so a test that never passes a
        # Bot actor keeps its old construction; None still refuses Bot actors (fail closed).
        self._bots = bots

    def list(self, params: dict[str, object]) -> list[dict[str, object]]:
        return [folder_payload(row) for row in self._store.list_folders()]

    def create(self, params: dict[str, object], *, actor: str | None = None) -> dict[str, object]:
        require_manager(actor, bots=self._bots)
        name = _name(params)
        position = params.get("position", 0)
        if not isinstance(position, int) or isinstance(position, bool):
            raise _fail(INVALID_PARAMS, "position 必须是整数")
        try:
            return folder_payload(self._store.create_folder(name, position=position))
        except Exception as exc:
            raise _fail(INTERNAL, MSG_SQLITE) from exc

    def rename(self, params: dict[str, object], *, actor: str | None = None) -> dict[str, object]:
        require_manager(actor, bots=self._bots)
        folder_id = protocol.require_id(params, "folderId")
        name = _name(params)
        row = self._store.rename_folder(folder_id, name)
        if row is None:
            raise _fail(INVALID_PARAMS, MSG_FOLDER_NOT_FOUND)
        return folder_payload(row)

    def delete(self, params: dict[str, object], *, actor: str | None = None) -> dict[str, object]:
        require_manager(actor, bots=self._bots)
        folder_id = protocol.require_id(params, "folderId")
        removed = self._store.delete_folder(folder_id)
        return {"removed": removed, "folderId": folder_id}


@guarded
class GroupsService:
    """`group.*` + `group.members.*` over `chat_groups` / `chat_group_members` (spec D5)."""

    def __init__(self, store: ProtocolStore, bots: BotStore) -> None:
        self._store = store
        self._bots = bots

    def list(self, params: dict[str, object]) -> list[dict[str, object]]:
        return [group_payload(row) for row in self._store.list_groups()]

    def get(self, params: dict[str, object]) -> dict[str, object]:
        return group_payload(self._require(params))

    def create(self, params: dict[str, object], *, actor: str | None = None) -> dict[str, object]:
        require_manager(actor, bots=self._bots)
        name = _name(params)
        try:
            return group_payload(self._store.create_group(name))
        except Exception as exc:
            raise _fail(INTERNAL, MSG_SQLITE) from exc

    def update(self, params: dict[str, object], *, actor: str | None = None) -> dict[str, object]:
        require_manager(actor, bots=self._bots)
        group_id = protocol.require_id(params, "groupId")
        name = _name(params)
        row = self._store.update_group(group_id, name)
        if row is None:
            raise _fail(INVALID_PARAMS, MSG_GROUP_NOT_FOUND)
        return group_payload(row)

    def delete(self, params: dict[str, object], *, actor: str | None = None) -> dict[str, object]:
        require_manager(actor, bots=self._bots)
        group_id = protocol.require_id(params, "groupId")
        if self._store.get_group(group_id) is None:
            raise _fail(INVALID_PARAMS, MSG_GROUP_NOT_FOUND)
        if self._store.threads_in_group(group_id) > 0:
            # The v8 `threads` CHECK admits no target-less row: deleting the group would either
            # orphan or cascade history. Refuse honestly (spec D5 / U-D04-3).
            raise _fail(INVALID_PARAMS, MSG_GROUP_HAS_THREADS)
        return {"removed": self._store.delete_group(group_id), "groupId": group_id}

    def add_members(
        self, params: dict[str, object], *, actor: str | None = None
    ) -> dict[str, object]:
        require_manager(actor, bots=self._bots)
        group_id = protocol.require_id(params, "groupId")
        bot_ids = protocol.require_list_of_ids(params, "botIds", max_items=protocol.PAGE_SIZE_MAX)
        self._require(params)
        for bot_id in bot_ids:
            bot = self._bots.get_global(bot_id)
            if bot is None or bot.deleted:
                raise _fail(INVALID_PARAMS, MSG_NOT_FOUND)
        row = self._store.add_members(group_id, bot_ids)
        if row is None:
            raise _fail(INVALID_PARAMS, MSG_GROUP_NOT_FOUND)
        return group_payload(row)

    def remove_members(
        self, params: dict[str, object], *, actor: str | None = None
    ) -> dict[str, object]:
        require_manager(actor, bots=self._bots)
        group_id = protocol.require_id(params, "groupId")
        bot_ids = protocol.require_list_of_ids(params, "botIds", max_items=protocol.PAGE_SIZE_MAX)
        self._require(params)
        row = self._store.remove_members(group_id, bot_ids)
        if row is None:
            raise _fail(INVALID_PARAMS, MSG_GROUP_NOT_FOUND)
        return group_payload(row)

    def _require(self, params: dict[str, object]) -> GroupRow:
        group_id = protocol.require_id(params, "groupId")
        row = self._store.get_group(group_id)
        if row is None:
            raise _fail(INVALID_PARAMS, MSG_GROUP_NOT_FOUND)
        return row


def _name(params: Mapping[str, object]) -> str:
    """A folder/group name: 1–64 characters after trim, no control characters."""
    raw = protocol.require_text(params, "name", max_chars=64)
    name = raw.strip()
    if any(ord(char) < 0x20 or ord(char) == 0x7F for char in name):
        raise _fail(INVALID_PARAMS, "name 不能包含控制字符")
    return name


# ---------------------------------------------------------------------------
# Settings / models
# ---------------------------------------------------------------------------


@guarded
class SettingsService:
    """`settings.get/set` over the JSON file store (spec D17)."""

    def __init__(self, store: SettingsStore) -> None:
        self._store = store

    def get(self, params: dict[str, object]) -> dict[str, object]:
        return self._store.read().to_payload()

    def set(self, params: dict[str, object]) -> dict[str, object]:
        current = self._store.read()
        merged = protocol.merge_settings(current, params)
        try:
            self._store.write(merged)
        except OSError as exc:
            raise _fail(INTERNAL, MSG_SQLITE) from exc
        return merged.to_payload()


@guarded
class ModelsService:
    """`model.list` over the injected provider registry (spec D10; no invented default model)."""

    def __init__(self, registry: ProviderRegistry) -> None:
        self._registry = registry

    def list(self, params: dict[str, object]) -> list[dict[str, object]]:
        return [_model_payload(descriptor) for descriptor in self._registry.descriptors]


def _model_payload(descriptor: ModelDescriptor) -> dict[str, object]:
    capabilities = descriptor.capabilities
    payload: dict[str, object] = {
        "provider": descriptor.provider,
        "modelId": descriptor.model_id,
        "maxContext": capabilities.max_context,
        "tools": capabilities.tools,
        "parallelToolCalls": capabilities.parallel_tool_calls,
        "reasoning": capabilities.reasoning,
        "images": capabilities.images,
        "streaming": capabilities.streaming,
    }
    if descriptor.cost is not None:
        payload["cost"] = {
            "inputPerMillion": descriptor.cost.input_per_million,
            "outputPerMillion": descriptor.cost.output_per_million,
            "cachedInputPerMillion": descriptor.cost.cached_input_per_million,
        }
    return payload


# ---------------------------------------------------------------------------
# Threads
# ---------------------------------------------------------------------------


@guarded
class ThreadsService:
    """`thread.*` over the D04 state binding (spec D6/D7/D18)."""

    def __init__(self, store: ProtocolStore, bots: BotStore, repos: RepoStore) -> None:
        self._store = store
        self._bots = bots
        self._repos = repos

    def _marker_lookup(self) -> markers_view.BotLookup:
        """The U08 identity seam: `bots` **including tombstones** (doc 14 §5.2, doc 14 §5.4).

        `BotStore.get_global` has no `deleted_at` filter — that is exactly what a tombstone chip
        needs, and the roster's filter is a different query (`list_global(include_deleted=False)`).
        """

        def lookup(bot_id: str) -> markers_view.BotIdentity | None:
            bot = self._bots.get_global(bot_id)
            if bot is None:
                return None
            return markers_view.identity(bot.bot_id, bot.name, deleted=bot.deleted)

        return lookup

    def _message_payloads(self, rows: list[MessageRow]) -> list[dict[str, object]]:
        """One batch of identities for the whole page, then one payload per row (doc 14 §5.4)."""
        models = markers_view.page_models(
            [row.body for row in rows], trusted=True, lookup=self._marker_lookup()
        )
        return [
            message_payload(row, body_model=model) for row, model in zip(rows, models, strict=True)
        ]

    def list(self, params: dict[str, object]) -> list[dict[str, object]]:
        kind = None
        if params.get("kind") is not None:
            kind = protocol.require_thread_kind(params)
        limit = protocol.page_size(params)
        rows = self._store.list_threads(
            kind=kind,
            bot_id=protocol.optional_id(params, "botId"),
            group_id=protocol.optional_id(params, "groupId"),
            repo_id=protocol.optional_id(params, "repoId"),
            limit=limit,
        )
        return [thread_payload(row) for row in rows]

    def get(self, params: dict[str, object]) -> dict[str, object]:
        return thread_payload(self._require(params))

    def create(self, params: dict[str, object]) -> dict[str, object]:
        kind = protocol.require_thread_kind(params)
        field, target = protocol.thread_target(params, kind)
        self._validate_target(kind, target)
        title = protocol.optional_text(params, "title", max_chars=200)
        try:
            row = self._store.create_thread(
                kind,
                bot_id=target if field == "botId" else None,
                group_id=target if field == "groupId" else None,
                repo_id=target if field == "repoId" else None,
                title=title,
            )
        except Exception as exc:
            raise _fail(INTERNAL, MSG_SQLITE) from exc
        return thread_payload(row)

    def messages(self, params: dict[str, object]) -> dict[str, object]:
        thread = self._require(params)
        limit = protocol.page_size(params)
        before_seq = _optional_seq(params, "beforeSeq")
        rows, has_more = self._store.list_messages_before(
            thread.thread_id, before_seq=before_seq, limit=limit
        )
        return {
            "messages": self._message_payloads(rows),
            "hasMore": has_more,
            "nextBefore": rows[0].seq if has_more and rows else None,
        }

    def read(self, params: dict[str, object]) -> dict[str, object]:
        thread = self._require(params)
        limit = protocol.page_size(params)
        after_seq = _optional_seq(params, "afterSeq") or 0
        rows, has_more = self._store.list_messages_after(
            thread.thread_id, after_seq=after_seq, limit=limit
        )
        next_after = rows[-1].seq if rows else after_seq
        return {
            "messages": self._message_payloads(rows),
            "hasMore": has_more,
            "nextAfter": next_after,
        }

    def events(self, params: dict[str, object]) -> dict[str, object]:
        """`thread.events {threadId, afterSeq?, limit?}` (D04b D1): a thread's persisted events.

        A reload must restore **tool cards** as well as messages, and the only honest source for a
        card is the event the executor persisted before publishing it (D19 rule 1). This read does
        not synthesize anything: `payload` is the stored object verbatim and `topic`/`frame` are a
        projection of it (`protocol_events`), `null` for event types that were never published.
        """
        thread = self._require(params)
        limit = protocol.page_size(params)
        after_seq = _optional_seq(params, "afterSeq") or 0
        rows, has_more = self._store.list_events_page(
            thread.thread_id, after_seq=after_seq, limit=limit
        )
        next_after = rows[-1].seq if rows else after_seq
        return {
            "events": [protocol_events.event_entry(row) for row in rows],
            "hasMore": has_more,
            "nextAfter": next_after,
        }

    def subscribe(self, params: dict[str, object]) -> dict[str, object]:
        """`thread.subscribe` (connection-level, spec D18): validate the thread, freeze topics."""
        thread = self._require(params)
        return {"threadId": thread.thread_id, "topics": list(THREAD_TOPICS)}

    def _require(self, params: dict[str, object]) -> ThreadRow:
        thread_id = protocol.require_id(params, "threadId")
        row = self._store.get_thread(thread_id)
        if row is None:
            raise _fail(INVALID_PARAMS, "找不到这个会话")
        return row

    def _validate_target(self, kind: str, target: str) -> None:
        if kind == "bot":
            bot = self._bots.get_global(target)
            if bot is None or bot.deleted:
                raise _fail(INVALID_PARAMS, "找不到这个 Bot")
            return
        if kind == "group":
            if self._store.get_group(target) is None:
                raise _fail(INVALID_PARAMS, MSG_GROUP_NOT_FOUND)
            return
        if self._repos.get(target) is None:
            raise _fail(REPO_NOT_BOUND, MSG_REPO_NOT_BOUND)


def _optional_seq(params: Mapping[str, object], field: str) -> int | None:
    value = params.get(field)
    if value is None:
        return None
    if not isinstance(value, int) or isinstance(value, bool) or value < 0:
        raise _fail(INVALID_PARAMS, f"{field} 必须是非负整数")
    return value


__all__ = [
    "THREAD_TOPICS",
    "BotsService",
    "FoldersService",
    "GroupsService",
    "ModelsService",
    "SettingsService",
    "ThreadsService",
]
