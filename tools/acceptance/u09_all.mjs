#!/usr/bin/env node
/*
 * u09_all.mjs — U09-S01：一个切片一份验收脚本，全部跑一遍，红一条也不提前退出。
 *
 * 为什么要有它：`docs/design/22-ui-parity-checklist.md` 的每一行都指向某条 `CHECK`，但在 U09
 * 之前**没有一条命令**把这些脚本串起来。跑一次能列出「哪个切片红了」，才谈得上「260 行全过」。
 *
 * 它做三件事：
 *   1. 按切片列出脚本（U00/U01a/U01b/U01c/U02…U10），逐个用真 node 跑（继承环境变量与工作目录）；
 *   2. 解析每个脚本的 `CHECK ✓/✗ <n> <label>`，把 label 存进 run-record —— 这是 U09-S04
 *      「`dom:script#label` 必须真的由那个脚本打印」的证据来源；
 *   3. 一个脚本失败后继续跑下一个（U09-S01 的「一次列出全部失败」），最后一次性退出非零。
 *
 * 用法：
 *   node tools/acceptance/u09_all.mjs                       # 跑全部切片
 *   node tools/acceptance/u09_all.mjs --record rec.json     # 落 run-record（gate 读它）
 *   node tools/acceptance/u09_all.mjs --summary all-scripts.json  # 机读汇总（U09b）
 *   node tools/acceptance/u09_all.mjs --evidence            # 把截图证据写回仓库（默认写临时目录）
 *   node tools/acceptance/u09_all.mjs --only u02_chat,u04_repo
 *   node tools/acceptance/u09_all.mjs --list                # 只打印计划
 *
 * 退出码：0 = 全部绿；1 = 有脚本缺失/红；2 = 用法错误。
 * 没装 Chrome/puppeteer 时子脚本会自己 SKIP 并 exit 0 —— 本脚本把 SKIP 记成 `skipped`，
 * gate 在浏览器不可用时整体 SKIP（不是假绿：run-record 里写着原因）。
 *
 * 两条 U09b 的口径：
 *   1. **截图归档默认写到工作区外**（`POSTEL_SHOTS_ROOT`，缺省是一个临时目录）：
 *      27 个脚本连着跑会把 90+ 个已提交 PNG 原地重写，跑一次门禁就弄脏一次树（规格 §3）。
 *      要刷新提交的证据：`--evidence`（写回 `docs/design/shots`，并打印 WROTE 行）。
 *   2. **`q03_ui.mjs` 在扫描里带 `--no-budgets`**：50 ms 长任务预算是墙钟测量，机器一忙就
 *      「红」，而扫描是**正确性**门；权威性能守门是 `tests/test_perf_budgets.py`（规格 §2）。
 */

import { spawn } from "node:child_process";
import { existsSync } from "node:fs";
import { mkdir, readFile, writeFile } from "node:fs/promises";
import { loadavg, tmpdir } from "node:os";
import { dirname, join, resolve } from "node:path";
import { fileURLToPath } from "node:url";
import { formatBytes, freeBytes, preflight, tmpRoot } from "./tmp_guard.mjs";

const HERE = dirname(fileURLToPath(import.meta.url));
const REPO_ROOT = resolve(HERE, "..", "..");

/** 切片 → 脚本。顺序 = 依赖顺序（U00 的覆盖率门先跑，后面的才有清单可对）。 */
export const SLICE_SCRIPTS = [
  // M1–M3 的浏览器验收（U09 的 S01 要求"每个切片的脚本都跑"）：s10–s13 已退役到
  // `retired/`（见那里的 README），这里列的是仍在产品路径上的全部脚本。
  ["S3", "s3_bind.mjs"],
  ["S4", "s4_branches.mjs"],
  ["S5", "s5_diff.mjs"],
  ["S6", "s6_bots.mjs"],
  ["S7", "s7_worktree.mjs"],
  ["S8", "s8_create_bot.mjs"],
  ["S9", "s9_agent.mjs"],
  ["S15", "s15_recovery.mjs"],
  ["S17", "s17_context.mjs"],
  ["S18", "s18_states.mjs"],
  ["Q03", "q03_ui.mjs"],
  ["U00", "u00_coverage.mjs"],
  ["U01a", "u01a_shell.mjs"],
  ["U01b", "u01b_shell.mjs"],
  ["U01c", "u01c_rail.mjs"],
  // U01c 的两个共享 computed-style harness：清单里 20+ 条 `css:` proof 指向它们。
  ["U01c", "u_tokens.mjs"],
  ["U01c", "u_motion.mjs"],
  ["U02", "u02_chat.mjs"],
  ["U03", "u03_mentions.mjs"],
  ["U03", "u03_markers.mjs"],
  ["U04", "u04_repo.mjs"],
  ["U05", "u05_submission.mjs"],
  ["U06", "u06_inbox.mjs"],
  ["U06", "u06_dispatch.mjs"],
  ["U07", "u07_settings.mjs"],
  ["U08", "u08_markers.mjs"],
  ["U10", "u10_sweep.mjs"],
];

/** 浏览器脚本超时：一条脚本最多 15 分钟。 */
const SCRIPT_TIMEOUT_SECONDS = 900;

/**
 * 三种 `CHECK` 行格式（U09b 补了第三种）：
 *   `CHECK ✓ <n> <label>`     切片脚本
 *   `CHECK <name> ✓ …`        u00_coverage / u09_shots / u09_motion / u09_keyboard
 *   `CHECK ✓ <name> <row> …`  q03_ui（标记在前）
 *
 * 第三种是 U09b 的可诊断性缺陷：旧解析器只认前两种，于是 q03_ui 打红的那些行**一条也进不了
 * run-record**——记录里是 `checks=0 failed=0`，门禁只能说「u09_all.mjs 这次是红的（exit 1）」，
 * 谁也看不出是哪个脚本、哪条断言（规格 §1）。
 */
const CHECK_LINE = /^CHECK\s+([✓✗])\s+(\d+)\s+(.*)$/;
const CHECK_NAMED = /^CHECK\s+(\S+)\s+([✓✗])(?:\s|$)/;
const CHECK_MARKER_FIRST = /^CHECK\s+([✓✗])\s+(\S+)(?:\s+(\S+))?(?:\s|$)/;
const SKIP_LINE = /^SKIP\s+(.+)$/;

/** 每个脚本最多记多少条失败行：够读，不至于把 run-record 撑爆。 */
const MAX_FAILED_LINES = 8;

function parseArgs(argv) {
  const args = { record: "", summary: "", only: [], skip: [], list: false, evidence: false };
  for (let i = 0; i < argv.length; i += 1) {
    const arg = argv[i];
    if (arg === "--list") args.list = true;
    else if (arg === "--evidence") args.evidence = true;
    else if (arg === "--record") args.record = argv[++i] ?? "";
    else if (arg === "--summary") args.summary = argv[++i] ?? "";
    else if (arg === "--only") {
      args.only = String(argv[++i] ?? "").split(",").map((s) => s.trim()).filter(Boolean);
    } else if (arg === "--skip") {
      args.skip = String(argv[++i] ?? "").split(",").map((s) => s.trim()).filter(Boolean);
    } else if (arg === "--help" || arg === "-h") {
      process.stdout.write("用法：node tools/acceptance/u09_all.mjs [--record FILE] [--summary FILE] "
        + "[--only a,b] [--skip a,b] [--evidence] [--list]\n");
      process.exit(0);
    } else {
      process.stderr.write(`未知参数：${arg}\n`);
      process.exit(2);
    }
  }
  return args;
}

/**
 * 截图证据根（U09b）：默认写工作区外的临时目录，`--evidence` 才写回仓库。
 * 子脚本通过 `POSTEL_SHOTS_ROOT` 收到它（`tools/acceptance/archive.mjs`）。
 */
function evidenceRoot(evidence) {
  if (evidence) return join(REPO_ROOT, "docs", "design", "shots");
  if (process.env.POSTEL_SHOTS_ROOT) return resolve(process.env.POSTEL_SHOTS_ROOT);
  return tmpRoot("postel-acceptance-shots-");
}

/**
 * 崩溃/超时时"第一条有意义的话"（U09b §1）：堆栈的**顶部**不是消息。
 * 旧实现在没有 `CHECK ✗` 时只给 `tail`（栈中段），看到的是
 * `at wrappedFn (node:internal/errors:537:14)`——而真正的消息是
 * `Unknown system error -122` / `Disk quota exceeded`。这里优先挑带错误关键字的行，
 * 并跳过所有 `    at …` 栈帧；一条都没有才退回最后一行非栈帧文本。
 */
const ERROR_HINT = /(EDQUOT|Disk quota exceeded|Unknown system error|STATE_ROOT_UNAVAILABLE|Error|❌|FAIL|TIMEOUT)/i;

function pickFailureLine(stdout, stderr, timeoutLine) {
  const lines = [];
  for (const raw of [...String(stdout).split("\n"), ...String(stderr || "").split("\n")]) {
    const text = raw.trim();
    if (!text) continue;
    if (/^at\s/.test(text) || /node:internal/.test(text) || text.startsWith("^")) continue;
    lines.push(text);
  }
  const hinted = lines.find((line) => ERROR_HINT.test(line));
  return hinted || lines.at(-1) || timeoutLine || "";
}

/** 扫描里 q03_ui 只验功能路径：性能预算按墙钟，机器一忙就红，不能给正确性门投票。 */
const SWEEP_ARGS = { "q03_ui.mjs": ["--no-budgets"] };

function runScript(name) {
  return new Promise((resolvePromise) => {
    const started = Date.now();
    const proc = spawn(process.execPath, [join(HERE, name), ...(SWEEP_ARGS[name] ?? [])], {
      cwd: REPO_ROOT,
      env: { ...process.env },
      stdio: ["ignore", "pipe", "pipe"],
    });
    let stdout = "";
    let stderr = "";
    proc.stdout.on("data", (chunk) => { stdout += chunk; });
    proc.stderr.on("data", (chunk) => { stderr += chunk; });
    const timer = setTimeout(() => {
      proc.kill("SIGKILL");
      stdout += `\nTIMEOUT 超过 ${SCRIPT_TIMEOUT_SECONDS}s，已杀\n`;
    }, SCRIPT_TIMEOUT_SECONDS * 1000);
    proc.on("close", (code) => {
      clearTimeout(timer);
      const labels = [];
      const failedLines = [];
      let failed = 0;
      let skipped = null;
      let timedOut = false;
      for (const line of stdout.split("\n")) {
        const text = line.trim();
        const match = CHECK_LINE.exec(text);
        if (match) {
          labels.push(match[3]);
          if (match[1] === "✗") { failed += 1; failedLines.push(text); }
          continue;
        }
        const named = CHECK_NAMED.exec(text);
        if (named && named[1] !== "✓" && named[1] !== "✗") {
          labels.push(named[1]);
          if (named[2] === "✗") { failed += 1; failedLines.push(text); }
          continue;
        }
        // 标记在前的格式（q03_ui）：`CHECK ✓ Q03 U1 …`
        const marked = CHECK_MARKER_FIRST.exec(text);
        if (marked) {
          labels.push([marked[2], marked[3]].filter(Boolean).join(" "));
          if (marked[1] === "✗") { failed += 1; failedLines.push(text); }
          continue;
        }
        const skip = SKIP_LINE.exec(line.trim());
        if (skip && skipped === null) skipped = skip[1];
        if (/^TIMEOUT\s/.test(text)) timedOut = true;
      }
      // 失败行里第一条就是"哪一个断言先红"；没有 CHECK ✗（崩溃/超时）时挑"带消息的那一行"。
      const timeoutLine = timedOut ? `TIMEOUT 超过 ${SCRIPT_TIMEOUT_SECONDS}s，已杀` : "";
      const firstFailLine = failedLines[0]
        ?? pickFailureLine(stdout, stderr, timeoutLine)
        ?? timeoutLine;
      resolvePromise({
        name,
        exitCode: code,
        failureLine: failedLines[0] ?? pickFailureLine(stdout, stderr, timeoutLine),
        failedChecks: failed,
        checks: labels.length,
        labels,
        failedLines,
        firstFailLine,
        timedOut,
        skipped,
        seconds: Number(((Date.now() - started) / 1000).toFixed(1)),
        tail: stdout.split("\n").slice(-6).join("\n"),
        stderrTail: stderr.split("\n").slice(-4).join("\n"),
      });
    });
  });
}

function verdict(record) {
  if (record.skipped && record.exitCode === 0 && record.checks === 0) return "skipped";
  if (record.exitCode !== 0 || record.failedChecks > 0) return "red";
  return "green";
}

async function main() {
  const args = parseArgs(process.argv.slice(2));
  // U09b §4：盘满不许伪装成竞态。开跑前先证明临时盘还在（真实事故：/tmp 满 → EDQUOT →
  // 一堆 `SCRIPT ✗ x.mjs exit=1 checks=0 failed=0 (0.1s)`，看着像随机挂）。
  const check = preflight({ label: "U09 扫描" });
  process.stdout.write(`${check.line}\n`);
  if (!check.ok) {
    process.stdout.write("❌ 临时盘不可用，本次没有跑任何验收脚本（不是竞态，先清盘）\n");
    return 2;
  }
  const startFree = freeBytes(tmpdir());
  const shotsRoot = evidenceRoot(args.evidence);
  process.env.POSTEL_SHOTS_ROOT = shotsRoot;
  const summaryPath = args.summary
    ? resolve(args.summary)
    : (args.evidence
      ? join(REPO_ROOT, "docs", "design", "shots", "u09", "all-scripts.json")
      : join(tmpdir(), "postel-u09-all-scripts.json"));
  const plan = SLICE_SCRIPTS.filter(([slice, script]) =>
    !args.skip.includes(script.replace(/\.mjs$/, ""))
      && !args.skip.includes(slice)
      && (args.only.length === 0
        || args.only.includes(script.replace(/\.mjs$/, ""))
        || args.only.includes(slice)));

  if (args.list) {
    for (const [slice, script] of plan) {
      process.stdout.write(`${slice}\t${script}\t${existsSync(join(HERE, script)) ? "present" : "MISSING"}\n`);
    }
    return 0;
  }

  process.stdout.write(`截图归档：${shotsRoot}${args.evidence ? "（写仓库：--evidence）" : "（工作区外）"}\n`);
  const records = [];
  let failed = 0;
  for (const [slice, script] of plan) {
    const path = join(HERE, script);
    if (!existsSync(path)) {
      process.stdout.write(`CHECK ✗ all-scripts 缺少 ${slice} 的验收脚本 ${script}\n`);
      records.push({ slice, name: script, exitCode: 127, missing: true, checks: 0,
        labels: [], failedChecks: 0, failedLines: [], firstFailLine: `缺脚本：${script}`,
        skipped: null, seconds: 0 });
      failed += 1;
      continue;
    }
    process.stdout.write(`\n=== U09-S01 ${slice} · ${script} ===\n`);
    const record = await runScript(script);
    const state = verdict(record);
    process.stdout.write(
      `SCRIPT ${state === "green" ? "✓" : state === "skipped" ? "SKIP" : "✗"} `
      + `${script} exit=${record.exitCode} checks=${record.checks} failed=${record.failedChecks} `
      + `(${record.seconds}s)\n`);
    if (state === "red") {
      failed += 1;
      // GitHub Actions 注解：日志接口要 admin，annotation 是公开的失败名。
      if (process.env.GITHUB_ACTIONS === "true") {
        const first = record.failedLines[0] ?? record.failureLine ?? `exit=${record.exitCode}`;
        process.stdout.write(`::error title=acceptance ${script}::${String(first).slice(0, 300)}\n`);
      }
      for (const line of record.failedLines.slice(0, MAX_FAILED_LINES)) {
        process.stdout.write(`${line}\n`);
      }
      // 崩溃/超时没有 `CHECK ✗`：直接把"带消息的那一行"打出来，别让人从栈里找。
      if (record.failedLines.length === 0 && record.failureLine) {
        process.stdout.write(`❌ ${record.failureLine}\n`);
      }
      process.stdout.write(`${record.tail}\n`);
      if (record.stderrTail) process.stdout.write(`${record.stderrTail}\n`);
    } else if (state === "skipped") {
      process.stdout.write(`  SKIP ${record.skipped}\n`);
    }
    records.push({ slice, ...record });
  }

  const summary = {
    generatedAt: new Date().toISOString(),
    loadAverage: loadavg().map((value) => Number(value.toFixed(2))),
    shotsRoot,
    sweep: { q03: "no-budgets" },
    scripts: records,
    green: records.filter((record) => verdict(record) === "green").length,
    red: records.filter((record) => verdict(record) === "red").length,
    skipped: records.filter((record) => verdict(record) === "skipped").length,
  };
  // 机读汇总（U09b §1）：门禁的 artefact-proof 失败行直接引它，谁红了、第一条红在哪行，
  // 不重跑也读得到。人读的输出保持原样。
  const machine = {
    generatedAt: summary.generatedAt,
    loadAverage: summary.loadAverage,
    scripts: records.map((record) => ({
      script: record.name,
      slice: record.slice,
      exit: record.exitCode,
      checks: record.checks,
      failed: record.failedChecks,
      seconds: record.seconds,
      skipped: record.skipped,
      firstFailLine: record.firstFailLine ?? "",
    })),
    green: summary.green,
    red: summary.red,
    skipped: summary.skipped,
  };
  await mkdir(dirname(summaryPath), { recursive: true });
  await writeFile(summaryPath, JSON.stringify(machine, null, 2), "utf8");
  if (args.record) {
    await mkdir(dirname(resolve(args.record)), { recursive: true });
    await writeFile(resolve(args.record), JSON.stringify(summary, null, 2), "utf8");
    process.stdout.write(`\nrun-record：${resolve(args.record)}\n`);
  }
  process.stdout.write(`all-scripts.json：${summaryPath}\n`);
  if (args.evidence) {
    process.stdout.write(`WROTE ${summaryPath}（截图证据已在 ${shotsRoot}；需要一起提交）\n`);
  }
  const endFree = freeBytes(tmpdir());
  if (startFree !== null && endFree !== null) {
    process.stdout.write(
      `TEMP 本次扫描：≈ ${formatBytes(Math.max(startFree - endFree, 0))}`
      + `（/tmp 现可用 ${formatBytes(endFree)}；成功退出会删掉本次的状态根与截图归档）\n`);
  }
  process.stdout.write(
    `\nU09-S01：${summary.green} 绿 / ${summary.red} 红 / ${summary.skipped} 跳过（共 ${records.length} 个脚本）\n`);
  if (failed > 0) {
    process.stdout.write("❌ 有切片验收脚本红了（见上）\n");
    return 1;
  }
  if (summary.green === 0) {
    process.stdout.write("SKIP 浏览器验收未运行：所有脚本都跳过了（缺 Chrome / puppeteer-core / uv sync）\n");
    return 0;
  }
  process.stdout.write("✅ 全部切片验收脚本通过\n");
  return 0;
}

main().then((code) => process.exit(code)).catch((error) => {
  process.stdout.write(`ERROR ${error && error.stack ? error.stack : error}\n`);
  process.exit(1);
});
