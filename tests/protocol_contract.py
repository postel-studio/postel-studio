"""D06: the protocol contract, **derived** from its two sources of truth instead of retyped.

A conformance suite is only worth its runtime if it cannot drift from the thing it claims to
check. So everything here is derived:

* :func:`documented_methods` / :func:`documented_frame_codes` read `07-api-contract.md`'s tables;
* :func:`routed_methods` / :func:`connection_level_methods` / :func:`publish_call_sites` read
  `src/`'s AST (the routing table in `api/gateway.py`, the connection-level special cases, and
  every `publish(...)` call site);
* the case registry in :mod:`tests.protocol_cases` is compared against those two derivations, so a
  method that ships without a case — or a method a case invokes that nobody routes — fails a test
  rather than passing silently.

Nothing here is collected by pytest (no ``test_`` prefix), same convention as
`tests/gateway_util.py` and `tests/d04_util.py`.

The other half is the scenario driver: :class:`Wire` records every frame the kernel sends while a
case runs, and the individual checks append to *named* problem lists instead of raising. That is
what lets one seeded defect turn exactly one check red (``shape`` / ``code`` / ``envelope`` /
``caps`` / ``topic`` …) instead of aborting the whole module on the first surprise.
"""

from __future__ import annotations

import ast
import re
from collections.abc import Callable, Iterable, Mapping
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Final

REPO_ROOT: Final = Path(__file__).resolve().parents[1]
DOC: Final = REPO_ROOT / "docs/design/07-api-contract.md"


def _source_root() -> Path:
    """The **imported** package's directory, not a hard-coded `REPO_ROOT/src`.

    This is what makes the static halves reverse-checkable: `tests/test_reverse_checks.py` runs a
    test against a *copy* of `src/` (via `PYTHONPATH`), and a scan pointed at the original tree
    would happily report a defect-free tree while the injected copy is what the kernel runs.
    """
    import postel_studio

    return Path(postel_studio.__file__).resolve().parent


SRC: Final = _source_root()
GATEWAY: Final = SRC / "api/gateway.py"

#: A frame method name: `<module>.<action>`, both segments lower snake_case (07 §1.4).
METHOD_NAME: Final = re.compile(r"^[a-z][a-z0-9_]*(\.[a-z][a-z0-9_]*)+$")

#: Methods `07` documents inside a table but marks as not implemented yet. The suite asserts each
#: one still answers `UNKNOWN_METHOD` (an honest refusal is part of the contract too).
NOT_IMPLEMENTED: Final[frozenset[str]] = frozenset(
    {
        "candidate.push",
        "candidate.open_pr",
        "memory.charter.set",
        "permission.check",
        "task.list",
    }
)

#: Methods the gateway serves that `07`'s *method tables* do not list. `system.echo` is a channel
#: self-check documented in the code map instead (`docs/codemap/01-overview.md` §2.3 and
#: `04-capabilities.md` C7) — recorded here so a *new* undocumented route still fails the suite.
#: Reported to the D06 review as a doc gap in `07 §2.1` (not fixed here: `07` is outside this
#: slice's write scope and D04b had just rewritten its tail).
ROUTED_OUTSIDE_07: Final[frozenset[str]] = frozenset({"system.echo"})

#: Topics in `frames.KNOWN_TOPICS` with **no producer in the shipped runtime**, each with the
#: verification. The suite asserts none of them ever arrives (a stale declaration fails) and that
#: every other registered topic does arrive — so registering a topic without a publisher, or
#: publishing one nobody can subscribe to, both go red.
NO_PRODUCER_TOPICS: Final[dict[str, str]] = {
    "agent.tool.updated": (
        "`ToolUpdatedEvent` exists in doc 16 §3's union, but only `runtime/stub.py` ever "
        "constructs one: the R03 loop emits `tool.started` / `tool.done` and no progress event. "
        "Reported by D06; the topic is subscribable but nothing shipped publishes it"
    ),
}

#: Error codes `07 §1.3` registers that this suite cannot provoke from a *public* boundary call,
#: each with the contract's own reason. The suite fails if one of them suddenly IS observed (a
#: stale exemption is as bad as a missing producer) and if a code is neither observed nor exempt.
NO_PRODUCER: Final[dict[str, str]] = {
    "ADAPTER_TIMEOUT": (
        "07 §1.3: 「历史码（ACP 握手的 30 秒上限）。A01 删除 ACP 后本帧不再产生它；留在表里"
        "是因为码是稳定契约」"
    ),
    "SCOPE_VIOLATION": (
        "07 §1.3 lists it for ACP-era session scope violations; `src/` has no producer left after "
        "A01 (the native runtime aborts a run instead of violating a scope) — checked statically "
        "by the producer-less scan in test_protocol_conformance.py"
    ),
    "PATH_OUTSIDE_ROOT": (
        "an internal layout invariant (`gitops/worktree_provider.py`): every path it refuses is "
        "derived from a validated repo/bot id, so no frame boundary call can reach it"
    ),
    "WORKTREE_BUSY": (
        "WIRING GAP reported by D06: the only code that returns it needs a **leased M4 "
        "`worktrees` row**, and no shipped RPC method creates one (`worktree.acquire` with `main` "
        'delegates to S7\'s git-only service, `purpose:"fix"` creates a git checkout without a '
        'row) — so `worktree.get` is permanently `state:"absent"` and `worktree.reset` '
        "permanently `reset:false`. See the D06 spec §6"
    ),
    "WORKTREE_DIRTY": (
        "same wiring gap as WORKTREE_BUSY: `reset` returns `reset:false` before it ever reads the "
        "checkout's dirtiness, because there is no row to read"
    ),
}


# ---------------------------------------------------------------------------
# 07's tables: the documented method list and the documented error codes
# ---------------------------------------------------------------------------


def _tables(section: str) -> list[list[list[str]]]:
    """Split a markdown section into tables (a list of rows of cells)."""
    tables: list[list[list[str]]] = []
    current: list[list[str]] = []
    for line in section.splitlines():
        if line.startswith("|"):
            current.append([cell.strip() for cell in line.strip().strip("|").split("|")])
        elif current:
            tables.append(current)
            current = []
    if current:
        tables.append(current)
    return tables


def _section(text: str, start: str, end: str) -> str:
    _head, sep, rest = text.partition(start)
    assert sep, f"07 does not contain the section marker {start!r}"
    return rest.split(end, 1)[0]


def documented_methods() -> dict[str, str]:
    """Every method name `07` lists, mapped to the section that documents it.

    Reads §2's per-module tables (method names in the first cell) and §4.14's two tables (method
    names in the second cell, possibly several per cell: `` `group.list` / `group.get` ``).
    """
    text = DOC.read_text(encoding="utf-8")
    found: dict[str, str] = {}
    sections = {
        "§2": _section(text, "## 2. 方法清单", "## 3. 事件"),
        "§4.14": _section(text, "## 4.14 D04 RPC core", "## 5. 兼容与演进"),
    }
    for label, section in sections.items():
        columns = (0,) if label == "§2" else (1,)
        for table in _tables(section):
            for row in table:
                for column in columns:
                    if column >= len(row):
                        continue
                    for token in re.findall(r"`([^`]+)`", row[column]):
                        if METHOD_NAME.match(token):
                            found.setdefault(token, label)
    # `subscribe` has no dot (07 §1.4 exempts connection-level methods from the shape rule).
    if "| `subscribe` |" in sections["§2"]:
        found.setdefault("subscribe", "§2")
    return found


def documented_frame_codes() -> set[str]:
    """The frame codes of 07 §1.3's main table (it stops before the process-start table)."""
    text = DOC.read_text(encoding="utf-8")
    frame_table = text.split("#### 进程启动错误码", 1)[0]
    codes = set(re.findall(r"^\| `([A-Z][A-Z0-9_]*)` \| \d+ \|", frame_table, re.MULTILINE))
    assert codes, "could not parse 07 §1.3"
    return codes


# ---------------------------------------------------------------------------
# src/: the routing table, the connection-level special cases, the publish sites
# ---------------------------------------------------------------------------


def _parse(path: Path) -> ast.Module:
    return ast.parse(path.read_text(encoding="utf-8"))


def routed_methods() -> tuple[str, ...]:
    """Every method `api/gateway.py`'s `dispatch()` routes, in table order (no invented names)."""
    methods: list[str] = []
    for node in ast.walk(_parse(GATEWAY)):
        if not (isinstance(node, ast.FunctionDef) and node.name == "dispatch"):
            continue
        for statement in node.body:
            if not isinstance(statement, ast.If):
                continue
            test = statement.test
            if not (isinstance(test, ast.Compare) and len(test.comparators) == 1):
                continue
            comparator = test.comparators[0]
            if isinstance(comparator, ast.Constant) and isinstance(comparator.value, str):
                methods.append(comparator.value)
    assert methods, "the routing table scan found nothing: the AST shape changed"
    return tuple(methods)


def connection_level_methods() -> tuple[str, ...]:
    """The connection-level methods the gateway special-cases *before* `dispatch()`, in order."""
    wanted = {"SUBSCRIBE_METHOD", "THREAD_SUBSCRIBE_METHOD"}
    found: list[tuple[str, str]] = []
    for node in _parse(GATEWAY).body:
        # Both `X: Final = "…"` and `X = "…"` shapes: a constant may be annotated later.
        name: str | None = None
        value: ast.expr | None = None
        if isinstance(node, ast.AnnAssign) and isinstance(node.target, ast.Name):
            name, value = node.target.id, node.value
        elif isinstance(node, ast.Assign) and len(node.targets) == 1:
            assigned = node.targets[0]
            if isinstance(assigned, ast.Name):
                name, value = assigned.id, node.value
        if name is None or name not in wanted or value is None:
            continue
        assert isinstance(value, ast.Constant) and isinstance(value.value, str), name
        found.append((name, value.value))
    names = [name for name, _ in found]
    assert sorted(names) == sorted(wanted), f"gateway constants missing: {names}"
    return tuple(value for _, value in found)


#: Files whose `publish(<literal>, …)` calls are *forwarders*: the topic is a parameter, so the
#: literal-only scan below cannot see it. `runs.py`'s `_publish`/`_publisher.publish` pair is the
#: `EventPublisher` seam adapter — every caller of it passes a literal (see its call sites).
PUBLISH_FORWARDERS: Final[frozenset[str]] = frozenset({"api/runs.py"})


def publish_call_sites() -> tuple[tuple[str, int, str | None], ...]:
    """Every `publish(...)` / `_publish(...)` call site in `src/`, as `(file, line, topic)`.

    `topic` is the literal first argument, or `None` when the caller forwards a variable. A
    forwarder is only tolerated in :data:`PUBLISH_FORWARDERS`; anywhere else it is unverifiable and
    the guard fails.
    """
    sites: list[tuple[str, int, str | None]] = []
    for path in sorted(SRC.rglob("*.py")):
        if "__pycache__" in path.parts:
            continue
        for node in ast.walk(_parse(path)):
            if not isinstance(node, ast.Call):
                continue
            func = node.func
            if not isinstance(func, ast.Attribute) or func.attr not in ("publish", "_publish"):
                continue
            if not node.args:
                continue
            first = node.args[0]
            topic = first.value if isinstance(first, ast.Constant) else None
            if not isinstance(topic, str):
                topic = None
            if func.attr == "_publish" and topic is None:
                # `Orchestrator._publish(task)` is a *notifier*, not a raw topic call: its name is
                # fixed and `EventHub.publish` inside it is the checked site. Only `_publish` calls
                # whose first argument is a literal topic are topic-bearing call sites.
                continue
            sites.append((str(path.relative_to(SRC)), node.lineno, topic))
    assert sites, "the publish scan found nothing: the AST shape changed"
    return tuple(sites)


def code_literals_in_src() -> dict[str, set[str]]:
    """Storage-level code literals used in `src/` (the same shape `test_rpc_caps_errors` scans).

    Used only for the exemption audit in this slice: a code with **no** literal anywhere in `src/`
    cannot have a producer at all, which is what :data:`NO_PRODUCER` claims for `SCOPE_VIOLATION`.
    """
    pattern = re.compile(r"""["']([A-Z][A-Z0-9_]{3,})["']""")
    found: dict[str, set[str]] = {}
    for path in sorted(SRC.rglob("*.py")):
        if "__pycache__" in path.parts:
            continue
        for match in pattern.finditer(path.read_text(encoding="utf-8")):
            found.setdefault(match.group(1), set()).add(str(path.relative_to(SRC)))
    return found


# ---------------------------------------------------------------------------
# Payload shapes: what `07` freezes, declared per case
# ---------------------------------------------------------------------------


@dataclass(frozen=True)
class Payload:
    """A documented payload shape.

    ``fields`` are the fields the contract says are **always** there; ``optional`` are the ones it
    documents as present only in some states (e.g. `run.errorCode`, `task.startedAt`).
    ``exact`` marks the payloads whose key set the contract freezes ("恰好 N 个字段" / a listed
    field union): an extra key is then a failure, because "the payload grew an accidental key" is
    exactly the client-breaking change those sentences exist to prevent.
    """

    fields: tuple[str, ...]
    optional: tuple[str, ...] = ()
    exact: bool = False
    #: Documented sub-objects / arrays, checked recursively (`entries` → `Array(TREE_ENTRY)`).
    nested: Mapping[str, Shape] = field(default_factory=dict)

    @property
    def allowed(self) -> frozenset[str]:
        return frozenset(self.fields) | frozenset(self.optional)


@dataclass(frozen=True)
class Array:
    """A payload documented as an array of same-shaped objects (``bot[]``, ``branch[]``)."""

    item: Payload


Shape = Payload | Array


def check_shape(shape: Shape, data: object, where: str) -> list[str]:
    """Return the list of shape violations (empty = conformant). Never raises."""
    problems: list[str] = []
    if isinstance(shape, Array):
        if not isinstance(data, list):
            return [f"{where}: data must be an array, got {type(data).__name__}"]
        for index, item in enumerate(data):
            problems.extend(check_shape(shape.item, item, f"{where}[{index}]"))
        return problems
    if not isinstance(data, dict):
        return [f"{where}: data must be an object, got {type(data).__name__}"]
    missing = [name for name in shape.fields if name not in data]
    if missing:
        problems.append(f"{where}: missing documented field(s) {missing}")
    if shape.exact:
        unknown = sorted(set(data) - shape.allowed)
        if unknown:
            problems.append(f"{where}: undocumented field(s) {unknown}")
    for name, nested in shape.nested.items():
        if name in data:
            problems.extend(check_shape(nested, data[name], f"{where}.{name}"))
    return problems


# ---------------------------------------------------------------------------
# Case definitions
# ---------------------------------------------------------------------------


@dataclass(frozen=True)
class Capture:
    """Where one value of a response's ``data`` goes in the world (`save` targets)."""

    #: world key ← dotted path into the response data (`"checkouts.0.path"`, `"run.runId"`).
    key: str
    path: str


@dataclass(frozen=True)
class Case:
    """One *valid* request: the payload shape `07` documents for this method.

    ``setup`` marks the steps that exist to build the world the later cases need. They are still
    conformance cases (a setup step that answers the wrong shape is a bug too) — the flag only
    lets the coverage report count "every method has at least one case" without pretending a
    read-only method had to be written to get there.
    """

    method: str
    params: Mapping[str, object]
    doc: str
    shape: Shape | None = None
    save: tuple[Capture, ...] = ()
    note: str = ""


@dataclass(frozen=True)
class Refusal:
    """One documented *invalid* request and the registered code `07` promises for it."""

    method: str
    params: Mapping[str, object]
    code: str
    doc: str
    note: str = ""


@dataclass(frozen=True)
class Effect:
    """A side effect in the test process (make a commit, write a charter) between two cases."""

    name: str
    run: Callable[[dict[str, object]], None]


Step = Case | Effect


# ---------------------------------------------------------------------------
# The wire: one connection, every frame recorded
# ---------------------------------------------------------------------------


def resolve(value: object, world: Mapping[str, object]) -> object:
    """Substitute ``"$name"`` placeholders (recursively) from the world."""
    if isinstance(value, str):
        if value.startswith("$"):
            key = value[1:]
            # Lenient on purpose: a case whose setup failed still runs, so the *first* failure is
            # the one reported (an assert here would abort the scenario and hide it).
            return world.get(key, f"missing-{key}")
        return value
    if isinstance(value, list):
        return [resolve(item, world) for item in value]
    if isinstance(value, dict):
        return {key: resolve(item, world) for key, item in value.items()}
    return value


def dig(data: object, path: str) -> object:
    """Read a dotted path (`"run.runId"`, `"checkouts.0.path"`) out of a payload."""
    current = data
    for part in path.split("."):
        if isinstance(current, list):
            current = current[int(part)]
        elif isinstance(current, dict):
            assert part in current, f"{path}: {part!r} not in {sorted(current)}"
            current = current[part]
        else:
            raise AssertionError(f"{path}: cannot descend into {type(current).__name__}")
    return current


@dataclass
class Observation:
    """Everything the scenario saw, plus the per-check problem lists the tests assert on."""

    shape: list[str] = field(default_factory=list)
    code: list[str] = field(default_factory=list)
    envelope: list[str] = field(default_factory=list)
    caps: list[str] = field(default_factory=list)
    topic: list[str] = field(default_factory=list)
    replay: list[str] = field(default_factory=list)
    #: codes observed in any frame / payload, by kind
    frame_codes: set[str] = field(default_factory=set)
    payload_codes: set[str] = field(default_factory=set)
    refusal_codes: set[str] = field(default_factory=set)
    #: methods that answered ok:true at least once
    answered: set[str] = field(default_factory=set)
    #: topics a live subscriber received, with the frames it received for each
    events: list[dict[str, object]] = field(default_factory=list)
    #: `thread.events` page for the run thread (the replay half of D04b's contract)
    replay_page: list[dict[str, object]] = field(default_factory=list)
    #: the thread whose events were replayed
    replay_thread: str = ""
    #: refusal code → the methods that answered it (the per-method evidence for the contract)
    refusal_by_method: dict[str, set[str]] = field(default_factory=dict)

    def topics(self) -> set[str]:
        return {str(event.get("topic")) for event in self.events}

    def note_code(self, method: str, code: str) -> None:
        self.refusal_by_method.setdefault(method, set()).add(code)

    def codes_for(self, method: str) -> set[str]:
        return set(self.refusal_by_method.get(method, set()))

    def all_codes(self) -> set[str]:
        """Every registered-code observation: frame errors, payload `errorCode`, refusal codes."""
        return set(self.frame_codes) | set(self.payload_codes) | set(self.refusal_codes)


class Wire:
    """A single real WebSocket connection that records every non-response frame it receives."""

    def __init__(self, ws: Any, observation: Observation) -> None:
        self._ws = ws
        self._observation = observation
        self._counter = 0

    async def call(self, method: str, params: Mapping[str, object]) -> dict[str, object]:
        """Send one request and return its response frame (events are recorded on the way)."""
        from tests.gateway_util import decode_frame

        self._counter += 1
        request_id = f"{method}#{self._counter}"
        await self._ws.send(
            json_dumps({"type": "req", "id": request_id, "method": method, "params": dict(params)})
        )
        while True:
            frame = decode_frame(await self._ws.recv())
            if frame.get("type") == "evt":
                self._observation.events.append(frame)
                continue
            if frame.get("type") == "res" and frame.get("id") == request_id:
                return frame
            # A stale response (an earlier id) is a protocol violation the envelope check owns.
            self._observation.envelope.append(
                f"unexpected frame while waiting for {method}: {sorted(frame)}"
            )

    async def wait_event(
        self, predicate: Callable[[dict[str, object]], bool], *, label: str, timeout: float = 15.0
    ) -> dict[str, object] | None:
        """Read frames until ``predicate`` accepts a captured event (bounded by ``timeout``)."""
        import asyncio

        from tests.gateway_util import decode_frame

        seen = len(self._observation.events)
        loop = asyncio.get_running_loop()
        deadline = loop.time() + timeout
        while loop.time() < deadline:
            for event in self._observation.events[seen:]:
                if predicate(event):
                    return event
            seen = len(self._observation.events)
            try:
                raw = await asyncio.wait_for(
                    self._ws.recv(), timeout=max(0.1, deadline - loop.time())
                )
            except TimeoutError:
                continue
            frame = decode_frame(raw)
            if frame.get("type") == "evt":
                self._observation.events.append(frame)
        self._observation.topic.append(f"{label}: no matching event within {timeout}s")
        return None


def json_dumps(value: object) -> str:
    import json

    return json.dumps(value)


# ---------------------------------------------------------------------------
# Coverage helpers shared by the static checks
# ---------------------------------------------------------------------------


def covered_methods(cases: Iterable[Case], refusals: Iterable[Refusal]) -> set[str]:
    """Methods with at least one *valid* case (a refusal alone is not coverage)."""
    return {case.method for case in cases}


def methods_without_cases(
    routed: Iterable[str], connection: Iterable[str], cases: Iterable[Case]
) -> list[str]:
    """Routed / connection-level methods that no valid case exercises, sorted."""
    covered = {case.method for case in cases}
    return sorted((set(routed) | set(connection)) - covered)
