"""D07 handler group: `task.list` — the repo/bot-scoped task runs the Actions tab renders.

`task.list` has been documented in `07 §2.4` as **not implemented** since S10, because the only
consumer at the time was "the selected Bot's latest task" (`task.latest`). The Actions tab is the
consumer that needs the list: real runs of this repository, newest first, paged.

Three rules this module exists to keep:

* **no mock rows** — the source is the `tasks` table through `TaskStore.list_page` (D07's one
  additive store method); an empty repository answers `{tasks: [], nextCursor: null}` and the page
  renders the prototype's `0` counts. The prototype's three sample rows are fixture data (Q15).
* **keyset, not offset** — the cursor is `(created_at, task_id)` of the last row of the previous
  page, so a run that finishes between two pages cannot shift the window (the same reason
  `repo.commits` binds its cursor to the resolved commit).
* **the payload is the same `task` shape as `task.status`** plus the two fields the run row needs
  (`repoId`, `durationMs`). A second, differently-shaped task payload would make two surfaces
  disagree about the same row.

The mapping below is a deliberate duplicate of `Orchestrator._payload`, not a second truth: the
orchestrator's copy is private and this module must not import the orchestrator (T14's discipline —
`api/` never imports the composition root). The D06 conformance suite asserts both surfaces stay
field-compatible.
"""

from __future__ import annotations

import base64
import binascii
from collections.abc import Sequence
from typing import Final, Protocol

from postel_studio.api import frames
from postel_studio.api.protocol_errors import guarded
from postel_studio.domain import protocol
from postel_studio.domain.models import Task
from postel_studio.storage.db import BotStore, RepoStore, TaskStore

INVALID_PARAMS: Final = frames.INVALID_PARAMS
REPO_NOT_BOUND: Final = "REPO_NOT_BOUND"

MSG_INVALID_SCOPE: Final = "task.list 需要恰好一个 repoId 或 botId"
MSG_INVALID_CURSOR: Final = "cursor 参数不合法"
MSG_REPO_NOT_BOUND: Final = "仓库未绑定"
MSG_NOT_FOUND: Final = "找不到这个 Bot"


def _fail(code: str, message: str) -> frames.FrameError:
    return frames.FrameError(code, message)


class TaskListStore(Protocol):
    """The one store read this handler needs (structural, so a test can pass the real store)."""

    def list_page(
        self,
        *,
        repo_id: str | None = None,
        bot_id: str | None = None,
        state: str | None = None,
        before: tuple[float, str] | None = None,
        limit: int = 50,
    ) -> tuple[Sequence[Task], bool]: ...


@guarded
class TaskListService:
    """`task.list` over the `tasks` table (D07 D4)."""

    def __init__(self, tasks: TaskStore | TaskListStore, repos: RepoStore, bots: BotStore) -> None:
        self._tasks = tasks
        self._repos = repos
        self._bots = bots

    def list(self, params: dict[str, object]) -> dict[str, object]:
        repo_id = protocol.optional_id(params, "repoId")
        bot_id = protocol.optional_id(params, "botId")
        if (repo_id is None) == (bot_id is None):
            # Exactly one scope: a page of "every task in the kernel" is a different frame, and
            # the surface that asked for it (Actions) is always repo-scoped.
            raise _fail(INVALID_PARAMS, MSG_INVALID_SCOPE)
        state = protocol.require_task_state(params)
        cursor = protocol.optional_text(params, "cursor", max_chars=protocol.CURSOR_MAX_CHARS)
        limit = protocol.page_size(params)
        if repo_id is not None and self._repos.get(repo_id) is None:
            raise _fail(REPO_NOT_BOUND, MSG_REPO_NOT_BOUND)
        if bot_id is not None:
            bot = self._bots.get(bot_id)  # includes tombstones: a deleted Bot still has history
            if bot is None:
                raise _fail(INVALID_PARAMS, MSG_NOT_FOUND)
        before = _decode_cursor(cursor)
        if cursor is not None and before is None:
            raise _fail(INVALID_PARAMS, MSG_INVALID_CURSOR)
        rows, has_more = self._tasks.list_page(
            repo_id=repo_id, bot_id=bot_id, state=state, before=before, limit=limit
        )
        repo_of = self._repo_of(rows)
        next_cursor = _encode_cursor(rows[-1]) if has_more and rows else None
        return {
            "tasks": [_task_payload(row, repo_of.get(row.bot_id)) for row in rows],
            "nextCursor": next_cursor,
        }

    def _repo_of(self, rows: Sequence[Task]) -> dict[str, str | None]:
        """One bot lookup per distinct Bot, not per row (a page has at most `limit` rows)."""
        out: dict[str, str | None] = {}
        for bot_id in {row.bot_id for row in rows}:
            bot = self._bots.get(bot_id)
            out[bot_id] = None if bot is None or not bot.repo_id else bot.repo_id
        return out


def _task_payload(task: Task, repo_id: str | None) -> dict[str, object]:
    """The `task` payload (`07 §2.4` / §4.3) plus `repoId` and `durationMs` (D07 D4)."""
    duration = (
        round((task.ended_at - task.started_at) * 1000)
        if task.started_at is not None and task.ended_at is not None
        else None
    )
    return {
        "taskId": task.task_id,
        "repoId": repo_id,
        "botId": task.bot_id,
        "state": task.state,
        "prompt": task.prompt,
        "baseRef": task.base_ref,
        "createdAt": task.created_at,
        "startedAt": task.started_at,
        "endedAt": task.ended_at,
        "durationMs": duration,
        "errorCode": task.error_code,
        "candidateId": task.candidate_id,
    }


def _encode_cursor(task: Task) -> str:
    """`(created_at, task_id)` as an opaque base64url token (never parsed by a client)."""
    raw = f"{task.created_at!r}|{task.task_id}".encode()
    return base64.urlsafe_b64encode(raw).decode("ascii").rstrip("=")


def _decode_cursor(cursor: str | None) -> tuple[float, str] | None:
    """Inverse of :func:`_encode_cursor`; `None` for absent **or** malformed input.

    The caller distinguishes the two (absent is fine, malformed is `INVALID_PARAMS`), which is why
    this returns `None` instead of raising: the validator lives at the boundary, not in a codec.
    """
    if cursor is None:
        return None
    padded = cursor + "=" * (-len(cursor) % 4)
    try:
        raw = base64.urlsafe_b64decode(padded.encode("ascii")).decode("utf-8")
    except (binascii.Error, UnicodeDecodeError, ValueError):
        return None
    created, _, task_id = raw.partition("|")
    try:
        return float(created), task_id
    except ValueError:
        return None


__all__ = ["TaskListService", "TaskListStore"]
