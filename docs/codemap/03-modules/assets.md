# 03 · assets — `src/postel_studio/web/assets/`（页面资产包）

> 层 L4 · 11 个文件 / 20,131 行 · 上游：[模块索引](README.md) · 相关：[app](app.md) · [gateway](gateway.md) · [markers](markers.md)
> 历史：C13 之前这是**一个** `assets.py`（18,097 行、一个字符串常量），见
> [M5 发布波次](../../design/issues/M5-release.md) §1 与 issue #145。

## 1. 这是什么

整个 Web UI 就是**一个 HTML 字符串**：`render_index()` 填 13 个 `%%NAME%%` 占位符
（版本 / 握手票 / WS 路径 / 错误码表 / 两个断线预算常量），内核在 `GET /` 返回它；
页面里没有前端构建链（S1 的禁止事项，D6 不变）。

C13 把这个字符串按**原有截面**切成内容模块，再由 `sections.py` 用
`INDEX_HTML = "".join(SECTIONS)` 拼回去。**页面字节没有变**——这是这次重构唯一的验收硬指标：

```text
INDEX_HTML          len 848,546  sha256 d88ab091c1f61171093c3fbc69df9669af4b9c868a7371e6d5f4e0d9a053e466
render_index(固定参数, now=1700000000) len 848,801  sha256 46dddd16ff758e8b0c85d8c902558156b946d0dab9b3b8d085a963caaff5c468
```

复现（同一条命令在拆分前后必须打印同一个值）：

U07-S19 起页面里有一个**时钟预览**（时区/语言行的「现在：…」），所以复现 `render_index` 的
哈希时必须把 `now` 固定成一个显式 epoch；`INDEX_HTML` 的哈希不依赖它。

```bash
uv run python -c "import hashlib; from postel_studio.web.assets import INDEX_HTML; \
print(hashlib.sha256(INDEX_HTML.encode()).hexdigest())"
```

## 2. 模块地图（`SECTIONS` 的顺序 = 页面字节顺序）

| # | 模块页 | 常量 | 行 | 旧 `assets.py` | 内容 |
|---|---|---|---|---|---|
| 0 | [shell](assets-shell.md) | `HEAD` | 10 | 71–2405 | `<!doctype html>`、`<head>`、版本 meta、主题引导、全部 token 与 CSS |
| 1 | [shell](assets-shell.md) | `BODY_OPEN` | 2349 | 2406–2548 | `<body>`、左栏 `<aside id=rail>`、主区网格 `#main-pane`、`#view-empty` |
| 2 | [chat](assets-chat.md) | `VIEWS` | 9 | 2549–2696 | `#view-bot`（对话列 + 右栏）、`#view-group` |
| 3 | [repo](assets-repo.md) | `VIEW` | 8 | 2697–3494 | 仓库 chrome、8 个 tab、Code/Issues/PRs/Actions/Projects/Security/Insights |
| 4 | [inbox](assets-inbox.md) | `VIEW` | 7 | 3495–3561 | `#view-repo` 里的收件箱块（`.with-side` + `ix-*`）与那个 `<section>` 的收尾 |
| 5 | [shell](assets-shell.md) | `WORKBENCH` | 2496 | 3562–3783 | S3–S18 的内核工作台（M3 验收面）与 `.main` 的收尾 |
| 6 | [settings](assets-settings.md) | `DIALOGS` | 8 | 3784–3988 | 新建 Bot / 群聊 / 分组 / 添加仓库 四个居中弹窗 |
| 7 | [settings](assets-settings.md) | `MODALS` | 217 | 3989–4407 | 派活弹窗、设置弹窗、模型提供商弹窗 |
| 8 | [boot](assets-boot.md) | `OPEN` | 10 | 4408–4637 | `<script>` 开标签、常量与状态、每块面板的 DOM 引用 |
| 9 | [shell](assets-shell.md) | `SCRIPT` | 2722 | 4638–5174 | 左栏渲染：收起、分组/仓库/Bot 行、`data-view` 切换 |
| 10 | [repo](assets-repo.md) | `SCRIPT` | 810 | 5175–7262 | U04 仓库视图（`u04*`） |
| 11 | [submission](assets-submission.md) | `SCRIPT` | 7 | 7263–8368 | U05 提交页（`submission.*`） |
| 12 | [chat](assets-chat.md) | `SCRIPT` | 161 | 8369–11045 | U02 会话表面 + U03 提及 |
| 13 | [motion](assets-motion.md) | `SCRIPT` | 8 | 11046–14189 | U01b 壳动效 + U01c 左栏元数据 |
| 14 | [inbox](assets-inbox.md) | `SCRIPT` | 78 | 14190–15384 | U06 收件箱（`ix*`） |
| 15 | [boot](assets-boot.md) | `TRANSPORT` | 244 | 15385–15607 | `send()` / `request()` / `onMessage()` / `connect()` / `fail()` |
| 16 | [settings](assets-settings.md) | `SCRIPT` | 669 | 15608–18048 | U07 设置（含 U07-S19 四个偏好键） + U11 模型面板 + U12 模型选择 |
| 17 | [boot](assets-boot.md) | `TAIL` | 471 | 18049–18053 | `connect(...)` 调用、`</script></body></html>` |
| 18 | [import-agent](import-agent.md) | `STYLE` / `DIALOGS` / `SCRIPT` | 253 | —（U22 新增） | 导入智能体弹窗：样式 / `#import-modal` 标记 / 去抖预览与单个写帧 |

`sections.py:16` 是 `SECTIONS`，`sections.py:37` 是 `INDEX_HTML`；`__init__.py` 只保留
`render_index` / `error_text_json` / 四个常量与 re-export，调用方一行都不用改：

```python
from postel_studio.web import assets  # assets.INDEX_HTML
from postel_studio.web.assets import render_index
```

## 3. 装配纪律（改页面之前先读）

1. **只有一个装配点**：`INDEX_HTML = "".join(SECTIONS)`。新的页面片段要么并进既有常量，
   要么在 `SECTIONS` 里按**字节顺序**追加一段；不要另写一个字符串再和 `INDEX_HTML` 拼。
2. **不许重排**。脚本里的顺序是执行顺序（IIFE 里的 const/var、事件接线、`connect()` 调用在
   最后）。切片忠实保留了原顺序；`tests/test_c13_page_assembly.py` 钉住
   `INDEX_HTML == "".join(SECTIONS)`、每段在页面上恰好占一次、`SECTIONS` 至少 5 段。
3. **切片边界都在原有截面上**：段与段的分界是 `<head>`/`</head>`、`<section>`、`<script>`、
   U0x 的注释横幅。移动内容时**逐字节**搬，不 re-indent、不 re-flow、不"顺手修一下"。
4. **内容模块是数据不是代码**：`shell.py` 等文件里只有 `NAME: Final = """…"""`（首行用
   `"""\` 续行，是为了让长内容行不触发 E501，且**不向页面加字节**）。不要在内容模块里加
   import 或逻辑——装配只在 `sections.py`。
5. **占位符仍在 `__init__.py`**：`REQUIRED_PARAMS`、`error_text_json`、`ui_prefs_attrs`、`render_index` 是
   唯一替换入口，页面片段里只出现 `%%NAME%%` 字面量。

## 4. 为什么是 8 个内容模块（而不是 PR 里最初写的 6 个）

目标形状是 `shell / chat / repo / settings / boot / sections`。按**原有截面**切完发现内容
分布极不均匀：单是 `<head>`+CSS 就 2,335 行，脚本 13.7k 行；把脚本全部塞进 `boot.py` 会是
一个 14k 行文件，直接违反「`web/` 里不留 ~4000 行以上的文件」。所以按 U0x 的既有截面把
`inbox`（U06）、`submission`（U05）、`motion`（U01b+U01c）独立成模块：

- 每个文件 ≤ 3,260 行（`shell.py` 最大）；
- 每个模块 = 一个真实规格切片（U04/U05/U06/U07/U01b+U01c…），未来 M5 的 UI 切片可以直接
  认领一个文件，这正是 C13 的目的；
- `boot.py` 只剩「脚本引导段 + 传输层 + 收尾」，与目标形状的语义一致（三段在页面上不相邻，
  由 `SECTIONS` 按原顺序拼回）。

## 5. 什么**没有**拆，以及为什么

- **CSS 没有按组件拆**：CSS 在一个 `<style>` 里，跨组件共享 `:root` token、媒体查询与层叠
  顺序；按组件切会制造"这段选择器在哪"的新问题，且字节顺序风险大于收益。它跟着 `shell.HEAD`。
- **脚本没有按函数重新分组**：片段边界是既有 U0x 截面，不是"我觉得属于哪个模块"。
  跨表面的共享状态（`state`、`errorText`、`socket`）仍在 `boot.OPEN`，其它段按**原物理顺序**
  引用它——JS 的函数声明与 `var` 在 IIFE 里提升，顺序与原来完全一致。
- **HTML 与脚本不合并进同一个"组件文件"**：一个 HTML 文档只能有一个 `<script>`，脚本在
  页面上是连续的一段；把 chat 的 HTML 和 chat 的 JS 放进同一个模块就意味着装配时交错，
  那样 `SECTIONS` 就不再是"页面的连续字节"，diff 也更难审。现在的约定是：**模块拥有自己
  的 HTML 段与脚本段，`SECTIONS` 按页面顺序列出它们**。
- **没有顺手修的 bug**：C13 是纯搬移。过程中注意到的可疑点写进 PR 描述，不动代码。

## 6. 测试

| 测试 | 守什么 |
|---|---|
| `tests/test_c13_page_assembly.py` | `INDEX_HTML == "".join(SECTIONS)`；18 段与 8 个模块的常量**同一对象**；每段在页面上恰好出现一次；`SECTIONS` ≥ 5 段；页面首尾标记 |
| 既有 30+ 个页面契约测试（`test_u02_chat.py` / `test_u04_repo_views.py` / …） | id / 文案 / data-state 契约仍然在页面里——拆分后的回归网 |
| `scripts/gate-docs.py` 的页面 id 一致性检查 | HTML id、内联 JS `getElementById`、CSS `#id` 三者仍然对得上（C13 起它拼接包内文件） |
| `check.sh parity` | 真 Chrome 截图比对：页面**看起来**也没动 |
