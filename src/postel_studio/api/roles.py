"""D09 D3: the `require_manager(actor)` seam for Bot-initiated administrative actions.

**What this is.** `role ∈ {manager, worker}` is the second authority axis (the first is
`permission`, consumed by `runner.policy_for` → R05). It answers "what may this Bot do to the
workbench's own entities", and the answer is enforced here, at the service layer, before the
operation touches a store.

**How identity is decided.** This is a single-user loopback product (05 §0/§1.1): there is no
user model, so:

- `actor=None` → the **local human** → always a manager;
- `actor=<botId>` → that Bot initiated the call → its stored `role` decides.

The actor is a **call-site argument**, never a frame field: a frame cannot claim to be someone
else, and the eventual dispatcher must supply the id from the run it is executing. Services take
`actor` as a keyword-only parameter defaulting to `None`, which is exactly how the gateway calls
them today.

**The honest limitation** (D09 spec §3): no administrative frame is reachable by a Bot today, so
this guards a path that does not exist yet. It is not a sandbox — a process that can write
`state.db` is outside the threat model. Its value is that the day a Bot can dispatch admin work,
the enforcement point and its tests are already here.

Fail closed: an unknown actor id, a tombstoned Bot, a missing lookup, or a role the domain does
not recognize all answer `PERMISSION_DENIED` (the registered 07 §1.3 code — no new code, D5).
"""

from __future__ import annotations

from typing import Final, Protocol

from postel_studio.domain.models import role_permits_manager
from postel_studio.domain.protocol import PERMISSION_DENIED, ProtocolError
from postel_studio.domain.state import BotIdentity

MSG_NOT_MANAGER: Final = "只有 manager Bot 才能执行这个管理操作"


class BotRoleLookup(Protocol):
    """The one read the seam needs: `BotStore.get_global` (includes tombstones)."""

    def get_global(self, bot_id: str) -> BotIdentity | None: ...


def require_manager(actor: str | None, *, bots: BotRoleLookup | None) -> None:
    """Allow the local human and `manager` Bots; refuse everyone else with `PERMISSION_DENIED`.

    The raise is a `ProtocolError` (not a `FrameError`): every gated service is `@guarded`, so the
    io-free domain code stays unaware of the frame layer and the handler still answers the same
    code. Services that are not class-decorated convert it at their own boundary.
    """
    if actor is None:
        return  # the local human (D3)
    if not isinstance(actor, str) or not actor or bots is None:
        raise ProtocolError(PERMISSION_DENIED, MSG_NOT_MANAGER)
    identity = bots.get_global(actor)
    if identity is None or identity.deleted or not role_permits_manager(identity.role):
        raise ProtocolError(PERMISSION_DENIED, MSG_NOT_MANAGER)


__all__ = ["MSG_NOT_MANAGER", "BotRoleLookup", "require_manager"]
