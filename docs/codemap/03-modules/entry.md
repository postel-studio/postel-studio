# 03 · entry — `src/postel_studio/__init__.py`

> 层 L0 · 160 行 · 上游：[模块索引](README.md)

## 职责

CLI 入口。解析 argv，把 `serve` 交给 `api/server.py`、`doctor` 交给 `diagnostics.py`，
`version` 直接打印。

## 符号表

| 符号 | 行 | 做什么 | 谁在用 |
|---|---|---|---|
| `__version__` | 15 | **版本号的唯一事实源** | `server.py`、`app.py`、`paths.py`、`test_server_boot.py` |
| `main(argv)` | 18 | CLI 入口，返回退出码 | `pyproject.toml` 的 `[project.scripts]`、`test_smoke.py`、`test_doctor.py` |
| `--version` | 27 | **Q05 D2**：`action="version"`，打印 `__version__` 退出 0（发版探针的常规写法） | `test_q05_version.py` |
| `doctor` 子命令 | 43 | **S19**：函数内 import `diagnostics.run`，返回它的退出码 | `test_doctor.py::test_cli_subcommand_is_wired` |
| `LOOPBACK` | — | 从 `server.py` 导入（函数内） | — |

## 关键决策与理由

### 为什么 `main()` 接受 `argv`

让测试**直接调用**而不用起子进程。`test_smoke.py` 就是这么测参数校验的。
副作用是 `main()` 可以被反复调用（无全局状态），**新加子命令时不要引入模块级可变状态**。

### 为什么 `serve` / `paths` 的函数内 import

让 `postel-studio version` 和 `--help` **不必加载 fastapi/uvicorn**。

`srv` 相关 import 放在 `if args.cmd == "serve":` 里面，所以：
- `postel-studio version` → 只加载 argparse（毫秒级）
- `postel-studio serve` → 才加载 fastapi/uvicorn

**别把这两个 import 挪到模块顶部**——会拖慢一个纯打印命令。

### 为什么 `--host` 的校验在 CLI 层而不在 `server.py`

`socket.bind` 那里其实已经硬编码 `LOOPBACK`，绑不到别的地址。CLI 这一层是**为了给出
清晰的错误码**（`HOST_NOT_ALLOWED`，退出码 2），而不是让用户看到底层 socket 报错。

两道关：CLI 层拒绝（给人看）+ `server.listen()` 只绑 loopback（真正的保障）。
**不要只留一道**——只留 CLI 那道，将来有人直接调 `serve()` 就绕过了。

### 退出码约定

| 码 | 场景 |
|---|---|
| `0` | 正常（含 `version`、`--help`、`doctor` 没有 fail 项） |
| `1` | `KERNEL_ALREADY_RUNNING` / `LISTEN_FAILED` / `PORT_INVALID` / `STATE_ROOT_UNAVAILABLE`（Q05）；`doctor` 至少一项 fail |
| `2` | `HOST_NOT_ALLOWED`（参数类错误，argparse 也走 2） |

`doctor` 的 `warn` **不影响**退出码（S19 D3）：内核没跑是全新安装的常态，
`doctor && …` 不该在健康机器上断掉。

见 [07-api-contract §1.3](../../design/07-api-contract.md)。

## 修改须知

| 如果你要… | 还要改 |
|---|---|
| 加子命令 | `test_smoke.py`；`README.md` 的用法段；退出码表（若它有新码） |
| 改版本号 | **两处**：这里 + `pyproject.toml:version`（`uv_build` 从它取），然后跑 `tests/test_q05_version.py` —— 页面/README/文档里的「当前版本槽位」由它机械对账，见下 |
| 改退出码 | `07-api-contract §1.3` 的表 + `test_smoke.py` |

> **版本号有两个来源，且只有两个**：`pyproject.toml:version`（打包用，决定 wheel 文件名）和
> `__init__.py:__version__`（运行时用，页面 `<meta name="postel-version">`、页脚、`server.json`
> 与锁文件都读它）。它们是**同一个数字的两份副本**，发版时必须一起改。
> 曾经在 `paths.py` 里出现过第三份（硬编码 `_VERSION`），S1 审核时删掉了。
>
> **Q05 起这件事有测试**（不只是注释）：`tests/test_q05_version.py` 断言两份事实相等，并把
> 「当前版本会出现的槽位」逐条对账（页面两个占位符、渲染后的 meta/页脚、README 的状态行与启动
> banner、`docs/codemap/01-overview.md` 的 `server.json` 样例），外加一条「src 里除包根外不许有
> 版本字面量」与「docs 里旧版本号必须在历史清单内」的扫描。所以 bump 只改两处、跑一次测试；
> **改完不跑它 = 半落地**，这正是 Q05 要挡的。

## 测试

| 测试 | 守什么 |
|---|---|
| `tests/test_smoke.py` | `version` 输出、`--host 0.0.0.0` → 退出码 2、`--port -1` → 退出码 1 |
| `tests/test_q05_version.py` | 两份版本事实 + 每个「当前版本槽位」+ 无残留旧版本字面量（Q05） |
