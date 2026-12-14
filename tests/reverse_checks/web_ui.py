"""Reverse injections — web UI (S12/S18, U01a/b/c, U02, U03, U04, U07).

Part of the C06 split: one append point per slice area. The runner in
`tests/test_reverse_checks.py` imports the assembled `INJECTIONS` from
`tests.reverse_checks`; add new cases to the family module whose area you touched,
never to the assembly.
"""

from __future__ import annotations

from tests.reverse_checks.common import _target_test

INJECTIONS: tuple[tuple[str, str, str, str, str], ...] = (
    # ---- S12：收件箱的三条红线（页面是 assets.py 里的静态字符串）----
    (
        "postel_studio/web/assets/motion.py",
        (
            '        inboxEl.dataset.state = "empty";\n'
            '        inboxState.textContent = "暂无待审变更";'
        ),
        '        inboxEl.dataset.state = "ready";  # 注入：空白',
        _target_test(
            "test_empty_repo_returns_no_rows_and_page_has_empty_state_text",
            file="test_inbox_list",
        ),
        "S12 #1：0 条候选时不再显示空态文案（空白被误认为页面坏了）",
    ),
    (
        "postel_studio/web/assets/motion.py",
        '      inboxLink.className = "repo-inbox-link";',
        '      inboxLink.className = "repo-inbox-link hidden-tab";  # 注入：入口伪装成 tab',
        _target_test("test_no_new_top_level_tab_and_entry_uses_repo_row", file="test_inbox_list"),
        "S12 #2：收件箱入口不再是仓库条目下的链接（Q1 D1）",
    ),
    (
        "postel_studio/web/assets/motion.py",
        '    if (filter !== "all") { params.reviewState = filter; }',
        "    // 注入：忽略筛选，服务端永远返回全部",
        _target_test("test_review_state_filter_returns_only_matching_rows", file="test_inbox_list"),
        "S12 #3：筛选不再发给 candidate.list（D3：服务端是筛选的唯一事实源）",
    ),
    # ---- S18：空态/错误态的五条硬约束（码表单源、脱敏、空态、不可达、审计回调）----
    (
        "postel_studio/api/errors.py",
        '    "FRAME_TOO_LARGE": "请求太大（单帧超过 1 MiB），拆小后再试",\n',
        "",
        _target_test("test_every_documented_code_has_text", file="test_states"),
        "S18 #1：07 表里的码从 ERROR_TEXT 删掉（页面只能答表外兜底）",
    ),
    (
        "postel_studio/api/errors.py",
        "    if _TRACEBACK_MARK in text:\n        text = text.split(_TRACEBACK_MARK, 1)[0]\n",
        "    return text  # 注入：编码层不再脱敏\n",
        _target_test("test_encode_error_frames_carry_the_sanitized_message", file="test_states"),
        "S18 #2：encode_error 不再脱敏（绝对路径/堆栈/凭据进帧）",
    ),
    (
        "postel_studio/web/assets/shell.py",
        '    <p id="audit-empty" hidden>这个 Bot 还没有权限裁决记录。</p>\n',
        "",
        _target_test("test_every_panel_declares_an_empty_state", file="test_states"),
        "S18 #3：审计面板的空态被拿掉（0 条时只剩空白）",
    ),
    (
        "postel_studio/web/assets/boot.py",
        'if (reason === "unreachable") { setState("disconnected", UNREACHABLE_TEXT, '
        "UNREACHABLE_HINT); }",
        'if (reason === "unreachable") { setState("disconnected", "已断开", UNREACHABLE_HINT); }',
        _target_test("test_page_declares_unreachable_hint", file="test_states"),
        "S18 #4：连不上时不再说「内核不可达」（只留一句「已断开」）",
    ),
    (
        "postel_studio/web/assets/motion.py",
        'request("audit.list", { botId: botId }, function (err, data) {',
        'request("audit.list", { botId: botId }, function (frame) {',
        _target_test("test_audit_callback_uses_err_data_shape", file="test_states"),
        "S18 #5：审计回调写回 (frame)（面板永远答「读取审计失败」）",
    ),
    (
        "postel_studio/web/assets/shell.py",
        "  @media (prefers-color-scheme: light) {",
        "  @media (max-width: 1px) {",
        _target_test("test_page_declares_light_theme", file="test_states"),
        "S18 #6：浅色主题被摘掉（只剩暗色一套 token）",
    ),
    # ---- U01a：左栏的两条硬约束（折叠持久化 / 断连≠空；09 §2.1）----
    (
        "postel_studio/web/assets/shell.py",
        "      window.localStorage.setItem(RAIL_STORAGE_KEY, JSON.stringify(next));\n",
        "      void next;   // 注入：折叠状态不再落盘\n",
        _target_test("test_page_rail_folders_persist_collapse_state", file="test_rail_shell"),
        "U01a #1：折叠状态不再写 localStorage（刷新后分组全展开，A4 的承诺被拆）",
    ),
    (
        "postel_studio/web/assets/shell.py",
        '      setRailState(kinds[i], "disconnected", "已断开：" + section.name + "未知");\n',
        '      setRailState(kinds[i], "ready", "已断开：" + section.name + "未知");\n',
        _target_test("test_page_rail_disconnected_is_not_empty", file="test_rail_shell"),
        "U01a #2：断连被当成 ready（「没连上」趁机冒充「没有数据」，S3 D1 的老坑）",
    ),
    # ---- U01b：后半边的两条硬约束（拖拽落库 / 右栏收起撑宽对话列；09 §2.1）----
    (
        "postel_studio/web/assets/motion.py",
        '    var id = request("bot.update", { botId: botId, folderId: targetFolderId },'
        " function (err) {\n",
        "    var id = null;   // 注入：拖拽落点不再发 bot.update（只改 DOM，不落库）\n",
        _target_test(
            "test_page_drag_persists_through_the_bot_update_frame", file="test_u01b_shell"
        ),
        "U01b #1：跨分组拖拽不再发 bot.update（刷新后回到旧分组，D20 的「drag persists」被拆）",
    ),
    (
        "postel_studio/web/assets/shell.py",
        "  body.side-hidden #view-bot .rkb { grid-template-columns: minmax(0, 1fr) 0px; }\n",
        "  /* 注入：右栏收起不再把列宽收到 0px（对话列不会变宽） */\n",
        _target_test("test_page_panel_collapse_stretches_the_chat", file="test_u01b_shell"),
        "U01b #2：右栏收起不再收列宽（对话列不变宽 —— D21/D29 的验收修正被拆）",
    ),
    # ---- U02：会话的两条硬约束（停止必须等终态 / 重连补齐必须幂等；09 §2.1）----
    (
        "postel_studio/web/assets/chat.py",
        # U18 wrapped the interrupt in a fan-out cancel (several Bots may be answering), so the
        # anchor is the *first* thing the stop path does: enter "stopping", then tell the kernel.
        "    surface.stopping = true;\n",
        # 注入：点停止就地写「已停止」+ 系统提示，不等 `run.updated` 的终态
        "    surface.stopping = true;\n"
        '    setChatStatus(surface, "cancelled", null);\n'
        '    appendSystemChip(surface, "已停止当前回合 · 工作流与排队消息保留", false);\n'
        "    surface.running = false;\n",
        _target_test("test_page_stop_waits_for_the_terminal_run_state", file="test_u02_chat"),
        "U02 #1：停止不等终态就写「已停止」（UI 自己的状态与 run.updated 打架，D6 被拆）",
    ),
    (
        "postel_studio/web/assets/chat.py",
        "          if (seq <= surface.lastSeq) { continue; }"
        "        // 幂等：重复的一页不重复插入\n",
        # 注入：去掉 seq 守卫，重复的一页会被再插一遍
        "          void seq;   // 注入：重连补齐不再按 seq 去重（重复页会重复插入）\n",
        _target_test("test_page_reconnect_merge_is_idempotent", file="test_u02_chat"),
        "U02 #2：重连补齐不再按 seq 去重（断线重连后消息重复，D8 被拆）",
    ),
    # ---- U07 #1：保存设置必须**穿过帧**（spec §6；checklist U07-S19）----
    # 注入把 `settings.set` 换成纯本地赋值：屏幕上看着"存上了"，设置面板一刷新就回到旧值，
    # 内核里的 `settings.json` 一个字节都没动，新的一跑也不会用新的 provider/model。
    # 目标测试断言的正是"唯一出口是 settings.set + 应答替换真值 + 失败回滚"这三点。
    (
        "postel_studio/web/assets/settings.py",
        '    request("settings.set", patch, function (err, data) {',
        "    var err = null, data = patch;  // 注入：不再发帧，只改本地对象\n"
        "    settingsSaving = false;",
        _target_test("test_page_saves_through_settings_set", file="test_u07_settings"),
        "U07 #1：保存不再走 settings.set（本地赋值冒充持久化）",
    ),
    # ---- U07 #2：M5 项必须**真 disabled**，不是"看着像能点"（spec §6；清单 U07-S18）----
    # U07-S19 把侧栏密度接成真控件了，所以靶子换成仍禁用的聊天开关「流式回复」：
    # 注入把它的 `disabled` 摘掉、只留 M5 标签——控件仍然"长得像能开"，但没有任何效果，
    # 这正是 D29 / Q13 明令禁止的"沉默无效"。
    (
        "postel_studio/web/assets/settings.py",
        '                <label class="st-switch disabled"\n'
        '                       title="流式回复要改会话层的缓冲策略（web/assets/chat.py，U02）">\n'
        '                  <input type="checkbox" checked disabled aria-disabled="true"><i></i>'
        "</label>",
        '                <label class="st-switch"\n'
        '                       title="流式回复要改会话层的缓冲策略（web/assets/chat.py，U02）">\n'
        '                  <input type="checkbox" checked aria-disabled="true"><i></i>'
        "</label>",
        _target_test("test_page_m5_controls_are_really_disabled", file="test_u07_settings"),
        "U07 #2：M5 控件摘掉 disabled（沉默无效，不是禁用）",
    ),
    # ---- U07s19 #1：密度必须**真的改变文档**，不能只是把一个值存起来 ----
    # 注入把写 `data-density` 的那一行删掉：控件仍会写 settings.set，服务端也存了，
    # 但页面不变——"密度"变成一个存了不用的值。目标测试断言这一行存在。
    (
        "postel_studio/web/assets/settings.py",
        '    document.documentElement.setAttribute("data-density", chosen);\n',
        "    // 注入：密度只存不应用\n",
        _target_test(
            "test_page_density_is_wired_and_first_paint_is_server_rendered",
            file="test_u07s19_settings_keys",
        ),
        "U07s19 #1：密度不再写 data-density（存了不用的偏好）",
    ),
    # ---- U04 #1：本地仓库不许出现任何「远程 PR」面（Q16 / 规格 §2 D4）----
    # 注入把 PR 页的**数据源**从本地候选换成远程 PR（原型那三条 mock 行的来处）。页面会立刻
    # 变成一个"远程 PR 列表"，而本地仓库根本没有这个面 —— D29 / Q16 明令禁止。
    (
        "postel_studio/web/assets/repo.py",
        'request("candidate.list", { repoId: repoId }, function (err, rows) {',
        'request("remote.pr.list", { repoId: repoId }, function (err, rows) {',
        _target_test(
            "test_pull_requests_page_is_local_submissions_not_remote_prs",
            file="test_u04_repo_views",
        ),
        "U04 #1：PR 页改读 remote.pr.list（本地仓库显示一个它没有的远程 PR 面）",
    ),
    # ---- U04 #2：Insights 不许出现原型里的假柱子（Q15/Q17）----
    # 注入把周桶的计数换成原型那句 `Math.sin`。图会立刻"好看"，但每个数字都是编的。
    (
        "postel_studio/web/assets/repo.py",
        "      if (index >= 0 && index < INS_WEEKS) { buckets[index] += 1; }",
        "      if (index >= 0 && index < INS_WEEKS) {"
        " buckets[index] += Math.sin(index) > 0 ? 2 : 0; }",
        _target_test(
            "test_no_fake_run_rows_and_no_fake_insight_numbers", file="test_u04_repo_views"
        ),
        "U04 #2：commit 周桶换成 Math.sin 的假数据（Insights 的每个数字都变成编的）",
    ),
    # ---- U04 #3：审计行的脱敏不许被摘掉（U04-S40 / doc 11 §7.4）----
    # 审计文件是落盘数据，旧内核写进去的绝对路径会出现在用户截屏里；注入摘掉渲染层的擦除，
    # 目标测试同时断言「没有原样出现」。
    (
        "postel_studio/web/assets/repo.py",
        "        td.textContent = u04Redact(cells[c]);",
        "        td.textContent = cells[c];  // U04 注入：不再脱敏",
        _target_test("test_audit_rows_are_redacted_before_rendering", file="test_u04_repo_views"),
        "U04 #3：审计行不再脱敏（/home/... 与 ghp_... 原样进 DOM）",
    ),
    # ---- U03 #1：mention 的可见名字旁边**绝不出现 `@`**（spec §2 D1；doc 14 §2，冻结 D27）----
    # 注入把 `@` 放回可见名字前面。这正是 doc 14 §1 量过的那件事：`@Name<marker>` 在 GitHub 上
    # 会渲染成一个真正的 user-mention 链接（`fixtures/gfm_postel_markers.json` 的
    # `at_before_marker_would_be_wrong` 就是同一串字节的实测响应），等于替用户 ping 了一个
    # 真人。序列化器的自校验会让它直接拒绝（ValueError），目标测试因此变红——红的成因是
    # 「这条约束被拆」，不是注入把代码改坏了。
    (
        "postel_studio/markers/serializer.py",
        "            output.append(part.visible_name + mention_marker(part.bot_id))",
        '            output.append("@" + part.visible_name + mention_marker(part.bot_id))',
        _target_test("test_serializer_matches_the_documented_bytes", file="test_u03_mentions"),
        "U03 #1：提及的可见名字前被加回 `@`（GitHub 上会 ping 一个真人，D1 被拆）",
    ),
    # ---- U03 #2：marker 必须**真的在正文里**（spec §2 D1/D6；任务书要求 2）----
    # 注入只写可见名字、不写 marker：人眼看上去正文完全正常（`请 Reviewer 看一下`），
    # 但 `markers.parse` 再也认不出这是一个提及——提及的身份（bot_id）在传输里丢了。
    # 目标测试就是那条「写死的字节 → 真帧 → state.db → parse 还原」的 round-trip：
    # 它同时断言 `serialize` 对同一文档产出的字节等于那条写死的串，所以这里变红。
    (
        "postel_studio/markers/serializer.py",
        "            output.append(part.visible_name + mention_marker(part.bot_id))",
        "            output.append(part.visible_name)  # U03 注入：marker 被吞掉",
        _target_test(
            "test_a_mention_round_trips_through_the_real_kernel_frame", file="test_u03_mentions"
        ),
        "U03 #2：marker 不再写进正文（提及的身份在 round-trip 里丢失）",
    ),
    # ---- U01c #1：左栏状态点必须是**真实 run/turn 状态**，不能从 Bot 名字推（Q22）----
    # 原型自己就犯过这个错（`selectRailBot` 按 `data-switch` 名字给状态）。把会话状态分支
    # 换成名字分支，`test_rail_status_dot_comes_from_frame_state` 必须红：它会同时丢掉
    # "读的是 session 状态"这条断言，并撞上"函数体里不许出现 .name"这条。
    (
        "postel_studio/web/assets/motion.py",
        '    if (railSessionState[botId] === "active") { return RAIL_RUN_TEXT.running; }\n',
        "    // U01c 注入：状态点改成按名字推（原型自己的 bug）\n"
        '    var _injectedName = (botById(botId) || {}).name || "";\n'
        '    if (_injectedName === "builder") { return RAIL_RUN_TEXT.running; }\n',
        _target_test("test_rail_status_dot_comes_from_frame_state", file="test_u01c_rail"),
        "U01c #1：状态点按 Bot 名字推（Q22 明令禁止；原型自己犯过的错）",
    ),
    # ---- U01c #2：`--font` / `--cjk` / `--mono` 必须真的定义（U00b F4 / T06）----
    # 删掉 `--font` 的定义：`--cjk` 里那个 `var(--font)` 就回退到继承值，页面字体族悄悄变掉，
    # 而肉眼与字符串 grep 都不一定看得出来。目标测试断言的是定义本身。
    (
        "postel_studio/web/assets/shell.py",
        '    --font: -apple-system, BlinkMacSystemFont, "Segoe UI", "Noto Sans",'
        " Helvetica, Arial,\n"
        "      sans-serif;\n",
        "    /* U01c 注入：--font 定义被删（--cjk 的 var(--font) 静默回退） */\n",
        _target_test("test_page_defines_the_type_scale_tokens", file="test_u01c_rail"),
        "U01c #2：`--font` 未定义（T06：页面静默退回另一套字体族）",
    ),
    # ---- C13 #1：页面是**拼**出来的，不是第二份字面量（纯重构的硬不变量）----
    # 注入把装配点换成「只取第一段」：代码还 import 得动、页面也不会抛错，但 `INDEX_HTML` 与
    # `SECTIONS` 的相等关系断了 —— 这正是"以后有人把页面抄成一份塞回来"会留下的事故现场。
    (
        "postel_studio/web/assets/sections.py",
        'INDEX_HTML: Final = "".join(SECTIONS)',
        "INDEX_HTML: Final = SECTIONS[0]",
        _target_test("test_index_html_is_the_join_of_sections", file="test_c13_page_assembly"),
        "C13 #1：INDEX_HTML 不再由 SECTIONS 拼出（装配点变成装饰品）",
    ),
    # ---- U24 #1：被政策拒绝的调用必须有行（"拒绝看起来像失败"的机制那一半）----
    # 注入把 U24 补上的那条路堵回去：`done` 分支先查 `tool.started` 建过的条目，查不到就 return。
    # 政策拒绝**永远**查不到（R05 D7：它从来没开始过），于是页面又变成"什么都不画"。
    (
        "postel_studio/web/assets/chat.py",
        "      var r = toolRowFor(surface, data);\n      if (!r) { return; }\n",
        "      var r = toolRowFor(surface, data);\n"
        '      if (!surface.entries["tool:" + callId]) { return; }  # 注入：拒绝的调用没有行\n',
        _target_test("test_a_denied_call_draws_its_own_row", file="test_u24_denial_visibility"),
        "U24 #1：政策拒绝的调用不再补行（用户只看到模型在道歉）",
    ),
    # ---- U24 #2：结算过的审批卡必须收成一行（墓碑不许占着活卡的位置）----
    # 注入让「失效」回到原来的大卡：决策那条路还收拢，但重放/终态那条路不收了——用户实测到的
    # 正是"两张已失效的大卡压在答案上面"。
    (
        "postel_studio/web/assets/chat.py",
        "      collapseApproval(card, {\n"
        '        tone: "mut", label: "已失效", middle: why, at: card.dataset.at\n'
        "      });\n",
        "      // 注入：失效的卡继续占一整张卡\n",
        _target_test(
            "test_settled_cards_collapse_and_live_cards_do_not",
            file="test_u24_denial_visibility",
        ),
        "U24 #2：失效率的审批卡不再收成一行（墓碑占着活卡的位置）",
    ),
    # ---- U30 #1：查不到必须如实说查不到，不能把失败说成「已是最新」----
    # 注入把唯一能说「已是最新」的状态改成失败分支的答案：离线/超时/被墙/HTTP 错都变成
    # `up-to-date`。目标用例逐 reason 断言 `unknown`，所以这条注入必须让它红。
    (
        "postel_studio/api/update_rpc.py",
        "            return _payload(current, UNKNOWN, None, None, exc.reason)\n",
        "            return _payload(current, UP_TO_DATE, None, None, None)  "
        "# 注入：查不到说成已是最新\n",
        _target_test(
            "test_a_fetch_failure_is_unknown_with_its_reason_and_never_claims_to_be_current",
            file="test_u30_update_check",
        ),
        "U30 #1：抓取失败被报成已是最新（离线/被墙被误读为最新）",
    ),
    # ---- U30 #2：日志不许写 URL 的查询串 / fragment / userinfo ----
    # 注入让 safe_target 原样返回 URL：日志行里就带上了 `?token=…`。
    (
        "postel_studio/api/update_rpc.py",
        '    return f"{parts.scheme}://{host}{parts.path}"\n',
        "    return url  # 注入：日志写原始 URL（带 query）\n",
        _target_test(
            "test_the_log_never_contains_a_query_string_fragment_or_userinfo",
            file="test_u30_update_check",
        ),
        "U30 #2：日志把 URL 查询串写了出来（token 进了 kernel.log）",
    ),
    # ---- U30 #3：页面把 unknown 画成「已是最新」----
    # 注入改的是页面脚本里唯一的 unknown 渲染入口；node 探针在真实脚本上读回文案。
    (
        "postel_studio/web/assets/settings.py",
        '    updateShow("unknown", "查不到：" + why, "");\n',
        '    updateShow("up-to-date", "已是最新（" + why + "）。", "");  '
        "// 注入：查不到说成已是最新\n",
        _target_test(
            "test_the_shipped_update_script_is_opt_in_one_request_per_click_and_truthful",
            file="test_u30_update_check",
        ),
        "U30 #3：页面的查不到被画成已是最新（用户读到假结论）",
    ),
    # ---- U30 #4：页面加载就自动查（opt-in 网络被破坏）----
    # 注入在脚本末尾直接调一次 checkForUpdate()；静态契约用例钉着「脚本加载不调」。
    (
        "postel_studio/web/assets/settings.py",
        '  if (stUpdateCheck) { stUpdateCheck.addEventListener("click", checkForUpdate); }\n',
        '  if (stUpdateCheck) { stUpdateCheck.addEventListener("click", checkForUpdate); }\n'
        "  checkForUpdate();  // 注入：页面加载即查\n",
        _target_test(
            "test_the_page_has_one_opt_in_call_site_and_no_timer",
            file="test_u30_update_check",
        ),
        "U30 #4：脚本加载时就自动发帧（opt-in 网络变成后台检查）",
    # ---- U29：流式回复的关模式守卫 + 网络图片的 https / 公网主机白名单（issue #167）----
    (
        "postel_studio/web/assets/chat.py",
        "    if (!chatStreamRepliesEnabled()) { return; }\n",
        "    // U29 注入：流式守卫被删（流式关闭时 delta 也会照常上屏）\n",
        _target_test("test_stream_off_paints_nothing_until_done", file="test_u29_chat_prefs"),
        "U29 #1：流式关闭不再拦住 delta（半成品逐字上屏）",
    ),
    (
        "postel_studio/web/assets/repo.py",
        r"    if (!/^https:\\/\\//i.test(text)) { return null; }" + "\n",
        r"    if (!/^(https?|data|javascript):/i.test(text)) { return null; }" + "\n",
        _target_test(
            "test_image_urls_that_are_not_public_https_are_refused",
            file="test_u29_chat_prefs",
        ),
        "U29 #2：scheme 白名单放宽（http 等非 https 的图片地址也能通过校验）",
    ),
    (
        "postel_studio/web/assets/repo.py",
        "    if (!hostname || !u29ImageHostIsPublic(hostname)) { return null; }\n",
        "    if (!hostname) { return null; }  // U29 注入：内网主机不再被拒\n",
        _target_test(
            "test_image_urls_that_are_not_public_https_are_refused",
            file="test_u29_chat_prefs",
        ),
        "U29 #3：公网主机检查被删（127.0.0.1 / localhost / [::1] 也能通过校验）",
    ),
)
