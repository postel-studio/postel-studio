# M5 · 70–80% 发布：切片、DAG、裁决与成本

- **类型** 里程碑计划（不是代码切片）· **基线** `main = b69d4d4c1`（`0.4.3`，schema v13）
- **门禁** `15-build-plan-70.md` §6：§1.1 清单在**干净安装**上通过、UI 与原型 100% 对等（D29）、
  安全/性能/文档门禁全绿、发布说明与升级指南就位。
- **本文是给用户估算成本用的**：先看片数与墙钟，再决定要不要增加/削减。

## 0 · 前提：先修 P0（`U20`）

`0.4.1` 引入的 Markdown 渲染回归：`renderChatMarkdown` 每渲染一个文本段就把宿主清空，而
`body_model` 连行内 `` `code` `` 都分段（本例 **2156 字 → 243 段**），于是每条回答只剩最后一段
（实测：2156 字渲染成 `结构。`）。**数据库是完整的，只有页面错**。

它必须先修：后面所有 UI 验收与截图都在这个页面上做。

## 1 · 争用实测（决定 DAG 形状）

| 文件 | 提交数 | 含义 |
|---|---|---|
| `web/assets.py` | **57** | 18,080 行整页 UI 一个字符串 —— 所有 UI 切片都要写它 |
| `docs/codemap/06-pitfalls.md` | **115** | append-only |
| `tests/test_reverse_checks.py` | **94** | append-only |
| `scripts/gate-layers.py` | **44** | 新模块要登记 |

结论：不拆 `web/assets.py`，M5 的 5 个 UI 切片只能串行。所以 `C13` 是这一版的杠杆。

## 2 · 切片与 DAG

| # | 切片 | 交付 | 依赖 | 写范围 | 估时 |
|---|---|---|---|---|---|
| W0 | `U20` | P0 渲染修复 + 回归测试 | — | `web/` | 0.5 h |
| W1 | `C13` | `assets.py` → `web/assets/{shell,chat,repo,settings,trace,…}.py`，**页面输出逐字节不变** | U20 | `web/` | 1.5 h |
| W1 | `U21a` | 轨迹底座：schema **v14** `run_inputs` + 记录器 + `trajectory.list/get` | — | `storage/ api/ domain/` | 2 h |
| W1 | `G08` | 适配器面扩展：`listForks` + `submitReview` + capability + fake + 一致性用例 | — | `remote/` | 1.5 h |
| W1 | `C06` | 拆 append-only 三件套 | — | `tests/ docs/ scripts/` | 1 h |
| W2 | `U21b` | 轨迹界面 + JSONL 导出 + `thinking` 可见 | U21a, C13 | `web/assets/trace.py` | 1.5 h |
| W2 | `U31` | 远端 PR 评审（capability 门控） | G08, C13 | `web/assets/pulls.py api/` | 1.5 h |
| W2 | `U04-S44` | Insights forks 子页 | G08, C13 | `web/assets/insights.py` | 1 h |
| W2 | `U23` | **仓库会话的 @ 语义 + 归属守卫**（见 §3） | C13 | `api/runs.py web/assets/chat.py` | 1.5 h |
| W3 | `U07-S19` | 密度/语言/时区/聊天偏好：服务端键 + 接线 | C13 | `settings web/assets/settings.py` | 1 h |
| W3 | `U05-S20` | 聊天审批卡 →「查看提交」 | U21a | `api/runs.py web/assets/chat.py` | 1 h |
| W3 | `U22` | 导入智能体（入口解禁 + 真导入器） | C13 | `api/ web/assets/` | 1.5 h |
| W3 | `R09` | runtime 一致性套件（fake-provider 一个 runner） | — | `tests/ runtime/` | 1 h |
| W4 | `Q05` | 干净安装跑 Q01–Q05、发布说明、升级指南、parity 重跑 | 全部 | `docs/ scripts/` | 1.5 h |
| W4 | 发布 | tag `0.5.0` + PyPI + GitHub Release | Q05 | — | 0.5 h |

```text
W0  U20
W1  C13 ──┬── U21a ──┬── U21b
          ├── G08 ───┼── U31, U04-S44
          ├── C06     └── U23
W3  U07-S19 · U05-S20 · U22 · R09
W4  Q05 ──► 0.5.0
```

**必须串行**：schema 迁移（只有 `U21a`，v13→v14）、发布（`Q05` → tag）、`C13` 与其它 `web/` 写入。

## 3 · 裁决（用户 2026-12-05）

| 问题 | 裁决 |
|---|---|
| 仓库会话不 @ 时的行为 | **全局广播**：这个仓库的每个 Bot 各答一条 |
| 其他表面（PR / Issue 等） | **不广播**：必须点名（@ 一个，或显式选一个），绝不隐式扇出 |

因此 `U23` 的四条：

1. **仓库会话**：不 @ → 该仓库所有 Bot 各答一条（现在的代码就是这样，**但 U18 的 PR 描述写错了**，
   说"仓库一次一个人"——要改的是描述与规格，不是代码）。
2. **其它表面**：多点名在**内核**就被拒（`botIds` 长度 >1 只允许 `group` / `repo` 线程），
   不能只靠页面守。
3. **归属守卫**：`botIds` 里的每个 id 必须是该群聊的成员 / 该仓库的 Bot，否则
   `PERMISSION_DENIED`，一个字节不写。
4. **文案**：仓库里多人时写「仓库的 N 个 Bot」（群聊仍是「全员 N 个」）。

## 4 · 成本

| 口径 | 数 |
|---|---|
| 切片 | **15**（含 `U20`、2 chore、2 发布步骤） |
| 子代理会话 | 12（我本人做 `U20` 与发布） |
| 我的评审/合并 | 14 × 6–8 min ≈ **1.7 h** |
| 墙钟（3–4 路并行） | **≈ 10 h** |
| 墙钟（2 路保守） | **≈ 16 h** |
| 机器时间（验收+parity） | ≈ 2.5 h，可与切片重叠 |

按一天 6 h 有效工作：**1.5–2.5 个工作日**。

## 5 · 明确不做（M5 门禁不需要）

`Gitee/GitCode` 生产适配器（+3–4 h）、`U32` 外部 MCP OAuth（+2 h）、`E8 X01–X04`
（例程/多空间/常驻会话，+6 h 起且要改 §1.1）。

## 6 · 风险

| 切片 | 风险 | 兜底 |
|---|---|---|
| `C13` | 18k 行一个字符串，拆错就是整页白屏 | 拆前/拆后**页面字节 hash 相同**才允许合；拆的时候别的切片不许碰 `web/` |
| `U21a` | schema 迁移一锤子 | `.v13.bak` + `BEGIN IMMEDIATE` + 从真实 v13 根迁移的测试 |
| `U31` | 真的会往 GitHub 写 | fake 适配器 + capability 门控 + 恶意评审体用例；真实端点只跑一次 |

## 7 · 轨迹的形态（`U21`）

- **存什么**：每次 run 一份输入快照（system prompt / 历史切片长度 / tools / provider / model /
  reasoning_effort / limits / workspace），外加已有的 `events`（`text.delta`、`thinking.delta`、
  `tool.*`、`ask`、`usage`）。
- **给谁看**：按 **Bot** 索引（群聊/仓库的回合也是这个 Bot 的输入），按 run 存。
- **导出**：JSONL，第一行 header（输入快照），之后一行一步。
- **顺带**：`thinking.delta` 目前一个字都没显示过（本例 1304 条），轨迹视图让它第一次可见。
