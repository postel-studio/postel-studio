"""`bot.list` / `bot.create` / `bot.set_permission` / `memory.charter.get` 的业务编排
（S6 D1–D6，S8 D1–D7）。

与 `api/repository.py` 同一层、同一纪律：**不碰 fastapi**，只吃 `dict`、返回 `dict`/`list[dict]`，
错误一律翻成 07 §1.3 的码。

四处裁决的落点：

- **S8 D7 起 `bot.list` 是纯读**：S6 的惰性播种（一个读方法会落一行）已删除——创建是**人的动作**
  （`create`），一个 Bot 都没有的仓库就回空数组（U17 的第一半在这里结案）。
- **S8 D6 先判后写**：`create` 的前五步（repoId / 名字 / 权限 / agentKind / 重名）都不碰磁盘，
  所以被拒绝的请求**什么都没留下**；第六步建记忆空间，第七步落行。
- **D5 文件是事实源**：`charterRev` 现场按 charter 内容算、摘要按五条规则提取；DB **不存**
  charter 的派生态（schema v7 删掉了 `bots.charter_rev`——#38 / U17②：那个列只写一次、
  从无读路径，留着就是让人读到过期值）。
- **D9 路径显示**：`memoryPath` 给**绝对路径**原样，不伪装成 `~`——状态根可被 `POSTEL_HOME`
  覆盖，把临时路径显示成 `~/.postel/...` 是假话。
"""

from __future__ import annotations

import contextlib
import hashlib
import re
import sqlite3
import time
from typing import Final, Protocol

from postel_studio.api import frames
from postel_studio.api.protocol_errors import protocol_error_to_frame
from postel_studio.api.roles import require_manager
from postel_studio.domain import protocol
from postel_studio.domain.models import (
    BOT_ROLE_DEFAULT,
    UNASSIGNABLE_PERMISSIONS,
    Bot,
    Permission,
    Repo,
    bot_id,
    bot_name_ok,
    permission_parse,
    preset_for_role,
)
from postel_studio.memory import inject as context_inject
from postel_studio.storage.db import BotStore, RepoStore
from postel_studio.storage.paths import bot_memory_dir, ensure_memory_space, read_charter

# 07 §1.3 已登记的码。`REPO_NOT_BOUND` 在 frames 里没有定义（那是纯帧层）。
INVALID_PARAMS: Final = frames.INVALID_PARAMS
INTERNAL: Final = frames.INTERNAL
NOT_SUPPORTED: Final = "NOT_SUPPORTED"
REPO_NOT_BOUND: Final = "REPO_NOT_BOUND"
# S8 新增（07 §1.3 同表）：创建撞名。为什么不是 INVALID_PARAMS——页面按**码**选文案，
# 把一个合法的名字说成"名字不合法"就是假话（S8 D5）。
ALREADY_EXISTS: Final = "ALREADY_EXISTS"

# 错误文案：**可读、面向人、不含任何用户输入**（05 §4.2）。改文案不需要改码。
MSG_REPO_ID_INVALID: Final = "repoId 参数缺失或不是字符串"
MSG_REPO_NOT_BOUND: Final = "仓库未绑定"
MSG_BOT_ID_INVALID: Final = "botId 参数缺失或不是字符串"
MSG_BOT_NOT_FOUND: Final = "找不到这个 Bot"
MSG_MEMORY_FAILED: Final = "记忆目录或 charter 读写失败"
# 名字被拒时把**规则**说清楚：人不该为了一条白名单去翻文档。规则是固定的，不回显输入。
MSG_NAME_INVALID: Final = "名字不合法：1–32 位，小写字母开头，只能用小写字母、数字和连接符"
MSG_PERMISSION_INVALID: Final = "权限级别不合法"
MSG_PERMISSION_UNSUPPORTED: Final = "第一版不支持这个权限级别（L3 / L4）"
MSG_BOT_ROLE_INVALID: Final = "role 必须是 manager 或 worker"
MSG_AGENT_KIND_UNSUPPORTED: Final = "第一版还不能指定 Agent 通道（S9 才会验证）"
MSG_AGENT_KIND_INVALID: Final = "agentKind 只能缺省或为 null"
MSG_ALREADY_EXISTS: Final = "这个仓库已经有叫这个名字的 Bot"
# U10（additive）：`bot.create {folderId}`。这是**入参**扩展，不是载荷扩展——D1 的 8 字段
# 契约一个字节不动（repo 视图的 `bot.list` 仍按它断言）。分组是否存在由调用方注入的 store 判。
MSG_FOLDER_ID_INVALID: Final = "folderId 必须是非空字符串"
MSG_FOLDER_NOT_FOUND: Final = "找不到这个分组"
MSG_FOLDER_STORE_MISSING: Final = "这个内核没有接入分组存储"

# D5 第 5 条：没有正文时的摘要——不是空串，也不编造职责。
DEFAULT_SUMMARY: Final = "尚未填写职责"
SUMMARY_MAX_CHARS: Final = 80

# `BotService` 里有个方法叫 `list`，类作用域的 `list[...]` 会被 mypy 解析成那个方法
# （`valid-type`）。所以列表载荷的类型用模块级别名（与 `repository.py` 同一处教训）。
type BotPayloads = list[dict[str, object]]


class GrantRepo(Protocol):
    """V09 D5's one-way seam: `(botId, repoId, maxPermission)` → a durable grant row."""

    def __call__(self, bot_id: str, repo_id: str, max_permission: str) -> object: ...


class FolderLookup(Protocol):
    """`bot.create {folderId}` 需要的两个分组能力（`api/protocol_store.ProtocolStore` 实现）。

    只声明用到的那两个方法：handler 不 import 存储模块（T14 的同一条纪律），测试也能传一个
    只有这两条能力的替身。`update_bot_profile` 是**同一个** store 上的写入口（D04a 的唯一
    profile 写边界），所以这里不新开一条 `bots` 写路径。
    """

    def get_folder(self, folder_id: str) -> object | None: ...

    def update_bot_profile(self, bot_id: str, fields: dict[str, object]) -> bool: ...


_COMMENT = re.compile(r"<!--.*?-->", re.DOTALL)  # D5 第 1 条：整段 HTML 注释
_EMPHASIS = re.compile(r"\*\*|[*_`]")  # D5 第 3 条：行内强调标记


def _fail(code: str, message: str) -> frames.FrameError:
    """帧层错误（`FrameError` 由网关原样翻成 `ok:false` 帧）。"""
    return frames.FrameError(code, message)


def charter_rev(content: str) -> int:
    """D5：`int(sha256(content.encode("utf-8")).hexdigest()[:8], 16)`——随内容变、无状态。"""
    return int(hashlib.sha256(content.encode("utf-8")).hexdigest()[:8], 16)


def charter_summary(content: str) -> str:
    """D5 的摘要五条（顺序即契约，`tests/test_bot_charter.py` 逐条覆盖）。

    跳过标题行 / 空行 / HTML 注释 → 取第一个正文段落（多行拼成一段）→ 去强调标记 →
    超过 80 字符截断加 `…` → 没有正文回 `DEFAULT_SUMMARY`。
    """
    body: list[str] = []
    for line in _COMMENT.sub("", content).splitlines():
        stripped = line.strip()
        if not stripped or stripped.startswith("#"):
            if body:  # 段落结束：下一个空行或标题行
                break
            continue
        body.append(stripped)
    if not body:
        return DEFAULT_SUMMARY
    summary = _EMPHASIS.sub("", " ".join(body))
    if len(summary) <= SUMMARY_MAX_CHARS:
        return summary
    return summary[:SUMMARY_MAX_CHARS] + "…"


class BotService:
    """S6 的两个读方法 + S8 的两个写方法。构造时接收两个 store（依赖注入，测试用临时库）。

    `RepoStore` 只用来回答「repoId 查不查得到」（D6 的 `REPO_NOT_BOUND`）；Bot 自己的表在
    `BotStore`。两个 store 各开一条 SQLite 连接，与 `app.py` 里既有的 `RepoStore` 同款。
    """

    def __init__(
        self,
        store: BotStore,
        repos: RepoStore,
        folders: FolderLookup | None = None,
        *,
        grant_repo: GrantRepo | None = None,
    ) -> None:
        self._store = store
        self._repos = repos
        # U10：可选的第三件依赖。不传时 `folderId` 一律 `INVALID_PARAMS`——"这个内核没有分组
        # 存储"不能被静默忽略成一个建在根上的 Bot（那会让调用方以为它进了分组）。
        self._folders = folders
        # V09（issue #127 D5）：把 Bot 建在某个仓库里，就是把它**授权**在那份仓库里。没有这条
        # 授权，v13 之后新建的 Bot 每次 `worktree.acquire`/派活都会 `PERMISSION_DENIED`——授权
        # 表是 fail-closed 的，回填只覆盖迁移那一刻已经存在的配对。这是一次**人的**动作
        # （`bot.create {repoId}`），与 `workspace.grant` 同一个写入口；模型永远拿不到它。
        self._grant_repo = grant_repo

    def list(self, params: dict[str, object]) -> BotPayloads:
        """`bot.list`：列出仓库下的 Bot。**纯读**——一个都没有就回 `[]`（S8 D7）。"""
        repo = self._require_repo(params)
        return [self._split(bot) for bot in self._store.list_for_repo(repo.repo_id)]

    def create(self, params: dict[str, object]) -> dict[str, object]:
        """`bot.create`：判完再写（S8 D6 的七步，前五步不碰磁盘）。

        D09：`role` 与 `permission` 是两根轴。入站只给 `role` 时按**预设**展开权限
        （`bot.presets` 的同一份表）；显式 `permission` 仍然优先（脚本/旧客户端的兼容路径）。
        """
        repo = self._require_repo(params)
        name = self._require_name(params)
        role = self._role(params)
        permission = self._permission(params, default=self._preset_permission(role))
        self._refuse_agent_kind(params)
        folder_id = self._folder_id(params)
        composite = bot_id(repo.repo_id, name)
        if self._store.get(composite) is not None:
            raise _fail(ALREADY_EXISTS, MSG_ALREADY_EXISTS)
        try:
            # 缺什么建什么；已有 charter 绝不覆盖（S6 D3）——所以同名重试是安全的。
            # 不读正文：落库只需要身份/权限/时间，`charterRev` 由 `_split` 现场算（D5）。
            ensure_memory_space(repo.repo_id, name)
        except OSError as exc:  # 权限 / 磁盘满：D6 的 INTERNAL
            raise _fail(INTERNAL, MSG_MEMORY_FAILED) from exc
        try:
            bot = self._store.insert(
                Bot(
                    bot_id=composite,
                    repo_id=repo.repo_id,
                    name=name,
                    permission=str(permission),
                    agent_kind=None,  # D4：S9 之前没有任何通道被验证过
                    created_at=time.time(),
                ),
                role=role,
            )
        except sqlite3.IntegrityError as exc:
            # 今天只有一种现实成因：两个并发的同名创建都过了第 5 步（各持自己的锁）。
            # 仓库行刚被 `_require_repo` 证明存在，而 `repo.unbind` 还没实现——所以这里不会是
            # 外键错。S22 做 unbind 时必须回来重看这一行（S8 D6）。
            raise _fail(ALREADY_EXISTS, MSG_ALREADY_EXISTS) from exc
        if self._grant_repo is not None:
            # V09 D5: 建在这个仓库里 = 授权在这个仓库里（按 Bot 当前的阶梯）。
            # 授权写失败**不让创建失败**：Bot 行是真的，而缺授权是可修的（`workspace.grant`），
            # 静默把一次成功的创建翻成失败会让调用方重试并撞 `ALREADY_EXISTS`。
            with contextlib.suppress(Exception):
                self._grant_repo(bot.bot_id, repo.repo_id, str(permission))
        if folder_id is not None:
            # 第七步之后的一个**附加**写：先把 Bot 建出来，再把它放进分组。第二写失败时
            # 返回 INTERNAL 而不是"创建成功但没进分组"——调用方按码决定要不要重试；
            # 本内核的单用户模型让这个窗口足够小，且比静默丢参数诚实。
            self._place_in_folder(bot.bot_id, folder_id)
        return self._split(bot)

    def set_permission(
        self, params: dict[str, object], *, actor: str | None = None
    ) -> dict[str, object]:
        """`bot.set_permission`：改权限并回载荷（S8 D1/D2）。同值不写库。

        D09：改一个 Bot 的权限是管理动作（05 §2.3 也禁止 Bot 改自己的级别），所以过
        `require_manager`。`BotService` 没有类级 `@guarded`，这里就地翻成帧错误。
        """
        try:
            require_manager(actor, bots=self._store)
        except protocol.ProtocolError as exc:  # the same registered code at the frame
            raise protocol_error_to_frame(exc) from None
        bot = self._require_bot(params)
        permission = self._permission(params, default=None)
        if bot.permission == permission:  # 幂等：不制造一次无意义的写
            return self._split(bot)
        updated = self._store.set_permission(bot.bot_id, str(permission))
        if updated is None:  # 竞态：刚读到、现在没了。07 §1.3 没有更贴的码（与 D6 一致）
            raise _fail(INVALID_PARAMS, MSG_BOT_NOT_FOUND)
        return self._split(updated)

    def charter_get(self, params: dict[str, object]) -> dict[str, object]:
        """`memory.charter.get`：`{content, rev}`，正文与 rev 都来自 charter 文件（D5）。"""
        bot = self._require_bot(params)
        try:
            # 缺目录/缺 charter 时自愈（缺什么建什么）；已有 charter 绝不覆盖（D3）。
            ensure_memory_space(bot.repo_id, bot.name)
            content = read_charter(bot.repo_id, bot.name)
        except OSError as exc:  # 权限 / 磁盘满：D6 的 INTERNAL
            raise _fail(INTERNAL, MSG_MEMORY_FAILED) from exc
        return {"content": content, "rev": charter_rev(content)}

    def context_preview(self, params: dict[str, object]) -> dict[str, object]:
        """`memory.context.preview`（S17）：只读来源清单，冲突只标 `conflict` 不抛错。

        S17 D1/D4：AGENTS.md/README.md 从绑定仓库**实时读取**，不写盘；Bot charter 用
        `inject.py` 的只读路径。仓库查不到 → `REPO_NOT_BOUND`（07 §1.3）。
        """
        bot = self._require_bot(params)
        repo = self._repos.get(bot.repo_id)
        if repo is None:
            raise _fail(REPO_NOT_BOUND, MSG_REPO_NOT_BOUND)
        try:
            return context_inject.preview(repo.path, bot.repo_id, bot.name)
        except OSError as exc:  # 磁盘读失败：既有 INTERNAL，不新增码
            raise _fail(INTERNAL, MSG_MEMORY_FAILED) from exc

    # -- 内部 ----------------------------------------------------------------
    def _require_repo(self, params: dict[str, object]) -> Repo:
        """`repoId` 形状 → `INVALID_PARAMS`；查不到 → `REPO_NOT_BOUND`（D6 前两行）。"""
        value = params.get("repoId")
        if not isinstance(value, str) or not value:
            raise _fail(INVALID_PARAMS, MSG_REPO_ID_INVALID)
        repo = self._repos.get(value)
        if repo is None:
            raise _fail(REPO_NOT_BOUND, MSG_REPO_NOT_BOUND)
        return repo

    def _require_bot(self, params: dict[str, object]) -> Bot:
        """`botId` 缺失/非字符串/查不到（含路径穿越企图）一律 `INVALID_PARAMS`（D6）。

        穿越企图不必单独判格式：不合法的 `bot_id` 在库里必然查不到，查不到就拒绝，**一个
        文件都不会碰**。名字进路径前的白名单在 `storage.paths.bot_memory_dir`（D3）。
        """
        value = params.get("botId")
        if not isinstance(value, str) or not value:
            raise _fail(INVALID_PARAMS, MSG_BOT_ID_INVALID)
        bot = self._store.get(value)
        if bot is None:
            raise _fail(INVALID_PARAMS, MSG_BOT_NOT_FOUND)
        return bot

    def _role(self, params: dict[str, object]) -> str:
        """入站 `role` → 两个角色之一；缺省是 `worker`（D09 D4）。"""
        raw = params.get("role")
        if raw is None:
            return BOT_ROLE_DEFAULT.value
        parsed = protocol.optional_bot_role(params)
        if parsed is None:  # pragma: no cover - optional_bot_role only returns None when absent
            return BOT_ROLE_DEFAULT.value
        return parsed

    def _preset_permission(self, role: str) -> Permission:
        """`role` → 预设的权限级别（创建时的展开，D09 D2）。"""
        preset = preset_for_role(role)
        if preset is None:  # pragma: no cover - validator and BOT_PRESETS share one enum
            raise _fail(INVALID_PARAMS, MSG_BOT_ROLE_INVALID)
        return preset.permission

    def _require_name(self, params: dict[str, object]) -> str:
        """新名字的形状（06 §2.2 白名单，D3）。非 `str` 走同一句错误，不抛 TypeError。"""
        value = params.get("name")
        if not isinstance(value, str) or not bot_name_ok(value):
            raise _fail(INVALID_PARAMS, MSG_NAME_INVALID)
        return value

    def _permission(self, params: dict[str, object], *, default: Permission | None) -> Permission:
        """入站 `permission` → `Permission`。三种拒绝各有各的码（D2）：

        | 入站 | 结果 |
        |---|---|
        | 缺字段 / `null` | `default`（创建时是 L1；改权限时没有默认 → `INVALID_PARAMS`） |
        | `L3` / `L4` | `NOT_SUPPORTED`——"你说得清，但第一版不做" |
        | 其它（`L9` / `l1` / `42` / `""`） | `INVALID_PARAMS`——"根本没有这个级别" |
        """
        raw = params.get("permission")
        if raw is None:  # 缺字段与显式 null 同义（07 的 `permission?`）
            if default is None:
                raise _fail(INVALID_PARAMS, MSG_PERMISSION_INVALID)
            return default
        if isinstance(raw, str) and raw in UNASSIGNABLE_PERMISSIONS:
            raise _fail(NOT_SUPPORTED, MSG_PERMISSION_UNSUPPORTED)
        parsed = permission_parse(raw)
        if parsed is None:
            raise _fail(INVALID_PARAMS, MSG_PERMISSION_INVALID)
        return parsed

    def _refuse_agent_kind(self, params: dict[str, object]) -> None:
        """D4：`agentKind` 只收缺省或 `null`。

        给了名字 → `NOT_SUPPORTED`；给了别的类型 → `INVALID_PARAMS`（与 `_permission` 同一条
        分界线：说得清的拒绝，与根本不合法的参数，不是一回事）。
        """
        raw = params.get("agentKind")
        if raw is None:
            return
        if isinstance(raw, str):
            raise _fail(NOT_SUPPORTED, MSG_AGENT_KIND_UNSUPPORTED)
        raise _fail(INVALID_PARAMS, MSG_AGENT_KIND_INVALID)

    def _folder_id(self, params: dict[str, object]) -> str | None:
        """U10 的入参扩展：`folderId` 缺省 / `null` = 不分组；有值则必须是存在过的分组。

        **先判后写**（S8 D6 的第七条纪律）：分组不存在时在碰磁盘之前就拒绝，所以一次失败的
        创建不会留下半个 Bot。
        """
        raw = params.get("folderId")
        if raw is None:
            return None
        if not isinstance(raw, str) or not raw:
            raise _fail(INVALID_PARAMS, MSG_FOLDER_ID_INVALID)
        if self._folders is None:
            raise _fail(INTERNAL, MSG_FOLDER_STORE_MISSING)
        if self._folders.get_folder(raw) is None:
            raise _fail(INVALID_PARAMS, MSG_FOLDER_NOT_FOUND)
        return raw

    def _place_in_folder(self, bot_id: str, folder_id: str) -> None:
        """把刚建出来的 Bot 放进分组；store 拒绝返回 False 时按 INTERNAL 上报。

        `ProtocolStore.update_bot_profile` 是 D04a 的**唯一** profile 写入口（不新开一条 SQL）。
        """
        assert self._folders is not None
        try:
            stored = self._folders.update_bot_profile(bot_id, {"folder_id": folder_id})
        except ValueError as exc:  # 列名写错 = 代码缺陷，不是用户错误
            raise _fail(INTERNAL, MSG_FOLDER_STORE_MISSING) from exc
        if not stored:
            raise _fail(INTERNAL, MSG_FOLDER_STORE_MISSING)

    def _split(self, bot: Bot) -> dict[str, object]:
        """实体 → 帧载荷（D1：**恰好 8 个字段**，camelCase 转换只在这个边界发生）。"""
        content = self._charter(bot)
        return {
            "botId": bot.bot_id,
            "repoId": bot.repo_id,
            "name": bot.name,
            "permission": bot.permission,
            "agentKind": bot.agent_kind,
            "charterRev": charter_rev(content),
            "charterSummary": charter_summary(content),
            "memoryPath": str(bot_memory_dir(bot.repo_id, bot.name)),
        }

    def _charter(self, bot: Bot) -> str:
        """读 charter；目录被用户删掉时按空正文处理（不编造、不在这里重建目录）。"""
        try:
            return read_charter(bot.repo_id, bot.name)
        except FileNotFoundError:
            return ""
        except OSError as exc:
            raise _fail(INTERNAL, MSG_MEMORY_FAILED) from exc
