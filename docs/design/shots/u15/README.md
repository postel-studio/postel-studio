# u15 · 添加仓库：系统文件夹选择器 + 自动探测 + 宽度修复

这些图由 `node tools/acceptance/u15_repo_picker.mjs` 生成（真 Chrome 157 + 真内核 + 真 git
仓库），不是手绘的；重跑会覆盖它们，所以别手改。

| 文件 | 拍的是什么 |
|---|---|
| `01-dialog-width.png` | 弹窗刚打开：选人块与上面那些输入框**同宽**（U15-S01 的几何断言，±1px） |
| `02-detected.png` | 点「浏览…」之后：路径被填、探测行写出「仓库 with-origin · 默认分支 main」、上游被填成 `git@github.com:acme/widgets.git` 并只读、名称自动填成目录名 |
| `03-not-a-repo.png` | 指向一个非仓库目录：探测行说「这个目录不是 git 仓库（没有 .git）」，**不是**红条 toast |
| `04-added.png` | 添加成功后仓库出现在左栏（真 `repo.bind`） |

复现：

```bash
node tools/acceptance/u15_repo_picker.mjs
```

验收里**没有真系统对话框**：`repo.pick` 的选择器由内核注入（`tools/acceptance/u15_kernel.py`
把 `create_app(directory_picker=…)` 包一层），因为 CI 没有桌面，真对话框会挂到 180 s 超时。
对话框本身的行为（三平台命令、取消语义、无图形界面、超时、stderr 只有一行）由
`tests/test_native_dialog.py` 覆盖。
