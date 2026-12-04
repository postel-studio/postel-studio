"""Reverse injections — remote / PRP / credentials (G01, G02, G04–G07, C02).

Part of the C06 split: one append point per slice area. The runner in
`tests/test_reverse_checks.py` imports the assembled `INJECTIONS` from
`tests.reverse_checks`; add new cases to the family module whose area you touched,
never to the assembly.
"""

from __future__ import annotations

from tests.reverse_checks.common import _target_test

INJECTIONS: tuple[tuple[str, str, str, str, str], ...] = (
    # ---- G01：PRP seam 的三条硬约束（09 §2.1）----
    # 这一刀没有页面、没有网络，能被「改坏却不被发现」的只有三处语义：marker 原样透传、
    # 写操作的 capability 门控、cursor 的查询绑定。各注入一条。
    (
        "postel_studio/remote/types.py",
        "        return self.raw_body\n",
        '        return self.raw_body.replace("<postel-", "")  # 注入：body 开始归一化 marker\n',
        _target_test("test_marker_bodies_pass_through_byte_for_byte", file="test_remote_contract"),
        "G01 #1 / D3：Comment.body 归一化（剥掉 marker）→ 原始 body 不再逐字节透传",
    ),
    (
        "postel_studio/remote/fake.py",
        '        require_capability(self.capabilities(), Capability.COMMENT, op="post_comment")\n',
        "        pass  # 注入：评论不再受 capability 门控\n",
        _target_test(
            "test_write_ops_are_capability_gated[post_comment]", file="test_remote_contract"
        ),
        "G01 #2 / D11：post_comment 取消 capability 门控（只读适配器也能发评论）",
    ),
    (
        "postel_studio/remote/pagination.py",
        "    if decoded_query != query:\n",
        "    if False:  # 注入：cursor 不再绑定查询\n",
        _target_test("test_foreign_cursor_is_conflict", file="test_remote_contract"),
        "G01 #3 / D8：cursor 不再校验查询指纹（别人查询的游标静默返回另一段窗口）",
    ),
    # ---- G02：凭据边界的三大硬约束（09 §2.1）----
    # 这一刀碰的是「token 不能泄漏 / OAuth state 不能跳 / capability 不能撒谎」三条安全约束，
    # 每条都必须有一条注入证明测试真的守得住，而不是「写了测试」。
    (
        "postel_studio/remote/github/errors.py",
        # C05 起 errors.py 走 `redact_url`（形状 + URL userinfo）：注入点跟着换成它，
        # 缺陷语义不变——「脱敏函数变成恒等函数」。
        "from postel_studio.security.redact import redact_url\n",
        "def redact_url(text: str) -> str:  # 注入：脱敏函数换成恒等函数\n    return text\n",
        _target_test("test_error_messages_never_contain_the_token", file="test_github_adapter"),
        "G02 #1 / D5：把唯一的 redact 换成恒等函数（错误消息里开始回显真实 token）",
    ),
    (
        "postel_studio/remote/github/oauth.py",
        (
            "        if event.state is None or not secrets.compare_digest("
            "event.state, expected_state):\n"
        ),
        "        if False:  # 注入：loopback 不再校验 state\n",
        _target_test("test_loopback_rejects_a_mismatched_state", file="test_github_oauth"),
        "G02 #2 / D6：loopback 回调不再比对 state（CSRF 回调会被当成合法授权）",
    ),
    (
        "postel_studio/remote/github/adapter.py",
        "        return GITHUB_READ_CAPABILITIES\n",
        "        return GITHUB_PLATFORM_CAPABILITIES  # 注入：capability 撒谎\n",
        _target_test("test_effective_capabilities_are_read_only", file="test_github_adapter"),
        "G02 #3 / D8：capabilities() 改成平台的 {read,comment,pull_request} "
        "（声明了写能力但写操作仍 forbidden）",
    ),
    # ---- G06：本地 git 适配器的四条硬约束（capability 诚实 / ref / path / 只跑本地只读子命令）----
    # 能力门控是「绝不假成功」的唯一一道锁：拆掉它，post_comment 会落到下面那句防御性 platform
    # 上，目标测试断言的 `kind is FORBIDDEN` 变红（不是 TypeError 之类的假红）。
    (
        "postel_studio/remote/local.py",
        "        require_capability(self.capabilities(), capability, op=op)",
        "        pass  # G06 注入：能力门控被拆",
        _target_test(
            "test_write_ops_are_forbidden_with_permission_denied[post_comment]",
            file="test_local_adapter",
        ),
        "G06 #1 / D11：写操作拆掉 capability 门控 → 只读适配器不再 forbidden（可能假成功）",
    ),
    # ref 校验拆掉后 `main~1` 会被 git 当成合法 rev expression 解析成功——PRP 的 ref 变成第二套
    # 查询语言，且拒绝路径消失（返回真实数据而不是 not_found）。
    (
        "postel_studio/remote/local.py",
        "        name = validated_ref(ref, op=op)",
        "        name = ref  # G06 注入：ref 校验被拆",
        _target_test("test_rev_expression_refs_are_refused", file="test_local_adapter"),
        "G06 #2 / D5：不校验 ref → rev expression（main~1 / HEAD^）被当成分支名接受",
    ),
    # 路径校验拆掉后 `./README.md` 在 git 里**真的会解析到内容**（实测），所以这不是纯参数洁癖：
    # 越界形状的入参从 not_found 变成返回数据，目标测试的 pytest.raises 变红。
    (
        "postel_studio/remote/local.py",
        '    if any(segment in ("", ".", "..") for segment in path.split("/")):',
        "    if False:  # G06 注入：路径点段校验被拆",
        _target_test("test_unusual_path_arguments_are_refused", file="test_local_adapter"),
        "G06 #3 / D6：不拒绝 `.` 段 → ./README.md 被 git 解析，非法入参静默变成数据",
    ),
    # 「无网络」的机械形式就是这份白名单：往里加 fetch，无网络声明当场变成一句空话。目标测试
    # 同时断言集合精确相等与和网络子命令不相交。
    (
        "postel_studio/remote/local.py",
        '    {"cat-file", "for-each-ref", "log", "ls-tree", "rev-parse", "symbolic-ref"}',
        '    {"cat-file", "fetch", "for-each-ref", "log", "ls-tree", "rev-parse", "symbolic-ref"}',
        _target_test("test_only_local_git_subcommands_are_allowed", file="test_local_adapter"),
        "G06 #4 / D13：白名单混进 fetch（或任何网络子命令）→ 离线适配器可以碰网络",
    ),
    # 05 §3.3 的三条环境约束在 G06 是第二份实现（PRP 不 import gitops，D1），漂了不会有人发现
    # ——除非这条断言。改成 "1"（缺省会等密码）就是让内核在处理链路上挂住。
    (
        "postel_studio/remote/local.py",
        '    env["GIT_TERMINAL_PROMPT"] = "0"',
        '    env["GIT_TERMINAL_PROMPT"] = "1"',
        _target_test("test_git_environment_is_hardened", file="test_local_adapter"),
        "G06 #5 / D13：去掉 GIT_TERMINAL_PROMPT=0 → git 会在无 tty 时等密码卡住",
    ),
    # ---- G04：写面的三条硬约束（09 §2.1）----
    # 这一刀第一次真正往远端写东西，三条约束都必须有注入证明测试守得住：
    # body 逐字节（marker 身份证据）、能力门在**任何请求之前**、token 不进错误消息。
    (
        "postel_studio/remote/github/adapter.py",
        '        payload: dict[str, object] = {"body": body}\n',
        "        payload: dict[str, object] = {"
        '"body": body.replace(chr(13), "")}  # 注入：把 CRLF 归一化（marker 体被改写）\n',
        _target_test("test_post_comment_sends_the_body_byte_for_byte", file="test_github_write"),
        "G04 #1 / D3：POST 前把 body 的 CR 去掉（body 不再逐字节，marker 契约被破坏）",
    ),
    (
        "postel_studio/remote/github/adapter.py",
        '        require_capability(self.capabilities(), Capability.COMMENT, op="post_comment")\n'
        "        marker = idempotency_prefix(body, marker_envelope.marker)\n",
        "        marker = idempotency_prefix(body, marker_envelope.marker)  "
        "# 注入：去掉 comment 能力门\n",
        _target_test(
            "test_post_comment_requires_the_comment_capability_before_any_request",
            file="test_github_write",
        ),
        "G04 #2 / D2：post_comment 不再先 require_capability（没有能力也会发请求）",
    ),
    (
        "postel_studio/remote/github/errors.py",
        # C05 起 errors.py 走 `redact_url`（形状 + URL userinfo）：注入点跟着换成它，
        # 缺陷语义不变——「脱敏函数变成恒等函数」。
        "from postel_studio.security.redact import redact_url\n",
        "def redact_url(text: str) -> str:  # 注入：脱敏函数换成恒等函数\n    return text\n",
        _target_test("test_write_errors_never_contain_the_token", file="test_github_write"),
        "G04 #3 / D8：把唯一的 redact 换成恒等函数（写操作的错误消息回显真实 token）",
    ),
    # ---- G05：标记的信任位、围栏字面性、G04 前缀身份 ----
    (
        "postel_studio/markers/trust.py",
        "    return lookup.is_trusted("
        "account_id=account_id, platform_comment_id=platform_comment_id)",
        "    return True  # 注入：信任判定被绕过，任何评论的 marker 都被采信",
        _target_test("test_spoofed_marker_in_an_unrecorded_comment_is_inert", file="test_markers"),
        "G05 #1 / D5：markers_honoured 不问 lookup 恒返回 True（伪造 marker 变成真身份）",
    ),
    (
        "postel_studio/markers/parser.py",
        '    if start != 0 and raw[start - 1] != "\\n":',
        "    if True:  # 注入：围栏识别被拆，代码块里的 marker 会被当成真 marker",
        _target_test("test_a_marker_inside_a_fenced_block_is_literal_text", file="test_markers"),
        "G05 #2 / D4：解析器不再识别围栏（代码块里引用的 marker 变成活的 mention）",
    ),
    (
        "postel_studio/markers/serializer.py",
        "        body = bot_marker(message.bot_id, message.attempt_id) + body",
        "        body = body  # 注入：bot marker 不再是正文前缀（G04 的前缀身份被拆）",
        _target_test(
            "test_bot_body_starts_with_the_body_marker_and_g04_prefix_holds",
            file="test_markers",
        ),
        "G05 #3 / D8：Bot 正文不再以 <postel-b-…> 开头（G04 的 startswith 查重失去身份）",
    ),
    # ---- G07：跨适配器 conformance runner 必须抓得住"适配器说谎" ----
    # 假适配器声称 post_comment 成功，却不再把评论存进 dataset：返回的 Comment 读不回来。
    # conformance 的 write_honesty:post_comment 因此变红（"claims it but never posts"）。
    (
        "postel_studio/remote/fake.py",
        "        existing.append(comment)\n        return comment",
        "        return comment  # G07 注入：声称发帖成功，但从不存储（说谎的适配器）",
        _target_test("test_fake_adapter_passes_the_conformance_suite", file="test_conformance"),
        "G07 #1 / D11：" + "假适配器不再存储它声称创建成功的评论 → conformance runner 必须变红",
    ),
    # 假适配器在读出路径把 marker 转义：raw body 不再是逐字节原文（marker 被改写）。
    # conformance 的 raw_body_preservation 因此变红（marker-mutating adapter）。
    (
        "postel_studio/remote/fake.py",
        "        return tuple(self._dataset.comments.get(number, ()))",
        "        return tuple(\n"
        "            replace(\n"
        "                comment,\n"
        '                raw_body=comment.raw_body.replace("<postel-", "&lt;postel-"),\n'
        "            )\n"
        "            for comment in self._dataset.comments.get(number, ())\n"
        "        )  # G07 注入：raw body 被 HTML 转义（marker-mutating 适配器）",
        _target_test("test_fake_adapter_passes_the_conformance_suite", file="test_conformance"),
        "G07 #2 / D9：list_comments 把 marker 转义后再返回（逐字节原文被破坏）",
    ),
    # ---- C02：304 不得让缓存 header 决定「列表到此结束」 ----
    # 恢复旧行为：分页读对已缓存成「最后一页」的页照样发 If-None-Match，304 后拿缓存 header
    # 判「没有下一页」→ 旧页之后追加的评论被静默吞掉（G07 Q6）。
    (
        "postel_studio/remote/github/adapter.py",
        "        if paginated and cached is not None and not _next_link(cached[2]):\n"
        '            # The cached verdict "this is the last page" cannot be'
        " revalidated cheaply: a 304\n"
        "            # proves only that the body is unchanged, and it carries no Link."
        " Pay for a live 200.\n"
        "            etag = None\n",
        "        if False:  # C02 注入：缓存 header 重新决定「这是最后一页」\n"
        "            etag = None\n",
        _target_test(
            "test_etag_cache_does_not_hide_a_comment_that_opens_a_new_page",
            file="test_github_adapter",
        ),
        "C02 / D1：304 + 缓存 header 重新决定「列表结束」→ 追加的评论被隐藏（写入后读不到）",
    ),
)
