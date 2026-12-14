# 03 · assets-settings — `web/assets/settings.py`

> 层 L4 · 4,132 行 · 上游：[assets](assets.md) · 装配位置：`SECTIONS[6]`、`[7]`、`[16]`
> 规格：[U07](../../design/issues/U07-settings.md) · [U11](../../design/issues/U11-model-panel.md) · [U12](../../design/issues/U12-model-picker.md) · [U30](../../design/issues/U30-check-update.md)

## 1. 职责

设置与创建面：四个创建弹窗、派活弹窗、设置弹窗、模型提供商弹窗，以及 U07/U11/U12 的脚本。

| 常量 | 页面上是什么 |
|---|---|
| `STYLE` | U07-S19 / U24 / U27 的全局样式（设置面板的两条全局规则 + 本机身份颜色点/编辑器 + checkout 上限输入宽） |
| `DIALOGS` | 新建 Bot / 群聊 / 分组 / 添加仓库（U01b 的 `.modal` 语言，Q5/Q6） |
| `MODALS` | `#dispatch-modal`（Q9）、`#settings-modal`（7 项导航 + 7 个 `.st-pane`）、`#provider-modal`（参考图 02） |
| `SCRIPT` | U07 五个真设置 + 主题、U11 模型面板、U12 模型选择 popover、U30 检查更新、U29 的四个聊天开关（`streamReplies` / `autoLoadImages` 也写 `<html data-chat-stream|images>`） |

## 2. 符号表（`web/assets/settings.py`）

| 符号 | 行 | 内容 |
|---|---|---|
| `DIALOGS` | 62 | 四个居中创建弹窗 |
| `MODALS` | 271 | 派活 / 设置 / 提供商弹窗 |
| `UPDATE_SCRIPT` | 825 | U30：检查更新脚本——点击才发 `app.update.check`；三态结果 + 升级命令（拼进 `SCRIPT` 末尾） |
| `SCRIPT` | 924 | U07 + U11 + U12 + U28 + U26 + U29 脚本（审批规则编辑器在「U28：自定义审批规则」那一段；导出 / 导入在「U26（issue #167）· 导出 / 导入」那一段；U29 的两个聊天开关 `st-stream-replies` / `st-auto-load-images`、`applyChatPreferences` / `currentChatPreferences` 四键、`setSettingsBusy` 同一把闸） |
| `STYLE` | — | U07-S19 / U24 / U30 / U28 / U27 的全局样式块（U27 加了 `.st-id-*` / `.st-limit-input`；U30 的 `.st-update-cmd`；U28 的规则表单隐藏规则；U26 的 `.st-data-path` / `.st-data-note`） |

## 3. 改这里的纪律

- **五个真设置各走各的帧**：`settings.set` / `repo.update`；记忆、工作区是读；外观只存
  `localStorage`（服务端没有这个键，别编造）。
- **服务端是唯一真值**：应答整份替换本地副本，失败按码报错并回滚，不做乐观分叉。
- **U27 · 本机身份与 checkout 上限**：`localIdentity`（`{name,color}`）写 `#st-identity` 文案 +
  `#st-identity-dot` 色点，`checkoutLimit` 写 `#st-checkout-limit` 输入；两者都只从
  `renderSettings()`（`settings.get` 应答）来、只经 `saveSettings`（`settings.set`）出去，不进
  `localStorage`。编辑中的身份草稿不被 `renderSettings` 覆盖（失败时留在输入框里），保存成功
  才关编辑器；打开设置面板会 `closeIdentityEditor()` 从服务端值重来。新控件全部进
  `setSettingsBusy` 的同一把闸（断连/保存中 = disabled）。
- **U27 · 服务端校验句**：`saveSettings(patch, done)` 的回调签名保持 `(err, data)`（U07 #1 的
  反向注入锚点），第 3 个参数用 `arguments[2]` 取（`boot.py` 的 `onMessage` 传下
  `frame.error.message`）；失败时 `#st-note` 优先显示它，否则回退 `settingsErrorText(err)`。
  分支仍只认码；文案只进 `textContent`（服务端消息是静态句）。
- **U29 之后不再有 M5**：导出/导入（U26）、添加规则（U28）、检查更新（U30）、本机身份的 编辑 与
  checkout 上限（U27）、聊天段两个开关（U29）全部接线；设置面板里一个 `st-tag m5` 都没有，
  控件要么 `data-wired`，要么真 `disabled`。
- **U29 · `chatPreferences` 四键**（`enterToSend` / `showToolActivity` / `streamReplies` /
  `autoLoadImages`）：两个新开关与 Enter / 工具活动走同一个
  `toggleChatPreference → saveSettings({chatPreferences: prefs})`；`applyChatPreferences` 同时写
  `<html data-chat-stream|images>`（`repo.py` 的 MutationObserver 靠它就地更新 `.rkb-img` 占位符）。
- **主题只有一个出口**：`localStorage["postel.theme"]`（只存 system/light/dark）→
  `html[data-theme]`（解析后的 dark/light）；`system` 挂 `matchMedia` change 监听。
- **控件要么接线，要么真 `disabled`**：没有 `data-wired`（或 `data-theme-choice`）的控件都带
  `disabled` 与同屏原因；U07 #2 的反向注入现在摘掉 `#st-stream-replies` 的 `data-wired` 来证明这条
  （没有任何 `M5` 标签可摘了）。
- **U30 检查更新只在点击时查一次**：`#st-update-check` 是活按钮；没有定时器、没有加载即查。
  「已是最新」只在帧明确回答 `up-to-date` 时出现，离线/超时/被墙/HTTP 错/坏响应一律「查不到」；
  升级命令只显示、不执行；在途时按钮禁用 + `updateChecking` 守卫。
- **协议下拉只有一份来源**（`provider.list.protocols`，D2），空就报错不兜默认值；**密钥只写出站**
  （D3），编辑时恒空，空就不发这个键；探测三态分开渲染（失败绝不画成空列表）。
- **U12 只有一个 popover、一个入口**：输入条旁边没有模型控件；选择只写 `settings.set`。
- Escape / Tab 陷阱绑在 `document` 上，可聚焦集合**只算可见节点**。
- **U28 审批规则编辑器（审批段）**：`#st-approval-rules` 列表 + `#st-rule-add` 打开的内联表单
  （`#st-rule-effect` / `#st-rule-kind` / `#st-rule-value`），添加 / 删除都发**整个下一个数组**
  `saveSettings({ approvalRules: next })`（服务端真值重画，不做乐观行）。`#st-approval-rules-error`
  显示 `settings.approvalRulesError`；`#st-rule-clear` 只在有错时出现并写 `{approvalRules: []}`。
  新控件全部 `data-wired="approval"` 并进 `setSettingsBusy`（断连/保存中禁用）。规则文本只进
  `textContent`；`#st-rule-form[hidden]` / `#st-rule-clear-row[hidden]` 在 `STYLE` 里显式隐藏
  （`.st-row` 的 `display:flex` 会盖掉 UA 的 `[hidden]`）。旧的 `添加` disabled + `M5` 按钮已删除；
  「受保护路径」行不再说「永远询问」，改说集成门禁（`集成时人工`）。

- **U26 数据段（`#st-data-export` / `#st-data-import`）复用 D05 的同一套事实**：
  `bundle.export` / `bundle.import.inspect` / `bundle.import`；导出真的写 `.postelbundle`，导入
  先预检、冲突要第二次点击确认、成功后只写 `<state-root>.imports/<stamp>/` 并显示
  `postel-studio restore …` 命令（**不**在页面里说「已经恢复」）。结局只写 `#st-data-note`
  （`data-state` / `data-path` 是验收合同），设置模块不 toast。旧 `M5` 标签与文案已摘掉。

## 4. 测试

`tests/test_u07_settings.py` · `tests/test_u11_model_panel.py` · `tests/test_u12_model_picker.py` ·
`tests/test_u28_approval_rules.py`（审批规则编辑器契约）· `tests/test_bot_create.py` ·
`tests/test_u30_update_check.py` · `tests/test_u26_data_bundle.py`（U26 文本契约与真帧场景） ·
`tests/test_u29_chat_prefs.py`（U29 四键契约 + 两个新开关）；
真浏览器：`tools/acceptance/u07_settings.mjs`（含 U26-S01…S05、U29 的四个聊天开关） /
`u11_model_panel.mjs` / `u12_model_picker.mjs` / `u29_chat_prefs.mjs`。
