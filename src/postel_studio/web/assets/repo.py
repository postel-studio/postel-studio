"""仓库视图：chrome、一级 tab、Code/Issues/PRs/Actions/Projects/Security/Insights，
以及 U04 的脚本。由 `assets.py` 按原有截面切开，内容逐字节原样搬来（C13）。"""

from __future__ import annotations

from typing import Final

VIEW: Final = """\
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
        <div class="toolbar"><h2>Forks</h2><div class="grow"><span class="sub"
          id="forks-sub">正在读取…</span></div></div>
        <!-- U04-S44：`repo.forks` 的 `capability` 一个字段回答「这次读发生了吗」。
             三种状态互斥：不支持（capability:null）/ 支持但 0 条 / 支持且 N 条。
             「该仓库还没有被 fork。」只在**读到** 0 条时出现——那是平台给的答案。 -->
        <p class="repo-error" id="forks-error" role="alert" hidden></p>
        <div class="box" id="forks-box" data-source="repo.forks" data-state="idle">
          <div id="fork-rows"></div>
          <div class="repo-empty" id="forks-empty" data-empty="repo.forks 读到 0 条" hidden>
            该仓库还没有被 fork。<br>
            <code>repo.forks</code> 读到了 0 条（<code>capability: forks_read</code>）——
            这是平台的答案，不是缺帧。
          </div>
          <div class="repo-empty" id="forks-unsupported" data-state="unsupported" hidden>
            <b>这个适配器不暴露 fork 列表</b>
            能力位由 G08 定义：<code>RemoteAdapter</code> 的 <code>listForks</code> 只在声明了
            <code>forks_read</code> 的绑定上可读。这次没有读，所以这一页不声称仓库有没有
            fork——那需要一次真实的 fork 读。
          </div>
        </div>
        <p class="ins-note" id="forks-more" hidden>
          <button class="btn" type="button" id="forks-more-btn">加载更多</button>
        </p>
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
"""


SCRIPT: Final = """\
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
    issues: 0, actions: 0, file: 0, forks: 0 };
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
  // U04-S44：`repo.forks` 的一页 + 这次读的**自述**（`capability`）。`supported` 就是
  // `capability === "forks_read"`；`false` 时空列表**不是**「没有 fork」，是三句话里的另一句。
  var u04Forks = { rows: [], nextCursor: null, capability: null, supported: false,
    loaded: false, loading: false };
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

  // ---- U29 · Markdown 网络图片：默认关；开启后也只有 https 公网地址成为可点击的占位符 ----
  // 规格：docs/design/issues/U29-chat-prefs.md（D4/D5）。三条纪律：
  //   1. 这里只有**校验**：没有 fetch，没有 Image()，没有预加载。页面里唯一给 img.src 赋值的地方
  //      是点击后的 `u29LoadImage`，而且它只赋 `u29SafeImageUrl` 返回的规范化 href。
  //   2. 失败是封闭的：任何解析异常 / 空值 / 看不懂的形状 → null → blocked 占位符（纯文本）。
  //   3. 内网判断只看 URL 的语法（字面 IP + 保留/本地主机名），不做 DNS 解析（见规格 §7）。
  function u29Ipv4IsPublic(a, b, c, d) {
    var parts = [a, b, c, d];
    for (var i = 0; i < parts.length; i++) {
      if (!(parts[i] >= 0 && parts[i] <= 255)) { return false; }
    }
    if (a === 0 || a === 10 || a === 127) { return false; }
    if (a === 100 && b >= 64 && b <= 127) { return false; }       // 100.64.0.0/10 CGNAT
    if (a === 169 && b === 254) { return false; }                 // 169.254.0.0/16 link-local
    if (a === 172 && b >= 16 && b <= 31) { return false; }        // 172.16.0.0/12
    if (a === 192 && b === 0 && (c === 0 || c === 2)) { return false; }  // 192.0.0/24, 192.0.2/24
    if (a === 192 && b === 168) { return false; }                 // 192.168.0.0/16
    if (a === 198 && (b === 18 || b === 19)) { return false; }    // 198.18.0.0/15
    if (a === 198 && b === 51 && c === 100) { return false; }     // 198.51.100.0/24
    if (a === 203 && b === 0 && c === 113) { return false; }      // 203.0.113.0/24
    if (a >= 224) { return false; }  // multicast / reserved / broadcast
    return true;
  }

  function u29Ipv6Groups(text) {
    // 输入是去掉方括号的小写 host。返回 8 个 16-bit 组，或 null。
    if (!/^[0-9a-f:.]+$/.test(text)) { return null; }
    var halves = text.split("::");
    if (halves.length > 2) { return null; }
    function groups(part) {
      if (!part) { return []; }
      var out = [];
      var pieces = part.split(":");
      for (var i = 0; i < pieces.length; i++) {
        var piece = pieces[i];
        if (piece.indexOf(".") >= 0) {
          // WHATWG 解析器已把内嵌 IPv4 规范化；这里只是第二道保险。
          if (i !== pieces.length - 1) { return null; }
          var q = piece.split(".");
          if (q.length !== 4) { return null; }
          var nums = [];
          for (var n = 0; n < 4; n++) {
            if (!/^[0-9]{1,3}$/.test(q[n])) { return null; }
            nums.push(Number(q[n]));
            if (nums[n] > 255) { return null; }
          }
          out.push(nums[0] * 256 + nums[1], nums[2] * 256 + nums[3]);
        } else {
          if (!/^[0-9a-f]{1,4}$/.test(piece)) { return null; }
          out.push(parseInt(piece, 16));
        }
      }
      return out;
    }
    var head = groups(halves[0]);
    var tail = halves.length === 2 ? groups(halves[1]) : [];
    if (!head || !tail) { return null; }
    if (halves.length === 2) {
      var fill = 8 - head.length - tail.length;
      if (fill < 1) { return null; }
      while (fill > 0) { head.push(0); fill -= 1; }
    }
    var all = head.concat(tail);
    return all.length === 8 ? all : null;
  }

  function u29Ipv6IsPublic(text) {
    var g = u29Ipv6Groups(String(text || "").toLowerCase());
    if (!g) { return false; }
    // 只接受全球单播 2000::/3。其余全部拒绝：::、::1、IPv4-mapped（::ffff:0:0/96）、
    // IPv4-compatible（::/96）、NAT64（64:ff9b::/96）、ULA（fc00::/7）、link-local（fe80::/10）、
    // multicast（ff00::/8）都不在这个前缀里。
    if ((g[0] & 0xe000) !== 0x2000) { return false; }
    if (g[0] === 0x2001 && g[1] === 0x0db8) { return false; }     // 2001:db8::/32 documentation
    if (g[0] === 0x2001 && g[1] === 0x0000) { return false; }     // 2001::/32 Teredo
    if (g[0] === 0x2002) { return false; }                        // 2002::/16 6to4
    if (g[0] === 0x2001 && g[1] === 0x0002) { return false; }     // 2001:2::/48 benchmarking
    if (g[0] === 0x2001 && g[1] === 0x0010) { return false; }     // 2001:10::/28 ORCHID
    return true;
  }

  var U29_IPV4_RE = /^(\\d{1,3})\\.(\\d{1,3})\\.(\\d{1,3})\\.(\\d{1,3})$/;
  function u29ImageHostIsPublic(hostname) {
    var host = String(hostname === undefined || hostname === null ? "" : hostname).toLowerCase();
    if (host.charAt(0) === "[") {
      if (host.charAt(host.length - 1) !== "]") { return false; }
      return u29Ipv6IsPublic(host.slice(1, -1));
    }
    while (host.length > 0 && host.charAt(host.length - 1) === ".") {
      host = host.slice(0, host.length - 1);
    }
    if (!host || host.length > 253) { return false; }
    var ipv4 = U29_IPV4_RE.exec(host);
    if (ipv4) {
      return u29Ipv4IsPublic(Number(ipv4[1]), Number(ipv4[2]), Number(ipv4[3]), Number(ipv4[4]));
    }
    if (host.indexOf(":") >= 0) { return false; }      // 没有方括号的 IPv6 不是合法 host
    if (host.indexOf(".") < 0) { return false; }       // 单标签主机名 = 内网名
    var suffixes = [".localhost", ".local", ".internal", ".intranet", ".lan", ".home",
      ".home.arpa", ".arpa", ".test", ".invalid", ".example"];
    if (host === "localhost") { return false; }
    for (var i = 0; i < suffixes.length; i++) {
      var suffix = suffixes[i];
      if (host === suffix.slice(1) || host.slice(host.length - suffix.length) === suffix) {
        return false;
      }
    }
    return true;
  }

  /** U29 D5：raw Markdown URL → `{href, host}`（规范化后的 https 地址 + 显示用 host）或 null。
   * 只认字面 `https://`；`URL` 是浏览器自己的 WHATWG 解析器（整数 / 十六进制 / 八进制 IPv4、
   * IPv4-mapped IPv6 都会被它规范化，然后被 `u29ImageHostIsPublic` 拒绝）。 */
  function u29SafeImageUrl(raw) {
    var text = String(raw === undefined || raw === null ? "" : raw).trim();
    if (!text) { return null; }
    if (/[\\u0000-\\u0020\\u007f\\\\<>"]/.test(text)) { return null; }
    if (!/^https:\\/\\//i.test(text)) { return null; }
    var parsed;
    try { parsed = new URL(text); } catch (e) { return null; }
    if (!parsed || parsed.protocol !== "https:") { return null; }
    if (parsed.username || parsed.password) { return null; }
    var hostname = String(parsed.hostname || "").toLowerCase().replace(/\\.+$/, "");
    if (!hostname || !u29ImageHostIsPublic(hostname)) { return null; }
    var display = String(parsed.host || "").toLowerCase();
    while (display.charAt(display.length - 1) === ".") {
      display = display.slice(0, display.length - 1);
    }
    return { href: parsed.href, host: display };
  }
  window.__u29SafeImageUrl = u29SafeImageUrl;

  function u29ImagesEnabled() {
    return document.documentElement.getAttribute("data-chat-images") === "on";
  }

  function u29ImageNote(state) {
    if (state === "ready") { return "点击加载图片"; }
    if (state === "off") { return "网络图片已关闭"; }
    if (state === "loading") { return "加载中…"; }
    if (state === "failed") { return "图片加载失败"; }
    return "不加载此图片：仅支持 https 公网地址";
  }

  /** U29 D4：占位符节点。safe URL 的状态是 ready / off / loading / failed；被拒绝的是 blocked。
   * 只有 ready 是 `<button>`；其余是 inert `<span>`。节点只由 textContent 组成。 */
  function u29ImageNode(alt, href, host, state) {
    var clickable = state === "ready";
    var box = document.createElement(clickable ? "button" : "span");
    box.className = "rkb-img" + (state === "blocked" || state === "failed" ? " blocked" : "");
    box.dataset.imgState = state;
    var altText = String(alt === undefined || alt === null ? "" : alt);
    if (href) { box.dataset.imgHref = String(href); }
    if (host) { box.dataset.imgHost = String(host); }
    box.dataset.imgAlt = altText;
    if (clickable) {
      box.type = "button";
      box.title = "点击才加载这张来自 " + String(host || "") + " 的图片";
      box.setAttribute("aria-label", "加载来自 " + String(host || "") + " 的图片"
        + (altText ? "：" + altText : ""));
      box.addEventListener("click", function () { u29LoadImage(box); });
    }
    if (host) {
      var h = document.createElement("span");
      h.className = "rkb-img-host";
      h.textContent = String(host);
      box.appendChild(h);
    }
    if (altText) {
      var a = document.createElement("span");
      a.className = "rkb-img-alt";
      a.textContent = altText;
      box.appendChild(a);
    }
    var note = document.createElement("span");
    note.className = "rkb-img-note";
    note.textContent = u29ImageNote(state);
    box.appendChild(note);
    return box;
  }

  /** U29 D4：点击后才创建 `<img>`。先 detached 加载；load 才换进文档，error 换回 failed 占位符。
   * 这是页面里唯一把验证过的 https 地址交给图片请求的地方。 */
  function u29LoadImage(button) {
    if (!button || button.dataset.imgState !== "ready") { return; }
    if (!u29ImagesEnabled()) { return; }                 // 渲染之后开关被关掉：点击也不加载
    var info = u29SafeImageUrl(button.dataset.imgHref || "");
    if (!info) { return; }
    button.dataset.imgState = "loading";
    button.disabled = true;
    var note = button.querySelector(".rkb-img-note");
    if (note) { note.textContent = u29ImageNote("loading"); }
    var img = document.createElement("img");
    img.className = "rkb-img-loaded";
    img.alt = String(button.dataset.imgAlt || "");
    img.setAttribute("referrerpolicy", "no-referrer");
    img.setAttribute("decoding", "async");
    var settled = false;
    img.addEventListener("load", function () {
      if (settled) { return; }
      settled = true;
      if (button.parentNode) { button.parentNode.replaceChild(img, button); }
    });
    img.addEventListener("error", function () {
      if (settled) { return; }
      settled = true;
      var failed = u29ImageNode(img.alt || "", info.href, info.host, "failed");
      if (button.parentNode) { button.parentNode.replaceChild(failed, button); }
    });
    img.src = info.href;
  }

  /** U29 D4：开关翻转后就地更新还处于 off / ready 的占位符（不 reload，不预加载）。 */
  function u29SyncImagePlaceholders() {
    var enabled = u29ImagesEnabled();
    var nodes = document.querySelectorAll(".rkb-img");
    for (var i = 0; i < nodes.length; i++) {
      var node = nodes[i];
      var state = node.dataset ? node.dataset.imgState : "";
      if (state !== "off" && state !== "ready") { continue; }
      var wanted = enabled ? "ready" : "off";
      if (state === wanted) { continue; }
      var info = u29SafeImageUrl(node.dataset.imgHref || "");
      if (!info) { continue; }
      var next = u29ImageNode(node.dataset.imgAlt || "", info.href, info.host, wanted);
      if (node.parentNode) { node.parentNode.replaceChild(next, node); }
    }
  }
  (function u29WatchImagePreference() {
    if (typeof MutationObserver !== "function" || !document.documentElement) { return; }
    try {
      new MutationObserver(function () { u29SyncImagePlaceholders(); })
        .observe(document.documentElement,
          { attributes: true, attributeFilter: ["data-chat-images"] });
    } catch (e) { /* 老环境：之后渲染的占位符仍按当时的属性决定；不会预加载 */ }
  }());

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
      // U29：图片 token 排在链接前面（`![alt](url)` 不是链接 + 一个感叹号）。
      var patternSource = "!\\\\[[^\\\\]]*\\\\]\\\\([^)]*\\\\)"
        + "|\\\\*\\\\*[^*]+\\\\*\\\\*|`[^`]+`|\\\\[[^\\\\]]+\\\\]\\\\([^)]*\\\\)";
      var pattern = new RegExp(patternSource, "g");
      var last = 0;
      var match;
      while ((match = pattern.exec(raw)) !== null) {
        if (match.index > last) {
          target.appendChild(document.createTextNode(raw.slice(last, match.index)));
        }
        var token = match[0];
        if (token.slice(0, 2) === "![") {
          // U29 D4：图片 = 占位符。alt / URL 都只是文本；URL 过 `u29SafeImageUrl` 才可能是
          // ready / off，其余一律 blocked（绝不建 <img>，绝不请求）。
          var split = token.indexOf("](");
          var alt = token.slice(2, split);
          var rawUrl = token.slice(split + 2, token.length - 1);
          var info = u29SafeImageUrl(rawUrl);
          if (info) {
            target.appendChild(u29ImageNode(alt, info.href, info.host,
              u29ImagesEnabled() ? "ready" : "off"));
          } else {
            target.appendChild(u29ImageNode(alt, "", "", "blocked"));
          }
        } else if (token.slice(0, 2) === "**") {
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

  // ---- U04-S44：Forks 子页（`repo.forks` 的三种诚实状态） --------------------
  // 帧用一个可空字符串回答「这次读发生了吗」：`capability: "forks_read"` = 读了（空列表就是
  // 平台的「没有 fork」）；`capability: null` = 这个绑定没声明该能力，**没有读**，于是空列表
  // 什么也不主张。页面据此只画三种状态之一，绝不把「不支持」画成「还没有被 fork」。
  function u04ForkHref(url) {
    // fork 在页面上的意义是「点开看看」，所以只接受**网页**地址（https 任意主机 / http 仅
    // loopback）；ssh:// 与 git@ 是 git 的地址，不是浏览器能打开的页面，javascript: / data:
    // 更不是。u04SafeOriginHref 拒绝的（含 javascript:）在这里同样拿不到 href。
    var safe = u04SafeOriginHref(url);
    return /^https?:\\/\\//i.test(safe) ? safe : "";
  }

  function u04RenderForkRows() {
    var host = document.getElementById("fork-rows");
    if (!host) { return; }
    host.textContent = "";
    for (var i = 0; i < u04Forks.rows.length; i++) {
      var fork = u04Forks.rows[i] || {};
      var row = document.createElement("div");
      row.className = "sub-row";
      row.dataset.forkId = String(fork.id || "");
      var mid = document.createElement("div");
      mid.className = "mid";
      var title = document.createElement("span");
      title.className = "title";
      // 名称由数据字段拼出来，不是把 url 塞进 href；两个字段都只进 textContent。
      title.textContent = String(fork.owner || "—") + "/" + String(fork.name || "—");
      var meta = document.createElement("div");
      meta.className = "meta";
      meta.textContent = "fork 于 " + u04Relative(fork.createdAt);
      mid.appendChild(title);
      mid.appendChild(meta);
      row.appendChild(mid);
      var href = u04ForkHref(fork.url);
      var open = document.createElement(href ? "a" : "span");
      open.className = "stat";
      if (href) {
        open.href = href;
        open.setAttribute("rel", "noreferrer noopener");
        open.target = "_blank";
        open.textContent = "在浏览器打开 ↗";
        open.title = String(fork.url || "");
      } else {
        // 不可打开的地址（javascript: / data: / ssh: …）：不写 href，按纯文本说明。
        open.textContent = "地址不可打开";
        open.title = "这个 url 不是可打开的网页地址（只认 https / http loopback），按纯文本显示";
      }
      row.appendChild(open);
      host.appendChild(row);
    }
  }

  function u04RenderForks() {
    var supported = u04Forks.supported;
    var rows = u04Forks.rows.length;
    u04Text("forks-sub", supported
      ? (rows + " 个 fork" + (u04Forks.nextCursor ? "（还有更多）" : ""))
      : "适配器未声明 forks_read（G08）");
    u04Set("forks-unsupported", supported);
    u04Set("forks-empty", !(supported && rows === 0));
    u04Set("forks-more", !(supported && !!u04Forks.nextCursor));
    var box = document.getElementById("forks-box");
    if (box) {
      box.dataset.state = supported ? (rows ? "ready" : "empty") : "unsupported";
      box.dataset.source = supported
        ? "repo.forks · capability:forks_read"
        : "repo.forks · capability:null（G08 / forks_read 未声明）";
    }
    u04RenderForkRows();
  }

  function u04LoadForks() {
    if (!selectedRepoId) { return; }
    var token = ++u04Tokens.forks;
    var repoId = selectedRepoId;
    u04Forks.loading = true;
    u04Forks.loaded = false;
    u04Forks.rows = [];
    u04Forks.nextCursor = null;
    u04Forks.capability = null;
    u04Forks.supported = false;
    u04Text("forks-sub", "正在读取…");
    u04Set("forks-error", true);
    // 换仓库时先把上一家的行与三种状态一起清掉：新仓库的答案回来之前，页面上不能留着旧行。
    u04Set("forks-unsupported", true);
    u04Set("forks-empty", true);
    u04Set("forks-more", true);
    var host = document.getElementById("fork-rows");
    if (host) { host.textContent = ""; }
    var box = document.getElementById("forks-box");
    if (box) { box.dataset.state = "loading"; }
    request("repo.forks", { repoId: repoId }, function (err, data) {
      if (token !== u04Tokens.forks) { return; }
      u04Forks.loading = false;
      if (err) {
        // 第四种状态：读取失败。沿用已有的错误块（带重试），**不**冒充「不支持」或「没有 fork」。
        u04Set("forks-unsupported", true);
        u04Set("forks-empty", true);
        u04Set("forks-more", true);
        u04Text("forks-sub", "读取失败");
        var failed = document.getElementById("forks-box");
        if (failed) { failed.dataset.state = "error"; }
        u04Error("forks", err, u04LoadForks);
        return;
      }
      var payload = data || {};
      u04Forks.capability = typeof payload.capability === "string" ? payload.capability : null;
      u04Forks.supported = u04Forks.capability === "forks_read";
      u04Forks.rows = u04Forks.supported && Array.isArray(payload.forks) ? payload.forks : [];
      u04Forks.nextCursor = payload.nextCursor ? String(payload.nextCursor) : null;
      u04Forks.loaded = true;
      u04RenderForks();
    });
  }

  function u04LoadMoreForks() {
    if (!selectedRepoId || !u04Forks.supported || !u04Forks.nextCursor) { return; }
    var token = u04Tokens.forks;
    var repoId = selectedRepoId;
    var cursor = u04Forks.nextCursor;
    u04Forks.loading = true;
    request("repo.forks", { repoId: repoId, cursor: cursor }, function (err, data) {
      if (token !== u04Tokens.forks) { return; }
      u04Forks.loading = false;
      if (err) { u04Error("forks", err, u04LoadForks); return; }
      var payload = data || {};
      // 续页只追加：能力位不会在同一个绑定上变，但真变了就按新的答案走（不拼旧行）。
      u04Forks.capability = typeof payload.capability === "string" ? payload.capability : null;
      u04Forks.supported = u04Forks.capability === "forks_read";
      if (u04Forks.supported && Array.isArray(payload.forks)) {
        u04Forks.rows = u04Forks.rows.concat(payload.forks);
      }
      u04Forks.nextCursor = payload.nextCursor ? String(payload.nextCursor) : null;
      u04RenderForks();
    });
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
    // U04-S44：forks 与 Insights 的其它数字是两条独立读（`repo.forks` 只对声明了
    // `forks_read` 的绑定有内容）。它们各自带 token，失败也各自如实标出，互不拖累。
    u04LoadForks();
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
    // U04-S44：forks 的续页。按钮只在 `nextCursor` 非空时出现，所以这一个监听就够。
    var forksMore = document.getElementById("forks-more-btn");
    if (forksMore) { forksMore.addEventListener("click", function () { u04LoadMoreForks(); }); }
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

"""
