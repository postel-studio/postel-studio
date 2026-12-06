"""U07-S19 · the settings page's date/time convention (pure).

The 时区 / 语言 rows need a **displayed** time so the two stored values are not just stored: the
pane renders `现在：2026年12月7日 05:45（Asia/Shanghai）` on first paint, and changing either value
reloads the page so every server-rendered time is repainted with the new convention (spec D4).

Why a Python formatter rather than letting the page do it with `Intl`: the server is the only place
the value is known **before first paint**, and `Intl`'s output and `zoneinfo`'s output do not agree
character-for-character — having one of each would make the preview change shape when it is
reformatted. One formatter, tested with explicit epochs (never the wall clock), is the smaller
honest surface.

`locale` only picks the **pattern**: the UI ships one language (doc 15 §1.2), so nothing here
translates a string. Month names are a fixed table, not `strftime("%b")` — the latter is
locale-dependent (a `zh_CN` process prints `12月`, which would make the test's expectation depend
on the environment it runs in).
"""

from __future__ import annotations

from datetime import datetime
from typing import Final
from zoneinfo import ZoneInfo

__all__ = ("TIME_PATTERNS", "format_wall_time")

_EN_MONTHS: Final[tuple[str, ...]] = (
    "Jan",
    "Feb",
    "Mar",
    "Apr",
    "May",
    "Jun",
    "Jul",
    "Aug",
    "Sep",
    "Oct",
    "Nov",
    "Dec",
)

#: The two patterns, in one place so the page and the tests name the same convention. `{hour}`
#: is always 24-hour: a 12-hour clock would make "which hour is this" depend on an AM/PM word.
TIME_PATTERNS: Final[dict[str, str]] = {
    "zh-CN": "{year}年{month}月{day}日 {hour}:{minute}",
    "en": "{month_name} {day}, {year} {hour}:{minute}",
}


def format_wall_time(epoch_seconds: float, timezone: str, locale: str) -> str:
    """Format one instant in `timezone` using `locale`'s date pattern.

    Bad inputs are the caller's bug: `settings` are validated on the write path and degrade to the
    defaults on the read path, so an unknown zone/locale here is a programming error, not user data.
    `ZoneInfo` raises for an unknown name; `TIME_PATTERNS` raises `KeyError` for an unknown locale.
    """
    moment = datetime.fromtimestamp(epoch_seconds, tz=ZoneInfo(timezone))
    pattern = TIME_PATTERNS[locale]
    return pattern.format(
        year=moment.year,
        month=moment.month,
        day=moment.day,
        hour=f"{moment.hour:02d}",
        minute=f"{moment.minute:02d}",
        month_name=_EN_MONTHS[moment.month - 1],
    )
