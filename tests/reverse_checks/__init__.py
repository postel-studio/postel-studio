"""The assembled reverse-injection list (C06).

`INJECTIONS` is the concatenation of the family modules, in the order below. Each entry is a
5-tuple `(file, old, new, target test node, id/description)` exactly as before the split; the
ids are unique, so the assembled order does not change any test id.

Maintenance rule: a new injection goes into the family module for the area the slice touched.
`INJECTION_FAMILIES` and this file are **assembly**, not an append point — do not add entries here.
"""

from __future__ import annotations

from tests.reverse_checks import (
    bot,
    misc,
    orchestration,
    protocol,
    remote,
    repo_domain,
    runtime,
    storage_db,
    web_ui,
)

_INJECTION_ENTRY = tuple[str, str, str, str, str]

INJECTION_FAMILIES: tuple[tuple[str, tuple[_INJECTION_ENTRY, ...]], ...] = (
    ("repo_domain", repo_domain.INJECTIONS),
    ("web_ui", web_ui.INJECTIONS),
    ("runtime", runtime.INJECTIONS),
    ("remote", remote.INJECTIONS),
    ("protocol", protocol.INJECTIONS),
    ("storage_db", storage_db.INJECTIONS),
    ("orchestration", orchestration.INJECTIONS),
    ("bot", bot.INJECTIONS),
    ("misc", misc.INJECTIONS),
)

INJECTIONS: tuple[_INJECTION_ENTRY, ...] = tuple(
    entry for _name, part in INJECTION_FAMILIES for entry in part
)

__all__ = ["INJECTIONS", "INJECTION_FAMILIES"]
