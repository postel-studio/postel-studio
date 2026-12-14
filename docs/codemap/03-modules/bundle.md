# 03 · bundle — 导出 / 导入：可校验的状态包（U26）

> 层 L3 · `api/bundle.py` · 上游：[模块索引](README.md) · 相关：
> [storage-backup](storage-backup.md)（D05 的 manifest / sha256 / `verify_backup` / `restore_backup`）、
> [gateway](gateway.md)（`bundle.*` 的三行分派）、[app](app.md)（`BundleService` 的构造与注入）、
> [assets-settings](assets-settings.md)（设置 → 通用 → 数据段）、
> [errors](errors.md)（四个新码）、
> [07 §4.14.8](../../design/07-api-contract.md)、[U26 spec](../../design/issues/U26-data-bundle.md)

## 1. 这是什么

`postel-studio backup` / `restore`（D05）定义的状态备份是**一个目录**。U26 把它装进一个
**单文件** `.postelbundle`（zip）里，给设置页两个真按钮：**导出数据** 与 **导入数据**。
这个模块是那三个帧的 handler，不是第二套备份实现：

- **导出** = `storage.backup.create_backup(state_root, out=<私有临时目录>)` → 把那份备份的
  `manifest.json` + 每个 `manifest.files[i].path` 原样写进 zip（`state.db` 用 `ZIP_STORED`，
  文本载荷 `ZIP_DEFLATED`）→ 同目录临时文件 → `Path.replace` 原子落位。
- **预检** = 路径/大小闸门 → 白名单解包到**私有临时目录** → `storage.backup.verify_backup` →
  「zip 条目集恰好等于 `{manifest.json} ∪ manifest.files`」→ 冲突列表。
- **导入** = 同一条预检通过后，把校验过的目录写到状态根旁的 `<state-root>.imports/<stamp>/`
  （载荷先、`manifest.json` 最后），返回 `postel-studio restore "<staged>" [--force]`。

**它不做的事**：不热替换运行中的 `state.db`（D05 D1：活内核有 WAL 句柄，`restore_backup` 也
拒绝 `KERNEL_ALREADY_RUNNING`）。导入的成功话术是「已校验并暂存 + 停掉内核后运行 …」，
不是「已经恢复」。真正换入仍是既有 `restore_backup`（旧状态搬开、不删除）。

## 2. 三条边界（改之前先读）

1. **密封的条目集**：zip 里只能是 `manifest.json` + `state.db` + 存在的 `transcripts/*.jsonl`
   + 存在的 `github/account.json`。多一个（哪怕长得像载荷）就是 `BUNDLE_INVALID`。所以
   vault / master.key / token / lock / server.json / logs / audit.jsonl / `.vN.bak` 进不来，
   也进不了任何「顺手读一下」的旁路——导出只认 `create_backup` 写出的 `manifest.files`。
2. **先验后写**：预检只写系统临时目录（`tempfile.mkdtemp`，每个出口都删）；状态根与
   `.imports/` 在预检通过前**零字节**。`import` 每次都重跑预检，不信任上一次 `inspect`。
   暂存写到一半失败只删**本次**创建的目录（`create_backup` 的同一条纪律）。
3. **路径只有一条判据**：归档条目名与 manifest 路径都走 `backup.safe_payload_path`
   （`..` / 绝对路径 / 反斜杠 / NUL / 三种载荷形状之外一律拒绝）。不调用
   `ZipFile.extract` / `extractall`。目录条目、符号链接（`external_attr` 的类型位）、非普通
   文件、加密条目、重名、越界声明大小、可疑压缩比都在解包前拒绝；流式读时再核实际字节数。

## 3. 符号表（`api/bundle.py`）

| 符号 | 行 | 做什么 | 谁在用 |
|---|---|---|---|
| `BundleError` | 77 | `frames.FrameError` 的子类：`code` 稳定、`message` 只给日志/报告 | `_extract_bundle` / `_materialize_bundle` / `BundleService` |
| `_extract_bundle(source, target)` | 176 | 白名单解包到私有临时目录：条目名/类型/加密/重名 → 声明大小/条目数/压缩比 → 流式读（CRC 坏 = `BUNDLE_CORRUPT`）；**不调用** `ZipFile.extract` | `_materialize_bundle` |
| `_materialize_bundle(source)` | 271 | 预检主体：解包 → `backup.verify_backup` → 条目集精确相等；成功返回 `(Verified, temp_dir)`（调用方删），失败自己删 temp | `BundleService._preflight` |
| `_conflicts(root, verified)` | 299 | 本地已存在、会被既有 restore 搬开的载荷路径 + 存在的 `state.db-wal`/`-shm`（排序） | `inspect_import` / `import_bundle` |
| `_restore_command(staged, *, force)` | 313 | 既有 CLI 的那一条命令；`--force` 只在确有冲突时出现 | `import_bundle` |
| `BundleService` | 325 | 三个帧的 handler（`@guarded`）；构造注入 `state_root` / `now` / `timeout` | `api/app.py` → `gateway.Providers` |
| `BundleService.export(params)` | 349 | `bundle.export {path?}`：默认兄弟 `.bundles/<UTC>.postelbundle`（撞名 `-2`）；显式路径必须绝对、不在状态根里、不存在；写私有临时 zip → replace；返回包文件 sha256/bytes + 清单事实 | 帧 |
| `BundleService.inspect_import(params)` | 434 | `bundle.import.inspect {path}`：内容问题返回 `ok:true` 的 `valid:false` + `code` + `reason`，其余是 `valid:true` 的清单/冲突/`needsConfirm`/`kernelRunning` | 帧（设置页先问它） |
| `BundleService.import_bundle(params)` | 476 | `bundle.import {path, confirm?}`：重跑预检 → 冲突且没确认 = `BUNDLE_CONFLICT`（零写入）→ `_stage` → 返回暂存路径 + `nextCommand` | 帧 |
| `BundleService._preflight(raw_path)` | 502 | 绝对路径 / 存在 / 包大小闸门 → `_materialize_bundle` | 两个 import 帧共用 |
| `BundleService._stage(verified, temp)` | 517 | 写 `<state-root>.imports/<stamp>/`：载荷先、`manifest.json` 最后；失败删本次目录 | `import_bundle` |
| `BUNDLE_INVALID` / `BUNDLE_CORRUPT` / `BUNDLE_INCOMPATIBLE` / `BUNDLE_CONFLICT` | 76 | 四个 07 §1.3 帧码（与常量同名，`test_states.py` 的字面量扫描认这个形状） | `frames`、`errors.ERROR_TEXT` |
| `BUNDLE_SUFFIX` / `BUNDLES_DIR_SUFFIX` / `IMPORTS_DIR_SUFFIX` | 64 | `.postelbundle` 与状态根旁的 `.bundles/` / `.imports/`（D05 D3：永不放进状态根） | `BundleService.export` / `_stage` |
| `MAX_BUNDLE_ENTRIES` / `MAX_BUNDLE_ENTRY_BYTES` / `MAX_BUNDLE_TOTAL_BYTES` / `MAX_BUNDLE_BYTES` / `MAX_MANIFEST_BYTES` | 69 | 归档上限：4096 条、单条 256 MiB、总计 512 MiB、包文件 512 MiB、清单 1 MiB | `_extract_bundle` / `_preflight` |
| `RATIO_GUARD_MIN_BYTES` / `MAX_COMPRESSION_RATIO` | 79 | 解压炸弹守卫：声明 ≥ 8 MiB 的条目压缩比不得高于 50×（导出把 `state.db` 存为 `ZIP_STORED`，自身不会触发） | `_extract_bundle` |

## 4. 改这里要连带看什么

- **`storage/backup.py::safe_payload_path`**：归档条目与 manifest 路径的**唯一**白名单。
  放宽它同时放开了 restore 与 import。改形状要连带改 `tests/test_backup_restore.py` 与
  `tests/test_u26_data_bundle.py` 的 archive-attack 用例。
- **`storage/backup.py::verify_backup`**：预检的最后一道。它的 `format_version` /
  `schema_version` / `integrity_check` / `_verify_files` sha256 就是 U26 的同一套判定；
  `tests/reverse_checks/protocol.py` 的 U26 #4 与 D05 #1 都钉着 sha256 比对不能拆。
- **`storage/backup.py::restore_backup`**：真正换入的唯一路径。U26 **不**调用它（内核在跑）；
  暂存目录必须是它能直接吃的 D05 目录。改了目录布局/`manifest.json` 字段 = 同时改导出、预检、
  暂存与 CLI restore。
- **`api/gateway.py` / `api/app.py`**：三个 provider 字段（`bundle_export` /
  `bundle_import_inspect` / `bundle_import`）与分派行；`tests/protocol_cases.py` 的
  `BUNDLE_EXPORT` / `BUNDLE_INSPECT` / `BUNDLE_IMPORTED` 是精确键集（07 §4.14.8）。
- **`api/errors.py` + 07 §1.3**：四个码两处一起改；`test_states.py` 双向对账。
- **`web/assets/settings.py`** 数据段：`#st-data-export` / `#st-data-export-path` /
  `#st-data-import` / `#st-data-import-path` / `#st-data-note`，`data-wired="bundle"`；
  `data-state` ∈ `exported` / `conflict` / `staged` / `refused` / `error` / `busy`，成功时
  `data-path` 给验收读。设置模块**不 toast**（U07 的既有约定）——结局只写 `#st-data-note`。
- **`tests/test_c13_page_assembly.py`** 的两个页面哈希：任何一次有意改页面都要重算并写明
  cut（U26 那一次已写进注释）。`tools/acceptance/u07_settings.mjs` 的 U26-S01…S05 是浏览器
  侧的合同；`u00_coverage.mjs` 的 §1 计数随 checklist §25 的 5 行一起动。
