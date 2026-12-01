#!/usr/bin/env node
/*
 * U06 验收（二）：真 Chrome + 真内核 + **真本地 provider**，跑「派活」与「交给维护者」——
 *
 *   - `派活给 Bot` 弹窗：Bot 选择（`bot.list`）+ 工作流（`workstream.list` / 自动分配
 *     `workstream.allocate`）+ prompt；派活走 `task.dispatch`，**内核应答才是 taskId 的来源**，
 *     `task.updated` 驱动页面上的状态（排队中 → 运行中 → 已完成），收件箱不会凭空多出一行；
 *   - 失败只映射进弹窗（L0 Bot → PERMISSION_DENIED）：弹窗不关、收件箱不变、没有新任务；
 *   - 交给维护者：`review.start` 真的落库（`u06_probe.py` 对账 state=in_review、
 *     reviewerBotId=null），行上写明「无维护者可指派，由你决定」。
 *
 * provider 是本地真 HTTP/SSE 服务器（`u02_provider_stub.py`）：内核用自己的 `openai_chat`
 * 适配器连它，所以运行是**真运行**（不是 mock）。缺 Chrome / puppeteer-core 时 SKIP 并 exit 0。
 *
 * 用法：node tools/acceptance/u06_dispatch.mjs
 */

import { execFile, spawn } from "node:child_process";
import { cp, mkdir, mkdtemp, readdir } from "node:fs/promises";
import { existsSync } from "node:fs";
import { createRequire } from "node:module";
import { tmpdir } from "node:os";
import { dirname, join, resolve } from "node:path";
import { fileURLToPath } from "node:url";
import { promisify } from "node:util";
import { chromeProfile, tmpRoot } from "./tmp_guard.mjs";
import { shotsDir } from "./archive.mjs";

const execFileP = promisify(execFile);
const HERE = dirname(fileURLToPath(import.meta.url));
const REPO_ROOT = resolve(HERE, "..", "..");
const CLI = join(REPO_ROOT, ".venv", "bin", "postel-studio");
const PYTHON = join(REPO_ROOT, ".venv", "bin", "python");
const SHOTS = shotsDir("u06");
const BOOT_SECONDS = 40;
const STUB_MODEL = "u02-stub";
const sleep = (ms) => new Promise((r) => setTimeout(r, ms));

// ---------------------------------------------------------------------------
// 环境探测（与 u06_inbox.mjs 同一裁决：缺什么就 SKIP，并说清楚原因）
// ---------------------------------------------------------------------------

async function findPuppeteer() {
  const require = createRequire(import.meta.url);
  for (const name of [
    "puppeteer-core",
    "/home/" + (process.env.USER || "") + "/.local/lib/node_modules/puppeteer-core",
    "/usr/lib/node_modules/puppeteer-core",
    "/usr/local/lib/node_modules/puppeteer-core",
  ]) {
    try {
      return require(name);
    } catch {
      /* 试下一个 */
    }
  }
  return null;
}

async function findChrome() {
  for (const path of [
    process.env.POSTEL_CHROME,
    process.env.CHROME_PATH,
    "/home/" + (process.env.USER || "") + "/.local/bin/google-chrome",
    "/usr/bin/google-chrome",
    "/usr/bin/chromium",
    "/usr/bin/chromium-browser",
  ].filter(Boolean)) {
    try {
      const { stdout } = await execFileP(path, ["--version"], { timeout: 20000 });
      return { path, version: stdout.trim() };
    } catch {
      /* 试下一个 */
    }
  }
  return null;
}

function skip(reason) {
  process.stdout.write(`SKIP 浏览器验收未运行：${reason}\n`);
  process.stdout.write("      这不是失败——本脚本只在本机有 Chrome + puppeteer-core 时运行。\n");
  process.exit(0);
}

// ---------------------------------------------------------------------------
// 真 provider stub + 真内核 + 独立状态根（T18）
// ---------------------------------------------------------------------------

async function startProviderStub() {
  const proc = spawn(PYTHON, [join(HERE, "u02_provider_stub.py"), "--port", "0"], {
    cwd: REPO_ROOT,
    stdio: ["ignore", "pipe", "pipe"],
  });
  let output = "";
  proc.stdout.on("data", (chunk) => (output += chunk));
  proc.stderr.on("data", (chunk) => (output += chunk));
  const deadline = Date.now() + 20000;
  while (Date.now() < deadline) {
    const match = output.match(/^(\d{4,5})\s*$/m);
    if (match) return { proc, port: Number(match[1]) };
    if (proc.exitCode !== null) throw new Error(`provider stub 启动失败：\n${output}`);
    await sleep(50);
  }
  proc.kill("SIGKILL");
  throw new Error(`provider stub 20s 内没打印端口：\n${output}`);
}

async function startKernel(stateHome, providerPort) {
  const proc = spawn(CLI, ["serve", "--port", "0"], {
    cwd: REPO_ROOT,
    env: {
      ...process.env,
      POSTEL_HOME: stateHome,
      HOME: stateHome,
      // 真实内核 + 本地真 HTTP provider：凭据是占位值，base URL 指向本机 stub。
      POSTEL_API_KEY: "sk-u06-acceptance",
      POSTEL_BASE_URL: `http://127.0.0.1:${providerPort}/v1`,
      POSTEL_PROVIDER: "openai_chat",
      POSTEL_MODEL: STUB_MODEL,
      POSTEL_ACCEPT_PLAN: "",
    },
    stdio: ["ignore", "pipe", "pipe"],
  });
  let output = "";
  proc.stdout.on("data", (chunk) => (output += chunk));
  proc.stderr.on("data", (chunk) => (output += chunk));
  const deadline = Date.now() + BOOT_SECONDS * 1000;
  while (Date.now() < deadline) {
    const match = output.match(/地址\s+(http:\/\/127\.0\.0\.1:\d+)/);
    if (match) return { proc, url: match[1], output: () => output };
    if (proc.exitCode !== null) throw new Error(`内核启动失败（退出码 ${proc.exitCode}）：\n${output}`);
    await sleep(100);
  }
  proc.kill("SIGKILL");
  throw new Error(`内核 ${BOOT_SECONDS}s 内没打印地址：\n${output}`);
}

async function stopProcess(proc) {
  if (!proc || proc.exitCode !== null || proc.signalCode !== null) return;
  proc.kill("SIGTERM");
  await new Promise((done) => {
    const timer = setTimeout(done, 15000);
    proc.on("exit", () => {
      clearTimeout(timer);
      done();
    });
  });
}

async function seed(stateHome, work) {
  const { stdout } = await execFileP(PYTHON, [join(HERE, "u06_seed.py"), stateHome, work], {
    cwd: REPO_ROOT,
    timeout: 180000,
    env: {
      ...process.env,
      POSTEL_HOME: stateHome,
      HOME: stateHome,
      U06_STUB_MODEL: STUB_MODEL,
    },
  });
  return stdout.trim();
}

async function probe(stateHome, kind, id) {
  const { stdout } = await execFileP(
    PYTHON,
    [join(HERE, "u06_probe.py"), stateHome, kind, id],
    {
      cwd: REPO_ROOT,
      timeout: 30000,
      env: { ...process.env, POSTEL_HOME: stateHome, HOME: stateHome },
    },
  );
  return JSON.parse(stdout.trim());
}

// ---------------------------------------------------------------------------
// 断言
// ---------------------------------------------------------------------------

let checks = 0;
let failures = 0;
function check(label, ok, detail) {
  checks += 1;
  const tail = detail === undefined ? "" : "  " + JSON.stringify(detail);
  if (ok) process.stdout.write(`CHECK ✓ ${checks} ${label}${tail}\n`);
  else {
    failures += 1;
    process.stdout.write(`CHECK ✗ ${checks} ${label}${tail}\n`);
  }
}

let pageShot = async () => {};
async function snap(name, shots) {
  await pageShot(join(shots, `${name}.png`));
}

async function waitConnected(page) {
  await page.waitForFunction(
    () => document.getElementById("status")?.dataset.state === "connected", { timeout: 30000 });
  await page.waitForFunction(
    () => ["ready", "empty"].includes(document.getElementById("sec-repos")?.dataset.state),
    { timeout: 30000 });
  await sleep(300);
}

async function openInbox(page, repoName) {
  const clicked = await page.evaluate((wanted) => {
    const rows = Array.from(document.querySelectorAll("#rail-repos-list .crepo"));
    const row = rows.find((r) => (r.querySelector(".nm") || {}).textContent === wanted);
    const badge = row ? row.querySelector(".icnt") : null;
    if (badge) { badge.click(); return true; }
    if (!row) return false;
    row.click();
    const link = document.getElementById("repo-inbox-link");
    if (link) { link.click(); return true; }
    return false;
  }, repoName);
  try {
    await page.waitForFunction(
      () => ["ready", "empty"].includes(document.getElementById("view-inbox")?.dataset.state),
      { timeout: 20000 });
  } catch {
    /* 断言会带着当时的 data-state 失败 */
  }
  await sleep(400);
  return clicked;
}

async function noteState(page) {
  return page.evaluate(() => ({
    hidden: document.getElementById("ix-note")?.hidden,
    state: document.getElementById("ix-note")?.dataset.state || "",
    taskId: document.getElementById("ix-note")?.dataset.taskId || "",
    text: document.getElementById("ix-note")?.textContent || "",
  }));
}

// ---------------------------------------------------------------------------
// 主流程
// ---------------------------------------------------------------------------

async function main() {
  const puppeteer = await findPuppeteer();
  if (!puppeteer) skip("找不到 puppeteer-core（npm 包，本机没装）");
  const chrome = await findChrome();
  if (!chrome) skip("找不到 Chrome / Chromium（可用 POSTEL_CHROME 指定路径）");
  if (!existsSync(CLI)) skip(`找不到 ${CLI}（先在仓库里跑一次 \`uv sync\`）`);
  try {
    await execFileP(CLI, ["version"], { timeout: 20000 });
  } catch {
    skip(`找不到可用的 ${CLI}（先在仓库里跑一次 \`uv sync\`）`);
  }

  const work = tmpRoot("postel-u06-dispatch-");
  const stateHome = join(work, "postel-home");
  const repoRoot = join(work, "repos");
  const shots = join(work, "shots");
  await mkdir(stateHome, { recursive: true });
  await mkdir(repoRoot, { recursive: true });
  await mkdir(shots, { recursive: true });
  await mkdir(SHOTS, { recursive: true });

  process.stdout.write(`浏览器：${chrome.version}（${chrome.path}）\n`);
  process.stdout.write(`工作目录：${work}（截图与内核日志都在这）\n`);

  const stub = await startProviderStub();
  let kernel = await startKernel(stateHome, stub.port);
  let browser = null;
  const strip = async () => {
    await stopProcess(kernel?.proc);
    if (browser) await browser.close();
    await stopProcess(stub.proc);
  };
  try {
    // 内核先起来建 state.db / 迁移，再走生产 service 造数据，再重启内核读干净状态。
    await stopProcess(kernel.proc);
    await sleep(400);
    const seeded = await seed(stateHome, repoRoot);
    process.stdout.write(`种子：${seeded}\n`);
    const submissionIds = (seeded.match(/submissions=(\S+)/)?.[1] || "").split(",").filter(Boolean);
    const botIds = (seeded.match(/bots=(\S+)/)?.[1] || "").split(",").filter(Boolean);
    if (!submissionIds.length || !botIds.length) throw new Error(`种子输出读不懂：${seeded}`);
    kernel = await startKernel(stateHome, stub.port);

    browser = await puppeteer.launch({
      executablePath: chrome.path,
    userDataDir: chromeProfile(),
      headless: "new",
      args: ["--no-sandbox", "--disable-dev-shm-usage", "--window-size=1440,900"],
      protocolTimeout: 120000,
    });
    const page = await browser.newPage();
    pageShot = (path) => page.screenshot({ path });
    await page.setViewport({ width: 1440, height: 900 });
    const consoleErrors = [];
    page.on("pageerror", (err) => {
      const text = String((err && err.stack) || err);
      consoleErrors.push(text);
      process.stdout.write(`PAGEERROR ${text.split("\n")[0]}\n`);
    });
    page.on("console", (msg) => {
      if (msg.type() === "error") consoleErrors.push(msg.text());
    });

    await page.goto(kernel.url, { waitUntil: "domcontentloaded" });
    await waitConnected(page);

    // =====================================================================
    // U06-S05：派活弹窗打开，Bot / 工作流 / prompt 三个字段都来自真帧
    // =====================================================================
    const opened = await openInbox(page, "proj");
    await page.evaluate(() => document.getElementById("ix-dispatch").click());
    await page.waitForFunction(() => document.getElementById("dispatch-modal")?.hidden === false,
      { timeout: 10000 }).catch(() => {});
    await page.waitForFunction(() => {
      const select = document.getElementById("dispatch-bot");
      return select && select.options.length > 1 && select.value !== "";
    }, { timeout: 20000 }).catch(() => {});
    await sleep(600);
    const dialog = await page.evaluate(() => {
      const select = document.getElementById("dispatch-bot");
      const ws = document.getElementById("dispatch-ws");
      const modal = document.getElementById("dispatch-modal");
      return {
        visible: modal ? modal.hidden === false : false,
        title: modal ? (modal.querySelector(".grp-mhead") || {}).textContent.trim() : "",
        bots: select ? Array.from(select.options).map((o) => ({ value: o.value, text: o.text })) : [],
        wsOptions: ws ? Array.from(ws.options).map((o) => o.value) : [],
        prompt: !!document.getElementById("dispatch-prompt"),
        submit: document.getElementById("dispatch-submit")?.textContent || "",
        submitDisabled: document.getElementById("dispatch-submit")?.disabled,
        botSource: select ? select.id : "",
      };
    });
    check(
      "U06-S05 dispatch 弹窗复用居中弹窗语言：Bot 选择（bot.list，仓库作用域）+ 工作流 + prompt",
      opened && dialog.visible && dialog.title.startsWith("派活给 Bot")
        && dialog.bots.length >= 4 && dialog.bots.every((b) => b.value && b.text)
        && dialog.wsOptions.includes("auto") && dialog.prompt === true
        && dialog.submit === "派活" && dialog.submitDisabled === true,
      dialog);
    await snap("06-dispatch-dialog", shots);

    // 选一只 L1 Bot + 写 prompt → 派活（自动分配工作流）
    const rowsBefore = await page.evaluate(
      () => document.querySelectorAll("#ix-rows .inbox-row").length);
    await page.evaluate(() => {
      const select = document.getElementById("dispatch-bot");
      const l1 = Array.from(select.options).find((o) => o.value === select.value);
      select.value = l1.value;
      select.dispatchEvent(new Event("change", { bubbles: true }));
      const prompt = document.getElementById("dispatch-prompt");
      prompt.value = "补一段 README，然后告诉我就好";
      prompt.dispatchEvent(new Event("input", { bubbles: true }));
    });
    await page.waitForFunction(
      () => document.getElementById("dispatch-submit")?.disabled === false, { timeout: 5000 });
    await page.evaluate(() => document.getElementById("dispatch-submit").click());
    await page.waitForFunction(() => document.getElementById("dispatch-modal")?.hidden === true,
      { timeout: 30000 }).catch(() => {});
    await page.waitForFunction(() => {
      const note = document.getElementById("ix-note");
      return note && !note.hidden && !!note.dataset.taskId;
    }, { timeout: 30000 }).catch(() => {});
    await sleep(500);
    const firstNote = await noteState(page);
    const dialogClosed = await page.evaluate(
      () => document.getElementById("dispatch-modal")?.hidden === true);
    // task.updated 驱动状态：等到内核终态（stub 很快，最多 30s）
    await page.waitForFunction(() => {
      const state = document.getElementById("ix-note")?.dataset.state || "";
      return ["succeeded", "failed", "cancelled", "interrupted"].includes(state);
    }, { timeout: 40000 }).catch(() => {});
    const finalNote = await noteState(page);
    const taskProbe = firstNote.taskId
      ? await probe(stateHome, "task", firstNote.taskId)
      : { missing: true };
    const rowsAfter = await page.evaluate(
      () => document.querySelectorAll("#ix-rows .inbox-row").length);
    check(
      "U06-S05 dispatch 弹窗真的派活：弹窗关闭、派活条带内核应答的 taskId"
        + "（`task.dispatch` 的唯一来源），且内核里查得到这条任务",
      dialogClosed === true && !taskProbe.missing
        && firstNote.taskId.length > 0 && taskProbe.taskId === firstNote.taskId,
      { taskId: firstNote.taskId, taskProbe });
    check(
      "U06-S05 dispatch `task.updated` 把状态推到成功；收件箱行数不变（没有乐观新增一行）",
      !taskProbe.missing && taskProbe.state === "succeeded"
        && finalNote.state === "succeeded" && finalNote.text.includes("已完成")
        && rowsAfter === rowsBefore,
      { taskProbe, finalNote, rowsBefore, rowsAfter });
    await snap("07-dispatched", shots);

    // =====================================================================
    // U06-S08：失败只映射进弹窗（L0 Bot → PERMISSION_DENIED），不收行、不建任务
    // =====================================================================
    const before = await noteState(page);
    await page.evaluate(() => document.getElementById("ix-dispatch").click());
    await page.waitForFunction(() => {
      const select = document.getElementById("dispatch-bot");
      return select && select.options.length > 1;
    }, { timeout: 20000 }).catch(() => {});
    await sleep(400);
    const selected = await page.evaluate(() => {
      const select = document.getElementById("dispatch-bot");
      const reader = Array.from(select.options).find((o) => /reader/.test(o.text));
      if (!reader) return null;
      select.value = reader.value;
      select.dispatchEvent(new Event("change", { bubbles: true }));
      const prompt = document.getElementById("dispatch-prompt");
      prompt.value = "帮我改一下 readme";
      prompt.dispatchEvent(new Event("input", { bubbles: true }));
      return reader.text;
    });
    await sleep(400);
    await page.evaluate(() => document.getElementById("dispatch-submit").click());
    await page.waitForFunction(() => {
      const error = document.getElementById("dispatch-error");
      return error && error.hidden === false && error.textContent.length > 0;
    }, { timeout: 20000 }).catch(() => {});
    const failed = await page.evaluate(() => ({
      dialogOpen: document.getElementById("dispatch-modal")?.hidden === false,
      error: document.getElementById("dispatch-error")?.textContent || "",
      submitDisabled: document.getElementById("dispatch-submit")?.disabled,
      rows: document.querySelectorAll("#ix-rows .inbox-row").length,
      pageError: document.getElementById("ix-error")?.hidden,
      noteTask: document.getElementById("ix-note")?.dataset.taskId || "",
    }));
    const noteAfterFailure = await noteState(page);
    check(
      "U06-S08 error L0 Bot 派活：inline 映射错误（PERMISSION_DENIED 的中文），"
        + "弹窗不关、收件箱不变、派活条仍是上一次的任务（没有新任务）",
      selected !== null && failed.dialogOpen === true
        && failed.error.includes("只读") && failed.error.includes("PERMISSION_DENIED")
        && failed.rows === rowsBefore && failed.pageError === true
        && noteAfterFailure.taskId === before.taskId,
      { selected, failed, before: before.taskId, after: noteAfterFailure.taskId });
    await snap("08-dispatch-error", shots);
    // 关掉弹窗（Escape 是 U01b 的公共路径，这里也顺带验证它接上了）
    await page.keyboard.press("Escape");
    await page.waitForFunction(() => document.getElementById("dispatch-modal")?.hidden === true,
      { timeout: 10000 }).catch(() => {});
    const closed = await page.evaluate(
      () => document.getElementById("dispatch-modal")?.hidden === true);
    check("U06-S08 error 冒号：Escape 关闭派活弹窗（复用 U01b 的关闭路径）", closed === true, closed);

    // =====================================================================
    // U06-S07：交给维护者（review.start）真的落库，行上写明无人可指派
    // =====================================================================
    const openSubmission = await page.evaluate(() => {
      const row = Array.from(document.querySelectorAll("#ix-rows .inbox-row"))
        .find((r) => r.dataset.state === "open");
      return row ? row.dataset.submission : "";
    });
    const handoff = await page.evaluate((id) => {
      const row = document.querySelector(`#ix-rows .inbox-row[data-submission="${id}"]`);
      if (!row) return { clicked: false };
      row.click();
      return { clicked: true };
    }, openSubmission);
    await page.waitForFunction(() => {
      const detail = document.querySelector("#ix-rows .ix-detail:not([hidden])");
      return detail && detail.querySelector('[data-source="review.start"]');
    }, { timeout: 20000 }).catch(() => {});
    const policyText = await page.evaluate((id) => {
      const item = document.querySelector(`.ix-item[data-submission="${id}"]`);
      const policy = item ? item.querySelector('[data-source="submission.get#policy"]') : null;
      return policy ? policy.textContent : "";
    }, openSubmission);
    const clickedHandoff = await page.evaluate((id) => {
      const item = document.querySelector(`.ix-item[data-submission="${id}"]`);
      const button = item ? item.querySelector('[data-source="review.start"]') : null;
      if (!button || button.disabled) return false;
      button.click();
      return true;
    }, openSubmission);
    await page.waitForFunction((id) => {
      const row = document.querySelector(`#ix-rows .inbox-row[data-submission="${id}"]`);
      return row && row.dataset.state === "in_review";
    }, { timeout: 20000 }, openSubmission).catch(() => {});
    await sleep(500);
    const handoffProbe = await probe(stateHome, "submission", openSubmission);
    const counts = await page.evaluate(() => ({
      pending: document.getElementById("ix-nav-pending")?.textContent,
      review: document.getElementById("ix-nav-review")?.textContent,
    }));
    check(
      "U06-S07 handoff 点「交给维护者评审」→ `review.start` 落库：state=in_review、"
        + "reviewerBotId=null；左栏 进行中 +1（待审不变：in_review 是待审子集）",
      handoff.clicked && clickedHandoff && handoffProbe.state === "in_review"
        && handoffProbe.reviewerBotId === null && handoffProbe.roundState === "open"
        && counts.review === "2" && counts.pending === "2",
      { probe: handoffProbe, counts });
    check(
      "U06-S07 handoff 策略行如实写 NO_REVIEWER / manual（「由你决定」），不编造维护者",
      policyText.includes("NO_REVIEWER") && policyText.includes("manual")
        && policyText.includes("由你决定"),
      policyText);
    await snap("09-handoff", shots);

    // =====================================================================
    // 控制台没有 JS 错误
    // =====================================================================
    const scriptErrors = consoleErrors.filter((text) =>
      !/ERR_CONNECTION_REFUSED|WebSocket connection to|Unexpected response code: 403/.test(text));
    check("U06 派活/交接全程无 JS 脚本错误", scriptErrors.length === 0, scriptErrors.slice(0, 5));

    for (const file of await readdir(shots)) {
      if (file.endsWith(".png")) await cp(join(shots, file), join(SHOTS, file));
    }
    process.stdout.write(`\n截图归档：${SHOTS}\n`);
  } finally {
    await strip();
  }

  if (failures > 0) {
    process.stdout.write(`\n❌ U06 派活验收：${checks - failures}/${checks} 通过\n`);
    process.exit(1);
  }
  process.stdout.write(`\n✅ U06 派活验收：${checks}/${checks} 通过\n`);
}

main().catch((err) => {
  process.stdout.write(`❌ U06 派活验收异常：${(err && err.stack) || err}\n`);
  process.exit(1);
});