# DSH 模型页参考（issue #124 的对等基准）

这四张是 **DeepSeek Harness** 的设置 → 模型页截图，用户指定的对齐对象。它们是 `U11` 的
parity 来源：本仓库的原型（`postel-studio-proto-v3.html`）里没有 provider 列表，所以
`U11-*` 行按 `22-ui-parity-checklist.md` §0.1 记为 **spec-derived**，引用这几张图而不是原型页码。

| 文件 | 内容 | 要复刻的结构 |
|---|---|---|
| `01-provider-list.webp` | 设置左导航 + 提供商列表 | 每行：显示名称 · 状态圆点 · `自定义` 徽章 · `编辑`/`删除`；底部虚线 `＋ 添加模型提供商` |
| `02-add-provider.webp` | 添加提供商弹窗 | 两个页签（第三方 / 自定义 API）· `Provider ID` · `显示名称` · `API 协议` · `API 地址` · `API 密钥` · `模型` 区（`＋ 添加模型` / `获取可用模型`） |
| `03-model-row.webp` | 单个模型行（收起） | `模型 ID` + `显示名称` · 上下文窗口 · 最大输出 token · 输入类型（文本/图片）· `推理等级` 开关 |
| `04-reasoning-levels.webp` | 推理等级展开 | `档位` ↔ `API 参数值` 映射行 + `＋ 添加档位` |

注意：这是**信息结构与交互**的参考，不是像素基准（DSH 是另一个产品，字体/间距/配色不同）。
`U11` 的截图 parity 只对本仓库原型负责；这几张用于"该有的东西有没有"的对照，在
`docs/design/issues/U11-model-panel.md` 里逐项映射。
