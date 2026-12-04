"""Reverse injections — debt, doctor/logging, redaction, version (#38, S19, C05, Q05).

Part of the C06 split: one append point per slice area. The runner in
`tests/test_reverse_checks.py` imports the assembled `INJECTIONS` from
`tests.reverse_checks`; add new cases to the family module whose area you touched,
never to the assembly.
"""

from __future__ import annotations

from tests.reverse_checks.common import _RUNTIME_VERSION_LITERAL, _target_test

INJECTIONS: tuple[tuple[str, str, str, str, str], ...] = (
    # ---- S19：doctor 与日志的六条硬约束 ----
    (
        "postel_studio/logging.py",
        "    text = _TOKEN.sub(REDACTED, text)\n",
        "    text = text  # 注入：令牌形态不再擦\n",
        _target_test("test_credentials_are_redacted", file="test_doctor"),
        "S19 #1：日志里不再擦令牌形态（凭据原样落盘）",
    ),
    (
        "postel_studio/logging.py",
        "        _touch_private(Path(self.baseFilename))\n        return super()._open()\n",
        "        return super()._open()  # 注入：交给父类，权限回到 umask\n",
        _target_test("test_log_file_and_dir_are_private", file="test_doctor"),
        "S19 #2：轮转 handler 不再收紧 0600 → 日志变成全组可读（0664）",
    ),
    (
        "postel_studio/diagnostics.py",
        "    if not root.is_dir():\n        return\n    try:\n",
        "    paths.ensure_state_root()  # 注入：自检顺手建了状态根\n"
        "    if not root.is_dir():\n        return\n    try:\n",
        _target_test("test_doctor_does_not_create_state_root", file="test_doctor"),
        "S19 #3：doctor 建了状态根（「跑一下看看」变成副作用）",
    ),
    (
        "postel_studio/diagnostics.py",
        "    check_git,\n",
        "",
        _target_test("test_every_check_appears_in_output", file="test_doctor"),
        "S19 #4：git 检查从 CHECKS 里掉了（那类故障对 doctor 变成瞎的）",
    ),
    (
        "postel_studio/diagnostics.py",
        "    checks = collect()\n",
        "    paths.state_db_file().touch()  # 注入：自检碰了用户数据库\n    checks = collect()\n",
        _target_test("test_doctor_is_read_only", file="test_doctor"),
        "S19 #5：doctor 碰了 state.db（mtime 变了，只读承诺失效）",
    ),
    (
        "postel_studio/diagnostics.py",
        "    if host not in LOOPBACK_HOSTS:\n",
        "    if False:  # 注入：不再校验回环\n",
        _target_test("test_port_check_only_dials_loopback", file="test_doctor"),
        "S19 #6：按 server.json 的 host 拨号（可被改写文件引去连任意地址）",
    ),
    (
        "postel_studio/diagnostics.py",
        "        with contextlib.closing(_read_only(db_path)) as conn:\n",
        "        with contextlib.closing(state_db.open_state_db(db_path)) as conn:  # 注入\n",
        _target_test("test_repos_check_does_not_migrate", file="test_doctor"),
        "S19 #7：读绑定关系改用 RepoStore 的打开路径（顺手把库迁移了 = 不再只读）",
    ),
    (
        "postel_studio/api/server.py",
        "        return file_log.prepare_file(logs_dir() / KERNEL_LOG_NAME)\n",
        "        return file_log.prepare_dir(logs_dir()) / KERNEL_LOG_NAME  # 注入：只建目录\n",
        _target_test(
            "test_prepare_kernel_log_gives_up_when_the_file_cannot_be_created",
            file="test_doctor",
        ),
        "S19 #8：只建日志目录不建文件 → dictConfig 抛 ValueError，内核起不来（D4 反面）",
    ),
    (
        "postel_studio/diagnostics.py",
        "        if not paths.state_root().is_dir():\n",
        "        if False:  # 注入：两种「不存在」不再区分\n",
        _target_test(
            "test_logs_message_does_not_promise_creation_without_a_state_root",
            file="test_doctor",
        ),
        "S19 #9：状态根不在时也说「这一行写完它就有了」（一个不会发生的承诺）",
    ),
    # ---- #38：两条债务修复各自带一条新硬约束（09 §2.1）----
    (
        "postel_studio/storage/db.py",
        '    foreign_keys = int(conn.execute("PRAGMA foreign_keys").fetchone()[0])\n'
        '    conn.execute("PRAGMA foreign_keys=OFF")\n',
        '    foreign_keys = int(conn.execute("PRAGMA foreign_keys").fetchone()[0])\n',
        _target_test(
            "test_v6_database_upgrades_to_v7_and_drops_the_dead_charter_rev_column",
            file="test_bot_charter",
        ),
        "#38 #1 / U17②：v7 表重建不在事务外关外键 → DROP TABLE bots 触发 tasks 的"
        " ON DELETE CASCADE，任务行被删光（数据丢失）",
    ),
    (
        "postel_studio/api/server.py",
        "        # 必须在 bind 之前设置；port=0 时它没有副作用（内核分配的端口本来就不会冲突）。\n"
        "        sock.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)\n",
        "        pass  # 注入：去掉 SO_REUSEADDR\n",
        _target_test(
            "test_restart_on_same_fixed_port_after_sigkill_with_open_connection",
            file="test_server_boot",
        ),
        "#38 #2 / T3：去掉 listener 的 SO_REUSEADDR → SIGKILL 后同固定端口重启撞 EADDRINUSE",
    ),
    # ---- C05：URL userinfo 的唯一剥离实现（09 §2.1）----
    # 把 `redact_url` 退回"只跑形状脱敏"，等价于「这个仓库里没有 URL 规则」——正是 C05 之前
    # 的形态。两个目标测试都必须红：一条证明 helper 的契约，一条证明**调用方真的经过它**
    # （只改 helper 而不接线，第二条仍然是绿的，所以两条都要）。
    (
        "postel_studio/security/redact.py",
        "    return strip_url_userinfo(redact(text))",
        "    return redact(text)  # C05 注入：URL 规则被摘掉，退回纯形状脱敏",
        _target_test("test_redact_url_drops_userinfo_outright", file="test_url_redaction"),
        "C05 #1：redact_url 退回纯 redact（URL userinfo 密码重新出现在每一处出口）",
    ),
    (
        "postel_studio/security/redact.py",
        "    return strip_url_userinfo(redact(text))",
        "    return redact(text)  # C05 注入：URL 规则被摘掉，退回纯形状脱敏",
        _target_test(
            "test_adapter_error_detail_never_carries_the_userinfo", file="test_url_redaction"
        ),
        "C05 #2：同上，但目标换成 adapter 错误详情——证明出口真的经过这个 helper",
    ),
    # ---- Q05：版本号只有两个事实源；页面/CLI 都是"槽位" ----
    (
        "postel_studio/web/assets/settings.py",
        '<div class="st-nav-foot" id="st-nav-foot">Postel Studio · %%VERSION%%</div>',
        '<div class="st-nav-foot" id="st-nav-foot">Postel Studio · 0.2.0</div>',
        _target_test(
            "test_the_page_carries_the_runtime_version_and_no_literal", file="test_q05_version"
        ),
        "Q05 #1：页脚退回写死的 0.2.0（下一次 bump 后页面就在撒谎）",
    ),
    (
        "postel_studio/__init__.py",
        _RUNTIME_VERSION_LITERAL,
        '__version__ = "9.9.9"',
        _target_test("test_pyproject_and_runtime_agree", file="test_q05_version"),
        "Q05 #2：只改运行时版本号（bump 半落地：wheel 名与 `--version` 分家）",
    ),
    (
        "postel_studio/__init__.py",
        "        version=__version__,",
        '        version="0.0.0",',
        _target_test("test_cli_reports_the_version_in_both_forms", file="test_q05_version"),
        "Q05 #3：`--version` 打印一个和事实源不一样的号（探针说谎）",
    ),
)
