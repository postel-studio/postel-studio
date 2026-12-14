"""Reverse injections — protocol, frames, caps, topics (D04, D04b, D06, D07, C08, C11).

Part of the C06 split: one append point per slice area. The runner in
`tests/test_reverse_checks.py` imports the assembled `INJECTIONS` from
`tests.reverse_checks`; add new cases to the family module whose area you touched,
never to the assembly.
"""

from __future__ import annotations

from tests.reverse_checks.common import _target_test

INJECTIONS: tuple[tuple[str, str, str, str, str], ...] = (
    # ---- D1/S3 方法表：WS 帧 ----
    # 注意跑的是**进程内 app**（`create_app()` + TestClient），不是 `gateway_util.Kernel` 起的
    # 真内核子进程——后者用站点包装载已安装的包、且 `env.pop("PYTHONPATH")`，看不到副本。
    # 见 `test_bind.py::test_kernel_subprocess_ignores_pythonpath_like_gateway_util_does`。
    (
        "postel_studio/api/gateway.py",
        '    if method == "repo.bind":  # 07 §2.2 / 07 §4.1；S3 D1：走帧，不开 HTTP 路由\n'
        "        return providers.repo_bind(params)",
        "    if False:\n        return None",
        _target_test("test_inprocess_dispatch_exposes_repo_bind"),
        "网关不注册 repo.bind",
    ),
    # ---- D04：caps 强制执行 + 事件「先落库后发布」 ----
    (
        "postel_studio/domain/protocol.py",
        "    if len(value) > max_chars:",
        "    if False:  # 注入：正文字符上限被拆（超长 body 静默通过）",
        _target_test("test_caps_are_enforced_not_advertised", file="test_rpc_caps_errors"),
        "D04 #1 / D13：message body 的 200k 字符上限被拆（caps 不再强制执行）",
    ),
    (
        "postel_studio/api/runs.py",
        """                persisted = self._store.append_event(
                    run.thread_id,
                    run_id=run.run_id,
                    event_type=event.type,
                    payload=payload,
                )""",
        # C11 起 `append_event` 的返回值被 `run.started.createdAt` 用到（事件行的时钟），所以注入
        # 不能只是 `pass`：顶一条假行进去，缺陷仍是"门铃先响、事件行不存在"。
        '                persisted = type("_R", (), {"created_at": 0.0})()'
        "  # 注入：发布前不再落库（门铃先响、事件行不存在）",
        _target_test(
            "test_events_are_persisted_before_they_are_published",
            file="test_rpc_threads_runs",
        ),
        "D04 #2 / D19：运行时事件不再先落库再发布（顺序规则被拆）",
    ),
    # ---- C08：帧 message 的**两道**脱敏（09 §2.1）----
    # 把 `message_safe` 的最后一步（URL 规则）摘掉：帧 message 里的查询参数凭据立刻重新出现。
    # 这一条钉的是「这一道真的被调用」，而不是「`redact_url` 本身对不对」——后者由 C05 #1 守。
    (
        "postel_studio/api/errors.py",
        "    text = redact_url(text)",
        "    text = text  # C08 注入：帧 message 的 URL pass 被摘掉",
        _target_test(
            "test_frame_error_message_hides_a_secret_query_parameter", file="test_url_redaction"
        ),
        "C08 #1：message_safe 摘掉 URL pass（帧 message 里的 access_token= 值重新裸奔）",
    ),
    # ---- D04b #1：`thread.events` 返回**落库的**事件，不是现编的（spec §7；AC1）----
    # 注入把持久化的 payload 换成只有 `type` 的合成对象：行还在、seq 还在、`topic` 还看得见，
    # 但工具卡需要的 `call_id`/`name`/`output` 全没了。目标测试逐字段比对"帧 == 存的那一行"，
    # 它变红证明这条读路径真的以 `events` 表为唯一事实源。
    (
        "postel_studio/api/protocol_events.py",
        "    topic = live_topic(row.type)\n"
        "    return {\n"
        '        "seq": row.seq,\n'
        '        "type": row.type,\n'
        '        "runId": row.run_id,\n'
        '        "topic": topic,\n'
        '        "payload": row.payload,\n',
        "    topic = live_topic(row.type)\n"
        "    return {\n"
        '        "seq": row.seq,\n'
        '        "type": row.type,\n'
        '        "runId": row.run_id,\n'
        '        "topic": topic,\n'
        '        "payload": {"type": row.type},  # D04b 注入：payload 现编，不读落库的那份\n',
        _target_test(
            "test_thread_events_reads_persisted_rows_and_paginates", file="test_d04b_events_tools"
        ),
        "D04b #1：thread.events 合成 payload（工具卡在刷新后重建不出来）",
    ),
    # ---- D04b #2：`submission.list` 真的读服务（spec §7；AC10）----
    # 注入让 list 直接回空页：形状合法、`counts` 全 0，界面上就是"这个仓库没有提交"——
    # 一个占位实现最典型的失败方式。目标测试断言真行与真计数，两边同时变红。
    (
        "postel_studio/api/submission_rpc.py",
        "        counts: dict[str, int] = {state: 0 for state in SUBMISSION_STATES}\n"
        "        for record in records:\n"
        "            counts[record.state] = counts.get(record.state, 0) + 1\n",
        "        counts: dict[str, int] = {state: 0 for state in SUBMISSION_STATES}  # D04b 注入\n"
        "        records = []  # D04b 注入：占位实现\n",
        _target_test("test_submission_list_counts_and_state_filter", file="test_d04b_rpc_groups"),
        "D04b #2：submission.list 回占位空页（真实提交在界面上消失）",
    ),
    # ---- D04b #3：工具输出按**帧上限**截断并带标记（spec §7；AC3）----
    # 注入把 `frame_output` 退回"不截断"：一帧就可能撞上 1 MiB 上限，且客户端会把被截断的
    # 补丁当成完整补丁显示。目标测试断言长度与截断标记，两个都红。
    (
        "postel_studio/api/runs.py",
        "                    # (U02 §7 D-i / §8.3).\n"
        "                    output, truncated = protocol.frame_output(event.output)\n"
        "                    self._publish(\n"
        '                        "agent.tool.done",',
        "                    # (U02 §7 D-i / §8.3).\n"
        "                    output, truncated = event.output, False  # 注入：不截断\n"
        "                    self._publish(\n"
        '                        "agent.tool.done",',
        _target_test("test_tool_done_output_is_capped_and_marked", file="test_d04b_events_tools"),
        "D04b #3：agent.tool.done 的 output 不截断（超帧上限、且截断不可见）",
    ),
    # ---- D04b #4：租约拒绝必须是 `WORKTREE_BUSY`（spec §7；AC6/AC8）----
    # 注入把 lease 分支退回粗粒度 `WORKTREE_CONFLICT`：用户看到"有未提交的改动"，而真实原因
    # 是"有个运行正占着"——下一步动作完全不同（等它结束 vs 确认丢弃）。目标测试断言的是码。
    (
        "postel_studio/api/worktree_rpc.py",
        '            if record.state == "leased":\n'
        "                raise _fail(WORKTREE_BUSY, MSG_BUSY)\n",
        '            if record.state == "leased":\n'
        "                raise _fail(WORKTREE_CONFLICT, MSG_BUSY)  # D04b 注入：码退回粗粒度\n",
        _target_test(
            "test_worktree_reset_requires_confirm_and_classifies_dirty_and_leased",
            file="test_d04b_rpc_groups",
        ),
        "D04b #4：worktree.reset 的租约拒绝报成 WORKTREE_CONFLICT（用户拿到错误的下一步）",
    ),
    # ---- D06：协议一致性套件自己的四条反向验证 ----
    # 每一条都只该弄红 D06 的那**一个**检查（目标节点写在第四列）。这正是 D06 声称的
    # "套件能失败"：不是"有测试"，而是"把这处改坏，这条测试就红"。
    (
        "postel_studio/api/gateway.py",
        '    if method == "bot.get":\n        return providers.bot_get(params)',
        '    if method == "bot.get.v2":\n        return providers.bot_get(params)',
        _target_test("test_every_routed_method_is_documented", file="test_protocol_conformance"),
        "D06 #1：路由表里把 bot.get 改名 → 出现 07 方法表外的路由方法",
    ),
    (
        "postel_studio/domain/protocol.py",
        "PAGE_SIZE_MAX: Final = 100",
        "PAGE_SIZE_MAX: Final = 200",
        _target_test(
            "test_caps_are_enforced_at_the_contract_limits", file="test_protocol_conformance"
        ),
        "D06 #2：page 上限放宽到 200（契约写的是 ≤ 100，越界必须报错不夹紧）",
    ),
    (
        "postel_studio/api/runs.py",
        '        self._publish("run.updated", payload)',
        '        self._publish("run.finished", payload)',
        _target_test(
            "test_no_publish_call_site_uses_an_unregistered_topic", file="test_protocol_conformance"
        ),
        "D06 #3：发布一个不在 KNOWN_TOPICS 里的 topic（订阅白名单外的名字没人收得到）",
    ),
    (
        "postel_studio/api/worktree_rpc.py",
        "            raise _fail(INVALID_PARAMS, MSG_BOT_ID_INVALID)",
        '            raise _fail("BOT_ID_INVALID", MSG_BOT_ID_INVALID)  # D06 注入：表外的码',
        _target_test(
            "test_observed_error_codes_are_all_registered", file="test_protocol_conformance"
        ),
        "D06 #4：发出一个 07 §1.3 表外的错误码（客户端拿到一个没有文案的码）",
    ),
    # ---- D07：三个读帧的约束，各一条注入 ----
    (
        "postel_studio/repo_service.py",
        "        text, binary = _decoded_text(data, truncated=truncated)",
        '        text, binary = "", False  # D07 注入：二进制不再被识别',
        _target_test(
            "test_repo_file_reports_binary_content_explicitly", file="test_rpc_read_frames"
        ),
        "D07 #1：`repo.file` 不再按内容识别二进制（NUL 字节的 blob 被当文本解码成乱码）",
    ),
    (
        "postel_studio/repo_service.py",
        "        window_truncated=count > len(commits),",
        "        window_truncated=False,  # D07 注入：有界遍历假装覆盖了全部历史",
        _target_test(
            "test_repo_stats_reports_the_window_and_last_touch", file="test_rpc_read_frames"
        ),
        "D07 #2：`repo.stats` 窗口被截断仍报 `window.truncated:false`（缺失路径被当成没改过）",
    ),
    (
        "postel_studio/api/audit_rpc.py",
        "                for ordinal, row in _rows(lines):",
        "                for _index, (ordinal, row) in enumerate(_rows(lines)):\n"
        "                    ordinal = _index + 1  # D07 注入：seq 改成过滤后的下标",
        _target_test("test_audit_list_pages_by_sequence", file="test_rpc_read_frames"),
        "D07 #3：`audit.list` 的 `seq` 改成过滤后的下标（坏行之后的行号整体前移，游标失效）",
    ),
    # ---- C11：两处「已报未修」的收敛，各一条注入 ----
    (
        "postel_studio/api/audit_rpc.py",
        "                    if len(page) >= limit:\n                        break",
        "                    pass  # C11 注入：不提前停止，回到「整文件扫描再过滤」",
        _target_test("test_audit_list_on_a_large_log_does_not_regress", file="test_perf_budgets"),
        "C11 #1：`audit.list` 读完整个文件才停（Q03-U1 的 442 ms 回归重新出现）",
    ),
    (
        "postel_studio/api/repo_rpc.py",
        "        self._require(params)",
        "        pass  # C11 注入：未知仓库 id 不再回 REPO_NOT_BOUND",
        _target_test(
            "test_documented_invalid_cases_return_their_registered_code",
            file="test_protocol_conformance",
        ),
        "C11 #4：`repo.unbind` 对未知 id 回 ok（D06 F5 的不一致约定回来了）",
    ),
    (
        "postel_studio/api/runs.py",
        '"createdAt": persisted.created_at,',
        '"createdAt": run.created_at,  # C11 注入：直播帧回到 run 行的时钟',
        _target_test(
            "test_thread_events_replay_matches_the_live_subscriber",
            file="test_protocol_conformance",
        ),
        "C11 #5：`run.started` 直播帧用 run 行的时钟（重放与直播差 ~1 ms，D06 F4 回来）",
    ),
    # ---- U07-S19：`timezone` 必须按内核的 zoneinfo 库校验，不是随便一个字符串 ----
    # 注入拆掉 `ZoneInfo` 校验：任意字符串都会被存进 settings.json，页面拿去格式化时才会炸
    # （或者更糟：一个"看起来存成功了"的时区，实际上是另一个时区）。
    (
        "postel_studio/domain/protocol.py",
        "        if not valid_timezone(raw):\n"
        '            raise invalid("timezone 必须是内核时区库里的 IANA 名称")\n'
        "        timezone = cast(str, raw)",
        "        timezone = str(raw)  # U07s19 注入：时区不再过 zoneinfo",
        _target_test(
            "test_bad_values_are_refused_and_nothing_is_written",
            file="test_u07s19_settings_keys",
        ),
        "U07s19 #2：`timezone` 不再按 zoneinfo 校验（任意字符串都能存）",
    ),
    # ---- U26（issue #167）：导出 / 导入的可校验状态包 ----
    # 四条都是安全 / 数据类硬约束：
    #   1. 冲突必须显式确认，否则 import 不得写暂存目录；
    #   2. 归档里清单没声明的条目（哪怕长得像载荷）必须拒绝；
    #   3. 归档条目名必须过载荷白名单（`..` 不能借 zip 逃出私有临时目录）；
    #   4. 预检依赖共享的 `_verify_files` sha256 比对
    #      （拆掉它，被改过的 transcript 会被当成有效包）。
    (
        "postel_studio/api/bundle.py",
        "            if conflicts and not confirm:\n"
        "                raise BundleError(\n"
        "                    BUNDLE_CONFLICT,\n"
        '                    "the state root already has state; '
        'pass confirm:true to stage this import",\n'
        "                )",
        "            if False and conflicts and not confirm:  # U26 #1 注入：冲突不再要求确认\n"
        "                raise BundleError(\n"
        "                    BUNDLE_CONFLICT,\n"
        '                    "the state root already has state; '
        'pass confirm:true to stage this import",\n'
        "                )",
        _target_test(
            "test_import_requires_confirmation_and_stages_a_restorable_backup",
            file="test_u26_data_bundle",
        ),
        "U26 #1：冲突导入不再要求 confirm（不确认也会写暂存目录）",
    ),
    (
        "postel_studio/api/bundle.py",
        "        if actual != expected:\n            extra = sorted(actual - expected)",
        "        if False and actual != expected:  # U26 #2 注入：清单没声明的额外条目不再被拒\n"
        "            extra = sorted(actual - expected)",
        _target_test("test_an_extra_undeclared_entry_is_refused", file="test_u26_data_bundle"),
        "U26 #2：归档可以带清单没声明的额外条目（「恰好是 manifest + files」被拆）",
    ),
    (
        "postel_studio/api/bundle.py",
        "            else:\n"
        "                try:\n"
        "                    backup.safe_payload_path(name)\n"
        "                except BackupError:\n"
        "                    raise BundleError(\n"
        '                        BUNDLE_INVALID, f"the bundle contains an unexpected entry: '
        '{name!r}"\n'
        "                    ) from None",
        "            else:\n"
        "                pass  # U26 #3 注入：归档条目名不再过白名单（zip-slip 逃出临时目录）",
        _target_test(
            "test_archive_attacks_are_refused_before_anything_is_written",
            file="test_u26_data_bundle",
        ),
        "U26 #3：归档条目名不再过载荷白名单（`../` 条目会写出私有临时目录）",
    ),
    (
        "postel_studio/storage/backup.py",
        "        if _sha256(path) != item.sha256:\n"
        "            raise BackupError(\n"
        '                ERR_BACKUP_CORRUPT, f"{item.path} does not match the manifest checksum"\n'
        "            )",
        "        if False:  # U26 #4 注入：共享校验不再比 manifest 的 sha256\n"
        "            raise BackupError(\n"
        '                ERR_BACKUP_CORRUPT, f"{item.path} does not match the manifest checksum"\n'
        "            )",
        _target_test("test_checksum_and_integrity_refusals", file="test_u26_data_bundle"),
        "U26 #4：共享的 `_verify_files` 不再比 sha256（被改过的 transcript 会被当成有效包）",
    ),
    # ---- U29：autoLoadImages 的缺省必须是关（issue #167）----
    (
        "postel_studio/domain/protocol.py",
        '        "autoLoadImages": False,\n',
        '        "autoLoadImages": True,  # U29 注入：图片默认改成自动加载\n',
        _target_test(
            "test_chat_preference_defaults_are_four_keys_with_images_off",
            file="test_u29_chat_prefs",
        ),
        "U29 #4：autoLoadImages 的缺省被翻成 true（图片默认开）",
    ),
)
