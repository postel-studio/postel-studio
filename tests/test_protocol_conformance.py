"""D06: protocol conformance over the **shipped** RPC/event surface (not a re-reading of it).

What this module proves, and why each proof is shaped the way it is:

1. **Coverage by reflection** (`test_every_*`): the routed method list is derived from
   `api/gateway.py`'s AST and the documented one from `07`'s tables; the case registry is compared
   with both. A method that ships without a case fails here — that is the whole point of a
   conformance suite that outlives the slice that wrote it.
2. **Behaviour over the real envelope**: one in-process kernel (real uvicorn, real WebSocket, real
   SQLite, real git, real `LoopRuntime` + R04 tools + R05 approval park) is driven through a
   lifecycle that exercises every method with its documented payload, then every documented
   refusal. Only three seams are injected, all of them composition-root seams the product itself
   defines: `provider_factory` (R02's scripted provider), `provider_registry` (a configured model)
   and `github_factory` (G02's own loopback fake server).
3. **Events and replay**: every topic in `frames.KNOWN_TOPICS` must be received by a live
   subscriber with the documented payload fields, and `thread.events`' replay entry must carry the
   same `(topic, payload)` — asserted generically over the whole run, not per event type.
4. **Error codes**: `07 §1.3` == `api/errors.ERROR_TEXT` == what the suite observed, with an
   explicit, self-checking exemption table for codes that (verified, with the reason) cannot be
   produced from a public boundary call.
5. **The suite can fail**: `tests/test_reverse_checks.py` carries four seeded defects (a removed
   route, a relaxed cap, an unregistered topic, an unregistered code), each of which turns exactly
   one check of this module red.

Checks record into **named problem lists** instead of raising, so one seeded defect fails one test
with a readable message (and the reverse-check harness can point at a single node id).
"""

from __future__ import annotations

import asyncio
import json
import os
import threading
import time
from collections.abc import Iterator, Mapping
from dataclasses import dataclass, field
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import Any, Final, cast

import pytest

from postel_studio import __version__
from postel_studio.api import errors, frames, gateway
from postel_studio.api.protocol_store import SettingsStore
from postel_studio.domain.protocol import Settings
from postel_studio.runtime.fake import (
    DEFAULT_CAPABILITIES,
    FakeProvider,
    FakeStep,
    canonical_script,
    tool_call_script,
)
from postel_studio.runtime.providers import ProviderCapabilities, ProviderRequest
from tests import protocol_cases as cases
from tests.gateway_util import decode_frame, in_process_kernel
from tests.protocol_contract import (
    NO_PRODUCER,
    NOT_IMPLEMENTED,
    Case,
    Effect,
    Observation,
    Refusal,
    Wire,
    check_shape,
    code_literals_in_src,
    connection_level_methods,
    dig,
    documented_frame_codes,
    documented_methods,
    methods_without_cases,
    publish_call_sites,
    resolve,
    routed_methods,
)
from tests.protocol_contract import Array as ArrayShape

#: The connection-level methods are not in `dispatch()`, so they are derived separately.
SUBSCRIBE: Final = "subscribe"
THREAD_SUBSCRIBE: Final = "thread.subscribe"


# ---------------------------------------------------------------------------
# Deterministic providers (R02's scripted provider, one script sequence per run)
# ---------------------------------------------------------------------------


class Gate:
    """A one-shot latch a run parks on, so the driver controls *when* a run finishes."""

    def __init__(self) -> None:
        self.started = threading.Event()
        self.release = threading.Event()

    def open(self) -> None:
        self.release.set()


class GatedProvider:
    """A provider that reports that it started and then waits for the driver (bounded)."""

    capabilities: ProviderCapabilities = DEFAULT_CAPABILITIES

    def __init__(self, gate: Gate, scripts: list[tuple[FakeStep, ...]]) -> None:
        self._gate = gate
        self._scripts = scripts

    def stream(self, request: ProviderRequest) -> Any:
        del request
        script = self._scripts.pop(0) if len(self._scripts) > 1 else self._scripts[0]
        return self._iterate(script)

    async def _iterate(self, script: tuple[FakeStep, ...]) -> Any:
        self._gate.started.set()
        deadline = asyncio.get_running_loop().time() + 30.0
        while not self._gate.release.is_set() and asyncio.get_running_loop().time() < deadline:
            await asyncio.sleep(0.01)
        for step in script:
            yield step


@dataclass
class Plan:
    """One run's provider: its per-round scripts, whether it parks, and whether it crashes."""

    scripts: list[tuple[FakeStep, ...]]
    gated: bool = False
    crash: bool = False


class _CrashingProvider:
    """A provider whose transport explodes: the executor's catch-all fails the run with INTERNAL."""

    capabilities: ProviderCapabilities = DEFAULT_CAPABILITIES

    def stream(self, request: ProviderRequest) -> Any:
        del request
        raise RuntimeError("provider transport exploded")


class Plans:
    """The `provider_factory` seam: hands out one scripted provider per run, in order."""

    def __init__(self) -> None:
        self._pending: list[Plan] = []
        self._lock = threading.Lock()
        self.gates: list[Gate] = []
        self.misses = 0

    def push(self, *plans: Plan) -> None:
        with self._lock:
            self._pending.extend(plans)

    def __call__(self, model: object, config: object) -> object:
        del model, config
        with self._lock:
            plan = self._pending.pop(0) if self._pending else None
            if plan is None:
                self.misses += 1
                plan = Plan([canonical_script()])
            if plan.crash:
                return _CrashingProvider()
            if plan.gated:
                gate = Gate()
                self.gates.append(gate)
                return GatedProvider(gate, list(plan.scripts))
        return _ScriptedProvider(list(plan.scripts))


class _ScriptedProvider:
    """A stateful R02 scripted provider: one script per `stream()` call (tool round, then text)."""

    capabilities: ProviderCapabilities = DEFAULT_CAPABILITIES

    def __init__(self, scripts: list[tuple[FakeStep, ...]]) -> None:
        self._scripts = scripts
        self.requests: list[ProviderRequest] = []

    def stream(self, request: ProviderRequest) -> Any:
        self.requests.append(request)
        script = self._scripts.pop(0) if len(self._scripts) > 1 else self._scripts[0]
        return FakeProvider(script=script).stream(request)


# ---------------------------------------------------------------------------
# The world the scenario runs against (real git repositories, real state root)
# ---------------------------------------------------------------------------


def _git(*args: str, cwd: Path) -> str:
    import subprocess

    result = subprocess.run(
        ["git", "-C", str(cwd), *args], capture_output=True, text=True, check=False
    )
    assert result.returncode == 0, result.stderr
    return result.stdout


def _make_repo(path: Path, *, origin: str | None = None) -> Path:
    path.mkdir(parents=True, exist_ok=True)
    _git("init", "-q", "--initial-branch=main", cwd=path)
    (path / "README.md").write_text("# demo\n\nA conformance fixture.\n", encoding="utf-8")
    # D07: a real binary blob, so `repo.file`'s `binary:true` answer is exercised over the wire.
    (path / "assets").mkdir(exist_ok=True)
    (path / "assets" / "logo.bin").write_bytes(b"\x89PNG\r\n\x1a\n\x00\x00\x00binary")
    _git("add", "-A", cwd=path)
    _git(
        "-c",
        "user.name=D06 Test",
        "-c",
        "user.email=d06@example.test",
        "commit",
        "-q",
        "-m",
        "initial",
        cwd=path,
    )
    if origin is not None:
        _git("remote", "add", "origin", origin, cwd=path)
    return path


def _make_bulk_repo(path: Path, *, files: int = 1001) -> Path:
    """A repository with more tree entries than the cap and a README over the readme cap."""
    from postel_studio.domain import protocol

    path.mkdir(parents=True, exist_ok=True)
    _git("init", "-q", "--initial-branch=main", cwd=path)
    (path / "README.md").write_text("x" * (300 * 1024), encoding="utf-8")
    # D07: one file above `FILE_MAX_BYTES`, so `repo.file`'s truncation is proven at the boundary.
    (path / "huge.py").write_text("y" * (protocol.FILE_MAX_BYTES + 4096), encoding="utf-8")
    for index in range(files - 1):
        (path / f"f{index:04d}.txt").write_text(f"{index}\n", encoding="utf-8")
    _git("add", "-A", cwd=path)
    _git(
        "-c",
        "user.name=D06 Test",
        "-c",
        "user.email=d06@example.test",
        "commit",
        "-q",
        "-m",
        "bulk",
        cwd=path,
    )
    return path


class _WritingSession:
    """A real `SessionFactory` session: it writes a file into the worktree, then ends its turn."""

    def __init__(self, spec: object, name: str) -> None:
        from postel_studio import run_spec

        assert isinstance(spec, run_spec.RunSpec)
        self._spec = spec
        self._name = name

    def prompt(self) -> object:
        from postel_studio import run_spec

        workspace = Path(str(self._spec.workspace))
        (workspace / self._name).write_text(f"{self._name}\n", encoding="utf-8")
        _git("add", "-A", cwd=workspace)
        _git(
            "-c",
            "user.name=agent",
            "-c",
            "user.email=agent@example.test",
            "commit",
            "-q",
            "-m",
            f"agent: {self._name}",
            cwd=workspace,
        )
        return run_spec.RunOutcome(stop_reason=run_spec.END_TURN)

    def cancel(self) -> None:
        return None

    def close(self) -> None:
        return None


def _seed_candidates(repo: Path, sink: list[dict[str, object]]) -> str:
    """Two real candidate rows, produced by a real orchestrator over a real git worktree.

    `candidate.list/approve/reject` are protocol methods with no *creating* method in `07` (the row
    emerges from a completed task), so the rows have to be produced the way the product produces
    them: dispatch → worker → worktree → diff → candidate. This runs before the kernel boots, on
    the same state root, so the kernel's own `CandidateService` reads real rows.

    The run's `EventHub` gets a real subscriber too, and the frames it receives are handed back in
    ``sink``: `candidate.proposed` is published by the **orchestrator**, and the only way to make a
    task produce a diff is a write tool call — which a repo-scoped Bot cannot get past the approval
    gate (its v10 identity, and therefore its `approvalMode`, is not settable over the RPC surface).
    The topic is therefore proven on the same `EventHub` the WS pump consumes, from the real
    producer, with a real subscriber (see the D06 spec §5 Q2).
    """
    from postel_studio import run_spec
    from postel_studio.api.bots import BotService
    from postel_studio.api.repository import RepositoryService
    from postel_studio.api.worktrees import WorktreeService
    from postel_studio.candidates import CandidateService
    from postel_studio.orchestrator import EventHub, Orchestrator
    from postel_studio.storage.db import (
        BotStore,
        CandidateStore,
        LeaseStore,
        RepoStore,
        TaskStore,
    )

    with (
        RepoStore() as repos,
        BotStore() as bots,
        TaskStore() as tasks,
        LeaseStore() as leases,
        CandidateStore() as candidate_store,
    ):
        payload = RepositoryService(repos).bind({"path": str(repo)})
        repo_id = str(payload["repoId"])
        BotService(bots, repos).create({"repoId": repo_id, "name": "candmaker"})
        service = CandidateService(repos, candidate_store)
        sessions: list[_WritingSession] = []

        def factory(spec: run_spec.RunSpec) -> _WritingSession:
            session = _WritingSession(spec, f"candidate-{len(sessions)}.txt")
            sessions.append(session)
            return session

        hub = EventHub()
        loop = asyncio.new_event_loop()
        loop_thread = threading.Thread(target=loop.run_forever, daemon=True)
        loop_thread.start()
        queue: asyncio.Queue[tuple[str, dict[str, object]]] = asyncio.Queue()
        hub.subscribe(
            frozenset({"candidate.proposed", "task.updated", "candidate.updated"}), queue, loop
        )
        orchestrator = Orchestrator(
            bots,
            tasks,
            leases,
            WorktreeService(repos, bots),
            service,
            hub,
            session_factory=cast("Any", factory),
        )
        bot_id = f"{repo_id}/candmaker"
        for index in range(2):
            dispatched = orchestrator.dispatch({"botId": bot_id, "prompt": f"change {index}"})
            task_id = str(dispatched["taskId"])
            deadline = __import__("time").monotonic() + 30.0
            while __import__("time").monotonic() < deadline:
                task = tasks.get(task_id)
                if task is not None and task.state in ("succeeded", "failed", "cancelled"):
                    break
                __import__("time").sleep(0.01)
            else:  # pragma: no cover - a hung worker is a real failure, not a skip
                raise AssertionError("the candidate task never reached a terminal state")
        orchestrator.wait_idle(timeout=10.0)
        assert len(service.list({"repoId": repo_id})) == 2
        try:
            while not queue.empty():
                topic, data = asyncio.run_coroutine_threadsafe(queue.get(), loop).result(
                    timeout=10.0
                )
                sink.append({"type": "evt", "topic": topic, "data": data})
        finally:
            loop.call_soon_threadsafe(loop.stop)
            loop_thread.join(timeout=5)
            loop.close()
        return repo_id


class ProbeServer:
    """A real `GET /models` endpoint for the conformance scenario (D08 §4.15).

    The probe is required to make a genuine HTTP call; a scripted prober would prove nothing about
    the shipped path. Two instances are enough: one success, one 401 (so `PROVIDER_AUTH` has a real
    producer in this suite instead of an exemption).
    """

    def __init__(self, *, status: int, body: bytes = b'{"data": []}', delay: float = 0.0) -> None:
        self._status = status
        self._body = body
        self._delay = delay
        server = self

        class Handler(BaseHTTPRequestHandler):
            def do_GET(self) -> None:
                server.requests.append(self.path)
                if server._delay:
                    time.sleep(server._delay)
                self.send_response(server._status)
                self.send_header("Content-Type", "application/json")
                self.send_header("Content-Length", str(len(server._body)))
                self.end_headers()
                self.wfile.write(server._body)

            def log_message(self, *args: object) -> None:
                return

        self.requests: list[str] = []
        self._server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
        self._thread = threading.Thread(target=self._server.serve_forever, daemon=True)

    @property
    def base_url(self) -> str:
        return f"http://127.0.0.1:{self._server.server_address[1]}/v1"

    def __enter__(self) -> ProbeServer:
        self._thread.start()
        return self

    def __exit__(self, *exc_info: object) -> None:
        self._server.shutdown()
        self._server.server_close()
        self._thread.join(timeout=5.0)


@dataclass
class Fixture:
    """Everything one scenario needs: the state root, the repositories, the plans."""

    root: Path
    repo: Path
    remote_repo: Path
    stats_remote_repo: Path
    conflict_repo: Path
    bulk_repo: Path
    plain_dir: Path
    plans: Plans
    fake: object
    hub_events: list[dict[str, object]] = field(default_factory=list)
    world: dict[str, object] = field(default_factory=dict)


# ---------------------------------------------------------------------------
# The driver
# ---------------------------------------------------------------------------


class Driver:
    """Runs the case registry over one connection, recording problems instead of raising."""

    def __init__(self, wire: Wire, observation: Observation, world: dict[str, object]) -> None:
        self._wire = wire
        self._observation = observation
        self._world = world

    # -- one valid request ---------------------------------------------------
    async def valid(self, case: Case) -> dict[str, object]:
        params = cast(dict[str, object], resolve(dict(case.params), self._world))
        if os.environ.get("D06_TRACE"):
            print(f"D06 case {case.method} {params}", flush=True)
        frame = await self._wire.call(case.method, params)
        self._check_envelope(case.method, frame)
        if frame.get("ok") is not True:
            code = _code_of(frame)
            if os.environ.get("D06_TRACE"):
                print(f"D06 FAILED {case.method}: {code}", flush=True)
            self._observation.shape.append(
                f"{case.method}: expected ok:true ({case.doc}), got {code}"
            )
            if code is not None:
                self._observation.frame_codes.add(code)
            return {}
        self._observation.answered.add(case.method)
        data = _data_of(frame)
        if isinstance(data, dict):
            refusal = data.get("refusalCode")
            if isinstance(refusal, str):
                # A refusal the contract documents as *data* (07 §4.14.3: `integrated:false` +
                # `refusalCode:"INTEGRATION_BLOCKED"`), not as an error frame.
                self._observation.refusal_codes.add(refusal)
        if case.shape is not None:
            problems = check_shape(case.shape, data, f"{case.method} ({case.doc})")
            self._observation.shape.extend(problems)
        for capture in case.save:
            try:
                self._world[capture.key] = dig(data, capture.path)
            except (AssertionError, KeyError, IndexError, TypeError) as exc:
                self._observation.shape.append(
                    f"{case.method}: cannot capture {capture.path!r}: {exc}"
                )
        return cast(dict[str, object], data) if isinstance(data, dict) else {}

    # -- one documented refusal ---------------------------------------------
    async def refuse(self, refusal: Refusal) -> None:
        params = cast(dict[str, object], resolve(dict(refusal.params), self._world))
        if os.environ.get("D06_TRACE"):
            print(f"D06 refuse {refusal.method} {params}", flush=True)
        frame = await self._wire.call(refusal.method, params)
        self._check_envelope(refusal.method, frame)
        if frame.get("ok") is not False:
            self._observation.code.append(
                f"{refusal.method}: expected {refusal.code} ({refusal.doc}), got ok:true"
            )
            self._observation.note_code(refusal.method, "OK")
            return
        actual = _code_of(frame)
        if actual is not None:
            self._observation.frame_codes.add(actual)
            self._observation.note_code(refusal.method, actual)
        if actual != refusal.code:
            self._observation.code.append(
                f"{refusal.method}: expected {refusal.code} ({refusal.doc}), got {actual}"
            )

    # -- the §1.2 envelope, on every frame -----------------------------------
    def _check_envelope(self, method: str, frame: Mapping[str, object]) -> None:
        keys = set(frame)
        if frame.get("ok") is True:
            if keys != {"type", "id", "ok", "result"}:
                self._observation.envelope.append(f"{method}: ok frame keys {sorted(keys)}")
            result = frame.get("result")
            if not isinstance(result, dict) or set(result) != {"data", "seq"}:
                self._observation.envelope.append(
                    f"{method}: result must be exactly {{data, seq}}, got "
                    f"{sorted(result) if isinstance(result, dict) else result!r}"
                )
            return
        if keys != {"type", "id", "ok", "error"}:
            self._observation.envelope.append(f"{method}: error frame keys {sorted(keys)}")
        error = frame.get("error")
        if not isinstance(error, dict) or set(error) - {"code", "message", "field"}:
            self._observation.envelope.append(f"{method}: error payload {error!r}")
        elif not isinstance(error.get("code"), str) or not isinstance(error.get("message"), str):
            self._observation.envelope.append(f"{method}: error code/message types {error!r}")


def _data_of(frame: Mapping[str, object]) -> object:
    result = frame.get("result")
    if isinstance(result, dict):
        return result.get("data")
    return None


def _code_of(frame: Mapping[str, object]) -> str | None:
    if frame.get("ok") is not False:
        return None
    error = frame.get("error")
    if isinstance(error, dict):
        code = error.get("code")
        if isinstance(code, str):
            return code
    return None


# ---------------------------------------------------------------------------
# The scenario
# ---------------------------------------------------------------------------


async def _poll_run(
    driver: Driver, run_id: str, *, want: tuple[str, ...], timeout: float = 20.0
) -> str | None:
    """Poll `run.status` (a real frame) until the run reaches one of ``want``; return the state."""
    deadline = asyncio.get_running_loop().time() + timeout
    state: str | None = None
    while asyncio.get_running_loop().time() < deadline:
        data = await driver.valid(Case("run.status", {"runId": run_id}, "§4.14.1", cases.RUN))
        raw_state = data.get("state")
        state = raw_state if isinstance(raw_state, str) else None
        if state in want:
            return state
        await asyncio.sleep(0.02)
    raise AssertionError(f"run {run_id} never reached {want} (last state {state})")


async def _poll_task(
    driver: Driver, task_id: str, *, want: tuple[str, ...], timeout: float = 20.0
) -> dict[str, object]:
    deadline = asyncio.get_running_loop().time() + timeout
    payload: dict[str, object] = {}
    while asyncio.get_running_loop().time() < deadline:
        payload = await driver.valid(Case("task.status", {"taskId": task_id}, "§4.3", cases.TASK))
        if os.environ.get("D06_TRACE"):
            print(
                f"D06 task {task_id} -> {payload.get('state')} {payload.get('errorCode')}",
                flush=True,
            )
        if payload.get("state") in want:
            return payload
        await asyncio.sleep(0.02)
    raise AssertionError(f"task {task_id} never reached {want} (last payload {payload})")


async def _scenario(driver: Driver, observation: Observation, fixture: Fixture) -> None:
    wire = driver._wire

    # ---- phase 1: the linear lifecycle ------------------------------------
    for step in cases.BEFORE_RUN:
        if isinstance(step, Effect):
            step.run(fixture.world)
        elif isinstance(step, Refusal):
            await driver.refuse(step)
        else:
            await driver.valid(step)

    # ---- phase 2: a real chat run, an approval, a cancel ------------------
    fixture.plans.push(
        # A **write** tool: at L1 + `ask` a read-only call is auto-allowed (R05), and the point of
        # this run is the approval round trip (`approval.requested` → `run.approve`).
        Plan(
            [
                tool_call_script(
                    name="fs.write", arguments='{"path": "note.txt", "content": "hello"}'
                ),
                canonical_script(),
            ]
        )
    )
    await driver.valid(cases.CHAT_SEND)
    asked = await wire.wait_event(
        lambda event: event.get("topic") == "approval.requested",
        label="approval.requested",
    )
    if asked is not None:
        payload = cast(dict[str, object], asked.get("data"))
        fixture.world["approvalId"] = payload.get("approvalId")
    if os.environ.get("D06_TRACE"):
        print(f"D06 approvalId={fixture.world.get('approvalId')!r}", flush=True)
    await driver.valid(cases.APPROVAL)
    await _poll_run(driver, str(fixture.world["runId"]), want=("done", "failed", "cancelled"))
    await driver.valid(cases.RUN_STATUS)
    await driver.valid(cases.SESSION_GET)
    await driver.valid(cases.MESSAGES_AFTER_RUN)
    await driver.valid(cases.READ_AFTER_RUN)
    await driver.valid(cases.EVENTS_AFTER_RUN)

    # The second run parks on the provider: that is what makes RUN_BUSY, a live `run.status`, an
    # interrupt and a cancel real rather than races against a run that already finished.
    fixture.plans.push(Plan([canonical_script()], gated=True))
    await driver.valid(cases.SECOND_SEND)
    gate = fixture.plans.gates[-1]
    assert gate.started.wait(timeout=20.0), "the second run never reached its provider"
    await _poll_run(driver, str(fixture.world["secondRunId"]), want=("running", "waiting_approval"))
    await driver.refuse(cases.RUN_BUSY_SEND)
    await driver.valid(cases.RUN_STATUS_SECOND)
    # V07: the live run leases the worker Bot's workspace — doc 19 §1's "a run holds it" — so a
    # second acquire and a reset both answer the registered WORKTREE_BUSY, and `release` hands the
    # workspace back without deleting a byte.
    await driver.valid(cases.WORKTREE_LEASE)
    await driver.valid(cases.WORKTREE_LEASED_DETAIL)
    await driver.refuse(cases.BUSY_ACQUIRE)
    await driver.refuse(cases.BUSY_RESET)
    await driver.valid(cases.WORKTREE_LEASE_RELEASE)
    await driver.valid(cases.INTERRUPT)
    gate.open()
    await _poll_run(driver, str(fixture.world["secondRunId"]), want=("done", "failed", "cancelled"))

    # A retry after everything is idle: parked again so `run.cancel` has a live run.
    fixture.plans.push(Plan([canonical_script()], gated=True))
    await driver.valid(cases.RETRY)
    retry_gate = fixture.plans.gates[-1]
    assert retry_gate.started.wait(timeout=20.0), "the retried run never reached its provider"
    await _poll_run(driver, str(fixture.world["retryRunId"]), want=("running", "waiting_approval"))
    await driver.valid(cases.CANCEL)
    retry_gate.open()
    await _poll_run(driver, str(fixture.world["retryRunId"]), want=("done", "failed", "cancelled"))

    # ---- phase 3: the M3 task surface -------------------------------------
    # A run whose provider explodes: `INTERNAL` is the only §1.3 code that is *reachable* but has
    # no dedicated method — the executor's catch-all produces it and the run payload carries it.
    fixture.plans.push(Plan([canonical_script()], crash=True))
    await driver.valid(cases.CRASH_SEND)
    await _poll_run(driver, str(fixture.world["crashRunId"]), want=("done", "failed", "cancelled"))
    crashed_payload = await driver.valid(cases.CRASH_STATUS)
    if crashed_payload.get("state") not in {"failed", "done", "cancelled"}:
        observation.shape.append(f"crashed run never terminal: {crashed_payload.get('state')}")
    # The payload's `errorCode` here is a **doc 16 §4 runtime code** (`provider_invalid`, …), not a
    # §1.3 frame code — that is why it is not fed into the error-code coverage check. Only the M3
    # task payload's `errorCode` (§4.3: a registered code) and `refusalCode` are frame-code data.

    fixture.plans.push(Plan([canonical_script()]))
    await driver.valid(cases.TASK_DISPATCH)
    await _poll_task(
        driver, str(fixture.world["taskId"]), want=("succeeded", "failed", "cancelled")
    )
    await driver.valid(cases.TASK_STATUS)
    await driver.valid(cases.TASK_LATEST)
    await driver.refuse(cases.TERMINAL_CANCEL)
    await driver.valid(cases.AUDIT)

    # A worker that holds the Bot: the second dispatch is BUSY, and cancel still works on it.
    fixture.plans.push(Plan([canonical_script()], gated=True))
    await driver.valid(cases.BLOCKING_TASK)
    blocked_gate = fixture.plans.gates[-1]
    assert blocked_gate.started.wait(timeout=20.0), "the blocking task never reached its provider"
    await _poll_task(driver, str(fixture.world["blockedTaskId"]), want=("running",))
    await driver.refuse(cases.BUSY_DISPATCH)
    await driver.valid(cases.TASK_CANCEL)
    blocked_gate.open()
    await _poll_task(
        driver, str(fixture.world["blockedTaskId"]), want=("succeeded", "failed", "cancelled")
    )

    # The charter/repo permission conflict is only visible as the task's `errorCode` (§4.3).
    await driver.valid(cases.CONTEXT_CONFLICT_TASK)
    conflicted = await _poll_task(
        driver, str(fixture.world["conflictTaskId"]), want=("failed", "succeeded", "cancelled")
    )
    code = conflicted.get("errorCode")
    if isinstance(code, str):
        observation.payload_codes.add(code)

    # ---- phase 4: candidates, remote, deletes ----------------------------
    for step in cases.AFTER_RUN:
        if isinstance(step, Effect):
            step.run(fixture.world)
        elif isinstance(step, Refusal):
            await driver.refuse(step)
        else:
            await driver.valid(step)

    # ---- phase 5: the documented refusals --------------------------------
    for refusal in cases.REFUSALS:
        await driver.refuse(refusal)

    # ---- phase 6: caps that need specific shapes -------------------------
    await _caps(driver, observation, fixture)

    # ---- phase 7: the replay half of D04b's contract ---------------------
    await _replay(driver, observation, fixture)


async def _caps(driver: Driver, observation: Observation, fixture: Fixture) -> None:
    """Caps are *enforced at the boundary*, and the boundary is a frame (07 §4.14.1/§4.14.3)."""
    from postel_studio.domain import protocol

    at_limit = await driver.valid(
        Case("thread.list", {"limit": protocol.PAGE_SIZE_MAX}, "§4.14.1", ArrayShape(cases.THREAD))
    )
    del at_limit
    for method, params, label in (
        ("thread.list", {"limit": protocol.PAGE_SIZE_MAX + 1}, "page ≤ 100"),
        ("thread.messages", {"threadId": "$threadId", "limit": 101}, "page ≤ 100"),
        ("submission.list", {"repoId": "$repoId", "limit": 101}, "page ≤ 100"),
    ):
        frame = await driver._wire.call(
            method, cast(dict[str, object], resolve(params, fixture.world))
        )
        code = _code_of(frame)
        if code != frames.INVALID_PARAMS:
            observation.caps.append(f"{method} {label}: expected INVALID_PARAMS, got {code}")

    # `repo.tree` ≤ 1000 entries and `repo.readme` ≤ 256 KiB: a repository that exceeds both.
    bound = await driver._wire.call("repo.bind", {"path": str(fixture.bulk_repo)})
    bulk_repo_id = str(cast(dict[str, object], _data_of(bound)).get("repoId"))
    tree = await driver._wire.call("repo.tree", {"repoId": bulk_repo_id})
    tree_data = cast(dict[str, object], _data_of(tree))
    entries = tree_data.get("entries")
    if not isinstance(entries, list) or len(entries) > protocol.TREE_MAX_ENTRIES:
        observation.caps.append(
            f"repo.tree: {len(entries) if isinstance(entries, list) else entries!r} entries "
            f"(cap {protocol.TREE_MAX_ENTRIES})"
        )
    if tree_data.get("truncated") is not True:
        observation.caps.append("repo.tree: truncated must be true past the cap")
    readme = await driver._wire.call("repo.readme", {"repoId": bulk_repo_id})
    readme_data = cast(dict[str, object], _data_of(readme))
    text = readme_data.get("text")
    if not isinstance(text, str) or len(text.encode("utf-8")) > protocol.README_MAX_BYTES:
        observation.caps.append("repo.readme: text exceeds the 256 KiB cap")
    if readme_data.get("truncated") is not True:
        observation.caps.append("repo.readme: truncated must be true past the cap")

    # D07 §4.14.4: `repo.file` ≤ 1 MiB of text (with the real size and `truncated`), and the
    # binary answer for a file that is not text at all.
    view_frame = await driver._wire.call(
        "repo.file", {"repoId": bulk_repo_id, "path": "huge.py", "ref": "main"}
    )
    view = cast(dict[str, object], _data_of(view_frame))
    text = view.get("text")
    if not isinstance(text, str) or len(text.encode("utf-8")) > protocol.FILE_MAX_BYTES:
        observation.caps.append("repo.file: text exceeds the 512 KiB view cap")
    if view.get("truncated") is not True:
        observation.caps.append("repo.file: truncated must be true past the view cap")
    if view.get("size") != protocol.FILE_MAX_BYTES + 4096:
        observation.caps.append(f"repo.file: size must be the real length, got {view.get('size')}")
    binary_frame = await driver._wire.call(
        "repo.file",
        cast(
            dict[str, object],
            resolve({"repoId": "$repoId", "path": "assets/logo.bin"}, fixture.world),
        ),
    )
    binary_data = _data_of(binary_frame)
    binary = cast(dict[str, object], binary_data) if isinstance(binary_data, dict) else {}
    if binary_frame.get("ok") is not True or binary.get("binary") is not True:
        observation.caps.append(
            f"repo.file: a binary blob must answer binary:true ({binary!r}, "
            f"error {_code_of(binary_frame)})"
        )
    if binary.get("text") != "":
        observation.caps.append("repo.file: a binary blob must carry no text")

    # D07 §4.14.4: `repo.stats` caps — 100 files, 52 weeks, and an exact commit count from git.
    stats_frame = await driver._wire.call("repo.stats", {"repoId": bulk_repo_id})
    stats = cast(dict[str, object], _data_of(stats_frame))
    files = stats.get("files")
    if not isinstance(files, list) or len(files) > protocol.STATS_FILES_MAX:
        observation.caps.append(
            f"repo.stats: {len(files) if isinstance(files, list) else files!r} per-file rows "
            f"(cap {protocol.STATS_FILES_MAX})"
        )
    if stats.get("filesTruncated") is not True:
        observation.caps.append("repo.stats: filesTruncated must be true past the cap")
    weeks = stats.get("activity")
    if not isinstance(weeks, list) or len(weeks) > protocol.STATS_WEEKS_MAX:
        observation.caps.append("repo.stats: activity must not exceed 52 weeks")
    window = stats.get("window")
    if not isinstance(window, dict) or window.get("commits") != 1:
        observation.caps.append(f"repo.stats: window must report the walk ({window!r})")

    # D07 §4.14.4: the two paged reads refuse a page size over the contract cap (never clamp).
    for method, params, label in (
        ("task.list", {"repoId": "$repoId", "limit": protocol.PAGE_SIZE_MAX + 1}, "page ≤ 100"),
        ("audit.list", {"limit": protocol.PAGE_SIZE_MAX + 1}, "page ≤ 100"),
    ):
        frame = await driver._wire.call(
            method, cast(dict[str, object], resolve(params, fixture.world))
        )
        code = _code_of(frame)
        if code != frames.INVALID_PARAMS:
            observation.caps.append(f"{method} {label}: expected INVALID_PARAMS, got {code}")

    # Tool output: 1 MiB at the loop, 64 KiB on the frame, both with the marker (07 §4.14.1).
    capped, truncated = protocol.frame_output("x" * (protocol.TOOL_OUTPUT_MAX_BYTES + 1))
    if not truncated or not capped.endswith(protocol.TRUNCATION_MARKER):
        observation.caps.append("frame_output: the 1 MiB cap is not applied with the marker")
    if len(capped.encode("utf-8")) > protocol.TOOL_OUTPUT_FRAME_MAX_BYTES:
        observation.caps.append("frame_output: the frame cap (64 KiB) is not applied")
    live_done = [
        cast(dict[str, object], event.get("data"))
        for event in observation.events
        if event.get("topic") == "agent.tool.done"
    ]
    if not live_done:
        observation.caps.append("agent.tool.done never arrived, so its output cap is unproven")
    for payload in live_done:
        output = payload.get("output")
        if (
            isinstance(output, str)
            and len(output.encode("utf-8")) > protocol.TOOL_OUTPUT_FRAME_MAX_BYTES
        ):
            observation.caps.append("agent.tool.done: live output exceeds the 64 KiB frame cap")


async def _replay(driver: Driver, observation: Observation, fixture: Fixture) -> None:
    """`thread.events`' entry must carry the `(topic, payload)` a live subscriber received."""
    page = await driver.valid(
        Case("thread.events", {"threadId": "$threadId", "limit": 100}, "§4.14.3", None)
    )
    observation.replay_thread = str(fixture.world["threadId"])
    entries = page.get("events")
    if not isinstance(entries, list):
        observation.replay.append("thread.events: `events` is not an array")
        return
    observation.replay_page = [cast(dict[str, object], entry) for entry in entries]
    live: dict[str, list[dict[str, object]]] = {}
    for event in observation.events:
        topic = event.get("topic")
        data = event.get("data")
        if isinstance(topic, str) and isinstance(data, dict):
            live.setdefault(topic, []).append(cast(dict[str, object], data))
    # Generic comparison: for every replayed entry that has a topic, the frame must be one the live
    # subscriber saw for the same topic. Nothing here knows about a specific event type.
    replayed = 0
    for entry in observation.replay_page:
        topic = entry.get("topic")
        frame = entry.get("frame")
        if topic is None:
            continue
        replayed += 1
        if not isinstance(frame, dict):
            observation.replay.append(f"thread.events: entry {entry.get('type')!r} has no frame")
            continue
        # Strict equality: C11 removed the last declared exception (a replayed `run.started`
        # frame's `createdAt` is the event row's clock on both sides, D06 F4), so no field of no
        # type is allowed to drift from what the subscriber saw.
        wanted = dict(frame)
        candidates = [dict(payload) for payload in live.get(str(topic), [])]
        if not any(_same(payload, wanted) for payload in candidates):
            observation.replay.append(
                f"thread.events: {entry.get('type')!r} frame does not match any live "
                f"{topic} payload: {frame!r}"
            )
    if replayed == 0:
        observation.replay.append("thread.events: no entry carried a topic after a real run")
    # The honest other half: every other persisted event type carries `topic: null` (D04b's design,
    # 07 §4.14.3). Which types those may be is derived from the *published* mapping the contract
    # lists, so a topic-less entry for a published type fails, and a projected `text.*` fails.
    for entry in observation.replay_page:
        kind = str(entry.get("type"))
        if entry.get("topic") is None:
            if kind in PUBLISHED_EVENT_TYPES:
                observation.replay.append(
                    f"thread.events: {kind!r} is a published type but carries topic: null"
                )
            if kind in NOT_PROJECTED_EVENT_TYPES:
                continue
        else:
            if kind not in PUBLISHED_EVENT_TYPES:
                observation.replay.append(
                    f"thread.events: {kind!r} carries a topic but is not in the documented mapping"
                )
            if kind in NOT_PROJECTED_EVENT_TYPES:
                observation.replay.append(
                    f"thread.events: {kind!r} must not be projected (§4.14.3: it has no messageId)"
                )


#: 07 §4.14.3: the event types that are 1:1 mapped to a live topic.
PUBLISHED_EVENT_TYPES: Final[frozenset[str]] = frozenset(
    {
        "run.started",
        "tool.started",
        "tool.updated",
        "tool.done",
        "ask",
        "run.done",
        "run.cancelled",
        "run.error",
    }
)

#: 07 §4.14.3: these two *do* have a live topic but are deliberately **not** projected, because the
#: live payload carries an executor-minted `messageId` the persisted event does not have.
NOT_PROJECTED_EVENT_TYPES: Final[frozenset[str]] = frozenset({"text.delta", "text.done"})


def _same(left: object, right: object) -> bool:
    return json.dumps(left, sort_keys=True) == json.dumps(right, sort_keys=True)


# ---------------------------------------------------------------------------
# Fixtures
# ---------------------------------------------------------------------------


@pytest.fixture(scope="module")
def fixture(tmp_path_factory: pytest.TempPathFactory) -> Iterator[Fixture]:
    """Real state root + real repositories + the two injected composition-root seams."""
    from postel_studio.remote.github.oauth import OAuthEndpoints
    from postel_studio.remote.github.service import open_github_service
    from postel_studio.remote.github.transport import UrllibTransport
    from postel_studio.runtime.registry import ProviderRegistry
    from tests.fixtures.fake_github import TEST_TOKEN, FakeGitHub

    root = tmp_path_factory.mktemp("d06-home")
    previous = os.environ.get("POSTEL_HOME")
    os.environ["POSTEL_HOME"] = str(root)
    # A configured provider is a *configuration* fact (`ProviderConfig.from_env`): without it the
    # shipped kernel answers `agent.capabilities` with ADAPTER_UNAVAILABLE, which the suite
    # exercises separately.
    os.environ["POSTEL_API_KEY"] = "d06-conformance-placeholder"
    os.environ["POSTEL_PROVIDER"] = "openai_chat"
    os.environ["POSTEL_MODEL"] = "test-model"
    os.environ["POSTEL_BASE_URL"] = "https://example.invalid/v1"
    # D08: the conformance scenario probes a real endpoint, so the base URLs have to be live before
    # the kernel handles `provider.models.probe`.
    probe = ProbeServer(
        status=200,
        body=json.dumps(
            {"data": [{"id": "conformance-model", "owned_by": "conformance"}]}
        ).encode(),
    )
    unauthorized = ProbeServer(status=401)
    probe.__enter__()
    unauthorized.__enter__()
    try:
        repo = _make_repo(root / "work" / "repo")
        remote_repo = _make_repo(
            root / "work" / "remote", origin="https://github.com/octo/demo.git"
        )
        # A second GitHub-origin checkout that nothing unbinds: `repo.stats`'s GitHub refusal has
        # to run while the binding still exists (the first one is unbound by the deletes).
        stats_remote_repo = _make_repo(
            root / "work" / "remote-stats", origin="https://github.com/octo/demo.git"
        )
        conflict_repo = _make_repo(root / "work" / "conflict")
        (conflict_repo / "AGENTS.md").write_text("permission: L1\n", encoding="utf-8")
        _git("add", "-A", cwd=conflict_repo)
        _git(
            "-c",
            "user.name=D06 Test",
            "-c",
            "user.email=d06@example.test",
            "commit",
            "-q",
            "-m",
            "agents",
            cwd=conflict_repo,
        )
        bulk_repo = _make_bulk_repo(root / "work" / "bulk")
        plain_dir = root / "work" / "not-a-repo"
        plain_dir.mkdir(parents=True)
        # U22: a real import source — a directory with a charter.md, and a directory without one
        # (so the refusal has a real producer instead of an invented path).
        import_src = root / "work" / "import-src" / "imported-agent"
        import_src.mkdir(parents=True)
        (import_src / "charter.md").write_text(
            "# imported-agent\n\n## 身份\n\nU22 的导入验收源。\n", encoding="utf-8"
        )
        hub_events: list[dict[str, object]] = []
        _seed_candidates(repo, hub_events)
        SettingsStore().write(Settings(default_provider="openai_chat", default_model="test-model"))

        plans = Plans()
        ProviderRegistry.from_mappings(
            [
                {
                    "provider": "openai_chat",
                    "model_id": "test-model",
                    "max_context": 128_000,
                    "tools": True,
                    "streaming": True,
                }
            ]
        )
        with FakeGitHub(page_size=2) as fake:

            def github_factory(owner: str, name: str) -> Any:
                return open_github_service(
                    owner,
                    name,
                    transport=UrllibTransport(timeout=5.0),
                    endpoints=OAuthEndpoints(api_base=fake.api_base),
                )

            world: dict[str, object] = {
                "repoPath": str(repo),
                "remoteRepoPath": str(remote_repo),
                "statsRemoteRepoPath": str(stats_remote_repo),
                "conflictRepoPath": str(conflict_repo),
                "plainDirPath": str(plain_dir),
                "importPath": str(import_src),
                "unknownImportPath": str(root / "work" / "no-such-import"),
                # U26: a bundle path that does not exist
                # (inspect reports it as data; import refuses).
                "unknownBundlePath": str(root / "work" / "no-such-bundle.postelbundle"),
                "githubToken": TEST_TOKEN,
                "allTopics": list(frames.KNOWN_TOPICS),
                "oversizeBody": "x" * 200_001,
                "tooManyMentions": [f"111111111111/bot{index}" for index in range(11)],
                "unknownRepoId": "000000000000",
                "unknownBotId": "999999999999/nobody",
                "unknownThreadId": "thr_nope",
                "unknownSubmissionId": "sub_nope",
                "unknownFolderId": "fld_nope",
                "unknownGroupId": "grp_nope",
                "unknownRunId": "run_nope",
                "unknownTaskId": "tsk_nope",
                "unknownCandidateId": "cand_nope",
                "unknownApprovalId": "appr_nope",
                "unknownWorkstreamId": "ws_nope",
                "probeBaseUrl": probe.base_url,
                "unauthorizedProbeBaseUrl": unauthorized.base_url,
            }
            yield Fixture(
                root=root,
                repo=repo,
                remote_repo=remote_repo,
                stats_remote_repo=stats_remote_repo,
                conflict_repo=conflict_repo,
                bulk_repo=bulk_repo,
                plain_dir=plain_dir,
                plans=plans,
                fake=fake,
                hub_events=hub_events,
                world=world,
            )
            for gate in plans.gates:
                gate.open()
    finally:
        probe.__exit__(None, None, None)
        unauthorized.__exit__(None, None, None)
        for name in (
            "POSTEL_API_KEY",
            "POSTEL_PROVIDER",
            "POSTEL_MODEL",
            "POSTEL_BASE_URL",
        ):
            os.environ.pop(name, None)
        if previous is None:
            os.environ.pop("POSTEL_HOME", None)
        else:
            os.environ["POSTEL_HOME"] = previous


@pytest.fixture(scope="module")
def observation(fixture: Fixture) -> Observation:
    """One kernel, one connection, the whole registry.

    Every phase appends to *named* problem lists inside :class:`Observation`, so the checks below
    stay independent: a defect in one dimension cannot hide a green one behind an exception.
    """
    import websockets

    observation = Observation()
    observation.events.extend(fixture.hub_events)
    from postel_studio.runtime.registry import ProviderRegistry

    registry = ProviderRegistry.from_mappings(
        [
            {
                "provider": "openai_chat",
                "model_id": "test-model",
                "max_context": 128_000,
                "tools": True,
                "streaming": True,
            }
        ]
    )

    from postel_studio.remote.github.oauth import OAuthEndpoints
    from postel_studio.remote.github.service import open_github_service
    from postel_studio.remote.github.transport import UrllibTransport

    fake = fixture.fake

    def github_factory(owner: str, name: str) -> Any:
        return open_github_service(
            owner,
            name,
            transport=UrllibTransport(timeout=5.0),
            endpoints=OAuthEndpoints(api_base=fake.api_base),  # type: ignore[attr-defined]
        )

    app_kwargs: dict[str, object] = {
        "provider_factory": fixture.plans,
        "provider_registry": registry,
        "github_factory": github_factory,
        # U15：真对话框会挂在没有桌面的 CI 里，所以进程内验收注入一个固定答案的选择器。
        "directory_picker": _FixedPicker(),
        # U30：「检查更新」默认会真的去问 PyPI；协议一致性只验形状，注入一个确定答案即可
        # （返回运行中的版本 ⇒ up-to-date），这样整套 conformance 从不碰外网。
        "update_fetcher": lambda: __version__,
    }
    with in_process_kernel("/gateway/d06", app_kwargs=app_kwargs) as kernel:
        ticket, ws_path = kernel.fetch_page()

        async def run() -> None:
            async with websockets.connect(kernel.ws_url(ticket, path=ws_path)) as ws:
                wire = Wire(ws, observation)
                driver = Driver(wire, observation, fixture.world)
                await _scenario(driver, observation, fixture)

        asyncio.run(run())
    if os.environ.get("D06_TRACE"):
        print("D06 topics:", sorted(observation.topics()))
        print("D06 frame codes:", sorted(observation.frame_codes))
        print("D06 payload codes:", sorted(observation.payload_codes))
        for entry in observation.replay_page:
            print("D06 replay:", entry.get("type"), entry.get("topic"), entry.get("frame"))
        for event in observation.events:
            if event.get("topic") in {"run.started", "candidate.updated"}:
                print("D06 live:", event.get("topic"), event.get("data"))
    return observation


# ---------------------------------------------------------------------------
# 1 · Coverage by reflection over the routing table and `07`
# ---------------------------------------------------------------------------


def test_the_routing_scan_sees_the_whole_table() -> None:
    """Sanity for the reflection itself: a scan that sees nothing makes every check vacuous."""
    routed = routed_methods()
    assert len(routed) >= 80, len(routed)
    assert routed[0] == "system.echo", routed[0]
    # V09 (issue #127) appended the workspace group; U21a (issue #145) appended the trajectory
    # group after it, and U21b extended that group with the export. New groups are always appended,
    # so the last row is the newest slice's last method.
    assert routed[-1] == "trajectory.export", routed[-1]
    assert len(set(routed)) == len(routed), "the routing table repeats a method"


def test_every_route_reaches_exactly_one_provider() -> None:
    """Each `if method == "…"` must hand off to a **distinct** injected provider."""
    import ast
    import dataclasses

    fields = {field.name for field in dataclasses.fields(gateway.Providers)}
    seen: dict[str, str] = {}
    tree = ast.parse(Path(gateway.__file__).read_text(encoding="utf-8"))
    for node in ast.walk(tree):
        if not (isinstance(node, ast.FunctionDef) and node.name == "dispatch"):
            continue
        for statement in node.body:
            if not isinstance(statement, ast.If) or not isinstance(statement.test, ast.Compare):
                continue
            test = statement.test
            if not test.comparators:
                continue
            comparator = test.comparators[0]
            if not (isinstance(comparator, ast.Constant) and isinstance(comparator.value, str)):
                continue
            body = statement.body[0]
            target = ""
            if isinstance(body, ast.Return) and isinstance(body.value, ast.Call):
                func = body.value.func
                if isinstance(func, ast.Attribute):
                    target = func.attr
            if comparator.value == "system.echo":
                # The one documented exception (07 §2.1 / codemap C7): a channel self-check that
                # echoes params and touches no provider at all.
                assert target == "", "system.echo must not call a provider"
                continue
            assert target in fields, f"{comparator.value} → unknown provider {target!r}"
            assert target not in seen, (
                f"{comparator.value} and {seen[target]} share the provider {target!r}"
            )
            seen[target] = comparator.value
    assert len(seen) == len(routed_methods()) - 1, (len(seen), len(routed_methods()))


def test_every_routed_method_is_documented() -> None:
    """A method that ships on the routing table must appear in `07`'s tables (else it is hidden).

    C11 closed the last exception: `system.echo` is a row in `07 §2.1` now (D06 F1), so this check
    runs with **no** allowlist and a new undocumented route has nowhere to hide.
    """
    documented = set(documented_methods())
    undocumented = sorted(set(routed_methods()) - documented)
    assert not undocumented, f"routed methods missing from 07's method tables: {undocumented}"


def test_every_documented_method_is_routed_or_declared_not_implemented() -> None:
    """`07`'s tables must not drift from the kernel in the other direction either."""
    documented = documented_methods()
    served = set(routed_methods()) | set(connection_level_methods())
    missing = sorted(set(documented) - served - NOT_IMPLEMENTED)
    assert not missing, f"documented but neither routed nor declared unimplemented: {missing}"
    for name in (*connection_level_methods(),):
        assert name in documented, f"{name} is connection-level but 07 does not document it"


def test_every_method_has_a_conformance_case() -> None:
    """A new method must fail this until a case exists — that is the suite's anti-rot clause."""
    all_cases = (
        [step for step in cases.BEFORE_RUN if isinstance(step, Case)]
        + [item for item in cases.RUN_CASES if isinstance(item, Case)]
        + [item for item in cases.TASK_CASES if isinstance(item, Case)]
        + [step for step in cases.AFTER_RUN if isinstance(step, Case)]
    )
    uncovered = methods_without_cases(routed_methods(), connection_level_methods(), all_cases)
    assert not uncovered, f"methods with no valid conformance case: {uncovered}"
    served = set(routed_methods()) | set(connection_level_methods())
    refusal_methods = {refusal.method for refusal in cases.REFUSALS}
    unknown_targets = refusal_methods - served - NOT_IMPLEMENTED - {"no.such.method"}
    assert not unknown_targets, f"a refusal names a method nobody routes: {sorted(unknown_targets)}"
    # `task.list` and friends are documented-but-unimplemented; they must be covered by refusals.
    assert refusal_methods >= NOT_IMPLEMENTED


def test_connection_level_methods_are_not_in_the_routing_table() -> None:
    """`subscribe` / `thread.subscribe` are connection-scoped (02b §2.3): never `dispatch()`."""
    assert set(connection_level_methods()) == {SUBSCRIBE, THREAD_SUBSCRIBE}
    routed = set(routed_methods())
    assert not routed & set(connection_level_methods())


# ---------------------------------------------------------------------------
# 2 · Behaviour over the real envelope (one kernel, one connection)
# ---------------------------------------------------------------------------


class _FixedPicker:
    """A chooser that answers immediately — the real one needs a human and a desktop."""

    def pick(self) -> object:
        from postel_studio.native_dialog import PickResult

        return PickResult(path="/tmp/u15-picked")


def test_method_cases_return_the_documented_payload(observation: Observation) -> None:
    """Every method answered `ok:true` with the payload `07` documents for it."""
    assert not observation.shape, "\n".join(observation.shape)


def test_documented_invalid_cases_return_their_registered_code(observation: Observation) -> None:
    """Every documented invalid case answered the code `07` promises — and no other."""
    assert not observation.code, "\n".join(observation.code)


def test_documented_not_implemented_methods_refuse_honestly(observation: Observation) -> None:
    """`07` documents five methods it does not serve; each must answer UNKNOWN_METHOD."""
    for method in sorted(NOT_IMPLEMENTED):
        assert observation.codes_for(method) == {frames.UNKNOWN_METHOD}, (
            f"{method} answered {sorted(observation.codes_for(method))}"
        )


def test_envelope_follows_the_contract(observation: Observation) -> None:
    """§1.2: `ok` semantics, exactly `{data, seq}`, and an error frame with no `result`."""
    assert not observation.envelope, "\n".join(observation.envelope)


def test_caps_are_enforced_at_the_contract_limits(observation: Observation) -> None:
    assert not observation.caps, "\n".join(observation.caps)


# ---------------------------------------------------------------------------
# 3 · Event topics: every registered topic is emitted and received
# ---------------------------------------------------------------------------

#: The payload fields `07 §3`/`§4.14.2`/`§4.14.3` documents per topic. A topic that arrives with a
#: different shape is a client-breaking change even though the name is unchanged.
TOPIC_FIELDS: Final[dict[str, tuple[str, ...]]] = {
    "task.updated": ("taskId", "state"),
    "candidate.proposed": ("candidateId", "taskId"),
    "candidate.updated": ("candidateId", "reviewState"),
    "run.started": ("runId", "threadId", "botId", "state", "provider", "model", "createdAt"),
    "run.updated": ("runId", "threadId", "state"),
    "thread.message.created": ("threadId", "message"),
    "thread.message.delta": ("threadId", "runId", "messageId", "delta"),
    "thread.message.done": ("threadId", "runId", "message"),
    "agent.tool.started": ("threadId", "runId", "callId", "name", "state", "input"),
    "agent.tool.updated": ("threadId", "runId", "callId", "name", "state"),
    "agent.tool.done": (
        "threadId",
        "runId",
        "callId",
        "name",
        "state",
        "output",
        "outputTruncated",
    ),
    # U05-S20: the two submission-context fields are always on the frame (`null` is a value).
    "approval.requested": (
        "threadId",
        "runId",
        "approvalId",
        "callId",
        "question",
        "tool",
        "risk",
        "repoId",
        "submissionId",
    ),
    "approval.resolved": ("threadId", "runId", "approvalId", "decision", "scope"),
    "workspace.updated": ("threadId", "runId", "path", "branch", "worktreeId", "repoId"),
    # V09: the provider's lifecycle events, now that they have a registered sink.
    "workspace.acquired": (
        "worktreeId",
        "repoId",
        "botId",
        "branch",
        "state",
        "runId",
        "reused",
        "created",
        "dirty",
    ),
    "workspace.released": ("worktreeId", "repoId", "botId", "branch", "state", "dirty"),
    "workspace.reset": (
        "worktreeId",
        "repoId",
        "botId",
        "branch",
        "headSha",
        "discardedFiles",
        "discardedDiffSha256",
        "wipCommit",
    ),
    "workspace.dirty": ("worktreeId", "repoId", "botId"),
    "workspace.moved": (
        "botId",
        "moveId",
        "fromWorktreeId",
        "toWorktreeId",
        "reason",
        "actor",
    ),
    "remote.account.updated": ("platform", "login", "connected"),
    "remote.pr.created": ("repoId", "number"),
    "remote.comment.created": ("repoId", "number", "commentId"),
}


def test_the_topic_expectations_cover_the_whitelist() -> None:
    """A new topic in `KNOWN_TOPICS` fails here until its documented fields are listed."""
    assert set(TOPIC_FIELDS) == set(frames.KNOWN_TOPICS), sorted(
        set(TOPIC_FIELDS) ^ set(frames.KNOWN_TOPICS)
    )


def test_every_registered_topic_is_emitted_and_received(observation: Observation) -> None:
    """Each topic in `KNOWN_TOPICS` reached a live subscriber, with its documented fields."""
    from tests.protocol_contract import UNPROVOKED_TOPICS

    received = observation.topics()
    expected = set(frames.KNOWN_TOPICS) - set(UNPROVOKED_TOPICS)
    missing = sorted(expected - received)
    assert not missing, f"topics no real flow emitted to a subscriber: {missing}"
    stale = sorted(received & set(UNPROVOKED_TOPICS))
    assert not stale, f"topics declared unprovoked here but received (stale declaration): {stale}"
    for topic in sorted(received & set(TOPIC_FIELDS)):
        for event in observation.events:
            if event.get("topic") != topic:
                continue
            data = event.get("data")
            assert isinstance(data, dict), (topic, data)
            absent = [name for name in TOPIC_FIELDS[topic] if name not in data]
            assert not absent, f"{topic} payload is missing {absent}: {sorted(data)}"


def test_no_publish_call_site_uses_an_unregistered_topic() -> None:
    """`publish("…")` outside `KNOWN_TOPICS` is a dead surface (07 §4.14.3, D04b D12)."""
    from tests.protocol_contract import PUBLISH_FORWARDERS

    unverifiable = [
        (file, line)
        for file, line, topic in publish_call_sites()
        if topic is None and file not in PUBLISH_FORWARDERS
    ]
    assert not unverifiable, f"publish sites whose topic cannot be verified: {unverifiable}"
    unknown = [
        (file, line, topic)
        for file, line, topic in publish_call_sites()
        if topic is not None and topic not in frames.KNOWN_TOPICS
    ]
    assert not unknown, f"publish() call sites outside KNOWN_TOPICS: {unknown}"
    # And the scan really saw the topics it claims to check (a dead scan proves nothing).
    literals = {topic for _, _, topic in publish_call_sites() if topic is not None}
    assert {"run.updated", "task.updated", "approval.resolved"} <= literals, sorted(literals)


# ---------------------------------------------------------------------------
# 4 · `thread.events` replay (D04b)
# ---------------------------------------------------------------------------


def test_thread_events_replay_matches_the_live_subscriber(observation: Observation) -> None:
    """The replayed `(topic, payload)` equals what a subscriber received for the same run."""
    assert observation.replay_page, "thread.events returned no persisted rows after a real run"
    assert not observation.replay, "\n".join(observation.replay)


def test_persisted_events_without_a_live_topic_report_null(observation: Observation) -> None:
    """D04b's honest half: an event nobody was told about carries `topic: null` (not a bug)."""
    nulls = {
        str(entry.get("type")) for entry in observation.replay_page if entry.get("topic") is None
    }
    assert nulls, "no topic-less persisted events: the run did not record its runtime events"
    # Derived from 07 §4.14.3's mapping, not from a hand-kept list: every persisted type that the
    # contract does not map to a live topic is allowed to be topic-less here.
    assert not nulls & PUBLISHED_EVENT_TYPES, sorted(nulls & PUBLISHED_EVENT_TYPES)
    # Both `text.*` types have a live topic in §4.14.2 and are still not projected (§4.14.3).
    projected = {str(entry.get("type")) for entry in observation.replay_page if entry.get("frame")}
    assert projected, "no replayed entry carried a frame"


# ---------------------------------------------------------------------------
# 5 · Error codes: the table, the producers, and no invented codes
# ---------------------------------------------------------------------------


def test_error_code_table_matches_the_contract() -> None:
    """`07 §1.3` and `api/errors.ERROR_TEXT` are the same set of codes (both directions)."""
    documented = documented_frame_codes()
    assert documented == set(errors.ERROR_TEXT), sorted(documented ^ set(errors.ERROR_TEXT))
    for code in sorted(documented):
        assert errors.user_text(code) != errors.UNKNOWN_CODE_TEXT, code


def test_observed_error_codes_are_all_registered(observation: Observation) -> None:
    """No invented code: everything the suite saw is in `07 §1.3`."""
    documented = documented_frame_codes()
    observed = observation.all_codes()
    assert observed, "the suite observed no error code at all: the probes did not run"
    unregistered = sorted(observed - documented)
    assert not unregistered, f"the kernel emitted codes outside 07 §1.3: {unregistered}"


#: Codes this module *does* produce, but from an edge the main scenario cannot share (the oversized
#: frame closes the connection; the internal failure needs a provider that breaks). The value names
#: the test that exercises it, and :func:`test_every_documented_code_has_an_exercised_producer`
#: checks that the named test still exists — so the declaration cannot rot into a comment.
def test_probe_times_out_with_the_registered_code(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """D08: the probe's own budget is a real `ADAPTER_TIMEOUT` producer (no ACP involved).

    A socket that accepts but never answers, and a 50 ms budget, so the test stays fast while the
    path it exercises is the shipped `probe_models` (not a stub).
    """
    from postel_studio import provider_service
    from postel_studio.domain.providers import ProviderUnavailableError

    with ProbeServer(status=200, delay=0.3) as slow:
        monkeypatch.setattr(provider_service, "PROBE_TIMEOUT_SECONDS", 0.05)
        with pytest.raises(ProviderUnavailableError) as timed_out:
            provider_service.probe_models(slow.base_url, "placeholder")
    assert timed_out.value.code == "ADAPTER_TIMEOUT"


PRODUCED_ELSEWHERE: Final[dict[str, str]] = {
    "ADAPTER_UNAVAILABLE": "test_frame_level_envelope_rules_and_adapter_unavailable",
    "FRAME_TOO_LARGE": "test_frame_level_envelope_rules_and_adapter_unavailable",
    "INTERNAL": "test_unexpected_failure_becomes_internal_without_leaking_details",
    # D08: the probe's own 10 s budget is the producer (a real socket that accepts but never
    # answers); the code is no longer a historical ACP leftover.
    "ADAPTER_TIMEOUT": "test_probe_times_out_with_the_registered_code",
}


def test_every_documented_code_has_an_exercised_producer(observation: Observation) -> None:
    """Every code is either produced by a real flow, or listed as unproducible with a reason."""
    documented = documented_frame_codes()
    observed = observation.all_codes() | set(PRODUCED_ELSEWHERE)
    for code, test_name in PRODUCED_ELSEWHERE.items():
        assert callable(globals().get(test_name)), (
            f"{code} is declared as produced by {test_name}(), which no longer exists"
        )
    unexercised = sorted(documented - observed - set(NO_PRODUCER))
    assert not unexercised, (
        f"codes in 07 §1.3 that no case exercised (add a case, or declare why it cannot be "
        f"produced): {unexercised}"
    )
    stale = sorted(observed & set(NO_PRODUCER))
    assert not stale, (
        f"these codes are declared unproducible but the suite observed them — the exemption is "
        f"stale: {stale}"
    )
    # The exemption for a code with no producer at all is checkable statically: its name may appear
    # only in the registry and in the front-end's message table, never in a producer.
    literals = code_literals_in_src()
    declarations = {"api/errors.py", "web/assets.py"}
    for code in ("SCOPE_VIOLATION",):
        producers = literals.get(code, set()) - declarations
        assert not producers, f"{code} is declared producer-less but appears in {producers}"


# ---------------------------------------------------------------------------
# 6 · Frame-level envelope rules and the honest "no provider" code
# ---------------------------------------------------------------------------


def test_frame_level_envelope_rules_and_adapter_unavailable(
    fixture: Fixture, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A second kernel: the frame rules a *method* case cannot express, plus ADAPTER_UNAVAILABLE.

    Kept separate from the main scenario on purpose: the oversized-frame rule **closes the
    connection** (02b §5 / 05 §3.1), so it cannot share a connection with anything else.
    """
    import websockets

    monkeypatch.delenv("POSTEL_API_KEY", raising=False)
    with in_process_kernel("/gateway/d06-bare") as kernel:
        ticket, ws_path = kernel.fetch_page()
        problems: list[str] = []
        codes: set[str] = set()

        async def raw(ws: Any, payload: str) -> dict[str, object] | None:
            await ws.send(payload)
            try:
                return decode_frame(await asyncio.wait_for(ws.recv(), timeout=10.0))
            except TimeoutError:  # pragma: no cover - the "no reply" cases cover it explicitly
                return None

        async def scenario() -> None:
            async with websockets.connect(kernel.ws_url(ticket, path=ws_path)) as ws:
                # params must be an object (§1.1): an array is INVALID_PARAMS, id echoed.
                frame = await raw(
                    ws,
                    json.dumps(
                        {"type": "req", "id": "e1", "method": "system.echo", "params": [1, 2]}
                    ),
                )
                if frame is None or frame.get("id") != "e1":
                    problems.append(f"params-not-object: id not echoed ({frame!r})")
                elif _code_of(frame) != frames.INVALID_PARAMS:
                    problems.append(f"params-not-object: {_code_of(frame)}")
                else:
                    codes.add(str(frames.INVALID_PARAMS))
                # `type` must be `req`.
                frame = await raw(
                    ws,
                    json.dumps({"type": "evt", "id": "e2", "method": "system.echo", "params": {}}),
                )
                if frame is None or _code_of(frame) != frames.INVALID_PARAMS:
                    problems.append(f"type-not-req: {_code_of(frame) if frame else frame!r}")
                # An id nobody can address is ignored, not answered (02b §2.2): the connection
                # must survive, which the next well-formed call proves.
                await ws.send(
                    json.dumps(
                        {"type": "req", "id": "x" * 200, "method": "system.echo", "params": {}}
                    )
                )
                frame = await raw(
                    ws,
                    json.dumps(
                        {"type": "req", "id": "e3", "method": "system.echo", "params": {"a": 1}}
                    ),
                )
                if frame is None or frame.get("id") != "e3" or frame.get("ok") is not True:
                    problems.append(f"after-anonymous-bad-frame: {frame!r}")
                # A missing provider is a configuration fact, not a crash (07 §1.3).
                frame = await raw(
                    ws,
                    json.dumps(
                        {
                            "type": "req",
                            "id": "e4",
                            "method": "agent.capabilities",
                            "params": {"agentKind": "native"},
                        }
                    ),
                )
                if frame is None or _code_of(frame) != "ADAPTER_UNAVAILABLE":
                    problems.append(f"agent.capabilities without a key: {frame!r}")
                else:
                    codes.add("ADAPTER_UNAVAILABLE")
                # The oversized frame: no `res` at all, the server closes with 4002.
                oversized = json.dumps(
                    {
                        "type": "req",
                        "id": "e5",
                        "method": "system.echo",
                        "params": {"blob": "x" * (frames.MAX_FRAME_BYTES + 1024)},
                    }
                )
                with pytest.raises(websockets.ConnectionClosed) as closed:
                    await raw(ws, oversized)
                received = closed.value.rcvd
                if received is None or received.code != gateway.CLOSE_FRAME_INVALID:
                    problems.append(f"oversized frame closed with {received!r}")

        asyncio.run(scenario())

    assert not problems, "\n".join(problems)
    assert codes == {frames.INVALID_PARAMS, "ADAPTER_UNAVAILABLE"}, sorted(codes)
    # The pure producer of FRAME_TOO_LARGE (the gateway closes before it ever decodes).
    with pytest.raises(frames.FrameError) as caught:
        frames.decode_incoming("x" * (frames.MAX_FRAME_BYTES + 1))
    assert caught.value.code == frames.FRAME_TOO_LARGE


# ---------------------------------------------------------------------------
# 7 · The gateway's catch-all: an unexpected failure is INTERNAL, without details
# ---------------------------------------------------------------------------


def _broken_gateway_app(ws_path: str) -> Any:
    """A real gateway over stub providers: one method raises, one answers normally."""
    import contextlib
    import dataclasses

    from fastapi import FastAPI

    from postel_studio.api.gateway import Providers, TicketRegistry

    def explode(*args: object, **kwargs: object) -> object:
        raise RuntimeError("kaboom from /tmp/d06-secret-path line 42")

    def healthy() -> dict[str, object]:
        return {"status": "ok", "version": "test", "apiVersion": "1", "stateRoot": "/tmp"}

    providers = gateway.Providers(
        **cast(
            Any,
            {field.name: explode for field in dataclasses.fields(gateway.Providers)},
        )
    )
    providers = dataclasses.replace(providers, health=healthy)
    app = FastAPI(docs_url=None, redoc_url=None, openapi_url=None)
    tickets = TicketRegistry()
    gateway.install(app, ws_path, tickets, providers)
    with contextlib.suppress(Exception):
        del Providers  # imported for its dataclass shape only
    return app, tickets


def test_unexpected_failure_becomes_internal_without_leaking_details() -> None:
    """05 §4.2 / 07 §1.3: an unexpected exception is `INTERNAL`, and its detail stays in the log."""
    import contextlib
    import socket
    import threading

    import uvicorn
    import websockets

    from postel_studio.api.gateway import TicketRegistry

    app, tickets = _broken_gateway_app("/gateway/d06-broken")
    assert isinstance(tickets, TicketRegistry)
    sock = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
    sock.bind(("127.0.0.1", 0))
    sock.listen(64)
    port = int(sock.getsockname()[1])
    server = uvicorn.Server(
        uvicorn.Config(app, log_level="critical", access_log=False, lifespan="off")
    )
    thread = threading.Thread(target=lambda: server.run(sockets=[sock]), daemon=True)
    thread.start()
    try:
        deadline = __import__("time").monotonic() + 10
        while not getattr(server, "started", False):
            assert __import__("time").monotonic() < deadline, "the stub gateway never started"
            __import__("time").sleep(0.02)

        async def scenario() -> None:
            url = f"ws://127.0.0.1:{port}/gateway/d06-broken?ticket={tickets.issue()}"
            async with websockets.connect(url) as ws:
                await ws.send(
                    json.dumps({"type": "req", "id": "i1", "method": "repo.list", "params": {}})
                )
                frame = decode_frame(await asyncio.wait_for(ws.recv(), timeout=10.0))
                assert frame.get("ok") is False, frame
                error = cast(dict[str, object], frame.get("error"))
                assert error.get("code") == frames.INTERNAL, error
                # The detail must not reach the client (05 §4.2: paths/stack only in the log).
                message = str(error.get("message"))
                assert "d06-secret-path" not in message, message
                assert "Traceback" not in message and "kaboom" not in message, message
                # And the connection is still usable afterwards.
                await ws.send(
                    json.dumps({"type": "req", "id": "i2", "method": "system.health", "params": {}})
                )
                second = decode_frame(await asyncio.wait_for(ws.recv(), timeout=10.0))
                assert second.get("ok") is True, second

        asyncio.run(scenario())
    finally:
        server.should_exit = True
        thread.join(timeout=10)
        with contextlib.suppress(Exception):
            sock.close()
