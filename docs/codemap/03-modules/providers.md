# 03 · providers — 模型提供商的持久化、帧与运行期解析（D08 / issue #124）

> Layer **L0 + L2 + L3** · `domain/providers.py` · `provider_service.py` · `api/provider_rpc.py` ·
> Upstream: [module index](README.md) · Related: [storage-db](storage-db.md)（`providers` /
> `provider_models` + `ProviderStore`）、[runner](runner.md)（`ProviderResolver` 接缝、
> `reasoning_effort`）、[app](app.md)（装配 + 八个帧）、[security](security.md)（vault）、
> [07 §4.15](../../design/07-api-contract.md)、[D08 spec](../../design/issues/D08-provider-models.md)

## 为什么有这一页

在 D08 之前，设置 → 模型 面板只能填两个自由文本；API 密钥只从 `POSTEL_API_KEY` /
`DEEPSEEK_API_KEY` / `OPENAI_API_KEY` 读，`providers` 表不存在，所以「已登记」永远是空态。
一个聊天产品要求用户先 `export` 一个密钥才能说话，不满足 D29。

D08 把三件事一起落地，因为它们互为前提：**行**（schema v11）、**帧**（八个 `provider.*`）
和**消费者**（运行期解析顺序 + `reasoning_effort`）。只有前两件就是"保存了但没人读"，
只有第三件就没有地方配置。面板本身是 U11 的，这一页只讲内核这一半。

## 三层分工

| 层 | 文件 | 职责 |
|---|---|---|
| L0 | `domain/providers.py` | 纯词汇：id / 协议 / URL / `inputTypes` / `reasoning` 校验，vault ref 派生，`ResolvedProvider` / `ProviderAvailability` 值类型。**不碰 IO**。 |
| L2 | `provider_service.py` | 编排：`ProviderStore` + `Vault` + settings 文件；CRUD、三种密钥状态、真 `GET /models` 探针、Bot → 默认 → 环境的解析。 |
| L3 | `api/provider_rpc.py` | 薄 handler：params ↔ service，两个拒绝类型 → 帧错误。 |

**为什么解析在 L2 而不是 `runner.py`**：CRUD 和解析必须看同一份 store/vault/settings，而
`runner.py` 是组合根、应该被注入而不是持有注册表；把解析放进 `api/` 又会让 `runner` 反向
import 成环。`runner.ProviderResolver` 是 Protocol，`ProviderService` 结构上满足它。

## 五条纪律

1. **密钥只进 vault**：`providers.api_key_ref` 是条目名（`provider.<id>.api_key`），与 G02 的
   `github.access_token` 同一条纪律。读帧只有 `configured` / `keyState` / `keyDetail`，没有值、
   掩码、前缀或 ref 名。`keyState` 三态让「没配」与「配了但解不开」可区分。
2. **v11 只加表**：没有重建、没有数据搬运，所以不需要关外键；`.v10.bak` 先写、`BEGIN
   IMMEDIATE`、可重入后置条件、一条 `audit_log` 报告，逐条复刻 v10。
3. **协议不编**：`PROVIDER_PROTOCOLS` 是运行时真能说的集合（今天只有 `openai_chat`），
   `provider.list.protocols` 从服务端下发，页面不许硬编码第二份。
4. **探针必须真调**：`GET {baseUrl}/models`，空列表是**成功**，所有失败是错误帧（`PROVIDER_AUTH`
   / `ADAPTER_UNAVAILABLE` / `ADAPTER_TIMEOUT`），消息带真实状态、不带响应体与密钥。
5. **推理档位有消费者**：`settings.defaultReasoning` → 命中模型行的 `reasoning` 映射 →
   `ProviderRequest.reasoning_effort` → 出站请求体。没选档位就**没有**这个字段。

## 符号表

### `domain/providers.py`（L0）

| 符号 | 行 | 做什么 |
|---|---|---|
| `PROVIDER_PROTOCOLS` | 41 | 运行时能说的协议闭集；`runner.SUPPORTED_PROVIDERS` 从这里取 |
| `vault_ref()` | 92 | `provider.<id>.api_key`；id 的边界保证名字 ≤ 64 字符 |
| `ResolvedProvider` | 252 | 一次运行的答案（身份 + 协议 + base URL + model + 档位）；`api_key` 是 `repr=False` |
| `ProviderAvailability` | 274 | `doctor` / `agent.list` 的三态答案 |
| `ProviderUnavailableError` | 284 | 带已登记码 + 不含密钥的原因 |
| `validate_provider_id()` / `validate_display_name()` / `validate_base_url()` | 102 / 112 / 131 | 写入口校验；URL 拒绝 userinfo/查询串/片段 |
| `normalize_input_types()` / `normalize_context_window()` / `normalize_max_output_tokens()` | 155 / 171 / 175 | 能力字段；`text` 必选，数字是正整数或 null |
| `normalize_reasoning()` / `reasoning_value()` | 189 / 219 | 档位映射（有序、唯一、≤16）与"选中档位 → API 参数值" |

### `provider_service.py`（L2）

| 符号 | 行 | 做什么 |
|---|---|---|
| `ProviderService.list_providers()` | 126 | 一次读全部 provider + 内联 models + `protocols` |
| `probe()` | 313 | 保存的 provider 或弹窗未保存字段；真 HTTP；空列表=成功 |
| `resolve()` | 353 | Bot → 默认 → 环境；不可用的提示**回落**，全失败时报三态 |
| `availability()` | 431 | 三态：`provider` / `environment` / `missing` / `unreadable` / `empty` |
| `_key_for()` | 488 | **唯一**读密钥的地方：返回 `(state, value, detail)`，值不落日志 |
| `create()` / `update()` / `delete()` | 98 / 130 / 170 | CRUD；delete 级联 models、删 vault 条目、清默认 settings |
| `model_create()` / `model_update()` / `model_delete()` | 188 / 216 / 255 | 模型行 CRUD（`reasoning:null` 关闭开关） |
| `probe_models()` / `_normalise_models()` | 560 / 615 | `urllib` GET + OpenAI 兼容 `data`/`models` 归一；非 JSON/不可识别即错误 |

### `api/provider_rpc.py`（L3）

| 符号 | 行 | 做什么 |
|---|---|---|
| `ProviderRpc` | 57 | 八个方法，全部一行转给 service |
| `guard` / `guarded` | 31 / 44 | 把 `ProviderValidationError` / `ProviderUnavailableError` 翻成帧错误（同码同消息） |

## 改这里要连带看什么

- **`storage/db.py` 的 v11**：`_V11_*` 常量、`_migrate_to_v11`、`ProviderStore`。加列/加表要走
  新的追加步骤，不改 v11。
- **`storage/paths.py` 的 `vault_dir()`**：D08 与 G02 必须指向**同一个** vault 目录，否则
  「页面里配的密钥」和「doctor 读到的密钥」是两份。
- **`runner.py` 的 `ProviderResolver`**：`NativeSession` / `NativeRunFactory` 都经它解析；新增
  一层解析顺序时改一处，两条路径同时生效。
- **`api/runs.py::_spec_for`**：会话路径的早失败也走 resolver；不要在这里再写一份 settings 逻辑。
- **`diagnostics.check_agent`**：只读打开库（不迁移）+ 只读构造 vault；新增状态时三种文案要一起改。
- **`tests/protocol_cases.py`**：八个方法与 `PROVIDER_AUTH` 的一致性用例；路由表新增方法必须
  同时加 case，否则 D06 套件红。
