#!/usr/bin/env node
/*
 * U05 验收：真 Chrome + 真内核 + 真 git 仓库，从**页面**上驱动提交页的整条 M5 路径：
 * 提交（真帧）→ 第 1 轮 → 评审 / 评论 / 回复 → 要求修改 → 新轮（V04 service）→ 通过 →
 * 集成 → merged；以及四种真实的集成拒绝、轮次上限、巨大 / 二进制 / 不可读差异、断连。
 *
 * 为什么不在 pytest 里：pytest 没有浏览器（06-pitfalls T9）。`tests/test_u05_submission_page.py`
 * 证的是文本契约与真帧的字段；这里证的是「真的点得到、真的看得见、真的按服务端的数字画」。
 *
 * **不进项目依赖**（与 s3…s18 / u01a…u08 同一裁决）：只需要本机已装的 puppeteer-core 与
 * Chrome；缺一样的就 SKIP 并 exit 0（跳过不是失败），所以它永远不会拖住 CI。
 *
 * 用法：node tools/acceptance/u05_submission.mjs
 * 退出码：0 = 全过或环境不具备而跳过；1 = 有断言失败（输出 `CHECK ✗`）。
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
const SHOTS = shotsDir("u05");
const BOOT_SECONDS = 40;
const sleep = (ms) => new Promise((r) => setTimeout(r, ms));

// ---------------------------------------------------------------------------
// 环境探测：缺什么就跳过什么，并说清楚「为什么」——绝不静默地「绿」。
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
// 真内核 + 独立状态根（绝不碰真实 ~/.postel，T18）
// ---------------------------------------------------------------------------

async function startProviderStub() {
  // U05-S20：一张**真实**的审批卡需要一次真的 run，而真的 run 需要一个真的 OpenAI 兼容端点。
  // 复用 U02 的脚本化 provider（同样的 SSE 字节，内核用生产 `openai_chat` 适配器解析）。
  const proc = spawn(PYTHON, [join(HERE, "u02_provider_stub.py"), "--port", "0",
    "--chunk-delay", "0.02"], {
    cwd: REPO_ROOT, stdio: ["ignore", "pipe", "pipe"],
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

async function startKernel(stateHome, port = "0", providerPort = null) {
  const proc = spawn(CLI, ["serve", "--port", port], {
    cwd: REPO_ROOT,
    env: {
      ...process.env,
      POSTEL_HOME: stateHome,
      HOME: stateHome,
      // U05-S20 的 from-chat 段要一次真 run：与 U02 同一套注入（占位凭据 + 本机 stub）。
      ...(providerPort === null ? {} : {
        POSTEL_API_KEY: "sk-u05s20-acceptance",
        POSTEL_BASE_URL: `http://127.0.0.1:${providerPort}/v1`,
        POSTEL_PROVIDER: "openai_chat",
        POSTEL_MODEL: "u05-stub",
        POSTEL_ACCEPT_PLAN: "",
      }),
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

function python(stateHome, args, timeout = 180000) {
  return execFileP(PYTHON, [join(HERE, "u05_seed.py"), ...args], {
    cwd: REPO_ROOT,
    timeout,
    env: { ...process.env, POSTEL_HOME: stateHome, HOME: stateHome },
  });
}

async function git(cwd, args) {
  const { stdout } = await execFileP(
    "git",
    ["-c", "user.name=U05", "-c", "user.email=u05@example.invalid",
      "-c", "commit.gpgsign=false", "-C", cwd, ...args],
    { timeout: 60000 }
  );
  return stdout.trim();
}

// ---------------------------------------------------------------------------
// 真帧客户端：和页面同一套包络（02b §2.2），只是从 Node 发。
// Worker 侧的动作（acquire / create / 自审）是 Bot 的帧，人不该从页面上点它们。
// ---------------------------------------------------------------------------

class Frames {
  constructor(url, ws, wsPath) {
    this.url = url;
    this.ws = ws;
    this.wsPath = wsPath;
    this.pending = new Map();
    this.seq = 0;
    this.failures = [];
    ws.onmessage = (ev) => {
      let frame;
      try {
        frame = JSON.parse(ev.data);
      } catch {
        return;
      }
      if (!frame || frame.type !== "res" || !this.pending.has(frame.id)) return;
      const done = this.pending.get(frame.id);
      this.pending.delete(frame.id);
      if (frame.ok) done(null, frame.result?.data);
      else done(frame.error?.code || "INTERNAL", null);
    };
  }

  static async connect(url) {
    const where = await (await fetch(url + "/api/where")).json();
    const html = await (await fetch(url + "/")).text();
    const ticket = /name="postel-handshake" content="([^"]+)"/.exec(html)?.[1];
    if (!ticket) throw new Error("页面缺少 handshake ticket");
    const ws = new WebSocket(`ws://${new URL(url).host}${where.wsPath}?ticket=${ticket}`);
    await new Promise((done, fail) => {
      ws.onopen = done;
      ws.onerror = () => fail(new Error("WS 连不上"));
    });
    return new Frames(url, ws, where.wsPath);
  }

  call(method, params) {
    const id = "n" + ++this.seq;
    return new Promise((resolve) => {
      this.pending.set(id, (err, data) => resolve([err, data]));
      this.ws.send(JSON.stringify({ type: "req", id, method, params }));
      setTimeout(() => {
        if (!this.pending.has(id)) return;
        this.pending.delete(id);
        resolve(["TIMEOUT", null]);
      }, 20000);
    });
  }

  async ok(method, params) {
    const [err, data] = await this.call(method, params);
    if (err) throw new Error(`${method} 失败：${err}`);
    return data;
  }

  close() {
    try {
      this.ws.close();
    } catch {
      /* already closed */
    }
  }
}

// ---------------------------------------------------------------------------
// 断言与页面工具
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

async function pickRepo(page, name) {
  return page.evaluate((wanted) => {
    const rows = Array.from(document.querySelectorAll("#rail-repos-list .crepo"));
    const row = rows.find((r) => (r.querySelector(".nm") || {}).textContent === wanted) || rows[0];
    if (!row) return false;
    row.click();
    return true;
  }, name);
}

async function waitPage(page, tab, want) {
  try {
    await page.waitForFunction(
      (id, states) => states.includes(document.getElementById(`pg-${id}`)?.dataset.state),
      { timeout: 20000 }, tab, want);
  } catch {
    /* 断言会带着当时的 data-state 失败，比这里抛更好读 */
  }
  await sleep(250);
}

async function openSubmission(page, url, submissionId, repoName = "proj") {
  await page.goto(url + "/?submission=" + encodeURIComponent(submissionId),
    { waitUntil: "domcontentloaded" });
  await waitConnected(page);
  await pickRepo(page, repoName);
  await waitPage(page, "submission", ["ready", "empty", "error"]);
}

async function subState(page) {
  return page.evaluate(() => ({
    state: document.getElementById("pg-submission")?.dataset.state,
    tab: document.getElementById("view-repo")?.dataset.tab,
    label: document.getElementById("sub-state")?.textContent,
    policy: document.getElementById("sub-policy-mode")?.textContent,
    next: document.getElementById("sub-policy-next")?.textContent,
    thread: document.getElementById("sub-thread-count")?.textContent,
  }));
}

/** U05-S20：点左栏的一行（Bot 或仓库）——与用户同一条入口，不调内部函数。 */
async function pickRail(page, kind, name) {
  const selector = kind === "bot" ? "#rail-bots-list .cbot" : "#rail-repos-list .crepo";
  return page.evaluate((sel, wanted) => {
    const rows = Array.from(document.querySelectorAll(sel));
    const row = rows.find((r) => ((r.querySelector(".nm") || {}).textContent || "").trim() === wanted)
      || null;
    if (!row) return false;
    row.click();
    return true;
  }, selector, name);
}

async function typeAndSend(page, inputId, text) {
  await page.focus(`#${inputId}`);
  await page.evaluate((id, value) => {
    const input = document.getElementById(id);
    input.value = value;
    input.dispatchEvent(new Event("input", { bubbles: true }));
  }, inputId, text);
  await sleep(80);
  await page.keyboard.press("Enter");
  await sleep(60);
}

// ---------------------------------------------------------------------------
// Worker 侧场景：一个 Bot 一条工作流（提交是 per-workstream 的，同一 Bot 第二次会 BUSY）
// ---------------------------------------------------------------------------

async function submitAs(frames, repoId, botId, { files = [], title = "add feature" } = {}) {
  const acquired = await frames.ok("worktree.acquire", { repoId, botId });
  const checkout = acquired.path;
  for (const [name, content] of files) {
    const target = join(checkout, name);
    await mkdir(dirname(target), { recursive: true });
    const { writeFile } = await import("node:fs/promises");
    await writeFile(target, content, "utf8");
  }
  await git(checkout, ["add", "-A"]);
  await git(checkout, ["commit", "-q", "-m", "work: " + title]);
  const workstreams = await frames.ok("workstream.list", { repoId });
  const workstream = workstreams.find((w) => w.botId === botId && w.state === "active");
  const created = await frames.ok("submission.create", {
    workstreamId: workstream.workstreamId, title,
  });
  return { checkout, workstream, created, submissionId: created.submissionId };
}

async function acceptAs(frames, submissionId, decidedBy) {
  return frames.ok("review.decide", { submissionId, decision: "accepted", decidedBy });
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

  const work = tmpRoot("postel-u05-acceptance-");
  const stateHome = join(work, "postel-home");
  const repoRoot = join(work, "repos");
  const shots = join(work, "shots");
  await mkdir(stateHome, { recursive: true });
  await mkdir(repoRoot, { recursive: true });
  await mkdir(shots, { recursive: true });
  await mkdir(SHOTS, { recursive: true });

  process.stdout.write(`浏览器：${chrome.version}（${chrome.path}）\n`);
  process.stdout.write(`工作目录：${work}（截图与内核日志都在这）\n`);

  // U05-S20：from-chat 段要一次真的 run（真的审批卡）→ 先起本机 provider stub，内核用它。
  const provider = await startProviderStub();
  let kernel = await startKernel(stateHome, "0", provider.port);
  const port = new URL(kernel.url).port;
  let browser = null;
  let frames = null;
  const strip = async () => {
    if (frames) frames.close();
    await stopProcess(kernel?.proc);
    await stopProcess(provider.proc);
    if (browser) await browser.close();
  };
  try {
    // 内核先起来（建 state.db / 迁移），再走生产 store 造仓库与 Bot，再重启内核从干净状态读。
    await stopProcess(kernel.proc);
    await sleep(400);
    const { stdout: seededRaw } = await python(stateHome, ["prepare", stateHome, repoRoot]);
    const seeded = JSON.parse(seededRaw.trim().replace(/^seeded\s+/, ""));
    const repoId = seeded.repo;
    const bots = seeded.bots;
    const repoPath = join(repoRoot, "proj");
    process.stdout.write(`种子：repo=${repoId} bots=${Object.keys(bots).join(",")}\n`);
    kernel = await startKernel(stateHome, port, provider.port);
    frames = await Frames.connect(kernel.url);

    // =====================================================================
    // 场景 1 · happy path：acquire → commit → submission.create（真帧）
    // =====================================================================
    const first = await submitAs(frames, repoId, bots.builder, {
      files: [["feature.txt", "feature\n"]], title: "Add the feature",
    });
    const submissionId = first.submissionId;
    process.stdout.write(
      `帧序列：worktree.acquire(${first.workstream.branch}) → submission.create → ${submissionId}`
      + ` · head=${String(first.created.headSha).slice(0, 10)} · round=${first.created.round.roundNo}\n`);
    // Worker 的评审 Bot 先留一条带锚点的意见（真实帧，不是页面编的）。
    await frames.ok("review.start", { submissionId });
    const botComment = await frames.ok("review.comment", {
      submissionId, body: "拒绝理由没有长度上限，补边界和测试。", authorKind: "bot",
      botId: bots.maintainer, path: "src/app.py", line: 2,
    });
    check("前置：review.start / review.comment 走真帧（评论落在第 1 轮、带 path+line）",
      botComment.roundNo === 1 && botComment.path === "src/app.py" && botComment.line === 2,
      { roundNo: botComment.roundNo, path: botComment.path, line: botComment.line });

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

    await openSubmission(page, kernel.url, submissionId);
    await sleep(1200);

    // =====================================================================
    // U05-S01 … S09：页面骨架、策略行、差异、线程
    // =====================================================================
    const shell = await page.evaluate(() => {
      const cs = (node) => (node ? getComputedStyle(node) : null);
      const missing = [];
      const T = (id) => {
        const node = document.getElementById(id);
        if (!node) { missing.push(id); return ""; }
        return node.textContent;
      };
      const back = document.querySelector("#pg-submission .breadcrumb-back");
      const head = document.getElementById("sub-title");
      const diffbox = document.getElementById("sub-diff");
      const thread = document.getElementById("sub-thread");
      const round = document.querySelector("#sub-rounds .rv-round");
      const comment = document.querySelector("#sub-rounds .rv-c");
      const avatar = comment?.querySelector(".rv-av");
      const role = comment?.querySelector(".rv-role");
      const anchor = comment?.querySelector(".rv-anchor");
      const text = comment?.querySelector(".rv-text");
      const tab = document.querySelector("#repo-tabs .repo-tab.on");
      return {
        bodyColor: getComputedStyle(document.body).color,
        tab: document.getElementById("view-repo").dataset.tab,
        activeTab: tab ? tab.dataset.tab : null,
        tabs: document.querySelectorAll("#repo-tabs .repo-tab").length,
        back: back ? { text: back.textContent.trim(), size: cs(back).fontSize,
          color: cs(back).color, tag: back.tagName } : null,
        missing,
        state: T("sub-state"),
        title: T("sub-title"),
        titleSize: cs(head) ? cs(head).fontSize : "",
        titleWeight: cs(head) ? cs(head).fontWeight : "",
        no: T("sub-no"),
        pill: document.querySelector("#pg-submission .pill-local")?.textContent,
        meta: T("sub-meta").replace(/\s+/g, " ").trim(),
        branch: T("sub-branch"),
        base: T("sub-base"),
        roundNo: T("sub-round"),
        policy: {
          mode: T("sub-policy-mode"),
          verdict: T("sub-policy-verdict"),
          next: T("sub-policy-next"),
          protected: T("sub-policy-protected"),
          name: T("sub-policy-name"),
          right: cs(document.querySelector("#sub-policy .policy-right"))?.marginLeft || "",
        },
        diff: diffbox ? {
          font: cs(diffbox).fontFamily, size: cs(diffbox).fontSize,
          line: cs(diffbox).lineHeight, maxHeight: cs(diffbox).maxHeight,
          padding: cs(diffbox).padding, add: diffbox.querySelectorAll(".l.add").length,
          del: diffbox.querySelectorAll(".l.del").length,
          hunk: diffbox.querySelectorAll(".l.h").length,
          meta: diffbox.querySelectorAll(".l.meta").length,
          lines: diffbox.querySelectorAll(".l").length,
        } : null,
        thread: thread ? {
          count: T("sub-thread-count"),
          rounds: thread.querySelectorAll(".rv-round").length,
          roundLabel: round?.querySelector(".rn")?.textContent,
          tag: round?.querySelector(".rv-tag")?.textContent,
          comment: comment ? {
            avW: avatar ? avatar.getBoundingClientRect().width : 0,
            avH: avatar ? avatar.getBoundingClientRect().height : 0,
            role: role?.textContent,
            anchor: anchor?.textContent,
            anchorTitle: anchor?.title,
            textSize: cs(text) ? cs(text).fontSize : "", textLine: cs(text) ? cs(text).lineHeight : "",
            authorWeight: cs(comment.querySelector(".rv-meta b"))?.fontWeight || "",
          } : null,
        } : null,
        sidebar: (() => {
          const btns = Array.from(document.querySelectorAll("#pg-submission .decide .btn"));
          return btns.map((b) => ({
            text: b.textContent.trim(), width: Math.round(b.getBoundingClientRect().width),
            hidden: b.hidden, visible: b.getClientRects().length > 0, disabled: b.disabled,
            parentWidth: Math.round(b.parentElement.getBoundingClientRect().width),
          }));
        })(),
        hint: document.querySelector("#pg-submission .decide .hint")?.textContent
          .replace(/\s+/g, " ").trim(),
      };
    });
    check("U05-S01 返回链接是 `.breadcrumb-back`（12px、弱化色，不是正文色）", shell.back
      && shell.back.text === "Back to Pull requests" && shell.back.size === "12px"
      && shell.back.color !== shell.bodyColor, { back: shell.back, body: shell.bodyColor });
    check("U05-S01 提交页是 Pull requests 的子页：data-tab=submission 但只有 8 个 tab，"
      + "Pull requests 保持选中", shell.tab === "submission" && shell.tabs === 8
      && shell.activeTab === "pulls", { tab: shell.tab, active: shell.activeTab });
    check("U05-S02 head：状态标签 + 20px/500 标题 + mono #id + local pill",
      shell.state === "评审中" && shell.titleSize === "20px" && Number(shell.titleWeight) === 500
      && /^#/.test(shell.no) && shell.pill === "local · not pushed", {
        state: shell.state, title: shell.title, size: shell.titleSize,
        weight: shell.titleWeight, no: shell.no, pill: shell.pill,
      });
    check("U05-S03 meta：提交者 / 分支 → main / 第 1 轮 / Bot 页与工作区链接",
      shell.meta.includes("builder") && shell.meta.includes("提交")
      && shell.meta.includes("→ main") && shell.roundNo === "1"
      && /^bot\//.test(shell.branch) && shell.branch.length > 8, shell.meta);
    check("U05-S04 策略行：模式来自 policy.effective，下一步与受保护路径是本轮的事实",
      shell.policy.mode === "manual" && shell.policy.name === "auto"
      && shell.policy.protected === "无"
      && /评审|集成/.test(shell.policy.next)
      && shell.policy.right !== "0px" && shell.policy.right !== "", shell.policy);
    check("U05-S05 diffbox：mono 12px/1.6、max-height 420px、padding 10px 0、"
      + "add/del/hunk/meta 都有真实行",
      shell.diff && shell.diff.maxHeight === "420px" && shell.diff.padding === "10px 0px"
      && shell.diff.font.includes("monospace") && shell.diff.size === "12px"
      && shell.diff.add >= 1 && shell.diff.hunk >= 1 && shell.diff.meta >= 2, shell.diff);
    check("U05-S07 评审记录卡：轮数/评论数/回复数 + 第 N 轮 + 决定标签",
      shell.thread && shell.thread.rounds === 1 && shell.thread.roundLabel === "第 1 轮"
      && shell.thread.tag === "评审中" && /1 轮 · 1 条评论 · 0 条回复/.test(shell.thread.count),
      shell.thread && shell.thread.count);
    check("U05-S08 评论解剖：28×28 头像、12.5px 粗体作者、角色胶囊、path:line 锚点、13/20 正文",
      shell.thread.comment && shell.thread.comment.avW === 28 && shell.thread.comment.avH === 28
      && shell.thread.comment.role === "主 Bot" && shell.thread.comment.anchor === "src/app.py:2"
      && shell.thread.comment.anchorTitle.includes("第 1 轮")
      && shell.thread.comment.textSize === "13px" && shell.thread.comment.textLine === "20px"
      && Number(shell.thread.comment.authorWeight) >= 600, shell.thread.comment);
    check("U05-S11 / S14 侧栏：已评审的提交不显示「开始评审」（hidden 真的收掉）",
      shell.sidebar.find((b) => b.text === "开始评审")?.visible === false,
      shell.sidebar.map((b) => [b.text, b.visible]));
    check("U05-S11 决策侧栏：三个全宽按钮 + 「集成是人的动作」提示",
      shell.sidebar.some((b) => b.text.includes("集成到 main") && b.width > 200)
      && shell.sidebar.some((b) => b.text === "要求修改")
      && shell.sidebar.some((b) => b.text === "拒绝")
      && shell.hint.includes("集成是人的动作"), {
        buttons: shell.sidebar.map((b) => b.text), hint: shell.hint,
      });
    // U31 D6：这个仓库是本地绑定 —— 决策侧栏**不**出现远端评审块（远端动作只给 GitHub 绑定）。
    // 真正的远端写路径由 tests/test_u31_submit_review.py 的真源码探针与帧用例覆盖。
    const remoteReview = await page.evaluate(
      () => document.querySelectorAll("#pg-submission .decide .remote-review").length,
    );
    check("U31 本地绑定不出现远端评审块（远端动作只给 GitHub 绑定）",
      remoteReview === 0, { remoteReview });
    await snap("01-submission", shots);

    // =====================================================================
    // U05-S06（第 1 轮）：增量 == 全量，页面如实说明
    // =====================================================================
    const diffR1 = await page.evaluate(() => ({
      title: document.getElementById("sub-diff-title").textContent,
      sub: document.getElementById("sub-diff-sub").textContent,
      note: document.getElementById("sub-diff-note").textContent,
      noteShown: !document.getElementById("sub-diff-note").hidden,
      deltaOn: document.querySelector('[data-diff-mode="delta"]').classList.contains("on"),
      fullOn: document.querySelector('[data-diff-mode="full"]').classList.contains("on"),
      text: document.getElementById("sub-diff").textContent,
      modes: Array.from(document.querySelectorAll("#sub-diff-switch [data-diff-mode]"))
        .map((b) => b.textContent.trim()),
    }));
    check("U05-S06 默认是增量视图，两个视图都有标签（Q7 的开关真的在）",
      diffR1.deltaOn === true && diffR1.fullOn === false
      && diffR1.modes.join("|") === "相对上次评审的增量|全量 diff", diffR1.modes);
    check("U05-S06 第 1 轮：增量就是全量，页面明说（V04 语义，不摆两个假视图）",
      diffR1.noteShown && diffR1.note.includes("第 1 轮没有上次评审")
      && diffR1.text.includes("feature.txt"), diffR1.note);
    await page.evaluate(() => document.querySelector('[data-diff-mode="full"]').click());
    await sleep(700);
    const fullR1 = await page.evaluate(() => ({
      title: document.getElementById("sub-diff-title").textContent,
      text: document.getElementById("sub-diff").textContent,
      fullOn: document.querySelector('[data-diff-mode="full"]').classList.contains("on"),
    }));
    check("U05-S06 全量视图可切换，第 1 轮时两者的补丁相同（诚实：没有第二个差异可画）",
      fullR1.fullOn === true && fullR1.title === "全量改动" && fullR1.text === diffR1.text,
      fullR1.title);
    await page.evaluate(() => document.querySelector('[data-diff-mode="delta"]').click());
    await sleep(600);

    // =====================================================================
    // U05-S10 / S09：评论 + 回复（不刷新页面）
    // =====================================================================
    await page.evaluate(() => { window.__u05Mark = "alive"; });
    await page.evaluate(() => {
      const box = document.getElementById("sub-comment");
      box.value = "先记一条：`INVALID_PARAMS` 的边界要在测试里锁住。";
      document.getElementById("sub-comment-send").click();
    });
    await sleep(1400);
    const afterComment = await page.evaluate(() => ({
      mark: window.__u05Mark,
      count: document.getElementById("sub-thread-count").textContent,
      comments: document.querySelectorAll("#sub-rounds .rv-c").length,
      hasCode: document.querySelectorAll("#sub-rounds .rv-text code").length,
      text: document.getElementById("sub-rounds").textContent,
    }));
    check("U05-S10 评论走真帧并出现在线程里（没有刷新页面：window 标记还在）",
      afterComment.mark === "alive" && afterComment.comments === 2
      && afterComment.text.includes("INVALID_PARAMS") && afterComment.hasCode >= 1,
      { mark: afterComment.mark, comments: afterComment.comments,
        count: afterComment.count });
    // 回复第一条（主 Bot 的锚点评论）→ 缩进回复
    await page.evaluate(() => {
      const first = document.querySelector("#sub-rounds .rv-c");
      const buttons = Array.from(first.querySelectorAll(".rv-act button"));
      const reply = buttons.find((b) => b.textContent === "回复");
      reply.click();
    });
    await sleep(300);
    const replyCtx = await page.evaluate(() => ({
      ctx: document.getElementById("sub-reply-ctx").textContent.replace(/\s+/g, " ").trim(),
      shown: !document.getElementById("sub-reply-ctx").hidden,
    }));
    await page.evaluate(() => {
      document.getElementById("sub-comment").value = "已补 2000 / 2001 字节两侧。";
      document.getElementById("sub-comment-send").click();
    });
    await sleep(1400);
    const afterReply = await page.evaluate(() => {
      const reply = document.querySelector("#sub-rounds .rv-c.reply");
      const cs = reply ? getComputedStyle(reply) : null;
      const av = reply ? reply.querySelector(".rv-av") : null;
      return {
        mark: window.__u05Mark,
        reply: Boolean(reply),
        margin: cs ? cs.marginLeft : "",
        avW: av ? av.getBoundingClientRect().width : 0,
        borderTop: cs ? cs.borderTopWidth : "",
        count: document.getElementById("sub-thread-count").textContent,
      };
    });
    check("U05-S10 回复带上下文（第 1 轮 + src/app.py:2），提交后不刷新页面",
      replyCtx.shown && replyCtx.ctx.includes("回复") && replyCtx.ctx.includes("src/app.py:2")
      && afterReply.mark === "alive", replyCtx.ctx);
    check("U05-S09 回复缩进 44px、24×24 头像、无上边框",
      afterReply.reply && afterReply.margin === "44px" && afterReply.avW === 24
      && afterReply.borderTop === "0px", {
        reply: afterReply.reply, margin: afterReply.margin, avW: afterReply.avW,
      });
    await snap("02-thread", shots);

    // =====================================================================
    // U05-S13 / S14：要求修改需要说明；状态与 PR 计数跟着变
    // =====================================================================
    // 有评论时允许要求修改；说明会进第 1 轮的决定记录。
    await page.evaluate(() => {
      document.getElementById("sub-decide-note").value = "补完边界再提交。";
      document.getElementById("sub-changes").click();
    });
    await sleep(1600);
    const changed = await subState(page);
    check("U05-S13 要求修改：服务端状态变成 changes_requested，页面按服务端重画",
      changed.label === "要求修改" && changed.next.includes("Worker"),
      { label: changed.label, next: changed.next });
    // PR 列表的计数同源：回去看并不再是「待审 1」而是「要求修改 1」
    await page.evaluate(() => document.getElementById("sub-back").click());
    await sleep(1200);
    await page.evaluate(() => {
      document.querySelector('#pulls-tabs [data-pull-state="要求修改"]').click();
    });
    await sleep(900);
    const pulls = await page.evaluate(() => {
      const counts = {};
      for (const cell of document.querySelectorAll("#pulls-tabs [data-pull-count]")) {
        counts[cell.dataset.pullCount] = cell.textContent;
      }
      const rows = Array.from(document.querySelectorAll("#pulls-rows .sub-row")).map((r) => ({
        submission: r.dataset.submission || null,
        state: r.querySelector(".lbl")?.textContent,
        title: r.querySelector(".title")?.textContent,
      }));
      return { counts, rows, tab: document.getElementById("view-repo").dataset.tab };
    });
    check("U05-S13 回到 Pull requests：真实提交出现在列表里，计数是「要求修改 1」",
      pulls.tab === "pulls" && pulls.counts["要求修改"] === "1"
      && pulls.counts["待审"] === "0" && pulls.rows.length === 1
      && pulls.rows[0].submission === submissionId, pulls);
    await snap("03-pulls", shots);

    // =====================================================================
    // Worker 开第 2 轮（V04 service；D04b 没有 resubmit 帧 —— 规格 §5 缺口 1）
    // =====================================================================
    const resubmit = await python(stateHome, ["resubmit", stateHome, submissionId]);
    const resubmitInfo = JSON.parse(resubmit.stdout.trim().replace(/^resubmitted\s+/, ""));
    process.stdout.write(
      `第 2 轮：submission.resubmit → round=${resubmitInfo.roundNo}`
      + ` head=${String(resubmitInfo.headSha).slice(0, 10)}\n`);
    await openSubmission(page, kernel.url, submissionId);
    await sleep(1400);

    // =====================================================================
    // U05-S06 / S18：第 2 轮增量 ≠ 全量
    // =====================================================================
    const r2 = await page.evaluate(() => ({
      roundNo: document.getElementById("sub-round").textContent,
      rounds: document.querySelectorAll("#sub-rounds .rv-round").length,
      count: document.getElementById("sub-thread-count").textContent,
      delta: document.getElementById("sub-diff").textContent,
      deltaTitle: document.getElementById("sub-diff-title").textContent,
      note: document.getElementById("sub-diff-note").textContent,
      anchorTitle: document.querySelector("#sub-rounds .rv-anchor")?.title || "",
    }));
    await page.evaluate(() => document.querySelector('[data-diff-mode="full"]').click());
    await sleep(800);
    const r2full = await page.evaluate(() => ({
      text: document.getElementById("sub-diff").textContent,
      title: document.getElementById("sub-diff-title").textContent,
    }));
    check("U05-S06 第 2 轮的增量与全量是**两份不同的补丁**（Q7 的实质）",
      r2.roundNo === "2" && r2.delta !== r2full.text
      && r2full.text.includes("feature.txt") && !r2.delta.includes("feature.txt"),
      { deltaHasFeature: r2.delta.includes("feature.txt"),
        fullHasFeature: r2full.text.includes("feature.txt"),
        deltaTitle: r2.deltaTitle, fullTitle: r2full.title });
    check("U05-S18 第 2 轮的增量只含这一轮的文件（相对上次评审的 head）",
      r2.delta.includes("round-") && r2.rounds === 2, { delta: r2.delta.slice(0, 160) });
    check("U05-S18 第 1 轮评论的锚点仍指向那一轮记录的 sha（force-push 不会悄悄改锚）",
      r2.anchorTitle.includes("第 1 轮"), r2.anchorTitle);
    await snap("04-round2-delta", shots);

    // =====================================================================
    // U05-S14（未 accepted）：集成禁用且带原因
    // =====================================================================
    const gating = await page.evaluate(() => ({
      disabled: document.getElementById("sub-integrate").disabled,
      title: document.getElementById("sub-integrate").title,
      reason: document.getElementById("sub-decide-reason").textContent,
      reasonShown: !document.getElementById("sub-decide-reason").hidden,
    }));
    check("U05-S14 未 accepted 时「集成到 main」禁用，且同屏写出原因（不是静默置灰）",
      gating.disabled === true && gating.title.includes("accepted"), gating);

    // =====================================================================
    // U05-S12：通过 → 集成 → merged + 真 sha
    // =====================================================================
    await page.evaluate(() => document.getElementById("sub-accept").click());
    await sleep(1500);
    const accepted = await subState(page);
    check("U05-S12 通过评审：状态 accepted，集成按钮可点",
      accepted.label === "可集成"
      && (await page.evaluate(() => document.getElementById("sub-integrate").disabled)) === false,
      accepted);
    let gitMainBefore = await git(repoPath, ["rev-parse", "refs/heads/main"]);
    await page.evaluate(() => document.getElementById("sub-integrate").click());
    await sleep(2000);
    const merged = await page.evaluate(() => ({
      label: document.getElementById("sub-state").textContent,
      next: document.getElementById("sub-policy-next").textContent,
      outcome: document.getElementById("sub-refusal").textContent.replace(/\s+/g, " ").trim(),
      outcomeShown: !document.getElementById("sub-refusal").hidden,
      base: document.getElementById("sub-check-base").textContent,
      disabled: document.getElementById("sub-integrate").disabled,
      title: document.getElementById("sub-integrate").title,
    }));
    const gitMainAfter = await git(repoPath, ["rev-parse", "refs/heads/main"]);
    check("U05-S12 集成成功：页面显示 merged 与集成 sha，git 的 main 真的动了",
      merged.label === "已集成" && gitMainAfter !== gitMainBefore
      && merged.outcome.includes(gitMainAfter.slice(0, 7))
      && merged.outcomeShown === true, {
        label: merged.label, outcome: merged.outcome, mainAfter: gitMainAfter,
      });
    check("U05-S12 / B8 集成后按钮禁用且写明「已集成」（没有第二次可点的集成）",
      merged.disabled === true && merged.title.includes("已集成"), merged.title);
    await snap("05-merged", shots);

    // 刷新后仍是同一单、同一状态（页面不靠内存）
    await openSubmission(page, kernel.url, submissionId);
    await sleep(1200);
    const afterReload = await subState(page);
    check("U05 刷新后同 id 打开仍是 merged（服务端状态，不是本地记忆）",
      afterReload.label === "已集成" && afterReload.thread.includes("2 轮"), afterReload);

    // =====================================================================
    // 四种真实拒绝：每个场景一个 Bot（同一 Bot 第二次提交会 BUSY）
    // =====================================================================
    async function refusalScenario(key, extraFiles = [], prepare = null) {
      const scenario = await submitAs(frames, repoId, bots[key], {
        files: [["scenario-" + key + ".txt", key + "\n"], ...extraFiles],
        title: "scenario " + key,
      });
      await acceptAs(frames, scenario.submissionId, "human:seed");
      if (prepare) await prepare(scenario);
      await openSubmission(page, kernel.url, scenario.submissionId);
      await sleep(1200);
      if (key === "second") {
        // U05-S19：0 条评论的新提交 → `还没有评论` + 决策按钮仍在（空态不是坏页）。
        const emptyThread = await page.evaluate(() => ({
          empty: document.querySelector("#sub-rounds .rv-empty")?.textContent || "",
          decisions: document.querySelectorAll("#pg-submission .decide .btn").length,
          state: document.getElementById("pg-submission").dataset.state,
        }));
        check("U05-S19 0 条评论：`还没有评论` 与决策按钮都在（空态不是坏页）",
          emptyThread.state === "ready" && emptyThread.empty === "还没有评论"
            && emptyThread.decisions >= 3, emptyThread);
      }
      const before = await page.evaluate(() => ({
        disabled: document.getElementById("sub-integrate").disabled,
        title: document.getElementById("sub-integrate").title,
        protectedText: document.getElementById("sub-policy-protected").textContent,
      }));
      await page.evaluate(() => document.getElementById("sub-integrate").click());
      await sleep(2000);
      const after = await page.evaluate(() => ({
        shown: !document.getElementById("sub-refusal").hidden,
        text: document.getElementById("sub-refusal").textContent.replace(/\s+/g, " ").trim(),
        cls: document.getElementById("sub-refusal").className,
        label: document.getElementById("sub-state").textContent,
        blockers: Array.from(document.querySelectorAll("#sub-refusal li code"))
          .map((n) => n.textContent),
        next: document.querySelector("#sub-refusal .next")?.textContent || "",
      }));
      return { scenario, before, after };
    }

    // (1) MAIN_MOVED：main 被改写（记录的 base 不再是 main 的祖先）
    const mainMoved = await refusalScenario("second", [], async () => {
      await git(repoPath, ["commit", "-q", "--allow-empty", "-m", "advance main"]);
      // 改写 main 的顶端：submission 记录的 base 不再被包含 → base_contained 失败
      await git(repoPath, ["reset", "-q", "--hard", "HEAD~1"]);
      await git(repoPath, ["commit", "-q", "--amend", "-m", "rewritten main"]);
    });
    check("U05-S12 拒绝 MAIN_MOVED：渲染 blocker 码 + kernel detail + 下一步，而不是通用错误",
      mainMoved.after.shown && mainMoved.after.blockers.includes("MAIN_MOVED")
      && mainMoved.after.text.includes("下一步")
      && mainMoved.after.next.includes("rebase")
      && mainMoved.after.label !== "已集成", mainMoved.after);
    await snap("06-refusal-main-moved", shots);

    // (2) NOT_FAST_FORWARD：main 正常前进（base 还在，但 ff 不再可能）
    const notFf = await refusalScenario("third", [], async () => {
      await git(repoPath, ["commit", "-q", "--allow-empty", "-m", "advance main again"]);
    });
    check("U05-S12 拒绝 NOT_FAST_FORWARD：blocker 与 rebase 下一步都在页面上",
      notFf.after.shown && notFf.after.blockers.includes("NOT_FAST_FORWARD")
      && notFf.after.next.includes("rebase"), notFf.after);

    // (3) PROTECTED_PATH_TOUCHED：受保护路径 + human_review
    // 受保护路径必须在**提交那一刻**就在 base..head 里，所以它跟随 create 一起提交。
    const protectedCase = await refusalScenario("fourth", [
      [".github/workflows/ci.yml", "name: ci\non: push\n"],
    ], async (scenario) => {
      const patch = await frames.ok("submission.diff", { submissionId: scenario.submissionId });
      if (!String(patch.patch).includes(".github/workflows")) {
        throw new Error("受保护路径没有进补丁");
      }
    });
    check("U05-S17 受保护路径：策略行写出命中的路径（不是「无」）",
      protectedCase.before.protectedText.includes(".github/workflows"),
      protectedCase.before.protectedText);
    check("U05-S17 拒绝 PROTECTED_PATH_TOUCHED：命中路径 + human_review 下一步",
      protectedCase.after.shown && protectedCase.after.blockers.includes("PROTECTED_PATH_TOUCHED")
      && protectedCase.after.text.includes(".github/workflows")
      && protectedCase.after.next.includes("人工评审"), protectedCase.after);
    await snap("07-refusal-protected", shots);

    // (4) REVIEWER_IS_WORKER：作者自己批了自己的提交（Bot 的自审帧）
    const reviewerIsWorker = await (async () => {
      const scenario = await submitAs(frames, repoId, bots.fifth, {
        files: [["scenario-fifth.txt", "fifth\n"]], title: "self review",
      });
      await acceptAs(frames, scenario.submissionId, bots.fifth);   // 自审：decidedBy 是作者 Bot
      await openSubmission(page, kernel.url, scenario.submissionId);
      await sleep(1200);
      await page.evaluate(() => document.getElementById("sub-integrate").click());
      await sleep(2000);
      return page.evaluate(() => ({
        shown: !document.getElementById("sub-refusal").hidden,
        blockers: Array.from(document.querySelectorAll("#sub-refusal li code"))
          .map((n) => n.textContent),
        next: document.querySelector("#sub-refusal .next")?.textContent || "",
        text: document.getElementById("sub-refusal").textContent.replace(/\s+/g, " ").trim(),
      }));
    })();
    check("U05-S12 拒绝 REVIEWER_IS_WORKER：自审被拦下，下一步是人工评审",
      reviewerIsWorker.shown && reviewerIsWorker.blockers.includes("REVIEWER_IS_WORKER")
      && reviewerIsWorker.next.includes("人工评审"), reviewerIsWorker);

    // =====================================================================
    // U05-S15 / S16：检查卡与审计卡
    // =====================================================================
    await openSubmission(page, kernel.url, submissionId);
    await sleep(1500);
    const cards = await page.evaluate(() => {
      const rows = Array.from(document.querySelectorAll("#pg-submission .check-row"))
        .map((r) => ({ text: r.textContent.replace(/\s+/g, " ").trim(),
          value: r.querySelector(".ok, .no")?.textContent }));
      const audit = Array.from(document.querySelectorAll("#sub-audit .audit-row"))
        .map((r) => r.textContent.replace(/\s+/g, " ").trim());
      return {
        rows,
        ci: document.getElementById("sub-check-ci").textContent,
        ciTitle: document.getElementById("sub-check-ci").title,
        protected: document.getElementById("sub-check-protected").textContent,
        worktree: document.getElementById("sub-check-worktree").textContent,
        base: document.getElementById("sub-check-base").textContent,
        audit,
        auditSentence: document.querySelector("#pg-submission .audit-sentence")
          .textContent.replace(/\s+/g, " ").trim(),
      };
    });
    check("U05-S15 检查卡四行：CI 诚实写「—」（无 CI 帧）、受保护路径/工作区/基线是真值",
      cards.rows.length === 4 && cards.ci === "—" && cards.ciTitle.includes("没有 CI 状态帧")
      && cards.protected === "无" && cards.base.includes("@")
      && cards.worktree.length > 0, cards.rows);
    check("U05-S16 审计卡：原型句子 + 提交方 Bot 的真实 audit.list 行",
      cards.auditSentence.includes("audit.list") && cards.audit.length >= 1,
      { sentence: cards.auditSentence, rows: cards.audit });

    // =====================================================================
    // B2 · 轮次上限（V04 service 把循环跑满 10 轮）
    // =====================================================================
    const capped = await submitAs(frames, repoId, bots.seventh, {
      files: [["cap.txt", "cap\n"]], title: "cap scenario",
    });
    // 先进入 changes_requested，交给 seed 的 cap 循环
    await frames.ok("review.decide", {
      submissionId: capped.submissionId, decision: "changes_requested",
      decidedBy: "human:seed", body: "再看一轮",
    });
    // 上限场景要真的走完 10 轮（每轮：写文件 → commit → resubmit → 算一次 diff），
    // 2 核 runner 上比 12 核慢得多，240s 会在 CI 上被 execFile 杀掉并报成
    // "Command failed"（看不出是超时）。给足时间，并把 stderr 带进错误信息，
    // 这样下次真失败时一眼能看出是超时还是 seed 自己报错。
    const capOut = await python(stateHome, ["cap", stateHome, capped.submissionId], 900000)
      .catch((err) => {
        const detail = String((err && (err.stderr || err.message)) || err).trim().slice(0, 600);
        throw new Error(`u05_seed cap 失败（10 轮上限场景）：${detail}`);
      });
    const capInfo = JSON.parse(capOut.stdout.trim().replace(/^capped\s+/, ""));
    await openSubmission(page, kernel.url, capped.submissionId);
    await sleep(1200);
    const capView = await page.evaluate(() => ({
      count: document.getElementById("sub-thread-count").textContent,
      rounds: document.querySelectorAll("#sub-rounds .rv-round").length,
      cap: Array.from(document.querySelectorAll("#sub-rounds .rv-empty"))
        .map((n) => n.textContent).find((t) => t.includes("10 轮")) || "",
      label: document.getElementById("sub-state").textContent,
      next: document.getElementById("sub-policy-next").textContent,
      integrate: document.getElementById("sub-integrate").disabled,
    }));
    check("B2 第 10 轮上限：10 轮都在，ROUNDS_EXCEEDED 与「已拒绝」如实显示",
      capInfo.rounds === 10 && capView.rounds === 10 && capView.cap.includes("ROUNDS_EXCEEDED")
      && capView.label === "已拒绝" && capView.integrate === true, {
        rounds: capView.rounds, label: capView.label, cap: capView.cap,
      });

    // =====================================================================
    // B9 / B10 · 巨大差异与二进制文件
    // =====================================================================
    const hugeLines = Array.from({ length: 3000 }, (_, i) => "line " + i).join("\n") + "\n";
    const huge = await submitAs(frames, repoId, bots.sixth, {
      files: [["zhuge.txt", hugeLines], ["logo.png", Buffer.from(
        "89504e470d0a1a0a0000000d49484452000000010000000108060000001f15c489"
        + "0000000d49444154789c6360000002000001e221bc330000000049454e44ae426082",
        "hex")]],
      title: "huge and binary",
    });
    await openSubmission(page, kernel.url, huge.submissionId);
    await sleep(1500);
    const hugeView = await page.evaluate(() => ({
      lines: document.querySelectorAll("#sub-diff .l").length,
      more: Array.from(document.querySelectorAll("#sub-diff .l.more"))
        .map((n) => n.textContent).join(" "),
      binary: Array.from(document.querySelectorAll("#sub-diff .l.meta.bin"))
        .map((n) => n.textContent.toLowerCase()).join(" "),
      note: document.getElementById("sub-diff-note").textContent,
    }));
    check("B9 巨大补丁：渲染有上限并明确标出截断（不把整页拖死）",
      hugeView.lines <= 420 && hugeView.more.includes("已截断"), {
        lines: hugeView.lines, more: hugeView.more,
      });
    check("B10 二进制文件：`Binary files … differ` 作为 meta 行渲染，没有乱码",
      hugeView.binary.includes("binary files"), hugeView.binary);
    await snap("08-huge-diff", shots);
    // 没有评论的新提交：「要求修改」必须被页面拦住并写出原因（S13 的负向面）
    await page.evaluate(() => {
      document.getElementById("sub-decide-note").value = "";
      document.getElementById("sub-changes").click();
    });
    await sleep(900);
    const reasonGate = await page.evaluate(() => ({
      label: document.getElementById("sub-state").textContent,
      reason: document.getElementById("sub-decide-reason").textContent,
      shown: !document.getElementById("sub-decide-reason").hidden,
    }));
    check("U05-S13 「要求修改」在既无评论又无说明时被拦住，并同屏说明为什么",
      reasonGate.label === "待审" && reasonGate.shown
      && reasonGate.reason.includes("说明"), reasonGate);

    // =====================================================================
    // B11 · 差异不可读（分支删掉 + 对象被回收）
    // =====================================================================
    const gone = await submitAs(frames, repoId, bots.eighth, {
      files: [["gone.txt", "gone\n"]], title: "gone branch",
    });
    await git(repoPath, ["worktree", "remove", "--force", gone.checkout]);
    await git(repoPath, ["branch", "-D", gone.workstream.branch]);
    await git(repoPath, ["reflog", "expire", "--expire=now", "--all"]);
    await git(repoPath, ["gc", "--prune=now", "--quiet"]);
    await openSubmission(page, kernel.url, gone.submissionId);
    await sleep(1500);
    const goneView = await page.evaluate(() => ({
      state: document.getElementById("pg-submission").dataset.state,
      diff: document.getElementById("sub-diff").textContent,
      title: document.getElementById("sub-title").textContent,
    }));
    check("B11 差异不可读：页面用 kernel 的 reason 说明，而不是空白/崩溃",
      goneView.state === "ready" && /差异读不到|读取差异失败/.test(goneView.diff),
      goneView.diff.slice(0, 200));

    // =====================================================================
    // B1 · 空态：没有提交的仓库
    // =====================================================================
    await page.goto(kernel.url + "/?submission=sub_does_not_exist", {
      waitUntil: "domcontentloaded",
    });
    await waitConnected(page);
    await pickRepo(page, "proj");
    await sleep(1200);
    const notFound = await page.evaluate(() => ({
      state: document.getElementById("pg-submission").dataset.state,
      error: document.getElementById("sub-error").textContent,
    }));
    check("B1 未知提交：错误块说明读不到（不是一张空白提交页）",
      notFound.state === "idle" && notFound.error.includes("读取失败"), notFound);

    // =====================================================================
    // B7 · 断连：横幅 + 保留最后一次渲染 + 重连后重读
    // =====================================================================
    await openSubmission(page, kernel.url, submissionId);
    await sleep(1000);
    const beforeDisconnect = await page.evaluate(() => ({
      text: document.getElementById("pg-submission").textContent.length,
    }));
    await stopProcess(kernel.proc);
    await page.waitForFunction(
      () => document.getElementById("repo-offline")?.hidden === false, { timeout: 15000 });
    const offline = await page.evaluate(() => ({
      banner: !document.getElementById("repo-offline").hidden,
      status: document.getElementById("status")?.dataset.state,
      text: document.getElementById("pg-submission").textContent.length,
    }));
    check("B7 断连：横幅出现、最后一次渲染保留（不白屏）",
      offline.banner === true && offline.text >= beforeDisconnect.text, offline);
    await snap("09-disconnected", shots);
    // 同端口重启：页面点「重连」能拿到新 ticket 并重读提交页
    kernel = await startKernel(stateHome, port, provider.port);
    await page.evaluate(() => document.getElementById("repo-offline-retry").click());
    await page.waitForFunction(
      () => document.getElementById("status")?.dataset.state === "connected", { timeout: 30000 });
    await sleep(1500);
    const reconnected = await page.evaluate(() => ({
      state: document.getElementById("pg-submission").dataset.state,
      label: document.getElementById("sub-state").textContent,
      banner: document.getElementById("repo-offline").hidden,
    }));
    check("B7 重连后重读提交页（merged 还在，横幅收起）",
      reconnected.state === "ready" && reconnected.label === "已集成"
      && reconnected.banner === true, reconnected);

    // =====================================================================
    // U05-S20 · from-chat：真审批卡 →「查看提交」→ 这一单
    //
    // 为什么在这里：上面所有提交场景都跑完了（多数已经被 accepted/merged），maintainer 这一单
    // 是**新**的、还活着；它先建好，于是 maintainer 的 run 停在审批门时，「这个 Bot 的活跃
    // 工作流上已有活跃提交」是**真的**——卡片上的 id 来自载荷，不是脚本硬塞的。
    // =====================================================================
    frames = await Frames.connect(kernel.url);   // B7 重启过内核，旧连接已断
    const chatSub = await submitAs(frames, repoId, bots.maintainer, {
      files: [["chat-entry.txt", "chat entry\n"]], title: "chat entry",
    });
    await page.goto(kernel.url, { waitUntil: "domcontentloaded" });
    await waitConnected(page);
    check("U05-S20 from-chat 前置：左栏能选中 maintainer 的 Bot 线程（与用户同一条入口）",
      await pickRail(page, "bot", "maintainer"), "rail");
    await sleep(700);
    await typeAndSend(page, "rkc-input", "请用工具写个文件");
    await page.waitForFunction(
      () => document.querySelectorAll("#bot-thread .rkb-approval").length > 0, { timeout: 30000 });
    const card0 = await page.evaluate(() => {
      const card = document.querySelector("#bot-thread .rkb-approval");
      const nav = card.querySelector("[data-approval-nav]");
      const note = card.querySelector("[data-approval-scope]");
      return {
        navText: nav ? nav.textContent : "",
        navKind: nav ? nav.dataset.approvalNav : "",
        navSubmission: nav ? (nav.dataset.submissionId || "") : "",
        navRepo: nav ? (nav.dataset.repoId || "") : "",
        note: note ? note.textContent : "",
        buttons: Array.from(card.querySelectorAll(".rkb-pillbtn")).map((b) => b.textContent),
        hasSpacer: Boolean(card.querySelector(".spacer")),
      };
    });
    check("U05-S20 from-chat：审批卡带「查看提交」，id 来自载荷且是这一单",
      card0.navText === "查看提交" && card0.navKind === "submission"
      && card0.navSubmission === chatSub.submissionId
      && card0.note.includes("这是工具调用的审批")
      && card0.note.includes(chatSub.submissionId.replace(/^sub_/i, "").slice(0, 6))
      && card0.buttons[0] === "查看提交",
      card0);
    await snap("10-from-chat-card", shots);
    // 允许：标签变「已允许」，三颗决策按钮收走；**入口留下**（用户刚批完，正要去看这一单）。
    await page.evaluate(() => {
      const allow = Array.from(document.querySelectorAll("#bot-thread .rkb-approval .rkb-pillbtn"))
        .find((b) => b.textContent === "允许");
      allow.click();
    });
    await page.waitForFunction(() => {
      const card = document.querySelector("#bot-thread .rkb-approval");
      return card && card.classList.contains("settled");
    }, { timeout: 15000 });
    const settled = await page.evaluate(() => {
      const card = document.querySelector("#bot-thread .rkb-approval");
      const nav = card.querySelector("[data-approval-nav]");
      const decide = Array.from(card.querySelectorAll(".rkb-pillbtn"))
        .filter((b) => !b.dataset.approvalNav);
      return {
        tag: (card.querySelector(".rkb-tag") || {}).textContent,
        navText: nav ? nav.textContent : "",
        decides: decide.map((b) => b.textContent),
        note: (card.querySelector("[data-approval-scope]") || {}).textContent || "",
      };
    });
    check("U05-S20 from-chat：允许后标签变「已允许」，决策按钮收走而入口与说明留下",
      settled.tag === "已允许" && settled.navText === "查看提交"
      && settled.decides.length === 0 && settled.note.includes("评审结论在提交页"), settled);
    // 点入口 → 提交页，落在**这一单**上；卡片说「已允许」，提交页仍说它自己的真话（待审）。
    await page.evaluate(() => {
      document.querySelector("#bot-thread .rkb-approval [data-approval-nav]").click();
    });
    await page.waitForFunction(
      () => document.getElementById("view-repo")?.dataset.tab === "submission",
      { timeout: 20000 });
    await waitPage(page, "submission", ["ready", "error"]);
    const landed = await page.evaluate(() => ({
      tab: document.getElementById("view-repo")?.dataset.tab,
      id: document.getElementById("sub-no")?.title || "",
      short: document.getElementById("sub-no")?.textContent || "",
      state: document.getElementById("sub-state")?.textContent || "",
      cardTag: (document.querySelector("#bot-thread .rkb-approval .rkb-tag") || {}).textContent,
    }));
    check("U05-S20 from-chat：「查看提交」落在**这一单**上（卡片 id = 页面 id = 不是相邻一单）",
      landed.tab === "submission" && landed.id === chatSub.submissionId
      && landed.short === "#" + chatSub.submissionId.replace(/^sub_/i, "").slice(0, 6),
      landed);
    check("U05-S20 from-chat：两个决定不互相冒充——卡片「已允许」是工具审批，提交页仍报真实评审状态",
      landed.cardTag === "已允许" && landed.state === "待审", landed);
    await snap("11-from-chat-submission", shots);

    // 第二种状态：仓库在、但这次 run 没有活跃提交 →「查看提交列表」，**没有**提交链接。
    // `second` 的场景在 A1 被 accepted（不在 open|in_review|changes_requested 里），所以
    // lookup 答 null——这条载荷下卡片不得画一个 `submission:` 入口。
    await pickRail(page, "bot", "second");
    await sleep(700);
    await typeAndSend(page, "rkc-input", "请用工具写个文件");
    await page.waitForFunction(
      () => document.querySelectorAll("#bot-thread .rkb-approval").length > 0, { timeout: 30000 });
    const repoOnly = await page.evaluate(() => {
      const card = document.querySelector("#bot-thread .rkb-approval");
      const nav = card.querySelector("[data-approval-nav]");
      return {
        cards: document.querySelectorAll("#bot-thread .rkb-approval").length,
        navText: nav ? nav.textContent : "",
        navKind: nav ? nav.dataset.approvalNav : "",
        submissionLinks: card.querySelectorAll("[data-submission-id]").length,
        note: (card.querySelector("[data-approval-scope]") || {}).textContent || "",
      };
    });
    check("U05-S20 from-chat：submissionId 为 null 时**没有**提交链接，只有仓库级入口（不是死按钮）",
      repoOnly.cards === 1 && repoOnly.navText === "查看提交列表"
      && repoOnly.navKind === "repo" && repoOnly.submissionLinks === 0
      && repoOnly.note.includes("Pull requests"), repoOnly);
    await page.evaluate(() => {
      document.querySelector("#bot-thread .rkb-approval [data-approval-nav]").click();
    });
    await page.waitForFunction(
      () => document.getElementById("view-repo")?.dataset.tab === "pulls", { timeout: 20000 });
    const repoLanding = await page.evaluate(() => ({
      tab: document.getElementById("view-repo")?.dataset.tab,
      activeTab: (document.querySelector("#repo-tabs .repo-tab.on") || {}).dataset?.tab || "",
      submissionState: document.getElementById("pg-submission")?.dataset.state || "",
    }));
    check("U05-S20 from-chat：仓库级入口进 Pull requests 列表（提交行的列表），不是提交页",
      repoLanding.tab === "pulls" && repoLanding.activeTab === "pulls", repoLanding);

    // =====================================================================
    // 收尾：无未捕获异常
    // =====================================================================
    check("页面运行期间没有未捕获异常", consoleErrors.length === 0,
      consoleErrors.slice(0, 3));

    // 截图归档（docs/design/shots/u05/）：证据跟着 PR 走，不进临时目录。
    for (const name of await readdir(shots)) {
      if (!name.endsWith(".png")) continue;
      await cp(join(shots, name), join(SHOTS, name));
    }
    process.stdout.write(`\n结果：${checks - failures}/${checks} 项通过\n`);
    if (failures > 0) {
      process.stdout.write(`截图在 ${shots}\n`);
      process.exitCode = 1;
    } else {
      process.stdout.write(`截图在 ${shots}（并归档到 docs/design/shots/u05/）\n`);
    }
  } finally {
    await strip();
  }
}

main().catch(async (err) => {
  process.stdout.write(`验收脚本自身失败：${String((err && err.stack) || err)}\n`);
  process.exitCode = 1;
});
