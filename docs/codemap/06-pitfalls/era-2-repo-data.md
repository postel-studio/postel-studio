# 06 · Era 2 · user data, review, branches, diff, bots (S3–S8)

> 上游：[06-pitfalls 索引](../06-pitfalls.md) · 相关：[README.md](../README.md)

---

## 用户数据与子进程（S3 首次出现）

### T25 ❌ `git -C <dir> rev-parse --show-toplevel` 会 discover 到父目录 → 普通目录被"绑定成功"（已修）

**现象**：粘 `/tmp`（一个普通目录）点「绑定」→ 成功，左栏出现 `demo`。

**原因**：`rev-parse --show-toplevel` **不是**"这里是不是仓库"的判据，它是"这里**属于**哪个
工作区"。git 会从 `-C` 给的目录一路向上找 `.git`：

```bash
$ mkdir -p /tmp/ps/outer && git -C /tmp/ps/outer init -q
$ mkdir -p /tmp/ps/plain
$ git -C /tmp/ps/plain rev-parse --show-toplevel
/tmp/ps/plain          # 普通目录自带 .git → 是根
$ mkdir -p /tmp/ps/outer/sub
$ git -C /tmp/ps/outer/sub rev-parse --show-toplevel
/tmp/ps/outer          # 子目录 → 父仓库根（这是 D2 要的正确行为）
```

两条行为共用一个命令，但语义不同。测试里更糟：`tmp_path` 下必然有一堆平级仓库，
于是**每个**普通目录都会被答"是"。终态修法试了三版：

| 版本 | 做法 | 结果 |
|---|---|---|
| v1 | `repo_root()` 返回非 `None` 就算仓库 | ❌ 普通目录、`/tmp` 都过了 |
| v2 | 再要求 `root == target` | ❌ 子目录校正（D2）全断，粘 `proj/src` 变 `NOT_A_REPO` |
| v3 | 要求 `target.is_relative_to(root.parent)`（"根在目标祖先链的紧邻一级"） | ❌ `deep` 的祖先链就含 `root.parent`，恒真 |
| **v4（现行）** | **`target/.git` 存在 → 是根；否则逐级向上找第一个带 `.git` 的祖先；都不是 → `NOT_A_REPO`** | ✅ |

**已修**：`api/repository.py:_bindable_root()` —— 只看**文件系统**（`path/.git` 是否存在），
**不拿 git 的 discover 当判据**；裸仓库才问 git（`rev-parse --is-bare-repository`）。

**别再踩**：
- `gitops.repo_root()` / `is_repo()` 的 docstring 里都写了"别单独当判据"，不是客套话。
- 回归锁：`test_bind.py::test_root_level_plain_directory_that_contains_a_repo_is_not_a_repo`，
  它专门在一个普通目录下面建一个真仓库来制造歧义。
- **接受的近似**：`outer/proj/plain/deep` 与 `outer/proj/src` 在路径上无法区分，前者会被
  校到 `outer/proj`（见 U11）。这条如实记着，别假装解决了。

### T26 ❌ SQLite 的 `ON CONFLICT` 只更新**命中那条约束**的列 → `repo_id` 静默不更新（已修）

**现象**：仓库先无 origin 绑定，再 `git remote add origin` 重绑 → 返回值是新的 URL 哈希
`89473a01e438`，但库里那一行的 `repo_id` 还是旧的路径哈希。**同一条记录，契约是两个 id。**

**原因**（最小复现，不经过本项目代码）：

```python
SQL = (
    "INSERT INTO repos VALUES (?,?,?,?,?) "
    "ON CONFLICT(repo_id) DO UPDATE SET path=excluded.path "
    "ON CONFLICT(path) DO UPDATE SET origin_url=excluded.origin_url"
)
c.execute(SQL, ("aaa", "/p", None, "main", 1.0))
# 第二次命中的是 path 约束；repo_id 不在那个分支的 SET 里
c.execute(SQL, ("bbb", "/p", "https://u", "main", 2.0))
# 结果：[('aaa', '/p', 'https://u', 'main', 1.0)]   ← repo_id 仍是 aaa
```

`ON CONFLICT(path)` 分支只执行它自己 `DO UPDATE SET` 里列的列；`repo_id` 不在里面就不更新。
（而且这条语句只允许"一个冲突目标命中"，两条 `ON CONFLICT` 是 SQLite 的扩展写法，
真正的 upsert 想把 "id 冲突" 与 "path 冲突" 两件事都办掉，可读性也很差。）

**已修**：`storage/db.py:RepoStore.upsert()` 换成**一个事务里的三步**——
按 `path` 命中 → `UPDATE`（含 `repo_id`）；否则按 `repo_id` 命中 → `UPDATE`（含 `path`）；
都没有 → `INSERT`。三行 SQL，每步都能单独读懂。

**别再踩**：把 `upsert` 改回单条 `INSERT … ON CONFLICT` 之前，先跑
`test_rebinding_after_origin_added_updates_the_row`。

> **S3.5 更新**：这条测试的语义已经反过来了——现在断言的是 **id 不变**（U9 已修，见 T32 与
> 08 §6）。所以 `upsert` 按 path 命中的那条 `UPDATE` **不许**再写 `repo_id`。

### T27 ❌ 断连时的空列表会撒谎（已修）

**现象（S3 初版设计时会踩）**：仓库区只在"连上"时渲染；断连时 `repo-list` 为空、`repo-empty`
也不显示——看起来像"没有仓库"。

**D1 的原话**：「若内核不在（连接断了），左栏就没有仓库列表。UI 必须显示「已断开」而不是空列表」。

**已修**：`#repos` 有四个 `data-state`（`loading` / `reconnecting` / `ready` / `disconnected`），
**初始值就是 `loading`**；只有 `ready` 时才显示列表与空态，其它三种状态显示一句状态文案
（「已断开：内核没有连着，仓库列表未知」）并隐藏 `#repo-list` 与 `#repo-empty`
（`web/assets/motion.py:1850` 的 `setRepoState()`）。

**别再踩**：
- 空态（「还没有绑定仓库」）**只能**在"真的拿到了一个数组"之后出现。
- 浏览器验收时专门做了这一步：CDP 断网 → 读 DOM（`listVisible:false`、
  `emptyVisible:false`、`stateText:"已断开：…"`）→ 恢复网络 → 点「重连」→ 列表回来。
- pytest 里**没有**这个行为的自动化测试（T9 的老问题）。

### T28 ⚠️ 测试环境的 `tmp_path` 下必然有别的仓库 —— 别拿它当"普通目录"

这是 T25 的推论，单独列出来因为它坑人不只一次：**测试里构造"非 git 目录"时，
不能只 `mkdir` 一个 `tmp_path/xxx`**，因为 `tmp_path` 的其他兄弟目录可能已经是仓库。
S3 的 `repo_factory` 把仓库统一建在 `tmp_path/repos/` 下，而"非仓库"用例显式
`shutil.rmtree(x / ".git")`，就是为了让意图（"这确实不是仓库"）不依赖运气。

---

## 审核退回（S3 复审）

### T29 ❌ 粘 `.git` 内部路径会被**静默改绑到外层仓库**（审核发现，已修）

**现象**（审核者构造，实测复现）：

```
粘 <repo>/.git          → 成功，落库 path = <repo>
粘 <repo>/.git/objects  → 成功，落库 path = <repo>
```

**原因**：T25 的修法里那条"逐级向上找第一个带 `.git` 的祖先"——`.git/objects` 的祖先链上
正好有 `<repo>/.git`，于是它被当成"`<repo>` 的子目录"校上去了。**D2 那个坑（用户以为绑了 A
其实绑了 B）换了入口重现**：用户明确粘的是 `.git` 内部，系统不报错，还绑了别的东西。
我自己的 U 清单里没有它，因为我的对照表只想到"普通目录"，没想到"仓库自己的实现细节"。

**已修（第一版，有缺陷）**：`_inside_git_dir()` —— "目标自身或任何祖先的名字是 `.git`"
→ `NOT_A_REPO`。**这一版本身是坏的，见 T31。** 判据最终落成"相对已确认的 `root`"：

```python
relative = target.relative_to(root)
if any(part == ".git" for part in relative.parts):
    return True
```

即：**从仓库根走到目标的那一段路里有没有 `.git`**。root 由 `_bindable_root()` 先求出，
`_inside_git_dir(root, target)` 再判——判据必须拿到 root，不能只看绝对路径。

| 路径 | root | 相对路径 | 判定 |
|---|---|---|---|
| `outer`（工作区根） | 它自己 | `""` | 能绑 |
| `outer/src`（真子目录） | `outer` | `src` | 能绑（校到 `outer`） |
| `outer/.git` / `outer/.git/objects` | `outer` | `.git` / `.git/objects` | **`NOT_A_REPO`** |
| worktree 根（`.git` 是**文件**） | 它自己 | `""` | 能绑（**别把它一起打死**） |
| `/tmp/edge/.git/workspace`（父目录叫 `.git` 的合法仓库） | 它自己 | `""` | **能绑（T31）** |

**别再踩**：
- 回归锁三条：`test_bind_git_directory_itself_is_not_a_repo`、
  `test_bind_path_inside_the_git_directory_is_not_a_repo`、
  `test_bind_refuses_any_path_with_a_dot_git_segment`；防误伤三条：
  `test_worktree_root_with_git_file_still_binds`、
  `test_worktree_subdirectory_still_corrects_to_the_worktree_root`、
  `test_repo_root_whose_parent_is_named_dot_git_still_binds`（+ 它的子目录版）。
- 反向验证（三条，都在 `test_reverse_checks.py` 里固化了）：删掉判定 → 3 条红；只判尾段
  → `.git/objects` 逃逸；**改成"整条绝对路径任意段 = `.git`" → 误杀合法仓库（T31 那条红）**。
- **教训**：判定"用户粘的是不是仓库入口"时，要连同"这个路径在仓库内部扮演什么角色"一起想
  （`.git`、`.git/objects`、`.git/index` 都是实现细节，不是入口）。只想到"目录 vs 仓库"
  会漏掉一整类。

### T31 ❌ 拒绝得太多：父目录恰好叫 `.git` 的**合法仓库**被误杀（复审核回，已修）

**现象**（复审核退时实测）：

```
/tmp/edge/.git/workspace     ← 一个合法仓库：自己有 .git、有提交、能 git status
  → NOT_A_REPO               ❌ 它只是"父目录正好叫 .git"
```

**原因**：T29 的第一版写成 `any(part == ".git" for part in target.parts)`，判的是**整条绝对
路径**的每一段。于是只要 `/tmp` · `/home/u/proj` 之上任何一层目录叫 `.git`，下面就全被拒。
**这是修 T29 时自己引进的新缺陷**：我把"用户粘了 `.git` 内部"和"路径里恰好有 `.git` 这个名字"
混成一件事——前者相对于**仓库根**有意义，后者相对于**文件系统根**没有意义。

**已修**：先求 `root`，再判 `target.relative_to(root)` 里有没有 `.git` 段（见 T29 的代码块）。
`root == target` 时相对路径为空，若 `target.name == ".git"` 仍拒绝（直接粘 `.git` 的兜底）。

**别再踩**：
- 两条回归锁：`test_repo_root_whose_parent_is_named_dot_git_still_binds`、
  `test_subdirectory_of_a_repo_whos_parent_is_named_dot_git_still_corrects`。
- 反向验证：把判据换回"整条绝对路径任意段 = `.git`" → 上述两条红（已固化在
  `test_reverse_checks.py` 的 `T31：...` 那一条）。
- **通用教训（比缺陷本身值钱）**：**"拒绝得太少"和"拒绝得太多"要有一对反向锁**。
  任何"不许 X"的判定，都要同时写一条"合法的 X' 必须仍然能通过"——否则修完泄漏很容易
  顺手改出一个误杀，而误杀在测试里**看起来是绿的**（原来的用例只测"该拒的拒了"）。
  S3 两次退回都是这个形状：第一次退"漏了 `.git`"，第二次退"补得太狠"。

### T30 ❌ 反向验证里的"变绿假象"：注入跑了，但被测测试读的**不是被注入的代码**（已修）

固化 `tests/test_reverse_checks.py` 时踩到三次，每一次都表现为"注入缺陷了，测试还是绿的"：

| # | 假象 | 根因 |
|---|---|---|
| 1 | `Kernel`（真内核子进程）看到的是**已安装的包**，不是 `PYTHONPATH` 指的副本 | `gateway_util.Kernel` 用 `.venv/bin/postel-studio` 且 `env.pop("PYTHONPATH")`。要让内核读副本得用 `python -m pytest`（`-m` 把 cwd 放进 `sys.path[0]`） |
| 2 | 静态 AST 守卫从**测试文件**反推 `src/`（`__file__.parents[1]/"src"`），在副本里运行时它还是读仓库里的原文件 | 被测文件在 `/tmp/.../src`、测试文件还在仓库里，两者不在同一棵树。**从已 import 的包反推**：`Path(repository_mod.__file__).parents[2]` |
| 3 | 守卫里"全项目只有 `gitops/repo.py` 起子进程"那段从测试文件反推 `src`，副本里该路径不存在 → `rglob` 空 → **断言空过** | 同上；改成从**被测文件**反推包目录（`repo.py` → `gitops` → `postel_studio`），并加一句"包目录必须存在"的断言 |

**已修**：三处都改成"从被 import 的对象反推真实位置"；`test_reverse_checks.py` 里还有一条
`test_sanity_the_copy_is_really_what_runs` 专门钉住前提——副本不生效就当场红，而不是让
15 条注入一起"看起来对"。

**别再踩**：写任何"改代码再看结果"的机制，**先写一条证明机制真的生效的用例**。
没这条用例，反向验证本身就是最容易被镀金的东西（和 06 顶部的通用教训是同一件事）。

### T32 ❌ 反向验证只能红一半：「删除任一处保护」**注不出** U9（S3.5 踩到）

**现象**：给 U9（`repo_id` 加 origin 就变）写反向验证时，按直觉注入了两处各自的缺陷——
"把 id 算法改回 URL 哈希"、"让 `upsert` 覆盖 `repo_id`"——结果**两条注入之后，验收 2/3 的
用例全是绿的**。第一反应是"测试漏了"，实际不是。

**原因**：U9 需要**两处同时存在**才复现：

| 状态 | 验收 2/3 的用例 | 为什么 |
|---|---|---|
| (a) 算法依赖 origin **且** (b) `upsert` 覆盖 id（= S3 的真实代码） | **红** | 加 origin → 算出新 id → 覆盖进库 |
| 只有 (a)：算法依赖 origin | 绿 | 规则 1 不写 `repo_id`，算出的 URL 哈希被丢弃 |
| 只有 (b)：`upsert` 覆盖 id | 绿 | 新算法对**同一路径**算出的 id 本来就相同，覆盖了也是同一个值 |

S3.5 修完之后两处都被修好，于是单独回退任意一处都不会让 id 变——这不是测试的问题，
是**两道锁各自独立成立**。能红的注入只有 (a)+(b) 的完整形态。

**怎么处理的**：`tests/test_reverse_checks.py` 里加了 `COMPOSITE_INJECTIONS`（一条注入可改
多个文件片段，只用于 (a)+(b)）；单独两半各写成 `test_each_half_of_u9_alone_*`，**断言它们
仍然绿**，并在 docstring 里写清"为什么绿"。

**顺带抓到的两个"红错原因"**（都固化进了机制）：

1. 注入 `(b)` 时只改 SQL 没改参数元组 → 测试红在
   `sqlite3.ProgrammingError: Incorrect number of bindings supplied` 上。这次"变红"什么也
   没证明。现在 `_RUNTIME_BREAKAGES` 会把这类红判失败。
2. 锚点静默失配：S3.5 改完 `db.py` 后，旧 T26 那条注入的锚点（`UPDATE repos SET repo_id = ?,
   …`）**在源码里已经不存在**，`old in text` 检查若只做一次 `assert` 而不数字数，会让这条
   注入退化成空操作而**永远绿**。现在 `_apply_patches` 要求 `text.count(old) == 1`。

**别再踩**：
- 写反向验证之前先问一句："这个缺陷是**一处**代码造成的，还是**两处**缺一不可？"
- 一处缺陷 → 单点注入；两处 → 组合注入 + 把"单独一半仍然绿"也写成用例。
- **"注入之后测试是绿的"有两种解释**：测试漏了，或者**另一半在兜底**。先证明是哪一种，
  别急着把测试改红。

---

## 分支列表与 ref 解析（S4 首次出现）

### T33 ❌ `%(HEAD)` 的空格是**真值**；整段 strip 只改最后一行的 marker，不改字段数（S4 已处理）

**现象**：用一次 `for-each-ref` 同时取"分支列表"与"当前分支"时（S4 D3 的固定命令），
`%(HEAD)` 有两个反直觉之处：

1. **非当前分支的 marker 是 `" "`（一个空格），不是空串**——它和当前分支的 `"*"` 一样是**真值**。
   用（未 strip 的）marker 做真值判断（`if marker` / `bool(marker)`）判"当前"，
   **除最后一条外全部判反**。
2. `_stdout()` 对**整段** stdout 做 `.strip()`，只会把**最后一条记录**的 marker 从 `" "` 变成
   `""`（**值**变了）——`%00` 分隔符是 NUL、**不是空白**，行尾的 NUL 不会被 strip 掉，
   所以 split 的**字段数恒为 4**（末段是空串）。**字段不会消失**，"整段 strip 会改变段数"是错的。
   实测单分支 / 多分支 / 游离 HEAD / 最后一条有 upstream 等布局，段数全是 4。

**怎么复现**（真跑过；输出就是下面这三行）：

```bash
tmp=$(mktemp -d)
git -c init.defaultBranch=main -C "$tmp" init -q
git -C "$tmp" -c user.email=a@b -c user.name=a commit -q --allow-empty -m init
git -C "$tmp" branch feature
git -C "$tmp" branch zz
fmt='%(refname:lstrip=2)%00%(objectname)%00%(upstream:short)%00%(HEAD)'
git -C "$tmp" for-each-ref refs/heads/ --format="$fmt" | od -c
# feature 行末尾: \0 \0 空格 \n    ← 非当前 = 空格（不是空串）
# main    行末尾: \0 \0 * \n       ← 当前 = *
# zz      行末尾: \0 \0 空格 \n

python3 - "$tmp" <<'PY'
import subprocess, sys
tmp = sys.argv[1]
fmt = "%(refname:lstrip=2)%00%(objectname)%00%(upstream:short)%00%(HEAD)"
out = subprocess.run(
    ["git", "-C", tmp, "for-each-ref", "refs/heads/", "--format=" + fmt],
    capture_output=True, text=True,
).stdout
for line in out.strip().splitlines():
    fields = line.split("\x00")
    print(f"字段数={len(fields)} 名字={fields[0]!r} marker={fields[3]!r} 真值判当前={bool(fields[3])}")
PY
# 真实输出：
# 字段数=4 名字='feature' marker=' ' 真值判当前=True   ← 判反（非当前被当成当前）
# 字段数=4 名字='main'    marker='*' 真值判当前=True
# 字段数=4 名字='zz'      marker=''  真值判当前=False  ← 最后一条，碰巧对
```

**为什么这个坑特别阴**：真值判断下，**最后一条**非当前分支因为被整段 strip 成 `""`，
反而**碰巧判对**。于是：

- 只测单分支仓库（当前分支在最后一条）→ 通过；
- 只断言最后一行的用例 → 通过；
- 只有"多分支里非最后一条的非当前分支"才会露馅。

**怎么防**（`gitops/repo.py:list_branches`，S4 的写法）：

- 字段逐个 `.strip()`，当前判定写 `marker == "*"`，**不要**用真值判断；
- `len(fields) != 4` 只可能意味着 `--format` 被改写 / git 换了实现：**不猜**（猜成"非当前"
  等于把坏数据当正常结果），整体返回 `None` —— "问不出来"是 D4 已经定义好的诚实答案
  （帧层翻成 `REPO_NOT_BOUND`）；
- 回归测试：`tests/test_branches.py` 的 **D7 第 2 行**（断言**每一条**分支的 `isCurrent`，
  且 `feature` 是非最后一条的非当前分支）、**第 3 行**（当前分支恰是最后一条且有 upstream）、
  **第 7 行**（`color.ui always` + 非 ASCII 名）；
- 反向验证：`tests/test_reverse_checks.py` 里把 `marker == "*"` 注入成 `bool(fields[3])`
  → 上述用例**真的变红**（已固化；T32 的纪律：注入必须真的红，且红在断言上）。

**教训**：① 布尔"标记字段"的空值可能是**真值**（空格），永远用显式比较，别用真值；
② 整段 strip 改变的是**值**，不一定是**段数**——解析器和它的"怎么复现"都要盯实测字节；
③ 只测边界（单分支 / 最后一条）的用例会给 bug 开后门，**列表类断言要遍历每一条**。

## 差异视图（S5：第一次把用户 ref 送进 git）

### T34 ❌ git 的用户配置会改 diff 输出——每一条都要一个 flag 钉死（S5 已处理）

**现象**：同一个仓库、同一对 commit，用户机器上的 git 配置不同会让 `repo.diff` 给出**不同答案**。
这不是过度设计：下面每条都在 `/tmp` 里**真跑过**（git 2.53）：

| 配置 | 不钉 flag 会怎样 | 钉法 |
|---|---|---|
| `color.ui=always` | patch 里混入 ANSI：`od -c` 首字节是 `033 [ 1 m`（`\x1b[1m`） | `--no-color` |
| `diff.external=false` | patch 直接失败：`fatal: 外部 diff 退出，停止在 f.txt`，exit 128 | `--no-ext-diff` |
| `.gitattributes` + `diff.<driver>.textconv` | hunk 内容被换成外部命令输出（实测 `-SECRET` / `+b` 而不是 `-a` / `+b`） | `--no-textconv` |
| `diff.renames`（缺省 **true**） | 重命名算 1 个文件（`0 0 old => new`）；用户设 false 就变 2 个文件（`0 2 old` + `2 0 new`） | `--no-renames`（MVP 裁决：重命名 = 一删一增，D4） |
| `diff.context=1` | hunk 从 `@@ -2,7 +2,7 @@` 变成 `@@ -4,3 +4,3 @@` | `--unified=3` |
| `core.quotePath`（缺省 true） | 非 ASCII 路径变 `"\344\270\255\346\226\207.txt"`；关掉后是 `中文.txt` | `-c core.quotePath=false`（**必须放在 `diff` 子命令之前**） |

**怎么复现**（S5 实测脚本的形状）：

```bash
tmp=$(mktemp -d); cd "$tmp"; git init -q --initial-branch=main p; cd p
git -c user.email=a@b -c user.name=a commit -q --allow-empty -m init
printf 'one\ntwo\n' > f.txt; git add -A; git -c user.email=a@b -c user.name=a commit -q -m base
git checkout -q -b feature; printf 'one\nTWO\n' > f.txt; git add -A
git -c user.email=a@b -c user.name=a commit -q -m change; git checkout -q main
git config color.ui always
git diff --no-ext-diff main...feature | od -c | head -1   # 033 [ 1 m ...
git diff --no-color --no-ext-diff main...feature | head -1 # diff --git a/f.txt b/f.txt
git config --unset color.ui; git config diff.external false
git diff main...feature >/dev/null; echo "exit=$?"          # exit=128（外部 diff）
git diff --no-ext-diff main...feature | head -1; echo "exit=$?"  # diff --git ...; exit=0
```

**教训**：① "git 的输出"不是你的输出——用户的全局/仓库配置都参与；② 定 flag 时**逐条**想
"哪个配置会改这个字节"，并写成测试；③ 反向验证：把 `--no-color` / `--no-ext-diff` 从
`DIFF_FLAGS` 里删掉 → `test_patch_has_no_ansi_when_color_ui_always` /
`test_patch_ignores_external_diff_driver` **真的变红**（D12 #1/#2 已固化）。
**位置**：`gitops/repo.py` 的 `DIFF_FLAGS` / `STAT_FLAGS` / `_DIFF_CONFIG`。

### T35 ❌ 三点 diff 没有共同祖先时 git 报的是"无合并基线"，不是 500（S5 已处理）

**现象**：`git checkout --orphan` 造两个不相干历史后：

```text
$ git diff --numstat main...other
fatal: main...other：无合并基线        # exit 128，stdout 空
```

`repo.diff` 的契约是 `ok:false` + `BAD_REF` + 一句人话「两个 ref 没有共同祖先，无法比较」，
**不是** `INTERNAL`（那会把正常处境报成"未预期错误需报障"），也**不新增码**（07 §1.3 里
`BAD_REF` 是语义最贴的：分支/提交不存在——比较基线不存在）。回归：`test_unrelated_histories_are_bad_ref`。

**别再踩**：不要把 `git diff` 的非零退出统一翻成 `INTERNAL`；D7 的表里没有一行是"未预期"——
先按**语义**找最近的既有码。

### T36 ❌ `--numstat` 必须 `-z`；而且不能和 `--unified` 同给（S5 已处理）

**现象 1（路径可含制表/换行）**：`--numstat` 的默认输出按 `\n` 分行，路径里的换行会被转义成
`"new\nline.txt"`（带引号）——按行切、再按 `\t` 切都会坏。**必须** `-z`：

```text
$ git -c core.quotePath=false diff --numstat -z --no-renames main...feature | od -c
-  \t   -  \t   b . b i n \0            ← 二进制：-/-，计 1 个文件
0  \t   0  \t   m o d e . s h \0        ← 纯 mode 变更：0/0
1  \t   0  \t   n e w \n l i n e . t x t \0   ← 路径里的换行**原样**在 NUL 记录里
1  \t   0  \t   t a b \t n a m e . t x t \0   ← 路径里的 tab 也是原样
```

解析时**只取前两段**（`record.split("\t", 2)`），路径怎么脏都不影响统计。

**现象 2（`--unified` 会把 patch 混回来）**：`--numstat` 隐含 `--no-patch`，但 `--unified`
隐含 `--patch` 并把它覆盖回来——git 2.53 实测：

```text
$ git diff --numstat -z --unified=3 main...feature | od -c | head -2
1 \t 1 \t f . t x t \0 \0 d i f f   - - g i t   a / f . t x t ...
                ↑ numstat 记录          ↑ 完整 patch 也出来了
```

按 NUL 切记录时，patch 段会被当成第 2 条"记录"，解析直接崩或被静默算错。所以
`STAT_FLAGS` 是 `DIFF_FLAGS` **去掉 `--unified`** 的那一组；`--unified=3` 只给 patch 用。

**回归**：`test_stat_counts_binary_file_without_line_counts` / `test_stat_counts_mode_only_change`
/ `test_rename_counts_as_delete_plus_add` / `test_stat_exact_numbers`（S5 的 -z 解析）；
`--unified` 那条由 `test_patch_contains_expected_line_kinds` + 实现里的 `STAT_FLAGS` 守着。

### T37 ❌ 页面 JS 的转义要在 Python 字符串里**多写一层**（S5 真浏览器抓到）

**现象**：S5 的 `#diff` 面板加完后，`tests/test_diff.py` 的 7 条页面契约**全绿**，但真 Chrome 打开
页面时整页 JS 不执行：`PAGEERROR: SyntaxError: Invalid or unexpected token`，`#repos` 永远停在
`loading`（`s5_diff.mjs` 卡在等 `#repos=ready` 超时）。

**根因**：页面 JS 是 `assets.py` 里的一个 Python 三引号字符串。JS 想要 `patch.split("\n")`，
Python 源码必须写 `patch.split("\\n")`——写成 `"\n"` 时 Python 会在渲染阶段把它变成**真换行**，
于是浏览器看到的是跨行的字符串字面量。同理 JS 里的单反斜杠（`line.indexOf("\\")`）在 Python
源码里要写四个反斜杠。

**实测**：

```text
$ python -c 'from postel_studio.web import assets; …'   # 把渲染后的 <script> 抽出来
$ node --check /tmp/page.js
/tmp/page.js:355
    var lines = patch.split("
                            ^
SyntaxError: Invalid or unexpected token
```

改成 Python 源码 `"\\n"` 后 `node --check` 通过、整页 JS 正常。

**为什么 pytest 抓不到**：那 7 条页面契约是 `assert "…" in page` 的**文本断言**（T9 的老问题），
它们证明"这句话在页面里"，不证明"浏览器能解析这段 JS"。`06 §5` 写了不要求单测覆盖 DOM——
但**语法错误是静态可查的**：改内联 JS 后跑 `node --check`（或直接跑真浏览器验收脚本）。

**教训**：① 在 Python 里写内联 JS，每一层转义都要数一遍（`\n` / `\\` / `\x1b`）；
② 文本断言全绿 ≠ 页面能跑——改前端后**必须**跑 `tools/acceptance/*.mjs`（DoD §3.2 同一纪律）；
③ 抓到后先把现象记下来：这条坑是 S5 实施时真踩到、真修掉的。

## Bot 与 charter（S6：第一次把用户可编辑文本落进状态根）

### T38 ❌ `mkdir(mode=0o700)` 只管叶子、`write_text` 是 0644 —— 权限必须逐层显式 chmod（S6 已处理）

**现象**：`<状态根>/bots/<repo_id>/<bot>/` 要求目录 `0700`、`charter.md` `0600`（05 §4.1）。
只写 `Path("a/b/c").mkdir(parents=True, mode=0o700)` + `write_text(...)` 时，`stat` 出来是
`0755 / 0755 / 0700` 与 `0644`——**父目录与文件都比契约松**。

**实测（umask 022，D3 的原始命令）**：

```text
$ python -c "from pathlib import Path; import stat; Path('a/b/c').mkdir(parents=True, mode=0o700); print([oct(stat.S_IMODE(p.stat().st_mode)) for p in (Path('a'),Path('a/b'),Path('a/b/c'))])"
['0o755', '0o755', '0o700']
$ python -c "from pathlib import Path; Path('a/b/c/f.txt').write_text('x'); import stat; print(oct(stat.S_IMODE(Path('a/b/c/f.txt').stat().st_mode)))"
0o644
```

**修法**：每一层建完显式 `_chmod(path, 0o700)`；写 charter 用 `paths.atomic_write`
（mkstemp `0600` → fsync → rename，顺带保证读到的永远是完整文件，不会读到半截 charter）。

**测试纪律**：权限用例必须断言**真实 `stat` mode**，并且**先把 umask 设成 `0o022` 再跑**——
本机 umask 恰好是 077 时，去掉 chmod 的反向注入不会变红（那就是假测试）。

**防线**：`tests/test_bot_charter.py::test_ensure_memory_space_layout_and_permissions`
（D11 #5）+ 反向注入 D12 #2（`write_text` 替 `atomic_write`）/#3（去掉逐层 chmod）。

### T42 ❌ 把**历史值**当活路径：`provider='acp-legacy'` 直接用会在新 run 里复活 ACP（A01 已处理）

A01 删掉了 ACP 客户端，但数据库里仍有历史 Bot 行写着 `provider='acp-legacy'`（D04a 的读时映射
就是为这一天准备的）。如果新 run 直接用这一列拼 provider，代码会去找一个已经不存在的适配器：
轻则任务失败得像产品 bug，重则「删掉的东西又活回来」。

**正解**：`acp-legacy` / `NULL` 是**历史值**，只用于渲染历史；新 run 经
`domain/state.py:provider_for_new_run` 解析到配置的原生 provider，**不重写**存储值。
`runner.ProviderConfig.model_for_new_run` 是唯一消费点。

**防线**：`tests/test_runner.py::test_acp_legacy_bot_runs_on_the_configured_native_provider`；
反向注入 A01 #2（把解析换成 `(stored_provider, stored_model)`）必须让它变红。

**通用**：删除一条路径时，先找「旧值的读取点」。只会读的旧值要映射，不要当输入。

### T43 ❌ 把凭据校验放进 `create_app()`：没有 key 的机器连仓库都看不了（A01 已处理）

A01 之前「派活要装 Agent」；换成原生 runtime 后，直觉写法是在启动时构造 provider，而
`OpenAIChatConfig` 会校验 `api_key` 非空。那会让**没有模型凭据的机器**直接起不来——可它仍然
应该能看仓库、看历史、跑 doctor。

**正解**：配置解析只读环境、从不要求 key；provider 在 `NativeSession.prompt()` 里构造，缺凭据
只让**这次 run** 失败（`failed` + `ADAPTER_UNAVAILABLE`）。secret 是 `repr=False` 的字段，
不进日志/异常。

**防线**：`tests/test_a01_no_acp.py::test_app_boots_without_model_credentials`（真子进程、
清空三个环境变量、`/api/health` 200）；`tests/test_runner.py::test_missing_credentials_fail_the_run_not_the_boot`。

**通用**：启动依赖（boot）与执行依赖（run）分开。凡是「用户可能没配」的东西，第一句话必须是
「没配也能起来」。

### T60 ⚠️ 「删掉一条运行路径」必须机械可证：AST 断言 + 反向注入（A01）

grep 注释、看 diff、口头保证都证明不了「运行路径里没有 ACP」——**注释和文档里还会提到它**，
而 `import` 藏在 `from X import Y`、函数内延迟 import、`__init__` 重导出里都能漏掉。

**正解**：`tests/test_a01_no_acp.py` 解析 AST（`from x import y` 展开）、在干净子进程里
boot 后检查 `sys.modules`，再配一条反向注入（把 `import postel_studio.agent` 加回 `runner.py`，
目标断言必须红）。`gate-layers.py` 同时删掉被删模块的登记。

**通用**：删除类验收 = 「目标不存在」的机械断言 + 「断言真的会红」的注入，二者缺一不可。
