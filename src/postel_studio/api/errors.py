"""错误码 → 用户可读文案，以及 `message` 的脱敏（S18 D1/D4）。

**单一来源**：页面里的 `ERROR_TEXT` 由 `render_index(error_text=...)` 注入，`web/assets.py`
不再保留第二份（那份副本曾经跟着码表演进，漏一条就是一个面板答"绑定失败"）。

两条纪律：

1. **按码映射，不读 `message`**（07 §1.3：文案可改，码不能改）。表外的码走
   `UNKNOWN_CODE_TEXT`，绝不把服务端原文贴到页面上。
2. `message` 只给日志与调试，但它会进 devtools、用户贴的截图。`frames.encode_error` 在
   编码前统一过 `message_safe`：绝对路径、堆栈、凭据片段都不许出内核。

**`message_safe` 有两道脱敏，顺序固定，缺一不可**（C08 D2）：

1. **路径/堆栈/自有凭据形态**：绝对路径、`File "…"`、`Traceback` 尾巴，以及本模块自己的
   `token=` / `Bearer` / `ghp_` 形态。这一道**不能删**——`security.redact` 明确要求日志行
   保留路径，而帧会被贴进截图，两者相反。
2. **URL 规则**：最后一步交给 `security.redact.redact_url`（形状 + userinfo）。这一道也
   **不能删**：URL 里带着的 `access_token=…` 这类查询参数不属于本模块的凭据形态（`token`
   前面有单词边界，而 `_` 是单词字符，`access_token=` 永远匹配不上），而 userinfo 过去只是
   "被绝对路径规则顺手吃掉"——那是**意外**，不是契约（C05 §7 已记）。

把两道合成一道是错的：换成只跑 `redact_url` 会把绝对路径留在帧里；只留第一道则
`https://alice:s3cret@host/x` 的消失依赖路径规则不被收窄，且查询参数直接裸奔。见
`docs/codemap/06-pitfalls.md` T86。
"""

from __future__ import annotations

import re
from typing import Final

from postel_studio.security.redact import redact_url

# 07 §1.3 的**全部**帧错误码（本刀补登记 `FRAME_TOO_LARGE`，见 07 的同 PR 修订）。
# 键就是契约：测试枚举 07 表与源码里的码字面量，两处都必须被这里覆盖。
ERROR_TEXT: Final[dict[str, str]] = {
    "INVALID_PARAMS": "参数不合法，检查一下再试",
    "FRAME_TOO_LARGE": "请求太大（单帧超过 1 MiB），拆小后再试",
    "UNKNOWN_METHOD": "内核不支持这个操作（方法不存在）",
    "NOT_A_REPO": "不是 git 仓库",
    "REPO_NOT_BOUND": "仓库未绑定或已不存在",
    "BAD_REF": "分支或提交不存在",
    "BAD_BASE_REF": "基础分支不存在或不是提交",
    "BAD_CWD": "请输入绝对路径（不能是相对路径或 ~ 开头的路径）",
    "PATH_OUTSIDE_ROOT": "路径越出了允许的根目录",
    "PERMISSION_DENIED": "这个 Bot 是 L0（只读），先在 Charter 里把权限改到 L1 以上",
    "NOT_SUPPORTED": "仓库含非 UTF-8 的名称，第一版不支持",
    "WORKTREE_CONFLICT": "工作区目录被占用，或里面有未提交的改动",
    "ALREADY_EXISTS": "这个仓库已经有同名的 Bot，换个名字再试",
    "ADAPTER_UNAVAILABLE": "内核找不到 Git 或 Agent 命令",
    "ADAPTER_TIMEOUT": "Agent 握手超时，确认它能启动后再试",
    "CONTEXT_CONFLICT": "上下文规范冲突，请先解决仓库与 charter 的权限声明差异",
    "SCOPE_VIOLATION": "会话尝试越界（切分支或写越界），已阻断",
    "BUSY": "这个 Bot 已有任务在跑，等它结束再派",
    # D04（07 §1.3 同 PR 追加）：一个 Bot 已有活跃 run。与 BUSY 分开是因为客户端对这两种忙
    # 要显示不同的话（"等这个回答结束" vs "等这个任务结束"），而码不能靠文案判断。
    "RUN_BUSY": "这个 Bot 正在回答上一条消息，等它结束再发",
    # D04：远程账号需要重新授权。不是"你对这个仓库没权限"——客户端的下一步是重新连接账号。
    "REMOTE_AUTH": "远程账号需要重新授权（令牌缺失、过期或无效）",
    # D08（issue #124，07 §1.3 同 PR 追加）：模型提供方拒绝了凭据。与 REMOTE_AUTH 分开是因为
    # 下一步动作不同——这里要去 设置 → 模型 重新填密钥，不是重新连接 GitHub。
    "PROVIDER_AUTH": "模型提供方拒绝了密钥（缺失、过期或无效）；到 设置 → 模型 重新填一次",
    # V05（07 §1.3 同 PR 追加）：集成被 gate 拒绝。原因在载荷的 blockers 里（MAIN_MOVED /
    # NOT_FAST_FORWARD / PROTECTED_PATH_TOUCHED / …），码只说"这一下没成、别硬来"。
    "INTEGRATION_BLOCKED": (
        "这次集成没有通过检查：main 已动、不能快进或改动含受保护路径；按提示处理后重试"
    ),
    # D04b（07 §1.3 同 PR 追加；doc 19 §1 冻结的三个名字）：工作区是真实的 git 检出，
    # 所以"别人在用""里面有你的改动""检出数到顶"是三件不同的事，用三个码而不是一个 409。
    "WORKTREE_BUSY": "这个 Bot 的工作区正被一个运行占用，等它结束或先释放再操作",
    "WORKTREE_DIRTY": "工作区里有未提交的改动，丢弃前需要明确确认（先做 WIP checkpoint）",
    # U27: the code now has two producers — the frozen per-workstream cap (main + one fix) and the
    # global `checkoutLimit` setting. The by-code sentence must be true for both; the frame's
    # `message` names the configured global limit's number.
    "WORKTREE_LIMIT": (
        "检出数到了上限：单个工作流最多 2 个检出（主 + 一次修复），或本机 checkout 总数到了设置里"
        "的上限；先回收一个，或在设置里调高 checkout 上限"
    ),
    # U26（issue #167，07 §1.3 同 PR 追加）：导出 / 导入的可校验数据包。四个码分的是**下一步
    # 动作**不同：换一份包（损坏）、换一个内核（太新）、改请求（结构不合法）、确认冲突。
    "BUNDLE_INVALID": "数据包不合法或结构不安全（清单、路径或大小上限未通过），或导出路径不可用",
    "BUNDLE_CORRUPT": "数据包校验失败：文件缺失、被改动或数据库损坏",
    "BUNDLE_INCOMPATIBLE": "数据包来自更新的内核或 schema，先升级 postel-studio 再导入",
    "BUNDLE_CONFLICT": "目标已存在或本地已有数据；不会覆盖，先处理冲突再试",
    "INTERNAL": "内核处理失败，请查看启动它的终端",
}

# 表外的码（不该出现；出现了也别把码/服务端原文当成人话给用户）。
UNKNOWN_CODE_TEXT: Final = "操作失败：内核返回了未登记的错误码，请把启动它的终端输出报给维护者"

# 07 §1.3 表里的码 + 本文件表外的兜底。测试用它对账，不靠人肉维护第二份清单。
DOCUMENTED_CODES: Final[frozenset[str]] = frozenset(ERROR_TEXT)

# -- message 脱敏 ------------------------------------------------------------
# 顺序有意义：先 `~/`，再 Windows 盘符，最后 POSIX 绝对路径（否则 `~/x` 会被当成 `/x`）。
_HOME_PATH: Final = re.compile(r"~/[^\s\"'<>]*")
_WINDOWS_PATH: Final = re.compile(r"[A-Za-z]:\\[^\s\"'<>]*")
_POSIX_PATH: Final = re.compile(r"(?<![\w<>~.])/(?:[^\s/\"'<>]+/)*[^\s/\"'<>]+")
_FILE_LINE: Final = re.compile(r'File "[^"]*"(?:, line \d+)?')
_CREDENTIAL: Final = (
    re.compile(r"\b(?:ghp|gho|ghu|ghs|ghr)_[A-Za-z0-9]{16,}"),
    re.compile(r"\bgithub_pat_[A-Za-z0-9_]{20,}"),
    re.compile(r"(?i)\bBearer\s+[A-Za-z0-9._~+/=-]{8,}"),
    re.compile(r"(?i)\b(token|password|passwd|secret|api[_-]?key)\s*[=:]\s*[^\s&;,]+"),
)
REDACTED_PATH: Final = "<路径>"
REDACTED_SECRET: Final = "<凭据>"
_TRACEBACK_MARK: Final = "Traceback (most recent call last)"


def message_safe(text: str) -> str:
    """把一条 `message` 擦到可以进帧的程度（幂等：擦过的串再擦一遍不变）。

    五步，顺序有意义，都宁可多擦一点：

    1. 堆栈尾巴（`Traceback` 之后整段不要）；
    2. `File "…"` 帧；
    3. `~/` → 盘符 → POSIX 绝对路径（顺序见 `_HOME_PATH` 上方的注释）；
    4. 本模块的凭据形态（`ghp_…` / `Bearer …` / `token=…`）；
    5. **`redact_url`**：URL 的 userinfo 整体丢掉、查询参数里的凭据换成 `***`（C08 D2）。

    第 3 步与第 5 步**不能互相替代**：第 3 步给用户看帧（路径不该出现在别人屏幕上），第 5 步
    是 URL 语法（`security.redact` 是纯文本脱敏器，它不该、也不会擦路径）。**不做** HTML
    转义——那是渲染层的事，帧是 JSON。
    """
    if not isinstance(text, str):  # 防御：调用方若传了非串，别让编码层崩
        return ""
    if _TRACEBACK_MARK in text:
        text = text.split(_TRACEBACK_MARK, 1)[0]
    text = _FILE_LINE.sub("", text)
    text = _HOME_PATH.sub(REDACTED_PATH, text)
    text = _WINDOWS_PATH.sub(REDACTED_PATH, text)
    text = _POSIX_PATH.sub(REDACTED_PATH, text)
    for pattern in _CREDENTIAL:
        if pattern.groups:
            text = pattern.sub(lambda m: f"{m.group(1)}=<凭据>", text)
        else:
            text = pattern.sub(REDACTED_SECRET, text)
    # 最后一步：URL 规则。放在路径之后（C08 D2）——路径先擦掉，剩下的 URL 才不会被
    # "把 `//` 当成路径开头"的意外掩盖；两道都留下，各自守自己的那一类。
    text = redact_url(text)
    return " ".join(text.split())


def user_text(code: str) -> str:
    """码 → 文案；表外码回 `UNKNOWN_CODE_TEXT`。"""
    return ERROR_TEXT.get(code, UNKNOWN_CODE_TEXT)
