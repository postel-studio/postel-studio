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

**C11 / Q03-U1: the read streams and stops.** The file is append-only and `seq` is a physical line
ordinal, so a page needs only a forward scan: open the file, number the lines, and stop reading as
soon as `limit` rows have matched. The previous implementation read the whole file, parsed every
line and then filtered it, which cost 442 ms p95 on a 100 000-line log against a 250 ms budget
(Q03 §4.2). The frame is byte-identical — same `seq` ordinals (a skipped bad line still leaves a
gap), same stored object, same paging — only the work stopped being O(file).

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
from collections.abc import Callable, Iterator
from contextlib import closing
from pathlib import Path
from typing import Final, TextIO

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

#: Type of the injected reader: a path → the file's (text) handle, or `None` when it does not
#: exist. Injected so a test can drive the frame without touching the real state root, and so the
#: production path stays a plain `Path.open` (no store, no connection, no lock). It returns a
#: stream, not text: a page must be able to stop after `limit` rows (C11 / Q03-U1).
LineReader = Callable[[Path], "TextIO | None"]


def _fail(code: str, message: str) -> frames.FrameError:
    return frames.FrameError(code, message)


def _open_lines(path: Path) -> TextIO | None:
    """The audit file's text stream, or `None` when there is no file yet (a fresh state root)."""
    try:
        return path.open(encoding="utf-8")
    except FileNotFoundError:
        return None


def _rows(lines: Iterator[str]) -> Iterator[tuple[int, dict[str, object]]]:
    """`(line ordinal, row)` for every parseable line — malformed lines are skipped, not fatal.

    A human (or a half-written line after a crash) must not make the whole panel explode; skipping
    is what `paths.read_audit` does too. The ordinal is the *physical* line number, so a skipped
    line leaves a gap in `seq` — which is the honest description of "this line is not a row".
    This is a lazy generator: the caller is expected to stop early, and stopping is the whole point
    (Q03-U1 measured the eager version at 442 ms p95 on 100 000 lines).
    """
    for ordinal, line in enumerate(lines, start=1):
        if not line.strip():
            continue
        try:
            row = json.loads(line)
        except json.JSONDecodeError:
            continue
        if isinstance(row, dict):
            yield ordinal, row


@guarded
class AuditService:
    """`audit.list {repoId?, botId?, afterSeq?, limit?}` over the audit file (D07 D5)."""

    def __init__(
        self,
        repos: RepoStore,
        bots: BotStore,
        *,
        path: Path | None = None,
        reader: LineReader = _open_lines,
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
            lines = self._reader(self._path if self._path is not None else audit_file())
        except OSError as exc:  # an unreadable audit file is a real failure, not an empty list
            raise _fail(INTERNAL, MSG_AUDIT_UNREADABLE) from exc
        if lines is None:
            return []
        page: list[dict[str, object]] = []
        try:
            with closing(lines):
                for ordinal, row in _rows(lines):
                    if bot_id is not None and row.get("botId") != bot_id:
                        continue
                    if repo_bots is not None and row.get("botId") not in repo_bots:
                        continue
                    if after_seq is not None and ordinal <= after_seq:
                        continue
                    page.append({**row, "seq": ordinal})
                    if len(page) >= limit:
                        break
        except OSError as exc:  # a read that fails midway is the same real failure
            raise _fail(INTERNAL, MSG_AUDIT_UNREADABLE) from exc
        return page


__all__ = ["AuditService", "LineReader"]
