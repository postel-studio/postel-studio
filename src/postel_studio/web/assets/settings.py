"""设置与创建面：四个居中创建弹窗、派活弹窗、设置弹窗、模型提供商弹窗，
以及 U07/U11/U12 的脚本。由 `assets.py` 按原有截面切开，逐字节原样搬来（C13）。"""

from __future__ import annotations

from typing import Final

STYLE: Final = """\
<style>
  /* U07-S19 · 侧栏密度（服务端把 `data-density` 写在 <html> 上，见 shell.HEAD）。
     舒适是 shell.py 里的出厂行（`padding: 8px; gap: 10px`），这里**不重声明**；
     紧凑只覆盖那四个行类，32px 头像 + 2×5px = 42px 行高（舒适是 48px）。
     选择器比 shell 的 `.cbot` 多一个属性，靠 specificity 赢，不靠加载顺序。 */
  html[data-density="compact"] .cbot,
  html[data-density="compact"] .cgroup,
  html[data-density="compact"] .crepo,
  html[data-density="compact"] .folder-h { padding: 5px 8px; gap: 8px; }
  /* U07-S19 · 显示工具活动。关掉只隐藏工具卡（`.rkb-act`，chat.py 的工具卡类），
     节点仍在 DOM 里、数据不丢——这是一个显示偏好，不是删除行为。 */
  html[data-tool-activity="off"] .rkb-act { display: none; }
  /* U24 §2 D4 · 模型面板里的「环境变量」只读一块：它长得像一行 provider（同一套行高、
     同一个圆角），但**不是**一行——没有编辑/删除、没有密钥，说明写在下面一行小字里。
     上下各留一点距离，让它读起来是"另一级"，不是列表里的第 N 个提供商。 */
  .st-prov-env { margin-top: 8px; border-top: 1px solid var(--line); padding-top: 8px; }
  .st-prov-env .st-prov-row { border: 0; background: transparent; padding-left: 0;
    padding-right: 0; }
  .st-prov-env .st-sub { padding: 2px 0 0; }
  /* U30 · 检查更新：升级命令单独一行，等宽、可换行、可整段选中复制；它不是按钮，也不自动跑。 */
  .st-update-cmd { margin-top: 4px; font-size: 11.5px; word-break: break-all;
    user-select: all; color: var(--fg);
    font-family: var(--mono, ui-monospace, SFMono-Regular, Menlo, monospace); }
  /* U28 · 审批规则：内联表单 / 清除行用 hidden 开关（.st-row 是 display:flex，UA 的 [hidden]
     会被盖掉）；规则行的匹配值允许任意用户文本，长值要能折行。 */
  #st-rule-form[hidden], #st-rule-clear-row[hidden] { display: none; }
  .st-rule-actions { display: flex; gap: 8px; flex: none; }
  .st-rule-row .st-rule-match { margin-left: 6px; color: var(--text); word-break: break-all; }
  /* U27 · 本机身份（通用）与 checkout 上限（工作区）：两行从 M5 死控件变成真控件。
     身份圆点的颜色来自 settings.localIdentity.color（服务端真值，JS 只设 background-color）。 */
  .st-id-dot { display: inline-block; width: 9px; height: 9px; border-radius: 50%;
    margin-right: 6px; background: #3ec5a8; vertical-align: 0; }
  .st-id-fields { display: flex; align-items: center; gap: 8px; margin-top: 6px; }
  .st-id-fields .st-input { min-width: 0; flex: 1; }
  .st-id-color { width: 32px; height: 30px; padding: 0; border: 1px solid var(--line);
    border-radius: 8px; background: var(--bg); cursor: pointer; flex: none; }
  .st-id-color:disabled { opacity: .5; cursor: not-allowed; }
  .st-id-color:focus-visible { outline: 2px solid var(--link); outline-offset: 2px; }
  .st-identity-edit[hidden] { display: none; }
  .st-limit-input { min-width: 84px; width: 84px; flex: none; }
  /* U26 · 数据段（导出 / 导入）：路径框比 .st-select 宽，状态句单独占卡片底部一行；
     它按 `data-state` 变色，成功 / 冲突 / 预检失败三种话不是同一个颜色。 */
  .st-data-path { width: 280px; flex: 0 1 280px; }
  .st-data-note { margin: 0; padding: 10px 16px 12px; border-top: 1px solid var(--field);
    font-size: 11.5px; line-height: 17px; color: var(--muted); white-space: pre-wrap;
    overflow-wrap: anywhere; }
  .st-data-note[data-state="error"], .st-data-note[data-state="refused"] {
    color: var(--danger-text); }
  .st-data-note[data-state="conflict"] { color: var(--text); }
  .st-data-note[data-state="exported"], .st-data-note[data-state="staged"] { color: var(--ok); }
</style>
"""

DIALOGS: Final = """\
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
"""


MODALS: Final = """\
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
                <div class="st-lab"><span class="st-id-dot" id="st-identity-dot"
                    aria-hidden="true"></span>本机身份
                  <div class="st-sub" id="st-identity">local · 仅本机回环，没有远端账户。</div>
                </div>
                <button class="st-btn" type="button" id="st-identity-edit" data-wired="settings"
                        aria-expanded="false" aria-controls="st-identity-form">编辑</button>
              </div>
              <div class="st-row st-identity-edit" id="st-identity-form" hidden>
                <div class="st-lab">显示名称与颜色
                  <div class="st-sub">本机身份只存在这台机器的 settings.json 里，没有远端账户。
                    名称 1–32 个字符，不加首尾空白、不含控制字符。</div>
                  <div class="st-id-fields">
                    <input class="st-input" id="st-identity-name" type="text" maxlength="32"
                           autocomplete="off" spellcheck="false" data-wired="settings"
                           aria-label="本机身份名称" placeholder="给本机身份起个名字">
                    <input class="st-id-color" id="st-identity-color" type="color"
                           data-wired="settings" aria-label="本机身份颜色" value="#3ec5a8">
                  </div>
                </div>
                <button class="st-btn" type="button" id="st-identity-save"
                        data-wired="settings">保存</button>
                <button class="st-btn" type="button" id="st-identity-cancel"
                        data-wired="settings">取消</button>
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
                  <div class="st-sub">紧凑把左栏行高压低 6px；存服务端，刷新后仍是这一档。
                  </div></div>
                <div class="st-seg" id="st-density" role="group" aria-label="侧栏密度">
                  <button type="button" data-density-choice="comfortable"
                          data-wired="settings">舒适</button>
                  <button type="button" data-density-choice="compact"
                          data-wired="settings">紧凑</button>
                </div>
              </div>
              <div class="st-row"><div class="st-lab">语言
                  <div class="st-sub">只影响时间与日期的写法；界面文案仍是简体中文（i18n
                    不在这一版）。</div></div>
                <select class="st-select" id="st-locale" data-wired="settings"
                        aria-label="语言">
                  <option value="zh-CN">简体中文</option>
                  <option value="en">English</option>
                </select>
              </div>
              <div class="st-row"><div class="st-lab">时区
                  <div class="st-sub" id="st-tz-preview">%%WALL_CLOCK_PREVIEW%%</div></div>
                <select class="st-select" id="st-timezone" data-wired="settings"
                        aria-label="时区"></select>
              </div>
            </div>
          </div>
          <div class="st-sec"><div class="st-sec-h">聊天</div>
            <div class="st-card">
              <div class="st-row"><div class="st-lab">按 Enter 发送
                  <div class="st-sub">关掉后 Enter 换行，发送用右侧按钮。</div></div>
                <label class="st-switch">
                  <input type="checkbox" id="st-enter-to-send" data-wired="settings"
                         checked><i></i></label></div>
              <div class="st-row"><div class="st-lab">流式回复
                  <div class="st-sub">关掉后回答在收完后一次出现，不再逐字显示。</div></div>
                <label class="st-switch">
                  <input type="checkbox" id="st-stream-replies" data-wired="settings"
                         checked><i></i></label></div>
              <div class="st-row"><div class="st-lab">显示工具活动
                  <div class="st-sub">关掉只隐藏工具卡，数据还在。</div></div>
                <label class="st-switch">
                  <input type="checkbox" id="st-show-tool-activity" data-wired="settings"
                         checked><i></i></label></div>
              <div class="st-row"><div class="st-lab">自动加载网络图片
                  <div class="st-sub">开启后，Markdown 里的 https 图片先显示域名，点击才加载；
                    内网地址一律不加载。</div></div>
                <label class="st-switch">
                  <input type="checkbox" id="st-auto-load-images"
                         data-wired="settings"><i></i></label>
              </div>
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
                  <div class="st-sub">把一个状态根的用户数据打成可校验的包，或从包里恢复。包里有
                    manifest 与每个文件的 sha256；<b>不含</b> vault、密钥、日志与锁。</div>
                </div>
              </div>
              <div class="st-row">
                <div class="st-lab">导出到
                  <div class="st-sub">绝对路径；留空 = 状态根旁的 .bundles 目录。
                    目标已存在时不会覆盖。</div>
                </div>
                <input class="st-input st-data-path" id="st-data-export-path" type="text"
                       maxlength="4096" autocomplete="off" spellcheck="false"
                       placeholder="留空 = 默认位置" aria-label="导出包保存路径"
                       data-wired="bundle">
                <button class="st-btn" type="button" id="st-data-export"
                        data-wired="bundle">导出数据</button>
              </div>
              <div class="st-row">
                <div class="st-lab">导入包路径
                  <div class="st-sub">先预检（版本、schema、校验和、冲突）再写；
                    预检不通过一个字节都不写。
                    通过后写到状态根旁的 .imports 暂存目录，真正替换由停掉内核后的
                    postel-studio restore 完成。</div>
                </div>
                <input class="st-input st-data-path" id="st-data-import-path" type="text"
                       maxlength="4096" autocomplete="off" spellcheck="false"
                       placeholder="状态根旁的 .bundles 目录里的 .postelbundle 文件"
                       aria-label="导入包路径" data-wired="bundle">
                <button class="st-btn" type="button" id="st-data-import"
                        data-wired="bundle">导入数据</button>
              </div>
              <p class="st-data-note" id="st-data-note" role="status" aria-live="polite"
                 data-state="idle">还没有操作过导出或导入。</p>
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
        <!-- ============ 审批（U28：审批模式 + 自定义规则） ============ -->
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
                  <div class="st-sub">由仓库集成门禁判定（默认 .github/workflows/**、
                    LICENSE、NOTICE、release/**、migrations/**、.env* 等）：
                    命中即需人工集成，审批规则改不了它。</div>
                </div><span class="st-tag">集成时人工</span>
              </div>
              <div class="st-row">
                <div class="st-lab">内置规则
                  <div class="st-sub">只读 Bot 的写入 / 命令拒绝、危险命令、越界路径与网络出口
                    先于任何自定义规则。</div>
                </div><span class="st-tag">不可覆盖</span>
              </div>
            </div>
            <div class="st-card" id="st-approval-rules" data-source="settings.get">
              <div class="st-empty" id="st-approval-rules-empty">还没有自定义规则。</div>
            </div>
            <p class="st-note" id="st-approval-rules-error" role="alert" hidden></p>
            <div class="st-row" id="st-rule-clear-row" hidden>
              <div class="st-lab">已保存的规则无效，未生效。
                <div class="st-sub">修正后保存一条新规则，或先清空。</div>
              </div>
              <button class="st-btn" type="button" id="st-rule-clear"
                      data-wired="approval">清空无效规则</button>
            </div>
            <div class="st-row">
              <div class="st-lab">添加规则
                <div class="st-sub">「拒绝 / 询问」先于内置放行生效；
                  「允许」只在没有内置规则决定时生效。危险命令、越界路径与网络出口
                  不会被「允许」放开。保存后对下一个 run 生效。</div>
              </div>
              <button class="st-btn" type="button" id="st-rule-add"
                      data-wired="approval">添加</button>
            </div>
            <div class="st-card" id="st-rule-form" hidden>
              <div class="st-row">
                <div class="st-lab">效果</div>
                <select class="st-select" id="st-rule-effect" data-wired="approval"
                        aria-label="规则效果">
                  <option value="deny">拒绝</option>
                  <option value="ask">询问</option>
                  <option value="allow">允许</option>
                </select>
              </div>
              <div class="st-row">
                <div class="st-lab">匹配器</div>
                <select class="st-select" id="st-rule-kind" data-wired="approval"
                        aria-label="匹配器类型">
                  <option value="tool">工具名（如 fs.write）</option>
                  <option value="category">工具类别（fs / exec / git）</option>
                  <option value="pathGlob">路径通配（如 docs/**）</option>
                  <option value="commandPattern">命令正则（如 ^git status）</option>
                </select>
              </div>
              <div class="st-row">
                <div class="st-lab">匹配值</div>
                <input class="st-input" id="st-rule-value" type="text" data-wired="approval"
                       aria-label="匹配值" autocomplete="off" spellcheck="false"
                       placeholder="fs.write / fs / docs/** / ^git status">
              </div>
              <div class="st-row">
                <div class="st-lab">规则要一个效果和一个匹配器；保存后写到 settings.json。</div>
                <div class="st-rule-actions">
                  <button class="st-btn" type="button" id="st-rule-cancel"
                          data-wired="approval">取消</button>
                  <button class="st-btn" type="button" id="st-rule-save"
                          data-wired="approval">保存规则</button>
                </div>
              </div>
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
                  <div class="st-sub">本机所有 Bot checkout 的总数上限（1–64）。到顶后
                    worktree.acquire / worktree.create 会拒绝并说明；调高后下一次分配就生效。</div>
                </div>
                <input class="st-input st-limit-input" id="st-checkout-limit" type="number"
                       min="1" max="64" step="1" inputmode="numeric" data-wired="settings"
                       aria-label="checkout 上限">
                <button class="st-btn" type="button" id="st-checkout-limit-save"
                        data-wired="settings">保存</button>
              </div>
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
                <span class="st-mono" id="st-version">%%VERSION%%</span></div>
              <div class="st-row"><div class="st-lab">发布源</div>
                <span class="st-mono">PyPI · postel-studio</span></div>
            </div>
          </div>
          <div class="st-sec"><div class="st-sec-h">更新</div>
            <div class="st-card">
              <div class="st-row">
                <div class="st-lab">检查更新
                  <div class="st-sub" id="st-update-result" role="status" aria-live="polite"
                       data-state="idle">点「检查更新」时才会联网查一次；不后台轮询，也不自动安装。</div>
                  <div class="st-sub st-update-cmd" id="st-update-command" hidden></div>
                </div>
                <button class="st-btn" type="button" id="st-update-check"
                        data-wired="update">检查更新</button>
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
"""


UPDATE_SCRIPT: Final = """\
  // =========================================================================
  // U30 · 检查更新（`#st-update-check` → `app.update.check`）
  //   1. 只在**点击**时发一帧：没有定时器、没有后台轮询、没有打开面板就查。
  //   2. 一个点击 = 一次请求：在途时按钮禁用，且 `updateChecking` 守卫再挡一次。
  //   3. 三态说三种话：有新版（版本 + 升级命令）/ 已是最新 / 查不到（原因）。
  //      「已是最新」只在帧明确回答 up-to-date 时出现；离线、超时、被墙、HTTP 错都不是最新。
  //   4. 不自动安装：命令只给人抄。
  // =========================================================================
  var stUpdateCheck = document.getElementById("st-update-check");
  var stUpdateResult = document.getElementById("st-update-result");
  var stUpdateCommand = document.getElementById("st-update-command");
  var updateChecking = false;
  var UPDATE_UNKNOWN_TEXT = {
    offline: "连不上发布源（离线或网络不可达）。",
    timeout: "发布源在超时前没有回应。",
    blocked: "请求被网络拦截（被墙或代理拒绝）。",
    "http-error": "发布源返回了错误状态。",
    malformed: "发布源返回的内容无法解析成版本号。"
  };

  function updateShow(state, text, command) {
    if (stUpdateResult) {
      stUpdateResult.textContent = String(text);
      stUpdateResult.dataset.state = String(state);
    }
    if (stUpdateCommand) {
      stUpdateCommand.textContent = command ? String(command) : "";
      stUpdateCommand.hidden = !command;
    }
  }

  function updateShowUnknown(reason) {
    var why = UPDATE_UNKNOWN_TEXT[String(reason || "")] || "原因不明。";
    updateShow("unknown", "查不到：" + why, "");
  }

  function updateShowResult(data) {
    var payload = data && typeof data === "object" ? data : {};
    var state = String(payload.state || "");
    var latest = typeof payload.latestVersion === "string" ? payload.latestVersion : "";
    if (state === "update-available" && latest) {
      var command = typeof payload.upgradeCommand === "string" ? payload.upgradeCommand : "";
      if (command) {
        updateShow("update-available", "有新版 " + latest + "。", command);
        return;
      }
      updateShow("unknown", "查不到：内核没有给出升级命令。", "");
      return;
    }
    if (state === "up-to-date") {
      // D4: 「已是最新」 is a claim that needs a well-formed answer — a missing/empty
      // latestVersion is not confirmation, so it falls back to 「查不到」.
      if (latest) {
        updateShow("up-to-date", "已是最新（" + latest + "）。", "");
      } else {
        updateShow("unknown", "查不到：内核没有给出发布版本。", "");
      }
      return;
    }
    if (state === "unknown") {
      updateShowUnknown(payload.reason);
      return;
    }
    updateShow("unknown", "查不到：内核返回了无法识别的结果。", "");
  }

  function updateSetBusy(busy) {
    if (!stUpdateCheck) { return; }
    stUpdateCheck.disabled = busy === true;
    if (busy === true) { stUpdateCheck.setAttribute("aria-busy", "true"); }
    else { stUpdateCheck.removeAttribute("aria-busy"); }
  }

  function checkForUpdate() {
    if (updateChecking) { return; }
    updateChecking = true;
    updateSetBusy(true);
    updateShow("checking", "正在检查更新…", "");
    var id = request("app.update.check", {}, function (err, data) {
      updateChecking = false;
      updateSetBusy(false);
      if (err) {
        updateShow("unknown", "查不到：内核没有回答（" + settingsErrorText(err) + "）。", "");
        return;
      }
      updateShowResult(data);
    });
    if (id === null) {
      updateChecking = false;
      updateSetBusy(false);
      updateShow("unknown", "查不到：内核尚未就绪。", "");
    }
  }

  if (stUpdateCheck) { stUpdateCheck.addEventListener("click", checkForUpdate); }
"""


SCRIPT: Final = (
    """\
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
  // U28：自定义审批规则（审批段的规则列表 + 内联添加表单 + 无效规则提示）。
  var stApprovalRules = document.getElementById("st-approval-rules");
  var stApprovalRulesEmpty = document.getElementById("st-approval-rules-empty");
  var stApprovalRulesError = document.getElementById("st-approval-rules-error");
  var stRuleAdd = document.getElementById("st-rule-add");
  var stRuleForm = document.getElementById("st-rule-form");
  var stRuleEffect = document.getElementById("st-rule-effect");
  var stRuleKind = document.getElementById("st-rule-kind");
  var stRuleValue = document.getElementById("st-rule-value");
  var stRuleSave = document.getElementById("st-rule-save");
  var stRuleCancel = document.getElementById("st-rule-cancel");
  var stRuleClear = document.getElementById("st-rule-clear");
  var stRuleClearRow = document.getElementById("st-rule-clear-row");
  var RULE_EFFECT_TEXT = { allow: "允许", deny: "拒绝", ask: "询问" };
  var RULE_KIND_TEXT = { tool: "工具", category: "类别", pathGlob: "路径",
    commandPattern: "命令正则" };
  // U07-S19：四个偏好键的控件。属性名（data-density / data-locale / data-timezone /
  // data-chat-enter / data-tool-activity）是页面与设置面板之间的唯一接口，
  // 首帧的值由服务端写（render_index 的 %%UI_PREFS%%），这里只负责改。
  var stDensity = document.getElementById("st-density");
  var stLocale = document.getElementById("st-locale");
  var stTimezone = document.getElementById("st-timezone");
  var stTzPreview = document.getElementById("st-tz-preview");
  var stEnterToSend = document.getElementById("st-enter-to-send");
  var stShowToolActivity = document.getElementById("st-show-tool-activity");
  // U27：通用 pane 的本机身份编辑器与 工作区 pane 的 checkout 上限。
  // 两者的真值都只在 settings.get（服务端）里；localStorage 不存任何一样。
  var stIdentityEdit = document.getElementById("st-identity-edit");
  var stIdentityForm = document.getElementById("st-identity-form");
  var stIdentityName = document.getElementById("st-identity-name");
  var stIdentityColor = document.getElementById("st-identity-color");
  var stIdentitySave = document.getElementById("st-identity-save");
  var stIdentityCancel = document.getElementById("st-identity-cancel");
  var stCheckoutLimit = document.getElementById("st-checkout-limit");
  var stCheckoutLimitSave = document.getElementById("st-checkout-limit-save");
  var localIdentity = { name: "local", color: "#3ec5a8" };
  var identityEditing = false;
  // U29：两个原先的 M5 开关现在也是真控件（`chatPreferences.streamReplies` / `autoLoadImages`）。
  var stStreamReplies = document.getElementById("st-stream-replies");
  var stAutoLoadImages = document.getElementById("st-auto-load-images");
  // 常用时区排在下拉最前面（`Intl.supportedValuesOf` 从 Africa/Abidjan 开始，而且**不含**
  // `UTC` 这个别名——用户想选 UTC 时不该找不到它）。老浏览器没有那个 API 时，这份就是全部选项。
  var TZ_COMMON = ["UTC", "Asia/Shanghai", "Asia/Tokyo", "Asia/Singapore", "Europe/London",
    "Europe/Berlin", "America/New_York", "America/Los_Angeles", "Australia/Sydney"];
  // U07-S19：日期写法由内核注入（<meta name="postel-time-patterns">，源头是
  // web/walltime.py 的 TIME_PATTERNS）。服务端用 Python 渲染首帧预览，这里用 Intl 的分段
  // 结果按**同一个 pattern** 组装——所以改时区/语言可以就地重画，格式不会两套。
  var timePatterns = null;
  (function readTimePatterns() {
    var el = document.querySelector('meta[name="postel-time-patterns"]');
    if (!el || !el.content) { return; }
    try {
      var parsed = JSON.parse(el.content);
      if (parsed && typeof parsed === "object") { timePatterns = parsed; }
    } catch (e) { timePatterns = null; }
  }());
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

  // ---- U07-S19：密度 / 语言 / 时区 / 聊天偏好 ----
  //
  // 三条纪律：
  //   1. **首帧由服务端写**：`<html data-density data-locale data-timezone data-chat-enter
  //      data-tool-activity>` 是 render_index 填的（存的是枚举，不需要脚本解析），所以
  //      reload 不会先闪一下舒适密度再跳。这里的函数只负责**改**，不改初值来源。
  //   2. **写穿服务端**：每个控件都走 `saveSettings`（settings.set），应答是唯一真值；
  //      失败时 `renderSettings()` 按服务端值回滚。
  //   3. **语言/时区改完 reload**：时间显示是页面级派生物（服务端 `walltime.format_wall_time`
  //      渲染的预览），重画一次比在客户端再实现一份格式化更诚实（规格 §2 D4）。
  function applyDensity(mode) {
    var chosen = mode === "compact" ? "compact" : "comfortable";
    document.documentElement.setAttribute("data-density", chosen);
    if (stDensity) {
      var buttons = stDensity.querySelectorAll("[data-density-choice]");
      for (var i = 0; i < buttons.length; i++) {
        var on = buttons[i].dataset.densityChoice === chosen;
        buttons[i].classList.toggle("on", on);
        buttons[i].setAttribute("aria-pressed", on ? "true" : "false");
      }
    }
  }

  function currentChatPreferences() {
    var prefs = (currentSettings && currentSettings.chatPreferences) || {};
    return {
      enterToSend: prefs.enterToSend !== false,
      showToolActivity: prefs.showToolActivity !== false,
      streamReplies: prefs.streamReplies !== false,
      autoLoadImages: prefs.autoLoadImages === true
    };
  }

  function applyChatPreferences(prefs) {
    var enterToSend = !(prefs && prefs.enterToSend === false);
    var showToolActivity = !(prefs && prefs.showToolActivity === false);
    var streamReplies = !(prefs && prefs.streamReplies === false);
    var autoLoadImages = !!(prefs && prefs.autoLoadImages === true);
    document.documentElement.setAttribute("data-chat-enter", enterToSend ? "send" : "newline");
    document.documentElement.setAttribute("data-tool-activity",
      showToolActivity ? "on" : "off");
    // U29：这两个属性是 chat.py 的流式守卫与 repo.py 的图片占位符**唯一**读取的偏好；
    // 属性一变，MutationObserver 会让已有的占位符跟着变（off ↔ 可点击），不需要 reload。
    document.documentElement.setAttribute("data-chat-stream", streamReplies ? "on" : "off");
    document.documentElement.setAttribute("data-chat-images", autoLoadImages ? "on" : "off");
    if (stEnterToSend) { stEnterToSend.checked = enterToSend; }
    if (stShowToolActivity) { stShowToolActivity.checked = showToolActivity; }
    if (stStreamReplies) { stStreamReplies.checked = streamReplies; }
    if (stAutoLoadImages) { stAutoLoadImages.checked = autoLoadImages; }
  }

  // 时区下拉的选项来自浏览器自己的 IANA 列表（与内核 `zoneinfo` 同名）；存的值不在列表里
  // 就补一条——下拉不能因为浏览器列表旧一点就显示不出服务端的值。
  function timezoneNames() {
    var names = TZ_COMMON.slice();
    try {
      if (typeof Intl.supportedValuesOf === "function") {
        var list = Intl.supportedValuesOf("timeZone") || [];
        for (var i = 0; i < list.length; i++) {
          if (names.indexOf(list[i]) < 0) { names.push(list[i]); }
        }
        return names;
      }
    } catch (e) { /* 老浏览器：落到短名单 */ }
    return names;
  }

  function fillTimezoneOptions(selected) {
    if (!stTimezone) { return; }
    var names = timezoneNames();
    if (selected && names.indexOf(selected) < 0) { names = [selected].concat(names); }
    stTimezone.textContent = "";
    for (var i = 0; i < names.length; i++) {
      var option = document.createElement("option");
      option.value = names[i];
      option.textContent = names[i];
      stTimezone.appendChild(option);
    }
    if (selected) { stTimezone.value = selected; }
  }

  // 页面侧的 date/time 组装：Intl 只负责"这一秒在目标时区是哪一年哪一月哪一日几点"，
  // 拼给用户看的**写法**来自内核对同一个 pattern 的定义。
  function formatWallTime(epochSeconds) {
    if (!timePatterns) { return ""; }
    var zone = document.documentElement.getAttribute("data-timezone") || "";
    var locale = document.documentElement.getAttribute("data-locale") || "zh-CN";
    var pattern = timePatterns[locale] || timePatterns["zh-CN"];
    if (!zone || !pattern) { return ""; }
    var parts = {};
    try {
      var moment = new Date(Number(epochSeconds) * 1000);
      var base = { timeZone: zone, year: "numeric", month: "numeric", day: "numeric",
        hour: "2-digit", minute: "2-digit", hourCycle: "h23" };
      var list = new Intl.DateTimeFormat("en-US", base).formatToParts(moment);
      for (var i = 0; i < list.length; i++) { parts[list[i].type] = list[i].value; }
      parts.month_name = new Intl.DateTimeFormat("en-US", { timeZone: zone, month: "short" })
        .format(moment);
    } catch (e) {
      return "";   // 时区/Intl 不可用：保留服务端渲染的那一行，不写半句
    }
    var out = pattern;
    var names = ["year", "month_name", "month", "day", "hour", "minute"];
    for (var k = 0; k < names.length; k++) {
      out = out.split("{" + names[k] + "}").join(parts[names[k]] || "");
    }
    return out;
  }

  function renderTimePreview() {
    if (!stTzPreview) { return; }
    var formatted = formatWallTime(Date.now() / 1000);
    if (!formatted) { return; }
    var zone = document.documentElement.getAttribute("data-timezone") || "";
    stTzPreview.textContent = "现在：" + formatted + "（" + zone + "）";
  }

  // 按 Enter 发送：**捕获阶段**的 seam。chat.py 的 composer 把 keydown 绑在输入框自己身上，
  // 关掉这个偏好时在 document 的捕获阶段截住 Enter（Shift/输入法组字不拦），
  // 于是那个 handler 收不到，textarea 的默认行为——换行——发生。开启时这里什么也不做。
  // 这是本切片唯一一处"跨模块"的接线：偏好属于设置面板，消费点只有一次按键。
  // **chat.py 哪天自己读这个偏好，就删掉这段**（两个实现比一个 seam 更糟）。
  (function bindEnterPreference() {
    document.addEventListener("keydown", function (ev) {
      if (ev.key !== "Enter" || ev.shiftKey || ev.isComposing) { return; }
      var target = ev.target;
      if (!target || (target.id !== "rkc-input" && target.id !== "grp-input")) { return; }
      if (document.documentElement.getAttribute("data-chat-enter") === "newline") {
        ev.stopPropagation();
      }
    }, true);
  }());

  if (stDensity) {
    stDensity.addEventListener("click", function (ev) {
      var btn = ev.target && ev.target.closest
        ? ev.target.closest("[data-density-choice]") : null;
      if (!btn || btn.disabled) { return; }
      if (!settingsWritable) {
        setSettingsNote("连接未就绪：密度只在本页生效，没有保存到服务端。", "error");
        return;
      }
      var chosen = btn.dataset.densityChoice === "compact" ? "compact" : "comfortable";
      var previous = document.documentElement.getAttribute("data-density");
      applyDensity(chosen);
      saveSettings({ density: chosen }, function (ok) {
        if (!ok) { applyDensity(previous); }
      });
    });
  }

  function saveDisplayPreference(patch) {
    if (!settingsWritable || settingsSaving) { return; }
    // 成功时 `saveSettings` 会用应答调 `renderSettings()`：属性与预览都在那里按服务端值重画；
    // 失败也已回滚。这里不需要再跳一次页面（也就不会把用户的滚动位置/面板状态丢掉）。
    saveSettings(patch);
  }

  if (stLocale) {
    stLocale.addEventListener("change", function () {
      saveDisplayPreference({ locale: stLocale.value === "en" ? "en" : "zh-CN" });
    });
  }

  if (stTimezone) {
    stTimezone.addEventListener("change", function () {
      var chosen = String(stTimezone.value || "");
      if (!chosen) { return; }
      saveDisplayPreference({ timezone: chosen });
    });
  }

  function toggleChatPreference(key, checked) {
    if (!settingsWritable || settingsSaving) { return; }
    var prefs = currentChatPreferences();
    prefs[key] = !!checked;
    var previous = currentChatPreferences();
    applyChatPreferences(prefs);
    saveSettings({ chatPreferences: prefs }, function (ok) {
      if (!ok) { applyChatPreferences(previous); }
    });
  }

  if (stEnterToSend) {
    stEnterToSend.addEventListener("change", function () {
      toggleChatPreference("enterToSend", stEnterToSend.checked);
    });
  }

  if (stShowToolActivity) {
    stShowToolActivity.addEventListener("change", function () {
      toggleChatPreference("showToolActivity", stShowToolActivity.checked);
    });
  }

  // U29：两个原 M5 开关走同一条写路径（整份四键对象 → settings.set，应答是唯一真值）。
  if (stStreamReplies) {
    stStreamReplies.addEventListener("change", function () {
      toggleChatPreference("streamReplies", stStreamReplies.checked);
    });
  }

  if (stAutoLoadImages) {
    stAutoLoadImages.addEventListener("change", function () {
      toggleChatPreference("autoLoadImages", stAutoLoadImages.checked);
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

  // ---- U27：本机身份（通用 pane）+ checkout 上限（工作区 pane）----
  //
  // 两条纪律：
  //   1. 真值只在 `settings.get` / `settings.set` 里。`localIdentity` 是 {name, color} 一个对象，
  //      `checkoutLimit` 是一个整数；页面写出去的就是用户输入的值，服务端拒绝就把控件回滚成
  //      服务端的值（`renderSettings` 每帧都跑）——不在客户端夹紧、不静默 trim。
  //   2. 保存失败时 `#st-note` 显示服务端那句静态校验文案（`onMessage` 传下来的第三个回调参数，
  //      例如「checkoutLimit 必须是 1 到 64 之间的整数」）；没有就退回按码映射的文案。分支只
  //      认 err（码），文案只进 textContent。
  function readLocalIdentity(settings) {
    var id = settings && settings.localIdentity;
    var name = id && typeof id.name === "string" && id.name ? id.name : "local";
    var color = id && typeof id.color === "string" && /^#[0-9A-Fa-f]{6}$/.test(id.color)
      ? id.color : "#3ec5a8";
    return { name: name, color: color };
  }

  function renderIdentity() {
    var text = document.getElementById("st-identity");
    if (text) { text.textContent = localIdentity.name + " · 仅本机回环，没有远端账户。"; }
    var dot = document.getElementById("st-identity-dot");
    if (dot) { dot.style.backgroundColor = localIdentity.color; }
    // 编辑中不覆盖草稿：保存失败时草稿要留在输入框里（服务端值仍在 localIdentity / 文案上）。
    if (!identityEditing) {
      if (stIdentityName) { stIdentityName.value = localIdentity.name; }
      if (stIdentityColor) { stIdentityColor.value = localIdentity.color; }
    }
  }

  function openIdentityEditor() {
    if (!stIdentityForm) { return; }
    identityEditing = true;
    if (stIdentityName) { stIdentityName.value = localIdentity.name; }
    if (stIdentityColor) { stIdentityColor.value = localIdentity.color; }
    stIdentityForm.hidden = false;
    if (stIdentityEdit) { stIdentityEdit.setAttribute("aria-expanded", "true"); }
    if (stIdentityName) { stIdentityName.focus(); }
  }

  function closeIdentityEditor() {
    identityEditing = false;
    if (stIdentityForm) { stIdentityForm.hidden = true; }
    if (stIdentityEdit) { stIdentityEdit.setAttribute("aria-expanded", "false"); }
  }

  function saveIdentity() {
    if (!settingsWritable || settingsSaving) { return; }
    var name = stIdentityName ? String(stIdentityName.value) : "";
    var color = stIdentityColor ? String(stIdentityColor.value) : "";
    saveSettings({ localIdentity: { name: name, color: color } }, function (ok) {
      if (ok) { closeIdentityEditor(); }
    });
  }

  function saveCheckoutLimit() {
    if (!settingsWritable || settingsSaving || !stCheckoutLimit) { return; }
    var raw = String(stCheckoutLimit.value || "");
    // 空 / 非数字原样变成 null 交给服务端拒绝（不在这里猜一个默认值）；服务端要的是整数。
    var value = raw === "" ? null : Number(raw);
    saveSettings({ checkoutLimit: value });
  }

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
    // U28：规则段的控件（添加表单 / 清除行 / 每行的删除按钮）跟其余真控件同一把闸。
    if (stRuleAdd) { stRuleAdd.disabled = !ok; }
    if (stRuleSave) { stRuleSave.disabled = !ok; }
    if (stRuleCancel) { stRuleCancel.disabled = !ok; }
    if (stRuleClear) { stRuleClear.disabled = !ok; }
    if (stRuleEffect) { stRuleEffect.disabled = !ok; }
    if (stRuleKind) { stRuleKind.disabled = !ok; }
    if (stRuleValue) { stRuleValue.disabled = !ok; }
    if (stApprovalRules) {
      var ruleButtons = stApprovalRules.querySelectorAll("[data-rule-remove]");
      for (var rb = 0; rb < ruleButtons.length; rb++) { ruleButtons[rb].disabled = !ok; }
    }
    // U07-S19：密度 / 语言 / 时区 / 两个聊天开关与其余真控件同一把闸。
    if (stDensity) {
      var densityButtons = stDensity.querySelectorAll("button");
      for (var d = 0; d < densityButtons.length; d++) { densityButtons[d].disabled = !ok; }
    }
    if (stLocale) { stLocale.disabled = !ok; }
    if (stTimezone) { stTimezone.disabled = !ok; }
    // 开关的禁用态在 `.st-switch.disabled`（opacity/cursor）上；只改 input.disabled 会让它
    // 看起来还能点。
    // U29：两个新开关与 Enter / 工具活动同一把闸（断连 / 保存中 / 还没拿到服务端值 → 禁用）。
    var chatBoxes = [stEnterToSend, stShowToolActivity, stStreamReplies, stAutoLoadImages];
    for (var c = 0; c < chatBoxes.length; c++) {
      if (!chatBoxes[c]) { continue; }
      chatBoxes[c].disabled = !ok;
      var chatSwitch = chatBoxes[c].closest(".st-switch");
      if (chatSwitch) { chatSwitch.classList.toggle("disabled", !ok); }
    }
    // U27：本机身份的编辑按钮 / 草稿字段 / 保存 / 取消与 checkout 上限同一把闸。
    if (stIdentityEdit) { stIdentityEdit.disabled = !ok; }
    if (stIdentityName) { stIdentityName.disabled = !ok; }
    if (stIdentityColor) { stIdentityColor.disabled = !ok; }
    if (stIdentitySave) { stIdentitySave.disabled = !ok; }
    if (stIdentityCancel) { stIdentityCancel.disabled = !ok; }
    if (stCheckoutLimit) { stCheckoutLimit.disabled = !ok; }
    if (stCheckoutLimitSave) { stCheckoutLimitSave.disabled = !ok; }
    if (stRepoPolicies) {
      var rows = stRepoPolicies.querySelectorAll("button");
      for (var j = 0; j < rows.length; j++) {
        // M5 一行都没有按钮；这里只碰真控件（评审策略段）。
        if (rows[j].dataset.wired === "repo.update") { rows[j].disabled = !ok; }
      }
    }
    if (stCharterOpen) { stCharterOpen.disabled = !(ok && memoryBotId); }
  }

  // ---- U28：自定义审批规则（设置 → 审批）----
  //
  // 服务端是唯一事实：`currentSettings.approvalRules` 是数组，每次 settings.get / set 的应答都
  // 重画这里的行。添加 / 删除都把**整个下一个数组**交给 saveSettings（settings.set
  // {approvalRules: next}），失败时 #st-note 报错、列表回到服务端值——不做乐观行。
  // 规则里的用户文本只进 textContent；匹配器文本是「工具 = fs.write · 路径 = docs/**」。
  function currentApprovalRules() {
    var list = currentSettings && currentSettings.approvalRules;
    return Array.isArray(list) ? list : [];
  }

  function ruleMatcherText(rule) {
    var kinds = ["tool", "category", "pathGlob", "commandPattern"];
    var parts = [];
    for (var i = 0; i < kinds.length; i++) {
      var kind = kinds[i];
      var value = rule && typeof rule[kind] === "string" ? rule[kind] : "";
      if (value) { parts.push(RULE_KIND_TEXT[kind] + " = " + value); }
    }
    return parts.join(" · ") || "（没有匹配器）";
  }

  function renderApprovalRules() {
    if (!stApprovalRules) { return; }
    var rules = currentApprovalRules();
    var old = stApprovalRules.querySelectorAll(".st-rule-row");
    for (var r = 0; r < old.length; r++) {
      if (old[r].parentNode) { old[r].parentNode.removeChild(old[r]); }
    }
    if (stApprovalRulesEmpty) { stApprovalRulesEmpty.hidden = rules.length > 0; }
    for (var i = 0; i < rules.length; i++) {
      var rule = rules[i] && typeof rules[i] === "object" ? rules[i] : {};
      var row = document.createElement("div");
      row.className = "st-row st-rule-row";
      row.setAttribute("data-rule-index", String(i));
      var lab = document.createElement("div");
      lab.className = "st-lab";
      var tag = document.createElement("span");
      tag.className = "st-tag";
      tag.textContent = RULE_EFFECT_TEXT[rule.effect] || "拒绝";
      var match = document.createElement("span");
      match.className = "st-rule-match";
      match.textContent = ruleMatcherText(rule);
      lab.appendChild(tag);
      lab.appendChild(match);
      var remove = document.createElement("button");
      remove.className = "st-btn";
      remove.type = "button";
      remove.setAttribute("data-wired", "approval");
      remove.setAttribute("data-rule-remove", String(i));
      remove.setAttribute("aria-label", "删除第 " + (i + 1) + " 条规则");
      remove.textContent = "删除";
      row.appendChild(lab);
      row.appendChild(remove);
      stApprovalRules.appendChild(row);
    }
    var problem = currentSettings && typeof currentSettings.approvalRulesError === "string"
      ? currentSettings.approvalRulesError : "";
    if (stApprovalRulesError) {
      stApprovalRulesError.textContent = problem ? "已保存的规则无效，未生效：" + problem : "";
      stApprovalRulesError.hidden = !problem;
    }
    if (stRuleClearRow) { stRuleClearRow.hidden = !problem; }
  }

  function hideRuleForm() {
    if (stRuleForm) { stRuleForm.hidden = true; }
    if (stRuleValue) { stRuleValue.value = ""; }
  }

  function saveApprovalRules(next, done) {
    if (!settingsWritable || settingsSaving) { return; }
    saveSettings({ approvalRules: next }, done);
  }

  if (stRuleAdd) {
    stRuleAdd.addEventListener("click", function () {
      if (!settingsWritable || settingsSaving || !stRuleForm) { return; }
      stRuleForm.hidden = !stRuleForm.hidden;
      if (!stRuleForm.hidden && stRuleValue) { stRuleValue.focus(); }
    });
  }

  if (stRuleCancel) { stRuleCancel.addEventListener("click", hideRuleForm); }

  if (stRuleSave) {
    stRuleSave.addEventListener("click", function () {
      if (!settingsWritable || settingsSaving) { return; }
      var effect = stRuleEffect ? String(stRuleEffect.value || "") : "";
      var kind = stRuleKind ? String(stRuleKind.value || "") : "";
      var value = stRuleValue ? String(stRuleValue.value || "").trim() : "";
      if (!effect || !kind || !value) {
        setSettingsNote("规则需要效果和一个非空的匹配值。", "error");
        return;
      }
      if (["tool", "category", "pathGlob", "commandPattern"].indexOf(kind) < 0) { return; }
      var rule = { effect: effect };
      rule[kind] = value;
      var next = currentApprovalRules().concat([rule]);
      saveApprovalRules(next, function (ok) { if (ok) { hideRuleForm(); } });
    });
  }

  if (stRuleClear) {
    stRuleClear.addEventListener("click", function () { saveApprovalRules([]); });
  }

  if (stApprovalRules) {
    stApprovalRules.addEventListener("click", function (ev) {
      var btn = ev.target && ev.target.closest ? ev.target.closest("[data-rule-remove]") : null;
      if (!btn || btn.disabled) { return; }
      if (!settingsWritable || settingsSaving) { return; }
      var at = Number(btn.getAttribute("data-rule-remove"));
      var rules = currentApprovalRules();
      if (!(at >= 0 && at < rules.length)) { return; }
      saveApprovalRules(rules.slice(0, at).concat(rules.slice(at + 1)));
    });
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
    // U07-S19：四个偏好键的服务端真值。密度/聊天偏好是 `<html>` 属性（首帧已由服务端写，
    // 这里只是把它和控件对齐），语言/时区是下拉的取值。
    applyDensity(settings.density === "compact" ? "compact" : "comfortable");
    applyChatPreferences(currentChatPreferences());
    var chosenLocale = settings.locale === "en" ? "en" : "zh-CN";
    document.documentElement.setAttribute("data-locale", chosenLocale);
    if (stLocale) { stLocale.value = chosenLocale; }
    if (stTimezone) {
      if (!stTimezone.options.length) { fillTimezoneOptions(null); }
      var zone = typeof settings.timezone === "string" ? settings.timezone : "";
      if (zone && stTimezone.querySelector('option[value="' + zone.replace(/"/g, '\\"') + '"]')
          === null) {
        var extra = document.createElement("option");
        extra.value = zone;
        extra.textContent = zone;
        stTimezone.appendChild(extra);
      }
      stTimezone.value = zone;
      if (zone) { document.documentElement.setAttribute("data-timezone", zone); }
    }
    renderTimePreview();
    if (stApproval) {
      var segs = stApproval.querySelectorAll("[data-approval]");
      for (var i = 0; i < segs.length; i++) {
        var on = segs[i].dataset.approval === mode;
        segs[i].classList.toggle("on", on);
        segs[i].setAttribute("aria-pressed", on ? "true" : "false");
      }
      stApproval.setAttribute("data-mode", mode);
    }
    renderApprovalRules();
    if (stVersion) { stVersion.textContent = metaVersion; }
    if (stNavFoot) { stNavFoot.textContent = "Postel Studio · " + metaVersion; }
    // U27：本机身份与 checkout 上限的服务端真值。`localIdentity` 的 name 进 #st-identity 文案、
    // color 进圆点；`checkoutLimit` 进数字输入。这里的 8 只是"服务端没给数字"时的显示缺省
    // （settings.get 总会给），不是第二个校验器。
    localIdentity = readLocalIdentity(settings);
    renderIdentity();
    if (stCheckoutLimit) {
      var limit = typeof settings.checkoutLimit === "number" ? settings.checkoutLimit : 8;
      stCheckoutLimit.value = String(limit);
    }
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
    // U27：回调签名保持 `(err, data)` 不变——`tests/reverse_checks/web_ui.py` 的 U07 #1 注入锚点
    // 逐字钉着这一行。服务端的静态校验句是 `onMessage` 传的第 3 个参数，用 `arguments[2]` 取。
    request("settings.set", patch, function (err, data) {
      var message = arguments[2];
      if (err) {
        setSettingsBusy(false);
        // U27：服务端的静态校验句（例如 checkoutLimit 的范围）优先；没有就退回按码映射的文案。
        var detail = message ? String(message) : settingsErrorText(err);
        setSettingsNote("保存失败：" + detail, "error");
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

  // U27：本机身份编辑器 + checkout 上限的绑定。取消 = 丢掉草稿并重新按服务端值渲染。
  if (stIdentityEdit) {
    stIdentityEdit.addEventListener("click", function () { openIdentityEditor(); });
  }
  if (stIdentityCancel) {
    stIdentityCancel.addEventListener("click", function () {
      closeIdentityEditor();
      renderIdentity();
    });
  }
  if (stIdentitySave) { stIdentitySave.addEventListener("click", saveIdentity); }
  if (stIdentityName) {
    stIdentityName.addEventListener("keydown", function (ev) {
      if (ev.key === "Enter") { ev.preventDefault(); saveIdentity(); }
    });
  }
  if (stCheckoutLimitSave) {
    stCheckoutLimitSave.addEventListener("click", saveCheckoutLimit);
  }
  if (stCheckoutLimit) {
    stCheckoutLimit.addEventListener("keydown", function (ev) {
      if (ev.key === "Enter") { ev.preventDefault(); saveCheckoutLimit(); }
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
    closeIdentityEditor();       // U27：重开面板从服务端值开始，不留上一次的草稿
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
  // U24 §2 D4：`provider.list.environment` —— D08 D5 的第三级（环境变量）的只读投影。
  // `null` = 还没读到；对象 = 最近一次应答。它**不是**一行 provider：没有 id，不能编辑/删除，
  // 也不会被写进数据库（§2 D5 #1）。密钥在这里只有一个布尔值和一个变量名。
  var providerEnv = null;

  /** 环境变量这一级现在能不能让一跑跑起来（与内核的 `ProviderConfig.available` 同一个判据）。 */
  function providerEnvUsable() {
    return Boolean(providerEnv && providerEnv.configured === true);
  }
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
      providerEnv = null;          // 读失败不保留上一次的环境变量投影（宁可不说）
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
    // U24 §2 D4：环境变量那一级由**内核**报告（`ProviderConfig.available` 同一判据），
    // 页面不自己读环境、也不把它变成一行 provider。
    providerEnv = data && data.environment && typeof data.environment === "object"
      ? data.environment : null;
    if (!providerRows.length && !providerEnvUsable()) {
      var empty = pvText("div", "st-empty", "还没有模型提供商。点下面的虚线按钮添加一个。");
      empty.dataset.state = "empty";
      stProviders.appendChild(empty);
      var envHint = providerEnvNamesText();
      if (envHint) {
        var hint = pvText("div", "st-sub", envHint);
        hint.dataset.providerEnvHint = "1";
        stProviders.appendChild(hint);
      }
    } else {
      for (var i = 0; i < providerRows.length; i++) {
        stProviders.appendChild(providerRow(providerRows[i]));
        if (pvConfirmId && String(providerRows[i].providerId) === pvConfirmId) {
          stProviders.appendChild(providerConfirmRow(providerRows[i]));
        }
      }
    }
    if (providerEnvUsable()) { stProviders.appendChild(providerEnvBlock()); }
    renderDefaultModelSelect();
    setSettingsBusy(settingsSaving);
  }

  /** 「另一条路」的文案：内核告诉我们到底是哪几个变量（`environment.names`），页面不写第二份。 */
  function providerEnvNamesText() {
    var names = providerEnv && Array.isArray(providerEnv.names) ? providerEnv.names : [];
    if (!names.length) { return ""; }
    return "也可以不登记提供商：设置 " + names.join(" / ")
      + " 中的任意一个，内核就会直接从环境变量解析模型与凭据。";
  }

  /** U24 §2 D4：环境变量这一级的**只读一行** + 一句说明。
   *
   * 没有 编辑/删除（它不在数据库里，删了也不会消失），没有密钥（帧里只有 `keyPresent` 与
   * 变量名），地址只到 host（C05：`POSTEL_BASE_URL` 可能带 user:password@）。 */
  function providerEnvBlock() {
    var env = providerEnv || {};
    var row = pvText("div", "st-prov-row");
    row.dataset.providerRow = "env";      // 块上的 `data-provider-env` 才是**这一块**的标记
    row.appendChild(pvText("span", "st-prov-name", "环境变量"));
    var state = env.keyPresent ? "ok" : "missing";
    var dot = pvText("span", "st-dot");
    dot.dataset.key = state;
    dot.setAttribute("role", "img");
    dot.setAttribute("aria-label", KEY_STATE_TEXT[state]);
    dot.title = KEY_STATE_TEXT[state];
    row.appendChild(dot);
    row.appendChild(pvText("span", "st-tag", "只读"));
    row.appendChild(pvText("span", "st-prov-spacer"));
    var bits = [];
    if (env.model) { bits.push(String(env.model)); }
    if (env.provider) { bits.push(String(env.provider)); }
    if (env.host) { bits.push(String(env.host)); }
    row.appendChild(pvText("span", "st-prov-meta", bits.join(" · ")));
    var box = pvText("div", "st-prov-env");
    box.dataset.providerEnv = "1";
    box.appendChild(row);
    var source = env.keySource ? String(env.keySource) : "";
    var note = source
      ? "这一级来自环境变量（密钥由 " + source + " 提供），所以没有登记提供商也能跑。"
      : "这一级来自环境变量，所以没有登记提供商也能跑。";
    note += providerRows.length
      ? "一跑的顺序是：Bot 固定 → 默认模型 → 环境变量，有可用的登记提供商时不会走到它。"
      : "它不进数据库，也不能在这里改或删；想管多套端点就添加一个提供商。";
    box.appendChild(pvText("div", "st-sub", note));
    return box;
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
    envTitle: "模型来自环境变量",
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
    envTail: "（环境变量）",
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
    // U24 §2 D4：D08 D5 的第三级。环境变量现在是**看得见**的一级，所以右栏这一行也不许再在
    // 它可用时说「还没有模型提供商」——顺序与内核完全一致：Bot 固定 → 默认 → 环境。
    if (providerEnvUsable()) {
      return {
        providerId: String(providerEnv.provider || ""),
        modelId: String(providerEnv.model || ""),
        source: "env"
      };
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
    if (mpProviders.length === 0 && !providerEnvUsable()) { return MP_UI.noProvidersShort; }
    var eff = mpEffective();
    if (eff.source === "none") { return MP_UI.unset; }
    var label = mpModelLabel(eff.providerId, eff.modelId) || eff.modelId || MP_UI.unset;
    if (eff.source === "bot") { return label + MP_UI.botPinnedTail; }
    return eff.source === "env" ? label + MP_UI.envTail : label;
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
        providerEnv = null;      // 读失败不保留上一次的投影：宁可不说，也不说旧的
      } else {
        var payload = data && typeof data === "object" ? data : {};
        mpProviders = Array.isArray(payload.providers) ? payload.providers : [];
        providerEnv = payload.environment && typeof payload.environment === "object"
          ? payload.environment : null;      // U24 §2 D4：面板与设置页读同一帧的那一个字段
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
    var blocked = mpProviders !== null && !providerEnvUsable() && (mpProviders.length === 0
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
  /** U24 §2 D4：环境变量这一级的说明——名字来自 `environment.names`，模型来自同一帧。 */
  function mpEnvBody() {
    var env = providerEnv || {};
    var who = [];
    if (env.provider) { who.push(String(env.provider)); }
    if (env.model) { who.push(String(env.model)); }
    var line = who.length ? who.join(" / ") + "。" : "";
    line += env.keySource ? "密钥由 " + String(env.keySource) + " 提供；"
      : "密钥来自环境变量；";
    line += "它不进数据库，也不能在这里改或删。";
    return line;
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
    // U24 §2 D4：环境变量可用时「还没有模型提供商」是**假的**——改说这一级在哪、怎么改。
    if (mpProviders.length === 0 && providerEnvUsable()) {
      var envBox = mpEmptyBox("");
      var envTitle = document.createElement("div");
      envTitle.className = "t2";
      envTitle.textContent = MP_UI.envTitle;
      envBox.appendChild(envTitle);
      envBox.appendChild(mpEmptyBox(mpEnvBody()));
      mpList.appendChild(envBox);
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

  // =========================================================================
  // U26（issue #167）· 导出 / 导入：可校验的状态包（设置 → 通用 → 数据）
  //
  // 三条纪律（规格 docs/design/issues/U26-data-bundle.md §4 D4/D5/D8）：
  //   1. **事实只有一套**：导出走 `bundle.export`（D05 的 backup + manifest 装进 zip）；
  //      导入先 `bundle.import.inspect` 预检，再 `bundle.import` 写状态根旁的暂存目录。
  //   2. **不热替换运行中的状态根**（D05 D1）：成功只说「已校验并暂存 + restore 命令」，
  //      用户停掉内核后自己运行它；绝不把「暂存」说成「已经恢复」。
  //   3. **每种结局都有一句话**（成功 / 预检失败带原因 / 冲突待确认 / 断连 / 失败），写进
  //      `#st-data-note`（设置模块不 toast，U07 的既有约定）；`data-state` / `data-path`
  //      是给浏览器验收读的合同。
  // =========================================================================
  var stDataExport = document.getElementById("st-data-export");
  var stDataExportPath = document.getElementById("st-data-export-path");
  var stDataImport = document.getElementById("st-data-import");
  var stDataImportPath = document.getElementById("st-data-import-path");
  var stDataNote = document.getElementById("st-data-note");
  var dataBusy = false;
  var dataConfirmPath = null;   // 已经看过冲突提示、等第二次点击确认的那一个路径

  function setDataNote(state, text) {
    if (!stDataNote) { return; }
    stDataNote.dataset.state = state;
    stDataNote.textContent = text;
  }

  function dataConflictText() {
    return "本地已有数据；确认后才会继续（恢复时旧状态会被搬开，不删除）";
  }

  function dataBusySet(on) {
    dataBusy = on;
    if (stDataExport) { stDataExport.disabled = on; }
    if (stDataImport) { stDataImport.disabled = on; }
  }

  function dataExportClick() {
    if (dataBusy) { return; }
    var raw = stDataExportPath ? String(stDataExportPath.value || "").trim() : "";
    var params = {};
    if (raw) { params.path = raw; }
    dataBusySet(true);
    if (stDataNote) { stDataNote.dataset.path = ""; }
    setDataNote("busy", "正在导出数据包…");
    var id = request("bundle.export", params, function (err, data) {
      dataBusySet(false);
      if (err) {
        setDataNote("error", "导出失败：" + settingsErrorText(err) + "。没有生成文件。");
        return;
      }
      var path = data && typeof data.path === "string" ? data.path : "";
      var count = data && Array.isArray(data.files) ? data.files.length : 0;
      var digest = data && typeof data.sha256 === "string" ? data.sha256.slice(0, 16) : "";
      if (stDataNote) { stDataNote.dataset.path = path; }
      setDataNote("exported", "已导出：" + path + "（" + count + " 个文件，"
        + String(data && data.bytes) + " 字节，sha256 " + digest
        + "…）。包里有 manifest 与每个文件的 sha256；不含 vault、密钥、日志与锁。");
    });
    if (id === null) {
      dataBusySet(false);
      setDataNote("error", "连接未就绪：导出没有发出，没有生成文件。");
    }
  }

  function dataImportClick() {
    if (dataBusy) { return; }
    var path = stDataImportPath ? String(stDataImportPath.value || "").trim() : "";
    if (!path) {
      setDataNote("error", "先填写数据包的绝对路径。");
      return;
    }
    var confirmed = dataConfirmPath === path;
    dataBusySet(true);
    setDataNote("busy", "正在预检数据包（版本、schema、校验和、冲突）…");
    var id = request("bundle.import.inspect", { path: path }, function (err, report) {
      if (err) {
        dataBusySet(false);
        dataConfirmPath = null;
        setDataNote("refused", "预检未通过：" + settingsErrorText(err)
          + "。没有写入任何文件。");
        return;
      }
      if (!report || report.valid !== true) {
        dataBusySet(false);
        dataConfirmPath = null;
        var code = report && report.code ? String(report.code) : "INTERNAL";
        var why = settingsErrorText(code);
        var detail = report && typeof report.reason === "string" ? report.reason : "";
        if (detail && detail !== why) { why += "（" + detail + "）"; }
        setDataNote("refused", "预检未通过：" + why + "。没有写入任何文件。");
        return;
      }
      var conflicts = report && Array.isArray(report.conflicts)
        ? report.conflicts.map(String) : [];
      if (conflicts.length && !confirmed) {
        dataBusySet(false);
        dataConfirmPath = path;
        var shown = conflicts.slice(0, 6).join("、");
        if (conflicts.length > 6) { shown += " 等 " + conflicts.length + " 项"; }
        setDataNote("conflict", "本地已有数据：" + shown
          + "。再点一次「导入数据」确认：恢复时这些旧数据会被搬开（不删除）。");
        return;
      }
      setDataNote("busy", "预检通过，正在写入暂存目录…");
      var written = request("bundle.import", { path: path, confirm: confirmed },
        function (err2, data) {
          dataBusySet(false);
          dataConfirmPath = null;
          if (err2) {
            var why2 = err2 === "BUNDLE_CONFLICT" ? dataConflictText() : settingsErrorText(err2);
            setDataNote("error", "导入没有执行：" + why2 + "。没有写入任何文件。");
            return;
          }
          var staged = data && typeof data.path === "string" ? data.path : "";
          var files = data && Array.isArray(data.files) ? data.files.length : 0;
          if (stDataNote) { stDataNote.dataset.path = staged; }
          setDataNote("staged", "已校验并暂存：" + staged + "（schema v"
            + String(data && data.schemaVersion) + "，" + files + " 个文件）。停掉内核后运行："
            + String(data && data.nextCommand)
            + "。旧数据会被搬开，不删除；vault 与密钥不在包里。");
        });
      if (written === null) {
        dataBusySet(false);
        setDataNote("error", "连接未就绪：导入没有执行（没有写入任何文件）。");
      }
    });
    if (id === null) {
      dataBusySet(false);
      setDataNote("error", "连接未就绪：预检没有发出（没有写入任何文件）。");
    }
  }

  if (stDataExport) { stDataExport.addEventListener("click", dataExportClick); }
  if (stDataImport) { stDataImport.addEventListener("click", dataImportClick); }
  if (stDataImportPath) {
    stDataImportPath.addEventListener("input", function () {
      // 改了路径就作废上一次的冲突确认：确认只对用户看过的那一个路径有效。
      dataConfirmPath = null;
    });
  }

"""
    + UPDATE_SCRIPT
)
