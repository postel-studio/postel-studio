# U11 · 设置「模型」面板按 DSH 模型页重写 — 提供商列表、能力行、真探测

- **Milestone** M4 · **Slice** U11（issue **#124** part 2/2）· **Depends on** D08（provider/model
  schema v11 + RPC，`feat/d08-provider-models`）、U07（设置弹窗外壳，merged `909e3f3`）、
  U01b（弹窗语言 `.modal` / `.grp-*` / `DIALOG_IDS`）、U09（对等门禁）
- **Timeline**: tree `tree-92eb356242ea5b26`，task `task-67`
- **User path**: 齿轮 → 设置 → **模型**。面板不再是一句「M5」：它列出这台机器上**真配好的**
  模型提供商（名字 + 状态点 + `自定义` 徽章 + 编辑/删除），底部虚线 `＋ 添加模型提供商`
  打开居中弹窗填 Provider ID / 显示名称 / API 协议 / API 地址 / API 密钥；每个提供商下面
  可以挂模型行，每行有上下文窗口、最大输出 token 数、输入类型（文本/图片）和可展开的
  `推理等级` 档位表。`获取可用模型` 真的去打 `GET {baseUrl}/models`，失败就把**内核的真实错误码
  与原因**写在弹窗里，绝不拿一个空列表冒充成功。
- **Parity 来源**: `docs/design/prototype/dsh-model-reference/` 的四张 DSH 设置 → 模型页截图
  （用户指定的对齐对象）+ 它的 `README.md`。**这不是像素基准**：DSH 是另一个产品，字体、间距、
  配色、控件皮肤都不同；U11 只对齐**信息结构与交互**（该有的字段在不在、状态有没有出处、
  失败说不说真话）。本仓库自己的截图对等仍归 `docs/design/shots/u11/` 与 §15 的 token 契约。
  因此 `U11-S01…S20` 在 `22-ui-parity-checklist.md` 里**全部记 `spec-derived`**（原型里没有
  provider 列表 —— 见 §2 D6），引用的是这四张图而不是 `P:` 行号。
- **取代**: U07 的 `data-stpane="model"` 占位面板（当前提供商只读 tag · 提供商自由文本 ·
  模型提供商 `M5` 按钮 · 主模型自由文本 · 备用模型 `M5` · 永久空的「已登记」）。

## 1. 参考图 → 你看到的东西（逐图映射）

| 图 | DSH 里是什么 | U11 建在哪里 | 行 |
|---|---|---|---|
| `01-provider-list.webp` | 设置左导航 + 右栏提供商列表；每行 `显示名称` · 绿点 · `自定义` 徽章 · `编辑`/`删除`；底部虚线 `＋ 添加模型提供商` | `#settings-modal` 的 `[data-stpane="model"]`：`#st-providers` 卡片，行由 `provider.list` 的真帧渲染；`.st-prov-row` / `.st-dot` / `.st-tag` / `#st-provider-add`（`.st-dashed`） | S01 S02 S08 |
| `02-add-provider.webp` | 居中弹窗；页签 `第三方模型提供商` / `自定义模型 API`；`Provider ID` · `显示名称` · `API 协议` · `API 地址` · `API 密钥`；`模型` 区带 `＋ 添加模型` 与 `获取可用模型` | `#provider-modal`（`.modal` + `.grp-*` 语言，注册进 `DIALOG_IDS`）；`#pv-tabs` 两个页签；`#pv-id` / `#pv-name` / `#pv-protocol` / `#pv-base` / `#pv-key`；`#pv-models` + `#pv-add-model` + `#pv-probe` | S03 S04 S05 S06 S07 S09 S10 S11 |
| `03-model-row.webp` | 模型行收起：`模型 ID` + `显示名称` 并排 + chevron + 删除；下面 `上下文窗口`（`1M`）、`最大输出 token 数`（`128K`）；`输入类型` = `文本` / `图片` 复选；`推理等级` 开关 | 同一弹窗的 `#pv-models` 里的 `.pv-mrow`：`#pv-m-<n>-id` / `-name` / `-ctx` / `-maxout` / `-text` / `-image` / `-reason`（`.st-switch`） | S12 S14 |
| `04-reasoning-levels.webp` | `推理等级` 打开后：`档位` ↔ `API 参数值` 成对行，每行一个删除按钮，底部 `＋ 添加档位` | `.pv-rlevels`：`.pv-rrow`（`<select>` 档位 + `<input>` API 参数值 + 删除）+ `#pv-add-level` | S13 |

`03`/`04` 的字段形状直接对应 D08 的 `provider_models` 列，不是我们编的：
`context_window` / `max_output_tokens` / `input_types`（`["text","image"]` 的非空子集）/
`reasoning`（`[{level, apiValue}]`，`null` = 开关关）。接口回读见 §2 D4。

## 2. 决策（契约；实现形状可变，名字不可变）

### D1 · 「第三方模型提供商」页签：做成**预填**，不假装有协议目录

参考图有两个页签。DSH 的「第三方模型提供商」是一份**厂商目录**（DeepSeek / OpenAI / …，
选了就只填 key）。本仓库没有这份目录，而 D08 的运行时也**只会说一种协议**
（`SUPPORTED_PROVIDERS == {"openai_chat"}`）。所以有两种写法，二选一：

- 抄一个目录：等于在页面里编造一份「我们都支持」的厂商表 —— 其中 Anthropic / Gemini
  协议运行时**根本发不出去**，那是 `Q13` 明令禁止的假控件。
- **采用**：页签保留，但内容降级为 **OpenAI 兼容端点的预填**。每一行只是把
  `显示名称` + `API 地址`（+ 一个建议模型 id）填进表单，**不产生任何内核语义**；
  协议仍由 `provider.list.protocols` 决定，用户仍可改。页签文案如实写清楚这一点。

判定：`第三方模型提供商` = 4 条预填（DeepSeek / OpenAI / 本地 Ollama / 本地 LM Studio），
全部指向公开的 OpenAI 兼容 `/v1` 端点；`自定义模型 API` = 空表单。**没有死页签**：
点击任一预填行都会把值写进表单并切到 `自定义模型 API` 页（用户看得见自己拿到了什么）。
预填表是 `PROVIDER_PRESETS` 一个数组，加一条不用碰逻辑。

> 关于诚实：预填的 URL 是外部事实，不由我们验证。所以两个页签的说明文字都写
> 「预填只是省打字；连不通时点『获取可用模型』会显示内核的真实错误」。

### D2 · 协议下拉的唯一来源是 `provider.list.protocols`

**页面不写死任何协议清单。** `provider.list` 的应答带 `protocols: string[]`，它就是运行时
真实能说的集合（今天恰好 `["openai_chat"]`）。渲染规则：

- `protocols` 只有 1 项 → 仍渲染 `<select>`（未来的第二项不用改页面），但 `disabled` +
  `aria-disabled`，并附一句「运行时目前只支持这一种协议」。
- `protocols` 为空 → 弹窗里的协议行替换成一行错误：「内核没有报告任何可用协议，
  创建会被拒绝」，提交按钮禁用。**绝不**在页面里兜一个默认值。
- 任何情况下都不会出现一个不在 `protocols` 里的 `<option>`。反向锁见 §5 #2。

### D3 · API 密钥：只写，永不回显

契约（D08 冻结）：**没有任何读帧返回密钥、掩码、前后缀或 vault ref 名**。读帧只有
`configured: bool` + `keyState: "ok"|"missing"|"unreadable"` + `keyDetail: string|null`
（只是原因类别，例如 `"SecretNotFoundError"`）。

页面纪律（三条，各有锁）：

1. `apiKey` 只出现在**出站载荷**里（`provider.create` / `provider.update` /
   `provider.models.probe` 的 params 对象字面量，写作 `apiKey: <表达式>`）。
   页面**从不从帧里读** `apiKey`（不存在 `.apiKey` 这种属性读取）。
2. 编辑时密钥框**恒为空**，旁边写「留空表示不修改」；保存时值为空就不把 `apiKey` 放进
   params（不是发空串）。
3. 行上的状态点来自 `configured` / `keyState`，**不是**「这行有个字符串」。三态各有一句话（D08 定的）：
`ok` = 「已配置」、`missing` = 「未填密钥」、`unreadable` = 「密钥读不出来（重新填一次）」——
它们对应三个不同的用户动作，并成一个灰点用户就不知道该做什么。

> 为什么会有人写错：原型语言里「已配置」常常是 `value !== ""`。在这里那等于把
> 密钥读回来 —— 所以 `keyState` 的三种取值各有一句文案，`unreadable` 与 `missing`
> 必须能区分（前者要你重输密钥，后者要你先配密钥）。

### D4 · 帧契约（D08 冻结；本页按此消费）

全部 `camelCase`，经 `request(method, params, cb)` 拿 `result.data`；失败回调**只有错误码**
（`07 §1.3` 的既有纪律）。

```text
provider.list        {} → {providers: Provider[], protocols: string[]}
provider.create      {providerId, displayName, protocol, baseUrl, apiKey} → Provider
provider.update      {providerId, displayName?, protocol?, baseUrl?, apiKey?|clearApiKey?} → Provider
provider.delete      {providerId} → {removed, providerId, modelsRemoved, vaultCleared, defaultCleared}
provider.model.create {providerId, modelId, displayName?, contextWindow?, maxOutputTokens?,
                       inputTypes?, reasoning?} → ProviderModel
provider.model.update {providerId, modelId, displayName?, contextWindow?, maxOutputTokens?,
                       inputTypes?, reasoning?} → ProviderModel     // reasoning:null = 关
provider.model.delete {providerId, modelId} → {removed, providerId, modelId}
provider.models.probe {providerId?, baseUrl?, apiKey?} → {models:[{modelId, displayName, ownedBy?}],
                                                            count, baseUrl}

Provider = {providerId, displayName, protocol, baseUrl, configured, keyState, keyDetail,
            isCustom, isDefault, defaultModel, modelCount, models: ProviderModel[], createdAt, updatedAt}
ProviderModel = {modelId, displayName, contextWindow|null, maxOutputTokens|null,
                 inputTypes: ("text"|"image")[], reasoning: [{level, apiValue}]|null, createdAt}
```

两处**不改契约也能说真话**的地方：

- 选默认提供商/模型**不加新 RPC** —— 复用 U07 已接的 `settings.set {defaultProvider, defaultModel}`。
- `provider.models.probe` 的「零模型」是**成功**（`count: 0`, `models: []`），与失败
  **可区分**（失败是错误帧，永远不是 `ok`）。页面据此分三种渲染，见 S10/S11。

### D7 · 探测失败的原因**按探测语境**说，不复用 07 §1.3 的总表
用一个码表在两种语境说同一句话，就是在其中一种语境里撒谎。`ADAPTER_UNAVAILABLE` 在跑的那条
路上是「内核找不到 Git 或 Agent 命令」，而在探测里它是「连不上这个端点，或它没有 `/models`」。
所以页面带一张小的 `PROBE_ERROR_TEXT`（`PROVIDER_AUTH` / `ADAPTER_UNAVAILABLE` /
`ADAPTER_TIMEOUT` / `NOT_SUPPORTED` / `INVALID_PARAMS`），表外的码仍回落到总表——**不认识的码
不编原因**。服务端的 `message` 依旧不贴到页面上（07 §1.3 的既有纪律，避免回显用户输入）。

### D5 · 覆盖 U07 的模型面板：U07-S12 随之改判

U07-S12 的原文（「主模型 card / 提供商 card，`P:1993–2003`」）描述的是本次被替换掉的
占位结构，其证明 `dom:u07_settings.mjs#U07-S12` 也断言了 `#st-provider` / `#st-model`
两个自由文本输入。U11 落地后这两条**必然**变假。处理方式（`§18` 第 1 条：按修订、不按顺带改）：

- `U07-S12` 的「what must be true」改成「`模型` 面板归 U11 所有（提供商列表 + 弹窗）；
  U07 只保留『这个面板存在且可切换』」，证明改为指向 `u11_model_panel.mjs`，并在 Flag 里记
  `spec-derived`。U07 的其余 23 行不动。
- `u07_settings.mjs` 的 S12/S18/S19 三处对 `#st-provider` / `#st-model` 的引用改到
  U11 的新控件（`#st-default-model` / `#st-provider-add`），因为那个脚本是 U07 的历史证据，
  不能留着指向已删除的 id。

### D6 · 内核还没有 `provider.*` 时的诚实降级

D08 与本切片并行。页面对 `provider.list` 的 `UNKNOWN_METHOD`（以及其他任何错误）**不做
假渲染**：

- 列表区显示一行 `data-state="unavailable"`：「这个内核还没有 provider 表（D08）——
  `provider.list` 报 `<code>`」，`＋ 添加模型提供商` 真 `disabled` 且带 `title`。
- 面板里**不出现** `M5` 标签（`M5` 是「这个阶段不做」，不是「这个内核没有」）；两者是不同的谎。

这条同时是验收脚本能在 D08 合入前后都跑的理由（§4）。

## 3. 边界矩阵

| # | 边界 | 期望行为 | 锁 |
|---|---|---|---|
| 1 | provider 一个都没有 | `#st-providers` 诚实空态「还没有模型提供商」+ 虚线按钮可用 | `dom:u11_model_panel.mjs#S01` |
| 2 | `protocols` 只有一项 | `<select>` 仍存在但 disabled，只有那一个 `<option>` | `dom:u11_model_panel.mjs#S06` |
| 3 | `protocols` 为空 | 协议行变错误行，提交禁用，不兜默认值 | `test:test_u11_model_panel.py#test_protocols_empty_is_an_error_not_a_default` |
| 4 | 编辑不填密钥 | 不发 `apiKey` 字段；`configured` 仍 true | `dom:u11_model_panel.mjs#S07` |
| 5 | 编辑填了密钥 | 发 `apiKey`，行状态仍在；密钥框被清空 | `dom:u11_model_panel.mjs#S07` |
| 6 | `keyState="missing"` | 点灰 + 「缺少密钥」；`unreadable` → 「密钥无法解密，请重输」 | `dom:u11_model_panel.mjs#S08` |
| 7 | probe 成功但 0 个模型 | 显示「端点正常，但没有返回任何模型」——**不是**错误，也**不是**空白 | `dom:u11_model_panel.mjs#S10` |
| 8 | probe 失败（404 / 401 / 超时 / DNS） | 行内错误：内核的错误码 + **探测语境**的原因（D7）；**绝不**渲染成空列表 | `dom:u11_model_panel.mjs#S11` + 注入 #2 |
| 9 | 模型上下文窗口留空 | 发 `null`（未知），不写 0 | `test:test_u11_model_panel.py#test_blank_numbers_are_null_not_zero` |
| 10 | 输入类型两个都不勾 | 提交禁用 + 一句「至少选一种输入类型」（D08 要求非空子集） | `dom:u11_model_panel.mjs#S12` |
| 11 | 推理等级打开但零档位 | `＋ 添加档位` 可用；保存时 `reasoning: []` 被拦（页面拦，不发） | `test:test_u11_model_panel.py#test_empty_reasoning_is_blocked_client_side` |
| 12 | 删除默认提供商 | 确认框写明「它的 N 个模型会一起删除，默认模型会回退」；应答 `defaultCleared` 为真时提示原话 | `dom:u11_model_panel.mjs#S16` |
| 13 | 提供商 id 已被占用 | 弹窗内联 `ALREADY_EXISTS`，不关窗、不丢用户输入 | `dom:u11_model_panel.mjs#S05` |
| 14 | `provider.list` 报 `UNKNOWN_METHOD` | D6 的诚实降级，无 `M5`、无假空列表 | `dom:u11_model_panel.mjs#S19` |
| 15 | 断连 | 面板控件全禁用 + 复用 U07 的「已断开：设置未知」 | `dom:u07_settings.mjs#S18` |

## 4. 验收 → 测试映射

| 验收 | 在哪 |
|---|---|
| 结构 / 交互 / 键盘 / 真内核往返 / 截图 | `tools/acceptance/u11_model_panel.mjs`（真 Chrome + 真内核，`CHECK` 逐条） |
| 页面文本契约（无密钥读取、探测三分支、空值不发 0） | `tests/test_u11_model_panel.py`（pytest，`test:` 前缀） |
| 「密钥被回显」注入必须红 | `tests/test_reverse_checks.py::test_u11_injected_defect_turns_the_target_test_red` #1 |
| 「探测失败渲染成空列表」注入必须红 | 同上 #2 |
| 清单行 / 计数 | `docs/design/22-ui-parity-checklist.md` §1 + §12b，`u00_coverage.mjs` 8/8 |

浏览器脚本的判定分两档，**不静默**：D08 已合入 → 全流程真跑；D08 未合入
（`provider.list` = `UNKNOWN_METHOD`）→ 帧相关的 `CHECK` 打印 `SKIP <理由>`
（与本仓 `u07_settings.mjs` 的既有口径一致），结构/键盘/降级三项照常断言。

## 5. 证据

D08 已合入（`main` 的 `d1c5685ed`），所以**这一跑就是真内核**：
`node tools/acceptance/u11_model_panel.mjs` → **33 项 CHECK 全过，其中 24 项依赖真帧、0 项用桩**。
探测打的是验收脚本自己起的一个真 OpenAI 兼容端点（本机 HTTP），三条分支都是真往返：

```
成功     GET /v1/models        → 获取到 2 个模型：gpt-4o ＋ 添加 / gpt-4o-mini ＋ 添加
成功但空 GET /v1/empty/models  → 端点正常，但没有返回任何模型（0 个）。仍可以用「＋ 添加模型」手工登记。
失败     GET /v1/bad/models    → 获取可用模型失败：ADAPTER_UNAVAILABLE — 连不上这个端点，
                                 或它没有 /models（检查 API 地址与协议）。请求的是 …/v1/bad/models
```

脚本仍保留一条**契约桩**分支（只在内核答 `UNKNOWN_METHOD` 时启用），因为"内核还没有这张表"
这一面（S19）只有在那种内核上才验得了；D08 已合入，所以本跑走的是真帧。

## 6. 反向注入（`tests/test_reverse_checks.py` 末尾新增一节）

| # | 注入 | 目标测试 | 违反哪条 |
|---|---|---|---|
| 1 | 编辑对话框打开时把 `pvKey.value = ""` 改成 `pvKey.value = (provider && provider.apiKey) \|\| ""` | `test_page_never_reads_api_key_out_of_a_frame` | D3：密钥被回读到页面 |
| 2 | probe 的失败分支改成渲染成功列表（`probeFailed(code)` → `renderProbeModels([])`） | `test_probe_failure_never_renders_the_success_list` | S11：失败冒充空列表 |

## 7. 未决 / 已上报（不自行发明）

| # | 事 | 处置 |
|---|---|---|
| Q25 | 参考图 02 的页签文案提到 Anthropic / Gemini 协议；运行时只说 `openai_chat`。抄文案等于撒谎，不抄等于对不齐参考图 | 采用 D1：页签保留，文案改成 `OpenAI 兼容`，`22-ui-parity-checklist.md` §17 记一行 |
| Q26 | 参考图有、但本产品没有的字段：`打开配置文件`、按提供商分组的「账号已登录」行（DSH 的 DeepSeek 账号） | 不建。前者没有对应帧，后者是 DSH 的自家账号体系；不发明 RPC |
| Q27 | D08 新加 `settings.defaultReasoning` 的真消费；参考图没有这个全局控件 | 面板在「默认模型」行提供 `推理档位` 下拉，选项**来自当前默认模型自己的 `reasoning` 档位**；该模型没有档位时禁用并说明。无默认模型时不发这个键 |

## 8. 计数与门禁

- 新增 `U11-S01…S20` 20 行（全部 `spec-derived`），§1 的 `U11` 行与 `| 总计 |` 同步重算
  （260 → 280 行）。
- `U00-S04`（counts）/ `U00-S05`（row-shape）/ `U00-S06`（slice-prefix）必须仍绿；
  `u00_coverage.mjs` 8/8。
- 写面：`src/postel_studio/web/`、`tools/acceptance/`、`tests/`、本文件、
  `docs/design/shots/u11/`、`docs/design/22-ui-parity-checklist.md`（行 + 计数 + U07-S12 修订）、
  `docs/codemap/`。**不碰** `src/postel_studio/api/`、`storage/`（那些是 D08 的）。
