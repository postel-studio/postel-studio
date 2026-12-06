# U04-S44 · Insights 的 Forks 子页：一个读帧，三种诚实状态

- **Milestone** M5 · **Slice** U04-S44 · **Timeline** tree `tree-bc46d358dd66ab7b`, task `w2-u04s44`
- **Branch** `feat/u04s44-forks` · **Base** `main` `222a21417`
- **Upstream**: [G08](G08-adapter-surface.md) D1–D5（`list_forks` / `ForkSummary` / `Capability.FORKS_READ`
  与「能力位而不是探测」的裁决）、[G01](G01-prp-adapter.md)（可选读的 `permission_denied` 投影）、
  [D07](D07-read-frames.md) §4（`repo.file` / `repo.stats` 的读帧先例）、
  [07-api-contract](../07-api-contract.md) §1.2 / §1.3 / §4.14.4（帧包络、闭错误码表、读帧的
  caps 与游标约定）、[22-ui-parity-checklist](../22-ui-parity-checklist.md) 行 `U04-S44` 与
  [U10-closing-sweep](U10-closing-sweep.md) D8（这一行原先的 ruled deviation）、
  [U04-repo-views](U04-repo-views.md) §2 D7（Insights 是算出来的，不是画出来的）。
- **Downstream consumers**: 只有页面（`web/assets/repo.py` 的 Insights 段）。

## 0. 为什么这一刀存在

`U04-S44` 是清单里最后一行「不是整个功能、只缺一条读路径」的 `todo`。G08 已经把
`list_forks` 加进适配器面、加了 `Capability.FORKS_READ`、给了 fake 的三条确定性 fixture，
并在本地适配器上用**能力拒绝**而不是空页回答——但**没有任何 RPC 或服务读路径**把这件事
送到页面。于是页面只能写「这个适配器不暴露 fork 列表」，并把它记成 ruled deviation。

这一刀补的就是那个缺口，而且**只补那个缺口**：

- 一个服务读方法 `RepoService.forks(repo_id, cursor?)`（与 `commits` / `issues` 同形）；
- 一个帧 `repo.forks`；
- Insights 的 Forks 子页按帧的答案画三种状态之一；
- 把 `U04-S44` 从 `todo` 翻成 `done`，并重算 §1 的计数。

**没有**新错误码、没有 schema 变更、没有动适配器接口（那是 G08）、没有动 `web/assets/` 以外的
页面模块。

## 1. 帧

| 方法 | 参数 | 返回 |
|---|---|---|
| `repo.forks` | `repoId`, `cursor?` | `{forks, nextCursor, capability}` |

`fork`：`id, owner, name, url, createdAt`——**就是** `ForkSummary` 的五个字段的 camelCase 形式，
不夹带任何 GitHub 载荷（`node_id` / `forks_count` / `license` **不存在**，G08 D2）。`url` 是
适配器给的规范网页地址，帧**原样转发**（渲染层负责安全，见 §3 D5）。`createdAt` 是
`ForkSummary.created_at`（ISO-8601 UTC）。`nextCursor` 与 `repo.commits` 同形：不透明
base64url，`null` = 末页。

### D1 — `capability` 是**一个可空字符串**，不是布尔

```json
{"forks": [...], "nextCursor": null, "capability": "forks_read"}
{"forks": [],    "nextCursor": null, "capability": null}
```

`capability` 命名**授权这次读的能力位**（`forks_read`）；`null` 表示「这个绑定没有声明它，
所以这次读没有发生」。于是页面一次调用就能区分两件完全不同的事：

| 页面看到 | 含义 | 页面可以说 |
|---|---|---|
| `capability: "forks_read"`, `forks: []` | 读了，平台答「没有 fork」 | 「该仓库还没有被 fork。」 |
| `capability: "forks_read"`, `forks: [..]` | 读了，这是真实列表 | 列出 fork |
| `capability: null`, `forks: []` | **没有读** | 「这个适配器不暴露 fork 列表」 |

**被否决的方案：`{supported: true/false, forks: []}`。** 两个字段描述同一件事，就允许它们
不一致（`supported:false` + 非空 `forks`，或 `supported:true` + 一个「其实没读」的空列表），
而页面必须选一个信；能力位只有一个词，说不了谎。**也被否决：给本地绑定回 `NOT_SUPPORTED`
错误帧**——页面就得把「不支持」和「读取失败」两种错误码分开解释，而 `forks: []` + 错误码
两个通道还是可能在页面侧打架；更糟的是「不支持」在错误通道里和真失败共用一套 UI，页面很
容易把能力缺失画成红色故障。读帧的成功包络是页面唯一的输入，这一页的三个状态因此在**同一
个载荷**里闭合。

### D2 — 能力答案是「声明的平台能力」，不是探测

`repo.forks` 的判断点是**已有的** `repo_rpc.declared_capabilities(bound)`（G02 D6 的
`GITHUB_PLATFORM_CAPABILITIES` / PRP 的 `READ_ONLY_CAPABILITIES`），和 `repo.get` 的
`capabilities` 字段是**同一个函数**。后果都是好的：

- **本地绑定**：不声明 `forks_read` → 帧**不调用适配器、不起 git、不发 HTTP**，直接回
  `{forks: [], nextCursor: null, capability: null}`。这正是 G08 D4 要的「不调用就能回答」。
- **GitHub 绑定**：声明 `forks_read` → 帧转发适配器的 `list_forks`，`capability` 回
  `"forks_read"`。
- **页面不需要第二次探测**：`repo.get` 的 `capabilities` 与 `repo.forks` 的 `capability`
  同源，天然一致；页面只读 `repo.forks` 的一个字段。

适配器自己仍然先过 `require_capability`（G08 D5 的第二道门）。若某个**缩减实例**声明了能力
却在调用时拒绝，帧如实报 `PERMISSION_DENIED`（§1.3 已有码），页面落到第四种状态
「读取失败」——绝不把它降级成「没有 fork」，也绝不降级成「不支持」。

### D3 — 游标与 caps

`cursor` ≤ 4096 字符（与 `repo.commits` 同一条纪律）；**不透明**、**属于该查询**，外来游标 →
`INVALID_PARAMS`（G01 D8 / `_adapter_error(cursor=True)` 的既有投影）。每页条数由适配器决定
（fake 的默认页是 2，GitHub 是 100），帧不夹紧、不补页。

### D4 — 错误码：一个都不新增

| 情形 | 码 |
|---|---|
| `repoId` 缺失/不是字符串，或 `cursor` 越界 | `INVALID_PARAMS` |
| `repoId` 未绑定（或本地路径已不可用） | `REPO_NOT_BOUND` |
| 声明了能力但适配器拒绝 / 远端 403 | `PERMISSION_DENIED` |
| 远端 404 / 凭据失效 / 限流 / 网络 | `REPO_NOT_BOUND` / `REMOTE_AUTH` / `BUSY` / `ADAPTER_UNAVAILABLE`…（G01 既有投影） |

## 2. 页面：三种状态，各自的**精确文案**

原型 `P:1810–1813` 只有一个空盒子「该仓库还没有被 fork。」。现在这一页能**证明**那句话，
但也必须能说另外两句话。三种状态互斥、都由 `repo.forks` 的同一个应答决定：

1. **适配器不支持**（`capability == null`）——工具栏副标题与盒内文案：

   > 这个适配器不暴露 fork 列表

   并指名接手者（**G08 / 适配器能力**）：

   > 这个适配器不暴露 fork 列表：`RemoteAdapter` 的 `listForks` 是 G08 加的能力位
   > `forks_read`，这个绑定没有声明它。这一页不声称仓库有没有 fork——那需要一次真实的
   > fork 读。

   **绝不说**「该仓库还没有被 fork。」——那是对一个读不到的远端的断言。
2. **支持、0 条**（`capability == "forks_read"` 且空列表）——原型原句：

   > 该仓库还没有被 fork。

   附一句口径说明（这句话现在是**读到的结果**，不是缺失）：
   > `repo.forks` 读到了 0 条（`capability: forks_read`）——这是平台的答案，不是缺帧。
3. **支持、N 条**——每行 `owner/name` + 相对时间（`u04Relative(createdAt)`）+ 一个可点的链接；
   链接的 `href` **只**经过既有安全助手 `u04SafeOriginHref`，并且**只接受网页地址**
   （`https` 任意主机、`http` 仅 loopback）：fork 出现在页面上的意义是「点开看看」，`ssh://`
   / `git@` 不是可打开的页面，`javascript:` / `data:` 更不是。不可打开的 `url` **不写 href**，
   按纯文本显示并在 `title` 里说明原因。`nextCursor != null` 时给「加载更多」，追加下一页。
4. **读取失败**（帧回了错误）——页面沿用 Insights 已有的错误块，不冒充前三种状态。

`data-source` 纪律照旧：盒子挂 `data-source="repo.forks"`，能力缺失时的文案把原因写进去；
每行都是 `textContent`（页面零 `innerHTML`）。

## 3. 被否决 / 不做的

- **不让页面从 `repo.get.capabilities` 再判一次**：那是第二次读同一个事实源，页面就会有两处
  判断可以漂移；`repo.forks.capability` 是这次读的**自述**。
- **不在本地绑定上返回空页**：G08 D5 已裁，「0 forks」是本地检出无法做出的断言。
- **不解析 / 不改写 `url`**：帧原样转发，安全是渲染层的事（G08 D2：PRP 不带协议知识）。
- **不新增「fork 数」卡片**：`repo.stats` 没有这个数，凭空加一张卡就是编数。
- **不动 network 子页**：它说的「本仓库网络中没有分支或 fork 的提交」是另一句话，等网络的
  读帧，不在这一刀。

## 4. 验收

1. `repo.forks` 出现在路由表、`07` §4.14.5 的方法表、`tests/protocol_cases.py` 的用例里
   （D06 的一致性套件按反射比对，缺一个就红）。
2. 服务读路径：fake 适配器 → 3 条 fork、翻页真实（第 1 页 2 条 + `nextCursor`，第 2 页 1 条 +
   `null`）；本地绑定 → `capability: null`，且**不调用**适配器。
3. 未知 `repoId` → `REPO_NOT_BOUND`。
4. 页面三态各有一句被 `test:` 断言的文案；`javascript:` 的 fork url **永远不进 `href`**。
5. `U04-S44` 在 `22-ui-parity-checklist.md` 翻 `done`，§1 计数重算（`node tools/acceptance/u00_coverage.mjs`
   绿），`u09_gate.mjs` 的 `ALLOWED_GAPS` 里删掉这一行（`no-todo` 会拦允许清单与状态不一致）。