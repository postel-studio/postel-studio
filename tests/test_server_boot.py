"""S1 · 内核存活即可见的验收测试。

约定：**每个用例都用临时 `POSTEL_HOME`**（`tests/conftest.py` 兜底 + 用例内显式传入），
绝不让测试碰到真实的 `~/.postel`。集成用例起**真实子进程**并打**真实 HTTP**，不用 mock。
"""

from __future__ import annotations

import contextlib
import errno
import json
import os
import signal
import socket
import sqlite3
import subprocess
import sys
import time
import urllib.request
from collections.abc import Iterator
from pathlib import Path

import pytest

from postel_studio import __version__
from postel_studio.api.app import API_VERSION, health
from postel_studio.api.server import listen
from postel_studio.storage.db import SCHEMA_VERSION
from postel_studio.storage.paths import (
    ERR_ALREADY_RUNNING,
    KernelBootError,
    acquire_lock,
    pid_alive,
)

REPO_ROOT = Path(__file__).resolve().parents[1]
# 用与用户相同的控制台入口（`postel-studio`），而不是 `python -m`——更贴近用户路径。
# 入口脚本与 `sys.executable` 在同一个 bin 目录，所以用它的兄弟路径而不是裸命令名（不靠 PATH）。
CLI_BIN = Path(sys.executable).with_name("postel-studio")
LOCK_NAME = "kernel.lock"
SERVER_NAME = "server.json"
BOOT_TIMEOUT = 30.0
#: 等内核**自己**退出（SIGTERM → 清理 → 退出）。这不是在测速度，是在测"它会不会退"：
#: 并行跑全量（`-n auto`，14 个 worker 抢 CPU）时 15 秒会被吃满，实测偶发把一次干净的退出判成
#: 「没有在超时内退出」。给足 45 秒；真回归（信号被忽略）仍然是秒级的失败，只是上限放宽。
EXIT_TIMEOUT = 45.0


def _serve_env(home: Path) -> dict[str, str]:
    """把 `HOME` 一起指到临时目录：万一环境变量没生效，也不会落到真实 `~/.postel`。"""
    env = dict(os.environ)
    env["POSTEL_HOME"] = str(home)
    env["HOME"] = str(home)
    env.pop("PYTHONPATH", None)
    return env


def _spawn(home: Path, *args: str) -> subprocess.Popen[str]:
    """起真实 CLI 子进程。参数是字面量列表，不经 shell。"""
    assert CLI_BIN.exists(), f"找不到 CLI 入口：{CLI_BIN}"
    return subprocess.Popen(
        [str(CLI_BIN), *args],
        cwd=REPO_ROOT,
        env=_serve_env(home),
        stdin=subprocess.DEVNULL,
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
        text=True,
    )


def _stop(proc: subprocess.Popen[str], sig: int = signal.SIGTERM) -> int:
    """发信号并等进程自己退出；不退出就强杀，避免测试留下残留进程。"""
    if proc.poll() is None:
        proc.send_signal(sig)
    try:
        proc.wait(timeout=EXIT_TIMEOUT)
    except subprocess.TimeoutExpired:  # pragma: no cover - 只在实现回归时触发
        proc.kill()
        proc.wait(timeout=EXIT_TIMEOUT)
        raise AssertionError("内核收到信号后没有在超时内退出（可能有残留进程）") from None
    return proc.returncode


def _read_json(path: Path) -> dict[str, object]:
    """读一个 JSON 对象；内容不是对象时直接失败（比让它当 Any 往下流更早暴露）。"""
    data = json.loads(path.read_text(encoding="utf-8"))
    assert isinstance(data, dict), f"{path} 不是 JSON 对象"
    return data


def _read_server_info(home: Path) -> dict[str, object]:
    """server.json 必须已经存在（配合 kernel 夹具使用）。"""
    path = home / SERVER_NAME
    assert path.exists(), f"server.json 没有出现：{path}"
    return _read_json(path)


def _wait_for_server(home: Path, expect_pid: int | None = None) -> dict[str, object]:
    """等 `server.json` 出现并解析出端口。

    给了 `expect_pid` 时要求文件里就是**这个进程**：内核先清残留、再原子写新文件，
    所以「文件是我写的」才能保证端口是我的（否则会照着一个陈旧文件去连）。
    """
    path = home / SERVER_NAME
    deadline = time.monotonic() + BOOT_TIMEOUT
    while time.monotonic() < deadline:
        if path.exists():
            try:
                info = _read_json(path)
            except json.JSONDecodeError:  # pragma: no cover - 原子写不该出现半截
                time.sleep(0.05)
                continue
            if expect_pid is None or info.get("pid") == expect_pid:
                return info
        time.sleep(0.05)
    raise AssertionError(f"{BOOT_TIMEOUT}s 内没等到属于 pid={expect_pid} 的 server.json")


def _get(url: str) -> tuple[int, str]:
    with urllib.request.urlopen(url, timeout=5) as resp:
        return resp.status, resp.read().decode("utf-8")


@pytest.fixture
def home(state_home: Path) -> Iterator[Path]:
    """本用例专属的临时状态根。`POSTEL_HOME` 由 conftest 的 `state_home` 设置。

    测试自己是库函数的调用方（单元用例），所以这里只要路径；子进程另有 `HOME` 兜底
    （见 `_serve_env`）。绝不能用 monkeypatch 去 patch `Path.home`：它是全进程状态，
    而本模块起的是**真实子进程**，patch 只会在测试进程里生效、反而掩盖问题。
    """
    yield state_home


@pytest.fixture
def kernel(home: Path) -> Iterator[subprocess.Popen[str]]:
    """起一个真实内核，等它写 server.json，退出时确保进程被收掉。"""
    proc = _spawn(home, "serve", "--port", "0")
    try:
        _wait_for_server(home, proc.pid)
        yield proc
    finally:
        if proc.poll() is None:
            _stop(proc)


def _free_port() -> int:
    """给「端口被占」用例找一个确定的空闲端口（不是内核用的 0 号分配）。"""
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as s:
        s.bind(("127.0.0.1", 0))
        return int(s.getsockname()[1])


# ---------------------------------------------------------------------------
# 1. 真实子进程：黑盒验收（AC1 AC2 AC3 AC4）
# ---------------------------------------------------------------------------


def test_serve_writes_server_json_and_serves_health(kernel: subprocess.Popen[str], home: Path):
    info = _read_server_info(home)

    assert info["host"] == "127.0.0.1"
    assert isinstance(info["port"], int)
    assert info["port"] > 0
    assert info["pid"] == kernel.pid
    assert info["apiVersion"] == API_VERSION
    assert info["version"] == __version__

    # 端口确实是内核分给我们的：进程存活且能应答
    assert kernel.poll() is None
    status, body = _get(f"http://{info['host']}:{info['port']}/api/health")
    assert status == 200
    payload = json.loads(body)
    assert payload["status"] == "ok"
    assert payload["version"] == __version__
    assert payload["apiVersion"] == API_VERSION
    assert payload["pid"] == kernel.pid
    assert payload["stateRoot"] == str(home.resolve())

    # AC4：正常停止后 server.json 被删
    assert _stop(kernel) == 0
    assert not (home / SERVER_NAME).exists()


def test_page_shows_version_and_state_root(kernel: subprocess.Popen[str], home: Path):
    info = _read_server_info(home)
    _, body = _get(f"http://{info['host']}:{info['port']}/")

    assert "内核存活" in body
    assert __version__ in body
    assert str(home.resolve()) in body


def test_server_json_does_not_carry_secrets_or_token(kernel: subprocess.Popen[str], home: Path):
    """05-security §4.1：`server.json` 落盘内容不得是可直接用的凭据。"""
    raw = (home / SERVER_NAME).read_text(encoding="utf-8")
    assert "token" not in raw.lower().replace("tokenfingerprint", "")
    assert len(home.joinpath("token").read_text(encoding="utf-8")) >= 64
    _stop(kernel)


def test_sigterm_deletes_server_json_and_leaves_no_process(
    kernel: subprocess.Popen[str], home: Path
):
    info = _read_server_info(home)
    assert (home / SERVER_NAME).exists()

    assert _stop(kernel, signal.SIGTERM) == 0
    assert not (home / SERVER_NAME).exists()
    assert not (home / LOCK_NAME).exists()
    assert not pid_alive(int(str(info["pid"])))


def test_sigint_deletes_server_json_and_leaves_no_process(
    kernel: subprocess.Popen[str], home: Path
):
    """AC4 的 Ctrl+C 路径。"""
    _read_server_info(home)
    assert _stop(kernel, signal.SIGINT) == 0
    assert not (home / SERVER_NAME).exists()
    assert not (home / LOCK_NAME).exists()


def test_stdout_prints_clickable_loopback_url(kernel: subprocess.Popen[str], home: Path):
    info = _read_server_info(home)
    assert kernel.stdout is not None
    # 先停掉内核（stdout 是管道，readline 只有拿到全部输出才不会阻塞）
    _stop(kernel)
    lines = kernel.stdout.read().splitlines()
    url = f"http://127.0.0.1:{info['port']}"
    assert any(line.strip().endswith(url) for line in lines), lines
    assert all("0.0.0.0" not in line for line in lines)


def test_server_json_mode_is_600_and_state_root_is_700(kernel: subprocess.Popen[str], home: Path):
    info_path = home / SERVER_NAME
    lock_path = home / LOCK_NAME
    assert os.stat(info_path).st_mode & 0o777 == 0o600
    assert os.stat(lock_path).st_mode & 0o777 == 0o600
    assert os.stat(home).st_mode & 0o777 == 0o700
    assert os.stat(home / "token").st_mode & 0o777 == 0o600
    _stop(kernel)


# ---------------------------------------------------------------------------
# 2. AC5：锁与存活判定
# ---------------------------------------------------------------------------


def test_refuses_to_start_when_lock_pid_is_alive(home: Path):
    home.mkdir(parents=True, exist_ok=True)
    # 当前测试进程自己，必然存活
    (home / LOCK_NAME).write_text(json.dumps({"pid": os.getpid()}), encoding="utf-8")

    proc = _spawn(home, "serve", "--port", "0")
    try:
        stdout, stderr = proc.communicate(timeout=EXIT_TIMEOUT)
    finally:
        if proc.poll() is None:  # pragma: no cover
            proc.kill()

    assert proc.returncode != 0
    assert ERR_ALREADY_RUNNING in stderr
    assert str(os.getpid()) in stderr
    # 拒绝启动时不得改动已有的锁，也不得写出 server.json
    assert json.loads((home / LOCK_NAME).read_text(encoding="utf-8"))["pid"] == os.getpid()
    assert not (home / SERVER_NAME).exists()
    assert stdout == ""


def test_overwrites_stale_lock_when_pid_is_dead(home: Path):
    home.mkdir(parents=True, exist_ok=True)
    dead_pid = 2_147_000_000  # 大于 /proc/sys/kernel/pid_max，必然不存在
    assert not pid_alive(dead_pid)
    lock = home / LOCK_NAME
    lock.write_text(json.dumps({"pid": dead_pid}), encoding="utf-8")
    # 顺带留一个坏掉的旧 server.json，证明也能被覆盖
    (home / SERVER_NAME).write_text('{"pid": 1, "port": "oops"}', encoding="utf-8")

    proc = _spawn(home, "serve", "--port", "0")
    try:
        info = _wait_for_server(home, proc.pid)
        assert info["port"] != "oops"
        assert json.loads(lock.read_text(encoding="utf-8"))["pid"] == proc.pid
        status, _ = _get(f"http://127.0.0.1:{info['port']}/api/health")
        assert status == 200
        assert _stop(proc) == 0
    finally:
        if proc.poll() is None:  # pragma: no cover
            proc.kill()
    assert not lock.exists()
    assert not (home / SERVER_NAME).exists()


def test_interrupted_startup_exits_zero_and_cleans_up(
    home: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """S19 修的老洞：建设期被打断的 syscall 不能让内核带 traceback 退出。

    真实的触发是「刚启动就 SIGTERM」：信号处理器只记账不抛异常，但被打断的 `chmod`
    （`create_app` → `migrate` → `_chmod(state.db)`）会抛 `InterruptedError`——PEP 475 的
    自动重试不覆盖它。修之前：退出码 1 + 盘上留下 `server.json` 与令牌。

    这里用真实的 `_run()` + 真实的 socket，只把 `create_app` 换成「抛 EINTR」，
    这样不依赖时序、也不真的给 pytest 装信号处理器。
    """
    from postel_studio.api import server as srv

    home.mkdir(parents=True, exist_ok=True)
    monkeypatch.setattr(srv, "_install_signal_handlers", lambda: None)

    def interrupted(*_args: object, **_kwargs: object) -> None:
        raise InterruptedError(4, "Interrupted system call")

    monkeypatch.setattr(srv, "create_app", interrupted)
    sock = srv.listen(0)
    try:
        assert srv._run(home, sock) == 0
    finally:
        srv._BUILDING.clear()
        sock.close()

    assert not (home / SERVER_NAME).exists(), "被打断的启动留下了 server.json"
    assert not (home / "token").exists(), "被打断的启动留下了令牌"


# ---------------------------------------------------------------------------
# 3c. C01：就绪标记（server.json）必须晚于 state.db 迁移
#
# 客户端把 server.json 当「内核已可用」的唯一信号（02b §2.1）；`gateway_util.Kernel`、
# 页面和 CLI 一看见它就开始读写库。修复前 `_run` 的顺序是
#   write_token + write_server_info → create_app()（迁移在后者里）
# 于是存在「标记已在、schema 还是 v0」的窗口：`test_recovery.py::`
# `test_real_kernel_restart_interrupts_half_done_task` 恰在这个窗口里 SIGKILL 第一任内核，
# 下一任内核读到半套 schema —— CI 实测 `no such table: worktree_leases`（见 06-pitfalls T60）。
# ---------------------------------------------------------------------------


def _db_user_version(db_path: Path) -> int:
    """读 `state.db` 的 `PRAGMA user_version`（只读；库可能正被内核持有）。"""
    conn = sqlite3.connect(db_path)
    try:
        return int(conn.execute("PRAGMA user_version").fetchone()[0])
    finally:
        conn.close()


def _db_table_names(db_path: Path) -> set[str]:
    conn = sqlite3.connect(db_path)
    try:
        return {
            str(row[0])
            for row in conn.execute("SELECT name FROM sqlite_master WHERE type = 'table'")
        }
    finally:
        conn.close()


def test_readiness_marker_waits_for_schema_migration(home: Path) -> None:
    """C01：`server.json` 只能在 `state.db` 迁移**提交**之后发布（确定性复现窗口）。

    确定性来自一把**外部写锁**：测试先 `BEGIN IMMEDIATE` 拿住 `state.db`，内核的迁移因此
    可以开始、但提交不了。「令牌已写 + 标记已出现」于是等价于「标记早于迁移提交」——不靠
    kill 的时机、也不靠概率（修复前这条用例**必定**红：标记紧跟令牌就写出来了）。

    释放写锁后还要证明另一半：迁移继续完成、内核正常就绪、库是当前 schema——写锁不能让
    内核永远起不来，修复也不能把「不发布标记」做成「从不发布标记」。
    """
    home.mkdir(parents=True, exist_ok=True)
    db_path = home / "state.db"
    blocker = sqlite3.connect(db_path)
    proc: subprocess.Popen[str] | None = None
    try:
        # 先在测试进程里把库设成 WAL（内核 `_connect` 也会设），再拿写锁。
        blocker.execute("PRAGMA journal_mode=WAL")
        blocker.execute("BEGIN IMMEDIATE")  # 迁移能读、不能提交
        proc = _spawn(home, "serve", "--port", "0")
        # 令牌是建设期的第一步（两个版本的实现都在 create_app 之前写它）：它出现 = 窗口已打开。
        deadline = time.monotonic() + BOOT_TIMEOUT
        while not (home / "token").exists():
            assert proc.poll() is None, f"内核在写令牌之前就退出了：{proc.returncode}"
            assert time.monotonic() < deadline, f"{BOOT_TIMEOUT}s 内没等到内核写 token"
            time.sleep(0.01)
        # 修复前 write_server_info 紧跟 write_token（毫秒级）；给足 0.5s 再判定「提前发布」。
        marker_deadline = time.monotonic() + 0.5
        while time.monotonic() < marker_deadline and not (home / SERVER_NAME).exists():
            time.sleep(0.01)
        published_before_migration = (home / SERVER_NAME).exists()
        # 写锁还在我们手里 → 库一定没迁移过。标记若存在，只可能是迁移之前写的。
        version_while_locked = int(blocker.execute("PRAGMA user_version").fetchone()[0])
        assert version_while_locked < SCHEMA_VERSION, (
            f"前置条件不成立：测试进程握着写锁，state.db 却已是 v{version_while_locked}"
        )
        assert not published_before_migration, (
            "server.json 先于 state.db 迁移发布（C01）：客户端在这条窗口里 SIGKILL 内核，"
            "下一任内核会读到半套 schema（CI 实测 no such table: worktree_leases）"
        )
    finally:
        with contextlib.suppress(sqlite3.Error):
            blocker.rollback()
        blocker.close()
    try:
        # 释放写锁后：迁移必须完成、内核必须就绪、库必须是当前版本。
        info = _wait_for_server(home, proc.pid)
        assert info["pid"] == proc.pid
        assert _db_user_version(db_path) == SCHEMA_VERSION
        assert {"repos", "worktree_leases"} <= _db_table_names(db_path)
        assert _stop(proc) == 0
    finally:
        if proc.poll() is None:  # pragma: no cover - 只在实现回归时触发
            proc.kill()
            proc.wait(timeout=EXIT_TIMEOUT)
    assert not (home / SERVER_NAME).exists()


def test_readiness_marker_is_published_after_create_app(
    home: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """C01 的**顺序契约**（进程内、可被反向注入）：`create_app()`（含迁移）早于标记。

    与 `test_readiness_marker_waits_for_schema_migration` 互补：那条从外部证明「迁移没提交
    就看不到标记」，这条把两次调用的先后钉死，并在**每次调用处**读一次 `PRAGMA user_version`。
    任何「先写标记、再迁移」的改法都会让顺序或版本对上不去。

    反向注入：`tests/test_reverse_checks.py` 的 C01 条目把这两段换回旧顺序，本用例必须红。
    """
    from postel_studio.api import server as srv
    from postel_studio.api.app import create_app as real_create_app

    home.mkdir(parents=True, exist_ok=True)
    db_path = home / "state.db"
    observed: list[tuple[str, int]] = []

    def spy_create_app(ws_path: str, *, host: str = "127.0.0.1", port: int = 0) -> object:
        app = real_create_app(ws_path, host=host, port=port)
        observed.append(("create_app", _db_user_version(db_path)))
        return app

    def spy_write_server_info(info: dict[str, object]) -> None:
        observed.append(("marker", _db_user_version(db_path)))

    monkeypatch.setattr(srv, "_install_signal_handlers", lambda: None)
    monkeypatch.setattr(srv, "_prepare_kernel_log", lambda: None)
    monkeypatch.setattr(srv, "create_app", spy_create_app)
    monkeypatch.setattr(srv, "write_server_info", spy_write_server_info)
    monkeypatch.setattr("uvicorn.Server.run", lambda self, sockets=None: None)
    srv._STOP.clear()
    sock = srv.listen(0)
    try:
        assert srv._run(home, sock) == 0
    finally:
        srv._BUILDING.clear()
        sock.close()

    assert [step for step, _version in observed] == ["create_app", "marker"], (
        f"就绪标记必须是 `create_app()`（内含 schema 迁移）之后的一步（C01），实际顺序：{observed}"
    )
    assert [version for _step, version in observed] == [SCHEMA_VERSION, SCHEMA_VERSION], (
        f"发布就绪标记时 state.db 必须已是当前版本（{SCHEMA_VERSION}），实际：{observed}"
    )


def test_garbage_lock_is_treated_as_stale(home: Path):
    """坏锁（非 JSON）不得让内核永远起不来。"""
    home.mkdir(parents=True, exist_ok=True)
    (home / LOCK_NAME).write_text("not-json", encoding="utf-8")

    proc = _spawn(home, "serve", "--port", "0")
    try:
        _wait_for_server(home, proc.pid)
        assert _stop(proc) == 0
    finally:
        if proc.poll() is None:  # pragma: no cover
            proc.kill()


def test_executable_port_refuses_busy_port(home: Path):
    """显式端口被占时给出稳定错误码，而不是栈。"""
    blocker = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
    blocker.bind(("127.0.0.1", 0))
    blocker.listen(1)
    port = int(blocker.getsockname()[1])
    try:
        proc = _spawn(home, "serve", "--port", str(port))
        _, stderr = proc.communicate(timeout=EXIT_TIMEOUT)
        assert proc.returncode != 0
        assert "LISTEN_FAILED" in stderr
        assert not (home / LOCK_NAME).exists()
        assert not (home / SERVER_NAME).exists()
    finally:
        blocker.close()


def test_rejects_host_other_than_loopback(home: Path):
    """AC3 的硬约束：命令行不给绑 0.0.0.0 的口子。"""
    proc = _spawn(home, "serve", "--host", "0.0.0.0")
    _, stderr = proc.communicate(timeout=EXIT_TIMEOUT)
    assert proc.returncode != 0
    assert "HOST_NOT_ALLOWED" in stderr
    assert not home.exists()


# ---------------------------------------------------------------------------
# 3. 进程内小单元（真实的 socket / 文件操作，不 mock）
# ---------------------------------------------------------------------------


def test_acquire_lock_overwrites_when_forced(home: Path, capsys: pytest.CaptureFixture[str]):
    home.mkdir(parents=True, exist_ok=True)
    lock = home / LOCK_NAME
    lock.write_text(json.dumps({"pid": os.getpid()}), encoding="utf-8")

    acquire_lock(lock, force=True)

    assert json.loads(lock.read_text(encoding="utf-8"))["pid"] == os.getpid()
    assert "警告" in capsys.readouterr().err


def test_listen_binds_loopback_and_accepts_kernel_assigned_port():
    sock = listen(0)
    try:
        host, port = sock.getsockname()[:2]
        assert host == "127.0.0.1"
        assert port > 0
    finally:
        sock.close()


def test_pid_alive_rejects_non_positive_values():
    """`kill(-1, 0)` 会扩成「信号发给所有进程」，必须挡在门外。"""
    assert not pid_alive(0)
    assert not pid_alive(-1)


# ---------------------------------------------------------------------------
# 3b. T3（#38）：SIGKILL 之后同一个**固定端口**必须能立刻重启
#
# 旧内核被 SIGKILL 时，它 accept 过的连接由内核侧发 FIN，在服务端口上留下
# FIN_WAIT_2（浏览器标签页还开着、连接没收尾）或 TIME_WAIT（对端随后 close）。
# 新 listener 的 `SO_REUSEADDR` 是能不能 bind 同一端口的**唯一**开关——所以每条用例都先把
# 「不带它时 bind 撞 EADDRINUSE」当控制断言，证明这一档阻断真的在这台机器上存在。
# 实测记录与为什么不用 SO_REUSEPORT：06-pitfalls T3。
# ---------------------------------------------------------------------------

# 子进程用**真的** `listen(0)` 挑端口、accept 一条连接，然后睡到被 SIGKILL。
# 只写两个 marker 文件（避免 parent 解析 stdout 的时序问题），端口由内核分配（无找空闲端口的竞态）。
_CHILD_LISTENER = (
    "import sys\n"
    "import time\n"
    "from pathlib import Path\n"
    "from postel_studio.api.server import listen\n"
    "\n"
    "marker = Path(sys.argv[1])\n"
    "sock = listen(0)\n"
    "(marker / 'port').write_text(str(sock.getsockname()[1]), encoding='utf-8')\n"
    "sock.accept()\n"
    "(marker / 'accepted').write_text('1', encoding='utf-8')\n"
    "time.sleep(120)\n"
)


def _wait_for_marker(proc: subprocess.Popen[str], marker: Path, timeout: float = 15.0) -> str:
    """等子进程写出 marker；子进程提前退出时带上它的 stderr 失败（不干等超时）。"""
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        if marker.exists():
            text = marker.read_text(encoding="utf-8")
            if text:
                return text
        if proc.poll() is not None:
            stderr = proc.stderr.read() if proc.stderr is not None else ""
            raise AssertionError(f"listener 子进程提前退出 rc={proc.returncode}：{stderr[-800:]}")
        time.sleep(0.02)
    raise TimeoutError(f"{marker.name} 在 {timeout}s 内没有出现")


def _kill_listener_after_accepting(tmp_path: Path) -> tuple[int, socket.socket]:
    """真 listener → 真客户端连上并被 accept → SIGKILL。返回 (固定端口, 仍握着的客户端)。"""
    marker = tmp_path / "t3"
    marker.mkdir()
    proc = subprocess.Popen(
        [sys.executable, "-c", _CHILD_LISTENER, str(marker)],
        stdin=subprocess.DEVNULL,
        stdout=subprocess.DEVNULL,
        stderr=subprocess.PIPE,
        text=True,
    )
    try:
        port = int(_wait_for_marker(proc, marker / "port"))
        client = socket.create_connection(("127.0.0.1", port), timeout=5)
        assert _wait_for_marker(proc, marker / "accepted") == "1"
        proc.send_signal(signal.SIGKILL)
        proc.wait(timeout=10)
    except BaseException:
        if proc.poll() is None:
            proc.kill()
            proc.wait(timeout=10)
        raise
    return port, client


def _control_bind_is_blocked(port: int) -> None:
    """控制断言：**不带** SO_REUSEADDR 的 bind 必须被旧连接挡住（否则这一档不可复现）。"""
    blocker = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
    try:
        blocker.bind(("127.0.0.1", port))
    except OSError as exc:
        assert exc.errno == errno.EADDRINUSE, f"阻塞原因不是 EADDRINUSE：{exc}"
    else:
        blocker.close()
        pytest.skip(
            "kernel left no conflicting socket on the service port; "
            "T3 is not reproducible on this platform/kernel"
        )
    finally:
        blocker.close()


def _restart_on_fixed_port(port: int) -> None:
    """走真的内核路径（`listen()` 带 SO_REUSEADDR）重启同一固定端口。"""
    reused: socket.socket | None = None
    error: KernelBootError | None = None
    try:
        reused = listen(port)
    except KernelBootError as exc:  # 反向注入去掉 SO_REUSEADDR 时走到这里
        error = exc
    # 断言放在 except 之外：失败原因必须落在断言上，而不是把异常再抛一遍
    assert error is None, f"SIGKILL 之后同一固定端口无法重启（T3 回归）：{error}"
    assert reused is not None
    try:
        assert reused.getsockname()[1] == port
    finally:
        reused.close()


def _wait_for_time_wait(port: int, timeout: float = 5.0) -> bool:
    """等旧连接落入 TIME_WAIT（`/proc/net/tcp` 状态 06，本地端口 = port）。Linux only。"""
    table = Path("/proc/net/tcp")
    if not table.exists():
        return False
    wanted = f":{port:04X}"
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        for line in table.read_text(encoding="utf-8").splitlines()[1:]:
            fields = line.split()
            if len(fields) > 3 and fields[1].endswith(wanted) and fields[3] == "06":
                return True
        time.sleep(0.02)
    return False


@pytest.mark.skipif(
    sys.platform != "linux",
    reason="T3 的 SO_REUSEADDR/TIME_WAIT 行为在 Linux 上实测；其它平台未验证（显式跳过）",
)
def test_restart_on_same_fixed_port_after_sigkill_with_open_connection(tmp_path: Path) -> None:
    """T3（#38）：标签页仍开着（旧连接 FIN_WAIT_2 / 客户端 CLOSE_WAIT）→ 同端口重启成功。"""
    port, client = _kill_listener_after_accepting(tmp_path)
    try:
        client.settimeout(5.0)
        assert client.recv(1) == b"", "被 SIGKILL 的旧内核没有发 FIN；用例前置不成立"
        _control_bind_is_blocked(port)  # 阻断真的存在 —— 不是 SO_REUSEADDR 白送的
        _restart_on_fixed_port(port)
    finally:
        client.close()


@pytest.mark.skipif(
    sys.platform != "linux",
    reason="T3 的 SO_REUSEADDR/TIME_WAIT 行为在 Linux 上实测；其它平台未验证（显式跳过）",
)
def test_restart_on_same_fixed_port_after_sigkill_when_old_connection_closes(
    tmp_path: Path,
) -> None:
    """T3（#38）：旧连接收到 FIN 后对端 close → 服务端口进 TIME_WAIT → 同端口重启成功。"""
    port, client = _kill_listener_after_accepting(tmp_path)
    try:
        client.settimeout(5.0)
        assert client.recv(1) == b"", "被 SIGKILL 的旧内核没有发 FIN；用例前置不成立"
        client.close()  # 对端 FIN → 旧连接的主动关闭方（旧内核）进 TIME_WAIT
        if not _wait_for_time_wait(port):
            pytest.skip("TIME_WAIT 未在 /proc/net/tcp 出现：这台机器复现不了 T3 的这一档")
        _restart_on_fixed_port(port)
    finally:
        client.close()


# ---------------------------------------------------------------------------
# 4. health 内容：直接调路由函数（不起子进程的快速路径）
# ---------------------------------------------------------------------------


def test_health_payload_contains_version_and_state_root(home: Path):
    payload = health()

    assert payload["version"] == __version__
    assert payload["apiVersion"] == API_VERSION
    assert payload["stateRoot"] == str(home.resolve())
    assert payload["status"] == "ok"
