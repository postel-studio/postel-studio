# 06 · 陷阱清单

> 上游：[README.md](README.md) · 相关：[05-change-impact](05-change-impact.md)

**这一页是整个 Code Map 最有价值的部分。** 每条都是**真人踩过**的坑，不是臆测。

**收录标准**：让某人花了超过 15 分钟才想明白的事。
**维护**：修掉后标「已修 + 怎么修的」，**不要删**——下一个人需要知道这里有坑。

---

## 页面（C06 拆分）

拆分原因与迁移规则见 [C06 spec](../design/issues/C06-append-only-split.md)。
本页是索引；条目本体按时代分在下面 8 页里，条目文字与 `### T…` 标题**逐字未改**。

| 页 | 内容 | T 范围 | 条数 |
|---|---|---|---|
| [era-1-bootstrap](06-pitfalls/era-1-bootstrap.md) | 启动与退出 · 日志 · 前端 · 协议与帧 · 依赖与结构 · 测试 · 门禁 · 安全 | T1–T24, T39–T41, T60 | 28 |
| [era-2-repo-data](06-pitfalls/era-2-repo-data.md) | 用户数据与子进程 · 审核退回 · 分支列表与 ref 解析 · 差异视图 · Bot 与 charter | T25–T38, T42–T43, T60 | 17 |
| [era-3-orchestration](06-pitfalls/era-3-orchestration.md) | 派活与编排 · 数据层 · 远端与凭据 · 远端兼容层 · 远端标记 | T44–T60, T63 | 18 |
| [era-4-sessions](06-pitfalls/era-4-sessions.md) | 已知未决问题 · 会话与持久化 · 调度与运行 · 远端缓存 · 备份与恢复 | T61–T63, T65–T66 | 5 |
| [era-5-repo-domain](06-pitfalls/era-5-repo-domain.md) | 提交与评审 · 重启记账 · 集成 · 一条通用教训 · 文档与代码地图 | T64, T67–T72 | 7 |
| [era-6-ui](06-pitfalls/era-6-ui.md) | 前端交互 · 并发与取消 · 前端主题与焦点陷阱 · 凭据出口 | T63–T65, T73–T83 | 14 |
| [era-7-gates](06-pitfalls/era-7-gates.md) | 门禁与证据 · 帧 message 的脱敏 · 协议扩展 · 并发测试的闸门 · 仓库视图 · 并行测试的时序假设 | T84–T99 | 16 |
| [era-8-parity](06-pitfalls/era-8-parity.md) | 接线缺口 · U08 首次出现 · U09 首次出现 · C13 页面拆分 · U26 导入暂存 · U29 流式回归 | T100–T139（缺 T133） | 39 |

**维护规则**：新陷阱追加到**当前时代页**（现在最新是 `era-8-parity.md`；开新时代就新建一页并在上表加一行）。
**不要**改动已有的 `### T…` 标题文字——别的文档按锚点链接它们；也不要把条目在页之间搬来搬去。
**重复的 T 号是历史事实**（T60/T63/T64/T65 各有两个条目）：不要给它们重新编号，那会让所有旧引用指向别的坑。

## T 编号 → 页

| T | 页 |
|---|---|
| T1 | [era-1-bootstrap](06-pitfalls/era-1-bootstrap.md) |
| T2 | [era-1-bootstrap](06-pitfalls/era-1-bootstrap.md) |
| T3 | [era-1-bootstrap](06-pitfalls/era-1-bootstrap.md) |
| T4 | [era-1-bootstrap](06-pitfalls/era-1-bootstrap.md) |
| T5 | [era-1-bootstrap](06-pitfalls/era-1-bootstrap.md) |
| T6 | [era-1-bootstrap](06-pitfalls/era-1-bootstrap.md) |
| T7 | [era-1-bootstrap](06-pitfalls/era-1-bootstrap.md) |
| T8 | [era-1-bootstrap](06-pitfalls/era-1-bootstrap.md) |
| T9 | [era-1-bootstrap](06-pitfalls/era-1-bootstrap.md) |
| T10 | [era-1-bootstrap](06-pitfalls/era-1-bootstrap.md) |
| T11 | [era-1-bootstrap](06-pitfalls/era-1-bootstrap.md) |
| T12 | [era-1-bootstrap](06-pitfalls/era-1-bootstrap.md) |
| T13 | [era-1-bootstrap](06-pitfalls/era-1-bootstrap.md) |
| T14 | [era-1-bootstrap](06-pitfalls/era-1-bootstrap.md) |
| T15 | [era-1-bootstrap](06-pitfalls/era-1-bootstrap.md) |
| T16 | [era-1-bootstrap](06-pitfalls/era-1-bootstrap.md) |
| T17 | [era-1-bootstrap](06-pitfalls/era-1-bootstrap.md) |
| T18 | [era-1-bootstrap](06-pitfalls/era-1-bootstrap.md) |
| T19 | [era-1-bootstrap](06-pitfalls/era-1-bootstrap.md) |
| T20 | [era-1-bootstrap](06-pitfalls/era-1-bootstrap.md) |
| T21 | [era-1-bootstrap](06-pitfalls/era-1-bootstrap.md) |
| T22 | [era-1-bootstrap](06-pitfalls/era-1-bootstrap.md) |
| T23 | [era-1-bootstrap](06-pitfalls/era-1-bootstrap.md) |
| T24 | [era-1-bootstrap](06-pitfalls/era-1-bootstrap.md) |
| T25 | [era-2-repo-data](06-pitfalls/era-2-repo-data.md) |
| T26 | [era-2-repo-data](06-pitfalls/era-2-repo-data.md) |
| T27 | [era-2-repo-data](06-pitfalls/era-2-repo-data.md) |
| T28 | [era-2-repo-data](06-pitfalls/era-2-repo-data.md) |
| T29 | [era-2-repo-data](06-pitfalls/era-2-repo-data.md) |
| T30 | [era-2-repo-data](06-pitfalls/era-2-repo-data.md) |
| T31 | [era-2-repo-data](06-pitfalls/era-2-repo-data.md) |
| T32 | [era-2-repo-data](06-pitfalls/era-2-repo-data.md) |
| T33 | [era-2-repo-data](06-pitfalls/era-2-repo-data.md) |
| T34 | [era-2-repo-data](06-pitfalls/era-2-repo-data.md) |
| T35 | [era-2-repo-data](06-pitfalls/era-2-repo-data.md) |
| T36 | [era-2-repo-data](06-pitfalls/era-2-repo-data.md) |
| T37 | [era-2-repo-data](06-pitfalls/era-2-repo-data.md) |
| T38 | [era-2-repo-data](06-pitfalls/era-2-repo-data.md) |
| T39 | [era-1-bootstrap](06-pitfalls/era-1-bootstrap.md) |
| T40 | [era-1-bootstrap](06-pitfalls/era-1-bootstrap.md) |
| T41 | [era-1-bootstrap](06-pitfalls/era-1-bootstrap.md) |
| T42 | [era-2-repo-data](06-pitfalls/era-2-repo-data.md) |
| T43 | [era-2-repo-data](06-pitfalls/era-2-repo-data.md) |
| T44 | [era-3-orchestration](06-pitfalls/era-3-orchestration.md) |
| T45 | [era-3-orchestration](06-pitfalls/era-3-orchestration.md) |
| T46 | [era-3-orchestration](06-pitfalls/era-3-orchestration.md) |
| T47 | [era-3-orchestration](06-pitfalls/era-3-orchestration.md) |
| T48 | [era-3-orchestration](06-pitfalls/era-3-orchestration.md) |
| T49 | [era-3-orchestration](06-pitfalls/era-3-orchestration.md) |
| T50 | [era-3-orchestration](06-pitfalls/era-3-orchestration.md) |
| T51 | [era-3-orchestration](06-pitfalls/era-3-orchestration.md) |
| T52 | [era-3-orchestration](06-pitfalls/era-3-orchestration.md) |
| T53 | [era-3-orchestration](06-pitfalls/era-3-orchestration.md) |
| T54 | [era-3-orchestration](06-pitfalls/era-3-orchestration.md) |
| T55 | [era-3-orchestration](06-pitfalls/era-3-orchestration.md) |
| T56 | [era-3-orchestration](06-pitfalls/era-3-orchestration.md) |
| T57 | [era-3-orchestration](06-pitfalls/era-3-orchestration.md) |
| T58 | [era-3-orchestration](06-pitfalls/era-3-orchestration.md) |
| T59 | [era-3-orchestration](06-pitfalls/era-3-orchestration.md) |
| T60 | [era-1-bootstrap](06-pitfalls/era-1-bootstrap.md) · [era-2-repo-data](06-pitfalls/era-2-repo-data.md) · [era-3-orchestration](06-pitfalls/era-3-orchestration.md) |
| T61 | [era-4-sessions](06-pitfalls/era-4-sessions.md) |
| T62 | [era-4-sessions](06-pitfalls/era-4-sessions.md) |
| T63 | [era-3-orchestration](06-pitfalls/era-3-orchestration.md) · [era-4-sessions](06-pitfalls/era-4-sessions.md) · [era-6-ui](06-pitfalls/era-6-ui.md) |
| T64 | [era-5-repo-domain](06-pitfalls/era-5-repo-domain.md) · [era-6-ui](06-pitfalls/era-6-ui.md) |
| T65 | [era-4-sessions](06-pitfalls/era-4-sessions.md) · [era-6-ui](06-pitfalls/era-6-ui.md) |
| T66 | [era-4-sessions](06-pitfalls/era-4-sessions.md) |
| T67 | [era-5-repo-domain](06-pitfalls/era-5-repo-domain.md) |
| T68 | [era-5-repo-domain](06-pitfalls/era-5-repo-domain.md) |
| T69 | [era-5-repo-domain](06-pitfalls/era-5-repo-domain.md) |
| T70 | [era-5-repo-domain](06-pitfalls/era-5-repo-domain.md) |
| T71 | [era-5-repo-domain](06-pitfalls/era-5-repo-domain.md) |
| T72 | [era-5-repo-domain](06-pitfalls/era-5-repo-domain.md) |
| T73 | [era-6-ui](06-pitfalls/era-6-ui.md) |
| T74 | [era-6-ui](06-pitfalls/era-6-ui.md) |
| T75 | [era-6-ui](06-pitfalls/era-6-ui.md) |
| T76 | [era-6-ui](06-pitfalls/era-6-ui.md) |
| T77 | [era-6-ui](06-pitfalls/era-6-ui.md) |
| T78 | [era-6-ui](06-pitfalls/era-6-ui.md) |
| T79 | [era-6-ui](06-pitfalls/era-6-ui.md) |
| T80 | [era-6-ui](06-pitfalls/era-6-ui.md) |
| T81 | [era-6-ui](06-pitfalls/era-6-ui.md) |
| T82 | [era-6-ui](06-pitfalls/era-6-ui.md) |
| T83 | [era-6-ui](06-pitfalls/era-6-ui.md) |
| T84 | [era-7-gates](06-pitfalls/era-7-gates.md) |
| T85 | [era-7-gates](06-pitfalls/era-7-gates.md) |
| T86 | [era-7-gates](06-pitfalls/era-7-gates.md) |
| T87 | [era-7-gates](06-pitfalls/era-7-gates.md) |
| T88 | [era-7-gates](06-pitfalls/era-7-gates.md) |
| T89 | [era-7-gates](06-pitfalls/era-7-gates.md) |
| T90 | [era-7-gates](06-pitfalls/era-7-gates.md) |
| T91 | [era-7-gates](06-pitfalls/era-7-gates.md) |
| T92 | [era-7-gates](06-pitfalls/era-7-gates.md) |
| T93 | [era-7-gates](06-pitfalls/era-7-gates.md) |
| T94 | [era-7-gates](06-pitfalls/era-7-gates.md) |
| T95 | [era-7-gates](06-pitfalls/era-7-gates.md) |
| T96 | [era-7-gates](06-pitfalls/era-7-gates.md) |
| T97 | [era-7-gates](06-pitfalls/era-7-gates.md) |
| T98 | [era-7-gates](06-pitfalls/era-7-gates.md) |
| T99 | [era-7-gates](06-pitfalls/era-7-gates.md) |
| T100 | [era-8-parity](06-pitfalls/era-8-parity.md) |
| T101 | [era-8-parity](06-pitfalls/era-8-parity.md) |
| T102 | [era-8-parity](06-pitfalls/era-8-parity.md) |
| T103 | [era-8-parity](06-pitfalls/era-8-parity.md) |
| T104 | [era-8-parity](06-pitfalls/era-8-parity.md) |
| T105 | [era-8-parity](06-pitfalls/era-8-parity.md) |
| T106 | [era-8-parity](06-pitfalls/era-8-parity.md) |
| T107 | [era-8-parity](06-pitfalls/era-8-parity.md) |
| T108 | [era-8-parity](06-pitfalls/era-8-parity.md) |
| T109 | [era-8-parity](06-pitfalls/era-8-parity.md) |
| T110 | [era-8-parity](06-pitfalls/era-8-parity.md) |
| T111 | [era-8-parity](06-pitfalls/era-8-parity.md) |
| T112 | [era-8-parity](06-pitfalls/era-8-parity.md) |
| T113 | [era-8-parity](06-pitfalls/era-8-parity.md) |
| T114 | [era-8-parity](06-pitfalls/era-8-parity.md) |
| T115 | [era-8-parity](06-pitfalls/era-8-parity.md) |
| T116 | [era-8-parity](06-pitfalls/era-8-parity.md) |
| T117 | [era-8-parity](06-pitfalls/era-8-parity.md) |
| T118 | [era-8-parity](06-pitfalls/era-8-parity.md) |
| T119 | [era-8-parity](06-pitfalls/era-8-parity.md) |
| T120 | [era-8-parity](06-pitfalls/era-8-parity.md) |
| T121 | [era-8-parity](06-pitfalls/era-8-parity.md) |
| T122 | [era-8-parity](06-pitfalls/era-8-parity.md) |
| T123 | [era-8-parity](06-pitfalls/era-8-parity.md) |
| T124 | [era-8-parity](06-pitfalls/era-8-parity.md) |
| T125 | [era-8-parity](06-pitfalls/era-8-parity.md) |
| T126 | [era-8-parity](06-pitfalls/era-8-parity.md) |
| T127 | [era-8-parity](06-pitfalls/era-8-parity.md) |
| T128 | [era-8-parity](06-pitfalls/era-8-parity.md) |
| T129 | [era-8-parity](06-pitfalls/era-8-parity.md) |
| T130 | [era-8-parity](06-pitfalls/era-8-parity.md) |
| T131 | [era-8-parity](06-pitfalls/era-8-parity.md) |
| T132 | [era-8-parity](06-pitfalls/era-8-parity.md) |
| T134 | [era-8-parity](06-pitfalls/era-8-parity.md) |
| T135 | [era-8-parity](06-pitfalls/era-8-parity.md) |
| T136 | [era-8-parity](06-pitfalls/era-8-parity.md) |
| T137 | [era-8-parity](06-pitfalls/era-8-parity.md) |
| T138 | [era-8-parity](06-pitfalls/era-8-parity.md) |
| T139 | [era-8-parity](06-pitfalls/era-8-parity.md) |
