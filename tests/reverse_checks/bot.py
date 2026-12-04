"""Reverse injections — bots, charter, seeding (S6, S8).

Part of the C06 split: one append point per slice area. The runner in
`tests/test_reverse_checks.py` imports the assembled `INJECTIONS` from
`tests.reverse_checks`; add new cases to the family module whose area you touched,
never to the assembly.
"""

from __future__ import annotations

from tests.reverse_checks.common import _target_test

INJECTIONS: tuple[tuple[str, str, str, str, str], ...] = (
    # ---- S6：Bot 惰性播种 / charter 记忆空间 / 页面渲染（D12 的 5 条）----
    (
        "postel_studio/storage/paths.py",
        "    if not charter.exists():  # D3：已存在就不动，绝不覆盖用户编辑\n"
        '        atomic_write(charter, CHARTER_TEMPLATE.format(name=name).encode("utf-8"))',
        '    atomic_write(charter, CHARTER_TEMPLATE.format(name=name).encode("utf-8"))',
        _target_test(
            "test_ensure_memory_space_never_overwrites_an_existing_charter",
            file="test_bot_charter",
        ),
        "S6 #1：ensure_memory_space 每次都用模板覆盖 charter.md（D2/D3 幂等被破坏）",
    ),
    (
        "postel_studio/storage/paths.py",
        '        atomic_write(charter, CHARTER_TEMPLATE.format(name=name).encode("utf-8"))',
        '        charter.write_text(CHARTER_TEMPLATE.format(name=name), encoding="utf-8")',
        _target_test("test_ensure_memory_space_layout_and_permissions", file="test_bot_charter"),
        "S6 #2：charter 写入不用 atomic_write 而用 write_text（0644，非原子；T38）",
    ),
    (
        "postel_studio/storage/paths.py",
        "        path.mkdir(parents=True, exist_ok=True)\n"
        "        _chmod(path, DIR_MODE)  # 显式收紧：umask 让 mkdir 的默认 mode 变松（T38）",
        "        path.mkdir(parents=True, exist_ok=True)",
        _target_test("test_ensure_memory_space_layout_and_permissions", file="test_bot_charter"),
        "S6 #3：每层建完不 chmod（umask 022 下父级是 0755；T38）",
    ),
    (
        "postel_studio/storage/paths.py",
        "    if not bot_name_ok(name):\n"
        '        raise ValueError(f"bot 名字不合法：{name!r}")\n'
        "    path = bots_root() / repo_id / name",
        "    path = bots_root() / repo_id / name",
        _target_test(
            "test_ensure_memory_space_rejects_names_that_escape_bots_root",
            file="test_bot_charter",
        ),
        "S6 #4：进路径前不校验 bot 名字白名单（`..` 恰好 resolve 回 bots 根，越界断言拦不住）",
    ),
    (
        "postel_studio/web/assets/motion.py",
        "      charterContent.textContent ="
        ' String(payload.content == null ? "" : payload.content);',
        '      charterContent.innerHTML = String(payload.content == null ? "" : payload.content);',
        _target_test("test_page_never_uses_inner_html_in_bot_panels", file="test_bot_charter"),
        "S6 #5：charter 全文从 textContent 改成 innerHTML（用户可编辑文本进 HTML）",
    ),
    # ---- S8：建 Bot 的四条硬约束 + 一条页面契约 ----
    (
        "postel_studio/api/bots.py",
        "        if isinstance(raw, str) and raw in UNASSIGNABLE_PERMISSIONS:\n"
        "            raise _fail(NOT_SUPPORTED, MSG_PERMISSION_UNSUPPORTED)",
        "        pass",
        _target_test("test_create_rejects_l3_and_l4", file="test_bot_create"),
        "S8 #1：`L3`/`L4` 不再被单独拒绝（会掉进 INVALID_PARAMS——码不再说清'有但不给'）",
    ),
    (
        "postel_studio/domain/models.py",
        'BOT_NAME_RE: Final = re.compile(r"^[a-z][a-z0-9-]{0,31}$")',
        'BOT_NAME_RE: Final = re.compile(r"^[a-z][a-z0-9-]{0,99}$")',
        _target_test("test_create_rejects_illegal_names", file="test_bot_create"),
        "S8 #2：名字白名单放宽到 99 字（超长名字被接受并真的建出目录）",
    ),
    (
        "postel_studio/domain/models.py",
        "BOT_PERMISSION_DEFAULT: Final = Permission.L1",
        "BOT_PERMISSION_DEFAULT: Final = Permission.L0",
        _target_test("test_create_defaults_to_l1", file="test_bot_create"),
        "S8 #3：新建 Bot 的默认级别从 L1 掉到 L0（05 §2.2 的默认值被改掉）",
    ),
    (
        "postel_studio/api/bots.py",
        "        repo = self._require_repo(params)\n"
        "        return [self._split(bot) for bot in self._store.list_for_repo(repo.repo_id)]",
        "        repo = self._require_repo(params)\n"
        "        found = self._store.list_for_repo(repo.repo_id)\n"
        "        if not found:\n"
        "            ensure_memory_space(repo.repo_id, 'seeded')\n"
        "            found = [\n"
        "                self._store.insert(\n"
        "                    Bot(\n"
        "                        bot_id=bot_id(repo.repo_id, 'seeded'),\n"
        "                        repo_id=repo.repo_id,\n"
        "                        name='seeded',\n"
        "                        permission='L1',\n"
        "                        agent_kind=None,\n"
        "                        created_at=0.0,\n"
        "                    )\n"
        "                )\n"
        "            ]\n"
        "        return [self._split(bot) for bot in found]",
        _target_test("test_list_on_a_repo_with_no_bots_writes_nothing", file="test_bot_create"),
        "S8 #4：惰性播种复活（一个 GET 又开始落行 + 建目录，U17 第一半被推翻）",
    ),
    (
        "postel_studio/web/assets/shell.py",
        '        <option value="L2+">L2+ · 开本仓库 PR</option>\n'
        "      </select>\n"
        '      <div id="bot-create-actions">',
        '        <option value="L2+">L2+ · 开本仓库 PR</option>\n'
        '        <option value="L3">L3 · 跨仓库 PR</option>\n'
        "      </select>\n"
        '      <div id="bot-create-actions">',
        _target_test(
            "test_page_permission_select_lists_exactly_four_levels", file="test_bot_create"
        ),
        "S8 #5：新建表单的下拉多出 L3（产品红线：第一版永不授予 L3/L4）",
    ),
)
