#!/usr/bin/env python3
"""u06_inbox.mjs / u06_dispatch.mjs 的对账探针：从**同一个状态根**读内核真正落下的状态。

页面说什么都不算数，这里直接问生产 store。两种用法：

    python u06_probe.py <state_root> submission <submissionId>
        → {"submissionId","state","reviewerBotId","roundNo","roundState","updatedAt"}

    python u06_probe.py <state_root> task <taskId>
        → {"taskId","state","botId"}（不存在时 exit 1）

输出一行 JSON，验收脚本用 JSON.parse 读。只读：不开写事务、不改任何行。
"""

from __future__ import annotations

import json
import sys
from pathlib import Path

from postel_studio.storage.db import TaskStore
from postel_studio.storage.submission_store import SubmissionStore


def _submission(db: Path, submission_id: str) -> dict[str, object]:
    store = SubmissionStore(db)
    try:
        record = store.get(submission_id)
        if record is None:
            print(json.dumps({"submissionId": submission_id, "missing": True}))
            return {"missing": True}
        rounds = store.rounds(submission_id)
        open_round = None
        for item in rounds:
            if item.state == "open":
                open_round = item
        return {
            "submissionId": record.submission_id,
            "state": record.state,
            "updatedAt": record.updated_at,
            "roundNo": None if open_round is None else open_round.round_no,
            "roundState": None if open_round is None else open_round.state,
            "reviewerBotId": None if open_round is None else open_round.reviewer_bot_id,
        }
    finally:
        store.close()


def _task(db: Path, task_id: str) -> dict[str, object]:
    store = TaskStore(db)
    try:
        row = store.get(task_id)
        if row is None:
            return {"taskId": task_id, "missing": True}
        return {"taskId": row.task_id, "state": row.state, "botId": row.bot_id}
    finally:
        store.close()


def main() -> int:
    if len(sys.argv) < 4:
        print("usage: u06_probe.py <state_root> submission|task <id>", file=sys.stderr)
        return 2
    db = Path(sys.argv[1]) / "state.db"
    if not db.is_file():
        print(f"state.db 不存在：{db}", file=sys.stderr)
        return 2
    kind, identifier = sys.argv[2], sys.argv[3]
    if kind == "submission":
        payload = _submission(db, identifier)
    elif kind == "task":
        payload = _task(db, identifier)
    else:
        print(f"未知探针：{kind}", file=sys.stderr)
        return 2
    print(json.dumps(payload, ensure_ascii=False))
    return 1 if payload.get("missing") else 0


if __name__ == "__main__":
    sys.exit(main())
