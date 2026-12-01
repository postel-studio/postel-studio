"""camelCase payload builders for the D04 rows (spec D4–D8, D12).

Kept in one file so the frame layer has **one** place that decides what a payload looks like:
handlers, the run executor and the event mapper all call these, and the contract tests can assert
"the event payload for a message is byte-identical to what `thread.messages` returns". No IO and no
store imports beyond the row dataclasses.
"""

from __future__ import annotations

from collections.abc import Mapping
from typing import Final

from postel_studio.api.protocol_store import (
    FolderRow,
    GroupRow,
    MessageRow,
    RunRow,
    SessionRow,
    ThreadRow,
)
from postel_studio.markers import view as markers_view

#: Field lists, in order. The contract tests assert the exact set (no more, no fewer) — that is how
#: "the payload grew an accidental key" is caught in review instead of by a client bug.
FOLDER_FIELDS: Final[tuple[str, ...]] = ("folderId", "name", "position", "createdAt")
GROUP_FIELDS: Final[tuple[str, ...]] = ("groupId", "name", "memberIds", "createdAt", "updatedAt")
THREAD_FIELDS: Final[tuple[str, ...]] = (
    "threadId",
    "kind",
    "botId",
    "groupId",
    "repoId",
    "title",
    "createdAt",
    "updatedAt",
    "lastMessageAt",
    "lastSeq",
)
MESSAGE_FIELDS: Final[tuple[str, ...]] = (
    "messageId",
    "threadId",
    "seq",
    "role",
    "authorKind",
    "botId",
    "body",
    "content",
    "bodyModel",
    "createdAt",
)
RUN_FIELDS: Final[tuple[str, ...]] = (
    "runId",
    "threadId",
    "botId",
    "state",
    "origin",
    "provider",
    "model",
    "errorCode",
    "createdAt",
    "startedAt",
    "finishedAt",
    "usage",
)
SESSION_FIELDS: Final[tuple[str, ...]] = (
    "sessionId",
    "threadId",
    "botId",
    "state",
    "transcriptPath",
    "lastCheckpoint",
    "createdAt",
    "updatedAt",
)


def folder_payload(row: FolderRow) -> dict[str, object]:
    return {
        "folderId": row.folder_id,
        "name": row.name,
        "position": row.position,
        "createdAt": row.created_at,
    }


def group_payload(row: GroupRow) -> dict[str, object]:
    return {
        "groupId": row.group_id,
        "name": row.name,
        "memberIds": list(row.member_ids),
        "createdAt": row.created_at,
        "updatedAt": row.updated_at,
    }


def thread_payload(row: ThreadRow) -> dict[str, object]:
    return {
        "threadId": row.thread_id,
        "kind": row.kind,
        "botId": row.bot_id,
        "groupId": row.group_id,
        "repoId": row.repo_id,
        "title": row.title,
        "createdAt": row.created_at,
        "updatedAt": row.updated_at,
        "lastMessageAt": row.last_message_at,
        "lastSeq": row.last_seq,
    }


def _unknown_bot(bot_id: str) -> None:
    """The fail-safe identity source: every id is unknown (doc 14 §5.2 — degrade, never crash)."""
    return None


def message_payload(
    row: MessageRow, *, body_model: Mapping[str, object] | None = None
) -> dict[str, object]:
    """One message row → the D04 frame payload (U08 adds exactly one field: ``bodyModel``).

    ``body_model`` is the U08 render model for this body — server-composed segments plus the
    identity state of every mention (``markers.view``). The page renders it verbatim and has no
    marker grammar of its own (U08 spec D1/D2). Callers build it once per page with
    ``markers.view.page_models`` so identity resolution stays **one batch per page** (doc 14 §5.4);
    when it is omitted the model is built with no identity source, so every mention degrades to
    ``unresolved`` with the visible name kept — the honest degradation, never a fabricated name.

    ``trusted`` is not a parameter here on purpose: this builder is only ever used for bodies **our
    kernel stored** (U08 D4 table, row 1). A remote body must not be routed through it until it can
    carry the ``remote_comment_refs`` decision.
    """
    model = (
        body_model
        if body_model is not None
        else markers_view.body_model(row.body, trusted=True, lookup=_unknown_bot)
    )
    return {
        "messageId": row.message_id,
        "threadId": row.thread_id,
        "seq": row.seq,
        "role": row.role,
        "authorKind": row.author_kind,
        "botId": row.bot_id,
        "body": row.body,
        "content": row.content,
        "bodyModel": model,
        "createdAt": row.created_at,
    }


def run_payload(row: RunRow, usage: object | None = None) -> dict[str, object]:
    """Run payload; optional fields are omitted when unset (07 §4.3's convention).

    `usage` is the sum of the run's `usage` rows when present; `None` means "no usage recorded",
    which is not the same as zero tokens and therefore is not written as zeros.
    """
    payload: dict[str, object] = {
        "runId": row.run_id,
        "threadId": row.thread_id,
        "botId": row.bot_id,
        "state": row.state,
        "origin": row.origin,
        "provider": row.provider,
        "model": row.model,
        "createdAt": row.created_at,
    }
    if row.error_code is not None:
        payload["errorCode"] = row.error_code
    if row.started_at is not None:
        payload["startedAt"] = row.started_at
    if row.finished_at is not None:
        payload["finishedAt"] = row.finished_at
    if usage is not None:
        prompt = int(getattr(usage, "prompt_tokens", 0))
        completion = int(getattr(usage, "completion_tokens", 0))
        cached = int(getattr(usage, "cached_tokens", 0))
        cost_micros = int(getattr(usage, "cost_micros", 0))
        payload["usage"] = {
            "promptTokens": prompt,
            "completionTokens": completion,
            "cachedTokens": cached,
            "costMicros": cost_micros,
        }
    return payload


def session_payload(row: SessionRow) -> dict[str, object]:
    return {
        "sessionId": row.session_id,
        "threadId": row.thread_id,
        "botId": row.bot_id,
        "state": row.state,
        "transcriptPath": row.transcript_path,
        "lastCheckpoint": row.last_checkpoint,
        "createdAt": row.created_at,
        "updatedAt": row.updated_at,
    }


__all__ = [
    "FOLDER_FIELDS",
    "GROUP_FIELDS",
    "MESSAGE_FIELDS",
    "RUN_FIELDS",
    "SESSION_FIELDS",
    "THREAD_FIELDS",
    "folder_payload",
    "group_payload",
    "message_payload",
    "run_payload",
    "session_payload",
    "thread_payload",
]
