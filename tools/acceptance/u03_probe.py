#!/usr/bin/env python3
"""Read one thread back out of the real `state.db` and parse it with `markers.parse_body`.

Called by `u03_mentions.mjs` after it sends a mention through the UI: the browser's own copy of
the bytes (`window.__u03LastSend.body`) is compared with **what this prints**, and with what
`markers.parse` reconstructs. That is the round-trip: page → frame → database → parser, with no
mock in between.

用法：`python u03_probe.py <state_root> <thread_id>` → one JSON object on stdout：
`{messages: [...], lastUser: {...}, parsed: {segments, visibleText, mentions, botHeader}}`.

只读：`ProtocolStore` 的读路径 + `markers.parse_body`。不写库、不发帧。
"""

from __future__ import annotations

import json
import sys
from pathlib import Path

from postel_studio.api.protocol_store import ProtocolStore
from postel_studio.markers import CodeSegment, MentionSegment, TextSegment, parse_body


def _segments(body: str) -> dict[str, object]:
    parsed = parse_body(body, honoured=True)
    segments: list[dict[str, object]] = []
    for segment in parsed.segments:
        if isinstance(segment, MentionSegment):
            segments.append(
                {
                    "kind": "mention",
                    "botId": segment.bot_id,
                    "visibleName": segment.visible_name,
                    "marker": segment.marker,
                    "markerStart": segment.marker_start,
                    "markerEnd": segment.marker_end,
                }
            )
        elif isinstance(segment, CodeSegment):
            segments.append({"kind": "code", "fenced": segment.fenced, "text": segment.text})
        else:
            assert isinstance(segment, TextSegment)
            segments.append({"kind": "text", "text": segment.text})
    return {
        "botHeader": None if parsed.bot is None else parsed.bot.bot_id,
        "segments": segments,
        "visibleText": parsed.visible_text(),
        "mentions": [
            {"botId": segment.bot_id, "visibleName": segment.visible_name, "marker": segment.marker}
            for segment in parsed.segments
            if isinstance(segment, MentionSegment)
        ],
    }


def main() -> int:
    if len(sys.argv) < 3:
        print("usage: u03_probe.py <state_root> <thread_id>", file=sys.stderr)
        return 2
    state_root = Path(sys.argv[1])
    thread_id = sys.argv[2]
    db = state_root / "state.db"
    if not db.is_file():
        print(f"state.db 不存在：{db}", file=sys.stderr)
        return 2
    store = ProtocolStore(db)
    try:
        rows, _ = store.list_messages_before(thread_id, before_seq=None, limit=100)
    finally:
        store.close()
    messages = [
        {
            "messageId": row.message_id,
            "seq": row.seq,
            "role": row.role,
            "authorKind": row.author_kind,
            "botId": row.bot_id,
            "body": row.body,
            "content": row.content,
            "createdAt": row.created_at,
        }
        for row in rows
    ]
    users = [message for message in messages if message["role"] == "user"]
    last_user = users[-1] if users else None
    print(
        json.dumps(
            {
                "threadId": thread_id,
                "messages": messages,
                "lastUser": last_user,
                "parsed": None if last_user is None else _segments(str(last_user["body"])),
            },
            ensure_ascii=False,
        )
    )
    return 0


if __name__ == "__main__":
    sys.exit(main())
