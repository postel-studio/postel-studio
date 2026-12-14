# 03 · assets-settings — `web/assets/settings.py`

> 层 L4 · 3,082 行 · 上游：[assets](assets.md) · 装配位置：`SECTIONS[6]`、`[7]`、`[16]`
> 规格：[U07](../../design/issues/U07-settings.md) · [U11](../../design/issues/U11-model-panel.md) · [U12](../../design/issues/U12-model-picker.md) · [U30](../../design/issues/U30-check-update.md)

## 1. 职责

设置与创建面：四个创建弹窗、派活弹窗、设置弹窗、模型提供商弹窗，以及 U07/U11/U12 的脚本。

| 常量 | 页面上是什么 |
|---|---|
| `DIALOGS` | 新建 Bot / 群聊 / 分组 / 添加仓库（U01b 的 `.modal` 语言，Q5/Q6） |
| `MODALS` | `#dispatch-modal`（Q9）、`#settings-modal`（7 项导航 + 7 个 `.st-pane`）、`#provider-modal`（参考图 02） |
| `SCRIPT` | U07 五个真设置 + 主题、U11 模型面板、U12 模型选择 popover、U30 检查更新 |

## 2. 符号表（`web/assets/settings.py`）

| 符号 | 行 | 内容 |
|---|---|---|
| `DIALOGS` | 40 | 四个居中创建弹窗 |
| `MODALS` | 249 | 派活 / 设置 / 提供商弹窗 |
| `UPDATE_SCRIPT` | 747 | U30：检查更新脚本——点击才发 `app.update.check`；三态结果 + 升级命令（拼进 `SCRIPT` 末尾） |
| `SCRIPT` | 846 | U07 + U11 + U12 + U28 脚本（审批规则编辑器在「U28：自定义审批规则」那一段） |

## 3. 改这里的纪律

- **五个真设置各走各的帧**：`settings.set` / `repo.update`；记忆、工作区是读；外观只存
  `localStorage`（服务端没有这个键，别编造）。
- **服务端是唯一真值**：应答整份替换本地副本，失败按码报错并回滚，不做乐观分叉。
- **主题只有一个出口**：`localStorage["postel.theme"]`（只存 system/light/dark）→
  `html[data-theme]`（解析后的 dark/light）；`system` 挂 `matchMedia` change 监听。
- **仍归 M5 的控件一律真 `disabled`**：没有 `data-wired` 的控件都带 `disabled` 与 `M5` 标签，不灰着放；
  **更新面板由 U30 接线，不再有 M5**。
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

## 4. 测试

`tests/test_u07_settings.py` · `tests/test_u11_model_panel.py` · `tests/test_u12_model_picker.py` ·
`tests/test_u28_approval_rules.py`（审批规则编辑器契约）· `tests/test_bot_create.py` ·
`tests/test_u30_update_check.py`；真浏览器：`tools/acceptance/u07_settings.mjs` /
`u11_model_panel.mjs` / `u12_model_picker.mjs`。
