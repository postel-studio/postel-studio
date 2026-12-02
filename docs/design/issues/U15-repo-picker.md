# U15 · 添加仓库：用系统文件夹选择器选路径，并自动探测仓库与上游

- **类型** 功能 + UI 修 · **大小** M · **分支** `feat/u15-repo-picker`
- **触发** 用户两句话：①「用 browser 打开一个文件夹，然后软件自动检测仓库|上游（或者没有上游）」；
  ②「下面那个选人的没有被拉宽，很窄，正常视觉效果肯定要和上面那些输入框一样宽」
- **写范围** `src/postel_studio/native_dialog.py`（新）、`src/postel_studio/api/`、
  `src/postel_studio/repo_service.py`、`src/postel_studio/domain/protocol.py`（若需常量）、
  `src/postel_studio/web/assets.py`、`tests/`、`docs/codemap/`、`scripts/gate-layers.py`

## 0. 现状（实测）

`#addrepo-modal` 现在有三个纯文本输入（名称 / 本地路径 / 上游）＋一个 Bot 多选块：

- `#repo-path` 要用户**手打绝对路径**；打错只能等 `repo.bind` 回 `NOT_A_REPO`；
- `#repo-upstream` **没有内核帧可发**，提交时只弹一句「上游没有内核帧，未发送」——
  也就是说这个字段目前是装饰；
- **宽度 bug**（用户截图）：`.nb-body` 是 `align-items: center`，输入框靠 `.grp-inp{width:100%}`
  撑满，而 `.grp-members` 没有宽度、于是缩成内容宽并居中 —— Bot 多选块比输入框窄一大截。

## 1. 两个决定

### D1 · 文件夹选择器在**内核侧**弹，不在页面里

浏览器**拿不到**用户选的绝对路径：`showDirectoryPicker()` 只给 handle（规范故意不给路径），
`<input webkitdirectory>` 只给相对路径。而我们要的是磁盘上的绝对路径（`repo.bind` 的输入）。

内核本来就跑在用户自己的机器上（loopback 单用户，05 §1.1），所以：
**帧 `repo.pick` → 内核调系统的文件夹选择器 → 回绝对路径**。这是唯一能真拿到路径的做法。

平台实现（`shutil.which` 依次尝试，第一个能用的）：
| 平台 | 命令 |
|---|---|
| Linux | `zenity --file-selection --directory --title=…` → stdout 一行路径（或 `kdialog --getexistingdirectory`） |
| macOS | `osascript -e 'POSIX path of (choose folder with prompt "…")'` |
| Windows | `powershell -NoProfile -Command "Add-Type -AssemblyName System.Windows.Forms; …FolderBrowserDialog…"` |

**失败一律诚实，不挂内核**：
| 情形 | 答案 |
|---|---|
| 用户点了取消 | `ok` + `{path: null, cancelled: true}`（**不是**错误） |
| 没有图形环境（`DISPLAY`/`WAYLAND_DISPLAY` 都空，或 ssh） | `NOT_SUPPORTED`，文案说「这台机器没有图形界面，请直接输入路径」 |
| 三平台的选择器命令都不在 | `NOT_SUPPORTED`，文案列出装哪个包（zenity / kdialog） |
| 选择器 180 s 没回 | `ADAPTER_TIMEOUT` |
| 选择器自己报错 | `INTERNAL`，文案带它的一行 stderr（经 `message_safe`） |

子进程纪律沿用 05 §3.3：字面 argv、`shell=False`、超时、`GIT_TERMINAL_PROMPT=0` 不需要但同理
不允许 shell 拼接。

### D2 · 选完立刻**探测**，探测是一个独立的只读帧

新帧 `repo.inspect {path}` → 只读、**不写库**、**不抛 `NOT_A_REPO`**：

```json
{"exists": true, "isRepo": true, "root": "/home/u/code/proj", "name": "proj",
 "originUrl": "git@github.com:o/p.git", "defaultBranch": "main", "alreadyBound": false}
{"exists": true, "isRepo": false, "reason": "这个目录不是 git 仓库"}
{"exists": false, "isRepo": false, "reason": "路径不存在"}
```

为什么是 `ok` 而不是错误帧：用户**正在输入**的路径不是错误，是"还没填好"。错误帧会在对话框里
弹红条、在日志里留一行，而这条信息的归宿是输入框下面那行灰字。`repo.bind` 仍然自己校验
（`BAD_CWD` / `NOT_A_REPO`），探测**不是**授权的替代品。

探测复用 `RepoService` 已有的两步（`_local_root` → `_repo_entity`），只是不写库：
`root`（子目录/bare 修正后）、`name`（目录名）、`originUrl`（**经 `redact_url`**，C05 的出口纪律）、
`defaultBranch`。

**上游字段的处理**：`repo.inspect` 给出的 `originUrl` 就是这个仓库真实的上游。
所以：
- 探测到上游 → 上游输入框填上它并**置为只读**，旁边写「来自 git remote origin」；
- 没有上游 → 输入框禁用，写「这个仓库没有 remote，绑定后可以在仓库设置里加」；
- 用户手填一个与 origin 不同的上游 → 保留但标明「内核没有设置上游的帧，这条不会发送」
  （诚实，与今天的行为一致，但不再是提交时才说）。

## 2. UI 改动

1. 本地路径输入框右侧加一个 **「浏览…」** 按钮（`#repo-browse`）：调 `repo.pick` →
   填路径 → 触发探测。没有图形环境时按钮仍可点，点了就是那句诚实的 `NOT_SUPPORTED` 文案
   （不预判禁用——预判会把"我明明有桌面"的用户挡在外面）。
2. 路径输入框 `change`/`blur` 时防抖 250 ms 调 `repo.inspect`，结果写进输入框下面一行状态
   （`#repo-detect`）：仓库名/默认分支/上游，或"不是 git 仓库"。
3. 名称输入框：用户没手填时，探测成功就填 `name`（不覆盖用户已输入的）。
4. **宽度修复**：`.nb-body` 的直接子块（`.grp-members`、`.grp-hint`、`.grp-row`、`.modal-error`）
   `align-self: stretch`，与 `.grp-inp` 同宽。**用几何断言证明**：`u15` 的浏览器验收读
   `#repo-members` 与 `#repo-path` 的 `getBoundingClientRect().width`，要求差 ≤ 1px
   （不是"看起来对了"）。

## 3. 边界矩阵

| 情形 | 期望 |
|---|---|
| 正常 git 仓库（有 origin） | 探测出 root/name/origin/defaultBranch，上游只读显示 |
| 正常 git 仓库（无 origin） | 探测出 root/name/defaultBranch，`originUrl: null`，上游禁用 |
| 粘贴的是**子目录** | `root` 修正到仓库根（S3 D2），`name` 用根的名字 |
| bare 仓库 | 接受（S3 D2），`defaultBranch` 可能是 null |
| 目录存在但非 git | `isRepo:false` + 一句人话，不弹红条 |
| 路径不存在 / 相对路径 | `exists:false` 或 `isRepo:false` + 人话；`repo.bind` 仍然独立校验 |
| 用户取消选择器 | `ok` + `cancelled:true`，页面什么都不改 |
| 无图形环境 | `NOT_SUPPORTED` + 告诉用户直接输入 |
| 探测期间用户又改了路径 | 旧的探测结果不得覆盖新的（按输入序号丢弃） |
| 仓库已经绑定过 | `alreadyBound: true`，页面上提示"已绑定，添加会复用"（`repo.bind` 的 reused） |

## 4. 验收 → 测试

| # | 验收 | 测试 |
|---|---|---|
| 1 | 三平台命令表 + 输出解析（含路径里有空格/换行） | `tests/test_native_dialog.py::test_*_command_and_parse` |
| 2 | 没有图形环境 → `NOT_SUPPORTED` 且**不**起子进程 | `::test_headless_is_not_supported_without_spawning` |
| 3 | 取消 → `cancelled:true` 且是 `ok` | `::test_cancel_is_an_ok_answer` |
| 4 | 超时 → `ADAPTER_TIMEOUT` | `::test_timeout_is_adapter_timeout` |
| 5 | stderr 不泄漏成堆栈 | `::test_stderr_is_one_safe_line` |
| 6 | `repo.inspect` 在真实仓库/子目录/bare/非仓库/不存在 五种情形 | `tests/test_repo_inspect.py` |
| 7 | 探测不写库、不改变已绑定状态 | 同上（前后 `repo.list` 相同） |
| 8 | `originUrl` 经脱敏 | `test_inspect_redacts_a_credential_bearing_origin` |
| 9 | 浏览器：点浏览 → 路径填入 → 探测行出现（真实内核，`repo.pick` 用注入的假选择器） | `tools/acceptance/u15_repo_picker.mjs` |
| 10 | **几何**：`.grp-members` 与 `.grp-inp` 同宽（≤1px） | 同上 |

`repo.pick` 的**真**系统对话框无法在 CI 里点，所以：帧本身接受一个**注入的选择器**
（组合根注入 `native_dialog.DirectoryPicker`；测试注入一个返回固定路径的假实现）。
浏览器验收因此能验"点了浏览之后页面的行为"，而平台命令的解析由 pytest 覆盖。

## 5. 可执行证据

```bash
bash scripts/check.sh fast                                  # 迭代
uv run pytest tests/test_native_dialog.py tests/test_repo_inspect.py -q
node tools/acceptance/u15_repo_picker.mjs                   # 真 Chrome + 真内核（假选择器）
bash scripts/check.sh all && bash scripts/check.sh parity
```

## 6. 非目标

- 不做"拖拽文件夹到窗口"（另一个手势，另说）；
- 不给 `repo.bind` 加 `upstream` 参数（07 §4.14.1 冻结；要加是 D 线的加法，本片只做**诚实展示**）；
- 不做跨平台打包（zenity/kdialog 缺失就是缺，文案里说清）。

## 7. 未决 / 后续

1. 内核在**远程/容器**里跑时（将来多人形态），"内核弹对话框"就不再合适——那时应该改成
   页面侧上传/列举。本片的 `NOT_SUPPORTED` 分支就是那个未来的入口。
2. 上游的**可写**支持（`repo.set-upstream`）需要 D 线加一个帧 + 权限与审计；本片只读展示。