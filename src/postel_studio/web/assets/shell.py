"""页面外壳：文档头与 CSS、左栏、主区网格、内核工作台，以及左栏渲染脚本。

由 `assets.py` 按原有截面切开，内容逐字节原样搬来（C13）。改这里之前先读
`docs/codemap/03-modules/assets.md`：页面是**拼**出来的，任何一段都不是整页。"""

from __future__ import annotations

from typing import Final

HEAD: Final = """\
<!doctype html>
<!-- U07-S19：四个偏好键由服务端直接写进根元素（密度/时区/语言/两个聊天开关）。
     存的是枚举，不需要脚本解析，所以首帧就是对的——reload 不会先闪一下舒适密度再跳。
     值由 render_index 的 UI 偏好占位符填，全部 html.escape。 -->
<html lang="zh-CN" %%UI_PREFS%%>
<head>
<meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1">
<link rel="icon" href="data:,">
<meta name="postel-ws-path" content="%%WS_PATH%%">
<meta name="postel-handshake" content="%%HANDSHAKE_TICKET%%">
<!-- U07 · 版本的唯一边界：设置弹窗的「当前版本」与页脚版本号都读这一份
     （页面里不写死第二个版本）。 -->
<meta name="postel-version" content="%%VERSION%%">
<!-- U07-S19：时区/语言行的日期写法只在这里定义一次（`web/walltime.py` 的 TIME_PATTERNS）。
     服务端用 Python 按它渲染预览，页面用 Intl 的分段结果按同一个 pattern 组装——改时区
     可以就地重画，不用整页 reload。JSON 经 html.escape 进属性，浏览器读 .content 时还原。 -->
<meta name="postel-time-patterns" content="%%TIME_PATTERNS%%">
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
"""


BODY_OPEN: Final = """\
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
"""


WORKBENCH: Final = """\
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
"""


SCRIPT: Final = """\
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


"""
