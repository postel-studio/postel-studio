"""U30 · 「检查更新」: one explicit release check, honest about every unknown.

The settings → 更新 pane used to show a dead `disabled` button labelled 「已是最新」. This slice
turns it into a real, **opt-in** check (`app.update.check`) and gives the failure states their own
words:

1. one click = one frame = one HTTPS GET to PyPI; nothing is checked on load and nothing polls;
2. only a well-formed answer with `latest <= current` may say 「已是最新」;
3. offline / timeout / blocked / HTTP error / malformed all say 「查不到」 — and never that phrase;
4. the log names scheme/host/path only; a query string or userinfo never reaches it.

The fetcher is injectable: the backend tests use a real local HTTP server (or an injected
fetcher), the protocol-conformance kernel injects a deterministic one, and the node probe runs the
real shipped `UPDATE_SCRIPT` under a stub DOM.
"""

from __future__ import annotations

import asyncio
import contextlib
import http.server
import json
import logging
import shutil
import socket
import subprocess
import threading
import time
from collections.abc import Iterator
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Final, cast

import pytest
import websockets

import postel_studio
from postel_studio.api.update_rpc import (
    BLOCKED,
    HTTP_ERROR,
    MALFORMED,
    OFFLINE,
    TIMEOUT,
    UNKNOWN,
    UP_TO_DATE,
    UPDATE_AVAILABLE,
    UPDATE_MAX_BYTES,
    UPDATE_RELEASE_URL,
    UPGRADE_COMMAND,
    UpdateFetchError,
    UpdateService,
    fetch_latest_release,
    normalise_version,
    release_url,
    safe_target,
    version_key,
)
from postel_studio.web import assets
from postel_studio.web.assets import settings

from .gateway_util import decode_frame, in_process_kernel

REPO_ROOT: Final = Path(__file__).resolve().parents[1]
NODE: Final = shutil.which("node")
CURRENT: Final = postel_studio.__version__


# ---------------------------------------------------------------------------
# Local HTTP stub (127.0.0.1 only: no test in this file reaches the real network)
# ---------------------------------------------------------------------------


@dataclass
class _Stub:
    base: str
    seen: list[str]


@contextlib.contextmanager
def _serve(*, status: int = 200, body: bytes = b"{}", delay: float = 0.0) -> Iterator[_Stub]:
    seen: list[str] = []

    class Handler(http.server.BaseHTTPRequestHandler):
        def do_GET(self) -> None:
            seen.append(self.path)
            if delay:
                time.sleep(delay)
            self.send_response(status)
            self.send_header("Content-Type", "application/json")
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            with contextlib.suppress(BrokenPipeError, ConnectionResetError):
                self.wfile.write(body)

        def log_message(self, format: str, *args: object) -> None:
            del format, args

    server = http.server.ThreadingHTTPServer(("127.0.0.1", 0), Handler)
    server.daemon_threads = True
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    port = int(server.server_address[1])
    try:
        yield _Stub(base=f"http://127.0.0.1:{port}", seen=seen)
    finally:
        server.shutdown()
        server.server_close()
        thread.join(timeout=5.0)


def _pypi(version: str, *, name: str = "postel-studio") -> bytes:
    return json.dumps({"info": {"name": name, "version": version}}).encode("utf-8")


def _closed_port() -> int:
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as sock:
        sock.bind(("127.0.0.1", 0))
        return int(sock.getsockname()[1])


def _payload(
    state: str,
    *,
    latest: str | None,
    command: str | None,
    reason: str | None,
    current: str = "0.5.0",
) -> dict[str, object]:
    return {
        "state": state,
        "currentVersion": current,
        "latestVersion": latest,
        "upgradeCommand": command,
        "reason": reason,
    }


# ---------------------------------------------------------------------------
# UpdateService: the frozen five-field payload and the three truthful states
# ---------------------------------------------------------------------------


def test_an_available_update_answers_the_latest_version_and_the_documented_command() -> None:
    data = UpdateService(lambda: "0.6.0", "0.5.0").check({})
    assert data == _payload(
        UPDATE_AVAILABLE,
        latest="0.6.0",
        command=UPGRADE_COMMAND,
        reason=None,
    )
    assert UPGRADE_COMMAND == "uv tool install --upgrade postel-studio"
    guide = (REPO_ROOT / "docs" / "upgrade-guide.md").read_text(encoding="utf-8")
    assert UPGRADE_COMMAND in guide, "the hint must be the command the upgrade guide documents"


def test_an_equal_or_older_latest_version_is_up_to_date() -> None:
    same = UpdateService(lambda: "0.5.0", "0.5.0").check({})
    assert same == _payload(UP_TO_DATE, latest="0.5.0", command=None, reason=None)
    older = UpdateService(lambda: "0.4.4", "0.5.0").check({})
    assert older == _payload(UP_TO_DATE, latest="0.4.4", command=None, reason=None)


def test_the_current_version_defaults_to_the_package_version() -> None:
    data = UpdateService(lambda: CURRENT).check({})
    assert data["currentVersion"] == CURRENT
    assert data["state"] == UP_TO_DATE


def test_a_v_prefixed_tag_is_normalised_before_it_is_shown() -> None:
    data = UpdateService(lambda: "v0.6.0", "0.5.0").check({})
    assert data["latestVersion"] == "0.6.0"
    assert data["state"] == UPDATE_AVAILABLE
    assert normalise_version("  v0.6.0-rc.1+build.7  ") == "0.6.0-rc.1+build.7"


@pytest.mark.parametrize(
    ("latest", "current", "expected"),
    [
        ("0.10.0", "0.9.9", UPDATE_AVAILABLE),  # numeric, not lexical
        ("0.6.0", "0.6.0-rc.1", UPDATE_AVAILABLE),  # release > prerelease
        ("0.6.0-rc.1", "0.6.0", UP_TO_DATE),  # prerelease < release
        ("0.6.0-rc.10", "0.6.0-rc.2", UPDATE_AVAILABLE),  # numeric identifier
        ("0.6.0-rc.2", "0.6.0-rc.10", UP_TO_DATE),
        ("0.6.0-alpha", "0.6.0-alpha.1", UP_TO_DATE),  # shorter prefix loses
        ("0.6.0-alpha.1", "0.6.0-alpha", UPDATE_AVAILABLE),
        ("0.6.0-2", "0.6.0-alpha", UP_TO_DATE),  # numeric identifier < alphanumeric
        ("0.6.0-alpha", "0.6.0-2", UPDATE_AVAILABLE),
        ("0.6.0+build.9", "0.6.0", UP_TO_DATE),  # build metadata is ignored
        ("0.6.0", "0.6.0+build.9", UP_TO_DATE),
        ("1.0.0", "0.99.99", UPDATE_AVAILABLE),
    ],
)
def test_semver_precedence_decides_whether_an_update_is_available(
    latest: str, current: str, expected: str
) -> None:
    data = UpdateService(lambda: latest, current).check({})
    assert data["state"] == expected
    assert data["reason"] is None
    if expected == UPDATE_AVAILABLE:
        assert data["upgradeCommand"] == UPGRADE_COMMAND
    else:
        assert data["upgradeCommand"] is None


@pytest.mark.parametrize(
    "bad",
    ["", "latest", "0.6", "0.6.0.1", "0.6.0.post1", "0.6.0.dev1", "0.6.0-01", "v0.6.0.0", "01.2.3"],
)
def test_a_version_we_cannot_order_is_unknown_malformed_never_a_guess(bad: str) -> None:
    assert normalise_version(bad) is None
    assert version_key(bad) is None
    data = UpdateService(lambda: bad, "0.5.0").check({})
    assert data == _payload(UNKNOWN, latest=None, command=None, reason=MALFORMED)
    assert "latestVersion" in data and data["latestVersion"] is None


def test_a_malformed_running_version_is_unknown_malformed() -> None:
    data = UpdateService(lambda: "0.6.0", "not-semver").check({})
    assert data == _payload(
        UNKNOWN, latest=None, command=None, reason=MALFORMED, current="not-semver"
    )


@pytest.mark.parametrize("reason", [OFFLINE, TIMEOUT, BLOCKED, HTTP_ERROR, MALFORMED])
def test_a_fetch_failure_is_unknown_with_its_reason_and_never_claims_to_be_current(
    reason: str,
) -> None:
    def boom() -> str:
        raise UpdateFetchError(reason)

    data = UpdateService(boom, "0.5.0").check({})
    assert data == _payload(UNKNOWN, latest=None, command=None, reason=reason)
    assert data["state"] != UP_TO_DATE


def test_one_check_is_one_fetcher_call_and_constructing_the_service_calls_none() -> None:
    calls: list[str] = []

    def fetcher() -> str:
        calls.append("called")
        return "0.6.0"

    service = UpdateService(fetcher, "0.5.0")
    assert calls == [], "constructing the service must not touch the network"
    assert service.check({})["state"] == UPDATE_AVAILABLE
    assert service.check({})["state"] == UPDATE_AVAILABLE
    assert len(calls) == 2, "one invocation = one fetch"


def test_extra_params_are_ignored_and_cannot_aim_the_check() -> None:
    def fetcher() -> str:
        return "0.6.0"

    data = UpdateService(fetcher, "0.5.0").check(
        {"url": "http://example.invalid/evil", "channel": "beta", "force": True}
    )
    assert data["state"] == UPDATE_AVAILABLE
    assert set(data) == {"state", "currentVersion", "latestVersion", "upgradeCommand", "reason"}


# ---------------------------------------------------------------------------
# The real urllib fetcher against local stub servers
# ---------------------------------------------------------------------------


def test_the_real_http_fetcher_reads_the_pypi_json_and_normalises_the_tag() -> None:
    with _serve(body=_pypi("v0.6.0")) as stub:
        version = fetch_latest_release(stub.base + "/pypi/postel-studio/json", timeout=2.0)
    assert version == "0.6.0"
    assert stub.seen == ["/pypi/postel-studio/json"]


def test_the_real_http_fetcher_reports_up_to_date_through_the_service() -> None:
    body = _pypi(CURRENT)
    with _serve(body=body) as stub:
        data = UpdateService(
            lambda: fetch_latest_release(stub.base + "/pypi/postel-studio/json", timeout=2.0),
            CURRENT,
        ).check({})
    assert data == _payload(UP_TO_DATE, latest=CURRENT, command=None, reason=None, current=CURRENT)


@pytest.mark.parametrize(
    ("status", "reason"),
    [
        (403, BLOCKED),
        (407, BLOCKED),
        (429, BLOCKED),
        (451, BLOCKED),
        (404, HTTP_ERROR),
        (500, HTTP_ERROR),
        (503, HTTP_ERROR),
    ],
)
def test_the_real_http_fetcher_maps_http_statuses_to_blocked_or_http_error(
    status: int, reason: str
) -> None:
    with _serve(status=status, body=b"{}") as stub, pytest.raises(UpdateFetchError) as caught:
        fetch_latest_release(stub.base + "/pypi/postel-studio/json", timeout=2.0)
    assert caught.value.reason == reason


@pytest.mark.parametrize(
    "body",
    [
        b"not json at all",
        b"\xff\xfe",
        b"[]",
        b"{}",
        b'{"info": "not-an-object"}',
        b'{"info": {"name": "other-package", "version": "0.6.0"}}',
        b'{"info": {"name": "postel-studio"}}',
        b'{"info": {"name": "postel-studio", "version": 6}}',
        b'{"info": {"name": "postel-studio", "version": "latest"}}',
        b'{"info": {"name": "postel-studio", "version": "0.6.0.post1"}}',
        b" " * (UPDATE_MAX_BYTES + 1),
    ],
)
def test_the_real_http_fetcher_turns_every_malformed_answer_into_malformed(body: bytes) -> None:
    with _serve(body=body) as stub, pytest.raises(UpdateFetchError) as caught:
        fetch_latest_release(stub.base + "/pypi/postel-studio/json", timeout=2.0)
    assert caught.value.reason == MALFORMED


def test_the_real_http_fetcher_reports_a_stalled_server_as_timeout() -> None:
    with _serve(body=_pypi("0.6.0"), delay=0.8) as stub:
        started = time.monotonic()
        with pytest.raises(UpdateFetchError) as caught:
            fetch_latest_release(stub.base + "/pypi/postel-studio/json", timeout=0.15)
        elapsed = time.monotonic() - started
    assert caught.value.reason == TIMEOUT
    assert elapsed < 2.0, "the timeout must bound the wait, not wait for the stalled handler"


def test_the_real_http_fetcher_reports_a_closed_port_as_offline() -> None:
    port = _closed_port()
    with pytest.raises(UpdateFetchError) as caught:
        # 4 s: Windows takes ~2 s to refuse a closed loopback port (a 1 s timeout would
        # honestly report `timeout` instead of `offline` on that platform).
        fetch_latest_release(f"http://127.0.0.1:{port}/pypi/postel-studio/json", timeout=4.0)
    assert caught.value.reason == OFFLINE


def test_the_default_service_reads_the_process_override_not_a_frame_parameter(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    body = _pypi("0.6.0")
    with _serve(body=body) as stub:
        monkeypatch.setenv("POSTEL_UPDATE_URL", stub.base + "/pypi/postel-studio/json")
        data = UpdateService(current_version="0.5.0").check({})
    assert data["state"] == UPDATE_AVAILABLE
    assert stub.seen == ["/pypi/postel-studio/json"]


def test_release_url_defaults_to_pypi_and_honours_the_process_override(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.delenv("POSTEL_UPDATE_URL", raising=False)
    assert UPDATE_RELEASE_URL == "https://pypi.org/pypi/postel-studio/json"
    assert release_url() == UPDATE_RELEASE_URL
    monkeypatch.setenv("POSTEL_UPDATE_URL", "http://127.0.0.1:9/mirror")
    assert release_url() == "http://127.0.0.1:9/mirror"
    monkeypatch.setenv("POSTEL_UPDATE_URL", "   ")
    assert release_url() == UPDATE_RELEASE_URL


# ---------------------------------------------------------------------------
# Logging: the target, never its query string / fragment / userinfo
# ---------------------------------------------------------------------------


def test_safe_target_keeps_only_scheme_host_port_and_path() -> None:
    assert (
        safe_target("https://user:super-secret@example.test:8443/a/b?token=query-secret#frag")
        == "https://example.test:8443/a/b"
    )
    assert safe_target("https://example.test/a/b?token=query-secret") == "https://example.test/a/b"
    assert safe_target("not a url") == "<url>"
    assert safe_target("https://[::1]:8443/x?y=1") == "https://[::1]:8443/x"


def test_the_log_never_contains_a_query_string_fragment_or_userinfo(
    caplog: pytest.LogCaptureFixture,
) -> None:
    with _serve(body=_pypi("0.6.0")) as stub:
        # Query + fragment on a real request. (Userinfo is covered by safe_target directly:
        # a userinfo URL makes urllib bypass proxy-bypass for loopback on Windows.)
        url = stub.base + "/pypi/postel-studio/json?token=query-secret#frag"
        with caplog.at_level(logging.INFO, logger="postel_studio.api.update_rpc"):
            version = fetch_latest_release(url, timeout=2.0)
    assert version == "0.6.0"
    messages = [record.getMessage() for record in caplog.records]
    joined = "\n".join(messages)
    for sentinel in ("query-secret", "frag"):
        assert sentinel not in joined, messages
    assert any(
        "127.0.0.1" in message and "/pypi/postel-studio/json" in message for message in messages
    ), messages
    assert "GET http://127.0.0.1:" in joined
    assert "?token" not in joined


# ---------------------------------------------------------------------------
# The real frame over a real in-process kernel: opt-in, one call per frame
# ---------------------------------------------------------------------------


def _data(frame: dict[str, object]) -> dict[str, object]:
    result = frame.get("result")
    assert isinstance(result, dict), frame
    data = result.get("data")
    assert isinstance(data, dict), frame
    return data


def test_the_kernel_never_checks_until_the_frame_arrives_and_then_once_per_call() -> None:
    calls: list[int] = []

    def fetcher() -> str:
        calls.append(len(calls) + 1)
        return "0.6.0"

    async def scenario() -> list[dict[str, object]]:
        out: list[dict[str, object]] = []
        with in_process_kernel("/gateway/u30", app_kwargs={"update_fetcher": fetcher}) as kernel:
            ticket, ws_path = kernel.fetch_page()
            async with websockets.connect(kernel.ws_url(ticket, path=ws_path)) as ws:
                for rid, method in (
                    ("s1", "settings.get"),
                    ("u1", "app.update.check"),
                    ("u2", "app.update.check"),
                ):
                    await ws.send(
                        json.dumps({"type": "req", "id": rid, "method": method, "params": {}})
                    )
                    while True:
                        frame = decode_frame(await ws.recv())
                        if frame.get("type") == "res" and frame.get("id") == rid:
                            out.append(frame)
                            break
        return out

    frames = asyncio.run(scenario())
    assert [frame.get("ok") for frame in frames] == [True, True, True], frames
    assert calls == [1, 2], "page load / settings.get must not fetch; one frame is one fetch"
    first = _data(frames[1])
    second = _data(frames[2])
    assert (
        first
        == second
        == _payload(
            UPDATE_AVAILABLE, latest="0.6.0", command=UPGRADE_COMMAND, reason=None, current=CURRENT
        )
    )


# ---------------------------------------------------------------------------
# The page: real control, no M5, one opt-in call site
# ---------------------------------------------------------------------------


def _page() -> str:
    return assets.render_index(
        version=CURRENT,
        api_version="1",
        state_root="/tmp/u30-state",
        handshake_ticket="t" * 64,
        ws_path="/gateway/x",
        error_text={"INTERNAL": "内核内部错误"},
        unknown_code_text="未知错误码",
        now=1_700_000_000,
    )


def test_the_update_pane_is_the_real_control_and_has_no_m5_left() -> None:
    page = _page()
    start = page.index('data-stpane="update"')
    pane = page[start : page.index("</section>", start)]
    assert f'id="st-version">{CURRENT}</span>' in pane
    assert "M4" not in pane, "the stale milestone suffix is gone"
    assert "PyPI · postel-studio" in pane
    assert 'id="st-update-check"' in pane
    assert 'data-wired="update"' in pane and ">检查更新</button>" in pane
    assert "disabled" not in pane, "the check button is live"
    assert "M5" not in pane, "the update pane carries no M5 text or tag"
    assert "自动更新属于 M5" not in page
    assert "已是最新" not in pane, "the initial pane must not claim a result nobody checked"
    assert 'id="st-update-result"' in pane and 'role="status"' in pane
    assert 'aria-live="polite"' in pane and 'data-state="idle"' in pane
    assert 'id="st-update-command"' in pane and "hidden" in pane


def test_the_page_has_one_opt_in_call_site_and_no_timer() -> None:
    assert settings.SCRIPT.count('request("app.update.check"') == 1
    update_js = settings.UPDATE_SCRIPT
    assert 'request("app.update.check", {}, function (err, data) {' in update_js
    assert 'stUpdateCheck.addEventListener("click", checkForUpdate)' in update_js
    assert "if (updateChecking) { return; }" in update_js
    assert "setInterval" not in update_js
    assert "setTimeout" not in update_js
    assert "\n  checkForUpdate();" not in update_js, "nothing runs the check at script load"
    # The version renderer uses the meta source only, and the page has no version literal.
    assert "stVersion.textContent = metaVersion;" in settings.SCRIPT
    assert 'stVersion.textContent = metaVersion + " · M4";' not in settings.SCRIPT
    assert CURRENT not in assets.INDEX_HTML


def test_the_unknown_copy_never_contains_the_up_to_date_phrase() -> None:
    update_js = settings.UPDATE_SCRIPT
    code = "\n".join(line for line in update_js.splitlines() if not line.lstrip().startswith("//"))
    # The only literal 「已是最新」 is the up-to-date branch's copy; the unknown branches all say
    # 「查不到」. This is the textual half of D4 — the node probe is the behavioural half.
    assert code.count("已是最新") == 1
    assert code.count("查不到：") >= 5


# ---------------------------------------------------------------------------
# The shipped UPDATE_SCRIPT under a stub DOM (node)
# ---------------------------------------------------------------------------


def _run_probe(tmp_path: Path) -> dict[str, Any]:
    if NODE is None:  # pragma: no cover - environment guard
        pytest.skip("node is not on PATH; the U30 page probe needs node>=18")
    script = tmp_path / "u30-update.js"
    script.write_text(settings.UPDATE_SCRIPT, encoding="utf-8")
    probe = Path(__file__).parent / "fixtures" / "u30_update_probe.mjs"
    result = subprocess.run(
        [NODE, str(probe), str(script)],
        capture_output=True,
        text=True,
        encoding="utf-8",
        timeout=60,
        check=False,
    )
    assert result.returncode == 0, result.stderr
    return cast(dict[str, Any], json.loads(result.stdout))


def test_the_shipped_update_script_is_opt_in_one_request_per_click_and_truthful(
    tmp_path: Path,
) -> None:
    report = _run_probe(tmp_path)
    initial = cast(dict[str, Any], report["initial"])
    assert initial["frames"] == 0, "loading the script must not send a frame"
    assert initial["state"] == "idle"
    assert "点「检查更新」" in str(initial["text"])
    assert "已是最新" not in str(initial["text"])
    assert initial["disabled"] is False

    steps = {str(step["label"]): step for step in cast(list[dict[str, Any]], report["steps"])}

    available = steps["available"]
    clicked = cast(dict[str, Any], available["afterClick"])
    assert clicked["frames"] == 1
    assert clicked["lastMethod"] == "app.update.check"
    assert clicked["lastParams"] == {}
    assert clicked["state"] == "checking"
    assert clicked["text"] == "正在检查更新…"
    assert clicked["disabled"] is True and clicked["busy"] == "true"
    replied = cast(dict[str, Any], available["afterReply"])
    assert replied["frames"] == 1, (
        "the in-flight guard (not only the disabled button) drops a 2nd call"
    )
    assert replied["state"] == "update-available"
    assert replied["text"] == "有新版 0.6.0。"
    assert replied["command"] == UPGRADE_COMMAND
    assert replied["commandHidden"] is False
    assert replied["disabled"] is False and replied["busy"] == ""

    current = cast(dict[str, Any], steps["up-to-date"]["afterReply"])
    assert current["frames"] == 2
    assert current["state"] == "up-to-date"
    assert "已是最新" in str(current["text"])
    assert current["command"] == "" and current["commandHidden"] is True

    # D4: an up-to-date answer with no latestVersion is not confirmation — it must not say
    # 「已是最新」 at all (the page re-checks the field, not just the state string).
    unconfirmed = cast(dict[str, Any], steps["up-to-date-without-version"]["afterReply"])
    assert unconfirmed["frames"] == 3
    assert unconfirmed["state"] == "unknown"
    assert "查不到" in str(unconfirmed["text"])
    assert "没有给出发布版本" in str(unconfirmed["text"])
    assert "已是最新" not in str(unconfirmed["text"])
    assert unconfirmed["command"] == "" and unconfirmed["commandHidden"] is True

    for label, frames in (
        ("unknown-offline", 4),
        ("unknown-blocked", 5),
        ("frame-error", 6),
        ("unknown-state", 7),
        ("missing-command", 8),
        ("missing-latest", 9),
        ("unknown-reason", 10),
    ):
        snap = cast(dict[str, Any], steps[label]["afterReply"])
        assert snap["frames"] == frames, label
        assert snap["state"] == "unknown", label
        assert "查不到" in str(snap["text"]), label
        assert "已是最新" not in str(snap["text"]), f"{label} must not read as up to date"
        assert snap["command"] == "" and snap["commandHidden"] is True, label
        assert snap["disabled"] is False, label

    assert "拦截" in str(steps["unknown-blocked"]["afterReply"]["text"])
    assert "错误文案[INTERNAL]" in str(steps["frame-error"]["afterReply"]["text"])
    assert "无法识别" in str(steps["unknown-state"]["afterReply"]["text"])
    assert "升级命令" in str(steps["missing-command"]["afterReply"]["text"])
    assert "无法识别" in str(steps["missing-latest"]["afterReply"]["text"])
    assert "原因不明" in str(steps["unknown-reason"]["afterReply"]["text"])

    not_ready = cast(dict[str, Any], steps["not-ready"]["afterClick"])
    assert not_ready["frames"] == 10, "a disconnected request sends no frame"
    assert not_ready["state"] == "unknown"
    assert "内核尚未就绪" in str(not_ready["text"])
    assert "已是最新" not in str(not_ready["text"])
    assert not_ready["disabled"] is False and not_ready["busy"] == ""

    recovered = cast(dict[str, Any], steps["recovers"]["afterReply"])
    assert recovered["frames"] == 11
    assert recovered["state"] == "update-available"
    assert recovered["text"] == "有新版 0.6.0。"
