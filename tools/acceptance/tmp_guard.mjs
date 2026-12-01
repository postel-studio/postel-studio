/*
 * tmp_guard.mjs — 验收的临时盘两件事（U09b §4）：**开跑前证明盘还在**，**跑完把自己扫干净**。
 *
 * 为什么（真实事故：一次 CI 红得像"竞态"，其实是盘满）：
 *   - `/tmp` 是 16 GB tmpfs。27 个脚本各建一个 `postel-*-acceptance-*` 状态根，多数跑完不删；
 *     像素那半每个 case 还写 3 张 2× 截图。攒到 80 % 之后，内核在 `STATE_ROOT_UNAVAILABLE`
 *     里报 `Disk quota exceeded`，puppeteer 里表现为 `Unknown system error -122`（EDQUOT），
 *     而 `u09_all` 只看见 `SCRIPT ✗ x.mjs exit=1 checks=0 failed=0 (0.1s)`——**看起来像竞态**。
 *   一句话：盘满必须变成一句"盘满了"，而不是一堆"随机某个脚本挂了"。
 *
 * 三件工具：
 *   - `preflight()`    开跑前查可用字节 + **真的建/删一个状态根**（EDQUOT 也能建出目录的
 *                      情况不多，但真建一次最诚实）；不够就返回一条人话，调用方打印并中止。
 *   - `tmpRoot()`      建状态根并登记"成功退出就删，失败就留着看现场"。
 *   - `tempUsage()`    包一段执行，前后读 `statfs` 报"这次临时盘用了多少"。
 */

import { mkdirSync, mkdtempSync, rmSync, statfsSync, writeFileSync } from "node:fs";
import { tmpdir } from "node:os";
import { join } from "node:path";

/**
 * 缺省门槛：一个 27 脚本的扫描实测要几百 MB（像素那半另算），512 MiB 是"能开跑"的下限。
 * `POSTEL_TMP_MIN_MB` 可覆盖（小盘的 runner / 想复现"盘满"这条错误信息时）。
 */
export const REQUIRED_FREE_BYTES =
  Math.max(Number(process.env.POSTEL_TMP_MIN_MB || 512) || 512, 1) * 1024 * 1024;

export function formatBytes(bytes) {
  if (!Number.isFinite(bytes)) return "?";
  const units = ["B", "KiB", "MiB", "GiB"];
  let value = bytes;
  let unit = 0;
  while (value >= 1024 && unit < units.length - 1) { value /= 1024; unit += 1; }
  return `${value.toFixed(unit === 0 ? 0 : 1)} ${units[unit]}`;
}

/** 指定目录所在文件系统的可用字节数；拿不到就 null（不假装 0）。 */
export function freeBytes(dir = tmpdir()) {
  try {
    const info = statfsSync(dir);
    return Number(info.bavail) * Number(info.bsize);
  } catch {
    return null;
  }
}

/**
 * 开跑前的体检。返回 `{ ok, dir, free, required, line }`：
 * `line` 是无论成败都能直接打印的一句人话（成功时也能进日志，出问题时就是唯一线索）。
 */
export function preflight({ dir = tmpdir(), required = REQUIRED_FREE_BYTES, label = "验收" } = {}) {
  const free = freeBytes(dir);
  if (free === null) {
    return { ok: false, dir, free, required,
      line: `PREFLIGHT ✗ ${label}：读不到 ${dir} 的可用空间（statfs 失败），不敢开跑` };
  }
  if (free < required) {
    return { ok: false, dir, free, required,
      line: `PREFLIGHT ✗ ${label}：临时目录 ${dir} 只剩 ${formatBytes(free)}`
        + `（需要 ≥ ${formatBytes(required)}）。多半是历史状态根/截图攒满了：`
        + `\`rm -rf ${dir}/postel-* ${dir}/pytest-of-*\` 后重跑；`
        + "盘满时内核会报 Disk quota exceeded（EDQUOT），别把它当随机竞态" };
  }
  // 真建一次：目录建得出来、写得进去、删得掉，才算"这个盘现在能用"。
  let probe = null;
  try {
    probe = mkdtempSync(join(dir, "postel-preflight-"));
    mkdirSync(join(probe, "state"), { recursive: true });
    writeFileSync(join(probe, "state", "probe"), "ok", "utf8");
  } catch (error) {
    return { ok: false, dir, free, required,
      line: `PREFLIGHT ✗ ${label}：${dir} 可用 ${formatBytes(free)}，但建不出状态根：`
        + `${error && error.message ? error.message : error}` };
  } finally {
    if (probe) rmSync(probe, { recursive: true, force: true });
  }
  return { ok: true, dir, free, required,
    line: `PREFLIGHT ✓ ${label}：${dir} 可用 ${formatBytes(free)}（需要 ≥ ${formatBytes(required)}），`
      + "状态根可建可删" };
}

/** 统一前缀，方便一条 `rm -rf /tmp/postel-*` 收拾干净。 */
const ROOTS = new Set();

/**
 * 建一个状态根，并登记退出行为：**成功就删，失败保留**（红的现场还有内核日志可看）。
 * 与 `mkdtemp` 的差别只有这两件：自动清理 + 记账（`roots()` 给"这次用了多少"用）。
 */
export function tmpRoot(prefix = "postel-acceptance-", { keepOnFailure = true } = {}) {
  const dir = mkdtempSync(join(tmpdir(), prefix));
  ROOTS.add(dir);
  process.once("exit", (code) => {
    ROOTS.delete(dir);
    const failed = typeof code === "number" && code !== 0;
    if (failed && keepOnFailure) {
      process.stdout.write(`现场保留（失败）：${dir}\n`);
      return;
    }
    try { rmSync(dir, { recursive: true, force: true }); } catch { /* 尽力而为 */ }
  });
  return dir;
}

/** 本次进程建过的状态根（调试/记账用）。 */
export function roots() {
  return [...ROOTS];
}

/**
 * 跑一段活，前后各读一次 `statfs`，给出"这段用了多少临时盘"。
 * 失败不影响主流程（记账不是门禁）。
 */
export async function withTempUsage(label, run) {
  const before = freeBytes(tmpdir());
  const startedAt = Date.now();
  try {
    return await run();
  } finally {
    const after = freeBytes(tmpdir());
    const used = before !== null && after !== null ? before - after : null;
    const seconds = ((Date.now() - startedAt) / 1000).toFixed(1);
    process.stdout.write(
      `TEMP ${label}：${used === null ? "用量不可读" : `≈ ${formatBytes(Math.max(used, 0))}`}`
      + `（${seconds}s；/tmp 现可用 ${after === null ? "?" : formatBytes(after)}）\n`,
    );
  }
}
/**
 * Chrome 的临时 profile 也放进一个可回收的根（Puppeteer 自己的 profile 目录在
 * `/tmp/puppeteer_dev_chrome_profile-*`，进程被杀时会留下；U09b 实测它们也是 tmpfs 的常客）。
 * 用 `userDataDir: chromeProfile()` 交给脚本自己的清理：成功删、失败留。
 */
export function chromeProfile(prefix = "postel-chrome-profile-") {
  return tmpRoot(prefix);
}
