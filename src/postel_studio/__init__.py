"""包初始化。

`main()` 是 CLI 入口，接受 argv 以便测试直接调用而不必起子进程。
M1 起提供 `serve` 子命令启动本地后端服务；S19 起提供 `doctor` 做只读自检；
D05 起提供 `backup` / `restore` 管理状态根的备份与恢复（口径见 `docs/upgrade-guide.md`）。
Q05 起 `--version` 与 `version` 子命令等价（发版探针的常规写法，见 Q05 D2）。
"""

from __future__ import annotations

import argparse
import sys
from pathlib import Path

__version__ = "0.4.4"


def main(argv: list[str] | None = None) -> int:
    """CLI 入口。返回进程退出码。"""
    parser = argparse.ArgumentParser(
        prog="postel-studio",
        description="以仓库为第一视图的 Agent 工作台",
    )
    # Q05 D2：`--version` 是**约定**（包管理器、CI 探针、人工都先敲它），而 argparse 对未知
    # 旗标退出码是 2——那看起来像"装坏了"，不像"装的是 0.3.0"。`action="version"` 直接打印
    # 并退出 0，不经过子命令分发，所以不需要加载任何函数内 import 的模块。
    parser.add_argument(
        "--version",
        action="version",
        version=__version__,
        help="显示版本（等价于 `version` 子命令）",
    )
    sub = parser.add_subparsers(dest="cmd")

    serve_p = sub.add_parser("serve", help="启动本地后端服务")
    serve_p.add_argument("--host", default="127.0.0.1", help="仅允许 127.0.0.1（不可改成 0.0.0.0）")
    serve_p.add_argument("--port", type=int, default=0, help="0 表示自动选择一个空闲端口")
    serve_p.add_argument("--force", action="store_true", help="锁里的内核仍存活时强制接管（慎用）")

    sub.add_parser("version", help="显示版本")
    # S19：只读自检。函数内 import 的理由同 `serve`：`version` / `--help` 不该为它加载
    # sqlite3 / socket / gitops 那一串。
    sub.add_parser(
        "doctor", help="只读自检：状态根 / 内核 / 端口 / 数据库 / 仓库 / git / Agent / 日志 / .env"
    )

    # D05：状态根的备份与恢复。和 `serve` / `doctor` 一样在函数内 import——`version` 与
    # `--help` 不该为它加载 sqlite3（备份模块第一条 import 就是 storage.db）。
    backup_p = sub.add_parser("backup", help="备份状态根（数据库快照 + transcripts + 账户文件）")
    backup_p.add_argument(
        "--out", default=None, help="备份目录（缺省：<状态根>.backups/<UTC 时间戳>；必须为空）"
    )
    backup_p.add_argument("--home", default=None, help="状态根（缺省读 POSTEL_HOME / ~/.postel）")

    restore_p = sub.add_parser(
        "restore", help="从备份目录或 state.db.vN.bak 恢复状态根（会先校验，再搬开旧状态）"
    )
    restore_p.add_argument("source", help="备份目录，或迁移快照 state.db.vN.bak")
    restore_p.add_argument("--home", default=None, help="状态根（缺省读 POSTEL_HOME / ~/.postel）")
    restore_p.add_argument(
        "--force", action="store_true", help="状态根已有内容时把旧状态搬开（不删除）"
    )
    restore_p.add_argument(
        "--check", action="store_true", help="只校验备份并报告阻断项，不写任何东西"
    )

    args = parser.parse_args(argv)

    if args.cmd == "backup":
        from postel_studio.storage import backup

        try:
            state_root = Path(args.home).expanduser().resolve() if args.home else _state_root()
            out = Path(args.out).expanduser().resolve() if args.out else None
            report = backup.create_backup(state_root, out=out)
        except backup.BackupError as exc:
            print(str(exc), file=sys.stderr)
            return 1
        print(backup.render_backup(report, state_root=state_root))
        return 0

    if args.cmd == "restore":
        from postel_studio.storage import backup

        state_root = Path(args.home).expanduser().resolve() if args.home else _state_root()
        source = Path(args.source).expanduser()
        try:
            if args.check:
                verified = backup.verify_backup(source)
                blockers = backup.restore_blockers(source, state_root=state_root)
                print(
                    f"postel-studio restore --check\nsource: {verified.source}"
                    f"  ({verified.kind} backup, schema v{verified.schema_version})"
                )
                if blockers:
                    for blocker in blockers:
                        print(f"blocked: {blocker}")
                    return 1
                print("ok: the backup verifies and nothing blocks a restore")
                return 0
            restored, blockers = backup.restore_backup(
                source, state_root=state_root, force=args.force
            )
        except backup.BackupError as exc:
            print(str(exc), file=sys.stderr)
            return 1
        assert restored is not None  # 没有 blockers 时 restore 一定返回报告
        if blockers:
            for blocker in blockers:
                print(f"blocked: {blocker}", file=sys.stderr)
            return 1
        print(backup.render_restore(restored))
        return 0

    if args.cmd == "doctor":
        from postel_studio.diagnostics import run

        return run()

    if args.cmd == "serve":
        from postel_studio.api.server import LOOPBACK, serve
        from postel_studio.storage.paths import KernelBootError

        # 绑定面是硬约束（05-security §1.1），命令行不给绕过的口子
        if args.host != LOOPBACK:
            print(f"HOST_NOT_ALLOWED: 只能绑定 {LOOPBACK}，收到 {args.host}", file=sys.stderr)
            return 2
        try:
            return serve(args.port, force=args.force)
        except KernelBootError as exc:
            print(str(exc), file=sys.stderr)
            return 1
        except OSError as exc:
            # Q05：状态根**不可用**（`POSTEL_HOME` 指向一个普通文件、父目录是文件、父目录只读…）
            # 过去这里抛裸 traceback：退出码是 1，但「哪一步坏了、看哪儿」全靠读栈。发布物必须先
            # 面对最差的环境，所以在这一层把它翻成稳定码（07 §1.3 的进程启动错误码表）。
            # 只捕 `OSError`：其它异常仍应带栈出来——那是 bug，不是环境问题。
            print(
                f"STATE_ROOT_UNAVAILABLE: 状态根不可用（{_state_root()}）：{exc.strerror or exc}",
                file=sys.stderr,
            )
            return 1

    if args.cmd == "version":
        print(__version__)
        return 0

    parser.print_help()
    return 0


def _state_root() -> Path:
    """CLI 的缺省状态根（唯一事实源仍是 `storage/paths.state_root()`，这里只是函数内转发）。"""
    from postel_studio.storage.paths import state_root

    return Path(state_root())


if __name__ == "__main__":
    sys.exit(main())
