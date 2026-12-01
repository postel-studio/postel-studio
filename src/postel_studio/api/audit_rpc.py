"""D07 handler group: `audit.list`, extended from bot-scoped to repo-scoped and paged.

The rows are the ones S16 and the native runtime already write: `<state root>/audit.jsonl`, one
JSON object per line, appended (`storage.paths.append_audit` opens `O_APPEND`). Two producers feed
it — the permission gate's verdicts and `runner.RunAudit`'s tool rows — and this module does not
change a single byte of either: it **reads** the file, filters, pages and adds one field.

Why a second reader next to `paths.read_audit` (which `Orchestrator.audit_list` uses): the frame's
cursor is a **line ordinal**, and `read_audit` deliberately drops it while skipping malformed lines
— that is right for "give me this Bot's rows" and wrong for "give me the rows after #41". The
ordinal must survive a bad line, which is exactly what a `enumerate` over a filtered list cannot
do. The file's location still has one source (`paths.audit_file`).

What the frame guarantees:

* `seq` is the row's 1-based line in the file — stable and monotonic because the file is
  append-only, so `afterSeq` is a real keyset cursor rather than an offset that shifts under the
  reader whenever the runtime appends;
* the stored object is returned **verbatim** (additive `seq` only), so the runtime's extra fields
  (`tool`, `callId`, `argsHash`, `resultBytes`, `durationMs`) reach the page unchanged;
* `repoId` filters on that repository's Bots — the join U04 used to do in the page with
  `bot.list {repoId}` — and includes tombstones, because a deleted Bot's audit rows are history;
* no redaction happens here: the producers never write arguments or secrets (`argsHash` is a hash
  of them, `resource` is a tool name), so U04-S40's denylist stays a display concern.
"""

from __future__ import annotations

import json
from collections.abc import Callable
from pathlib import Path
from typing import Final

from postel_studio.api import frames
from postel_studio.api.protocol_errors import guarded
from postel_studio.domain import protocol
from postel_studio.storage.db import BotStore, RepoStore
from postel_studio.storage.paths import audit_file

INVALID_PARAMS: Final = frames.INVALID_PARAMS
INTERNAL: Final = frames.INTERNAL
REPO_NOT_BOUND: Final = "REPO_NOT_BOUND"

MSG_REPO_NOT_BOUND: Final = "仓库未绑定"
MSG_AUDIT_UNREADABLE: Final = "审计记录读取失败"

#: Type of the injected reader: a path → the file's text, or `None` when it does not exist.
#: Injected so a test can drive the frame without touching the real state root, and so the
#: production path stays a plain `Path.read_text` (no store, no connection, no lock).
TextReader = Callable[[Path], "str | None"]


def _fail(code: str, message: str) -> frames.FrameError:
    return frames.FrameError(code, message)


def _read_text(path: Path) -> str | None:
    """The audit file's text, or `None` when there is no file yet (a fresh state root)."""
    try:
        return path.read_text(encoding="utf-8")
    except FileNotFoundError:
        return None


def _numbered_rows(text: str) -> list[tuple[int, dict[str, object]]]:
    """`[(line ordinal, row)]` for every parseable line — malformed lines are skipped, not fatal.

    A human (or a half-written line after a crash) must not make the whole panel explode; skipping
    is what `paths.read_audit` does too. The ordinal is the *physical* line number, so a skipped
    line leaves a gap in `seq` — which is the honest description of "this line is not a row".
    """
    rows: list[tuple[int, dict[str, object]]] = []
    for ordinal, line in enumerate(text.splitlines(), start=1):
        if not line.strip():
            continue
        try:
            row = json.loads(line)
        except json.JSONDecodeError:
            continue
        if isinstance(row, dict):
            rows.append((ordinal, row))
    return rows


@guarded
class AuditService:
    """`audit.list {repoId?, botId?, afterSeq?, limit?}` over the audit file (D07 D5)."""

    def __init__(
        self,
        repos: RepoStore,
        bots: BotStore,
        *,
        path: Path | None = None,
        reader: TextReader = _read_text,
    ) -> None:
        self._repos = repos
        self._bots = bots
        self._path = path
        self._reader = reader

    def list(self, params: dict[str, object]) -> list[dict[str, object]]:
        repo_id = protocol.optional_id(params, "repoId")
        bot_id = protocol.optional_id(params, "botId")
        after_seq = protocol.optional_non_negative_int(params, "afterSeq")
        limit = protocol.page_size(params)
        repo_bots: set[str] | None = None
        if repo_id is not None:
            if self._repos.get(repo_id) is None:
                raise _fail(REPO_NOT_BOUND, MSG_REPO_NOT_BOUND)
            repo_bots = {
                bot.bot_id for bot in self._bots.list_for_repo(repo_id, include_deleted=True)
            }
        try:
            text = self._reader(self._path if self._path is not None else audit_file())
        except OSError as exc:  # an unreadable audit file is a real failure, not an empty list
            raise _fail(INTERNAL, MSG_AUDIT_UNREADABLE) from exc
        if text is None:
            return []
        page: list[dict[str, object]] = []
        for ordinal, row in _numbered_rows(text):
            if bot_id is not None and row.get("botId") != bot_id:
                continue
            if repo_bots is not None and row.get("botId") not in repo_bots:
                continue
            if after_seq is not None and ordinal <= after_seq:
                continue
            page.append({**row, "seq": ordinal})
            if len(page) >= limit:
                break
        return page


__all__ = ["AuditService", "TextReader"]
