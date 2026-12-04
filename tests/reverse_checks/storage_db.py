"""Reverse injections — storage, schema, backup (D01–D05, C01).

Part of the C06 split: one append point per slice area. The runner in
`tests/test_reverse_checks.py` imports the assembled `INJECTIONS` from
`tests.reverse_checks`; add new cases to the family module whose area you touched,
never to the assembly.
"""

from __future__ import annotations

from tests.reverse_checks.common import _target_test

INJECTIONS: tuple[tuple[str, str, str, str, str], ...] = (
    # ---- 05 §4.1：state.db 权限 ----
    (
        "postel_studio/storage/db.py",
        "_chmod(path_for_chmod, 0o600)",
        "pass",
        _target_test("test_data_survives_reopening_the_store"),
        "不收紧 state.db 的 0600 权限",
    ),
    # ---- D01：schema v8 的三条硬约束（09 §2.1）----
    (
        "postel_studio/storage/db.py",
        '    "CREATE UNIQUE INDEX runs_active_per_bot ON runs (bot_id)"\n'
        "    \" WHERE state IN ('queued', 'running', 'waiting_approval')\",\n",
        '    "SELECT 1",  # 注入：v8 不建"每 Bot 一个活跃 run"的部分唯一索引\n',
        _target_test("test_one_active_run_per_bot", file="test_schema_v8"),
        "D01 #1：v8 漏建 runs_active_per_bot → 同一 Bot 可同时有两条活跃 run"
        "（并发派活的数据级保险丝没了）",
    ),
    (
        "postel_studio/storage/db.py",
        "        last_message_at REAL,\n"
        "        CHECK ((bot_id IS NOT NULL) + (group_id IS NOT NULL)"
        " + (repo_id IS NOT NULL) = 1)\n",
        "        last_message_at REAL\n",
        _target_test("test_thread_requires_exactly_one_target", file="test_schema_v8"),
        "D01 #2：去掉 threads 的 exactly-one-target CHECK → 无目标/双目标的会话可以被写进去",
    ),
    (
        "postel_studio/storage/db.py",
        "                if not isinstance(step, str):\n",
        "                if False:  # 注入：函数步骤的失败被吞掉并推进版本\n",
        _target_test("test_failed_v8_step_leaves_the_v7_database_unchanged", file="test_schema_v8"),
        "D01 #3：migrate() 吞掉函数步骤的失败并写 user_version=8 → 半套 schema 被标成迁移完成",
    ),
    # ---- D02：schema v9 的三条仓库域硬约束（09 §2.1）----
    (
        "postel_studio/storage/db.py",
        "        CHECK ((state = 'leased') = (lease_run_id IS NOT NULL))\n",
        "        CHECK (1)  -- 注入：拆掉 worktree 的 lease 状态耦合\n",
        _target_test("test_worktree_states_and_leases_are_constrained", file="test_schema_v9"),
        "D02 #1：拆掉 worktrees 的 lease 耦合 CHECK → 'leased' 可以没有 run、"
        "'ready' 可以留着旧 lease（doc 19 §1 的非法状态被放进来）",
    ),
    (
        "postel_studio/storage/db.py",
        "CREATE UNIQUE INDEX submissions_active_per_workstream ON submissions (workstream_id)",
        "CREATE INDEX submissions_active_per_workstream_off ON submissions (workstream_id)",
        _target_test(
            "test_submission_states_ff_only_data_and_active_uniqueness", file="test_schema_v9"
        ),
        "D02 #2：v9 漏建 submissions_active_per_workstream → 同一 workstream 可以并发两条活跃提交"
        "（doc 19 §3 的数据级保险丝没了）",
    ),
    (
        "postel_studio/storage/db.py",
        "        candidates = _v9_copy_candidates(conn)\n",
        '        candidates = {"copied": 0, "by_state": {}, "unmapped": []}  # 注入：不复制候选\n',
        _target_test(
            "test_candidates_are_copied_into_submissions_with_mapped_states", file="test_schema_v9"
        ),
        "D02 #3：v9 跳过 candidates → submissions 复制 → 历史候选在 v9 的提交视图里全部消失",
    ),
    # ---- D03：schema v10 的两条身份/迁移硬约束（09 §2.1）----
    # 墓碑可见性：名册读路径必须排除 `deleted_at`，身份查询（get）必须包含它。把过滤拆掉 →
    # 已删除的 Bot 又出现在名册/派活列表里（doc 14 §5.4 的反面）。
    (
        "postel_studio/storage/db.py",
        '        if not include_deleted:\n            sql += " AND deleted_at IS NULL"\n',
        "        if False:  # 注入：名册不再排除墓碑\n"
        '            sql += " AND deleted_at IS NULL"\n',
        _target_test(
            "test_tombstoned_bots_are_hidden_from_the_roster_but_kept_for_history",
            file="test_schema_v10",
        ),
        "D03 #1：bots 名册不再排除 deleted_at → 已删除的 Bot 留在名册/派活读路径里",
    ),
    # FK 存活：`bots` 是十二张子表的父表，重建必须在事务外关外键。把 OFF 那一行拆掉 →
    # DROP TABLE bots 触发 CASCADE/外键失败，子行被删或迁移直接炸掉（历史消失）。
    (
        "postel_studio/storage/db.py",
        '    incoming_foreign_keys = int(conn.execute("PRAGMA foreign_keys").fetchone()[0])\n'
        '    conn.execute("PRAGMA foreign_keys=OFF")\n',
        '    incoming_foreign_keys = int(conn.execute("PRAGMA foreign_keys").fetchone()[0])\n',
        _target_test("test_child_rows_survive_the_bots_rebuild", file="test_schema_v10"),
        "D03 #2：bots 重建在强制外键下执行 → DROP TABLE bots 级联/外键失败，子表历史行丢失",
    ),
    # ---- D04a：状态归一化的两条硬约束（09 §2.1）----
    # 全局撞名预检查：它在写锁内、记忆目录之前。拆掉之后同一次创建会先建目录、再由唯一索引
    # 拒绝，错误码从 ALREADY_EXISTS 变成 INTERNAL（约束违规被当成缺陷报）——目标测试断言的
    # 正是「谁拒的」和「有没有副作用」，两者都红。
    (
        "postel_studio/storage/db.py",
        "                if clash is not None:\n"
        "                    raise StateError(ALREADY_EXISTS, MSG_BOT_NAME_TAKEN)\n",
        "                if False:  # D04a #1 注入：全局撞名预检查被拆\n"
        "                    raise StateError(ALREADY_EXISTS, MSG_BOT_NAME_TAKEN)\n",
        _target_test(
            "test_duplicate_global_name_is_refused_before_any_side_effect",
            file="test_bot_identity",
        ),
        "D04a #1：跳过全局撞名预检查 → 同一次创建留下副作用、错误码退化成 INTERNAL",
    ),
    # ---- D05：备份/恢复的三条硬约束（09 §2.1）----
    # 清单是校验的事实源：`restore` 必须拿它逐文件核 sha256。把比较拆掉 → 一份恢复之后才被改过
    # 的备份（或拷坏了一个字节的备份）会被当成好备份写进状态根。
    (
        "postel_studio/storage/backup.py",
        "        if _sha256(path) != item.sha256:\n"
        "            raise BackupError(\n"
        '                ERR_BACKUP_CORRUPT, f"{item.path} does not match the manifest checksum"\n'
        "            )\n",
        "        if False:  # D05 #1 注入：恢复不再核对 manifest 的 sha256\n"
        "            raise BackupError(\n"
        '                ERR_BACKUP_CORRUPT, f"{item.path} does not match the manifest checksum"\n'
        "            )\n",
        _target_test("test_restore_refuses_a_tampered_transcript", file="test_backup_restore"),
        "D05 #1：恢复不再比对 manifest 的 sha256 → 被改过的 transcript 会被静默恢复",
    ),
    # 迁移快照的文件名是回退路径的地址：`.v8.bak` 写错一个字符，用户手里就没有"升级前的库"了。
    (
        "postel_studio/storage/db.py",
        '_V9_BACKUP_SUFFIX: Final = ".v8.bak"',
        '_V9_BACKUP_SUFFIX: Final = ".v8-injected.bak"',
        _target_test(
            "test_a_failed_migration_at_any_version_leaves_a_restorable_snapshot",
            file="test_backup_restore",
        ),
        "D05 #2：v9 迁移快照写错文件名 → 失败的升级没有可恢复的还原点",
    ),
    # 内核在跑时恢复 = 一边写一边被写。把在跑判定拆掉 → 恢复会在活的 WAL 里插进另一份库。
    (
        "postel_studio/storage/backup.py",
        "    pid = paths.read_lock_pid(state_root / LOCK_FILE)\n"
        "    return pid is not None and paths.pid_alive(pid)\n",
        "    return False  # D05 #3 注入：不再判断内核是否在跑\n",
        _target_test(
            "test_restore_refuses_while_the_kernel_is_running", file="test_backup_restore"
        ),
        "D05 #3：恢复不再检查 kernel.lock → 活内核的状态根可以被就地替换",
    ),
    # ---- C01：就绪标记必须晚于 state.db 迁移（05-change-impact「server.py 启动顺序」）----
    # 旧顺序（先写 server.json 再 create_app）不是"风格问题"：客户端拿 server.json 当
    # 「内核可用」的唯一信号，而迁移在 create_app 里。把标记挪回迁移之前，目标用例记录到的
    # 调用顺序会变成 marker 在前 / 发布时 schema 还是 v0 —— 这正是 CI 上
    # `test_recovery.py::test_real_kernel_restart_interrupts_half_done_task` 偶发红的窗口。
    (
        "postel_studio/api/server.py",
        "        app = create_app(ws_path, host=host, port=port)\n        write_server_info(\n",
        "        write_server_info(\n"
        '            {"host": host, "port": port, "pid": os.getpid(), "wsPath": ws_path}\n'
        "        )\n"
        "        app = create_app(ws_path, host=host, port=port)\n"
        "        write_server_info(\n",
        _target_test(
            "test_readiness_marker_is_published_after_create_app", file="test_server_boot"
        ),
        "C01：就绪标记恢复成「先发布、后迁移」（窗口回来：标记已在、schema 还是 v0）",
    ),
)
