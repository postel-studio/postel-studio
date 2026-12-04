"""静态页面。只是一个字符串常量，不引入前端构建链（S1 的禁止事项，D6 不变）。

S2 起页面里有内联 JS 与一次 WebSocket：`server.json` 里的 `wsPath` 浏览器读不到，所以
网关路径与**一次性 handshake ticket** 都由内核渲染页面时写进来（05 §1.1 的 S2 修订）。
页面里**没有**长期连接令牌。

前端「断线判定」只靠两种信号：socket 的 `close`/`error` 事件，以及 `HEARTBEAT_INTERVAL_MS`
到点还没收到回包（内核被 SIGKILL 时对端不会发 close 帧，只有心跳能发现）。两个参数都是
具名常量，且都远小于验收要求的 3 秒上限。

S3 起左栏出现「仓库」区（03-ui-spec §2：左栏上 Bot / 下 仓库；本刀只有仓库）。三条约束：

- 数据只从 WS 帧拿（`repo.list` / `repo.bind`），前端**不**直接读 git、也不开新 HTTP 路由
  （S3 D1）。
- **「没连上」与「没有仓库」必须可区分**：连上之前仓库区显示「正在加载」/「已断开」，
  只有在连接就绪且 `repo.list` 真的返回空数组时才显示「还没有绑定仓库」（D1 的可观测后果）。
- 错误是**可读中文**（`NOT_A_REPO` → 「不是 git 仓库」），由错误**码**映射，不看 `message`。
  错误码不在表里时显示通用文案 —— 不把服务端 `message` 直接塞进页面（05 §4.2 的同一精神）。

S6 起左栏出现「Bots」区、主区出现只读的「Charter」面板：点仓库行 → `bot.list` 列出该仓库
的 Bot（M1 由内核惰性播种 `builder`）→ 点 Bot 行 → `memory.charter.get` 显示 charter 全文与
记忆目录绝对路径（D8 的 DOM 契约）。charter 是**用户可编辑文本 = 不可信**，全文只进一个
`<pre>` 的 `textContent`。四态与 token 纪律与分支/差异面板同源。

S4 起主区出现「分支」面板（D6 的 DOM 契约）：点左栏仓库行 → `repo.branches` → 分支列表。
四条约束：

- 左栏仓库行**键盘可达**：`tabindex="0"` + `role="button"`，`click` 与 `Enter`/`Space` 都能选中。
- 显隐**只由 CSS** 的 `#branches[data-state=…]` 决定，JS 只改 `data-state`（T8 的教训）。
- 断连回 `idle` 并**清空列表**（不许留旧数据装新鲜）；重连且仍有选中仓库时自动重取。
- 分支面板的错误兜底**不用** `ERROR_TEXT_FALLBACK`（那是绑定场景的「绑定失败」），
  面板自己给「读取分支列表失败」；`ERROR_TEXT` 复用，按错误码映射。

S18 起错误文案不再有第二份：表在 `api/errors.py`，由 `render_index(error_text=...)` 注入
（分层门禁不许 web 反向 import api）。页面这一侧只负责"按码取文案"；每个面板的空态、
「内核不可达」提示、L0 派活的原因都走同一份表（D3/D5/D6/D7）。颜色全部收进 `:root`
变量，浅色与暗色两套 token 由 `prefers-color-scheme` 切换（D8）。
"""

from __future__ import annotations

import html
import json
from collections.abc import Mapping
from typing import Final

# 前端行为参数：测试断言 `HEARTBEAT_INTERVAL_MS + RECONNECT_DELAY_MS < 3000`。
# 改这里就等于改「≤3 秒变红」的承诺——别只改数字不改注释，也别把补一次丢帧的余量算漏。
HEARTBEAT_INTERVAL_MS: Final = 1000
RECONNECT_DELAY_MS: Final = 500
# 页面里出现的全部占位符。渲染用 `str.replace` 而不是 `str.format`：页面里全是 CSS/JS 的
# 花括号，双写正则极易漏一个，而漏一个就是运行时 `ValueError` 或静默错替换。
REQUIRED_PARAMS: Final = (
    "%%VERSION%%",
    "%%API_VERSION%%",
    "%%STATE_ROOT%%",
    "%%HANDSHAKE_TICKET%%",
    "%%WS_PATH%%",
    "%%HEARTBEAT_INTERVAL_MS%%",
    "%%RECONNECT_DELAY_MS%%",
    "%%ERROR_TEXT%%",
    "%%ERROR_TEXT_FALLBACK%%",
    "%%UNKNOWN_CODE_TEXT%%",
)

# 07 §1.3 的错误码 → 用户可读文案由 `api/errors.py` 唯一持有，`render_index(error_text=...)`
# 注入（S18 D1）。`ERROR_TEXT_FALLBACK` 是**绑定表单自己的**兜底，不是全局兜底
# （S3/S4/S5 的页面断言引用它，别改值）。
ERROR_TEXT_FALLBACK: Final = "绑定失败"

INDEX_HTML: Final = """<!doctype html>
<html lang="zh-CN">
<head>
<meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1">
<link rel="icon" href="data:,">
<meta name="postel-ws-path" content="%%WS_PATH%%">
<meta name="postel-handshake" content="%%HANDSHAKE_TICKET%%">
<!-- U07 · 版本的唯一边界：设置弹窗的「当前版本」与页脚版本号都读这一份
     （页面里不写死第二个版本）。 -->
<meta name="postel-version" content="%%VERSION%%">
<title>Postel Studio · 连接状态</title>
<!-- U07 · 主题引导（U07-S10「首帧就是存的那个主题，没有闪错」）。必须待在 <head> 里、主脚本
     之前：主脚本在 </body> 前，等它跑起来第一帧已经画过了。
     `type` 显式写出来是有意的：页面级测试按「第一个不带属性的 script 开标签」切主脚本块
     （U01b 的 `_js()`），这里多一个裸开标签就会让那些断言读到引导脚本；显式写出 `type`
     既是一段独立的小引导，也不改变那条既有切法。这里选 `application/javascript` 而不是
     `text/javascript`，是为了让测试里「整段内联 JS」的取值（HTML 里 `"text/javascript"`
     是内联脚本的**缺省**写法，拿它当哨兵更稳）不会在第 4 个裸开标签之外再造一个同形串。
     存储被禁 / matchMedia 不可用时**退默认（dark）**，绝不抛（边界 B12）。 -->
<script type="application/javascript">
(function () {
  try {
    var mode = window.localStorage.getItem("postel.theme") || "dark";
    var dark = true;
    try { dark = window.matchMedia("(prefers-color-scheme: dark)").matches; }
    catch (e) { dark = true; }
    var resolved = mode === "system" ? (dark ? "dark" : "light") : mode;
    document.documentElement.setAttribute(
      "data-theme", resolved === "light" ? "light" : "dark");
  } catch (e) {
    document.documentElement.setAttribute("data-theme", "dark");
  }
}());
</script>
<style>
  /* S18 D8：两套语义 token。页面里**不再**出现硬编码的主题色（边框/文字/底色都取变量），
     浅色由 prefers-color-scheme 覆盖；两套的对比度由 tools/acceptance/s18_states.mjs 实测。
     U07：显式选择（浅色 / 深色 / 系统）由 `<html data-theme>` 决定，所以浅色 token 有**两处**
     相同的声明——媒体查询里那份（无 JS 时的回退，且排除显式 dark）与 `[data-theme=light]`
     那份（显式选择）。两份逐字节相同，`tests/test_u07_settings.py` 断言它们不许漂。 */
  :root {
    --bg: #0f1115; --panel: #151922; --text: #e6e9ef; --muted: #8b95a7;
    --muted-2: #aab2c0; --line: #262b36; --line-strong: #39404f;
    --line-hover: #58627a; --field: #1f2430; --field-alt: #1a1f2a;
    --link: #58a6ff; --ok: #3fb950; --warn: #d29922;
    --danger: #f85149; --danger-text: #ffb4ab;
    --shadow: rgb(0 0 0 / 45%);
    /* U01c · 字体三段（原型 `:root` P:11–13 逐字）。U00b F4：这三个 token 以前**根本没定义**，
       页面用的是字面栈，于是「`--mono` 给 id/code」这条契约在页面上不存在。取值抄原型，
       不在这里另造一套；`--cjk` 与 `--mono` 引用 `--font`，与原型同一套继承关系。 */
    --font: -apple-system, BlinkMacSystemFont, "Segoe UI", "Noto Sans", Helvetica, Arial,
      sans-serif;
    --cjk: "Noto Sans SC", var(--font);
    --mono: ui-monospace, SFMono-Regular, "SF Mono", Menlo, Consolas, monospace;
    /* U01b / Q18（= U01a-T05）：原型在 `P:664`（搜索框聚焦边框）与 `P:791`（`#nb-perm`）用了
       `--input` 却从未定义，那两条声明在原型里是无效的。这里按原型 `--rk-input` 的取值
       （`P:480` 暗 / `P:490` 浅）把它定义成真实 token，两处边框才真的看得见。 */
    --input: #f5f5f538;
  }
  @media (prefers-color-scheme: light) {
    :root:not([data-theme="dark"]) {
      --bg: #ffffff; --panel: #f6f8fa; --text: #1f2328; --muted: #59636e;
      --muted-2: #4b5563; --line: #d1d9e0; --line-strong: #b7c0c9; --line-hover: #8892a0;
      --field: #f6f8fa; --field-alt: #eef1f4; --link: #0969da; --ok: #1a7f37;
      --warn: #9a6700; --danger: #cf222e; --danger-text: #a40e26;
      --shadow: rgb(31 35 40 / 16%);
      --sel: rgb(28 28 28 / 8%); --row-hover: rgb(28 28 28 / 4%);
      --input: #1c1c1c3d;
    }
  }
  :root[data-theme="light"] {
    --bg: #ffffff; --panel: #f6f8fa; --text: #1f2328; --muted: #59636e;
    --muted-2: #4b5563; --line: #d1d9e0; --line-strong: #b7c0c9; --line-hover: #8892a0;
    --field: #f6f8fa; --field-alt: #eef1f4; --link: #0969da; --ok: #1a7f37;
    --warn: #9a6700; --danger: #cf222e; --danger-text: #a40e26;
    --shadow: rgb(31 35 40 / 16%);
    --sel: rgb(28 28 28 / 8%); --row-hover: rgb(28 28 28 / 4%);
    --input: #1c1c1c3d;
  }

  body { margin: 0; min-height: 100vh; display: grid; place-items: center;
    background: var(--bg); color: var(--text);
    font-size: 16px; line-height: 1.7; font-family: var(--cjk); }
  main { padding: 40px; border: 1px solid var(--line); border-radius: 14px;
    background: var(--panel); box-shadow: 0 10px 40px var(--shadow); }
  h1 { margin: 0; font-size: 26px; font-weight: 600; letter-spacing: .5px; }
  header { display: flex; align-items: center; gap: 12px; margin: 0 0 20px; }
  #status { margin-left: auto; display: inline-flex; align-items: center; gap: 8px;
    font-size: 14px; color: var(--muted); }
  .dot { display: inline-block; width: 9px; height: 9px; border-radius: 50%;
    background: var(--ok); box-shadow: 0 0 10px var(--ok); }
  /* 状态灯：已连接绿 / 已断开红 / 重连中黄；颜色与文案由 JS 同时改 */
  #status[data-state="connected"] .dot { background: var(--ok); box-shadow: 0 0 10px var(--ok); }
  #status[data-state="disconnected"] .dot { background: var(--danger);
      box-shadow: 0 0 10px var(--danger); }
  #status[data-state="reconnecting"] .dot { background: var(--warn);
      box-shadow: 0 0 10px var(--warn); }
  #reconnect { display: none; margin-left: 4px; padding: 2px 10px; font: inherit;
    font-size: 13px; color: var(--text); background: var(--field);
      border: 1px solid var(--line-strong);
    border-radius: 6px; cursor: pointer; }
  #reconnect:hover { border-color: var(--line-hover); }
  #reconnect:disabled { opacity: .5; cursor: progress; }
  dl { display: grid; grid-template-columns: auto auto; gap: 6px 18px; margin: 0; }
  dt { color: var(--muted); }
  dd { margin: 0; font-family: var(--mono);
    transition: opacity .2s; }
  /* 断连期间已加载的数据是过期的：灰化 + 右上角角标，不假装仍是最新 */
  #content { position: relative; transition: opacity .2s; }
  #content.stale { opacity: .45; }
  #content.stale::after { content: "数据已过期"; position: absolute; top: -14px; right: 0;
    padding: 1px 8px; font-size: 12px; color: #1f2328; background: var(--warn);
    border-radius: 999px; }
  /* 左栏仓库区（03-ui-spec §2）。判定一律走 `data-state`：**不用 JS 逐个开关 display**
     （06-pitfalls T8：`style.display = ""` 会回退到 CSS 的 `none`）。 */
  #repos { margin: 22px 0 0; padding-top: 18px; border-top: 1px solid var(--line); }
  #repos h2 { margin: 0 0 10px; font-size: 13px; font-weight: 600; letter-spacing: .08em;
    color: var(--muted); text-transform: uppercase; }
  #bind-form { display: grid; grid-template-columns: 1fr auto; gap: 8px; }
  #bind-path { min-width: 0; padding: 6px 9px; font: inherit; font-size: 13px; color: var(--text);
    background: var(--bg); border: 1px solid var(--line-strong); border-radius: 6px; }
  #bind-path:focus { outline: none; border-color: var(--line-hover); }
  #bind-path:disabled { opacity: .45; cursor: not-allowed; }
  #bind-button { padding: 6px 12px; font: inherit; font-size: 13px; color: #1f2328;
    background: var(--ok); border: 1px solid transparent; border-radius: 6px; cursor: pointer; }
  #bind-button:disabled { opacity: .45; cursor: progress; }
  #repos[data-state="disconnected"] #bind-form,
  #repos[data-state="loading"] #bind-form { pointer-events: none; }
  #repos[data-state="disconnected"] #bind-path,
  #repos[data-state="disconnected"] #bind-button,
  #repos[data-state="loading"] #bind-path,
  #repos[data-state="loading"] #bind-button { opacity: .45; }
  #repos-error { margin: 10px 0 0; padding: 7px 10px; font-size: 13px;
    color: var(--danger-text); background: rgb(248 81 73 / 12%);
      border: 1px solid rgb(248 81 73 / 45%);
    border-radius: 6px; }
  /* 列表与状态栏各管一件事：data-state 决定谁在场，`display` 在 CSS 里写死 */
  #repo-list { list-style: none; margin: 12px 0 0; padding: 0; }
  #repo-list li { padding: 7px 0; font-size: 14px; border-top: 1px solid var(--field);
    cursor: pointer; }
  #repo-list li:first-child { border-top: none; }
  #repo-list li:hover { background: var(--field-alt); }
  /* S4：仓库行是可操作的按钮（D6），必须能看出"选中了"与"焦点在"。
     选中态只认 data-selected 属性（DOM 契约），样式挂在这个属性上。 */
  #repo-list li[data-selected="true"] { background: var(--field-alt);
      box-shadow: inset 2px 0 var(--ok); }
  #repo-list li[data-selected="true"] .repo-name { color: var(--ok); }
  #repo-list li:focus-visible { outline: 1px solid var(--line-hover); outline-offset: 2px; }
  .repo-name { display: block; font-family: var(--mono); }
  .repo-meta { display: block; margin-top: 2px; font-size: 12px; color: var(--muted); }
  #repo-empty { margin: 12px 0 0; font-size: 13px; color: var(--muted); }
  #repo-state { margin: 12px 0 0; font-size: 13px; color: var(--warn); }
  #repos[data-state="disconnected"] #repo-state,
  #repos[data-state="loading"] #repo-state { display: block; }
  #repos[data-state="disconnected"] #repo-list,
  #repos[data-state="loading"] #repo-list { display: none; }
  #repos[data-state="disconnected"] #repo-empty,
  #repos[data-state="loading"] #repo-empty { display: none; }
  #repos[data-state="ready"] #repo-state { display: none; }
  /* 空列表是"连接着且真的没有仓库"才能说的话：`#repo-empty` 只在 ready 且无行时由 JS 打开 */
  #repos[data-state="disconnected"] #repos-error,
  #repos[data-state="disconnected"] #note-repos { display: none; }
  #note-repos { margin: 10px 0 0; font-size: 12px; color: var(--muted); }
  /* 主区分支面板（S4 D6）。与 #repos 同一套机制：JS 只改 data-state / hidden，
     显隐规则全部在这里（06-pitfalls T8：不要逐个 style.display）。 */
  #branches { margin: 22px 0 0; padding-top: 18px; border-top: 1px solid var(--line); }
  #branches h2 { margin: 0 0 10px; font-size: 13px; font-weight: 600; letter-spacing: .08em;
    color: var(--muted); text-transform: uppercase; }
  #branches-state { margin: 6px 0 0; font-size: 13px; color: var(--muted); }
  #branches-error { margin: 10px 0 0; padding: 7px 10px; font-size: 13px;
    color: var(--danger-text); background: rgb(248 81 73 / 12%);
      border: 1px solid rgb(248 81 73 / 45%);
    border-radius: 6px; }
  #branch-list { list-style: none; margin: 12px 0 0; padding: 0; }
  #branch-list li { display: flex; align-items: baseline; gap: 10px; padding: 7px 0;
    font-size: 14px; border-top: 1px solid var(--field); }
  #branch-list li:first-child { border-top: none; }
  .branch-name { font-family: var(--mono); }
  .branch-sha { font-family: var(--mono); font-size: 12px;
    color: var(--muted); }
  .branch-upstream { font-size: 12px; color: var(--muted); }
  .branch-current { margin-left: auto; padding: 1px 8px; font-size: 12px; color: #1f2328;
    background: var(--ok); border-radius: 999px; }
  #branch-empty { margin: 12px 0 0; font-size: 13px; color: var(--muted); }
  /* 状态 → 可见性。idle / loading 只显示 #branches-state；error 只显示 #branches-error；
     ready 才允许 #branch-list 与（空仓库时的）#branch-empty 出现（D6）。 */
  #branches[data-state="idle"] #branch-list,
  #branches[data-state="idle"] #branch-empty,
  #branches[data-state="idle"] #branches-error,
  #branches[data-state="loading"] #branch-list,
  #branches[data-state="loading"] #branch-empty,
  #branches[data-state="loading"] #branches-error,
  #branches[data-state="ready"] #branches-state,
  #branches[data-state="error"] #branches-state,
  #branches[data-state="error"] #branch-list,
  #branches[data-state="error"] #branch-empty { display: none; }
  /* 主区差异面板（S5 D9）。与 #branches 同一套机制：JS 只改 data-state 与 hidden，
     显隐规则全部在这里（06-pitfalls T8：不要逐个 style.display）。 */
  #diff { margin: 22px 0 0; padding-top: 18px; border-top: 1px solid var(--line); }
  #diff h2 { margin: 0 0 10px; font-size: 13px; font-weight: 600; letter-spacing: .08em;
    color: var(--muted); text-transform: uppercase; }
  #diff-form { display: flex; flex-wrap: wrap; align-items: center; gap: 8px; }
  #diff-base, #diff-head { min-width: 0; flex: 1 1 12ch; padding: 6px 9px; font: inherit;
    font-size: 13px; color: var(--text); background: var(--bg);
      border: 1px solid var(--line-strong);
    border-radius: 6px; }
  #diff-base:focus, #diff-head:focus { outline: none; border-color: var(--line-hover); }
  #diff-compare { padding: 6px 12px; font: inherit; font-size: 13px; color: #1f2328;
    background: var(--ok); border: 1px solid transparent; border-radius: 6px; cursor: pointer; }
  #diff-compare:disabled { opacity: .45; cursor: progress; }
  .diff-arrow { font-size: 13px; color: var(--muted); }
  #diff-state { margin: 10px 0 0; font-size: 13px; color: var(--muted); }
  #diff-error { margin: 10px 0 0; padding: 7px 10px; font-size: 13px; color: var(--danger-text);
    background: rgb(248 81 73 / 12%); border: 1px solid rgb(248 81 73 / 45%);
    border-radius: 6px; }
  #diff-truncated { margin: 10px 0 0; padding: 7px 10px; font-size: 13px; color: #1f2328;
    background: var(--warn); border-radius: 6px; }
  #diff-stat { margin: 10px 0 0; font-size: 13px;
    font-family: var(--mono); }
  /* 不设固定宽度、不假设中文宽度（D9）：等宽字体 + 可换行 + 自身滚动。 */
  #diff-patch { margin: 10px 0 0; max-height: 60vh; overflow: auto; white-space: pre-wrap;
    font-family: var(--mono); font-size: 12px; line-height: 1.5; }
  .diff-add { color: var(--ok); }
  .diff-del { color: var(--danger); }
  .diff-hunk { color: var(--link); }
  .diff-meta { color: var(--muted-2); }
  .diff-ctx { color: inherit; }
  /* 状态 → 可见性：idle / loading 只显示状态文案；error 只显示错误；ready 显示统计与 patch。
     hidden 属性管「空 patch / 未截断 / 无错误」这几个单元素条件（D9 的表）。 */
  #diff[data-state="idle"] #diff-stat,
  #diff[data-state="idle"] #diff-patch,
  #diff[data-state="idle"] #diff-truncated,
  #diff[data-state="loading"] #diff-stat,
  #diff[data-state="loading"] #diff-patch,
  #diff[data-state="loading"] #diff-truncated,
  #diff[data-state="ready"] #diff-state,
  #diff[data-state="error"] #diff-state,
  #diff[data-state="error"] #diff-stat,
  #diff[data-state="error"] #diff-patch,
  #diff[data-state="error"] #diff-truncated { display: none; }
  /* 左栏 Bots 区与主区 charter 面板（S6 D8）。与 #branches/#diff 同一套机制：显隐只由
     `data-state` 与 hidden 属性决定，JS 不碰 style.display（T8）。charter 全文用 pre-wrap，
     不设固定宽度、不假设中文宽度（等宽 + 自身滚动）。 */
  #bots, #charter { margin: 22px 0 0; padding-top: 18px; border-top: 1px solid var(--line); }
  #bots h2, #charter h2 { margin: 0 0 10px; font-size: 13px; font-weight: 600;
    letter-spacing: .08em; color: var(--muted); text-transform: uppercase; }
  #bots-state, #charter-state, #bot-empty { margin: 8px 0 0; font-size: 13px; color: var(--muted); }
  #bots-error, #charter-error { margin: 10px 0 0; padding: 7px 10px; font-size: 13px;
    color: var(--danger-text); background: rgb(248 81 73 / 12%);
      border: 1px solid rgb(248 81 73 / 45%);
    border-radius: 6px; }
  #bot-list { list-style: none; margin: 12px 0 0; padding: 0; }
  #bot-list li { padding: 7px 0; font-size: 14px; border-top: 1px solid var(--field);
      cursor: pointer; }
  #bot-list li:first-child { border-top: none; }
  #bot-list li:hover { background: var(--field-alt); }
  #bot-list li[data-selected="true"] { background: var(--field-alt);
      box-shadow: inset 2px 0 var(--ok); }
  #bot-list li:focus-visible { outline: 1px solid var(--line-hover); outline-offset: 2px; }
  .bot-name { display: block; font-family: var(--mono); }
  .bot-permission { display: inline-block; margin-right: 6px; padding: 0 6px; font-size: 11px;
    color: var(--muted); border: 1px solid var(--line-strong); border-radius: 999px; }
  .bot-permission[data-unavailable="true"] { color: var(--danger-text);
    border-color: rgb(248 81 73 / 55%); }
  #audit { margin-top: 18px; }
  #audit h2 { margin: 0 0 8px; font-size: 13px; font-weight: 600; }
  #audit-state { margin: 0; font-size: 12px; color: var(--muted); }
  #audit-list { list-style: none; margin: 8px 0 0; padding: 0; font-size: 12px; }
  #audit-list li { padding: 4px 0; border-top: 1px solid var(--field); }
  #audit-list li[data-effect="deny"] { color: var(--danger-text); }
  /* S17：上下文来源清单（与审计面板同构；truncated 的来源单独着色） */
  #context { margin-top: 18px; }
  #context h2 { margin: 0 0 8px; font-size: 13px; font-weight: 600; }
  #context-state { margin: 0; font-size: 12px; color: var(--muted); }
  #context-list { list-style: none; margin: 8px 0 0; padding: 0; font-size: 12px; }
  #context-list li { padding: 4px 0; border-top: 1px solid var(--field); }
  #context-list li[data-truncated="true"] { color: var(--danger-text); }
  .bot-charter-summary { display: block; margin-top: 2px; font-size: 12px; color: var(--muted); }
  #bots[data-state="idle"] #bot-list,
  #bots[data-state="idle"] #bot-empty,
  #bots[data-state="idle"] #bot-new,
  #bots[data-state="loading"] #bot-list,
  #bots[data-state="loading"] #bot-empty,
  #bots[data-state="loading"] #bot-new,
  #bots[data-state="ready"] #bots-state,
  #bots[data-state="error"] #bots-state,
  #bots[data-state="error"] #bot-list,
  #bots[data-state="error"] #bot-new,
  #bots[data-state="error"] #bot-empty { display: none; }
  /* S8 D8：新建 Bot。按钮只在 ready 出现（没选仓库 / 读取中 / 出错时不装作能建）；表单开关只看
     `hidden`——`display: grid` 会盖掉 UA 的 `[hidden]`，所以这条 `[hidden]` 规则是**必须的**。 */
  #bot-new { margin-top: 12px; padding: 6px 12px; font: inherit; font-size: 13px;
    color: var(--text); background: var(--field-alt); border: 1px solid var(--line-strong);
      border-radius: 6px;
    cursor: pointer; }
  #bot-new:hover { border-color: var(--line-hover); }
  #bot-new:focus-visible { outline: 1px solid var(--line-hover); outline-offset: 2px; }
  #bot-create-form { margin: 10px 0 0; display: grid; gap: 8px; }
  #bot-create-form[hidden] { display: none; }
  #bot-create-name, #bot-create-permission, #charter-permission {
    min-width: 0; padding: 6px 8px; font: inherit; font-size: 13px; color: var(--text);
    background: var(--bg); border: 1px solid var(--line-strong); border-radius: 6px; }
  #bot-create-name:focus, #bot-create-permission:focus, #charter-permission:focus {
    outline: none; border-color: var(--line-hover); }
  #bot-create-actions { display: flex; gap: 8px; }
  #bot-create-submit, #bot-create-cancel { padding: 6px 12px; font: inherit; font-size: 13px;
    border-radius: 6px; cursor: pointer; }
  #bot-create-submit { color: #1f2328; background: var(--ok); border: 1px solid var(--ok); }
  #bot-create-submit:disabled { opacity: .45; cursor: progress; }
  #bot-create-cancel { color: var(--text); background: transparent;
      border: 1px solid var(--line-strong); }
  #bot-create-error { margin: 0; padding: 7px 10px; font-size: 13px; color: var(--danger-text);
    background: rgb(248 81 73 / 12%); border: 1px solid rgb(248 81 73 / 45%); border-radius: 6px; }
  #charter-permission-row { margin: 8px 0 0; font-size: 13px; color: var(--muted); }
  #charter-permission { margin-left: 8px; }
  #charter-memory { margin: 8px 0 0; font-size: 13px; color: var(--muted);
    font-family: var(--mono); word-break: break-all; }
  #charter-content { margin: 10px 0 0; max-height: 60vh; overflow: auto;
    white-space: pre-wrap; font-family: var(--mono);
    font-size: 12px; line-height: 1.6; }
  #charter[data-state="idle"] #charter-memory,
  #charter[data-state="idle"] #charter-content,
  #charter[data-state="idle"] #charter-permission-row,
  #charter[data-state="loading"] #charter-memory,
  #charter[data-state="loading"] #charter-content,
  #charter[data-state="loading"] #charter-permission-row,
  #charter[data-state="ready"] #charter-state,
  #charter[data-state="error"] #charter-state,
  #charter[data-state="error"] #charter-memory,
  #charter[data-state="error"] #charter-permission-row,
  #charter[data-state="error"] #charter-content { display: none; }
  /* 工作区卡片（S7 D9）。显隐只由 `#workspace[data-state=…]` 与 `hidden` 决定（T8：不碰
     style.display）；路径 / 分支 / Bot 名都是用户数据，只进 textContent。 */
  #workspace { margin: 22px 0 0; padding-top: 18px; border-top: 1px solid var(--line); }
  #workspace h2 { margin: 0 0 10px; font-size: 13px; font-weight: 600;
    letter-spacing: .08em; color: var(--muted); text-transform: uppercase; }
  #workspace-form { display: flex; gap: 8px; margin: 10px 0 0; }
  #workspace-base { flex: 1; min-width: 0; padding: 6px 8px; font: inherit; font-size: 13px;
    color: var(--text); background: var(--bg); border: 1px solid var(--line-strong);
      border-radius: 6px; }
  #workspace-acquire, #workspace-release { padding: 6px 12px; font: inherit; font-size: 13px;
    color: var(--text); background: var(--field); border: 1px solid var(--line-strong);
      border-radius: 6px;
    cursor: pointer; }
  #workspace-acquire:hover, #workspace-release:hover { border-color: var(--line-hover); }
  #workspace-acquire:disabled, #workspace-release:disabled { opacity: .5; cursor: progress; }
  #workspace-release { margin: 10px 0 0; }
  #workspace-state, #workspace-empty { margin: 8px 0 0; font-size: 13px; color: var(--muted); }
  #workspace-error { margin: 10px 0 0; padding: 7px 10px; font-size: 13px;
      color: var(--danger-text);
    background: rgb(248 81 73 / 12%); border: 1px solid rgb(248 81 73 / 45%); border-radius: 6px; }
  #workspace-bot, #workspace-path, #workspace-branch { margin: 6px 0 0; font-size: 13px;
    font-family: var(--mono); word-break: break-all; }
  #workspace[data-state="idle"] #workspace-form,
  #workspace[data-state="idle"] #workspace-details,
  #workspace[data-state="idle"] #workspace-bot,
  #workspace[data-state="idle"] #workspace-empty,
  #workspace[data-state="loading"] #workspace-form,
  #workspace[data-state="loading"] #workspace-details,
  #workspace[data-state="loading"] #workspace-bot,
  #workspace[data-state="loading"] #workspace-empty,
  #workspace[data-state="ready"] #workspace-state,
  #workspace[data-state="error"] #workspace-state,
  #workspace[data-state="error"] #workspace-empty { display: none; }
  /* 注意：error 状态**不隐藏** `#workspace-details`。回收被拒（脏工作区）之后，用户必须还能
     看见路径、并**再点一次**「回收」——把按钮藏起来等于让人去刷新页面（真实浏览器验收抓到
     的第一版缺陷）。没有工作区时 `#workspace-details` 靠 `hidden` 属性隐藏，与这里无关。 */
  /* Agent 通道卡片（S9 D9）。四态只由 `#agent[data-state=…]` 与 `hidden` 决定（T8：不碰
     style.display）；版本号与能力名都是 Agent 自己报的，只进 textContent。 */
  #agent { margin: 22px 0 0; padding-top: 18px; border-top: 1px solid var(--line); }
  #agent h2 { margin: 0 0 10px; font-size: 13px; font-weight: 600;
    letter-spacing: .08em; color: var(--muted); text-transform: uppercase; }
  #agent-state { margin: 8px 0 8px; font-size: 13px; color: var(--muted); }
  #agent-detect { padding: 6px 12px; font: inherit; font-size: 13px; color: var(--text);
    background: var(--field); border: 1px solid var(--line-strong); border-radius: 6px;
      cursor: pointer; }
  #agent-detect:hover { border-color: var(--line-hover); }
  #agent-detect:disabled { opacity: .5; cursor: progress; }
  #agent-error { margin: 10px 0 0; padding: 7px 10px; font-size: 13px; color: var(--danger-text);
    background: rgb(248 81 73 / 12%); border: 1px solid rgb(248 81 73 / 45%); border-radius: 6px; }
  #agent-detail { margin: 10px 0 0; }
  #agent-kind, #agent-version, #agent-protocol, #agent-elapsed { margin: 4px 0 0;
    font-size: 13px; font-family: var(--mono);
    word-break: break-all; }
  #agent-flags-title { margin: 10px 0 0; font-size: 13px; color: var(--muted); }
  #agent-flags { margin: 4px 0 0; padding-left: 20px; font-size: 13px;
    font-family: var(--mono); }
  #agent-flags li { margin: 2px 0; }
  #agent[data-state="idle"] #agent-detail,
  #agent[data-state="loading"] #agent-detail,
  #agent[data-state="error"] #agent-detail,
  #agent[data-state="ready"] #agent-state { display: none; }
  /* 派活卡片（S10）：表单在 idle 不可见（还没选 Bot），running 时禁止再派（BUSY 由内核
     兜底，但页面先不给入口）；取消按钮只在 running 出现；details（taskId + 状态行）只在
     ready/running/done 出现。error 状态**不隐藏** details：失败后用户要能看见是哪个任务
     失败的，并直接再派一次。 */
  #task-form { display: flex; gap: 8px; margin-top: 8px; }
  #task-prompt { flex: 1; padding: 7px 10px; font-size: 14px; color: inherit;
    background: var(--field); border: 1px solid var(--line-strong); border-radius: 6px; }
  #task-dispatch, #task-cancel, #task-rerun { padding: 7px 14px; font-size: 14px; color: inherit;
    background: var(--field); border: 1px solid var(--line-strong); border-radius: 6px;
      cursor: pointer; }
  #task-dispatch:hover, #task-cancel:hover, #task-rerun:hover { border-color: var(--line-hover); }
  #task-dispatch:disabled { opacity: .5; cursor: progress; }
  #task-cancel { border-color: rgb(248 81 73 / 55%); color: var(--danger-text); }
  /* S15：重跑按钮只在 interrupted 态出现（显隐由 data-state 决定，JS 不碰 style.display）。 */
  #task-rerun { border-color: rgb(210 153 34 / 55%); color: var(--warn); }
  #task-error { margin: 10px 0 0; padding: 7px 10px; font-size: 13px; color: var(--danger-text);
    background: rgb(248 81 73 / 12%); border: 1px solid rgb(248 81 73 / 45%); border-radius: 6px; }
  #task-details { margin: 10px 0 0; }
  #task-id, #task-status-line { margin: 4px 0 0; font-size: 13px;
    font-family: var(--mono); word-break: break-all; }
  /* S15：重跑按钮只在 interrupted 出现；其它态一律收起。 */
  #task:not([data-state="interrupted"]) #task-rerun { display: none; }
  #task[data-state="idle"] #task-form,
  #task[data-state="idle"] #task-details,
  #task[data-state="running"] #task-form,
  #task[data-state="ready"] #task-cancel,
  #task[data-state="done"] #task-cancel,
  #task[data-state="error"] #task-cancel,
  #task[data-state="interrupted"] #task-cancel { display: none; }
  /* 候选详情卡（S11）：只跟选中的仓库/最近一次任务，单条详情，不是列表页（S12 才是）。
     状态由 data-state 决定；打开 diff 复用 #diff 面板，不在这里画第二份。 */
  #candidate-detail { margin-top: 8px; }
  #candidate-branch, #candidate-stat { margin: 4px 0 0; font-size: 13px;
    font-family: var(--mono); word-break: break-all; }
  #candidate-error { margin: 8px 0 0; padding: 7px 10px; font-size: 13px; color: var(--danger-text);
    background: rgb(248 81 73 / 12%); border: 1px solid rgb(248 81 73 / 45%); border-radius: 6px; }
  #candidate-open { margin-top: 8px; padding: 7px 14px; font-size: 14px; color: inherit;
    background: var(--field); border: 1px solid var(--line-strong); border-radius: 6px;
      cursor: pointer; }
  #candidate[data-state="idle"] #candidate-detail,
  #candidate[data-state="idle"] #candidate-error,
  #candidate[data-state="loading"] #candidate-detail { display: none; }
  /* 审核按钮（S13）：终态隐藏操作区；无「合并」按钮（L4 永不开放）。 */
  #candidate-actions { margin-top: 10px; padding-top: 8px;
      border-top: 1px solid var(--line-strong); }
  #candidate[data-state="approved"] #candidate-actions,
  #candidate[data-state="rejected"] #candidate-actions { display: none; }
  #candidate-approve, #candidate-reject, #candidate-open { margin: 8px 8px 0 0;
    padding: 7px 14px; font-size: 14px; color: inherit; background: var(--field);
    border: 1px solid var(--line-strong); border-radius: 6px; cursor: pointer; }
  #candidate-actions button:disabled { opacity: 0.5; cursor: not-allowed; }
  #candidate-reason { display: block; width: 100%; box-sizing: border-box; margin-top: 8px;
    padding: 6px 8px; color: inherit; background: var(--field);
    border: 1px solid var(--line-strong); border-radius: 6px; }
  #candidate-reason-note { margin: 4px 0 0; font-size: 12px; color: var(--muted-2); }
  #candidate-reject-reason { margin: 6px 0 0; font-size: 13px; color: var(--danger-text); }
  /* 变更收件箱（S12）：入口在左栏仓库条目下，列表在主区。状态机只有 CSS 决定显隐。 */
  #inbox[data-state="idle"] #inbox-body,
  #inbox[data-state="idle"] #inbox-error,
  #inbox[data-state="loading"] #inbox-body,
  #inbox[data-state="error"] #inbox-body,
  #inbox[data-state="empty"] #inbox-error,
  #inbox[data-state="ready"] #inbox-empty { display: none; }
  #inbox[data-state="idle"] #inbox-filter,
  #inbox[data-state="empty"] #inbox-list { display: none; }
  #inbox-list { margin: 8px 0 0; padding: 0; list-style: none; }
  #inbox-list li { margin: 0 0 6px; padding: 8px 10px; border: 1px solid var(--line-strong);
    border-radius: 6px; cursor: pointer; }
  #inbox-list li:hover, #inbox-list li:focus { background: var(--field); outline: none; }
  .inbox-title { font-size: 14px; }
  .inbox-meta { display: block; margin-top: 3px; font-size: 12px; color: var(--muted-2); }
  .inbox-state { margin-left: 8px; padding: 1px 6px; font-size: 11px;
    border: 1px solid var(--line-strong); border-radius: 9px; }
  #inbox-filter { margin-left: 10px; padding: 4px 8px; font-size: 13px;
    color: inherit; background: var(--field); border: 1px solid var(--line-strong);
      border-radius: 6px; }
  #inbox-error { margin: 8px 0 0; padding: 7px 10px; font-size: 13px; color: var(--danger-text);
    background: rgb(248 81 73 / 12%); border: 1px solid rgb(248 81 73 / 45%); border-radius: 6px; }
  .repo-inbox-link { margin-left: 8px; font-size: 11px; color: var(--link); cursor: pointer; }
  .repo-inbox-link:hover, .repo-inbox-link:focus { text-decoration: underline; outline: none; }
  /* S18 D5/D6/D7：空态与「为什么不能用」的提示。显隐仍由 data-state / hidden 决定，
     这里只管样式；颜色取 token，浅色下同样可读。 */
  #candidate-empty, #audit-empty, #context-empty {
    margin: 8px 0 0; font-size: 13px; color: var(--muted);
  }
  /* 空态与"有数据"互斥：empty 时不显示详情/列表，loading/error 时不显示空态（T8）。 */
  #candidate[data-state="empty"] #candidate-detail,
  #candidate[data-state="empty"] #candidate-error { display: none; }
  #audit[data-state="loading"] #audit-empty,
  #audit[data-state="error"] #audit-empty,
  #context[data-state="loading"] #context-empty,
  #context[data-state="error"] #context-empty { display: none; }
  #status-hint { margin: -6px 0 16px; font-size: 13px; color: var(--warn); }
  #task-permission-note { margin: 6px 0 0; font-size: 13px; color: var(--warn); }
  /* =====================================================================
     U01a · chat-first shell, rail half (D29 prototype baseline).
     数值抄自 docs/design/prototype/postel-studio-proto-v3.html：
       :14   --tr:200ms cubic-bezier(.25,.46,.45,.94)
       :856  :root{--rail:300px}
       :862  .crail-body / :866 .crail-list / :867-.880 行与头像
       :961-.968 文件夹与折叠（max-height + opacity 过渡）
       :1008 prefers-reduced-motion 全局关掉动画
     颜色只用上面那两套 token（:root / prefers-color-scheme 覆盖），这里不写死任何主题色。
     壳里的显隐一律由 `data-state` / `data-view` / `data-tab` 决定，JS 只写属性（T8）。
     ===================================================================== */
  /* 选中/悬停底色：原型用 `--sel` / `--row-hover` 两个 token；这里是它们的取值，
     **不**另开一段浅色媒体查询——整页只能有一处浅色覆盖块（`@media` 里那个）。 */
  :root { --rail: 300px; --tr: 200ms cubic-bezier(.25,.46,.45,.94);
    --sel: rgb(245 245 245 / 10%); --row-hover: rgb(245 245 245 / 6%);
    /* U01c：`.cnt` 两色（原型 P:940 `.cnt` 的 `--attention` + 16% 底）。底是半透明叠加，
       两套主题共用一个值——那正是原型自己的写法（它也没有第二份）。 */
    --cnt-fg: var(--warn); --cnt-bg: rgb(226 134 0 / 16%); }
  body.shell { display: grid; grid-template-columns: var(--rail) minmax(0, 1fr);
    grid-template-rows: 100vh; overflow: hidden; place-items: stretch;
    min-height: 100vh; font-size: 14px;
    /* 原型 P:618 的 body 覆盖：壳里用 `--font`（无 CJK 首选），页面其余部分用 `--cjk`。 */
    font-family: var(--font); }
  /* ---- 左栏 ---- */
  .rail { min-width: 0; min-height: 0; display: flex; flex-direction: column;
    background: var(--bg); border-right: 1px solid var(--line); }
  /* U07：页脚钉在左栏底部（`.crail-body` 抢走剩余高度，页脚 `flex:none`）。
     U01c：`line-height:1.5` 与原型 `body` 的 1.5 对齐——本页 body 是 1.7，而左栏里
     `.folder-h` / `.fcnt` / `.caret` 都**继承**行高（只有名字/摘要/段头显式给了行高），
     1.7 会让每个分组头高 2px，逐段累积成整栏下移（实测第一行 117→119px）。 */
  .crail { position: relative; line-height: 1.5; }
  .crail-body { flex: 1 1 auto; min-height: 0; overflow: auto; padding: 4px 8px 10px; }
  /* U01c · 左栏顶行（原型 P:1019–1024）：搜索 / 通知 / `+`，右对齐，三个 32px 圆钮。
     U01a 的品牌块是**替代品**（原型左栏没有品牌）——U01c 按原型换成顶行（规格 D5）。 */
  .crail-top { display: flex; align-items: center; gap: 6px; padding: 12px 10px 6px;
    flex: none; }
  /* 原型 P:860 的 `.crail-ibtn{background:var(--bg-muted)}`：顶行与页脚齿轮都有底色
     （对话浮钮/右栏开关另有自己的底色，所以这里只挑左栏这两处，不动 `.side-toggle`）。 */
  .crail-top .crail-ibtn, #rail-foot .crail-ibtn { background: var(--bg-muted); }
  .crail-top .spacer { flex: 1; }
  .crail-sec { display: flex; align-items: center; font-size: 11px; line-height: 16px;
    font-weight: 600; letter-spacing: .05em; color: var(--muted); padding: 10px 8px 4px;
    /* U01c 修掉 U00b F3：原型没有 `text-transform`（P:863），多出来的 uppercase 把
       「Bots」渲染成「BOTS」——逐字对齐原型，不加这条声明。
       `display:flex` 也是原型的（P:863）：没有它，段头里那颗 20px 的 `+` 会换行，
       段头高度从 34px 变 50px（实测），整栏版式跟着漂。 */
  }
  /* 段头的 `+`（原型 P:864–865）：20px / 6px 圆角 / 15px 字号。 */
  .csec-add { margin-left: auto; width: 20px; height: 20px; border-radius: 6px;
    display: grid; place-items: center; color: var(--muted); font-size: 15px;
    line-height: 1; background: none; border: none; font: inherit; font-size: 15px;
    cursor: pointer; }
  .csec-add:hover { background: var(--bg-muted); color: var(--text); }
  .crail-list { display: flex; flex-direction: column; gap: 2px; }
  .cbot, .cgroup, .crepo, .folder-h { display: flex; align-items: center; gap: 10px;
    padding: 8px; border-radius: 12px; width: 100%; text-align: left; font: inherit;
    font-size: 13.5px; color: var(--text); background: none; border: none; cursor: pointer;
    /* U01c 修掉 U00b F2：原型 P:998 有 `transition:background .14s ease`，本页原来没有，
       于是 hover 是硬跳。逐值补上（`.folder-h` 单独那条在下面，值相同）。 */
    transition: background .14s ease; }
  .cbot:hover, .cgroup:hover, .crepo:hover, .folder-h:hover { background: var(--row-hover); }
  .cbot.sel, .cgroup.sel, .crepo.sel { background: var(--sel); }
  .cbot .mid, .cgroup .mid, .crepo .mid { min-width: 0; flex: 1; display: block; }
  .cbot .nm, .cgroup .nm, .crepo .nm { display: block; font-size: 13.5px; line-height: 19px;
    font-weight: 500; white-space: nowrap; overflow: hidden; text-overflow: ellipsis; }
  .cbot .snip, .cgroup .snip, .crepo .grp { display: block; font-size: 11.5px; line-height: 16px;
    color: var(--muted); white-space: nowrap; overflow: hidden; text-overflow: ellipsis; }
  /* U01c · 行右侧列（原型 P:876–880）：时间 10.5px + 状态点 7px。`--muted-2` 是时间色
     （原型用 `--fg-faint`；本页最接近的语义名是 `--muted-2`，两套主题下均 ≥4.5:1）。 */
  .cbot .right, .cgroup .right { display: flex; flex-direction: column; align-items: flex-end;
    gap: 6px; flex: none; }
  .cbot .t, .cgroup .t { font-size: 10.5px; line-height: 14px; color: var(--muted-2);
    white-space: nowrap; }
  .rkb-dot { width: 7px; height: 7px; border-radius: 50%; flex: none;
    background: var(--muted); }
  .rkb-dot.run { background: var(--rk-working); }
  .rkb-dot.wait { background: var(--rk-warning); }
  .rkb-dot.idle { background: var(--muted); }
  /* 仓库行的待审计数（原型 P:940 / P:78 的 `.cnt` 逐值）。没有待审项时 JS 不建这个节点：
     0 不是「读不到」，0 就是没有——所以不显示，而不是显示一个 0。 */
  .crepo .cnt { font-size: 10.5px; font-weight: 600; padding: 0 6px; border-radius: 999px;
    background: var(--cnt-bg); color: var(--cnt-fg); margin-left: auto; line-height: 17px;
    flex: none; }
  .crepo .rt { width: 32px; height: 32px; border-radius: 10px; background: var(--panel);
    color: var(--muted); display: grid; place-items: center; font-size: 11px; font-weight: 600;
    border: 1px solid var(--line); flex: none; }
  .cgroup .gav, .crepo .gav { position: relative; width: 40px; height: 32px; flex: none; }
  .cgroup .gav .rkb-av, .crepo .gav .rkb-av { position: absolute; width: 24px; height: 24px;
    border: 2px solid var(--bg); border-radius: 8px; gap: 3px; }
  .cgroup .gav .rkb-av:first-child, .crepo .gav .rkb-av:first-child { left: 0; top: 0; }
  .cgroup .gav .rkb-av:last-child, .crepo .gav .rkb-av:last-child { left: 14px; top: 8px; }
  /* blob 头像：Bot 身份色 + 两只眼睛（原型 :522-.525） */
  .rkb-av { width: 32px; height: 32px; flex: none; display: flex; align-items: center;
    justify-content: center; gap: 5px; border-radius: 54% 46% 48% 52% / 50% 56% 44% 50%;
    background: var(--av, #6A6BF5); }
  .rkb-av .e { width: 3.5px; height: 5.5px; border-radius: 999px;
    background: var(--rk-eye, #101014); }
  .rkb-av.sm { width: 26px; height: 26px; gap: 4px; }
  .rkb-av.sm .e { width: 3px; height: 4.5px; }
  /* 文件夹：结构 + 折叠动画与原型逐值相同（:961-.968） */
  .bot-folder { display: flex; flex-direction: column; }
  .folder-h { padding: 6px 8px; font-size: 11.5px; font-weight: 500; gap: 6px;
    color: var(--muted); border-radius: 8px; }
  .folder-h .caret { font-size: 10px; transition: transform var(--tr); }
  .bot-folder.closed .caret { transform: rotate(-90deg); }
  .folder-h .fcnt { margin-left: auto; font-size: 10.5px; color: var(--muted); }
  .folder-body { max-height: 900px; overflow: hidden; opacity: 1;
    transition: max-height .22s cubic-bezier(.2,.8,.2,1), opacity .18s ease; }
  .bot-folder.closed .folder-body { max-height: 0; opacity: .55; }
  .folder-body .cbot { min-height: 0; }
  .rail-sec[data-state="loading"] .rail-list,
  .rail-sec[data-state="empty"] .rail-list,
  .rail-sec[data-state="error"] .rail-list,
  .rail-sec[data-state="disconnected"] .rail-list,
  .rail-sec[data-state="ready"] .rail-state,
  .rail-sec[data-state="ready"] .rail-empty,
  .rail-sec[data-state="ready"] .rail-error,
  .rail-sec[data-state="loading"] .rail-empty,
  .rail-sec[data-state="loading"] .rail-error,
  .rail-sec[data-state="empty"] .rail-state,
  .rail-sec[data-state="empty"] .rail-error,
  .rail-sec[data-state="error"] .rail-state,
  .rail-sec[data-state="error"] .rail-empty,
  .rail-sec[data-state="disconnected"] .rail-state,
  .rail-sec[data-state="disconnected"] .rail-empty,
  .rail-sec[data-state="disconnected"] .rail-error { display: none; }
  .rail-state, .rail-empty, .rail-error { margin: 4px 8px; font-size: 12px; line-height: 17px;
    color: var(--muted); }
  .rail-error { color: var(--danger-text); }
  /* U01c-S19：空态自带「新建」动作。单独一个节点、单独一条显隐规则——不塞进
     `.rail-empty`（那个 `<p>` 的可见性是 u01a 已有的断言口径，textContent 里也不该多出按钮
     文案）。`data-state` 不是 empty 时它就不在。 */
  .rail-empty-act { margin: 2px 8px 6px; font-size: 12px; line-height: 17px; }
  .rail-sec:not([data-state="empty"]) .rail-empty-act { display: none; }
  .rail-empty-act button { padding: 2px 10px; height: 24px; border-radius: 999px;
    border: 1px solid var(--line); background: none; color: var(--text); font: inherit;
    font-size: 11.5px; cursor: pointer; }
  .rail-empty-act button:hover { background: var(--bg-muted); }
  /* 搜索（U01c-S11）：原型只画了那颗钮（P:1021），没有输入框；这是**实现出来的**筛选面
     （规格 §3.2），所以样式按同一套左栏语言写，不发明第二种外观。 */
  .crail-search { padding: 2px 10px 6px; flex: none; }
  .crail-search[hidden] { display: none; }
  .crail-search input { width: 100%; box-sizing: border-box; height: 30px;
    border-radius: 9px; border: 1px solid var(--line); background: var(--bg-muted);
    color: var(--text); padding: 0 10px; font: inherit; font-size: 12.5px; outline: none; }
  .crail-search input:focus { border-color: var(--input); }
  /* 筛选后的「没有匹配」：它**不是**空态（`data-state` 仍是 ready），所以不共用 `.rail-empty`
     的显隐规则，只由 `#rail[data-filtering]` 与本节点自己的「有没有匹配行」决定。 */
  .rail-nomatch { display: none; margin: 4px 8px; font-size: 12px; line-height: 17px;
    color: var(--muted); }
  #rail[data-filtering="1"] .rail-sec[data-nomatch="1"] .rail-nomatch { display: block; }
  .cbot[hidden], .cgroup[hidden], .crepo[hidden], .bot-folder[hidden] { display: none; }
  /* 通知角标（U01c-S11）：真实计数才有数字，读不到就不显示假的 0。 */
  .crail-ibtn { position: relative; }
  .crail-badge { position: absolute; top: 2px; right: 2px; min-width: 14px; height: 14px;
    padding: 0 3px; border-radius: 999px; background: var(--cnt-bg); color: var(--cnt-fg);
    font-size: 9.5px; line-height: 14px; font-weight: 600; text-align: center; }
  .crail-badge[hidden] { display: none; }
  /* 通知浮层：与 `+` 菜单同一套语言（P:931），只是从右上角那颗钮往下挂。 */
  .crail-pop { position: absolute; left: 8px; top: 52px; width: 270px; z-index: 31;
    background: var(--bg); border: 1px solid var(--line); border-radius: 14px;
    box-shadow: 0 16px 40px rgb(0 0 0 / 22%); padding: 8px; }
  .crail-pop[hidden] { display: none; }
  .crail-pop-h { padding: 4px 8px 6px; font-size: 11px; font-weight: 600; color: var(--muted);
    letter-spacing: .04em; }
  .crail-pop-item { display: flex; align-items: center; gap: 8px; width: 100%;
    padding: 7px 8px; border-radius: 8px; font: inherit; font-size: 12.5px;
    color: var(--text); text-align: left; background: none; border: none; cursor: pointer; }
  .crail-pop-item:hover { background: var(--bg-muted); }
  .crail-pop-item .n { flex: 1; min-width: 0; overflow: hidden; text-overflow: ellipsis;
    white-space: nowrap; }
  .crail-pop-item .c { font-size: 10.5px; color: var(--muted-2); flex: none; }
  .crail-pop-empty { padding: 6px 8px 8px; font-size: 12px; color: var(--muted); }
  .folder-body .grp-hint { padding: 2px 10px 8px; font-size: 11px; color: var(--muted); }
  /* 焦点环：原型是点击稿没有焦点样式，这里用原型自己的 --link 推导（规格 D7） */
  .rail :is(button, [tabindex]):focus-visible { outline: 2px solid var(--link);
    outline-offset: 2px; border-radius: 10px; }
  /* ---- 主区（壳） ---- */
  .main { min-width: 0; min-height: 0; display: flex; flex-direction: column; overflow: hidden; }
  .shell-view { display: none; }
  #main-pane[data-view="none"] #view-empty,
  #main-pane[data-view="bot"] #view-bot,
  #main-pane[data-view="group"] #view-group,
  #main-pane[data-view="repo"] #view-repo,
  #main-pane[data-view="inbox"] #view-inbox { display: flex; flex-direction: column; }
  #view-empty, #view-bot, #view-group, #view-repo, #view-inbox {
    flex: 1; min-height: 0; overflow: auto; }
  .view-empty-box { margin: auto; padding: 40px 24px; text-align: center; color: var(--muted);
    font-size: 13px; line-height: 1.7; max-width: 420px; }
  .view-empty-box .big { font-size: 15px; color: var(--text); margin-bottom: 4px; }
  .view-head { display: flex; align-items: center; gap: 12px; padding: 14px 20px;
    border-bottom: 1px solid var(--line); flex: none; }
  .view-head .nm { font-size: 15px; font-weight: 600; line-height: 22px; }
  .view-head .sub { font-size: 12px; line-height: 16px; color: var(--muted); }
  .view-head .pill { margin-left: auto; font-size: 11.5px; color: var(--muted);
    border: 1px solid var(--line); border-radius: 999px; padding: 1px 8px; }
  .view-body { flex: 1; min-height: 0; overflow: auto; padding: 24px;
    display: flex; flex-direction: column; }
  /* U01b · Bot 视图的对话列 + 右侧栏（原型 P:890 的同一个网格）。对话内容是 U02 的事，
     这里只保证"右栏收起 → 对话列真的变宽"这一条可测量。 */
  .rkb-chat { min-width: 0; min-height: 0; display: flex; flex-direction: column;
    position: relative; }
  .rkb-chat .view-head { background: var(--bg); }
  .rkb-chat .view-body { padding: 24px; }
  .rkb-panel-h { padding: 14px 16px 6px; font-size: 12px; font-weight: 600;
    letter-spacing: .05em; text-transform: uppercase; color: var(--muted); }
  .rkb-panel-note { margin: 0; padding: 0 16px 14px; font-size: 12px; line-height: 18px;
    color: var(--muted); }
  .repo-tabs { display: flex; gap: 2px; padding: 0 20px; border-bottom: 1px solid var(--line);
    overflow-x: auto; flex: none; }
  .repo-tab { padding: 0 10px; height: 44px; font: inherit; font-size: 13px;
    color: var(--muted); background: none; border: none; border-bottom: 2px solid transparent;
    white-space: nowrap; cursor: pointer; }
  .repo-tab:hover { color: var(--text); }
  .repo-tab.on { color: var(--text); font-weight: 500; border-bottom-color: var(--text); }
  .repo-tab:focus-visible { outline: 2px solid var(--link); outline-offset: -2px; }
  .repo-page { display: none; padding: 24px; flex: 1; min-height: 0; overflow: auto; }
  #view-repo[data-tab="bots"] #pg-bots,
  #view-repo[data-tab="code"] #pg-code,
  #view-repo[data-tab="issues"] #pg-issues,
  #view-repo[data-tab="pulls"] #pg-pulls,
  #view-repo[data-tab="actions"] #pg-actions,
  #view-repo[data-tab="projects"] #pg-projects,
  #view-repo[data-tab="security"] #pg-security,
  #view-repo[data-tab="insights"] #pg-insights { display: block; }
  /* U05：提交页是 Pull requests 的子页（`data-tab="submission"` 不在 8 个 tab 按钮里）。 */
  #view-repo[data-tab="submission"] #pg-submission { display: block; }
  /* U09 门禁（U04-S14）抓到：Bots tab 的聊天列必须填满 body 才能把 composer 压到视口底部。
     只把它切回 block 时 `flex:1` 不生效，composer 浮在消息下面（实测 y≈325 而不是贴底）。
     `#view-repo` 是 flex column，所以这里 display:flex + min-height:0 就能量到真实高度。 */
  #view-repo[data-tab="bots"] #pg-bots {
    display: flex; flex-direction: column; padding: 0; min-height: 0; overflow: hidden; }
  /* =====================================================================
     U01b · shell part B — drag/FLIP, + menu, centered dialogs, right-panel collapse, toast.
     Every value below is copied from docs/design/prototype/postel-studio-proto-v3.html:
       P:981–984  drag rows / .dragging / .drop-hover
       P:931–935  .newmenu / .newmenu-search / .newmenu-item / .mi
       P:717–726  .modal / .modal-mask / .modal-panel
       P:772–795  .nb-panel / .nb-* (new Bot + add repo)
       P:903–915  .grp-panel / .grp-x / .grp-inp / .grp-row / .grp-link / .grp-mrow / .grp-frow
       P:748–753  .app.side-hidden chat grid + code page
       P:890–891  .rkb-panel opacity transition
       P:949, :994  .toast
       P:988–994  @keyframes popIn / fadeIn / slideUp
     壳里的显隐仍由属性与 `hidden` 决定（T8）；本段只加**新面**（拖拽态、菜单、四个弹窗、右栏、
     toast），不改 U01a 已冻结的左栏规则。
     ===================================================================== */
  :root {
    /* 原型自己只在侧栏里用这两个值（P:857 一带的 --bg-muted / --bg-emphasis）；
       本页两套主题共用同一对语义名，颜色仍全部来自上面的 token 表。 */
    --bg-muted: var(--field-alt);
    --bg-emphasis: var(--field);
    --rk-secondary: var(--field);
    --rk-border: var(--line);
    --rk-fg: var(--text);
    --rk-muted-fg: var(--muted);
    --rk-faint: var(--muted);
  }
  /* 原型在 `P:44` 有全局 `*{box-sizing:border-box}`；本页没有那套全局 reset（U01a 的既有
     规则按 content-box 写死了宽度语义），所以本段把 U01b 的新面单独对齐到 border-box——
     否则 `width:270px` 的菜单会量成 288px、`width:460px` 的弹窗会量成 462px（与原型的
     几何断言差一个 padding+border）。 */
  .newmenu, .newmenu *, .modal, .modal *, .toast, .rkb-panel, .rkb-chat,
  .repo-layout, .repo-layout * { box-sizing: border-box; }
  /* ---- 拖拽（P:981–984，逐值） ---- */
  .cbot, .cgroup, .crepo { cursor: grab; }
  .cbot.dragging, .cgroup.dragging, .crepo.dragging { opacity: .4; }
  /* U01b-S08：原型只有 `cursor:grab`；拖动中的 `grabbing` 是本刀**有意补充**的一条
     （用户在拖动时需要"我正抓着它"的反馈），规格 §1 已登记。 */
  .cbot.dragging, .cgroup.dragging, .crepo.dragging, .folder-h.drag-source { cursor: grabbing; }
  .folder-body.drop-hover, .crail-list.drop-hover {
    background: var(--bg-muted); border-radius: 10px;
  }
  .bot-folder.drop-hover .folder-h { background: var(--bg-muted); }
  /* 落点被拒绝时（跨类型 / 没有真实帧可写）先闪一下再复原：用户要看见"没成"，而不是静默 */
  .cbot.drop-rejected, .cgroup.drop-rejected, .crepo.drop-rejected {
    animation: dropReject .28s ease both;
  }
  @keyframes dropReject {
    from { transform: translateX(0); }
    30% { transform: translateX(-3px); }
    60% { transform: translateX(3px); }
    to { transform: translateX(0); }
  }
  /* ---- `+` 菜单（P:931–935 / :993 / :1004） ---- */
  .rail-brand .spacer { flex: 1; }
  .crail-ibtn { width: 32px; height: 32px; border-radius: 50%; display: grid; place-items: center;
    background: transparent; color: var(--muted); flex: none; border: none; cursor: pointer;
    font: inherit; transition: background .14s ease, color .14s ease, transform .14s ease; }
  .crail-ibtn:hover { background: var(--field); color: var(--text); }
  .crail-ibtn:active { transform: scale(.92); }
  .newmenu { position: absolute; left: 8px; top: 52px; width: 270px; z-index: 30;
    background: var(--bg); border: 1px solid var(--line); border-radius: 14px;
    box-shadow: 0 16px 40px rgb(0 0 0 / 22%); padding: 8px;
    animation: popIn .16s cubic-bezier(.2,.8,.2,1) both; transform-origin: top left; }
  .newmenu[hidden] { display: none; }
  .newmenu-search { width: 100%; box-sizing: border-box; height: 32px; border-radius: 9px;
    border: 1px solid var(--line); background: var(--field); color: var(--text);
    padding: 0 10px; font: inherit; font-size: 12.5px; outline: none; margin-bottom: 6px; }
  .newmenu-search:focus { border-color: var(--input); }
  .newmenu-item { display: flex; align-items: center; gap: 10px; width: 100%; text-align: left;
    padding: 9px 10px; border-radius: 9px; font: inherit; font-size: 13.5px; color: var(--text);
    background: none; border: none; cursor: pointer; transition: background .12s ease; }
  .newmenu-item:hover:not(:disabled) { background: var(--field); }
  .newmenu-item .mi { width: 18px; text-align: center; color: var(--muted); font-size: 14px;
    flex: none; }
  .newmenu-item.on { background: var(--field); }
  /* Q12：`导入智能体` 是**禁用条目 + M5 标签**，不是"点了弹一句占位 toast"（D29 禁止占位话术）。 */
  .newmenu-item:disabled { opacity: .55; cursor: not-allowed; }
  .newmenu-item .m5 { margin-left: auto; padding: 0 6px; font-size: 10px; line-height: 16px;
    color: var(--muted); border: 1px solid var(--line); border-radius: 999px; }
  .newmenu-empty { margin: 4px 6px 6px; font-size: 12px; color: var(--muted); }
  .newmenu-empty[hidden] { display: none; }
  /* ---- 居中弹窗（P:717–726 / :991–992 / :903–915 / :772–795） ---- */
  .modal { position: fixed; inset: 0; z-index: 60; display: grid; place-items: center; }
  .modal[hidden] { display: none; }
  .modal-mask { position: absolute; inset: 0; background: rgb(0 0 0 / 50%);
    animation: fadeIn .18s ease both; }
  .modal-panel { position: relative; width: 540px; max-width: calc(100vw - 32px);
    max-height: calc(100vh - 80px); overflow: auto; background: var(--bg);
    border: 1px solid var(--line); border-radius: 20px;
    box-shadow: 0 24px 60px rgb(0 0 0 / 35%);
    animation: popIn .2s cubic-bezier(.2,.8,.2,1) both; }
  /* Q5：原型关窗是瞬时移除；这里补 ~140ms 的淡出 + 缩小（规格 §2 D5）。 */
  .modal.closing .modal-panel { animation: popOut .14s cubic-bezier(.2,.8,.2,1) both; }
  .modal.closing .modal-mask { animation: fadeOut .14s ease both; }
  .modal-h { display: flex; align-items: center; gap: 8px; padding: 16px 20px 12px;
    font-size: 15px; font-weight: 600; }
  .modal-x { margin-left: auto; width: 28px; height: 28px; border-radius: 999px;
    display: grid; place-items: center; color: var(--muted); font-size: 13px; background: none;
    border: none; cursor: pointer; font: inherit; }
  .modal-x:hover { background: var(--field); color: var(--text); }
  .modal-b { padding: 2px 20px 20px; }
  /* 群聊 / 分组弹窗（.grp-*） */
  .grp-panel { width: 460px; max-width: calc(100vw - 32px);
    max-height: calc(100vh - 80px); overflow: auto; }
  .grp-mhead { display: flex; align-items: center; padding: 16px 18px 8px;
    font-size: 14.5px; font-weight: 600; }
  .grp-mbody { padding: 4px 18px 14px; }
  .grp-mfoot { display: flex; justify-content: flex-end; gap: 8px; padding: 12px 18px;
    border-top: 1px solid var(--line); }
  .grp-x { margin-left: auto; width: 26px; height: 26px; border-radius: 999px;
    display: grid; place-items: center; color: var(--muted); font-size: 12px; background: none;
    border: none; cursor: pointer; font: inherit; }
  .grp-x:hover { background: var(--field); color: var(--text); }
  .grp-l { font-size: 12px; color: var(--muted); margin: 4px 0 6px; }
  .grp-inp { width: 100%; box-sizing: border-box; height: 34px; border-radius: 10px;
    border: 1px solid var(--line); background: var(--field); color: var(--text);
    padding: 0 12px; font: inherit; font-size: 13px; outline: none; margin-bottom: 12px; }
  .grp-inp:focus { border-color: var(--input); }
  .grp-row { display: flex; align-items: center; margin: 0 0 8px; }
  .grp-row .grp-l { margin: 0; }
  .grp-link { margin-left: auto; font-size: 11.5px; color: var(--muted); background: none;
    border: none; cursor: pointer; font: inherit; padding: 0; }
  .grp-link:hover, .grp-link.on { color: var(--text); }
  .grp-hint { font-size: 11px; color: var(--muted); margin: 6px 0 8px; }
  .grp-members { display: flex; flex-direction: column; gap: 2px; }
  .grp-mrow { display: flex; align-items: center; gap: 9px; padding: 7px 8px;
    border-radius: 10px; font-size: 13px; transition: background .12s ease; }
  .grp-mrow:hover { background: var(--field); }
  .grp-mrow .nm { flex: 1; }
  .grp-mrow input { width: 15px; height: 15px; accent-color: var(--text); }
  .grp-frow { display: flex; align-items: center; gap: 8px; padding: 7px 8px; border-radius: 9px;
    font-size: 12px; color: var(--muted); margin-top: 6px; background: var(--field);
    transition: background .12s ease; }
  .grp-frow input { accent-color: var(--text); }
  .grp-frow .cnt { margin-left: auto; font-size: 10.5px; color: var(--muted); }
  .grp-mrow[hidden], .grp-frow[hidden] { display: none; }
  .rkb-pillbtn { height: 28px; padding: 0 12px; border-radius: 999px;
    border: 1px solid var(--line); color: var(--text); font-size: 12px; line-height: 16px;
    display: inline-flex; align-items: center; gap: 6px; white-space: nowrap; background: none;
    cursor: pointer; font-family: inherit; }
  .rkb-pillbtn:hover:not(:disabled) { background: var(--field); }
  .rkb-pillbtn.primary { background: var(--text); color: var(--bg); border-color: transparent;
    font-weight: 500; }
  .rkb-pillbtn:disabled { opacity: .45; cursor: not-allowed; }
  /* 新建 Bot / 添加仓库弹窗（.nb-*） */
  .nb-panel { width: 460px; max-width: calc(100vw - 32px);
    max-height: calc(100vh - 80px); overflow: auto; }
  .nb-h { position: relative; text-align: center; font-size: 15px; font-weight: 600;
    padding: 18px 20px 4px; }
  .nb-h .modal-x { position: absolute; right: 14px; top: 12px; margin-left: 0; }
  .nb-hint { margin: 6px 0 0; font-size: 11.5px; line-height: 1.45; color: var(--muted);
    align-self: stretch; width: 100%; box-sizing: border-box; }
  .nb-hint[data-error="true"] { color: var(--danger, #c0392b); }
  .nb-body { padding: 0 26px; display: flex; flex-direction: column; align-items: center; }
  /* U15：`.nb-body` 是 `align-items:center`（标签居中是有意的），输入框靠 `.grp-inp{width:100%}`
     撑满，而 `.grp-members` 没有宽度就缩成内容宽并居中——于是选人块比输入框窄一大截。
     这几个**块级**子元素显式拉满；`.grp-l` 这种标签保持居中不动。 */
  .nb-body > .grp-members,
  .nb-body > .grp-hint,
  .nb-body > .grp-row,
  .nb-body > .modal-error { align-self: stretch; width: 100%; box-sizing: border-box; }
  /* 浏览按钮：贴在路径输入框右侧，视觉上仍是同一个输入（原型没有这个控件，按 U15 D1 新增）。 */
  .nb-pathrow { display: flex; gap: 8px; align-self: stretch; width: 100%; box-sizing: border-box; }
  .nb-pathrow > .grp-inp { flex: 1 1 auto; min-width: 0; }
  .nb-pathrow > .nb-browse { flex: 0 0 auto; height: 34px; padding: 0 12px; border-radius: 10px;
    border: 1px solid var(--line); background: var(--field); color: var(--text); font: inherit;
    font-size: 12.5px; cursor: pointer; transition: background .12s ease; }
  .nb-pathrow > .nb-browse:hover { background: var(--hover); }
  .nb-detect { align-self: stretch; width: 100%; box-sizing: border-box; margin: 6px 0 0;
    font-size: 11.5px; color: var(--muted); min-height: 15px; }
  .nb-detect[data-state="ok"] { color: var(--muted); }
  .nb-detect[data-state="bad"] { color: var(--danger, #c0392b); }
  .nb-avwrap { height: 100px; display: grid; place-items: center; margin: 4px 0 12px; }
  .nb-av { width: 76px; height: 76px; gap: 9px; }
  .nb-av .e { width: 6px; height: 10px; }
  .nb-name { width: 100%; box-sizing: border-box; height: 40px; border-radius: 999px;
    border: 1px solid var(--line); background: var(--bg); padding: 0 16px; font: inherit;
    font-size: 13px; text-align: center; outline: none; color: var(--text); }
  .nb-name:focus { border-color: var(--link); box-shadow: 0 0 0 3px rgb(77 155 255 / 18%); }
  .nb-shapes { display: grid; grid-template-columns: repeat(8, 1fr); gap: 8px; width: 100%;
    margin: 16px 0 10px; --nb-color: #3ec5a8; }
  .nb-shape { height: 40px; border-radius: 10px; display: grid; place-items: center;
    border: 1px solid transparent; background: none; cursor: pointer; }
  .nb-shape:hover { background: var(--field); }
  .nb-shape.on { border-color: var(--text); }
  .nb-shape .mini { width: 22px; height: 22px; display: flex; align-items: center;
    justify-content: center; gap: 3px; background: var(--nb-color); }
  .nb-shape .mini i { width: 2.5px; height: 4px; border-radius: 999px; background: #101014; }
  .nb-colors { display: flex; gap: 9px; justify-content: center; flex-wrap: wrap;
    margin: 2px 0 4px; }
  .nb-color { width: 24px; height: 24px; border-radius: 50%; border: 0; cursor: pointer; }
  .nb-color.on { box-shadow: 0 0 0 2px var(--bg), 0 0 0 4px var(--text); }
  .nb-perm { display: flex; align-items: center; gap: 10px; width: 100%; font-size: 12px;
    color: var(--muted); margin-top: 10px; }
  .nb-perm span { flex: none; }
  /* D09：两个预设的一行「展开成什么」。文字来自 bot.presets 的 hint，页面不写死。 */
  .nb-perm-hint { margin: 6px 0 0; font-size: 11.5px; line-height: 16px;
    color: var(--muted); text-align: center; }
  .nb-perm-hint[data-error="true"] { color: var(--danger-text); }
  /* D09：角色徽标（左栏行与 Bot 详情）。文字是 role id，用户的原话就是 manager/worker。 */
  .role-badge { display: inline-block; margin-right: 6px; padding: 0 5px; border-radius: 999px;
    font-size: 10.5px; line-height: 15px; background: var(--field); color: var(--muted);
    border: 1px solid var(--line); vertical-align: 1px; }
  .nb-select { flex: 1; height: 30px; border-radius: 9px; border: 1px solid var(--input);
    background: var(--bg); color: var(--text); font: inherit; font-size: 12px; padding: 0 8px; }
  .nb-foot { display: flex; justify-content: flex-end; gap: 8px; padding: 14px 20px 16px;
    border-top: 1px solid var(--line); margin-top: 14px; }
  /* 头像形状：原型 P:797–805 的 10 个 blob（数据，不是主题色） */
  .sh1 { border-radius: 54% 46% 48% 52% / 50% 56% 44% 50%; }
  .sh2 { border-radius: 50%; }
  .sh3 { border-radius: 38%; }
  .sh4 { border-radius: 60% 40% 55% 45% / 45% 60% 40% 55%; }
  .sh5 { border-radius: 42% 58% 62% 38% / 55% 45% 55% 45%; }
  .sh6 { border-radius: 30% 70% 70% 30% / 30% 30% 70% 70%; }
  .sh7 { border-radius: 50% 50% 50% 50% / 60% 40% 60% 40%; }
  .sh8 { border-radius: 70% 30% 50% 50% / 30% 30% 70% 70%; }
  .sh9 { border-radius: 45% 55% 40% 60% / 55% 45% 55% 45%; }
  .sh10 { border-radius: 35% 65% 65% 35% / 65% 35% 65% 35%; }
  /* 弹窗内的错误条（错误文案仍来自 ERROR_TEXT / 各弹窗自己的兜底，不贴服务端 message） */
  .modal-error { margin: 8px 0 0; padding: 7px 10px; font-size: 12px; color: var(--danger-text);
    background: rgb(248 81 73 / 12%); border: 1px solid rgb(248 81 73 / 45%);
    border-radius: 8px; }
  .modal-error[hidden] { display: none; }
  /* ---- 右栏收起 / 展开（P:748–753 / :890–891） ---- */
  #rail { position: relative; }   /* `#newmenu` 的绝对定位基准 = 原型 `.crail{position:relative}` */
  #view-bot .rkb { display: grid; grid-template-columns: minmax(0, 1fr) 344px;
    transition: grid-template-columns .22s cubic-bezier(.2,.8,.2,1); }
  body.side-hidden #view-bot .rkb { grid-template-columns: minmax(0, 1fr) 0px; }
  .rkb-panel { min-width: 0; overflow: hidden; border-left: 1px solid var(--line);
    background: var(--bg); transition: opacity .16s ease; }
  body.side-hidden #view-bot .rkb-panel { opacity: 0; pointer-events: none;
    border-left-color: transparent; }
  #pg-code .repo-layout { display: grid; grid-template-columns: minmax(0, 1fr) 296px;
    gap: 24px; }
  #pg-code .bar2 .side-toggle { margin-left: 8px; }
  body.side-hidden #pg-code .repo-layout { grid-template-columns: minmax(0, 1fr); }
  body.side-hidden #pg-code .repo-layout > .side { display: none; }
  /* 切换按钮：原型那条指向 id `side-toggle` 的规则（P:755）是死规则（元素带的是 class），
     本页**不抄**（U01b-S35）；过渡挂在类上，
     与 `.chat-float` 的按下缩放（P:999–1000）一起。 */
  /* U01c：原型 `.chat-float`（P:999）给的过渡是 150ms 三连；本页原来把 color/background
     写成 .12s（那是 `.rkb-icobtn` 的值），于是按下缩放与变色不同步。逐值改回原型的 150ms
     （U01a-S29 量的就是这条）。 */
  .side-toggle { transition: color .15s ease, background .15s ease, transform .15s ease; }
  .side-toggle.on { background: var(--field); color: var(--text); }
  .side-toggle:active { transform: scale(.94); }
  .chat-float { position: absolute; top: 12px; right: 14px; z-index: 3; background: var(--bg);
    border: 1px solid var(--line); border-radius: 50%; }
  .rkb-chat { position: relative; min-width: 0; }
  /* ---- toast（P:949 / :994） ---- */
  .toast { position: fixed; left: 50%; bottom: 36px; transform: translateX(-50%);
    background: var(--text); color: var(--bg); font-size: 12.5px; padding: 8px 16px;
    border-radius: 999px; z-index: 100; box-shadow: 0 10px 30px rgb(0 0 0 / 20%);
    animation: toastIn .2s ease both; max-width: calc(100vw - 40px); }
  /* 原型的 `.toast{transform:translateX(-50%)}` 与 `animation:slideUp … both` 互相打架：
     keyframes 的 `transform:none` 会覆盖居中位移，动画结束后 toast 的左边缘停在视口中线。
     这里用只给 toast 用的 `toastIn`（保留 slideUp 的等时长/等缓动，把 -50% 写进每一帧），
     视觉语言不变、居中真的成立；偏差记在规格 §2 D7 与 checklist U01b-S36 的注里。 */
  /* ---- 共享关键帧（P:988–990） ---- */
  @keyframes popIn {
    from { opacity: 0; transform: translateY(8px) scale(.985); }
    to { opacity: 1; transform: none; }
  }
  @keyframes popOut {
    from { opacity: 1; transform: none; }
    to { opacity: 0; transform: translateY(8px) scale(.985); }
  }
  @keyframes fadeIn { from { opacity: 0; } to { opacity: 1; } }
  @keyframes fadeOut { from { opacity: 1; } to { opacity: 0; } }
  @keyframes slideUp {
    from { opacity: 0; transform: translateY(10px); }
    to { opacity: 1; transform: none; }
  }
  @keyframes toastIn {
    from { opacity: 0; transform: translate(-50%, 10px); }
    to { opacity: 1; transform: translate(-50%, 0); }
  }
  /* 原型 :1008 的全局关动画：折叠/过渡在 reduced-motion 下逐条关掉（D4 的最后一行）。 */
  @media (prefers-reduced-motion: reduce) {
    *, *::before, *::after { animation-duration: .01ms !important;
      animation-iteration-count: 1 !important; transition-duration: .01ms !important; }
  }
  /* =====================================================================
     U02 · 会话表面（Bot / 群聊 / 仓库 Bots tab）。逐值抄原型：
       P:497, P:890        .rkb 网格（对话列 + 右栏 344px）
       P:541–549           .rkb-thread / .rkb-day / .rkb-msg / .rkb-bname / .rkb-bubble
       P:551–568           .rkb-act（工具卡）/ .rkb-diff（差异卡）
       P:569–576           .rkb-approval（审批/提交卡）+ .rkb-tag
       P:760–767           .rkb-pill / .rkb-plus / .rkb-input / .rkb-send
       P:946–960           .rkb-tabs / .rkb-tab / .rkb-pane / .rkb-card / .rkb-kv / .rkb-btnrow
       P:896–901, :902      .grp-thread / .grp-headpill / .grp-info / .grp-kv
       P:952–955           #pg-bots / .repo-chat / .repo-chat-top
       P:988–997           .chat-pill / .grp-headpill 的 popIn .22s
     颜色一律走本页已有的语义 token；原型那套 `--rk-*` 名字在这里是**别名**
     （见规格 §7 D-i：本页从 S3 起就是自己的 token 表，不引第二套调色板）。
     ===================================================================== */
  :root {
    --rk-card: var(--field);
    --rk-card-2: var(--field-alt);
    --rk-chat-user: var(--field);
    --rk-chat-user-fg: var(--text);
    --rk-primary: var(--text);
    --rk-primary-fg: var(--bg);
    --rk-success: var(--ok);
    --rk-warning: var(--warn);
    --rk-destructive: var(--danger);
    --rk-link: var(--link);
    --rk-working: var(--ok);
    --rk-eye: #101014;
    --rk-mono: var(--mono);
  }
  .rkb, .rkb * { box-sizing: border-box; }
  .rkb-thread, .grp-thread, .rkb-composer, .repo-chat, .rkb-bubble,
  .rkb-text, .rkb-bubble code, .rkb-text code, .rkb-act, .rkb-diff, .rkb-approval,
  .rkb-pill, .rkb-input, .grp-shell, .grp-info, .rkb-jump { box-sizing: border-box; }
  /* 原型有全局 `*{box-sizing:border-box}`（P:44），本页没有（U01a 的既有规则按 content-box
     写死了宽度语义）。U02 新增的三块面（群聊 / 仓库 Bots / 右栏）单独对齐到 border-box，
     否则 `width:22px` 的头像量出来是 26px（22 + 2×2 边框），与原型差一圈。 */
  .grp-shell, .grp-shell *, .repo-chat, .repo-chat *, .rkb-panel, .rkb-panel * {
    box-sizing: border-box;
  }
  /* ---- 对话列 ---- */
  #view-bot .rkb { flex: 1; min-height: 0; overflow: hidden; }
  .rkb-thread { flex: 1; min-height: 0; overflow: auto; padding: 20px 26px 8px;
    position: relative; }
  .rkb-day { font-size: 11px; line-height: 16px; color: var(--rk-faint);
    text-align: center; margin: 2px 0 18px; }
  .rkb-msg { display: flex; flex-direction: column; align-items: flex-start;
    max-width: 620px; margin: 0 0 18px; }
  .rkb-msg.user { align-items: flex-end; margin-left: auto; }
  .rkb-bname { font-size: 12px; line-height: 16px; font-weight: 600; margin-bottom: 5px; }
  /* U08-S03：墓碑作者行的 `已删除` 标签（中性色，不抢身份色）。 */
  .rkb-bname .gone { margin-left: 6px; padding: 0 5px; font-size: 10px; font-weight: 600;
    border-radius: 999px; border: 1px solid var(--line-strong); color: var(--rk-muted-fg);
    vertical-align: 1px; }
  /* U08-S06：墓碑页的只读横幅（历史可读，动作都带原因）。 */
  .rkb-tombstone { margin: 0 0 8px; padding: 7px 12px; font-size: 12px; line-height: 16px;
    color: var(--rk-warning); background: var(--rk-secondary); border-radius: 10px;
    border: 1px solid var(--line-strong); }
  .rkb-tombstone[hidden] { display: none; }
  .rkb-bname[data-state="deleted"] { cursor: pointer; color: var(--rk-muted-fg); }
  .rkb-bname[data-state="deleted"]:hover, .rkb-bname[data-state="deleted"]:focus {
    text-decoration: underline; outline: none; }
  .rkb-bubble { background: var(--rk-chat-user); color: var(--rk-chat-user-fg);
    padding: 10px 14px; border-radius: 16px; font-size: 14px; line-height: 20px;
    white-space: pre-wrap; overflow-wrap: anywhere; }
  .rkb-text { font-size: 14px; line-height: 21px; color: var(--rk-fg);
    white-space: pre-wrap; overflow-wrap: anywhere; max-width: 100%; }
  .rkb-text code, .rkb-bubble code { font-family: var(--rk-mono); font-size: 12.5px;
    background: var(--rk-secondary); padding: 1px 5px; border-radius: 5px; }
  /* U17：Bot 的话按 Markdown 渲染时，块级元素要落在这套聊天排版里（README 那套是 16px 正文，
     直接套过来会让气泡里的字比用户的气泡大一圈）。`.rkb-text[data-md]` 只由
     `renderChatMarkdown` 写，所以用户的消息永远不会走这些规则。 */
  .rkb-text[data-md] { white-space: normal; }
  .rkb-text[data-md] > *:first-child { margin-top: 0; }
  .rkb-text[data-md] > *:last-child { margin-bottom: 0; }
  .rkb-text[data-md] p { margin: 0 0 8px; }
  .rkb-text[data-md] h1, .rkb-text[data-md] h2, .rkb-text[data-md] h3,
  .rkb-text[data-md] h4 { margin: 12px 0 6px; font-size: 14.5px; line-height: 21px;
    font-weight: 600; letter-spacing: -0.01em; }
  .rkb-text[data-md] ul, .rkb-text[data-md] ol { margin: 0 0 8px; padding-left: 20px; }
  .rkb-text[data-md] li { margin: 2px 0; }
  .rkb-text[data-md] li > p { margin: 0; }
  .rkb-text[data-md] strong { font-weight: 600; }
  .rkb-text[data-md] blockquote { margin: 0 0 8px; padding: 0 0 0 10px;
    border-left: 2px solid var(--rk-border); color: var(--rk-muted-fg); }
  .rkb-text[data-md] pre { margin: 0 0 8px; padding: 8px 10px; border-radius: 8px;
    background: var(--rk-secondary); overflow-x: auto; }
  .rkb-text[data-md] pre code { background: none; padding: 0; }
  .rkb-text[data-md] a { color: var(--link); text-decoration: none; }
  .rkb-text[data-md] hr { border: 0; border-top: 1px solid var(--rk-border); margin: 10px 0; }
  .rkb-sys { font-size: 11px; line-height: 16px; color: var(--rk-faint);
    background: var(--rk-secondary); border-radius: 999px; padding: 3px 10px;
    margin: 0 auto 18px; display: block; width: max-content; max-width: 82%;
    text-align: center; overflow-wrap: anywhere; }
  .rkb-sys.err { color: var(--danger-text); background: rgb(248 81 73 / 12%); }
  /* ---- 工具活动卡（P:551–560） ---- */
  .rkb-act { border: 1px solid var(--rk-border); background: var(--rk-card);
    border-radius: 12px; max-width: 620px; margin: 0 0 16px; overflow: hidden; }
  .rkb-act-h { display: flex; align-items: center; gap: 8px; padding: 9px 12px;
    font-size: 12px; line-height: 16px; color: var(--rk-muted-fg);
    border-bottom: 1px solid var(--rk-border); }
  .rkb-act-h .sp { margin-left: auto; color: var(--rk-faint); font-size: 11px; }
  .rkb-act-row { display: flex; align-items: center; gap: 10px; padding: 8px 12px;
    font-size: 13px; line-height: 18px; }
  .rkb-act-row + .rkb-act-row { border-top: 1px solid var(--rk-border); }
  .rkb-act-row .ic { color: var(--rk-muted-fg); flex: none; }
  .rkb-act-row code { font-family: var(--rk-mono); font-size: 12px;
    overflow: hidden; text-overflow: ellipsis; white-space: nowrap; }
  .rkb-act-row .res { margin-left: auto; font-size: 11.5px; color: var(--rk-success);
    flex: none; }
  .rkb-act-row .res.run { color: var(--rk-working); }
  .rkb-act-row .res.err { color: var(--rk-destructive); }
  /* ---- 差异卡（P:561–568） ---- */
  .rkb-diff { border: 1px solid var(--rk-border); background: var(--rk-card);
    border-radius: 12px; max-width: 620px; margin: 0 0 16px; overflow: hidden; }
  .rkb-diff-h { display: flex; align-items: center; gap: 8px; padding: 9px 12px;
    font-size: 12px; line-height: 16px; color: var(--rk-muted-fg);
    border-bottom: 1px solid var(--rk-border); }
  .rkb-diff-h .stat { margin-left: auto; font-family: var(--rk-mono); font-size: 11.5px; }
  .rkb-diff pre { margin: 0; padding: 10px 0; font-family: var(--rk-mono);
    font-size: 12px; line-height: 19px; overflow: auto; max-height: 260px; }
  .rkb-diff .l { padding: 0 12px; white-space: pre; display: block; }
  .rkb-diff .hunk { color: var(--rk-link); }
  .rkb-diff .add { background: rgb(0 186 105 / 14%); }
  .rkb-diff .del { background: rgb(248 81 73 / 12%); }
  /* ---- 审批 / 提交卡（P:569–576） ---- */
  .rkb-approval { border: 1px solid var(--rk-border); background: var(--rk-card);
    border-radius: 16px; max-width: 620px; padding: 14px 16px; margin: 0 0 18px; }
  .rkb-approval .top { display: flex; align-items: center; gap: 8px; font-size: 12px;
    line-height: 16px; color: var(--rk-muted-fg); margin-bottom: 6px; flex-wrap: wrap; }
  .rkb-tag { font-size: 11px; line-height: 16px; padding: 1px 8px; border-radius: 999px;
    border: 1px solid currentColor; }
  .rkb-tag.wait { color: var(--rk-warning); }
  .rkb-tag.ok { color: var(--rk-success); }
  .rkb-tag.mut { color: var(--rk-muted-fg); }
  .rkb-approval .title { font-size: 15px; line-height: 22px; font-weight: 600;
    margin-bottom: 4px; }
  .rkb-approval .meta { font-size: 12.5px; line-height: 18px; color: var(--rk-muted-fg);
    overflow-wrap: anywhere; }
  .rkb-approval .acts { display: flex; gap: 8px; margin-top: 12px; }
  .rkb-approval .spacer { flex: 1; }
  .rkb-approval.settled { opacity: .72; }
  /* ---- 输入条（P:760–767） ---- */
  .rkb-composer { flex: none; display: flex; align-items: flex-end; padding: 12px 20px 16px; }
  .rkb-pill { display: flex; align-items: center; gap: 8px; width: 100%;
    min-height: 48px; padding: 5px 6px 5px 8px; background: var(--rk-card);
    border: 1px solid var(--rk-border); border-radius: 999px; }
  .rkb-pill:focus-within { border-color: var(--input); }
  .rkb-plus { width: 34px; height: 34px; border-radius: 50%; border: 0;
    background: transparent; display: grid; place-items: center;
    color: var(--rk-muted-fg); flex: none; cursor: pointer; }
  .rkb-plus:hover:not(:disabled) { background: var(--rk-secondary); color: var(--rk-fg); }
  .rkb-plus:disabled { opacity: .55; cursor: not-allowed; }
  .rkb-input { flex: 1; min-width: 0; height: 36px; max-height: 132px; padding: 7px 4px;
    border: 0; background: transparent; color: var(--rk-fg); font: inherit;
    font-size: 14px; line-height: 21px; outline: none; resize: none;
    overflow-y: hidden; }
  .rkb-input::placeholder { color: var(--rk-faint); }
  .rkb-input:disabled { opacity: .6; cursor: not-allowed; }
  .rkb-send { width: 36px; height: 36px; border-radius: 50%; background: var(--rk-primary);
    color: var(--rk-primary-fg); flex: none; display: grid; place-items: center;
    border: 0; cursor: pointer; transition: transform .12s ease, background .12s ease; }
  .rkb-send:active:not(:disabled) { transform: scale(.94); }
  .rkb-send:disabled { opacity: .35; cursor: default; }
  .rkb-send svg { display: block; }
  .rkb-send svg[hidden] { display: none; }
  .rkb-send.stop { background: var(--rk-destructive); color: var(--bg); }
  /* ---- 会话头部胶囊（P:941–945 / :996） ---- */
  .chat-pill { display: flex; align-items: center; gap: 8px; width: max-content;
    max-width: 82%; margin: 2px auto 18px; padding: 5px 14px; border-radius: 999px;
    background: var(--rk-card); border: 1px solid var(--rk-border); font-size: 13px;
    font-weight: 500; animation: popIn .22s cubic-bezier(.2,.8,.2,1) both; }
  .chat-pill .rkb-av { width: 22px; height: 22px; gap: 3px; }
  .chat-pill .rkb-av .e { width: 2.5px; height: 4px; }
  .chat-pill .nm { color: var(--rk-fg); }
  .chat-pill .st { font-size: 11px; color: var(--rk-working); font-weight: 500; }
  .chat-pill .st[data-state="wait"] { color: var(--rk-warning); }
  .chat-pill .st[data-state="idle"] { color: var(--rk-faint); }
  .chat-pill .st[data-state="stopped"] { color: var(--rk-muted-fg); }
  .chat-pill .st[data-state="failed"] { color: var(--rk-destructive); }
  /* ---- 群聊头部胶囊（P:897–901 / :997） ---- */
  .grp-thread { flex: 1; min-height: 0; overflow: auto; padding: 22px 26px 10px;
    position: relative; }
  .grp-headpill { display: flex; align-items: center; gap: 9px; width: max-content;
    max-width: 80%; margin: 0 auto 20px; padding: 5px 14px; border-radius: 999px;
    background: var(--rk-card); border: 1px solid var(--rk-border); font-size: 13px;
    font-weight: 500; animation: popIn .22s cubic-bezier(.2,.8,.2,1) both; }
  .grp-headpill .gav { position: relative; width: 34px; height: 26px; flex: none; }
  .grp-headpill .gav .rkb-av { position: absolute; width: 22px; height: 22px;
    border: 2px solid var(--rk-card); border-radius: 7px; }
  .grp-headpill .gav .rkb-av:first-child { left: 0; top: 0; }
  .grp-headpill .gav .rkb-av:last-child { left: 12px; top: 6px; }
  .grp-headpill .rp-sub { font-size: 11px; color: var(--rk-muted-fg); font-weight: 400; }
  /* ---- 群聊 / 仓库的信息栏（P:902） ---- */
  #view-group .grp-shell { display: grid; grid-template-columns: minmax(0, 1fr) 300px;
    flex: 1; min-height: 0; transition: grid-template-columns .22s cubic-bezier(.2,.8,.2,1); }
  body.side-hidden #view-group .grp-shell { grid-template-columns: minmax(0, 1fr) 0px; }
  .grp-info { display: flex; flex-direction: column; min-height: 0; min-width: 0;
    overflow: hidden; border-left: 1px solid var(--rk-border); background: var(--panel);
    transition: opacity .16s ease; }
  body.side-hidden .grp-info { opacity: 0; pointer-events: none;
    border-left-color: transparent; }
  .grp-fhead { display: flex; align-items: center; gap: 8px; padding: 14px 16px;
    font-size: 13.5px; font-weight: 600; border-bottom: 1px solid var(--rk-border);
    flex: none; }
  .grp-fbody { flex: 1; overflow: auto; padding: 14px 16px; }
  .grp-kv { display: flex; justify-content: space-between; gap: 10px; font-size: 12.5px;
    padding: 7px 0; border-bottom: 1px solid var(--rk-border); }
  .grp-kv span { color: var(--rk-muted-fg); flex: none; }
  .grp-kv b { font-weight: 500; text-align: right; overflow-wrap: anywhere; }
  /* ---- 仓库 Bots tab（P:952–955） ---- */
  /* 群聊打开时，Bot 的右栏不在场（原型 P:2487–2504：`#grp-info` 取代 `.rkb-panel`）。两个视图
     本来互斥，但 `main-pane[data-view]` 切换时面板仍会被量到 —— 显式让它不参与布局。 */
  #main-pane:not([data-view="bot"]) #bot-panel { display: none; }
  #main-pane:not([data-view="bot"]) #bot-rkb { grid-template-columns: minmax(0, 1fr); }
  #view-repo[data-tab="bots"] .view-head { display: none; }
  #pg-bots { padding: 0; }
  .repo-chat { display: flex; flex-direction: column; flex: 1; min-height: 0; }
  .repo-chat-top { padding: 18px 26px 0; flex: none; }
  .repo-chat .grp-thread { flex: 1; overflow: auto; padding: 16px 26px 8px; }
  .repo-chat .rkb-composer { flex: none; }
  /* U04-S14：原型 `.repo-chat{height:calc(100vh - 92px)}`（P:953）假设了一个 v3 并不存在的
     92px chrome。本页用 flex 让聊天列填满 `#pg-bots` 的剩余高度，composer 落在视口底部——
     实测高度由 `u04_repo.mjs#U04-S14` 断言（协议同一条：不留一个算错的高度）。 */
  /* ---- 右栏（P:946–960） ---- */
  .rkb-tabs { display: flex; gap: 2px; padding: 10px 12px 0;
    border-bottom: 1px solid var(--rk-border); overflow-x: auto;
    scrollbar-width: none; flex: none; }
  .rkb-tabs::-webkit-scrollbar { display: none; }
  .rkb-tab { padding: 8px 8px 10px; font: inherit; font-size: 12px; line-height: 16px;
    color: var(--rk-muted-fg); background: none; border: 0;
    border-bottom: 2px solid transparent; white-space: nowrap; cursor: pointer; }
  .rkb-tab.on { color: var(--rk-fg); border-bottom-color: var(--rk-fg); font-weight: 500; }
  .rkb-pane { display: none; padding: 14px; overflow: auto; flex: 1; }
  .rkb-pane.on { display: block; }
  .rkb-card { border: 1px solid var(--rk-border); background: var(--rk-card);
    border-radius: 16px; margin-bottom: 12px; overflow: hidden; }
  .rkb-card-h { display: flex; align-items: center; gap: 8px; padding: 10px 12px;
    font-size: 12px; line-height: 16px; color: var(--rk-muted-fg); }
  .rkb-card-h .subc { margin-left: auto; color: var(--rk-faint); font-size: 11px; }
  .rkb-card-b { padding: 0 12px 12px; }
  .rkb-kv { display: flex; justify-content: space-between; gap: 10px; font-size: 12.5px;
    line-height: 18px; padding: 5px 0; }
  .rkb-kv .k { color: var(--rk-muted-fg); flex: none; }
  .rkb-kv .v { font-family: var(--rk-mono); font-size: 11.5px; text-align: right;
    word-break: break-all; }
  .rkb-btnrow { display: flex; gap: 8px; margin-top: 10px; }
  .rkb-empty { padding: 16px 12px; text-align: center; color: var(--rk-muted-fg);
    font-size: 11.5px; line-height: 1.7; }
  .rkb-empty .t2 { font-size: 12.5px; color: var(--rk-fg); font-weight: 500;
    margin-bottom: 3px; }
  .rkb-charter { font-family: var(--rk-mono); font-size: 11.5px; line-height: 17px;
    color: var(--rk-muted-fg); white-space: pre-wrap; max-height: 180px;
    overflow: auto; }
  .rkb-subrow { display: flex; align-items: center; gap: 8px; padding: 8px 0;
    border-top: 1px solid var(--rk-border); font-size: 12px; width: 100%;
    text-align: left; background: none; border-left: 0; border-right: 0;
    border-bottom: 0; color: var(--rk-fg); font-family: inherit; cursor: default; }
  .rkb-subrow .mid { min-width: 0; flex: 1; }
  .rkb-subrow .meta { color: var(--rk-muted-fg); font-size: 10.5px; margin-top: 2px; }
  /* ---- U02 新增：空态 / 跳到最新 / 截断标记 / 载入更早 ---- */
  .rkb-empty-thread { margin: 40px auto; max-width: 420px; text-align: center;
    color: var(--muted); font-size: 13px; line-height: 1.8; padding: 0 24px; }
  .rkb-empty-thread .t2 { font-size: 15px; color: var(--text); font-weight: 600;
    margin-bottom: 6px; }
  .rkb-empty-thread[hidden] { display: none; }
  .rkb-jump { position: absolute; left: 50%; bottom: 12px; transform: translateX(-50%);
    z-index: 4; }
  .rkb-jump[hidden] { display: none; }
  .rkb-jump button { display: inline-flex; align-items: center; gap: 6px;
    padding: 6px 14px; border-radius: 999px; border: 1px solid var(--rk-border);
    background: var(--rk-card); color: var(--rk-fg); font: inherit; font-size: 12px;
    cursor: pointer; box-shadow: 0 8px 24px rgb(0 0 0 / 22%); }
  .rkb-jump button:hover { background: var(--rk-secondary); }
  .rkb-more { display: block; margin: 0 auto 16px; padding: 5px 12px;
    border-radius: 999px; border: 1px solid var(--rk-border); background: none;
    color: var(--rk-muted-fg); font: inherit; font-size: 11.5px; cursor: pointer; }
  .rkb-more:hover { color: var(--rk-fg); }
  .rkb-trunc { margin-left: 8px; font-size: 11px; color: var(--rk-warning); flex: none; }
  .rkb-day + .rkb-day { display: none; }
  /* 屏幕阅读器可见、视觉隐藏：U01a 的分组/权限两段文字仍在 DOM 里（壳断言用它），
     但原型那颗胶囊只放头像 + 名字 + 状态（P:941–945）。 */
  .sr-only { position: absolute; width: 1px; height: 1px; padding: 0; margin: -1px;
    overflow: hidden; clip: rect(0 0 0 0); white-space: nowrap; border: 0; }
  /* 群聊/仓库输入条里的「这条消息会交给谁」（U02-S29）：不给它加高，放在胶囊左侧。 */
  .rkb-route { flex: none; font-size: 11px; line-height: 16px; color: var(--rk-muted-fg);
    padding: 0 6px 0 4px; max-width: 34%; overflow: hidden; text-overflow: ellipsis;
    white-space: nowrap; }
  .rkb-route:empty { display: none; }
  @media (prefers-reduced-motion: reduce) {
    .chat-pill, .grp-headpill { animation: none; }
  }
  /* ---- 内核工作台（S3–S18 的 12 个面板；由 U02–U07 吸收，见规格 D9） ---- */
  #workbench { flex: none; max-height: 38vh; min-height: 0; overflow: auto;
    border-top: 1px solid var(--line); background: var(--bg); }
  /* U02：选中会话/仓库后，主区就是那块界面（原型里没有 M3 控制台）。控制台只在「还没选」
     时留在下面，S3–S18 的浏览器脚本都跑在那个状态（D9 的过渡期约定），U09 收尾删掉。 */
  #main-pane:not([data-view="none"]) #workbench { display: none; }
  #workbench > main { padding: 18px 22px 24px; border: none; border-radius: 0;
    background: transparent; box-shadow: none; }

  /* =====================================================================
     U03 · 输入条的提及（规格 docs/design/issues/U03-mentions.md §2 D2–D9）。

     编码是**可见的纯名字 + 不可见的 `<postel-m-ULID>`**（doc 14 §2，冻结决策 D27）：
     marker 只在发出的正文里，页面上永远是名字（`.rkb-mchip` 的 `@` 是显示，不是字节）。
     视觉沿用原型已有的 pill/tag 语言（`.rkb-tag` P:569–576、`.newmenu` P:931–935），
     不另起一套 chip 系统（清单 §17 Q10）。
     ===================================================================== */
  /* 输入条变成一列：chip 行在上，胶囊在下。原型 P:760–767 的 padding 与胶囊几何不变。 */
  .rkb-composer { flex-direction: column; align-items: stretch; gap: 8px;
    position: relative; }
  .rkb-mentions { display: flex; flex-wrap: wrap; gap: 6px; }
  .rkb-mentions[hidden] { display: none; }
  /* 输入条里的提及 chip：头像 16×16 + 可见名字 + `×`（清单 U03-S02）。 */
  .rkb-mention { display: inline-flex; align-items: center; gap: 6px; height: 26px;
    padding: 0 4px 0 5px; border-radius: 999px; border: 1px solid var(--rk-border);
    background: var(--rk-card); font-size: 12px; line-height: 16px; color: var(--rk-fg);
    max-width: 220px; }
  .rkb-mention .rkb-av { width: 16px; height: 16px; gap: 2px; }
  .rkb-mention .rkb-av .e { width: 2px; height: 3px; }
  .rkb-mention .nm { overflow: hidden; text-overflow: ellipsis; white-space: nowrap; }
  .rkb-mention .x { width: 18px; height: 18px; border-radius: 50%; border: 0; flex: none;
    background: transparent; color: var(--rk-muted-fg); cursor: pointer; font: inherit;
    font-size: 13px; line-height: 1; display: grid; place-items: center; }
  .rkb-mention .x:hover { background: var(--rk-secondary); color: var(--rk-fg); }
  /* 候选面板（从输入条**向上**弹出）：`.newmenu` 的取值（P:931–935 / :993 / :1004）。 */
  .rkb-pick { position: absolute; left: 20px; bottom: calc(100% + 4px); width: 320px;
    max-width: calc(100% - 40px); max-height: 280px; overflow: auto; z-index: 40;
    background: var(--bg); border: 1px solid var(--line); border-radius: 14px;
    box-shadow: 0 16px 40px rgb(0 0 0 / 22%); padding: 8px;
    animation: popIn .16s cubic-bezier(.2,.8,.2,1) both; transform-origin: bottom left; }
  .rkb-pick[hidden] { display: none; }
  .rkb-pick-h { padding: 2px 8px 6px; font-size: 11px; line-height: 16px; color: var(--muted); }
  .rkb-pick-item { display: flex; align-items: center; gap: 10px; width: 100%; text-align: left;
    padding: 9px 10px; border-radius: 9px; font: inherit; font-size: 13.5px; color: var(--text);
    background: none; border: none; cursor: pointer; transition: background .12s ease; }
  .rkb-pick-item:hover:not(:disabled) { background: var(--field); }
  .rkb-pick-item.on { background: var(--field); }
  .rkb-pick-item:disabled { opacity: .55; cursor: not-allowed; }
  .rkb-pick-item .rkb-av { width: 18px; height: 18px; gap: 2px; flex: none; }
  .rkb-pick-item .rkb-av .e { width: 2px; height: 4px; }
  .rkb-pick-item .nm { overflow: hidden; text-overflow: ellipsis; white-space: nowrap; }
  .rkb-pick-item .why { margin-left: auto; font-size: 11px; line-height: 16px;
    color: var(--muted); flex: none; }
  .rkb-pick-empty { margin: 4px 6px 6px; font-size: 12px; color: var(--muted); }
  .rkb-pick-empty[hidden] { display: none; }
  /* =====================================================================
     U12 · 模型选择（对话框底行 + Bot 右侧设置面板；规格 U12 D2/D3/D4）。

     popover 复用 U03 那套「弹出面板」的语言（圆角 14px / 0 16px 40px 阴影 / popIn .16s），
     不另起一套选择器。**唯一的结构差别**：这里是 `position: fixed`（右栏 `.rkb-pane` 有
     overflow:auto，absolute 的弹层会被裁掉），并且列表按 provider 分组。
     ===================================================================== */
  /* 右栏的两行（`模型` / `推理等级`）：整行是按钮，右侧 `›` 与原型信息栏同形。 */
  .rkb-rowbtn { display: flex; align-items: center; gap: 10px; width: 100%; padding: 7px 4px;
    border: 0; border-top: 1px solid var(--rk-border); border-radius: 8px; background: none;
    color: var(--rk-fg); font: inherit; font-size: 12.5px; line-height: 18px;
    text-align: left; cursor: pointer; }
  .rkb-rowbtn:first-of-type { border-top: 0; }
  .rkb-rowbtn:hover:not(:disabled) { background: var(--rk-secondary); }
  .rkb-rowbtn:focus-visible { outline: 2px solid var(--link); outline-offset: -2px; }
  .rkb-rowbtn:disabled { opacity: .55; cursor: not-allowed; }
  .rkb-rowbtn .k { flex: none; color: var(--rk-muted-fg); }
  .rkb-rowbtn .v { flex: 1; min-width: 0; text-align: right; font-family: var(--rk-mono);
    font-size: 11.5px; overflow: hidden; text-overflow: ellipsis; white-space: nowrap; }
  .rkb-rowbtn .chev { flex: none; color: var(--rk-muted-fg); }
  .mp-panel-note { padding: 2px 0 0; font-size: 11px; line-height: 16px;
    color: var(--rk-muted-fg); }
  .mp-panel-add { margin-top: 4px; font-size: 11px; }
  .mp-panel-add[hidden] { display: none; }
  /* 面板本体：fixed（见上），宽度由 JS 量视口夹取。 */
  .mp-pop { position: fixed; z-index: 70; display: flex; flex-direction: column;
    max-height: 360px; padding: 8px; background: var(--bg); color: var(--text);
    border: 1px solid var(--line); border-radius: 14px;
    box-shadow: 0 16px 40px rgb(0 0 0 / 26%);
    animation: popIn .16s cubic-bezier(.2,.8,.2,1) both; }
  /* 与 U01b 的弹层同一条：没有全局 reset，所以本段自己的盒子显式 border-box，
     否则 JS 定的 `width:380px` 会量成 398px（贴到视口右边之外）。 */
  .mp-pop, .mp-pop * { box-sizing: border-box; }
  .mp-pop[hidden] { display: none; }
  .mp-search-row { display: flex; align-items: center; gap: 8px; flex: none;
    padding: 2px 6px 8px; border-bottom: 1px solid var(--line); }
  .mp-search-row[hidden] { display: none; }
  .mp-search-row svg { flex: none; color: var(--muted); }
  .mp-search { flex: 1; min-width: 0; height: 28px; border: 0; background: none;
    color: var(--text); font: inherit; font-size: 13px; outline: none; }
  .mp-search::placeholder { color: var(--muted); }
  .mp-list { flex: 1; min-height: 0; overflow: auto; padding: 4px 0; }
  .mp-list:focus { outline: none; }
  .mp-list:focus-visible { outline: 2px solid var(--link); outline-offset: -2px;
    border-radius: 8px; }
  .mp-group + .mp-group { margin-top: 4px; border-top: 1px solid var(--line); }
  .mp-group-h { display: flex; align-items: center; gap: 8px; padding: 8px 8px 4px;
    font-size: 11px; line-height: 16px; color: var(--muted); }
  .mp-group-h .chip { flex: none; padding: 0 6px; border-radius: 999px;
    border: 1px solid var(--line); font-size: 10px; line-height: 15px; }
  .mp-group-h .chip.bad { color: var(--danger-text); border-color: currentColor; }
  .mp-group-note { padding: 2px 8px 6px; font-size: 11.5px; line-height: 17px;
    color: var(--muted); }
  .mp-opt { display: flex; align-items: center; gap: 8px; padding: 7px 8px;
    border-radius: 8px; font-size: 13px; line-height: 18px; color: var(--text);
    cursor: pointer; }
  .mp-opt .nm { flex: 1; min-width: 0; overflow: hidden; text-overflow: ellipsis;
    white-space: nowrap; }
  .mp-opt .id { flex: none; max-width: 45%; overflow: hidden; text-overflow: ellipsis;
    white-space: nowrap; font-family: var(--rk-mono); font-size: 11px; color: var(--muted); }
  .mp-opt .tag { flex: none; padding: 0 6px; border-radius: 999px;
    border: 1px solid var(--line); font-size: 10px; line-height: 15px; color: var(--muted); }
  .mp-opt .why { flex: none; font-size: 10.5px; color: var(--danger-text); }
  .mp-opt .tick { flex: none; width: 14px; text-align: center; color: var(--ok); }
  .mp-opt[aria-selected="true"] { background: var(--field); }
  .mp-opt.active { background: var(--field); }
  .mp-opt[aria-disabled="true"] { opacity: .62; cursor: not-allowed; }
  .mp-empty { padding: 14px 10px; text-align: center; font-size: 12px; line-height: 18px;
    color: var(--muted); }
  .mp-empty .t2 { margin-bottom: 4px; font-size: 13px; color: var(--text); }
  .mp-empty .mp-btn { margin-top: 10px; }
  .mp-foot { display: flex; align-items: center; gap: 8px; flex-wrap: wrap; flex: none;
    padding: 8px 8px 2px; border-top: 1px solid var(--line); font-size: 11px;
    line-height: 16px; color: var(--muted); }
  .mp-foot[hidden] { display: none; }
  .mp-foot .cur { flex: 1; min-width: 0; overflow: hidden; text-overflow: ellipsis;
    white-space: nowrap; }
  .mp-foot .note { width: 100%; color: var(--muted); }
  .mp-foot .note[data-tone="error"] { color: var(--danger-text); }
  .mp-link { padding: 0; border: 0; background: none; color: var(--link); font: inherit;
    font-size: 11px; text-decoration: underline; cursor: pointer; }
  .mp-btn { padding: 4px 10px; border-radius: 8px; border: 1px solid var(--line);
    background: var(--bg); color: var(--text); font: inherit; font-size: 12px;
    line-height: 18px; cursor: pointer; }
  .mp-btn:hover:not(:disabled) { background: var(--field); }
  .mp-btn:disabled { opacity: .55; cursor: not-allowed; }
  /* 正文里的提及 chip（doc 14 §5.2 三态；身份色来自本地 Bot 行，@ 只是显示）。 */
  .rkb-mchip { display: inline-flex; align-items: baseline; gap: 1px; padding: 0 7px;
    border-radius: 999px; border: 1px solid currentColor; font-size: 12px; line-height: 18px;
    font-weight: 500; vertical-align: baseline; white-space: nowrap; }
  .rkb-mchip .at { font-weight: 700; }
  /* U08 B10：可见名字可以是 200 字符（marker 里存的是快照）。模型**不**截断，页面用 CSS 收住，
     否则一条 chip 会把整列横穿过去。 */
  .rkb-mchip { max-width: 240px; }
  .rkb-mchip .nm { overflow: hidden; text-overflow: ellipsis; max-width: 190px;
    display: inline-block; vertical-align: bottom; }
  .rkb-mchip[data-state="active"] { cursor: pointer; }
  .rkb-mchip[data-state="active"]:hover { background: var(--rk-secondary); }
  .rkb-mchip[data-state="deleted"], .rkb-mchip[data-state="unresolved"] {
    color: var(--rk-muted-fg); border-style: dashed; cursor: default; }
  /* 排队 chip（规格 D8）：位置 + 预览 + 移出，绝不静默丢弃。 */
  .rkb-queue { display: flex; align-items: center; gap: 8px; width: max-content;
    max-width: 82%; margin: 0 auto 18px; padding: 3px 5px 3px 10px; border-radius: 999px;
    background: var(--rk-secondary); font-size: 11.5px; line-height: 16px;
    color: var(--rk-faint); }
  .rkb-queue .pos { color: var(--rk-working); font-weight: 600; flex: none; }
  .rkb-queue .prev { overflow: hidden; text-overflow: ellipsis; white-space: nowrap;
    max-width: 46ch; }
  .rkb-queue[data-state="held"] .pos { color: var(--rk-warning); }
  /* 失败提示 + 重试控件（规格 D9）：失败那一行**不**被重写。 */
  .rkb-fail { display: flex; align-items: center; gap: 8px; width: max-content;
    max-width: 82%; margin: 0 auto 18px; }
  .rkb-fail .rkb-sys { margin: 0; }
  .rkb-retry { flex: none; }
  /* 围栏代码块：正文里按块显示（marker 在里面是**字面量**，清单 U03-S05）。 */
  .rkb-text pre.rkb-code, .rkb-bubble pre.rkb-code { margin: 4px 0; padding: 8px 10px;
    border-radius: 8px; background: var(--rk-secondary); font-family: var(--rk-mono);
    font-size: 12.5px; line-height: 19px; white-space: pre; overflow-x: auto; }

  /* =====================================================================
     U07 · 设置弹窗 + 左栏页脚（原型 #settings-modal，P:806–849 与 P:881–886 逐值）。
     颜色只取上面那两套 token：原型的 `--bg`/`--border`/`--fg-muted`/`--bg-muted`/
     `--bg-emphasis`/`--success` 在本页对应的名字是 `--bg`/`--line`/`--muted`/`--bg-muted`/
     `--bg-emphasis`/`--ok`（U01b 那段已把前两个别名接到既有 token 上）。
     两个**新增**控件（规格 §2 D2）：`.st-input`（与 `.st-select` 同一只盒子）与 `.st-pre`
     （只读 charter 文本）——没有它们，"五个真设置"里模型与记忆两格只能造假。
     ===================================================================== */
  /* ---- 左栏页脚（P:881–886）：本机身份 / 连接应用（M5 禁用）/ 设置齿轮 ---- */
  .crail-foot { display: flex; align-items: center; gap: 8px; padding: 10px;
    border-top: 1px solid var(--line); flex: none; }
  .crail-me { display: flex; align-items: center; gap: 6px; padding: 2px 6px;
    border-radius: 999px; color: var(--muted); background: none; border: none;
    font: inherit; cursor: default; }
  .me-av { width: 26px; height: 26px; border-radius: 50%; background: var(--text);
    color: var(--bg); display: grid; place-items: center; font-size: 11px; font-weight: 600;
    flex: none; }
  .me-t { font-size: 12px; }
  .crail-connect { display: flex; align-items: center; gap: 6px; height: 28px; padding: 0 10px;
    border-radius: 999px; border: 1px solid var(--line); background: none; font: inherit;
    font-size: 11.5px; color: var(--muted); margin-left: auto; }
  .crail-connect:hover:not(:disabled) { background: var(--bg-muted); color: var(--text); }
  /* Q13：没有帧的入口**禁用 + M5 标签**，不是一个点了没反应的按钮（D29 禁止占位话术）。 */
  .crail-connect:disabled { opacity: .55; cursor: not-allowed; }
  .crail-connect .m5 { padding: 0 6px; font-size: 10px; line-height: 16px;
    border: 1px solid var(--line); border-radius: 999px; }
  /* ---- 面板（P:806）：232px + 1fr / 1040×700 / 20px 圆角 / 居中（.modal 给的） ---- */
  .st-panel { position: relative; width: 1040px; max-width: calc(100vw - 40px); height: 700px;
    max-height: calc(100vh - 60px); display: grid; grid-template-columns: 232px minmax(0, 1fr);
    overflow: hidden; background: var(--bg); border: 1px solid var(--line);
    border-radius: 20px; box-shadow: 0 24px 60px rgb(0 0 0 / 35%);
    /* U07-S02 的裁决（规格 §8 D-a）：原型 `.st-panel` 没有动画，四个创建弹窗有；本刀让设置
       面板与它们同一套语言（popIn .2s / 关闭 popOut .14s），一个面板语言胜过两套。 */
    animation: popIn .2s cubic-bezier(.2,.8,.2,1) both; }
  .modal.closing .st-panel { animation: popOut .14s cubic-bezier(.2,.8,.2,1) both; }
  .st-nav { display: flex; flex-direction: column; gap: 1px; padding: 14px 10px;
    background: var(--bg-muted); border-right: 1px solid var(--line); overflow: auto; }
  .st-nav-h { font-size: 11px; font-weight: 600; letter-spacing: .06em; text-transform: uppercase;
    color: var(--muted); padding: 4px 10px 10px; }
  .st-nav-item { display: flex; align-items: center; gap: 9px; padding: 7px 10px;
    border-radius: 9px; font: inherit; font-size: 13px; color: var(--text); text-align: left;
    white-space: nowrap; background: none; border: none; cursor: pointer; }
  .st-nav-item svg { color: var(--muted); flex: none; }
  .st-nav-item:hover { background: var(--line); }
  .st-nav-item.on { background: var(--bg); box-shadow: 0 0 0 1px var(--line); font-weight: 500; }
  .st-nav-item.on svg { color: var(--text); }
  .st-nav-item:focus-visible { outline: 2px solid var(--link); outline-offset: -2px; }
  .st-nav-foot { margin-top: auto; padding: 10px; font-size: 11px; color: var(--muted); }
  .st-body { display: flex; flex-direction: column; min-width: 0; min-height: 0; }
  .st-head { display: flex; align-items: flex-start; gap: 12px; padding: 20px 26px 14px;
    border-bottom: 1px solid var(--field); }
  .st-head h2 { margin: 0; font-size: 17px; font-weight: 600; }
  .st-head p { margin: 4px 0 0; font-size: 12px; color: var(--muted); }
  .st-x { margin-left: auto; width: 28px; height: 28px; border-radius: 999px;
    display: grid; place-items: center; color: var(--muted); font-size: 13px; background: none;
    border: none; cursor: pointer; font: inherit; }
  .st-x:hover { background: var(--bg-muted); color: var(--text); }
  .st-panes { flex: 1; overflow: auto; padding: 18px 26px 26px; }
  .st-pane { display: none; }
  .st-pane.on { display: block; }
  .st-sec { margin-bottom: 20px; }
  .st-sec-h { font-size: 12px; font-weight: 600; color: var(--muted); padding: 0 2px 8px; }
  .st-card { border: 1px solid var(--line); border-radius: 14px; background: var(--bg);
    overflow: hidden; }
  .st-row { display: flex; align-items: center; gap: 14px; padding: 12px 16px; min-height: 52px; }
  .st-row + .st-row { border-top: 1px solid var(--field); }
  .st-lab { min-width: 0; flex: 1; font-size: 13px; line-height: 19px; }
  .st-sub { font-size: 11.5px; line-height: 16px; color: var(--muted); margin-top: 2px; }
  .st-seg { display: inline-flex; background: var(--bg-muted); border-radius: 999px;
    padding: 3px; gap: 2px; flex: none; }
  .st-seg button { height: 26px; padding: 0 12px; border-radius: 999px; font: inherit;
    font-size: 12px; color: var(--muted); white-space: nowrap; background: none; border: none;
    cursor: pointer; }
  .st-seg button:hover:not(:disabled) { color: var(--text); }
  .st-seg button.on { background: var(--bg); color: var(--text);
    box-shadow: 0 1px 2px rgb(0 0 0 / 12%); font-weight: 500; }
  .st-seg button:disabled { opacity: .5; cursor: not-allowed; }
  .st-switch { position: relative; display: inline-flex; width: 40px; height: 24px; flex: none;
    cursor: pointer; }
  .st-switch input { position: absolute; opacity: 0; width: 0; height: 0; }
  .st-switch i { position: absolute; inset: 0; border-radius: 999px;
    background: var(--bg-emphasis); transition: background .15s ease; }
  .st-switch i::after { content: ""; position: absolute; top: 2px; left: 2px; width: 20px;
    height: 20px; border-radius: 50%; background: #fff; box-shadow: 0 1px 2px rgb(0 0 0 / 25%);
    transition: transform .15s ease; }
  .st-switch input:checked + i { background: var(--text); }
  .st-switch input:checked + i::after { transform: translateX(16px); background: var(--bg); }
  /* M5 开关：真正的 disabled（Tab 也跳过），开关本身停在原型里那个关的位置。 */
  .st-switch.disabled { cursor: not-allowed; opacity: .55; }
  .st-select { height: 30px; border-radius: 8px; border: 1px solid var(--line);
    background: var(--bg); color: var(--text); font: inherit; font-size: 12.5px; padding: 0 10px;
    min-width: 180px; }
  .st-input { height: 30px; border-radius: 8px; border: 1px solid var(--line);
    background: var(--bg); color: var(--text); font: inherit; font-size: 12.5px; padding: 0 10px;
    min-width: 180px; }
  .st-input:focus { outline: none; border-color: var(--link); }
  .st-select:focus-visible, .st-btn:focus-visible, .st-seg button:focus-visible,
  .st-switch input:focus-visible + i { outline: 2px solid var(--link); outline-offset: 2px; }
  .st-btn { height: 30px; padding: 0 12px; border-radius: 8px; border: 1px solid var(--line);
    background: var(--bg-emphasis); font: inherit; font-size: 12px; color: var(--text); flex: none;
    cursor: pointer; }
  .st-btn:hover:not(:disabled) { background: var(--bg-muted); }
  .st-btn:disabled { opacity: .5; cursor: not-allowed; }
  .st-tag { font-size: 11px; line-height: 17px; padding: 1px 8px; border-radius: 999px;
    border: 1px solid var(--line); color: var(--muted); flex: none; }
  .st-tag.ok { color: var(--ok); border-color: var(--ok); }
  .st-tag.m5 { letter-spacing: .04em; }
  .st-mono { font-family: var(--mono); font-size: 11.5px;
    color: var(--muted); white-space: nowrap; max-width: 46%; overflow: hidden;
    text-overflow: ellipsis; }
  .st-pre { margin: 0; padding: 10px 12px; border: 1px dashed var(--line); border-radius: 10px;
    font-family: var(--mono); font-size: 11.5px; line-height: 17px;
    white-space: pre-wrap; max-height: 220px; overflow: auto; color: var(--text); }
  .st-pre[hidden] { display: none; }
  .st-note { margin: 0; padding: 8px 26px 14px; font-size: 11.5px; color: var(--muted);
    border-top: 1px solid var(--field); }
  .st-note[hidden] { display: none; }
  .st-note[data-tone="error"] { color: var(--danger-text); }
  .st-empty { padding: 18px 16px; color: var(--muted); font-size: 12.5px; line-height: 20px; }
  /* =====================================================================
     U11 · 模型面板（issue #124；规格 docs/design/issues/U11-model-panel.md）
     结构对齐 docs/design/prototype/dsh-model-reference/ 的四张 DSH 截图，**度量**沿用本仓
     的 .st-* / .grp-* 语言：那是另一个产品，抄它的像素只会得到"四不像"。
       01 提供商行 → .st-prov-row / .st-dot / .st-tag / .st-dashed
       02 添加弹窗 → .pv-tabs / .pv-grid / .pv-preset / .pv-models-h
       03 模型行   → .pv-mrow / .pv-mhead / .pv-mbody / .pv-check
       04 推理档位 → .pv-rrow / .pv-rlevel-head
     纪律：状态点只由 `.st-dot[data-key]` 决定（ok/missing/unreadable 三态各有颜色），
     否则「已配置」又会变成"这行有个字符串"。
     ===================================================================== */
  .st-prov-row { display: flex; align-items: center; gap: 10px; padding: 12px 16px;
    min-height: 52px; }
  .st-prov-row + .st-prov-row { border-top: 1px solid var(--field); }
  .st-prov-name { font-size: 13px; min-width: 0; overflow: hidden; text-overflow: ellipsis;
    white-space: nowrap; }
  .st-prov-meta { font-family: var(--mono); font-size: 11px; color: var(--muted);
    min-width: 0; overflow: hidden; text-overflow: ellipsis; white-space: nowrap; }
  .st-prov-spacer { flex: 1; min-width: 8px; }
  .st-dot { width: 8px; height: 8px; border-radius: 50%; flex: none;
    background: var(--muted); }
  .st-dot[data-key="ok"] { background: var(--ok); }
  .st-dot[data-key="missing"] { background: var(--warn); }
  .st-dot[data-key="unreadable"] { background: var(--danger); }
  .st-dashed { width: 100%; box-sizing: border-box; height: 40px; margin-top: 10px;
    border-radius: 12px; border: 1px dashed var(--line); background: none; color: var(--muted);
    font: inherit; font-size: 12.5px; cursor: pointer; }
  .st-dashed:hover:not(:disabled) { color: var(--text); border-color: var(--input); }
  .st-dashed:disabled { opacity: .5; cursor: not-allowed; }
  .st-dashed:focus-visible { outline: 2px solid var(--link); outline-offset: 2px; }
  /* 行内文字按钮（编辑 / 删除 / 取消）：原型没有这个控件，用 .st-btn 的字重做一份，
     免得在密集列表里摆两个带边框的按钮（参考图 01 的 编辑 是描边、删除 是红字）。 */
  .st-linkbtn { background: none; border: none; font: inherit; font-size: 12px;
    color: var(--muted); cursor: pointer; padding: 2px 4px; border-radius: 6px; }
  .st-linkbtn:hover:not(:disabled) { color: var(--text); background: var(--field); }
  .st-linkbtn.danger:hover:not(:disabled) { color: var(--danger-text); }
  .st-linkbtn:disabled { opacity: .5; cursor: not-allowed; }
  .st-linkbtn:focus-visible { outline: 2px solid var(--link); outline-offset: 1px; }
  .st-btn.ghost { background: none; }
  .st-btn.danger { color: var(--danger-text); border-color: var(--danger); }
  /* 删除确认条：不用 window.confirm（另一套语言、也断言不到），就地展开一行说清楚。 */
  .st-confirm { display: flex; align-items: center; gap: 8px; padding: 10px 16px;
    border-top: 1px solid var(--field); background: var(--bg-muted); font-size: 12px;
    color: var(--text); }
  .st-confirm .spacer { flex: 1; }
  .st-confirm[hidden] { display: none; }
  /* ---- 添加 / 编辑提供商弹窗（参考图 02 / 03 / 04） ---- */
  .pv-panel { width: 620px; }
  .pv-tabs { display: inline-flex; background: var(--bg-muted); border-radius: 999px;
    padding: 3px; gap: 2px; margin: 2px 0 14px; }
  .pv-tabs button { height: 26px; padding: 0 12px; border-radius: 999px; border: none;
    background: none; font: inherit; font-size: 12px; color: var(--muted); cursor: pointer;
    white-space: nowrap; }
  .pv-tabs button:hover { color: var(--text); }
  .pv-tabs button.on { background: var(--bg); color: var(--text); font-weight: 500;
    box-shadow: 0 1px 2px rgb(0 0 0 / 12%); }
  .pv-tabs button:focus-visible { outline: 2px solid var(--link); outline-offset: 2px; }
  .pv-grid { display: grid; grid-template-columns: 1fr 1fr; gap: 0 12px; }
  .pv-f { min-width: 0; }
  .pv-f > .grp-inp { margin-bottom: 8px; }
  .pv-check { display: inline-flex; align-items: center; gap: 6px; font-size: 12.5px;
    margin: 0 14px 8px 0; }
  .pv-check input { width: 15px; height: 15px; accent-color: var(--text); }
  .pv-preset { display: flex; flex-direction: column; gap: 2px; width: 100%; box-sizing: border-box;
    padding: 9px 11px; margin-bottom: 8px; border: 1px solid var(--line); border-radius: 10px;
    background: var(--bg); color: var(--text); font: inherit; text-align: left; cursor: pointer; }
  .pv-preset:hover { background: var(--field); }
  .pv-preset .nm { font-size: 13px; }
  .pv-preset .url { font-family: var(--mono); font-size: 11px; color: var(--muted); }
  .pv-models-h { display: flex; align-items: center; gap: 8px; margin: 10px 0 8px; }
  .pv-models-h .t { font-size: 12px; font-weight: 600; color: var(--muted); }
  .pv-models-h .spacer { flex: 1; }
  .pv-mrow { border: 1px solid var(--line); border-radius: 12px; padding: 10px 12px;
    margin-bottom: 8px; }
  .pv-mhead { display: flex; align-items: center; gap: 8px; }
  .pv-mhead .grp-inp { margin-bottom: 0; }
  .pv-mid { flex: 1.2; font-family: var(--mono); }
  .pv-mname { flex: 1; }
  .pv-mpanel { margin-top: 10px; }
  .pv-mpanel[hidden] { display: none; }
  .pv-rlevel-head { display: flex; align-items: center; gap: 8px; font-size: 12px;
    color: var(--muted); margin: 10px 0 6px; }
  .pv-rlevel-head .spacer { flex: 1; }
  .pv-rlevels[hidden] { display: none; }
  .pv-rrow { display: flex; align-items: center; gap: 8px; margin-bottom: 6px; }
  .pv-rrow .st-input, .pv-rrow .st-select { height: 28px; min-width: 0; }
  .pv-rrow .st-select { width: 118px; flex: none; }
  .pv-rrow .st-input { flex: 1; }
  .pv-probe-out { margin: 0 0 8px; font-size: 12px; line-height: 18px; }
  .pv-probe-out[hidden] { display: none; }
  /* 三种结果长得不一样：失败是红的（不是"另一种灰"），进行中是灰的，成功是正文色。 */
  .pv-probe-out[data-tone="error"] { color: var(--danger-text); }
  .pv-probe-out[data-tone="loading"] { color: var(--muted); }
  .pv-rlevels .grp-l { margin-top: 6px; }
  .pv-probe-list { max-height: 180px; overflow: auto; margin: 6px 0 0; }
  .pv-probe-item { display: flex; align-items: center; gap: 8px; padding: 4px 6px;
    border-radius: 8px; font-family: var(--mono); font-size: 11.5px; }
  .pv-probe-item:hover { background: var(--field); }
  .pv-probe-item .grow { flex: 1; min-width: 0; overflow: hidden; text-overflow: ellipsis;
    white-space: nowrap; }
  /* =====================================================================
     U04 · 仓库视图（规格 docs/design/issues/U04-repo-views.md）
     逐值抄原型的 repo 视图（P:1287–1844）与紧凑版 chrome（P:656–675）：
       P:656–667  .gtop / .gtile / .crumb / .vis / .search / .icobtn / .tabs / .tab
       P:140–190  .with-side / .side-nav / .toolbar / .tabbar / .filters / .iss
       P:173–200  .actions-wrap / .wf / .run-item / .sec-grid / .policy / .adv
       P:200–260  .ins-nav / .ins-page / .stat-cards / .statcard / .chart / .bars
       P:228–257  .repo-layout / .bar2 / .split / .statline / .files / .readme / .side
     三条纪律：
       1. 数据元素都带 `data-source`（Q20）；空态带 `data-empty`。缺帧的页面写
          「（无：<frame> 未提供）」，与「零条」区分开（规格 §2 D5）。
       2. 显隐仍由 `data-state` / `data-tab` 决定，JS 只写属性（T8）。
       3. 颜色只用本页已有的语义 token；新增的只有 `--chart-bar` / `--chart-grid`
          两个中性值（两套主题共用，不写死主题色）。
     ===================================================================== */
  :root { --chart-bar: rgb(139 149 167 / 42%); --chart-grid: var(--line); }
  /* ---- chrome：面包屑 + 搜索（P:656–667） ---- */
  .gtop { display: flex; align-items: center; gap: 12px; padding: 12px 20px 10px;
    border-bottom: 0; flex: none; }
  .gtile { width: 24px; height: 24px; border-radius: 8px; background: var(--text);
    color: var(--bg); display: grid; place-items: center; font-size: 11px; font-weight: 700;
    flex: none; }
  .gtop .crumb { display: flex; align-items: center; gap: 5px; font-size: 15px; min-width: 0; }
  .gtop .crumb .o { color: var(--muted); font-weight: 400; }
  .gtop .crumb .r { color: var(--text); font-weight: 600; }
  .gtop .crumb .sep { color: var(--muted); }
  .gtop .crumb .o:hover, .gtop .crumb .r:hover { color: var(--link); text-decoration: none; }
  .gtop .crumb .vis { display: inline-flex; align-items: center; gap: 4px; font-size: 11px;
    line-height: 17px; color: var(--muted); border: 1px solid var(--line); border-radius: 999px;
    padding: 1px 8px; margin-left: 2px; }
  .gtop .crumb .vis[hidden] { display: none; }
  .gtop-right { margin-left: auto; display: flex; align-items: center; gap: 8px; }
  .gtop .search { display: flex; align-items: center; gap: 7px; min-width: 0; width: 236px;
    height: 30px; border-radius: 999px; border: 1px solid transparent; background: var(--field-alt);
    padding: 0 12px; }
  .gtop .search:focus-within { border-color: var(--input); background: var(--bg); }
  .gtop .search input { border: none; outline: none; background: transparent; font: inherit;
    font-size: 13px; color: var(--text); width: 100%; min-width: 0; }
  .gtop .search .oct { color: var(--muted); }
  /* 断连横幅（U04-S12）：不遮内容、不白屏，标签栏仍可点。 */
  .repo-offline { margin: 0 20px 10px; padding: 8px 12px; border-radius: 10px;
    border: 1px solid var(--danger); color: var(--danger-text); font-size: 12.5px;
    background: rgb(248 81 73 / 10%); display: flex; align-items: center; gap: 10px; flex: none; }
  .repo-offline[hidden] { display: none; }
  .repo-offline button { margin-left: auto; font: inherit; font-size: 12px; padding: 3px 10px;
    border-radius: 999px; border: 1px solid var(--danger); background: none;
    color: var(--danger-text); cursor: pointer; }
  /* ---- tab 上的图标 / live 点 / 计数胶囊（P:669–675） ---- */
  .repo-tabs .repo-tab { display: flex; align-items: center; gap: 6px; }
  .repo-tabs .repo-tab .oct { color: currentColor; }
  .repo-tabs .repo-tab .live { width: 6px; height: 6px; border-radius: 50%;
    background: var(--ok); flex: none; }
  .repo-tabs .repo-tab .cn { font-size: 11px; line-height: 16px; padding: 0 6px;
    border-radius: 999px; background: var(--field); color: var(--muted); }
  /* ---- 页面通用 ---- */
  #pg-code, #pg-issues, #pg-pulls, #pg-actions, #pg-projects, #pg-security, #pg-insights {
    padding: 16px 24px 60px; }
  /* U04-S07：页切换的入场（原型 `.page.on{animation:fadeIn .16s ease}` P:995）。
     `display:none → block` 会重新触发动画，所以挂在 `.repo-page` 上就等价于原型挂在 `.on` 上。 */
  .repo-page { animation: fadeIn .16s ease; }
  .repo-page .toolbar { display: flex; align-items: center; gap: 8px; flex-wrap: wrap;
    margin-bottom: 16px; }
  .repo-page .toolbar h2 { margin: 0; font-size: 20px; font-weight: 400; }
  .repo-page .toolbar .grow { margin-left: auto; display: flex; gap: 8px; align-items: center; }
  .btn { display: inline-flex; align-items: center; justify-content: center; gap: 6px;
    height: 32px; padding: 0 12px; border-radius: 10px; border: 1px solid var(--line);
    background: var(--field); color: var(--text); font: inherit; font-size: 13px;
    font-weight: 500; cursor: pointer; }
  .btn:hover:not(:disabled) { background: var(--field-alt); }
  .btn:disabled { opacity: .55; cursor: not-allowed; }
  .btn.primary { background: var(--text); color: var(--bg); border-color: transparent; }
  .btn .cn { font-size: 11px; line-height: 16px; padding: 0 6px; border-radius: 999px;
    background: rgb(0 0 0 / 14%); }
  .box { border: 1px solid var(--line); border-radius: 12px; background: var(--bg); }
  .box-h { display: flex; align-items: center; gap: 8px; padding: 9px 16px; font-size: 13px;
    font-weight: 600; background: var(--field-alt); border-bottom: 1px solid var(--line);
    border-radius: 12px 12px 0 0; }
  .box-h .sub { margin-left: auto; font-weight: 400; font-size: 11.5px; color: var(--muted); }
  .box-b { padding: 12px 16px; font-size: 12.5px; line-height: 1.6; }
  .box .box + .box { margin-top: 16px; }
  .empty2 { padding: 40px 24px; text-align: center; color: var(--muted); font-size: 13px;
    line-height: 1.8; }
  .empty2 .big { font-size: 15px; font-weight: 600; color: var(--text); margin-bottom: 6px; }
  .empty2 .empty-sub { display: block; margin-top: 6px; font-size: 12px; }
  .empty2 code { font-family: ui-monospace, Menlo, monospace; font-size: 12px; }
  .repo-skel { margin: 0 0 12px; height: 96px; border-radius: 10px;
    background: linear-gradient(90deg, var(--field) 0%, var(--field-alt) 50%, var(--field) 100%);
    background-size: 200% 100%; animation: repoSkel 1.1s linear infinite; }
  .repo-skel[hidden] { display: none; }
  @keyframes repoSkel { from { background-position: 0 0; } to { background-position: -200% 0; } }
  .repo-error { margin: 0 0 12px; padding: 10px 12px; border-radius: 10px;
    border: 1px solid var(--danger); background: rgb(248 81 73 / 10%); color: var(--danger-text);
    font-size: 12.5px; display: flex; align-items: center; gap: 10px; }
  .repo-error[hidden] { display: none; }
  .repo-error button { margin-left: auto; font: inherit; font-size: 12px; padding: 2px 10px;
    border-radius: 999px; border: 1px solid var(--danger); background: none; cursor: pointer;
    color: var(--danger-text); }
  .repo-empty { margin: 0; padding: 26px 16px; text-align: center; color: var(--muted);
    font-size: 12.5px; line-height: 1.8; }
  .repo-empty b { display: block; color: var(--text); font-size: 14px; margin-bottom: 4px; }
  .repo-note { margin: 8px 12px; padding: 8px 10px; border-radius: 8px; font-size: 12px;
    color: var(--muted); background: var(--field-alt); }
  .repo-trunc { margin: 0; padding: 10px 16px; font-size: 12px; color: var(--warn);
    border-top: 1px solid var(--line); }
  .repo-note[hidden], .repo-trunc[hidden], .repo-empty[hidden] { display: none; }
  .cap-note { margin: 14px 0 0; font-size: 12px; color: var(--muted); }
  .side-missing { margin: 0; padding: 10px 12px; border: 1px dashed var(--line);
    border-radius: 10px; font-size: 11.5px; line-height: 1.7; color: var(--muted); }
  .side-missing code { font-family: ui-monospace, Menlo, monospace; font-size: 11px; }
  /* ---- Code 页（P:228–257） ---- */
  .bar2 { display: flex; align-items: center; gap: 8px; flex-wrap: wrap; margin-bottom: 16px; }
  .split { border-radius: 10px; overflow: hidden; display: inline-flex; }
  .split .btn { border-radius: 0; }
  .split .btn:first-child { border-right: 1px solid var(--bg); }
  .statline { font-size: 12px; color: var(--muted); display: flex; align-items: center;
    gap: 6px; margin-left: auto; min-width: 0; }
  .statline strong { color: var(--text); font-weight: 600; max-width: 320px; overflow: hidden;
    text-overflow: ellipsis; white-space: nowrap; }
  .sha, .mono { font-family: ui-monospace, Menlo, monospace; font-size: 12px; padding: 1px 6px;
    border: 1px solid var(--line); border-radius: 8px; }
  .avatar-mini { width: 18px; height: 18px; border-radius: 50%; background: var(--field);
    color: var(--text); display: inline-grid; place-items: center; font-size: 10px;
    font-weight: 600; flex: none; }
  .refmenu { position: absolute; z-index: 20; margin-top: -8px; width: 280px; max-height: 320px;
    overflow: auto; padding: 6px; border: 1px solid var(--line); border-radius: 12px;
    background: var(--bg); box-shadow: 0 16px 40px var(--shadow); }
  .refmenu[hidden] { display: none; }
  .refmenu button { display: block; width: 100%; text-align: left; padding: 7px 10px;
    border: none; background: none; color: var(--text); font: inherit; font-size: 12.5px;
    border-radius: 8px; cursor: pointer; }
  .refmenu button:hover { background: var(--field); }
  .refmenu button.on { background: var(--sel); font-weight: 600; }
  /* `table-layout: fixed` 是必需的：`.name-cell` 的 ellipsis 只在列宽被约束时生效，
     否则一个 120 字符的文件名会把整张表撑出网格列、压到右栏底下（真实浏览器验收抓到的）。 */
  .files { border: 1px solid var(--line); border-radius: 12px; overflow: hidden; width: 100%;
    border-collapse: collapse; table-layout: fixed; }
  .files thead th { text-align: left; font-size: 12px; font-weight: 600; padding: 8px 16px;
    background: var(--field-alt); border-bottom: 1px solid var(--line); }
  .files tbody tr { border-bottom: 1px solid var(--line); }
  .files tbody tr:last-child { border-bottom: none; }
  .files tbody tr:hover { background: var(--row-hover); }
  .files td { padding: 7px 16px; font-size: 13px; vertical-align: middle; }
  .cell-name { display: flex; align-items: center; gap: 8px; min-width: 0; }
  .cell-name button { display: flex; align-items: center; gap: 8px; min-width: 0; width: 100%;
    text-align: left; padding: 0; border: none; background: none; color: var(--text);
    font: inherit; font-size: 13px; cursor: pointer; }
  .cell-name button:hover .name-cell { color: var(--link); }
  .name-cell { overflow: hidden; white-space: nowrap; text-overflow: ellipsis; }
  .cell-size { text-align: right; color: var(--muted); font-size: 12.5px; white-space: nowrap;
    width: 110px; }
  .files td, .files th { overflow: hidden; }
  .readme { margin-top: 16px; border: 1px solid var(--line); border-radius: 12px;
    overflow: hidden; }
  .readme[hidden] { display: none; }
  .readme-h { display: flex; align-items: center; gap: 8px; padding: 8px 16px;
    background: var(--field-alt); border-bottom: 1px solid var(--line); font-size: 13px;
    font-weight: 600; }
  .readme-b { padding: 24px 32px; font-size: 16px; line-height: 1.6; overflow-wrap: anywhere; }
  .readme-b h1, .readme-b h2, .readme-b h3 { letter-spacing: -.012em; }
  .readme-b h1 { font-size: 2em; font-weight: 600; padding-bottom: .3em;
    border-bottom: 1px solid var(--line); margin: 0 0 16px; }
  .readme-b h2 { font-size: 1.5em; font-weight: 600; margin: 24px 0 16px; padding-bottom: .3em;
    border-bottom: 1px solid var(--line); }
  .readme-b h3 { font-size: 1.25em; font-weight: 600; margin: 20px 0 12px; }
  .readme-b p { margin: 0 0 16px; }
  .readme-b ul, .readme-b ol { margin: 0 0 16px; padding-left: 2em; }
  .readme-b li { margin: 4px 0; }
  .readme-b code { font-family: ui-monospace, Menlo, monospace; font-size: 85%;
    background: var(--field-alt); padding: .2em .4em; border-radius: 8px; }
  .readme-b pre { background: var(--field-alt); padding: 16px; border-radius: 10px;
    overflow: auto; margin: 0 0 16px; }
  .readme-b pre code { background: none; padding: 0; font-size: 85%; }
  .readme-b blockquote { margin: 0 0 16px; padding: 0 1em; color: var(--muted);
    border-left: .25em solid var(--line); }
  .side { display: flex; flex-direction: column; gap: 22px; }
  .side h2 { font-size: 16px; font-weight: 600; margin: 0 0 8px; }
  .side > div > h2 { display: flex; align-items: center; gap: 8px; }
  .side > div > h2 span { font-weight: 400; color: var(--muted); }
  .side p { font-size: 14px; margin: 0 0 12px; overflow-wrap: anywhere; }
  .about-fork { margin: 10px 0 2px; padding: 8px 10px; border: 1px solid var(--line);
    border-radius: 10px; font-size: 11.5px; line-height: 17px; color: var(--muted); }
  .about-fork b, .about-fork #about-fork-line { color: var(--text); font-weight: 500; }
  .about-fork .m { display: block; color: var(--muted); font-size: 11px; line-height: 16px;
    margin-top: 2px; }
  .side-link { display: flex; align-items: center; gap: 8px; font-size: 14px; padding: 4px 0; }
  .side-link a { color: var(--text); overflow: hidden; text-overflow: ellipsis;
    white-space: nowrap; }
  .side-link[hidden] { display: none; }
  #about-contrib { display: flex; flex-wrap: wrap; gap: 8px; }
  .contrib { display: flex; align-items: center; gap: 6px; font-size: 12px; color: var(--muted); }
  .contrib .avatar-mini { width: 24px; height: 24px; font-size: 11px; }
  /* ---- Issues / Projects / 共用列表（P:140–160） ---- */
  .with-side { display: grid; grid-template-columns: 240px minmax(0, 1fr); gap: 24px;
    align-items: start; }
  .side-nav { font-size: 13px; }
  .side-nav h3 { font-size: 12px; font-weight: 600; color: var(--muted); margin: 8px 8px 4px;
    padding: 0; text-transform: uppercase; letter-spacing: .02em; }
  .side-nav .item { display: block; width: 100%; text-align: left; padding: 5px 8px;
    border: none; border-radius: 8px; background: none; color: var(--text); font: inherit;
    font-size: 13px; cursor: pointer; }
  .side-nav .item:hover { background: var(--field); }
  .side-nav .item.on { background: var(--field-alt); font-weight: 600; }
  .side-nav .item.note { color: var(--muted); line-height: 1.5; cursor: default;
    font-size: 12px; }
  .side-nav .item.note:hover { background: none; }
  .tabbar { display: flex; align-items: center; gap: 16px; border-bottom: 1px solid var(--line);
    margin-bottom: 12px; font-size: 13px; }
  .tabbar button { display: flex; align-items: center; gap: 6px; padding: 8px 0;
    border: none; border-bottom: 2px solid transparent; background: none; color: var(--text);
    font: inherit; font-size: 13px; cursor: pointer; }
  .tabbar button:disabled { cursor: default; opacity: .8; }
  .tabbar button.on { border-bottom-color: var(--text); font-weight: 600; }
  .tabbar .n { font-size: 12px; color: var(--muted); padding: 0 6px; border-radius: 999px;
    background: var(--field); line-height: 18px; }
  .tabbar.inner { margin: 0; padding: 0 16px; border-bottom: 1px solid var(--line); }
  .filters { display: flex; gap: 8px; align-items: center; margin: 12px 0; font-size: 12px;
    color: var(--muted); flex-wrap: wrap; }
  .filters label { display: flex; align-items: center; gap: 6px; }
  .filters select { height: 26px; border-radius: 8px; border: 1px solid var(--line);
    background: var(--bg); color: var(--text); font: inherit; font-size: 12px; padding: 0 8px; }
  .filters .filter-static { padding: 3px 8px; border-radius: 8px; border: 1px dashed var(--line);
    color: var(--muted); }
  .filters .right { margin-left: auto; }
  .policy-line { display: flex; align-items: center; gap: 8px; flex-wrap: wrap;
    padding: 9px 12px; margin-bottom: 16px; font-size: 12.5px; border: 1px solid var(--line);
    border-radius: 10px; background: var(--field-alt); }
  .policy-line .lbl { flex: none; font-size: 11px; font-weight: 600; padding: 1px 8px;
    border-radius: 999px; background: var(--field); color: var(--muted); }
  .policy-line .policy-right { margin-left: auto; color: var(--muted); font-size: 11.5px; }
  .policy-line code, .cap-note code { font-family: ui-monospace, Menlo, monospace;
    font-size: 11.5px; }
  .pill-local { display: inline-block; font-size: 11px; font-weight: 600; color: var(--warn);
    border: 1px solid var(--warn); border-radius: 999px; line-height: 18px; padding: 0 8px;
    background: transparent; }
  .sub-row { display: flex; align-items: center; gap: 10px; padding: 10px 16px;
    border: none; border-top: 1px solid var(--line); font-size: 13px; width: 100%;
    text-align: left; background: none; color: var(--text); font-family: inherit;
    cursor: pointer; transition: background .12s linear; }
  .sub-row:first-child { border-top: none; }
  .sub-row:hover { background: var(--row-hover); }
  .sub-row .mid { min-width: 0; flex: 1; }
  .sub-row .title { font-size: 13.5px; font-weight: 600; display: block; margin-bottom: 3px;
    overflow: hidden; text-overflow: ellipsis; white-space: nowrap; }
  .sub-row .meta { font-size: 11.5px; color: var(--muted); display: flex; align-items: center;
    gap: 6px; flex-wrap: wrap; }
  .sub-row .meta code { font-family: ui-monospace, Menlo, monospace; font-size: 11px; }
  .sub-row .stat { font-family: ui-monospace, Menlo, monospace; font-size: 11.5px;
    color: var(--muted); white-space: nowrap; }
  .lbl { flex: none; font-size: 11px; font-weight: 600; line-height: 18px; padding: 1px 8px;
    border-radius: 999px; }
  .lbl.wait { background: rgb(226 134 0 / 14%); color: var(--warn); }
  .lbl.closed { background: rgb(248 81 73 / 14%); color: var(--danger-text); }
  .lbl.open { background: rgb(63 185 80 / 14%); color: var(--ok); }
  .lbl.neutral { background: var(--field); color: var(--muted); }
  /* ---- U06 · 变更收件箱（原型 pg-inbox，P:1569–1597） ----
     `.with-side` / `.side-nav` / `.tabbar` / `.pill-local` / `.lbl` 复用 U04 已按原型落地的
     那套；这里只补收件箱自己的行、详情与入口徽标。显隐仍只由 `data-state` 决定（T8）。 */
  #view-inbox[data-state="idle"] #ix-box,
  #view-inbox[data-state="loading"] #ix-box,
  #view-inbox[data-state="error"] #ix-box { display: none; }
  #view-inbox[data-state="idle"] #ix-tabs,
  #view-inbox[data-state="idle"] #ix-toolbar-pill { display: none; }
  .ix-wrap { padding: 20px 24px 28px; }
  .ix-main { min-width: 0; }
  .ix-toolbar { display: flex; align-items: center; gap: 8px; flex-wrap: wrap;
    margin-bottom: 10px; }
  .ix-toolbar h2 { margin: 0; font-size: 20px; font-weight: 400; }
  .ix-toolbar .grow { margin-left: auto; display: flex; gap: 8px; align-items: center; }
  .ix-side .n { font-size: 11px; color: var(--muted); margin-left: 6px; }
  /* `hidden` 属性要被作者样式尊重：`.side-nav .item` 的 display:block 会盖过 UA 的 [hidden]。 */
  .ix-side .item[hidden] { display: none; }
  .ix-note[hidden] { display: none; }
  .inbox-row { display: flex; align-items: center; gap: 10px; padding: 11px 16px;
    border-top: 1px solid var(--line); width: 100%; box-sizing: border-box; text-align: left;
    font-size: 13px; cursor: pointer; transition: background .12s linear; color: var(--text); }
  .ix-item:first-child .inbox-row { border-top: none; }
  .inbox-row:hover, .inbox-row:focus { background: var(--row-hover); outline: none; }
  .inbox-row[aria-expanded="true"] { background: var(--field-alt); }
  .inbox-row .mid { min-width: 0; flex: 1; }
  .inbox-row .title { font-size: 13.5px; font-weight: 600; display: block; margin-bottom: 3px;
    color: var(--text); text-decoration: none; overflow: hidden; text-overflow: ellipsis;
    white-space: nowrap; }
  .inbox-row .title:hover { color: var(--link); }
  .inbox-row .meta { color: var(--muted); font-size: 11.5px; margin-top: 2px;
    overflow: hidden; text-overflow: ellipsis; white-space: nowrap; }
  .inbox-row .stat { font-family: var(--mono); font-size: 11.5px; color: var(--muted);
    white-space: nowrap; }
  .inbox-row .avatar-mini { width: 24px; height: 24px; font-size: 10px; }
  .ix-item { border: 0; }
  .ix-detail { padding: 10px 16px 14px 50px; border-top: 1px dashed var(--line);
    background: var(--field-alt); font-size: 12px; color: var(--muted); }
  .ix-detail[hidden] { display: none; }
  .ix-detail .ix-detail-h { display: flex; gap: 8px; align-items: center; flex-wrap: wrap;
    margin-bottom: 6px; color: var(--text); }
  .ix-detail .ix-detail-h code { font-family: var(--mono); font-size: 11px; color: var(--muted); }
  .ix-detail .ix-policy { margin: 0 0 6px; line-height: 1.7; }
  .ix-detail .ix-policy .lbl { margin-right: 6px; }
  .ix-detail .ix-body { margin: 0 0 8px; white-space: pre-wrap; color: var(--text); }
  .ix-detail .ix-acts { display: flex; gap: 8px; align-items: center; flex-wrap: wrap; }
  .ix-detail .ix-acts .note { color: var(--muted); }
  .ix-detail .ix-report { margin: 6px 0 0; color: var(--danger-text); }
  .ix-detail .ix-report[hidden] { display: none; }
  /* 入口（Q11）：仓库行的收件箱计数徽标。与 U01c 的 `.cnt`（候选数）并存时并排、不抢它的
     右对齐（`.cnt` 仍是 auto）；只有它一个时才自己贴右。 */
  .crepo .icnt { font-size: 10.5px; font-weight: 600; padding: 0 6px; border-radius: 999px;
    background: var(--field-alt); color: var(--muted-2); margin-left: auto; line-height: 17px;
    flex: none; cursor: pointer; border: 1px solid var(--line); }
  .crepo .cnt + .icnt { margin-left: 4px; }
  .crepo .icnt:hover, .crepo .icnt:focus-visible { background: var(--field); color: var(--text); }
  .crepo .icnt[hidden] { display: none; }
  .repo-inbox-pill { display: inline-flex; align-items: center; gap: 6px; height: 26px;
    padding: 0 10px; border-radius: 999px; border: 1px solid var(--line-strong);
    background: var(--field); color: var(--text); font: inherit; font-size: 12px;
    cursor: pointer; white-space: nowrap; }
  .repo-inbox-pill:hover { background: var(--field-alt); }
  .repo-inbox-pill .cn { font-size: 11px; font-weight: 600; padding: 0 5px; border-radius: 999px;
    background: var(--text); color: var(--bg); line-height: 15px; }
  .repo-inbox-pill .cn[hidden] { display: none; }
  /* ---- Actions（P:173–188） ---- */
  .actions-wrap { display: grid; grid-template-columns: 280px minmax(0, 1fr); gap: 24px;
    align-items: start; }
  .wf { display: flex; align-items: center; gap: 8px; padding: 7px 12px; font-size: 13px;
    border-bottom: 1px solid var(--line); }
  .wf:last-child { border-bottom: none; }
  .wf.on { background: var(--sel); font-weight: 600; }
  .wf .badge { font-size: 11px; padding: 0 6px; border-radius: 999px; background: var(--field);
    color: var(--muted); margin-left: auto; }
  .wf-title { margin: 14px 4px 6px; font-size: 12px; color: var(--muted); }
  .run-item { display: flex; gap: 12px; padding: 12px; border-bottom: 1px solid var(--line);
    transition: background .12s linear; }
  .run-item:last-child { border-bottom: none; }
  .run-item:hover { background: var(--row-hover); }
  .run-item .st { flex: none; margin-top: 3px; }
  .run-item .st.ok { color: var(--ok); } .run-item .st.fail { color: var(--danger); }
  .run-item .st.wait { color: var(--warn); }
  .run-title { font-size: 14px; font-weight: 600; margin-bottom: 4px; }
  .run-meta { font-size: 12px; color: var(--muted); display: flex; gap: 8px;
    flex-wrap: wrap; align-items: center; }
  /* ---- Security（P:190–220） ---- */
  .sec-grid { display: grid; grid-template-columns: minmax(0, 1fr) 300px; gap: 24px;
    align-items: start; }
  .sec-grid .box + .box { margin-top: 16px; }
  .policy { padding: 16px; border-top: 1px solid var(--line); font-size: 14px;
    line-height: 1.6; }
  .policy h3 { font-size: 16px; margin: 16px 0 8px; }
  .adv { display: flex; align-items: center; gap: 10px; padding: 10px 12px; font-size: 13px;
    border-top: 1px solid var(--line); }
  .adv .ok { color: var(--muted); }
  .adv .adv-mid { flex: 1; }
  .adv .sub { color: var(--muted); font-size: 12px; }
  .sec-q { font-size: 16px; font-weight: 600; margin: 0 0 8px; }
  .checklist { font-size: 14px; }
  .checklist .row { display: flex; align-items: center; gap: 10px; padding: 8px 0;
    border-bottom: 1px solid var(--line); }
  .checklist .row:last-child { border-bottom: none; }
  .checklist .ok { color: var(--ok); } .checklist .no { color: var(--muted); }
  .checklist .row-mid, .checklist .cl-mid { flex: 1; }
  .checklist .sub { color: var(--muted); font-size: 12px; }
  /* ---- Insights（P:200–260） ---- */
  .ins-nav { display: flex; gap: 4px; border-bottom: 1px solid var(--line); margin-bottom: 20px;
    overflow-x: auto; font-size: 13px; }
  .ins-nav button { padding: 8px 10px; color: var(--text); border: none;
    border-bottom: 2px solid transparent; background: none; font: inherit; font-size: 13px;
    white-space: nowrap; cursor: pointer; }
  .ins-nav button.on { border-bottom-color: var(--text); font-weight: 600; }
  .ins-nav .sub { color: var(--muted); font-size: 11px; margin-left: 4px; }
  .ins-page { display: none; } .ins-page.on { display: block; }
  .ins-h { font-size: 16px; margin: 0 0 10px; }
  .ins-note { margin: 8px 0 0; font-size: 12px; color: var(--muted); }
  .stat-cards { display: grid; grid-template-columns: repeat(4, minmax(0, 1fr)); gap: 12px;
    margin-bottom: 20px; }
  .statcard { border: 1px solid var(--line); border-radius: 10px; padding: 12px 14px; }
  .statcard .l { font-size: 12px; color: var(--muted); margin-bottom: 6px; }
  .statcard .v { font-size: 22px; font-weight: 600; letter-spacing: -.02em; }
  .statcard .d { font-size: 12px; color: var(--muted); margin-top: 4px; }
  .chart { border: 1px solid var(--line); border-radius: 10px; padding: 16px;
    margin-bottom: 16px; }
  .chart-h { display: flex; align-items: baseline; justify-content: space-between;
    margin-bottom: 6px; gap: 12px; }
  .chart-h .t { font-size: 14px; font-weight: 600; }
  .chart-h .p { font-size: 12px; color: var(--muted); }
  .chart-empty { margin: 12px 0 0; font-size: 12.5px; line-height: 1.7; color: var(--muted); }
  .bars { display: flex; align-items: flex-end; gap: 6px; height: 140px; padding-top: 8px;
    border-bottom: 1px solid var(--chart-grid); }
  .bars .b { flex: 1; background: var(--chart-bar); border-radius: 2px 2px 0 0;
    min-height: 2px; position: relative; }
  .bars .b:hover { opacity: .8; }
  .bar-labels { display: flex; gap: 6px; margin-top: 6px; font-size: 11px; color: var(--muted); }
  .bar-labels span { flex: 1; text-align: center; }
  .netwrap { position: relative; height: 220px; border: 1px solid var(--line); border-radius: 10px;
    background: var(--field-alt); overflow: hidden; }
  /* ---- U05 提交页（原型 P:1456–1567；CSS P:347–373 / P:682–708）。
     所有类名逐字抄原型：`.sub-head` / `.sub-meta` / `.diffbox` / `.rv-*` / `.team` /
     `.check-row`，断点与像素值（20px 标题、420px diffbox、28/24px 头像、44px 回复缩进）
     都在浏览器验收里被量过，别按观感调。 ---- */
  .breadcrumb-back { font-size: 12px; color: var(--muted); margin-bottom: 10px;
    display: inline-block; border: none; background: none; font-family: inherit;
    cursor: pointer; padding: 0; text-align: left; }
  .breadcrumb-back:hover { color: var(--link); text-decoration: none; }
  .breadcrumb-back:focus-visible { outline: 2px solid var(--link); outline-offset: 2px; }
  .sub-head { display: flex; align-items: flex-start; gap: 12px; margin: 4px 0 6px; }
  .sub-head h2 { margin: 0; font-size: 20px; font-weight: 500; line-height: 1.35;
    min-width: 0; overflow-wrap: anywhere; }
  .sub-head .no { color: var(--muted); font-size: 14px; font-family: var(--mono);
    font-weight: 400; white-space: nowrap; }
  .sub-head .pill-local { margin-left: auto; flex: none; }
  .sub-meta { font-size: 12px; color: var(--muted); margin-bottom: 10px; display: flex;
    align-items: center; gap: 6px; flex-wrap: wrap; }
  .sub-meta code { font-family: var(--mono); font-size: 11.5px; color: var(--text); }
  .sub-meta .sep { color: var(--line-strong); }
  .sub-meta a { color: var(--link); cursor: pointer; }
  .sub-meta a:hover { text-decoration: underline; }
  .sub-layout { display: grid; grid-template-columns: minmax(0, 1fr) 300px; gap: 24px;
    align-items: start; }
  .sub-layout[hidden] { display: none; }
  .sub-layout > .side > .team + .team { margin-top: 16px; }
  .diffbox { font-family: var(--mono); font-size: 12px; line-height: 1.6;
    background: var(--field-alt); border-top: 1px solid var(--line); padding: 10px 0;
    overflow: auto; max-height: 420px; }
  .diffbox .l { padding: 0 16px; white-space: pre; }
  .diffbox .h { color: var(--link); }
  .diffbox .add { background: rgb(63 185 80 / 14%); }
  .diffbox .del { background: rgb(248 81 73 / 14%); }
  .diffbox .meta { color: var(--muted); }
  .diffbox .more { padding: 6px 16px 0; font-size: 11.5px; color: var(--muted); }
  .diffbox .bin { color: var(--muted); font-style: italic; }
  .diff-switch { margin-left: auto; display: flex; gap: 2px; background: var(--field);
    border-radius: 999px; padding: 2px; flex: none; }
  .diff-switch button { border: none; background: none; color: var(--muted); font: inherit;
    font-size: 11.5px; line-height: 18px; padding: 1px 10px; border-radius: 999px;
    cursor: pointer; white-space: nowrap; }
  .diff-switch button:hover:not(:disabled) { color: var(--text); }
  .diff-switch button.on { background: var(--bg); box-shadow: 0 0 0 1px var(--line);
    color: var(--text); font-weight: 600; }
  .diff-switch button:disabled { opacity: .5; cursor: not-allowed; }
  .diff-switch button:focus-visible { outline: 2px solid var(--link); outline-offset: 1px; }
  .rv-card { border: 1px solid var(--line); border-radius: 16px; background: var(--bg);
    overflow: hidden; margin-top: 16px; }
  .rv-h { display: flex; align-items: center; gap: 8px; padding: 12px 16px;
    font-size: 12px; line-height: 16px; color: var(--muted);
    border-bottom: 1px solid var(--line); }
  .rv-h .ct { margin-left: auto; font-size: 11px; color: var(--muted-2); }
  .rv-round + .rv-round { border-top: 1px solid var(--line); }
  .rv-round-h { display: flex; align-items: center; gap: 8px; padding: 14px 16px 4px;
    font-size: 12px; line-height: 16px; color: var(--muted); flex-wrap: wrap; }
  .rv-round-h .rn { color: var(--text); font-weight: 600; font-size: 12.5px; }
  .rv-round-h .rv-time { margin-left: auto; font-size: 11.5px; color: var(--muted); }
  .rv-tag { font-size: 11px; line-height: 16px; padding: 1px 8px; border-radius: 999px;
    border: 1px solid currentColor; }
  .rv-tag.req { color: var(--warn); }
  .rv-tag.ok { color: var(--ok); }
  .rv-tag.no { color: var(--danger-text); }
  .rv-tag.neutral { color: var(--muted); }
  .rv-c { display: flex; gap: 12px; padding: 12px 16px; }
  .rv-c + .rv-c { border-top: 1px solid var(--line); }
  .rv-c.reply { margin-left: 44px; border-top: 0; padding-top: 2px; }
  .rv-c.reply .rv-av { width: 24px; height: 24px; gap: 3px; }
  .rv-c.reply .rv-av .e { width: 2.5px; height: 4px; }
  .rv-av { width: 28px; height: 28px; flex: none; display: flex; align-items: center;
    justify-content: center; gap: 4px; border-radius: 54% 46% 48% 52% / 50% 56% 44% 50%;
    background: var(--av, #6a6bf5); }
  .rv-av .e { width: 3px; height: 4.5px; border-radius: 999px; background: var(--bg); }
  .rv-body { min-width: 0; flex: 1; }
  .rv-meta { display: flex; align-items: center; gap: 8px; flex-wrap: wrap;
    font-size: 11.5px; line-height: 17px; color: var(--muted); }
  .rv-meta b { color: var(--text); font-weight: 600; font-size: 12.5px; }
  .rv-role { font-size: 10.5px; line-height: 16px; padding: 0 6px; border-radius: 999px;
    background: var(--field); color: var(--muted-2); }
  .rv-anchor { font-family: var(--mono); font-size: 10.5px; line-height: 17px;
    padding: 0 6px; border-radius: 6px; border: 1px solid var(--line); color: var(--muted-2);
    background: var(--bg); }
  .rv-text { margin-top: 6px; font-size: 13px; line-height: 20px; color: var(--text);
    white-space: pre-wrap; overflow-wrap: anywhere; }
  .rv-text code { font-family: var(--mono); font-size: 12px; background: var(--field);
    padding: 1px 5px; border-radius: 5px; }
  .rv-act { display: flex; gap: 12px; margin-top: 8px; }
  .rv-act button { font-size: 11.5px; line-height: 16px; color: var(--muted);
    border: none; background: none; font-family: inherit; padding: 0; cursor: pointer; }
  .rv-act button:hover:not(:disabled) { color: var(--text); }
  .rv-act button:disabled { opacity: .5; cursor: not-allowed; }
  .rv-act button:focus-visible { outline: 2px solid var(--link); outline-offset: 2px; }
  .rv-empty { margin: 0; padding: 14px 16px 16px; font-size: 12.5px; color: var(--muted); }
  .rv-composer { border-top: 1px solid var(--line); padding: 12px 16px 14px; }
  .rv-composer[hidden] { display: none; }
  .rv-reply-ctx { display: flex; align-items: center; gap: 6px; margin-bottom: 6px;
    font-size: 11.5px; color: var(--muted); }
  .rv-reply-ctx[hidden] { display: none; }
  .rv-reply-ctx .who { color: var(--text); font-weight: 600; }
  .rv-inp { width: 100%; box-sizing: border-box; min-height: 64px; resize: vertical;
    border: 1px solid var(--input); border-radius: 10px; background: var(--bg);
    color: var(--text); font: inherit; font-size: 13px; line-height: 20px; padding: 8px 10px; }
  .rv-inp:focus { border-color: var(--link); outline: none; }
  .rv-composer-act { display: flex; align-items: center; gap: 8px; margin-top: 8px; }
  .rv-composer-act .hint { margin-left: auto; font-size: 11px; color: var(--muted); }
  .team { border: 1px solid var(--line); border-radius: 12px; background: var(--bg);
    overflow: hidden; }
  .team-h { display: flex; align-items: center; gap: 8px; padding: 10px 12px;
    background: var(--field-alt); border-bottom: 1px solid var(--line); font-size: 13px;
    font-weight: 600; }
  .team-h .sub { font-weight: 400; font-size: 11.5px; color: var(--muted); margin-left: auto; }
  .team-body { padding: 12px; }
  .decide .btn { width: 100%; margin-bottom: 8px; justify-content: center; }
  /* `.btn` 是 `display: inline-flex`，`[hidden]` 的 UA 规则压不过它：显式收掉，
     否则「开始评审」会在不该出现的状态里照样看得见（浏览器验收当场抓到）。 */
  .decide .btn[hidden], .rv-composer-act .btn[hidden] { display: none; }
  .decide .hint { margin-top: 6px; font-size: 11px; line-height: 17px; color: var(--muted); }
  .decide .reason { margin: 8px 0 0; font-size: 11.5px; line-height: 17px;
    color: var(--warn); }
  .decide .reason[hidden] { display: none; }
  .refusal { margin-top: 10px; padding: 8px 10px; border: 1px solid var(--danger);
    border-radius: 9px; background: rgb(248 81 73 / 8%); font-size: 11.5px; line-height: 17px; }
  .refusal[hidden] { display: none; }
  .refusal .rh { font-weight: 600; color: var(--danger-text); margin-bottom: 4px; }
  .refusal ul { margin: 0; padding-left: 16px; }
  .refusal li { margin: 2px 0; }
  .refusal code { font-family: var(--mono); font-size: 11px; }
  .refusal .next { margin-top: 6px; color: var(--text); }
  .refusal.ok { border-color: var(--ok); background: rgb(63 185 80 / 8%); }
  .refusal.ok .rh { color: var(--ok); }
  .check-row { display: flex; align-items: center; gap: 8px; padding: 6px 0; font-size: 12px;
    border-bottom: 1px solid var(--line); }
  .check-row:last-child { border-bottom: 0; }
  .check-row .ok { color: var(--ok); margin-left: auto; }
  .check-row .no { color: var(--muted); margin-left: auto; }
  .check-row code { font-family: var(--mono); font-size: 11px; }
  .audit-sentence { margin: 0; font-size: 11.5px; line-height: 1.6; color: var(--muted); }
  .audit-row { display: flex; gap: 8px; padding: 5px 0; font-size: 11.5px;
    border-top: 1px solid var(--line); color: var(--muted); }
  .audit-row .a { color: var(--text); }
  .audit-row .w { margin-left: auto; white-space: nowrap; }
  .audit-row .w.deny { color: var(--danger-text); }
  .sub-board { margin: 0 0 16px; }
  .sub-board .sub-row .stat { font-size: 11px; color: var(--muted); }
  /* =====================================================================
     U10 · 收尾波次（规格 docs/design/issues/U10-closing-sweep.md）
       - 左栏收起（原型 `.app.collapsed` + `--rail-min:64px`，P:54/62/84–94）
       - 左栏断连行（U01a-S21 改后的文字：清空 + 带原因的重连控件）
       - 分组头的 `+`（U01a-S05：建进分组）
       - Issues 行 / Actions 运行行 / Code 逐文件 last-touch / 单文件视图 /
         About 的 Languages / Forks 的诚实能力句
     颜色仍然只用既有 token；这里不新增主题色。
     ===================================================================== */
  :root { --rail-min: 64px; }
  body.shell.collapsed { grid-template-columns: var(--rail-min) minmax(0, 1fr); }
  /* 原型 P:60–64：开关是轨道右缘的一颗 22px 圆钮，图标随 --tr 旋转。 */
  .rail-toggle { position: absolute; right: -11px; top: 18px; width: 22px; height: 22px;
    border-radius: 999px; border: 1px solid var(--line); background: var(--bg);
    color: var(--muted); display: grid; place-items: center; z-index: 3;
    box-shadow: 0 1px 2px rgb(0 0 0 / 6%); cursor: pointer; }
  .rail-toggle:hover { background: var(--bg-muted); color: var(--text); }
  .rail-toggle svg { transition: transform var(--tr); }
  /* 收起后（P:84–94）：段头隐藏、行只留头像/瓦片、文字与计数收起、顶行竖排以放进 64px。 */
  body.shell.collapsed .rail-toggle { top: 14px; }
  body.shell.collapsed .rail-toggle svg { transform: rotate(180deg); }
  body.shell.collapsed .crail-top { flex-direction: column; align-items: center; gap: 4px;
    padding: 12px 0 6px; }
  body.shell.collapsed .crail-top .spacer { display: none; }
  body.shell.collapsed .crail-sec { display: none; }
  body.shell.collapsed .cbot, body.shell.collapsed .cgroup,
  body.shell.collapsed .crepo { justify-content: center; padding: 7px 0; gap: 0; }
  body.shell.collapsed .cbot .mid, body.shell.collapsed .cgroup .mid,
  body.shell.collapsed .crepo .mid, body.shell.collapsed .cbot .right,
  body.shell.collapsed .cgroup .right, body.shell.collapsed .crepo .cnt,
  body.shell.collapsed .crepo .icnt { display: none; }
  body.shell.collapsed .folder-h { justify-content: center; padding: 6px 0; }
  body.shell.collapsed .folder-h .fn, body.shell.collapsed .folder-h .fcnt,
  body.shell.collapsed .folder-row .folder-add { display: none; }
  body.shell.collapsed .crail-foot { flex-direction: column; gap: 6px; padding: 10px 0 12px; }
  body.shell.collapsed .crail-me { justify-content: center; padding: 0; }
  body.shell.collapsed .crail-me .me-t { display: none; }
  body.shell.collapsed #rail-connect { display: none; }
  /* 断连行：一条带原因的横幅（不是空态、不遮住顶行/页脚）。 */
  .rail-offline { margin: 2px 8px 6px; padding: 8px 10px; border-radius: 9px;
    border: 1px solid var(--danger); background: rgb(248 81 73 / 10%);
    color: var(--danger-text); font-size: 11.5px; line-height: 16px; flex: none; }
  .rail-offline[hidden] { display: none; }
  .rail-offline .why { display: block; margin-bottom: 6px; }
  .rail-offline button { font: inherit; font-size: 11.5px; padding: 2px 10px;
    border-radius: 999px; border: 1px solid var(--danger); background: none;
    color: var(--danger-text); cursor: pointer; }
  .rail-offline button:hover { background: rgb(248 81 73 / 16%); }
  body.shell.collapsed .rail-offline { margin: 2px 4px 6px; padding: 6px 4px;
    text-align: center; }
  body.shell.collapsed .rail-offline .why { display: none; }
  body.shell.collapsed .rail-offline button { padding: 2px 6px; font-size: 11px; }
  /* 分组头的 `+`：与段头那颗同一套 20px/6px 语言（原型 P:864–865）。 */
  .folder-row { display: flex; align-items: center; gap: 2px; }
  .folder-row .folder-h { flex: 1; min-width: 0; }
  .folder-row .folder-add { width: 20px; height: 20px; border-radius: 6px; flex: none;
    display: grid; place-items: center; color: var(--muted); font-size: 15px; line-height: 1;
    background: none; border: none; font: inherit; cursor: pointer; }
  .folder-row .folder-add:hover { background: var(--bg-muted); color: var(--text); }
  /* Issues 行（原型只画了空态；行按 `.sub-row` 的同一套语言写，没有原型像素可抄）。 */
  .iss { display: flex; align-items: flex-start; gap: 10px; padding: 10px 16px;
    border-bottom: 1px solid var(--line); transition: background .12s linear; }
  .iss:last-child { border-bottom: none; }
  .iss:hover { background: var(--row-hover); }
  .iss .num { flex: none; font-family: var(--mono); font-size: 12px; color: var(--muted);
    padding-top: 1px; }
  .iss .mid { min-width: 0; flex: 1; }
  .iss .title { display: block; font-size: 14px; font-weight: 600; color: var(--text);
    overflow-wrap: anywhere; }
  .iss .meta { margin-top: 3px; font-size: 12px; color: var(--muted); display: flex;
    gap: 8px; flex-wrap: wrap; align-items: center; }
  .iss .tag { font-size: 10.5px; padding: 0 6px; border-radius: 999px;
    background: var(--field); color: var(--muted); }
  .iss .lbl { margin-top: 2px; }
  .run-item .st.mut { color: var(--muted); }
  .run-item .run-av { width: 18px; height: 18px; border-radius: 54% 46% 48% 52% / 50% 56% 44% 50%;
    background: var(--av, #6A6BF5); display: inline-grid; place-items: center; gap: 3px; }
  .run-item .run-av i { width: 2px; height: 3px; border-radius: 999px; background: #101014; }
  .run-item .dur { font-family: var(--mono); font-size: 11.5px; }
  .run-more { width: 100%; border: 0; border-top: 1px solid var(--line); background: none;
    color: var(--link); font: inherit; font-size: 12.5px; padding: 10px; cursor: pointer; }
  .run-more[hidden] { display: none; }
  /* Code：逐文件 last-touch 三列（原型 P:1350–1361）。 */
  .cell-msg { font-size: 12.5px; color: var(--muted); overflow: hidden; white-space: nowrap;
    text-overflow: ellipsis; }
  .cell-msg b { color: var(--text); font-weight: 500; }
  .cell-age { text-align: right; font-size: 12.5px; color: var(--muted); white-space: nowrap;
    width: 150px; }
  /* 单文件视图：树点击 → repo.file 的内容（正文只进 textContent）。 */
  .fileview { margin-top: 16px; border: 1px solid var(--line); border-radius: 12px;
    overflow: hidden; }
  .fileview[hidden] { display: none; }
  .fileview-h { display: flex; align-items: center; gap: 8px; padding: 8px 16px;
    background: var(--field-alt); border-bottom: 1px solid var(--line); font-size: 13px;
    font-weight: 600; }
  .fileview-h .sub { margin-left: auto; font-weight: 400; font-size: 11.5px;
    color: var(--muted); }
  .fileview-h button { margin-left: 8px; font: inherit; font-size: 12px; padding: 2px 10px;
    border-radius: 999px; border: 1px solid var(--line); background: var(--bg);
    color: var(--text); cursor: pointer; }
  .fileview pre { margin: 0; padding: 12px 16px; max-height: 520px; overflow: auto;
    font-family: var(--mono); font-size: 12px; line-height: 19px; white-space: pre; }
  .fileview-note { margin: 0; padding: 8px 16px; border-top: 1px solid var(--line);
    font-size: 12px; color: var(--warn); }
  .fileview-note[hidden] { display: none; }
  /* About · Languages（原型 P:1390–1392 的 pbar + langlist）。 */
  .pbar { display: flex; height: 8px; border-radius: 999px; overflow: hidden;
    background: var(--field); margin: 6px 0 8px; }
  .pbar span { display: block; height: 100%; }
  .langlist { list-style: none; margin: 0; padding: 0; }
  .langlist li { display: flex; align-items: center; gap: 6px; font-size: 12px;
    line-height: 18px; color: var(--muted); }
  .ldot { width: 8px; height: 8px; border-radius: 50%; flex: none; }
  .langlist b { color: var(--text); font-weight: 500; }
  .langlist .pct { margin-left: auto; font-family: var(--mono); font-size: 11px; }
</style>
</head>
<body class="shell" id="app">
<aside class="rail crail" id="rail" aria-label="Bots、群聊与仓库">
  <!-- U10-S23 · 左栏收起（原型 `.app.collapsed` + `--rail-min:64px`，P:54/62/84–94）：
       开关是轨道右缘那颗 22px 圆钮，图标随 `--tr` 旋转；状态存
       `localStorage["postel.rail.collapsed"]`（与分组折叠同一个位置——服务端没有这个键）。 -->
  <button class="rail-toggle" id="rail-collapse" type="button" title="收起左栏"
          aria-label="收起左栏" aria-expanded="true" aria-controls="rail">
    <svg width="12" height="12" viewBox="0 0 16 16" fill="currentColor" aria-hidden="true"><path
      d="M9.78 3.22a.75.75 0 0 1 0 1.06L5.06 9l4.72 4.72a.75.75 0 1 1-1.06 1.06l-5.25-5.25a.75.75
        0 0 1 0-1.06l5.25-5.25a.75.75 0 0 1 1.06 0Z"/></svg>
  </button>
  <!-- U01c · 左栏顶行（原型 P:1019–1024）：spacer + 搜索 / 通知 / `+`，三个 32px 圆钮。
       U01a 的品牌块是替代品（原型左栏没有品牌），U01c 按原型换回来（规格 §3.1 / D5）。
       三颗钮都同时有 `title` 与 `aria-label`（U01a-S27）。 -->
  <div class="crail-top">
    <span class="spacer" aria-hidden="true"></span>
    <button class="crail-ibtn" id="rail-search-btn" type="button" title="搜索"
            aria-label="搜索" aria-expanded="false" aria-controls="rail-search">
      <svg width="15" height="15" viewBox="0 0 16 16" fill="currentColor"
        aria-hidden="true"><path
        d="M10.68 11.74a6 6 0 0 1-7.922-8.982 6 6 0 0 1 8.982 7.922l3.04 3.04a.749.749 0 0 1
          -.326 1.275.749.749 0 0 1-.734-.215ZM11.5 7a4.499 4.499 0 1 0-8.997 0A4.499 4.499 0
          0 0 11.5 7Z"/></svg></button>
    <button class="crail-ibtn" id="rail-notify" type="button" title="通知"
            aria-label="通知" aria-expanded="false" aria-controls="rail-notify-pop">
      <svg width="15" height="15" viewBox="0 0 16 16" fill="currentColor"
        aria-hidden="true"><path
        d="M8 16a2 2 0 0 0 1.985-1.75c.017-.137-.097-.25-.235-.25h-3.5c-.138 0-.252.113-.235.25A2
          2 0 0 0 8 16ZM3 5a5 5 0 0 1 10 0v2.947c0 .05.015.098.042.139l1.703 2.555A1.519 1.519 0
          0 1 13.482 13H2.518a1.516 1.516 0 0 1-1.263-2.36l1.703-2.554A.255.255 0 0 0 3
          7.947Z"/></svg><span class="crail-badge" id="rail-notify-count" hidden></span></button>
    <button class="crail-ibtn" id="new-menu" type="button" title="新建" aria-label="新建"
            aria-haspopup="menu" aria-expanded="false" aria-controls="newmenu">
      <svg width="15" height="15" viewBox="0 0 16 16" fill="currentColor" aria-hidden="true"><path
        d="M7.75 2a.75.75 0 0 1 .75.75V7h4.25a.75.75 0 0 1 0 1.5H8.5v4.25a.75.75 0 0 1-1.5
          0V8.5H2.75a.75.75 0 0 1 0-1.5H7V2.75A.75.75 0 0 1 7.75 2Z"/></svg>
    </button>
  </div>
  <!-- U01c-S11 的搜索：原型只画了那颗钮、没有输入框（P:1021），所以筛选面是**实现出来的**
       （规格 §3.2）。它筛的是已经在内存里的三段行，不发帧（D3）。 -->
  <div class="crail-search" id="rail-search" hidden>
    <input id="rail-search-input" type="search" placeholder="搜索 Bot、群聊、仓库"
           aria-label="搜索左栏" autocomplete="off" spellcheck="false">
  </div>
  <!-- U01c-S11 的通知：真实计数（每个仓库的 `local_only` 候选之和）或诚实空态。 -->
  <div class="crail-pop" id="rail-notify-pop" role="dialog" aria-label="通知" hidden>
    <div class="crail-pop-h">待审变更</div>
    <div id="rail-notify-body"></div>
  </div>
  <!-- U01a-S21（U10 改后的文字）· 断连行：三段**清空**旧行（陈旧数据当新鲜是 S18 的教训），
       并在同一位置给出**原因**与一个显式的**重连**控件。它不是空态——`data-state` 仍是
       `disconnected`，所以页面不会说「没有 Bot」。 -->
  <div class="rail-offline" id="rail-offline" role="status" aria-live="polite" hidden>
    <span class="why" id="rail-offline-why">内核不可达</span>
    <button type="button" id="rail-offline-retry">重连</button>
  </div>
  <div class="newmenu" id="newmenu" role="menu" aria-label="新建" hidden>
    <input class="newmenu-search" id="newmenu-search" type="text" placeholder="至: 搜索"
           aria-label="搜索新建项" autocomplete="off" spellcheck="false">
    <button class="newmenu-item" type="button" role="menuitem" data-new="bot"><span class="mi"
      aria-hidden="true">+</span>新建 Bot</button>
    <!-- Q12：导入属于 M5 —— 禁用条目 + M5 标签，不是"点了弹占位 toast"。 -->
    <button class="newmenu-item" type="button" role="menuitem" data-new="import" disabled
            aria-disabled="true" title="导入智能体属于 M5"><span class="mi"
              aria-hidden="true">⇩</span>导入智能体<span class="m5">M5</span></button>
    <button class="newmenu-item" type="button" role="menuitem" data-new="group"><span class="mi"
      aria-hidden="true">◎</span>新建群聊</button>
    <button class="newmenu-item" type="button" role="menuitem" data-new="folder"><span class="mi"
      aria-hidden="true">▣</span>新建分组</button>
    <button class="newmenu-item" type="button" role="menuitem" data-new="repo"><span class="mi"
      aria-hidden="true">▤</span>添加仓库</button>
    <div class="newmenu-empty" id="newmenu-empty" hidden>没有匹配的条目</div>
  </div>
  <div class="crail-body">
    <!-- 左栏三段（规格 D1）：Bots（含分组，可折叠）/ 群聊 / 仓库。每段的 data-state 归**段**所有，
         行容器只是容器——显隐由上面的 CSS 决定，JS 只写 data-state（T8）。 -->
    <section class="rail-sec" id="sec-bots" data-state="loading" aria-live="polite">
      <div class="crail-sec">Bots<button class="csec-add" id="new-bot" type="button"
        title="新建 Bot" aria-label="新建 Bot">+</button></div>
      <div class="crail-list" id="rail-bots-list"></div>
      <p class="rail-state" id="rail-bots-state">正在加载…</p>
      <p class="rail-empty" id="rail-bots-empty">还没有 Bot。</p>
      <div class="rail-empty-act"><button id="rail-bots-add" type="button">新建 Bot</button></div>
      <p class="rail-nomatch" id="rail-bots-nomatch">没有匹配的 Bot</p>
      <p class="rail-error" id="rail-bots-error" role="alert"></p>
    </section>
    <section class="rail-sec" id="sec-groups" data-state="loading" aria-live="polite">
      <div class="crail-sec">群聊<button class="csec-add" id="new-group-inline" type="button"
        title="新建群聊" aria-label="新建群聊">+</button></div>
      <div class="crail-list" id="rail-groups-list"></div>
      <p class="rail-state" id="rail-groups-state">正在加载…</p>
      <p class="rail-empty" id="rail-groups-empty">还没有群聊。</p>
      <div class="rail-empty-act"><button id="rail-groups-add" type="button">新建群聊</button></div>
      <p class="rail-nomatch" id="rail-groups-nomatch">没有匹配的群聊</p>
      <p class="rail-error" id="rail-groups-error" role="alert"></p>
    </section>
    <section class="rail-sec" id="sec-repos" data-state="loading" aria-live="polite">
      <div class="crail-sec">仓库</div>
      <div class="crail-list" id="rail-repos-list"></div>
      <p class="rail-state" id="rail-repos-state">正在加载…</p>
      <p class="rail-empty" id="rail-repos-empty">还没有绑定仓库。</p>
      <div class="rail-empty-act"><button id="rail-repos-add" type="button">添加仓库</button></div>
      <p class="rail-nomatch" id="rail-repos-nomatch">没有匹配的仓库</p>
      <p class="rail-error" id="rail-repos-error" role="alert"></p>
    </section>
  </div>
  <!-- U07 · 左栏页脚（原型 P:1078–1085）。三件东西：本机身份 / 连接应用 / 设置齿轮。
       **设置只有这一个入口**（U07-S21）：全局设置是这个对话框，不是 Bot 页里的 tab。
       `连接应用` 没有帧（规格 §7.7）→ 真 disabled + M5 标签，不是"点了弹占位提示"（D29）。
       本机身份显示内核的真实身份（loopback-only → `local`），不抄原型的 fixture 名字。 -->
  <div class="crail-foot" id="rail-foot">
    <button class="crail-me" id="rail-me" type="button" title="本机用户"
            aria-label="本机用户：local"><span class="me-av">本</span><span
              class="me-t">local</span></button>
    <button class="crail-connect" id="rail-connect" type="button" disabled
            aria-disabled="true" title="连接应用属于 M5"><svg width="13" height="13"
              viewBox="0 0 16 16" fill="currentColor" aria-hidden="true"><path
                d="M7.775 3.275a.75.75 0 0 0 1.06 1.06l1.25-1.25a2 2 0 1 1 2.83 2.83l-2.5 2.5a2
                  2 0 0 1-2.83 0 .75.75 0 0 0-1.06 1.06 3.5 3.5 0 0 0 4.95 0l2.5-2.5a3.5 3.5 0 0
                  0-4.95-4.95l-1.25 1.25Z"/><path
                d="M8.225 12.725a.75.75 0 0 0-1.06-1.06l-1.25 1.25a2 2 0 1 1-2.83-2.83l2.5-2.5a2
                  2 0 0 1 2.83 0 .75.75 0 0 0 1.06-1.06 3.5 3.5 0 0 0-4.95 0l-2.5 2.5a3.5 3.5 0 0
                  0 4.95 4.95l1.25-1.25Z"/></svg>连接应用<span class="m5">M5</span></button>
    <button class="crail-ibtn" id="open-settings" type="button" title="设置" aria-label="设置"
            aria-haspopup="dialog" aria-expanded="false" aria-controls="settings-modal"><svg
              width="15" height="15" viewBox="0 0 16 16" fill="currentColor"
              aria-hidden="true"><path
                d="M8 0a1.75 1.75 0 0 1 1.75 1.75v.3c.48.13.94.32 1.36.56l.21-.21a1.75 1.75 0 0 1
                  2.47 2.47l-.21.21c.24.42.43.88.56 1.36h.3a1.75 1.75 0 0 1 0 3.5h-.3c-.13.48-.32.94
                  -.56 1.36l.21.21a1.75 1.75 0 0 1-2.47 2.47l-.21-.21c-.42.24-.88.43-1.36.56v.3a1.75
                  1.75 0 0 1-3.5 0v-.3a6.3 6.3 0 0 1-1.36-.56l-.21.21a1.75 1.75 0 0 1-2.47-2.47l.21
                  -.21a6.3 6.3 0 0 1-.56-1.36h-.3a1.75 1.75 0 0 1 0-3.5h.3c.13-.48.32-.94.56-1.36
                  l-.21-.21a1.75 1.75 0 0 1 2.47-2.47l.21.21c.42-.24.88-.43 1.36-.56v-.3A1.75 1.75 0
                  0 1 8 0Zm0 4.5a3.5 3.5 0 1 0 0 7 3.5 3.5 0 0 0 0-7Z"/></svg></button>
  </div>
</aside>
<div class="main" id="main-pane" data-view="none">
  <section class="shell-view" id="view-empty">
    <div class="view-empty-box">
      <div class="big">从左侧选一个 Bot、群聊或仓库</div>
      选中之后这里显示它的对话；仓库会打开以 Bots 为第一个 tab 的仓库视图。
    </div>
  </section>
  <section class="shell-view" id="view-bot">
    <!-- U02 · Bot 对话页：原型 `.rkb` 的网格（对话列 + 344px 右栏，P:890）；右栏收起由 U01b
         的 `body.side-hidden` 规则撑宽对话列，本刀**不重复实现**收起逻辑。
         `#rkc-sub` / `#rkc-perm` 保留（U01a 的壳断言按它们读「分组」与「权限」），但视觉上
         让位给原型那颗居中胶囊：胶囊里只有头像 + 名字 + 状态（P:941–945），这两段文字进
         屏幕阅读器可见、视觉隐藏的节点，信息不丢、版式与原型一致。 -->
    <div class="rkb" id="bot-rkb">
      <div class="rkb-chat">
        <button class="crail-ibtn side-toggle chat-float on" id="side-toggle-bot" data-side="bot"
                type="button" title="收起右侧栏" aria-label="收起右侧栏" aria-expanded="true"
                aria-controls="bot-panel">
          <svg width="15" height="15" viewBox="0 0 16 16" fill="currentColor"
            aria-hidden="true"><path
            d="M1.75 0h12.5C15.216 0 16 .784 16 1.75v12.5A1.75 1.75 0 0 1 14.25 16H1.75A1.75 1.75 0
              0 1 0 14.25V1.75C0 .784.784 0 1.75 0ZM1.5 1.75v12.5c0
              .138.112.25.25.25H9.5v-13H1.75a.25.25 0 0 0-.25.25Zm9.5-1.25v13h4.25a.25.25 0 0 0
              .25-.25V1.75a.25.25 0 0 0-.25-.25Z"/></svg>
        </button>
        <div class="rkb-thread" id="bot-thread" role="log" aria-live="polite"
             aria-label="对话">
          <div class="chat-pill">
            <span class="rkb-av" id="rkc-av" aria-hidden="true">
              <i class="e"></i><i class="e"></i></span>
            <span class="nm" id="rkc-name"></span>
            <span class="st" id="rkc-status" data-state="idle" title="当前回合状态">空闲</span>
            <span class="sr-only" id="rkc-sub"></span>
            <span class="sr-only" id="rkc-perm"></span>
          </div>
          <div class="rkb-empty-thread" id="bot-thread-empty" hidden>
            <div class="t2" id="bot-empty-title"></div>
            <div id="bot-empty-body"></div>
          </div>
        </div>
        <div class="rkb-jump" id="bot-jump" hidden>
          <button type="button" id="bot-jump-btn">↓ 跳到最新</button>
        </div>
        <!-- U08-S06：墓碑横幅。删除之后这里只剩历史；输入条/发送/提及都带原因地禁用。 -->
        <div class="rkb-tombstone" id="rkc-tombstone" role="status" hidden></div>
        <div class="rkb-composer">
          <!-- U03：已选提及的 chip 行（规格 D2；空时 hidden）与向上弹出的候选面板（D3）。 -->
          <div class="rkb-mentions" id="rkc-mentions" aria-label="已提及的 Bot" hidden></div>
          <div class="rkb-pick" id="rkc-pick" role="listbox" aria-label="提及 Bot" hidden></div>
          <div class="rkb-pill">
            <button class="rkb-plus" id="bot-plus" type="button" disabled
                    title="添加上下文属于 M5：内核还没有附件帧"
                    aria-label="添加内容（M5）">
              <svg width="16" height="16" viewBox="0 0 16 16" fill="currentColor"
                aria-hidden="true"><path d="M7.75 2a.75.75 0 0 1 .75.75V7h4.25a.75.75 0 0 1 0
                  1.5H8.5v4.25a.75.75 0 0 1-1.5 0V8.5H2.75a.75.75 0 0 1 0-1.5H7V2.75A.75.75 0 0 1
                  7.75 2Z"/></svg>
            </button>
            <textarea class="rkb-input" id="rkc-input" rows="1" placeholder="给 Bot 发消息"
                      aria-label="消息输入框" autocomplete="off"></textarea>
            <button class="rkb-send" id="rkc-send" type="button" title="发送" aria-label="发送"
                    data-icon="send">
              <svg width="15" height="15" viewBox="0 0 16 16" fill="currentColor"
                aria-hidden="true" data-icon="send"><path d="M8 13.5a.75.75 0 0 1-.75-.75V5.56L5.03
                  7.78a.75.75 0 0 1-1.06-1.06l3.5-3.5a.75.75 0 0 1 1.06 0l3.5 3.5a.75.75 0 1
                  1-1.06 1.06L8.75 5.56v7.19a.75.75 0 0 1-.75.75Z"/></svg>
              <svg width="10" height="10" viewBox="0 0 10 10" aria-hidden="true"
                data-icon="stop" hidden><rect x="1" y="1" width="8" height="8" rx="1.5"
                  fill="currentColor"/></svg>
            </button>
          </div>
        </div>
      </div>
      <aside class="rkb-panel" id="bot-panel" aria-label="右侧栏">
        <div class="rkb-tabs" id="bot-tabs" aria-label="右侧栏">
          <button class="rkb-tab on" type="button" data-rtab="ws"
                  aria-current="page">工作区</button>
          <button class="rkb-tab" type="button" data-rtab="subs">提交</button>
          <button class="rkb-tab" type="button" data-rtab="mem">记忆</button>
          <button class="rkb-tab" type="button" data-rtab="routines">例程</button>
          <button class="rkb-tab" type="button" data-rtab="apps">应用</button>
          <button class="rkb-tab" type="button" data-rtab="settings">设置</button>
        </div>
        <div class="rkb-pane on" role="region" data-rpane="ws" id="rp-ws"></div>
        <div class="rkb-pane" role="region" data-rpane="subs" id="rp-subs"></div>
        <div class="rkb-pane" role="region" data-rpane="mem" id="rp-mem"></div>
        <div class="rkb-pane" role="region" data-rpane="routines" id="rp-routines"></div>
        <div class="rkb-pane" role="region" data-rpane="apps" id="rp-apps"></div>
        <div class="rkb-pane" role="region" data-rpane="settings" id="rp-settings"></div>
      </aside>
    </div>
  </section>
  <section class="shell-view" id="view-group">
    <!-- U02 · 群聊：同一个 thread 组件（`.grp-thread` + 同一个渲染器），右侧是群聊信息栏。
         `#grp-name` / `#grp-sub` 嵌在胶囊里（U01b 的创建断言按它们读名字与成员数），
         `#gp-meta` 是原型那颗系统 chip（P:1134）。 -->
    <div class="grp-shell">
      <div class="rkb-chat">
        <button class="crail-ibtn side-toggle chat-float on" id="side-toggle-group"
                data-side="bot" type="button" title="收起右侧栏" aria-label="收起右侧栏"
                aria-expanded="true" aria-controls="grp-info">
          <svg width="15" height="15" viewBox="0 0 16 16" fill="currentColor"
            aria-hidden="true"><path
            d="M1.75 0h12.5C15.216 0 16 .784 16 1.75v12.5A1.75 1.75 0 0 1 14.25 16H1.75A1.75 1.75 0
              0 1 0 14.25V1.75C0 .784.784 0 1.75 0ZM1.5 1.75v12.5c0
              .138.112.25.25.25H9.5v-13H1.75a.25.25 0 0 0-.25.25Zm9.5-1.25v13h4.25a.25.25 0 0 0
              .25-.25V1.75a.25.25 0 0 0-.25-.25Z"/></svg>
        </button>
        <div class="grp-thread" id="grp-thread" role="log" aria-live="polite" aria-label="群聊对话">
          <div class="grp-headpill">
            <span class="gav" id="grp-gav" aria-hidden="true"></span>
            <span class="nm" id="gp-title"><span id="grp-name"></span></span>
            <span class="sr-only" id="grp-sub"></span>
          </div>
          <div class="rkb-empty-thread" id="grp-thread-empty" hidden>
            <div class="t2" id="grp-empty-title"></div>
            <div id="grp-empty-body"></div>
          </div>
        </div>
        <div class="rkb-jump" id="grp-jump" hidden>
          <button type="button" id="grp-jump-btn">↓ 跳到最新</button>
        </div>
        <div class="rkb-composer">
          <!-- U03：已选提及的 chip 行（规格 D2；空时 hidden）与向上弹出的候选面板（D3）。 -->
          <div class="rkb-mentions" id="grp-mentions" aria-label="已提及的 Bot" hidden></div>
          <div class="rkb-pick" id="grp-pick" role="listbox" aria-label="提及 Bot" hidden></div>
          <div class="rkb-pill">
            <span class="rkb-route" id="grp-route" title="这条消息会交给谁"></span>
            <textarea class="rkb-input" id="grp-input" rows="1" placeholder="给群聊发消息"
                      aria-label="消息输入框" autocomplete="off"></textarea>
            <button class="rkb-send" id="grp-send" type="button" title="发送" aria-label="发送"
                    data-icon="send">
              <svg width="15" height="15" viewBox="0 0 16 16" fill="currentColor"
                aria-hidden="true" data-icon="send"><path d="M8 13.5a.75.75 0 0 1-.75-.75V5.56L5.03
                  7.78a.75.75 0 0 1-1.06-1.06l3.5-3.5a.75.75 0 0 1 1.06 0l3.5 3.5a.75.75 0 1
                  1-1.06 1.06L8.75 5.56v7.19a.75.75 0 0 1-.75.75Z"/></svg>
              <svg width="10" height="10" viewBox="0 0 10 10" aria-hidden="true"
                data-icon="stop" hidden><rect x="1" y="1" width="8" height="8" rx="1.5"
                  fill="currentColor"/></svg>
            </button>
          </div>
        </div>
      </div>
      <aside class="grp-info" id="grp-info" aria-label="群聊信息">
        <div class="grp-fhead">群聊信息</div>
        <div class="grp-fbody">
          <div class="grp-kv"><span>名称</span><b id="gi-name"></b></div>
          <div class="grp-kv"><span>成员</span><b id="gi-members"></b></div>
          <div class="grp-kv"><span>关联仓库</span><b id="gi-repo">未关联仓库</b></div>
          <span class="rkb-sys" id="gp-meta">群聊</span>
        </div>
      </aside>
    </div>
  </section>
  <section class="shell-view" id="view-repo" data-tab="bots">
    <!-- U04 · 仓库 chrome（原型 `.gtop` P:1287–1298 / 紧凑版 P:656–667）：
         24×24 字母块 + `owner / repo` 面包屑 + 可见性胶囊 + 右对齐搜索。
         数据全部来自 `repo.get`；没有绑定时显示占位符而不是编造名字。 -->
    <div class="gtop" id="repo-gtop">
      <span class="gtile" id="gtop-tile" aria-hidden="true">·</span>
      <div class="crumb">
        <span class="o" id="gtop-owner">—</span><span class="sep">/</span>
        <span class="r" id="gtop-repo">—</span>
        <span class="vis" id="gtop-vis" hidden>local</span>
      </div>
     <div class="gtop-right">
        <!-- U06 / Q11：收件箱的仓库内入口。**放在搜索左边**是刻意的：U04-S02 量「搜索框贴着
             右边缘」，把它放到搜索右边就会把那条已完成的对照弄红。它不是第 9 个 tab
             （U04-S01/S04 冻结了 8 个），是仓库级的链接 + 计数。 -->
        <button class="repo-inbox-pill" type="button" id="repo-inbox-link" data-inbox
                data-source="submission.list#counts" title="打开这个仓库的变更收件箱">
          收件箱<span class="cn" id="repo-inbox-count" hidden></span>
        </button>
       <div class="search">
          <svg class="oct" viewBox="0 0 16 16" width="14" height="14" aria-hidden="true"><path
            d="M10.68 11.74a6 6 0 0 1-7.922-8.982 6 6 0 0 1 8.982 7.922l3.04 3.04a.749.749 0 0
              1-.326 1.275.749.749 0 0 1-.734-.215ZM11.5 7a4.499 4.499 0 1 0-8.997 0A4.499 4.499 0
              0 0 11.5 7Z"/></svg>
          <input id="repo-search" type="search" placeholder="搜索仓库" aria-label="筛选当前页的列表"
            autocomplete="off">
        </div>
      </div>
    </div>
    <!-- 断连横幅（U04-S12）：只在 `body.repo-offline` 时出现；下面的内容保持最后一次渲染，
         标签栏仍然可用（不做白屏，也不假装还在读）。 -->
    <div class="repo-offline" id="repo-offline" role="status" aria-live="polite" hidden>
      内核不可达：下面显示的是最后一次读到的内容，点这里
      <button type="button" id="repo-offline-retry">重连</button>
    </div>
    <!-- 一级 tab：名字与顺序按 03-ui-spec §7 / 原型 P:1301–1308，
          **Bots 是第一个且默认**（D14/D20）。
         图标在名字前面（与原型同序）；计数 `.cn` 由 JS 只在真源存在时追加，静态标记里一个字都不写
         （U04-S06：没有真源的 tab 不装「0」）。 -->
    <nav class="repo-tabs" id="repo-tabs" role="tablist" aria-label="仓库视图">
      <button class="repo-tab on" type="button" role="tab" id="tab-bots" aria-selected="true"
        aria-controls="pg-bots" data-tab="bots"><svg class="oct" viewBox="0 0 16 16" width="16"
        height="16" aria-hidden="true"><path
        d="M8 0a.75.75 0 0 1 .75.75V2h2.5A3.75 3.75 0 0 1 15 5.75v5.5A3.75 3.75 0 0 1 11.25
          15h-6.5A3.75 3.75 0 0 1 1 11.25v-5.5A3.75 3.75 0 0 1 4.75 2h2.5V.75A.75.75 0 0 1 8
          0ZM4.75 3.5A2.25 2.25 0 0 0 2.5 5.75v5.5a2.25 2.25 0 0 0 2.25 2.25h6.5a2.25 2.25 0 0 0
          2.25-2.25v-5.5a2.25 2.25 0 0 0-2.25-2.25h-6.5ZM6 7.25a1 1 0 1 1 0 2 1 1 0 0 1 0-2Zm4 0a1
          1 0 1 1 0 2 1 1 0 0 1 0-2Z"/></svg>Bots<span class="live"
          aria-hidden="true"></span></button>
      <button class="repo-tab" type="button" role="tab" id="tab-code" aria-selected="false"
        aria-controls="pg-code" data-tab="code"><svg class="oct" viewBox="0 0 16 16" width="16"
        height="16" aria-hidden="true"><path
        d="M0 1.75C0 .784.784 0 1.75 0h12.5C15.216 0 16 .784 16 1.75v12.5A1.75 1.75 0 0 1 14.25
          16H1.75A1.75 1.75 0 0 1 0 14.25Zm1.75-.25a.25.25 0 0 0-.25.25v12.5c0
          .138.112.25.25.25H4.5v-13Zm4.25 0v13h6.5a.25.25 0 0 0 .25-.25V1.75a.25.25 0 0
          0-.25-.25Z"/></svg>Code</button>
      <button class="repo-tab" type="button" role="tab" id="tab-issues" aria-selected="false"
        aria-controls="pg-issues" data-tab="issues"><svg class="oct" viewBox="0 0 16 16" width="16"
        height="16" aria-hidden="true"><path d="M8 9.5a1.5 1.5 0 1 0 0-3 1.5 1.5 0 0 0 0 3Z"/><path
        d="M8 0a8 8 0 1 1 0 16A8 8 0 0 1 8 0ZM1.5 8a6.5 6.5 0 1 0 13 0 6.5 6.5 0 0 0-13
          0Z"/></svg>Issues</button>
      <button class="repo-tab" type="button" role="tab" id="tab-pulls" aria-selected="false"
        aria-controls="pg-pulls" data-tab="pulls"><svg class="oct" viewBox="0 0 16 16" width="16"
        height="16" aria-hidden="true"><path
        d="M1.5 3.25a2.25 2.25 0 1 1 3 2.122v5.256a2.251 2.251 0 1 1-1.5 0V5.372A2.25 2.25 0 0 1
          1.5 3.25Zm5.677-.177L9.573.677A.25.25 0 0 1 10 .854V2.5h1A2.5 2.5 0 0 1 13.5
          5v5.628a2.251 2.251 0 1 1-1.5 0V5a1 1 0 0 0-1-1h-1v1.646a.25.25 0 0 1-.427.177L7.177
          3.427a.25.25 0 0 1 0-.354Z"/></svg>Pull requests</button>
      <button class="repo-tab" type="button" role="tab" id="tab-actions" aria-selected="false"
        aria-controls="pg-actions" data-tab="actions"><svg class="oct" viewBox="0 0 16 16"
        width="16" height="16" aria-hidden="true"><path
        d="M8 0a8 8 0 1 1 0 16A8 8 0 0 1 8 0ZM1.5 8a6.5 6.5 0 1 0 13 0 6.5 6.5 0 0 0-13
          0Zm4.879-2.773 4.264 2.559a.25.25 0 0 1 0 .428l-4.264 2.559A.25.25 0 0 1 6
          10.559V5.442a.25.25 0 0 1 .379-.215Z"/></svg>Actions</button>
      <button class="repo-tab" type="button" role="tab" id="tab-projects" aria-selected="false"
        aria-controls="pg-projects" data-tab="projects"><svg class="oct" viewBox="0 0 16 16"
        width="16" height="16" aria-hidden="true"><path
        d="M1.75 0h12.5C15.216 0 16 .784 16 1.75v12.5A1.75 1.75 0 0 1 14.25 16H1.75A1.75 1.75 0 0 1
          0 14.25V1.75C0 .784.784 0 1.75 0ZM1.5 1.75v12.5c0 .138.112.25.25.25h12.5a.25.25 0 0 0
          .25-.25V1.75a.25.25 0 0 0-.25-.25H1.75a.25.25 0 0 0-.25.25ZM3.75 6h.5a.75.75 0 0 1 0
          1.5h-.5a.75.75 0 0 1 0-1.5ZM3 3.75A.75.75 0 0 1 3.75 3h.5a.75.75 0 0 1 0 1.5h-.5A.75.75 0
          0 1 3 3.75ZM3.75 9h.5a.75.75 0 0 1 0 1.5h-.5a.75.75 0 0 1 0-1.5ZM3.75 12h.5a.75.75 0 0 1
          0 1.5h-.5a.75.75 0 0 1 0-1.5Zm4-6h4.5a.75.75 0 0 1 0 1.5h-4.5a.75.75 0 0 1 0-1.5Zm0
          3h4.5a.75.75 0 0 1 0 1.5h-4.5a.75.75 0 0 1 0-1.5Zm0 3h4.5a.75.75 0 0 1 0 1.5h-4.5a.75.75
          0 0 1 0-1.5Z"/></svg>Projects</button>
      <button class="repo-tab" type="button" role="tab" id="tab-security" aria-selected="false"
        aria-controls="pg-security" data-tab="security"><svg class="oct" viewBox="0 0 16 16"
        width="16" height="16" aria-hidden="true"><path
        d="M7.467.133a1.748 1.748 0 0 1 1.066 0l5.25 1.68A1.75 1.75 0 0 1 15 3.48V7c0 1.566-.32
          3.182-1.303 4.682-.983 1.498-2.585 2.813-5.032 3.855a1.7 1.7 0 0 1-1.33
          0c-2.447-1.042-4.049-2.357-5.032-3.855C1.32 10.182 1 8.566 1 7V3.48a1.75 1.75 0 0 1
          1.217-1.667Z"/></svg>Security and quality</button>
      <button class="repo-tab" type="button" role="tab" id="tab-insights" aria-selected="false"
        aria-controls="pg-insights" data-tab="insights"><svg class="oct" viewBox="0 0 16 16"
        width="16" height="16" aria-hidden="true"><path
        d="M1.5 1.75V13.5h13.75a.75.75 0 0 1 0 1.5H.75a.75.75 0 0 1-.75-.75V1.75a.75.75 0 0 1 1.5
          0Zm14.28 2.53-5.25 5.25a.75.75 0 0 1-1.06 0L7 7.06 4.28 9.78a.751.751 0 0
          1-1.042-.018.751.751 0 0 1-.018-1.042l3.25-3.25a.75.75 0 0 1 1.06 0L10
          7.94l4.72-4.72a.751.751 0 0 1 1.042.018.751.751 0 0 1 .018
          1.042Z"/></svg>Insights</button>
    </nav>
    <div class="repo-page" id="pg-bots" role="tabpanel" aria-labelledby="tab-bots"
      data-state="idle">
      <div class="repo-chat">
        <div class="repo-chat-top">
          <div class="grp-headpill">
            <span class="gav" id="rp-gav" aria-hidden="true"></span>
            <span class="nm" id="rp-title"></span>
            <span class="rp-sub" id="rp-meta"></span>
          </div>
        </div>
        <div class="grp-thread" id="rp-thread" role="log" aria-live="polite"
             aria-label="仓库群聊">
          <div class="rkb-empty-thread" id="rp-thread-empty" hidden>
            <div class="t2" id="rp-empty-title"></div>
            <div id="rp-empty-body"></div>
          </div>
        </div>
        <div class="rkb-jump" id="rp-jump" hidden>
          <button type="button" id="rp-jump-btn">↓ 跳到最新</button>
        </div>
        <div class="rkb-composer">
          <!-- U03：已选提及的 chip 行（规格 D2；空时 hidden）与向上弹出的候选面板（D3）。 -->
          <div class="rkb-mentions" id="rp-mentions" aria-label="已提及的 Bot" hidden></div>
          <div class="rkb-pick" id="rp-pick" role="listbox" aria-label="提及 Bot" hidden></div>
          <div class="rkb-pill">
            <span class="rkb-route" id="rp-route" title="这条消息会交给谁"></span>
            <textarea class="rkb-input" id="rp-input" rows="1"
                      placeholder="给这个仓库的 Bot 发消息" aria-label="消息输入框"
                      autocomplete="off"></textarea>
            <button class="rkb-send" id="rp-send" type="button" title="发送" aria-label="发送"
                    data-icon="send">
              <svg width="15" height="15" viewBox="0 0 16 16" fill="currentColor"
                aria-hidden="true" data-icon="send"><path d="M8 13.5a.75.75 0 0 1-.75-.75V5.56L5.03
                  7.78a.75.75 0 0 1-1.06-1.06l3.5-3.5a.75.75 0 0 1 1.06 0l3.5 3.5a.75.75 0 1
                  1-1.06 1.06L8.75 5.56v7.19a.75.75 0 0 1-.75.75Z"/></svg>
              <svg width="10" height="10" viewBox="0 0 10 10" aria-hidden="true"
                data-icon="stop" hidden><rect x="1" y="1" width="8" height="8" rx="1.5"
                  fill="currentColor"/></svg>
            </button>
          </div>
        </div>
      </div>
    </div>

    <!-- ================= Code（原型 P:1336–1396） =================
         数据：repo.branches（ref 选择器）/ repo.tree（递归树）/ repo.readme / repo.commits
               / repo.stats（逐文件 last-touch + 语言）/ repo.file（单文件内容）/ repo.get。
         有界窗口：`repo.stats.window` 最多读 STATS_WINDOW_COMMITS(200) 个提交；被截断时
         表格下方如实写出窗口，路径不在窗口里就显示 `—`（不写成「没有改动」）。 -->
    <div class="repo-page" id="pg-code" role="tabpanel" aria-labelledby="tab-code"
      data-state="idle">
      <div class="repo-layout">
        <div class="content">
          <div class="bar2">
            <div class="split">
              <button class="btn primary" type="button" id="code-ref" aria-haspopup="listbox"
                      aria-expanded="false" title="切换 ref（repo.branches）">
                <span id="code-ref-name">—</span><span class="oct" aria-hidden="true">▾</span>
              </button>
              <button class="btn primary" type="button" id="code-ref-count"
                      title="这个 ref 上的分支数">
                <span class="cn" id="code-ref-count-n">0</span></button>
            </div>
            <button class="btn" type="button" id="code-goto" disabled
                    title="Go to file 需要 repo.file 与全仓搜索帧（D04b 未提供）">
              Go to file</button>
            <button class="btn" type="button" id="code-addfile" disabled
                    title="这个仓库是只读的：repo.get.capabilities 里没有 write">Add file ▾</button>
            <div class="statline" id="code-statline" data-source="repo.commits">
              <span class="avatar-mini" id="code-stat-av" aria-hidden="true">·</span>
              <strong id="code-stat-msg">—</strong>
              <span class="sha" id="code-stat-sha">—</span><span aria-hidden="true">·</span>
              <span id="code-stat-when">—</span>
            </div>
            <!-- 切换按钮在**侧栏外面**（原型 P:1347 把它放在分支栏里）：侧栏收起后按钮还得点得到，
                 否则"收起了就展不开"——真实浏览器验收第一版就抓到这一点。 -->
            <button class="crail-ibtn side-toggle on" id="side-toggle-code" data-side="code"
                    type="button" title="收起右侧栏" aria-label="收起右侧栏" aria-expanded="true"
                    aria-controls="code-side">▥</button>
          </div>
          <div class="refmenu" id="code-refmenu" role="listbox" aria-label="切换 ref" hidden></div>
          <p class="repo-skel" id="code-skel" aria-hidden="true"></p>
          <p class="repo-error" id="code-error" role="alert" hidden></p>
          <p class="repo-path" id="code-path" hidden></p>
          <div class="box" id="code-box" data-source="repo.tree">
            <table class="files">
              <thead><tr><th>Name</th><th>Last commit</th>
                <th style="text-align:right;width:150px">Last commit date</th></tr></thead>
              <tbody id="code-files"></tbody>
            </table>
            <p class="repo-empty" id="code-empty" data-empty="这个 ref 上没有文件" hidden></p>
            <p class="repo-trunc" id="code-trunc" hidden></p>
            <p class="repo-trunc" id="code-stats-window" data-source="repo.stats" hidden></p>
            <p class="repo-note" id="code-stats-note" data-source="repo.stats" hidden></p>
          </div>
          <!-- U10 · 单文件视图（repo.file）：点文件行打开；binary / truncated 各有一句诚实话。 -->
          <div class="fileview" id="code-file" data-source="repo.file" data-state="idle" hidden>
            <div class="fileview-h">
              <span id="code-file-path">—</span>
              <span class="sub" id="code-file-sub">—</span>
              <button type="button" id="code-file-back">← 返回文件列表</button>
            </div>
            <p class="repo-skel" id="code-file-skel" aria-hidden="true" hidden></p>
            <p class="repo-error" id="code-file-error" role="alert" hidden></p>
            <pre id="code-file-body" hidden></pre>
            <p class="fileview-note" id="code-file-note-text" hidden></p>
          </div>
          <div class="readme" id="code-readme" data-source="repo.readme" hidden>
            <div class="readme-h">
              <svg class="oct" viewBox="0 0 16 16" width="16" height="16" aria-hidden="true"><path
                d="M0 1.75C0 .784.784 0 1.75 0h12.5C15.216 0 16 .784 16 1.75v12.5A1.75 1.75 0 0 1
                  14.25 16H1.75A1.75 1.75 0 0 1 0 14.25Zm1.75-.25a.25.25 0 0 0-.25.25v12.5c0
                  .138.112.25.25.25h12.5a.25.25 0 0 0 .25-.25V1.75a.25.25 0 0 0-.25-.25Z"/></svg>
              <span id="code-readme-name">README.md</span>
            </div>
            <div class="readme-b" id="code-readme-body"></div>
            <p class="repo-note" id="code-readme-trunc" hidden>
              README 超过 256 KiB，只渲染了前一部分。</p>
          </div>
          <p class="repo-note" id="code-readme-none" data-source="repo.readme"
             data-empty="没有 README" hidden>这个 ref 上没有 README。</p>
        </div>
        <aside class="side" id="code-side" aria-label="仓库信息">
          <div>
            <h2>About</h2>
            <p id="about-desc" data-source="repo.get">—</p>
            <div class="about-fork" data-source="repo.get · upstream（只读推导）">
              <span id="about-fork-line">upstream 未配置</span>
              <span class="m" id="about-fork-note">repo.get 只给 originUrl；
                fork / upstream 关系需要 repo.stats（D04b 未提供）</span>
            </div>
            <div class="side-link" id="about-link-row" hidden>
              <span aria-hidden="true">↗</span><a id="about-link" href="about:blank"
                rel="noreferrer noopener">—</a>
            </div>
          </div>
          <div>
            <h2>Contributors <span id="about-contrib-n">0</span></h2>
            <div id="about-contrib" data-source="repo.commits"></div>
          </div>
          <div>
            <h2>Languages</h2>
            <!-- U10 / D07：语言按**跟踪文件的字节数**从 `repo.stats.languages` 来；GitHub 绑定
                 没有本地签出，如实说「统计需要本地签出」，不猜比例。 -->
            <div id="about-langs" data-source="repo.stats">
              <p class="side-missing" id="about-langs-note">正在读取语言统计…</p>
              <div class="pbar" id="about-langs-bar" hidden></div>
              <ul class="langlist" id="about-langs-list" hidden></ul>
            </div>
          </div>
        </aside>
      </div>
    </div>
    <!-- ================= Issues（Q16 / D07：有真源就列，没有就说没有） =================
         数据：`remote.issue.list {repoId, state?, cursor?}`（D07）。五种状态写在页面上：
           ready      —— 远端真有条目，一行一条；
           empty      —— GitHub 绑定、远端答了空页：原型那句「这个仓库还没有 Issues。」
                         现在是**结果**；
           unsupported—— 本地绑定：适配器只有 git，没有 issue 跟踪器 → 说「这个适配器没有 issues」，
                         绝不说「没有 issues」（那是对一个我们读不到的远端的断言）；
           error      —— 读失败：映射后的中文 + 重试（与 `empty` 在文案和 `data-state` 上都不同）；
           loading    —— 骨架。
         分页：`nextCursor` 非空时给「加载更多」；tab 计数只在最后一页在屏上时才写
         （页长不是总数）。 -->
    <div class="repo-page" id="pg-issues" role="tabpanel" aria-labelledby="tab-issues"
      data-state="idle">
      <div class="toolbar">
        <h2>Issues</h2>
        <div class="grow">
          <select id="issues-state" aria-label="按状态筛选 Issues" disabled
                  title="按状态筛选（open / closed）">
            <option value="">全部</option>
            <option value="open">Open</option>
            <option value="closed">Closed</option>
          </select>
          <button class="btn" type="button" id="issues-new" disabled
                  title="这个界面不建 issue：内核没有 remote.issue.create 帧">
            New issue
          </button>
        </div>
      </div>
      <p class="repo-skel" id="issues-skel" aria-hidden="true" hidden></p>
      <p class="repo-error" id="issues-error" role="alert" hidden></p>
      <div class="box" id="issues-box" data-source="remote.issue.list"
           data-empty="No issues found">
        <div id="issues-rows"></div>
        <div class="empty2" id="issues-empty" data-empty="No issues found" hidden>
          <div class="big">No issues found</div>
          这个仓库还没有 Issues。
          <span class="empty-sub">文档与候选在 <b>Pull requests</b>（本地提交）里；
            Bot 的派活在 <b>变更收件箱</b>里。</span>
        </div>
        <div class="empty2" id="issues-unsupported" hidden>
          <div class="big">这个适配器没有 issues</div>
          当前仓库是 <b>本地绑定</b>：适配器只有 git，没有 issue 跟踪器。
          这不是「没有 issues」——我们**读不到**远端条目。
          <span class="empty-sub">换个 GitHub 绑定就能读到远端 Issues；
            本地提交与评审仍在 <b>Pull requests</b> 里。</span>
        </div>
        <button class="run-more" type="button" id="issues-more" hidden>加载更多 Issues</button>
      </div>
      <p class="cap-note" data-source="repo.get · capabilities">当前能力：<span
        id="issues-caps">—</span></p>
    </div>
    <!-- ============ Pull requests（本地提交 = candidate.list，原型 P:1408–1456） ============ -->
    <div class="repo-page" id="pg-pulls" role="tabpanel" aria-labelledby="tab-pulls"
      data-state="idle">
      <div class="with-side">
        <nav class="side-nav" aria-label="筛选提审">
          <h3>筛选</h3>
          <button class="item on" type="button" data-pull-filter="待审">等待评审</button>
          <button class="item" type="button" data-pull-filter="要求修改">要求修改</button>
          <button class="item" type="button" data-pull-filter="已完成">已完成</button>
          <h3>说明</h3>
          <div class="item note">这里列出 Bot 的<b>本地提交</b>（候选）。它们从不直接推送。
            数据源是 <code>candidate.list</code>。</div>
        </nav>
        <div>
          <div class="toolbar">
            <h2>Pull requests</h2>
            <span class="pill-local">local · not pushed</span>
            <div class="grow">
              <button class="btn" type="button" id="pulls-new" disabled
                      title="远程 PR 需要 GitHub 账号与 remote.pr.create；
本地仓库没有这个面（D04/Q16）">
                New pull request
              </button>
            </div>
          </div>
          <div class="policy-line" data-source="repo.get">
            <span class="lbl neutral">本地提交</span>
            Bot 的工作流分支 → <code id="pulls-base">main</code>；
            按策略 auto / assisted / manual 决定谁点集成。
            <span class="policy-right">本仓库策略：<b id="pulls-policy">—</b></span>
          </div>
          <div class="tabbar" id="pulls-tabs">
            <button class="on" type="button" data-pull-state="待审">待审 <span class="n"
              data-pull-count="待审">0</span></button>
            <button type="button" data-pull-state="要求修改">要求修改 <span class="n"
              data-pull-count="要求修改">0</span></button>
            <button type="button" data-pull-state="已完成">已完成 <span class="n"
              data-pull-count="已完成">0</span></button>
          </div>
          <div class="filters">
            <label>Bot
              <select id="pulls-bot"><option value="">全部</option></select>
            </label>
            <span class="filter-static" title="candidate.list 没有 label 维度">Label ▾</span>
            <span class="filter-static right"
              title="candidate.list 已按 createdAt 倒序">Sort: Newest ▾</span>
          </div>
          <p class="repo-skel" id="pulls-skel" aria-hidden="true"></p>
          <p class="repo-note" id="pulls-note" hidden></p>
          <p class="repo-error" id="pulls-error" role="alert" hidden></p>
          <div class="box" id="pulls-box" data-source="candidate.list"
            data-empty="No submissions yet">
            <div id="pulls-rows"></div>
            <p class="repo-empty" id="pulls-empty" data-empty="No submissions yet" hidden>
              <b>No submissions yet</b>还没有提交 · 派活给 Bot 后，它完成工作会在这里请求评审
            </p>
          </div>
        </div>
      </div>
    </div>
    <!-- ================= Actions（Q15：真运行，或诚实说没有） ================= -->
    <!-- ================= 提交页（原型 P:1456–1567；规格
         docs/design/issues/U05-submission-page.md）
         入口：Pull requests 列表里的**真实提交行**（submission.list）或 `/?submission=<id>`；
         `data-tab="submission"` 不在 8 个 tab 里（U01a/U04 的标签断言不许加第 9 个），
         视觉上 Pull requests 保持选中（提交是它的子页，与原型返回链接同一语义）。
         数据源：submission.get（head/轮次/评论/策略/集成台账）、submission.diff（全量/增量）、
         workstream.get（分支与 freshness）、bot.list（人名）、worktree.get（工作区状态）、
         audit.list（提交方 Bot 的审计行）、repo.get（默认分支/策略）。没有 CI 帧，所以检查卡里
         CI 行写「无 CI 帧」而不是 success（规格 §2 D7 / §4 偏差 5）。 -->
    <div class="repo-page" id="pg-submission" role="tabpanel" aria-label="提交"
      data-state="idle">
      <button class="breadcrumb-back" type="button" id="sub-back">Back to Pull requests</button>
      <div class="sub-head">
        <span class="lbl wait" id="sub-state">—</span>
        <h2><span id="sub-title">—</span> <span class="no" id="sub-no">#—</span></h2>
        <span class="pill-local">local · not pushed</span>
      </div>
      <div class="sub-meta" id="sub-meta" data-source="submission.get · workstream.get · bot.list">
        <span class="avatar-mini" id="sub-av" aria-hidden="true">·</span>
        <span><b id="sub-author">—</b> 提交</span>
        <span class="sep">·</span>
        <code id="sub-branch">—</code> → <code id="sub-base">main</code>
        <span class="sep">·</span> 第 <span id="sub-round">1</span> / 10 轮
        <span class="sep">·</span>
        <a id="sub-botpage" href="#" role="link" tabindex="0">打开 Bot 页</a>
        <span class="sep">·</span>
        <a id="sub-workspace" href="#" role="link" tabindex="0">打开工作区</a>
      </div>
      <div class="policy-line" id="sub-policy" data-source="submission.get · repo.get">
        <span class="lbl neutral" id="sub-policy-mode">—</span>
        <span id="sub-policy-verdict">正在读取评审策略…</span>
        <span class="sep">·</span> 下一步：<b id="sub-policy-next">—</b>
        <span class="sep">·</span> 受保护路径：<b id="sub-policy-protected">无</b>
        <span class="policy-right">policy: <code id="sub-policy-name">—</code></span>
      </div>
      <p class="repo-skel" id="sub-skel" aria-hidden="true" hidden></p>
      <p class="repo-error" id="sub-error" role="alert" hidden></p>
      <p class="repo-empty" id="sub-empty" hidden>
        <b>这个仓库还没有提交</b>Bot 在工作流分支上提交后，这里会出现评审轮次与集成入口。
      </p>
      <div class="sub-layout" id="sub-layout" hidden>
        <div>
          <div class="box" id="sub-diff-box" data-source="submission.diff">
            <div class="box-h">
              <span id="sub-diff-title">第 1 轮改动</span>
              <span class="sub" id="sub-diff-sub">相对上次评审的增量</span>
              <div class="diff-switch" id="sub-diff-switch" role="group"
                aria-label="差异视图">
                <button type="button" data-diff-mode="delta" class="on"
                  aria-pressed="true">相对上次评审的增量</button>
                <button type="button" data-diff-mode="full"
                  aria-pressed="false">全量 diff</button>
              </div>
            </div>
            <div class="diffbox" id="sub-diff"></div>
            <p class="repo-note" id="sub-diff-note" hidden></p>
          </div>
          <div class="rv-card" id="sub-thread" data-source="submission.get">
            <div class="rv-h">评审记录<span class="ct" id="sub-thread-count">—</span></div>
            <div id="sub-rounds"></div>
            <div class="rv-composer" id="sub-composer">
              <div class="rv-reply-ctx" id="sub-reply-ctx" hidden></div>
              <textarea class="rv-inp" id="sub-comment" rows="3"
                placeholder="写评审意见（可引用文件与行）" aria-label="评审意见"></textarea>
              <div class="rv-composer-act">
                <button class="btn" type="button" id="sub-comment-send">提交评论</button>
                <button class="btn" type="button" id="sub-reply-cancel" hidden>取消回复</button>
                <span class="hint" id="sub-comment-hint"></span>
              </div>
            </div>
          </div>
        </div>
        <aside class="side">
          <div class="team decide" data-source="submission.get">
            <div class="team-h">决策</div>
            <div class="team-body">
              <button class="btn primary" type="button" id="sub-integrate"
                >集成到 main（ff-only）</button>
              <button class="btn" type="button" id="sub-start">开始评审</button>
              <button class="btn" type="button" id="sub-accept">通过评审</button>
              <button class="btn" type="button" id="sub-changes">要求修改</button>
              <button class="btn danger" type="button" id="sub-reject">拒绝</button>
              <textarea class="rv-inp" id="sub-decide-note" rows="2"
                placeholder="决定说明（要求修改 / 拒绝必填）" aria-label="决定说明"></textarea>
              <div class="hint" id="sub-decide-hint">
                集成是人的动作；main 永不重写（ff-only）。
              </div>
              <p class="reason" id="sub-decide-reason" hidden></p>
              <div class="refusal" id="sub-refusal" role="alert" hidden></div>
            </div>
          </div>
          <div class="team" data-source="submission.get · worktree.get">
            <div class="team-h">检查</div>
            <div class="team-body">
              <div class="check-row">CI 质量门禁<span class="no" id="sub-check-ci">—</span></div>
              <div class="check-row">受保护路径<span class="ok"
                id="sub-check-protected">无</span></div>
              <div class="check-row">工作区状态<span class="ok"
                id="sub-check-worktree">—</span></div>
              <div class="check-row">基线<span class="mono" id="sub-check-base"
                style="font-size:11px">—</span></div>
            </div>
          </div>
          <div class="team" data-source="audit.list">
            <div class="team-h">审计</div>
            <div class="team-body">
              <p class="audit-sentence">Bot 的 review / 集成动作与人的决定分别入库
                （<code>audit.list</code>）。</p>
              <div id="sub-audit"></div>
            </div>
          </div>
        </aside>
      </div>
    </div>
    <!-- ================= Actions（Q15 / D07：真运行，或诚实说没有） =================
         数据：`task.list {repoId, state?, cursor?, limit?}`（D07）。一行 = 这个仓库的一次派活；
         标题用 task 的 **prompt 首行**（`tasks` 没有 commit subject——从 candidate 编一个
         就是造假）。
         没有工作流名：左侧框只写 "All runs" + 已加载条数，不摆 `publish 1` / `Tests`
         这类样例行。 -->
    <div class="repo-page" id="pg-actions" role="tabpanel" aria-labelledby="tab-actions"
      data-state="idle">
      <div class="actions-wrap">
        <div>
          <div class="box" data-source="task.list">
            <div class="wf on">All runs <span class="badge" id="actions-wf-all">—</span></div>
          </div>
          <div class="wf-title">Runs</div>
          <p class="side-missing" data-source="task.list">
            每个运行就是一次 Bot 派活（<code>task</code>）：状态、Bot、起始时间与耗时都来自
            内核的 <code>tasks</code> 表。工作流名不是我们的数据，所以这里不编。
          </p>
        </div>
        <div>
          <div class="toolbar">
            <h2>Actions</h2>
            <div class="grow">
              <span class="filter-static" title="task.list 没有工作流维度">
                Filter workflow runs</span>
              <button class="btn" type="button" id="actions-run" disabled
                      title="派活请走 Bot 对话或「派活」卡片；这一页只读运行历史">
                Run workflow ▾
              </button>
            </div>
          </div>
          <div class="filters">
            <span class="lbl open" data-actions-count="success">✓ 0 success</span>
            <span class="lbl closed" data-actions-count="failure">× 0 failure</span>
            <span aria-hidden="true">·</span><span data-actions-count="total">0 次运行</span>
            <span class="right">Sort: Most recent</span>
          </div>
          <p class="repo-skel" id="actions-skel" aria-hidden="true" hidden></p>
          <p class="repo-error" id="actions-error" role="alert" hidden></p>
          <div class="box" id="actions-box" data-source="task.list"
               data-empty="No runs yet">
            <div id="actions-rows"></div>
            <p class="repo-empty" id="actions-empty" data-empty="No runs yet" hidden>
              <b>No runs yet</b>这个仓库还没有运行记录 · 派活给 Bot 后，每次运行都会出现在这里
            </p>
            <button class="run-more" type="button" id="actions-more" hidden>加载更多运行</button>
          </div>
        </div>
      </div>
    </div>
    <!-- ================= Projects（诚实空态，原型 P:1652–1665） ================= -->
    <div class="repo-page" id="pg-projects" role="tabpanel" aria-labelledby="tab-projects"
      data-state="idle">
      <div class="toolbar"><h2>Projects</h2></div>
      <div class="tabbar"><button class="on" type="button" disabled
        title="没有 Projects 帧">All</button><button type="button" disabled
        title="没有 Projects 帧">Templates</button></div>
      <div class="filters">
        <span class="filter-static">Search projects</span>
        <span class="right">Sort: Recently updated ▾</span>
      </div>
      <div class="box" data-source="（无：Projects 帧未提供）" data-empty="No projects found">
        <div class="tabbar inner"><button class="on" type="button" disabled>Open <span
          class="n">0</span></button><button type="button" disabled>Closed <span
          class="n">0</span></button></div>
        <div class="empty2">
          <div class="big">No projects found</div>这个仓库还没有 Projects。
          <span class="empty-sub">参照页保持名称与空态；
            内核没有 Projects 帧，也不伪造项目数据。</span>
        </div>
      </div>
    </div>
    <!-- ========= Security and quality（原型 P:1667–1697；审计是真数据） ========= -->
    <div class="repo-page" id="pg-security" role="tabpanel" aria-labelledby="tab-security"
      data-state="idle">
      <div class="sec-grid">
        <div>
          <div class="toolbar">
            <h2>Security</h2>
            <div class="grow">
              <button class="btn" type="button" id="sec-report" disabled
                      title="没有 advisories 写面（G04 只做 comment / PR）">
                Report a vulnerability
              </button>
            </div>
          </div>
          <div class="box">
            <div class="box-h">权限审计 <span class="sub"
              data-source="audit.list · bot.list">按 Bot 归属到本仓库</span></div>
            <div class="box-b">
              <p class="repo-note" id="sec-audit-note" data-source="audit.list">正在读取审计…</p>
              <table class="files" id="sec-audit-table" hidden>
                <thead><tr><th>时间</th><th>Bot</th><th>动作</th><th>资源</th><th
                  style="text-align:right">裁决</th></tr></thead>
                <tbody id="sec-audit-rows"></tbody>
              </table>
              <p class="repo-empty" id="sec-audit-empty" data-empty="没有权限裁决记录" hidden>
                这个仓库的 Bot 还没有权限裁决记录。
              </p>
            </div>
          </div>
          <div class="box">
            <div class="box-h">SECURITY.md</div>
            <!-- U10 / D07 D6：SECURITY.md 走 `repo.file {path:"SECURITY.md"}`；正文按 README 的
                 同一套安全渲染器（建节点 + textContent）画，不拼标记文本。 -->
            <div class="policy" id="sec-policy" data-source="repo.file">
              <p id="sec-policy-note">正在读取 SECURITY.md…</p>
              <div id="sec-policy-body" hidden></div>
            </div>
          </div>
          <div class="box">
            <div class="box-h">Security advisories</div>
            <div class="adv" data-source="（无：advisory 读帧未提供）">
              <span class="ok" aria-hidden="true">—</span>
              <span class="adv-mid">advisory 列表读不到（没有 advisory 读帧）</span>
              <span class="sub">— 个</span>
            </div>
          </div>
        </div>
        <div>
          <h2 class="sec-q">Quality</h2>
          <div class="checklist" data-source="repo.file · 其余无帧">
            <div class="row"><span class="no" id="sec-q-policy">—</span>Security policy</div>
            <div class="row"><span class="no">—</span>Dependabot enabled</div>
            <div class="row"><span class="no">—</span>Code scanning</div>
            <div class="row"><span class="no">—</span>Secret scanning</div>
          </div>
          <p class="side-missing" data-source="repo.file · G01 frozen ops">
            <code>Security policy</code> 由 <code>repo.file</code> 的 SECURITY.md 有无判定（真值）；
            其余三项是 GitHub 的仓库设置读帧（G01 冻结的 15 个操作里没有），
            所以一律「—」，不显示「已启用」。
          </p>
        </div>
      </div>
    </div>
    <!-- ================= Insights（11 个子页，原型 P:1699–1844） ================= -->
    <div class="repo-page" id="pg-insights" role="tabpanel" aria-labelledby="tab-insights"
      data-state="idle">
      <div class="ins-nav" id="insNav" role="tablist" aria-label="Insights 子页">
        <button class="on" type="button" role="tab" data-ins="overview">Repository insights <span
          class="sub">New</span></button>
        <button type="button" role="tab" data-ins="pulse">Pulse</button>
        <button type="button" role="tab" data-ins="contributors">Contributors</button>
        <button type="button" role="tab" data-ins="community">Community standards</button>
        <button type="button" role="tab" data-ins="commits">Commits</button>
        <button type="button" role="tab" data-ins="codefreq">Code frequency</button>
        <button type="button" role="tab" data-ins="deps">Dependency graph</button>
        <button type="button" role="tab" data-ins="network">Network</button>
        <button type="button" role="tab" data-ins="forks">Forks</button>
        <button type="button" role="tab" data-ins="usage">Actions usage metrics</button>
        <button type="button" role="tab" data-ins="perf">Actions performance metrics</button>
      </div>
      <p class="repo-skel" id="ins-skel" aria-hidden="true"></p>
      <p class="repo-error" id="ins-error" role="alert" hidden></p>

      <div class="ins-page on" id="ins-overview" role="tabpanel" data-state="idle">
        <div class="toolbar"><h2>Repository insights</h2><div class="grow"><span class="sub"
          id="ins-span">—</span></div></div>
        <div class="chart">
          <div class="chart-h"><span class="t">Pull request throughput</span><span
            class="p">该周合并的 PR 总数与每日分布</span></div>
          <p class="chart-empty" data-source="（无：submission / issue 统计帧未提供）">
            这个图和 PR / issue 的统计有关；内核没有对应读帧，所以不画假柱子。
            真实的提交分布见 <b>Commits</b> 子页。
          </p>
        </div>
        <div class="chart">
          <div class="chart-h"><span class="t">Median time to merge</span><span
            class="p">从打开到合并的中位时长（周趋势）</span></div>
          <p class="chart-empty" data-source="（无：submission 统计帧未提供）">
            合并时长需要评审/集成的时间戳；内核没有这个读帧，这一格留空而不是编一条下降趋势。
          </p>
        </div>
      </div>

      <div class="ins-page" id="ins-pulse" role="tabpanel" data-state="idle">
        <div class="toolbar"><h2>Pulse</h2><div class="grow"><span class="sub"
          id="pulse-span">—</span></div></div>
        <h3 class="ins-h">Overview</h3>
        <div class="stat-cards" data-source="repo.stats">
          <div class="statcard"><div class="l">活跃 PR</div>
            <div class="v" id="pulse-prs">—</div><div
            class="d">内核没有 PR 统计读帧</div></div>
          <div class="statcard"><div class="l">活跃 issue</div><div class="v"
            id="pulse-issues">—</div><div class="d">在 Issues 页（remote.issue.list）</div></div>
          <div class="statcard"><div class="l">推送的 commit 数</div><div class="v"
            id="pulse-commits">0</div><div class="d">精确值 · 到 <span
            id="pulse-branch">main</span>（repo.stats）</div></div>
          <div class="statcard"><div class="l">贡献者</div><div class="v"
            id="pulse-authors">0</div><div class="d" id="pulse-authors-sub">
              窗口内 · 按作者去重</div></div>
        </div>
        <div class="box"><div class="box-h">Summary</div><div class="box-b sub"
          id="pulse-summary">正在读取 commit…</div></div>
      </div>

      <div class="ins-page" id="ins-contributors" role="tabpanel" data-state="idle">
        <div class="toolbar"><h2>Contributors</h2><div class="grow"><span
          class="sub">按 repo.commits 的第一个分页统计</span></div></div>
        <div class="chart">
          <div class="chart-h"><span class="t">Commits by author</span><span
            class="p">每人提交数（repo.commits）</span></div>
          <div class="bars" id="contribBars" data-source="repo.commits"></div>
          <div class="bar-labels" id="contribLabels"></div>
        </div>
        <div class="box"><div class="box-b" id="contribRows" data-source="repo.commits"></div></div>
      </div>

      <div class="ins-page" id="ins-community" role="tabpanel" data-state="idle">
        <div class="toolbar"><h2>Community Standards</h2></div>
        <div class="box"><div class="box-h">Checklist</div>
          <div class="box-b checklist" data-source="repo.tree">
            <div class="row"><span class="ok" data-community="readme">—</span><span
              class="cl-mid">README</span><span class="sub" id="comm-readme">—</span></div>
            <div class="row"><span class="ok" data-community="license">—</span><span
              class="cl-mid">License</span><span class="sub" id="comm-license">—</span></div>
            <div class="row"><span class="ok" data-community="contributing">—</span><span
              class="cl-mid">Contributing</span><span class="sub"
              id="comm-contributing">—</span></div>
            <div class="row"><span class="ok" data-community="code_of_conduct">—</span><span
              class="cl-mid">Code of conduct</span><span class="sub" id="comm-coc">—</span></div>
            <div class="row"><span class="no" data-community="description">—</span><span
              class="cl-mid">Description</span><span class="sub">repo.get 没有描述字段</span></div>
            <div class="row"><span class="no" data-community="security">—</span><span
              class="cl-mid">Security policy</span><span class="sub"
              id="comm-security">—</span></div>
            <div class="row"><span class="no" data-community="issue_templates">—</span><span
              class="cl-mid">Issue templates</span><span class="sub"
              id="comm-issue-templates">—</span></div>
            <div class="row"><span class="no" data-community="pr_template">—</span><span
              class="cl-mid">Pull request template</span>
              <span class="sub" id="comm-pr-template">—</span></div>
          </div>
        </div>
      </div>

      <div class="ins-page" id="ins-commits" role="tabpanel" data-state="idle">
        <div class="toolbar"><h2>Commits over the last year</h2></div>
        <div class="chart">
          <div class="chart-h"><span class="t">Commits</span><span
            class="p">每周 commit 数 · 52 根柱（repo.stats.activity）</span></div>
          <div class="bars" id="commitBars" data-source="repo.stats"></div>
          <div class="bar-labels" id="commitLabels"></div>
        </div>
      </div>

      <div class="ins-page" id="ins-codefreq" role="tabpanel" data-state="idle">
        <div class="toolbar"><h2>Code frequency</h2></div>
        <div class="box" data-source="（无：逐周增删行统计未提供）">
          <div class="empty">没有足够的数据生成此图。此仓库的 commit 数较少，或本周无提交。</div>
        </div>
      </div>

      <div class="ins-page" id="ins-deps" role="tabpanel" data-state="idle">
        <div class="toolbar"><h2>Dependency graph</h2><div class="grow"><span
          class="sub">内核没有依赖文件解析帧</span></div></div>
        <div class="tabbar"><button class="on" type="button" disabled>Dependencies</button><button
          type="button" disabled>Dependents</button></div>
        <div class="box" data-source="（无：dependency graph 帧未提供）"><div class="empty">
          依赖图需要解析锁定文件；内核没有这个读帧，所以不列依赖，也不导出 SBOM。
        </div></div>
      </div>

      <div class="ins-page" id="ins-network" role="tabpanel" data-state="idle">
        <div class="toolbar"><h2>Network graph</h2><div class="grow"><span
          class="sub">需要远程 fork 与分支提交的时间线</span></div></div>
        <div class="netwrap" id="netwrap" data-source="（无：fork/网络读帧未提供）"></div>
        <p class="ins-note">本仓库网络中没有分支或 fork 的提交。</p>
      </div>

      <div class="ins-page" id="ins-forks" role="tabpanel" data-state="idle">
        <div class="toolbar"><h2>Forks</h2><div class="grow"><span
          class="sub">这个适配器不暴露 fork 列表</span></div></div>
        <!-- U10 / U04-S44（ruled deviation，todo + gap）：G01 冻结的 `RemoteAdapter` 没有
             `listForks`，所以这里说「这个适配器不暴露 fork 列表」并指名接手者；原型那句
             「还没有被 fork」是对一个读不到的远端的断言，不渲染。 -->
        <div class="box" id="forks-box" data-source="（无：G01 的 RemoteAdapter 没有 listForks）">
          <div class="empty">这个适配器不暴露 fork 列表：G01 冻结的 <code>RemoteAdapter</code>
            没有 <code>listForks</code>。这是适配器接口的后续扩展（M4 之后）。
            这一页不声称仓库有没有 fork——那需要 listForks，我们读不到。</div>
        </div>
      </div>

      <div class="ins-page" id="ins-usage" role="tabpanel" data-state="idle">
        <div class="toolbar"><h2>Actions Usage Metrics</h2><div class="grow"><span
          class="sub">没有 per-repo 运行记录</span></div></div>
        <div class="stat-cards">
          <div class="statcard"><div class="l">Total minutes</div><div class="v">—</div><div
            class="d">没有运行记录读帧</div></div>
          <div class="statcard"><div class="l">Total job runs</div><div class="v">—</div><div
            class="d">没有运行记录读帧</div></div>
          <div class="statcard"><div class="l">Billable minutes</div><div class="v">—</div><div
            class="d">没有运行记录读帧</div></div>
          <div class="statcard"><div class="l">Runner type</div><div class="v">—</div><div
            class="d">没有运行记录读帧</div></div>
        </div>
        <div class="box" data-source="（无：per-repo run 列表未提供）"><div
          class="empty">本月暂无 Actions 运行数据。</div></div>
      </div>

      <div class="ins-page" id="ins-perf" role="tabpanel" data-state="idle">
        <div class="toolbar"><h2>Actions Performance Metrics</h2><div class="grow"><span
          class="sub">没有 per-repo 运行记录</span></div></div>
        <div class="stat-cards">
          <div class="statcard"><div class="l">Avg job run time</div><div class="v">—</div><div
            class="d">没有运行记录读帧</div></div>
          <div class="statcard"><div class="l">Avg job queue time</div><div class="v">—</div><div
            class="d">没有运行记录读帧</div></div>
          <div class="statcard"><div class="l">Avg run count</div><div class="v">—</div><div
            class="d">没有运行记录读帧</div></div>
          <div class="statcard"><div class="l">Cancelled runs</div><div class="v">—</div><div
            class="d">没有运行记录读帧</div></div>
        </div>
        <div class="box" data-source="（无：per-repo run 列表未提供）"><div
          class="empty">本月暂无 Actions 运行数据。</div></div>
      </div>
    </div>

  </section>
  <!-- ================= U06 · 变更收件箱（原型 pg-inbox，P:1569–1597） =================
       产品区：一单 = 一个本地提交（`submission.list`）。左栏 240px 的 `.with-side` 导航 + 四
       个服务端计数 + 说明块；主列是标题 / 本地胶囊 / `派活给 Bot`、三格 tabbar、行列表。
       入口按 Q11 放在**仓库行计数徽标**与**仓库 chrome 的 收件箱 链接**上：点哪一个都先选中
       那个仓库，再打开它的收件箱（一次只开一个仓库）。显隐只由 `data-state` 决定。 -->
  <section class="shell-view" id="view-inbox" data-state="idle" aria-label="变更收件箱">
    <div class="with-side ix-wrap">
      <nav class="side-nav ix-side" id="ix-side" aria-label="收件箱">
        <h3>收件箱</h3>
        <button class="item on" type="button" data-ix-filter="pending">待审<span class="n"
          id="ix-nav-pending" data-source="submission.list#counts">—</span></button>
        <button class="item" type="button" data-ix-filter="changes">要求修改<span class="n"
          id="ix-nav-changes" data-source="submission.list#counts">—</span></button>
        <button class="item" type="button" data-ix-filter="review">进行中<span class="n"
          id="ix-nav-review" data-source="submission.list#counts">—</span></button>
        <button class="item" type="button" data-ix-filter="done">已完成<span class="n"
          id="ix-nav-done" data-source="submission.list#counts">—</span></button>
        <button class="item" type="button" data-ix-filter="rejected" id="ix-nav-rejected"
                hidden>已拒绝<span class="n" id="ix-nav-rejected-n"
          data-source="submission.list#counts">—</span></button>
        <button class="item" type="button" data-ix-filter="abandoned" id="ix-nav-abandoned"
                hidden>已放弃<span class="n" id="ix-nav-abandoned-n"
          data-source="submission.list#counts">—</span></button>
        <h3>说明</h3>
        <div class="item note">收件箱是产品区：一单 = 一个本地提交。GitHub 的 Pull requests 是
          参照页，这里的语义不同。</div>
        <div class="item note" id="ix-repo" data-source="repo.list">仓库：—</div>
      </nav>
      <div class="ix-main">
        <div class="ix-toolbar">
          <h2>变更收件箱</h2>
          <div class="grow">
            <span class="pill-local" id="ix-toolbar-pill">local · not pushed</span>
            <button class="btn primary" type="button" id="ix-dispatch" aria-haspopup="dialog"
                    aria-controls="dispatch-modal">派活给 Bot</button>
          </div>
        </div>
        <div class="tabbar" id="ix-tabs">
          <button class="on" type="button" data-ix-tab="pending">待审<span class="n"
            id="ix-tab-pending" data-source="submission.list#counts">—</span></button>
          <button type="button" data-ix-tab="changes">要求修改<span class="n"
            id="ix-tab-changes" data-source="submission.list#counts">—</span></button>
          <button type="button" data-ix-tab="done">已完成<span class="n"
            id="ix-tab-done" data-source="submission.list#counts">—</span></button>
        </div>
        <p class="repo-note ix-note" id="ix-note" data-source="task.dispatch" hidden></p>
        <div class="repo-offline" id="ix-offline" role="status" aria-live="polite" hidden>
          内核不可达：下面显示的是最后一次读到的内容，点这里
          <button type="button" id="ix-offline-retry">重连</button>
        </div>
        <p class="ix-state-text" id="ix-state-text" role="status" aria-live="polite">
          从左侧选一个仓库，打开它的变更收件箱
        </p>
        <p class="repo-skel" id="ix-skel" aria-hidden="true" hidden></p>
        <p class="repo-error" id="ix-error" role="alert" hidden></p>
        <div class="box" id="ix-box" data-source="submission.list"
             data-empty="还没有提交 · 派活给 Bot 后，它完成工作会在这里请求评审">
          <div id="ix-rows"></div>
          <div class="repo-empty" id="ix-empty" role="status"
               data-empty="还没有提交 · 派活给 Bot 后，它完成工作会在这里请求评审" hidden>
            <b>还没有提交</b> · 派活给 Bot 后，它完成工作会在这里请求评审
          </div>
        </div>
        <p class="repo-trunc" id="ix-trunc" hidden></p>
      </div>
    </div>
  </section>
  <!-- 内核工作台（规格 D9）：S3–S18 的既有面板原样留在这里，一个字都没改。它们是 M3 的验收面
       （tools/acceptance/s3…s18 按这些 id 点），由 U02–U07 吸收进上面的视图，U09 收尾删掉。 -->
  <section id="workbench" aria-label="内核工作台">
<main>
  <header>
    <h1>内核存活</h1>
    <span id="status" data-state="reconnecting" role="status" aria-live="polite">
      <span class="dot"></span><span id="status-text">重连中</span>
      <button id="reconnect" type="button">重连</button>
    </span>
  </header>
  <p id="note" style="display:none; margin:-8px 0 18px; font-size:13px; color:var(--warn);"></p>
  <!-- S18 D6：断线原因。文案由 JS 按「连接尝试失败 / 连上后掉线」分别填。 -->
  <p id="status-hint" role="status" hidden></p>
  <div id="content">
    <dl>
      <dt>version</dt><dd>%%VERSION%%</dd>
      <dt>apiVersion</dt><dd>%%API_VERSION%%</dd>
      <dt>stateRoot</dt><dd>%%STATE_ROOT%%</dd>
    </dl>
  </div>
  <!-- Agent 通道卡片（S9 D9）：放在 #content 之后、仓库面板之前——它是**内核级**能力，
       不属于任何选中的仓库。初始 idle；显隐由 #agent[data-state=…] 与 hidden 决定。 -->
  <section id="agent" data-state="idle" aria-live="polite">
    <h2 id="agent-title">Agent 通道</h2>
    <p id="agent-state">点「检测 Agent」看本机有没有可用的 Agent</p>
    <button id="agent-detect" type="button">检测 Agent</button>
    <p id="agent-error" role="alert" hidden></p>
    <div id="agent-detail" hidden>
      <p id="agent-kind"></p>
      <p id="agent-version"></p>
      <p id="agent-protocol"></p>
      <p id="agent-elapsed"></p>
      <p id="agent-flags-title">能力清单（来自这次握手应答）</p>
      <ul id="agent-flags"></ul>
    </div>
  </section>
  <!-- 主区分支面板（S4 D6）：位置在 #content 之后，不重排既有布局。
       初始 idle（还没选仓库）；显隐全部由上面的 #branches[data-state=…] 规则决定。 -->
  <section id="branches" data-state="idle" aria-live="polite">
    <h2 id="branches-title">分支</h2>
    <p id="branches-state">从左侧选择一个仓库</p>
    <p id="branches-error" role="alert" hidden></p>
    <ul id="branch-list"></ul>
    <p id="branch-empty" hidden>这个仓库还没有任何分支（空仓库）。</p>
  </section>
  <!-- 主区差异面板（S5 D9）：位置在 #branches 之后，不重排既有布局。
       显隐只由 #diff[data-state=…] 与 hidden 属性决定；JS 不碰 style.display。 -->
  <section id="diff" data-state="idle" aria-live="polite">
    <h2 id="diff-title">差异</h2>
    <form id="diff-form" autocomplete="off">
      <input id="diff-base" type="text" spellcheck="false" placeholder="base（分支或提交）">
      <span class="diff-arrow">→</span>
      <input id="diff-head" type="text" spellcheck="false" placeholder="head（分支或提交）">
      <button id="diff-compare" type="submit">对比</button>
    </form>
    <p id="diff-state">点左侧分支查看它与默认分支的差异，或在上方填两个 ref</p>
    <p id="diff-error" role="alert" hidden></p>
    <p id="diff-truncated" hidden>已截断：差异太大，只显示前一部分</p>
    <p id="diff-stat" hidden></p>
    <pre id="diff-patch" hidden></pre>
  </section>
  <!-- 主区 charter 面板（S6 D8）：位置在 #diff 之后，不重排既有布局。charter 是用户可
       编辑文本 = 不可信：全文只进一个 <pre> 的 textContent（绝不拼 HTML）。 -->
  <section id="charter" data-state="idle" aria-live="polite">
    <h2 id="charter-title">Charter</h2>
    <p id="charter-state">点左侧的 Bot 查看它的 charter</p>
    <p id="charter-error" role="alert" hidden></p>
    <!-- S8 D8：权限是人的入口（05 §2.3：Bot 永不能改自己的级别）。四个选项与新建表单同源；
         显隐只由 #charter 的 data-state 决定。 -->
    <p id="charter-permission-row">权限<select id="charter-permission" aria-label="权限">
        <option value="L0">L0 · 只读</option>
        <option value="L1">L1 · 改工作区（默认）</option>
        <option value="L2">L2 · 推分支</option>
        <option value="L2+">L2+ · 开本仓库 PR</option>
      </select></p>
    <p id="charter-memory" hidden></p>
    <pre id="charter-content" hidden></pre>
  </section>
  <!-- 主区工作区卡片（S7 D9）：位置在 #charter 之后，不重排既有布局。分配是**显式动作**：
       选仓库只读 worktree.list，绝不自动建目录。路径 / 分支 / Bot 名都只进 textContent。 -->
  <section id="workspace" data-state="idle" aria-live="polite">
    <h2 id="workspace-title">工作区</h2>
    <p id="workspace-state">选择一个仓库后分配工作区</p>
    <form id="workspace-form" autocomplete="off">
      <input id="workspace-base" type="text" spellcheck="false"
             placeholder="基础分支（缺省用默认分支）" aria-label="基础分支">
      <button id="workspace-acquire" type="submit" disabled>分配工作区</button>
    </form>
    <p id="workspace-error" role="alert" hidden></p>
    <p id="workspace-bot"></p>
    <p id="workspace-empty" hidden>这个仓库还没有分配工作区</p>
    <div id="workspace-details">
      <p id="workspace-path"></p>
      <p id="workspace-branch"></p>
      <button id="workspace-release" type="button">回收工作区</button>
    </div>
  </section>
  <!-- 主区派活卡片（S10）：位置在 #workspace 之后，不重排既有布局。状态灯的形状只有
       五种（idle / ready / running / done / error），显示什么由 data-state 决定；
       taskId / prompt 都是用户数据，只进 textContent。 -->
  <section id="task" data-state="idle" aria-live="polite">
    <h2 id="task-title">派活</h2>
    <p id="task-state">选择一个 Bot 后派活</p>
    <form id="task-form" autocomplete="off">
      <input id="task-prompt" type="text" spellcheck="false" maxlength="512"
             placeholder="给这个 Bot 的一句话指令，如：创建一个 hello.txt" aria-label="派活指令">
      <button id="task-dispatch" type="submit" disabled
            aria-describedby="task-permission-note">派活</button>
    </form>
    <button id="task-cancel" type="button" hidden>取消任务</button>
    <!-- S15：内核重启过、任务被打断时由用户显式点「重跑」；页面绝不自作主张重派。 -->
    <button id="task-rerun" type="button" hidden>重跑这个任务</button>
    <p id="task-error" role="alert" hidden></p>
    <!-- S18 D7：L0 不是静默禁用——同屏给原因，文案与 ERROR_TEXT 同源（JS 取表）。 -->
    <p id="task-permission-note" hidden></p>
    <div id="task-details" hidden>
      <p id="task-id"></p>
      <p id="task-status-line"></p>
    </div>
  </section>
  <!-- 候选详情卡（S11）：任务成功后由 candidate.proposed 填进来；选仓库时取最近一条，
       所以刷新后仍看得到。点「查看差异」复用 S5 的 #diff 面板（同一个渲染件）。 -->
  <section id="candidate" data-state="idle" aria-live="polite">
    <h2 id="candidate-title">候选变更</h2>
    <p id="candidate-state">还没有候选</p>
    <!-- S18 D5：只有 ready 且真的 0 条候选时才出现（idle 说「没选」，不说「没有」）。 -->
    <p id="candidate-empty" hidden>还没有候选变更：派活成功后，Bot 的改动会出现在这里。</p>
    <div id="candidate-detail">
      <p id="candidate-branch"></p>
      <p id="candidate-stat"></p>
      <button id="candidate-open" type="button">查看差异</button>
      <div id="candidate-actions">
        <button id="candidate-approve" type="button">批准</button>
        <button id="candidate-reject" type="button">拒绝并说明</button>
        <input id="candidate-reason" type="text" maxlength="2000"
               placeholder="拒绝理由（可选，最多 2000 字节）" />
        <p id="candidate-reason-note"></p>
      </div>
      <p id="candidate-reject-reason" hidden></p>
    </div>
    <p id="candidate-error" role="alert" hidden></p>
  </section>
  <!-- 变更收件箱（S12 D1）：主区面板，入口在左栏仓库条目下。7 个 tab 保持不变。 -->
  <section id="inbox" data-state="idle" aria-live="polite">
    <h2 id="inbox-title">变更收件箱</h2>
    <p id="inbox-state">选择一个仓库查看它的待审变更</p>
    <label for="inbox-filter" hidden>状态筛选</label>
    <select id="inbox-filter">
      <option value="local_only" selected>待审（默认）</option>
      <option value="all">全部状态</option>
      <option value="local_only">仅本地</option>
      <option value="pushed">已推远端</option>
      <option value="pr_open">PR 待审</option>
      <option value="approved">已批准</option>
      <option value="rejected">已拒绝</option>
    </select>
    <div id="inbox-body">
      <p id="inbox-empty">暂无待审变更</p>
      <ul id="inbox-list"></ul>
    </div>
    <p id="inbox-error" role="alert" hidden></p>
  </section>
  <!-- 左栏 Bots 区（S6 D8）：在 #repos 之前（03-ui-spec §2：左栏上 Bot / 下仓库）。
       初始 idle：没选仓库之前不装成「这个仓库没有 Bot」。 -->
  <section id="bots" data-state="idle" aria-live="polite">
    <h2 id="bots-title">Bots</h2>
    <p id="bots-state">选择一个仓库查看它的 Bot</p>
    <p id="bots-error" role="alert" hidden></p>
    <ul id="bot-list"></ul>
    <p id="bot-empty" hidden>这个仓库还没有 Bot。</p>
    <!-- S8 D8：新建 Bot。四个可授予级别**就是全部**——L3/L4 不在这里，也不灰着放
         （灰掉也会让人以为"以后能开"）。表单靠 hidden 开关，JS 不碰 style.display。 -->
    <button id="bot-new" type="button">新建 Bot</button>
    <form id="bot-create-form" autocomplete="off" hidden>
      <input id="bot-create-name" type="text" spellcheck="false" maxlength="32"
             placeholder="名字（如 qa-1）" aria-label="Bot 名字">
      <select id="bot-create-permission" aria-label="权限">
        <option value="L0">L0 · 只读</option>
        <option value="L1" selected>L1 · 改工作区（默认）</option>
        <option value="L2">L2 · 推分支</option>
        <option value="L2+">L2+ · 开本仓库 PR</option>
      </select>
      <div id="bot-create-actions">
        <button id="bot-create-submit" type="submit" disabled>创建</button>
        <button id="bot-create-cancel" type="button">取消</button>
      </div>
      <p id="bot-create-error" role="alert" hidden></p>
    </form>
  </section>
  <!-- S16 D4/D6：权限门审计与不可用级别提示。只读，不提供改写入口。 -->
  <section id="audit" data-state="idle" aria-live="polite">
    <h2 id="audit-title">权限审计</h2>
    <p id="audit-state">选择一个 Bot 查看它的权限裁决</p>
    <p id="audit-empty" hidden>这个 Bot 还没有权限裁决记录。</p>
    <ul id="audit-list"></ul>
  </section>
  <!-- S17 D8：本次会注入哪些上下文（只读清单，来源 + 层级 + 字节数）。 -->
  <section id="context" data-state="idle" aria-live="polite">
    <h2 id="context-title">本次注入的上下文</h2>
    <p id="context-state">选择一个 Bot 查看本次会注入的上下文</p>
    <p id="context-empty" hidden>本次没有需要注入的上下文。</p>
    <ul id="context-list"></ul>
  </section>
  <!-- 左栏（03-ui-spec §2）。初始状态是「loading」而不是 ready：连上之前**没有资格**说
       「还没有仓库」（S3 D1：空 与 没连上 必须可区分）。 -->
  <section id="repos" data-state="loading" aria-live="polite">
    <h2>仓库</h2>
    <form id="bind-form" autocomplete="off">
      <input id="bind-path" type="text" spellcheck="false" placeholder="/绝对路径/到/仓库"
             aria-label="仓库路径">
      <button id="bind-button" type="submit">绑定</button>
    </form>
    <p id="repos-error" role="alert" hidden></p>
    <p id="repo-state">正在加载…</p>
    <ul id="repo-list"></ul>
    <p id="repo-empty" hidden>还没有绑定仓库，在上面的输入框里粘贴仓库路径。</p>
    <p id="note-repos">同一路径重复绑定不会产生第二行；粘贴子目录会绑定到仓库根。</p>
  </section>
</main>
  </section>
</div>
<!-- =====================================================================
     U01b · 四个居中创建弹窗（原型 P:1848–1945 的同一套语言：.modal > .modal-mask +
     .modal-panel[.grp-panel|.nb-panel]，居中、20px 圆角、fadeIn/popIn）。
     Q5：关闭时补 ~140ms 的 popOut 淡出（原型是瞬时移除）；Q6：每个弹窗都有 ✕。
     表单字段 id 与原型逐字相同（#folder-name / #repo-name / #nb-name…；群聊名字输入是
     `#grp-name-input`，因为 `#grp-name` 已被 U01a 的群聊视图头部占用），
     内容一律 textContent —— 本页不把用户数据拼进 HTML（doc 11 §12）。
     ===================================================================== -->
<div class="modal" id="newbot-modal" hidden>
  <div class="modal-mask" data-close-newbot></div>
  <div class="modal-panel nb-panel" role="dialog" aria-modal="true" aria-labelledby="newbot-title">
    <div class="modal-h" id="newbot-title">新建 Bot
      <button class="modal-x" type="button" data-close-newbot title="关闭"
              aria-label="关闭">✕</button>
    </div>
    <div class="nb-body">
      <div class="nb-avwrap">
        <span class="rkb-av nb-av sh1" id="nb-preview" aria-hidden="true"><i class="e"></i><i
                class="e"></i></span>
      </div>
      <input class="nb-name" id="nb-name" type="text" maxlength="40" placeholder="给 Bot 命名"
             aria-label="Bot 名称" autocomplete="off" spellcheck="false"
             aria-describedby="nb-name-hint">
      <!-- U16：名字规则不合规时按钮只是灰着，用户不知道为什么（中文名一句解释都没有）。
           把规则写在下面，非空且不合规时变成一条错误行。 -->
      <p class="nb-hint" id="nb-name-hint" role="status" aria-live="polite" hidden></p>
      <div class="nb-shapes" id="nb-shapes" role="group" aria-label="头像形状">
        <button class="nb-shape on" type="button" data-shape="sh1"
                aria-label="形状 1"><span class="mini sh1"><i></i><i></i></span></button>
        <button class="nb-shape" type="button" data-shape="sh2"
                aria-label="形状 2"><span class="mini sh2"><i></i><i></i></span></button>
        <button class="nb-shape" type="button" data-shape="sh3"
                aria-label="形状 3"><span class="mini sh3"><i></i><i></i></span></button>
        <button class="nb-shape" type="button" data-shape="sh4"
                aria-label="形状 4"><span class="mini sh4"><i></i><i></i></span></button>
        <button class="nb-shape" type="button" data-shape="sh5"
                aria-label="形状 5"><span class="mini sh5"><i></i><i></i></span></button>
        <button class="nb-shape" type="button" data-shape="sh6"
                aria-label="形状 6"><span class="mini sh6"><i></i><i></i></span></button>
        <button class="nb-shape" type="button" data-shape="sh7"
                aria-label="形状 7"><span class="mini sh7"><i></i><i></i></span></button>
        <button class="nb-shape" type="button" data-shape="sh8"
                aria-label="形状 8"><span class="mini sh8"><i></i><i></i></span></button>
        <button class="nb-shape" type="button" data-shape="sh9"
                aria-label="形状 9"><span class="mini sh9"><i></i><i></i></span></button>
        <button class="nb-shape" type="button" data-shape="sh10"
                aria-label="形状 10"><span class="mini sh10"><i></i><i></i></span></button>
      </div>
      <div class="nb-colors" id="nb-colors" role="group" aria-label="头像颜色">
        <button class="nb-color on" type="button" data-color="#3EC5A8" style="background:#3EC5A8"
          aria-label="#3EC5A8"></button>
        <button class="nb-color" type="button" data-color="#F5A03C" style="background:#F5A03C"
          aria-label="#F5A03C"></button>
        <button class="nb-color" type="button" data-color="#6A6BF5" style="background:#6A6BF5"
          aria-label="#6A6BF5"></button>
        <button class="nb-color" type="button" data-color="#9B5CF6" style="background:#9B5CF6"
          aria-label="#9B5CF6"></button>
        <button class="nb-color" type="button" data-color="#3B82F6" style="background:#3B82F6"
          aria-label="#3B82F6"></button>
        <button class="nb-color" type="button" data-color="#F2622A" style="background:#F2622A"
          aria-label="#F2622A"></button>
        <button class="nb-color" type="button" data-color="#D9508A" style="background:#D9508A"
          aria-label="#D9508A"></button>
        <button class="nb-color" type="button" data-color="#8E8E93" style="background:#8E8E93"
          aria-label="#8E8E93"></button>
      </div>
      <div class="nb-perm"><span>角色</span>
        <!-- D09（issue #128）：两个角色预设，选项**只**来自 `bot.presets` 帧——页面不写死
             role→permission 的展开（与 D08 的 protocols 下拉同一条纪律）。 -->
        <select class="nb-select" id="nb-perm" aria-label="角色"></select>
      </div>
      <p class="nb-perm-hint" id="nb-perm-hint"></p>
      <p class="modal-error" id="newbot-error" role="alert" hidden></p>
    </div>
    <div class="nb-foot">
      <button class="rkb-pillbtn" type="button" data-close-newbot>取消</button>
      <button class="rkb-pillbtn primary" id="nb-create" type="button">创建</button>
    </div>
  </div>
</div>
<div class="modal" id="group-modal" hidden>
  <div class="modal-mask" data-close-group></div>
  <div class="modal-panel grp-panel" role="dialog" aria-modal="true" aria-labelledby="group-title">
    <div class="grp-mhead">新建群聊
      <button class="grp-x" id="grp-close" type="button" title="关闭" aria-label="关闭">✕</button>
    </div>
    <div class="grp-mbody">
      <div class="grp-l">名称</div>
      <!-- 与群聊视图头部的 `#grp-name`（U01a 的验收读它）区分：弹窗里的名字输入是
           `#grp-name-input`。原型里两者同名，本页只能有一个 id。 -->
      <input class="grp-inp" id="grp-name-input" type="text" placeholder="给这个群聊命名"
             maxlength="40" aria-label="群聊名称" autocomplete="off">
      <div class="grp-row"><span class="grp-l">成员 <span id="grp-count">(0)</span></span>
        <!-- Q6：原型里这个链接没有 handler；本刀实现「筛到已勾选的行」。 -->
        <button class="grp-link" id="grp-show-selected" type="button"
                aria-pressed="false">显示已选</button>
      </div>
      <input class="grp-inp" id="grp-filter" type="text" placeholder="筛选 Bot" maxlength="40"
             aria-label="筛选 Bot" autocomplete="off" spellcheck="false">
      <div class="grp-hint">选 2–10 个；可以整组选，也可以一个个选</div>
      <div class="grp-members" id="grp-members"></div>
      <p class="modal-error" id="group-error" role="alert" hidden></p>
    </div>
    <div class="grp-mfoot">
      <button class="rkb-pillbtn" type="button" data-close-group>取消</button>
      <button class="rkb-pillbtn primary" id="grp-create" type="button" disabled>创建群聊</button>
    </div>
  </div>
</div>
<div class="modal" id="folder-modal" hidden>
  <div class="modal-mask" data-close-folder></div>
  <div class="modal-panel grp-panel" role="dialog" aria-modal="true" aria-labelledby="folder-title">
    <div class="grp-mhead">新建分组
      <button class="grp-x" type="button" data-close-folder title="关闭"
              aria-label="关闭">✕</button>
    </div>
    <div class="grp-mbody">
      <div class="grp-l">名称</div>
      <input class="grp-inp" id="folder-name" type="text" placeholder="给这个分组命名"
             maxlength="30"
             aria-label="分组名称" autocomplete="off">
      <div class="grp-hint">分组是 Bot 的文件夹：在侧栏里分组显示，
        建群聊或加仓库时可以整组选择。</div>
      <p class="modal-error" id="folder-error" role="alert" hidden></p>
    </div>
    <div class="grp-mfoot">
      <button class="rkb-pillbtn" type="button" data-close-folder>取消</button>
      <button class="rkb-pillbtn primary" id="folder-create" type="button">创建分组</button>
    </div>
  </div>
</div>
<div class="modal" id="addrepo-modal" hidden>
  <div class="modal-mask" data-close-repo></div>
  <div class="modal-panel nb-panel" role="dialog" aria-modal="true" aria-labelledby="addrepo-title">
    <div class="nb-h" id="addrepo-title">添加仓库
      <button class="modal-x" type="button" data-close-repo title="关闭"
              aria-label="关闭">✕</button>
    </div>
    <div class="nb-body">
      <div class="grp-l">名称</div>
      <input class="grp-inp" id="repo-name" type="text" placeholder="给这个仓库命名" maxlength="60"
             aria-label="仓库名称" autocomplete="off">
      <div class="grp-l">本地路径</div>
      <div class="nb-pathrow">
        <input class="grp-inp" id="repo-path" type="text" placeholder="~/code/project 或点「浏览…」"
               aria-label="本地路径" autocomplete="off" spellcheck="false">
        <button class="nb-browse" id="repo-browse" type="button"
                title="用系统的文件夹选择器挑一个目录">浏览…</button>
      </div>
      <p class="nb-detect" id="repo-detect" role="status" aria-live="polite" data-state="idle"></p>
      <div class="grp-l">上游</div>
      <input class="grp-inp" id="repo-upstream" type="text" placeholder="owner/repo"
             aria-label="上游" autocomplete="off" spellcheck="false" readonly
             title="来自这个仓库的 git remote origin；内核没有设置上游的帧">
      <div class="grp-row" style="margin-top:4px"><span class="grp-l">参与的 Bot
        <span id="repo-count">(0)</span></span></div>
      <div class="grp-hint">按分组选，或一个个选；之后也可以改</div>
      <div class="grp-members" id="repo-members"></div>
      <div class="grp-hint">仓库 = 一个群聊 + 代码视图：Bot 在里面工作，
        打开仓库视图可以看 Code / 提交 / 分支。</div>
      <p class="modal-error" id="addrepo-error" role="alert" hidden></p>
    </div>
    <div class="nb-foot">
      <button class="rkb-pillbtn" type="button" data-close-repo>取消</button>
      <button class="rkb-pillbtn primary" id="repo-create" type="button">添加</button>
    </div>
  </div>
</div>
<!-- ================= U06 · 派活给 Bot（Q9：原型只画了按钮、没有弹窗） =================
     复用 U01b 那套居中弹窗语言（.modal / .modal-mask / .modal-panel + popIn/popOut + ✕/遮罩/
     Escape/焦点陷阱），不另起一套。三个字段按 Q9 的裁决：Bot（`bot.list`，仓库作用域）、
     工作流（`workstream.list`，或「自动分配」→ `workstream.allocate`）、prompt；
     真正派活走 `task.dispatch`（U06-S05），应答是 taskId 的唯一来源。 -->
<div class="modal" id="dispatch-modal" hidden>
  <div class="modal-mask" data-close-dispatch></div>
  <div class="modal-panel grp-panel" role="dialog" aria-modal="true"
       aria-labelledby="dispatch-title">
    <div class="grp-mhead" id="dispatch-title">派活给 Bot
      <button class="grp-x" type="button" data-close-dispatch title="关闭"
              aria-label="关闭">✕</button>
    </div>
    <div class="grp-mbody">
      <div class="grp-l">Bot
        <span class="ix-dispatch-repo" id="dispatch-repo" data-source="repo.list"></span>
      </div>
      <select class="grp-inp" id="dispatch-bot" aria-label="派活给哪个 Bot">
        <option value="">正在读取 Bot…</option>
      </select>
      <div class="grp-l">工作流</div>
      <select class="grp-inp" id="dispatch-ws" aria-label="用哪个工作流">
        <option value="">正在读取工作流…</option>
      </select>
      <div class="grp-hint" id="dispatch-ws-hint">选中 Bot 后列出它在本仓库的活动工作流。</div>
      <div class="grp-l">要它做什么</div>
      <textarea class="grp-inp dispatch-prompt" id="dispatch-prompt" rows="3"
                maxlength="20000" placeholder="一句话说明这次派活（必填）"
                aria-label="派活提示词"></textarea>
      <p class="modal-error" id="dispatch-error" role="alert" hidden></p>
    </div>
    <div class="grp-mfoot">
      <button class="rkb-pillbtn" type="button" data-close-dispatch>取消</button>
      <button class="rkb-pillbtn primary" id="dispatch-submit" type="button">派活</button>
    </div>
  </div>
</div>
<!-- =====================================================================
     U07 · 设置弹窗（原型 #settings-modal，P:1946–2061）。左侧 7 项导航 + 右侧 7 个面板。
     结构、类名、文案、几何全部抄原型；**行为**按 §17 Q13 裁决分两类：
       五个真设置（外观 / 模型·提供商 / 审批模式 / 仓库评审策略 / 记忆·工作区）接线；
       其余控件真 `disabled` + `M5` 标签（永不静默、永不占位 toast）。
     节点上的 `data-wired="settings"` 之类标记是给浏览器验收用的**合同**：验收脚本枚举
     `.st-pane` 里每个控件，凡没有 data-wired 的必须 disabled 且它的行里有 `.st-tag` M5。
     ===================================================================== -->
<div class="modal" id="settings-modal" hidden>
  <div class="modal-mask" data-close-settings></div>
  <div class="st-panel" role="dialog" aria-modal="true" aria-labelledby="st-title">
    <aside class="st-nav" id="st-nav" aria-label="设置分区">
      <div class="st-nav-h">设置</div>
      <button class="st-nav-item on" type="button" data-st="general" data-title="通用"
              data-desc="账户、外观和聊天偏好。"><svg width="15" height="15" viewBox="0 0 16 16"
                fill="currentColor" aria-hidden="true"><path
                  d="M8 0a1.75 1.75 0 0 1 1.75 1.75v.3c.48.13.94.32 1.36.56l.21-.21a1.75 1.75 0 0
                    1 2.47 2.47l-.21.21c.24.42.43.88.56 1.36h.3a1.75 1.75 0 0 1 0 3.5h-.3c-.13.48
                    -.32.94-.56 1.36l.21.21a1.75 1.75 0 0 1-2.47 2.47l-.21-.21c-.42.24-.88.43-1.36
                    .56v.3a1.75 1.75 0 0 1-3.5 0v-.3a6.3 6.3 0 0 1-1.36-.56l-.21.21a1.75 1.75 0 0
                    1-2.47-2.47l.21-.21a6.3 6.3 0 0 1-.56-1.36h-.3a1.75 1.75 0 0 1 0-3.5h.3c.13
                    -.48.32-.94.56-1.36l-.21-.21a1.75 1.75 0 0 1 2.47-2.47l.21.21c.42-.24.88-.43
                    1.36-.56v-.3A1.75 1.75 0 0 1 8 0Zm0 4.5a3.5 3.5 0 1 0 0 7 3.5 3.5 0 0 0
                    0-7Z"/></svg>通用</button>
      <button class="st-nav-item" type="button" data-st="model" data-title="模型"
              data-desc="你的 Bot 使用哪些模型与通道。"><svg width="15" height="15"
                viewBox="0 0 16 16" fill="currentColor" aria-hidden="true"><path
                  d="M4.75 0h6.5A2.75 2.75 0 0 1 14 2.75v10.5A2.75 2.75 0 0 1 11.25 16h-6.5A2.75
                    2.75 0 0 1 2 13.25V2.75A2.75 2.75 0 0 1 4.75 0Zm0 1.5c-.69 0-1.25.56-1.25
                    1.25v10.5c0 .69.56 1.25 1.25 1.25h6.5c.69 0 1.25-.56 1.25-1.25V2.75c0-.69-.56
                     -1.25-1.25-1.25Z
                    M5.5 4h5v1.5h-5Zm0 3h5v1.5h-5Zm0 3h3v1.5h-3Z"/></svg>模型</button>
      <button class="st-nav-item" type="button" data-st="approval" data-title="审批"
              data-desc="Bot 何时在行动前先征求你的确认。"><svg width="15" height="15"
                viewBox="0 0 16 16" fill="currentColor" aria-hidden="true"><path
                  d="M7.467.133a1.748 1.748 0 0 1 1.066 0l5.25 1.68A1.75 1.75 0 0 1 15 3.48V7c0
                    1.566-.32 3.182-1.303 4.682-.983 1.498-2.585 2.813-5.032 3.855a1.7 1.7 0 0
                    1-1.33 0c-2.447-1.042-4.049-2.357-5.032-3.855C1.32 10.182 1 8.566 1 7V3.48a1.75
                    1.75 0 0 1 1.217-1.667Z"/></svg>审批</button>
      <button class="st-nav-item" type="button" data-st="repo" data-title="仓库"
              data-desc="绑定的仓库、默认评审策略和上游。"><svg width="15" height="15"
                viewBox="0 0 16 16" fill="currentColor" aria-hidden="true"><path
                  d="M1.75 1A1.75 1.75 0 0 0 0 2.75v10.5C0 14.216.784 15 1.75 15h12.5A1.75 1.75 0
                    0 0 16 13.25v-8.5A1.75 1.75 0 0 0 14.25 3H7.5a.25.25 0 0 1-.2-.1l-.9-1.2C6.07
                    1.26 5.55 1 5 1H1.75Z"/></svg>仓库</button>
      <button class="st-nav-item" type="button" data-st="memory" data-title="记忆"
              data-desc="你的 Bot 在会话之间记住的内容。"><svg width="15" height="15"
                viewBox="0 0 16 16" fill="currentColor" aria-hidden="true"><path
                  d="M8 0a8 8 0 1 1 0 16A8 8 0 0 1 8 0ZM4.5 11.5a.75.75 0 0 0 0 1.5h7a.75.75 0 0 0
                    0-1.5Zm0-3a.75.75 0 0 0 0 1.5h7a.75.75 0 0 0 0-1.5Zm0-3a.75.75 0 0 0 0 1.5h7a.75
                    .75 0 0 0 0-1.5Z"/></svg>记忆</button>
      <button class="st-nav-item" type="button" data-st="workspace" data-title="工作区"
              data-desc="Bot 的电脑：git worktree 的位置与上限。"><svg width="15" height="15"
                viewBox="0 0 16 16" fill="currentColor" aria-hidden="true"><path
                  d="M2.75 1A2.75 2.75 0 0 0 0 3.75v7.5A2.75 2.75 0 0 0 2.75 14h4.5v-2.5H2.25a.75.75
                    0 0 1-.75-.75v-7c0-.69.56-1.25 1.25-1.25h10.5c.69 0 1.25.56 1.25 1.25v7a.75.75 0
                    0 1-.75.75H8.75V14h4.5A2.75 2.75 0 0 0 16 11.25v-7.5A2.75 2.75 0 0 0 13.25
                    1ZM5 15.25a.75.75 0 0 1 .75-.75h4.5a.75.75 0 0 1 0 1.5h-4.5a.75.75 0 0
                    1-.75-.75Z"/></svg>工作区</button>
      <button class="st-nav-item" type="button" data-st="update" data-title="更新"
              data-desc="版本与发布通道。"><svg width="15" height="15" viewBox="0 0 16 16"
                fill="currentColor" aria-hidden="true"><path
                  d="M8 1.5a6.5 6.5 0 1 1-6.29 8.13.75.75 0 1 1 1.45-.38A5 5 0 1 0 3.5
                    8v-1.5H2a.75.75 0 0 1 0-1.5h3.5v3.5H4A.75.75 0 0 1 3.25 8h.75A6.5 6.5 0 0 1 8
                    1.5Z"/></svg>更新</button>
      <div class="st-nav-foot" id="st-nav-foot">Postel Studio · %%VERSION%%</div>
    </aside>
    <div class="st-body">
      <div class="st-head">
        <div><h2 id="st-title">通用</h2><p id="st-desc">账户、外观和聊天偏好。</p></div>
        <button class="st-x" type="button" data-close-settings title="关闭"
                aria-label="关闭">✕</button>
      </div>
      <div class="st-panes" id="st-panes">
        <!-- ============ 通用 ============ -->
        <section class="st-pane on" data-stpane="general" aria-label="通用">
          <div class="st-sec"><div class="st-sec-h">本机账户</div>
            <div class="st-card">
              <div class="st-row">
                <div class="st-lab">本机身份
                  <div class="st-sub" id="st-identity">local · 仅本机回环，没有远端账户。</div>
                </div>
                <button class="st-btn" type="button" disabled aria-disabled="true"
                        title="编辑本机账户属于 M5">编辑<span class="st-tag m5">M5</span></button>
              </div>
            </div>
          </div>
          <div class="st-sec"><div class="st-sec-h">偏好设置</div>
            <div class="st-card">
              <div class="st-row"><div class="st-lab">外观</div>
                <div class="st-seg" id="st-theme" role="group" aria-label="外观">
                  <button type="button" data-theme-choice="system">系统</button>
                  <button type="button" data-theme-choice="light">浅色</button>
                  <button type="button" data-theme-choice="dark">深色</button>
                </div>
              </div>
              <div class="st-row"><div class="st-lab">侧栏密度
                  <div class="st-sub">密度会改变左栏行高（Q13：属于 M5）。</div></div>
                <div class="st-seg" id="st-density" role="group" aria-label="侧栏密度">
                  <button type="button" disabled aria-disabled="true"
                          title="侧栏密度属于 M5（Q13）">舒适</button>
                  <button type="button" disabled aria-disabled="true"
                          title="侧栏密度属于 M5（Q13）">紧凑</button>
                </div><span class="st-tag m5">M5</span>
              </div>
              <div class="st-row"><div class="st-lab">语言</div>
                <span class="st-mono" id="st-locale">简体中文</span><span
                  class="st-tag m5">M5</span></div>
              <div class="st-row"><div class="st-lab">时区</div>
                <span class="st-mono" id="st-timezone">Asia/Shanghai</span><span
                  class="st-tag m5">M5</span></div>
            </div>
          </div>
          <div class="st-sec"><div class="st-sec-h">聊天</div>
            <div class="st-card">
              <div class="st-row"><div class="st-lab">按 Enter 发送</div>
                <label class="st-switch disabled" title="聊天偏好属于 M5（U02 之后由会话层决定）">
                  <input type="checkbox" checked disabled aria-disabled="true"><i></i></label>
                <span class="st-tag m5">M5</span></div>
              <div class="st-row"><div class="st-lab">流式回复</div>
                <label class="st-switch disabled" title="聊天偏好属于 M5（U02 之后由会话层决定）">
                  <input type="checkbox" checked disabled aria-disabled="true"><i></i></label>
                <span class="st-tag m5">M5</span></div>
              <div class="st-row"><div class="st-lab">显示工具活动</div>
                <label class="st-switch disabled" title="聊天偏好属于 M5（U02 之后由会话层决定）">
                  <input type="checkbox" checked disabled aria-disabled="true"><i></i></label>
                <span class="st-tag m5">M5</span></div>
              <div class="st-row"><div class="st-lab">自动加载网络图片</div>
                <label class="st-switch disabled" title="聊天偏好属于 M5（U02 之后由会话层决定）">
                  <input type="checkbox" disabled aria-disabled="true"><i></i></label>
                <span class="st-tag m5">M5</span></div>
            </div>
          </div>
          <div class="st-sec"><div class="st-sec-h">安全</div>
            <div class="st-card">
              <div class="st-row">
                <div class="st-lab">仅本地回环
                  <div class="st-sub">内核只绑定 127.0.0.1，不开放远程访问。</div>
                </div><span class="st-tag ok">已启用</span>
              </div>
            </div>
          </div>
          <div class="st-sec"><div class="st-sec-h">数据</div>
            <div class="st-card">
              <div class="st-row">
                <div class="st-lab">导出 / 导入
                  <div class="st-sub">本地数据打包与恢复，M5 落地。</div>
                </div><span class="st-tag m5">M5</span>
              </div>
            </div>
          </div>
        </section>
        <!-- ============ 模型（U11 · issue #124；参考图 dsh-model-reference/01） ============ -->
        <section class="st-pane" data-stpane="model" aria-label="模型">
          <div class="st-sec"><div class="st-sec-h">模型提供商</div>
            <div class="st-card" id="st-providers" data-source="provider.list">
              <div class="st-empty" id="st-providers-empty">正在读取提供商…</div>
            </div>
            <button class="st-dashed" type="button" id="st-provider-add" data-wired="provider">
              ＋ 添加模型提供商</button>
          </div>
          <div class="st-sec"><div class="st-sec-h">默认模型</div>
            <div class="st-card">
              <div class="st-row">
                <div class="st-lab">默认模型
                  <div class="st-sub" id="st-default-sub">新的一跑使用这个模型。</div>
                </div>
                <select class="st-select" id="st-default-model" data-wired="settings"
                        aria-label="默认模型"></select>
              </div>
              <div class="st-row">
                <div class="st-lab">推理档位
                  <div class="st-sub" id="st-reasoning-sub">发给模型提供方的推理强度。</div>
                </div>
                <select class="st-select" id="st-default-reasoning" data-wired="settings"
                        aria-label="默认推理档位"></select>
              </div>
            </div>
          </div>
        </section>
        <!-- ============ 审批 ============ -->
        <section class="st-pane" data-stpane="approval" aria-label="审批">
          <div class="st-sec"><div class="st-sec-h">模式</div>
            <div class="st-card">
              <div class="st-row">
                <div class="st-lab">审批模式
                  <div class="st-sub">自动：符合任务的动作直接执行，越界或不可逆时询问。</div>
                </div>
                <div class="st-seg" id="st-approval" role="group" aria-label="审批模式">
                  <button type="button" data-approval="never"
                          data-wired="settings">从不询问</button>
                  <button type="button" data-approval="auto"
                          data-wired="settings">自动</button>
                  <button type="button" data-approval="ask"
                          data-wired="settings">询问</button>
                </div>
              </div>
            </div>
          </div>
          <div class="st-sec"><div class="st-sec-h">规则</div>
            <div class="st-card">
              <div class="st-row">
                <div class="st-lab">受保护路径
                  <div class="st-sub">.github/、AGENTS.md、安全与权限模块。</div>
                </div><span class="st-tag">永远询问</span>
              </div>
              <div class="st-row"><div class="st-lab">添加规则</div>
                <button class="st-btn" type="button" disabled aria-disabled="true"
                        title="自定义审批规则属于 M5">添加<span
                          class="st-tag m5">M5</span></button></div>
            </div>
          </div>
        </section>
        <!-- ============ 仓库 ============ -->
        <section class="st-pane" data-stpane="repo" aria-label="仓库">
          <div class="st-sec"><div class="st-sec-h">仓库</div>
            <div class="st-card">
              <div class="st-row"><div class="st-lab">已绑定</div>
                <span class="st-mono" id="st-repo-count">0 个</span></div>
              <div class="st-row"><div class="st-lab">main 集成者</div>
                <span class="st-mono">Maintainer</span></div>
            </div>
          </div>
          <div class="st-sec"><div class="st-sec-h">默认评审策略</div>
            <div class="st-card" id="st-repo-policies">
              <div class="st-empty" id="st-repo-empty">还没有绑定仓库。在左栏「仓库」区绑定一个
                之后，可以在这里改它的评审策略。</div>
            </div>
          </div>
          <div class="st-sec"><div class="st-sec-h">上游</div>
            <div class="st-card">
              <div class="st-row">
                <div class="st-lab">upstream
                  <div class="st-sub">只读展示；同步与 PR 是 M5。</div>
                </div><span class="st-tag">未配置</span>
              </div>
              <div class="st-row"><div class="st-lab">fork 源</div>
                <span class="st-mono">postel-studio/postel-studio</span></div>
            </div>
          </div>
        </section>
        <!-- ============ 记忆 ============ -->
        <section class="st-pane" data-stpane="memory" aria-label="记忆">
          <div class="st-sec"><div class="st-sec-h">共享记忆</div>
            <div class="st-card">
              <div class="st-row">
                <div class="st-lab">charter.md
                  <div class="st-sub" id="st-memory-sub">所有 Bot 读取并更新自己的 charter
                    （每个 Bot 一份）。</div>
                </div>
                <button class="st-btn" type="button" id="st-charter-open" data-wired="charter"
                        disabled aria-disabled="true"
                        title="选中一个 Bot 之后可以打开它的 charter">打开</button>
              </div>
            </div>
            <pre class="st-pre" id="st-charter-text" hidden></pre>
          </div>
          <div class="st-sec"><div class="st-sec-h">上下文</div>
            <div class="st-card">
              <div class="st-row"><div class="st-lab">charter 注入</div>
                <span class="st-tag ok" id="st-inject-tag">已启用</span></div>
              <div class="st-row"><div class="st-lab">预算</div>
                <span class="st-mono" id="st-budget">— / 64 KiB</span></div>
            </div>
          </div>
        </section>
        <!-- ============ 工作区 ============ -->
        <section class="st-pane" data-stpane="workspace" aria-label="工作区">
          <div class="st-sec"><div class="st-sec-h">工作区</div>
            <div class="st-card">
              <div class="st-row"><div class="st-lab">状态根</div>
                <span class="st-mono" id="st-state-root">%%STATE_ROOT%%</span></div>
              <div class="st-row"><div class="st-lab">每个 Bot</div>
                <span class="st-mono">1 个 worktree</span></div>
              <div class="st-row"><div class="st-lab">当前工作区
                  <div class="st-sub">来自 worktree.list（已绑定的仓库里真的有目录的那些）。</div>
                </div><span class="st-mono" id="st-worktree-count">— 个</span></div>
              <div class="st-row"><div class="st-lab">checkout 上限
                  <div class="st-sub">工作流 + 修复分支；回收需要干净。</div>
                </div><span class="st-tag m5">M5</span></div>
            </div>
          </div>
          <div class="st-sec"><div class="st-sec-h">回收</div>
            <div class="st-card">
              <div class="st-row">
                <div class="st-lab">受控 reset
                  <div class="st-sub">用户主工作区永不被 reset。</div>
                </div><span class="st-tag ok">仅 Bot 工作区</span>
              </div>
            </div>
          </div>
        </section>
        <!-- ============ 更新 ============ -->
        <section class="st-pane" data-stpane="update" aria-label="更新">
          <div class="st-sec"><div class="st-sec-h">版本</div>
            <div class="st-card">
              <div class="st-row"><div class="st-lab">当前版本</div>
                <span class="st-mono" id="st-version">%%VERSION%% · M4</span></div>
              <div class="st-row"><div class="st-lab">发布通道</div>
                <span class="st-mono">本地构建</span></div>
            </div>
          </div>
          <div class="st-sec"><div class="st-sec-h">更新</div>
            <div class="st-card">
              <div class="st-row">
                <div class="st-lab">检查更新
                  <div class="st-sub">自动更新属于 M5。</div>
                </div>
                <button class="st-btn" type="button" disabled aria-disabled="true"
                        title="自动更新属于 M5">已是最新</button>
              </div>
            </div>
          </div>
        </section>
      </div>
      <p class="st-note" id="st-note" role="status" aria-live="polite" hidden></p>
    </div>
  </div>
</div>
<!-- =====================================================================
     U11 · 添加 / 编辑模型提供商弹窗（参考图 dsh-model-reference/02 · 03 · 04）
     两处对齐与一处**不**对齐，都写在规格 §2：
       - 页签 第三方模型提供商 / 自定义模型 API 保留；前者只是"预填"，不是协议目录（D1）。
       - 协议下拉的选项只来自 provider.list.protocols（D2），页面不写死一张表。
       - 密钥只写出站、从不回填（D3）：编辑时这一格恒为空，旁边写「留空表示不修改」。
     弹窗注册在 DIALOG_IDS（data-close-provider），Escape / Tab 陷阱走 U07 的同一套机制。
     ===================================================================== -->
<div class="modal" id="provider-modal" hidden>
  <div class="modal-mask" data-close-provider></div>
  <div class="modal-panel grp-panel pv-panel" role="dialog" aria-modal="true"
       aria-labelledby="pv-title">
    <div class="grp-mhead" id="pv-title">添加模型提供商
      <button class="grp-x" type="button" data-close-provider title="关闭"
              aria-label="关闭">✕</button>
    </div>
    <div class="grp-mbody">
      <div class="pv-tabs" id="pv-tabs" role="tablist" aria-label="添加方式">
        <button type="button" role="tab" data-pvtab="preset" class="on" aria-selected="true"
                data-wired="provider">第三方模型提供商</button>
        <button type="button" role="tab" data-pvtab="custom" aria-selected="false"
                data-wired="provider">自定义模型 API</button>
      </div>
      <div id="pv-pane-preset" role="tabpanel" aria-label="第三方模型提供商">
        <p class="grp-hint">下面是公开的 OpenAI 兼容端点。选中只是把显示名称和 API 地址填进表单，
          协议仍由运行时决定；连不通时点「获取可用模型」会显示内核的真实错误。</p>
        <div id="pv-presets"></div>
      </div>
      <div id="pv-pane-custom" role="tabpanel" aria-label="自定义模型 API" hidden>
        <p class="grp-hint">连接中转站、自部署服务或其他 OpenAI 兼容接口，
          需填写 API 地址和模型。</p>
        <div class="pv-grid">
          <div class="pv-f">
            <label class="grp-l" for="pv-id">Provider ID</label>
            <input class="grp-inp" type="text" id="pv-id" maxlength="47" spellcheck="false"
                   autocomplete="off" placeholder="acme-gateway" data-wired="provider">
            <div class="grp-hint" id="pv-id-hint">以小写字母开头的标识，唯一标识该提供商，
              并用于派生凭据名。</div>
          </div>
          <div class="pv-f">
            <label class="grp-l" for="pv-name">显示名称</label>
            <input class="grp-inp" type="text" id="pv-name" maxlength="80" autocomplete="off"
                   placeholder="显示名称" data-wired="provider">
            <div class="grp-hint">列表里显示这个名字。</div>
          </div>
        </div>
        <div class="pv-grid">
          <div class="pv-f">
            <label class="grp-l" for="pv-protocol">API 协议</label>
            <select class="grp-inp" id="pv-protocol" data-wired="provider"></select>
            <div class="grp-hint" id="pv-protocol-hint">只列出运行时真正能说的协议。</div>
          </div>
          <div class="pv-f">
            <label class="grp-l" for="pv-base">API 地址</label>
            <input class="grp-inp" type="text" id="pv-base" spellcheck="false" autocomplete="off"
                   placeholder="https://gateway.example/v1" data-wired="provider">
            <div class="grp-hint">到 /v1 为止；模型探测会请求它下面的 /models。</div>
          </div>
        </div>
        <label class="grp-l" for="pv-key">API 密钥</label>
        <input class="grp-inp" type="password" id="pv-key" autocomplete="off" spellcheck="false"
               placeholder="输入 API 密钥" data-wired="provider">
        <div class="grp-hint" id="pv-key-hint">密钥只在提交时发给内核，由它存进本机保险库；
          保存后页面再也读不到它。</div>
        <div class="pv-models-h">
          <span class="t">模型</span>
          <span class="spacer"></span>
          <button class="rkb-pillbtn" type="button" id="pv-probe" data-wired="provider">
            获取可用模型</button>
        </div>
        <div class="pv-probe-out" id="pv-probe-out" role="status" aria-live="polite" hidden></div>
        <div id="pv-models"></div>
        <button class="rkb-pillbtn" type="button" id="pv-add-model" data-wired="provider">
          ＋ 添加模型</button>
      </div>
      <p class="modal-error" id="pv-error" role="alert" hidden></p>
    </div>
    <div class="grp-mfoot">
      <button class="rkb-pillbtn" type="button" data-close-provider>取消</button>
      <button class="rkb-pillbtn primary" type="button" id="pv-save"
              data-wired="provider">创建提供商</button>
    </div>
  </div>
</div>
<!-- U12 · 模型选择器：对话框底行与 Bot 右栏**共用同一个** popover（规格 U12 D2）。
     列表内容由 `provider.list` 渲染、当前值由 `settings.get` 渲染；选择写 `settings.set`。
     骨架是静态 HTML（id 与 JS 的 getElementById 一次对得上），行由 createElement 生成。 -->
<div class="mp-pop" id="model-picker" role="dialog" aria-label="模型" hidden>
  <div class="mp-search-row" id="model-picker-searchrow">
    <svg width="14" height="14" viewBox="0 0 16 16" fill="currentColor" aria-hidden="true"><path
      d="M10.68 11.74a6 6 0 0 1-7.922-8.982 6 6 0 0 1 8.982 7.922l3.04 3.04a.749.749 0 0
        1-.326 1.275.749.749 0 0 1-.734-.215ZM11.5 7a4.499 4.499 0 1 0-8.997 0A4.499 4.499 0
        0 0 11.5 7Z"/></svg>
    <input class="mp-search" id="model-picker-search" type="text" placeholder="搜索模型…"
           role="combobox" aria-expanded="true" aria-controls="model-picker-list"
           aria-autocomplete="list" aria-label="搜索模型" autocomplete="off">
  </div>
  <div class="mp-list" id="model-picker-list" role="listbox" aria-label="模型" tabindex="-1"></div>
  <div class="mp-foot" id="model-picker-foot" hidden></div>
</div>
<script>
(function () {
  "use strict";
  var HEARTBEAT_INTERVAL_MS = %%HEARTBEAT_INTERVAL_MS%%;  // 到点没回包就判死
  var RECONNECT_DELAY_MS = %%RECONNECT_DELAY_MS%%;        // 点「重连」到发起的间隔
  var CONNECT_TIMEOUT_MS = 2000;                         // 握手超时，也算失败
  // 错误码 → 可读中文（07 §1.3；由 render_index 从 ERROR_TEXT 注入，只含静态文案）
  var ERROR_TEXT = %%ERROR_TEXT%%;
  var ERROR_TEXT_FALLBACK = "%%ERROR_TEXT_FALLBACK%%";  // 静态常量，不来自服务端（绑定表单专用）
  var UNKNOWN_CODE_TEXT = "%%UNKNOWN_CODE_TEXT%%";      // S18 D3：表外码的统一兜底

  var metaPath = document.querySelector('meta[name="postel-ws-path"]');
  var metaTicket = document.querySelector('meta[name="postel-handshake"]');
  var content = document.getElementById("content");
  var statusEl = document.getElementById("status");
  var statusText = document.getElementById("status-text");
  var button = document.getElementById("reconnect");

  var socket = null;
  var seq = 0;            // 请求 id 计数，只用于配对 res
  var beatTimer = null;   // 心跳定时器
  var connectTimer = null;
  var awaitingBeatId = null;
  var pending = {};       // 请求 id → 回调（仓库区要拿 res 里的数据 / 错误码）
  var bindPending = false;

  // 仓库区元素
  var reposEl = document.getElementById("repos");
  var bindForm = document.getElementById("bind-form");
  var bindInput = document.getElementById("bind-path");
  var bindButton = document.getElementById("bind-button");
  var reposError = document.getElementById("repos-error");
  var repoState = document.getElementById("repo-state");
  var repoList = document.getElementById("repo-list");
  var repoEmpty = document.getElementById("repo-empty");
  // S18 D6：断线原因（连接尝试失败 vs 连上后掉线）
  var statusHint = document.getElementById("status-hint");

  // 分支面板元素（S4 D6）
  var branchesEl = document.getElementById("branches");
  var branchesTitle = document.getElementById("branches-title");
  var branchesState = document.getElementById("branches-state");
  var branchesError = document.getElementById("branches-error");
  var branchList = document.getElementById("branch-list");
  var branchEmpty = document.getElementById("branch-empty");
  // 分支面板**自己的**兜底：按码映射之外的码显示这句。**不要**用 ERROR_TEXT_FALLBACK——
  // 那是绑定表单的「绑定失败」，在分支面板里答"绑定失败"是错的。
  var BRANCH_ERROR_FALLBACK = "读取分支列表失败";
  var selectedRepoId = null;      // 当前选中的仓库（断连时保留：重连后自动重取，D6）
  var selectedRepoName = "";
  var branchRequestToken = 0;     // 只认最后一次分支请求的回包（切仓库/断连时让旧回包作废）

  // 差异面板元素（S5 D9）
  var diffEl = document.getElementById("diff");
  var diffTitle = document.getElementById("diff-title");
  var diffForm = document.getElementById("diff-form");
  var diffBase = document.getElementById("diff-base");
  var diffHead = document.getElementById("diff-head");
  var diffState = document.getElementById("diff-state");
  var diffError = document.getElementById("diff-error");
  var diffTruncated = document.getElementById("diff-truncated");
  var diffStat = document.getElementById("diff-stat");
  var diffPatch = document.getElementById("diff-patch");
  // 差异面板**自己的**兜底（同分支面板的纪律：不能答"绑定失败"）。
  var DIFF_ERROR_FALLBACK = "读取差异失败";
  var DIFF_HINT = "点左侧分支查看它与默认分支的差异，或在上方填两个 ref";
  var repoDefaultBranches = {};   // repoId → 默认分支（点分支行时 base 的来源；null = HEAD 游离）
  var selectedBranchName = null;  // 当前点选的分支行（分支列表重建后恢复 data-selected）
  var diffRequestToken = 0;       // 只认最后一次 diff 请求的回包（同 branchRequestToken）

  // Bots 区与 charter 面板（S6 D8）
  var botsEl = document.getElementById("bots");
  var botsState = document.getElementById("bots-state");
  var botsError = document.getElementById("bots-error");
  var botList = document.getElementById("bot-list");
  // T65：`#bot-empty` 是 M3 面板的空态（S6/S8/s18 的脚本与 test_states 按它读）；U02 的
  // 会话空态另有 id（`#bot-thread-empty`），两个 id 不能相同，否则 getElementById 永远只
  // 拿到文档里靠前的那一个。
  var botEmpty = document.getElementById("bot-empty");
  var charterEl = document.getElementById("charter");
  var charterTitle = document.getElementById("charter-title");
  var charterState = document.getElementById("charter-state");
  var charterError = document.getElementById("charter-error");
  var charterMemory = document.getElementById("charter-memory");
  var charterContent = document.getElementById("charter-content");
  var charterPermissionRow = document.getElementById("charter-permission-row");
  var charterPermission = document.getElementById("charter-permission");
  var BOT_HINT = "选择一个仓库查看它的 Bot";
  var CHARTER_HINT = "点左侧的 Bot 查看它的 charter";
  // 两个面板**自己的**兜底：表外的码不显示绑定场景的「绑定失败」（同分支/差异面板）。
  var BOT_ERROR_FALLBACK = "读取 Bot 列表失败";
  var CHARTER_ERROR_FALLBACK = "读取 charter 失败";
  var selectedBotId = null;       // 选中的 Bot 与 repo 强绑定（D8）；切仓库/断连时清
  var selectedBotName = "";
  var botMemoryPaths = {};        // botId → memoryPath（来自 bot.list；charter.get 不回它）
  // S8：botId → permission。徽标与 charter 面板的下拉**同源**（都来自 bot.list），
  // 所以改权限成功后只需重拉一次列表，两处一起更新。
  var botPermissions = {};
  var auditEl = document.getElementById("audit");
  var auditList = document.getElementById("audit-list");
  var auditState = document.getElementById("audit-state");
  var auditEmpty = document.getElementById("audit-empty");
  // S17：上下文清单（只读；与 audit 面板同构，改动只走 data-state / textContent）
  var contextEl = document.getElementById("context");
  var contextList = document.getElementById("context-list");
  var contextState = document.getElementById("context-state");
  var contextEmpty = document.getElementById("context-empty");
  var botRequestToken = 0;        // 只认最后一次 bot.list 的回包（快速切仓库）
  var charterRequestToken = 0;    // 只认最后一次 charter 请求的回包

  // 新建 Bot（S8 D8）。表单开关只看 hidden；`botCreateBusy` 防连点。
  var botNew = document.getElementById("bot-new");
  var botCreateForm = document.getElementById("bot-create-form");
  var botCreateName = document.getElementById("bot-create-name");
  var botCreatePermission = document.getElementById("bot-create-permission");
  var botCreateSubmit = document.getElementById("bot-create-submit");
  var botCreateCancel = document.getElementById("bot-create-cancel");
  var botCreateError = document.getElementById("bot-create-error");
  var botCreateBusy = false;

  // 工作区卡片（S7 D9）。三条纪律：显隐只由 data-state / hidden 决定；路径与分支只进
  // textContent；**创建是显式动作**（选仓库只读 worktree.list，不会自动建目录）。
  var workspaceEl = document.getElementById("workspace");
  var workspaceForm = document.getElementById("workspace-form");
  var workspaceBase = document.getElementById("workspace-base");
  var workspaceAcquire = document.getElementById("workspace-acquire");
  var workspaceState = document.getElementById("workspace-state");
  var workspaceError = document.getElementById("workspace-error");
  var workspaceEmpty = document.getElementById("workspace-empty");
  var workspaceDetails = document.getElementById("workspace-details");
  var workspaceBot = document.getElementById("workspace-bot");
  var workspacePath = document.getElementById("workspace-path");
  var workspaceBranch = document.getElementById("workspace-branch");
  var workspaceRelease = document.getElementById("workspace-release");

  // Agent 通道卡片（S9 D9）。检测是**显式动作**：页面加载不动它，不偷偷起进程。
  var agentEl = document.getElementById("agent");
  var agentState = document.getElementById("agent-state");
  var agentDetect = document.getElementById("agent-detect");
  var agentError = document.getElementById("agent-error");
  var agentDetail = document.getElementById("agent-detail");
  var agentKind = document.getElementById("agent-kind");
  var agentVersion = document.getElementById("agent-version");
  var agentProtocol = document.getElementById("agent-protocol");
  var agentElapsed = document.getElementById("agent-elapsed");
  var agentFlags = document.getElementById("agent-flags");
  var agentBusy = false;
  var AGENT_HINT = "点「检测 Agent」看本机有没有可用的 Agent";
  var AGENT_ERROR_FALLBACK = "检测失败";
  var WORKSPACE_HINT = "选择一个仓库后分配工作区";
  // 卡片**自己的**兜底：表外的码不显示绑定场景的「绑定失败」（同分支/差异/Bot 面板）。
  var WORKSPACE_ERROR_FALLBACK = "工作区操作失败";
  var workspaceRequestToken = 0;  // 只认最后一次请求的回包（切仓库 / 断连时让旧回包作废）
  var workspaceBusy = false;      // 分配/回收在进行中：按钮置灰，防连点建两个
  var workspaceBotId = null;      // 卡片作用的 Bot = 这个仓库的第一个 Bot（D9，M1 只有一个）
  var workspaceBotName = "";

  // 派活卡片（S10）。卡片显示的是「选中 Bot 的最近一次任务」：dispatch 的应答与
  // task.updated 事件都往这里写，taskId 不匹配的事件直接忽略（页面只跟一个任务）。
  var taskEl = document.getElementById("task");
  var taskState = document.getElementById("task-state");
  var taskForm = document.getElementById("task-form");
  var taskPrompt = document.getElementById("task-prompt");
  var taskDispatch = document.getElementById("task-dispatch");
  var taskPermissionNote = document.getElementById("task-permission-note");
  var taskCancel = document.getElementById("task-cancel");
  var taskRerun = document.getElementById("task-rerun");  // S15：显式重跑（绝不自动派）
  var lastTaskPrompt = "";  // S15：被中断任务的原 prompt，重跑时填回输入框供用户确认/修改
  var taskError = document.getElementById("task-error");
  var taskDetails = document.getElementById("task-details");
  var taskIdLine = document.getElementById("task-id");
  var taskStatusLine = document.getElementById("task-status-line");
  // 候选详情卡（S11）。用户数据（分支/stat）一律 textContent。
  var candidateEl = document.getElementById("candidate");
  var candidateState = document.getElementById("candidate-state");
  var candidateEmpty = document.getElementById("candidate-empty");  // S18 D5
  var candidateBranch = document.getElementById("candidate-branch");
  var candidateStat = document.getElementById("candidate-stat");
  var candidateError = document.getElementById("candidate-error");
  var candidateOpen = document.getElementById("candidate-open");
  var candidateApprove = document.getElementById("candidate-approve");
  var candidateReject = document.getElementById("candidate-reject");
  var candidateReason = document.getElementById("candidate-reason");
  var candidateReasonNote = document.getElementById("candidate-reason-note");
  var candidateRejectReason = document.getElementById("candidate-reject-reason");
  // 变更收件箱（S12）：所有用户数据仍走 textContent，不使用 HTML 注入。
  var inboxEl = document.getElementById("inbox");
  var inboxState = document.getElementById("inbox-state");
  var inboxFilter = document.getElementById("inbox-filter");
  var inboxList = document.getElementById("inbox-list");
  var inboxError = document.getElementById("inbox-error");
  var INBOX_HINT = "选择一个仓库查看它的待审变更";
  var INBOX_ERROR_FALLBACK = "读取收件箱失败";
  var inboxRequestToken = 0;      // 切仓库/筛选竞态：旧回包一律丢弃
  var CANDIDATE_HINT = "还没有候选";
  var currentCandidate = null;    // 当前展示的候选载荷（candidate.list 的条目）
  var TASK_HINT = "选择一个 Bot 后派活";
  var TASK_ERROR_FALLBACK = "派活失败";
  var currentTaskId = null;       // 卡片正在跟踪的任务（evt 只认这个 id）
  var taskBusy = false;           // 派活请求在途：按钮置灰（回包即恢复）
  // 任务状态 → 状态行文案。evt 与应答共用这一张表；表外状态按原样显示（向前兼容）。
  var TASK_STATE_TEXT = {
    queued: "排队中",
    running: "运行中",
    succeeded: "已完成",
    failed: "失败",
    cancelled: "已取消",
    interrupted: "被打断（内核重启过，确认后可重跑）"
  };

  // -------------------------------------------------------------------------
  // U01a · chat-first shell：左栏三段 + 选择模型（规格 docs/design/issues/U01a-shell-rail.md）。
  //
  // 四条纪律（改之前先读规格）：
  //   1. **数据只走 WS 帧**：bot.list（无 repoId = 全局名册）/ folder.list /
  //      group.list / repo.list。本段不读 git、不开 HTTP、不编造行。
  //   2. **显隐只由属性决定**：段上 data-state、主区 data-view、仓库视图 data-tab；JS 不碰
  //      style.display（T8）。空态只在真的拿到空数组时出现；断连永远是「已断开：…未知」。
  //   3. **折叠是类开关**：.bot-folder.closed 由 CSS 过渡（220ms / cubic-bezier(.2,.8,.2,1)），
  //      不在 JS 里写 max-height，否则动画就成了两套实现。
  //   4. **折叠状态是视图偏好**：顺序由服务端（folder.position）决定，折叠集合存在本地键
  //      postel.rail.folders 里；localStorage 不可用时降级为「全展开」，绝不抛出去。
  // -------------------------------------------------------------------------
  var RAIL_STORAGE_KEY = "postel.rail.folders";   // 规格 D5
  // U10 / U01a-S23：左栏收起是**视图偏好**，与分组折叠存在同一个地方（localStorage）；
  // 服务端只有 `settings.theme` 一个外观键，没有 rail 键，所以这里不发明一个服务端帧。
  var RAIL_COLLAPSE_KEY = "postel.rail.collapsed";
  var railEl = document.getElementById("rail");
  var railToggle = document.getElementById("rail-collapse");

  function readRailCollapsed() {
    try { return window.localStorage.getItem(RAIL_COLLAPSE_KEY) === "1"; }
    catch (e) { return false; }
  }

  function applyRailCollapsed(collapsed) {
    document.body.classList.toggle("collapsed", collapsed === true);
    if (railToggle) {
      railToggle.setAttribute("aria-expanded", collapsed === true ? "false" : "true");
      railToggle.title = collapsed === true ? "展开左栏" : "收起左栏";
      railToggle.setAttribute("aria-label", railToggle.title);
    }
    if (railEl) { railEl.dataset.collapsed = collapsed === true ? "1" : "0"; }
  }

  function setRailCollapsed(collapsed) {
    applyRailCollapsed(collapsed);
    try {
      window.localStorage.setItem(RAIL_COLLAPSE_KEY, collapsed === true ? "1" : "0");
    } catch (e) { /* 存储不可用：本次会话仍按内存里的状态收起，不抛 */ }
  }

  if (railToggle) {
    railToggle.addEventListener("click", function () {
      setRailCollapsed(!document.body.classList.contains("collapsed"));
    });
  }
  applyRailCollapsed(readRailCollapsed());
  var mainPane = document.getElementById("main-pane");
  var viewRepo = document.getElementById("view-repo");
  // 段 → 节点与自己的兜底。三种兜底**都不是**绑定表单那句「绑定失败」（规格 D6）。
  function railNodes(prefix) {
    return {
      list: document.getElementById("rail-" + prefix + "-list"),
      state: document.getElementById("rail-" + prefix + "-state"),
      empty: document.getElementById("rail-" + prefix + "-empty"),
      error: document.getElementById("rail-" + prefix + "-error")
    };
  }
  var railSections = {
    bot: { root: document.getElementById("sec-bots"),
      nodes: railNodes("bots"), fallback: "读取 Bot 列表失败", name: "Bot 列表" },
    group: { root: document.getElementById("sec-groups"),
      nodes: railNodes("groups"), fallback: "读取群聊列表失败", name: "群聊列表" },
    repo: { root: document.getElementById("sec-repos"),
      nodes: railNodes("repos"), fallback: "读取仓库列表失败", name: "仓库列表" }
  };
  var railTokens = { bot: 0, group: 0, repo: 0 };   // 每段各一个：旧回包不许覆盖新结果
  var selection = null;            // {kind: "bot"|"group"|"repo", id: string} 或 null（规格 D3）
  var railBots = [];               // 最近一次全局名册（分组与仓库头像都从这里取）
  var railGroups = [];
  var railRepos = [];

  /** U16：`repoId → 名字`。新建 Bot 的入口从"这个仓库还没有 Bot"进来时要显示在建给谁。 */
  function directoryNameForRepo(repoId) {
    if (!repoId) { return ""; }
    for (var r = 0; r < railRepos.length; r++) {
      if (String(railRepos[r].repoId || "") === String(repoId)) {
        return String(railRepos[r].name || "");
      }
    }
    return "";
  }
  var railFolders = [];
  var botPresets = [];             // D09：bot.presets 的 presets（弹窗选项与预选的唯一来源）
  var botPresetsError = null;      // 读失败的原因（错误码）；有错就不给创建，不兜默认值
  var botPresetsToken = 0;
  var railCollapsed = null;        // 懒加载一次；读失败就是 []（规格 D5）
  var BOT_COLORS = ["#6A6BF5", "#3EC5A8", "#F5A03C", "#3B82F6", "#9B5CF6", "#F2622A"];

  // 折叠集合只读一次；localStorage 可能被禁用/私有模式，所以每次访问都包 try（规格 D5）。
  function railCollapsedIds() {
    if (railCollapsed !== null) { return railCollapsed; }
    railCollapsed = [];
    try {
      var raw = window.localStorage.getItem(RAIL_STORAGE_KEY);
      var parsed = raw ? JSON.parse(raw) : [];
      if (Array.isArray(parsed)) {
        for (var i = 0; i < parsed.length; i++) {
          if (typeof parsed[i] === "string" && parsed[i]) { railCollapsed.push(parsed[i]); }
        }
      }
    } catch (e) { railCollapsed = []; }
    return railCollapsed;
  }

  function isRailFolderCollapsed(folderId) {
    var ids = railCollapsedIds();
    for (var i = 0; i < ids.length; i++) { if (ids[i] === folderId) { return true; } }
    return false;
  }

  function setRailFolderCollapsed(folderId, collapsed) {
    var ids = railCollapsedIds();
    var next = [];
    for (var i = 0; i < ids.length; i++) { if (ids[i] !== folderId) { next.push(ids[i]); } }
    if (collapsed) { next.push(folderId); }
    railCollapsed = next;
    try {
      window.localStorage.setItem(RAIL_STORAGE_KEY, JSON.stringify(next));
    } catch (e) { /* 存储不可用：本次会话仍按内存里的集合折叠，不静默改行为 */ }
  }

  // 头像色：服务端给了就用；没给按 botId 稳定派生（同一个 Bot 刷新后还是同一个颜色）。
  function botColor(bot) {
    var given = bot && bot.color ? String(bot.color) : "";
    if (/^#[0-9a-fA-F]{3,8}$/.test(given)) { return given; }
    // 颜色从 `botId` + 名字派生：同一页里两个 Bot 几乎总是分到不同槽位（U02-S25 的「每个 Bot
    // 自己的名字颜色」靠它；只用 id 时两个相邻 ULID 会在模 6 的算术里撞到同一个槽）。
    var seed = String((bot && bot.botId) || "") + "|" + String((bot && bot.name) || "");
    var sum = 0;
    for (var i = 0; i < seed.length; i++) { sum = (sum * 31 + seed.charCodeAt(i)) % 100003; }
    return BOT_COLORS[sum % BOT_COLORS.length];
  }

  function makeBotAvatar(bot, small) {
    var av = document.createElement("span");
    av.className = small ? "rkb-av sm" : "rkb-av";
    av.style.setProperty("--av", botColor(bot));
    var eye1 = document.createElement("i");
    eye1.className = "e";
    var eye2 = document.createElement("i");
    eye2.className = "e";
    av.appendChild(eye1);
    av.appendChild(eye2);
    return av;
  }

  function folderNameOf(folderId) {
    for (var i = 0; i < railFolders.length; i++) {
      if (String(railFolders[i].folderId) === folderId) {
        return String(railFolders[i].name || "");
      }
    }
    return "";
  }

  function botById(botId) {
    for (var i = 0; i < railBots.length; i++) {
      if (String(railBots[i].botId) === botId) { return railBots[i]; }
    }
    return null;
  }

  // 段状态的唯一写入口（规格 D6）：写 data-state 与文案，显隐交给 CSS。
  function setRailState(kind, state, text) {
    var section = railSections[kind];
    if (!section) { return; }
    section.root.dataset.state = state;
    if (state === "empty") {
      if (text) { section.nodes.empty.textContent = text; }
    } else if (state === "error") {
      section.nodes.error.textContent = text || section.fallback;
    } else if (text) {
      section.nodes.state.textContent = text;
    }
  }

  // U01a-S21（U10 改后的语义）：断连 → 清空旧行 + 一条**带原因**的离线行 + 重连控件。
  // 离线行不是空态：`data-state` 仍由 setRailState 写 disconnected，所以「没连上」不会
  // 被读成「没有 Bot」。
  var railOfflineEl = document.getElementById("rail-offline");
  function setRailOffline(offline, reason) {
    if (!railOfflineEl) { return; }
    railOfflineEl.hidden = offline !== true;
    var why = document.getElementById("rail-offline-why");
    if (why && reason) { why.textContent = String(reason); }
    if (railEl) { railEl.dataset.offline = offline === true ? "1" : "0"; }
  }

  // 断连 / 重置：清空行并回 disconnected（规格 D6）。不清 selection —— 重连后按 id 重放。
  function resetRail() {
    var kinds = ["bot", "group", "repo"];
    for (var i = 0; i < kinds.length; i++) {
      var section = railSections[kinds[i]];
      railTokens[kinds[i]] += 1;          // 在途回包作废
      section.nodes.list.textContent = "";      // 不留旧行装新鲜
      setRailState(kinds[i], "disconnected", "已断开：" + section.name + "未知");
    }
    railResetMeta();     // U01c：状态点 / 时间 / 计数也属于上一次连接，一起清
  }

  function railErrorText(kind, code) {
    return ERROR_TEXT[code] || railSections[kind].fallback;   // 表外码不显示「绑定失败」
  }

  // ---- 行渲染：原型 .cbot / .cgroup / .crepo / .bot-folder（规格 D1） ----
  // D09：角色徽标。标签就是 role id（manager / worker），不依赖预设帧是否已到。
  function roleBadge(role) {
    var badge = document.createElement("span");
    badge.className = "role-badge";
    badge.dataset.role = String(role || "");
    badge.textContent = String(role || "—");
    return badge;
  }

  function presetByRole(role) {
    for (var i = 0; i < botPresets.length; i++) {
      if (String(botPresets[i].role) === String(role)) { return botPresets[i]; }
    }
    return null;
  }

  function roleLabel(role) {
    var preset = presetByRole(role);
    return preset ? String(preset.label || role) : String(role || "—");
  }

  function makeRailBotRow(bot, folderName) {
    var btn = document.createElement("button");
    btn.type = "button";
    btn.className = "cbot";
    btn.dataset.railBotId = String(bot.botId || "");
    btn.dataset.railBotFolderId = bot.folderId ? String(bot.folderId) : "";   // U01b：拖拽用
    // U01c：右列的时间与状态点在 `applyRailMeta()` 里按**真实帧**填（Q22：绝不从名字推）。
    // 行先建出来、元数据随后到——`data-rail-meta="pending"` 就是"还不知道"的显式标记，
    // 它不显示任何状态文案，也不给状态点任何颜色类，免得用「空闲」骗一帧。
    btn.dataset.railMeta = "pending";
    btn.draggable = true;                                                       // U01b-S01
    btn.appendChild(makeBotAvatar(bot, false));
    var mid = document.createElement("span");
    mid.className = "mid";
    var nm = document.createElement("span");
    nm.className = "nm";
    nm.textContent = String(bot.name || "（未命名）");
    var snip = document.createElement("span");
    snip.className = "snip";
    // D09：角色徽标（manager / worker，用户的原话），后接权限级别——两根轴并排可见。
    snip.appendChild(roleBadge(bot.role));
    snip.appendChild(document.createTextNode(
      "权限 " + String(bot.permission || "—") + (folderName ? " · " + folderName : "")));
    mid.appendChild(nm);
    mid.appendChild(snip);
    btn.appendChild(mid);
    var right = document.createElement("span");
    right.className = "right";
    var t = document.createElement("span");
    t.className = "t";
    var dot = document.createElement("span");
    dot.className = "rkb-dot";
    dot.title = "状态读取中";
    right.appendChild(t);
    right.appendChild(dot);
    btn.appendChild(right);
    (function (botId) {
      // U01b-S11：刚拖完的那一下 click 不选中（拖拽不是选择手势）。
      btn.addEventListener("click", function () { railRowClick("bot", botId); });
    }(String(bot.botId || "")));
    return btn;
  }

  function makeFolder(folder, bots) {
    var box = document.createElement("div");
    box.className = "bot-folder";
    box.dataset.railFolderId = String(folder.folderId || "");
    var header = document.createElement("button");
    header.type = "button";
    header.className = "folder-h";
    var collapsed = isRailFolderCollapsed(box.dataset.railFolderId);
    if (collapsed) { box.classList.add("closed"); }
    header.setAttribute("aria-expanded", collapsed ? "false" : "true");
    var caret = document.createElement("span");
    caret.className = "caret";
    caret.textContent = "▾";
    var fn = document.createElement("span");
    fn.className = "fn";
    fn.textContent = String(folder.name || "（未命名分组）");
    var fcnt = document.createElement("span");
    fcnt.className = "fcnt";
    fcnt.textContent = String(bots.length);
    header.appendChild(caret);
    header.appendChild(fn);
    header.appendChild(fcnt);
    header.addEventListener("click", function () {
      // 折叠只切类：过渡由 CSS 完成（规格 D4）；状态落 localStorage（规格 D5）。
      var nowClosed = !box.classList.contains("closed");
      box.classList.toggle("closed", nowClosed);
      header.setAttribute("aria-expanded", nowClosed ? "false" : "true");
      setRailFolderCollapsed(box.dataset.railFolderId, nowClosed);
    });
    var body = document.createElement("div");
    body.className = "folder-body";
    if (bots.length === 0) {
      var hint = document.createElement("div");
      hint.className = "grp-hint";
      hint.dataset.railEmptyHint = "1";
      hint.textContent = "空分组";   // 原型 :2681 的空分组文案
      body.appendChild(hint);
    }
    for (var i = 0; i < bots.length; i++) {
      body.appendChild(makeRailBotRow(bots[i], String(folder.name || "")));
    }
    // U10 / U01a-S05：分组头右侧的 `+`（原型没有这颗钮；需求是「建进分组」）。
    // 它打开 U01b 的新建 Bot 弹窗并把 folderId 带上——真正的落库走 `bot.create {folderId}`。
    var head = document.createElement("div");
    head.className = "folder-row";
    head.appendChild(header);
    var add = document.createElement("button");
    add.className = "folder-add";
    add.type = "button";
    add.textContent = "+";
    add.title = "在「" + String(folder.name || "分组") + "」里新建 Bot";
    add.setAttribute("aria-label", add.title);
    (function (folderId) {
      add.addEventListener("click", function (ev) {
        ev.stopPropagation();
        if (typeof openNewBotDialog === "function") { openNewBotDialog(folderId); }
      });
    }(String(folder.folderId || "")));
    head.appendChild(add);
    box.appendChild(head);
    box.appendChild(body);
    return box;
  }

  // 新建/移动之后名册可能先于视图更新：每次整份重建都顺手刷新当前打开的视图，
  // 否则刚建的 Bot/群聊会显示成「已不在名册里」（真实浏览器验收抓到的第二版缺陷）。
  function refreshOpenView() {
    if (!selection) { return; }
    if (selection.kind === "bot") { renderBotView(selection.id); }
    else if (selection.kind === "group") { renderGroupView(selection.id); }
    else { renderRepoView(null); }
  }

  function renderRailBots() {
    var list = railSections.bot.nodes.list;
    list.textContent = "";
    var byFolder = {};
    var unfiled = [];
    for (var i = 0; i < railBots.length; i++) {
      var bot = railBots[i];
      var folderId = bot.folderId ? String(bot.folderId) : "";
      // B7：folderId 指向不存在的分组 → 当未分组显示，绝不从列表里消失。
      if (folderId && folderNameOf(folderId)) {
        if (!byFolder[folderId]) { byFolder[folderId] = []; }
        byFolder[folderId].push(bot);
      } else {
        unfiled.push(bot);
      }
    }
    for (var f = 0; f < railFolders.length; f++) {
      var folder = railFolders[f];
      list.appendChild(makeFolder(folder, byFolder[String(folder.folderId)] || []));
    }
    for (var u = 0; u < unfiled.length; u++) {
      list.appendChild(makeRailBotRow(unfiled[u], ""));
    }
    setRailState("bot", railBots.length === 0 ? "empty" : "ready");
    applyRailSelection();
    applyRailMeta();     // U01c：整份重建后把真实状态/时间/计数贴回去
    applyRailFilter();   // 重建会把行换掉，筛选态要重新贴
    // 名册比元数据晚到是常态：到这里再补一轮（去重，重复渲染不会重复发帧）。
    railLoadPerBot(railMetaToken);
    loadRailSessions(railMetaToken);
    refreshOpenView();
  }

  function renderRailGroups() {
    var list = railSections.group.nodes.list;
    list.textContent = "";
    for (var i = 0; i < railGroups.length; i++) {
      var group = railGroups[i];
      var btn = document.createElement("button");
      btn.type = "button";
      btn.className = "cgroup";
      btn.dataset.railGroupId = String(group.groupId || "");
      btn.draggable = true;                                                     // U01b-S01
      var gav = document.createElement("span");
      gav.className = "gav";
      var members = group.memberIds || [];
      for (var m = 0; m < Math.min(2, members.length); m++) {
        var member = botById(String(members[m])) || { botId: String(members[m]) };
        gav.appendChild(makeBotAvatar(member, true));
      }
      btn.appendChild(gav);
      var mid = document.createElement("span");
      mid.className = "mid";
      var nm = document.createElement("span");
      nm.className = "nm";
      nm.textContent = String(group.name || "（未命名群聊）");
      var snip = document.createElement("span");
      snip.className = "snip";
      snip.textContent = members.length + " 个成员";
      mid.appendChild(nm);
      mid.appendChild(snip);
      btn.appendChild(mid);
      // U01c-S06：群聊行也有时间（原型 `.cgroup .t`，P:876）。成员数留在 `.snip` 里，
      // 时间单独进右列，两件事互不挤压。
      var right = document.createElement("span");
      right.className = "right";
      var t = document.createElement("span");
      t.className = "t";
      right.appendChild(t);
      btn.appendChild(right);
      (function (groupId) {
        btn.addEventListener("click", function () { railRowClick("group", groupId); });
      }(String(group.groupId || "")));
      list.appendChild(btn);
    }
    setRailState("group", railGroups.length === 0 ? "empty" : "ready");
    applyRailSelection();
    applyRailMeta();
    applyRailFilter();
    refreshOpenView();
  }

  function renderRailRepos() {
    var list = railSections.repo.nodes.list;
    list.textContent = "";
    for (var i = 0; i < railRepos.length; i++) {
      var repo = railRepos[i];
      var repoId = String(repo.repoId || "");
      var btn = document.createElement("button");
      btn.type = "button";
      btn.className = "crepo";
      btn.dataset.railRepoId = repoId;
      btn.draggable = true;                                                     // U01b-S01
      var owned = [];
      for (var b = 0; b < railBots.length; b++) {
        if (String(railBots[b].originRepoId || "") === repoId) { owned.push(railBots[b]); }
      }
      if (owned.length > 0) {
        var gav = document.createElement("span");
        gav.className = "gav";
        for (var k = 0; k < Math.min(2, owned.length); k++) {
          gav.appendChild(makeBotAvatar(owned[k], true));
        }
        btn.appendChild(gav);
      } else {
        var tile = document.createElement("span");
        tile.className = "rt";   // 原型 :871：没有 Bot 的仓库用字母瓦片，不编造头像
        tile.textContent = String(repo.name || "?").slice(0, 1).toUpperCase();
        btn.appendChild(tile);
      }
      var mid = document.createElement("span");
      mid.className = "mid";
      var nm = document.createElement("span");
      nm.className = "nm";
      nm.textContent = String(repo.name || "（未命名仓库）");
      var grp = document.createElement("span");
      grp.className = "grp";
      grp.textContent = (owned.length > 0 ? owned.length + " 个 Bot · " : "") +
        String(repo.defaultBranch || "（未知分支）");
      mid.appendChild(nm);
      mid.appendChild(grp);
      btn.appendChild(mid);
      // U01c-S09：`.cnt` 只在**真的**有待审候选时出现，数字来自 `candidate.list`
      // （`applyRailMeta()` 填）。读不到 ≠ 0：读失败就不出现，而不是显示一个假的 0。
      btn.dataset.railPending = "";
      (function (id, name) {
        btn.addEventListener("click", function () { railRowClick("repo", id, name); });
      }(repoId, String(repo.name || "")));
      list.appendChild(btn);
    }
    setRailState("repo", railRepos.length === 0 ? "empty" : "ready");
    applyRailSelection();
    applyRailMeta();
    // U06（Q11）：仓库行的收件箱计数徽标。行整体重建了，已知的 counts 立刻重贴一次。
    if (typeof ixApplyAllRailBadges === "function") { ixApplyAllRailBadges(); }
    applyRailFilter();
  }

  // 选中标记的唯一打/清点：列表整体重建后必须恢复（同 applyRepoSelection 的纪律）。
  function applyRailSelection() {
    var rows = railEl.querySelectorAll(".cbot, .cgroup, .crepo");
    for (var i = 0; i < rows.length; i++) {
      var row = rows[i];
      var kind = row.classList.contains("cbot") ? "bot"
        : (row.classList.contains("cgroup") ? "group" : "repo");
      var id = kind === "bot" ? row.dataset.railBotId
        : (kind === "group" ? row.dataset.railGroupId : row.dataset.railRepoId);
      var on = selection !== null && selection.kind === kind && selection.id === id;
      row.classList.toggle("sel", on);
      if (on) { row.setAttribute("aria-current", "true"); }
      else { row.removeAttribute("aria-current"); }
    }
  }

  function renderBotView(botId) {
    // U08-S06：删掉的 Bot 不在名册里（S07 要求它不出现），但它的页面仍然要能打开并显示真名
    // —— `bot.get` 有意包含墓碑行（doc 14 §5.3），缓存的是那份载荷。
    var bot = botById(botId) || tombstoneBots[String(botId || "")] || null;
    var folderName = bot && bot.folderId ? folderNameOf(String(bot.folderId)) : "";
    // U02：`#rkc-name` 是居中胶囊里的名字；分组/权限留在 sr-only 节点里（U01a 的壳断言
    // 仍读得到它们，视觉上与原型一致 —— 原型那颗胶囊只有头像+名字+状态，P:941–945）。
    document.getElementById("rkc-name").textContent = bot
      ? String(bot.name || "") : "（这个 Bot 已不在名册里）";
    document.getElementById("rkc-sub").textContent = bot
      ? ("Bot" + (folderName ? " · " + folderName : " · 未分组")) : "名册里找不到它";
    document.getElementById("rkc-perm").textContent = bot ? String(bot.permission || "") : "";
    document.getElementById("rkc-av").style
      .setProperty("--av", bot ? botColor(bot) : BOT_COLORS[0]);
    var del = bot && bot.deletedAt;
    document.getElementById("rkc-status").title = del
      ? "这个 Bot 已删除：只能看历史，不能发消息" : "当前回合状态";
  }

  function renderGroupView(groupId) {
    var group = null;
    for (var i = 0; i < railGroups.length; i++) {
      if (String(railGroups[i].groupId) === groupId) { group = railGroups[i]; break; }
    }
    var members = group && group.memberIds ? group.memberIds : [];
    document.getElementById("grp-name").textContent = group
      ? String(group.name || "") : "（这个群聊已不存在）";
    document.getElementById("grp-sub").textContent = members.length + " 个成员";
  }

  function renderRepoView(repo) {
    document.getElementById("rp-title").textContent = repo
      ? String(repo.name || "") : "（仓库已解绑）";
    document.getElementById("rp-meta").textContent = repo
      ? "仓库 · " + String(repo.path || "（路径未知）") + " · "
        + String(repo.defaultBranch || "（未知分支）")
      : "";
    var gav = document.getElementById("rp-gav");
    gav.textContent = "";
    var head = repo ? repo.name : null;
    var owned = [];
    for (var i = 0; i < railBots.length; i++) {
      if (String(railBots[i].originRepoId || "") === String(repo ? repo.repoId : "")) {
        owned.push(railBots[i]);
      }
    }
    if (owned.length > 0) {
      for (var k = 0; k < Math.min(2, owned.length); k++) {
        gav.appendChild(makeBotAvatar(owned[k], true));
      }
    } else {
      var tile = document.createElement("span");
      tile.className = "rt";
      tile.textContent = String(head || "?").slice(0, 1).toUpperCase();
      gav.appendChild(tile);
    }
  }


  // =========================================================================
  // U04 · 仓库视图（规格 docs/design/issues/U04-repo-views.md）
  // -------------------------------------------------------------------------
  // 七页 + chrome + 11 个 Insights 子页。四条纪律：
  //   1. 数据只走帧：repo.get / repo.branches / repo.tree / repo.readme / repo.commits /
  //      candidate.list / bot.list / audit.list。**没有**帧的地方不画数据（写「未提供」），
  //      与「零条」在页面上是两句话（Q15/Q16/Q17、规格 §2 D5）。
  //   2. 显隐只由 `data-state` / `data-tab` 决定；JS 只写属性与 textContent（T8），
  //      全页不用字符串拼 DOM（README 由**建节点**渲染，绝不拼标记文本，规格 §2 D3）。
  //   3. 每个加载器有自己的 token：换仓库 / 换 tab / 断连后旧回包一律丢弃，绝不把上一个
  //      仓库的树画到这一个仓库的页上。
  //   4. 写动作一律「禁用 + 同屏原因」：能力来自 repo.get.capabilities，本地仓库没有写面。
  // =========================================================================
  var repoViewEl = document.getElementById("view-repo");
  var repoOffline = document.getElementById("repo-offline");
  var gtopTile = document.getElementById("gtop-tile");
  var gtopOwner = document.getElementById("gtop-owner");
  var gtopRepoName = document.getElementById("gtop-repo");
  var gtopVis = document.getElementById("gtop-vis");
  var repoSearch = document.getElementById("repo-search");
  // 当前仓库的完整载荷（repo.get）与每个加载器的代次号
  var u04Repo = null;              // repo.get 的应答；null = 还没读到
  var u04Tab = "bots";             // 当前页（与 #view-repo[data-tab] 同源，只在这里改）
  var u04Tokens = { code: 0, pulls: 0, security: 0, insights: 0, chrome: 0,
    issues: 0, actions: 0, file: 0 };
  var u04Code = { ref: "", entries: [], path: "", branches: [], treeTruncated: false,
    readmePath: "", commits: [], loaded: false,
    // U10 / D07：`repo.stats` 的有界读数（window.truncated 决定「—」是不是「窗口外」）。
    stats: null, statsError: "", lastTouched: {}, windowTruncated: false,
    lastTouchedTruncated: false };
  // U10：单文件视图（repo.file）。`open` 是路径，空的 = 在看树。
  var u04File = { open: "", loaded: false };
  // U10：Issues（remote.issue.list）与 Actions（task.list）各自一页一游标。
  var u04Issues = { rows: [], nextCursor: null, state: "", loaded: false, total: null,
    loading: false };
  var u04Actions = { rows: [], nextCursor: null, loaded: false, loading: false };
  // U05：PR 列表同时显示真实的 M4 提交（submission.list）与 M2/M3 的候选（candidate.list）。
  // 两套行的状态标签各自映射到同样的三个页签，计数是并集；候选行不动（U04 的验收按它们断言）。
  var u04Pulls = { rows: [], subs: [], subsError: "", filter: "待审", bot: "", loaded: false };
  var u04Insights = { commits: [], loaded: false, sub: "overview", stats: null };
  var u04Security = { rows: [], loaded: false, denied: 0 };
  var PULL_STATES = ["待审", "要求修改", "已完成"];
  var PULL_STATE_OF = {
    local_only: "待审", pushed: "待审", pr_open: "待审",
    rejected: "要求修改", approved: "已完成"
  };
  var PAGE_ID_PREFIX = "pg-" + "";
  var U04_PAGES = { bots: "bots", code: "code", issues: "issues", pulls: "pulls",
    actions: "actions", projects: "projects", security: "security", insights: "insights" };
  var INS_ORDER = ["overview", "pulse", "contributors", "community", "commits", "codefreq",
    "deps", "network", "forks", "usage", "perf"];
  var WEEK_MS = 7 * 24 * 3600 * 1000;
  var INS_WEEKS = 52;
  var TREE_ROW_CAP = 1000;         // 与 protocol.TREE_MAX_ENTRIES 同值（超了渲染截断行）
  var FILE_FRAME_NOTE = "文件内容需要一个 repo.file 帧（D04b 未提供）；这里不编造内容。";

  function u04Text(id, text) {
    var node = document.getElementById(id);
    if (node) { node.textContent = text === undefined || text === null ? "" : String(text); }
  }

  function u04Set(id, hidden) {
    var node = document.getElementById(id);
    if (node) { node.hidden = hidden === true; }
  }

  function u04Number(value) {
    var n = Number(value);
    return isFinite(n) ? n : 0;
  }

  // 相对时间（原型 `昨天` / `刚刚` 的口径）：只用于 commit 与审计时间，服务端给的是 ISO 串或秒。
  function u04Relative(when) {
    var ms = null;
    if (typeof when === "number" && isFinite(when)) { ms = when > 1e12 ? when : when * 1000; }
    else if (typeof when === "string" && when) {
      var parsed = Date.parse(when);
      if (!isNaN(parsed)) { ms = parsed; }
    }
    if (ms === null) { return "—"; }
    var delta = Date.now() - ms;
    if (delta < 60 * 1000) { return "刚刚"; }
    if (delta < 3600 * 1000) { return Math.round(delta / 60000) + " 分钟前"; }
    if (delta < 24 * 3600 * 1000) { return Math.round(delta / 3600000) + " 小时前"; }
    if (delta < 48 * 3600 * 1000) { return "昨天"; }
    if (delta < 30 * 24 * 3600 * 1000) { return Math.round(delta / 86400000) + " 天前"; }
    var d = new Date(ms);
    return d.getFullYear() + "-" + String(d.getMonth() + 1).padStart(2, "0") + "-"
      + String(d.getDate()).padStart(2, "0");
  }

  function u04Bytes(size) {
    var n = Number(size);
    if (!isFinite(n) || n < 0) { return "—"; }
    if (n < 1024) { return n + " B"; }
    if (n < 1024 * 1024) { return (n / 1024).toFixed(1) + " KiB"; }
    return (n / (1024 * 1024)).toFixed(1) + " MiB";
  }

  function u04ShortSha(sha) {
    var text = String(sha || "");
    return text ? text.slice(0, 7) : "—";
  }

  function u04Initial(text) {
    var value = String(text || "?").trim();
    return value ? value.slice(0, 1).toUpperCase() : "?";
  }

  // ---- chrome：面包屑 / 搜索 / 断连横幅 --------------------------------------
  function u04RenderChrome() {
    var repo = u04Repo;
    var name = repo ? String(repo.name || "") : "";
    var isGithub = Boolean(repo && String(repo.remoteKind || "") === "github");
    var owner = isGithub && repo.remoteOwner ? String(repo.remoteOwner)
      : (name ? "local" : "—");
    var shown = isGithub && repo.remoteName ? String(repo.remoteName) : (name || "—");
    u04Text("gtop-owner", owner);
    u04Text("gtop-repo", shown);
    if (gtopTile) { gtopTile.textContent = u04Initial(shown === "—" ? "P" : shown); }
    if (gtopVis) {
      gtopVis.hidden = !isGithub;
      gtopVis.textContent = isGithub ? "GitHub" : "";
    }
  }

  // tab 计数：只有真源存在才追加 `.cn`（缺帧的 tab 不写「0」——那是没读到的假数字）。
  function u04SetTabCount(tab, count) {
    var btn = document.getElementById("tab-" + tab);
    if (!btn) { return; }
    var pill = btn.querySelector(".cn");
    if (count === null || count === undefined) {
      if (pill) { pill.remove(); }
      return;
    }
    if (!pill) {
      pill = document.createElement("span");
      pill.className = "cn";
      btn.appendChild(pill);
    }
    pill.textContent = String(count);
    // U10：胶囊的 `data-source` 跟着 tab 走（Issues 的真源是远程帧，Security 是审计）。
    pill.dataset.source = tab === "issues" ? "remote.issue.list"
      : (tab === "security" ? "audit.list" : "candidate.list");
  }

  function u04RenderTabCounts() {
    if (!u04Pulls.loaded) {
      u04SetTabCount("pulls", null);
    } else {
      var pending = 0;
      for (var i = 0; i < u04Pulls.rows.length; i++) {
        if (PULL_STATE_OF[String(u04Pulls.rows[i].reviewState || "")] === "待审") { pending++; }
      }
      // U05：待审计数是并集（真实提交 + 候选），与 PR 页三个页签的数字同源。
      var subs = Array.isArray(u04Pulls.subs) ? u04Pulls.subs : [];
      for (var s = 0; s < subs.length; s++) {
        if (u05PullStateOf(subs[s]) === "待审") { pending++; }
      }
      u04SetTabCount("pulls", pending);
    }
    if (u04Security.loaded) { u04SetTabCount("security", u04Security.denied); }
    else { u04SetTabCount("security", null); }
    // U10：Issues 的计数只在**最后一页在屏上**时是总数（页长不是总数）；本地绑定 / 读失败
    // / 还有下一页时都不写胶囊——那三种情况下的数字都会撒谎。
    u04SetTabCount("issues", u04Issues.total === null ? null : u04Issues.total);
  }

  function u04SetOffline(offline) {
    if (!repoOffline) { return; }
    repoOffline.hidden = offline !== true;
    document.body.classList.toggle("repo-offline-mode", offline === true);
  }

  // ---- 页面状态机：idle / loading / ready / empty / error -------------------
  function u04PageState(page, state) {
    var node = document.getElementById("pg-" + page);
    if (node) { node.dataset.state = state; }
  }

  function u04Error(page, code, retry) {
    var id = page === "insights" ? "ins-error" : (page + "-error");
    var node = document.getElementById(id);
    if (!node) { node = document.getElementById("code-error"); }
    if (!node) { return; }
    node.textContent = "";
    var text = document.createElement("span");
    text.textContent = "读取失败：" + errorText(String(code || "INTERNAL"));
    node.appendChild(text);
    if (retry) {
      var again = document.createElement("button");
      again.type = "button";
      again.textContent = "重试";
      again.addEventListener("click", function () { retry(); });
      node.appendChild(again);
    }
    node.hidden = false;
  }

  function u04ClearError(page) {
    var ids = page === "insights" ? ["ins-error"] : [page + "-error", "code-error"];
    for (var i = 0; i < ids.length; i++) {
      var node = document.getElementById(ids[i]);
      if (node) { node.hidden = true; node.textContent = ""; }
    }
  }

  // ---- Code 页 --------------------------------------------------------------
  function u04CodeSkeleton(on) { u04Set("code-skel", !on); }

  function u04RenderBranches() {
    var list = u04Code.branches;
    u04Text("code-ref-name", u04Code.ref || "—");
    u04Text("code-ref-count-n", list.length);
    var menu = document.getElementById("code-refmenu");
    if (!menu) { return; }
    menu.textContent = "";
    for (var i = 0; i < list.length; i++) {
      var row = document.createElement("button");
      row.type = "button";
      row.setAttribute("role", "option");
      row.dataset.ref = String(list[i].name || "");
      row.textContent = String(list[i].name || "");
      row.classList.toggle("on", String(list[i].name || "") === u04Code.ref);
      row.setAttribute("aria-selected", String(list[i].name || "") === u04Code.ref ? "true" :
        "false");
      (function (name) {
        row.addEventListener("click", function () {
          u04Code.ref = name;
          u04Code.path = "";
          u04CloseRefMenu();
          u04LoadCode();
        });
      }(String(list[i].name || "")));
      menu.appendChild(row);
    }
  }

  function u04CloseRefMenu() {
    var menu = document.getElementById("code-refmenu");
    var btn = document.getElementById("code-ref");
    if (menu) { menu.hidden = true; }
    if (btn) { btn.setAttribute("aria-expanded", "false"); }
  }

  // 树 → 当前目录的直接子项（递归平树，按 `/` 切；目录优先，同层按名字）。
  function u04ChildEntries() {
    var prefix = u04Code.path ? u04Code.path + "/" : "";
    var out = [];
    for (var i = 0; i < u04Code.entries.length; i++) {
      var entry = u04Code.entries[i];
      var path = String(entry.path || "");
      if (prefix && path.indexOf(prefix) !== 0) { continue; }
      var rest = prefix ? path.slice(prefix.length) : path;
      if (!rest) { continue; }
      var slash = rest.indexOf("/");
      var childPath = prefix + (slash < 0 ? rest : rest.slice(0, slash));
      if (slash < 0) { out.push({ path: childPath, type: String(entry.type || "blob"),
        size: entry.size }); }
      else {
        var exists = false;
        for (var k = 0; k < out.length; k++) {
          if (out[k].path === childPath) { exists = true; break; }
        }
        if (!exists) { out.push({ path: childPath, type: "tree", size: null }); }
      }
    }
    out.sort(function (a, b) {
      var at = a.type === "tree" ? 0 : 1;
      var bt = b.type === "tree" ? 0 : 1;
      if (at !== bt) { return at - bt; }
      return a.path < b.path ? -1 : (a.path > b.path ? 1 : 0);
    });
    return out;
  }

  function u04RenderFiles() {
    var body = document.getElementById("code-files");
    if (!body) { return; }
    body.textContent = "";
    var rows = u04ChildEntries();
    var shown = 0;
    for (var i = 0; i < rows.length && shown < TREE_ROW_CAP; i++) {
      var entry = rows[i];
      var isDir = entry.type === "tree";
      var name = entry.path.slice(u04Code.path ? u04Code.path.length + 1 : 0);
      var tr = document.createElement("tr");
      tr.dataset.path = entry.path;
      tr.dataset.type = isDir ? "tree" : "blob";
      var tdName = document.createElement("td");
      var wrap = document.createElement("div");
      wrap.className = "cell-name";
      var icon = document.createElement("span");
      icon.className = "oct";
      icon.setAttribute("aria-hidden", "true");
      icon.textContent = isDir ? "▸" : "▤";
      var btn = document.createElement("button");
      btn.type = "button";
      btn.title = isDir ? ("进入 " + name) : ("读取 " + name + " 的内容（repo.file）");
      var label = document.createElement("span");
      label.className = "name-cell";
      label.textContent = name;
      btn.appendChild(label);
      (function (target, folder) {
        btn.addEventListener("click", function () {
          if (folder) {
            u04Code.path = target;
            u04RenderPath();
            u04RenderFiles();
            return;
          }
          // U10 / D4：树点击 → `repo.file` 的内容（binary / truncated 各有诚实话）。
          u04OpenFile(target);
        });
      }(entry.path, isDir));
      wrap.appendChild(icon);
      wrap.appendChild(btn);
      tdName.appendChild(wrap);
      // U10 / D3：`Last commit`（作者 + 短 sha；帧没有 commit subject，所以不画消息列）与
      // `Last commit date`。目录取它**后代里最新**的一次触碰（派生，不猜）。
      var touch = u04LastTouchFor(entry.path, isDir);
      var tdMsg = document.createElement("td");
      tdMsg.className = "cell-msg";
      if (touch) {
        var who = document.createElement("b");
        who.textContent = String(touch.author || "（作者未知）");
        tdMsg.appendChild(who);
        tdMsg.appendChild(document.createTextNode(" · "));
        var sha = document.createElement("code");
        sha.textContent = String(touch.sha || "").slice(0, 8);
        tdMsg.appendChild(sha);
        tdMsg.title = entry.path + "：" + String(touch.sha || "");
      } else {
        tdMsg.textContent = "—";
        tdMsg.title = u04Code.stats
          ? "这个路径不在 repo.stats 的窗口里（或还没读到统计）"
          : "统计还没读到时显示 —";
      }
      var tdAge = document.createElement("td");
      tdAge.className = "cell-age";
      tdAge.textContent = touch ? u04Relative(touch.at) : "—";
      tr.appendChild(tdName);
      tr.appendChild(tdMsg);
      tr.appendChild(tdAge);
      body.appendChild(tr);
      shown++;
    }
    u04Set("code-empty", rows.length !== 0);
    var trunc = document.getElementById("code-trunc");
    if (trunc) {
      if (u04Code.treeTruncated) {
        trunc.textContent = "这个 ref 的文件超过 " + TREE_ROW_CAP
          + " 项：只显示前 " + TREE_ROW_CAP + " 项（repo.tree 的截断标记 truncated:true）。";
        trunc.hidden = false;
      } else if (rows.length > TREE_ROW_CAP) {
        trunc.textContent = "这个目录有 " + rows.length + " 项，只显示前 " + TREE_ROW_CAP + " 项。";
        trunc.hidden = false;
      } else {
        trunc.hidden = true;
        trunc.textContent = "";
      }
    }
    u04RenderStatsNotes();
  }

  // 一个路径的 last-touch：文件直接查表；目录取所有后代的**最新**一次（派生，不猜）。
  function u04LastTouchFor(path, isDir) {
    var map = u04Code.lastTouched || {};
    if (!isDir) { return map[path] || null; }
    var prefix = path + "/";
    var best = null;
    for (var key in map) {
      if (!Object.prototype.hasOwnProperty.call(map, key)) { continue; }
      if (key.indexOf(prefix) !== 0) { continue; }
      var at = Date.parse(String((map[key] || {}).at || ""));
      if (best === null || (!isNaN(at) && at > best.at)) { best = { at: at, entry: map[key] }; }
    }
    return best ? best.entry : null;
  }

  // 有界窗口的诚实话（U04-S16）：窗口被截断时，`—` 不是「没有改动」，是「不在窗口里」。
  function u04RenderStatsNotes() {
    var windowNote = document.getElementById("code-stats-window");
    var plainNote = document.getElementById("code-stats-note");
    var isGithub = Boolean(u04Repo && String(u04Repo.remoteKind || "") === "github");
    if (windowNote) {
      var text = "";
      if (u04Code.windowTruncated && u04Code.stats) {
        var read = u04Code.stats.window && u04Code.stats.window.commits;
        text = "逐文件最后一次提交只来自最近 " + String(read)
          + " 个提交的窗口（repo.stats.window.truncated:true）：更早的提交没有计入，"
          + "所以空的单元格是「不在窗口里」，不是「没有改动」。";
        if (u04Code.lastTouchedTruncated) {
          text += " 路径表也到了上限（lastTouchedTruncated:true），超出的路径同样显示 —。";
        }
      }
      windowNote.textContent = text;
      windowNote.hidden = text === "";
    }
    if (plainNote) {
      var plain = "";
      if (isGithub) {
        plain = "这个绑定是 GitHub：语言与逐文件提交统计需要**本地签出**"
          + "（repo.stats 只从本地 git 读，GitHub 绑定会答 NOT_SUPPORTED），这里不猜。";
      } else if (u04Code.statsError) {
        plain = "提交统计读取失败：" + errorText(u04Code.statsError)
          + "。last-touch 列显示 — 不是「没有改动」。";
      }
      plainNote.textContent = plain;
      plainNote.hidden = plain === "";
    }
  }

  function u04RenderPath() {
    var node = document.getElementById("code-path");
    if (!node) { return; }
    if (!u04Code.path) { node.hidden = true; node.textContent = ""; return; }
    node.hidden = false;
    node.textContent = "目录：" + u04Code.path + "　（点上一级返回仓库根）";
    node.title = "点一下回到仓库根";
    node.onclick = function () { u04Code.path = ""; u04RenderPath(); u04RenderFiles(); };
  }

  function u04MakeLink(text) {
    // 仓库内容里的链接**不**做成可点的 href（那是把我们没审过的地址变成出口）：
    // 按正文渲染成带下划线的文本，鼠标悬停给完整地址。
    var span = document.createElement("span");
    span.className = "readme-link";
    span.textContent = text;
    return span;
  }

  // 极小的 Markdown 子集渲染器（标题/段落/列表/围栏代码/引用/粗体/行内代码）。
  // **只建节点 + textContent**：没有任何「拼字符串再解析成 DOM」的路径（规格 §2 D3）。
  // U17：Bot 说的话按 Markdown 渲染（用户要的）。**共用** README 那一套规则（标题/列表/引用/
  // 代码块/行内 code / 粗体 / 链接），只做一件额外的事：给每个块加 `rkb-md` 作用域的类名，
  // 让聊天区的排版由 `.rkb-text` 决定，而不是被 README 的 16px 正文规则带跑。
  function renderChatMarkdown(host, text) {
    // U20：**不要**直接往 host 里渲染 —— `u04RenderMarkdown` 的第一件事是
    // `host.textContent = ""`，而 `body_model` 连行内 `` `code` `` 都分段（实测一条 2156 字的
    // 回答有 243 段）。逐段调用就等于每段都把前面擦掉，最后只剩最后一段（`结构。`）。
    // 先渲染到游离节点，再把结果搬进来：语义是"追加一段"，不是"重画整条"。
    var scratch = document.createElement("div");
    u04RenderMarkdown(scratch, text);
    while (scratch.firstChild) { host.appendChild(scratch.firstChild); }
    host.dataset.md = "1";
    return host;
  }

  function u04RenderMarkdown(host, text) {
    host.textContent = "";
    var lines = String(text || "").split("\\n");
    var i = 0;
    var paragraph = null;
    var list = null;
    var listKind = "";
    function flush() {
      paragraph = null;
      list = null;
      listKind = "";
    }
    function appendInline(target, raw) {
      var pattern = /(\\*\\*[^*]+\\*\\*|`[^`]+`|\\[[^\\]]+\\]\\([^)]*\\))/g;
      var last = 0;
      var match;
      while ((match = pattern.exec(raw)) !== null) {
        if (match.index > last) {
          target.appendChild(document.createTextNode(raw.slice(last, match.index)));
        }
        var token = match[0];
        if (token.slice(0, 2) === "**") {
          var strong = document.createElement("strong");
          strong.textContent = token.slice(2, -2);
          target.appendChild(strong);
        } else if (token.charAt(0) === "`") {
          var code = document.createElement("code");
          code.textContent = token.slice(1, -1);
          target.appendChild(code);
        } else {
          var label = token.replace(/^\\[/, "").replace(/\\].*$/, "");
          target.appendChild(u04MakeLink(label));
        }
        last = match.index + token.length;
      }
      if (last < raw.length) {
        target.appendChild(document.createTextNode(raw.slice(last)));
      }
    }
    while (i < lines.length) {
      var line = lines[i];
      if (/^\\s*```/.test(line)) {
        flush();
        var buffer = [];
        i++;
        while (i < lines.length && !/^\\s*```/.test(lines[i])) { buffer.push(lines[i]); i++; }
        i++;
        var pre = document.createElement("pre");
        var codeNode = document.createElement("code");
        codeNode.textContent = buffer.join("\\n");
        pre.appendChild(codeNode);
        host.appendChild(pre);
        continue;
      }
      var heading = /^(#{1,6})\\s+(.*)$/.exec(line);
      if (heading) {
        flush();
        var level = Math.min(6, heading[1].length);
        var h = document.createElement("h" + level);
        appendInline(h, heading[2].trim());
        host.appendChild(h);
        i++;
        continue;
      }
      var quote = /^>\\s?(.*)$/.exec(line);
      if (quote) {
        flush();
        var block = document.createElement("blockquote");
        appendInline(block, quote[1]);
        host.appendChild(block);
        i++;
        continue;
      }
      var item = /^\\s*([-*+]|\\d+\\.)\\s+(.*)$/.exec(line);
      if (item) {
        var kind = /^\\d/.test(item[1]) ? "ol" : "ul";
        if (!list || listKind !== kind) {
          list = document.createElement(kind);
          listKind = kind;
          host.appendChild(list);
          paragraph = null;
        }
        var li = document.createElement("li");
        appendInline(li, item[2]);
        list.appendChild(li);
        i++;
        continue;
      }
      if (!line.trim()) { flush(); i++; continue; }
      if (!paragraph) {
        paragraph = document.createElement("p");
        host.appendChild(paragraph);
      } else {
        paragraph.appendChild(document.createTextNode(" "));
      }
      appendInline(paragraph, line.trim());
      i++;
    }
  }

  function u04RenderReadme(readme) {
    var block = document.getElementById("code-readme");
    var none = document.getElementById("code-readme-none");
    if (!readme || typeof readme.text !== "string") {
      if (block) { block.hidden = true; }
      if (none) { none.hidden = false; }
      return;
    }
    u04Code.readmePath = String(readme.path || "README.md");
    u04Text("code-readme-name", u04Code.readmePath);
    var body = document.getElementById("code-readme-body");
    // U08 D10：README 是**第三方** Markdown（可能是别人仓库的），marker 形状的标签按未知 HTML
    // 标签丢掉（doc 14 §4）——这条表面上永远不会出现 chip，也不会出现 `<postel-…>` 字样。
    if (body) { u04RenderMarkdown(body, dropMarkerText(readme.text)); }
    if (block) { block.hidden = false; }
    if (none) { none.hidden = true; }
    u04Set("code-readme-trunc", readme.truncated !== true);
  }

  function u04RenderStatline() {
    var first = u04Code.commits.length ? u04Code.commits[0] : null;
    u04Text("code-stat-msg", first ? String(first.message || "").split("\\n")[0] : "—");
    u04Text("code-stat-sha", first ? u04ShortSha(first.sha) : "—");
    u04Text("code-stat-when", first ? u04Relative(first.date) : "—");
    var av = document.getElementById("code-stat-av");
    if (av) {
      var name = first && first.author ? String(first.author.displayName
        || first.author.login || "") : "";
      av.textContent = u04Initial(name || "·");
      av.title = name;
    }
    // About · Contributors：只数**这一页真实读到的** commit（页上写清楚口径）。
    var seen = {};
    var order = [];
    for (var i = 0; i < u04Code.commits.length; i++) {
      var author = u04Code.commits[i].author || {};
      var key = String(author.login || author.displayName || "");
      if (!key) { continue; }
      if (!seen[key]) { seen[key] = { name: String(author.displayName || author.login), n: 0 };
        order.push(key); }
      seen[key].n += 1;
    }
    var host = document.getElementById("about-contrib");
    if (host) {
      host.textContent = "";
      for (var k = 0; k < order.length; k++) {
        var chip = document.createElement("span");
        chip.className = "contrib";
        var avatar = document.createElement("span");
        avatar.className = "avatar-mini";
        avatar.textContent = u04Initial(seen[order[k]].name);
        var label = document.createElement("span");
        label.textContent = seen[order[k]].name + " · " + seen[order[k]].n + " commits";
        chip.appendChild(avatar);
        chip.appendChild(label);
        host.appendChild(chip);
      }
      if (!order.length) {
        var empty = document.createElement("p");
        empty.className = "side-missing";
        empty.textContent = "还没有读到 commit（repo.commits 返回空）。";
        empty.dataset.source = "repo.commits";
        host.appendChild(empty);
      }
    }
    u04Text("about-contrib-n", order.length);
  }

  // U10 / Q02 G2：`originUrl` 是 `git config remote.origin.url`（用户数据）。页面这一层
  // **只允许把可打开的地址写进 href**：https 任意主机、http 仅 loopback、ssh://、git@host:path。
  // 其它（javascript: / data: / vbscript: / file: / 纯路径）一律渲染成纯文本。返回 "" = 不可点。
  function u04SafeOriginHref(origin) {
    var value = String(origin || "").trim();
    if (!value) { return ""; }
    if (/^https:\\/\\/[^\\s]+$/i.test(value)) { return value; }
    if (/^http:\\/\\/[^\\s]+$/i.test(value)) {
      var host = value.slice("http://".length).split("/")[0];
      if (/^(?:localhost|127\\.0\\.0\\.1|\\[::1\\])(?::\\d+)?$/i.test(host)) {
        return value;
      }
    }
    if (/^ssh:\\/\\/[^\\s]+$/i.test(value)) { return value; }
    if (/^git@[A-Za-z0-9._-]+:[^\\s]+$/i.test(value)) { return value; }
    return "";
  }

  function u04RenderAbout() {
    var repo = u04Repo || {};
    var isGithub = String(repo.remoteKind || "") === "github";
    u04Text("about-desc", isGithub
      ? ("GitHub 仓库 " + String(repo.remoteOwner || "") + "/" + String(repo.remoteName || ""))
      : ("本地仓库 · " + String(repo.path || "（路径未知）")));
    // fork / upstream：repo.get 只给 originUrl，没有上游关系；绝不猜「fork of」。
    var forkLine = document.getElementById("about-fork-line");
    if (forkLine) {
      forkLine.textContent = repo.originUrl ? String(repo.originUrl)
        : "upstream 未配置 · 本地仓库没有 origin";
    }
    u04Text("about-fork-note",
      "repo.get 只给 originUrl，没有上游关系；语言与提交统计来自本地 repo.stats");
    var row = document.getElementById("about-link-row");
    var link = document.getElementById("about-link");
    if (row && link) {
      var origin = repo.originUrl ? String(repo.originUrl) : "";
      if (origin) {
        var href = u04SafeOriginHref(origin);
        row.hidden = false;
        link.textContent = origin;
        if (href) {
          link.href = href;
          link.setAttribute("rel", "noreferrer noopener");
          link.title = "在浏览器里打开 origin";
        } else {
          // 不可打开的形状（含 javascript:）:不写 href，按纯文本显示。
          link.removeAttribute("href");
          link.title = "这个 origin 不是可打开的地址"
            + "（只认 https / http(loopback) / ssh / git@），按纯文本显示";
        }
      } else {
        row.hidden = true;
        link.removeAttribute("href");
        link.textContent = "—";
      }
    }
    u04RenderLanguages();
    u04RenderStatsNotes();
  }

  // About · Languages：字节占比来自 `repo.stats.languages`
  // （按字节降序，最多 12 种，超出记 Other）。
  // 颜色只是装饰（固定调色板、按顺序取），信息在文字里；GitHub 绑定没有本地签出 → 如实说。
  var LANG_COLORS = ["#3572a5", "#89e051", "#ededed", "#e34c26", "#563d7c", "#f1e05a"];
  function u04RenderLanguages() {
    var note = document.getElementById("about-langs-note");
    var bar = document.getElementById("about-langs-bar");
    var list = document.getElementById("about-langs-list");
    if (!note || !bar || !list) { return; }
    var isGithub = Boolean(u04Repo && String(u04Repo.remoteKind || "") === "github");
    var langs = u04Code.stats && Array.isArray(u04Code.stats.languages)
      ? u04Code.stats.languages : [];
    var total = 0;
    for (var i = 0; i < langs.length; i++) { total += Number(langs[i].bytes) || 0; }
    bar.textContent = "";
    list.textContent = "";
    if (isGithub) {
      bar.hidden = true;
      list.hidden = true;
      note.hidden = false;
      note.textContent = "这个绑定是 GitHub：语言统计需要**本地签出**"
        + "（repo.stats 只从本地 git 读），这里不猜比例。";
      return;
    }
    if (!u04Code.stats) {
      bar.hidden = true;
      list.hidden = true;
      note.hidden = false;
      note.textContent = u04Code.statsError
        ? ("语言统计读取失败：" + errorText(u04Code.statsError) + "。")
        : "还没有读到 repo.stats（这一页的统计是空的）。";
      return;
    }
    if (!langs.length || total <= 0) {
      bar.hidden = true;
      list.hidden = true;
      note.hidden = false;
      note.textContent = "这个 ref 上没有可统计的跟踪文件（repo.stats.languages 为空）。";
      return;
    }
    note.hidden = true;
    bar.hidden = false;
    list.hidden = false;
    for (var k = 0; k < langs.length; k++) {
      var bytes = Number(langs[k].bytes) || 0;
      var pct = bytes / total * 100;
      var color = LANG_COLORS[k % LANG_COLORS.length];
      var seg = document.createElement("span");
      seg.style.width = (pct > 0 ? Math.max(1, pct) : 0) + "%";
      seg.style.background = color;
      seg.title = String(langs[k].name || "?") + " " + u04Percent(pct);
      bar.appendChild(seg);
      var li = document.createElement("li");
      var dot = document.createElement("span");
      dot.className = "ldot";
      dot.style.background = color;
      var name = document.createElement("b");
      name.textContent = String(langs[k].name || "?");
      var pctNode = document.createElement("span");
      pctNode.className = "pct";
      pctNode.textContent = u04Percent(pct);
      li.appendChild(dot);
      li.appendChild(name);
      li.appendChild(pctNode);
      list.appendChild(li);
    }
  }

  function u04Percent(value) {
    var pct = Number(value);
    if (!isFinite(pct) || pct <= 0) { return "0.0%"; }
    return pct.toFixed(1) + "%";
  }

  // ---- 单文件视图（U10 / D4）：`repo.file {repoId, ref, path}` -----------------
  function u04OpenFile(path) {
    if (!path || !selectedRepoId) { return; }
    var token = ++u04Tokens.file;
    var repoId = selectedRepoId;
    var view = document.getElementById("code-file");
    if (!view) { return; }
    u04File.open = path;
    view.dataset.state = "loading";
    view.hidden = false;
    u04Text("code-file-path", path);
    u04Text("code-file-sub", "正在读取 " + (u04Code.ref || ""));
    u04Set("code-file-skel", false);
    u04Set("code-file-body", true);
    u04Set("code-file-note-text", true);
    u04Set("code-file-error", true);
    var errNode = document.getElementById("code-file-error");
    if (errNode) { errNode.textContent = ""; errNode.hidden = true; }
    request("repo.file", { repoId: repoId, ref: u04Code.ref || undefined, path: path },
      function (err, data) {
        if (token !== u04Tokens.file) { return; }
        u04Set("code-file-skel", true);
        if (err) {
          view.dataset.state = "error";
          u04Text("code-file-sub", "读取失败");
          if (errNode) {
            errNode.textContent = "";
            var span = document.createElement("span");
            span.textContent = "读取失败：" + errorText(String(err));
            errNode.appendChild(span);
            var again = document.createElement("button");
            again.type = "button";
            again.textContent = "重试";
            again.addEventListener("click", function () { u04OpenFile(path); });
            errNode.appendChild(again);
            errNode.hidden = false;
          }
          return;
        }
        var value = data && typeof data === "object" ? data : {};
        var body = document.getElementById("code-file-body");
        var note = document.getElementById("code-file-note-text");
        var size = value.size === null || value.size === undefined ? "大小未知" :
          u04Bytes(value.size);
        u04Text("code-file-path", String(value.path || path));
        u04Text("code-file-sub", String(value.ref || u04Code.ref || "") + " · " + size
          + (value.encoding ? " · " + String(value.encoding) : ""));
        if (value.binary === true) {
          view.dataset.state = "ready";
          u04Set("code-file-body", true);
          if (note) {
            note.textContent = "二进制文件（" + size + "）：内核返回 binary:true 且不带文本，"
              + "这里不把字节当文字渲染。";
            note.hidden = false;
          }
          return;
        }
        if (body) {
          body.textContent = String(value.text === undefined || value.text === null
            ? "" : value.text);
          body.hidden = false;
        }
        if (note) {
          var cut = value.truncated === true;
          note.textContent = cut
            ? ("文件超过 repo.file 的上限（1 MiB），只显示前 " + u04Bytes(value.bytes) + "；"
              + "截断标记 truncated:true。")
            : "";
          note.hidden = !cut;
        }
        view.dataset.state = "ready";
      });
  }

  function u04CloseFile() {
    u04Tokens.file++;
    u04File.open = "";
    var view = document.getElementById("code-file");
    if (view) { view.hidden = true; view.dataset.state = "idle"; }
  }

  function u04LoadCode() {
    if (!selectedRepoId) { return; }
    var token = ++u04Tokens.code;
    var repoId = selectedRepoId;
    u04CloseFile();   // 换 ref / 换仓库：上一次的文件内容不属于这次读取
    u04PageState("code", "loading");
    u04CodeSkeleton(true);
    u04ClearError("code");
    u04Text("code-ref-name", u04Code.ref || "—");
    request("repo.branches", { repoId: repoId }, function (branchErr, branches) {
      if (token !== u04Tokens.code) { return; }
      if (branchErr) {
        u04CodeSkeleton(false);
        u04PageState("code", "error");
        u04Error("code", branchErr, u04LoadCode);
        return;
      }
      u04Code.branches = Array.isArray(branches) ? branches : [];
      // ref 只在**真数据**里选：先看当前分支（repo.branches 的 isCurrent），再看 repo.get 的
      // defaultRef，最后才用列表第一个。三者都来自帧，绝不猜「main」。
      if (!u04Code.ref || !u04Code.branches.some(function (b) {
        return String(b.name || "") === u04Code.ref;
      })) {
        var current = null;
        for (var bi = 0; bi < u04Code.branches.length; bi++) {
          if (u04Code.branches[bi].isCurrent === true) { current = u04Code.branches[bi]; break; }
        }
        u04Code.ref = String((current && current.name)
          || (u04Repo && (u04Repo.defaultRef || u04Repo.defaultBranch))
          || (u04Code.branches[0] && u04Code.branches[0].name) || "");
      }
      u04RenderBranches();
      request("repo.tree", { repoId: repoId, ref: u04Code.ref || undefined },
        function (treeErr, tree) {
          if (token !== u04Tokens.code) { return; }
          if (treeErr) {
            u04CodeSkeleton(false);
            u04PageState("code", "error");
            u04Error("code", treeErr, u04LoadCode);
            return;
          }
          var payload = tree || {};
          u04Code.entries = Array.isArray(payload.entries) ? payload.entries : [];
          u04Code.treeTruncated = payload.truncated === true;
          request("repo.readme", { repoId: repoId, ref: u04Code.ref || undefined },
            function (readmeErr, readme) {
              if (token !== u04Tokens.code) { return; }
              // readme 的错误不是整页错误：`null` 是「没有 README」的诚实空态。
              u04RenderReadme(readmeErr ? null : readme);
              request("repo.commits", { repoId: repoId, ref: u04Code.ref || undefined,
                cursor: undefined }, function (commitErr, page) {
                if (token !== u04Tokens.code) { return; }
                var commits = !commitErr && page && Array.isArray(page.commits)
                  ? page.commits : [];
                u04Code.commits = commits;
                // U10 / D07：`repo.stats` 是**第三件**独立的读。失败不是整页失败——统计缺了
                // 就让 last-touch 列显示 — 并说明原因；GitHub 绑定按已知能力**不**发这一帧。
                var isGithub = String((u04Repo || {}).remoteKind || "") === "github";
                var done = function () {
                  u04Code.loaded = true;
                  u04RenderStatline();
                  u04RenderAbout();
                  u04RenderPath();
                  u04RenderFiles();
                  u04RenderInsightsCommunityIfLoaded();
                  u04CodeSkeleton(false);
                  u04PageState("code", u04Code.entries.length ? "ready" : "empty");
                };
                if (isGithub) {
                  u04Code.stats = null;
                  u04Code.statsError = "";
                  u04Code.windowTruncated = false;
                  u04Code.lastTouched = {};
                  done();
                  return;
                }
                request("repo.stats", { repoId: repoId, ref: u04Code.ref || undefined },
                  function (statsErr, stats) {
                    if (token !== u04Tokens.code) { return; }
                    if (statsErr) {
                      u04Code.stats = null;
                      u04Code.statsError = String(statsErr);
                      u04Code.windowTruncated = false;
                      u04Code.lastTouched = {};
                      u04Code.lastTouchedTruncated = false;
                    } else {
                      var value = stats && typeof stats === "object" ? stats : {};
                      u04Code.stats = value;
                      u04Code.statsError = "";
                      u04Code.windowTruncated = Boolean(value.window && value.window.truncated);
                      u04Code.lastTouchedTruncated = value.lastTouchedTruncated === true;
                      u04Code.lastTouched = value.lastTouched && typeof value.lastTouched ===
                        "object" ? value.lastTouched : {};
                    }
                    done();
                  });
              });
            });
        });
    });
  }

  // ---- Pull requests（本地提交）---------------------------------------------
  function u04PullStateLabel(row) {
    return PULL_STATE_OF[String(row.reviewState || "")] || "待审";
  }

  function u04RenderPullTabs() {
    var counts = { "待审": 0, "要求修改": 0, "已完成": 0 };
    // U05：真实提交（submission.list）与候选（candidate.list）一起计数——PR 页就是
    // 「这个仓库的本地提交」的列表，两套对象各自带着自己的状态标签。
    var subs = Array.isArray(u04Pulls.subs) ? u04Pulls.subs : [];
    for (var s = 0; s < subs.length; s++) {
      counts[u05PullStateOf(subs[s])] += 1;
    }
    for (var i = 0; i < u04Pulls.rows.length; i++) {
      counts[u04PullStateLabel(u04Pulls.rows[i])] += 1;
    }
    var cells = document.querySelectorAll("#pulls-tabs [data-pull-count]");
    for (var k = 0; k < cells.length; k++) {
      cells[k].textContent = String(counts[cells[k].dataset.pullCount] || 0);
    }
    var tabs = document.querySelectorAll("#pulls-tabs [data-pull-state]");
    for (var t = 0; t < tabs.length; t++) {
      tabs[t].classList.toggle("on", tabs[t].dataset.pullState === u04Pulls.filter);
    }
    var filters = document.querySelectorAll(".side-nav [data-pull-filter]");
    for (var f = 0; f < filters.length; f++) {
      filters[f].classList.toggle("on", filters[f].dataset.pullFilter === u04Pulls.filter);
    }
    return counts;
  }

  function u04RenderPullBots() {
    var select = document.getElementById("pulls-bot");
    if (!select) { return; }
    var names = {};
    for (var i = 0; i < u04Pulls.rows.length; i++) {
      var name = String(u04Pulls.rows[i].botName || "");
      if (name) { names[name] = true; }
    }
    var current = u04Pulls.bot;
    select.textContent = "";
    var all = document.createElement("option");
    all.value = "";
    all.textContent = "全部";
    select.appendChild(all);
    for (var name2 in names) {
      if (!Object.prototype.hasOwnProperty.call(names, name2)) { continue; }
      var option = document.createElement("option");
      option.value = name2;
      option.textContent = name2;
      select.appendChild(option);
    }
    select.value = current;
    u04Pulls.bot = select.value;
  }

  function u04RenderPulls() {
    var counts = u04RenderPullTabs();
    u04RenderPullBots();
    var host = document.getElementById("pulls-rows");
    if (!host) { return; }
    host.textContent = "";
    var shown = 0;
    // ---- M4 的真实提交（U05 的入口）：点行打开提交页 ----------------------
    var subs = Array.isArray(u04Pulls.subs) ? u04Pulls.subs : [];
    for (var s = 0; s < subs.length; s++) {
      var sub = subs[s];
      var subState = u05PullStateOf(sub);
      if (subState !== u04Pulls.filter) { continue; }
      var subBot = u05BotName(((sub || {}).botId) || "");
      if (u04Pulls.bot && subBot !== u04Pulls.bot) { continue; }
      var subBtn = document.createElement("button");
      subBtn.type = "button";
      subBtn.className = "sub-row";
      subBtn.dataset.submission = String(sub.submissionId || "");
      var subLbl = document.createElement("span");
      subLbl.className = "lbl " + (subState === "待审" ? "wait"
        : (subState === "要求修改" ? "closed" : "open"));
      subLbl.textContent = U05_STATE_LABEL[String(sub.state || "")] || subState;
      var subMid = document.createElement("div");
      subMid.className = "mid";
      var subTitle = document.createElement("span");
      subTitle.className = "title";
      subTitle.textContent = String(sub.title || "（无标题提交）");
      var subMeta = document.createElement("div");
      subMeta.className = "meta";
      subMeta.appendChild(document.createTextNode(subBot || "（Bot 未知）"));
      subMeta.appendChild(document.createTextNode(" · "));
      var subCode = document.createElement("code");
      subCode.textContent = u04ShortSha(sub.headSha);
      subMeta.appendChild(subCode);
      subMeta.appendChild(document.createTextNode(" → " + String(
        (u04Repo && u04Repo.defaultBranch) || "main") + " · "
        + u04Relative(u04Number(sub.updatedAt))));
      subMid.appendChild(subTitle);
      subMid.appendChild(subMeta);
      var subStat = document.createElement("span");
      subStat.className = "stat";
      subStat.textContent = "提交";
      subStat.title = "打开这一单的评审轮次与集成入口";
      subBtn.appendChild(subLbl);
      subBtn.appendChild(subMid);
      subBtn.appendChild(subStat);
      (function (submissionId, title) {
        subBtn.addEventListener("click", function () { u05Open(String(submissionId)); });
        subBtn.title = "打开提交 " + String(title || "");
      }(String(sub.submissionId || ""), String(sub.title || "")));
      host.appendChild(subBtn);
      shown++;
    }
    for (var i = 0; i < u04Pulls.rows.length; i++) {
      var row = u04Pulls.rows[i];
      var state = u04PullStateLabel(row);
      var botName = String(row.botName || "");
      if (state !== u04Pulls.filter) { continue; }
      if (u04Pulls.bot && botName !== u04Pulls.bot) { continue; }
      var btn = document.createElement("button");
      btn.type = "button";
      btn.className = "sub-row";
      btn.dataset.candidateId = String(row.candidateId || "");
      btn.dataset.reviewState = String(row.reviewState || "");
      var lbl = document.createElement("span");
      lbl.className = "lbl " + (state === "待审" ? "wait"
        : (state === "要求修改" ? "closed" : "open"));
      lbl.textContent = state;
      var mid = document.createElement("div");
      mid.className = "mid";
      var title = document.createElement("span");
      title.className = "title";
      title.textContent = String(row.branch || "（分支未知）");
      var meta = document.createElement("div");
      meta.className = "meta";
      meta.appendChild(document.createTextNode(botName || "（Bot 未知）"));
      meta.appendChild(document.createTextNode(" · "));
      var branchCode = document.createElement("code");
      branchCode.textContent = u04ShortSha(row.headSha);
      meta.appendChild(branchCode);
      meta.appendChild(document.createTextNode(" → " + String(row.target || "main")
        + " · " + u04Relative(u04Number(row.createdAt))));
      mid.appendChild(title);
      mid.appendChild(meta);
      var stat = document.createElement("span");
      stat.className = "stat";
      stat.textContent = "+" + u04Number(row.insertions) + " −" + u04Number(row.deletions);
      btn.appendChild(lbl);
      btn.appendChild(mid);
      btn.appendChild(stat);
      (function (candidateId) {
        btn.addEventListener("click", function () {
          // 提交页属于 U05：点行不假装打开一个不存在的页面，而是如实说明。
          var note = document.getElementById("pulls-note");
          if (note) {
            note.hidden = false;
            note.textContent = "提交页（轮次 / 评论 / 集成）属于 U05；这一行是候选 "
              + candidateId + "，详情帧尚未接线。";
          }
        });
      }(String(row.candidateId || "")));
      host.appendChild(btn);
      shown++;
    }
    u04Set("pulls-empty", shown !== 0);
    u04PageState("pulls", u04Pulls.rows.length ? "ready" : "empty");
    return counts;
  }

  function u04LoadPulls() {
    if (!selectedRepoId) { return; }
    var token = ++u04Tokens.pulls;
    var repoId = selectedRepoId;
    u04PageState("pulls", "loading");
    u04Set("pulls-skel", false);
    u04Set("pulls-note", true);
    u04ClearError("pulls");
    // U05：真实提交与候选是两条独立的读；任一失败都不该毁掉另一条（各自如实标出）。
    request("submission.list", { repoId: repoId }, function (subErr, data) {
      if (token !== u04Tokens.pulls) { return; }
      if (subErr) {
        u04Pulls.subs = [];
        u04Pulls.subsError = String(subErr);
      } else {
        u04Pulls.subs = data && Array.isArray(data.submissions) ? data.submissions : [];
        u04Pulls.subsError = "";
      }
      u04Pulls.subsLoaded = true;
      u04RenderPulls();
      u04RenderTabCounts();
      var note = document.getElementById("pulls-note");
      if (note && u04Pulls.subsError && !u04Pulls.rows.length) {
        note.hidden = false;
        note.textContent = "本地提交列表读取失败（" + errorText(u04Pulls.subsError) + "）。";
      }
    });
    request("candidate.list", { repoId: repoId }, function (err, rows) {
      if (token !== u04Tokens.pulls) { return; }
      if (err) {
        u04Set("pulls-skel", true);
        u04PageState("pulls", "error");
        u04Error("pulls", err, u04LoadPulls);
        return;
      }
      u04Pulls.rows = Array.isArray(rows) ? rows : [];
      u04Pulls.loaded = true;
      u04Set("pulls-skel", true);
      u04RenderPulls();
      u04RenderTabCounts();
      u04RenderPolicy();
    });
  }

  function u04RenderPolicy() {
    var repo = u04Repo || {};
    u04Text("pulls-policy", String(repo.reviewPolicy || "—"));
    u04Text("pulls-base", String(repo.defaultBranch || "main"));
  }

  // ---- Issues（U10 / D07 D3：remote.issue.list）-----------------------------
  function u04IssueStateLabel(state) {
    return String(state || "") === "closed" ? "Closed" : "Open";
  }

  function u04RenderIssues() {
    var host = document.getElementById("issues-rows");
    if (!host) { return; }
    host.textContent = "";
    for (var i = 0; i < u04Issues.rows.length; i++) {
      var issue = u04Issues.rows[i] || {};
      var row = document.createElement("div");
      row.className = "iss";
      row.dataset.number = String(issue.number || "");
      var num = document.createElement("span");
      num.className = "num";
      num.textContent = "#" + String(issue.number || "—");
      var mid = document.createElement("div");
      mid.className = "mid";
      var title = document.createElement("span");
      title.className = "title";
      title.textContent = String(issue.title || "（无标题 issue）");
      var meta = document.createElement("div");
      meta.className = "meta";
      meta.appendChild(document.createTextNode(String(issue.author || "（作者未知）")));
      meta.appendChild(document.createTextNode(" · "));
      meta.appendChild(document.createTextNode(
        u04IssueStateLabel(issue.state) === "Closed" ? "已关闭" : "打开"));
      var labels = Array.isArray(issue.labels) ? issue.labels : [];
      for (var l = 0; l < labels.length; l++) {
        var tag = document.createElement("span");
        tag.className = "tag";
        tag.textContent = String(labels[l]);
        meta.appendChild(tag);
      }
      mid.appendChild(title);
      mid.appendChild(meta);
      var lbl = document.createElement("span");
      lbl.className = "lbl " + (u04IssueStateLabel(issue.state) === "Closed" ? "closed" : "open");
      lbl.textContent = u04IssueStateLabel(issue.state);
      row.appendChild(num);
      row.appendChild(mid);
      row.appendChild(lbl);
      host.appendChild(row);
    }
    var isLocal = String((u04Repo || {}).remoteKind || "") !== "github";
    var unsupported = document.getElementById("issues-unsupported");
    var empty = document.getElementById("issues-empty");
    if (unsupported) { unsupported.hidden = !isLocal; }
    if (empty) { empty.hidden = isLocal || u04Issues.rows.length !== 0; }
    var more = document.getElementById("issues-more");
    if (more) { more.hidden = u04Issues.nextCursor === null; }
    var select = document.getElementById("issues-state");
    if (select) { select.disabled = isLocal || !u04Issues.loaded; }
  }

  function u04LoadIssues(append) {
    if (!selectedRepoId) { return; }
    var token = ++u04Tokens.issues;
    var repoId = selectedRepoId;
    if (!append) {
      u04Issues = { rows: [], nextCursor: null, state: u04Issues.state, loaded: false,
        total: null, loading: false };
    }
    u04Issues.loading = true;
    u04PageState("issues", "loading");
    u04Set("issues-skel", append);
    u04ClearError("issues");
    // 本地绑定没有 issue 跟踪器：如实说能力，不拿适配器的空页冒充「没有 issues」。
    if (String((u04Repo || {}).remoteKind || "") !== "github") {
      u04Issues.loaded = true;
      u04Issues.loading = false;
      u04Issues.total = null;
      u04PageState("issues", "unsupported");
      u04RenderIssues();
      u04RenderTabCounts();
      return;
    }
    var params = { repoId: repoId };
    if (u04Issues.state) { params.state = u04Issues.state; }
    if (append && u04Issues.nextCursor) { params.cursor = u04Issues.nextCursor; }
    request("remote.issue.list", params, function (err, data) {
      if (token !== u04Tokens.issues) { return; }
      u04Issues.loading = false;
      u04Set("issues-skel", true);
      if (err) {
        u04PageState("issues", "error");
        u04Error("issues", err, function () { u04LoadIssues(false); });
        return;
      }
      var value = data && typeof data === "object" ? data : {};
      var rows = Array.isArray(value.issues) ? value.issues : [];
      if (append) {
        for (var i = 0; i < rows.length; i++) { u04Issues.rows.push(rows[i]); }
      } else {
        u04Issues.rows = rows;
      }
      u04Issues.nextCursor = value.nextCursor === undefined ? null : value.nextCursor;
      u04Issues.loaded = true;
      // 页长不是总数：只有最后一页在屏上时，计数才是全部条目的数字。
      u04Issues.total = u04Issues.nextCursor === null ? u04Issues.rows.length : null;
      u04PageState("issues", u04Issues.rows.length ? "ready" : "empty");
      u04RenderIssues();
      u04RenderTabCounts();
    });
  }

  // ---- Actions（U10 / D07 D4：task.list）------------------------------------
  var ACTIONS_PAGE = 10;

  function u04TaskStateLabel(state) {
    var value = String(state || "");
    if (value === "succeeded") { return { text: "Success", cls: "ok" }; }
    if (value === "failed") { return { text: "Failure", cls: "fail" }; }
    if (value === "cancelled") { return { text: "Cancelled", cls: "mut" }; }
    if (value === "interrupted") { return { text: "Interrupted", cls: "mut" }; }
    return { text: "Queued", cls: "wait" };
  }

  function u04Duration(ms) {
    // `durationMs` 在两端还没齐时是 **null**（D07 D4），不是 0：null → 「—」，不写「0ms」。
    if (ms === null || ms === undefined) { return "—"; }
    var n = Number(ms);
    if (!isFinite(n) || n < 0) { return "—"; }
    if (n < 1000) { return n + "ms"; }
    if (n < 60000) { return (n / 1000).toFixed(1) + "s"; }
    return Math.round(n / 60000) + "m" + Math.round((n % 60000) / 1000) + "s";
  }

  function u04RunTitle(task) {
    var prompt = String((task && task.prompt) || "").split("\\n")[0].trim();
    return prompt || "（这次派活没有 prompt）";
  }

  function u04RenderActions() {
    var host = document.getElementById("actions-rows");
    if (!host) { return; }
    host.textContent = "";
    var success = 0;
    var failure = 0;
    for (var i = 0; i < u04Actions.rows.length; i++) {
      var task = u04Actions.rows[i] || {};
      var label = u04TaskStateLabel(task.state);
      if (label.text === "Success") { success += 1; }
      if (label.text === "Failure") { failure += 1; }
      var row = document.createElement("div");
      row.className = "run-item";
      row.dataset.taskId = String(task.taskId || "");
      var st = document.createElement("span");
      st.className = "st " + label.cls;
      st.textContent = label.cls === "ok" ? "✓" : (label.cls === "fail" ? "×" : "◷");
      st.title = label.text;
      var body = document.createElement("div");
      body.className = "run-body";
      var title = document.createElement("div");
      title.className = "run-title";
      title.textContent = u04RunTitle(task);
      var meta = document.createElement("div");
      meta.className = "run-meta";
      var hash = document.createElement("code");
      hash.textContent = "#" + String(task.taskId || "").slice(0, 8);
      meta.appendChild(hash);
      if (task.baseRef) {
        meta.appendChild(document.createTextNode(" · "));
        var base = document.createElement("code");
        base.textContent = String(task.baseRef);
        meta.appendChild(base);
      }
      var bot = botById(String(task.botId || ""));
      var av = document.createElement("span");
      av.className = "run-av";
      av.style.setProperty("--av", bot ? botColor(bot) : "#6A6BF5");
      av.appendChild(document.createElement("i"));
      av.appendChild(document.createElement("i"));
      meta.appendChild(document.createTextNode(" · "));
      meta.appendChild(av);
      meta.appendChild(document.createTextNode(bot ? String(bot.name || "") : "（Bot 未知）"));
      meta.appendChild(document.createTextNode(" · " + u04Relative(u04Number(task.createdAt))));
      var dur = document.createElement("span");
      dur.className = "dur";
      dur.textContent = u04Duration(task.durationMs);
      meta.appendChild(document.createTextNode(" · "));
      meta.appendChild(dur);
      body.appendChild(title);
      body.appendChild(meta);
      var stateNode = document.createElement("span");
      stateNode.className = "st " + label.cls;
      stateNode.textContent = label.text;
      row.appendChild(st);
      row.appendChild(body);
      row.appendChild(stateNode);
      host.appendChild(row);
    }
    var total = document.getElementById("actions-box");
    if (total) { total.dataset.state = u04Actions.rows.length ? "ready" : "empty"; }
    u04Set("actions-empty", u04Actions.rows.length !== 0);
    var more = document.getElementById("actions-more");
    if (more) { more.hidden = u04Actions.nextCursor === null; }
    var suffix = u04Actions.nextCursor === null ? "" : "+";
    var counts = document.querySelectorAll("[data-actions-count]");
    for (var k = 0; k < counts.length; k++) {
      var key = counts[k].dataset.actionsCount;
      if (key === "success") {
        counts[k].textContent = "✓ " + success + " success";
      } else if (key === "failure") {
        counts[k].textContent = "× " + failure + " failure";
      } else {
        counts[k].textContent = u04Actions.rows.length + suffix + " 次运行";
      }
    }
    u04Text("actions-wf-all", u04Actions.rows.length + suffix);
  }

  function u04LoadActions(append) {
    if (!selectedRepoId) { return; }
    var token = ++u04Tokens.actions;
    var repoId = selectedRepoId;
    if (!append) {
      u04Actions = { rows: [], nextCursor: null, loaded: false, loading: false };
    }
    u04Actions.loading = true;
    u04PageState("actions", "loading");
    u04Set("actions-skel", append);
    u04ClearError("actions");
    var params = { repoId: repoId, limit: ACTIONS_PAGE };
    if (append && u04Actions.nextCursor) { params.cursor = u04Actions.nextCursor; }
    request("task.list", params, function (err, data) {
      if (token !== u04Tokens.actions) { return; }
      u04Actions.loading = false;
      u04Set("actions-skel", true);
      if (err) {
        u04PageState("actions", "error");
        u04Error("actions", err, function () { u04LoadActions(false); });
        return;
      }
      var value = data && typeof data === "object" ? data : {};
      var rows = Array.isArray(value.tasks) ? value.tasks : [];
      if (append) {
        for (var i = 0; i < rows.length; i++) { u04Actions.rows.push(rows[i]); }
      } else {
        u04Actions.rows = rows;
      }
      u04Actions.nextCursor = value.nextCursor === undefined ? null : value.nextCursor;
      u04Actions.loaded = true;
      u04PageState("actions", u04Actions.rows.length ? "ready" : "empty");
      u04RenderActions();
    });
  }

  // ---- Security（审计是真数据；其余行诚实标「—」）----------------------------
  function u04RenderAudit() {
    var rows = u04Security.rows;
    var body = document.getElementById("sec-audit-rows");
    if (!body) { return; }
    body.textContent = "";
    for (var i = 0; i < rows.length; i++) {
      var row = rows[i] || {};
      var tr = document.createElement("tr");
      var cells = [
        u04Relative(u04Number(row.at)),
        String(row.botName || ""),
        String(row.action || ""),
        String(row.resource || ""),
        String(row.effect || "")
      ];
      for (var c = 0; c < cells.length; c++) {
        var td = document.createElement("td");
        // 脱敏在**渲染前**做一遍：内核的 message_safe 只擦错误 message，审计行是落盘数据，
        // 可能带着上一版内核写下的绝对路径或凭据形态（U04-S40）。
        td.textContent = u04Redact(cells[c]);
        tr.appendChild(td);
      }
      body.appendChild(tr);
    }
    u04Set("sec-audit-table", rows.length === 0);
    u04Set("sec-audit-empty", rows.length !== 0);
    var note = document.getElementById("sec-audit-note");
    if (note) {
      if (!rows.length) {
        note.hidden = false;
        note.textContent = "这个仓库的 Bot 没有权限裁决记录（audit.list 对每个 bot 返回空）。";
      } else { note.hidden = true; note.textContent = ""; }
    }
  }

  // 与 api/errors.py 的 message_safe 同口径的最小客户端擦除：绝对路径 / 凭据形态。
  // 这不是第二套安全边界（真正的边界在内核），而是**渲染层不放大**：审计文件是用户可见数据，
  // 旧版本内核写进去的绝对路径不该因为这一页而出现在截屏里。
  var U04_PATH_RE = /(^|[\\s"'(<>=])(?:~\\/|[A-Za-z]:\\\\|\\/)[^\\s"'<>()]*/g;
  var U04_TOKEN_RE = /\\b(?:ghp|gho|ghu|ghs|ghr)_[A-Za-z0-9]{16,}\\b/g;
  var U04_TOKEN_RE2 = /\\bgithub_pat_[A-Za-z0-9_]{20,}\\b/g;
  function u04Redact(text) {
    var out = String(text === undefined || text === null ? "" : text);
    out = out.replace(U04_TOKEN_RE, "<凭据>");
    out = out.replace(U04_TOKEN_RE2, "<凭据>");
    out = out.replace(U04_PATH_RE, function (match, lead) { return lead + "<路径>"; });
    return out;
  }

  function u04LoadSecurity() {
    if (!selectedRepoId) { return; }
    var token = ++u04Tokens.security;
    var repoId = selectedRepoId;
    u04PageState("security", "loading");
    u04ClearError("security");
    request("bot.list", { repoId: repoId }, function (botErr, bots) {
      if (token !== u04Tokens.security) { return; }
      if (botErr) {
        u04PageState("security", "error");
        u04Error("security", botErr, u04LoadSecurity);
        return;
      }
      var list = Array.isArray(bots) ? bots : [];
      var byId = {};
      for (var i = 0; i < list.length; i++) { byId[String(list[i].botId)] = list[i]; }
      var pending = list.length;
      var collected = [];
      var denied = 0;
      function finish() {
        if (token !== u04Tokens.security) { return; }
        collected.sort(function (a, b) { return u04Number(b.at) - u04Number(a.at); });
        u04Security.rows = collected;
        u04Security.denied = denied;
        u04Security.loaded = true;
        u04RenderAudit();
        u04RenderTabCounts();
        u04PageState("security", collected.length ? "ready" : "empty");
      }
      if (!pending) { finish(); }
      // U10 / D07 D6：SECURITY.md 与 Security policy 行来自 `repo.file`（与审计并行读，
      // 失败只影响这一格，不影响审计表）。
      u04LoadSecurityPolicy(token, repoId);
      if (!pending) { return; }
      for (var k = 0; k < list.length; k++) {
        (function (botId) {
          request("audit.list", { botId: botId }, function (err, rows) {
            if (token !== u04Tokens.security) { return; }
            if (!err && Array.isArray(rows)) {
              for (var r = 0; r < rows.length; r++) {
                var row = rows[r] || {};
                var copy = {};
                for (var key in row) {
                  if (Object.prototype.hasOwnProperty.call(row, key)) { copy[key] = row[key]; }
                }
                copy.botName = byId[botId] ? String(byId[botId].name || "") : botId;
                if (String(copy.effect || "").toUpperCase() === "DENY") { denied++; }
                collected.push(copy);
              }
            }
            pending--;
            if (pending === 0) { finish(); }
          });
        }(String(list[k].botId)));
      }
    });
  }

  function u04LoadSecurityPolicy(token, repoId) {
    request("repo.file", { repoId: repoId, path: "SECURITY.md" }, function (err, data) {
      if (token !== u04Tokens.security) { return; }
      var note = document.getElementById("sec-policy-note");
      var body = document.getElementById("sec-policy-body");
      var row = document.getElementById("sec-q-policy");
      if (!note || !body) { return; }
      body.textContent = "";
      var present = !err && data && data.binary !== true && typeof data.text === "string";
      if (present) {
        u04RenderMarkdown(body, String(data.text));
        body.hidden = false;
        note.hidden = true;
      } else {
        body.hidden = true;
        note.hidden = false;
        note.textContent = err && String(err) === "INVALID_PARAMS"
          ? "这个 ref 上没有 SECURITY.md（repo.file 答 INVALID_PARAMS：路径不存在）。"
          : "SECURITY.md 读取失败：" + errorText(String(err || "INTERNAL"));
      }
      if (row) {
        row.textContent = present ? "✓" : "—";
        row.className = present ? "ok" : "no";
        row.title = present ? "repo.file 读到了 SECURITY.md"
          : "这个 ref 上没有 SECURITY.md";
      }
      u04RenderCommunity();
    });
  }

  // ---- Insights（全部由 repo.commits 计算；原型的假柱子不搬）---------------
  function u04CommitMs(commit) {
    var parsed = Date.parse(String((commit && commit.date) || ""));
    return isNaN(parsed) ? null : parsed;
  }

  function u04RenderPulse() {
    var commits = u04Insights.commits;
    var stats = u04Insights.stats;
    var authors = {};
    var count = 0;
    for (var i = 0; i < commits.length; i++) {
      var author = commits[i].author || {};
      var key = String(author.login || author.displayName || "");
      if (key && !authors[key]) { authors[key] = true; count++; }
    }
    // U10 / D07：commit 总数是 `rev-list --count` 的**精确值**；贡献者是窗口内的去重身份。
    if (stats) {
      u04Text("pulse-commits", Number(stats.commits) || 0);
      u04Text("pulse-authors", Number(stats.contributors) || 0);
      var window = stats.window && typeof stats.window === "object" ? stats.window : null;
      u04Text("pulse-authors-sub", window && window.truncated
        ? ("窗口内（最近 " + String(window.commits) + " 个提交）· 按作者去重")
        : "窗口内 · 按作者去重（repo.stats.contributors）");
    } else {
      u04Text("pulse-commits", commits.length);
      u04Text("pulse-authors", count);
    }
    u04Text("pulse-prs", "—");
    u04Text("pulse-issues", "—");
    u04Text("pulse-branch", String((u04Repo || {}).defaultBranch || "main"));
    var first = null;
    var last = null;
    for (var k = 0; k < commits.length; k++) {
      var ms = u04CommitMs(commits[k]);
      if (ms === null) { continue; }
      if (first === null || ms < first) { first = ms; }
      if (last === null || ms > last) { last = ms; }
    }
    u04Text("pulse-span", first === null ? "没有可用的提交时间"
      : (u04Day(first) + " – " + u04Day(last) + " · 这段时间内的提交"));
    var authorCount = stats ? Number(stats.contributors) || 0 : count;
    var windowNote = "";
    if (stats && stats.window && stats.window.truncated) {
      windowNote = " 贡献者与逐周分布只来自最近 " + String(stats.window.commits)
        + " 个提交的窗口（window.truncated:true）。";
    }
    u04Text("pulse-summary", commits.length || (stats && Number(stats.commits))
      ? ("最近 " + (stats ? String(stats.window && stats.window.commits)
        : String(commits.length)) + " 个提交来自 "
        + authorCount + " 位作者，全部落在 "
        + String((u04Repo || {}).defaultBranch || "main") + "。" + windowNote
        + " PR 统计与 issue 统计不在这一页：Issues 的条目在 Issues 页（remote.issue.list）。")
      : "这个 ref 上还没有提交。");
  }

  function u04Day(ms) {
    var d = new Date(ms);
    return d.getFullYear() + "-" + String(d.getMonth() + 1).padStart(2, "0") + "-"
      + String(d.getDate()).padStart(2, "0");
  }

  function u04WeekStart(ms) {
    var d = new Date(ms);
    d.setHours(0, 0, 0, 0);
    // 周一为首日（原型标签是月-日，不承诺周几；这里用「距最近 7 天边界」稳定分桶）
    var day = (d.getDay() + 6) % 7;
    return d.getTime() - day * 24 * 3600 * 1000;
  }

  function u04RenderCommitBars() {
    var host = document.getElementById("commitBars");
    var labels = document.getElementById("commitLabels");
    if (!host) { return; }
    host.textContent = "";
    var now = Date.now();
    var end = u04WeekStart(now) + WEEK_MS;
    var start = end - INS_WEEKS * WEEK_MS;
    var buckets = [];
    for (var w = 0; w < INS_WEEKS; w++) { buckets.push(0); }
    // U10 / D07：`repo.stats.activity` 是内核已经分好的周桶（week = 那个周一，≤52 个）。
    // 有它就用它（一次有界读），没有才退回按 commit 时间在页面分桶。
    var activity = u04Insights.stats && Array.isArray(u04Insights.stats.activity)
      ? u04Insights.stats.activity : null;
    if (activity) {
      for (var a = 0; a < activity.length; a++) {
        var weekMs = Date.parse(String(activity[a].week || "") + "T00:00:00Z");
        if (isNaN(weekMs)) { continue; }
        var idx = Math.floor((u04WeekStart(weekMs) - start) / WEEK_MS);
        if (idx >= 0 && idx < INS_WEEKS) { buckets[idx] += Number(activity[a].commits) || 0; }
      }
    } else {
      for (var i = 0; i < u04Insights.commits.length; i++) {
        var ms = u04CommitMs(u04Insights.commits[i]);
        if (ms === null || ms < start || ms >= end) { continue; }
        var index = Math.floor((u04WeekStart(ms) - start) / WEEK_MS);
        if (index >= 0 && index < INS_WEEKS) { buckets[index] += 1; }
      }
    }
    var max = 0;
    for (var k = 0; k < buckets.length; k++) { if (buckets[k] > max) { max = buckets[k]; } }
    for (var b = 0; b < buckets.length; b++) {
      var bar = document.createElement("div");
      bar.className = "b";
      bar.dataset.count = String(buckets[b]);
      var height = max === 0 ? 2 : Math.max(2, Math.round(buckets[b] / max * 100));
      bar.style.height = height + "%";
      bar.title = u04Day(start + b * WEEK_MS) + " 起的一周：" + buckets[b] + " 个提交";
      host.appendChild(bar);
    }
    if (labels) {
      labels.textContent = "";
      for (var m = 0; m < 5; m++) {
        var span = document.createElement("span");
        var at = start + Math.round((INS_WEEKS - 1) * (m / 4)) * WEEK_MS;
        span.textContent = u04Day(at).slice(0, 7);
        labels.appendChild(span);
      }
    }
  }

  function u04RenderContributors() {
    var commits = u04Insights.commits;
    var counts = {};
    var order = [];
    for (var i = 0; i < commits.length; i++) {
      var author = commits[i].author || {};
      var key = String(author.login || author.displayName || "");
      if (!key) { continue; }
      if (!counts[key]) { counts[key] = { name: String(author.displayName || author.login), n: 0 };
        order.push(key); }
      counts[key].n += 1;
    }
    order.sort(function (a, b) { return counts[b].n - counts[a].n; });
    var bars = document.getElementById("contribBars");
    var labels = document.getElementById("contribLabels");
    var rows = document.getElementById("contribRows");
    if (bars) {
      bars.textContent = "";
      var max = order.length ? counts[order[0]].n : 0;
      for (var k = 0; k < order.length; k++) {
        var bar = document.createElement("div");
        bar.className = "b";
        bar.dataset.count = String(counts[order[k]].n);
        bar.style.height = (max === 0 ? 2 : Math.max(2, Math.round(counts[order[k]].n / max *
          100))) + "%";
        bar.title = counts[order[k]].name + "：" + counts[order[k]].n + " 个提交";
        bars.appendChild(bar);
      }
    }
    if (labels) {
      labels.textContent = "";
      for (var m = 0; m < order.length; m++) {
        var span = document.createElement("span");
        span.textContent = counts[order[m]].name;
        labels.appendChild(span);
      }
    }
    if (rows) {
      rows.textContent = "";
      for (var r = 0; r < order.length; r++) {
        var row = document.createElement("div");
        row.className = "contrib";
        var avatar = document.createElement("span");
        avatar.className = "avatar-mini";
        avatar.textContent = u04Initial(counts[order[r]].name);
        var label = document.createElement("span");
        label.textContent = counts[order[r]].name + " · " + counts[order[r]].n + " commits";
        row.appendChild(avatar);
        row.appendChild(label);
        rows.appendChild(row);
      }
      if (!order.length) {
        var empty = document.createElement("p");
        empty.className = "repo-note";
        empty.textContent = "还没有读到 commit：这一页没有可统计的作者。";
        rows.appendChild(empty);
      }
    }
  }

  function u04RenderCommunity() {
    // 只判断**真的读过**的文件名（repo.tree），不猜内容。
    var paths = {};
    for (var i = 0; i < u04Code.entries.length; i++) {
      paths[String(u04Code.entries[i].path || "").toLowerCase()] = true;
    }
    var checks = [
      ["readme", "comm-readme", ["readme.md", "readme.rst", "readme"]],
      ["license", "comm-license", ["license", "license.md", "license.txt"]],
      ["contributing", "comm-contributing", ["contributing.md", "docs/contributing.md"]],
      ["code_of_conduct", "comm-coc", ["code_of_conduct.md", "docs/code_of_conduct.md"]],
      // U10：这三项不再写「需要某帧」——它们都能从**已经读过的树**判定（路径存在与否）。
      ["security", "comm-security", ["security.md", ".github/security.md"]],
      ["issue_templates", "comm-issue-templates", [".github/issue_template.md"]],
      ["pr_template", "comm-pr-template", [".github/pull_request_template.md",
        "pull_request_template.md"]]
    ];
    var issueDir = false;
    for (var p2 in paths) {
      if (p2.indexOf(".github/issue_template/") === 0) { issueDir = true; }
    }
    for (var c = 0; c < checks.length; c++) {
      var found = "";
      for (var k = 0; k < checks[c][2].length; k++) {
        if (paths[checks[c][2][k]]) { found = checks[c][2][k]; break; }
      }
      if (checks[c][0] === "issue_templates" && !found && issueDir) {
        found = ".github/issue_template/";
      }
      var marker = document.querySelector('[data-community="' + checks[c][0] + '"]');
      if (marker) {
        marker.textContent = found ? "✓" : "—";
        marker.className = found ? "ok" : "no";
      }
      u04Text(checks[c][1], found || "未找到");
    }
  }

  function u04SetInsPage(sub) {
    u04Insights.sub = sub;
    var links = document.querySelectorAll("#insNav [data-ins]");
    for (var i = 0; i < links.length; i++) {
      var on = links[i].dataset.ins === sub;
      links[i].classList.toggle("on", on);
      links[i].setAttribute("aria-selected", on ? "true" : "false");
    }
    var pages = document.querySelectorAll("#pg-insights .ins-page");
    for (var k = 0; k < pages.length; k++) {
      pages[k].classList.toggle("on", pages[k].id === "ins-" + sub);
    }
  }

  function u04LoadInsights() {
    if (!selectedRepoId) { return; }
    var token = ++u04Tokens.insights;
    var repoId = selectedRepoId;
    u04PageState("insights", "loading");
    u04Set("ins-skel", false);
    u04ClearError("insights");
    // 一页最多 100 条（caps）；Insights 的统计口径就是**这一页真实读到的** commit。
    request("repo.commits", { repoId: repoId, ref: undefined }, function (err, page) {
      if (token !== u04Tokens.insights) { return; }
      if (err) {
        u04Set("ins-skel", true);
        u04PageState("insights", "error");
        u04Error("insights", err, u04LoadInsights);
        return;
      }
      u04Insights.commits = page && Array.isArray(page.commits) ? page.commits : [];
      u04Insights.loaded = true;
      var isGithub = String((u04Repo || {}).remoteKind || "") === "github";
      var render = function () {
        if (token !== u04Tokens.insights) { return; }
        u04Text("ins-span", u04Day(Date.now() - 6 * 24 * 3600 * 1000) + " – "
          + u04Day(Date.now()));
        u04RenderPulse();
        u04RenderContributors();
        u04RenderCommitBars();
        u04RenderCommunity();
        u04Set("ins-skel", true);
        u04PageState("insights", u04Insights.commits.length ? "ready" : "empty");
        u04SetInsPage(u04Insights.sub);
      };
      if (isGithub) { u04Insights.stats = null; render(); return; }
      // U10 / D07：Insights 的数字用 `repo.stats` 的**一次有界读**（精确 commit 数 + 周桶 +
      // 窗口内贡献者）。读失败就退回 commit 页的计数，并在 Pulse 的说明里保留真实口径。
      request("repo.stats", { repoId: repoId, ref: undefined }, function (statsErr, stats) {
        if (token !== u04Tokens.insights) { return; }
        u04Insights.stats = statsErr ? null : (stats && typeof stats === "object" ? stats : null);
        render();
      });
    });
  }

  // ---- 入口：切页 / 切仓库 / 断连 -------------------------------------------
  function u04LoadedFor(page) {
    if (page === "code") { return u04Code.loaded; }
    if (page === "pulls") { return u04Pulls.loaded; }
    if (page === "issues") { return u04Issues.loaded; }
    if (page === "actions") { return u04Actions.loaded; }
    if (page === "security") { return u04Security.loaded; }
    if (page === "insights") { return u04Insights.loaded; }
    return true;
  }

  function u04EnterPage(page) {
    u04Tab = page;
    u04RenderTabCounts();
    if (!selectedRepoId) { return; }
    if (page === "submission") {
      // U05：提交页是 Pull requests 的子页（不是第 9 个 tab）。
      u04LoadChrome();
      if (typeof u05EnterPage === "function") { u05EnterPage(); }
      return;
    }
    if (page === "code") { u04LoadChrome(); u04LoadCode(); return; }
    if (page === "pulls") { u04LoadChrome(); u04RenderPolicy(); u04LoadPulls(); return; }
    // U10：Issues / Actions 都要 `repo.get.remoteKind` 才能决定「读远端」还是「说能力」，
    // 所以先取 chrome（它有 token，重复进入不会打架）。
    if (page === "issues") { u04LoadChrome(); u04LoadIssues(false); return; }
    if (page === "actions") { u04LoadChrome(); u04LoadActions(false); return; }
    if (page === "security") { u04LoadChrome(); u04LoadSecurity(); return; }
    if (page === "insights") {
      u04LoadChrome();
      // Community standards 读的是树：Insights 里只有它需要 tree，进页时顺手取一次。
      if (!u04Code.loaded) { u04PreloadTree(); }
      u04LoadInsights();
      return;
    }
    u04LoadChrome();
  }

  // Community standards 依赖 repo.tree 的文件名清单：用**独立 token**取一次，不覆盖 Code 页的树。
  var u04TreePreloadToken = 0;
  function u04PreloadTree() {
    if (!selectedRepoId) { return; }
    var token = ++u04TreePreloadToken;
    var repoId = selectedRepoId;
    request("repo.tree", { repoId: repoId, ref: undefined }, function (err, tree) {
      if (token !== u04TreePreloadToken || err) { return; }
      var payload = tree || {};
      if (u04Code.loaded) { return; }   // Code 页已经读过更精确的（带 ref）一份
      u04Code.entries = Array.isArray(payload.entries) ? payload.entries : [];
      u04Code.treeTruncated = payload.truncated === true;
      u04RenderCommunity();
    });
  }

  function u04LoadChrome() {
    if (!selectedRepoId) { u04RenderChrome(); return; }
    var token = ++u04Tokens.chrome;
    var repoId = selectedRepoId;
    request("repo.get", { repoId: repoId }, function (err, repo) {
      if (token !== u04Tokens.chrome) { return; }
      if (err) {
        // Chrome 读失败不是整页失败：面包屑退回「—」，页面自己的错误块会说原因。
        u04Repo = null;
        u04RenderChrome();
        return;
      }
      u04Repo = repo || null;
      u04RenderChrome();
      u04RenderPolicy();
      u04RenderAbout();
      u04RenderInsightsCommunityIfLoaded();
      var caps = (u04Repo && Array.isArray(u04Repo.capabilities)) ? u04Repo.capabilities : [];
      u04Text("issues-caps", caps.length ? caps.join(" · ") : "（未声明）");
      // U05：提交页的 meta / 策略行 / 检查卡都用到 repo.get（默认分支、策略）；
      // chrome 的应答可能晚于提交页的第一帧，到了就补画一次（不清任何正在写的东西）。
      if (typeof u05 !== "undefined" && u05 && u05.detail) {
        u05RenderMeta();
        u05RenderPolicy();
        u05RenderChecks();
      }
    });
  }

  function u04RenderInsightsCommunityIfLoaded() {
    if (u04Code.entries.length) { u04RenderCommunity(); }
  }

  function u04ResetPanels() {
    u04Repo = null;
    u04Code = { ref: "", entries: [], path: "", branches: [], treeTruncated: false,
      readmePath: "", commits: [], loaded: false, stats: null, statsError: "",
      lastTouched: {}, windowTruncated: false, lastTouchedTruncated: false };
    u04Pulls = { rows: [], subs: [], subsError: "", filter: u04Pulls.filter, bot: "",
      loaded: false };
    u04Insights = { commits: [], loaded: false, sub: u04Insights.sub, stats: null };
    u04Security = { rows: [], loaded: false, denied: 0 };
    u04Issues = { rows: [], nextCursor: null, state: u04Issues.state, loaded: false,
      total: null, loading: false };
    u04Actions = { rows: [], nextCursor: null, loaded: false, loading: false };
    u04CloseFile();
    u04Tokens.code++;
    u04Tokens.pulls++;
    u04Tokens.security++;
    u04Tokens.insights++;
    u04Tokens.chrome++;
    u04Tokens.issues++;
    u04Tokens.actions++;
    u04SetTabCount("pulls", null);
    u04SetTabCount("security", null);
    u04SetTabCount("issues", null);
    // U05：换仓库 = 上一个仓库的提交作废（提交页回 idle，绝不把 A 仓库的提交画在 B 仓库上）。
    if (typeof u05Reset === "function") { u05Reset(); }
    u04RenderChrome();
  }

  // 候选状态变化（`candidate.updated`）：PR 行与 tab 计数一起刷新。只在选中仓库时发一次
  // `candidate.list`，不订阅整页、也不重排其它 tab。
  function u04OnCandidateUpdated() {
    if (!selectedRepoId) { return; }
    u04Pulls.loaded = false;
    u04LoadPulls();
  }

  // 断连：横幅 + 保留最后一次渲染（规格 §2 D8）。恢复后只重取**当前页**，不重放全部请求。
  function u04OnConnection(state) {
    u04SetOffline(state !== "connected");
    if (state !== "connected") {
      // 断连时**收起**骨架：骨架的意思是「正在读」，而此刻什么也没在读。内容保持最后一次
      // 渲染（规格 §2 D8：不白屏、也不假装还在加载）。
      u04Set("code-skel", true);
      u04Set("pulls-skel", true);
      u04Set("ins-skel", true);
      u04Set("issues-skel", true);
      u04Set("actions-skel", true);
      u04Set("code-file-skel", true);
      u05Set("sub-skel", true);
      return;
    }
    if (selection && selection.kind === "repo") { u04EnterPage(u04Tab); }
  }

  // 切页：`applyRepoTab` 之外唯一的入口是 tab 点击 + `?page=` 深链 + 键盘。
  (function wireRepoView() {
    var tabs = document.getElementById("repo-tabs");
    if (tabs) {
      tabs.addEventListener("click", function (ev) {
        var btn = ev.target && ev.target.closest ? ev.target.closest(".repo-tab") : null;
        if (!btn) { return; }
        applyRepoTab(btn.dataset.tab);
      });
      // U04-S08：←/→ 在 tablist 里走，Home/End 到两端；焦点跟着走，选中也跟着走
      // （原型只有 click，键盘可达是 spec-derived 的补充）。
      tabs.addEventListener("keydown", function (ev) {
        var keys = ["ArrowLeft", "ArrowRight", "Home", "End"];
        if (keys.indexOf(ev.key) < 0) { return; }
        var items = Array.prototype.slice.call(tabs.querySelectorAll(".repo-tab"));
        var at = items.indexOf(document.activeElement);
        if (at < 0) { return; }
        ev.preventDefault();
        var next = at;
        if (ev.key === "ArrowLeft") { next = Math.max(0, at - 1); }
        else if (ev.key === "ArrowRight") { next = Math.min(items.length - 1, at + 1); }
        else if (ev.key === "Home") { next = 0; }
        else { next = items.length - 1; }
        items[next].focus();
        applyRepoTab(items[next].dataset.tab);
      });
    }
    var fileBack = document.getElementById("code-file-back");
    if (fileBack) { fileBack.addEventListener("click", u04CloseFile); }
    var refBtn = document.getElementById("code-ref");
    if (refBtn) {
      refBtn.addEventListener("click", function (ev) {
        ev.stopPropagation();
        var menu = document.getElementById("code-refmenu");
        if (!menu) { return; }
        menu.hidden = !menu.hidden;
        refBtn.setAttribute("aria-expanded", menu.hidden ? "false" : "true");
      });
    }
    document.addEventListener("click", function (ev) {
      var menu = document.getElementById("code-refmenu");
      if (!menu || menu.hidden) { return; }
      if (menu.contains(ev.target)) { return; }
      if (document.getElementById("code-ref") === ev.target) { return; }
      u04CloseRefMenu();
    });
    var nav = document.getElementById("insNav");
    if (nav) {
      nav.addEventListener("click", function (ev) {
        var btn = ev.target && ev.target.closest ? ev.target.closest("[data-ins]") : null;
        if (!btn) { return; }
        u04SetInsPage(btn.dataset.ins);
      });
    }
    var issuesMore = document.getElementById("issues-more");
    if (issuesMore) { issuesMore.addEventListener("click", function () { u04LoadIssues(true); }); }
    var actionsMore = document.getElementById("actions-more");
    if (actionsMore) {
      actionsMore.addEventListener("click", function () { u04LoadActions(true); });
    }
    var issuesState = document.getElementById("issues-state");
    if (issuesState) {
      issuesState.addEventListener("change", function () {
        u04Issues.state = String(issuesState.value || "");
        u04LoadIssues(false);
      });
    }
    var pullTabs = document.getElementById("pulls-tabs");
    if (pullTabs) {
      pullTabs.addEventListener("click", function (ev) {
        var btn = ev.target && ev.target.closest ? ev.target.closest("[data-pull-state]") : null;
        if (!btn) { return; }
        u04Pulls.filter = btn.dataset.pullState;
        u04RenderPulls();
      });
    }
    var navFilters = document.querySelectorAll(".side-nav [data-pull-filter]");
    for (var f = 0; f < navFilters.length; f++) {
      navFilters[f].addEventListener("click", function (ev) {
        u04Pulls.filter = ev.currentTarget.dataset.pullFilter;
        u04RenderPulls();
      });
    }
    var botSelect = document.getElementById("pulls-bot");
    if (botSelect) {
      botSelect.addEventListener("change", function () {
        u04Pulls.bot = botSelect.value;
        u04RenderPulls();
      });
    }
    var retry = document.getElementById("repo-offline-retry");
    if (retry) {
      retry.addEventListener("click", function () { reconnect(); });
    }
    var search = document.getElementById("repo-search");
    if (search) {
      // 搜索框是 chrome 的一部分（原型 P:1291）；它只筛**当前页**的行，不发请求。
      search.addEventListener("input", function () {
        var needle = search.value.trim().toLowerCase();
        // 只筛**有列表的**页；页面 id 由固定词表拼出（`page-prefix + tab`，不是用户数据）。
        var root = document.getElementById(PAGE_ID_PREFIX + U04_PAGES[u04Tab]);
        var rows = root ? root.querySelectorAll("tbody tr, .sub-row") : [];
        for (var i = 0; i < rows.length; i++) {
          var hit = !needle || (rows[i].textContent || "").toLowerCase().indexOf(needle) >= 0;
          rows[i].hidden = !hit;
        }
      });
    }
  }());

  // 深链（原型 P:2421–2434）：`?page=code` 在**已经选中仓库**时打开对应页。
  // 纯静态页没有路由，选择仓库后 `applyRepoTab` 会回到 Bots；这里在选中后补一次。
  var u04DeepLinkDone = false;
  function u04ApplyDeepLink() {
    if (u04DeepLinkDone) { return; }
    var wanted = null;
    var submission = null;
    try {
      var params = new URLSearchParams(window.location.search);
      wanted = params.get("page");
      submission = params.get("submission");
    } catch (e) { wanted = null; submission = null; }
    // U05：`?submission=<id>` 直接打开提交页（聊天里的「查看提交」将来也用这个入口，
    // 见规格 §5：chat 侧卡片还不存在，入口先在这里）。
    if (submission && typeof u05Open === "function") {
      u04DeepLinkDone = true;
      u05Open(submission);
      return;
    }
    if (!wanted || ["bots", "code", "issues", "pulls", "actions", "projects", "security",
      "insights"].indexOf(wanted) < 0) { return; }
    u04DeepLinkDone = true;
    applyRepoTab(wanted);
  }

  // =========================================================================
  // U05 · 提交页（规格 docs/design/issues/U05-submission-page.md）
  // -------------------------------------------------------------------------
  // 五条纪律：
  //   1. 一个提交页 = `submission.get` 的一次投影。每个写动作之后都**重读**（get + diff +
  //      submission.list），不做乐观本地状态（规格 D4）。刷新页面也走同一条读路径。
  //   2. 全量 / 增量都来自 `submission.diff`：增量带 `roundNo`，全量不带；第 1 轮的增量**就是**
  //      全量（V04 的语义），页面如实说明，而不是摆两个看起来不同其实相同的视图（Q7 / D2）。
  //   3. 集成拒绝是**数据**不是错误：`integrated:false` + `refusalCode` + `blockers` + `nextStep`，
  //      逐条渲染 blocker 的码与 detail，并且**不**把页面切成 merged（规格 D5）。
  //   4. 进不去的动作一律「禁用 + 同屏原因」（`title` + `#sub-decide-reason`），不静默置灰。
  //   5. 用户数据只进 textContent；补丁按行建节点，绝不拼 HTML（与 U02/U04 同一条纪律）。
  // =========================================================================
  var U05_ACTOR = "human:web-ui";     // M4 没有人的身份帧：如实显示这个字面量（规格 §4 偏差 3）
  var U05_ROUND_CAP = 10;             // doc 19 §3：第 10 轮后拒收（ROUNDS_EXCEEDED）
  var U05_DIFF_LINE_CAP = 400;        // 大补丁的渲染上限（内核另有 8 MiB 的 payload 上限）
  var U05_STATE_LABEL = {
    open: "待审", in_review: "评审中", changes_requested: "要求修改", accepted: "可集成",
    merged: "已集成", rejected: "已拒绝", abandoned: "已放弃"
  };
  var U05_STATE_CLASS = {
    open: "wait", in_review: "wait", changes_requested: "closed", accepted: "open",
    merged: "open", rejected: "closed", abandoned: "closed"
  };
  var U05_PULL_STATE = {
    open: "待审", in_review: "待审", accepted: "待审", changes_requested: "要求修改",
    merged: "已完成", rejected: "已完成", abandoned: "已完成"
  };
  var U05_DECISION_TEXT = {
    accepted: "通过", changes_requested: "要求修改", rejected: "拒绝"
  };
  var U05_NEXT_STEP = {
    rebase_and_resubmit: "让 Worker 在最新 main 上 rebase 后开新一轮",
    clean_checkout: "清理工作区后再试",
    human_review: "需要人工评审（受保护路径 / 自审）",
    none: "这一单不能再集成（状态不允许）"
  };
  var u05 = {
    id: "", detail: null, diff: null, mode: "delta", round: 1, diffMode: "delta",
    bots: {}, botsLoaded: false, workstream: null, worktree: null, audit: [],
    outcome: null, reply: null, token: 0, diffToken: 0, busy: false, active: false
  };

  function u05El(id) { return document.getElementById(id); }
  function u05PullStateOf(submission) {
    return U05_PULL_STATE[String((submission || {}).state || "")] || "已完成";
  }
  function u05Set(id, hidden) {
    var node = u05El(id);
    if (node) { node.hidden = hidden === true; }
  }
  function u05Text(id, text) {
    var node = u05El(id);
    if (node) { node.textContent = text === undefined || text === null ? "" : String(text); }
  }
  function u05Short(sha) {
    var text = String(sha || "");
    return text ? text.slice(0, 7) : "—";
  }

  function u05PageState(state) {
    var node = u05El("pg-submission");
    if (node) { node.dataset.state = state; }
    u05Set("sub-skel", state !== "loading");
    u05Set("sub-empty", state !== "empty");
    u05Set("sub-layout", state !== "ready");
  }

  function u05BotsMap() {
    if (!u05.detail) { return {}; }
    return u05.bots || {};
  }
  function u05BotName(id) {
    var key = String(id || "");
    if (!key) { return ""; }
    var bot = u05.bots[key];
    return bot && bot.name ? String(bot.name) : key.slice(0, 10);
  }
  function u05BotColor(id) {
    var bot = u05.bots[String(id || "")];
    return bot && bot.color ? String(bot.color) : "#6A6BF5";
  }
  function u05WorkerId() {
    return u05.detail && u05.detail.submission ? String(u05.detail.submission.botId || "") : "";
  }
  function u05CurrentRound() {
    var rounds = u05.detail && Array.isArray(u05.detail.rounds) ? u05.detail.rounds : [];
    var best = 0;
    for (var i = 0; i < rounds.length; i++) {
      best = Math.max(best, u04Number(rounds[i].roundNo));
    }
    return best || 1;
  }
  function u05RoundRecord(no) {
    var rounds = u05.detail && Array.isArray(u05.detail.rounds) ? u05.detail.rounds : [];
    for (var i = 0; i < rounds.length; i++) {
      if (u04Number(rounds[i].roundNo) === u04Number(no)) { return rounds[i]; }
    }
    return null;
  }
  function u05OpenRound() {
    var record = u05RoundRecord(u05CurrentRound());
    return record && String(record.state || "") === "open" ? record : null;
  }
  function u05Comments() {
    var detail = u05.detail || {};
    var groups = Array.isArray(detail.comments) ? detail.comments : [];
    var out = [];
    for (var i = 0; i < groups.length; i++) {
      var rows = groups[i] && Array.isArray(groups[i].comments) ? groups[i].comments : [];
      for (var k = 0; k < rows.length; k++) {
        out.push({ roundNo: u04Number(groups[i].roundNo), comment: rows[k] });
      }
    }
    return out;
  }
  function u05IsReply(comment) {
    return /^回复/.test(String(comment && comment.body || ""));
  }

  // ---- 写动作的公共入口：一个动作期间所有按钮都禁用，避免两次点击两个帧 --------------
  function u05Busy(on) {
    u05.busy = on === true;
    u05RenderDecisions();
  }
  function u05ShowError(code) {
    var node = u05El("sub-error");
    if (!node) { return; }
    node.textContent = "";
    var span = document.createElement("span");
    span.textContent = "读取失败：" + errorText(String(code || "INTERNAL"));
    node.appendChild(span);
    var again = document.createElement("button");
    again.type = "button";
    again.textContent = "重试";
    again.addEventListener("click", function () { u05Load(); });
    node.appendChild(again);
    node.hidden = false;
  }
  function u05ClearError() {
    var node = u05El("sub-error");
    if (node) { node.hidden = true; node.textContent = ""; }
  }
  function u05Hint(text) { u05Text("sub-comment-hint", text || ""); }
  function u05Reason(text) {
    var node = u05El("sub-decide-reason");
    if (!node) { return; }
    node.textContent = text || "";
    node.hidden = !text;
  }

  // ---- 读：get 是主帧，其余四帧是它的补充（任何一个失败都不毁掉整页）-----------------
  function u05LoadBots(done) {
    if (!selectedRepoId) { if (done) { done(); } return; }
    if (u05.botsLoaded) { if (done) { done(); } return; }
    var token = u05.token;
    request("bot.list", { repoId: selectedRepoId }, function (err, rows) {
      if (token !== u05.token) { return; }
      u05.bots = {};
      if (!err && Array.isArray(rows)) {
        for (var i = 0; i < rows.length; i++) {
          var row = rows[i] || {};
          u05.bots[String(row.botId || "")] = {
            name: String(row.name || ""), color: String(row.color || ""),
            permission: String(row.permission || ""), deleted: Boolean(row.deletedAt)
          };
        }
      }
      u05.botsLoaded = !err;
      if (done) { done(); }
    });
  }

  function u05Load() {
    if (!u05.id) { u05PageState("empty"); return; }
    var token = ++u05.token;
    u05PageState("loading");
    u05ClearError();
    // 注意：这里**不**清集成结论块。写动作之后的重读（u05Reload）必须保留刚拿到的
    // 拒绝/成功结论；清它会让「拒绝被渲染」在下一页刷新里消失，看起来像什么都没发生。
    u05.reply = null;
    u05RenderReplyCtx();
    request("submission.get", { submissionId: u05.id }, function (err, data) {
      if (token !== u05.token) { return; }
      if (err) {
        u05.detail = null;
        u05PageState("idle");
        u05ShowError(err);
        return;
      }
      u05.detail = data || null;
      u05.round = u05CurrentRound();
      u05LoadBots(function () {
        if (token !== u05.token) { return; }
        u05RenderHead();
        u05RenderMeta();
        u05RenderPolicy();
        u05RenderThread();
        u05RenderChecks();
        u05RenderDecisions();
        u05PageState("ready");
        u05LoadDiff();
        u05LoadWorkstream(token);
        u05LoadWorktree(token);
        u05LoadAudit(token);
      });
    });
  }

  function u05Reload() {
    var keptReply = u05.reply;
    u05Load();
    u05.reply = keptReply;   // 写动作后的重读不该把正在写的回复上下文弄丢
    u05RenderReplyCtx();
    u05LoadPullsQuiet();
  }

  // PR 列表的计数属于同一个仓库：评审改了状态，列表与 tab 计数要跟着变（U05-S13）。
  function u05LoadPullsQuiet() {
    if (typeof u04LoadPulls === "function" && selectedRepoId) { u04LoadPulls(); }
  }

  function u05LoadWorkstream(token) {
    var detail = u05.detail;
    if (!detail || !detail.submission || !detail.submission.workstreamId) { return; }
    request("workstream.get", { workstreamId: detail.submission.workstreamId },
      function (err, data) {
        if (token !== u05.token) { return; }
        u05.workstream = err ? null : (data || null);
        u05RenderMeta();
      });
  }

  function u05LoadWorktree(token) {
    var detail = u05.detail;
    if (!detail || !detail.submission || !selectedRepoId) { return; }
    request("worktree.get", { repoId: selectedRepoId, botId: detail.submission.botId },
      function (err, data) {
        if (token !== u05.token) { return; }
        u05.worktree = err ? null : (data || null);
        u05RenderChecks();
      });
  }

  function u05LoadAudit(token) {
    var detail = u05.detail;
    if (!detail || !detail.submission || !detail.submission.botId) { return; }
    request("audit.list", { botId: String(detail.submission.botId) }, function (err, rows) {
      if (token !== u05.token) { return; }
      u05.audit = !err && Array.isArray(rows) ? rows : [];
      u05RenderAudit();
    });
  }

  function u05LoadDiff() {
    if (!u05.id) { return; }
    var token = ++u05.diffToken;
    var mode = u05.mode;
    var params = { submissionId: u05.id };
    if (mode === "delta") { params.roundNo = u05.round; }
    request("submission.diff", params, function (err, data) {
      if (token !== u05.diffToken) { return; }
      if (err) {
        u05.diff = null;
        u05.diffMode = mode;
        u05RenderDiff();
        var box = u05El("sub-diff");
        if (box) {
          box.textContent = "";
          var line = document.createElement("div");
          line.className = "l more";
          line.textContent = "读取差异失败：" + errorText(err);
          box.appendChild(line);
        }
        return;
      }
      u05.diff = data || null;
      u05.diffMode = mode;
      u05RenderDiff();
    });
  }

  // ---- 渲染：head / meta / policy ------------------------------------------
  function u05RenderHead() {
    var detail = u05.detail || {};
    var sub = detail.submission || {};
    var state = String(sub.state || "");
    var label = u05El("sub-state");
    if (label) {
      label.textContent = U05_STATE_LABEL[state] || state || "—";
      label.className = "lbl " + (U05_STATE_CLASS[state] || "neutral");
    }
    u05Text("sub-title", String(sub.title || "（无标题）"));
    // `#12` 的形态：短、稳定、可对照；不把整串 ULID 塞进标题。
    u05Text("sub-no", "#" + String(sub.submissionId || "").replace(/^sub_/i, "").slice(0, 6));
    if (u05El("sub-no")) { u05El("sub-no").title = String(sub.submissionId || ""); }
  }

  function u05RenderMeta() {
    var detail = u05.detail || {};
    var sub = detail.submission || {};
    var name = u05BotName(sub.botId) || "Bot";
    u05Text("sub-author", name);
    var av = u05El("sub-av");
    if (av) {
      av.textContent = u04Initial(name);
      av.style.background = u05BotColor(sub.botId);
    }
    var branch = u05.workstream && u05.workstream.branch ? String(u05.workstream.branch) : "";
    u05Text("sub-branch", branch || "（分支未知：workstream 未读到）");
    var repo = u04Repo || {};
    u05Text("sub-base", String(repo.defaultBranch || "main"));
    u05Text("sub-round", String(u05CurrentRound()));
    var botLink = u05El("sub-botpage");
    if (botLink) { botLink.textContent = "打开 " + name + " 的 Bot 页"; }
  }

  function u05ProtectedPaths() {
    var detail = u05.detail || {};
    if (u05.outcome && Array.isArray(u05.outcome.matchedPaths) && u05.outcome.matchedPaths.length) {
      return u05.outcome.matchedPaths.join("、");
    }
    var gates = (detail.policy && Array.isArray(detail.policy.gates)) ? detail.policy.gates : [];
    for (var i = 0; i < gates.length; i++) {
      if (String(gates[i].name || "") === "protected_paths" && gates[i].ok !== true) {
        return String(gates[i].detail || "（有）");
      }
    }
    return "";
  }

  function u05PolicyVerdict() {
    var detail = u05.detail || {};
    var sub = detail.submission || {};
    var rounds = Array.isArray(detail.rounds) ? detail.rounds : [];
    var decided = null;
    for (var i = 0; i < rounds.length; i++) {
      if (rounds[i].decision) { decided = rounds[i]; }
    }
    var reviewer = detail.policy ? String(detail.policy.reviewerBotId || "") : "";
    var actor = reviewer ? u05BotName(reviewer) : "主 Bot";
    if (decided) {
      return (reviewer ? "主 Bot " : "") + "<b>" + actor + "</b> 已评审：<b>"
        + (U05_DECISION_TEXT[String(decided.decision)] || String(decided.decision)) + "</b>";
    }
    if (!reviewer) { return "没有主 Bot 持有评审：人的决定直接生效"; }
    return "主 Bot <b>" + actor + "</b> 等待评审";
  }

  function u05NextActor() {
    var detail = u05.detail || {};
    var sub = detail.submission || {};
    var state = String(sub.state || "");
    var policy = detail.policy || {};
    if (state === "open") { return "你点「开始评审」"; }
    if (state === "in_review") { return "你点「通过评审」或「要求修改」"; }
    if (state === "changes_requested") { return "Worker 修改后开新一轮"; }
    if (state === "accepted") {
      if (String(policy.effective || "") === "auto" && policy.autoAllowed === true) {
        return "主 Bot 自动集成";
      }
      return "你点「集成到 main」";
    }
    if (state === "merged") { return "无（已集成）"; }
    if (state === "rejected") { return "无（已拒绝）"; }
    if (state === "abandoned") { return "无（已放弃）"; }
    return "—";
  }

  function u05RenderPolicy() {
    var detail = u05.detail || {};
    var repo = u04Repo || {};
    var policy = detail.policy || {};
    var mode = String(policy.effective || repo.reviewPolicy || "—");
    u05Text("sub-policy-mode", mode);
    u05Text("sub-policy-name", String(policy.configured || repo.reviewPolicy || mode));
    var verdict = u05El("sub-policy-verdict");
    if (verdict) {
      verdict.textContent = "";
      // verdict 里的粗体由页面自己建：不把服务端文本拼成标记再解析。
      var raw = u05PolicyVerdict();
      var parts = raw.split(/<b>|<\\/b>/);
      for (var i = 0; i < parts.length; i++) {
        if (!parts[i]) { continue; }
        if (i % 2 === 1) {
          var b = document.createElement("b");
          b.textContent = parts[i];
          verdict.appendChild(b);
        } else {
          verdict.appendChild(document.createTextNode(parts[i]));
        }
      }
    }
    u05Text("sub-policy-next", u05NextActor());
    var protectedText = u05ProtectedPaths();
    u05Text("sub-policy-protected", protectedText || "无");
    if (u05El("sub-policy-protected")) {
      u05El("sub-policy-protected").style.color = protectedText ? "var(--warn)" : "";
    }
  }

  // ---- 渲染：diff ----------------------------------------------------------
  function u05DiffLineClass(text) {
    if (text.indexOf("@@") === 0) { return "h"; }
    if (text.indexOf("diff --git ") === 0 || text.indexOf("index ") === 0
        || text.indexOf("--- ") === 0 || text.indexOf("+++ ") === 0
        || text.indexOf("new file mode") === 0 || text.indexOf("deleted file mode") === 0
        || text.indexOf("similarity index") === 0 || text.indexOf("rename from") === 0
        || text.indexOf("rename to") === 0) { return "meta"; }
    if (text.indexOf("Binary files") === 0 || text.indexOf("GIT binary patch") === 0) {
      return "meta bin";
    }
    if (text.charAt(0) === "+") { return "add"; }
    if (text.charAt(0) === "-") { return "del"; }
    return "";
  }

  function u05RenderDiff() {
    var box = u05El("sub-diff");
    var detail = u05.detail || {};
    var round = u05RoundRecord(u05.round);
    var data = u05.diff || {};
    var mode = u05.diffMode;
    var full = mode === "full";
    u05Text("sub-diff-title", full ? "全量改动" : ("第 " + u05.round + " 轮改动"));
    var stat = data.stat || null;
    var sub = full ? "base..head" : "相对上次评审的增量";
    if (stat) { sub += " · +" + u04Number(stat.insertions) + " −" + u04Number(stat.deletions); }
    u05Text("sub-diff-sub", sub);
    var buttons = document.querySelectorAll("#sub-diff-switch [data-diff-mode]");
    for (var b = 0; b < buttons.length; b++) {
      var on = buttons[b].dataset.diffMode === mode;
      buttons[b].classList.toggle("on", on);
      buttons[b].setAttribute("aria-pressed", on ? "true" : "false");
    }
    if (!box) { return; }
    box.textContent = "";
    var note = u05El("sub-diff-note");
    var notes = [];
    if (!full && u04Number(u05.round) === 1) {
      notes.push("第 1 轮没有上次评审：增量就是全量（base..head），"
        + "这是 V04 的语义，不是两个视图。");
    }
    if (data.truncated === true) {
      notes.push("补丁被内核按 payload 上限截断（truncated:true）；完整补丁请让 Worker 导出。");
    }
    if (data.available === false) {
      var miss = document.createElement("div");
      miss.className = "l more";
      miss.textContent = "这个差异读不到：" + String(data.reason || "git 没有给出原因");
      box.appendChild(miss);
      if (note) { note.textContent = notes.join(" "); note.hidden = notes.length === 0; }
      return;
    }
    var patch = typeof data.patch === "string" ? data.patch : "";
    if (!patch) {
      var none = document.createElement("div");
      none.className = "l more";
      none.textContent = (full ? "这个提交" : "这一轮") + "没有文本差异（空补丁）。";
      box.appendChild(none);
    } else {
      var lines = patch.split("\\n");
      var cap = Math.min(lines.length, U05_DIFF_LINE_CAP);
      for (var i = 0; i < cap; i++) {
        var text = lines[i];
        var line = document.createElement("div");
        line.className = "l " + u05DiffLineClass(text);
        line.textContent = text;
        box.appendChild(line);
      }
      if (lines.length > cap) {
        notes.push("只显示前 " + cap + " 行（共 " + lines.length + " 行）。");
        var more = document.createElement("div");
        more.className = "l more";
        more.textContent = "已截断：共 " + lines.length + " 行，这里显示前 " + cap + " 行。";
        box.appendChild(more);
      }
    }
    if (note) { note.textContent = notes.join(" "); note.hidden = notes.length === 0; }
    if (round && !full) { u05Text("sub-diff-title", "第 " + round.roundNo + " 轮改动"); }
  }

  // ---- 渲染：评审线程 ------------------------------------------------------
  function u05Inline(host, text) {
    var raw = String(text === undefined || text === null ? "" : text);
    var parts = raw.split("`");
    for (var i = 0; i < parts.length; i++) {
      if (!parts[i]) { continue; }
      if (i % 2 === 1) {
        var code = document.createElement("code");
        code.textContent = parts[i];
        host.appendChild(code);
      } else {
        host.appendChild(document.createTextNode(parts[i]));
      }
    }
  }

  function u05CommentNode(comment, roundRecord, roundNo) {
    var body = String(comment.body || "");
    var reply = u05IsReply(comment);
    var node = document.createElement("div");
    node.className = "rv-c" + (reply ? " reply" : "");
    var kind = String(comment.authorKind || "");
    var botId = String(comment.botId || "");
    var author = kind === "user" ? "你" : (botId ? u05BotName(botId) : "系统");
    var role = kind === "user" ? "人" : (kind === "system" ? "系统"
      : (botId && botId === u05WorkerId() ? "Worker Bot" : "主 Bot"));
    var av = document.createElement("span");
    av.className = "rv-av" + (reply ? " sm" : "");
    av.style.setProperty("--av", kind === "user" ? "#3EC5A8" : u05BotColor(botId));
    av.setAttribute("aria-hidden", "true");
    var e1 = document.createElement("i"); e1.className = "e";
    var e2 = document.createElement("i"); e2.className = "e";
    av.appendChild(e1);
    av.appendChild(e2);
    var wrap = document.createElement("div");
    wrap.className = "rv-body";
    var meta = document.createElement("div");
    meta.className = "rv-meta";
    var who = document.createElement("b");
    who.textContent = author;
    meta.appendChild(who);
    var pill = document.createElement("span");
    pill.className = "rv-role";
    pill.textContent = role;
    meta.appendChild(pill);
    if (comment.path) {
      var anchor = document.createElement("span");
      anchor.className = "rv-anchor";
      anchor.textContent = String(comment.path) + (comment.line ? ":" + comment.line : "");
      // 锚点属于**轮次记录的 sha**（不可变）：分支后来被 force-push 也不会悄悄改锚。
      anchor.title = roundRecord
        ? "第 " + roundNo + " 轮 · " + String(roundRecord.headSha || "").slice(0, 12)
        : "第 " + roundNo + " 轮";
      meta.appendChild(anchor);
    }
    wrap.appendChild(meta);
    var text = document.createElement("div");
    text.className = "rv-text";
    u05Inline(text, body);
    wrap.appendChild(text);
    var acts = document.createElement("div");
    acts.className = "rv-act";
    var replyBtn = document.createElement("button");
    replyBtn.type = "button";
    replyBtn.textContent = "回复";
    replyBtn.disabled = !u05OpenRound();
    replyBtn.title = u05OpenRound() ? "" : "这一轮已结束：等 Worker 开新一轮再评论";
    replyBtn.addEventListener("click", function () {
      u05.reply = {
        roundNo: roundNo, path: comment.path ? String(comment.path) : "",
        line: comment.line || null, author: author
      };
      u05RenderReplyCtx();
      var box = u05El("sub-comment");
      if (box) { box.focus(); }
    });
    acts.appendChild(replyBtn);
    var diffBtn = document.createElement("button");
    diffBtn.type = "button";
    diffBtn.textContent = "查看增量";
    diffBtn.title = "把上方差异切到第 " + roundNo + " 轮的增量";
    diffBtn.addEventListener("click", function () {
      u05.round = roundNo;
      u05.mode = "delta";
      u05RenderThread();
      u05LoadDiff();
      var box2 = u05El("sub-diff-box");
      if (box2) { box2.scrollIntoView({ block: "nearest" }); }
    });
    acts.appendChild(diffBtn);
    wrap.appendChild(acts);
    node.appendChild(av);
    node.appendChild(wrap);
    return node;
  }

  function u05RenderReplyCtx() {
    var node = u05El("sub-reply-ctx");
    var cancel = u05El("sub-reply-cancel");
    if (!node) { return; }
    node.textContent = "";
    var reply = u05.reply;
    if (!reply) {
      node.hidden = true;
      if (cancel) { cancel.hidden = true; }
      return;
    }
    node.hidden = false;
    if (cancel) { cancel.hidden = false; }
    var who = document.createElement("span");
    who.className = "who";
    who.textContent = "回复 " + String(reply.author || "");
    node.appendChild(who);
    node.appendChild(document.createTextNode(" · 第 " + reply.roundNo + " 轮"));
    if (reply.path) {
      var anchor = document.createElement("span");
      anchor.className = "rv-anchor";
      anchor.textContent = reply.path + (reply.line ? ":" + reply.line : "");
      node.appendChild(anchor);
    }
  }

  function u05RenderThread() {
    var host = u05El("sub-rounds");
    var detail = u05.detail || {};
    var rounds = Array.isArray(detail.rounds) ? detail.rounds : [];
    var groups = Array.isArray(detail.comments) ? detail.comments : [];
    var byRound = {};
    for (var g = 0; g < groups.length; g++) {
      byRound[String(u04Number(groups[g].roundNo))] =
        Array.isArray(groups[g].comments) ? groups[g].comments : [];
    }
    var total = 0;
    var replies = 0;
    var anyComment = false;
    if (host) { host.textContent = ""; }
    for (var i = 0; i < rounds.length; i++) {
      var record = rounds[i];
      var roundNo = u04Number(record.roundNo);
      var node = document.createElement("div");
      node.className = "rv-round";
      node.dataset.round = String(roundNo);
      var head = document.createElement("div");
      head.className = "rv-round-h";
      var rn = document.createElement("span");
      rn.className = "rn";
      rn.textContent = "第 " + roundNo + " 轮";
      head.appendChild(rn);
      var tag = document.createElement("span");
      var decision = record.decision ? String(record.decision) : "";
      if (decision === "accepted") { tag.className = "rv-tag ok"; tag.textContent = "通过"; }
      else if (decision === "changes_requested") { tag.className = "rv-tag req";
        tag.textContent = "要求修改"; }
      else if (decision === "rejected") { tag.className = "rv-tag no"; tag.textContent = "拒绝"; }
      else if (String(record.state || "") === "open") { tag.className = "rv-tag neutral";
        tag.textContent = "评审中"; }
      else { tag.className = "rv-tag neutral"; tag.textContent = String(record.state || "—"); }
      head.appendChild(tag);
      var time = document.createElement("span");
      time.className = "rv-time";
      var reviewer = record.reviewerBotId ? u05BotName(record.reviewerBotId) : "";
      time.textContent = (reviewer ? reviewer + " · " : "")
        + u04Relative(record.finishedAt || record.startedAt)
        + (roundNo === u05.round ? " · 上方差异是这一轮" : "");
      head.appendChild(time);
      node.appendChild(head);
      var rows = byRound[String(roundNo)] || [];
      for (var k = 0; k < rows.length; k++) {
        total += 1;
        anyComment = true;
        if (u05IsReply(rows[k])) { replies += 1; }
        node.appendChild(u05CommentNode(rows[k], record, roundNo));
      }
      if (host) { host.appendChild(node); }
    }
    if (host && !anyComment) {
      var empty = document.createElement("p");
      empty.className = "rv-empty";
      empty.textContent = "还没有评论";
      host.appendChild(empty);
    }
    var top = total - replies;
    u05Text("sub-thread-count", rounds.length + " 轮 · " + Math.max(0, top) + " 条评论 · "
      + replies + " 条回复");
    // 轮次上限：到 10 轮且已被驳回时说清楚原因（doc 19 §3 的 ROUNDS_EXCEEDED）。
    var capReached = rounds.length >= U05_ROUND_CAP
      && String((detail.submission || {}).state || "") === "rejected";
    if (capReached && host) {
      var cap = document.createElement("p");
      cap.className = "rv-empty";
      cap.textContent = "已达到 " + U05_ROUND_CAP + " 轮上限（ROUNDS_EXCEEDED）："
        + "这一单被驳回，不能再开新一轮。";
      host.appendChild(cap);
    }
    var composer = u05El("sub-composer");
    if (composer) { composer.hidden = false; }
    var open = u05OpenRound();
    var inp = u05El("sub-comment");
    var send = u05El("sub-comment-send");
    if (inp) { inp.disabled = !open; }
    if (send) { send.disabled = !open; }
    u05Hint(open ? "" : "这一轮已结束：评论发不出去（等 Worker 开新一轮）");
  }

  // ---- 渲染：检查 / 审计 ---------------------------------------------------
  function u05RenderChecks() {
    var detail = u05.detail || {};
    var repo = u04Repo || {};
    var sub = detail.submission || {};
    // CI：这个内核没有 CI 生产者，所以「—」+ 缺帧说明，绝不写 success（规格 §4 偏差 5）。
    var ci = u05El("sub-check-ci");
    if (ci) {
      ci.textContent = "—";
      ci.className = "no";
      ci.title = "没有 CI 状态帧：这个内核不生产 CI 结果，所以不显示 success";
    }
    var protectedText = u05ProtectedPaths();
    var prot = u05El("sub-check-protected");
    if (prot) {
      prot.textContent = protectedText || "无";
      prot.className = protectedText ? "no" : "ok";
    }
    var ws = u05El("sub-check-worktree");
    if (ws) {
      var tree = u05.worktree;
      if (!tree || String(tree.state || "") === "absent") {
        ws.textContent = "—（无工作区行）";
        ws.className = "no";
        ws.title = "worktree.get 没有这个 Bot 在这一仓库的行";
      } else if (tree.dirty === true || String(tree.state || "") === "dirty") {
        ws.textContent = "dirty";
        ws.className = "no";
        ws.title = "工作区有未提交的字节：集成会先被 CHECKOUT_DIRTY 拦住";
      } else {
        ws.textContent = String(tree.state || "ready");
        ws.className = "ok";
        ws.title = "";
      }
    }
    var base = u05El("sub-check-base");
    if (base) {
      base.textContent = String(repo.defaultBranch || "main") + " @ "
        + u05Short(sub.baseSha);
      base.title = String(sub.baseSha || "");
    }
    var integ = detail.integration;
    if (integ && integ.integrationSha && base) {
      base.textContent += " · 已集成 " + u05Short(integ.integrationSha);
      base.title = String(integ.integrationSha || "");
    }
  }

  function u05RenderAudit() {
    var host = u05El("sub-audit");
    if (!host) { return; }
    host.textContent = "";
    var rows = u05.audit.slice(0);
    rows.sort(function (a, b) { return u04Number(b.at) - u04Number(a.at); });
    var shown = 0;
    for (var i = 0; i < rows.length && shown < 3; i++) {
      var row = rows[i] || {};
      var line = document.createElement("div");
      line.className = "audit-row";
      var action = document.createElement("span");
      action.className = "a";
      // 审计行是落盘数据：绝对路径 / 凭据形态按 U04 的口径先脱敏再上屏。
      action.textContent = u04Redact(String(row.action || ""));
      var resource = document.createElement("span");
      resource.textContent = u04Redact(String(row.resource || ""));
      var effect = document.createElement("span");
      effect.className = "w" + (String(row.effect || "") === "DENY" ? " deny" : "");
      effect.textContent = String(row.effect || "");
      line.appendChild(action);
      line.appendChild(resource);
      line.appendChild(effect);
      host.appendChild(line);
      shown += 1;
    }
    if (!rows.length) {
      var none = document.createElement("p");
      none.className = "audit-sentence";
      none.textContent = "这个提交方的 Bot 还没有审计行（audit.list 返回空）。";
      host.appendChild(none);
    }
  }

  // ---- 渲染：决策侧栏（禁用必带原因）--------------------------------------
  function u05IntegrateReason() {
    var detail = u05.detail;
    if (!detail) { return "提交还没读到"; }
    if (u05.busy) { return "正在发送上一帧…"; }
    var sub = detail.submission || {};
    var state = String(sub.state || "");
    if (state === "merged") {
      var sha = detail.integration && detail.integration.integrationSha
        ? u05Short(detail.integration.integrationSha) : "已记录";
      return "已集成（" + sha + "）：没有第二次可点的集成";
    }
    if (state === "rejected") { return "已拒绝：不能再集成"; }
    if (state === "abandoned") { return "已放弃：不能再集成"; }
    if (state !== "accepted") {
      return "提交还不是 accepted（当前 " + (U05_STATE_LABEL[state] || state)
        + "）：先通过评审";
    }
    var policy = detail.policy || {};
    if (String(policy.effective || "") === "auto" && policy.autoAllowed === true) {
      return "策略 auto：主 Bot 自动集成，人不需要点（main 永不重写）";
    }
    return "";
  }

  function u05CanReview() {
    var detail = u05.detail;
    if (!detail) { return false; }
    var state = String((detail.submission || {}).state || "");
    return state === "open" || state === "in_review";
  }
  function u05HasComments() {
    return u05Comments().length > 0;
  }

  function u05RenderDecisions() {
    var detail = u05.detail;
    var stateLabel = detail ? String((detail.submission || {}).state || "") : "";
    var start = u05El("sub-start");
    var accept = u05El("sub-accept");
    var changes = u05El("sub-changes");
    var reject = u05El("sub-reject");
    var integrate = u05El("sub-integrate");
    var note = u05El("sub-decide-note");
    var review = u05CanReview() && !u05.busy;
    if (start) {
      start.hidden = stateLabel !== "open";
      start.disabled = !review;
      start.title = review ? "" : "只有待审（open）的提交需要开始评审";
    }
    if (accept) { accept.disabled = !review; accept.title = review ? "" : "现在不能决定"; }
    var noteNeeded = !u05HasComments();
    if (changes) {
      changes.disabled = !review;
      changes.title = review ? "" : "现在不能决定";
    }
    if (reject) { reject.disabled = !review; reject.title = review ? "" : "现在不能决定"; }
    if (note) {
      note.disabled = !review;
      note.placeholder = noteNeeded
        ? "决定说明（还没有评论：要求修改 / 拒绝必须写在这里）" : "决定说明（可选）";
    }
    var reason = u05IntegrateReason();
    if (integrate) {
      integrate.disabled = reason !== "";
      integrate.title = reason;
    }
    // S18 §4：禁用不能只是灰掉，原因必须同屏。集成按钮的原因就是这里的唯一来源。
    u05Reason(reason);
  }

  function u05ClearOutcome() {
    u05.outcome = null;
    var node = u05El("sub-refusal");
    if (node) { node.hidden = true; node.textContent = ""; node.className = "refusal"; }
  }

  // 集成结果：成功 = 绿色结论 + sha；拒绝 = 逐条 blocker + nextStep（**不是**通用错误 toast）。
  function u05RenderOutcome(outcome) {
    var node = u05El("sub-refusal");
    if (!node || !outcome) { return; }
    node.textContent = "";
    node.hidden = false;
    node.className = "refusal" + (outcome.integrated === true ? " ok" : "");
    var head = document.createElement("div");
    head.className = "rh";
    if (outcome.integrated === true) {
      head.textContent = "已集成到 main · " + String(outcome.integrationSha || "").slice(0, 12);
      node.appendChild(head);
      var detail = document.createElement("div");
      detail.textContent = "main " + u05Short(outcome.mainBefore) + " → "
        + u05Short(outcome.mainAfter);
      node.appendChild(detail);
      return;
    }
    head.textContent = "集成被拒绝（" + String(outcome.refusalCode || "INTEGRATION_BLOCKED") + "）";
    node.appendChild(head);
    var list = document.createElement("ul");
    var blockers = Array.isArray(outcome.blockers) ? outcome.blockers : [];
    for (var i = 0; i < blockers.length; i++) {
      var item = document.createElement("li");
      var code = document.createElement("code");
      code.textContent = String(blockers[i].code || "");
      item.appendChild(code);
      item.appendChild(document.createTextNode("："
        + String(blockers[i].detail || "")));
      list.appendChild(item);
    }
    if (blockers.length) { node.appendChild(list); }
    var matched = Array.isArray(outcome.matchedPaths) ? outcome.matchedPaths : [];
    if (matched.length) {
      var paths = document.createElement("div");
      paths.textContent = "命中的受保护路径：" + matched.join("、");
      node.appendChild(paths);
    }
    var next = document.createElement("div");
    next.className = "next";
    var step = String(outcome.nextStep || "none");
    next.textContent = "下一步：" + (U05_NEXT_STEP[step] || step);
    node.appendChild(next);
  }

  // ---- 动作 ----------------------------------------------------------------
  function u05ActionError(code, fallback) {
    u05Hint(fallback + "（" + errorText(code) + "）");
  }

  function u05Start() {
    if (!u05.id || !u05CanReview() || u05.busy) { return; }
    u05Busy(true);
    request("review.start", { submissionId: u05.id }, function (err) {
      u05Busy(false);
      if (err) { u05ActionError(err, "开始评审失败"); return; }
      u05Reload();
    });
  }

  function u05SendComment() {
    if (!u05.id || u05.busy) { return; }
    var box = u05El("sub-comment");
    var text = box ? String(box.value || "").trim() : "";
    if (!text) { u05Hint("先写一条意见再提交"); return; }
    var open = u05OpenRound();
    if (!open) { u05Hint("这一轮已结束：等 Worker 开新一轮再评论"); return; }
    var reply = u05.reply;
    var body = text;
    if (reply) {
      body = "回复 " + String(reply.author || "") + "：" + text;
    }
    var params = {
      submissionId: u05.id, body: body, authorKind: "user",
      roundNo: reply ? reply.roundNo : u04Number(open.roundNo)
    };
    if (reply && reply.path) {
      params.path = reply.path;
      if (reply.line) { params.line = reply.line; }
    }
    u05Busy(true);
    request("review.comment", params, function (err) {
      u05Busy(false);
      if (err) { u05ActionError(err, "评论没有发出去"); return; }
      if (box) { box.value = ""; }
      u05.reply = null;
      u05RenderReplyCtx();
      u05Hint("");
      u05Reload();     // 服务端是唯一真相：重读 get，线程里才出现这条
    });
  }

  function u05Decide(decision) {
    if (!u05.id || !u05CanReview() || u05.busy) { return; }
    var note = u05El("sub-decide-note");
    var body = note ? String(note.value || "").trim() : "";
    if ((decision === "changes_requested" || decision === "rejected")
        && !body && !u05HasComments()) {
      u05Reason("要求修改 / 拒绝必须有说明：写一条评论，或在右侧填写决定说明");
      return;
    }
    u05Reason("");
    u05Busy(true);
    var params = { submissionId: u05.id, decision: decision, decidedBy: U05_ACTOR };
    if (body) { params.body = body; }
    request("review.decide", params, function (err) {
      u05Busy(false);
      if (err) {
        // WORKTREE_CONFLICT 是状态机拒绝（例如工作流已放弃），不是网络错误。
        u05Reason(err === "WORKTREE_CONFLICT"
          ? "服务端拒绝了这个决定：提交或工作流已经不在可评审状态"
          : "决定没有记下（" + errorText(err) + "）");
        return;
      }
      if (note) { note.value = ""; }
      u05Reload();
    });
  }

  function u05Integrate() {
    if (!u05.id || u05.busy) { return; }
    var reason = u05IntegrateReason();
    if (reason) { u05Reason(reason); return; }
    u05.IntegrateBusy = true;
    u05Busy(true);
    u05ClearOutcome();
    request("submission.integrate", { submissionId: u05.id, integratedBy: U05_ACTOR },
      function (err, data) {
        u05Busy(false);
        if (err) {
          // 硬失败（未知提交 / 仓库不可用 / git 缺失）才走错误块；策略拒绝是 ok 应答。
          u05Reason("集成没有执行（" + errorText(err) + "）");
          u05ShowError(err);
          return;
        }
        u05.outcome = data || null;
        u05RenderOutcome(u05.outcome);
        u05Reload();
      });
  }

  function u05SetMode(mode) {
    if (mode !== "delta" && mode !== "full") { return; }
    u05.mode = mode;
    u05LoadDiff();
  }

  // ---- 入口 ---------------------------------------------------------------
  function u05Open(id) {
    var want = String(id || "");
    if (!want) { return; }
    u05.id = want;
    u05.round = 1;
    u05.mode = "delta";
    u05.detail = null;
    u05.diff = null;
    u05.active = true;
    // `applyRepoTab` → `u04EnterPage("submission")` → `u05EnterPage()` 已经带着这个 id 读了；
    // 这里不再补一次（两次读只会让先回的那一份被 token 丢掉，白花一帧）。
    applyRepoTab("submission");
  }

  function u05EnterPage() {
    if (!u05.id) {
      u05PageState("empty");
      return;
    }
    u05.active = true;
    u05Load();
  }

  function u05Reset() {
    u05.token += 1;
    u05.diffToken += 1;
    u05.id = "";
    u05.detail = null;
    u05.diff = null;
    u05.workstream = null;
    u05.worktree = null;
    u05.audit = [];
    u05.bots = {};
    u05.botsLoaded = false;
    u05.outcome = null;
    u05.reply = null;
    u05.active = false;
    u05PageState("idle");
    u05ClearOutcome();
    u05ClearError();
  }

  function u05OpenBotPage() {
    if (!u05.detail) { return; }
    var botId = String((u05.detail.submission || {}).botId || "");
    var row = document.querySelector('#rail-bots-list .cbot[data-rail-bot-id="'
      + botId.replace(/"/g, "") + '"]');
    if (row) { row.click(); return; }
    toast("这个 Bot 不在左栏名册里（可能属于别的仓库）");
  }

  function u05OpenWorkspace() {
    var botId = String(((u05.detail || {}).submission || {}).botId || "");
    var row = document.querySelector('#rail-bots-list .cbot[data-rail-bot-id="'
      + botId.replace(/"/g, "") + '"]');
    if (!row) { toast("这个 Bot 不在左栏名册里，工作区面板打不开"); return; }
    row.click();
    var tab = document.querySelector('#bot-tabs [data-rtab="ws"]');
    if (tab) { tab.click(); }
    var pane = document.getElementById("rp-ws");
    if (pane) { pane.scrollIntoView({ block: "nearest" }); }
  }

  (function wireSubmission() {
    var back = u05El("sub-back");
    if (back) {
      back.addEventListener("click", function () { applyRepoTab("pulls"); });
    }
    var switcher = u05El("sub-diff-switch");
    if (switcher) {
      switcher.addEventListener("click", function (ev) {
        var btn = ev.target && ev.target.closest ? ev.target.closest("[data-diff-mode]") : null;
        if (!btn) { return; }
        u05SetMode(btn.dataset.diffMode);
      });
    }
    var send = u05El("sub-comment-send");
    if (send) { send.addEventListener("click", u05SendComment); }
    var cancel = u05El("sub-reply-cancel");
    if (cancel) {
      cancel.addEventListener("click", function () {
        u05.reply = null;
        u05RenderReplyCtx();
      });
    }
    var start = u05El("sub-start");
    if (start) { start.addEventListener("click", u05Start); }
    var accept = u05El("sub-accept");
    if (accept) { accept.addEventListener("click", function () { u05Decide("accepted"); }); }
    var changes = u05El("sub-changes");
    if (changes) {
      changes.addEventListener("click", function () { u05Decide("changes_requested"); });
    }
    var reject = u05El("sub-reject");
    if (reject) { reject.addEventListener("click", function () { u05Decide("rejected"); }); }
    var integrate = u05El("sub-integrate");
    if (integrate) { integrate.addEventListener("click", u05Integrate); }
    var botLink = u05El("sub-botpage");
    if (botLink) {
      botLink.addEventListener("click", function (ev) { ev.preventDefault(); u05OpenBotPage(); });
      botLink.addEventListener("keydown", function (ev) {
        if (ev.key === "Enter" || ev.key === " ") { ev.preventDefault(); u05OpenBotPage(); }
      });
    }
    var wsLink = u05El("sub-workspace");
    if (wsLink) {
      wsLink.addEventListener("click", function (ev) { ev.preventDefault(); u05OpenWorkspace(); });
      wsLink.addEventListener("keydown", function (ev) {
        if (ev.key === "Enter" || ev.key === " ") { ev.preventDefault(); u05OpenWorkspace(); }
      });
    }
  }());

  // =========================================================================
  // U02 · 会话表面（规格 docs/design/issues/U02-chat.md）
  // -------------------------------------------------------------------------
  // 一个渲染器、三种表面（Bot / 群聊 / 仓库 Bots tab，规格 D1）：差别只在 surface 描述符。
  // 三条纪律：
  //   1. 数据只走帧：thread.list / thread.create / thread.messages / thread.read /
  //      thread.send / thread.interrupt / thread.subscribe / run.status / run.approve。
  //      DOM 是 `messages` 这个有序列表的**投影**（规格 D2），没有第二份真相。
  //   2. 流式只改一个 Text 节点（`node.data += delta`），不重排整条线程、不触发入场动画
  //      （规格 D5）。工具卡/审批卡出现后**原地更新**，不重建。
  //   3. 状态文案来自 run/session 状态，绝不从 Bot 名字推（Q22 / 规格 D7）。
  // =========================================================================
  var CHAT_JUMP_SLACK = 24;        // 距底部 24px 内算「贴着底」（规格 D5 第 3 条）
  var CHAT_PAGE = 100;             // thread.messages 的一页（caps: page ≤ 100）
  var CHAT_MAX_INPUT = 132;        // 输入框上限（≈5 行 × 21px + padding，规格 D4）
  var RUN_ACTIVE_STATES = { queued: true, running: true, waiting_approval: true };
  // 运行/会话状态 → 胶囊文案（规格 D7）。表外的值按「运行中」显示，绝不猜成空闲。
  var STATUS_TEXT = {
    running: "运行中", queued: "排队中", waiting_approval: "等待评审",
    // U18：群聊广播时同时有好几个回合，状态要说出"几个"而不是假装只有一个。
    running_many: "运行中",
    cancelled: "已停止", failed: "运行失败", idle: "空闲", interrupted: "已中断"
  };
  // run 的 `errorCode` 是 doc 16 §4 的 provider_* 命名空间，**不在** 07 §1.3 的帧错误码表里，
  // 所以它不能走 `ERROR_TEXT`（那会答「未登记的错误码」）。这张表只管 run 终态的展示。
  var RUN_ERROR_TEXT = {
    ADAPTER_UNAVAILABLE: "没有可用的模型提供方：检查设置里的 provider / model",
    provider_auth: "模型提供了错误的凭据",
    provider_rate_limit: "模型提供方限流，稍后再试",
    provider_context: "请求超出模型的上下文长度",
    provider_network: "模型提供方暂时不可用（网络）",
    provider_invalid: "模型提供方拒绝了这次请求",
    INTERNAL: "内核内部错误",
    INVALID_PARAMS: "请求参数不合法",
    RUN_BUSY: "这个 Bot 还有一回合在跑"
  };
  var TOOL_STATE_TEXT = {
    ok: "完成", error: "失败", denied: "已拒绝", running: "运行中",
    cancelled: "已取消", pending: "排队中"
  };
  // 工具名 → 图标（原型 P:554–556 的 ◷ / ✎ / ▶ 三种）
  function toolGlyph(name) {
    if (/^(fs\\.read|git\\.status|git\\.diff)$/.test(name)) { return "◷"; }
    if (/^(fs\\.write|fs\\.patch)$/.test(name)) { return "✎"; }
    if (name === "exec\\.run") { return "▶"; }
    return "•";
  }
  function toolLabel(name, input) {
    var arg = input && typeof input === "object" ? input : {};
    if (name === "fs.read" || name === "fs.write" || name === "fs.patch") {
      return String(arg.path || "");
    }
    if (name === "git.diff" || name === "git.status") { return String(arg.path || "工作区"); }
    if (name === "exec.run" && Array.isArray(arg.argv)) { return arg.argv.join(" "); }
    return "";
  }

  // ---- surface 描述符（规格 D1）。DOM 引用在这里集中一次，渲染器不再各自 getElementById ----
  function makeSurface(cfg) {
    return {
      key: cfg.key, kind: cfg.kind, targetId: cfg.targetId,
      thread: document.getElementById(cfg.thread),
      empty: document.getElementById(cfg.empty),
      emptyTitle: document.getElementById(cfg.emptyTitle),
      emptyBody: document.getElementById(cfg.emptyBody),
      jump: document.getElementById(cfg.jump),
      input: document.getElementById(cfg.input),
      send: document.getElementById(cfg.send),
      route: cfg.route ? document.getElementById(cfg.route) : null,
      status: cfg.status ? document.getElementById(cfg.status) : null,
      title: cfg.title ? document.getElementById(cfg.title) : null,
      placeholder: cfg.placeholder,
      mentionsEl: cfg.mentions ? document.getElementById(cfg.mentions) : null,
      pick: cfg.pick ? document.getElementById(cfg.pick) : null,
      tombstoneEl: cfg.tombstone ? document.getElementById(cfg.tombstone) : null,
      tombstone: false,        // U08-S06：这个会话的 Bot 已被删除（只读历史）
      messages: [],            // 已渲染的消息（按 seq）；工具卡/审批卡作为条目一起排
      entries: {},             // callId → 工具卡 DOM；approvalId → 审批卡 DOM
      threadId: null,
      lastSeq: 0,
      draft: "",
      running: false,
      runId: null,
      stopping: false,
      pinned: true,
      loading: false,
      historyLoaded: false,
      nodes: {},               // messageId → 消息 DOM（流式原地追加用）
      // ---- U03（规格 D2/D8/D9） ----
      mentions: [],            // 当前草稿的提及：{botId, name, at}（at = 输入框里的插入偏移）
      lastValue: "",           // 上一次的输入框内容（算 caret delta，D2 的 anchor 跟随）
      queued: [],              // 排队消息：{targetId, kind, text, mentions, body, state}
      failedRunId: null        // 失败回合的 runId（重试控件用，D9）
    };
  }
  var chatSurfaces = {
    bot: makeSurface({
      key: "bot", kind: "bot",
      thread: "bot-thread", empty: "bot-thread-empty", emptyTitle: "bot-empty-title",
      emptyBody: "bot-empty-body", jump: "bot-jump", input: "rkc-input", send: "rkc-send",
      status: "rkc-status", title: "rkc-name", placeholder: "给 {name} 发消息",
      mentions: "rkc-mentions", pick: "rkc-pick", tombstone: "rkc-tombstone"
    }),
    group: makeSurface({
      key: "group", kind: "group",
      thread: "grp-thread", empty: "grp-thread-empty", emptyTitle: "grp-empty-title",
      emptyBody: "grp-empty-body", jump: "grp-jump", input: "grp-input", send: "grp-send",
      route: "grp-route", placeholder: "给 {name} 发消息",
      mentions: "grp-mentions", pick: "grp-pick"
    }),
    repo: makeSurface({
      key: "repo", kind: "repo",
      thread: "rp-thread", empty: "rp-thread-empty", emptyTitle: "rp-empty-title",
      emptyBody: "rp-empty-body", jump: "rp-jump", input: "rp-input", send: "rp-send",
      route: "rp-route", title: "rp-title", placeholder: "给这个仓库的 Bot 发消息",
      mentions: "rp-mentions", pick: "rp-pick"
    })
  };
  var chatSurface = null;          // 当前表面（null = 没有选中任何会话）
  var chatIntended = null;         // 「用户想看哪个会话」：断连时也记住，重连后重放

  // ---- 线程解析（规格 D3）：先 thread.list，空则 thread.create ----
  function resolveThread(surface, done) {
    var params = { limit: 1 };
    params.kind = surface.kind;
    if (surface.kind === "bot") { params.botId = surface.targetId; }
    else if (surface.kind === "group") { params.groupId = surface.targetId; }
    else { params.repoId = surface.targetId; }
    request("thread.list", params, function (err, data) {
      if (err) { done(err, null); return; }
      var rows = Array.isArray(data) ? data : [];
      if (rows.length > 0 && rows[0] && rows[0].threadId) {
        done(null, String(rows[0].threadId));
        return;
      }
      // 还没有会话：**不**在建会话这一步就写库（第一条消息来的时候再建），
      // 但为了能订阅/读历史，这里建一个空的 bot/group/repo 线程是 D04 支持的（thread.create）。
      var create = { kind: surface.kind, title: null };
      create[surface.kind === "bot" ? "botId"
        : (surface.kind === "group" ? "groupId" : "repoId")] = surface.targetId;
      request("thread.create", create, function (createErr, created) {
        if (createErr) { done(createErr, null); return; }
        done(null, created && created.threadId ? String(created.threadId) : null);
      });
    });
  }

  // U08-S06：墓碑页。`deleted` 的 Bot 只能看历史：横幅说明原因，输入 / 发送 / 提及全部禁用，
  // 状态位改成「已删除」而不是一个它不可能有的回合状态。（doc 14 §5.3 的 delete 生命周期）
  var TOMBSTONE_TEXT = "这个 Bot 已删除：只能看历史，不能再派活。";
  var TOMBSTONE_INPUT = "这个 Bot 已删除，只能看历史";
  function paintTombstone(surface, bot) {
    var deleted = Boolean(bot && bot.deletedAt);
    // **每一页都要复位**：从墓碑页切回一个活着的 Bot 时，`surface.tombstone` 留着才是 bug。
    surface.tombstone = deleted;
    if (surface.tombstoneEl) {
      surface.tombstoneEl.textContent = deleted ? TOMBSTONE_TEXT : "";
      surface.tombstoneEl.hidden = !deleted;
      surface.tombstoneEl.dataset.botId = deleted ? String(bot.botId || "") : "";
    }
    if (!deleted) {
      if (surface.status) {
        surface.status.dataset.state = "idle";
        surface.status.textContent = "空闲";
        surface.status.title = "当前回合状态";
      }
      surface.input.title = "";
      // 只有 Bot 会话的 placeholder 带 `{name}`。群聊/仓库会话在 `openChat` 里已经按选中项
      // 填好；这里再填一遍会用「这个会话」把它盖掉（U02 的浏览器验收实测：S28 从此一直红）。
      if (surface.kind === "bot") {
        surface.input.placeholder = String(surface.placeholder || "")
          .replace("{name}", (bot && bot.name) || "这个会话");
      }
      return;
    }
    if (surface.status) {
      surface.status.dataset.state = "stopped";
      surface.status.textContent = "已删除";
      surface.status.title = TOMBSTONE_TEXT;
    }
    surface.input.placeholder = TOMBSTONE_INPUT;
    surface.input.title = TOMBSTONE_TEXT;
    closeMentionPicker(surface);
  }

  // 墓碑 Bot **不在名册里**（U08-S07 要求它不出现），所以「打开一个删掉的 Bot」只有两条路：
  // 正文作者行（历史里那条消息）或一个带 id 的入口。两条路都落到 `refreshTombstone`：先看缓存，
  // 再看名册，最后问一次 `bot.get`（D04 的 `bot.get` 有意**包含**墓碑行，doc 14 §5.3）。
  var tombstoneBots = {};      // botId → bot.get 载荷（含 deletedAt）
  var tombstonePending = {};
  function refreshTombstone(surface, botId) {
    var id = String(botId || "");
    if (!surface) { return; }
    var known = id ? (tombstoneBots[id] || botById(id)) : null;
    paintTombstone(surface, known);        // 先复位/上色；未知 id 再问一次
    if (!id || known) { return; }
    if (tombstonePending[id]) { return; }
    tombstonePending[id] = true;
    request("bot.get", { botId: id }, function (err, data) {
      delete tombstonePending[id];
      if (err || !data) { return; }
      tombstoneBots[id] = data;
      if (!data.deletedAt) { return; }
      if (surface.kind === "bot" && surface.targetId === id) {
        paintTombstone(surface, data);
        syncChatComposer(surface);
      }
      if (selection && selection.kind === "bot" && selection.id === id) { renderBotView(id); }
    });
  }

  // ---- 会话切换的唯一入口（rail 选择、断连重放都走这里） ----
  function openChat(kind, targetId, name) {
    chatIntended = { kind: kind, targetId: String(targetId || ""), name: String(name || "") };
    var surface = chatSurfaces[kind];
    if (!surface) { return; }
    chatSurface = surface;
    surface.targetId = String(targetId || "");
    surface.messages = [];
    surface.entries = {};
    surface.nodes = {};
    surface.threadId = null;
    publishThreadHook();
    surface.lastSeq = 0;
    surface.runId = null;
    surface.running = false;
    surface.stopping = false;
    surface.historyLoaded = false;
    surface.nodes = {};
    surface.lastDay = null;
    clearThread(surface);
    surface.empty.hidden = true;
    surface.jump.hidden = true;
    if (surface.title) { surface.title.textContent = name; }
    var ph = surface.placeholder.replace("{name}", name || "这个会话");
    surface.input.placeholder = ph;
    surface.input.value = surface.draft || "";
    surface.lastValue = surface.input.value;
    surface.mentions = [];               // U03：chip 属于上一个会话的作用域，不跟过来
    surface.failedRunId = null;
    closeMentionPicker(surface);
    renderMentionChips(surface);
    autosizeInput(surface);
    setChatStatus(surface, "idle", null);
    // U08-S06：删掉的 Bot 只剩历史。横幅 / 状态 / 禁用原因一次画好（在 `setChatStatus` 之后，
    // 否则「已删除」会被「空闲」盖掉），不留「点了没反应」的动作。
    refreshTombstone(surface, kind === "bot" ? surface.targetId : null);
    syncChatComposer(surface);
    updateRouteLabel(surface);
    if (socket && socket.readyState === 1) { loadChat(surface); }
  }

  // 群聊/仓库线程必须点名一个 Bot（D04 的 `thread.send` 要 botId，规格 §8 第 4 条）。
  // 输入条上写明「发给谁」，不让它看起来像私聊。
  function updateRouteLabel(surface) {
    if (!surface.route) { return; }
    var targets = addressedBots(surface, surface.mentions || []);
    if (!targets.length) {
      surface.route.textContent = "";
      surface.route.title = surface.kind === "group"
        ? "这个群聊还没有成员" : "这个会话还没有能接活的 Bot";
      return;
    }
    var names = [];
    for (var i = 0; i < targets.length; i++) { names.push(String(targets[i].name || "")); }
    if (targets.length === 1) {
      surface.route.textContent = "发给 " + names[0];
      surface.route.title = "这条消息会交给 " + names[0];
      return;
    }
    // 群聊里 @ 了谁就只答谁；没 @ 就是全员（Rakazo 语义）——两种都要看得出来。
    var viaMentions = (surface.mentions || []).length > 0;
    surface.route.textContent = (viaMentions ? "@ " : "全员 ") + targets.length + " 个";
    surface.route.title = (viaMentions ? "这条消息只发给：" : "群里的每个人都答一条：")
      + names.join("、");
  }

  // =========================================================================
  // U03 · 提及（mentions）→ marker、排队规则、重试（规格 docs/design/issues/U03-mentions.md）
  // -------------------------------------------------------------------------
  // 四条纪律：
  //   1. 发出的正文里，提及是**可见的纯名字 + 不可见的 `<postel-m-ULID>`**，`@` 永远不进正文
  //      （doc 14 §2 / 冻结决策 D27）。页面上看到的 `@` 只在 chip 里，是显示。
  //   2. marker 的 ULID 就是 Bot id 的 ULID 部分：`bot_<ULID>` → `<postel-m-ULID>`（D1）。
  //      历史 Bot（`{repo}/{name}`）没有 ULID，因此**不可提及**，候选列表里写明原因。
  //   3. 解析必须与 `markers.parse` 同语义：**先跳过围栏与行内代码**，再认 marker，可见名字
  //      取 `<` 前那段连续非空白（doc 14 §4；G05 D4）。围栏里的 marker 是字面量。
  //   4. 回合进行中发送 = **排队**（不是静默丢），排队 chip 带位置；用户停止时保留（D8）。
  // =========================================================================
  var MENTIONS_MAX = 10;           // 07 §4.14 caps（与 protocol.MENTIONS_MAX 同值）
  var MENTION_QUERY_RE = /(^|\\s)@([^\\s@]*)$/;
  var MENTION_UI = {
    pickTitle: "提及 Bot",
    pickEmpty: "没有匹配的 Bot",
    legacy: "历史 Bot（id 不是 ULID），marker 无法编码",
    cap: "一条消息最多提及 10 个 Bot（07 §4.14 的上限）；这一条没有加进去。",
    deleted: "这个 Bot 已删除：历史里的提及保留，不能再派活",
    unresolved: "未知 Bot：这条提及的目标不在这台机器上",
    queue: "排队中 · 第 ",
    held: "已保留 · 点发送继续：",
    requeue: "没有发出去，已放回排队："
  };

  // ---- D1：Bot id ⇄ marker ULID（`bot_` + 26 位 Crockford） ----
  function mentionUlidOf(botId) {
    var value = String(botId || "");
    if (!/^bot_[0-9A-HJKMNP-TV-Z]{26}$/.test(value)) { return null; }
    return value.slice(4);
  }
  function mentionMarkerFor(botId) {
    var ulid = mentionUlidOf(botId);
    return ulid === null ? "" : "<postel-m-" + ulid + ">";
  }

  // ---- D2/D6：草稿序列化（顺序 = `at` 升序；前面没有空白就补一个空格，G05 §9.3） ----
  function serializeDraft(text, mentions) {
    var value = String(text === undefined || text === null ? "" : text);
    var ordered = (mentions || []).slice().sort(function (a, b) { return a.at - b.at; });
    var out = "";
    var cursor = 0;
    for (var i = 0; i < ordered.length; i++) {
      var marker = mentionMarkerFor(ordered[i].botId);
      if (!marker) { continue; }                      // 不可提及的 Bot 不会走到这里（D4）
      var pos = Math.max(cursor, Math.min(Number(ordered[i].at) || 0, value.length));
      var piece = value.slice(cursor, pos);
      var prev = piece ? piece.charAt(piece.length - 1)
        : (out ? out.charAt(out.length - 1) : "");
      if (prev && !/[\\s<>`]/.test(prev)) { piece += " "; }
      out += piece + String(ordered[i].name || "") + marker;
      cursor = pos;
    }
    return out + value.slice(cursor);
  }

  function uniqueMentionIds(mentions) {
    var ids = [];
    for (var i = 0; i < (mentions || []).length; i++) {
      var id = String(mentions[i].botId || "");
      if (id && ids.indexOf(id) < 0 && mentionUlidOf(id)) { ids.push(id); }
    }
    return ids;
  }

  // ---- D4：会话作用域里的候选（墓碑排除；历史 id 列出但禁用） ----
  function mentionCandidates(surface) {
    var out = [];
    var seen = {};
    function push(bot) {
      var id = String(bot && bot.botId ? bot.botId : "");
      if (!id || seen[id]) { return; }
      seen[id] = true;
      out.push(bot);
    }
    if (surface.kind === "bot") {
      var self = botById(surface.targetId);
      if (self) { push(self); }
      var folderId = self && self.folderId ? String(self.folderId) : "";
      if (folderId) {
        for (var i = 0; i < railBots.length; i++) {
          if (String(railBots[i].folderId || "") === folderId) { push(railBots[i]); }
        }
      }
    } else if (surface.kind === "group") {
      var group = null;
      for (var g = 0; g < railGroups.length; g++) {
        if (String(railGroups[g].groupId) === surface.targetId) { group = railGroups[g]; break; }
      }
      var members = group && group.memberIds ? group.memberIds : [];
      for (var m = 0; m < members.length; m++) {
        var member = botById(String(members[m]));
        if (member) { push(member); }
      }
    } else {
      var bots = repoBots(surface.targetId);
      for (var b = 0; b < bots.length; b++) { push(bots[b]); }
    }
    return out;
  }

  function mentionCandidateRows(surface, query) {
    var q = String(query || "").toLowerCase();
    var bots = mentionCandidates(surface);
    var rows = [];
    for (var i = 0; i < bots.length; i++) {
      var name = String(bots[i].name || "");
      if (q && name.toLowerCase().indexOf(q) < 0) { continue; }
      rows.push({ bot: bots[i], name: name, disabled: mentionUlidOf(bots[i].botId) === null });
    }
    return rows;
  }

  // ---- D3：候选面板（`@` 触发；↑/↓ + Enter/Tab 插入；Esc 只关面板） ----
  function pickerRows(surface) {
    if (!surface.pick) { return []; }
    return Array.prototype.slice.call(surface.pick.querySelectorAll(".rkb-pick-item"));
  }
  function pickerVisibleRows(surface) {
    return pickerRows(surface).filter(function (row) { return !row.hidden && !row.disabled; });
  }
  function closeMentionPicker(surface) {
    if (!surface.pick || surface.pick.hidden) { return; }
    surface.pick.hidden = true;
    surface.pick.textContent = "";
    surface.pickIndex = -1;
    surface.pickAt = null;
    surface.pickQuery = null;
  }
  function highlightPickerRow(surface) {
    var rows = pickerRows(surface);
    for (var i = 0; i < rows.length; i++) {
      rows[i].classList.remove("on");
      rows[i].setAttribute("aria-selected", "false");
    }
    var visible = pickerVisibleRows(surface);
    if (surface.pickIndex >= 0 && surface.pickIndex < visible.length) {
      visible[surface.pickIndex].classList.add("on");
      visible[surface.pickIndex].setAttribute("aria-selected", "true");
    }
  }
  function renderMentionPicker(surface, at, query) {
    if (!surface.pick) { return; }
    surface.pickAt = at;
    surface.pickQuery = String(query || "");
    var rows = mentionCandidateRows(surface, surface.pickQuery);
    surface.pick.textContent = "";
    var head = document.createElement("div");
    head.className = "rkb-pick-h";
    head.textContent = MENTION_UI.pickTitle;
    surface.pick.appendChild(head);
    for (var i = 0; i < rows.length; i++) {
      (function (row) {
        var btn = document.createElement("button");
        btn.type = "button";
        btn.className = "rkb-pick-item";
        btn.setAttribute("role", "option");
        btn.setAttribute("aria-selected", "false");
        btn.dataset.botId = String(row.bot.botId);
        btn.appendChild(makeBotAvatar(row.bot, true));
        var nm = document.createElement("span");
        nm.className = "nm";
        nm.textContent = row.name;
        btn.appendChild(nm);
        if (row.disabled) {
          btn.disabled = true;
          var why = document.createElement("span");
          why.className = "why";
          why.textContent = MENTION_UI.legacy;
          btn.appendChild(why);
        } else {
          btn.addEventListener("click", function () { insertMention(surface, row.bot); });
        }
        surface.pick.appendChild(btn);
      }(rows[i]));
    }
    if (rows.length === 0) {
      var empty = document.createElement("div");
      empty.className = "rkb-pick-empty";
      empty.textContent = MENTION_UI.pickEmpty;
      surface.pick.appendChild(empty);
    }
    surface.pick.hidden = false;
    surface.pickIndex = -1;
    highlightPickerRow(surface);
  }

  // 当前光标前是不是 `@query`（`@` 必须在行首或空白之后，D3）。
  function mentionTriggerAt(surface) {
    var value = surface.input.value;
    var caret = typeof surface.input.selectionStart === "number"
      ? surface.input.selectionStart : value.length;
    var head = value.slice(0, caret);
    var match = MENTION_QUERY_RE.exec(head);
    if (!match) { return null; }
    return { at: head.length - match[2].length - 1, query: match[2] };
  }
  function syncMentionTrigger(surface) {
    if (!surface.pick) { return; }
    if (surface.tombstone || surface.input.disabled) { closeMentionPicker(surface); return; }
    var trigger = mentionTriggerAt(surface);
    if (!trigger) { closeMentionPicker(surface); return; }
    if (!surface.pick.hidden && surface.pickAt === trigger.at
        && surface.pickQuery === trigger.query) { return; }
    renderMentionPicker(surface, trigger.at, trigger.query);
  }

  // 插入：把 `@query` 整段从正文里删掉（**这是「绝不发 @」的可执行保证**），并把 chip 锚在
  // `@` 原来的偏移上。超过 10 个时如实拒绝，不截断也不静默丢（D5）。
  function insertMention(surface, bot) {
    if (!mentionUlidOf(bot && bot.botId)) { return; }
    if (surface.mentions.length >= MENTIONS_MAX) {
      closeMentionPicker(surface);
      toast(MENTION_UI.cap);
      return;
    }
    var at = surface.pickAt;
    if (at === null || at === undefined) {
      var trigger = mentionTriggerAt(surface);
      at = trigger ? trigger.at : surface.input.value.length;
    }
    var value = surface.input.value;
    var caret = typeof surface.input.selectionStart === "number"
      ? surface.input.selectionStart : value.length;
    var query = String(surface.pickQuery || "");
    var end = Number(at) + 1 + query.length;
    if (value.slice(Number(at), end) !== "@" + query) {
      end = Math.max(Number(at) + 1, caret);       // 文本已经变了：退回光标位置
    }
    if (end > value.length) { end = value.length; }
    var removed = end - Number(at);
    surface.input.value = value.slice(0, Number(at)) + value.slice(end);
    for (var i = 0; i < surface.mentions.length; i++) {
      if (surface.mentions[i].at >= end) { surface.mentions[i].at -= removed; }
    }
    var pos = Number(at);
    surface.input.setSelectionRange(pos, pos);
    surface.mentions.push({ botId: String(bot.botId), name: String(bot.name || ""), at: pos });
    surface.lastValue = surface.input.value;
    surface.draft = surface.input.value;
    renderMentionChips(surface);
    updateRouteLabel(surface);          // U18：第一个 @ 就改变"谁答"，标签必须跟着变
    closeMentionPicker(surface);
    autosizeInput(surface);
    syncChatComposer(surface);
    surface.input.focus();
  }

  // ---- D2：chip 行（头像 + 可见名字 + ×；Backspace 在空输入框里删最后一个整 chip） ----
  function renderMentionChips(surface) {
    if (!surface.mentionsEl) { return; }
    surface.mentionsEl.textContent = "";
    for (var i = 0; i < surface.mentions.length; i++) {
      (function (mention, index) {
        var chip = document.createElement("span");
        chip.className = "rkb-mention";
        chip.dataset.botId = mention.botId;
        chip.dataset.at = String(mention.at);
        var bot = botById(mention.botId) || { botId: mention.botId, color: "#6A6BF5" };
        chip.appendChild(makeBotAvatar(bot, true));
        var nm = document.createElement("span");
        nm.className = "nm";
        nm.textContent = mention.name;
        chip.appendChild(nm);
        var x = document.createElement("button");
        x.type = "button";
        x.className = "x";
        x.textContent = "×";
        x.setAttribute("aria-label", "移除 @" + mention.name);
        x.title = "移除 @" + mention.name;
        x.addEventListener("click", function () {
          surface.mentions.splice(index, 1);
          renderMentionChips(surface);
          syncChatComposer(surface);
        });
        chip.appendChild(x);
        surface.mentionsEl.appendChild(chip);
      }(surface.mentions[i], i));
    }
    surface.mentionsEl.hidden = surface.mentions.length === 0;
  }

  // D2：anchor 跟随文本编辑（插入/删除都按 caret delta 调整，避免提及漂到别处）。
  function applyCaretDelta(surface) {
    var value = surface.input.value;
    var prev = typeof surface.lastValue === "string" ? surface.lastValue : value;
    var delta = value.length - prev.length;
    if (delta !== 0) {
      var caret = typeof surface.input.selectionStart === "number"
        ? surface.input.selectionStart : value.length;
      var editStart = delta > 0 ? Math.max(0, caret - delta) : caret;
      for (var i = 0; i < surface.mentions.length; i++) {
        var anchor = surface.mentions[i].at;
        if (delta > 0) {
          // 在锚点上**打字**不移动提及（提及仍然插在光标原来的位置）；锚点之后的文字才把它推后。
          if (anchor > editStart) { surface.mentions[i].at = anchor + delta; }
        } else if (anchor >= editStart - delta) {
          surface.mentions[i].at = anchor + delta;
        } else if (anchor > editStart) {
          surface.mentions[i].at = editStart;
        }
        if (surface.mentions[i].at < 0) { surface.mentions[i].at = 0; }
      }
    }
    surface.lastValue = value;
  }

  // ---- U08 D1/D6：正文只渲染**服务端模型**（页面不再解析 marker） ----
  // `message.bodyModel` 由 `markers.view` 在服务端合成：分段（text / code / mention）+ 身份三态
  // （active / deleted / unresolved）+ 是否可信。页面只做三件事：把段变成节点、按身份给 chip 上色、
  // 在**不可信**表面上把 marker 形状的标签丢掉。为什么删掉了 U03 的 JS 镜像：同一份语法两次实现
  // 一定会漂移（U08 规格 D1），而「围栏里是字面量」这类规则只有一份时才对得上 GitHub。
  //
  // 词表外的 `state` 一律按 unresolved 画：服务端多了一个状态、页面还没跟上时，**最坏**是中性的
  // 未知 chip，绝不会是"可点击的 active"。
  var CHIP_STATES = { active: true, deleted: true, unresolved: true };
  // 流式期间的守卫（U08 D9）：完整标签 + **结尾处未写完**的前缀。它只隐藏，从不产生 chip。
  var STREAM_MARKER_RE = /<\\/?postel-[bm]-[^<>]*>|<postel-[bm]?(?:-[0-9A-HJKMNP-TV-Z]*)?$/i;
  // 不可信正文的剥离（U08 D10/D4.3）：像未知 HTML 标签一样丢掉（doc 14 §4），绝不产生 chip。
  var MARKER_TAG_RE = /<\\/?postel-[bm]-[^<>]*>/gi;

  function dropMarkerText(text) {
    return String(text === undefined || text === null ? "" : text).replace(MARKER_TAG_RE, "");
  }

  // D9：一个只用于**流式**的显示守卫。`run.delta` 到的时候还没有 messageId，也没有服务端模型，
  // 所以这里把"看起来像 marker"的尾巴藏起来；`finishAssistant` 一到就整段交给服务端模型。
  function streamSurfaceText(buffer) {
    var text = String(buffer === undefined || buffer === null ? "" : buffer);
    // Q03：守卫正则的每个分支都以 `<` 开头，没有 `<` 就一定没有 marker——跳过整段替换。
    // 这一条把「每帧重跑一次 60 KB 正则」变成「只在这一帧的新文本里出现过 `<` 时才跑」。
    if (text.indexOf("<") < 0) { return text; }
    return text.replace(STREAM_MARKER_RE, "");
  }
  // 验收钩子（与 U03 的 `window.__u03LastSend` 同一纪律）：只读、不改变任何行为，让
  // `u08_markers.mjs#stream` 能直接把边界投进来 —— 否则要为了一个 D9 断言起一个假 provider。
  window.__u08StreamView = streamSurfaceText;

  // D3：chip 的三个状态。**身份来自模型**（服务端解析，含墓碑），颜色来自本地 Bot 行
  // （U08-S01：标识色属于 Bot 行，不属于 marker 文字）。因此这里没有 `bot.get`、没有缓存、
  // 没有 N+1 —— 一页一次的身份批解析已经在服务端做完了（doc 14 §5.4）。
  function mentionChipFor(part) {
    var chip = document.createElement("span");
    chip.className = "rkb-mchip";
    var state = String(part.state || "");
    if (!CHIP_STATES[state]) { state = "unresolved"; }
    chip.dataset.state = state;
    chip.dataset.botId = String(part.botId || "");
    var at = document.createElement("span");
    at.className = "at";
    at.textContent = "@";
    var nm = document.createElement("span");
    nm.className = "nm";
    nm.textContent = String(part.name === undefined || part.name === null ? "" : part.name);
    chip.appendChild(at);
    chip.appendChild(nm);
    if (state === "deleted") {
      chip.title = MENTION_UI.deleted;
      return chip;                       // 不可聚焦、不可点击（doc 14 §5.2）
    }
    if (state !== "active" || part.actionable !== true) {
      chip.title = MENTION_UI.unresolved;
      return chip;                       // 可见名字照抄正文，**不猜**（doc 14 §5.2）
    }
    var bot = botById(chip.dataset.botId);
    if (bot) { chip.style.color = botColor(bot); }
    chip.title = "打开 " + nm.textContent;
    chip.setAttribute("role", "button");
    chip.setAttribute("tabindex", "0");
    chip.setAttribute("aria-label", "提及 " + nm.textContent + "（打开）");
    chip.addEventListener("click", function () {
      if (chip.dataset.state !== "active") { return; }
      selectRail("bot", chip.dataset.botId);
    });
    chip.addEventListener("keydown", function (ev) {
      if (ev.key !== "Enter" && ev.key !== " ") { return; }
      if (chip.dataset.state !== "active") { return; }
      ev.preventDefault();
      selectRail("bot", chip.dataset.botId);
    });
    return chip;
  }
  function inlineCodeContent(text) {
    var lead = String(text).match(/^`+/);
    var run = lead ? lead[0].length : 0;
    var tail = String(text).match(/`+$/);
    var back = tail ? tail[0].length : 0;
    return String(text).slice(run, back ? text.length - back : text.length);
  }
  function fenceContent(text) {
    var lines = String(text).split("\\n");
    lines.shift();                                  // 开围栏那一行（含 info string）
    var end = lines.length;
    while (end > 0 && lines[end - 1] === "") { end--; }   // 行尾换行留下的空串
    if (end > 0 && /^ {0,3}(`{3,}|~{3,})\\s*$/.test(lines[end - 1])) { end--; }
    return lines.slice(0, end).join("\\n");
  }
  // D6：**唯一的正文渲染器**。线程的用户气泡、助手正文、群聊、仓库 Bots 线程，以及将来任何
  // 显示 Bot 正文的表面，都调这一个函数（U08 规格 §3 的 surface × state 矩阵就是它的调用表）。
  //
  // 模型缺失时退回**纯文本**，而且仍然过 `dropMarkerText`：宁可少一个 chip，也不许把 marker
  // 原样显示出来，更不许在这里"补一个解析器"（U08 D1 第 2 条：fail-closed）。
  function renderBodyModel(host, model, raw, options) {
    if (!host) { return; }
    var markdown = Boolean(options && options.markdown);
    if (!model || !Array.isArray(model.parts)) {
      var fallback = dropMarkerText(raw);
      if (markdown) { renderChatMarkdown(host, fallback); return; }
      host.appendChild(document.createTextNode(fallback));
      return;
    }
    var hasMention = false;
    for (var m = 0; m < model.parts.length; m++) {
      if (model.parts[m] && model.parts[m].kind === "mention") { hasMention = true; break; }
    }
    // U20：没有 chip 要插的时候，整条正文一次渲染 —— 逐段渲染会让行内 code 把一句话切成三段
    // （每个 text 段独立成块），看起来像被截断的段落。有 chip 时才走分段路径，因为 chip 的位置
    // 只有分段模型知道。
    if (markdown && !hasMention) {
      renderChatMarkdown(host, dropMarkerText(raw));
      return;
    }
    for (var i = 0; i < model.parts.length; i++) {
      var part = model.parts[i];
      if (!part) { continue; }
      if (part.kind === "mention") { host.appendChild(mentionChipFor(part)); continue; }
      if (part.kind === "code") {
        if (part.fenced === true) {
          var pre = document.createElement("pre");
          pre.className = "rkb-code";
          pre.textContent = fenceContent(String(part.text || ""));
          host.appendChild(pre);
        } else {
          var code = document.createElement("code");
          code.textContent = inlineCodeContent(String(part.text || ""));
          host.appendChild(code);
        }
        continue;
      }
      // 其余一律当文本：服务端已经分好段，页面不再二次解释反引号或任何语法。
      // U17：Bot 的纯文本段按 Markdown 渲染（段落/列表/标题/粗体）；用户的输入永远原样显示
      // —— 用户的字不是文档，替他把 `*` 解释成强调是替他改字。
      var chunk = String(part.text === undefined ? "" : part.text);
      if (markdown) { renderChatMarkdown(host, chunk); }
      else { host.appendChild(document.createTextNode(chunk)); }
    }
  }

  // ---- D8：排队（FIFO + 可见位置 + 用户停止时保留 + 失败放回队头） ----
  function queueItems(surface) {
    var out = [];
    for (var i = 0; i < surface.queued.length; i++) {
      var item = surface.queued[i];
      if (String(item.targetId) === String(surface.targetId)) { out.push(item); }
    }
    return out;
  }
  function queuePreview(text, body) {
    var visible = String(text || "").trim();
    if (!visible) {
      // 只有提及没有文字：预览用 chip 名（正文里是 marker，不能直接显示）
      var names = [];
      var list = body || [];
      for (var i = 0; i < list.length; i++) {
        names.push("@" + String(list[i].name || ""));
      }
      visible = names.join(" ");
    }
    return visible.length > 24 ? visible.slice(0, 24) + "…" : visible;
  }
  function renderQueue(surface) {
    var existing = surface.thread.querySelectorAll(".rkb-queue");
    for (var i = 0; i < existing.length; i++) {
      if (existing[i].parentNode) { existing[i].parentNode.removeChild(existing[i]); }
    }
    var items = queueItems(surface);
    for (var n = 0; n < items.length; n++) {
      (function (item, index) {
        var chip = document.createElement("div");
        chip.className = "rkb-queue";
        chip.dataset.state = item.state === "held" ? "held" : "queued";
        var pos = document.createElement("span");
        pos.className = "pos";
        pos.textContent = item.state === "held" ? "已保留 ·" : "排队中 ·";
        var label = document.createElement("span");
        label.className = "prev";
        label.textContent = (item.state === "held"
          ? "点发送继续："
          : "第 " + (index + 1) + " 位：") + queuePreview(item.text, item.mentions);
        var x = document.createElement("button");
        x.type = "button";
        x.className = "x";
        x.textContent = "×";
        x.setAttribute("aria-label", "移出排队");
        x.title = "移出排队";
        x.addEventListener("click", function () {
          var at = surface.queued.indexOf(item);
          if (at >= 0) { surface.queued.splice(at, 1); }
          renderQueue(surface);
          syncChatComposer(surface);
        });
        chip.appendChild(pos);
        chip.appendChild(label);
        chip.appendChild(x);
        surface.thread.appendChild(chip);
      }(items[n], n));
    }
    scrollToBottomIfPinned(surface, false);
  }
  function enqueueDraft(surface, text, mentions, body) {
    surface.queued.push({
      targetId: surface.targetId, kind: surface.kind, text: String(text || ""),
      mentions: (mentions || []).slice(), body: String(body || ""), state: "queued"
    });
    clearComposerDraft(surface);
    renderQueue(surface);
    syncChatComposer(surface);
  }
  function clearComposerDraft(surface) {
    surface.input.value = "";
    surface.mentions = [];
    surface.lastValue = "";
    surface.draft = "";
    renderMentionChips(surface);
    autosizeInput(surface);
  }
  function markQueueHeld(surface) {
    var items = queueItems(surface);
    for (var i = 0; i < items.length; i++) {
      if (items[i].state === "queued") { items[i].state = "held"; }
    }
    renderQueue(surface);
  }
  // 把队头发出去；成功才移除，失败放回队头（绝不静默丢）。
  // `force` = 用户按了发送（空输入条）：那一刻「已保留」的队头就是他要继续发的消息（D8）。
  function flushQueue(surface, force) {
    if (!surface || surface.running) { return false; }
    if (!socket || socket.readyState !== 1) { return false; }
    if (!surface.threadId) { return false; }
    var items = queueItems(surface);
    if (!items.length) { return false; }
    var head = items[0];
    if (head.state === "held") {
      if (!force) { return false; }
      head.state = "queued";
    }
    if (head.state !== "queued") { return false; }
    head.state = "sending";
    var params = { threadId: surface.threadId, body: head.body };
    var ids = uniqueMentionIds(head.mentions);
    if (ids.length) { params.mentions = ids; }
    if (surface.kind !== "bot") {
      var addr = addressedBot(surface);
      if (!addr) {
        head.state = "queued";
        appendSystemChip(surface, MENTION_UI.requeue + "这个会话没有能接活的 Bot", true);
        return false;
      }
      params.botId = addr.botId;
    }
    surface.running = true;
    surface.stopping = false;
    surface.pinned = true;
    setChatStatus(surface, "running", runOrdinalFor(surface));
    syncChatComposer(surface);
    request("thread.send", params, function (err, data) {
      var at = surface.queued.indexOf(head);
      if (err) {
        surface.running = false;
        head.state = "queued";
        setChatStatus(surface, "idle", null);
        syncChatComposer(surface);
        appendSystemChip(surface, MENTION_UI.requeue + errorText(err), true);
        renderQueue(surface);
        return;
      }
      if (at >= 0) { surface.queued.splice(at, 1); }
      if (data && Array.isArray(data.runs)) {
        for (var r = 0; r < data.runs.length; r++) {
          var runRow = data.runs[r] || {};
          if (runRow.runId) {
            trackRun(surface, String(runRow.runId), String(runRow.state || "queued"));
          }
        }
      } else if (data && data.run && data.run.runId) {
        trackRun(surface, String(data.run.runId), String(data.run.state || "queued"));
      }
      if (data && data.run && data.run.runId) { surface.runId = String(data.run.runId); }
      if (data && data.run && data.run.state && !RUN_ACTIVE_STATES[data.run.state]
          && runningCount(surface) === 0) {
        surface.running = false;
        setChatStatus(surface, "idle", null);
      }
      renderQueue(surface);
      syncChatComposer(surface);
    });
    return true;
  }

  // ---- D9：失败 → 重试（同一 prompt 的新 run；失败那一行不重写） ----
  function renderRunFailure(surface, code, runId) {
    var wrap = document.createElement("div");
    wrap.className = "rkb-fail";
    var chip = document.createElement("span");
    chip.className = "rkb-sys err";
    chip.textContent = "运行失败：" + (RUN_ERROR_TEXT[code]
      || (code ? "错误码 " + code : "未知原因")) + "（可以重试）";
    var retry = document.createElement("button");
    retry.type = "button";
    retry.className = "rkb-pillbtn rkb-retry";
    retry.textContent = "重试";
    retry.title = "用同一个 prompt 重跑这一回合（不会复制你的消息）";
    retry.addEventListener("click", function () { retryRun(surface, runId, retry); });
    wrap.appendChild(chip);
    wrap.appendChild(retry);
    surface.thread.appendChild(wrap);
    scrollToBottomIfPinned(surface, false);
  }
  function retryRun(surface, runId, button) {
    if (!runId || !socket || socket.readyState !== 1) { return; }
    if (button) { button.disabled = true; }
    request("run.retry", { runId: runId }, function (err, data) {
      if (err) {
        if (button) { button.disabled = false; }
        appendSystemChip(surface, "重试没有成功：" + errorText(err), true);
        return;
      }
      surface.failedRunId = null;
      if (data && data.run && data.run.runId) { surface.runId = String(data.run.runId); }
      surface.running = true;
      surface.stopping = false;
      setChatStatus(surface, "running", runOrdinalFor(surface));
      syncChatComposer(surface);
    });
  }

  // 清空**消息**，但保留线程里的头部胶囊与空态块（原型把 `.chat-pill` 放在 `.rkb-thread`
  // 里面，P:1096–1100；整体 textContent="" 会把胶囊一起删掉——真实浏览器第一版就抓到这一点）。
  function clearThread(surface) {
    if (surface.__deltaFrame) { cancelFrame(surface.__deltaFrame); surface.__deltaFrame = 0; }
    surface.__deltaDirty = [];
    var kill = surface.thread.querySelectorAll(
      ".rkb-msg, .rkb-act, .rkb-diff, .rkb-approval, .rkb-sys, .rkb-day, .rkb-more,"
      + " .rkb-queue, .rkb-fail");
    for (var i = 0; i < kill.length; i++) {
      if (kill[i].parentNode) { kill[i].parentNode.removeChild(kill[i]); }
    }
  }

  function loadChat(surface) {
    if (surface.loading) { return; }
    surface.loading = true;
    resolveThread(surface, function (err, threadId) {
      surface.loading = false;
      if (!threadId) {
        // 解析不出会话：不编造一段对话，如实说
        showChatEmpty(surface, "会话还没有建起来",
          err ? errorText(err) : "内核没有返回会话 id，请稍后再试。");
        surface.empty.hidden = false;
        return;
      }
      surface.threadId = threadId;
      publishThreadHook();
      subscribeThread(threadId);
      loadHistory(surface, null);
    });
  }

  function subscribeThread(threadId) {
    // 订阅是**连接级**的：断线即失效，所以每次（重新）解析到会话都重订一次（规格 D3）。
    request("thread.subscribe", { threadId: threadId }, function () { /* 主题集合由内核冻结 */ });
  }

  function loadHistory(surface, beforeSeq) {
    if (!surface.threadId) { return; }
    var params = { threadId: surface.threadId, limit: CHAT_PAGE };
    if (beforeSeq) { params.beforeSeq = beforeSeq; }
    request("thread.messages", params, function (err, data) {
      if (err) {
        showChatEmpty(surface, "读不到历史消息", errorText(err));
        surface.empty.hidden = false;
        return;
      }
      var rows = Array.isArray(data && data.messages) ? data.messages : [];
      if (beforeSeq) {
        // 更早的一页：插到最前面，保持时间顺序
        var keep = scrollAnchor(surface);
        for (var i = rows.length - 1; i >= 0; i--) {
          renderMessage(surface, rows[i], true);
        }
        restoreScrollAnchor(surface, keep);
      } else {
        clearThread(surface);
        surface.messages = [];
        surface.entries = {};
        surface.nodes = {};
        surface.lastDay = null;
        for (var j = 0; j < rows.length; j++) { renderMessage(surface, rows[j], false); }
        surface.lastSeq = rows.length ? Number(rows[rows.length - 1].seq) || 0 : 0;
      }
      surface.historyLoaded = true;
      var more = data && data.hasMore === true
        ? Number(data.nextBefore || (rows.length ? rows[0].seq : 0)) : null;
      updateMoreRow(surface, more);
      renderQueue(surface);                    // U03 D8：排队消息属于这个会话，切回来还在
      surface.empty.hidden = surface.messages.length > 0;
      if (surface.messages.length === 0) {
        showChatEmpty(surface, emptyTitleFor(surface), emptyBodyFor(surface));
        // U16：仓库一个 Bot 都没有时，空态必须给一条**出路**，否则这个仓库永远用不了
        // ——发消息只会弹一句"没有能接活的 Bot"，而界面上没有任何地方能把 Bot 加进来。
        if (surface.kind === "repo" && !repoOwnedBots(surface.targetId).length) {
          offerNewBotForRepo(surface);
        }
      }
      if (!beforeSeq) { replayThreadEvents(surface); }
      scrollToBottomIfPinned(surface, true);
      syncChatComposer(surface);
    });
  }

  // -------------------------------------------------------------------------
  // U10 / U02-S08：刷新后重放 `thread.events`（D04b D1），把工具卡与差异卡按**事件时间**
  // 插回消息流。`git.diff` 的 `tool.done` 带 `output`（D04b），所以差异卡画的是真实补丁；
  // 没有 output 就不画卡（不摆假 diff）。只重放「工具/审批」两类，run 状态由 thread.read 管。
  // -------------------------------------------------------------------------
  var REPLAY_PAGE = 100;
  var REPLAY_MAX_PAGES = 3;

  function replayInsertAt(surface, node, atSeconds) {
    var ms = Number(atSeconds);
    if (!isFinite(ms)) { ms = Date.now() / 1000; }
    var messages = surface.thread.querySelectorAll(".rkb-msg");
    for (var i = 0; i < messages.length; i++) {
      var stamp = Number(messages[i].dataset.at);
      if (isFinite(stamp) && stamp > ms) {
        surface.thread.insertBefore(node, messages[i]);
        return;
      }
    }
    surface.thread.appendChild(node);
  }

  function replayThreadEvents(surface) {
    if (!surface.threadId) { return; }
    var pages = 0;
    var afterSeq = 0;
    function next() {
      pages += 1;
      request("thread.events", { threadId: surface.threadId, afterSeq: afterSeq,
        limit: REPLAY_PAGE }, function (err, data) {
        if (err || !data || surface.threadId === null) { return; }
        var entries = Array.isArray(data.events) ? data.events : [];
        for (var i = 0; i < entries.length; i++) {
          replayEntry(surface, entries[i]);
        }
        if (data.hasMore === true && pages < REPLAY_MAX_PAGES
            && Number(data.nextAfter) > afterSeq) {
          afterSeq = Number(data.nextAfter);
          next();
          return;
        }
        // U17：最后一面重放落地之后才判定——重放到一半就扫会把还没重放出来的活卡片误杀。
        expireOrphanApprovals(surface);
      });
    }
    next();
  }

  /** U17：重放结束后，没人认领的待批卡片是历史残影。
   *
   * 内核重启会把 `waiting_approval` 清扫成 `interrupted`，但卡片是从事件历史重画的 —— 于是
   * 屏幕上留着一张**按钮活着、点了没反应**的审批卡（U16 实测就是这个形态）。重放一结束就
   * 把孤儿卡片标成「已失效」，有活回合认领的卡仍由 `onRunUpdated` 负责。
   */
  function expireOrphanApprovals(surface) {
    // U19：**问内核**，不要用页面自己的临时状态猜。
    // 之前这里拿 `surface.running` 判断"谁还活着"，可是刚刷新时页面还没有任何 run 事件，
    // 于是一个**真的在等审批**的回合会被当成历史残影、当场标成「已失效」——刷新一次就再也
    // 批准不了它（实测过）。现在按 run 的**状态**决定：活跃 → 认领它（输入条保持"停止"、
    // 状态显示等待评审）；终态 → 失效；问不到 → 什么都不做（宁可留一张能点的卡）。
    var open = Array.from(surface.thread.querySelectorAll(".rkb-approval:not(.settled)"));
    open.forEach(function (card) {
      var runId = String(card.dataset.run || "");
      if (!runId) { return; }
      request("run.status", { runId: runId }, function (err, data) {
        if (err || !data) { return; }
        var state = String(data.state || "");
        if (!state) { return; }
        if (RUN_ACTIVE_STATES[state]) {
          trackRun(surface, runId, state);
          setChatStatus(surface, state === "waiting_approval" ? "waiting_approval"
            : (runningCount(surface) > 1 ? "running_many" : "running"),
          runOrdinalFor(surface), runningCount(surface));
          syncChatComposer(surface);
          return;
        }
        expireApprovalsForRun(surface, runId,
          state === "interrupted" ? "内核重启过，这个回合已被中断，这条审批不再有效"
            : "这个回合已经结束，这条审批不再有效");
      });
    });
  }

  function replayEntry(surface, entry) {
    if (!entry || !entry.frame || typeof entry.frame !== "object") { return; }
    var frame = entry.frame;
    var topic = String(entry.topic || "");
    var at = Number(entry.createdAt);
    if (topic === "agent.tool.started" || topic === "agent.tool.updated"
        || topic === "agent.tool.done") {
      onToolEvent(surface, topic, frame);
      var runId = String(frame.runId || "");
      if (topic === "agent.tool.started") {
        var card = findByData(surface.thread, "run", runId, ".rkb-act");
        if (card && card.dataset.replayed !== "1") {
          card.dataset.replayed = "1";
          replayInsertAt(surface, card, at);
        }
        // onToolEvent 可能刚把卡追加到末尾；重放时把它挪到事件时间的位置。
      }
      if (topic === "agent.tool.done" && String(frame.name || "") === "git.diff") {
        var diff = findByData(surface.thread, "run", runId, ".rkb-diff");
        if (diff && diff.dataset.replayed !== "1") {
          diff.dataset.replayed = "1";
          replayInsertAt(surface, diff, at);
        }
      }
      return;
    }
    if (topic === "approval.requested") {
      renderApproval(surface, frame);
      var approval = findByData(surface.thread, "approval", String(frame.approvalId || ""),
        ".rkb-approval");
      if (approval && approval.dataset.replayed !== "1") {
        approval.dataset.replayed = "1";
        replayInsertAt(surface, approval, at);
      }
    }
  }

  /** U16：这个仓库有没有属于它的 Bot（`bot.create {repoId}` 才有 `originRepoId`）。 */
  function repoOwnedBots(repoId) {
    var out = [];
    for (var i = 0; i < railBots.length; i++) {
      if (String(railBots[i].originRepoId || "") === String(repoId)) { out.push(railBots[i]); }
    }
    return out;
  }

  function emptyTitleFor(surface) {
    if (surface.kind === "group") { return "这个群聊还没有消息"; }
    if (surface.kind === "repo") {
      // 「一个 Bot 都没有」和「有 Bot 但没说过话」是两件不同的事，不能共用一句话：
      // 前者发消息只会得到一句"没有能接活的 Bot"，用户却不知道怎么办。
      return repoOwnedBots(surface.targetId).length
        ? "这个仓库的 Bot 还没说过话"
        : "这个仓库还没有 Bot";
    }
    return "和 " + (surface.targetId ? chatNameFor(surface) : "这个 Bot") + " 开始对话";
  }
  function emptyBodyFor(surface) {
    if (surface.kind === "group") {
      return "发第一条消息，群里的 Bot 会在这个会话里回答你。";
    }
    if (surface.kind === "repo") {
      return repoOwnedBots(surface.targetId).length
        ? "发第一条消息，这个仓库的 Bot 会接手；每个 Bot 在各自的 git worktree 里干活。"
        : "先在这个仓库里建一个 Bot：它会拿到这个仓库的检出，在这里干活。";
    }
    return "在下面的输入框里写第一条消息，Bot 的输出会流式出现在这里。";
  }
  function clearEmptyActions(surface) {
    // U16：空态的动作行是**每次重画**的一部分，留着上一轮的按钮会让"已经建好了"的仓库
    // 还在邀请你再建一个（验收里当场看到过一个孤儿按钮）。
    if (!surface.emptyBody || !surface.emptyBody.parentNode) { return; }
    var stale = surface.emptyBody.parentNode.querySelectorAll(".rkb-empty-act");
    for (var i = 0; i < stale.length; i++) { stale[i].parentNode.removeChild(stale[i]); }
  }

  function offerNewBotForRepo(surface) {
    if (!surface.emptyBody || !surface.emptyBody.parentNode) { return; }
    clearEmptyActions(surface);
    var row = document.createElement("div");
    row.className = "rkb-empty-act";
    var button = document.createElement("button");
    button.type = "button";
    button.className = "rkb-pillbtn primary";
    button.textContent = "在这个仓库里新建 Bot";
    button.addEventListener("click", function () {
      openNewBotDialog("", surface.targetId);
    });
    row.appendChild(button);
    surface.emptyBody.parentNode.appendChild(row);
  }

  function showChatEmpty(surface, title, body) {
    clearEmptyActions(surface);
    surface.emptyTitle.textContent = String(title || "");
    surface.emptyBody.textContent = String(body || "");
    surface.empty.hidden = false;
  }
  function chatNameFor(surface) {
    if (chatIntended && chatIntended.kind === surface.kind) { return chatIntended.name; }
    return "Bot";
  }

  function updateMoreRow(surface, nextBefore) {
    var old = surface.thread.querySelector(".rkb-more");
    if (old) { old.parentNode.removeChild(old); }
    if (!nextBefore) { return; }
    var btn = document.createElement("button");
    btn.type = "button";
    btn.className = "rkb-more";
    btn.textContent = "载入更早的消息";
    btn.addEventListener("click", function () { loadHistory(surface, nextBefore); });
    surface.thread.insertBefore(btn, surface.thread.firstChild);
  }

  // ---- 日期分隔（规格 D8）：按本地日历日，渲染时计算 → 重复渲染也不会多一条 ----
  function dayLabel(seconds) {
    var d = new Date(Number(seconds) * 1000);
    var today = new Date();
    var same = d.getFullYear() === today.getFullYear()
      && d.getMonth() === today.getMonth() && d.getDate() === today.getDate();
    var hh = ("0" + d.getHours()).slice(-2);
    var mm = ("0" + d.getMinutes()).slice(-2);
    return (same ? "今天 " : (d.getMonth() + 1) + " 月 " + d.getDate() + " 日 ") + hh + ":" + mm;
  }

  // ---- 消息渲染（规格 D1/D2/D11：只进 textContent / Text 节点） ----
  function renderMessage(surface, row, atTop) {
    if (!row || !row.messageId) { return null; }
    var known = surface.nodes[row.messageId];
    if (known) { return known; }
    var isUser = row.role === "user";
    var wrap = document.createElement("div");
    wrap.className = "rkb-msg" + (isUser ? " user" : "");
    wrap.dataset.messageId = String(row.messageId);
    wrap.dataset.seq = String(row.seq);
    var rawBody = String(row.body || "");
    var model = row.bodyModel;
    if (isUser) {
      var bubble = document.createElement("div");
      bubble.className = "rkb-bubble";
      renderBodyModel(bubble, model, rawBody);
      wrap.appendChild(bubble);
    } else {
      var who = document.createElement("div");
      who.className = "rkb-bname";
      // U08-S01/S03：作者行的名字与身份色来自**本地 Bot 行**（模型里的 state 说它是不是墓碑）。
      var header = model && model.bot ? model.bot : null;
      var bot = row.botId ? botById(String(row.botId)) : null;
      var authorName = (header && header.name) || (bot && bot.name)
        || (row.authorKind === "user" ? "" : "Bot");
      var authorState = header && header.state ? String(header.state) : "";
      who.appendChild(document.createTextNode(String(authorName)));
      if (authorState === "deleted") {
        // U08-S03/S06：墓碑作者行 —— 名字 + `已删除` 标签，并且是唯一还能**打开**那个只读页的
        // 入口（提及 chip 按 doc 14 §5.2 是不可点的）。删掉的 Bot 不在名册里，所以这条路是必须的。
        who.dataset.state = "deleted";
        var gone = document.createElement("span");
        gone.className = "gone";
        gone.textContent = "已删除";
        gone.title = MENTION_UI.deleted;
        who.appendChild(gone);
        var openId = String(row.botId || "");
        who.setAttribute("role", "button");
        who.setAttribute("tabindex", "0");
        who.title = "打开这个 Bot 的只读页（已删除，历史保留）";
        who.addEventListener("click", function () { selectRail("bot", openId); });
        who.addEventListener("keydown", function (ev) {
          if (ev.key !== "Enter" && ev.key !== " ") { return; }
          ev.preventDefault();
          selectRail("bot", openId);
        });
      } else if (bot) {
        who.style.color = botColor(bot);
      }
      var text = document.createElement("div");
      text.className = "rkb-text";
      // U17：只有 Bot 的话按 Markdown 渲染。`row.role` 是服务端给的，不靠名字猜。
      renderBodyModel(text, model, rawBody,
        { markdown: String(row.role || "") === "assistant" });
      wrap.appendChild(who);
      wrap.appendChild(text);
    }
    var day = new Date(Number(row.createdAt) * 1000).toDateString();
    if (surface.lastDay !== day) {
      var divider = document.createElement("div");
      divider.className = "rkb-day";
      divider.dataset.day = day;
      divider.textContent = dayLabel(row.createdAt);
      if (atTop) {
        var firstNode = surface.thread.querySelector(
          ".rkb-msg, .rkb-act, .rkb-diff, .rkb-approval");
        if (firstNode) { surface.thread.insertBefore(divider, firstNode); }
        else { surface.thread.appendChild(divider); }
      } else {
        surface.thread.appendChild(divider);
      }
      surface.lastDay = day;
    }
    if (row.createdAt !== undefined && row.createdAt !== null) {
      wrap.dataset.at = String(row.createdAt);   // U10：事件重放按时间插卡时用
    }
    insertChatNode(surface, wrap, atTop ? null : surface.thread, atTop);
    surface.nodes[String(row.messageId)] = wrap;
    surface.messages.push({ kind: "message", messageId: String(row.messageId),
      seq: Number(row.seq) || 0 });
    return wrap;
  }

  // 内联代码：把 `code` 段做成 <code>，其余是 Text 节点（用户数据永不拼进 HTML 标记）
  function appendRichText(host, body) {
    var parts = String(body).split(/(`[^`]+`)/g);
    for (var i = 0; i < parts.length; i++) {
      var piece = parts[i];
      if (!piece) { continue; }
      if (piece.length > 2 && piece.charAt(0) === "`" && piece.charAt(piece.length - 1) === "`") {
        var code = document.createElement("code");
        code.textContent = piece.slice(1, -1);
        host.appendChild(code);
      } else {
        host.appendChild(document.createTextNode(piece));
      }
    }
  }

  // 插入点：默认追加到末尾；`atTop` 时插到第一条消息之前（更早的一页）。
  function insertChatNode(surface, node, before, atTop) {
    if (atTop) {
      var first = surface.thread.querySelector(".rkb-msg, .rkb-act, .rkb-diff, .rkb-approval");
      if (first) { surface.thread.insertBefore(node, first); return; }
    }
    surface.thread.appendChild(node);
  }

  // ---- 滚动钉底（规格 D5 第 3 条 / U02-S13） ----
  function isPinned(surface) {
    return surface.thread.scrollHeight - surface.thread.scrollTop
      - surface.thread.clientHeight < CHAT_JUMP_SLACK;
  }
  function scrollToBottomIfPinned(surface, force) {
    if (force || surface.pinned) {
      surface.thread.scrollTop = surface.thread.scrollHeight;
      surface.pinned = true;
      surface.jump.hidden = true;
    } else {
      surface.jump.hidden = false;
    }
  }
  function scrollAnchor(surface) {
    return { height: surface.thread.scrollHeight, top: surface.thread.scrollTop };
  }
  function restoreScrollAnchor(surface, anchor) {
    surface.thread.scrollTop = anchor.top + (surface.thread.scrollHeight - anchor.height);
  }

  // ---- 状态文案（规格 D7；Q22：绝不来自名字） ----
  function setChatStatus(surface, state, runOrdinal, count) {
    if (!surface.status) { return; }
    var text = STATUS_TEXT[state] || STATUS_TEXT.running;
    if (state === "running_many") {
      text = "运行中 · " + (Number(count) || 0) + " 个 Bot";
    } else if (state === "running" && runOrdinal) { text = "运行中 · t" + runOrdinal; }
    if (state === "queued") { text = "排队中"; }
    surface.status.textContent = text;
    surface.status.dataset.state = state;
    if (state === "failed") { surface.status.title = "这次运行失败了，错误见对话里的提示"; }
    else if (state === "running" || state === "queued") {
      surface.status.title = "当前回合状态（来自 run 事件）";
    } else { surface.status.title = "当前回合状态"; }
  }

  // ---- 输入条（规格 D6 / D4）：一圆钮三态 + 自动长高 ----
  // 图标切换不重写标记（U01b-S29 / 规格 D11：页面里零 HTML 注入）：两个 svg 节点常驻，
  // 只切 `hidden`。`data-icon` 让验收能读到"现在是哪一个"。
  function paintSendIcon(button, isStop) {
    var sendSvg = button.querySelector('svg[data-icon="send"]');
    var stopSvg = button.querySelector('svg[data-icon="stop"]');
    if (!sendSvg || !stopSvg) { return; }
    // SVG 元素没有 `hidden` 属性（那是 HTMLElement 的），所以显式增删**属性**让 CSS
    // `svg[hidden]{display:none}` 生效；否则两块图标会同时画出来（真实浏览器抓到过）。
    if (isStop) {
      sendSvg.setAttribute("hidden", "");
      stopSvg.removeAttribute("hidden");
    } else {
      stopSvg.setAttribute("hidden", "");
      sendSvg.removeAttribute("hidden");
    }
    button.dataset.icon = isStop ? "stop" : "send";
  }

  function autosizeInput(surface) {
    var el = surface.input;
    el.style.height = "auto";
    var next = Math.min(CHAT_MAX_INPUT, Math.max(36, el.scrollHeight));
    el.style.height = next + "px";
    el.style.overflowY = el.scrollHeight > CHAT_MAX_INPUT ? "auto" : "hidden";
  }
  function syncChatComposer(surface) {
    if (!surface || !surface.send) { return; }
    if (surface.tombstone) {
      // U08-S06：墓碑会话没有任何可发送的东西 —— 两个控件都禁用，原因写在 title 里。
      surface.send.classList.remove("stop");
      paintSendIcon(surface.send, false);
      surface.send.disabled = true;
      surface.send.title = TOMBSTONE_TEXT;
      surface.send.setAttribute("aria-label", "这个 Bot 已删除，不能发送");
      surface.input.disabled = true;
      surface.input.title = TOMBSTONE_TEXT;
      surface.input.placeholder = TOMBSTONE_INPUT;
      return;
    }
    // U03：chip 里的提及也算「草稿有内容」（空文字 + 有 chip 不该禁用发送）。
    // 排队中的消息**不算**草稿：回合进行中那颗圆钮必须还是「停止」（否则排了队的用户停不下来），
    // 它只让发送钮在**空闲**时可用 —— 那一按就是「继续发送保留的排队消息」（规格 D8）。
    var hasText = surface.input.value.trim().length > 0 || surface.mentions.length > 0;
    var hasQueue = queueItems(surface).length > 0;
    var connected = Boolean(socket && socket.readyState === 1);
    var isStop = !hasText && surface.running;
    surface.send.classList.toggle("stop", isStop);
    paintSendIcon(surface.send, isStop);
    surface.send.title = isStop ? "停止当前回合" : "发送";
    surface.send.setAttribute("aria-label", isStop ? "停止当前回合" : "发送");
    surface.send.disabled = surface.stopping
      || (!hasText && !surface.running && !hasQueue) || !connected;
    surface.input.disabled = !connected;
    if (!connected) {
      surface.input.title = "已断开：内核没有连着";
    } else if (!hasText && surface.running) {
      surface.input.title = "输入文字可以排队（U03 的开源队列），清空时这里是停止按钮";
    } else {
      surface.input.title = "";
    }
  }

  function sendChatMessage(surface) {
    if (!surface || !socket || socket.readyState !== 1) { return; }
    var text = surface.input.value;
    var mentions = surface.mentions.slice();
    var body = serializeDraft(text, mentions);        // D6：字节就是这里产生的
    if (!body) {
      // 空输入条：如果有被保留的排队消息，这一下就是「继续发送」（D8，停止后保留）
      if (flushQueue(surface, true)) { return; }
      return;
    }
    if (!surface.threadId) {
      // 会话还没解析出来：先解析再发，别把消息丢进虚空
      resolveThread(surface, function (err, threadId) {
        if (!threadId) {
          toast("会话还没有建起来：" + (err ? errorText(err) : "未知原因"));
          return;
        }
        surface.threadId = threadId;
        publishThreadHook();
        sendChatMessage(surface);
      });
      return;
    }
    // D8：回合进行中发送 = 排队（可见位置；绝不静默丢）
    if (surface.running) { enqueueDraft(surface, text, mentions, body); return; }
    var params = { threadId: surface.threadId, body: body };
    var ids = uniqueMentionIds(mentions);
    if (ids.length) { params.mentions = ids; }        // 07 §4.14.1：id 列表，正文带 marker 字节
    var targets = addressedBots(surface, mentions);
    if (!targets.length) {
      toast(surface.kind === "group"
        ? "这个群聊还没有成员，先把 Bot 加进来"
        : "这个会话还没有能接活的 Bot");
      return;
    }
    if (surface.kind !== "bot") {
      // U18：`botIds` 是"这一条派给谁"的完整答案。一个成员时它就是老的那个 `botId`
      // （内核仍然接受），多个时就是群聊的广播。
      var targetIds = [];
      for (var t = 0; t < targets.length; t++) { targetIds.push(String(targets[t].botId)); }
      params.botIds = targetIds;
      params.botId = targetIds[0];
    }
    // 验收接缝（只读）：浏览器脚本用它把「页面产出的字节」与内核落库的字节逐字节对照。
    window.__u03LastSend = {
      threadId: params.threadId, body: body, mentions: params.mentions || []
    };
    clearComposerDraft(surface);
    surface.running = true;
    surface.stopping = false;
    surface.pinned = true;
    setChatStatus(surface, "running", runOrdinalFor(surface));
    syncChatComposer(surface);
    request("thread.send", params, function (err, data) {
      if (err) {
        surface.running = false;
        surface.input.value = text;          // 没发出去就把草稿还回去（不吞用户输入）
        surface.mentions = mentions;
        surface.lastValue = text;
        surface.draft = text;
        renderMentionChips(surface);
        autosizeInput(surface);
        setChatStatus(surface, "idle", null);
        syncChatComposer(surface);
        if (err === "RUN_BUSY") {
          appendSystemChip(surface, "这个 Bot 还有一回合在跑，等它结束再发", true);
        } else {
          appendSystemChip(surface, "消息没有发出去：" + errorText(err), true);
        }
        return;
      }
      if (data && data.run && data.run.runId) { surface.runId = String(data.run.runId); }
      if (data && data.run && data.run.state && !RUN_ACTIVE_STATES[data.run.state]) {
        surface.running = false;
        setChatStatus(surface, "idle", null);
      }
      syncChatComposer(surface);
    });
    // 用户消息先由 `thread.message.created` 事件落地；不等它，气泡在事件到达时出现（同一帧内）。
  }

  function groupMembers(groupId) {
    for (var i = 0; i < railGroups.length; i++) {
      if (String(railGroups[i].groupId) === String(groupId)) {
        var ids = railGroups[i].memberIds ? railGroups[i].memberIds : [];
        var out = [];
        for (var m = 0; m < ids.length; m++) {
          var member = botById(String(ids[m]));
          if (member && !member.deletedAt) { out.push(member); }
        }
        return out;
      }
    }
    return [];
  }

  /** U18：这条消息该由谁回答。
   *
   * **@ 了谁 → 只有他们答；一个都没 @ → 群里所有人都答**（Rakazo 的群聊语义）。
   * 之前不管有没有 @ 都只交给第一个成员：一条「你们好」换来一个回答，看起来像私聊。
   * 仓库会话保持"点名一个"——那里的每个 Bot 都有自己的检出，一次四条会同时开四个工作区。
   */
  function addressedBots(surface, mentions) {
    if (surface.kind === "bot") {
      var own = botById(surface.targetId);
      return own ? [own] : [];
    }
    var mentioned = [];
    var ids = mentions ? uniqueMentionIds(mentions) : [];
    for (var i = 0; i < ids.length; i++) {
      var bot = botById(String(ids[i]));
      if (bot && !bot.deletedAt) { mentioned.push(bot); }
    }
    if (mentioned.length) { return mentioned; }
    if (surface.kind === "group") { return groupMembers(surface.targetId); }
    return repoBots(surface.targetId);
  }

  // 仍保留单数形式给「发给谁」之外的只读调用点（例如状态提示）。
  function addressedBot(surface) {
    var list = addressedBots(surface, null);
    return list.length ? list[0] : null;
  }
  function repoBots(repoId) {
    var out = [];
    for (var i = 0; i < railBots.length; i++) {
      if (String(railBots[i].originRepoId || "") === String(repoId)) { out.push(railBots[i]); }
    }
    return out;
  }
  function runOrdinalFor(surface) {
    return 1;
  }

  /** U18：一个群聊可以同时有**多条**回答（广播），所以"在跑"不再是一个布尔量。
   *
   * `surface.activeRuns` 是 runId → state 的表；`surface.running` 由它派生（见 `syncRunning`）。
   * 否则第一个人答完就会把输入条解锁、把停止按钮变回发送，而另外三个人还在路上。
   */
  function trackRun(surface, runId, state) {
    if (!surface || !runId) { return; }
    if (!surface.activeRuns) { surface.activeRuns = {}; }
    if (RUN_ACTIVE_STATES[state]) { surface.activeRuns[String(runId)] = String(state); }
    else { delete surface.activeRuns[String(runId)]; }
    surface.running = Object.keys(surface.activeRuns).length > 0;
  }

  function activeRunIds(surface) {
    if (!surface || !surface.activeRuns) { return []; }
    return Object.keys(surface.activeRuns);
  }

  function runningCount(surface) { return activeRunIds(surface).length; }

  function stopChatRun(surface) {
    if (!surface || !surface.running || !surface.threadId) { return; }
    surface.stopping = true;
    // U18：广播时有几条在跑就停几条。`thread.interrupt` 只认"最新那一个"，所以先让它停掉最新
    // 的，再把**其余的**逐个 `run.cancel`（终态一律由 `run.updated` 收口，UI 不自己宣布"停了"）。
    var extraRunIds = activeRunIds(surface).slice();
    for (var e = 0; e < extraRunIds.length; e++) {
      (function (runId) {
        request("run.cancel", { runId: runId }, function () { /* 终态由 run.updated 收口 */ });
      }(extraRunIds[e]));
    }
    syncChatComposer(surface);
    request("thread.interrupt", { threadId: surface.threadId }, function (err, data) {
      if (err) {
        surface.stopping = false;
        syncChatComposer(surface);
        appendSystemChip(surface, "浏览器没能停掉这次运行：" + errorText(err), true);
        return;
      }
      if (data && data.interrupted === false) {
        // 内核说这个回合已经不在跑了：终态由 run.updated 决定，这里只解除「正在停」的锁。
        surface.stopping = false;
        syncChatComposer(surface);
      }
      if (data && data.runId) { surface.runId = String(data.runId); }
    });
  }

  function appendSystemChip(surface, text, isError) {
    var chip = document.createElement("span");
    chip.className = "rkb-sys" + (isError ? " err" : "");
    chip.textContent = String(text);
    surface.thread.appendChild(chip);
    scrollToBottomIfPinned(surface, false);
    return chip;
  }

  // ---- 事件接入（规格 D2）：thread.message.* / run.* / agent.tool.* / approval.* ----
  function onChatEvent(frame) {
    var data = frame && frame.data ? frame.data : null;
    if (!data || !data.threadId) { return false; }
    var surface = null;
    for (var key in chatSurfaces) {
      if (chatSurfaces[key].threadId === String(data.threadId)) { surface = chatSurfaces[key]; }
    }
    if (!surface) { return false; }
    surface.pinned = isPinned(surface);
    if (frame.topic === "thread.message.created") {
      renderMessage(surface, data.message, false);
      surface.lastSeq = Math.max(surface.lastSeq, Number(data.message && data.message.seq) || 0);
      surface.empty.hidden = true;
      scrollToBottomIfPinned(surface, false);
      return true;
    }
    if (frame.topic === "thread.message.delta") {
      onAssistantDelta(surface, data);
      return true;
    }
    if (frame.topic === "thread.message.done") {
      finishAssistant(surface, data);
      return true;
    }
    if (frame.topic === "agent.tool.started" || frame.topic === "agent.tool.updated"
        || frame.topic === "agent.tool.done") {
      onToolEvent(surface, frame.topic, data);
      return true;
    }
    if (frame.topic === "approval.requested") {
      renderApproval(surface, data);
      return true;
    }
    if (frame.topic === "approval.resolved") {
      settleApproval(surface, data);
      return true;
    }
    if (frame.topic === "run.started") {
      trackRun(surface, String(data.runId || ""), "running");
      surface.runId = String(data.runId || "");
      setChatStatus(surface, runningCount(surface) > 1 ? "running_many" : "running",
        runOrdinalFor(surface), runningCount(surface));
      syncChatComposer(surface);
      return true;
    }
    if (frame.topic === "run.updated") {
      onRunUpdated(surface, data);
      return true;
    }
    return false;
  }

  function onAssistantDelta(surface, data) {
    var id = String(data.messageId || "");
    if (!id) { return; }
    var node = surface.nodes[id];
    if (!node) {
      var wrap = document.createElement("div");
      wrap.className = "rkb-msg";
      wrap.dataset.messageId = id;
      var who = document.createElement("div");
      who.className = "rkb-bname";
      var bot = data.botId ? botById(String(data.botId)) : null;
      who.textContent = (bot && bot.name) || chatNameFor(surface);
      if (bot) { who.style.color = botColor(bot); }
      var text = document.createElement("div");
      text.className = "rkb-text";
      text.appendChild(document.createTextNode(""));
      wrap.appendChild(who);
      wrap.appendChild(text);
      if (surface.lastDay !== new Date().toDateString()) {
        var d0 = document.createElement("div");
        d0.className = "rkb-day";
        d0.dataset.day = new Date().toDateString();
        d0.textContent = dayLabel(Date.now() / 1000);
        surface.thread.appendChild(d0);
        surface.lastDay = new Date().toDateString();
      }
      surface.thread.appendChild(wrap);
      surface.nodes[id] = wrap;
      surface.messages.push({ kind: "message", messageId: id, seq: Number.MAX_SAFE_INTEGER,
        streaming: true });
      surface.empty.hidden = true;
      // Q03：新气泡本身就把内容撑高了，而真正的文字要等下一帧才写——所以先按**事件进来时**
      // 的钉底状态滚一次（`onChatEvent` 刚读过）；否则下一帧会把这 60px 算成「用户滚上去了」。
      scrollToBottomIfPinned(surface, false);
      node = wrap;
    }
    var body = node.querySelector(".rkb-text");
    if (!body) { return; }
    // U08 D9：流式到的那一刻还没有服务端模型，所以先把 marker 形状的尾巴藏起来再显示；
    // `finishAssistant` 会用 `message.bodyModel` 整段重画，届时 chip 由服务端决定。
    //
    // Q03：**每个 delta 不再各写一次 DOM**。实测（docs/design/issues/Q03-performance.md）一次
    // 60 KB 的回复里 3 000 个 delta 会产生 8 个 60–70 ms 的主线程任务，并把输入延迟推到
    // 144 ms——因为每个 delta 都重算整段守卫文本、写一次 textContent、再读一次 `scrollHeight`
    // 强制布局。现在只把新文本累进缓冲区，**每帧**（rAF）合并写一次、钉一次底；语义不变：
    // 缓冲的仍是整段文本，`finishAssistant` 仍整段交给服务端模型。
    // 每个 delta 只**入队**，不拼接：`buffer + delta` 是 O(已收文本)，3 000 次就是一串二次方拷贝
    // （Q03 实测剩余的两个 50 ms 级任务就是它）。真正的拼接与守卫每帧一次（`flushStreamDeltas`）。
    node.__u08Chunks = node.__u08Chunks || [];
    node.__u08Chunks.push(String(data.delta || ""));
    surface.__deltaDirty = surface.__deltaDirty || [];
    if (surface.__deltaDirty.indexOf(node) < 0) { surface.__deltaDirty.push(node); }
    if (!surface.__deltaFrame) {
      surface.__deltaFrame = requestFrame(function () {
        surface.__deltaFrame = 0;
        flushStreamDeltas(surface);
      });
    }
  }

  // rAF 优先（一帧一次写）；没有 rAF 的环境退回 16 ms 定时器，语义相同。
  var requestFrame = typeof window.requestAnimationFrame === "function"
    ? function (fn) { return window.requestAnimationFrame(fn); }
    : function (fn) { return window.setTimeout(fn, 16); };
  var cancelFrame = typeof window.cancelAnimationFrame === "function"
    ? function (handle) { window.cancelAnimationFrame(handle); }
    : function (handle) { window.clearTimeout(handle); };

  // 把这一帧攒下的 delta 写进各自的气泡，然后**只钉一次底**（每帧一次布局，而不是每个 delta）。
  function flushStreamDeltas(surface) {
    var dirty = surface.__deltaDirty || [];
    surface.__deltaDirty = [];
    // 只处理**还没被 done 接管**的节点（`finishAssistant` 把缓冲区置 null 之后这一帧就没事做了）。
    var live = [];
    for (var i = 0; i < dirty.length; i++) {
      var node = dirty[i];
      if (!node || node.__u08Buffer === undefined || node.__u08Buffer === null) { continue; }
      if (!node.__u08Chunks || !node.__u08Chunks.length) { continue; }
      var body = node.querySelector(".rkb-text");
      if (!body) { continue; }
      live.push([node, body]);
    }
    if (!live.length) { return; }        // 没有新内容就不碰滚动位置（否则会把「不贴底」写成状态）
    // 钉底状态由 `onChatEvent` 在**每个事件进来时**刷新（与 Q03 之前完全一致：那时内容还没长高）。
    // 这里不再二次判定——写在判定之后会把刚长高的距离算进去，永远判定「不贴底」。
    for (var j = 0; j < live.length; j++) {
      var target = live[j][0];
      var host = live[j][1];
      var chunks = target.__u08Chunks || [];
      target.__u08Chunks = [];
      target.__u08Buffer = String(target.__u08Buffer || "") + chunks.join("");
      var last = host.lastChild;
      if (!last || last.nodeType !== 3) {
        last = document.createTextNode("");
        host.appendChild(last);
      }
      last.data = streamSurfaceText(target.__u08Buffer);
    }
    scrollToBottomIfPinned(surface, false);
  }

  function finishAssistant(surface, data) {
    var msg = data.message;
    if (!msg || !msg.messageId) { return; }
    var id = String(msg.messageId);
    var node = surface.nodes[id];
    if (!node) {
      renderMessage(surface, msg, false);
      scrollToBottomIfPinned(surface, false);
      return;
    }
    node.__u08Buffer = null;             // U08 D9：服务端模型接管，流式缓冲区退休
    node.__u08Chunks = null;             // 同一时刻：排队的 delta 一并丢掉（done 之后不再追加）
    var body = node.querySelector(".rkb-text");
    if (body) {
      body.textContent = "";
      renderBodyModel(body, msg.bodyModel, String(msg.body || ""), { markdown: true });
    }
    for (var i = 0; i < surface.messages.length; i++) {
      if (surface.messages[i].messageId === id) {
        surface.messages[i].seq = Number(msg.seq) || surface.messages[i].seq;
        surface.messages[i].streaming = false;
      }
    }
    surface.lastSeq = Math.max(surface.lastSeq, Number(msg.seq) || 0);
    scrollToBottomIfPinned(surface, false);
  }

  function onToolEvent(surface, topic, data) {
    var callId = String(data.callId || "");
    var name = String(data.name || "");
    if (topic === "agent.tool.started") {
      var card = surface.entries["tool:" + callId];
      if (!card) {
        card = toolCardForRun(surface, data.runId);
        var row = document.createElement("div");
        row.className = "rkb-act-row";
        row.dataset.callId = callId;
        var ic = document.createElement("span");
        ic.className = "ic";
        ic.textContent = toolGlyph(name);
        var label = document.createElement("span");
        var code = document.createElement("code");
        code.textContent = name;
        label.appendChild(document.createTextNode(toolLabel(name, data.input) ? "" : "调用 "));
        label.appendChild(code);
        var args = toolLabel(name, data.input);
        if (args) {
          label.appendChild(document.createTextNode(" "));
          var argsCode = document.createElement("code");
          argsCode.textContent = args;
          label.appendChild(argsCode);
        }
        var res = document.createElement("span");
        res.className = "res run";
        res.textContent = TOOL_STATE_TEXT.running;
        row.appendChild(ic);
        row.appendChild(label);
        row.appendChild(res);
        card.body.appendChild(row);
        card.count.textContent = String(card.body.children.length) + " 个";
        surface.entries["tool:" + callId] = card;
      }
    }
    if (topic === "agent.tool.done" || topic === "agent.tool.updated") {
      var entry = surface.entries["tool:" + callId];
      if (!entry) { return; }
      var r = null;
      for (var ri = 0; ri < entry.body.children.length; ri++) {
        if (entry.body.children[ri].dataset.callId === callId) {
          r = entry.body.children[ri];
          break;
        }
      }
      if (!r) { return; }
      var result = r.querySelector(".res");
      var state = String(data.state || "ok");
      result.textContent = TOOL_STATE_TEXT[state] || state;
      result.classList.toggle("run", state === "running");
      result.classList.toggle("err", state === "error" || state === "denied");
      // 工具输出被内核截断时，行上挂一个明确的标记（U02-S22：不靠"整页自由滚动"表达截断）
      if (topic === "agent.tool.done" && data.result
          && typeof data.result === "object" && data.result.truncated === true) {
        var mark = document.createElement("span");
        mark.className = "rkb-trunc";
        mark.textContent = "已截断";
        r.appendChild(mark);
      }
      if (topic === "agent.tool.done" && name === "git.diff") { renderDiffCard(surface, data); }
    }
    scrollToBottomIfPinned(surface, false);
  }

  // 按 `dataset` 找元素：`runId` / `approvalId` 里带 `/`（R05 的 "run/call" 形状），拼进
  // CSS 选择器就得转义；直接扫一遍子节点更稳，也不会因为转义写错而静默返回 null。
  function findByData(host, key, value, selector) {
    var nodes = host.querySelectorAll(selector);
    for (var i = 0; i < nodes.length; i++) {
      if (nodes[i].dataset && nodes[i].dataset[key] === value) { return nodes[i]; }
    }
    return null;
  }

  function toolCardForRun(surface, runId) {
    var existing = findByData(surface.thread, "run", String(runId || ""), ".rkb-act");
    if (existing) {
      return { root: existing, body: existing.querySelector(".rkb-act-b"),
        count: existing.querySelector(".sp") };
    }
    var root = document.createElement("div");
    root.className = "rkb-act";
    root.dataset.run = String(runId || "");
    var head = document.createElement("div");
    head.className = "rkb-act-h";
    head.textContent = "工具调用";
    var sp = document.createElement("span");
    sp.className = "sp";
    sp.textContent = "0 个";
    head.appendChild(sp);
    var body = document.createElement("div");
    body.className = "rkb-act-b";
    root.appendChild(head);
    root.appendChild(body);
    surface.thread.appendChild(root);
    return { root: root, body: body, count: sp };
  }

  // ---- 差异卡（规格 D2）：只从**真实的** git.diff 工具结果里取补丁 ----
  function renderDiffCard(surface, data) {
    // 补丁文本来自工具结果。D04 现在的 `agent.tool.done` 只带结构化 `result`（`exit_code` /
    // `truncated`），**没有** `output`；07 §4.14.2 的载荷允许 `output`，所以这里先按
    // `output` / `result.content` 两种形状读，缺文本就不画卡（不摆假 diff）——规格 §8 登记了
    // 这个帧缺口（U02-S08 因此仍是 todo）。
    var patch = "";
    if (data && typeof data.output === "string" && data.output) { patch = data.output; }
    var result = data && data.result && typeof data.result === "object" ? data.result : null;
    if (!patch && result && typeof result.content === "string") { patch = result.content; }
    if (!patch) { return; }
    var card = findByData(surface.thread, "run", String(data.runId || ""), ".rkb-diff");
    if (card) { return; }
    var wrap = document.createElement("div");
    wrap.className = "rkb-diff";
    wrap.dataset.run = String(data.runId || "");
    var head = document.createElement("div");
    head.className = "rkb-diff-h";
    head.textContent = diffFileOf(patch);
    var stat = document.createElement("span");
    stat.className = "stat";
    stat.textContent = diffStatOf(patch);
    head.appendChild(stat);
    var pre = document.createElement("pre");
    var lines = patch.split("\\n");
    var cap = Math.min(lines.length, 200);            // 大补丁截断，不把整页拖长
    for (var i = 0; i < cap; i++) {
      var line = lines[i];
      var span = document.createElement("span");
      span.className = "l" + (line.indexOf("@@") === 0 ? " hunk"
        : (line.charAt(0) === "+" ? " add" : (line.charAt(0) === "-" ? " del" : "")));
      span.textContent = line;
      pre.appendChild(span);
    }
    if (lines.length > cap) {
      var more = document.createElement("span");
      more.className = "rkb-trunc";
      more.textContent = "已截断（" + lines.length + " 行中的前 " + cap + " 行）";
      pre.appendChild(more);
    }
    wrap.appendChild(head);
    wrap.appendChild(pre);
    surface.thread.appendChild(wrap);
  }
  function diffFileOf(patch) {
    var lines = String(patch).split("\\n");
    for (var i = 0; i < lines.length; i++) {
      if (lines[i].indexOf("+++ ") === 0) { return lines[i].slice(4).replace(/^b\\//, ""); }
    }
    return "补丁";
  }
  function diffStatOf(patch) {
    var plus = 0, minus = 0;
    var lines = String(patch).split("\\n");
    for (var i = 0; i < lines.length; i++) {
      if (lines[i].charAt(0) === "+" && lines[i].indexOf("+++") !== 0) { plus += 1; }
      if (lines[i].charAt(0) === "-" && lines[i].indexOf("---") !== 0) { minus += 1; }
    }
    return "+" + plus + " −" + minus;
  }

  // ---- 审批卡（规格 §7 D-b）：真实的 approval.requested → run.approve ----
  function renderApproval(surface, data) {
    var id = String(data.approvalId || "");
    if (!id) { return; }
    var card = findByData(surface.thread, "approval", id, ".rkb-approval");
    if (card) { return; }
    var wrap = document.createElement("div");
    wrap.className = "rkb-approval";
    wrap.dataset.approval = id;
    wrap.dataset.run = String(data.runId || "");
    var top = document.createElement("div");
    top.className = "top";
    var tag = document.createElement("span");
    tag.className = "rkb-tag wait";
    tag.textContent = "待批";
    top.appendChild(tag);
    top.appendChild(document.createTextNode("运行请求审批"));
    var title = document.createElement("div");
    title.className = "title";
    title.textContent = String(data.tool || "工具调用");
    var meta = document.createElement("div");
    meta.className = "meta";
    var tool = String(data.tool || "工具调用");
    // U16：这一句由**页面**写（中文），因为界面是中文；帧里的 `question` 是给机器看的英文句子
    // （R05 D9 只规定它的内容：工具 + 风险），原样上屏会让一整块中文界面里突然冒出英文。
    if (data.tool) {
      meta.textContent = "这个回合请求执行 " + tool + "，需要你确认"
        + (data.risk ? "（风险：" + String(data.risk) + "）" : "");
    } else {
      meta.textContent = String(data.question || "");
    }
    var acts = document.createElement("div");
    acts.className = "acts";
    var allow = document.createElement("button");
    allow.type = "button";
    allow.className = "rkb-pillbtn primary";
    allow.textContent = "允许";
    var spacer = document.createElement("span");
    spacer.className = "spacer";
    var deny = document.createElement("button");
    deny.type = "button";
    deny.className = "rkb-pillbtn";
    deny.textContent = "拒绝";
    // U17：内核**早就**支持 `scope:"run"`（`run_allows`：本回合后续同类调用不再问），
    // 但卡片从来没送过这个字段，于是每一次 exec.run 都要点一遍「允许」。这是"审批太繁琐"的
    // 真正来源——不是规则太严，是界面只给了最啰嗦的那个答案。
    var always = document.createElement("button");
    always.type = "button";
    always.className = "rkb-pillbtn";
    always.textContent = "本回合不再问";
    always.title = data.tool ? ("这个回合里后续的 " + String(data.tool) + " 调用不再询问")
      : "这个回合里后续同类调用不再询问";
    var decide = function (decision, scope) {
      allow.disabled = true;
      deny.disabled = true;
      always.disabled = true;
      var params = { runId: String(data.runId || ""), approvalId: id, decision: decision };
      if (scope) { params.scope = scope; }
      request("run.approve", params, function (err) {
        if (err) {
          allow.disabled = false;
          deny.disabled = false;
          always.disabled = false;
          appendSystemChip(surface, "审批没有送出去：" + errorText(err), true);
        }
      });
    };
    allow.addEventListener("click", function () { decide("allow"); });
    always.addEventListener("click", function () { decide("allow", "run"); });
    deny.addEventListener("click", function () { decide("deny"); });
    acts.appendChild(allow);
    acts.appendChild(always);
    acts.appendChild(spacer);
    acts.appendChild(deny);
    wrap.appendChild(top);
    wrap.appendChild(title);
    wrap.appendChild(meta);
    wrap.appendChild(acts);
    surface.thread.appendChild(wrap);
    scrollToBottomIfPinned(surface, false);
  }

  function settleApproval(surface, data) {
    var id = String(data.approvalId || "");
    var card = findByData(surface.thread, "approval", id, ".rkb-approval");
    if (!card) { return; }
    card.classList.add("settled");
    var tag = card.querySelector(".rkb-tag");
    if (tag) {
      tag.className = "rkb-tag " + (data.decision === "allow" ? "ok" : "mut");
      tag.textContent = data.decision === "allow" ? "已允许" : "已拒绝";
    }
    var acts = card.querySelector(".acts");
    if (acts) { acts.textContent = ""; }
    var meta = card.querySelector(".meta");
    if (meta) {
      meta.textContent = "决定：" + (data.decision === "allow" ? "允许" : "拒绝")
        + (data.scope === "run" ? "（本回合）" : "（这一次）");
    }
  }

  /** U17：一个回合结束时，它名下的审批卡就不能再显示「待批」。
   *
   * 内核重启后那条 `waiting_approval` 会被启动清扫标成 `interrupted`，但卡片是从事件历史重画的
   * —— 于是屏幕上留着一张**按钮活着、点了没反应**的审批卡（U16 实测到的正是这一幕）。
   * 回合的终态是权威：卡片的按钮必须跟着它失效。 */
  function expireApprovalsForRun(surface, runId, reason) {
    if (!surface || !runId) { return; }
    var cards = surface.thread.querySelectorAll('.rkb-approval[data-run="' + runId + '"]');
    for (var i = 0; i < cards.length; i++) {
      var card = cards[i];
      if (card.classList.contains("settled")) { continue; }
      card.classList.add("settled");
      var tag = card.querySelector(".rkb-tag");
      if (tag) { tag.className = "rkb-tag mut"; tag.textContent = "已失效"; }
      var acts = card.querySelector(".acts");
      if (acts) { acts.textContent = ""; }
      var meta = card.querySelector(".meta");
      if (meta) { meta.textContent = reason || "这个回合已经结束，这条审批不再有效"; }
    }
  }

  function onRunUpdated(surface, data) {
    var state = String(data.state || "");
    if (RUN_ACTIVE_STATES[state]) {
      trackRun(surface, String(data.runId || ""), state);
      if (data.runId) { surface.runId = String(data.runId); }
      var many = runningCount(surface) > 1;
      setChatStatus(surface,
        state === "waiting_approval" ? "waiting_approval" : (many ? "running_many" : "running"),
        runOrdinalFor(surface), runningCount(surface));
      syncChatComposer(surface);
      return;
    }
    // 终态：这个 run 离开活跃集合；**全部**结束才算"停了"（规格 D6：由内核说了算）
    trackRun(surface, String(data.runId || ""), state);
    var wasStopping = surface.stopping;
    if (runningCount(surface) > 0) {
      // 广播里还有别的 Bot 在答：状态跟着剩下的人走，输入条保持"停止"而不是"发送"。
      setChatStatus(surface, "running_many", runOrdinalFor(surface), runningCount(surface));
      syncChatComposer(surface);
      return;
    }
    surface.running = false;
    surface.stopping = false;
    if (state === "failed") {
      setChatStatus(surface, "failed", null);
      expireApprovalsForRun(surface, String(data.runId || ""), "这个回合失败了，这条审批不再有效");
      var code = data.errorCode ? String(data.errorCode) : "";
      surface.failedRunId = data.runId ? String(data.runId) : null;   // D9：重试控件要它
      renderRunFailure(surface, code, surface.failedRunId);
    } else if (state === "cancelled") {
      setChatStatus(surface, "cancelled", null);
      appendSystemChip(surface, "已停止当前回合 · 工作流与排队消息保留", false);
    } else if (state === "interrupted") {
      setChatStatus(surface, "interrupted", null);
      appendSystemChip(surface, "上次运行被中断（内核重启过）", true);
      expireApprovalsForRun(surface, String(data.runId || ""),
        "内核重启过，这个回合已被中断，这条审批不再有效");
    } else {
      setChatStatus(surface, "idle", null);
    }
    if (wasStopping) { /* 停止请求已被内核以终态确认，不再重复提示 */ }
    // U03 D8：终态后的排队规则。用户主动停止 → 保留（不自动发）；其余终态 → 发队头。
    if (state === "cancelled") { markQueueHeld(surface); }
    else { flushQueue(surface); }
    syncChatComposer(surface);
    scrollToBottomIfPinned(surface, false);
  }

  // ---- 断线重连补齐（规格 D8 / U02-S19 的反面：B7 断连期间漏消息） ----
  function resyncChat(surface) {
    if (!socket || socket.readyState !== 1) { return; }
    if (!surface.threadId) { loadChat(surface); return; }
    subscribeThread(surface.threadId);
    var wall = Date.now() + 15000;
    var pull = function () {
      request("thread.read", { threadId: surface.threadId, afterSeq: surface.lastSeq,
        limit: CHAT_PAGE }, function (err, data) {
        if (err || !data) { return; }
        var rows = Array.isArray(data.messages) ? data.messages : [];
        for (var i = 0; i < rows.length; i++) {
          var row = rows[i];
          var seq = Number(row.seq) || 0;
          if (seq <= surface.lastSeq) { continue; }        // 幂等：重复的一页不重复插入
          if (surface.nodes[String(row.messageId)]) {
            surface.lastSeq = Math.max(surface.lastSeq, seq);
            continue;
          }
          renderMessage(surface, row, false);
          if (surface.nodes[String(row.messageId)]) {
            surface.lastSeq = Math.max(surface.lastSeq, seq);
            continue;
          }
        }
        if (rows.length) {
          surface.empty.hidden = true;
          scrollToBottomIfPinned(surface, false);
          syncChatComposer(surface);
        }
        if (data.hasMore === true && Date.now() < wall) { pull(); }
      });
    };
    pull();
  }

  // ---- 验收接缝（只读/只用于模拟断网，不改产品行为） ----
  // 验收要看「重连按 seq 补齐」就得能在同一个页面里造出断线：点「重连」不会断 WS，所以这里
  // 暴露一个 close 钩子；`__u02ThreadId` 让验收的第二条连接写进**同一个**会话。
  window.__u02Drop = function () {
    if (socket) {
      try { socket.onclose = null; socket.onerror = null; socket.close(); } catch (e) { /* 已关 */ }
      fail();
    }
  };
  function publishThreadHook() {
    window.__u02ThreadId = chatSurface ? chatSurface.threadId : null;
    window.__u02Surface = chatSurface ? chatSurface.kind : null;
  }

  // ---- 表面事件接线（一次，不随会话切换重复绑） ----
  (function wireChatSurfaces() {
    function bindSurface(surface) {
      surface.input.addEventListener("input", function () {
        applyCaretDelta(surface);                 // U03 D2：chip 的锚点跟着文本编辑走
        surface.draft = surface.input.value;
        syncMentionTrigger(surface);              // U03 D3：`@query` → 候选面板
        autosizeInput(surface);
        syncChatComposer(surface);
      });
      // U03 的键盘规则先注册：命中候选面板/空输入框退格时用 stopImmediatePropagation 吃掉事件，
      // 下面的「回车发送」就不会也执行（不然选人同时会把半截消息发出去）。
      surface.input.addEventListener("keydown", function (ev) {
        if (ev.isComposing) { return; }
        var open = surface.pick && !surface.pick.hidden;
        if (ev.key === "Escape" && open) {
          ev.preventDefault();
          ev.stopImmediatePropagation();
          closeMentionPicker(surface);           // D3：Esc 只关面板，不插入（已输入的文字保留）
          return;
        }
        if (open && (ev.key === "ArrowDown" || ev.key === "ArrowUp")) {
          ev.preventDefault();
          ev.stopImmediatePropagation();
          var rows = pickerVisibleRows(surface);
          if (!rows.length) { return; }
          surface.pickIndex = ev.key === "ArrowDown"
            ? (surface.pickIndex + 1) % rows.length
            : (surface.pickIndex <= 0 ? rows.length - 1 : surface.pickIndex - 1);
          highlightPickerRow(surface);
          return;
        }
        if (open && (ev.key === "Enter" || ev.key === "Tab")) {
          var list = pickerVisibleRows(surface);
          var chosen = surface.pickIndex >= 0 && list[surface.pickIndex]
            ? list[surface.pickIndex] : (list.length ? list[0] : null);
          if (chosen) {
            ev.preventDefault();
            ev.stopImmediatePropagation();
            chosen.click();                      // 插入走同一个入口（含 10 个上限的诚实拒绝）
          }
          return;
        }
        if (ev.key === "Backspace" && !surface.input.value && surface.mentions.length
            && (surface.input.selectionStart === 0
              || surface.input.selectionStart === surface.input.selectionEnd)) {
          // D2：chip 是**一个整 token** —— 空输入框里退格删掉最后一个 chip，不partial 编辑
          ev.preventDefault();
          ev.stopImmediatePropagation();
          surface.mentions.pop();
          renderMentionChips(surface);
          syncChatComposer(surface);
          return;
        }
      });
      surface.input.addEventListener("keydown", function (ev) {
        if (ev.key !== "Enter" || ev.isComposing) { return; }
        if (ev.shiftKey) { return; }                    // Shift+Enter = 换行（U02-S15）
        ev.preventDefault();
        if (surface.running && !surface.input.value.trim()) { stopChatRun(surface); return; }
        sendChatMessage(surface);
      });
      surface.send.addEventListener("click", function () {
        if (surface.send.classList.contains("stop")) { stopChatRun(surface); return; }
        sendChatMessage(surface);
      });
      // U03 D3：面板关闭的三个入口——点外面、输入框失焦、Esc（Esc 在 keydown 里）。
      // `mousedown` 的 preventDefault 让面板内的点击不会先把焦点丢回 body（否则 click 打空）。
      if (surface.pick) {
        surface.pick.addEventListener("mousedown", function (ev) { ev.preventDefault(); });
        document.addEventListener("click", function (ev) {
          if (surface.pick.hidden) { return; }
          if (surface.pick.contains(ev.target) || ev.target === surface.input) { return; }
          closeMentionPicker(surface);
        });
      }
      surface.input.addEventListener("blur", function () { closeMentionPicker(surface); });
      var jumpBtn = surface.jump.querySelector("button");
      if (jumpBtn) {
        jumpBtn.addEventListener("click", function () {
          surface.pinned = true;
          surface.thread.scrollTop = surface.thread.scrollHeight;
          surface.jump.hidden = true;
        });
      }
      surface.thread.addEventListener("scroll", function () {
        var pinned = isPinned(surface);
        if (pinned === surface.pinned) { return; }
        surface.pinned = pinned;
        surface.jump.hidden = pinned;
      });
      syncChatComposer(surface);
    }
    bindSurface(chatSurfaces.bot);
    bindSurface(chatSurfaces.group);
    bindSurface(chatSurfaces.repo);

    // 右栏 tabs：`.on` 是唯一的显隐开关（规格 D9）
    var tabs = document.querySelectorAll("#bot-tabs .rkb-tab");
    for (var i = 0; i < tabs.length; i++) {
      tabs[i].addEventListener("click", function () {
        for (var j = 0; j < tabs.length; j++) {
          var on = tabs[j] === this;
          tabs[j].classList.toggle("on", on);
          if (on) { tabs[j].setAttribute("aria-current", "page"); }
          else { tabs[j].removeAttribute("aria-current"); }
        }
        var panes = document.querySelectorAll("#bot-panel .rkb-pane");
        for (var k = 0; k < panes.length; k++) {
          panes[k].classList.toggle("on", panes[k].dataset.rpane === this.dataset.rtab);
        }
        if (chatSurface && chatSurface.kind === "bot") { renderBotPanel(chatSurface); }
      });
    }
  }());

  // ---- 右栏内容（规格 D9）：有帧就用真数据，没帧就说清楚 ----
  function panelCard(host, title, sub) {
    var card = document.createElement("div");
    card.className = "rkb-card";
    var head = document.createElement("div");
    head.className = "rkb-card-h";
    head.textContent = title;
    if (sub) {
      var s = document.createElement("span");
      s.className = "subc";
      s.textContent = sub;
      head.appendChild(s);
    }
    var body = document.createElement("div");
    body.className = "rkb-card-b";
    card.appendChild(head);
    card.appendChild(body);
    host.appendChild(card);
    return body;
  }
  function kvRow(host, key, value) {
    var row = document.createElement("div");
    row.className = "rkb-kv";
    var k = document.createElement("span");
    k.className = "k";
    k.textContent = key;
    var v = document.createElement("span");
    v.className = "v";
    v.textContent = String(value);
    row.appendChild(k);
    row.appendChild(v);
    host.appendChild(row);
    return row;
  }
  function emptyCard(host, title, body) {
    var box = document.createElement("div");
    box.className = "rkb-empty";
    if (title) {
      var t = document.createElement("div");
      t.className = "t2";
      t.textContent = title;
      box.appendChild(t);
    }
    box.appendChild(document.createTextNode(body));
    host.appendChild(box);
    return box;
  }

  function renderBotPanel(surface) {
    if (!surface || surface.kind !== "bot") { return; }
    var bot = botById(surface.targetId);
    var pane = document.querySelector("#bot-panel .rkb-pane.on");
    var which = pane ? pane.dataset.rpane : "ws";
    // U12：`provider.list` + `settings.get` 是模型那两行的真值；面板出现就取一次。
    if (typeof mpLoad === "function") { mpLoad(); }
    if (which === "ws") { renderWsPane(surface, bot, pane); return; }
    if (which === "mem") { renderMemPane(surface, bot, pane); return; }
    if (which === "settings") { renderSettingsPane(surface, bot, pane); return; }
    // 提交 / 例程 / 应用：没有帧的就说没有，不编行
    var copy = {
      subs: ["提交", "提交属于 U05：内核还没有 submission.list 帧",
        "这里会显示这个工作流的提交、轮次和评审决定。现在没有可读的帧，本页不摆假数据。"],
      routines: ["例程", "例程属于 M5",
        "例程会定时/事件触发这个 Bot 开工，运行历史也记在它名下。内核还没有例程读帧。"],
      apps: ["Apps & integrations", "",
        "内置 Agent 运行时已在用；Git 平台适配器 / MCP 属于 M5 设计线。"]
    }[which] || ["右侧栏", "", "这个页签还没有内容。"];
    pane.textContent = "";
    var body = panelCard(pane, copy[0]);
    emptyCard(body, copy[1], copy[2]);
  }

  function renderWsPane(surface, bot, pane) {
    pane.textContent = "";
    if (!bot) {
      var none = panelCard(pane, "工作区");
      emptyCard(none, "Bot 已不在名册里", "名册里找不到这个 Bot，工作区无法查询。");
      return;
    }
    var mem = panelCard(pane, "工作区 = Bot 的 computer", "memory");
    kvRow(mem, "Bot", bot.name || "");
    kvRow(mem, "角色", roleLabel(bot.role));
    kvRow(mem, "权限", bot.permission || "");
    if (bot.provider) { kvRow(mem, "provider", bot.provider); }
    if (bot.model) { kvRow(mem, "model", bot.model); }
    var repoId = bot.originRepoId ? String(bot.originRepoId) : "";
    if (!repoId) {
      emptyCard(
        mem,
        "",
        "这个 Bot 没有关联仓库：它在自己的记忆工作区里干活，还没有 git worktree。",
      );
    }
    var wt = panelCard(pane, "git worktree", "worktree.list");
    var wtBody = wt;
    if (!repoId) {
      emptyCard(wtBody, "没有仓库", "绑定仓库并新建 Bot 之后，这里会显示它的 worktree。");
      return;
    }
    kvRow(wtBody, "状态", "读取中…");
    request("worktree.list", { repoId: repoId }, function (err, data) {
      wtBody.textContent = "";
      if (err) {
        emptyCard(wtBody, "读不到工作区", errorText(err));
        return;
      }
      var rows = Array.isArray(data) ? data : [];
      var mine = null;
      for (var i = 0; i < rows.length; i++) {
        if (String(rows[i].botId || "") === String(bot.botId)) { mine = rows[i]; }
      }
      if (!mine && rows.length > 0) { mine = rows[0]; }
      if (!mine) {
        emptyCard(wtBody, "还没有分配工作区",
          "派活或发消息之后，内核会为这个 Bot 准备 worktree。");
        return;
      }
      kvRow(wtBody, "分支", mine.branch || "");
      kvRow(wtBody, "路径", mine.path || "");
      kvRow(wtBody, "状态", mine.state || "");
    });
    var outs = panelCard(pane, "本工作流产出");
    var sess = kvRow(outs, "会话", "读取中…");
    if (surface.threadId) {
      request("session.get", { threadId: surface.threadId }, function (err, data) {
        sess.textContent = "";
        var k = document.createElement("span");
        k.className = "k";
        k.textContent = "会话";
        var v = document.createElement("span");
        v.className = "v";
        v.textContent = err ? errorText(err) : (data ? String(data.state || "") : "还没有会话");
        sess.appendChild(k);
        sess.appendChild(v);
      });
    } else {
      sess.textContent = "";
      var k2 = document.createElement("span");
      k2.className = "k";
      k2.textContent = "会话";
      var v2 = document.createElement("span");
      v2.className = "v";
      v2.textContent = "还没有会话";
      sess.appendChild(k2);
      sess.appendChild(v2);
    }
  }

  function renderMemPane(surface, bot, pane) {
    pane.textContent = "";
    if (!bot) {
      var none = panelCard(pane, "记忆");
      emptyCard(none, "Bot 已不在名册里", "没有可读的 charter。");
      return;
    }
    var body = panelCard(pane, "Charter");
    var box = document.createElement("div");
    box.className = "rkb-charter";
    box.textContent = "读取中…";
    body.appendChild(box);
    request("memory.charter.get", { botId: bot.botId }, function (err, data) {
      if (err) {
        box.textContent = "";
        emptyCard(body, "读不到 charter", errorText(err));
        return;
      }
      box.textContent = String(data && data.content ? data.content : "（还没有 charter）");
    });
    var ctx = panelCard(pane, "规范层与上下文");
    emptyCard(
      ctx,
      "",
      "仓库层的 AGENTS.md / README.md 注入属于 U04 的仓库视图；这里只显示 Bot 自己的 charter。",
    );
  }

  var BOT_APPROVAL_TEXT = { never: "从不询问", auto: "自动", ask: "询问" };

  /** U17：Bot 详情里的「审批模式」行——点开就是那三个值，写 `bot.update`。 */
  function botApprovalRow(host, bot) {
    var row = document.createElement("div");
    row.className = "kv rkb-rowbtn";
    row.setAttribute("role", "button");
    row.tabIndex = 0;
    row.dataset.botApproval = String(bot.botId || "");
    var k = document.createElement("span");
    k.className = "k";
    k.textContent = "审批模式";
    var v = document.createElement("span");
    v.className = "v";
    var current = String(bot.approvalMode || "ask");
    v.textContent = (BOT_APPROVAL_TEXT[current] || current) + " ›";
    row.appendChild(k);
    row.appendChild(v);
    var open = function () {
      var next = current === "ask" ? "auto" : (current === "auto" ? "never" : "ask");
      // 三态循环而不是弹菜单：一个 3 值枚举用点击轮换比再开一层弹层更快，也不新增焦点陷阱。
      row.setAttribute("aria-label", "审批模式：" + (BOT_APPROVAL_TEXT[current] || current)
        + "，点一下切到 " + BOT_APPROVAL_TEXT[next]);
      request("bot.update", { botId: String(bot.botId || ""), approvalMode: next },
        function (err) {
          if (err) { toast("改审批模式失败：" + errorText(err)); return; }
          bot.approvalMode = next;
          current = next;
          v.textContent = (BOT_APPROVAL_TEXT[next] || next) + " ›";
          row.setAttribute("aria-label", "审批模式：" + (BOT_APPROVAL_TEXT[next] || next));
        });
    };
    row.addEventListener("click", open);
    row.addEventListener("keydown", function (ev) {
      if (ev.key === "Enter" || ev.key === " ") { ev.preventDefault(); open(); }
    });
    row.setAttribute("aria-label", "审批模式：" + (BOT_APPROVAL_TEXT[current] || current));
    row.title = "点一下切换：从不询问 / 自动 / 询问";
    host.appendChild(row);
  }

  function renderSettingsPane(surface, bot, pane) {
    pane.textContent = "";
    // U12（规格 D2）：右栏的两行 `模型 <current> ›` / `推理等级 <current> ›`。
    // 它们与对话框底行**写同一把键**（settings.defaultProvider/defaultModel/defaultReasoning），
    // 所以两处显示永远一致；这里不引入第二个模型存储。
    var models = panelCard(pane, MP_UI.panelTitle, MP_UI.panelSub);
    mpPanelRow(models, MP_UI.model, "model");
    mpPanelRow(models, MP_UI.reasoning, "reasoning");
    var modelsNote = document.createElement("div");
    modelsNote.className = "mp-panel-note";
    modelsNote.textContent = MP_UI.panelNote;
    models.appendChild(modelsNote);
    // 没有提供商（或全都读不出密钥）时，光有一行「还没有模型提供商」不够：给一条真能走的路。
    var addProvider = document.createElement("button");
    addProvider.type = "button";
    addProvider.className = "mp-link mp-panel-add";
    addProvider.textContent = MP_UI.panelAdd;
    addProvider.hidden = true;
    addProvider.addEventListener("click", function () { mpOpenSettingsModel(); });
    models.appendChild(addProvider);
    mpPaintPanelRows();
    var body = panelCard(pane, "权限与评审");
    if (bot) {
      kvRow(body, "权限", bot.permission || "");
      // U17：这一行以前是**只读**的 kvRow —— 于是每个 Bot 都被永久钉在创建时的那个模式上，
      // 全局「审批模式 = 自动」也只播种新 Bot。用户抱怨"审批太繁琐"的根因之一就在这里：
      // 想要少问，界面上根本没有开关。`bot.update {approvalMode}` 早就支持。
      botApprovalRow(body, bot);
    }
    var repoId = bot && bot.originRepoId ? String(bot.originRepoId) : "";
    var policy = kvRow(body, "本仓库评审策略", repoId ? "读取中…" : "（没有关联仓库）");
    if (repoId) {
      request("repo.get", { repoId: repoId }, function (err, data) {
        policy.textContent = "";
        var k = document.createElement("span");
        k.className = "k";
        k.textContent = "本仓库评审策略";
        var v = document.createElement("span");
        v.className = "v";
        v.textContent = err ? errorText(err) : String((data && data.reviewPolicy) || "—");
        policy.appendChild(k);
        policy.appendChild(v);
      });
    }
    var note = panelCard(pane, "修改设置");
    // U12：模型与推理档位现在就**在**上面那两行里选，这段话不能再写着"只读"（Q13：页面不能
    // 一边让用户点，一边说这里只读）。
    emptyCard(note, "模型在这里选，其余在 设置 里",
      "默认模型与推理档位就是上面那两行；权限、评审策略与提供商本身在 设置 里改。");
  }

  // ---- 兼容层：U01a 的壳断言按这几个 id 读「这个 Bot / 群聊 / 仓库」 ----
  function chatOpenForSelection() {
    if (!selection) { chatSurface = null; return; }
    var name = "";
    if (selection.kind === "bot") {
      var bot = botById(selection.id);
      name = bot ? String(bot.name || "") : "";
      openChat("bot", selection.id, name);
      if (typeof renderBotPanel === "function" && chatSurface) { renderBotPanel(chatSurface); }
    } else if (selection.kind === "group") {
      var group = null;
      for (var i = 0; i < railGroups.length; i++) {
        if (String(railGroups[i].groupId) === selection.id) { group = railGroups[i]; break; }
      }
      name = group ? String(group.name || "") : "";
      var members = group && group.memberIds ? group.memberIds : [];
      renderGroupPill(group, members, name);
      openChat("group", selection.id, name);
      updateRouteLabel(chatSurfaces.group);
    } else if (selection.kind === "repo") {
      var repo = null;
      for (var j = 0; j < railRepos.length; j++) {
        if (String(railRepos[j].repoId) === selection.id) { repo = railRepos[j]; break; }
      }
      openChat("repo", selection.id, repo ? String(repo.name || "") : "仓库");
      updateRouteLabel(chatSurfaces.repo);
    }
  }

  function renderGroupPill(group, members, name) {
    var gav = document.getElementById("grp-gav");
    gav.textContent = "";
    gav.dataset.members = String(members.length);
    for (var i = 0; i < Math.min(2, members.length); i++) {
      gav.appendChild(
        makeBotAvatar(botById(String(members[i])) || { botId: String(members[i]) }, true));
    }
    document.getElementById("gi-name").textContent = name;
    var names = [];
    for (var k = 0; k < members.length; k++) {
      var bot = botById(String(members[k]));
      names.push(bot && bot.name ? String(bot.name) : String(members[k]));
    }
    document.getElementById("gi-members").textContent = names.length
      ? names.join(" · ") : "还没有成员";
    document.getElementById("gp-meta").textContent = "群聊 · " + members.length + " 个成员"
      + (members.length ? "" : " · 未关联仓库");
    if (!members.length) {
      document.getElementById("grp-input").placeholder = "这个群聊还没有成员";
    }
  }

  // 选中的唯一入口（click 与 Enter/Space 走同一条路，规格 D3）。
  function selectRail(kind, id, name) {
    selection = { kind: kind, id: String(id || "") };
    if (kind === "bot") {
      renderBotView(selection.id);
      mainPane.dataset.view = "bot";
    } else if (kind === "group") {
      renderGroupView(selection.id);
      mainPane.dataset.view = "group";
    } else {
      var repo = null;
      for (var i = 0; i < railRepos.length; i++) {
        if (String(railRepos[i].repoId) === selection.id) { repo = railRepos[i]; break; }
      }
      renderRepoView(repo);
      applyRepoTab("bots");   // 规格 D2：仓库视图每次从 Bots 开始（默认 tab）
      mainPane.dataset.view = "repo";
      // 一次选择，两个界面：M3 工作台的面板跟着同一个仓库走（规格 D3）。
      selectRepo(selection.id, name || (repo ? String(repo.name || "") : ""));
      // U04：`applyRepoTab("bots")` 发生在 selectRepo **之前**（那时还没有 selectedRepoId），
      // 所以 chrome 与 Bots 页的读帧在这里补一次；深链（`?page=`）也在选中之后才有效。
      if (typeof u04EnterPage === "function") { u04EnterPage("bots"); }
      // 计数属于 chrome：选中仓库就取一次候选，tab 上的数字不必等用户点进 PR 页。
      if (typeof u04LoadPulls === "function") { u04LoadPulls(); }
      if (typeof u04ApplyDeepLink === "function") { u04ApplyDeepLink(); }
    }
    applyRailSelection();
    if (typeof applySideState === "function") { applySideState(); }
    // U02：选中即打开会话（同一入口也用于断连后的重放）
    if (typeof chatOpenForSelection === "function") { chatOpenForSelection(); }
  }

  function applyRepoTab(tab) {
    var tabs = document.querySelectorAll("#repo-tabs .repo-tab");
    // U05：提交页是 Pull requests 的子页，视觉上保持 Pull requests 选中（不是第 9 个 tab）。
    var visual = tab === "submission" ? "pulls" : tab;
    for (var i = 0; i < tabs.length; i++) {
      var on = tabs[i].dataset.tab === visual;
      tabs[i].classList.toggle("on", on);
      tabs[i].setAttribute("aria-selected", on ? "true" : "false");
    }
    viewRepo.dataset.tab = tab;
    if (typeof u04EnterPage === "function") { u04EnterPage(tab); }
    // U01b：右栏收起是**按界面**记的（Bot 对话 / Code 页各一份，原型 D21 的裁决）。
    if (typeof applySideState === "function") { applySideState(); }
  }

  // 键盘：行是原生 <button>，Enter/Space 由平台给出；这里只加「方向键在左栏里走」。
  // 顺序 = 文档顺序（分组头 → 它的行 → 下一分组 → 群聊 → 仓库），到两端夹住不环绕（规格 D8）。
  function railFocusables() {
    return Array.prototype.slice.call(
      railEl.querySelectorAll(".folder-h, .cbot, .cgroup, .crepo"));
  }

  railEl.addEventListener("keydown", function (ev) {
    if (ev.key !== "ArrowDown" && ev.key !== "ArrowUp") { return; }
    // U01b-S12：Alt+↑/↓ 是**排序**手势（见 U01b 段），这里不动焦点，否则一次按键两件事。
    if (ev.altKey) { return; }
    var items = railFocusables();
    var at = items.indexOf(document.activeElement);
    if (at < 0) { return; }
    var next = ev.key === "ArrowDown" ? Math.min(items.length - 1, at + 1)
      : Math.max(0, at - 1);
    if (next === at) { return; }
    ev.preventDefault();
    items[next].focus();
  });

  document.getElementById("repo-tabs").addEventListener("click", function (ev) {
    var target = ev.target;
    while (target && !(target.dataset && target.dataset.tab)) { target = target.parentNode; }
    if (target && target.dataset && target.dataset.tab) { applyRepoTab(target.dataset.tab); }
  });

  // =========================================================================
  // U01b · shell part B（规格 docs/design/issues/U01b-shell-motion.md）
  // -------------------------------------------------------------------------
  // 五块：拖拽 + FLIP / `+` 菜单 / 四个居中弹窗 / 右栏收起 / toast。
  // 三条纪律：
  //   1. 每个写动作都走**真帧**（bot.create / folder.create / group.create +
  //      group.members.add / repo.bind / bot.update），UI 只反映内核的应答。内核**没有**的
  //      帧（同列排序、把 Bot 拖出分组、群聊/仓库排序）不做本地假持久化：还原 + 如实说明
  //      （规格 §2 D3 / §7；PR 里登记为 D04 缺口）。
  //   2. FLIP 逐值抄原型（P:2719–2741）：内联 transform，.18s cubic-bezier(.2,.8,.2,1)，
  //      260ms 清场。**不要**改成 CSS 类，否则同一段动效会有两套实现。
  //   3. 用户数据只进 textContent（不把用户数据拼进 HTML，doc 11 §12）。
  // =========================================================================
  var DRAG_ROW_SELECTOR = ".cbot, .cgroup, .crepo";
  var FLIP_MS = 260;          // 原型：清理内联样式的时间
  var FLIP_EASE = "transform .18s cubic-bezier(.2,.8,.2,1)";   // 原型 P:2733
  var DRAG_CLASS = "dragging";
  var dragItem = null;        // 正在拖的行（FLIP 集合与 drop 判定都用它）
  var dragOrigin = null;      // {parent, next}：drop 被拒时原位还原的锚点
  var suppressClickUntil = 0; // 拖完之后 300ms 内不认 click（U01b-S11）
  var railBusy = false;       // 一次只发一个写帧（防连环拖撞车）
  var railRevertTimer = null; // 不支持持久化的移动：稍后还原（让用户先看见动效）

  function rowKind(row) {
    if (!row || !row.classList) { return ""; }
    if (row.classList.contains("cbot")) { return "bot"; }
    if (row.classList.contains("cgroup")) { return "group"; }
    if (row.classList.contains("crepo")) { return "repo"; }
    return "";
  }

  function rowRenderKind(kind) {
    if (kind === "bot") { renderRailBots(); }
    else if (kind === "group") { renderRailGroups(); }
    else if (kind === "repo") { renderRailRepos(); }
  }

  function clearRevertTimer() {
    if (railRevertTimer) { clearTimeout(railRevertTimer); railRevertTimer = null; }
  }

  // 不支持持久化的移动：先让动效跑完，再把 DOM 还原成内核的真值（+ 一句人话）。
  function scheduleRailRevert(kind, message) {
    clearRevertTimer();
    toast(message);
    railRevertTimer = setTimeout(function () {
      railRevertTimer = null;
      rowRenderKind(kind);
    }, 620);
  }

  // ---- FLIP（原型 P:2713–2741 的逐行移植） ----
  function captureRowPositions() {
    var map = [];
    var rows = railEl.querySelectorAll(DRAG_ROW_SELECTOR);
    for (var i = 0; i < rows.length; i++) {
      map.push({ el: rows[i], rect: rows[i].getBoundingClientRect() });
    }
    return map;
  }

  function playRowFlip(before) {
    var moved = [];
    for (var i = 0; i < before.length; i++) {
      var el = before[i].el;
      if (!el.isConnected || el === dragItem) { continue; }
      var now = el.getBoundingClientRect();
      var dx = before[i].rect.left - now.left;
      var dy = before[i].rect.top - now.top;
      if (Math.abs(dx) < 0.5 && Math.abs(dy) < 0.5) { continue; }
      el.style.transition = "none";
      el.style.transform = "translate(" + dx + "px," + dy + "px)";
      void el.offsetWidth;   // 先把「反位」提交，再把它动画掉
      moved.push(el);
    }
    if (!moved.length) { return; }
    requestAnimationFrame(function () {
      for (var j = 0; j < moved.length; j++) {
        moved[j].style.transition = FLIP_EASE;
        moved[j].style.transform = "";
      }
    });
    setTimeout(function () {
      for (var k = 0; k < moved.length; k++) {
        moved[k].style.transition = "";
        moved[k].style.transform = "";
      }
    }, FLIP_MS);
  }

  // 插入点跟着指针：指针在行中线以上 → 插到它前面（原型 dragAfterElement，P:2704–2711）
  function dragAfterElement(container, y, selector) {
    var els = container.querySelectorAll(":scope > " + selector + ":not(.dragging)");
    var closest = { offset: Number.NEGATIVE_INFINITY, element: null };
    for (var i = 0; i < els.length; i++) {
      var box = els[i].getBoundingClientRect();
      var offset = y - box.top - box.height / 2;
      if (offset < 0 && offset > closest.offset) { closest = { offset: offset, element: els[i] }; }
    }
    return closest.element;
  }

  function clearDropHover() {
    var hits = railEl.querySelectorAll(".drop-hover");
    for (var i = 0; i < hits.length; i++) { hits[i].classList.remove("drop-hover"); }
  }

  // 分组计数跟着 DOM 走（原型 updateFolderCounts，P:2743–2749）：拖完立刻对，不靠重渲染。
  function updateFolderCounts() {
    var folders = railSections.bot.nodes.list.querySelectorAll(".bot-folder");
    for (var i = 0; i < folders.length; i++) {
      var body = folders[i].querySelector(".folder-body");
      var cnt = folders[i].querySelector(".fcnt");
      if (body && cnt) {
        cnt.textContent = String(body.querySelectorAll(".cbot").length);
      }
      var hint = body ? body.querySelector("[data-rail-empty-hint]") : null;
      var n = body ? body.querySelectorAll(".cbot").length : 0;
      if (hint && n > 0) { body.removeChild(hint); }
      else if (!hint && body && n === 0) {
        var fresh = document.createElement("div");
        fresh.className = "grp-hint";
        fresh.dataset.railEmptyHint = "1";
        fresh.textContent = "空分组";       // 原型 :2681
        body.appendChild(fresh);
      }
    }
  }

  function markDropHover(container) {
    clearDropHover();
    container.classList.add("drop-hover");
    var folder = container.closest ? container.closest(".bot-folder") : null;
    if (folder) { folder.classList.add("drop-hover"); }
  }

  // 这个节点能不能当作这一类行的落点（跨类型一律拒绝，原型 P:2796–2805 的类型守门）
  function resolveDropContainer(node, kind) {
    while (node && node !== railEl) {
      if (node.classList) {
        if (kind === "bot" && node.classList.contains("folder-body")) { return node; }
        if (kind === "bot" && node.classList.contains("bot-folder")) {
          var inner = node.querySelector(".folder-body");
          if (inner) { return inner; }
        }
        if (kind === "group" && node.classList.contains("crail-list")
            && node.id === "rail-groups-list") { return node; }
        if (kind === "repo" && node.classList.contains("crail-list")
            && node.id === "rail-repos-list") { return node; }
        if (kind === "bot" && node.id === "rail-bots-list") { return node; }
      }
      node = node.parentNode;
    }
    return null;
  }

  function dragOver(container, selector, y) {
    if (!dragItem) { return; }
    var before = captureRowPositions();
    if (!container.contains(dragItem)) { container.appendChild(dragItem); }
    else {
      var after = dragAfterElement(container, y, selector);
      if (after === null) { container.appendChild(dragItem); }
      else { container.insertBefore(dragItem, after); }
    }
    markDropHover(container);
    playRowFlip(before);
  }

  // 打开一个分组（拖拽经过也要打开：原型 P:2788–2790；折叠状态仍落 localStorage）
  function setFolderOpen(box, open) {
    box.classList.toggle("closed", !open);
    var header = box.querySelector(".folder-h");
    if (header) { header.setAttribute("aria-expanded", open ? "true" : "false"); }
    setRailFolderCollapsed(box.dataset.railFolderId, !open);
  }

  function folderIdOfContainer(container) {
    var folder = container && container.closest ? container.closest(".bot-folder") : null;
    return folder ? String(folder.dataset.railFolderId || "") : "";
  }

  // 落点定了之后的唯一收口：能持久化就发真帧，不能就如实还原。
  function commitRowMove(row, container) {
    var kind = rowKind(row);
    if (kind !== "bot") {
      scheduleRailRevert(kind, "群聊 / 仓库的顺序还没有内核帧，位置已复原");
      return;
    }
    var targetFolderId = folderIdOfContainer(container);
    var currentFolderId = String(row.dataset.railBotFolderId || "");
    if (targetFolderId === currentFolderId) {
      scheduleRailRevert("bot", "同一列表里的顺序还没有内核帧，位置已复原");
      return;
    }
    if (!targetFolderId) {
      scheduleRailRevert("bot", "把 Bot 移出分组还没有内核帧，位置已复原");
      return;
    }
    if (railBusy) { rowRenderKind("bot"); toast("上一个操作还在等内核应答"); return; }
    railBusy = true;
    var botId = String(row.dataset.railBotId || "");
    var id = request("bot.update", { botId: botId, folderId: targetFolderId }, function (err) {
      railBusy = false;
      if (err) {
        rowRenderKind("bot");                       // 还原成内核的真值
        toast(railErrorText("bot", err));
        return;
      }
      // 只信内核：重读名册。等 FLIP 跑完（260ms）再重建，否则动画会被 DOM 重建截断。
      setTimeout(function () { loadRailBots(); }, FLIP_MS + 60);
      updateFolderCounts();
      var folderName = folderNameOf(targetFolderId);
      toast("已移到「" + (folderName || "分组") + "」");
    });
    if (id === null) {
      railBusy = false;
      rowRenderKind("bot");
      toast("连接尚未就绪");
    }
  }

  // ---- 拖拽事件（document + rail 两级，原型同构） ----
  document.addEventListener("dragstart", function (ev) {
    var row = ev.target && ev.target.closest ? ev.target.closest(DRAG_ROW_SELECTOR) : null;
    if (!row || !railEl.contains(row)) { dragItem = null; return; }
    if (railBusy) { ev.preventDefault(); dragItem = null; return; }
    clearRevertTimer();
    dragItem = row;
    dragOrigin = { parent: row.parentNode, next: row.nextSibling };
    row.classList.add(DRAG_CLASS);
    if (ev.dataTransfer) {
      ev.dataTransfer.effectAllowed = "move";
      try { ev.dataTransfer.setData("text/plain", "row"); } catch (e) { /* 某些环境只读 */ }
    }
  });

  railEl.addEventListener("dragover", function (ev) {
    if (!dragItem) { return; }
    var kind = rowKind(dragItem);
    var selector = "." + (kind === "bot" ? "cbot" : (kind === "group" ? "cgroup" : "crepo"));
    var container = resolveDropContainer(ev.target, kind);
    if (!container) { return; }
    if (kind === "bot") {
      var folder = container.closest ? container.closest(".bot-folder") : null;
      if (folder && folder.classList.contains("closed")) { setFolderOpen(folder, true); }
    }
    ev.preventDefault();                            // 不 preventDefault = 这一格不接受 drop
    if (ev.dataTransfer) { try { ev.dataTransfer.dropEffect = "move"; } catch (e) { /* 只读 */ } }
    dragOver(container, selector, ev.clientY);
  });

  railEl.addEventListener("dragleave", function (ev) {
    if (!dragItem) { return; }
    var to = ev.relatedTarget;
    if (to && railEl.contains(to)) { return; }       // 只是从一个落点换到另一个
    clearDropHover();
  });

  railEl.addEventListener("drop", function (ev) {
    if (!dragItem) { return; }
    ev.preventDefault();
    var row = dragItem;
    var kind = rowKind(row);
    var origin = dragOrigin;
    var container = resolveDropContainer(ev.target, kind);
    clearDropHover();
    row.classList.remove(DRAG_CLASS);
    dragItem = null;
    dragOrigin = null;
    suppressClickUntil = Date.now() + 300;
    if (!container) { toast("这里不能放这一类行"); return; }
    // 拖回原位（含"拖到自己身上"）不是一次操作：不动 DOM、不发帧、也不弹提示。
    if (origin && row.parentNode === origin.parent && row.nextSibling === origin.next) { return; }
    commitRowMove(row, container);
  });

  document.addEventListener("dragend", function () {
    clearDropHover();
    if (dragItem) { dragItem.classList.remove(DRAG_CLASS); }
    dragItem = null;
    dragOrigin = null;
    suppressClickUntil = Date.now() + 300;
    updateFolderCounts();
  });

  // ---- 键盘替代路径（U01b-S12，原型没有）：Alt+↑/↓ 列表内，Alt+Shift+↑/↓ 跨分组 ----
  function botContainersInOrder() {
    var out = [];
    for (var i = 0; i < railFolders.length; i++) {
      var folderId = String(railFolders[i].folderId || "");
      var box = railSections.bot.nodes.list.querySelector(
        '.bot-folder[data-rail-folder-id="' + folderId + '"]');
      if (box) {
        var body = box.querySelector(".folder-body");
        if (body) { out.push({ container: body, folderId: folderId, box: box }); }
      }
    }
    out.push({ container: railSections.bot.nodes.list, folderId: "", box: null });
    return out;
  }

  function siblingsOf(row) {
    var out = [];
    var selector = "." + (rowKind(row) === "bot" ? "cbot" : rowKind(row));
    var nodes = row.parentNode.children;
    for (var i = 0; i < nodes.length; i++) {
      if (nodes[i].classList
          && nodes[i].classList.contains(selector.slice(1))) { out.push(nodes[i]); }
    }
    return out;
  }

  function moveRowWithin(row, dir) {
    var sibs = siblingsOf(row);
    var at = sibs.indexOf(row);
    var target = at + dir;
    if (at < 0 || target < 0 || target >= sibs.length) {
      toast(dir < 0 ? "已经在最上面" : "已经在最下面");
      return;
    }
    var before = captureRowPositions();
    if (dir < 0) { row.parentNode.insertBefore(row, sibs[target]); }
    else { row.parentNode.insertBefore(row, sibs[target].nextSibling); }
    playRowFlip(before);
    commitRowMove(row, row.parentNode);
  }

  function moveRowAcrossFolder(row, dir) {
    var list = botContainersInOrder();
    var current = -1;
    for (var i = 0; i < list.length; i++) {
      if (list[i].container.contains(row)) { current = i; break; }
    }
    var target = current + dir;
    if (current < 0 || target < 0 || target >= list.length) {
      toast(dir < 0 ? "已经是第一个分组" : "已经是最后一个分组");
      return;
    }
    var box = list[target].box;
    if (box && box.classList.contains("closed")) { setFolderOpen(box, true); }
    var before = captureRowPositions();
    if (dir < 0) { list[target].container.insertBefore(row, list[target].container.firstChild); }
    else { list[target].container.appendChild(row); }
    playRowFlip(before);
    commitRowMove(row, list[target].container);
  }

  railEl.addEventListener("keydown", function (ev) {
    if (!ev.altKey || (ev.key !== "ArrowUp" && ev.key !== "ArrowDown")) { return; }
    var row = document.activeElement;
    if (!row || !row.matches || !row.matches(DRAG_ROW_SELECTOR)) { return; }
    ev.preventDefault();
    ev.stopPropagation();                           // 别让方向键顺手挪焦点
    var dir = ev.key === "ArrowUp" ? -1 : 1;
    if (rowKind(row) !== "bot") {
      toast("群聊 / 仓库的顺序还没有内核帧");
      return;
    }
    if (ev.shiftKey) { moveRowAcrossFolder(row, dir); }
    else { moveRowWithin(row, dir); }
  });

  // 拖完的 click 不选行（U01b-S11）：行自己的 click 处理器统一走这里。
  function railRowClick(kind, id) {
    if (Date.now() < suppressClickUntil) { return; }
    selectRail(kind, id);
  }

  // ---- toast（原型 P:949 / :2552–2557） ----
  function toast(text) {
    var el = document.createElement("div");
    el.className = "toast";
    el.setAttribute("role", "status");
    el.textContent = String(text);                  // 只进 textContent
    document.body.appendChild(el);
    setTimeout(function () {
      if (el.parentNode) { el.parentNode.removeChild(el); }
    }, 2400);                                        // 2400ms 自动消失（逐值）
    return el;
  }

  // ---- `+` 菜单（原型 P:2560–2578；Q4：搜索真的筛；Q12：导入是禁用 + M5） ----
  var newMenuBtn = document.getElementById("new-menu");
  var newMenu = document.getElementById("newmenu");
  var newMenuSearch = document.getElementById("newmenu-search");
  var newMenuEmpty = document.getElementById("newmenu-empty");
  var menuIndex = -1;

  function menuEntries() {
    return Array.prototype.slice.call(newMenu.querySelectorAll(".newmenu-item"));
  }

  function visibleMenuEntries() {
    return menuEntries().filter(function (item) { return !item.hidden; });
  }

  function highlightMenuEntry() {
    var items = visibleMenuEntries();
    for (var i = 0; i < menuEntries().length; i++) {
      menuEntries()[i].classList.remove("on");
      menuEntries()[i].setAttribute("aria-selected", "false");
    }
    if (menuIndex >= 0 && menuIndex < items.length) {
      items[menuIndex].classList.add("on");
      items[menuIndex].setAttribute("aria-selected", "true");
    }
  }

  function filterNewMenu() {
    var query = String(newMenuSearch.value || "").trim().toLowerCase();
    var items = menuEntries();
    var shown = 0;
    for (var i = 0; i < items.length; i++) {
      var text = String(items[i].textContent || "").toLowerCase();
      var match = !query || text.indexOf(query) >= 0;
      items[i].hidden = !match;
      items[i].classList.remove("on");
      if (match) { shown += 1; }
    }
    newMenuEmpty.hidden = shown !== 0;
    menuIndex = -1;
  }

  function openNewMenu() {
    newMenu.hidden = false;
    newMenuBtn.setAttribute("aria-expanded", "true");
    newMenuSearch.value = "";
    filterNewMenu();
    newMenuSearch.focus();
  }

  function closeNewMenu(restoreFocus) {
    if (newMenu.hidden) { return; }
    newMenu.hidden = true;
    newMenuBtn.setAttribute("aria-expanded", "false");
    menuIndex = -1;
    if (restoreFocus) { newMenuBtn.focus(); }
  }

  if (newMenuBtn && newMenu) {
    newMenuBtn.addEventListener("click", function (ev) {
      ev.stopPropagation();                         // 别让 document 的 outside-click 立刻关掉它
      if (newMenu.hidden) { openNewMenu(); } else { closeNewMenu(true); }
    });
    newMenuSearch.addEventListener("input", filterNewMenu);
    newMenuSearch.addEventListener("keydown", function (ev) {
      if (ev.key === "ArrowDown" || ev.key === "ArrowUp") {
        ev.preventDefault();
        var items = visibleMenuEntries();
        if (!items.length) { return; }
        menuIndex = ev.key === "ArrowDown"
          ? (menuIndex + 1) % items.length
          : (menuIndex <= 0 ? items.length - 1 : menuIndex - 1);
        highlightMenuEntry();
        return;
      }
      if (ev.key === "Enter") {
        var list = visibleMenuEntries();
        if (menuIndex >= 0 && list[menuIndex]) {
          ev.preventDefault();
          list[menuIndex].click();
        }
      }
    });
    newMenu.addEventListener("keydown", function (ev) {
      if (ev.key === "Escape") { ev.preventDefault(); closeNewMenu(true); }
    });
    newMenu.addEventListener("click", function (ev) {
      var item = ev.target && ev.target.closest ? ev.target.closest(".newmenu-item") : null;
      if (!item || item.disabled) { return; }
      var action = item.dataset.new;
      closeNewMenu(false);
      if (action === "bot") { openNewBotDialog(); }
      else if (action === "group") { openGroupDialog(); }
      else if (action === "folder") { openFolderDialog(); }
      else if (action === "repo") { openRepoDialog(); }
      // `import`（disabled）不会走到这里：Q12 的裁决是「禁用条目 + M5 标签」，不是占位 toast。
    });
    document.addEventListener("click", function (ev) {
      if (newMenu.hidden) { return; }
      if (newMenu.contains(ev.target) || ev.target.closest("#new-menu")) { return; }
      closeNewMenu(false);
    });
    document.addEventListener("keydown", function (ev) {
      if (ev.key === "Escape" && !newMenu.hidden) { closeNewMenu(true); }
    });
  }

  // ---- 居中弹窗的公共骨架（P:717–726 / P:991–992；Q5 补 140ms 退出动画） ----
  var DIALOG_IDS = {
    "data-close-newbot": "newbot-modal",
    "data-close-group": "group-modal",
    "data-close-folder": "folder-modal",
    "data-close-repo": "addrepo-modal",
    "data-close-dispatch": "dispatch-modal",  // U06 · 派活弹窗复用同一套关闭路径
    "data-close-provider": "provider-modal"   // U11 · 添加/编辑模型提供商（在设置面板之上）
  };
  var dialogInvoker = {};
  var DIALOG_EXIT_MS = 140;      // Q5：~140ms 淡出 + 缩小

  function dialogById(id) { return document.getElementById(id); }

  // U01b-S35：原型那条指向 id `side-toggle` 的规则是**死规则**（元素带的是 class），本页不抄；
  // 本页的切换按钮 id 是 `side-toggle-bot` / `side-toggle-code`，样式全挂在 `.side-toggle` 上。
  function openDialog(dlg, field) {
    if (!dlg) { return; }
    if (!dlg.classList.contains("closing") && !dlg.hidden) { return; }
    dlg.classList.remove("closing");
    dlg.hidden = false;
    dialogInvoker[dlg.id] = document.activeElement;
    // 原型：打开后 ~30ms 把焦点放进第一个输入框（P:2254 / :2484 / :2588 / :2664）
    setTimeout(function () {
      if (!dlg.hidden && !dlg.classList.contains("closing") && field) { field.focus(); }
    }, 30);
  }

  function closeDialog(dlg, restoreFocus) {
    if (!dlg || dlg.hidden || dlg.classList.contains("closing")) { return; }
    var instant = false;
    try {
      instant = window.matchMedia("(prefers-reduced-motion: reduce)").matches;
    } catch (e) { instant = false; }
    var finish = function () {
      dlg.classList.remove("closing");
      dlg.hidden = true;
      var invoker = dialogInvoker[dlg.id];
      delete dialogInvoker[dlg.id];
      // U09 门禁（U01b-S23）：从 `+` 菜单进来的调用者是菜单项，它随菜单一起隐藏；
      // 焦点要回到菜单的触发钮，而不是一个不可见的节点（后者会让焦点掉到 body）。
      if (invoker && invoker.closest && invoker.closest("#newmenu")) {
        invoker = document.getElementById("new-menu");
      }
      if (restoreFocus !== false && invoker && invoker.focus && document.contains(invoker)
          && invoker.getClientRects().length > 0) {
        invoker.focus();
      }
    };
    if (instant) { finish(); return; }
    dlg.classList.add("closing");
    setTimeout(finish, DIALOG_EXIT_MS);
  }

  function openDialogElement() {
    // U11：`provider-modal` 排在最前——它可以从设置面板里弹出来，是**最上面**那一层；
    // Escape / Tab 该先归它，否则键盘用户会一按 Escape 就把底下的设置面板关掉。
    var ids = ["provider-modal", "newbot-modal", "group-modal", "folder-modal",
               "addrepo-modal", "dispatch-modal"];
    for (var i = 0; i < ids.length; i++) {
      var dlg = dialogById(ids[i]);
      if (dlg && !dlg.hidden && !dlg.classList.contains("closing")) { return dlg; }
    }
    return null;
  }

  document.addEventListener("click", function (ev) {
    var target = ev.target;
    for (var attr in DIALOG_IDS) {
      if (!Object.prototype.hasOwnProperty.call(DIALOG_IDS, attr)) { continue; }
      var node = target && target.closest ? target.closest("[" + attr + "]") : null;
      if (node) {
        closeDialog(dialogById(DIALOG_IDS[attr]), true);
        return;
      }
    }
  });

  // Escape 与 Tab 陷阱：只作用于最上面那个开着的弹窗。
  document.addEventListener("keydown", function (ev) {
    var dlg = openDialogElement();
    if (!dlg) { return; }
    if (ev.key === "Escape") {
      ev.preventDefault();
      closeDialog(dlg, true);
      return;
    }
    if (ev.key !== "Tab") { return; }
    // U11：只算**看得见**的节点。同一教训在设置面板上已经踩过一次（见那里 B7 的注释）：
    // 非活动页签 / 收起的模型行是 `hidden`，`querySelectorAll` 照样选中它们，于是 `last`
    // 落在一个看不见的按钮上，Tab 夹取永远不触发、焦点反而从弹窗里溜出去。
    var all = dlg.querySelectorAll(
      'button:not([disabled]), input:not([disabled]), select:not([disabled]),'
      + ' textarea:not([disabled]), [href]');
    var nodes = [];
    for (var k = 0; k < all.length; k++) {
      if (all[k].getClientRects().length > 0) { nodes.push(all[k]); }
    }
    if (!nodes.length) { return; }
    var first = nodes[0];
    var last = nodes[nodes.length - 1];
    if (ev.shiftKey && document.activeElement === first) { ev.preventDefault(); last.focus(); }
    else if (!ev.shiftKey && document.activeElement === last) {
      ev.preventDefault();
      first.focus();
    }
  });

  function dialogError(dlg, text) {
    var node = dlg.querySelector(".modal-error");
    if (!node) { return; }
    node.textContent = String(text || "");
    node.hidden = !text;
  }

  function dialogErrorText(code, fallback) {
    return ERROR_TEXT[code] || fallback;
  }

  // ---- 新建 Bot（原型 P:2245–2272；字段与形状逐值） ----
  var newbotModal = document.getElementById("newbot-modal");
  var nbPreview = document.getElementById("nb-preview");
  var nbName = document.getElementById("nb-name");
  var nbShapesBox = document.getElementById("nb-shapes");
  var nbPerm = document.getElementById("nb-perm");
  var nbPermHint = document.getElementById("nb-perm-hint");
  var nbCreate = document.getElementById("nb-create");
  var nbShape = "sh1";
  var nbColor = "#3EC5A8";
  // U10 / U01a-S05：从左栏分组头的 `+` 进来时记住目标分组（D04 的 bot.create 已支持 folderId）。
  var nbFolderId = "";
  // 与 domain.models.BOT_NAME_RE 同一个规则（名字会进分支名与标记，所以只收小写 ASCII）。
  var BOT_NAME_RE = /^[a-z][a-z0-9-]{0,31}$/;
  var nbNameHint = document.getElementById("nb-name-hint");

  function renderNewBot() {
    nbPreview.className = "rkb-av nb-av " + nbShape;
    nbPreview.style.setProperty("--av", nbColor);
    nbShapesBox.style.setProperty("--nb-color", nbColor);
    var shapes = newbotModal.querySelectorAll(".nb-shape");
    for (var i = 0; i < shapes.length; i++) {
      shapes[i].classList.toggle("on", shapes[i].dataset.shape === nbShape);
    }
    var colors = newbotModal.querySelectorAll(".nb-color");
    for (var j = 0; j < colors.length; j++) {
      colors[j].classList.toggle("on", colors[j].dataset.color === nbColor);
    }
  }

  // D09：弹窗的角色选项**只**来自 bot.presets；拿不到表就不给创建（不兜一份写死的映射）。
  function renderNewBotPresets() {
    var previous = String(nbPerm.value || "");
    nbPerm.textContent = "";
    var chosen = null;
    for (var i = 0; i < botPresets.length; i++) {
      var preset = botPresets[i];
      var option = document.createElement("option");
      option.value = String(preset.role || "");
      option.textContent = String(preset.label || preset.role || "");
      option.dataset.permission = String(preset.permission || "");
      if (preset.default) { chosen = option.value; }
      nbPerm.appendChild(option);
    }
    // Re-appending options auto-selects the first one; `else if` is what makes the server's
    // `default: true` win over that browser behaviour (D09 D4: worker is the preselected role).
    if (previous && presetByRole(previous)) { nbPerm.value = previous; }
    else if (chosen) { nbPerm.value = chosen; }
    else if (nbPerm.options.length) { nbPerm.selectedIndex = 0; }
    renderNewBotHint();
    syncNewBotForm();
  }

  function renderNewBotHint() {
    var preset = presetByRole(nbPerm.value);
    var text = preset ? String(preset.hint || "")
      : (botPresetsError ? ("读不到角色预设（" + botPresetsError + "）")
        : "正在读取角色预设…");
    nbPermHint.textContent = text;
    nbPermHint.dataset.error = botPresetsError ? "true" : "false";
  }

  function syncNewBotForm() {
    // 内核的名字规则（BOT_NAME_RE）就是这条按钮的开关：不合规的名字发出去只会换回错误。
    // D09：没有角色预设 = 没有可提交的组合（空 value 发过去只会换回 INVALID_PARAMS）。
    var presetReady = botPresets.length > 0 && String(nbPerm.value || "") !== "";
    var raw = String(nbName.value || "").trim();
    var nameOk = BOT_NAME_RE.test(raw);
    nbCreate.disabled = !presetReady || !nameOk;
    // U16：按钮灰着而**不说为什么**是一种沉默失败。规则要写出来，且只在需要时出现。
    if (nbNameHint) {
      var show = raw !== "" && !nameOk;
      nbNameHint.hidden = !show;
      nbNameHint.dataset.error = show ? "true" : "false";
      nbNameHint.textContent = show
        ? "名字要用英文小写字母开头，其后只能是小写字母、数字或连字符（它会进分支名）"
        : "";
    }
  }

  // U16：从"这个仓库还没有 Bot"进来的入口把仓库带上，建出来的 Bot 就属于这个仓库
  // （`bot.create {repoId}` —— D09 会同时写授权），否则用户绑了一个仓库却永远没法给它配 Bot。
  var nbRepoId = "";
  function openNewBotDialog(folderId, repoId) {
    nbRepoId = repoId ? String(repoId) : "";
    nbName.value = "";
    nbShape = "sh1";
    nbColor = "#3EC5A8";
    nbFolderId = folderId ? String(folderId) : "";
    renderNewBot();
    renderNewBotPresets();
    dialogError(newbotModal, "");
    syncNewBotForm();
    var titleNode = document.getElementById("newbot-title");
    if (titleNode) {
      var folderName = nbFolderId ? folderNameOf(nbFolderId) : "";
      // U09 门禁抓到：整段 textContent 会把标题里的 `.modal-x`（Q6 的关闭按钮）一起抹掉。
      // 只改**首个文本节点**，按钮留在 DOM 里。
      var owner = directoryNameForRepo(nbRepoId);
      var title = folderName ? ("新建 Bot → " + folderName)
        : (owner ? ("新建 Bot → " + owner) : "新建 Bot");
      var titleText = titleNode.firstChild;
      if (titleText && titleText.nodeType === 3) { titleText.nodeValue = title; }
      else { titleNode.insertBefore(document.createTextNode(title), titleNode.firstChild); }
    }
    openDialog(newbotModal, nbName);
  }

  if (newbotModal) {
    newbotModal.addEventListener("click", function (ev) {
      var shapeBtn = ev.target.closest(".nb-shape");
      if (shapeBtn) { nbShape = shapeBtn.dataset.shape; renderNewBot(); return; }
      var colorBtn = ev.target.closest(".nb-color");
      if (colorBtn) { nbColor = colorBtn.dataset.color; renderNewBot(); }
    });
    nbName.addEventListener("input", syncNewBotForm);
    nbPerm.addEventListener("change", function () {
      renderNewBotHint();
      syncNewBotForm();
    });
    nbCreate.addEventListener("click", function () {
      var name = String(nbName.value || "").trim();
      if (!BOT_NAME_RE.test(name)) { return; }
      if (railBusy) { return; }
      railBusy = true;
      nbCreate.disabled = true;
      dialogError(newbotModal, "");
      // D09：只发 `role`；permission 由服务端按预设展开（弹窗不拥有那份映射）。
      var params = {
        name: name, role: String(nbPerm.value || ""),
        color: nbColor, avatarSeed: nbShape
      };
      if (nbFolderId) { params.folderId = nbFolderId; }
      if (nbRepoId) { params.repoId = nbRepoId; }
      var id = request("bot.create", params, function (err, data) {
        railBusy = false;
        if (err) {
          syncNewBotForm();
          dialogError(newbotModal, dialogErrorText(err, "创建 Bot 失败"));
          return;
        }
        syncNewBotForm();
        closeDialog(newbotModal, false);
        nbFolderId = "";
        loadRailBots();
        var createdId = data && data.botId ? String(data.botId) : "";
        if (createdId) { selectRail("bot", createdId); }
        toast("已创建 Bot「" + name + "」");
      });
      if (id === null) {
        railBusy = false;
        syncNewBotForm();
        dialogError(newbotModal, "连接尚未就绪");
      }
    });
  }

  // ---- 成员选择器（群聊 / 仓库两个弹窗共用；原型 P:2452–2476） ----
  function buildMemberPicker(host) {
    host.textContent = "";
    var byFolder = {};
    var unfiled = [];
    for (var i = 0; i < railBots.length; i++) {
      var bot = railBots[i];
      var folderId = bot.folderId ? String(bot.folderId) : "";
      if (folderId && folderNameOf(folderId)) {
        if (!byFolder[folderId]) { byFolder[folderId] = []; }
        byFolder[folderId].push(bot);
      } else {
        unfiled.push(bot);
      }
    }
    var groups = [];
    for (var f = 0; f < railFolders.length; f++) {
      var folder = railFolders[f];
      groups.push({
        id: String(folder.folderId || ""),
        name: String(folder.name || ""),
        bots: byFolder[String(folder.folderId)] || []
      });
    }
    if (unfiled.length) { groups.push({ id: "", name: "未分组", bots: unfiled }); }
    for (var g = 0; g < groups.length; g++) {
      var group = groups[g];
      var frow = document.createElement("label");
      frow.className = "grp-frow";
      frow.dataset.folder = group.id;
      var fcheck = document.createElement("input");
      fcheck.type = "checkbox";
      fcheck.dataset.folder = group.id;
      var fname = document.createElement("span");
      fname.textContent = group.name;
      var fcnt = document.createElement("span");
      fcnt.className = "cnt";
      fcnt.textContent = String(group.bots.length);
      frow.appendChild(fcheck);
      frow.appendChild(fname);
      frow.appendChild(fcnt);
      host.appendChild(frow);
      for (var b = 0; b < group.bots.length; b++) {
        var bot = group.bots[b];
        var mrow = document.createElement("label");
        mrow.className = "grp-mrow";
        mrow.dataset.folder = group.id;
        mrow.dataset.botId = String(bot.botId || "");
        mrow.appendChild(makeBotAvatar(bot, true));
        var nm = document.createElement("span");
        nm.className = "nm";
        nm.textContent = String(bot.name || "（未命名）");
        var check = document.createElement("input");
        check.type = "checkbox";
        check.value = String(bot.botId || "");
        mrow.appendChild(nm);
        mrow.appendChild(check);
        host.appendChild(mrow);
      }
    }
  }

  function pickerChecked(host) {
    var out = [];
    var rows = host.querySelectorAll(".grp-mrow input[type=checkbox]");
    for (var i = 0; i < rows.length; i++) {
      if (rows[i].checked) { out.push(rows[i].value); }
    }
    return out;
  }

  function syncFolderTriState(host) {
    var frows = host.querySelectorAll(".grp-frow input[data-folder]");
    for (var i = 0; i < frows.length; i++) {
      var folderId = frows[i].dataset.folder;
      var rows = host.querySelectorAll(
        '.grp-mrow[data-folder="' + folderId + '"] input[type=checkbox]');
      var checked = 0;
      for (var j = 0; j < rows.length; j++) { if (rows[j].checked) { checked += 1; } }
      frows[i].checked = rows.length > 0 && checked === rows.length;
      frows[i].indeterminate = checked > 0 && checked < rows.length;
    }
  }

  function wirePicker(host, onChange) {
    host.addEventListener("change", function (ev) {
      var target = ev.target;
      if (!target || target.type !== "checkbox") { return; }
      if (target.dataset.folder !== undefined && target.parentNode.classList.contains("grp-frow")) {
        var folderId = target.dataset.folder;
        var rows = host.querySelectorAll(
          '.grp-mrow[data-folder="' + folderId + '"] input[type=checkbox]');
        for (var i = 0; i < rows.length; i++) { rows[i].checked = target.checked; }
      }
      syncFolderTriState(host);
      onChange();
    });
  }

  // ---- 新建群聊（原型 P:2461–2505 / :2620–2653；Q6：✕ 与「显示已选」都实现） ----
  var groupModal = document.getElementById("group-modal");
  var grpName = document.getElementById("grp-name-input");
  var grpFilter = document.getElementById("grp-filter");
  var grpCount = document.getElementById("grp-count");
  var grpMembers = document.getElementById("grp-members");
  var grpCreate = document.getElementById("grp-create");
  var grpShowSelected = document.getElementById("grp-show-selected");
  var grpOnlySelected = false;

  function applyGroupVisibility() {
    var query = String(grpFilter.value || "").trim().toLowerCase();
    var rows = grpMembers.querySelectorAll(".grp-mrow");
    for (var i = 0; i < rows.length; i++) {
      var name = String((rows[i].querySelector(".nm") || {}).textContent || "").toLowerCase();
      var match = !query || name.indexOf(query) >= 0;
      if (grpOnlySelected) {
        var box = rows[i].querySelector("input[type=checkbox]");
        match = match && !!box && box.checked;
      }
      rows[i].hidden = !match;
    }
    var frows = grpMembers.querySelectorAll(".grp-frow");
    for (var j = 0; j < frows.length; j++) {
      var folderId = frows[j].dataset.folder;
      var inner = grpMembers.querySelectorAll('.grp-mrow[data-folder="' + folderId + '"]');
      var anyShown = false;
      for (var k = 0; k < inner.length; k++) { if (!inner[k].hidden) { anyShown = true; break; } }
      frows[j].hidden = !anyShown;
    }
  }

  function syncGroupForm() {
    var members = pickerChecked(grpMembers);
    grpCount.textContent = "(" + members.length + ")";
    grpCreate.disabled = !(String(grpName.value || "").trim()
      && members.length >= 2 && members.length <= 10);
  }

  function openGroupDialog() {
    buildMemberPicker(grpMembers);
    grpName.value = "";
    grpFilter.value = "";
    grpOnlySelected = false;
    grpShowSelected.classList.remove("on");
    grpShowSelected.setAttribute("aria-pressed", "false");
    var boxes = grpMembers.querySelectorAll("input[type=checkbox]");
    for (var i = 0; i < boxes.length; i++) { boxes[i].checked = false; }
    syncFolderTriState(grpMembers);
    applyGroupVisibility();
    syncGroupForm();
    dialogError(groupModal, "");
    openDialog(groupModal, grpName);
  }

  if (groupModal) {
    wirePicker(grpMembers, syncGroupForm);
    grpName.addEventListener("input", syncGroupForm);
    grpFilter.addEventListener("input", applyGroupVisibility);
    grpShowSelected.addEventListener("click", function () {
      grpOnlySelected = !grpOnlySelected;
      grpShowSelected.classList.toggle("on", grpOnlySelected);
      grpShowSelected.setAttribute("aria-pressed", grpOnlySelected ? "true" : "false");
      applyGroupVisibility();
    });
    document.getElementById("grp-close").addEventListener("click", function () {
      closeDialog(groupModal, true);
    });
    grpCreate.addEventListener("click", function () {
      var name = String(grpName.value || "").trim();
      var members = pickerChecked(grpMembers);
      if (!name || members.length < 2 || members.length > 10) { return; }
      if (railBusy) { return; }
      railBusy = true;
      grpCreate.disabled = true;
      dialogError(groupModal, "");
      var id = request("group.create", { name: name }, function (err, data) {
        if (err) {
          railBusy = false;
          syncGroupForm();
          dialogError(groupModal, dialogErrorText(err, "创建群聊失败"));
          return;
        }
        var groupId = data && data.groupId ? String(data.groupId) : "";
        if (!groupId) {
          railBusy = false;
          syncGroupForm();
          dialogError(groupModal, "创建群聊失败");
          return;
        }
        var addId = request("group.members.add", { groupId: groupId, botIds: members },
          function (addErr) {
            railBusy = false;
            loadRailGroups();                 // 只信内核：群聊行从 group.list 重读
            closeDialog(groupModal, false);
            selectRail("group", groupId);
            if (addErr) {
              // 群聊真的建出来了，成员没加进去：说清楚，别假装成员已加。
              toast("群聊已创建，但成员没加上：" + dialogErrorText(addErr, "群聊成员写入失败"));
              return;
            }
            toast("已创建群聊「" + name + "」");
          });
        if (addId === null) {
          railBusy = false;
          loadRailGroups();
          closeDialog(groupModal, false);
          selectRail("group", groupId);
          toast("群聊已创建，但成员没加上：连接尚未就绪");
        }
      });
      if (id === null) {
        railBusy = false;
        syncGroupForm();
        dialogError(groupModal, "连接尚未就绪");
      }
    });
  }

  // ---- 新建分组（原型 P:2674–2686；空名字是 no-op） ----
  var folderModal = document.getElementById("folder-modal");
  var folderName = document.getElementById("folder-name");
  var folderCreate = document.getElementById("folder-create");

  function nextFolderPosition() {
    var pos = 0;
    for (var i = 0; i < railFolders.length; i++) {
      var value = Number(railFolders[i].position);
      if (isFinite(value) && value >= pos) { pos = value + 10; }   // 追加在最后
    }
    return pos;
  }

  function openFolderDialog() {
    folderName.value = "";
    dialogError(folderModal, "");
    openDialog(folderModal, folderName);
  }

  if (folderModal) {
    folderCreate.addEventListener("click", function () {
      var name = String(folderName.value || "").trim();
      if (!name) { return; }                         // 原型：空名字 no-op
      if (railBusy) { return; }
      railBusy = true;
      folderCreate.disabled = true;
      dialogError(folderModal, "");
      var id = request("folder.create", { name: name, position: nextFolderPosition() },
        function (err) {
          railBusy = false;
          folderCreate.disabled = false;
          if (err) {
            dialogError(folderModal, dialogErrorText(err, "创建分组失败"));
            return;
          }
          closeDialog(folderModal, false);
          loadRailFolders();
          loadRailBots();
          toast("已创建分组「" + name + "」");
        });
      if (id === null) {
        railBusy = false;
        folderCreate.disabled = false;
        dialogError(folderModal, "连接尚未就绪");
      }
    });
  }

  // ---- 添加仓库（原型 P:2593–2618） ----
  var addrepoModal = document.getElementById("addrepo-modal");
  var repoPathInput = document.getElementById("repo-path");
  var repoUpstreamInput = document.getElementById("repo-upstream");
  var repoMembers = document.getElementById("repo-members");
  var repoCount = document.getElementById("repo-count");
  var repoCreate = document.getElementById("repo-create");
  // U15 D2：路径一填就探测，结果显示在输入框下面那行；`inspectSeq` 只认最后一次的答案。
  var repoNameInput = document.getElementById("repo-name");
  var repoBrowse = document.getElementById("repo-browse");
  var repoDetect = document.getElementById("repo-detect");
  var inspectSeq = 0;
  var inspectTimer = null;
  var inspectedPath = "";

  function setDetect(state, text) {
    if (!repoDetect) { return; }
    repoDetect.dataset.state = state;
    repoDetect.textContent = text;
  }

  function applyInspect(outcome, path) {
    if (!outcome) { return; }
    inspectedPath = path;
    if (!outcome.exists || !outcome.isRepo) {
      setDetect("bad", String(outcome.reason || "这个路径不能作为仓库"));
      repoUpstreamInput.value = "";
      return;
    }
    var parts = [];
    parts.push("仓库 " + String(outcome.name || ""));
    if (outcome.defaultBranch) { parts.push("默认分支 " + String(outcome.defaultBranch)); }
    if (outcome.alreadyBound) { parts.push("已绑定，添加会复用这个仓库"); }
    setDetect("ok", parts.join(" · "));
    if (repoNameInput && !String(repoNameInput.value || "").trim()) {
      repoNameInput.value = String(outcome.name || "");
    }
    // 上游 = 这个仓库真实的 origin（探测结果已经是脱敏过的）。没有就明说没有。
    var origin = outcome.originUrl ? String(outcome.originUrl) : "";
    repoUpstreamInput.value = origin;
    repoUpstreamInput.placeholder = origin ? "" : "这个仓库没有 remote origin";
  }

  function inspectPath(path) {
    var text = String(path || "").trim();
    if (!text) { setDetect("idle", ""); repoUpstreamInput.value = ""; return; }
    if (text === inspectedPath) { return; }
    inspectSeq += 1;
    var seq = inspectSeq;
    request("repo.inspect", { path: text }, function (err, data) {
      if (seq !== inspectSeq) { return; }  // 用户又改了路径：旧的答案作废
      if (err) { setDetect("bad", dialogErrorText(err, "探测失败")); return; }
      applyInspect(data, text);
    });
  }

  function scheduleInspect() {
    if (inspectTimer) { clearTimeout(inspectTimer); }
    // 先把上一次的答案撤掉：留着一行"仓库 xxx"等新答案回来，会让用户以为那是对**当前**
    // 路径的结论（U15 验收里就拍到过这一幕）。
    if (String(repoPathInput.value || "").trim() !== inspectedPath) {
      setDetect("idle", "探测中…");
    }
    inspectTimer = setTimeout(function () { inspectPath(repoPathInput.value); }, 250);
  }

  function syncRepoMembers() {
    repoCount.textContent = "(" + pickerChecked(repoMembers).length + ")";
  }

  function openRepoDialog() {
    buildMemberPicker(repoMembers);
    document.getElementById("repo-name").value = "";
    repoPathInput.value = "";
    repoUpstreamInput.value = "";
    syncFolderTriState(repoMembers);
    syncRepoMembers();
    dialogError(addrepoModal, "");
    inspectedPath = "";
    inspectSeq += 1;
    setDetect("idle", "");
    repoUpstreamInput.placeholder = "owner/repo";
    openDialog(addrepoModal, repoPathInput);
  }

  if (addrepoModal) {
    wirePicker(repoMembers, syncRepoMembers);
    if (repoPathInput) {
      repoPathInput.addEventListener("change", scheduleInspect);
      repoPathInput.addEventListener("blur", scheduleInspect);
    }
    if (repoBrowse) {
      repoBrowse.addEventListener("click", function () {
        repoBrowse.disabled = true;
        request("repo.pick", {}, function (err, data) {
          repoBrowse.disabled = false;
          if (err) {
            dialogError(addrepoModal, dialogErrorText(err, "打开文件夹选择器失败"));
            return;
          }
          if (!data || data.cancelled || !data.path) { return; }  // 用户取消：什么都不改
          repoPathInput.value = String(data.path);
          dialogError(addrepoModal, "");
          inspectPath(repoPathInput.value);
        });
      });
    }
    repoCreate.addEventListener("click", function () {
      var path = String(repoPathInput.value || "").trim();
      if (!path) { return; }
      if (railBusy) { return; }
      railBusy = true;
      repoCreate.disabled = true;
      dialogError(addrepoModal, "");
      var upstream = String(repoUpstreamInput.value || "").trim();
      var id = request("repo.bind", { path: path }, function (err, data) {
        railBusy = false;
        repoCreate.disabled = false;
        if (err) {
          dialogError(addrepoModal, dialogErrorText(err, "添加仓库失败"));
          return;
        }
        closeDialog(addrepoModal, false);
        loadRepos();
        var name = data && data.name ? String(data.name) : path;
        var repoId = data && data.repoId ? String(data.repoId) : "";
        if (repoId) { selectRail("repo", repoId, name); }
        toast("已添加仓库「" + name + "」");
        if (upstream) {
          // 诚实：`repo.bind` 没有上游参数（07 §4.14.1），这个字段现在无处可发。
          toast("上游「" + upstream + "」没有内核帧，未发送");
        }
      });
      if (id === null) {
        railBusy = false;
        repoCreate.disabled = false;
        dialogError(addrepoModal, "连接尚未就绪");
      }
    });
  }

  // ---- 右栏收起 / 展开（原型 P:748–753 / :2346–2365） ----
  var SIDE_STORAGE_KEY = "postel.side.hidden";       // 折叠状态是视图偏好（D5 的同一裁决）
  var sideState = { bot: false, code: false };

  function loadSideState() {
    try {
      var raw = window.localStorage.getItem(SIDE_STORAGE_KEY);
      var parsed = raw ? JSON.parse(raw) : null;
      if (parsed && typeof parsed === "object") {
        sideState.bot = parsed.bot === true;
        sideState.code = parsed.code === true;
      }
    } catch (e) { /* 存储不可用：本次会话按内存里的状态走 */ }
    // 原型的演示钩子：?side=hidden（P:2363）
    try {
      if (new URLSearchParams(window.location.search).get("side") === "hidden") {
        sideState.bot = true;
        sideState.code = true;
      }
    } catch (e2) { /* location 异常时忽略 */ }
  }

  function persistSideState() {
    try {
      window.localStorage.setItem(SIDE_STORAGE_KEY, JSON.stringify(sideState));
    } catch (e) { /* 存储不可用：不抛给用户 */ }
  }

  function currentSideSurface() {
    if (mainPane.dataset.view === "repo" && viewRepo.dataset.tab === "code") { return "code"; }
    return "bot";
  }

  function syncSideToggles() {
    var toggles = document.querySelectorAll(".side-toggle");
    for (var i = 0; i < toggles.length; i++) {
      var surface = toggles[i].dataset.side || "bot";
      var hidden = sideState[surface] === true;
      toggles[i].classList.toggle("on", !hidden);
      toggles[i].title = hidden ? "展开右侧栏" : "收起右侧栏";
      toggles[i].setAttribute("aria-label", hidden ? "展开右侧栏" : "收起右侧栏");
      toggles[i].setAttribute("aria-expanded", hidden ? "false" : "true");
    }
  }

  function applySideState() {
    var hidden = sideState[currentSideSurface()] === true;
    document.body.classList.toggle("side-hidden", hidden);
    syncSideToggles();
  }

  document.addEventListener("click", function (ev) {
    var btn = ev.target && ev.target.closest ? ev.target.closest(".side-toggle") : null;
    if (!btn) { return; }
    var surface = btn.dataset.side || "bot";
    sideState[surface] = !sideState[surface];
    persistSideState();
    applySideState();                                // 连点：最后一次动作说了算
  });

  loadSideState();
  applySideState();


  // D09：角色预设只在连上时取一次；弹窗渲染与预选都读它（服务端是唯一事实源）。
  function loadBotPresets() {
    var token = ++botPresetsToken;
    request("bot.presets", {}, function (err, data) {
      if (token !== botPresetsToken) { return; }
      if (err) {
        botPresets = [];
        botPresetsError = err;
        return;
      }
      botPresetsError = null;
      botPresets = data && Array.isArray(data.presets) ? data.presets.slice() : [];
      renderNewBotPresets();
    });
  }

  // 每段的加载器：token 拦旧回包，成功后整份重建（行不累加）。
  function loadRailBots() {
    var token = ++railTokens.bot;
    setRailState("bot", "loading", "正在读取 Bot…");
    request("bot.list", {}, function (err, data) {
      if (token !== railTokens.bot) { return; }
      if (err) { setRailState("bot", "error", railErrorText("bot", err)); return; }
      railBots = Array.isArray(data) ? data : [];
      renderRailBots();
    });
  }

  function loadRailFolders() {
    request("folder.list", {}, function (err, data) {
      railFolders = err ? [] : (Array.isArray(data) ? data : []);
      // 分组先到还是名册先到都行：只要 Bots 段已经渲染过一次，就按新分组重排。
      if (railSections.bot.root.dataset.state === "ready"
          || railSections.bot.root.dataset.state === "empty") {
        renderRailBots();
      }
    });
  }

  function loadRailGroups() {
    var token = ++railTokens.group;
    setRailState("group", "loading", "正在读取群聊…");
    request("group.list", {}, function (err, data) {
      if (token !== railTokens.group) { return; }
      if (err) { setRailState("group", "error", railErrorText("group", err)); return; }
      railGroups = Array.isArray(data) ? data : [];
      renderRailGroups();
    });
  }

  function loadRailRepos() {
    var token = ++railTokens.repo;
    setRailState("repo", "loading", "正在读取仓库…");
    request("repo.list", {}, function (err, data) {
      if (token !== railTokens.repo) { return; }
      if (err) { setRailState("repo", "error", railErrorText("repo", err)); return; }
      railRepos = Array.isArray(data) ? data : [];
      renderRailRepos();
    });
  }

  // 四份数据一起重取（连上 / 重连）。folders 与名册谁先到都能正确分组。
  function loadRail() {
    loadBotPresets();   // D09：连上就取一次（弹窗可能比名册先被打开）
    loadRailFolders();
    loadRailBots();
    loadRailGroups();
    loadRailRepos();
    loadRailMeta();     // U01c：行之外的那一半（状态点 / 时间 / 计数）
  }

  // =========================================================================
  // U01c · 左栏的「元数据」那一半（规格 docs/design/issues/U01c-rail-completeness.md）
  // -------------------------------------------------------------------------
  // 三件事，全部来自真实帧，一个都不从名字推（Q22）：
  //   1. 状态点 + 时间戳（S06/S07）：`thread.list` 给每个 Bot / 群聊的最新会话与 `lastMessageAt`；
  //      `session.get` 给会话状态；`task.latest` 给派活状态；`run.started` / `run.updated`
  //      事件覆盖它们（活数据优先，重连时再按帧重读）。
  //   2. 仓库待审数 `.cnt` 与通知角标（S09/S11）：`candidate.list {repoId, reviewState:
  //      "local_only"}` —— 帧没有全局形式，所以一个仓库一次；读失败就不出数字。
  //   3. 搜索/通知两个面（S11）的显隐与内容。
  // 读不到就说读不到：`null` 不渲染成 0，`pending` 不渲染成「空闲」。
  // =========================================================================
  var railMetaToken = 0;
  var railThreads = { bot: {}, group: {}, repo: {} };   // key → thread 载荷
  var railSessionState = {};      // botId → "active" | "idle"（最近一次读到的会话状态）
  var railTaskState = {};         // botId → task.state（最近一次读到的派活状态）
  var railLiveRun = {};           // botId → {dot, text}：比任何读到的旧值都新
  var railRunBot = {};            // runId → botId（run.updated 不带 botId，用它接上）
  var railPending = {};           // repoId → int（只在读成功时存在）
  var railPendingFailed = {};     // repoId → true（读失败：未知不是 0）
  var railFilter = "";            // 小写搜索串；空 = 不筛
  var railSessionAsked = {};      // botId → 已经问过会话状态（去重，名册/会话先后无序）
  var railTaskAsked = {};         // botId → 已经问过派活状态

  var RAIL_RUN_TEXT = {
    running: { dot: "run", text: "运行中" },
    queued: { dot: "wait", text: "排队中" },
    waiting_approval: { dot: "wait", text: "等待审批" },
    done: { dot: "idle", text: "空闲" },
    failed: { dot: "idle", text: "运行失败" },
    cancelled: { dot: "idle", text: "已停止" },
    interrupted: { dot: "idle", text: "已中断" }
  };

  function railResetMeta() {
    railMetaToken += 1;
    railThreads = { bot: {}, group: {}, repo: {} };
    railSessionState = {};
    railTaskState = {};
    railLiveRun = {};
    railRunBot = {};
    railPending = {};
    railPendingFailed = {};
    railSessionAsked = {};
    railTaskAsked = {};
    setNotifyCount(null);
    applyRailMeta();
  }

  function railBotIdForThread(threadId) {
    var id = String(threadId || "");
    for (var botId in railThreads.bot) {
      if (Object.prototype.hasOwnProperty.call(railThreads.bot, botId)
          && String(railThreads.bot[botId].threadId || "") === id) { return botId; }
    }
    return "";
  }

  // 一个 Bot 的状态：活事件 > 派活任务 > 会话 > 空闲。
  // 「没有会话行」确实是空闲：内核在 run 开始执行之前就 `ensure_session`，所以真有回合在跑时
  // 一定读得到 active。这里不猜、也不看名字。
  function railStatusFor(botId) {
    if (railLiveRun[botId]) { return railLiveRun[botId]; }
    var task = railTaskState[botId];
    if (task === "running") { return RAIL_RUN_TEXT.running; }
    if (task === "queued") { return RAIL_RUN_TEXT.queued; }
    if (railSessionState[botId] === "active") { return RAIL_RUN_TEXT.running; }
    return { dot: "idle", text: "空闲" };
  }

  function railTimeText(epochSeconds) {
    if (!epochSeconds) { return ""; }
    // 复用收件箱那个相对时间（同一个页面里只有一份时间文案）。
    return relativeTime(Number(epochSeconds), Date.now());
  }

  // 把读到的/事件带来的元数据贴到**已经存在的行**上（不重建 DOM，不打断焦点与选中）。
  function applyRailMeta() {
    var rows = railEl.querySelectorAll(".cbot");
    for (var i = 0; i < rows.length; i++) {
      var row = rows[i];
      var botId = String(row.dataset.railBotId || "");
      var bot = botById(botId);
      var status = railStatusFor(botId);
      var dot = row.querySelector(".rkb-dot");
      if (dot) {
        dot.className = "rkb-dot " + status.dot;
        dot.title = "状态：" + status.text;
      }
      var snip = row.querySelector(".snip");
      if (snip && bot) {
        var folder = bot.folderId ? folderNameOf(String(bot.folderId)) : "";
        // 状态是文字，不只是颜色（U01a-S07）：snippet 第一段就是它。
        // D09：角色徽标也要在这里重建——`textContent = …` 会把 makeRailBotRow 放进去的
        // badge 节点一起抹掉（U01c 的元数据回填晚于名册渲染）。顺序保持 U01c 的契约：
        // **状态文字是第一段**，角色徽标其后，再是权限与分组。
        snip.textContent = "";
        snip.appendChild(document.createTextNode(status.text + " · "));
        snip.appendChild(roleBadge(bot.role));
        snip.appendChild(document.createTextNode(
          " 权限 " + String(bot.permission || "—") + (folder ? " · " + folder : "")));
      }
      var time = row.querySelector(".t");
      var thread = railThreads.bot[botId];
      if (time) {
        time.textContent = thread ? railTimeText(thread.lastMessageAt) : "";
        time.title = thread
          ? (thread.lastMessageAt ? "最近一条消息" : "这个 Bot 还没有消息")
          : "还没有会话";
      }
      row.dataset.railMeta = "ready";
    }
    var groups = railEl.querySelectorAll(".cgroup");
    for (var g = 0; g < groups.length; g++) {
      var groupRow = groups[g];
      var groupId = String(groupRow.dataset.railGroupId || "");
      var groupTime = groupRow.querySelector(".t");
      if (groupTime) {
        var groupThread = railThreads.group[groupId];
        groupTime.textContent = groupThread ? railTimeText(groupThread.lastMessageAt) : "";
      }
    }
    var repos = railEl.querySelectorAll(".crepo");
    for (var r = 0; r < repos.length; r++) {
      applyRepoCount(repos[r], String(repos[r].dataset.railRepoId || ""));
    }
  }

  function applyRepoCount(row, repoId) {
    var count = railPending[repoId];
    var existing = row.querySelector(".cnt");
    if (typeof count !== "number" || count <= 0) {
      if (existing && existing.parentNode) { existing.parentNode.removeChild(existing); }
      row.dataset.railPending = railPendingFailed[repoId] ? "unknown"
        : (typeof count === "number" ? "0" : "");
      return;
    }
    var pill = existing;
    if (!pill) {
      pill = document.createElement("span");
      pill.className = "cnt";
      // U06：收件箱徽标（`.icnt`）如果已经在行里，`.cnt` 要插在它**前面**——两个胶囊的
      // 右对齐由 CSS 的 `.cnt { margin-left:auto }` + `.cnt + .icnt { margin-left:4px }` 决定。
      var inboxPill = row.querySelector(".icnt");
      if (inboxPill) { row.insertBefore(pill, inboxPill); }
      else { row.appendChild(pill); }
    }
    pill.textContent = String(count);
    pill.title = count + " 个待审变更";
    row.dataset.railPending = String(count);
  }

  function railPendingTotal() {
    var total = 0;
    var known = false;
    var failed = false;
    for (var repoId in railPending) {
      if (!Object.prototype.hasOwnProperty.call(railPending, repoId)) { continue; }
      total += railPending[repoId];
      known = true;
    }
    for (var key in railPendingFailed) {
      if (Object.prototype.hasOwnProperty.call(railPendingFailed, key)) { failed = true; }
    }
    return { total: total, known: known, failed: failed };
  }

  function setNotifyCount(total) {
    var badge = document.getElementById("rail-notify-count");
    if (!badge) { return; }
    if (typeof total === "number" && total > 0) {
      badge.textContent = String(total);
      badge.hidden = false;
    } else {
      badge.textContent = "";
      badge.hidden = true;   // 0 或未知都不出数字
    }
  }

  function renderNotifyBody() {
    var body = document.getElementById("rail-notify-body");
    if (!body) { return; }
    body.textContent = "";
    if (railRepos.length === 0) {
      var none = document.createElement("p");
      none.className = "crail-pop-empty";
      none.textContent = "还没有绑定仓库";
      body.appendChild(none);
      return;
    }
    var shown = 0;
    for (var i = 0; i < railRepos.length; i++) {
      var repo = railRepos[i];
      var repoId = String(repo.repoId || "");
      var count = railPending[repoId];
      if (typeof count !== "number" || count <= 0) { continue; }
      shown += 1;
      var item = document.createElement("button");
      item.type = "button";
      item.className = "crail-pop-item";
      var name = document.createElement("span");
      name.className = "n";
      name.textContent = String(repo.name || "（未命名仓库）");
      var c = document.createElement("span");
      c.className = "c";
      c.textContent = count + " 待审";
      item.appendChild(name);
      item.appendChild(c);
      (function (id, repoName) {
        item.addEventListener("click", function () {
          closeRailNotify();
          selectRail("repo", id, repoName);
        });
      }(repoId, String(repo.name || "")));
      body.appendChild(item);
    }
    var failed = false;
    for (var key in railPendingFailed) {
      if (Object.prototype.hasOwnProperty.call(railPendingFailed, key)) { failed = true; }
    }
    if (shown === 0) {
      var empty = document.createElement("p");
      empty.className = "crail-pop-empty";
      empty.textContent = failed ? "读取待审变更失败：数量未知" : "没有待审变更";
      body.appendChild(empty);
    }
  }

  function refreshNotify() {
    var info = railPendingTotal();
    // 有任何一个仓库读失败 → 总数未知，不出数字（未知不渲染成 0）。
    setNotifyCount(info.failed ? null : info.total);
    renderNotifyBody();
  }

  function loadRailMeta() {
    var token = ++railMetaToken;
    request("thread.list", { limit: 100 }, function (err, data) {
      if (token !== railMetaToken) { return; }
      if (!err && Array.isArray(data)) {
        for (var i = 0; i < data.length; i++) {
          var thread = data[i] || {};
          var kind = String(thread.kind || "");
          var key = kind === "bot" ? String(thread.botId || "")
            : kind === "group" ? String(thread.groupId || "")
              : kind === "repo" ? String(thread.repoId || "") : "";
          if (!key) { continue; }
          // thread.list 已按 lastMessageAt desc 排好：每个键的第一条就是最新的。
          if (!railThreads[kind] || railThreads[kind][key]) { continue; }
          railThreads[kind][key] = thread;
        }
      }
      loadRailSessions(token);
      loadRailPending(token);
      applyRailMeta();
    });
  }

  // 会话状态：每个「有会话」的 Bot 一次 `session.get`（帧没有批量形式）。按 botId 去重，
  // 所以名册先到还是会话先到都能补齐；重连时 `railResetMeta` 清空重来。
  function loadRailSessions(token) {
    for (var botId in railThreads.bot) {
      if (!Object.prototype.hasOwnProperty.call(railThreads.bot, botId)) { continue; }
      if (railSessionAsked[botId]) { continue; }
      var thread = railThreads.bot[botId];
      if (!thread || !thread.threadId) { continue; }
      railSessionAsked[botId] = true;
      (function (id, threadId) {
        request("session.get", { threadId: String(threadId), botId: id }, function (err, data) {
          if (token !== railMetaToken) { return; }
          if (!err && data && typeof data.state === "string") {
            railSessionState[id] = data.state;
          }
          applyRailMeta();
        });
      }(botId, thread.threadId));
    }
  }

  // 派活状态：每个 Bot 一次 `task.latest`。同样按 botId 去重（名册到了再补一轮）。
  function railLoadPerBot(token) {
    for (var i = 0; i < railBots.length; i++) {
      var botId = String(railBots[i].botId || "");
      if (!botId || railTaskAsked[botId]) { continue; }
      railTaskAsked[botId] = true;
      (function (id) {
        request("task.latest", { botId: id }, function (err, data) {
          if (token !== railMetaToken) { return; }
          if (!err && data && typeof data.state === "string") {
            railTaskState[id] = data.state;
          }
          applyRailMeta();
        });
      }(botId));
    }
  }

  // 每个仓库的待审计数（也是通知角标的来源）。一个仓库一次，失败单独记账。
  function loadRailPending(token) {
    for (var i = 0; i < railRepos.length; i++) {
      (function (repoId) {
        request("candidate.list", { repoId: repoId, reviewState: "local_only" },
          function (err, data) {
            if (token !== railMetaToken) { return; }
            if (err) {
              delete railPending[repoId];
              railPendingFailed[repoId] = true;
            } else if (Array.isArray(data)) {
              delete railPendingFailed[repoId];
              railPending[repoId] = data.length;
            }
            applyRailMeta();
            refreshNotify();
          });
      }(String(railRepos[i].repoId || "")));
    }
    refreshNotify();
  }

  // 活数据：`run.started` / `run.updated` 一到就改点（不等下一次读帧）。
  // 注意：这两个 topic 也可能被会话渲染器认领（打开的那个会话），所以这个钩子挂在上游，
  // 与认领无关——左栏的状态不该取决于你正开着哪个会话。
  function railNoteRun(topic, data) {
    if (!data) { return; }
    var runId = String(data.runId || "");
    var botId = data.botId ? String(data.botId) : (railRunBot[runId] || "");
    if (!botId && data.threadId) { botId = railBotIdForThread(String(data.threadId)); }
    if (!botId && topic === "run.started") {
      var threadId = String(data.threadId || "");
      if (threadId) {
        for (var b = 0; b < railBots.length; b++) {
          var candidate = railThreads.bot[String(railBots[b].botId || "")];
          if (candidate && String(candidate.threadId || "") === threadId) {
            botId = String(railBots[b].botId || "");
            break;
          }
        }
      }
    }
    if (!botId) { return; }
    if (runId) { railRunBot[runId] = botId; }
    var state = String(data.state || "");
    railLiveRun[botId] = RAIL_RUN_TEXT[state] || { dot: "idle", text: "空闲" };
    applyRailMeta();
  }

  // ---- 搜索（U01c-S11）：筛已经渲染好的行，不发帧（D3） ----
  // `data-state` 仍归「加载/空/错」那一轴；筛选是第二根轴（`#rail[data-filtering]`），
  // 两根轴互不改写，所以「筛不到」永远不会被显示成「没有数据」。
  function railRowHaystack(row) {
    var parts = [];
    var nm = row.querySelector(".nm");
    var sub = row.querySelector(".snip") || row.querySelector(".grp");
    if (nm) { parts.push(nm.textContent || ""); }
    if (sub) { parts.push(sub.textContent || ""); }
    return parts.join(" ").toLowerCase();
  }

  function applyRailFilter() {
    var query = railFilter.toLowerCase();
    var filtering = query !== "";
    if (filtering) { railEl.dataset.filtering = "1"; }
    else { delete railEl.dataset.filtering; }
    var kinds = [
      { section: "sec-bots", rows: "#rail-bots-list .cbot", folders: true },
      { section: "sec-groups", rows: "#rail-groups-list .cgroup", folders: false },
      { section: "sec-repos", rows: "#rail-repos-list .crepo", folders: false }
    ];
    for (var k = 0; k < kinds.length; k++) {
      var spec = kinds[k];
      var section = document.getElementById(spec.section);
      if (!section) { continue; }
      // 第一轮：每行自己是否命中。
      var rows = section.querySelectorAll(spec.rows);
      for (var i = 0; i < rows.length; i++) {
        rows[i].dataset.railHit = (!filtering
          || railRowHaystack(rows[i]).indexOf(query) >= 0) ? "1" : "0";
      }
      // 第二轮：分组。命中分组名 = 命中这个分组的全部行（用户找的是"那个分组里的东西"）；
      // 否则分组只在有命中行时留场。
      if (spec.folders) {
        var folders = section.querySelectorAll(".bot-folder");
        for (var f = 0; f < folders.length; f++) {
          var folderName = folders[f].querySelector(".fn");
          var byName = folderName && filtering
            && String(folderName.textContent || "").toLowerCase().indexOf(query) >= 0;
          var keep = !filtering || byName;
          var kids = folders[f].querySelectorAll(".cbot");
          if (byName) {
            for (var c = 0; c < kids.length; c++) { kids[c].dataset.railHit = "1"; }
          }
          if (!keep) {
            for (var d = 0; d < kids.length; d++) {
              if (kids[d].dataset.railHit === "1") { keep = true; break; }
            }
          }
          folders[f].hidden = !keep;
        }
      }
      // 第三轮：按命中标记真正显隐，并数出可见行。
      var visible = 0;
      for (var r = 0; r < rows.length; r++) {
        var hitRow = rows[r].dataset.railHit !== "0";
        rows[r].hidden = !hitRow;
        if (hitRow) { visible += 1; }
      }
      section.dataset.nomatch = filtering && visible === 0 ? "1" : "0";
    }
  }

  function setRailFilter(value) {
    railFilter = String(value || "").trim();
    applyRailFilter();
  }

  function openRailSearch() {
    var box = document.getElementById("rail-search");
    var input = document.getElementById("rail-search-input");
    var btn = document.getElementById("rail-search-btn");
    if (!box || !input) { return; }
    box.hidden = false;
    if (btn) { btn.setAttribute("aria-expanded", "true"); }
    input.focus();
    input.select();
  }

  function closeRailSearch() {
    var box = document.getElementById("rail-search");
    var input = document.getElementById("rail-search-input");
    var btn = document.getElementById("rail-search-btn");
    if (!box || !input) { return; }
    box.hidden = true;
    input.value = "";
    setRailFilter("");
    if (btn) { btn.setAttribute("aria-expanded", "false"); }
  }

  function closeRailNotify() {
    var pop = document.getElementById("rail-notify-pop");
    var btn = document.getElementById("rail-notify");
    if (!pop) { return; }
    pop.hidden = true;
    if (btn) { btn.setAttribute("aria-expanded", "false"); }
  }

  function toggleRailNotify() {
    var pop = document.getElementById("rail-notify-pop");
    var btn = document.getElementById("rail-notify");
    if (!pop) { return; }
    var open = pop.hidden;
    pop.hidden = !open;
    if (btn) { btn.setAttribute("aria-expanded", open ? "true" : "false"); }
    if (open) {
      renderNotifyBody();
      // 打开时重读一次：角标是连接那一刻的账，用户点开时它应该是最新的。
      loadRailPending(railMetaToken);
    }
  }

  // 左栏外设的接线（U01c）。三个入口共用 U01b 已有的四个弹窗——这里不新建任何创建路径。
  (function wireRailPeripherals() {
    var searchBtn = document.getElementById("rail-search-btn");
    var searchInput = document.getElementById("rail-search-input");
    var notifyBtn = document.getElementById("rail-notify");
    var notifyPop = document.getElementById("rail-notify-pop");
    var offlineRetry = document.getElementById("rail-offline-retry");
    if (offlineRetry) {
      offlineRetry.addEventListener("click", function () {
        if (typeof reconnect === "function") { reconnect(); }
      });
    }
    var newBot = document.getElementById("new-bot");
    var newGroup = document.getElementById("new-group-inline");
    var botsAdd = document.getElementById("rail-bots-add");
    var groupsAdd = document.getElementById("rail-groups-add");
    var reposAdd = document.getElementById("rail-repos-add");

    function open(kind) {
      if (kind === "bot") { openNewBotDialog(); }
      else if (kind === "group") { openGroupDialog(); }
      else if (kind === "repo") { openRepoDialog(); }
    }
    if (newBot) { newBot.addEventListener("click", function () { open("bot"); }); }
    if (newGroup) { newGroup.addEventListener("click", function () { open("group"); }); }
    if (botsAdd) { botsAdd.addEventListener("click", function () { open("bot"); }); }
    if (groupsAdd) { groupsAdd.addEventListener("click", function () { open("group"); }); }
    if (reposAdd) { reposAdd.addEventListener("click", function () { open("repo"); }); }

    if (searchBtn) {
      searchBtn.addEventListener("click", function () {
        var box = document.getElementById("rail-search");
        closeRailNotify();
        if (box && !box.hidden) { closeRailSearch(); } else { openRailSearch(); }
      });
    }
    if (searchInput) {
      searchInput.addEventListener("input", function () { setRailFilter(searchInput.value); });
      searchInput.addEventListener("keydown", function (ev) {
        if (ev.key === "Escape") { ev.preventDefault(); closeRailSearch(); }
      });
    }
    if (notifyBtn) {
      notifyBtn.addEventListener("click", function () {
        closeRailSearch();
        toggleRailNotify();
      });
    }
    document.addEventListener("click", function (ev) {
      if (!notifyPop || notifyPop.hidden) { return; }
      var target = ev.target;
      if (notifyPop.contains(target) || (notifyBtn && notifyBtn.contains(target))) { return; }
      closeRailNotify();
    });
    document.addEventListener("keydown", function (ev) {
      if (ev.key === "Escape" && notifyPop && !notifyPop.hidden) { closeRailNotify(); }
    });
  }());

  // S18 D6：`hint` 是「为什么断了 / 下一步做什么」。连上或重连中必须清掉，
  // 否则上一次的「内核不可达」会留在屏幕上给一次成功的连接陪跑。
  function setState(state, text, hint) {
    statusEl.dataset.state = state;
    statusText.textContent = text;
    if (hint) { statusHint.textContent = hint; statusHint.hidden = false; }
    else { statusHint.textContent = ""; statusHint.hidden = true; }
    button.style.display = state === "disconnected" ? "inline-block" : "none";
    button.disabled = false;
    // U10 / U01a-S21：左栏也有一条自己的离线行（原因 + 重连）；连上/重连中就收掉。
    if (typeof setRailOffline === "function") {
      setRailOffline(state === "disconnected", hint || text);
    }
    content.classList.toggle("stale", state !== "connected");
    setRepoState(state, text);
    // U02：断连时输入条如实说「未知」，不假装还能发（规格 D10 / B14）；右栏的读帧失败
    // 各自会显示映射后的错误，这里只保证输入条立刻变成 disabled。
    // U04：断连横幅 + 恢复后只重取**当前**页（不白屏、不重放全部请求）。
    if (typeof u04OnConnection === "function") { u04OnConnection(state); }
    // U06：收件箱的断连横幅与恢复重读（只影响已经打开的收件箱，不影响别的视图）。
    if (typeof ixOnConnection === "function") { ixOnConnection(state); }
    if (typeof syncChatComposer === "function") {
      var chatKeys = ["bot", "group", "repo"];
      for (var ci = 0; ci < chatKeys.length; ci++) {
        syncChatComposer(chatSurfaces[chatKeys[ci]]);
      }
    }
  }

  // 「没连上」≠「没有仓库」（D1）：连接没就绪时只显示状态文案，**不**显示空列表提示。
  // 具体的显隐由 CSS 的 `#repos[data-state=…]` 决定；这里只改一个属性（T8：别逐个 style.display）。
  function setRepoState(state, text) {
    if (state === "loading") { repoState.textContent = "正在加载…"; }
    else if (state === "reconnecting") { repoState.textContent = "正在连接内核…"; }
    else if (state === "connected") { repoState.textContent = "已连接"; }
    else { repoState.textContent = "已断开：内核没有连着，仓库列表未知"; }
    reposEl.dataset.state = state === "connected" ? "ready" : state;
    if (state === "connected") {
      // 连接恢复：差异面板若还停在 idle（断连时已被清空），把「已断开」文案换回提示。
      // **不**自动重发 diff（D9：diff 是查询历史动作，重放会覆盖用户正在看的对比）。
      if (diffEl.dataset.state === "idle") { diffState.textContent = DIFF_HINT; }
      loadRepos();
      loadRail();   // U01a：连上/重连 → 左栏三段一起重取（规格 D6）
      // U07：设置的唯一真值是服务端（settings.get）；连上就取一次，断连时下面会清成未知。
      loadSettings();
      return;
    }
    resetRail();    // U01a：断连 → 三段清空并回「已断开：…未知」，绝不显示空列表
    repoEmpty.hidden = true;
    reposError.hidden = true;
    bindInput.disabled = true;
    bindButton.disabled = true;
    // S4 D6：断连/重连中分支面板回 idle 并**清空列表**——不许留着旧数据装新鲜。
    // 选中仓库保留（不清 selectedRepoId）：重连后 renderRepos 会沿 loadRepos 同一条路径重取。
    resetBranches("idle", state === "disconnected"
      ? "已断开：分支列表未知"
      : "正在连接内核…");
    // S5 D9：差异面板同一纪律——断连回 idle + 「已断开：差异未知」+ 清空，不留旧 diff。
    resetDiff("idle", state === "disconnected" ? "已断开：差异未知" : "正在连接内核…");
    // S6 D8：Bots 与 charter 两个面板一起回 idle 并清空（不留旧 charter）。选中的 Bot
    // 与 repo 强绑定，不清 selectedBotId：重连后由 renderBots 重放（D8）。
    resetBots("idle", state === "disconnected" ? "已断开：Bot 列表未知" : "正在连接内核…");
    resetCharter("idle", state === "disconnected" ? "已断开：charter 未知" : "正在连接内核…");
    // S7 D9：工作区卡片同一纪律——断连回 idle + 「已断开：工作区未知」+ 清空路径/分支。
    resetWorkspace("idle", state === "disconnected" ? "已断开：工作区未知" : "正在连接内核…");
    // S9：Agent 检测结果属于上一次连接，断连后不许留着装新鲜（重连要重新点检测）。
    resetAgent("idle", state === "disconnected"
      ? "已断开：Agent 状态未知"
      : AGENT_HINT);
    // S10：派活卡片同一纪律。任务属于上一次连接——内核重启后它的 worker 已经不在了，
    // 留着「运行中」的灯就是撒谎； taskId 也一并清（evt 只认连接内产生的任务）。
    resetTask("idle", state === "disconnected" ? "已断开：任务状态未知" : TASK_HINT);
    resetAudit("idle", state === "disconnected" ? "已断开：审计未知" : "正在连接内核…");
    resetCandidate("idle", CANDIDATE_HINT);   // S11：候选也属于上一次连接
    resetInbox("idle", INBOX_HINT);           // S12：收件箱也属于上一次连接
    resetContext("idle", state === "disconnected"
      ? "已断开：上下文未知" : "正在连接内核…");  // S17：上下文清单也属于上一次连接
    // U07：设置属于**上一次**连接——不保留、也不假装保存过。面板重开时再取。
    settingsWritable = false;
    currentSettings = null;
    setSettingsBusy(false);
    setSettingsNote(state === "disconnected" ? "已断开：设置未知" : "正在连接内核…",
      state === "disconnected" ? "error" : "");
  }

  // 可读中文错误（07 §1.3 按码映射；表外的码给通用文案，不把服务端 message 贴到页面上）
  function errorText(code) { return ERROR_TEXT[code] || UNKNOWN_CODE_TEXT; }

  function showRepoError(text) { reposError.textContent = text; reposError.hidden = false; }
  function clearRepoError() { reposError.textContent = ""; reposError.hidden = true; }

  // 一行仓库：名称 + 默认分支（验收 1 要求两个都要显示）。
  // S4 起整行可选中（D6）：tabindex + role=button，click 与 Enter/Space 都能选，
  // 选中时 data-selected="true"。文本一律 textContent（仓库名是用户数据）。
  function renderRepos(list) {
    repoList.textContent = "";               // 先清空再重建，避免旧行残留
    for (var i = 0; i < list.length; i++) {
      var repo = list[i] || {};
      var repoId = String(repo.repoId || "");
      var repoName = String(repo.name || "（未命名）");
      // S5 D9：点分支行时 base = 仓库 defaultBranch。存在这里而不是 selectRepo 的参数上，
      // 是为了不改 S4 的既有行结构/回调形状。
      repoDefaultBranches[repoId] = repo.defaultBranch || null;
      var li = document.createElement("li");
      li.dataset.repoId = repoId;
      li.tabIndex = 0;                       // 键盘可达：Tab 能聚焦，Enter/Space 能选
      li.setAttribute("role", "button");
      var name = document.createElement("span");
      name.className = "repo-name";
      name.textContent = repoName;
      var meta = document.createElement("span");
      meta.className = "repo-meta";
      meta.textContent = "默认分支 " + (repo.defaultBranch || "（未知）");
      li.appendChild(name);
      li.appendChild(meta);
      // S12 D1：入口在仓库条目下（不新增第 8 个 tab）。stopPropagation 防止冒泡
      // 触发整行的 selectRepo 两次；入口自己选仓库并展开收件箱。
      var inboxLink = document.createElement("span");
      inboxLink.className = "repo-inbox-link";
      inboxLink.tabIndex = 0;
      inboxLink.setAttribute("role", "button");
      inboxLink.textContent = "变更收件箱";
      (function (rowId, rowName) {
        var openInbox = function (ev) {
          ev.stopPropagation();
          if (ev.preventDefault) { ev.preventDefault(); }
          selectRepo(rowId, rowName);   // 内部已 loadInbox()
          inboxEl.scrollIntoView({ block: "nearest" });
        };
        inboxLink.addEventListener("click", openInbox);
        inboxLink.addEventListener("keydown", function (ev) {
          if (ev.key === "Enter" || ev.key === " " || ev.key === "Spacebar") {
            openInbox(ev);
          }
        });
      }(repoId, repoName));
      li.appendChild(inboxLink);
      // 闭包捕获当前行的 id/name：回调里不能用循环变量（var 是函数作用域）
      (function (rowId, rowName) {
        li.addEventListener("click", function () { selectRepo(rowId, rowName); });
        li.addEventListener("keydown", function (ev) {
          if (ev.key === "Enter" || ev.key === " " || ev.key === "Spacebar") {
            ev.preventDefault();             // 防 Space 滚动页面
            selectRepo(rowId, rowName);
          }
        });
      }(repoId, repoName));
      repoList.appendChild(li);
    }
    // 只有「真的拿到了一个（可能为空的）列表」时才能说「还没有仓库」
    repoEmpty.hidden = list.length !== 0;
    // U01a：一次 repo.list，两处渲染（规格 D9）。放在 `stillListed` 的早退之前——没选仓库时
    // 这一段也会 return，早退之后再赋值就等于"左栏仓库段永远停在绑定前"。
    railRepos = Array.isArray(list) ? list : [];
    if (railSections.repo.root.dataset.state !== "loading") { renderRailRepos(); }
    // U06：仓库列表一到就补一轮收件箱计数（徽标与 chrome 链接都吃这一份服务端计数）。
    // 放在 `stillListed` 早退**之前**：没有选中仓库时下面会 return，早退之后调用就永远等不到
    // 第一次读（与 U01a D9 的注释同一个坑）。
    if (typeof ixLoadRailCounts === "function") { ixLoadRailCounts(); }
    if (typeof ixApplyDeepLink === "function") { ixApplyDeepLink(); }
    // 列表是整体重建的：**必须恢复选中标记**，否则每次 repo.list 都会把选中样式冲掉（D6）。
    var stillListed = false;
    for (var j = 0; j < list.length; j++) {
      if (String((list[j] || {}).repoId || "") === selectedRepoId) { stillListed = true; break; }
    }
    if (!stillListed) {
      // 选中的仓库从列表里消失（解绑 / 换了库）：回 idle 并清空（D6）
      selectedRepoId = null;
      selectedRepoName = "";
      selectedBotId = null;
      selectedBotName = "";
      resetBranches("idle", "从左侧选择一个仓库");
      resetDiff("idle", DIFF_HINT);   // S5 D9：差异面板一起清空，不留上一个仓库的对比
      resetBots("idle", BOT_HINT);    // S6 D8：Bots 与 charter 一起回 idle（选中的 Bot 随仓库消失）
      resetCharter("idle", CHARTER_HINT);
      resetWorkspace("idle", WORKSPACE_HINT);   // S7 D9：工作区同理
      resetTask("idle", TASK_HINT);   // S10：派活卡片跟着 Bot 走，Bot 作废它就作废
      resetCandidate("idle", CANDIDATE_HINT);  // S11：候选跟着仓库走
      resetInbox("idle", INBOX_HINT);           // S12：收件箱跟着仓库走
      return;
    }
    applyRepoSelection();
    loadBranches();   // 重连且仍有选中仓库 → 与 loadRepos 同一条路径自动重取（D6）
    loadBots();       // S6 D8：重连仍选中仓库 → 重取 bot.list（charter 面板不清空）
    loadWorkspace();  // S7 D9：重连仍选中仓库 → 重取 worktree.list（D4：git 是事实源）
    loadLatestCandidate();  // S11：重连后候选也重取（连接不保存订阅状态）
    loadInbox();            // S12：重连后收件箱也重取（筛选保留，列表重读）
  }

  function loadRepos() {
    bindInput.disabled = false;
    bindButton.disabled = false;
    if (!request("repo.list", {}, function (err, data) {
      if (err) { showRepoError("读取仓库列表失败（" + err + "）"); return; }
      renderRepos(Array.isArray(data) ? data : []);
    })) { showRepoError("连接尚未就绪"); }
  }

  // -------------------------------------------------------------------------
  // 分支面板（S4 D6）。三条纪律：
  //   1. 显隐只由 CSS 的 `#branches[data-state=…]` 决定，这里只改 data-state 与 hidden（T8）；
  //   2. 断连时回 idle 并清空（resetBranches），选中仓库保留给重连自动重取；
  //   3. 快速切仓库时旧回包不能覆盖新结果（branchRequestToken）。
  // -------------------------------------------------------------------------

  function branchErrorText(code) {
    return ERROR_TEXT[code] || BRANCH_ERROR_FALLBACK;   // 表外的码不显示"绑定失败"
  }

  function branchesTitleText() {
    return selectedRepoId ? ("分支 · " + selectedRepoName) : "分支";
  }

  function resetBranches(state, text) {
    branchRequestToken += 1;            // 让在途请求的回包作废
    branchesEl.dataset.state = state;
    branchesTitle.textContent = branchesTitleText();
    branchesState.textContent = text;
    branchList.textContent = "";
    branchesError.textContent = "";
    branchesError.hidden = true;
    branchEmpty.hidden = true;
  }

  function applyRepoSelection() {
    var rows = repoList.querySelectorAll("li[data-repo-id]");
    for (var i = 0; i < rows.length; i++) {
      if (selectedRepoId !== null && rows[i].dataset.repoId === selectedRepoId) {
        rows[i].dataset.selected = "true";
        rows[i].setAttribute("aria-current", "true");
      } else {
        delete rows[i].dataset.selected;
        rows[i].removeAttribute("aria-current");
      }
    }
  }

  // 一行分支：.branch-name / .branch-sha（8 位）/ .branch-current（仅当前，文本「当前」）/
  // .branch-upstream（**有** upstream 才创建；null 时连 span 都不建，不放占位符）。
  function renderBranches(list) {
    branchList.textContent = "";
    for (var i = 0; i < list.length; i++) {
      var branch = list[i] || {};
      var branchName = String(branch.name || "");
      var li = document.createElement("li");
      li.dataset.branchName = branchName;
      // S5 D9：分支行键盘可达（与左栏仓库行一致）；click 与 Enter/Space 走同一条路径。
      li.tabIndex = 0;
      li.setAttribute("role", "button");
      (function (rowName) {
        li.addEventListener("click", function () { selectBranch(rowName); });
        li.addEventListener("keydown", function (ev) {
          if (ev.key === "Enter" || ev.key === " " || ev.key === "Spacebar") {
            ev.preventDefault();     // 防 Space 滚动页面
            selectBranch(rowName);
          }
        });
      }(branchName));
      var name = document.createElement("span");
      name.className = "branch-name";
      name.textContent = branchName;
      var sha = document.createElement("span");
      sha.className = "branch-sha";
      sha.textContent = String(branch.sha || "");
      li.appendChild(name);
      li.appendChild(sha);
      if (branch.upstream) {
        var upstream = document.createElement("span");
        upstream.className = "branch-upstream";
        upstream.textContent = "上游 " + String(branch.upstream);
        li.appendChild(upstream);
      }
      if (branch.isCurrent) {
        var current = document.createElement("span");
        current.className = "branch-current";
        current.textContent = "当前";
        li.appendChild(current);
      }
      branchList.appendChild(li);
    }
    applyBranchSelection();   // 列表整体重建：恢复选中标记（同 renderRepos 的纪律）
  }

  function loadBranches() {
    if (selectedRepoId === null) { return; }
    var repoId = selectedRepoId;
    var token = ++branchRequestToken;
    branchesTitle.textContent = branchesTitleText();
    branchesEl.dataset.state = "loading";
    branchesState.textContent = "正在读取分支…";
    branchList.textContent = "";        // 换仓库时先清掉上一个仓库的分支，不混着显示
    branchesError.textContent = "";
    branchesError.hidden = true;
    branchEmpty.hidden = true;
    var id = request("repo.branches", { repoId: repoId }, function (err, data) {
      if (token !== branchRequestToken) { return; }   // 过期回包：切了仓库或已断连
      if (err) {
        branchesEl.dataset.state = "error";
        branchesError.textContent = branchErrorText(err);
        branchesError.hidden = false;
        return;
      }
      var rows = Array.isArray(data) ? data : [];
      renderBranches(rows);
      branchesEl.dataset.state = "ready";
      // 空仓库：ready + 空态（**不是** error、**不是**空白，D6）
      branchEmpty.hidden = rows.length !== 0;
    });
    if (id === null) {                  // 连接没就绪：不装成"这个仓库没有分支"
      if (token === branchRequestToken) { resetBranches("idle", "连接尚未就绪"); }
    }
  }

  // -------------------------------------------------------------------------
  // 差异面板（S5 D9）。三条纪律与分支面板同源：
  //   1. 显隐只由 CSS 的 `#diff[data-state=…]` 与 hidden 属性决定，这里只改这两样（T8）；
  //   2. 断连 / 切仓库回 idle 并清空（resetDiff），不留旧 diff 装新鲜；
  //   3. 快速切换时旧回包不能覆盖新结果（diffRequestToken）。
  // diff 文本一律 textContent：文件名可能是 `<script>`，它是**不可信文本**（05 §4.2 同一精神）。
  // -------------------------------------------------------------------------

  function diffErrorText(code) {
    return ERROR_TEXT[code] || DIFF_ERROR_FALLBACK;   // 表外的码不显示「绑定失败」
  }

  function diffTitleText() {
    return selectedRepoId ? ("差异 · " + selectedRepoName) : "差异";
  }

  // 清内容但**不动**分支行选中：点分支 / 发起请求时用；resetDiff 才连选中一起清。
  function clearDiffContent(state, text) {
    diffRequestToken += 1;            // 让在途请求的回包作废
    diffEl.dataset.state = state;
    diffTitle.textContent = diffTitleText();
    diffState.textContent = text;
    diffError.textContent = "";
    diffError.hidden = true;
    diffTruncated.hidden = true;
    diffStat.textContent = "";
    diffStat.hidden = true;
    diffPatch.textContent = "";
    diffPatch.hidden = true;
  }

  function applyBranchSelection() {
    var rows = branchList.querySelectorAll("li[data-branch-name]");
    for (var i = 0; i < rows.length; i++) {
      if (selectedBranchName !== null && rows[i].dataset.branchName === selectedBranchName) {
        rows[i].dataset.selected = "true";
        rows[i].setAttribute("aria-current", "true");
      } else {
        delete rows[i].dataset.selected;
        rows[i].removeAttribute("aria-current");
      }
    }
  }

  function resetDiff(state, text) {   // 切仓库 / 断连 / 清空：连分支行选中一起清
    selectedBranchName = null;
    clearDiffContent(state, text);
    applyBranchSelection();
  }

  // D9 的行分类顺序**必须照这个顺序判**：`+++ `/`--- ` 是文件头，不能算 add/del；
  // `+`/`-` 前缀不能先判。`\\` 开头是 "\\ No newline at end of file" 这种元信息行。
  function diffLineKind(line) {
    if (line.indexOf("diff --git ") === 0 || line.indexOf("index ") === 0
      || line.indexOf("new file mode ") === 0 || line.indexOf("deleted file mode ") === 0
      || line.indexOf("old mode ") === 0 || line.indexOf("new mode ") === 0
      || line.indexOf("\\\\") === 0) { return "meta"; }
    if (line.indexOf("@@") === 0) { return "hunk"; }
    if (line.indexOf("+++ ") === 0 || line.indexOf("--- ") === 0) { return "meta"; }
    if (line.indexOf("+") === 0) { return "add"; }
    if (line.indexOf("-") === 0) { return "del"; }
    return "ctx";
  }

  function renderDiffPatch(patch) {
    diffPatch.textContent = "";       // 重建前先扔掉旧行
    var lines = patch.split("\\n");
    for (var i = 0; i < lines.length; i++) {
      if (lines[i] === "" && i === lines.length - 1) { continue; }  // 末尾换行不算内容
      var row = document.createElement("div");
      row.className = "diff-line diff-" + diffLineKind(lines[i]);
      row.textContent = lines[i];     // 不可信文本：只进 textContent
      diffPatch.appendChild(row);
    }
  }

  function diffStatText(stat) {
    return String(stat.filesChanged || 0) + " 个文件 · +" + String(stat.insertions || 0)
      + " −" + String(stat.deletions || 0);
  }

  function requestDiff(base, head) {
    if (selectedRepoId === null) { return; }
    var repoId = selectedRepoId;
    var token = ++diffRequestToken;
    diffEl.dataset.state = "loading";
    diffTitle.textContent = diffTitleText();
    diffState.textContent = "正在读取差异…";
    diffError.textContent = "";
    diffError.hidden = true;
    diffTruncated.hidden = true;
    diffStat.textContent = "";
    diffStat.hidden = true;
    diffPatch.textContent = "";
    diffPatch.hidden = true;
    var id = request("repo.diff", { repoId: repoId, base: base, head: head },
      function (err, data) {
        if (token !== diffRequestToken) { return; }   // 过期回包：切了仓库 / 断连 / 换了对比
        if (err) {
          diffEl.dataset.state = "error";
          diffError.textContent = diffErrorText(err);  // 按码映射，不看 message
          diffError.hidden = false;
          return;
        }
        var payload = data || {};
        var stat = payload.stat || {};
        var patch = typeof payload.patch === "string" ? payload.patch : "";
        diffEl.dataset.state = "ready";
        diffStat.textContent = diffStatText(stat);
        diffStat.hidden = false;
        renderDiffPatch(patch);
        diffPatch.hidden = patch === "";               // 空差异只显示统计（D6）
        diffTruncated.hidden = payload.truncated !== true;
      });
    if (id === null) {                                 // 连接没就绪：不装成"正在读"
      if (token === diffRequestToken) { resetDiff("idle", "连接尚未就绪"); }
    }
  }

  // 点分支行（S5 D9）：填两个输入框 → 默认分支本身 / 无默认分支时不发请求。
  function selectBranch(name) {
    if (selectedRepoId === null) { return; }
    var defaultBranch = repoDefaultBranches[selectedRepoId] || null;
    selectedBranchName = name;
    diffBase.value = defaultBranch === null ? "" : defaultBranch;
    diffHead.value = name;
    clearDiffContent("idle", DIFF_HINT);
    applyBranchSelection();
    if (defaultBranch === null) {
      diffState.textContent = "不知道默认分支（HEAD 未指向分支），请在上方填两个 ref";
      return;
    }
    if (defaultBranch === name) {
      diffState.textContent = "这是默认分支，选择其它分支查看差异";
      return;
    }
    requestDiff(defaultBranch, name);
  }

  // 手动提交（S5 D9）：trim 后任一为空 → #diff-error 显示提示、data-state 保持原样。
  function submitDiff() {
    var base = diffBase.value.trim();
    var head = diffHead.value.trim();
    if (!base || !head) {
      diffError.textContent = "请填 base 和 head";
      diffError.hidden = false;
      return;
    }
    if (selectedRepoId === null) {
      diffError.textContent = "先选择一个仓库";
      diffError.hidden = false;
      return;
    }
    requestDiff(base, head);
  }

  // -------------------------------------------------------------------------
  // Bots 与 charter（S6 D8）。三条纪律与分支/差异面板同源：
  //   1. 显隐只由 CSS 的 `#bots[data-state=…]` / `#charter[data-state=…]` 与 hidden 决定；
  //   2. 切仓库 / 断连：两个面板都回 idle 并清空（不留旧 charter 装新鲜）；
  //   3. 快速切换时旧回包不能覆盖新结果（botRequestToken / charterRequestToken）。
  // charter 全文只进 textContent：它是用户可编辑文本，等于不可信输入（05 §4.2 同一精神）。
  // -------------------------------------------------------------------------

  function botErrorText(code) {
    return ERROR_TEXT[code] || BOT_ERROR_FALLBACK;
  }

  // S8 D8：两个面板的码 → 文案。全局 ERROR_TEXT 里 NOT_SUPPORTED 是「仓库含非 UTF-8 的名称」
  // （S5 的语义），在这里显示那句话就是撒谎——所以这几条在面板里各自覆盖。
  function botCreateErrorText(code) {
    if (code === "INVALID_PARAMS") {
      return "名字不合法：1–32 位，小写字母开头，只能用小写字母、数字和连接符";
    }
    if (code === "ALREADY_EXISTS") { return "这个仓库已经有叫这个名字的 Bot"; }
    if (code === "NOT_SUPPORTED") { return "第一版不支持这个权限级别（L3 / L4）"; }
    return ERROR_TEXT[code] || "新建 Bot 失败";
  }

  function permissionErrorText(code) {
    if (code === "INVALID_PARAMS") { return "找不到这个 Bot"; }
    if (code === "NOT_SUPPORTED") { return "第一版不支持这个权限级别（L3 / L4）"; }
    return ERROR_TEXT[code] || "改权限失败";
  }

  function charterErrorText(code) {
    // INVALID_PARAMS 在 charter 场景 = botId 查不到（D6）；不显示 S3 绑定场景的「路径参数不合法」。
    if (code === "INVALID_PARAMS") { return "找不到这个 Bot"; }
    return ERROR_TEXT[code] || CHARTER_ERROR_FALLBACK;
  }

  function charterTitleText() {
    return selectedBotId ? ("Charter · " + selectedBotName) : "Charter";
  }

  function resetBots(state, text) {
    botRequestToken += 1;                 // 让在途请求的回包作废
    botsEl.dataset.state = state;
    botsState.textContent = text;
    botList.textContent = "";
    botsError.textContent = "";
    botsError.hidden = true;
    botEmpty.hidden = true;
    closeBotCreate(true);                 // S8：切仓库 / 断连时收掉半填的表单，别让它悬着
  }

  function applyBotSelection() {
    var rows = botList.querySelectorAll("li[data-bot-id]");
    for (var i = 0; i < rows.length; i++) {
      if (selectedBotId !== null && rows[i].dataset.botId === selectedBotId) {
        rows[i].dataset.selected = "true";
        rows[i].setAttribute("aria-current", "true");
      } else {
        delete rows[i].dataset.selected;
        rows[i].removeAttribute("aria-current");
      }
    }
  }

  // 一行 Bot：名字 + 权限徽标 + 职责摘要（charter 第一段；空 charter 是「尚未填写职责」）。
  // 整行可选中（D8）：tabindex + role=button，click 与 Enter/Space 同一条路径。
  function renderBots(list) {
    botList.textContent = "";
    botPermissions = {};   // 列表是徽标与 charter 下拉的共同事实源：整份重建，不留旧值
    for (var i = 0; i < list.length; i++) {
      var bot = list[i] || {};
      var rowId = String(bot.botId || "");
      var rowName = String(bot.name || "（未命名）");
      var li = document.createElement("li");
      li.dataset.botId = rowId;
      li.tabIndex = 0;
      li.setAttribute("role", "button");
      (function (botId, botName) {
        li.addEventListener("click", function () { selectBot(botId, botName); });
        li.addEventListener("keydown", function (ev) {
          if (ev.key === "Enter" || ev.key === " " || ev.key === "Spacebar") {
            ev.preventDefault();           // 防 Space 滚动页面
            selectBot(botId, botName);
          }
        });
      }(rowId, rowName));
      var name = document.createElement("span");
      name.className = "bot-name";
      name.textContent = rowName;
      var badge = document.createElement("span");
      badge.className = "bot-permission";
      badge.textContent = String(bot.permission || "");
      var granted = badge.textContent;
      if (granted !== "L0" && granted !== "L1" && granted !== "L2" && granted !== "L2+") {
        badge.dataset.unavailable = "true";
        badge.textContent += "（不可用）";
      }
      var summary = document.createElement("span");
      summary.className = "bot-charter-summary";
      summary.textContent = String(bot.charterSummary || "");
      // D8：记忆目录来自 bot.list 的 memoryPath（memory.charter.get 只回 content/rev）。
      botMemoryPaths[rowId] = String(bot.memoryPath || "");
      botPermissions[rowId] = String(bot.permission || "");
      li.appendChild(name);
      li.appendChild(badge);
      li.appendChild(summary);
      botList.appendChild(li);
    }
    // 只有「真的拿到了一个（可能为空的）列表」时才能说「这个仓库还没有 Bot」
    botEmpty.hidden = list.length !== 0;
    // S7 D9：工作区卡片作用在这个仓库的**第一个** Bot 上（M1 只有一个 builder）。拿到它才允许
    // 点「分配工作区」——按钮会一直灰着，而不是点了才报「还没有 Bot」。
    workspaceBotId = list.length > 0 ? (String((list[0] || {}).botId || "") || null) : null;
    workspaceBotName = list.length > 0 ? String((list[0] || {}).name || "") : "";
    if (workspaceEl.dataset.state === "ready") {
      workspaceAcquire.disabled = workspaceBotId === null || workspaceBusy;
      workspaceBot.textContent = workspaceBotText(workspaceBotName);
    }
    var stillListed = false;
    for (var j = 0; j < list.length; j++) {
      if (String((list[j] || {}).botId || "") === selectedBotId) { stillListed = true; break; }
    }
    if (!stillListed) {
      // 选中的 Bot 从列表里消失：回 idle 并清空（D8）；不动 repo 层的选中状态
      selectedBotId = null;
      selectedBotName = "";
      resetCharter("idle", CHARTER_HINT);
      return;
    }
    applyBotSelection();
    // 断连重置过面板（选中 Bot 仍与 repo 绑定）：重连后把 charter 重放回来。**不清空**
    // 已显示的 charter——重放只在 idle 时发生（D8 的「不清空」）。
    if (charterEl.dataset.state === "idle" && selectedBotId !== null) {
      loadCharter(selectedBotId, selectedBotName);
    }
  }

  function loadBots() {
    if (selectedRepoId === null) { resetBots("idle", BOT_HINT); return; }
    var repoId = selectedRepoId;
    var token = ++botRequestToken;
    closeBotCreate(true);   // 列表要重读了：半填的表单不该跨过一次加载留着
    botsEl.dataset.state = "loading";
    botsState.textContent = "正在读取 Bot…";
    botList.textContent = "";
    botsError.textContent = "";
    botsError.hidden = true;
    botEmpty.hidden = true;
    request("bot.list", { repoId: repoId }, function (err, data) {
      if (token !== botRequestToken) { return; }   // 过期回包：切了仓库或已断连
      if (err) {
        botsEl.dataset.state = "error";
        botsError.textContent = botErrorText(err);  // 按码映射，不看 message
        botsError.hidden = false;
        return;
      }
      renderBots(Array.isArray(data) ? data : []);
      botsEl.dataset.state = "ready";
    });
  }

  // -------------------------------------------------------------------------
  // 新建 Bot（S8 D8）。三条纪律：
  //   1. 表单开关只看 hidden；按钮只在 ready 出现（CSS 管，不碰 style.display）；
  //   2. 创建成功后**重新拉一次 bot.list**——排序与徽标的事实源在服务端，页面不拼列表；
  //   3. 错误按**码**映射，不把服务端 message 贴到页面上（05 §4.2）。
  // -------------------------------------------------------------------------

  function syncBotCreateButton() {
    botCreateSubmit.disabled = botCreateBusy || botCreateForm.hidden;
  }

  function openBotCreate() {
    botCreateForm.hidden = false;
    botCreateName.value = "";
    botCreatePermission.value = "L1";   // D2：默认级别，改由人
    botCreateError.textContent = "";
    botCreateError.hidden = true;
    syncBotCreateButton();
    botCreateName.focus();
  }

  // `silent`：别抢焦点（切换仓库 / 重读列表时，用户的眼睛不在这个表单上）。
  function closeBotCreate(silent) {
    var wasOpen = !botCreateForm.hidden;
    botCreateForm.hidden = true;
    botCreateName.value = "";
    botCreatePermission.value = "L1";
    botCreateError.textContent = "";
    botCreateError.hidden = true;
    botCreateBusy = false;
    syncBotCreateButton();
    if (wasOpen && silent !== true) { botNew.focus(); }
  }

  function submitBotCreate() {
    if (botCreateBusy || selectedRepoId === null || botCreateForm.hidden) { return; }
    var repoId = selectedRepoId;
    var name = botCreateName.value.trim();   // 只削空白：名字白名单由内核判（D3）
    botCreateBusy = true;
    botCreateError.textContent = "";
    botCreateError.hidden = true;
    syncBotCreateButton();
    request("bot.create", {
      repoId: repoId,
      name: name,
      permission: botCreatePermission.value
    }, function (err, data) {
      botCreateBusy = false;
      syncBotCreateButton();
      if (selectedRepoId !== repoId) { return; }   // 切了仓库：回包作废
      if (err) {
        botCreateError.textContent = botCreateErrorText(err);
        botCreateError.hidden = false;
        botCreateName.focus();   // 失败后光标回到能改的地方（提交按钮此时刚被重新启用）
        return;
      }
      if (!data) {
        botCreateError.textContent = "新建 Bot 失败";
        botCreateError.hidden = false;
        return;
      }
      closeBotCreate();
      loadBots();
      loadRailBots();   // U01a：新建的 Bot 也属于全局名册，左栏一段同步刷新
      loadRailRepos();  // 新 Bot 的 originRepoId 会改变仓库行的头像
    });
  }

  function resetCharter(state, text) {
    charterRequestToken += 1;
    charterEl.dataset.state = state;
    charterTitle.textContent = charterTitleText();
    charterState.textContent = text;
    charterError.textContent = "";
    charterError.hidden = true;
    charterMemory.textContent = "";
    charterMemory.hidden = true;
    charterContent.textContent = "";
    charterContent.hidden = true;
    // 在途的改权限回包也别再把控件解冻到"已重置"的面板上
    charterPermission.disabled = false;
    charterPermission.value = "";
  }

  // S8 D8：权限下拉的值只来自 botPermissions（bot.list 的同一份事实）。
  // 库里若有选项之外的值（手改过 DB），这里落成未选中——不假装认识它。
  function renderCharterPermission(botId) {
    charterPermission.value = String(botPermissions[botId] || "");
  }

  function loadCharter(botId, botName) {
    var token = ++charterRequestToken;
    charterEl.dataset.state = "loading";
    charterTitle.textContent = "Charter · " + botName;
    charterState.textContent = "正在读取 charter…";
    charterError.textContent = "";
    charterError.hidden = true;
    charterMemory.textContent = "";
    charterMemory.hidden = true;
    charterContent.textContent = "";
    charterContent.hidden = true;
    renderCharterPermission(botId);
    request("memory.charter.get", { botId: botId }, function (err, data) {
      if (token !== charterRequestToken) { return; }  // 过期回包：切了仓库/Bot 或已断连
      if (err) {
        charterEl.dataset.state = "error";
        charterError.textContent = charterErrorText(err);
        charterError.hidden = false;
        return;
      }
      var payload = data || {};
      charterEl.dataset.state = "ready";
      // D9：显示绝对路径原样（状态根可被 POSTEL_HOME 覆盖，伪装 ~ 是假话）。
      charterMemory.textContent = "记忆目录：" + String(botMemoryPaths[botId] || "");
      charterMemory.hidden = false;
      charterContent.textContent = String(payload.content == null ? "" : payload.content);
      charterContent.hidden = false;
      renderCharterPermission(botId);   // 回包可能比 renderBots 晚：再对一次
    });
  }

  // S8 D8：人改权限（05 §2.3：Bot 永不能改自己的级别——本方法只挂在人的入口上）。
  // 失败时把下拉**回滚**到服务端仍持有的值：控件不能声称一个内核拒绝了的改动。
  function submitPermissionChange() {
    if (selectedBotId === null || charterPermission.disabled) { return; }
    var botId = selectedBotId;
    var wanted = charterPermission.value;
    var previous = String(botPermissions[botId] || "");
    if (!wanted || wanted === previous) { return; }
    charterPermission.disabled = true;
    charterError.textContent = "";
    charterError.hidden = true;
    request("bot.set_permission", { botId: botId, permission: wanted }, function (err, data) {
      charterPermission.disabled = false;
      if (selectedBotId !== botId) { return; }   // 切了 Bot：回包作废
      if (err) {
        charterPermission.value = previous;
        charterError.textContent = permissionErrorText(err);
        charterError.hidden = false;
        return;
      }
      botPermissions[botId] = String((data || {}).permission || wanted);
      charterPermission.value = botPermissions[botId];
      updateTaskPermissionNote();
      loadBots();   // 左栏徽标由 bot.list 渲染：一处事实源，两处一起更新
      loadRailBots();   // U01a：名册同步（权限文案在左栏行的 .snip 里）
    });
  }

  // -------------------------------------------------------------------------
  // 工作区卡片（S7 D9）。四条纪律：
  //   1. 显隐只由 `#workspace[data-state=…]` 与 hidden 属性决定（T8）；
  //   2. 路径 / 分支 / Bot 名只进 textContent；
  //   3. 选仓库只**读**（worktree.list），分配与回收才是写；
  //   4. 错误按**码**映射（07 §1.3），不把服务端 message 贴到页面上（05 §4.2）。
  // -------------------------------------------------------------------------

  function workspaceErrorText(code) {
    return ERROR_TEXT[code] || WORKSPACE_ERROR_FALLBACK;   // 表外的码不显示"绑定失败"
  }

  // 卡片作用在哪个 Bot 上：**说出来**，别让人猜（D9）。没有 Bot 时指向那个动作（S8 起可建）。
  function workspaceBotText(name) {
    return name ? ("Bot：" + name) : "Bot：（还没有 Bot，先新建一个）";
  }

  // 本地文案（不是服务端 message）：连接没就绪 / 这个仓库还没有 Bot。
  function showWorkspaceNote(text) {
    workspaceEl.dataset.state = "error";
    workspaceError.textContent = text;
    workspaceError.hidden = false;
  }

  function showWorkspaceError(code) {
    showWorkspaceNote(workspaceErrorText(code));
    workspaceAcquire.disabled = workspaceBotId === null;
    workspaceRelease.disabled = false;
  }

  function resetWorkspace(state, text) {
    workspaceRequestToken += 1;      // 让在途请求的回包作废（切仓库 / 断连）
    workspaceBusy = false;
    workspaceEl.dataset.state = state;
    workspaceState.textContent = text;
    workspaceError.textContent = "";
    workspaceError.hidden = true;
    workspaceEmpty.hidden = true;
    workspaceDetails.hidden = true;
    workspaceBot.textContent = "";
    workspacePath.textContent = "";
    workspaceBranch.textContent = "";
    workspaceAcquire.disabled = true;
    workspaceRelease.disabled = false;
  }

  // 有工作区 → 路径 / 分支；没有 → 「还没有分配」。**空不是错误**（D7 第 3 行）。
  function renderWorkspace(entry) {
    workspaceEl.dataset.state = "ready";
    workspaceAcquire.disabled = workspaceBotId === null || workspaceBusy;
    workspaceRelease.disabled = false;
    workspaceBot.textContent = workspaceBotText(entry ? entry.botName : workspaceBotName);
    if (!entry) {
      workspaceDetails.hidden = true;
      workspaceEmpty.hidden = false;
      workspacePath.textContent = "";
      workspaceBranch.textContent = "";
      return;
    }
    workspacePath.textContent = "路径：" + String(entry.path || "");
    workspaceBranch.textContent = "分支：" + String(entry.branch || "");
    workspaceEmpty.hidden = true;
    workspaceDetails.hidden = false;
  }

  function loadWorkspace() {
    if (selectedRepoId === null) { resetWorkspace("idle", WORKSPACE_HINT); return; }
    resetWorkspace("loading", "正在读取工作区…");
    var token = workspaceRequestToken;
    var id = request("worktree.list", { repoId: selectedRepoId }, function (err, data) {
      if (token !== workspaceRequestToken) { return; }   // 过期回包：切了仓库或已断连
      if (err) { showWorkspaceError(err); return; }
      var rows = Array.isArray(data) ? data : [];
      var mine = null;
      for (var i = 0; i < rows.length; i++) {
        // 卡片只关心它自己的 Bot（D9）；别的 Bot 的工作区不属于这张卡。
        if (workspaceBotId !== null && String((rows[i] || {}).botId || "") === workspaceBotId) {
          mine = rows[i];
          break;
        }
      }
      if (mine === null && rows.length > 0) { mine = rows[0]; }
      renderWorkspace(mine);
    });
    if (id === null) { showWorkspaceNote("连接尚未就绪"); }
  }

  function submitWorkspace() {
    if (workspaceBusy || selectedRepoId === null) { return; }
    if (workspaceBotId === null) { showWorkspaceNote("这个仓库还没有 Bot"); return; }
    var params = { repoId: selectedRepoId, botId: workspaceBotId };
    var base = workspaceBase.value.trim();
    if (base) { params.baseRef = base; }   // 空 = 交给内核用默认分支（D8）
    workspaceBusy = true;
    workspaceAcquire.disabled = true;
    workspaceRelease.disabled = true;
    workspaceError.hidden = true;
    var token = workspaceRequestToken;
    var id = request("worktree.acquire", params, function (err, data) {
      if (token !== workspaceRequestToken) { return; }
      workspaceBusy = false;
      if (err) { showWorkspaceError(err); return; }   // 含 BAD_BASE_REF / WORKTREE_CONFLICT
      renderWorkspace(data && typeof data === "object" ? data : null);
    });
    if (id === null) {
      workspaceBusy = false;
      showWorkspaceNote("连接尚未就绪");
    }
  }

  function releaseWorkspace() {
    if (workspaceBusy || selectedRepoId === null || workspaceBotId === null) { return; }
    workspaceBusy = true;
    workspaceAcquire.disabled = true;
    workspaceRelease.disabled = true;
    workspaceError.hidden = true;
    var token = workspaceRequestToken;
    var id = request("worktree.release", { repoId: selectedRepoId, botId: workspaceBotId },
      function (err) {
        if (token !== workspaceRequestToken) { return; }
        workspaceBusy = false;
        if (err) { showWorkspaceError(err); return; }   // 脏工作区 → WORKTREE_CONFLICT
        loadWorkspace();   // 重新读事实：目录与注册记录都没了（D4，不自己编结果）
      });
    if (id === null) {
      workspaceBusy = false;
      showWorkspaceNote("连接尚未就绪");
    }
  }

  // ---- Agent 通道（S9 D9 / D10）----

  // D10：面板**自己的**码 → 文案。全局 ERROR_TEXT 里 `ADAPTER_UNAVAILABLE` 说的是
  // 「内核找不到 git 命令」——那是 S3 的绑定场景，复用会让用户以为自己的 git 坏了。
  function agentErrorText(code) {
    if (code === "ADAPTER_UNAVAILABLE") {
      // A01 之后没有外部 Agent 命令：这个码的含义是"没有可用的模型提供方"。
      return "没有可用的模型提供方：检查设置里的 provider / model";
    }
    if (code === "ADAPTER_TIMEOUT") { return "Agent 握手超时（30 秒），可以重试"; }
    if (code === "NOT_SUPPORTED") { return "第一版不支持这个参数"; }
    return ERROR_TEXT[code] || AGENT_ERROR_FALLBACK;
  }

  // 四态只由 data-state 与 hidden 决定（T8）。错误态**不**禁按钮：它就是重试入口（D9）。
  function resetAgent(state, text) {
    agentEl.dataset.state = state;
    agentState.textContent = text;
    if (state !== "error") { agentError.hidden = true; agentError.textContent = ""; }
    if (state !== "ready") { agentDetail.hidden = true; agentFlags.textContent = ""; }
    agentBusy = state === "loading";
    agentDetect.disabled = agentBusy;
    agentDetect.textContent = state === "error" ? "重试" : "检测 Agent";
  }

  function renderAgent(data) {
    var flags = (data && data.flags) || [];
    var name = data && data.agentName ? String(data.agentName) : "未知";
    var version = data && data.agentVersion ? String(data.agentVersion) : "未知";
    agentKind.textContent = "通道：" + String((data && data.agentKind) || "（未知）");
    agentVersion.textContent = "Agent：" + name + " " + version;
    agentProtocol.textContent = "protocolVersion：" +
      String(data && data.protocolVersion !== undefined ? data.protocolVersion : "未知");
    agentElapsed.textContent = "握手耗时：" + String((data && data.elapsedMs) || 0) + " ms";
    agentFlags.textContent = "";
    for (var i = 0; i < flags.length; i++) {
      var li = document.createElement("li");
      li.textContent = String(flags[i]);   // Agent 报的字符串，只进 textContent
      agentFlags.appendChild(li);
    }
    if (flags.length === 0) {
      var none = document.createElement("li");
      none.textContent = "（这次握手没有声明任何能力）";
      agentFlags.appendChild(none);
    }
    agentDetail.hidden = false;
    agentEl.dataset.state = "ready";
    agentState.textContent = "可用";
    agentBusy = false;
    agentDetect.disabled = false;
    agentDetect.textContent = "重新检测";
    agentError.hidden = true;
  }

  function showAgentError(code) {
    resetAgent("error", "不可用");
    agentError.textContent = agentErrorText(code);
    agentError.hidden = false;
  }

  // 先问 `agent.list` 拿通道 id，再握手：页面**不知道**任何通道名（D1 的禁令同样适用于
  // 前端）。顺带让「一个通道都没登记」和「通道在但握手失败」显示成不同的话。
  function detectAgent() {
    if (agentBusy) { return; }
    resetAgent("loading", "正在读取通道…");
    var id = request("agent.list", {}, function (err, list) {
      if (err) { showAgentError(err); return; }
      var channel = (list && list.length > 0) ? list[0] : null;
      if (channel === null) {
        resetAgent("error", "不可用");
        agentError.textContent = "内核没有登记任何 Agent 通道";
        agentError.hidden = false;
        return;
      }
      resetAgent("loading", "正在握手（最多 30 秒）…");
      var requested = request("agent.capabilities", { agentKind: String(channel.agentKind) },
        function (handshakeError, data) {
          if (handshakeError) { showAgentError(handshakeError); return; }
          renderAgent(data && typeof data === "object" ? data : {});
        });
      if (requested === null) {
        resetAgent("error", "连接尚未就绪");
        agentError.textContent = "连接尚未就绪，先重连内核";
        agentError.hidden = false;
      }
    });
    if (id === null) {
      resetAgent("error", "连接尚未就绪");
      agentError.textContent = "连接尚未就绪，先重连内核";
      agentError.hidden = false;
    }
  }

  function selectBot(botId, botName) {
    if (!botId) { return; }
    selectedBotId = botId;
    selectedBotName = botName;
    applyBotSelection();
    loadCharter(botId, botName);
    // S10：选中的 Bot 变了，卡片跟踪的任务也随之作废——上一个 Bot 的任务不归这个灯管。
    resetTask("ready", TASK_HINT);
    resetCandidate("idle", CANDIDATE_HINT);  // S11：换 Bot 就不跟上一个 Bot 的候选
    // S15：选 Bot 后也查一次（onopen 时可能还没选 Bot）——只有 interrupted 会覆盖 ready。
    restoreInterruptedTask();
    loadAudit(botId);  // S16：选中 Bot 后读该 Bot 的权限裁决
    loadContext(botId);  // S17：选中 Bot 后读本次会注入的上下文清单
  }

  // S17 D8：上下文来源清单。只改 data-state / textContent，安全渲染（契约测试守着）。
  function resetContext(state, text) {
    contextEl.dataset.state = state;
    contextState.textContent = text;
    contextEmpty.hidden = state !== "empty";
    contextList.textContent = "";
  }

  function loadContext(botId) {
    resetContext("loading", "正在读取上下文清单…");
    // request 的回调形状是 (err, data)：err 为 null 才是成功（07 §1.3 按码映射）。
    request("memory.context.preview", { botId: botId }, function (err, data) {
      if (err || !data) {
        resetContext("error", "读取上下文清单失败");
        return;
      }
      var sources = Array.isArray(data.sources) ? data.sources : [];
      contextList.textContent = "";
      if (sources.length === 0) { resetContext("empty", ""); return; }
      contextEmpty.hidden = true;
      for (var i = 0; i < sources.length; i++) {
        var row = sources[i] || {};
        var li = document.createElement("li");
        if (row.truncated === true) { li.dataset.truncated = "true"; }
        li.textContent = String(row.path || "") + " · " + String(row.level || "")
          + " · " + String(row.bytes || 0) + " B"
          + (row.truncated === true ? "（超出预算，未注入）" : "");
        contextList.appendChild(li);
      }
      contextState.textContent = data.conflict === true
        ? "⚠ 规范冲突：派活将被阻断（共 " + sources.length + " 项，注入 "
          + Number(data.totalBytes || 0) + " B）"
        : "共 " + sources.length + " 项，注入 " + Number(data.totalBytes || 0)
          + " B，省略 " + Number(data.omittedBytes || 0) + " B";
      contextEl.dataset.state = "ready";
    });
  }

  // S16 D6：审计里出现 FALLBACK = 该 Bot 的权限在当前 Agent 上无法真正阻断 → 徽标标不可用。
  // 用 data 驱动而不是静态文案：v1 Agent 被拒后，页面下一次读审计就会如实显示。
  function markPermissionUnavailable(botId) {
    var rows = botList.querySelectorAll("li[data-bot-id]");
    for (var i = 0; i < rows.length; i++) {
      if (rows[i].dataset.botId !== botId) { continue; }
      var badge = rows[i].querySelector(".bot-permission");
      if (badge && badge.dataset.unavailable !== "true") {
        badge.dataset.unavailable = "true";
        badge.textContent = badge.textContent + "（不可用）";
      }
    }
  }

  // S18 D5：审计面板的显隐只有两种"有内容"态：ready（有记录）/ empty（0 条）。
  // 注意 `request` 的回调形状是 `(err, data)`——S16 曾把它写成 `(frame)`，
  // 于是 `!frame` 永远为真、面板永远显示「审计读取失败」（D9）。
  function resetAudit(state, text) {
    auditEl.dataset.state = state;
    auditState.textContent = text;
    auditEmpty.hidden = state !== "empty";
    auditList.textContent = "";
  }

  function loadAudit(botId) {
    resetAudit("loading", "正在读取审计…");
    request("audit.list", { botId: botId }, function (err, data) {
      if (err) {
        resetAudit("error", "审计读取失败（" + errorText(err) + "）");
        return;
      }
      var rows = Array.isArray(data) ? data : [];
      resetAudit(rows.length === 0 ? "empty" : "ready",
        rows.length === 0 ? "" : "共 " + rows.length + " 条");
      var hasFallback = false;
      for (var i = 0; i < rows.length; i++) {
        var row = rows[i] || {};
        var li = document.createElement("li");
        var effect = String(row.effect || "").toLowerCase();
        if (effect === "fallback") { hasFallback = true; }
        li.dataset.effect = effect;
        li.textContent = String(row.at || "") + " " + String(row.action || "")
          + " " + String(row.resource || "") + " → " + effect;
        auditList.appendChild(li);
      }
      if (hasFallback) { markPermissionUnavailable(botId); }
    });
  }

  // ---- 派活卡片（S10） ------------------------------------------------------
  // 状态灯五种：idle（没选 Bot）/ ready（选了 Bot，没在跟任务）/ running / done / error。
  // 显示什么由 data-state 决定；这里只改属性与文本（T8：别逐个 style.display）。

  // S18 D7：L0 不是静默禁用——同屏告诉用户"为什么不能派、去哪改"。
  // 文案直接取 `ERROR_TEXT.PERMISSION_DENIED`（api/errors.py 注入），不复制第二份。
  function updateTaskPermissionNote() {
    var permission = selectedBotId ? String(botPermissions[selectedBotId] || "") : "";
    var blocked = permission === "L0";
    taskPermissionNote.textContent = blocked ? String(ERROR_TEXT.PERMISSION_DENIED || "") : "";
    taskPermissionNote.hidden = !blocked;
    if (blocked) { taskDispatch.disabled = true; }
    return blocked;
  }

  function resetTask(state, text) {
    taskBusy = false;
    currentTaskId = null;
    taskEl.dataset.state = state;
    taskState.textContent = text;
    taskError.textContent = "";
    taskError.hidden = true;
    taskDetails.hidden = true;
    taskIdLine.textContent = "";
    taskStatusLine.textContent = "";
    taskPrompt.value = "";
    lastTaskPrompt = "";
    taskDispatch.disabled = !selectedBotId;
    if (selectedBotId) { updateTaskPermissionNote(); } else { taskPermissionNote.hidden = true; }
    taskCancel.hidden = true;
    taskRerun.hidden = true;
  }

  function showTaskError(text) { taskError.textContent = text; taskError.hidden = false; }

  // 把一个任务载荷（dispatch 的应答或 evt 的 data）落到卡片上。
  function trackTask(taskId, state, errorCode) {
    currentTaskId = taskId;
    taskDetails.hidden = false;
    taskIdLine.textContent = "任务 " + taskId;
    var label = TASK_STATE_TEXT[state] || state;
    taskStatusLine.textContent = errorCode ? label + "（" + errorCode + "）" : label;
    taskRerun.hidden = true;
    if (state === "running" || state === "queued") {
      taskEl.dataset.state = "running";
      taskCancel.hidden = false;
    } else if (state === "succeeded" || state === "cancelled") {
      taskEl.dataset.state = "done";
      taskCancel.hidden = true;
    } else if (state === "interrupted") {
      // S15：内核重启导致 worker 消失——专用态，显式重跑，绝不自动派。
      taskEl.dataset.state = "interrupted";
      taskCancel.hidden = true;
      taskRerun.hidden = false;
    } else {  // failed / 表外状态：不隐藏 details，用户能看见并重派
      taskEl.dataset.state = "error";
      taskCancel.hidden = true;
    }
  }

  function submitTask() {
    var prompt = taskPrompt.value.trim();
    clearTaskError();
    if (!prompt) { showTaskError("请输入一句话指令"); return; }
    if (!selectedBotId) { showTaskError(TASK_HINT); return; }
    taskBusy = true;
    taskDispatch.disabled = true;
    request("task.dispatch", { botId: selectedBotId, prompt: prompt }, function (err, data) {
      taskBusy = false;
      taskDispatch.disabled = false;
      if (err) {
        // BUSY / PERMISSION_DENIED 按码映射（ERROR_TEXT 注入）；其它的码走卡片自己的兜底。
        showTaskError(err === "BUSY" || err === "PERMISSION_DENIED"
          ? errorText(err) : TASK_ERROR_FALLBACK + "（" + err + "）");
        return;
      }
      lastTaskPrompt = prompt;  // S15：重跑时填回输入框（用户可改写）
      taskPrompt.value = "";
      // 应答只有 {taskId, state, botId}：以它为起点建卡，后续变化由 task.updated 接管。
      trackTask(String(data.taskId), String(data.state || "queued"), null);
    });
  }

  // S15：重跑 = 把原 prompt 填回输入框，交给同一条 submitTask 路径 → 内核生成新 taskId。
  // 只在用户显式点击时调用；页面加载 / interrupted 事件都不会走到这里（禁止事项 #4）。
  function rerunTask() {
    if (!lastTaskPrompt) { showTaskError("没有可重跑的指令，请重新输入"); return; }
    taskPrompt.value = lastTaskPrompt;
    submitTask();
  }

  function cancelTask() {
    if (!currentTaskId) { return; }
    taskCancel.disabled = true;
    request("task.cancel", { taskId: currentTaskId }, function (err, data) {
      taskCancel.disabled = false;
      if (err) {
        showTaskError(err === "INVALID_PARAMS" ? "任务已结束，不能再取消" : TASK_ERROR_FALLBACK);
        return;
      }
      if (data && data.taskId) { trackTask(String(data.taskId), String(data.state), null); }
    });
  }

  function clearTaskError() { taskError.textContent = ""; taskError.hidden = true; }

  // S15：重连后（含页面首次加载）查一次该 Bot 最近任务；只有 interrupted 才落到卡片上。
  // 其它状态不碰——不能把上次 succeeded 的旧任务伪装成"当前在跑"（S10 断连纪律）。
  function restoreInterruptedTask() {
    if (!selectedBotId) { return; }
    request("task.latest", { botId: selectedBotId }, function (err, data) {
      if (err || !data || data.state !== "interrupted") { return; }
      lastTaskPrompt = String(data.prompt || "");
      trackTask(String(data.taskId), "interrupted", data.errorCode ? String(data.errorCode) : null);
    });
  }

  // task.updated 事件（S10 D12：载荷恰为 {taskId, state, errorCode?}）。只认卡片正在
  // 跟踪的任务；失败的码也用 ERROR_TEXT 翻译（ADAPTER_UNAVAILABLE 等在表里）。
  function onTaskUpdated(data) {
    if (!data || String(data.taskId) !== currentTaskId) { return; }
    trackTask(String(data.taskId), String(data.state),
      data.errorCode ? String(data.errorCode) : null);
  }

  // ---- 变更收件箱（S12）----------------------------------------------------
  function relativeTime(epochSeconds, nowMs) {
    var delta = (nowMs / 1000) - Number(epochSeconds || 0);
    if (!isFinite(delta) || delta < 60) { return "刚刚"; }
    if (delta < 3600) { return Math.floor(delta / 60) + " 分钟前"; }
    if (delta < 86400) { return Math.floor(delta / 3600) + " 小时前"; }
    return Math.floor(delta / 86400) + " 天前";
  }
  function reviewLabel(state) {
    var labels = { local_only: "仅本地", pushed: "已推远端", pr_open: "PR 待审",
      approved: "已批准", rejected: "已拒绝" };
    return labels[state] || String(state || "");
  }
  function inboxErrorText(code) {
    return code === "REPO_NOT_BOUND" ? "仓库路径已不存在"
      : code === "INVALID_PARAMS" ? "筛选参数不合法" : INBOX_ERROR_FALLBACK;
  }
  function resetInbox(state, text) {
    inboxRequestToken += 1;
    inboxEl.dataset.state = state;
    inboxState.textContent = text;
    inboxList.textContent = "";
    inboxError.textContent = "";
    inboxError.hidden = true;
  }
  function loadInbox() {
    if (!selectedRepoId) { resetInbox("idle", INBOX_HINT); return; }
    var token = ++inboxRequestToken;
    inboxEl.dataset.state = "loading";
    inboxState.textContent = "正在读取收件箱…";
    var filter = inboxFilter.value;
    var params = { repoId: selectedRepoId };
    if (filter !== "all") { params.reviewState = filter; }
    request("candidate.list", params, function (err, data) {
      if (token !== inboxRequestToken) { return; }
      if (err) {
        inboxEl.dataset.state = "error";
        inboxState.textContent = INBOX_ERROR_FALLBACK;
        inboxError.textContent = inboxErrorText(err);
        inboxError.hidden = false;
        return;
      }
      var rows = Array.isArray(data) ? data : [];
      inboxList.textContent = "";
      if (rows.length === 0) {
        inboxEl.dataset.state = "empty";
        inboxState.textContent = "暂无待审变更";
        return;
      }
      var now = Date.now();
      rows.forEach(function (candidate) {
        var li = document.createElement("li");
        li.tabIndex = 0;
        li.setAttribute("role", "button");
        li.dataset.taskId = String(candidate.taskId || "");
        var title = document.createElement("span");
        title.className = "inbox-title";
        title.textContent = "候选 · " + String(candidate.botName || "");
        var badge = document.createElement("span");
        badge.className = "inbox-state";
        badge.textContent = reviewLabel(candidate.reviewState);
        title.appendChild(badge);
        var meta = document.createElement("span");
        meta.className = "inbox-meta";
        meta.textContent = "+" + String(candidate.insertions || 0) + " −"
          + String(candidate.deletions || 0) + " · "
          + String(candidate.filesChanged || 0) + " 个文件 · "
          + relativeTime(candidate.createdAt, now);
        li.appendChild(title);
        li.appendChild(meta);
        var open = function () {
          var taskId = String(candidate.taskId || "");
          if (!taskId) { return; }
          loadCandidate(taskId);
          candidateEl.scrollIntoView({ block: "nearest" });
        };
        li.addEventListener("click", open);
        li.addEventListener("keydown", function (ev) {
          if (ev.key === "Enter" || ev.key === " " || ev.key === "Spacebar") {
            ev.preventDefault();
            open();
          }
        });
        inboxList.appendChild(li);
      });
      inboxEl.dataset.state = "ready";
      inboxState.textContent = "共 " + rows.length + " 条候选";
    });
  }

  // =========================================================================
  // U06 · 变更收件箱（规格 docs/design/issues/U06-inbox.md）
  // -------------------------------------------------------------------------
  // 五条纪律：
  //   1. 行与计数只来自服务端：`submission.list` 的 `submissions` + `counts`（未过滤）。
  //      四个数**绝不**由页面从画好的行里数出来（U06-S04）——反向注入就钉在这一条上。
  //   2. `派活给 Bot` 真的派：`task.dispatch` 的应答是 taskId 的唯一来源（U06-S05）；
  //      失败只映射进弹窗，不建行、不建任务（U06-S08）。
  //   3. 交给评审的唯一动作是 `review.start`；M4 没有维护者（NO_REVIEWER / manual），
  //      行上如实写出来，不编造 reviewer（U06-S07）。
  //   4. 入口按 Q11：仓库行计数徽标 + 仓库 chrome 链接；一次只开一个仓库的收件箱。
  //   5. 显隐只由 `data-state` 决定（T8）；每个 loader 一个 token（迟到的回包不画旧仓库）。
  // =========================================================================
  var IX_LIMIT = 100;          // submission.list 的 caps：一页最多 100 行
  var IX_ENRICH_MAX = 12;      // 一页最多补几次 submission.get（列表行没有 diff 统计）
  var IX_FALLBACK = "读取收件箱失败";
  var IX_IDLE_HINT = "从左侧选一个仓库，打开它的变更收件箱";
  var IX_EMPTY_TEXT = "还没有提交 · 派活给 Bot 后，它完成工作会在这里请求评审";
  var IX_FILTER_EMPTY = "这个筛选下没有提交";
  // 状态 → 行上的标签（颜色用 U04 已按原型落地的 .lbl 变体）。
  var IX_STATE_LABEL = {
    open: { text: "待审", cls: "wait" },
    in_review: { text: "评审中", cls: "wait" },
    changes_requested: { text: "要求修改", cls: "closed" },
    accepted: { text: "已接受", cls: "open" },
    merged: { text: "已集成", cls: "open" },
    rejected: { text: "已拒绝", cls: "closed" },
    abandoned: { text: "已放弃", cls: "neutral" }
  };
  // 桶 → 状态集合。进行中（in_review）是待审的**子集**：交叉计数，不是第五个桶。
  var IX_BUCKET = {
    pending: ["open", "in_review"],
    changes: ["changes_requested"],
    review: ["in_review"],
    done: ["accepted", "merged"],
    rejected: ["rejected"],
    abandoned: ["abandoned"]
  };
  var IX_TAB_FOR = { pending: "pending", changes: "changes", done: "done", review: "pending" };
  var IX_COUNT_NODES = [
    ["ix-nav-pending", "pending"], ["ix-nav-changes", "changes"],
    ["ix-nav-review", "review"], ["ix-nav-done", "done"],
    ["ix-tab-pending", "pending"], ["ix-tab-changes", "changes"], ["ix-tab-done", "done"],
    ["ix-nav-rejected-n", "rejected"], ["ix-nav-abandoned-n", "abandoned"]
  ];
  var IX_TASK_TEXT = {
    queued: "排队中", running: "运行中", succeeded: "已完成", failed: "失败",
    cancelled: "已停止", interrupted: "被打断"
  };
  var ixEl = document.getElementById("view-inbox");
  var ixSide = document.getElementById("ix-side");
  var ixTabs = document.getElementById("ix-tabs");
  var ixStateText = document.getElementById("ix-state-text");
  var ixSkel = document.getElementById("ix-skel");
  var ixError = document.getElementById("ix-error");
  var ixBox = document.getElementById("ix-box");
  var ixRows = document.getElementById("ix-rows");
  var ixEmpty = document.getElementById("ix-empty");
  var ixTrunc = document.getElementById("ix-trunc");
  var ixNote = document.getElementById("ix-note");
  var ixOffline = document.getElementById("ix-offline");
  var ixRepoLabel = document.getElementById("ix-repo");
  var ixDispatchBtn = document.getElementById("ix-dispatch");
  var ixChromeLink = document.getElementById("repo-inbox-link");
  var ixChromeCount = document.getElementById("repo-inbox-count");
  var ix = {
    repoId: "", repoName: "", filter: "pending", token: 0,
    rows: [], counts: null, details: {}, enrichTokens: {}, detailSeq: 0,
    bots: {}, botAsked: {}, loaded: false,
    noteTask: "", noteBotId: "", noteBranch: "", deepLinkDone: false, openId: ""
  };
  var ixRailCounts = {};       // repoId → counts 对象（只在读成功时存在）
  var ixRailFailed = {};       // repoId → true（未知不是 0）
  var ixRailToken = 0;

  function ixShortSha(value) {
    var text = String(value || "");
    return text ? text.slice(0, 7) : "—";
  }

  // 一个桶的数只从服务端 counts 里加出来；任何一个键缺失都算「未知」而不是 0。
  function ixSumCounts(counts, states) {
    if (!counts || typeof counts !== "object") { return null; }
    var total = 0;
    for (var i = 0; i < states.length; i++) {
      var value = counts[states[i]];
      if (typeof value !== "number") { return null; }
      total += value;
    }
    return total;
  }
  function ixBucketCount(bucket) { return ixSumCounts(ix.counts, IX_BUCKET[bucket] || []); }
  function ixTotalCount() {
    if (!ix.counts || typeof ix.counts !== "object") { return null; }
    var total = 0;
    for (var key in ix.counts) {
      if (!Object.prototype.hasOwnProperty.call(ix.counts, key)) { continue; }
      if (typeof ix.counts[key] !== "number") { return null; }
      total += ix.counts[key];
    }
    return total;
  }
  function ixPendingCount(counts) { return ixSumCounts(counts, IX_BUCKET.pending); }

  function ixRenderCounts() {
    for (var i = 0; i < IX_COUNT_NODES.length; i++) {
      var node = document.getElementById(IX_COUNT_NODES[i][0]);
      if (!node) { continue; }
      var count = ixBucketCount(IX_COUNT_NODES[i][1]);
      node.textContent = count === null ? "—" : String(count);
      node.dataset.known = count === null ? "0" : "1";
    }
    var rejected = ixBucketCount("rejected");
    var abandoned = ixBucketCount("abandoned");
    var rejectedRow = document.getElementById("ix-nav-rejected");
    var abandonedRow = document.getElementById("ix-nav-abandoned");
    if (rejectedRow) { rejectedRow.hidden = !(typeof rejected === "number" && rejected > 0); }
    if (abandonedRow) { abandonedRow.hidden = !(typeof abandoned === "number" && abandoned > 0); }
  }

  function ixApplyFilterUi() {
    var navs = ixSide ? ixSide.querySelectorAll("[data-ix-filter]") : [];
    for (var i = 0; i < navs.length; i++) {
      navs[i].classList.toggle("on", navs[i].dataset.ixFilter === ix.filter);
    }
    var tabOn = IX_TAB_FOR[ix.filter] || "";
    var tabs = ixTabs ? ixTabs.querySelectorAll("[data-ix-tab]") : [];
    for (var t = 0; t < tabs.length; t++) {
      tabs[t].classList.toggle("on", tabOn !== "" && tabs[t].dataset.ixTab === tabOn);
    }
  }

  function ixSetState(state, text) {
    ixEl.dataset.state = state;
    ixStateText.textContent = text;
    ixEl.dataset.filter = ix.filter;
  }
  function ixClearError() {
    ixError.textContent = "";
    ixError.hidden = true;
  }
  function ixShowError(code) {
    ixError.textContent = "";
    var text = document.createElement("span");
    text.textContent = IX_FALLBACK + "：" + errorText(String(code || "INTERNAL"));
    ixError.appendChild(text);
    var again = document.createElement("button");
    again.type = "button";
    again.textContent = "重试";
    again.addEventListener("click", function () { ixLoad(); });
    ixError.appendChild(again);
    ixError.hidden = false;
  }

  // ---- Bot 名字：先看仓库名册，再退到 bot.get（墓碑/外仓库的 Bot 也画得出名字） --------
  function ixBotLabel(botId) {
    var id = String(botId || "");
    if (!id) { return "（Bot 未知）"; }
    var known = ix.bots[id];
    if (known) {
      if (known.deleted) { return "已删除的 Bot"; }
      if (known.name) { return known.name; }
      return "未知 Bot（" + id.slice(-6) + "）";
    }
    for (var i = 0; i < railBots.length; i++) {
      if (String(railBots[i].botId) === id) {
        var live = { name: String(railBots[i].name || ""), deleted: false };
        ix.bots[id] = live;
        return live.name || "（未命名 Bot）";
      }
    }
    ixAskBot(id);
    return "Bot " + id.slice(-6);
  }
  function ixBotInitial(botId) {
    var label = ixBotLabel(botId);
    return label.replace(/^（|Bot /g, "").slice(0, 1).toUpperCase() || "B";
  }
  function ixAskBot(botId) {
    var id = String(botId || "");
    if (!id || ix.botAsked[id]) { return; }
    ix.botAsked[id] = true;
    request("bot.get", { botId: id }, function (err, data) {
      if (err || !data) { ix.bots[id] = { name: "", deleted: false, unknown: true }; }
      else {
        ix.bots[id] = {
          name: String(data.name || ""),
          deleted: data.deletedAt !== null && data.deletedAt !== undefined
            && String(data.deletedAt) !== ""
        };
      }
      var nodes = ixEl.querySelectorAll('[data-bot-id="' + id + '"]');
      for (var i = 0; i < nodes.length; i++) { nodes[i].textContent = ixBotLabel(id); }
      var avatars = ixEl.querySelectorAll('.inbox-row[data-bot-id="' + id + '"] .avatar-mini');
      for (var a = 0; a < avatars.length; a++) { avatars[a].textContent = ixBotInitial(id); }
    });
  }
  function ixLoadBots() {
    if (!ix.repoId) { return; }
    var repoId = ix.repoId;
    request("bot.list", { repoId: repoId }, function (err, data) {
      if (err || !Array.isArray(data) || ix.repoId !== repoId) { return; }
      for (var i = 0; i < data.length; i++) {
        var bot = data[i] || {};
        ix.bots[String(bot.botId || "")] = { name: String(bot.name || ""), deleted: false };
      }
      ixRenderRows();
    });
  }

  // ---- 行 --------------------------------------------------------------------
  function ixRowsForFilter() {
    var states = IX_BUCKET[ix.filter] || [];
    var out = [];
    for (var i = 0; i < ix.rows.length; i++) {
      var state = String(ix.rows[i].state || "");
      if (states.indexOf(state) >= 0) { out.push(ix.rows[i]); }
    }
    return out;
  }
  function ixRowFor(submissionId) {
    for (var i = 0; i < ix.rows.length; i++) {
      if (String(ix.rows[i].submissionId || "") === submissionId) { return ix.rows[i]; }
    }
    return null;
  }
  function ixStatText(sub, detail) {
    var when = relativeTime(ixNumber(sub.createdAt), Date.now());
    var stat = detail && detail.stat ? detail.stat : null;
    if (stat) {
      return "+" + ixNumber(stat.insertions) + " −" + ixNumber(stat.deletions) + " · " + when;
    }
    return ixShortSha(sub.headSha) + " → " + ixShortSha(sub.baseSha) + " · " + when;
  }
  function ixNumber(value) {
    var number = Number(value);
    return isFinite(number) ? number : 0;
  }
  function ixCommentCount(detail) {
    var total = 0;
    var groups = detail && Array.isArray(detail.comments) ? detail.comments : [];
    for (var i = 0; i < groups.length; i++) {
      var comments = groups[i] && Array.isArray(groups[i].comments) ? groups[i].comments : [];
      total += comments.length;
    }
    return total;
  }
  function ixRoundNo(detail) {
    var rounds = detail && Array.isArray(detail.rounds) ? detail.rounds : [];
    var max = 0;
    for (var i = 0; i < rounds.length; i++) {
      max = Math.max(max, ixNumber(rounds[i].roundNo));
    }
    return max;
  }
  function ixPolicyCodes(policy) {
    var out = [];
    var blockers = policy && Array.isArray(policy.blockers) ? policy.blockers : [];
    for (var i = 0; i < blockers.length; i++) {
      out.push(String((blockers[i] && blockers[i].code) || ""));
    }
    return out;
  }
  function ixNextActor(policy) {
    var codes = ixPolicyCodes(policy);
    var effective = String((policy && policy.effective) || "");
    if (codes.indexOf("NO_REVIEWER") >= 0) {
      return { text: "由你决定（无维护者可指派）", manual: true, noReviewer: true };
    }
    var reviewer = policy && policy.reviewerBotId ? String(policy.reviewerBotId) : "";
    if (reviewer) {
      return {
        text: "等待 " + ixBotLabel(reviewer),
        manual: effective === "manual", noReviewer: false
      };
    }
    if (effective === "manual") {
      return { text: "由你决定（manual）", manual: true, noReviewer: false };
    }
    return { text: "等待评审", manual: false, noReviewer: false };
  }
  function ixMetaExtra(detail) {
    if (!detail) { return ""; }
    var parts = [];
    var round = ixRoundNo(detail);
    if (round > 0) { parts.push("第 " + round + " 轮"); }
    var comments = ixCommentCount(detail);
    parts.push(comments + " 条评论");
    var next = ixNextActor(detail.policy || {});
    parts.push(next.text);
    return parts.join(" · ");
  }

  function ixBuildRow(sub) {
    var submissionId = String(sub.submissionId || "");
    var state = String(sub.state || "");
    var label = IX_STATE_LABEL[state] || { text: state || "未知", cls: "neutral" };
    var botId = String(sub.botId || "");
    var item = document.createElement("div");
    item.className = "ix-item";
    item.dataset.submission = submissionId;
    var row = document.createElement("div");
    row.className = "inbox-row";
    row.dataset.submission = submissionId;
    row.dataset.state = state;
    row.dataset.source = "submission.list";
    row.dataset.botId = botId;
    row.setAttribute("role", "button");
    row.setAttribute("tabindex", "0");
    row.setAttribute("aria-expanded", "false");
    var avatar = document.createElement("span");
    avatar.className = "avatar-mini";
    avatar.setAttribute("aria-hidden", "true");
    avatar.textContent = ixBotInitial(botId);
    var mid = document.createElement("div");
    mid.className = "mid";
    var title = document.createElement("a");
    title.className = "title";
    title.href = "#";
    title.textContent = String(sub.title || "（无标题提交）");
    var meta = document.createElement("div");
    meta.className = "meta";
    var who = document.createElement("span");
    who.className = "who";
    who.dataset.botId = botId;
    who.textContent = ixBotLabel(botId);
    meta.appendChild(who);
    meta.appendChild(document.createTextNode(" · "));
    var badge = document.createElement("span");
    badge.className = "lbl " + label.cls;
    badge.dataset.state = state;
    badge.textContent = label.text;
    meta.appendChild(badge);
    var extra = document.createElement("span");
    extra.className = "ix-meta-extra";
    extra.dataset.source = "submission.get";
    extra.textContent = " · " + ixShortSha(sub.headSha) + " → " + ixShortSha(sub.baseSha);
    meta.appendChild(extra);
    mid.appendChild(title);
    mid.appendChild(meta);
    var stat = document.createElement("span");
    stat.className = "stat";
    stat.dataset.source = "submission.get";
    stat.textContent = ixStatText(sub, null);
    // 已经补过的行在**重画**（切筛选 / 行动后重读）时立刻带上真统计，不等第二次回包。
    var cached = ix.details[submissionId];
    if (cached) {
      stat.textContent = ixStatText(sub, cached);
      extra.textContent = " · " + ixMetaExtra(cached);
    }
    row.appendChild(avatar);
    row.appendChild(mid);
    row.appendChild(stat);
    var detail = document.createElement("div");
    detail.className = "ix-detail";
    detail.dataset.source = "submission.get";
    detail.hidden = true;
    item.appendChild(row);
    item.appendChild(detail);
    row.addEventListener("click", function (ev) {
      if (ev.target && ev.target.closest && ev.target.closest("a")) { ev.preventDefault(); }
      ixToggleRow(submissionId);
    });
    row.addEventListener("keydown", function (ev) {
      if (ev.key === "Enter" || ev.key === " " || ev.key === "Spacebar") {
        ev.preventDefault();
        ixToggleRow(submissionId);
      }
    });
    return item;
  }

  function ixRenderRows() {
    if (!ixRows) { return; }
    var rows = ixRowsForFilter();
    ixRows.textContent = "";
    ixEmpty.dataset.empty = IX_EMPTY_TEXT;
    if (!ix.rows.length) {
      ixEmpty.hidden = false;
      ixEmpty.textContent = "";
      var strong = document.createElement("b");
      strong.textContent = "还没有提交";
      ixEmpty.appendChild(strong);
      ixEmpty.appendChild(document.createTextNode(
        " · 派活给 Bot 后，它完成工作会在这里请求评审"));
      return;
    }
    ixEmpty.hidden = rows.length !== 0;
    if (!rows.length) {
      ixEmpty.textContent = IX_FILTER_EMPTY;
      return;
    }
    for (var i = 0; i < rows.length; i++) {
      ixRows.appendChild(ixBuildRow(rows[i]));
    }
    ixEnrichVisible(rows);
    if (ix.openId) { ixExpand(ix.openId, true); }
  }

  function ixEnrichVisible(rows) {
    var limit = Math.min(rows.length, IX_ENRICH_MAX);
    for (var i = 0; i < limit; i++) { ixEnrichRow(rows[i]); }
  }
  function ixEnrichRow(sub, force) {
    var submissionId = String((sub && sub.submissionId) || "");
    if (!submissionId) { return; }
    if (!force && (ix.details[submissionId] || ix.enrichTokens[submissionId])) { return; }
    var token = ++ix.detailSeq;
    ix.enrichTokens[submissionId] = token;
    request("submission.get", { submissionId: submissionId }, function (err, data) {
      if (ix.enrichTokens[submissionId] !== token) { return; }
      delete ix.enrichTokens[submissionId];
      // 补不成就**不补**：行上留着 head→base 的短 sha，不编造 +N −M。
      if (err || !data || !data.submission) { return; }
      ix.details[submissionId] = data;
      ixApplyDetail(submissionId);
    });
  }
  function ixApplyDetail(submissionId) {
    var detail = ix.details[submissionId];
    var item = ixEl.querySelector('.ix-item[data-submission="' + submissionId + '"]');
    if (!detail || !item) { return; }
    var sub = ixRowFor(submissionId) || detail.submission || {};
    var stat = item.querySelector(".inbox-row .stat");
    if (stat) { stat.textContent = ixStatText(sub, detail); }
    var extra = item.querySelector(".inbox-row .ix-meta-extra");
    if (extra) {
      extra.textContent = " · " + ixMetaExtra(detail);
      if (detail.policy) { extra.dataset.policy = String(detail.policy.effective || ""); }
    }
    var host = item.querySelector(".ix-detail");
    if (host && host.hidden === false) { ixRenderDetail(host, submissionId); }
  }

  function ixToggleRow(submissionId) {
    var item = ixEl.querySelector('.ix-item[data-submission="' + submissionId + '"]');
    if (!item) { return; }
    var row = item.querySelector(".inbox-row");
    var open = row && row.getAttribute("aria-expanded") === "true";
    ixExpand(submissionId, !open);
  }
  function ixExpand(submissionId, open) {
    var item = ixEl.querySelector('.ix-item[data-submission="' + submissionId + '"]');
    if (!item) { return; }
    var row = item.querySelector(".inbox-row");
    var host = item.querySelector(".ix-detail");
    if (!row || !host) { return; }
    if (!open) {
      row.setAttribute("aria-expanded", "false");
      host.hidden = true;
      host.textContent = "";
      if (ix.openId === submissionId) { ix.openId = ""; }
      return;
    }
    ix.openId = submissionId;
    row.setAttribute("aria-expanded", "true");
    host.hidden = false;
    if (ix.details[submissionId]) { ixRenderDetail(host, submissionId); return; }
    host.textContent = "正在读取提交详情…";
    var sub = ixRowFor(submissionId);
    if (sub) { ixEnrichRow(sub, true); }
  }

  function ixRenderDetail(host, submissionId) {
    var detail = ix.details[submissionId];
    if (!detail || !detail.submission) { return; }
    var sub = detail.submission;
    var state = String(sub.state || "");
    var label = IX_STATE_LABEL[state] || { text: state || "未知", cls: "neutral" };
    host.textContent = "";
    var head = document.createElement("div");
    head.className = "ix-detail-h";
    var stateLabel = document.createElement("span");
    stateLabel.className = "lbl " + label.cls;
    stateLabel.textContent = label.text;
    head.appendChild(stateLabel);
    var roundNo = ixRoundNo(detail);
    var stats = document.createElement("span");
    stats.textContent = (roundNo > 0 ? "第 " + roundNo + " 轮" : "还没有轮次")
      + " · " + ixCommentCount(detail) + " 条评论";
    head.appendChild(stats);
    var shas = document.createElement("code");
    shas.textContent = ixShortSha(sub.headSha) + " → " + ixShortSha(sub.baseSha);
    head.appendChild(shas);
    host.appendChild(head);
    var policy = detail.policy || {};
    var next = ixNextActor(policy);
    var policyLine = document.createElement("p");
    policyLine.className = "ix-policy";
    policyLine.dataset.source = "submission.get#policy";
    var modeLabel = document.createElement("span");
    modeLabel.className = "lbl neutral";
    modeLabel.textContent = "策略 " + String(policy.effective || "—")
      + "（配置 " + String(policy.configured || "—") + "）";
    policyLine.appendChild(modeLabel);
    var codes = ixPolicyCodes(policy);
    var nextText = document.createTextNode(
      "下一步：" + next.text + (codes.length ? " · 阻塞：" + codes.join(" / ") : ""));
    policyLine.appendChild(nextText);
    policyLine.dataset.noReviewer = next.noReviewer ? "1" : "0";
    policyLine.dataset.manual = next.manual ? "1" : "0";
    host.appendChild(policyLine);
    if (sub.body) {
      var body = document.createElement("p");
      body.className = "ix-body";
      body.textContent = String(sub.body);
      host.appendChild(body);
    }
    var acts = document.createElement("div");
    acts.className = "ix-acts";
    var handoff = document.createElement("button");
    handoff.type = "button";
    handoff.className = "btn";
    handoff.dataset.source = "review.start";
    handoff.textContent = "交给维护者评审";
    handoff.title = "调用 review.start：把这条提交交给评审";
    var disabledReason = "";
    if (state === "in_review") {
      disabledReason = next.noReviewer
        ? "已经在评审中；M4 没有可指派的维护者（NO_REVIEWER），由你决定"
        : "已经在评审中";
    } else if (state !== "open") {
      disabledReason = "这条提交已经进入终态（" + (label.text || state) + "），不能再交给评审";
    }
    if (disabledReason) {
      handoff.disabled = true;
      handoff.title = disabledReason;
      handoff.dataset.disabledReason = disabledReason;
    }
    handoff.addEventListener("click", function () {
      ixHandoff(submissionId, handoff, host);
    });
    acts.appendChild(handoff);
    var note = document.createElement("span");
    note.className = "note";
    note.textContent = "完整的提交页（轮次 / 评论 / 决定 / 集成）属于 U05。";
    acts.appendChild(note);
    host.appendChild(acts);
    var report = document.createElement("p");
    report.className = "ix-report";
    report.setAttribute("role", "alert");
    report.hidden = true;
    host.appendChild(report);
  }

  // 交给评审：唯一动作是 `review.start`；应答是行状态的第一来源，随后从服务端重读。
  function ixHandoff(submissionId, button, host) {
    if (!submissionId || !button || button.disabled) { return; }
    var report = host.querySelector(".ix-report");
    button.disabled = true;
    if (report) { report.textContent = ""; report.hidden = true; }
    request("review.start", { submissionId: submissionId }, function (err, data) {
      if (err) {
        button.disabled = false;
        if (report) {
          report.hidden = false;
          report.textContent = "交给评审失败：" + errorText(String(err)) + "（" + err + "）";
        }
        return;
      }
      var state = String((data && data.state) || "in_review");
      var sub = ixRowFor(submissionId);
      if (sub) { sub.state = state; }
      delete ix.details[submissionId];
      ixLoad(submissionId);
      toast("已交给评审");
    });
  }

  // ---- 读：列表 + 计数（服务端才是唯一真相） ----------------------------------
  function ixLoad(expandId) {
    if (!ix.repoId) { ixSetState("idle", IX_IDLE_HINT); return; }
    var repoId = ix.repoId;
    var token = ++ix.token;
    ix.openId = String(expandId || "");
    ixSkel.hidden = false;
    ixClearError();
    ixSetState("loading", "正在读取收件箱…");
    ixLoadBots();
    request("submission.list", { repoId: repoId, limit: IX_LIMIT }, function (err, data) {
      if (token !== ix.token) { return; }
      ixSkel.hidden = true;
      if (err) {
        ixSetState("error", IX_FALLBACK);
        ixShowError(err);
        return;
      }
      var payload = data || {};
      ix.counts = payload.counts && typeof payload.counts === "object" ? payload.counts : null;
      ix.rows = Array.isArray(payload.submissions) ? payload.submissions : [];
      ix.details = {};
      ix.enrichTokens = {};
      ix.loaded = true;
      ixRenderCounts();
      ixRenderRows();
      ixUpdateTruncation();
      ixSetState(ix.rows.length ? "ready" : "empty",
        ix.rows.length ? "共 " + ix.rows.length + " 条提交" : IX_EMPTY_TEXT);
      ixApplyFilterUi();
      ixSyncDispatch();
      ixRailCounts[repoId] = ix.counts;
      delete ixRailFailed[repoId];
      ixApplyRailBadge(repoId);
    });
  }

  function ixUpdateTruncation() {
    var total = ixTotalCount();
    if (total !== null && total > ix.rows.length) {
      ixTrunc.hidden = false;
      ixTrunc.textContent = "显示前 " + ix.rows.length + " 条（共 " + total + " 条）";
    } else {
      ixTrunc.hidden = true;
      ixTrunc.textContent = "";
    }
  }

  // ---- 状态机文案 + 入口同步 --------------------------------------------------
  function ixSyncDispatch() {
    if (!ixDispatchBtn) { return; }
    var ready = ix.repoId !== "";
    ixDispatchBtn.disabled = !ready;
    ixDispatchBtn.title = ready ? "派活给这个仓库的 Bot" : "先选一个仓库";
  }
  function ixSyncOffline() {
    if (!ixOffline || !ix) { return; }
    var offline = statusEl.dataset.state !== "connected";
    ixOffline.hidden = !(offline && ix.repoId !== "");
  }
  function ixOnConnection(state) {
    if (!ix) { return; }
    ixSyncOffline();
    if (state !== "connected") { return; }
    if (ix.repoId) { ixLoad(); }
    ixLoadRailCounts();
  }

  // ---- Q11 入口：仓库行徽标 + 仓库 chrome 链接 -------------------------------
  function ixRepoNameOf(repoId) {
    for (var i = 0; i < railRepos.length; i++) {
      if (String(railRepos[i].repoId || "") === String(repoId)) {
        return String(railRepos[i].name || "（未命名仓库）");
      }
    }
    return "";
  }
  function ixBadgeRepoId(badge) {
    var row = badge && badge.closest ? badge.closest(".crepo") : null;
    return row ? String(row.dataset.railRepoId || "") : "";
  }
  function ixBindBadge(badge) {
    if (badge.dataset.bound === "1") { return; }
    badge.dataset.bound = "1";
    var open = function (ev) {
      if (ev && ev.stopPropagation) { ev.stopPropagation(); }
      if (ev && ev.preventDefault) { ev.preventDefault(); }
      var repoId = ixBadgeRepoId(badge);
      if (repoId) { ixOpen(repoId, ixRepoNameOf(repoId)); }
    };
    badge.addEventListener("click", open);
    badge.addEventListener("keydown", function (ev) {
      if (ev.key === "Enter" || ev.key === " " || ev.key === "Spacebar") { open(ev); }
    });
  }
  function ixApplyRailBadge(repoId) {
    var id = String(repoId || "");
    if (!id) { return; }
    var rows = railEl.querySelectorAll(".crepo");
    var row = null;
    for (var r = 0; r < rows.length; r++) {
      if (String(rows[r].dataset.railRepoId || "") === id) { row = rows[r]; break; }
    }
    if (!row) { return; }
    var counts = ixRailCounts[id];
    var pending = ixPendingCount(counts);
    var badge = row.querySelector(".icnt");
    if (pending === null) {
      // 未知不是 0：读失败不画数字，但行上留下「未知」的痕迹（title 说清楚）。
      if (badge) { badge.hidden = true; }
      row.dataset.inboxState = "unknown";
      row.title = "收件箱数量读取失败：未知";
      return;
    }
    if (pending <= 0) {
      if (badge) { badge.hidden = true; }
      row.dataset.inboxState = "0";
      row.removeAttribute("title");
      if (selectedRepoId === id) { ixSetChromeCount(counts); }
      return;
    }
    if (!badge) {
      badge = document.createElement("span");
      badge.className = "icnt";
      badge.setAttribute("role", "button");
      badge.setAttribute("tabindex", "0");
      badge.dataset.inbox = "";
      badge.dataset.source = "submission.list#counts";
      var countPill = row.querySelector(".cnt");
      if (countPill && countPill.nextSibling) { row.insertBefore(badge, countPill.nextSibling); }
      else { row.appendChild(badge); }
    }
    badge.hidden = false;
    badge.textContent = String(pending);
    badge.title = pending + " 条待审提交 · 点击打开变更收件箱";
    badge.setAttribute("aria-label", pending + " 条待审提交，打开变更收件箱");
    ixBindBadge(badge);
    row.dataset.inboxState = String(pending);
    row.removeAttribute("title");
    if (selectedRepoId === id) { ixSetChromeCount(counts); }
  }
  function ixApplyAllRailBadges() {
    for (var i = 0; i < railRepos.length; i++) {
      ixApplyRailBadge(String(railRepos[i].repoId || ""));
    }
  }
  function ixLoadRailCounts() {
    var token = ++ixRailToken;
    for (var i = 0; i < railRepos.length; i++) {
      (function (repoId) {
        request("submission.list", { repoId: repoId, limit: 1 }, function (err, data) {
          if (token !== ixRailToken) { return; }
          if (err || !data || !data.counts) {
            delete ixRailCounts[repoId];
            ixRailFailed[repoId] = true;
          } else {
            delete ixRailFailed[repoId];
            ixRailCounts[repoId] = data.counts;
          }
          ixApplyRailBadge(repoId);
        });
      }(String(railRepos[i].repoId || "")));
    }
  }
  function ixSetChromeCount(counts) {
    if (!ixChromeCount) { return; }
    var pending = ixPendingCount(counts);
    if (pending === null || pending <= 0) {
      ixChromeCount.hidden = true;
      ixChromeCount.textContent = "";
      return;
    }
    ixChromeCount.hidden = false;
    ixChromeCount.textContent = String(pending);
  }
  function ixOpen(repoId, name) {
    var id = String(repoId || "");
    if (!id) { return; }
    ix.repoId = id;
    ix.repoName = name || ixRepoNameOf(id);
    selection = { kind: "repo", id: id };
    applyRailSelection();
    selectRepo(id, ix.repoName);
    ix.filter = "pending";
    ix.details = {};
    ix.enrichTokens = {};
    ix.loaded = false;
    ix.openId = "";
    mainPane.dataset.view = "inbox";
    if (typeof applySideState === "function") { applySideState(); }
    if (ixRepoLabel) { ixRepoLabel.textContent = "仓库：" + (ix.repoName || "—"); }
    if (ixChromeCount) { ixSetChromeCount(ixRailCounts[id] || null); }
    ixRenderCounts();
    ixApplyFilterUi();
    ixSyncDispatch();
    ixSyncOffline();
    ixSetState("loading", "正在读取收件箱…");
    ixLoad();
  }

  // ---- Q9 弹窗：Bot + 工作流 + prompt → task.dispatch ------------------------
  var dispatchModal = document.getElementById("dispatch-modal");
  var dispatchRepo = document.getElementById("dispatch-repo");
  var dispatchBotSelect = document.getElementById("dispatch-bot");
  var dispatchWsSelect = document.getElementById("dispatch-ws");
  var dispatchWsHint = document.getElementById("dispatch-ws-hint");
  var dispatchPrompt = document.getElementById("dispatch-prompt");
  var dispatchSubmit = document.getElementById("dispatch-submit");
  var dispatchBusy = false;
  var dispatchWsLoading = false;   // 工作流列表没读完之前不许派（否则会拿 auto 撞 BUSY）
  var dispatchWsRows = [];
  var dispatchWsToken = 0;

  function ixWsById(workstreamId) {
    for (var i = 0; i < dispatchWsRows.length; i++) {
      if (String(dispatchWsRows[i].workstreamId || "") === String(workstreamId)) {
        return dispatchWsRows[i];
      }
    }
    return null;
  }
  function ixSyncDispatchSubmit() {
    if (!dispatchSubmit) { return; }
    var bot = String(dispatchBotSelect.value || "");
    var prompt = String(dispatchPrompt.value || "").trim();
    dispatchSubmit.disabled = dispatchBusy || dispatchWsLoading || !bot || !prompt;
  }
  function ixLoadDispatchBots() {
    if (!dispatchBotSelect) { return; }
    var repoId = ix.repoId;
    dispatchBotSelect.textContent = "";
    var waiting = document.createElement("option");
    waiting.value = "";
    waiting.textContent = "正在读取 Bot…";
    dispatchBotSelect.appendChild(waiting);
    request("bot.list", { repoId: repoId }, function (err, data) {
      if (ix.repoId !== repoId) { return; }
      dispatchBotSelect.textContent = "";
      var bots = !err && Array.isArray(data) ? data : [];
      if (!bots.length) {
        var none = document.createElement("option");
        none.value = "";
        none.textContent = "（这个仓库还没有 Bot）";
        dispatchBotSelect.appendChild(none);
        dispatchWsHint.textContent = "这个仓库还没有 Bot：先用「新建 Bot」建一个，再派活。";
        ixSyncDispatchSubmit();
        return;
      }
      for (var i = 0; i < bots.length; i++) {
        var bot = bots[i] || {};
        var option = document.createElement("option");
        option.value = String(bot.botId || "");
        option.textContent = String(bot.name || "（未命名 Bot）")
          + " · " + String(bot.permission || "—");
        dispatchBotSelect.appendChild(option);
      }
      ixSyncDispatchSubmit();
      ixLoadDispatchWs(String(dispatchBotSelect.value || ""));
    });
  }
  function ixLoadDispatchWs(botId) {
    if (!dispatchWsSelect) { return; }
    var repoId = ix.repoId;
    var token = ++dispatchWsToken;
    dispatchWsSelect.textContent = "";
    var auto = document.createElement("option");
    auto.value = "auto";
    auto.textContent = "自动分配新工作流";
    dispatchWsSelect.appendChild(auto);
    dispatchWsRows = [];
    dispatchWsLoading = true;
    ixSyncDispatchSubmit();
    if (!botId) {
      dispatchWsLoading = false;
      dispatchWsHint.textContent = "先选一个 Bot。";
      ixSyncDispatchSubmit();
      return;
    }
    dispatchWsHint.textContent = "正在读取工作流…";
    request("workstream.list", { repoId: repoId }, function (err, data) {
      if (token !== dispatchWsToken) { return; }
      dispatchWsLoading = false;
      if (err) {
        dispatchWsHint.textContent = "读取工作流失败：" + errorText(String(err))
          + "；只能自动分配（派活时新建一条）。";
        ixSyncDispatchSubmit();
        return;
      }
      var rows = Array.isArray(data) ? data : [];
      for (var i = 0; i < rows.length; i++) {
        var ws = rows[i] || {};
        if (String(ws.botId || "") !== botId) { continue; }
        if (String(ws.state || "") !== "active") { continue; }
        dispatchWsRows.push(ws);
        var option = document.createElement("option");
        option.value = String(ws.workstreamId || "");
        option.textContent = String(ws.branch || ws.workstreamId || "（工作流）") + "（已分配）";
        dispatchWsSelect.appendChild(option);
      }
      dispatchWsHint.textContent = dispatchWsRows.length
        ? "这条 Bot 已有 " + dispatchWsRows.length + " 条活动工作流；默认选第一条。"
        : "这个 Bot 还没有活动工作流；派活时自动分配一条。";
      // 有活动工作流时默认选它：选「自动分配」会再申请一条新的，内核会以 BUSY 拒绝
      // （一个 Bot 同时只能有一条活动工作流）——默认值不该是那条更差的路。
      if (dispatchWsRows.length) {
        dispatchWsSelect.value = String(dispatchWsRows[0].workstreamId || "auto");
      }
      ixSyncDispatchSubmit();
    });
  }
  function ixOpenDispatch() {
    if (!ix.repoId || !dispatchModal) { return; }
    dispatchBusy = false;
    dispatchPrompt.value = "";
    dispatchRepo.textContent = " · " + (ix.repoName || "—");
    dialogError(dispatchModal, "");
    dispatchSubmit.textContent = "派活";
    dispatchSubmit.disabled = true;
    openDialog(dispatchModal, dispatchBotSelect);
    ixLoadDispatchBots();
  }
  function ixTaskNoteText() {
    var state = ixNote.dataset.state || "";
    return "已派活 · 任务 " + ix.noteTask
      + (ix.noteBotId ? " · " + ixBotLabel(ix.noteBotId) : "")
      + (ix.noteBranch ? " · 工作流 " + ix.noteBranch : "")
      + " · 状态 " + (IX_TASK_TEXT[state] || state || "queued");
  }
  function ixNoteTask(taskId, state, botId, workstream) {
    ix.noteTask = String(taskId || "");
    ix.noteBotId = String(botId || "");
    ix.noteBranch = workstream ? String(workstream.branch || "") : "";
    ixNote.dataset.taskId = ix.noteTask;
    ixNote.dataset.state = String(state || "queued");
    ixNote.textContent = ixTaskNoteText();
    ixNote.hidden = false;
  }
  function ixOnTaskEvent(data) {
    if (!data || !ix.noteTask) { return; }
    if (String(data.taskId || "") !== ix.noteTask) { return; }
    ixNote.dataset.state = String(data.state || "");
    ixNote.textContent = ixTaskNoteText()
      + (data.errorCode ? " · " + errorText(String(data.errorCode)) : "");
  }
  function ixDispatch() {
    if (dispatchBusy || !ix.repoId) { return; }
    var botId = String(dispatchBotSelect.value || "");
    var prompt = String(dispatchPrompt.value || "").trim();
    dialogError(dispatchModal, "");
    if (!botId) { dialogError(dispatchModal, "先选一个 Bot"); return; }
    if (!prompt) { dialogError(dispatchModal, "写一句要它做什么"); return; }
    dispatchBusy = true;
    dispatchSubmit.disabled = true;
    dispatchSubmit.textContent = "派活中…";
    var choice = String(dispatchWsSelect.value || "auto");
    var finish = function () {
      dispatchBusy = false;
      dispatchSubmit.textContent = "派活";
      ixSyncDispatchSubmit();
    };
    var sendTask = function (workstream) {
      request("task.dispatch", { botId: botId, prompt: prompt }, function (err, data) {
        finish();
        if (err) {
          dialogError(dispatchModal, "派活失败：" + errorText(String(err)) + "（" + err + "）"
            + (workstream ? "；工作流 " + String(workstream.branch || "") + " 已分配" : ""));
          return;
        }
        var taskId = String((data && data.taskId) || "");
        if (!taskId) {
          // 内核没给 taskId 就不许自己编一个（U06-S05 的反向注入钉在这里）。
          dialogError(dispatchModal, "派活失败：内核没有返回任务 id");
          return;
        }
        ixNoteTask(taskId, String((data && data.state) || "queued"), botId, workstream);
        closeDialog(dispatchModal, false);
        toast("已派活给 " + ixBotLabel(botId));
      });
    };
    if (choice === "auto") {
      request("workstream.allocate", { repoId: ix.repoId, botId: botId }, function (err, ws) {
        if (err) {
          finish();
          dialogError(dispatchModal,
            "分配工作流失败：" + errorText(String(err)) + "（" + err + "）");
          return;
        }
        sendTask(ws || null);
      });
    } else {
      sendTask(ixWsById(choice));
    }
  }

  // ---- 事件接线（只在这里加监听；不改 U01a/U04 的行语义） ---------------------
  if (ixSide) {
    ixSide.addEventListener("click", function (ev) {
      var node = ev.target && ev.target.closest ? ev.target.closest("[data-ix-filter]") : null;
      if (!node) { return; }
      ix.filter = String(node.dataset.ixFilter || "pending");
      ixApplyFilterUi();
      ixRenderRows();
      ixEl.dataset.filter = ix.filter;
    });
  }
  if (ixTabs) {
    ixTabs.addEventListener("click", function (ev) {
      var node = ev.target && ev.target.closest ? ev.target.closest("[data-ix-tab]") : null;
      if (!node) { return; }
      ix.filter = String(node.dataset.ixTab || "pending");
      ixApplyFilterUi();
      ixRenderRows();
      ixEl.dataset.filter = ix.filter;
    });
  }
  if (ixDispatchBtn) { ixDispatchBtn.addEventListener("click", ixOpenDispatch); }
  if (dispatchBotSelect) {
    dispatchBotSelect.addEventListener("change", function () {
      ixSyncDispatchSubmit();
      ixLoadDispatchWs(String(dispatchBotSelect.value || ""));
    });
  }
  if (dispatchPrompt) {
    dispatchPrompt.addEventListener("input", ixSyncDispatchSubmit);
    dispatchPrompt.addEventListener("keydown", function (ev) {
      if (ev.key === "Enter" && (ev.metaKey || ev.ctrlKey)) {
        ev.preventDefault();
        ixDispatch();
      }
    });
  }
  if (dispatchSubmit) { dispatchSubmit.addEventListener("click", ixDispatch); }
  if (ixChromeLink) {
    ixChromeLink.addEventListener("click", function (ev) {
      ev.preventDefault();
      if (selectedRepoId) { ixOpen(selectedRepoId, selectedRepoName); }
    });
  }
  var ixOfflineRetry = document.getElementById("ix-offline-retry");
  if (ixOfflineRetry) {
    ixOfflineRetry.addEventListener("click", function () {
      if (typeof reconnect === "function") { reconnect(); }
    });
  }
  function ixApplyDeepLink() {
    if (ix.deepLinkDone) { return; }
    var wanted = null;
    try {
      wanted = new URLSearchParams(window.location.search).get("page");
    } catch (e) { wanted = null; }
    if (wanted !== "inbox" || !railRepos.length) { return; }
    ix.deepLinkDone = true;
    ixOpen(String(railRepos[0].repoId || ""), String(railRepos[0].name || ""));
  }
  ixSyncDispatch();
  ixSetState("idle", IX_IDLE_HINT);

  // ---- 候选详情卡（S11）----------------------------------------------------
  function resetCandidate(state, text) {
    currentCandidate = null;
    candidateEl.dataset.state = state;
    candidateState.textContent = text;
    candidateEmpty.hidden = state !== "empty";
    candidateError.textContent = "";
    candidateError.hidden = true;
    candidateBranch.textContent = "";
    candidateStat.textContent = "";
    candidateReason.value = "";
    candidateReasonNote.textContent = "";
    candidateRejectReason.textContent = "";
    candidateRejectReason.hidden = true;
  }

  function showCandidateError(text) {
    candidateError.textContent = text;
    candidateError.hidden = false;
    candidateEl.dataset.state = "error";
  }

  function reviewLabelFor(state) {
    var labels = { local_only: "仅本地", pushed: "已推远端", pr_open: "PR 待审",
      approved: "已批准", rejected: "已拒绝" };
    return labels[state] || String(state || "");
  }
  function permissionHint() {
    var ids = Object.keys(botPermissions);
    var perm = selectedBotId ? String(botPermissions[selectedBotId] || "")
      : (ids.length === 1 ? String(botPermissions[ids[0]] || "") : "");
    var enough = perm === "L1" || perm === "L2" || perm === "L2+";
    candidateApprove.disabled = !enough;
    candidateReject.disabled = !enough;
    candidateReasonNote.textContent = enough ? "" : "需要 L1 以上，当前 " + (perm || "未知");
  }
  function trackCandidate(candidate) {
    currentCandidate = candidate;
    candidateEl.dataset.state = String(candidate.reviewState || "done");
    candidateState.textContent = "候选 · " + reviewLabelFor(candidate.reviewState);
    candidateBranch.textContent = "分支 " + String(candidate.branch || "");
    candidateStat.textContent = "变更 +" + String(candidate.insertions || 0)
      + " −" + String(candidate.deletions || 0) + " · " + String(candidate.filesChanged || 0)
      + " 个文件";
    candidateReason.value = "";
    candidateReasonNote.textContent = "";
    candidateRejectReason.textContent = candidate.rejectReason
      ? "拒绝理由：" + String(candidate.rejectReason) : "";
    candidateRejectReason.hidden = !candidate.rejectReason;
    permissionHint();
    candidateError.textContent = "";
    candidateError.hidden = true;
  }

  // S13：审核动作。服务端判状态机；页面只按当前 Bot 的权限给提示（D4）。
  function submitReview(kind) {
    if (!currentCandidate) { return; }
    var id = String(currentCandidate.candidateId || "");
    if (!id) { return; }
    var params = { candidateId: id };
    if (kind === "reject") {
      var reason = candidateReason.value.trim();
      if (reason) { params.reason = reason; }
    }
    candidateApprove.disabled = true;
    candidateReject.disabled = true;
    request("candidate." + kind, params, function (err, data) {
      if (err) {
        candidateApprove.disabled = false;
        candidateReject.disabled = false;
        showCandidateError(kind === "approve"
          ? "批准失败（" + err + "）" : "拒绝失败（" + err + "）");
        return;
      }
      if (data) { trackCandidate(data); }
      loadInbox();   // 默认列表隐藏 rejected（D7）
    });
  }

  // 事件只带 {candidateId, taskId}（07 §3）：细节走 candidate.list 取，不塞进事件载荷。
  function loadCandidate(taskId) {
    if (!selectedRepoId || !taskId) { return; }
    request("candidate.list", { repoId: selectedRepoId, taskId: taskId }, function (err, data) {
      if (err) { showCandidateError("读取候选失败（" + errorText(err) + "）"); return; }
      if (Array.isArray(data) && data.length > 0) { trackCandidate(data[0]); return; }
      resetCandidate("empty", "");   // S18 D5：这个仓库/任务真的没有候选
    });
  }

  // 刷新后没有在途事件：选仓库时取该仓库最近一条候选（列表按 createdAt DESC）。
  function loadLatestCandidate() {
    if (!selectedRepoId) { return; }
    request("candidate.list", { repoId: selectedRepoId }, function (err, data) {
      if (err) { return; }  // 列表页的空态/错误由 S12 管，这里静默留 idle
      if (Array.isArray(data) && data.length > 0) { trackCandidate(data[0]); return; }
      resetCandidate("empty", "");   // S18 D5：选中的仓库确实还没有候选
    });
  }

  function openCandidateDiff() {
    if (!currentCandidate) { return; }
    // 复用 S5 的渲染件：SHAs 是 git 产出的 40 位 hex，通过 ref_name_ok 的入站校验。
    requestDiff(String(currentCandidate.baseSha), String(currentCandidate.headSha));
  }

  function onCandidateProposed(data) {
    if (!data || String(data.taskId) !== currentTaskId) { return; }
    candidateEl.dataset.state = "loading";
    candidateState.textContent = "正在读取候选…";
    loadCandidate(String(data.taskId));
    loadInbox();   // S12：新候选也要立即出现在收件箱（同一个 repo，筛选保留）
  }

  function subscribeTopics() {
    // 02b §2.3：重连后必须重新订阅（内核不保存订阅状态，订阅随连接死）。
    // U01c：`run.started` / `run.updated` 也订阅——左栏的状态点必须对**任何** Bot 的回合有反应，
    // 不只是你正开着的那个会话（会话渲染器只认自己那一个 surface）。
    send("subscribe", { topics: ["task.updated", "candidate.proposed", "candidate.updated",
      "run.started", "run.updated"] });
  }

  function selectRepo(repoId, name) {
    if (!repoId) { return; }
    selectedRepoId = repoId;
    selectedRepoName = name;
    applyRepoSelection();
    // S7 D9：基础分支输入框预填这个仓库的默认分支（用户可以改；游离 HEAD 时留空）。
    workspaceBase.value = repoDefaultBranches[repoId] || "";
    // S5 D9：切仓库 → 差异面板回 idle 并清空 patch/stat/error/选中行，标题跟着仓库名变。
    // 显式重选同一个仓库也会清空（用户正在看的对比就此结束，不静默留着旧结果）。
    resetDiff("idle", DIFF_HINT);
    // S6 D8：切仓库 → 选中的 Bot 作废，charter 面板回 idle 并清空；Bots 区按新仓库重取。
    selectedBotId = null;
    selectedBotName = "";
    resetCharter("idle", CHARTER_HINT);
    loadBots();
    loadBranches();
    // S7 D9：切仓库 → 工作区卡片按新仓库重读（清空旧的路径与分支，不留上一个仓库的结果）。
    loadWorkspace();
    // S11：刷新/换仓库后取这个仓库最近一条候选，详情不会因为刷新就消失。
    resetCandidate("idle", CANDIDATE_HINT);
    loadLatestCandidate();
    loadInbox();            // S12：收件箱跟着仓库走（点整行选仓库也会加载）
    // U05：切仓库 → 上一个仓库的提交页作废（深链在选中之后才重开，见 u04ApplyDeepLink）。
    if (typeof u05Reset === "function") { u05Reset(); }
  }

  function submitBind() {
    var path = bindInput.value.trim();
    clearRepoError();
    if (!path) { showRepoError("请输入仓库路径"); return; }
    if (bindPending) { return; }
    bindPending = true;
    bindButton.disabled = true;
    var id = request("repo.bind", { path: path }, function (err, data) {
      bindPending = false;
      bindButton.disabled = reposEl.dataset.state !== "ready";
      if (err) { showRepoError(errorText(err)); return; }   // 可读中文，不是 console.warn
      bindInput.value = "";
      if (data && typeof data.name === "string") { repoEmpty.hidden = true; }
      loadRepos();                                          // 重读列表：重复绑定靠它去重
    });
    if (id === null) {
      bindPending = false;
      bindButton.disabled = false;
      showRepoError("连接尚未就绪");
    }
  }

  // 「怎么办」提示：只在需要人工介入时出现（端口变了 / 内核没起来），连上就清掉。
  var noteEl = document.getElementById("note");
  function setNote(text) { noteEl.textContent = text; noteEl.style.display = text ? "" : "none"; }

  function clearTimers() {
    if (beatTimer) { clearInterval(beatTimer); beatTimer = null; }
    if (connectTimer) { clearTimeout(connectTimer); connectTimer = null; }
  }

  // S18 D6：两种断法文案不同。`unreachable` = 连不上（握手超时 / 端口变了 / 内核没起），
  // 其余 = 连上之后掉的。都保留「已断开」字样（S2/S3 的既有断言按它匹配）。
  var UNREACHABLE_TEXT = "已断开 · 内核不可达";
  var UNREACHABLE_HINT = "内核不可达：确认内核进程还在，然后点「重连」。";
  var DROPPED_HINT = "连接断了：内核可能已退出，点「重连」再试。";

  function fail(reason) {    // 唯一的「向下」出口：三态里只有已断开是终态
    clearTimers();
    socket = null;
    pending = {};            // 断连后没人会回这些包了，别让回调永远挂着
    bindPending = false;
    if (reason === "unreachable") { setState("disconnected", UNREACHABLE_TEXT, UNREACHABLE_HINT); }
    else { setState("disconnected", "已断开", DROPPED_HINT); }
  }

  function send(method, params) {
    if (!socket || socket.readyState !== 1) { return null; }
    var id = "c" + (++seq);
    try { socket.send(JSON.stringify({ type: "req", id: id, method: method, params: params })); }
    catch (e) { return null; }
    return id;
  }

  // 一次带回调的请求：成功回调拿 `data`，失败回调拿**错误码**（不拿 message → 07 §1.3）
  function request(method, params, done) {
    var id = send(method, params);
    if (id === null) { return null; }
    pending[id] = done;
    return id;
  }

  function onMessage(ev) {
    var frame;
    try { frame = JSON.parse(ev.data); } catch (e) { return; }
    // U01c：左栏的状态点先吃一口 run 事件（**不 return**）。必须放在会话渲染器之前：
    // 打开着的那一路 `onChatEvent` 会认领并 return，左栏就再也拿不到这个回合了。
    if (frame && frame.type === "evt"
        && (frame.topic === "run.started" || frame.topic === "run.updated")) {
      railNoteRun(frame.topic, frame.data);
    }
    // U02：会话 topic（thread.message.* / run.* / agent.tool.* / approval.* / workspace.updated）
    // 先给会话渲染器，认领了就结束（它只处理**当前**打开的三个会话之一）。
    if (frame && frame.type === "evt" && typeof onChatEvent === "function"
        && onChatEvent(frame)) {
      return;
    }
    // 订阅推送（S10 D11）：evt 不带 id，不进 pending 配对，按 topic 分发。
    if (frame && frame.type === "evt" && frame.topic === "task.updated") {
      onTaskUpdated(frame.data);
      // U06：派活条也吃同一个 topic（它的 task id 是内核应答给的，不是页面造的）。
      if (typeof ixOnTaskEvent === "function") { ixOnTaskEvent(frame.data); }
      return;
    }
    if (frame && frame.type === "evt" && frame.topic === "candidate.proposed") {
      onCandidateProposed(frame.data);
      return;
    }
    // U04-S06：候选状态一变，PR 页与 tab 计数跟着变（不刷新页面、不重放整个仓库）。
    if (frame && frame.type === "evt" && frame.topic === "candidate.updated"
        && typeof u04OnCandidateUpdated === "function") {
      u04OnCandidateUpdated();
    }
    if (frame && frame.type === "evt" && frame.topic === "candidate.updated") {
      if (currentCandidate
          && String(frame.data && frame.data.candidateId)
         === String(currentCandidate.candidateId)) {
        loadCandidate(String(currentCandidate.taskId || ""));
      }
      loadInbox();
      return;
    }
    // 心跳回包：证明内核在做帧往返，而不只是 TCP 还开着
    if (frame && frame.id === awaitingBeatId) {
      awaitingBeatId = null;
      if (statusEl.dataset.state !== "connected") { setState("connected", "已连接"); }
      return;
    }
    if (!frame || frame.type !== "res" || !frame.id || !pending[frame.id]) { return; }
    var done = pending[frame.id];
    delete pending[frame.id];
    if (frame.ok) {
      var result = frame.result || {};
      done(null, result.data);
    } else {
      var code = (frame.error && frame.error.code) || "INTERNAL";
      done(String(code), null);
    }
  }

  function startHeartbeat() {
    if (beatTimer) { clearInterval(beatTimer); }
    beatTimer = setInterval(function () {
      if (!socket || socket.readyState !== 1) { return; }
      if (awaitingBeatId) { fail(); return; }   // 上一拍没回：判死（内核多半被杀了）
      awaitingBeatId = send("system.echo", { t: Date.now() });
    }, HEARTBEAT_INTERVAL_MS);
  }

  // 页面里内嵌的 ticket 是一次性的：连过一次就作废。重连必须重新拿一个页面（`/` 不需要
  // 凭据，每次渲染签发新 ticket）。取不到说明内核可能还没起来，就保持「已断开」。
  function freshTicket() {
    return fetch("/api/where", { cache: "no-store" })
      .then(function (r) {
        if (!r.ok) { throw new Error("HTTP " + r.status); }
        return r.json();
      })
      .then(function (w) {
        // 这是 HTTP 路由，回**裸对象**（与 `/api/health` 一致，不套帧包络 {data,seq}）
        if (!w || !w.port || !w.wsPath) { throw new Error("where 响应不完整"); }
        // 端口变了 → 现在答话的是**另一个**内核，本页面的旧地址已经没用了。
        // 浏览器没有途径自动发现新端口（那是服务发现的活，S2 不做），所以如实报断。
        if (String(w.port) !== location.port) { throw new Error("PORT_CHANGED"); }
        metaPath.content = w.wsPath;
        return fetch("/", { cache: "no-store" }).then(function (r) {
          if (!r.ok) { throw new Error("HTTP " + r.status); }
          return r.text();
        });
      })
      .then(function (page) {
        var doc = new DOMParser().parseFromString(page, "text/html");
        var t = doc.querySelector('meta[name="postel-handshake"]');
        if (!t || !t.content) { throw new Error("页面缺少 ticket"); }
        return t.content;
      });
  }

  function connect(ticket) {
    clearTimers();
    setState("reconnecting", "重连中");
    // 内核只绑 127.0.0.1 且只讲 ws://（05 §1.1）；https/wss 是将来远程访问隧道的事，
    // 本刀不写那条从未执行过的分支。
    var url = "ws://" + location.host + metaPath.content + "?ticket=" + encodeURIComponent(ticket);
    var ws;
    try { ws = new WebSocket(url); }
    catch (e) { fail("unreachable"); return; }
    socket = ws;
    connectTimer = setTimeout(function () {
      if (socket === ws && ws.readyState === 0) { fail("unreachable"); }
    },
                              CONNECT_TIMEOUT_MS);
    ws.onopen = function () {
      if (connectTimer) { clearTimeout(connectTimer); connectTimer = null; }
      awaitingBeatId = null;
      setNote("");
      setState("connected", "已连接");
      subscribeTopics();  // S10 D11：先订阅再干活，否则第一批 evt 会漏
      startHeartbeat();
      // U02：重连后补齐会话（thread.subscribe + thread.read 按 seq 拉漏掉的那段，规格 D8）；
      // 没有会话就重新解析（thread.list/thread.create）。`selection` 是重放用的唯一键。
      if (selection && chatSurface && chatSurface.threadId) { resyncChat(chatSurface); }
      else if (selection) { chatOpenForSelection(); }
      restoreInterruptedTask();  // S15：内核重启过？把上次被中断的任务找回来明示
    };
    ws.onmessage = onMessage;
    ws.onclose = function () { if (socket === ws) { fail(); } };
    ws.onerror = function () { if (socket === ws) { fail(); } };
  }

  function reconnect() {
    if (socket) { return; }   // 已经在连 / 已连上就忽略
    button.disabled = true;
    setState("reconnecting", "重连中");   // 取新页面要时间，别让灯停在红
    clearTimers();
    setTimeout(function () {
      freshTicket().then(connect).catch(function () {
        // 不重载页面：端口变了的话重载也还是旧地址，只会骗人。
        fail("unreachable");
        setNote("内核已换端口或未启动，请从启动它的终端重新打开地址");
      });
    }, RECONNECT_DELAY_MS);
  }

  button.addEventListener("click", reconnect);
  bindForm.addEventListener("submit", function (ev) { ev.preventDefault(); submitBind(); });
  diffForm.addEventListener("submit", function (ev) { ev.preventDefault(); submitDiff(); });
  // S9：检测是显式按钮（起进程的事不该被回车或页面加载偷偷触发）。
  agentDetect.addEventListener("click", detectAgent);
  // S10：派活走 <form>（回车 = 点「派活」）；取消是显式按钮（打断会话不该被回车触发）。
  taskForm.addEventListener("submit", function (ev) { ev.preventDefault(); submitTask(); });
  taskCancel.addEventListener("click", cancelTask);
  // S15：重跑是显式按钮（读 prompt → 新建任务），绝不绑在加载/事件回调上。
  taskRerun.addEventListener("click", rerunTask);
  // S11：查看差异是显式按钮（不是回车提交）；渲染件复用 S5 的 #diff 面板。
  candidateOpen.addEventListener("click", openCandidateDiff);
  // S13：审核是显式按钮；终态由 CSS 隐藏，服务端是状态机的真正守门人。
  candidateApprove.addEventListener("click", function () { submitReview("approve"); });
  candidateReject.addEventListener("click", function () { submitReview("reject"); });
  // S12：筛选改变 = 重发 candidate.list（服务端筛，不在客户端挑）；竞态靠 token。
  inboxFilter.addEventListener("change", loadInbox);
  // S7：分配走 <form>（回车与点按钮同一条路径）；回收是显式按钮（删目录不该被回车触发）。
  workspaceForm.addEventListener("submit", function (ev) {
    ev.preventDefault();
    submitWorkspace();
  });
  workspaceRelease.addEventListener("click", releaseWorkspace);
  // S8：新建走 <form>（回车 = 点「创建」）；Escape 收表单（焦点回到「新建 Bot」）；
  // 改权限挂在下拉的 change 上——选完即提交，没有第二个按钮可以忘点。
  botNew.addEventListener("click", openBotCreate);
  botCreateForm.addEventListener("submit", function (ev) {
    ev.preventDefault();
    submitBotCreate();
  });
  botCreateCancel.addEventListener("click", function () { closeBotCreate(); });
  // Escape 绑在 **document** 上，不是绑在 form 上：提交时按钮会被 `disabled`（防连点），
  // 而"正在聚焦的元素被禁用"会把焦点丢回 body —— 绑在 form 上的 keydown 就再也收不到了
  // （真实浏览器验收当场抓到这个，见 06-pitfalls T41）。守卫是"表单开着才管"。
  document.addEventListener("keydown", function (ev) {
    if (ev.key === "Escape" && !botCreateForm.hidden) {
      ev.preventDefault();
      closeBotCreate();
    }
  });
  charterPermission.addEventListener("change", submitPermissionChange);
  // 断连期间**不自动重连**（禁止事项：不得静默重试而不改 UI 状态），只如实显示「已断开」。
  // =========================================================================
  // U07 · 设置弹窗（规格 docs/design/issues/U07-settings.md §2）
  //
  // 四条纪律（改之前先读规格）：
  //   1. **五个真设置各走各的帧**：provider/model + 审批模式 → settings.set；每个仓库的评审策略
  //      → repo.update；记忆/工作区是**读**（bot.list / memory.charter.get /
  //      memory.context.preview / worktree.list）。外观只存 localStorage（服务端没有这个键，
  //      规格 §7.1 已上报）——**不编造**一个服务端键。
  //   2. **服务端是唯一事实**：settings.set / repo.update 的应答整份替换 currentSettings /
  //      那一行，失败就按码把错误写进 #st-note 并回滚成服务端值（不做乐观分叉）。
  //   3. **M5 一律真 disabled**：没有 data-wired 的控件都带 `disabled`；它们没有 handler，
  //      Tab 也跳过（浏览器验收 U07-S18/S22 逐个数）。
  //   4. **主题只有一个出口**：`localStorage["postel.theme"]`（只存模式 system/light/dark）→
  //      `html[data-theme]`（解析后的 dark/light）。`system` 挂 matchMedia 的 change 监听，
  //      OS 一翻立刻重画（Q14），不是只在加载时解析一次。
  // =========================================================================
  var THEME_KEY = "postel.theme";
  var THEME_MODES = ["system", "light", "dark"];
  var REPO_POLICY_MAX = 20;          // 规格 §2 D3：每行一次 repo.get，超过 20 个只显示前 20 个
  var settingsModal = document.getElementById("settings-modal");
  var openSettingsBtn = document.getElementById("open-settings");
  var stNav = document.getElementById("st-nav");
  var stTitle = document.getElementById("st-title");
  var stDesc = document.getElementById("st-desc");
  var stNote = document.getElementById("st-note");
  var stTheme = document.getElementById("st-theme");
  var stApproval = document.getElementById("st-approval");
  // U11：模型面板的控件（提供商列表 / 默认模型 / 推理档位 / 添加按钮）。
  var stProviders = document.getElementById("st-providers");
  var stProviderAdd = document.getElementById("st-provider-add");
  var stDefaultModel = document.getElementById("st-default-model");
  var stDefaultSub = document.getElementById("st-default-sub");
  var stDefaultReasoning = document.getElementById("st-default-reasoning");
  var stReasoningSub = document.getElementById("st-reasoning-sub");
  var stRepoCount = document.getElementById("st-repo-count");
  var stRepoPolicies = document.getElementById("st-repo-policies");
  var stRepoEmpty = document.getElementById("st-repo-empty");
  var stCharterOpen = document.getElementById("st-charter-open");
  var stCharterText = document.getElementById("st-charter-text");
  var stMemorySub = document.getElementById("st-memory-sub");
  var stBudget = document.getElementById("st-budget");
  var stWorktreeCount = document.getElementById("st-worktree-count");
  var stVersion = document.getElementById("st-version");
  var stNavFoot = document.getElementById("st-nav-foot");
  // Q05 D1：版本号的唯一来源是内核注入的 <meta name="postel-version">；这里是它的
  // 渲染期缺省值，同样走占位符，不写字面量——写死的数字会在下一次 bump 后变成"页脚在撒谎"。
  var metaVersion = "%%VERSION%%";
  (function () {
    // 版本号只有一个来源：内核渲染页面时注入的 meta（页面里不写死第二个版本）。
    var el = document.querySelector('meta[name="postel-version"]');
    if (el && el.content) { metaVersion = el.content; }
  }());
  var currentSettings = null;        // settings.get 的最近一次应答（服务端真值）
  var settingsWritable = false;      // 连上且拿到过一次 settings.get 才允许写
  var settingsSaving = false;        // 一次只发一个写帧
  var settingsToken = 0;             // 只认最后一次 settings.get 的回包（重连 / 连点）
  var memoryBotId = null;            // 记忆面板作用的 Bot（跟左栏选择走）
  var charterLoadedFor = null;       // 已经打开过的 botId：切面板不重复请求
  var themeMode = "dark";

  // ---- 主题（U07-S09/S10） ----
  function systemPrefersDark() {
    try { return window.matchMedia("(prefers-color-scheme: dark)").matches; }
    catch (e) { return true; }
  }

  function resolvedTheme(mode) {
    if (mode === "system") { return systemPrefersDark() ? "dark" : "light"; }
    return mode === "light" ? "light" : "dark";
  }

  // `mode` 是**选择**（system/light/dark）；写进 DOM 的是**解析后**的 dark/light。
  function applyTheme(mode) {
    var chosen = THEME_MODES.indexOf(mode) >= 0 ? mode : "dark";
    themeMode = chosen;
    document.documentElement.setAttribute("data-theme", resolvedTheme(chosen));
    try { window.localStorage.setItem(THEME_KEY, chosen); }
    catch (e) { /* 存储不可用：本页仍按 chosen 生效，不抛 */ }
    if (stTheme) {
      var buttons = stTheme.querySelectorAll("[data-theme-choice]");
      for (var i = 0; i < buttons.length; i++) {
        buttons[i].classList.toggle("on", buttons[i].dataset.themeChoice === chosen);
      }
    }
  }

  function readStoredTheme() {
    try {
      var stored = window.localStorage.getItem(THEME_KEY);
      if (stored === "dark" || stored === "light" || stored === "system") { return stored; }
    } catch (e) { /* 读不到就按缺省 */ }
    return "dark";   // 原型的缺省是深色（P:2 data-theme="dark"）
  }

  // Q14：`system` 必须**活着**跟 OS 走。监听挂在 matchMedia 上，每次 change 都重新解析；
  // 当前模式不是 system 时它什么也不做（显式选择不该被 OS 抢走）。
  (function bindSystemTheme() {
    var query;
    try { query = window.matchMedia("(prefers-color-scheme: dark)"); }
    catch (e) { return; }
    if (!query) { return; }
    var onChange = function () {
      if (themeMode === "system") {
        document.documentElement.setAttribute("data-theme", resolvedTheme("system"));
      }
    };
    if (query.addEventListener) { query.addEventListener("change", onChange); }
    else if (query.addListener) { query.addListener(onChange); }
  }());

  applyTheme(readStoredTheme());
  if (stTheme) {
    stTheme.addEventListener("click", function (ev) {
      var btn = ev.target && ev.target.closest ? ev.target.closest("[data-theme-choice]") : null;
      if (!btn) { return; }
      var chosen = String(btn.dataset.themeChoice || "");
      var previous = themeMode;
      // U10 / U07-S19（拆行后的外观半）：主题是**服务端**键 `settings.theme`（D04b D11）。
      // 先立即应用（外观是纯视觉、不该等一次往返），写失败就回滚成服务端值并给出错误。
      applyTheme(chosen);
      if (!settingsWritable) {
        setSettingsNote("连接未就绪：主题只在本页生效，没有保存到服务端。", "error");
        return;
      }
      saveSettings({ theme: chosen }, function (ok) {
        if (!ok) { applyTheme(previous); }
      });
    });
  }

  // ---- 提示行（成功 / 保存中 / 失败 / 断连）----
  function setSettingsNote(text, tone) {
    if (!stNote) { return; }
    if (!text) {
      stNote.textContent = "";
      stNote.hidden = true;
      delete stNote.dataset.tone;
      return;
    }
    stNote.textContent = String(text);       // 只进 textContent（文案来自注入的码表）
    stNote.hidden = false;
    if (tone === "error") { stNote.dataset.tone = "error"; } else { delete stNote.dataset.tone; }
  }

  function settingsErrorText(code) { return errorText(String(code || "INTERNAL")); }

  // ---- 每个真控件的可写性（断连 / 保存中 / 还没拿到服务端值 → 全禁用）----
  function setSettingsBusy(busy) {
    settingsSaving = busy;
    var ok = settingsWritable && !busy;
    // U11：模型面板的控件（默认模型 / 推理档位 / 添加提供商）跟其余真控件同一把闸。
    if (stDefaultModel) { stDefaultModel.disabled = !ok; }
    if (stDefaultReasoning) { stDefaultReasoning.disabled = !(ok && reasoningAvailable); }
    if (stProviderAdd) { stProviderAdd.disabled = !(ok && providerFramesUsable); }
    if (stApproval) {
      var segs = stApproval.querySelectorAll("button");
      for (var i = 0; i < segs.length; i++) { segs[i].disabled = !ok; }
    }
    if (stRepoPolicies) {
      var rows = stRepoPolicies.querySelectorAll("button");
      for (var j = 0; j < rows.length; j++) {
        // M5 一行都没有按钮；这里只碰真控件（评审策略段）。
        if (rows[j].dataset.wired === "repo.update") { rows[j].disabled = !ok; }
      }
    }
    if (stCharterOpen) { stCharterOpen.disabled = !(ok && memoryBotId); }
  }

  // ---- 把服务端值摊到控件上（每次 settings.get / settings.set 的应答都走这一条）----
  function renderSettings() {
    var settings = currentSettings || {};
    var provider = settings.defaultProvider || "";
    var model = settings.defaultModel || "";
    var mode = settings.defaultApprovalMode || "ask";
    // U10 / U07-S19：服务端的 `theme` 是外观的真值（null = 从没选过，保留本地缺省）。
    var serverTheme = settings.theme;
    if (typeof serverTheme === "string" && THEME_MODES.indexOf(serverTheme) >= 0
        && serverTheme !== themeMode) {
      applyTheme(serverTheme);
    }
    // U11：提供商/模型不再是两个自由文本框——默认值由 `renderModelPane()` 在拿到
    // `provider.list` 之后用「提供商 × 模型」的下拉摊出来（`provider`/`model` 仍从这里读，
    // 那是 settings 的真值，不是页面的猜测）。
    renderModelPane();
    if (stApproval) {
      var segs = stApproval.querySelectorAll("[data-approval]");
      for (var i = 0; i < segs.length; i++) {
        var on = segs[i].dataset.approval === mode;
        segs[i].classList.toggle("on", on);
        segs[i].setAttribute("aria-pressed", on ? "true" : "false");
      }
      stApproval.setAttribute("data-mode", mode);
    }
    if (stVersion) { stVersion.textContent = metaVersion + " · M4"; }
    if (stNavFoot) { stNavFoot.textContent = "Postel Studio · " + metaVersion; }
    setSettingsBusy(settingsSaving);
  }

  // ---- 读：settings.get（连上就跑一次；应答是唯一的真值）----
  // `keepNote`：U11 的写路径（创建/编辑/删除提供商）在成功后会重读一次设置。不带这个开关
  // 的话 `setSettingsNote("")` 会把刚写下的「已创建提供商。」擦掉——用户看到的是"什么都没发生"。
  function loadSettings(options) {
    var keepNote = !!(options && options.keepNote);
    var token = ++settingsToken;
    settingsWritable = false;
    setSettingsBusy(settingsSaving);
    request("settings.get", {}, function (err, data) {
      if (token !== settingsToken) { return; }
      if (err) {
        currentSettings = null;
        setSettingsNote("读取设置失败：" + settingsErrorText(err), "error");
        return;
      }
      currentSettings = data && typeof data === "object" ? data : {};
      settingsWritable = true;
      if (!keepNote) { setSettingsNote(""); }
      renderSettings();
      loadSettingsRepos();
      loadProviders();
      loadMemoryPane();
      loadWorkspacePane();
    });
  }

  // ---- 写：settings.set（一次一个；失败按码报错并回滚成服务端值）----
  function saveSettings(patch, done) {
    if (!settingsWritable || settingsSaving) { return; }
    setSettingsBusy(true);
    setSettingsNote("设置保存中…");
    request("settings.set", patch, function (err, data) {
      if (err) {
        setSettingsBusy(false);
        setSettingsNote("保存失败：" + settingsErrorText(err), "error");
        renderSettings();     // 回滚：控件回到服务端真值
        if (typeof done === "function") { done(false); }
        return;
      }
      currentSettings = data && typeof data === "object" ? data : currentSettings;
      setSettingsBusy(false);
      setSettingsNote("已保存。");
      renderSettings();
      if (typeof done === "function") { done(true); }
    });
  }

  // U11：默认提供商/模型的写入点在 `bindModelPane()` 里（一个下拉即一行设置，
  // 不再有两个自由文本框）。空的提供商串会被内核拒绝，所以「未设置」走的是显式的
  // 空选项 → 只写 `defaultProvider: ""` 当用户主动清空时。
  if (stApproval) {
    stApproval.addEventListener("click", function (ev) {
      var btn = ev.target && ev.target.closest ? ev.target.closest("[data-approval]") : null;
      if (!btn || btn.disabled) { return; }
      saveSettings({ defaultApprovalMode: btn.dataset.approval });
    });
  }

  // ---- 模型面板：`model.list` 有登记就列出来（点一下写入 provider+model）----
  function loadProviders() {
    // U11：`provider.list` 取代了旧的 `model.list` 装饰性列表——它同时带回
    // `protocols`（协议下拉的唯一来源）和每个提供商已登记的模型。
    request("provider.list", {}, function (err, data) {
      renderProviders(err, data);     // 失败分支由 renderProviders 说真话（D6）
    });
  }

  // ---- 仓库面板：repo.list 给个数，每个仓库一行评审策略（repo.get 拿当前值）----
  function renderRepoPolicies(repos) {
    if (!stRepoPolicies) { return; }
    stRepoPolicies.textContent = "";
    if (!repos.length) {
      if (stRepoEmpty) { stRepoPolicies.appendChild(stRepoEmpty); stRepoEmpty.hidden = false; }
      return;
    }
    var shown = repos.slice(0, REPO_POLICY_MAX);
    for (var i = 0; i < shown.length; i++) {
      var repo = shown[i];
      var row = document.createElement("div");
      row.className = "st-row";
      row.dataset.stRepoRow = String(repo.repoId || "");
      var lab = document.createElement("div");
      lab.className = "st-lab";
      lab.textContent = String(repo.name || "（未命名仓库）");
      var sub = document.createElement("div");
      sub.className = "st-sub";
      sub.textContent = "评审策略（每仓库一份）";
      lab.appendChild(sub);
      row.appendChild(lab);
      var seg = document.createElement("div");
      seg.className = "st-seg";
      seg.setAttribute("role", "group");
      seg.setAttribute("aria-label", "评审策略");
      var policies = ["manual", "assisted", "auto"];
      for (var k = 0; k < policies.length; k++) {
        var btn = document.createElement("button");
        btn.type = "button";
        btn.textContent = policies[k];
        btn.dataset.repoPolicy = policies[k];
        btn.dataset.wired = "repo.update";
        (function (repoId, policy) {
          btn.addEventListener("click", function () { saveRepoPolicy(repoId, policy); });
        }(String(repo.repoId || ""), policies[k]));
        seg.appendChild(btn);
      }
      row.appendChild(seg);
      stRepoPolicies.appendChild(row);
      loadRepoPolicy(String(repo.repoId || ""), seg);
    }
    if (repos.length > shown.length) {
      var more = document.createElement("div");
      more.className = "st-empty";
      more.textContent = "只显示前 " + REPO_POLICY_MAX + " 个仓库（共 " + repos.length + " 个）。";
      stRepoPolicies.appendChild(more);
    }
    setSettingsBusy(settingsSaving);
  }

  function loadRepoPolicy(repoId, seg) {
    if (!repoId) { return; }
    request("repo.get", { repoId: repoId }, function (err, data) {
      if (err || !data) { return; }
      var current = String(data.reviewPolicy || "");
      var buttons = seg.querySelectorAll("[data-repo-policy]");
      for (var i = 0; i < buttons.length; i++) {
        buttons[i].classList.toggle("on", buttons[i].dataset.repoPolicy === current);
      }
    });
  }

  function saveRepoPolicy(repoId, policy) {
    if (!repoId || !settingsWritable || settingsSaving) { return; }
    setSettingsBusy(true);
    setSettingsNote("保存中…");
    request("repo.update", { repoId: repoId, reviewPolicy: policy }, function (err, data) {
      if (err) {
        setSettingsBusy(false);
        setSettingsNote("保存失败：" + settingsErrorText(err), "error");
        return;
      }
      setSettingsBusy(false);
      setSettingsNote("已保存。");
      var row = stRepoPolicies
        ? stRepoPolicies.querySelector('[data-st-repo-row="' + repoId + '"]') : null;
      if (row && data) {
        var buttons = row.querySelectorAll("[data-repo-policy]");
        for (var i = 0; i < buttons.length; i++) {
          buttons[i].classList.toggle("on",
            buttons[i].dataset.repoPolicy === String(data.reviewPolicy || policy));
        }
      }
    });
  }

  function loadSettingsRepos() {
    request("repo.list", {}, function (err, data) {
      if (err) {
        if (stRepoCount) { stRepoCount.textContent = "读取失败"; }
        return;
      }
      var repos = Array.isArray(data) ? data : [];
      if (stRepoCount) { stRepoCount.textContent = repos.length + " 个"; }
      renderRepoPolicies(repos);
      loadWorktreeCount(repos);
    });
  }

  // ---- 记忆面板：charter（读） + 注入预算（memory.context.preview）----
  function loadMemoryPane() {
    if (stCharterText) { stCharterText.hidden = true; stCharterText.textContent = ""; }
    charterLoadedFor = null;
    memoryBotId = null;
    // 左栏选中的 Bot 优先；否则取名册第一个 —— 都是真数据，没有就诚实说"还没有 Bot"。
    var candidate = null;
    if (selection && selection.kind === "bot") {
      for (var i = 0; i < railBots.length; i++) {
        if (String(railBots[i].botId) === String(selection.id)) { candidate = railBots[i]; break; }
      }
    }
    if (!candidate && railBots.length) { candidate = railBots[0]; }
    if (!candidate) {
      if (stMemorySub) {
        stMemorySub.textContent =
          "还没有 Bot。新建一个 Bot 之后，这里显示它的 charter 与注入预算。";
      }
      if (stBudget) { stBudget.textContent = "— / 64 KiB"; }
      if (stCharterOpen) { stCharterOpen.disabled = true; }
      return;
    }
    memoryBotId = String(candidate.botId || "");
    var botName = String(candidate.name || "");
    if (stMemorySub) {
      stMemorySub.textContent = "所有 Bot 读取并更新自己的 charter；当前显示 " +
        botName + " 的那一份。";
    }
    if (stCharterOpen) { stCharterOpen.disabled = !settingsWritable; }
    request("memory.context.preview", { botId: memoryBotId }, function (err, data) {
      if (err || !data) {
        // 预览失败不影响 charter 的打开；预算宁可显示 "—" 也不编一个数
        if (stBudget) { stBudget.textContent = "— / 64 KiB"; }
        return;
      }
      if (stBudget) {
        var total = Number(data.totalBytes || 0);
        stBudget.textContent = (total / 1024).toFixed(1) + " / 64 KiB";
      }
    });
  }

  function openCharter() {
    if (!memoryBotId || !stCharterText) { return; }
    if (charterLoadedFor === memoryBotId) { stCharterText.hidden = !stCharterText.hidden; return; }
    request("memory.charter.get", { botId: memoryBotId }, function (err, data) {
      if (err) {
        setSettingsNote("打开 charter 失败：" + settingsErrorText(err), "error");
        return;
      }
      // charter 是用户可编辑文本 = **不可信**：只进 textContent（全页零 HTML 注入纪律）。
      stCharterText.textContent = data && typeof data.content === "string" ? data.content : "";
      stCharterText.hidden = false;
      charterLoadedFor = memoryBotId;
    });
  }

  if (stCharterOpen) { stCharterOpen.addEventListener("click", openCharter); }

  // ---- 工作区面板：状态根是内核渲染时注入的绝对路径；工作区个数来自 worktree.list ----
  function loadWorkspacePane() {
    loadWorktreeCount(railRepos);
  }

  function loadWorktreeCount(repos) {
    if (!stWorktreeCount) { return; }
    var list = Array.isArray(repos) ? repos : [];
    if (!list.length) { stWorktreeCount.textContent = "0 个"; return; }
    var total = 0;
    var pending = list.length;
    for (var i = 0; i < list.length; i++) {
      (function (repoId) {
        request("worktree.list", { repoId: repoId }, function (err, data) {
          pending -= 1;
          if (!err) { total += Array.isArray(data) ? data.length : 0; }
          if (pending === 0) { stWorktreeCount.textContent = total + " 个"; }
        });
      }(String(list[i].repoId || "")));
    }
  }

  // ---- 导航（U07-S03/S04）：切 `.st-pane.on`，标题/说明取 data-title / data-desc ----
  function showSettingsPane(name) {
    var items = stNav ? stNav.querySelectorAll(".st-nav-item") : [];
    var panes = document.querySelectorAll("#settings-modal .st-pane");
    var target = null;
    for (var i = 0; i < items.length; i++) {
      var on = items[i].dataset.st === name;
      items[i].classList.toggle("on", on);
      items[i].setAttribute("aria-current", on ? "true" : "false");
      if (on) { target = items[i]; }
    }
    for (var k = 0; k < panes.length; k++) {
      panes[k].classList.toggle("on", panes[k].dataset.stpane === name);
    }
    if (target) {
      stTitle.textContent = target.dataset.title || "";
      stDesc.textContent = target.dataset.desc || "";
    }
    // 记忆 / 工作区 / 仓库每次进入都重取（内核事实会变；charter 只重取"换了一个 Bot"的情形）
    if (name === "memory") { loadMemoryPane(); }
    if (name === "workspace") { loadWorkspacePane(); }
    if (name === "repo") { loadSettingsRepos(); }
    // U11：提供商列表每次进面板都重取（用户在别处改过配置、或刚删完一个都不该看旧值）。
    if (name === "model") { loadProviders(); }
  }

  if (stNav) {
    stNav.addEventListener("click", function (ev) {
      var item = ev.target && ev.target.closest ? ev.target.closest(".st-nav-item") : null;
      if (!item) { return; }
      showSettingsPane(String(item.dataset.st || "general"));
    });
  }

  // ---- 开关（U07-S01/S20）：遮罩 / ✕ / Escape 三条关闭路径，焦点回入口 ----
  function openSettings() {
    if (!settingsModal || !settingsModal.hidden) { return; }
    openDialog(settingsModal, null);
    if (openSettingsBtn) { openSettingsBtn.setAttribute("aria-expanded", "true"); }
    setSettingsNote("");
    showSettingsPane("general");
    loadSettings();
    var first = stNav ? stNav.querySelector(".st-nav-item.on") : null;
    setTimeout(function () {
      if (!settingsModal || settingsModal.hidden) { return; }
      if (first) { first.focus(); }
    }, 30);
  }

  function closeSettings(restoreFocus) {
    if (!settingsModal || settingsModal.hidden) { return; }
    if (openSettingsBtn) { openSettingsBtn.setAttribute("aria-expanded", "false"); }
    closeDialog(settingsModal, restoreFocus !== false);
  }

  if (openSettingsBtn) { openSettingsBtn.addEventListener("click", openSettings); }
  document.addEventListener("click", function (ev) {
    var target = ev.target;
    var closer = target && target.closest ? target.closest("[data-close-settings]") : null;
    if (closer) { closeSettings(true); }
  });
  // Escape / Tab 陷阱只作用于**开着的**设置面板（原型把 Escape 接在 document 上，那会顺手
  // 关掉别的弹窗；这里加一层"面板开着才管"的守卫）。禁用控件不在陷阱的可聚焦集合里，
  // 所以键盘用户 Tab 不过它们（U07-S18 的浏览器断言按这个数）。
  document.addEventListener("keydown", function (ev) {
    if (!settingsModal || settingsModal.hidden || settingsModal.classList.contains("closing")) {
      return;
    }
    // U11：设置面板之上还开着「添加/编辑提供商」弹窗时，Escape 与 Tab **归它**。
    // 两个 handler 都挂在 document 上，这里不拦就会一按 Escape 把底下的设置面板关掉、
    // 把正在编辑的表单留在屏幕上（`openDialogElement()` 也不能直接用：它跳过 `.closing`
    // 的节点，而通用 handler 刚把那个类加上，于是这一层守卫会在退场动画里失效）。
    if (ev.defaultPrevented) { return; }
    var above = document.getElementById("provider-modal");
    if (above && !above.hidden) { return; }
    if (ev.key === "Escape") {
      ev.preventDefault();
      closeSettings(true);
      return;
    }
    if (ev.key !== "Tab") { return; }
    var panel = settingsModal.querySelector(".st-panel");
    if (!panel) { return; }
    // 只算**可见**的可聚焦节点：非活动面板是 display:none，它们的控件虽然不在 Tab 序里，
    // 却仍能被 querySelectorAll 选中——不放掉这一层，`last` 会落在一个看不见的按钮上，
    // 夹取就永远不触发，焦点反而从面板里溜出去（浏览器验收 B7 当场抓到的）。
    var all = panel.querySelectorAll(
      'button:not([disabled]), input:not([disabled]), select:not([disabled]),'
      + ' textarea:not([disabled]), [tabindex="0"]');
    var nodes = [];
    for (var n = 0; n < all.length; n++) {
      if (all[n].getClientRects().length > 0) { nodes.push(all[n]); }
    }
    if (!nodes.length) { return; }
    var first = nodes[0];
    var last = nodes[nodes.length - 1];
    if (ev.shiftKey && document.activeElement === first) { ev.preventDefault(); last.focus(); }
    else if (!ev.shiftKey && document.activeElement === last) {
      ev.preventDefault();
      first.focus();
    }
  });

// =========================================================================
  // U11 · 模型面板（issue #124；规格 docs/design/issues/U11-model-panel.md）
  //
  // 参考图 = docs/design/prototype/dsh-model-reference/ 的四张 DSH 截图（结构与交互，
  // 不是像素）。四条纪律，每条都有锁：
  //   1. **协议下拉只有一份来源**（D2）：`provider.list` 的 `protocols`。页面里没有第二份
  //      清单；`protocols` 空 → 一行错误 + 提交禁用，**不兜默认值**。
  //   2. **密钥只写出站**（D3）：它只作为请求 params 的键出现，页面从不从帧里读回来
  //      （帧里也没有）。编辑时那一格恒空，旁边写「留空表示不修改」；空就不发这个键。
  //   3. **探测三种结果分开渲染**（S10/S11）：有模型 / 成功但零模型 / 失败。失败时写错误码
  //      与映射原因，**绝不**渲染成空列表 —— 空列表是"端点正常但没模型"，是另一种事实。
  //   4. **状态点来自保险库**：`configured` / `keyState`，不是"这行有个字符串"。
  // =========================================================================
  var PROVIDER_ID_RE = /^[a-z][a-z0-9._-]{0,46}$/;   // 与 D08 的 domain 校验同一条规则
  // 三态是**三件不同的事**，对应三个不同的用户动作（D08 定）：已配置 / 去填一把 / 重填一次。
  // 把它们并成一个灰点，用户就不知道该做什么。
  var KEY_STATE_TEXT = {
    ok: "已配置",
    missing: "未填密钥",
    unreadable: "密钥读不出来（重新填一次）"
  };
  // 探测失败的原因**按探测这个语境**说，不复用 07 §1.3 的总表：`ADAPTER_UNAVAILABLE` 在跑的那
  // 条路上是「内核找不到 Git 或 Agent 命令」，在这里是「端点连不上 / 没有 /models」——同一个码
  // 在两处说同一句话就是在骗人。表外的码仍回落到总表（不认识的码不编原因）。
  var PROBE_ERROR_TEXT = {
    PROVIDER_AUTH: "端点拒绝了这把密钥（401/403），或者内核读不到已存的密钥",
    ADAPTER_UNAVAILABLE: "连不上这个端点，或它没有 /models（检查 API 地址与协议）",
    ADAPTER_TIMEOUT: "端点 10 秒内没有回应",
    NOT_SUPPORTED: "这种协议不支持探测模型列表",
    INVALID_PARAMS: "缺少 providerId，或缺少 baseUrl + apiKey"
  };
  // 协议 id → 人话。**这只是标签**，不是可选项清单：选项只来自 `provider.list.protocols`
  //（表外的 id 原样显示，绝不因为"没登记过标签"就把它藏起来）。
  var PROTOCOL_LABEL = { openai_chat: "OpenAI Chat Completions" };
  // 参考图 02 的「第三方模型提供商」在本产品里没有厂商目录（规格 §2 D1）：这份表只是把
  // 显示名称与 API 地址**填进表单**，不产生任何内核语义，也不声称这些端点一定连得通。
  var PROVIDER_PRESETS = [
    { id: "deepseek", name: "DeepSeek", baseUrl: "https://api.deepseek.com/v1",
      model: "deepseek-chat" },
    { id: "openai", name: "OpenAI", baseUrl: "https://api.openai.com/v1", model: "gpt-4o" },
    { id: "ollama", name: "本地 Ollama", baseUrl: "http://127.0.0.1:11434/v1",
      model: "llama3.1" },
    { id: "lm-studio", name: "本地 LM Studio", baseUrl: "http://127.0.0.1:1234/v1",
      model: "local-model" }
  ];
  // D08 的缺省档位（`off` → 关闭思考）。已登记的模型自带 `reasoning` 数组时以模型为准。
  var REASONING_LEVELS = [
    { level: "off", apiValue: "关闭思考" },
    { level: "low", apiValue: "low" },
    { level: "medium", apiValue: "medium" },
    { level: "high", apiValue: "high" }
  ];

  var providerModal = document.getElementById("provider-modal");
  var pvTitle = document.getElementById("pv-title");
  var pvTabs = document.getElementById("pv-tabs");
  var pvPanePreset = document.getElementById("pv-pane-preset");
  var pvPaneCustom = document.getElementById("pv-pane-custom");
  var pvPresets = document.getElementById("pv-presets");
  var pvId = document.getElementById("pv-id");
  var pvIdHint = document.getElementById("pv-id-hint");
  var pvName = document.getElementById("pv-name");
  var pvProtocol = document.getElementById("pv-protocol");
  var pvProtocolHint = document.getElementById("pv-protocol-hint");
  var pvBase = document.getElementById("pv-base");
  var pvKey = document.getElementById("pv-key");
  var pvKeyHint = document.getElementById("pv-key-hint");
  var pvProbe = document.getElementById("pv-probe");
  var pvProbeOut = document.getElementById("pv-probe-out");
  var pvModelsEl = document.getElementById("pv-models");
  var pvAddModel = document.getElementById("pv-add-model");
  var pvError = document.getElementById("pv-error");
  var pvSave = document.getElementById("pv-save");

  var providerRows = [];          // provider.list 的 providers
  var providerProtocols = [];     // provider.list 的 protocols —— 协议下拉的唯一来源
  var providerModelFlat = [];     // 默认模型下拉的下标表（value 用下标，不拼字符串）
  var providerFramesUsable = false;
  var reasoningAvailable = false;
  var pvEditing = "";             // "" = 新建；否则 providerId
  // [{orig, modelId, displayName, ctx, maxOut, types, reasoning, open}]
  var pvModels = [];
  var pvBusy = false;
  var pvConfirmId = "";           // 正在等确认删除的 providerId

  function providerById(id) {
    for (var i = 0; i < providerRows.length; i++) {
      if (String(providerRows[i].providerId) === String(id)) { return providerRows[i]; }
    }
    return null;
  }

  function providerModelCount(p) {
    if (typeof p.modelCount === "number") { return p.modelCount; }
    return Array.isArray(p.models) ? p.models.length : 0;
  }

  // 状态点只有三个来源值；`keyState` 缺席时用 `configured` 兜（半份载荷），但**绝不**用
  // "这行有个字符串"来判 —— 那正是把密钥读回页面。
  function keyStateOf(p) {
    var state = p && typeof p.keyState === "string" ? p.keyState : "";
    if (state === "ok" || state === "missing" || state === "unreadable") { return state; }
    return p && p.configured === true ? "ok" : "missing";
  }

  function pvText(tag, className, text) {
    var node = document.createElement(tag);
    if (className) { node.className = className; }
    if (text !== undefined) { node.textContent = String(text); }
    return node;
  }

  function pvButton(className, text, attr, value) {
    var node = pvText("button", className, text);
    node.type = "button";
    node.dataset.wired = "provider";
    if (attr) { node.dataset[attr] = String(value); }
    return node;
  }

  // ---- 列表（参考图 01）----
  function renderProviders(err, data) {
    if (!stProviders) { return; }
    stProviders.textContent = "";
    if (err) {
      providerFramesUsable = false;
      providerRows = [];
      providerProtocols = [];
      var box = pvText("div", "st-empty");
      box.dataset.state = "unavailable";
      // 不把"读失败"说成"没有"，也不挂 M5：M5 是"这个阶段不做"，这里可能是"这个内核没有"。
      box.textContent = String(err) === "UNKNOWN_METHOD"
        ? "这个内核还没有 provider 表（D08）：provider.list 报 UNKNOWN_METHOD。"
        : "读取模型提供商失败：" + settingsErrorText(err);
      stProviders.appendChild(box);
      if (stProviderAdd) {
        stProviderAdd.title = "这个内核还没有 provider 表：provider.list 报 " + String(err);
      }
      renderDefaultModelSelect();
      setSettingsBusy(settingsSaving);
      return;
    }
    providerFramesUsable = true;
    if (stProviderAdd) { stProviderAdd.title = "添加一个模型提供商"; }
    providerRows = data && Array.isArray(data.providers) ? data.providers : [];
    // protocols 缺席 = 页面拿不到可用协议 → 空数组 → 弹窗里那一行变错误（D2），不兜默认值。
    providerProtocols = data && Array.isArray(data.protocols) ? data.protocols.slice() : [];
    if (!providerRows.length) {
      var empty = pvText("div", "st-empty", "还没有模型提供商。点下面的虚线按钮添加一个。");
      empty.dataset.state = "empty";
      stProviders.appendChild(empty);
    } else {
      for (var i = 0; i < providerRows.length; i++) {
        stProviders.appendChild(providerRow(providerRows[i]));
        if (pvConfirmId && String(providerRows[i].providerId) === pvConfirmId) {
          stProviders.appendChild(providerConfirmRow(providerRows[i]));
        }
      }
    }
    renderDefaultModelSelect();
    setSettingsBusy(settingsSaving);
  }

  function providerRow(p) {
    var row = pvText("div", "st-prov-row");
    row.dataset.providerId = String(p.providerId || "");
    row.appendChild(pvText("span", "st-prov-name", p.displayName || p.providerId || ""));
    var state = keyStateOf(p);
    var dot = pvText("span", "st-dot");
    dot.dataset.key = state;
    dot.setAttribute("role", "img");
    dot.setAttribute("aria-label", KEY_STATE_TEXT[state]);
    dot.title = KEY_STATE_TEXT[state];
    row.appendChild(dot);
    if (p.isCustom) { row.appendChild(pvText("span", "st-tag", "自定义")); }
    if (p.isDefault) {
      var dflt = pvText("span", "st-tag ok", "默认");
      dflt.dataset.default = "1";
      row.appendChild(dflt);
    }
    if (state !== "ok") {
      // 非 ok 时把话说出来（参考图只有一个点，但点说不出"请重输密钥"）。
      row.appendChild(pvText("span", "st-tag", KEY_STATE_TEXT[state]));
    }
    row.appendChild(pvText("span", "st-prov-spacer"));
    row.appendChild(pvText("span", "st-prov-meta",
      providerModelCount(p) + " 个模型 · " + String(p.protocol || "")));
    row.appendChild(pvButton("st-linkbtn", "编辑", "provEdit", p.providerId));
    row.appendChild(pvButton("st-linkbtn danger", "删除", "provDel", p.providerId));
    return row;
  }

  function providerConfirmRow(p) {
    var box = pvText("div", "st-confirm");
    box.dataset.confirmFor = String(p.providerId || "");
    var count = providerModelCount(p);
    var text = "删除「" + String(p.displayName || p.providerId || "") + "」？它的 "
      + count + " 个模型和保险库里的密钥会一起删除。"
      + (p.isDefault ? "这是当前的默认提供商，默认模型会回退到未设置。" : "");
    box.appendChild(pvText("span", "", text));
    box.appendChild(pvText("span", "spacer"));
    box.appendChild(pvButton("st-btn danger", "确认删除", "provDelYes", p.providerId));
    box.appendChild(pvButton("st-btn ghost", "取消", "provDelNo", p.providerId));
    return box;
  }

  // ---- 默认模型 / 推理档位（U11-S18；写的是 U07 已接的 settings.set）----
  function renderDefaultModelSelect() {
    if (!stDefaultModel) { return; }
    var settings = currentSettings || {};
    var wantProvider = String(settings.defaultProvider || "");
    var wantModel = String(settings.defaultModel || "");
    providerModelFlat = [];
    stDefaultModel.textContent = "";
    var none = pvText("option", "", "未设置");
    none.value = "";
    stDefaultModel.appendChild(none);
    for (var i = 0; i < providerRows.length; i++) {
      var p = providerRows[i];
      var models = Array.isArray(p.models) ? p.models : [];
      for (var k = 0; k < models.length; k++) {
        var m = models[k];
        var entry = {
          providerId: String(p.providerId || ""),
          modelId: String(m.modelId || ""),
          displayName: String(m.displayName || m.modelId || ""),
          reasoning: Array.isArray(m.reasoning) ? m.reasoning : null
        };
        var idx = providerModelFlat.length;
        providerModelFlat.push(entry);
        var opt = pvText("option", "", entry.displayName !== entry.modelId
          ? entry.displayName + " · " + entry.modelId : entry.modelId);
        opt.value = String(idx);
        stDefaultModel.appendChild(opt);
      }
    }
    var matched = null;
    for (var j = 0; j < providerModelFlat.length; j++) {
      if (providerModelFlat[j].providerId === wantProvider
          && providerModelFlat[j].modelId === wantModel) { matched = j; break; }
    }
    stDefaultModel.value = matched === null ? "" : String(matched);
    if (stDefaultSub) {
      if (wantProvider && matched === null) {
        // 配置指向一个**不在这里**的模型：说出来，不静默改成别的。
        stDefaultSub.textContent = "设置里写着 " + wantProvider + " / " + wantModel
          + "，但它不在已登记的模型里。选一个或重新登记。";
      } else if (wantProvider) {
        stDefaultSub.textContent = "新的一跑使用这个模型（改完立刻对新的一跑生效）。";
      } else {
        stDefaultSub.textContent = "还没选默认模型：选一个之后新的跑才有模型可用。";
      }
    }
    renderDefaultReasoningSelect(matched === null ? null : providerModelFlat[matched]);
  }

  function renderDefaultReasoningSelect(entry) {
    if (!stDefaultReasoning) { return; }
    var levels = entry && Array.isArray(entry.reasoning) ? entry.reasoning : null;
    var current = (currentSettings || {}).defaultReasoning;
    stDefaultReasoning.textContent = "";
    reasoningAvailable = !!(levels && levels.length);
    if (!reasoningAvailable) {
      var off = pvText("option", "", entry ? "该模型没有登记推理档位" : "先选默认模型");
      off.value = "";
      stDefaultReasoning.appendChild(off);
      stDefaultReasoning.disabled = true;
      if (stReasoningSub) {
        stReasoningSub.textContent = entry
          ? "这个模型的弹窗里没有打开「推理等级」，所以没有可选的档位。"
          : "选了默认模型之后，这里会列出它登记的档位。";
      }
      return;
    }
    var blank = pvText("option", "", "不指定（用模型缺省）");
    blank.value = "";
    stDefaultReasoning.appendChild(blank);
    var known = false;
    for (var i = 0; i < levels.length; i++) {
      var level = String(levels[i].level || "");
      var opt = pvText("option", "", level + " → " + String(levels[i].apiValue || ""));
      opt.value = level;
      stDefaultReasoning.appendChild(opt);
      if (level === String(current || "")) { known = true; }
    }
    stDefaultReasoning.value = known ? String(current) : "";
    stDefaultReasoning.disabled = !settingsWritable;
    if (stReasoningSub) {
      stReasoningSub.textContent = known
        ? "这一档会被翻成请求里的推理强度参数。"
        : "选一档就写进设置；不选则用模型自己的缺省。";
    }
  }

  function renderModelPane() {
    // 设置真值一到就重画（默认模型的可选项依赖 provider.list，见 renderDefaultModelSelect）
    renderDefaultModelSelect();
  }

  // ---- 添加 / 编辑弹窗（参考图 02 · 03 · 04）----
  function pvSay(tone, text) {
    if (!pvProbeOut) { return; }
    pvProbeOut.textContent = String(text || "");
    pvProbeOut.dataset.tone = String(tone || "");
    pvProbeOut.hidden = !text;
  }

  function showPvTab(name) {
    var want = name === "custom" ? "custom" : "preset";
    if (pvTabs) {
      var tabs = pvTabs.querySelectorAll("[data-pvtab]");
      for (var i = 0; i < tabs.length; i++) {
        var on = tabs[i].dataset.pvtab === want;
        tabs[i].classList.toggle("on", on);
        tabs[i].setAttribute("aria-selected", on ? "true" : "false");
      }
    }
    if (pvPanePreset) { pvPanePreset.hidden = want !== "preset"; }
    if (pvPaneCustom) { pvPaneCustom.hidden = want !== "custom"; }
  }

  function renderProtocolOptions(selected) {
    if (!pvProtocol) { return; }
    pvProtocol.textContent = "";
    if (!providerProtocols.length) {
      var none = pvText("option", "", "（内核没有报告任何可用协议）");
      none.value = "";
      pvProtocol.appendChild(none);
      pvProtocol.disabled = true;
      if (pvProtocolHint) {
        pvProtocolHint.textContent =
          "内核没有报告任何可用协议：创建会被拒绝，所以提交按钮是禁用的。";
      }
      if (pvSave) { pvSave.disabled = true; }
      return;
    }
    if (pvSave) { pvSave.disabled = false; }
    for (var i = 0; i < providerProtocols.length; i++) {
      var id = String(providerProtocols[i]);
      var opt = pvText("option", "", PROTOCOL_LABEL[id] || id);
      opt.value = id;
      pvProtocol.appendChild(opt);
    }
    if (selected && providerProtocols.indexOf(String(selected)) >= 0) {
      pvProtocol.value = String(selected);
    } else {
      pvProtocol.value = String(providerProtocols[0]);
    }
    // 只有一项时仍渲染 select（未来多一项不用改页面），但它是真 disabled。
    pvProtocol.disabled = providerProtocols.length === 1;
    if (pvProtocolHint) {
      pvProtocolHint.textContent = providerProtocols.length === 1
        ? "运行时目前只支持这一种协议，所以这里不可选。"
        : "只列出运行时真正能说的协议。";
    }
  }

  function renderPresets() {
    if (!pvPresets) { return; }
    pvPresets.textContent = "";
    for (var i = 0; i < PROVIDER_PRESETS.length; i++) {
      var preset = PROVIDER_PRESETS[i];
      var btn = pvText("button", "pv-preset");
      btn.type = "button";
      btn.dataset.wired = "provider";
      btn.dataset.preset = preset.id;
      btn.appendChild(pvText("span", "nm", preset.name));
      btn.appendChild(pvText("span", "url", preset.baseUrl));
      pvPresets.appendChild(btn);
    }
  }

  function pvLevelsFor(model) {
    if (model && Array.isArray(model.reasoning) && model.reasoning.length) {
      return model.reasoning.map(function (row) {
        return { level: String(row.level || ""), apiValue: String(row.apiValue || "") };
      });
    }
    return REASONING_LEVELS.map(function (row) {
      return { level: row.level, apiValue: row.apiValue };
    });
  }

  function pvModelFromFrame(m) {
    var types = Array.isArray(m.inputTypes) ? m.inputTypes.map(String) : ["text"];
    var reasoning = null;
    if (Array.isArray(m.reasoning) && m.reasoning.length) {
      reasoning = m.reasoning.map(function (row) {
        return { level: String(row.level || ""), apiValue: String(row.apiValue || "") };
      });
    }
    return {
      orig: String(m.modelId || ""),
      modelId: String(m.modelId || ""),
      displayName: String(m.displayName || ""),
      ctx: m.contextWindow === null || m.contextWindow === undefined ? "" : String(m.contextWindow),
      maxOut: m.maxOutputTokens === null || m.maxOutputTokens === undefined
        ? "" : String(m.maxOutputTokens),
      types: types,
      reasoning: reasoning,
      open: false
    };
  }

  function renderPvModels() {
    if (!pvModelsEl) { return; }
    pvModelsEl.textContent = "";
    if (!pvModels.length) {
      pvModelsEl.appendChild(pvText("div", "st-empty",
        "还没有模型。用「＋ 添加模型」或「获取可用模型」。"));
      return;
    }
    for (var i = 0; i < pvModels.length; i++) {
      pvModelsEl.appendChild(pvModelNode(pvModels[i], i));
    }
  }

  function pvField(i, field, className, placeholder, label) {
    var input = pvText("input", "grp-inp " + className);
    input.type = "text";
    input.dataset.mrow = String(i);
    input.dataset.mfield = field;
    input.spellcheck = false;
    input.autocomplete = "off";
    input.setAttribute("aria-label", label);
    if (placeholder) { input.placeholder = placeholder; }
    input.value = pvModels[i][field] === undefined ? "" : String(pvModels[i][field]);
    input.dataset.wired = "provider";
    return input;
  }

  function pvModelNode(m, i) {
    var box = pvText("div", "pv-mrow");
    box.dataset.mrow = String(i);
    var head = pvText("div", "pv-mhead");
    head.appendChild(pvField(i, "modelId", "pv-mid", "模型 ID", "模型 ID"));
    head.appendChild(pvField(i, "displayName", "pv-mname", "显示名称", "模型显示名称"));
    var chev = pvButton("st-linkbtn", m.open ? "⌃" : "⌄", "mchev", i);
    chev.setAttribute("aria-expanded", m.open ? "true" : "false");
    chev.setAttribute("aria-label", m.open ? "收起模型能力" : "展开模型能力");
    head.appendChild(chev);
    var del = pvButton("st-linkbtn danger", "删除", "mdel", i);
    del.setAttribute("aria-label", "删除这个模型");
    head.appendChild(del);
    box.appendChild(head);
    var panel = pvText("div", "pv-mpanel");
    panel.hidden = !m.open;
    var grid = pvText("div", "pv-grid");
    var ctxF = pvText("div", "pv-f");
    ctxF.appendChild(pvText("label", "grp-l", "上下文窗口"));
    ctxF.appendChild(pvField(i, "ctx", "", "如 1000000", "上下文窗口（token 数）"));
    grid.appendChild(ctxF);
    var maxF = pvText("div", "pv-f");
    maxF.appendChild(pvText("label", "grp-l", "最大输出 token 数"));
    maxF.appendChild(pvField(i, "maxOut", "", "如 131072", "最大输出 token 数"));
    grid.appendChild(maxF);
    panel.appendChild(grid);
    panel.appendChild(pvText("div", "grp-l", "输入类型"));
    var checks = pvText("div", "");
    for (var k = 0; k < 2; k++) {
      var kind = k === 0 ? "text" : "image";
      var wrap = pvText("label", "pv-check");
      var checkbox = pvText("input", "");
      checkbox.type = "checkbox";
      checkbox.dataset.mrow = String(i);
      checkbox.dataset.mfield = "type:" + kind;
      checkbox.dataset.wired = "provider";
      checkbox.checked = m.types.indexOf(kind) >= 0;
      wrap.appendChild(checkbox);
      wrap.appendChild(pvText("span", "", kind === "text" ? "文本" : "图片"));
      checks.appendChild(wrap);
    }
    panel.appendChild(checks);
    var reasonHead = pvText("div", "pv-rlevel-head");
    reasonHead.appendChild(pvText("span", "", "推理等级"));
    var switchWrap = pvText("label", "st-switch");
    var switchInput = pvText("input", "");
    switchInput.type = "checkbox";
    switchInput.dataset.mrow = String(i);
    switchInput.dataset.mfield = "reason";
    switchInput.dataset.wired = "provider";
    switchInput.checked = !!m.reasoning;
    switchInput.setAttribute("aria-label", "推理等级");
    switchWrap.appendChild(switchInput);
    switchWrap.appendChild(pvText("i", ""));
    reasonHead.appendChild(switchWrap);
    reasonHead.appendChild(pvText("span", "spacer"));
    panel.appendChild(reasonHead);
    var levels = pvText("div", "pv-rlevels");
    levels.dataset.rlevels = String(i);
    levels.hidden = !m.reasoning;
    if (m.reasoning) {
      levels.appendChild(pvText("div", "grp-l", "档位 → API 参数值"));
      for (var r = 0; r < m.reasoning.length; r++) {
        levels.appendChild(pvLevelRow(i, r, m.reasoning[r]));
      }
      levels.appendChild(pvButton("rkb-pillbtn", "＋ 添加档位", "addleve", i));
    }
    panel.appendChild(levels);
    box.appendChild(panel);
    return box;
  }

  function pvLevelRow(i, r, row) {
    var wrap = pvText("div", "pv-rrow");
    wrap.dataset.mrow = String(i);
    var select = pvText("select", "st-select");
    select.dataset.mrow = String(i);
    select.dataset.rrow = String(r);
    select.dataset.rfield = "level";
    select.dataset.wired = "provider";
    select.setAttribute("aria-label", "档位");
    var opts = REASONING_LEVELS.map(function (item) { return item.level; });
    // 已存在的自定义档位必须原样保留（否则编辑一次就把用户的数据改成 off）。
    if (opts.indexOf(row.level) < 0) { opts.push(row.level); }
    for (var o = 0; o < opts.length; o++) {
      var opt = pvText("option", "", opts[o]);
      opt.value = opts[o];
      select.appendChild(opt);
    }
    select.value = row.level;
    wrap.appendChild(select);
    var input = pvText("input", "st-input");
    input.type = "text";
    input.dataset.mrow = String(i);
    input.dataset.rrow = String(r);
    input.dataset.rfield = "apiValue";
    input.dataset.wired = "provider";
    input.setAttribute("aria-label", "API 参数值");
    input.placeholder = "API 参数值";
    input.value = row.apiValue;
    wrap.appendChild(input);
    var del = pvButton("st-linkbtn danger", "删除", "rdel", r);
    del.dataset.mrow = String(i);
    del.setAttribute("aria-label", "删除这一档");
    wrap.appendChild(del);
    return wrap;
  }

  function pvResetDialog() {
    pvModels = [];
    pvBusy = false;
    pvSay("", "");
    dialogError(providerModal, "");
    renderPvModels();
    if (pvProbe) { pvProbe.disabled = false; }
  }

  function openProviderDialog(providerId) {
    if (!providerModal) { return; }
    pvEditing = providerId ? String(providerId) : "";
    var p = pvEditing ? providerById(pvEditing) : null;
    pvResetDialog();
    if (pvTitle) { pvTitle.textContent = p ? "编辑模型提供商" : "添加模型提供商"; }
    if (pvSave) { pvSave.textContent = p ? "保存" : "创建提供商"; }
    if (pvId) { pvId.value = p ? String(p.providerId || "") : ""; pvId.disabled = !!p; }
    if (pvName) { pvName.value = p ? String(p.displayName || "") : ""; }
    if (pvBase) { pvBase.value = p ? String(p.baseUrl || "") : ""; }
    // D3：密钥框**恒为空**。编辑时旁边写明留空表示不修改 —— 这一行是"我们读不到它"的
    // 唯一可见证据，不能省。
    if (pvKey) { pvKey.value = ""; }
    if (pvKeyHint) {
      pvKeyHint.textContent = p
        ? "留空表示不修改：内核不会把已存的密钥回显给页面，所以这里永远是空的。"
        : "密钥只在提交时发给内核，由它存进本机保险库；保存后页面再也读不到它。";
    }
    if (pvIdHint) {
      pvIdHint.textContent = p
        ? "Provider ID 不可修改（要换就删了重建）。"
        : "以小写字母开头的标识，唯一标识该提供商，并用于派生凭据名。";
    }
    renderProtocolOptions(p ? String(p.protocol || "") : "");
    renderPresets();
    if (p && Array.isArray(p.models)) { pvModels = p.models.map(pvModelFromFrame); }
    renderPvModels();
    showPvTab(p ? "custom" : "preset");
    openDialog(providerModal, p ? pvName : null);
    setSettingsBusy(settingsSaving);
  }

  function closeProviderDialog() {
    if (!providerModal) { return; }
    closeDialog(providerModal, true);
    pvEditing = "";
    pvModels = [];
    pvSay("", "");
    dialogError(providerModal, "");
    // 密钥框在关窗时**不留值**（连内存里的 DOM 值都不留）。
    if (pvKey) { pvKey.value = ""; }
  }

  // 密钥只以**出站参数键**的身份出现（D3）：页面里没有一处从帧里读它。
  function pvWithKey(params, key) {
    var out = {};
    for (var name in params) {
      if (Object.prototype.hasOwnProperty.call(params, name)) { out[name] = params[name]; }
    }
    out["apiKey"] = key;
    return out;
  }

  function pvNumber(raw) {
    var text = String(raw === undefined || raw === null ? "" : raw).trim();
    if (!text) { return null; }             // 留空 = 未知（null），**不是** 0
    if (!/^[0-9]+$/.test(text)) { return NaN; }
    return Number(text);
  }

  function pvValidate() {
    var id = pvId ? String(pvId.value || "").trim() : "";
    var name = pvName ? String(pvName.value || "").trim() : "";
    var baseUrl = pvBase ? String(pvBase.value || "").trim() : "";
    if (!pvEditing && !PROVIDER_ID_RE.test(id)) {
      return { ok: false,
        message: "Provider ID 要小写字母开头，只含 a-z 0-9 . _ -，最多 47 个字符。" };
    }
    if (!name) { return { ok: false, message: "显示名称不能为空。" }; }
    if (!/^https?:\\/\\/[^ ]+$/i.test(baseUrl)) {
      return { ok: false, message: "API 地址要以 http:// 或 https:// 开头。" };
    }
    if (!providerProtocols.length) {
      return { ok: false, message: "内核没有报告任何可用协议，不能创建提供商。" };
    }
    var key = pvKey ? String(pvKey.value || "").trim() : "";
    if (!pvEditing && !key) { return { ok: false, message: "新建提供商要填 API 密钥。" }; }
    var models = pvPayloadModels();
    var seenIds = {};
    for (var i = 0; i < models.length; i++) {
      var m = models[i];
      if (!m.modelId) {
        return { ok: false, message: "第 " + (i + 1) + " 个模型还没有填模型 ID。" };
      }
      if (seenIds[m.modelId]) {
        return { ok: false, message: "模型 ID「" + m.modelId + "」重复了。" };
      }
      seenIds[m.modelId] = true;
      if (!m.inputTypes.length) {
        return { ok: false, message: "模型「" + m.modelId + "」至少要选一种输入类型。" };
      }
      var ctx = pvNumber(m.contextWindow);
      var maxOut = pvNumber(m.maxOutputTokens);
      if (Number.isNaN(ctx) || (ctx !== null && ctx < 0)) {
        return { ok: false, message: "模型「" + m.modelId + "」的上下文窗口要填非负整数或留空。" };
      }
      if (Number.isNaN(maxOut) || (maxOut !== null && maxOut < 0)) {
        return { ok: false, message: "模型「" + m.modelId + "」的最大输出要填非负整数或留空。" };
      }
      if (m.reasoning) {
        // 打开开关却一档都没有：D08 会收到空数组，那不是一个意思明确的档位表。
        if (!m.reasoning.length) {
          return { ok: false, message: "模型「" + m.modelId
            + "」打开了推理等级，但一档都没有：加一档或关掉开关。" };
        }
        var seen = {};
        for (var r = 0; r < m.reasoning.length; r++) {
          var level = String(m.reasoning[r].level || "").trim();
          if (!level) {
            return { ok: false, message: "模型「" + m.modelId + "」有档位留空。" };
          }
          if (seen[level]) {
            return { ok: false,
              message: "模型「" + m.modelId + "」的档位「" + level + "」重复了。" };
          }
          seen[level] = true;
        }
      }
    }
    return { ok: true, message: "" };
  }

  function pvPayloadModels() {
    var out = [];
    var models = pvModels;
    for (var i = 0; i < models.length; i++) {
      var m = models[i];
      out.push({
        modelId: String(m.modelId || "").trim(),
        displayName: String(m.displayName || "").trim() || String(m.modelId || "").trim(),
        contextWindow: pvNumber(m.ctx),
        maxOutputTokens: pvNumber(m.maxOut),
        inputTypes: m.types.slice(),
        reasoning: m.reasoning
          ? m.reasoning.map(function (row) {
            return {
              level: String(row.level || "").trim(),
              apiValue: String(row.apiValue || "")
            };
          })
          : null
      });
    }
    return out;
  }

  function pvApplyModels(providerId, done) {
    var wanted = pvPayloadModels();
    var wantedIds = {};
    var i;
    for (i = 0; i < wanted.length; i++) { wantedIds[wanted[i].modelId] = wanted[i]; }
    var existing = providerById(providerId);
    var old = existing && Array.isArray(existing.models) ? existing.models : [];
    var queue = [];
    // 删：原来登记过、这次不在表单里了
    for (i = 0; i < old.length; i++) {
      var oldId = String(old[i].modelId || "");
      if (!Object.prototype.hasOwnProperty.call(wantedIds, oldId)) {
        queue.push({
          method: "provider.model.delete",
          params: { providerId: providerId, modelId: oldId },
          modelId: oldId
        });
      }
    }
    // 增 / 改：表单里每一行按"原来有没有这个 id"决定
    for (i = 0; i < wanted.length; i++) {
      var item = wanted[i];
      var created = {
        providerId: providerId, modelId: item.modelId, displayName: item.displayName,
        contextWindow: item.contextWindow, maxOutputTokens: item.maxOutputTokens,
        inputTypes: item.inputTypes
      };
      if (item.reasoning) { created.reasoning = item.reasoning; }
      var wasThere = false;
      for (var k = 0; k < old.length; k++) {
        if (String(old[k].modelId || "") === item.modelId) { wasThere = true; break; }
      }
      queue.push({ method: wasThere ? "provider.model.update" : "provider.model.create",
        params: created, modelId: item.modelId });
    }
    var failures = [];
    var step = 0;
    var next = function () {
      if (step >= queue.length) {
        pvBusy = false;
        if (pvSave) { pvSave.disabled = false; }
        done(failures);
        return;
      }
      var job = queue[step];
      step += 1;
      request(job.method, job.params, function (err) {
        if (err) {
          // 一个模型没存上就**说出来**（哪个、为什么），不假装整批成功。
          failures.push({ modelId: job.modelId, code: String(err) });
        }
        next();
      });
    };
    next();
  }

  function pvSaveClick() {
    if (pvBusy) { return; }
    var check = pvValidate();
    if (!check.ok) { dialogError(providerModal, check.message); return; }
    dialogError(providerModal, "");
    var id = pvId ? String(pvId.value || "").trim() : "";
    var payload = {
      providerId: id,
      displayName: pvName ? String(pvName.value || "").trim() : "",
      protocol: pvProtocol ? String(pvProtocol.value || "") : "",
      baseUrl: pvBase ? String(pvBase.value || "").trim() : ""
    };
    var key = pvKey ? String(pvKey.value || "").trim() : "";
    if (key) { payload = pvWithKey(payload, key); }
    pvBusy = true;
    if (pvSave) { pvSave.disabled = true; }
    var method = pvEditing ? "provider.update" : "provider.create";
    request(method, payload, function (err, data) {
      if (err) {
        pvBusy = false;
        if (pvSave) { pvSave.disabled = false; }
        dialogError(providerModal, settingsErrorText(err) + "（" + String(err) + "）");
        return;
      }
      var providerId = data && data.providerId ? String(data.providerId) : (pvEditing || id);
      pvApplyModels(providerId, function (failures) {
        pvBusy = false;
        if (pvSave) { pvSave.disabled = false; }
        if (failures.length) {
          // 提供商已存、部分模型没存：两件事都告诉用户，不合并成一句"保存失败"。
          var first = failures[0];
          dialogError(providerModal,
            "提供商已保存，但 " + failures.length + " 个模型没存上（第一个："
            + first.modelId + " — " + settingsErrorText(first.code) + "）。");
          refreshProviders();
          return;
        }
        var wasEditing = !!pvEditing;
        closeProviderDialog();
        setSettingsNote(wasEditing ? "已保存提供商。" : "已创建提供商。");
        refreshProviders();
        loadSettings({ keepNote: true });
      });
    });
  }

  function refreshProviders() {
    request("provider.list", {}, function (err, data) { renderProviders(err, data); });
  }

  function pvProbeReason(code) {
    var name = String(code || "");
    if (Object.prototype.hasOwnProperty.call(PROBE_ERROR_TEXT, name)) {
      return PROBE_ERROR_TEXT[name];
    }
    return settingsErrorText(name);
  }

  // ---- 探测（S10 / S11）：三种结果分开说 ----
  function pvProbeFail(code, baseUrl) {
    // 失败就说失败。**绝不**渲染成空列表：空列表是"端点正常但没有模型"，是另一种事实。
    // 原因按探测语境映射（不贴服务端 message，那会把用户输入回显到页面上）。
    pvSay("error", "获取可用模型失败：" + String(code) + " — "
      + pvProbeReason(code) + "。请求的是 "
      + String(baseUrl || "已保存的 API 地址") + "/models");
  }

  function pvProbeSuccess(data) {
    var models = data && Array.isArray(data.models) ? data.models : [];
    var count = data && typeof data.count === "number" ? data.count : models.length;
    if (!count) {
      // 成功但 0 个：端点的事实，不是失败，也不是空白。
      pvSay("ok", "端点正常，但没有返回任何模型（0 个）。仍可以用「＋ 添加模型」手工登记。");
      return;
    }
    pvSay("ok", "获取到 " + count + " 个模型：");
    var list = pvText("div", "pv-probe-list");
    for (var i = 0; i < models.length; i++) {
      var item = pvText("div", "pv-probe-item");
      var modelId = String(models[i].modelId || "");
      var label = String(models[i].displayName || modelId);
      if (models[i].displayName && String(models[i].displayName) !== modelId) {
        label += " · " + modelId;
      }
      item.appendChild(pvText("span", "grow", label));
      var add = pvButton("st-linkbtn", "＋ 添加", "probeadd", modelId);
      for (var k = 0; k < pvModels.length; k++) {
        if (pvModels[k].modelId === modelId) {
          add.disabled = true;
          add.textContent = "已添加";
          break;
        }
      }
      item.appendChild(add);
      list.appendChild(item);
    }
    if (pvProbeOut) { pvProbeOut.appendChild(list); }
  }

  function pvProbeClick() {
    if (pvBusy) { return; }
    var baseUrl = pvBase ? String(pvBase.value || "").trim() : "";
    var key = pvKey ? String(pvKey.value || "").trim() : "";
    var saved = pvEditing ? providerById(pvEditing) : null;
    var params = {};
    var target = baseUrl;
    if (saved) {
      params.providerId = String(saved.providerId);
      if (baseUrl && baseUrl !== String(saved.baseUrl || "")) { params.baseUrl = baseUrl; }
      else { target = String(saved.baseUrl || ""); }
      if (key) { params = pvWithKey(params, key); }
    } else {
      if (!baseUrl) { pvSay("error", "先填 API 地址，再获取可用模型。"); return; }
      if (!key) { pvSay("error", "这个提供商还没保存过，所以要先填 API 密钥才能探测。"); return; }
      params.baseUrl = baseUrl;
      params = pvWithKey(params, key);
    }
    pvBusy = true;
    if (pvProbe) { pvProbe.disabled = true; }
    pvSay("loading", "正在请求 " + String(target || baseUrl) + "/models…");
    request("provider.models.probe", params, function (err, data) {
      pvBusy = false;
      if (pvProbe) { pvProbe.disabled = false; }
      if (err) { pvProbeFail(err, target || baseUrl); return; }
      pvProbeSuccess(data);
    });
  }

  // ---- 删除（S15 / S16）：说清楚删什么、多少个模型、默认会不会回退 ----
  function pvDeleteConfirmed(providerId) {
    var p = providerById(providerId);
    request("provider.delete", { providerId: String(providerId) }, function (err, data) {
      if (err) {
        setSettingsNote("删除失败：" + settingsErrorText(err) + "（" + String(err) + "）", "error");
        return;
      }
      var removedModels = data && typeof data.modelsRemoved === "number"
        ? data.modelsRemoved : (p ? providerModelCount(p) : 0);
      var text = "已删除「" + String(p ? (p.displayName || p.providerId) : providerId)
        + "」，连带 " + removedModels + " 个模型。";
      if (data && data.defaultCleared) {
        text += "它原来是默认提供商，默认模型已回退到未设置。";
      }
      if (data && data.vaultCleared === false) {
        text += "保险库里那条密钥没能清掉（见内核日志）。";
      }
      setSettingsNote(text);
      pvConfirmId = "";
      refreshProviders();
      loadSettings({ keepNote: true });     // 默认值可能变了：settings.get 是唯一真值
    });
  }

  function pvRerenderList() {
    renderProviders(null, { providers: providerRows, protocols: providerProtocols });
  }

  // ---- 绑定 ----
  if (stProviderAdd) {
    stProviderAdd.addEventListener("click", function () {
      if (!providerFramesUsable || stProviderAdd.disabled) { return; }
      openProviderDialog("");
    });
  }
  if (stProviders) {
    stProviders.addEventListener("click", function (ev) {
      var node = ev.target && ev.target.closest ? ev.target.closest("button") : null;
      if (!node || !node.dataset) { return; }
      if (node.dataset.provEdit !== undefined) {
        openProviderDialog(node.dataset.provEdit);
        return;
      }
      if (node.dataset.provDel !== undefined) {
        pvConfirmId = String(node.dataset.provDel);
        pvRerenderList();
        return;
      }
      if (node.dataset.provDelYes !== undefined) {
        pvDeleteConfirmed(node.dataset.provDelYes);
        return;
      }
      if (node.dataset.provDelNo !== undefined) { pvConfirmId = ""; pvRerenderList(); }
    });
  }
  if (stDefaultModel) {
    stDefaultModel.addEventListener("change", function () {
      var raw = String(stDefaultModel.value || "");
      var entry = raw === "" ? null : providerModelFlat[Number(raw)];
      // 默认一变，「默认」徽章要跟着换行——`isDefault` 只在 `provider.list` 的载荷里，
      // 所以保存成功后必须重读一次列表（否则徽章停在上一个提供商上，页面在说谎）。
      if (!entry) {
        // 主动清空：内核接受 null（空字符串会被拒绝，见 domain/protocol.py）。
        saveSettings({ defaultProvider: null, defaultModel: null }, function (ok) {
          if (ok) { refreshProviders(); }
        });
        return;
      }
      saveSettings({ defaultProvider: entry.providerId, defaultModel: entry.modelId },
        function (ok) { if (ok) { refreshProviders(); } });
    });
  }
  if (stDefaultReasoning) {
    stDefaultReasoning.addEventListener("change", function () {
      var level = String(stDefaultReasoning.value || "");
      if (!level) { return; }
      saveSettings({ defaultReasoning: level });
    });
  }
  if (pvTabs) {
    pvTabs.addEventListener("click", function (ev) {
      var node = ev.target && ev.target.closest ? ev.target.closest("[data-pvtab]") : null;
      if (!node) { return; }
      showPvTab(node.dataset.pvtab);
    });
  }
  if (pvPresets) {
    pvPresets.addEventListener("click", function (ev) {
      var node = ev.target && ev.target.closest ? ev.target.closest("[data-preset]") : null;
      if (!node) { return; }
      var id = String(node.dataset.preset || "");
      for (var i = 0; i < PROVIDER_PRESETS.length; i++) {
        if (PROVIDER_PRESETS[i].id !== id) { continue; }
        var preset = PROVIDER_PRESETS[i];
        if (pvId) { pvId.value = preset.id; }
        if (pvName) { pvName.value = preset.name; }
        if (pvBase) { pvBase.value = preset.baseUrl; }
        pvModels = [{
          orig: "", modelId: preset.model, displayName: preset.model, ctx: "", maxOut: "",
          types: ["text"], reasoning: null, open: false
        }];
        renderPvModels();
        showPvTab("custom");
        if (pvId) { pvId.focus(); }
        return;
      }
    });
  }
  if (pvAddModel) {
    pvAddModel.addEventListener("click", function () {
      pvModels.push({
        orig: "", modelId: "", displayName: "", ctx: "", maxOut: "",
        types: ["text"], reasoning: null, open: true
      });
      renderPvModels();
      var inputs = pvModelsEl ? pvModelsEl.querySelectorAll("[data-mfield='modelId']") : [];
      if (inputs.length) { inputs[inputs.length - 1].focus(); }
    });
  }
  if (pvProbe) { pvProbe.addEventListener("click", pvProbeClick); }
  if (pvSave) { pvSave.addEventListener("click", pvSaveClick); }
  if (pvModelsEl) {
    // 每次输入都写回状态；结构性变化（增删/展开）才整块重画。
    pvModelsEl.addEventListener("input", pvModelFieldWrite);
    pvModelsEl.addEventListener("change", function (ev) {
      var node = ev.target;
      if (!node || !node.dataset) { return; }
      if (node.dataset.mfield === "reason") { pvToggleReasoning(node); return; }
      if (node.dataset.mfield === "type:text" || node.dataset.mfield === "type:image") {
        pvToggleType(node);
        return;
      }
      if (node.dataset.rfield === "level") { pvLevelChanged(node); return; }
      pvModelFieldWrite(ev);
    });
    pvModelsEl.addEventListener("click", function (ev) {
      var node = ev.target && ev.target.closest ? ev.target.closest("button") : null;
      if (!node || !node.dataset) { return; }
      var mi = Number(node.dataset.mrow);
      if (node.dataset.mchev !== undefined) {
        var c = Number(node.dataset.mchev);
        if (!isNaN(c) && pvModels[c]) { pvModels[c].open = !pvModels[c].open; renderPvModels(); }
        return;
      }
      if (node.dataset.mdel !== undefined) {
        var d = Number(node.dataset.mdel);
        if (!isNaN(d) && pvModels[d]) { pvModels.splice(d, 1); renderPvModels(); }
        return;
      }
      if (node.dataset.addleve !== undefined) {
        var a = Number(node.dataset.addleve);
        if (!isNaN(a) && pvModels[a]) {
          if (!pvModels[a].reasoning) { pvModels[a].reasoning = pvLevelsFor(pvModels[a]); }
          pvModels[a].reasoning.push({ level: "medium", apiValue: "medium" });
          renderPvModels();
        }
        return;
      }
      if (node.dataset.rdel !== undefined) {
        var rr = Number(node.dataset.rdel);
        if (!isNaN(rr) && !isNaN(mi) && pvModels[mi] && pvModels[mi].reasoning) {
          pvModels[mi].reasoning.splice(rr, 1);
          renderPvModels();
        }
      }
    });
  }
  if (pvProbeOut) {
    pvProbeOut.addEventListener("click", function (ev) {
      var node = ev.target && ev.target.closest ? ev.target.closest("[data-probeadd]") : null;
      if (!node || node.disabled) { return; }
      var modelId = String(node.dataset.probeadd || "");
      if (!modelId) { return; }
      pvModels.push({
        orig: "", modelId: modelId, displayName: modelId, ctx: "", maxOut: "",
        types: ["text"], reasoning: null, open: false
      });
      renderPvModels();
      dialogError(providerModal, "");
    });
  }
  if (providerModal) {
    // 遮罩 / ✕ / 取消 都带 data-close-provider：DIALOG_IDS 负责 closeDialog，这里清表单状态。
    providerModal.addEventListener("click", function (ev) {
      var closer = ev.target && ev.target.closest
        ? ev.target.closest("[data-close-provider]") : null;
      if (closer) { closeProviderDialog(); }
    });
  }

  function pvModelFieldWrite(ev) {
    var node = ev.target;
    if (!node || !node.dataset || node.dataset.mrow === undefined) { return; }
    var i = Number(node.dataset.mrow);
    if (isNaN(i) || !pvModels[i]) { return; }
    if (node.dataset.rrow !== undefined && node.dataset.rfield) {
      var r = Number(node.dataset.rrow);
      if (pvModels[i].reasoning && pvModels[i].reasoning[r]) {
        pvModels[i].reasoning[r][node.dataset.rfield] = String(node.value || "");
      }
      return;
    }
    var field = node.dataset.mfield;
    if (field === "ctx") { pvModels[i].ctx = String(node.value || ""); }
    else if (field === "maxOut") { pvModels[i].maxOut = String(node.value || ""); }
    else if (field === "modelId") { pvModels[i].modelId = String(node.value || ""); }
    else if (field === "displayName") { pvModels[i].displayName = String(node.value || ""); }
  }

  function pvToggleType(node) {
    var i = Number(node.dataset.mrow);
    if (isNaN(i) || !pvModels[i]) { return; }
    var kind = String(node.dataset.mfield).split(":")[1];
    var at = pvModels[i].types.indexOf(kind);
    if (node.checked && at < 0) { pvModels[i].types.push(kind); }
    if (!node.checked && at >= 0) { pvModels[i].types.splice(at, 1); }
    // 两种都没勾 = D08 会拒；客户端先拦（S12），并给一句即时提示。
    if (!pvModels[i].types.length) {
      dialogError(providerModal, "模型「" + (pvModels[i].modelId || "未命名")
        + "」至少要选一种输入类型（文本或图片）。");
    } else {
      dialogError(providerModal, "");
    }
  }

  // 「推理等级」开关：打开时给一份缺省档位（参考图 04 的四档），关掉时整份清空。
  function pvToggleReasoning(node) {
    var i = Number(node.dataset.mrow);
    if (isNaN(i) || !pvModels[i]) { return; }
    pvModels[i].reasoning = node.checked ? pvLevelsFor(pvModels[i]) : null;
    pvModels[i].open = true;
    renderPvModels();
  }

  function pvLevelChanged(node) {
    var i = Number(node.dataset.mrow);
    var r = Number(node.dataset.rrow);
    if (isNaN(i) || isNaN(r) || !pvModels[i] || !pvModels[i].reasoning[r]) { return; }
    var row = pvModels[i].reasoning[r];
    row.level = String(node.value || "");
    // 换档位时只在 API 参数值还空着时补上缺省值（不覆盖用户写的东西）。
    if (!String(row.apiValue || "").trim()) {
      for (var k = 0; k < REASONING_LEVELS.length; k++) {
        if (REASONING_LEVELS[k].level === row.level) {
          row.apiValue = REASONING_LEVELS[k].apiValue;
        }
      }
    }
  }

  // =========================================================================
  // U12 · 模型选择（规格 docs/design/issues/U12-model-picker.md）
  // -------------------------------------------------------------------------
  // **一个 popover，一个入口**：Bot 右栏设置页的两行 `模型 … ›` / `推理等级 … ›`。
  // 用户明确改过口径（规格 §0.1）：模型选择不留在输入条旁边——两处选择只会让「当前模型」
  // 有两个说法。输入条侧一个模型控件都没有（U12-S01 断言这一点）。四条纪律：
  //   1. **数据只走帧**：`provider.list`（有哪些提供商/模型、密钥读不读得出来）+
  //      `settings.get`（当前默认）。选择写 `settings.set {defaultProvider, defaultModel}`
  //      或 `{defaultReasoning}` —— 这就是 D08 D5 的 level 2，不另开一份存储（U12 D1）。
  //   2. **降级说实话**（D3）：没有提供商不是说列表为空；`keyState != ok` 的提供商的模型照列，
  //      但行不可选并写明原因（选它就是默认一条注定 ADAPTER_UNAVAILABLE 的配置）。
  //   3. **写失败/断连不装成功**（Q13）：请求发不出去时 footer 说「内核未连接，设置不可写」，
  //      不关面板、不改标签。
  //   4. **键盘/ARIA 与 U03 的候选面板同一条路**（D4）：combobox + listbox + option，
  //      ↑/↓ 走、Enter 选、Esc 关、焦点回**打开它的那一行**。
  // =========================================================================
  // 参考图（DSH）这里写的是英文 `Default`；本页是中文界面，U11 的「默认」徽标已经用了同一个
  // 词。两个面用**同一个**标记 = 同一个事实只有一个说法（规格 U12 §1.1）。
  var MP_TAG_DEFAULT = "默认";
  var MP_LEVEL_TEXT = { off: "关闭", low: "低", medium: "中", high: "高" };
  var MP_UI = {
    model: "模型",
    reasoning: "推理等级",
    listLabel: "模型",
    levelListLabel: "推理等级",
    unset: "未选择",
    loading: "读取中…",
    unknownSettings: "设置未知",
    providersLoading: "正在读取模型提供商…",
    noProvidersTitle: "还没有模型提供商",
    noProvidersBody: "先去设置里添加一个模型提供商。",
    openSettings: "打开 设置 → 模型",
    footerLink: "管理提供商和模型（设置 → 模型）",
    keyMissing: "密钥缺失",
    keyUnreadable: "密钥不可读",
    rowMissing: "密钥缺失 · 不能运行",
    rowUnreadable: "密钥不可读 · 重新填一次",
    keyFix: "先到 设置 → 模型 里补这个提供商的密钥，它才能运行",
    emptyProvider: "这个提供商还没有模型",
    readFailed: "读取模型提供商失败：",
    offline: "内核未连接，读不到模型提供商",
    retry: "重试",
    saveFailed: "保存失败：",
    saving: "保存中…",
    notWritable: "内核未连接，设置不可写",
    current: "当前：",
    notInList: "（不在已登记的清单里）",
    follow: "跟随 Bot / 环境",
    noMatch: "没有匹配的模型",
    panelTitle: "模型与推理",
    panelSub: "provider.list · settings.get",
    panelNote: "改的是新一跑的默认模型（Bot 自己固定的模型优先）。",
    botPinnedTail: "（Bot 固定）",
    reasoningReset: "默认（不选）",
    reasoningNoMapping: "这个模型没有登记推理档位",
    reasoningNote: "只对新一跑生效。",
    noProvidersShort: "还没有模型提供商",
    readFailedShort: "读取失败",
    panelAdd: "打开 设置 → 模型"
  };
  var mpProviders = null;      // null = 还没读到；[] = 读到了 0 个提供商
  var mpSettings = null;       // settings.get 的最近一次应答（null = 未知）
  var mpError = null;          // provider.list 失败原因（错误码，或 "OFFLINE"）
  var mpLoading = true;        // 首帧就是「读取中…」：还没连上之前没有资格说「未选择」
  var mpToken = 0;
  var mpOpenMode = null;       // null | "model" | "reasoning"
  var mpAnchor = null;         // 打开 popover 的那颗按钮
  var mpActive = -1;           // 当前高亮行（-1 = 没有）
  var mpEntries = [];          // 当前渲染的行（DOM 顺序；disabled 也算）
  var mpBusy = false;
  var mpNote = null;           // footer 的临时说明 {tone, text}
  var mpQuery = "";
  var mpPop = document.getElementById("model-picker");
  var mpSearchRow = document.getElementById("model-picker-searchrow");
  var mpSearch = document.getElementById("model-picker-search");
  var mpList = document.getElementById("model-picker-list");
  var mpFoot = document.getElementById("model-picker-foot");

  // 读注册表失败要说**这个语境**的原因：共享表里 `ADAPTER_UNAVAILABLE` 是「内核找不到 Git
  // 或 Agent 命令」（U11 的 `PROBE_ERROR_TEXT` 是同一个教训），在这里说那句话就是骗人。
  var MP_ERROR_TEXT = {
    ADAPTER_UNAVAILABLE: "内核读不到模型提供商注册表",
    INTERNAL: "内核内部错误，读不到模型提供商",
    INVALID_PARAMS: "请求参数不合法，读不到模型提供商"
  };
  function mpErrorText(code) {
    if (code === "OFFLINE") { return MP_UI.offline; }
    var known = String(code || "");
    if (MP_ERROR_TEXT[known]) { return MP_ERROR_TEXT[known]; }
    return errorText(known || "INTERNAL");
  }
  function mpSettingsNow() { return mpSettings || currentSettings || {}; }
  function mpProvider(providerId) {
    if (!mpProviders) { return null; }
    for (var i = 0; i < mpProviders.length; i++) {
      if (String(mpProviders[i].providerId) === String(providerId)) { return mpProviders[i]; }
    }
    return null;
  }
  function mpModel(providerId, modelId) {
    var provider = mpProvider(providerId);
    if (!provider || !Array.isArray(provider.models)) { return null; }
    for (var i = 0; i < provider.models.length; i++) {
      if (String(provider.models[i].modelId) === String(modelId)) { return provider.models[i]; }
    }
    return null;
  }
  function mpProviderLabel(providerId) {
    var provider = mpProvider(providerId);
    return (provider && provider.displayName) || String(providerId || "");
  }
  function mpModelLabel(providerId, modelId) {
    var model = mpModel(providerId, modelId);
    return (model && (model.displayName || model.modelId)) || String(modelId || "");
  }
  // 当前「默认」选择：就是 settings 的两把键（D08 D5 的 level 2）。
  function mpDefaultSelection() {
    var settings = mpSettingsNow();
    var providerId = settings.defaultProvider ? String(settings.defaultProvider) : "";
    var modelId = settings.defaultModel ? String(settings.defaultModel) : "";
    if (!providerId && !modelId) { return null; }
    return { providerId: providerId, modelId: modelId };
  }
  // Bot 自己固定的 provider/model 是 D08 D5 的 level 1：只在它真的是**已登记**的提供商时
  // 才算提示（`acp-legacy` 这类历史值不是，D04a D4 / D08 D5）。
  function mpPinnedModel() {
    if (!chatSurface || chatSurface.kind !== "bot") { return null; }
    var bot = botById(chatSurface.targetId);
    if (!bot || !bot.provider || !bot.model) { return null; }
    var providerId = String(bot.provider);
    if (!mpProvider(providerId)) { return null; }
    return { providerId: providerId, modelId: String(bot.model) };
  }
  function mpEffective() {
    var pinned = mpPinnedModel();
    if (pinned) {
      return { providerId: pinned.providerId, modelId: pinned.modelId, source: "bot" };
    }
    var selected = mpDefaultSelection();
    if (selected) {
      return { providerId: selected.providerId, modelId: selected.modelId, source: "default" };
    }
    return { providerId: "", modelId: "", source: "none" };
  }
  // 右栏那一行的**唯一**画法（U12 不再有输入条触发器：用户改主意了，模型选择只住在 Bot 的
  // 详情里）。空态/读失败/未选择都在这里各说各的实话，不共用一句「未选择」。
  function mpPanelModelText() {
    if (mpSettings === null && mpProviders === null) {
      return mpLoading ? MP_UI.loading : MP_UI.unknownSettings;
    }
    if (mpProviders === null) {
      return mpError ? MP_UI.readFailedShort : MP_UI.loading;
    }
    if (mpProviders.length === 0) { return MP_UI.noProvidersShort; }
    var eff = mpEffective();
    if (eff.source === "none") { return MP_UI.unset; }
    var label = mpModelLabel(eff.providerId, eff.modelId) || eff.modelId || MP_UI.unset;
    return eff.source === "bot" ? label + MP_UI.botPinnedTail : label;
  }
  function mpCanWrite() {
    return mpSettings !== null && socket !== null && socket.readyState === 1;
  }
  // 两帧一起取：provider.list + settings.get。任何一帧发不出去（断连）都当场结算，
  // 不把「等一个永远不来的回调」伪装成「正在读」。
  function mpLoad(done) {
    var token = ++mpToken;
    mpLoading = true;
    mpError = null;
    var queued = 2;
    var settle = function () {
      if (token !== mpToken) { return; }
      queued -= 1;
      if (queued > 0) { return; }
      mpLoading = false;
      mpPaintPanelRows();
      if (mpOpenMode !== null) { mpRender(); }
      if (typeof done === "function") { done(); }
    };
    var pid = request("provider.list", {}, function (err, data) {
      if (token !== mpToken) { return; }
      if (err) {
        mpError = String(err);
        mpProviders = null;
      } else {
        var payload = data && typeof data === "object" ? data : {};
        mpProviders = Array.isArray(payload.providers) ? payload.providers : [];
      }
      settle();
    });
    if (pid === null) { mpError = "OFFLINE"; mpProviders = null; settle(); }
    var sid = request("settings.get", {}, function (err, data) {
      if (token !== mpToken) { return; }
      if (!err && data && typeof data === "object") {
        mpSettings = data;
        currentSettings = data;      // 设置弹窗与这里读同一份服务端真值，不存第二份
      }
      settle();
    });
    if (sid === null) { settle(); }
  }
  // 右栏设置页的两行（`模型` / `推理等级`）：整行是按钮，样式与信息栏的 `kv` 同形。
  function mpPanelRow(host, key, kind) {
    var btn = document.createElement("button");
    btn.type = "button";
    btn.className = "rkb-rowbtn";
    btn.dataset.mpRow = kind;
    btn.setAttribute("aria-haspopup", "listbox");
    btn.setAttribute("aria-expanded", "false");
    var k = document.createElement("span");
    k.className = "k";
    k.textContent = key;
    var v = document.createElement("span");
    v.className = "v";
    v.textContent = MP_UI.loading;
    var chev = document.createElement("span");
    chev.className = "chev";
    chev.setAttribute("aria-hidden", "true");
    chev.textContent = "›";
    btn.appendChild(k);
    btn.appendChild(v);
    btn.appendChild(chev);
    btn.addEventListener("click", function () {
      mpOpen(kind === "reasoning" ? "reasoning" : "model", btn);
    });
    host.appendChild(btn);
    return btn;
  }
  function mpPaintPanelRows() {
    // 没有任何可运行的提供商时，那一行自己说清楚 + 给一条进 设置 → 模型 的路（D3）。
    var blocked = mpProviders !== null && (mpProviders.length === 0
      || mpProviders.every(function (row) { return String(row.keyState || "") !== "ok"; }));
    var add = document.querySelector(".mp-panel-add");
    if (add) { add.hidden = !blocked; }
    var rows = document.querySelectorAll(".rkb-rowbtn[data-mp-row]");
    for (var i = 0; i < rows.length; i++) {
      var value = rows[i].querySelector(".v");
      if (!value) { continue; }
      if (rows[i].dataset.mpRow === "reasoning") {
        value.textContent = mpReasoningLabel();
        rows[i].title = MP_UI.reasoning + "：新一跑发给模型的档位";
      } else {
        value.textContent = mpPanelModelText();
        rows[i].title = MP_UI.model + "：新一跑的默认模型";
      }
    }
  }
  function mpReasoningLabel() {
    var level = mpSettingsNow().defaultReasoning;
    if (!level) { return MP_TAG_DEFAULT; }
    var name = String(level);
    return MP_LEVEL_TEXT[name] || name;
  }
  // 只列**当前模型真的登记了**的档位：D08 D7 在没有映射时不发 reasoning_effort，
  // 摆一个永远到不了线上的档位就是 Q13 的缺陷。
  function mpReasoningLevels() {
    var eff = mpEffective();
    var model = eff.providerId && eff.modelId ? mpModel(eff.providerId, eff.modelId) : null;
    var mapping = model && Array.isArray(model.reasoning) ? model.reasoning : [];
    var levels = [];
    for (var i = 0; i < mapping.length; i++) {
      var level = mapping[i] && mapping[i].level ? String(mapping[i].level) : "";
      if (level) { levels.push(level); }
    }
    return levels;
  }
  function mpIsDefault(providerId, modelId) {
    var selected = mpDefaultSelection();
    return Boolean(selected) && selected.providerId === String(providerId)
      && selected.modelId === String(modelId);
  }
  function mpEmptyBox(text) {
    var box = document.createElement("div");
    box.className = "mp-empty";
    if (text) {
      var line = document.createElement("div");
      line.textContent = String(text);
      box.appendChild(line);
    }
    return box;
  }
  function mpGroupHead(provider) {
    var head = document.createElement("div");
    head.className = "mp-group-h";
    var name = document.createElement("span");
    name.textContent = String(provider.displayName || provider.providerId || "");
    head.appendChild(name);
    var state = String(provider.keyState || "");
    if (state !== "ok") {
      var chip = document.createElement("span");
      chip.className = "chip bad";
      chip.textContent = state === "unreadable" ? MP_UI.keyUnreadable : MP_UI.keyMissing;
      chip.title = MP_UI.keyFix;
      head.appendChild(chip);
    }
    return head;
  }
  function mpGroupNote(text) {
    var note = document.createElement("div");
    note.className = "mp-group-note";
    note.textContent = String(text);
    return note;
  }
  function mpModelOption(provider, model) {
    var providerId = String(provider.providerId || "");
    var modelId = String(model.modelId || "");
    var keyOk = String(provider.keyState || "") === "ok" && provider.configured !== false;
    var selected = mpIsDefault(providerId, modelId);
    var opt = document.createElement("div");
    opt.className = "mp-opt";
    opt.setAttribute("role", "option");
    opt.setAttribute("aria-selected", selected ? "true" : "false");
    opt.id = "model-opt-" + providerId + "-" + modelId;
    opt.dataset.providerId = providerId;
    opt.dataset.modelId = modelId;
    if (!keyOk) {
      opt.setAttribute("aria-disabled", "true");
      opt.title = MP_UI.keyFix;
    } else {
      opt.title = mpProviderLabel(providerId) + " / " + modelId;
    }
    var tick = document.createElement("span");
    tick.className = "tick";
    tick.setAttribute("aria-hidden", "true");
    tick.textContent = selected ? "✓" : "";
    var nm = document.createElement("span");
    nm.className = "nm";
    nm.textContent = String(model.displayName || modelId);
    opt.appendChild(tick);
    opt.appendChild(nm);
    if (model.displayName) {
      var id = document.createElement("span");
      id.className = "id";
      id.textContent = modelId;
      opt.appendChild(id);
    }
    if (selected) {
      var tag = document.createElement("span");
      tag.className = "tag";
      tag.textContent = MP_TAG_DEFAULT;
      opt.appendChild(tag);
    }
    if (!keyOk) {
      var why = document.createElement("span");
      why.className = "why";
      why.textContent = String(provider.keyState || "") === "unreadable"
        ? MP_UI.rowUnreadable : MP_UI.rowMissing;
      opt.appendChild(why);
    }
    opt.addEventListener("click", function () {
      if (!keyOk) {
        // 不可选的行也要**说话**：把原因放进 footer，而不是一次静默的点击。
        mpNote = { tone: "error", text: MP_UI.keyFix };
        mpRenderFoot();
        return;
      }
      mpChooseModel(providerId, modelId);
    });
    mpEntries.push({
      kind: "model", providerId: providerId, modelId: modelId, enabled: keyOk, el: opt
    });
    return opt;
  }
  function mpLevelOption(entry) {
    var current = mpSettingsNow().defaultReasoning || null;
    var selected = (entry.level === null && !current)
      || (entry.level !== null && entry.level === current);
    var opt = document.createElement("div");
    opt.className = "mp-opt";
    opt.setAttribute("role", "option");
    opt.setAttribute("aria-selected", selected ? "true" : "false");
    opt.id = "model-level-" + String(entry.level || "default");
    var tick = document.createElement("span");
    tick.className = "tick";
    tick.setAttribute("aria-hidden", "true");
    tick.textContent = selected ? "✓" : "";
    var nm = document.createElement("span");
    nm.className = "nm";
    nm.textContent = String(entry.text);
    if (entry.level) { nm.title = String(entry.level); }
    opt.appendChild(tick);
    opt.appendChild(nm);
    if (selected) {
      var tag = document.createElement("span");
      tag.className = "tag";
      tag.textContent = MP_TAG_DEFAULT;
      opt.appendChild(tag);
    }
    opt.addEventListener("click", function () { mpChooseReasoning(entry.level); });
    mpEntries.push({ kind: "level", level: entry.level, enabled: true, el: opt });
    return opt;
  }
  function mpRenderModels() {
    if (mpProviders === null) {
      if (mpError) {
        var failed = mpEmptyBox(MP_UI.readFailed + mpErrorText(mpError));
        if (mpError !== "OFFLINE") {
          var retry = document.createElement("button");
          retry.type = "button";
          retry.className = "mp-btn";
          retry.textContent = MP_UI.retry;
          retry.addEventListener("click", function () { mpLoad(); });
          failed.appendChild(retry);
        }
        mpList.appendChild(failed);
        return;
      }
      mpList.appendChild(mpEmptyBox(mpLoading ? MP_UI.providersLoading : MP_UI.readFailed));
      return;
    }
    if (mpProviders.length === 0) {
      var empty = mpEmptyBox("");
      var title = document.createElement("div");
      title.className = "t2";
      title.textContent = MP_UI.noProvidersTitle;
      empty.appendChild(title);
      empty.appendChild(mpEmptyBox(MP_UI.noProvidersBody));
      var open = document.createElement("button");
      open.type = "button";
      open.className = "mp-btn";
      open.textContent = MP_UI.openSettings;
      open.addEventListener("click", function () { mpOpenSettingsModel(); });
      empty.appendChild(open);
      mpList.appendChild(empty);
      return;
    }
    var query = String(mpQuery || "").toLowerCase();
    var shown = 0;
    for (var i = 0; i < mpProviders.length; i++) {
      (function (provider) {
        var models = Array.isArray(provider.models) ? provider.models : [];
        var matches = [];
        for (var m = 0; m < models.length; m++) {
          var model = models[m] || {};
          var id = String(model.modelId || "");
          if (!id) { continue; }
          var name = String(model.displayName || id);
          if (query && name.toLowerCase().indexOf(query) < 0
              && id.toLowerCase().indexOf(query) < 0) { continue; }
          matches.push(model);
        }
        // 空清单的提供商在**没有搜索词**时也要出现：它的分组本身就是信息（D3）。
        if (!matches.length && (query || models.length)) { return; }
        shown += 1;
        var group = document.createElement("div");
        group.className = "mp-group";
        group.setAttribute("role", "group");
        group.setAttribute("aria-label", String(provider.displayName || provider.providerId || ""));
        group.appendChild(mpGroupHead(provider));
        if (!models.length) {
          group.appendChild(mpGroupNote(MP_UI.emptyProvider));
        } else {
          for (var n = 0; n < matches.length; n++) {
            group.appendChild(mpModelOption(provider, matches[n]));
          }
        }
        mpList.appendChild(group);
      }(mpProviders[i]));
    }
    if (!shown) { mpList.appendChild(mpEmptyBox(MP_UI.noMatch)); }
  }
  function mpRenderReasoning() {
    var levels = mpReasoningLevels();
    var opt = { level: null, text: MP_UI.reasoningReset };
    mpList.appendChild(mpLevelOption(opt));
    for (var i = 0; i < levels.length; i++) {
      mpList.appendChild(mpLevelOption({
        level: levels[i], text: MP_LEVEL_TEXT[levels[i]] || levels[i]
      }));
    }
    if (!levels.length) { mpList.appendChild(mpGroupNote(MP_UI.reasoningNoMapping)); }
  }
  function mpCurrentLine() {
    var eff = mpEffective();
    if (eff.source === "none") { return MP_UI.current + MP_UI.follow; }
    var line = MP_UI.current + mpProviderLabel(eff.providerId) + " / "
      + mpModelLabel(eff.providerId, eff.modelId);
    if (eff.source === "bot") { return line + MP_UI.botPinnedTail; }
    var registered = mpProvider(eff.providerId) && mpModel(eff.providerId, eff.modelId);
    return line + (registered ? "" : MP_UI.notInList);
  }
  function mpNoteNode() {
    var note = document.createElement("div");
    note.className = "note";
    note.dataset.tone = mpNote.tone || "info";
    note.setAttribute("role", "status");
    note.textContent = mpNote.text;
    return note;
  }
  function mpRenderFoot() {
    if (!mpFoot) { return; }
    mpFoot.textContent = "";
    var cur = document.createElement("span");
    cur.className = "cur";
    if (mpOpenMode === "reasoning") {
      cur.textContent = mpReasoningLevels().length ? MP_UI.reasoningNote : MP_UI.reasoningNoMapping;
    } else {
      cur.textContent = mpCurrentLine();
    }
    mpFoot.appendChild(cur);
    if (mpOpenMode !== "reasoning" && mpProviders !== null) {
      var link = document.createElement("button");
      link.type = "button";
      link.className = "mp-link";
      link.textContent = MP_UI.footerLink;
      link.addEventListener("click", function () { mpOpenSettingsModel(); });
      mpFoot.appendChild(link);
    }
    if (mpNote) { mpFoot.appendChild(mpNoteNode()); }
    mpFoot.hidden = false;
  }
  function mpRender() {
    if (!mpPop || !mpList) { return; }
    mpList.textContent = "";
    mpEntries = [];
    if (mpOpenMode === "reasoning") { mpRenderReasoning(); } else { mpRenderModels(); }
    mpRenderFoot();
    mpSetActive(mpInitialActive());
    mpPosition();
  }
  // 打开时高亮**当前选择**（有就选它，没有就第一行可选）；键盘从当前值开始走，
  // 与参考的「当前行高亮」一致，也让 Enter 在不动方向键时是一个可预期的动作。
  function mpInitialActive() {
    for (var i = 0; i < mpEntries.length; i++) {
      if (mpEntries[i].enabled
          && mpEntries[i].el.getAttribute("aria-selected") === "true") { return i; }
    }
    return mpFirstEnabled();
  }
  function mpFirstEnabled() {
    for (var i = 0; i < mpEntries.length; i++) {
      if (mpEntries[i].enabled) { return i; }
    }
    return -1;
  }
  function mpLastEnabled() {
    for (var i = mpEntries.length - 1; i >= 0; i--) {
      if (mpEntries[i].enabled) { return i; }
    }
    return -1;
  }
  function mpSetActive(index) {
    for (var i = 0; i < mpEntries.length; i++) {
      mpEntries[i].el.classList.remove("active");
    }
    mpActive = index;
    var focused = document.activeElement;
    if (index >= 0 && index < mpEntries.length) {
      var entry = mpEntries[index];
      entry.el.classList.add("active");
      if (focused && focused.setAttribute) {
        focused.setAttribute("aria-activedescendant", entry.el.id);
      }
      if (entry.el.scrollIntoView) { entry.el.scrollIntoView({ block: "nearest" }); }
      return;
    }
    if (focused && focused.removeAttribute) { focused.removeAttribute("aria-activedescendant"); }
  }
  function mpMove(delta) {
    if (!mpEntries.length) { return; }
    var index = mpActive;
    if (index < 0) { index = delta > 0 ? -1 : mpEntries.length; }
    for (var step = 0; step < mpEntries.length; step++) {
      index += delta;
      if (index < 0) { index = 0; }
      if (index > mpEntries.length - 1) { index = mpEntries.length - 1; }
      if (mpEntries[index].enabled) { mpSetActive(index); return; }
      if ((delta > 0 && index === mpEntries.length - 1)
          || (delta < 0 && index === 0)) { return; }
    }
  }
  // popover 的锚定：fixed + 视口夹取。输入条在底部 → 向上开；右栏中部 → 上下看空间。
  function mpPosition() {
    if (!mpPop || mpPop.hidden || !mpAnchor) { return; }
    var rect = mpAnchor.getBoundingClientRect();
    var width = Math.min(380, Math.max(260, window.innerWidth - 24));
    mpPop.style.width = width + "px";
    var height = mpPop.offsetHeight || 320;
    // 输入条底行的触发器在胶囊**下面**：贴着触发器向上开就会盖住输入框。参考里弹层是
    // 整个输入条的上面，所以这里以 `.rkb-composer` 的上沿为界（右栏的行仍然按行算）。
    var frame = mpAnchor.closest ? mpAnchor.closest(".rkb-composer") : null;
    var anchorTop = frame ? frame.getBoundingClientRect().top : rect.top;
    var top = rect.bottom + 6;
    if (top + height > window.innerHeight - 8 && anchorTop - height - 6 >= 8) {
      top = anchorTop - height - 6;
    }
    top = Math.max(8, Math.min(top, Math.max(8, window.innerHeight - height - 8)));
    var left = Math.max(8, Math.min(rect.left, window.innerWidth - width - 8));
    mpPop.style.top = Math.round(top) + "px";
    mpPop.style.left = Math.round(left) + "px";
  }
  function mpOpenSettingsModel() {
    mpClose(false);
    if (typeof openSettings === "function") { openSettings(); }
    if (typeof showSettingsPane === "function") { showSettingsPane("model"); }
    var modal = document.getElementById("settings-modal");
    if (!modal) { return; }
    var item = modal.querySelector(".st-nav-item");
    var target = null;
    var items = modal.querySelectorAll(".st-nav-item");
    for (var i = 0; i < items.length; i++) {
      if (items[i].dataset.st === "model") { target = items[i]; }
    }
    setTimeout(function () { if (target) { target.focus(); } }, 30);
  }
  function mpOpen(mode, anchor) {
    if (!mpPop) { return; }
    if (mpOpenMode === mode && mpAnchor === anchor) { mpClose(true); return; }
    if (mpOpenMode !== null) { mpClose(false); }
    mpOpenMode = mode;
    mpAnchor = anchor || null;
    mpQuery = "";
    mpNote = null;
    mpActive = -1;
    if (mpSearch) { mpSearch.value = ""; }
    mpPop.dataset.mode = mode;
    if (mpSearchRow) { mpSearchRow.hidden = mode !== "model"; }
    mpPop.hidden = false;
    mpPop.setAttribute("aria-label", mode === "reasoning" ? MP_UI.reasoning : MP_UI.listLabel);
    if (mpList) {
      mpList.setAttribute("aria-label",
        mode === "reasoning" ? MP_UI.levelListLabel : MP_UI.listLabel);
    }
    if (mpAnchor) { mpAnchor.setAttribute("aria-expanded", "true"); }
    mpRender();
    // 打开就取一次真值：标签不靠上一次的缓存装新鲜（U12 D1 的「服务端是唯一真值」）。
    mpLoad();
    var focusTarget = mode === "model" ? mpSearch : mpList;
    if (focusTarget) { focusTarget.focus(); }
  }
  function mpClose(restoreFocus) {
    if (!mpPop || mpOpenMode === null) { return; }
    mpPop.hidden = true;
    if (mpAnchor) {
      mpAnchor.setAttribute("aria-expanded", "false");
      if (restoreFocus) { mpAnchor.focus(); }
    }
    mpOpenMode = null;
    mpAnchor = null;
    mpActive = -1;
    mpEntries = [];
    mpQuery = "";
    mpNote = null;
    if (mpList) { mpList.textContent = ""; }
    if (mpFoot) { mpFoot.textContent = ""; }
  }
  function mpChooseModel(providerId, modelId) {
    mpWrite({ defaultProvider: String(providerId), defaultModel: String(modelId) });
  }
  function mpChooseReasoning(level) {
    mpWrite({ defaultReasoning: level === null ? null : String(level) });
  }
  // 写：一次一个 `settings.set`。失败/断连**不关面板、不装成功**（Q13）。
  function mpWrite(patch) {
    if (mpBusy) { return; }
    if (!mpCanWrite()) {
      mpNote = { tone: "error", text: MP_UI.notWritable };
      mpRenderFoot();
      return;
    }
    mpBusy = true;
    mpNote = { tone: "info", text: MP_UI.saving };
    mpRenderFoot();
    var id = request("settings.set", patch, function (err, saved) {
      mpBusy = false;
      if (err) {
        mpNote = { tone: "error", text: MP_UI.saveFailed + mpErrorText(err) };
        mpRenderFoot();
        return;
      }
      mpSettings = saved && typeof saved === "object" ? saved : mpSettings;
      currentSettings = mpSettings;
      mpNote = null;
      if (typeof renderSettings === "function") { renderSettings(); }
      mpClose(true);
      mpPaintPanelRows();
    });
    if (id === null) {
      mpBusy = false;
      mpNote = { tone: "error", text: MP_UI.notWritable };
      mpRenderFoot();
    }
  }
  // 键盘：combobox/listbox + aria-activedescendant；↑/↓ 夹住两端、Enter 选、Esc 关。
  function mpOnKeydown(ev) {
    if (mpOpenMode === null || ev.isComposing) { return; }
    if (ev.key === "Escape") {
      ev.preventDefault();
      ev.stopPropagation();
      mpClose(true);
      return;
    }
    if (ev.key === "ArrowDown" || ev.key === "ArrowUp") {
      ev.preventDefault();
      ev.stopPropagation();
      mpMove(ev.key === "ArrowDown" ? 1 : -1);
      return;
    }
    if (ev.key === "Home" || ev.key === "End") {
      if (document.activeElement !== mpSearch && document.activeElement !== mpList) { return; }
      ev.preventDefault();
      ev.stopPropagation();
      mpSetActive(ev.key === "Home" ? mpFirstEnabled() : mpLastEnabled());
      return;
    }
    if (ev.key === "Enter") {
      if (document.activeElement !== mpSearch && document.activeElement !== mpList) { return; }
      ev.preventDefault();
      ev.stopPropagation();
      var index = mpActive;
      if (index < 0 || !mpEntries[index] || !mpEntries[index].enabled) { index = mpFirstEnabled(); }
      var entry = index >= 0 ? mpEntries[index] : null;
      if (entry) { entry.el.click(); }
    }
  }
  // 输入条侧**没有**任何模型控件（U12 的口径：模型选择只住在 Bot 的详情面板里）；这里只剩
  // popover 自身的接线。面板两行由 `mpPanelRow` 在渲染设置页时接线。
  (function wireModelPicker() {
    if (mpPop) {
      // 行是 `role="option"` 的 div：mousedown 的默认行为会把焦点从搜索框抢走，
      // 所以只在行上 preventDefault（搜索框本身要能点进去放光标）。
      mpPop.addEventListener("mousedown", function (ev) {
        var target = ev.target;
        if (target && target.closest && target.closest(".mp-opt")) { ev.preventDefault(); }
      });
      mpPop.addEventListener("keydown", mpOnKeydown);
      mpPop.addEventListener("focusout", function (ev) {
        if (mpOpenMode === null) { return; }
        var next = ev.relatedTarget;
        if (next && (mpPop.contains(next) || next === mpAnchor)) { return; }
        setTimeout(function () {
          if (mpOpenMode === null) { return; }
          var active = document.activeElement;
          if (active && (mpPop.contains(active) || active === mpAnchor)) { return; }
          mpClose(false);
        }, 0);
      });
    }
    if (mpSearch) {
      mpSearch.addEventListener("input", function () {
        mpQuery = String(mpSearch.value || "");
        mpRender();
      });
    }
    document.addEventListener("click", function (ev) {
      if (mpOpenMode === null) { return; }
      var target = ev.target;
      if (target && mpPop.contains(target)) { return; }
      if (mpAnchor && (target === mpAnchor || mpAnchor.contains(target))) { return; }
      mpClose(false);
    });
    window.addEventListener("resize", function () {
      if (mpOpenMode !== null) { mpClose(false); }
    });
    // 页面滚动会让 fixed 面板与触发器脱开；面板**自己**滚动不算（否则滚列表就关掉了）。
    document.addEventListener("scroll", function (ev) {
      if (mpOpenMode === null) { return; }
      if (ev.target && mpPop.contains(ev.target)) { return; }
      mpClose(false);
    }, true);
    mpPaintPanelRows();
  }());

  connect(metaTicket ? metaTicket.content : "");
}());
</script>
</body>
</html>
"""


def error_text_json(error_text: Mapping[str, str]) -> str:
    r"""把错误码表序列化成 **JS 字面量**（`json.dumps` 的输出就是合法 JS 对象）。

    表由 `api/errors.py` 唯一持有、`app.py` 注入（S18 D1）；`ensure_ascii=False` 让中文
    在源码里可读，`</` 转义成 `<\/` 是防 `</script>` 提前闭合的零成本保险。
    """
    return json.dumps(error_text, ensure_ascii=False).replace("</", "<\\/")


def render_index(
    version: str,
    api_version: str,
    state_root: str,
    handshake_ticket: str,
    ws_path: str,
    error_text: Mapping[str, str],
    unknown_code_text: str,
) -> str:
    """填占位符。除两个数值外都 `html.escape`，避免路径里的 `&` / `<>` 破坏页面。

    `handshake_ticket` 是内核自生成的 32 字节 hex（一次性、60 秒失效），仍然转义：
    成本为零，而且「外部输入一律转义」这个习惯不该有例外。
    """
    values: dict[str, str] = {
        "%%VERSION%%": html.escape(version),
        "%%API_VERSION%%": html.escape(api_version),
        "%%STATE_ROOT%%": html.escape(state_root),
        "%%HANDSHAKE_TICKET%%": html.escape(handshake_ticket),
        "%%WS_PATH%%": html.escape(ws_path),
        "%%HEARTBEAT_INTERVAL_MS%%": str(HEARTBEAT_INTERVAL_MS),
        "%%RECONNECT_DELAY_MS%%": str(RECONNECT_DELAY_MS),
        "%%ERROR_TEXT%%": error_text_json(error_text),
        # 静态文案（本模块常量），不来自服务端；仍按「外部输入一律转义」的习惯转义
        "%%ERROR_TEXT_FALLBACK%%": html.escape(ERROR_TEXT_FALLBACK),
        "%%UNKNOWN_CODE_TEXT%%": html.escape(unknown_code_text),
    }
    assert set(values) == set(REQUIRED_PARAMS), "占位符清单与替换表不一致"
    page = INDEX_HTML
    for placeholder, value in values.items():
        page = page.replace(placeholder, value)
    return page
