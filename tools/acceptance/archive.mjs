/*
 * archive.mjs — 验收脚本"截图归档"的根目录（U09b）。
 *
 * 为什么需要它：`bash scripts/check.sh parity` 会把 12 个切片脚本的截图**原地重写**进
 * `docs/design/shots/<slice>/`，一次全量跑就弄脏 90+ 个已提交的 PNG（U09b 规格 §3）。
 * 门禁跑一次就改一次树，下一次 `git status` 说不清"谁改了什么"。
 *
 * 规则：
 *   - 默认仍写仓库里的 `docs/design/shots`（单独跑一个脚本 = 有意刷新证据，保持历史行为）；
 *   - `POSTEL_SHOTS_ROOT` 覆盖它。门禁（`u09_gate.mjs` / `u09_all.mjs`）把子进程指到
 *     工作区外的临时目录，所以**跑门禁不改写已提交的树**；
 *   - 要刷新提交的证据：`bash scripts/check.sh parity --evidence`，或
 *     `POSTEL_SHOTS_ROOT=$PWD/docs/design/shots node tools/acceptance/u01a_shell.mjs`。
 */

import { dirname, join, resolve } from "node:path";
import { fileURLToPath } from "node:url";

const HERE = dirname(fileURLToPath(import.meta.url));
export const REPO_ROOT = resolve(HERE, "..", "..");
export const DEFAULT_SHOTS_ROOT = join(REPO_ROOT, "docs", "design", "shots");

/** 本次运行的归档根（绝对路径）。 */
export const SHOTS_ROOT = process.env.POSTEL_SHOTS_ROOT
  ? resolve(process.env.POSTEL_SHOTS_ROOT)
  : DEFAULT_SHOTS_ROOT;

/** 某个切片的归档目录，例如 `shotsDir("u02")`。 */
export function shotsDir(slice) {
  return join(SHOTS_ROOT, slice);
}

/** 这条运行是否在写仓库里的已提交证据（gate 用它在结尾打印 WROTE/ARTEFACTS）。 */
export function writesRepoEvidence() {
  return SHOTS_ROOT === DEFAULT_SHOTS_ROOT;
}