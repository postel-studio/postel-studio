"""S19 `doctor` 的验收：九项检查的判据、只读承诺、日志轮转与脱敏。

规格见 `docs/design/issues/S19-doctor.md`（D1…D9）。这里守三件事：

1. **判据**——每个 `check_*` 的三种状态各来一次（`ok / warn / fail` 不是装饰）；
2. **只读**——`state.db` 的 mtime 与 sha256 前后一致，状态根不存在时**一个字节都不建**；
3. **日志**——`0600` 的文件、`0700` 的目录、轮转之后仍然是 `0600`，凭据擦成定长。

测试里**不出现连续的真实令牌形态**：`gate_secrets` 会扫暂存区，`"ghp_" + "a" * 30`
是既有写法（`test_states.py` 同款）。
"""

from __future__ import annotations

import hashlib
import json
import logging
import os
import shutil
import socket
import sqlite3
import stat
import time
from collections.abc import Iterator
from pathlib import Path

import pytest

from postel_studio import logging as log_sink
from postel_studio import main
from postel_studio.diagnostics import (
    CHECKS,
    FAIL,
    OK,
    WARN,
    Check,
    check_agent,
    check_db,
    check_env,
    check_git,
    check_kernel,
    check_logs,
    check_port,
    check_repos,
    check_state,
    collect,
    render,
    run,
)
from postel_studio.domain.models import Repo
from postel_studio.storage import db as state_db
from postel_studio.storage import paths

from .gateway_util import Kernel

# 五项非 ok 的检查里各有它自己的修复建议；这里只列标题，够定位是哪一项漏了。
TITLES = ("状态根", "内核", "端口", "数据库", "仓库", "git", "原生 runtime", "日志", ".env 权限")


@pytest.fixture(autouse=True)
def _isolated_home(state_home: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    """每个用例一个独立状态根（`conftest.state_home` 已经改好 `POSTEL_HOME`）。"""
    monkeypatch.chdir(Path(__file__).resolve().parents[1])
    return state_home


def _make_v6_db(path: Path) -> None:
    """造一个真实的 v6 库（用产品自己的迁移，不手抄 DDL）。"""
    path.parent.mkdir(parents=True, exist_ok=True)
    store = state_db.RepoStore(path)
    store.close()


def _write_server_info(root: Path, **fields: object) -> None:
    root.mkdir(parents=True, exist_ok=True)
    (root / "server.json").write_text(json.dumps(fields), encoding="utf-8")


def _free_port() -> int:
    """拿一个「现在没人听」的端口：绑了再关，紧接着去连它必然失败。"""
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as sock:
        sock.bind(("127.0.0.1", 0))
        return int(sock.getsockname()[1])


@pytest.fixture
def listening() -> Iterator[socket.socket]:
    """一个真的在听的回环 socket（模拟活内核的端口）。"""
    sock = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
    sock.settimeout(0.5)
    sock.bind(("127.0.0.1", 0))
    sock.listen(8)
    try:
        yield sock
    finally:
        sock.close()


# ---------------------------------------------------------------------------
# 验收 1 / 2：九项齐全，非 ok 都带修复建议
# ---------------------------------------------------------------------------


def test_every_check_appears_in_output(capsys: pytest.CaptureFixture[str]) -> None:
    """九项检查一个都不能少：漏一项等于这个命令对那类故障是瞎的。"""
    run()
    out = capsys.readouterr().out
    assert f"状态根：{paths.state_root()}" in out
    for title in TITLES:
        assert f"· {title} —" in out, f"缺了「{title}」这一项：\n{out}"
    assert len(CHECKS) == len(TITLES) == 9


def test_warn_and_fail_carry_a_fix() -> None:
    """D1：非 ok 的项必须有一句能照着做的建议（空字符串 = 用户只知道坏了）。"""
    checks = collect()
    for check in checks:
        if check.status != OK:
            assert check.fix.strip(), f"{check.title} 没有修复建议"
    out = render(checks, paths.state_root())
    assert out.count("修复：") == sum(1 for c in checks if c.status != OK)


def test_ok_items_do_not_print_a_fix_line() -> None:
    """正常项不该占两行——十几行输出里塞九条「修复：无」就没人看了。"""
    out = render([Check("state", "状态根", OK, "在", "写了也不该显示")], Path("/tmp/x"))
    assert "修复：" not in out


# ---------------------------------------------------------------------------
# 验收 5：只读
# ---------------------------------------------------------------------------


def test_doctor_is_read_only(state_home: Path) -> None:
    """`state.db` 的 mtime 与 sha256 前后一致——这是「只读」唯一说得清的判据。

    内核的连接令牌与 `server.json` 也一并纳入：它们同样是用户数据，
    doctor 顺手改写一个 `server.json` 就等于伪造了「谁在听」。
    """
    state_home.mkdir(parents=True)
    _make_v6_db(state_home / "state.db")
    _write_server_info(state_home, host="127.0.0.1", port=_free_port(), pid=os.getpid())
    (state_home / "token").write_text("t" * 64, encoding="utf-8")

    watched = [state_home / "state.db", state_home / "server.json", state_home / "token"]
    before = [(p.stat().st_mtime_ns, hashlib.sha256(p.read_bytes()).hexdigest()) for p in watched]

    assert run() in (0, 1)

    after = [(p.stat().st_mtime_ns, hashlib.sha256(p.read_bytes()).hexdigest()) for p in watched]
    assert after == before


def test_doctor_does_not_create_state_root(state_home: Path) -> None:
    """`POSTEL_HOME` 指向不存在的路径时，doctor 连目录都不建（D2）。

    这条比「state.db 没变」更硬：自检命令不该在用户的盘上留下任何东西——
    否则「跑一下看看」本身就成了副作用。
    """
    assert not state_home.exists()
    assert run() == 0
    assert not state_home.exists(), "doctor 建了状态根"


def test_doctor_does_not_touch_bots_or_worktrees(state_home: Path) -> None:
    """`bots/` 与 `worktrees/` 连枚举都不做：里面的东西再怪也不该让自检变慢或出错。"""
    bots = state_home / "bots" / "0123456789ab" / "demo"
    bots.mkdir(parents=True)
    (bots / "charter.md").write_text("x\n", encoding="utf-8")
    before = (bots / "charter.md").stat().st_mtime_ns

    run()

    assert (bots / "charter.md").stat().st_mtime_ns == before
    assert sorted(p.name for p in (state_home / "bots" / "0123456789ab").iterdir()) == ["demo"]


# ---------------------------------------------------------------------------
# 验收 3：日志落盘（目录 / 文件 / 轮转）
# ---------------------------------------------------------------------------


def test_doctor_logs_one_line(state_home: Path) -> None:
    state_home.mkdir(parents=True)
    run()
    log_file = state_home / "logs" / "doctor.log"
    lines = log_file.read_text(encoding="utf-8").splitlines()
    assert len(lines) == 1
    assert "doctor:" in lines[0] and "9 项" in lines[0]


def test_log_file_and_dir_are_private(state_home: Path) -> None:
    """05 §4.1：`0700` 目录 + `0600` 文件。`umask` 022 下默认是 `0755/0644`（T38）。"""
    state_home.mkdir(parents=True)
    run()
    directory = state_home / "logs"
    assert stat.S_IMODE(directory.stat().st_mode) == 0o700
    assert stat.S_IMODE((directory / "doctor.log").stat().st_mode) == 0o600


def test_log_modes_match_state_root_modes() -> None:
    """日志模块不 import `paths`（同层不互指），两个常量靠这条对账，防止漂移。"""
    assert log_sink.DIR_MODE == paths.DIR_MODE
    assert log_sink.FILE_MODE == paths.FILE_MODE


def test_kernel_writes_its_log_file(tmp_path: Path) -> None:
    """内核也落一份 `logs/kernel.log`（D4/D6）：常驻进程出问题时，用户不该去翻终端。

    顺带守住 `0700` 目录 + `0600` 文件——这条走的是 `uvicorn` 的 dictConfig，
    而不是 `logging.open_log()`，两处都收紧到同一组权限才算数。
    """
    home = tmp_path / "home"
    home.mkdir()
    with Kernel(home) as kernel:
        assert kernel.get("/api/health").status_code == 200
        log_file = home / "logs" / "kernel.log"
        deadline = time.monotonic() + 5
        while time.monotonic() < deadline:
            if log_file.exists() and log_file.stat().st_size:
                break
            time.sleep(0.05)
        assert log_file.exists(), "内核没有写 logs/kernel.log"
        assert "Started server process" in log_file.read_text(encoding="utf-8")
        assert stat.S_IMODE(log_file.stat().st_mode) == 0o600
        assert stat.S_IMODE((home / "logs").stat().st_mode) == 0o700


def test_prepare_kernel_log_gives_up_when_the_file_cannot_be_created(
    state_home: Path,
) -> None:
    """D4 的前置探测：文件建不出来必须**当场**返回 `None`，不能留给 `dictConfig`。

    `serve` 原先只 `mkdir` 父目录；`logs/kernel.log` 被别的东西占着（这里是同名目录）时，
    `uvicorn.Config` 的 `dictConfig` 会抛 `ValueError: Unable to configure handler 'file'`，
    内核带 traceback 退出——恰好是 D4 承诺的反面。先探一次就没有这个窗口。
    """
    from postel_studio.api import server as srv

    (state_home / "logs" / "kernel.log").mkdir(parents=True)
    assert srv._prepare_kernel_log() is None
    handlers = srv.log_config(None).get("handlers")
    assert isinstance(handlers, dict) and "file" not in handlers


def test_kernel_starts_even_when_the_log_file_is_unusable(tmp_path: Path) -> None:
    """集成版：日志文件不可用 → 只打一行警告，内核照常服务（D4）。"""
    home = tmp_path / "home"
    (home / "logs" / "kernel.log").mkdir(parents=True)
    with Kernel(home) as kernel:
        assert kernel.get("/api/health").status_code == 200
        assert (home / "logs" / "kernel.log").is_dir(), "我们的探测把占位的目录弄掉了"


def test_rotation_keeps_private_modes(tmp_path: Path) -> None:
    """轮转出来的**新文件**也必须是 `0600`。

    父类滚动后重新 `open()`，权限由 `umask` 决定——实测过（umask 022 下三份都是 `0664`）：
    不改 `_open` 的话，日志从第一份起就是全组可读。
    """
    log_file = tmp_path / "logs" / "kernel.log"
    handler = log_sink.open_log(log_file, max_bytes=256, backup_count=2)
    record_args = ("x" * 80,)
    try:
        for _ in range(40):
            record = logging.LogRecord(
                "postel_studio.test", logging.INFO, __file__, 0, "%s", record_args, None
            )
            handler.handle(record)
    finally:
        handler.close()

    files = sorted((tmp_path / "logs").iterdir())
    assert (tmp_path / "logs" / "kernel.log.1").exists(), "没有轮转"
    assert len(files) <= 3, f"备份数超过 backup_count：{[p.name for p in files]}"
    for path in files:
        assert stat.S_IMODE(path.stat().st_mode) == 0o600, f"{path.name} 不是 0600"
        assert path.stat().st_size <= 1024


# ---------------------------------------------------------------------------
# 验收 4：脱敏（含长度泛化）
# ---------------------------------------------------------------------------


@pytest.mark.parametrize(
    "secret",
    [
        "ghp_" + "a" * 30,
        "ghp_" + "B1" * 20,
        "pypi-" + "c" * 45,
        "sk-" + "d" * 24,
        "AKIA" + "EFGHIJKLMNOPQRST",
        "github_pat_" + "e" * 24,
    ],
)
def test_credentials_are_redacted(secret: str) -> None:
    """两种出现方式都要擦：带 `token=` 前缀的，和**光秃秃露在行里**的。

    只测前缀那种是不够的——赋值规则（`token=…`）会替令牌形态挡住注入，
    于是「令牌正则被删」这条缺陷在测试里看不见（S19 #1 的反向注入就是这么发现的）。
    """
    for line in (f"token={secret} end", f"curl -H 'X-Auth: {secret}' end"):
        out = log_sink.redact(line)
        assert secret not in out, f"没擦掉：{line}"
        assert log_sink.REDACTED in out


def test_redaction_hides_the_length() -> None:
    """长度泛化：两个长度不同的令牌脱敏后**逐字节相同**，日志长度反推不出令牌长度。"""
    short = "ghp_" + "a" * 30
    long = "ghp_" + "b" * 44
    assert log_sink.redact(f"x {short} y") == log_sink.redact(f"x {long} y")


def test_redaction_is_idempotent() -> None:
    once = log_sink.redact("ticket=" + "f" * 32)
    assert log_sink.redact(once) == once


def test_bearer_value_is_redacted() -> None:
    """`Authorization: Bearer xxx` 只擦 "Bearer" 是假脱敏——**值**必须一起走。"""
    out = log_sink.redact("Authorization: Bearer abcd.efgh.ijkl")
    assert "abcd" not in out and log_sink.REDACTED in out


def test_log_lines_go_through_the_formatter(tmp_path: Path) -> None:
    """脱敏挂在 formatter 上，所以**任何** handler 都自动带上——用真实 handler 验一次。"""
    log_file = tmp_path / "logs" / "doctor.log"
    handler = log_sink.open_log(log_file, max_bytes=0)
    secret = "ghp_" + "z" * 32
    try:
        handler.handle(
            logging.LogRecord(
                "postel_studio.test", logging.INFO, __file__, 0, "带 %s 的一行", (secret,), None
            )
        )
    finally:
        handler.close()
    content = log_file.read_text(encoding="utf-8")
    assert secret not in content
    assert log_sink.REDACTED in content


# ---------------------------------------------------------------------------
# 边界矩阵：每项检查的 ok / warn / fail
# ---------------------------------------------------------------------------


def test_state_root_missing_is_warn_not_fail(state_home: Path) -> None:
    """全新安装内核本来就还没起：「不存在」是 warn（D1），否则第一次用就报错退出。"""
    check = check_state()
    assert check.status == WARN
    assert str(state_home) in check.detail


def test_state_root_group_readable_is_warn(state_home: Path) -> None:
    state_home.mkdir(parents=True)
    state_home.chmod(0o755)
    check = check_state()
    assert check.status == WARN
    assert "755" in check.detail
    assert "chmod 700" in check.fix


def test_state_root_without_owner_write_is_warn(state_home: Path) -> None:
    """`0500` 这类「组外看不到、自己也写不了」的根：D1 的 ok 列要求 `0700`。

    只看 `& 0o077` 会把它判成 ok——但内核在这种根里建不了 `state.db` 与 `logs/`，
    用户拿到一句「正常」然后绑定失败。
    """
    state_home.mkdir(parents=True)
    state_home.chmod(0o500)
    try:
        check = check_state()
    finally:
        state_home.chmod(0o700)
    assert check.status == WARN
    assert "缺读/写/进入权限" in check.detail
    assert "chmod 700" in check.fix


def test_state_root_not_a_directory_is_fail(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    blocker = tmp_path / "state"
    blocker.write_text("", encoding="utf-8")
    monkeypatch.setenv("POSTEL_HOME", str(blocker))
    check = check_state()
    assert check.status == FAIL
    assert check.fix


def test_warns_when_kernel_not_running() -> None:
    check = check_kernel()
    assert check.status == WARN
    assert "未运行" in check.detail


def test_stale_lock_is_warn(state_home: Path) -> None:
    """pid 已死的残留锁不是故障：`serve` 的 `O_EXCL` 分支会自动覆盖它。"""
    state_home.mkdir(parents=True)
    (state_home / "kernel.lock").write_text(json.dumps({"pid": 999_999_999}), encoding="utf-8")
    check = check_kernel()
    assert check.status == WARN
    assert "陈旧锁" in check.detail


def test_reports_alive_kernel(state_home: Path, listening: socket.socket) -> None:
    state_home.mkdir(parents=True)
    port = int(listening.getsockname()[1])
    (state_home / "kernel.lock").write_text(
        json.dumps({"pid": os.getpid(), "version": "0.0.0"}), encoding="utf-8"
    )
    _write_server_info(state_home, host="127.0.0.1", port=port, pid=os.getpid(), version="0.1.2")
    assert check_kernel().status == OK
    port_check = check_port()
    assert port_check.status == OK, port_check.detail
    assert str(port) in port_check.detail


def test_fails_when_server_json_port_is_closed(state_home: Path) -> None:
    """`server.json` 还在但端口连不上 = 内核没清场就没了，这是真故障。"""
    state_home.mkdir(parents=True)
    _write_server_info(state_home, host="127.0.0.1", port=_free_port(), pid=os.getpid())
    check = check_port()
    assert check.status == FAIL
    assert "重启内核" in check.fix


def test_port_check_only_dials_loopback(state_home: Path) -> None:
    """`server.json` 里的 host 不是回环地址就不拨号（05 §1.1：内核只绑回环）。"""
    state_home.mkdir(parents=True)
    _write_server_info(state_home, host="10.255.255.1", port=9)
    check = check_port()
    assert check.status == FAIL
    assert "不是回环地址" in check.detail


def test_reports_schema_version(state_home: Path) -> None:
    state_home.mkdir(parents=True)
    _make_v6_db(state_home / "state.db")
    check = check_db()
    assert check.status == OK
    assert f"schema v{state_db.SCHEMA_VERSION}" in check.detail


def test_fails_on_newer_schema(state_home: Path) -> None:
    """比代码新的库不能乱动：旧内核去迁移一个更新格式的库，后果是数据损坏。"""
    state_home.mkdir(parents=True)
    _make_v6_db(state_home / "state.db")
    with sqlite3.connect(state_home / "state.db") as conn:
        conn.execute("PRAGMA user_version = 99")
    check = check_db()
    assert check.status == FAIL
    assert "v99" in check.detail


def test_fails_on_corrupt_db(state_home: Path) -> None:
    state_home.mkdir(parents=True)
    (state_home / "state.db").write_bytes(b"this is not a sqlite database" * 40)
    check = check_db()
    assert check.status == FAIL
    assert "打不开" in check.detail


def test_locked_db_is_warn_and_never_suggests_deleting(
    state_home: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """内核正在写库时读者会被锁挡住——这是「忙」，不是「坏」。

    原来这一支走 fail，修复建议是「备份后删掉 state.db」：把一句健康的库当成损坏，
    而用户很可能真的照做（S19 的判据里 fail 只留给「打不开」）。
    """
    _make_v6_db(state_home / "state.db")

    def locked(_path: Path) -> sqlite3.Connection:
        raise sqlite3.OperationalError("database is locked")

    monkeypatch.setattr("postel_studio.diagnostics._read_only", locked)
    check = check_db()
    assert check.status == WARN
    assert "被占用" in check.detail
    assert "备份后删掉" not in check.fix, "把「忙」当成「坏」会劝用户删掉一个健康的库"


def test_repos_locked_is_warn_not_fail(state_home: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """同一条纪律：库被写事务锁住时，「仓库」项也不能报 fail。

    两条检查各自开连接，只修 `check_db` 不够——`check_repos` 一样会在 `database is locked`
    上 panic 成 fail，doctor 的退出码随之变 1。
    """
    _make_v6_db(state_home / "state.db")

    def locked(_path: Path) -> sqlite3.Connection:
        raise sqlite3.OperationalError("database is locked")

    monkeypatch.setattr("postel_studio.diagnostics._read_only", locked)
    check = check_repos()
    assert check.status == WARN
    assert "占用" in check.detail


def test_db_missing_is_warn(state_home: Path) -> None:
    check = check_db()
    assert check.status == WARN
    assert "还不存在" in check.detail


def _bind(state_home: Path, repo: Path, repo_id: str = "0123456789ab") -> None:
    """把一条真实绑定写进库（用产品的 `upsert`，不手写 SQL）。"""
    state_home.mkdir(parents=True, exist_ok=True)
    store = state_db.RepoStore(state_home / "state.db")
    try:
        store.upsert(
            Repo(
                repo_id=repo_id,
                path=str(repo),
                origin_url=None,
                default_branch="main",
                added_at=1.0,
            )
        )
    finally:
        store.close()


def test_repos_without_db_is_warn(state_home: Path) -> None:
    check = check_repos()
    assert check.status == WARN
    assert "一个仓库都没绑过" in check.detail


def test_repos_ok_when_bound_path_exists(state_home: Path, tmp_path: Path) -> None:
    repo = tmp_path / "repo"
    (repo / ".git").mkdir(parents=True)  # 普通仓库：.git 是目录
    _bind(state_home, repo)
    check = check_repos()
    assert check.status == OK, check.detail
    assert "1 个已绑定" in check.detail


def test_warns_when_bound_path_is_gone(state_home: Path, tmp_path: Path) -> None:
    """U14 的兑付：移动过的仓库会在库里留下一条指不到盘的行。"""
    repo = tmp_path / "moved"
    repo.mkdir()
    _bind(state_home, repo)
    shutil.rmtree(repo)
    check = check_repos()
    assert check.status == WARN
    assert "路径已不存在" in check.detail
    assert "U14" in check.fix


def test_warns_on_linked_worktree(state_home: Path, tmp_path: Path) -> None:
    """U13 的兑付：`.git` 是**文件**的路径是 git 链接工作区，左栏的默认分支不是主仓库的。"""
    worktree = tmp_path / "wt"
    worktree.mkdir()
    (worktree / ".git").write_text("gitdir: /elsewhere/.git/worktrees/wt\n", encoding="utf-8")
    _bind(state_home, worktree)
    check = check_repos()
    assert check.status == WARN
    assert "链接工作区" in check.detail
    assert "U13" in check.fix


def test_warns_on_orphan_worktree_dir(state_home: Path, tmp_path: Path) -> None:
    repo = tmp_path / "repo"
    (repo / ".git").mkdir(parents=True)
    _bind(state_home, repo)
    # 孤儿是 `worktrees/<repo_id>` 这一层（库里没有这个 id 了）
    orphan = state_home / "worktrees" / "abcdefabcdef"
    orphan.mkdir(parents=True)
    check = check_repos()
    assert check.status == WARN
    assert "孤儿工作区目录" in check.detail
    assert str(orphan) in check.fix


def test_repos_check_does_not_migrate(state_home: Path, tmp_path: Path) -> None:
    """只读的硬要求：不能用 `RepoStore`（它构造时就 `migrate`）。

    这里把 `user_version` 故意留在 1：`RepoStore` 会把它升到最新，而只读连接不会。
    """
    repo = tmp_path / "repo"
    (repo / ".git").mkdir(parents=True)
    _bind(state_home, repo)
    db_path = state_home / "state.db"
    with sqlite3.connect(db_path) as conn:
        conn.execute("PRAGMA user_version = 1")
    before = (db_path.stat().st_mtime_ns, hashlib.sha256(db_path.read_bytes()).hexdigest())

    check_repos()

    with sqlite3.connect(db_path) as conn:
        version = conn.execute("PRAGMA user_version").fetchone()[0]
    assert version == 1, "doctor 把库升级了"
    assert (db_path.stat().st_mtime_ns, hashlib.sha256(db_path.read_bytes()).hexdigest()) == before


def test_fails_without_git(monkeypatch: pytest.MonkeyPatch) -> None:
    """`PATH` 清空后必须报 fail——git 缺失时绑定、派活、候选全都做不了。"""
    monkeypatch.setenv("PATH", "")
    check = check_git()
    assert check.status == FAIL
    assert "PATH 上找不到 git" in check.detail


def test_git_version_is_reported() -> None:
    check = check_git()
    assert check.status == OK
    assert "git version" in check.detail


def _clear_model_credentials(monkeypatch: pytest.MonkeyPatch) -> None:
    """把三处凭据变量都清掉（只清名字，不读也不写真值）。"""
    from postel_studio.runner import API_KEY_FALLBACKS, ENV_API_KEY

    for name in (ENV_API_KEY, *API_KEY_FALLBACKS):
        monkeypatch.delenv(name, raising=False)


def test_warns_without_model_credentials(monkeypatch: pytest.MonkeyPatch) -> None:
    """没配模型凭据是 warn（只读用法仍然成立），不是 fail（A01 D8）。"""
    _clear_model_credentials(monkeypatch)
    check = check_agent()
    assert check.status == WARN
    assert "POSTEL_API_KEY" in check.fix
    assert "POSTEL_MODEL" in check.fix


def test_reports_the_configured_native_runtime(monkeypatch: pytest.MonkeyPatch) -> None:
    """配了凭据 → OK，并把 provider/model 报出来（不联网、不起进程）。"""
    _clear_model_credentials(monkeypatch)
    monkeypatch.setenv("POSTEL_API_KEY", "test-only-placeholder")
    monkeypatch.setenv("POSTEL_MODEL", "deepseek-chat")
    check = check_agent()
    assert check.status == OK
    assert "openai_chat/deepseek-chat" in check.detail


def test_logs_dir_missing_is_warn(state_home: Path) -> None:
    state_home.mkdir(parents=True)
    check = check_logs()
    assert check.status == WARN


def test_logs_message_does_not_promise_creation_without_a_state_root(
    state_home: Path,
) -> None:
    """状态根不在时，`logs/` 不会被建——所以不能说「这一行写完它就有了」（D2）。

    两种「目录不存在」的下一步完全不同：根在 → 本次运行会建；根不在 → 什么都不建。
    """
    assert not state_home.exists()
    check = check_logs()
    assert check.status == WARN
    assert "状态根还没建" in check.detail
    assert "这一行写完" not in check.fix
    assert run() == 0
    assert not state_home.exists(), "doctor 建了状态根（logs/ 会跟着被建出来）"


def test_logs_path_not_a_directory_is_fail(state_home: Path) -> None:
    state_home.mkdir(parents=True)
    (state_home / "logs").write_text("", encoding="utf-8")
    check = check_logs()
    assert check.status == FAIL


def test_env_permission_is_checked(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.chdir(tmp_path)
    (tmp_path / ".env").write_text("A=1\n", encoding="utf-8")
    (tmp_path / ".env").chmod(0o644)
    check = check_env()
    assert check.status == WARN
    assert "chmod 600" in check.fix

    (tmp_path / ".env").chmod(0o600)
    assert check_env().status == OK


def test_env_absent_is_ok(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.chdir(tmp_path)
    assert check_env().status == OK


# ---------------------------------------------------------------------------
# 退出码（D3）与 CLI 接线
# ---------------------------------------------------------------------------


def test_exit_code_ignores_warns(state_home: Path) -> None:
    """没有 fail 时退出码是 0：`warn` 是「正常但没启用」，不该让 `doctor && …` 断掉。"""
    assert all(c.status != FAIL for c in collect())
    assert run() == 0


def test_exit_code_is_one_on_fail(state_home: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("PATH", "")
    assert run() == 1


def test_cli_subcommand_is_wired(capsys: pytest.CaptureFixture[str]) -> None:
    assert main(["doctor"]) == 0
    out = capsys.readouterr().out
    assert out.startswith("postel-studio doctor ")
    assert "项 ok" in out


def test_help_lists_doctor(capsys: pytest.CaptureFixture[str]) -> None:
    assert main([]) == 0
    assert "doctor" in capsys.readouterr().out


def test_check_that_raises_does_not_kill_the_command(monkeypatch: pytest.MonkeyPatch) -> None:
    """诊断工具自己不能崩：某一项炸了，其余七项仍要出结果（这一项报 fail）。"""

    def boom() -> Check:
        raise RuntimeError("坏了")

    monkeypatch.setattr("postel_studio.diagnostics.CHECKS", (boom, check_git))
    checks = collect()
    assert len(checks) == 2
    assert checks[0].status == FAIL
    assert "RuntimeError" in checks[0].detail
    assert checks[1].status == OK
