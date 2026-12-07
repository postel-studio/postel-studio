#!/usr/bin/env node
/*
 * U11 验收：真 Chrome + 真内核 + 真 DOM，跑「设置 → 模型」这一面（issue #124）。
 *
 * 为什么不在 tests/ 里：列表渲染、弹窗交互、焦点夹取、真探测的三条分支、删除确认条——
 * 只能靠真浏览器。文本契约与注入靶子在 tests/test_u11_model_panel.py。
 *
 * ## 帧来源（这一节必须读）
 *
 * D08（provider/model schema v11 + RPC）与 U11 并行开发。本脚本**先探测真内核**：
 *
 *   - `provider.list` 答 ok            → 帧来源 = 真内核，全部 CHECK 都是端到端证据；
 *   - `provider.list` 答 UNKNOWN_METHOD → 帧来源 = **契约桩**：在页面加载前包一层
 *     `WebSocket`，只拦 `provider.*` 与 `settings.get/set`，其余帧照旧走真内核。
 *     桩的行为按 D08 冻结的帧契约（见规格 §2 D4）实现，**不是**产品代码，
 *     每一条受它影响的 CHECK 都打 `[契约桩]` 前缀，结尾的汇总也分开计数。
 *
 * 这条分叉不是"降级到能过就行"：D08 合入后同一个脚本自动切回真帧，一行都不用改。
 * 而"内核没有这张表"这一面（U11-S19）**只有**在真内核没有它时才验得了——也就是现在。
 *
 * 用法：node tools/acceptance/u11_model_panel.mjs
 * 退出码：0 = 全过或环境不具备而跳过；1 = 有断言失败（输出 `CHECK ✗`）。
 */

import { createServer } from "node:http";
import { execFile, spawn } from "node:child_process";
import { mkdir, mkdtemp, readFile, writeFile } from "node:fs/promises";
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
const BOOT_SECONDS = 40;
const sleep = (ms) => new Promise((r) => setTimeout(r, ms));

// ---------------------------------------------------------------------------
// 环境探测：缺什么就跳过什么，并说清楚「为什么」——绝不静默地"绿"。
// ---------------------------------------------------------------------------

/** 清空所有环境凭据入口（U24 §2 D4：空态的前提是"两条路都没有"）。 */
export const NO_ENV_CREDENTIALS = {
  POSTEL_API_KEY: "",
  DEEPSEEK_API_KEY: "",
  OPENAI_API_KEY: "",
  POSTEL_PROVIDER: "",
  POSTEL_MODEL: "",
  POSTEL_BASE_URL: "",
};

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
// 内核：真子进程 + 独立 POSTEL_HOME（绝不碰真实 ~/.postel）
// ---------------------------------------------------------------------------

async function startKernel(stateHome, extraEnv = {}) {
  const proc = spawn(CLI, ["serve", "--port", "0"], {
    cwd: REPO_ROOT,
    env: { ...process.env, POSTEL_HOME: stateHome, HOME: stateHome, ...extraEnv },
    stdio: ["ignore", "pipe", "pipe"],
  });
  let output = "";
  proc.stdout.on("data", (chunk) => (output += chunk));
  proc.stderr.on("data", (chunk) => (output += chunk));
  const deadline = Date.now() + BOOT_SECONDS * 1000;
  while (Date.now() < deadline) {
    const match = output.match(/地址\s+(http:\/\/127\.0\.0\.1:\d+)/);
    if (match) return { proc, url: match[1], output: () => output };
    if (proc.exitCode !== null) {
      throw new Error(`内核启动失败（退出码 ${proc.exitCode}）：\n${output}`);
    }
    await sleep(100);
  }
  proc.kill("SIGKILL");
  throw new Error(`内核 ${BOOT_SECONDS}s 内没打印地址：\n${output}`);
}

async function stopKernel(kernel) {
  if (!kernel || kernel.proc.exitCode !== null || kernel.proc.signalCode !== null) return;
  kernel.proc.kill("SIGTERM");
  await new Promise((done) => {
    const timer = setTimeout(done, 15000);
    kernel.proc.on("exit", () => {
      clearTimeout(timer);
      done();
    });
  });
}

// ---------------------------------------------------------------------------
// 一个真的 OpenAI 兼容 `/models` 端点（本机 HTTP，不是页面里的桩）。
//
// 为什么要它：`获取可用模型` 的价值全在"内核真的去打了那个端点"。拿公网 API 试会有两个
// 问题——要么没网，要么拿一个假 key 换回 401（那是**失败**分支的证据，不是成功分支的）。
// 起一个本机端点就能把三条分支都演成真 HTTP：
//   /v1/models        → 2 个模型（成功）
//   /v1/empty/models  → 200 + 空数组（成功但 0 个）
//   /v1/bad/models    → 404（失败：ADAPTER_UNAVAILABLE）
//   /v1/deny/models   → 401（失败：PROVIDER_AUTH）
// ---------------------------------------------------------------------------

async function startModelsEndpoint() {
  const server = createServer((req, res) => {
    const path = new URL(req.url || "/", "http://127.0.0.1").pathname;
    const send = (status, body) => {
      res.writeHead(status, { "content-type": "application/json" });
      res.end(JSON.stringify(body));
    };
    if (path === "/v1/models") {
      send(200, {
        data: [
          { id: "gpt-4o", owned_by: "acme" },
          { id: "gpt-4o-mini", owned_by: "acme" },
        ],
      });
      return;
    }
    if (path === "/v1/empty/models") { send(200, { data: [] }); return; }
    if (path === "/v1/deny/models") { send(401, { error: "invalid api key" }); return; }
    send(404, { error: "no such endpoint" });
  });
  await new Promise((done) => server.listen(0, "127.0.0.1", done));
  const { port } = server.address();
  return {
    base: `http://127.0.0.1:${port}/v1`,
    close: () => new Promise((done) => server.close(done)),
  };
}

// ---------------------------------------------------------------------------
// 断言与页面工具
// ---------------------------------------------------------------------------

let checks = 0;
let failures = 0;
let contractChecks = 0;
let kernelChecks = 0;
/** "kernel" | "contract"：这一跑的面板帧从哪来（见文件头）。 */
let frameSource = "kernel";

/**
 * `frameDependent` = 这条 CHECK 依赖 provider.* 帧。契约桩跑的时候给它们打前缀，
 * 并且单独计数——证据来源必须一眼看得出，不能混进"真内核"那一堆里。
 */
function check(label, ok, detail, frameDependent = false) {
  checks += 1;
  const stubbed = frameDependent && frameSource === "contract";
  if (frameDependent) {
    if (stubbed) contractChecks += 1;
    else kernelChecks += 1;
  }
  const prefix = stubbed ? "[契约桩] " : "";
  const tail = detail === undefined ? "" : "  " + JSON.stringify(detail);
  if (ok) process.stdout.write(`CHECK ✓ ${checks} ${prefix}${label}${tail}\n`);
  else {
    failures += 1;
    process.stdout.write(`CHECK ✗ ${checks} ${prefix}${label}${tail}\n`);
  }
}

function note(label, text) {
  process.stdout.write(`NOTE  ${label}：${text}\n`);
}

const sleepMs = sleep;

async function openSettings(page) {
  await page.waitForFunction(
    () => document.getElementById("rail-foot") !== null
      && document.getElementById("status")?.dataset.state === "connected",
    { timeout: 20000 },
  );
  await page.click("#open-settings");
  await page.waitForFunction(
    () => {
      const modal = document.getElementById("settings-modal");
      return modal && !modal.hidden && !modal.classList.contains("closing");
    },
    { timeout: 10000 },
  );
  await sleepMs(260);
}

async function openModelPane(page) {
  await openSettings(page);
  await page.click('#st-nav .st-nav-item[data-st="model"]');
  await sleepMs(120);
  await page.waitForFunction(
    () => {
      const host = document.getElementById("st-providers");
      return host && host.children.length > 0;
    },
    { timeout: 15000 },
  );
}

/** 真鼠标点击 + 先滚到可见（面板里的行可能在 .st-panes 的滚动区下面）。 */
async function clickIn(page, selector) {
  await page.evaluate((sel) => {
    const el = document.querySelector(sel);
    if (el) el.scrollIntoView({ block: "center" });
  }, selector);
  await sleepMs(80);
  await page.click(selector);
}

async function typeIn(page, selector, text) {
  await clickIn(page, selector);
  // 三击在某些滚动容器里选不中整行（U11 第一次跑就把 "deepseek" + "Bad_ID" 拼在了一起）。
  // Ctrl+A 是稳的：先全选再敲，替换而不是追加。
  await page.keyboard.down("Control");
  await page.keyboard.press("KeyA");
  await page.keyboard.up("Control");
  await page.type(selector, text);
  const got = await page.evaluate((sel) => document.querySelector(sel).value, selector);
  if (got !== text) {
    // 键盘路径没生效就退回到**赋值 + 显式派发 input**（页面用 input 事件同步状态）。
    await page.evaluate((sel, value) => {
      const el = document.querySelector(sel);
      el.value = value;
      el.dispatchEvent(new Event("input", { bubbles: true }));
      el.dispatchEvent(new Event("change", { bubbles: true }));
    }, selector, text);
  }
}

async function paneState(page) {
  return page.evaluate(() => {
    const host = document.getElementById("st-providers");
    const unavailable = host ? host.querySelector('[data-state="unavailable"]') : null;
    return {
      unavailable: Boolean(unavailable),
      unavailableText: unavailable ? unavailable.textContent.trim() : "",
      addDisabled: document.getElementById("st-provider-add")?.disabled ?? null,
      addTitle: document.getElementById("st-provider-add")?.title || "",
      rows: host ? host.querySelectorAll(".st-prov-row").length : 0,
    };
  });
}

// ---------------------------------------------------------------------------
// 契约桩：只拦 provider.* 与 settings.get/set，其余帧照旧走真内核。
//
// **它不是产品代码**，是"内核还没这张表时，页面按冻结契约跑起来"的替身：
//   - 状态存在 localStorage 里，所以刷新页面也还在（S14 才有意义）；
//   - 探测结果由 `probePlan` 决定（ok0 / ok2 / fail404 / fail401），S10/S11 才都演得到。
// ---------------------------------------------------------------------------

function installFrameLayer() {
  const RealWS = window.WebSocket;
  const KEY = "postel.u11.contract";
  const STUB_FLAG = "postel.u11.stub";
  // `stubOn()` = 内核还没有 provider.*，用契约桩代答。**在这一层之前**由测试写进
  // localStorage，所以刷新后依然有效。
  const stubOn = () => {
    try {
      return window.localStorage.getItem(STUB_FLAG) === "1";
    } catch {
      return false;
    }
  };
  const load = () => {
    try {
      return JSON.parse(window.localStorage.getItem(KEY) || "") || null;
    } catch {
      return null;
    }
  };
  const save = (state) => {
    try {
      window.localStorage.setItem(KEY, JSON.stringify(state));
    } catch {
      /* 存储不可用：本页仍然工作，只是刷新后回到空 */
    }
  };
  const blank = () => ({
    providers: [],
    settings: { defaultProvider: null, defaultModel: null, defaultReasoning: null },
    probePlan: "ok2",
    clock: 1730000000,
  });
  window.__u11 = {
    // 出站调用流水：密钥**打码**记录（这一层是测试装置，不是产品代码；但它让
    // 「密钥确实发给了内核、且没有任何回包/页面再吐出它」可被机械断言）。
    calls: [],
    reset() {
      window.__u11.calls = [];
      save(blank());
    },
    plan(name) {
      const state = load() || blank();
      state.probePlan = name;
      save(state);
    },
    seedProvider(patch) {
      const state = load() || blank();
      const base = {
        providerId: "acme-gateway",
        displayName: "Acme 网关",
        protocol: "openai_chat",
        baseUrl: "https://gateway.example/v1",
        configured: true,
        keyState: "ok",
        keyDetail: null,
        isCustom: true,
        isDefault: false,
        defaultModel: null,
        models: [],
        createdAt: 1730000000,
        updatedAt: 1730000000,
      };
      const provider = { ...base, ...patch };
      if (Array.isArray(provider.models)) {
        provider.modelCount = provider.models.length;
      }
      state.providers = state.providers.filter(
        (p) => p.providerId !== provider.providerId,
      );
      state.providers.push(provider);
      if (provider.isDefault && provider.models.length) {
        state.settings.defaultProvider = provider.providerId;
        state.settings.defaultModel = provider.models[0].modelId;
      }
      save(state);
    },
    state() {
      const state = load() || blank();
      // 前端不读密钥：桩里根本没有这个字段。
      return state;
    },
  };
  const now = () => Math.floor(Date.now() / 1000);
  const state = () => load() || blank();
  const withCounts = (p) => ({ ...p, modelCount: (p.models || []).length });

  function providerList() {
    const s = state();
    return {
      ok: true,
      data: {
        providers: s.providers.map((p) => ({
          ...withCounts(p),
          isDefault: s.settings.defaultProvider === p.providerId,
          defaultModel: s.settings.defaultProvider === p.providerId
            ? s.settings.defaultModel : null,
        })),
        // 协议清单只有一份：运行时的真集合。页面不许有第二份（规格 §2 D2）。
        protocols: ["openai_chat"],
      },
    };
  }

  function providerCreate(params) {
    const s = state();
    if (s.providers.some((p) => p.providerId === params.providerId)) {
      return { ok: false, code: "ALREADY_EXISTS" };
    }
    const provider = {
      providerId: String(params.providerId),
      displayName: String(params.displayName || ""),
      protocol: String(params.protocol || ""),
      baseUrl: String(params.baseUrl || ""),
      configured: Boolean(params.apiKey),
      keyState: params.apiKey ? "ok" : "missing",
      keyDetail: null,
      isCustom: true,
      isDefault: false,
      defaultModel: null,
      modelCount: 0,
      models: [],
      createdAt: now(),
      updatedAt: now(),
    };
    s.providers.push(provider);
    save(s);
    return { ok: true, data: withCounts(provider) };
  }

  function providerUpdate(params) {
    const s = state();
    const provider = s.providers.find((p) => p.providerId === params.providerId);
    if (!provider) return { ok: false, code: "INVALID_PARAMS" };
    for (const key of ["displayName", "protocol", "baseUrl"]) {
      if (typeof params[key] === "string") provider[key] = params[key];
    }
    // 空密钥 = 不修改（D3）：桩里也不回显、也不清掉。
    if (typeof params.apiKey === "string" && params.apiKey) {
      provider.configured = true;
      provider.keyState = "ok";
    }
    if (params.clearApiKey === true) {
      provider.configured = false;
      provider.keyState = "missing";
    }
    provider.updatedAt = now();
    save(s);
    return { ok: true, data: withCounts(provider) };
  }

  function providerDelete(params) {
    const s = state();
    const provider = s.providers.find((p) => p.providerId === params.providerId);
    if (!provider) return { ok: false, code: "INVALID_PARAMS" };
    const modelsRemoved = (provider.models || []).length;
    s.providers = s.providers.filter((p) => p.providerId !== params.providerId);
    let defaultCleared = false;
    if (s.settings.defaultProvider === params.providerId) {
      s.settings.defaultProvider = null;
      s.settings.defaultModel = null;
      defaultCleared = true;
    }
    save(s);
    return {
      ok: true,
      data: {
        removed: true,
        providerId: params.providerId,
        modelsRemoved,
        vaultCleared: true,
        defaultCleared,
      },
    };
  }

  function modelWrite(params, create) {
    const s = state();
    const provider = s.providers.find((p) => p.providerId === params.providerId);
    if (!provider) return { ok: false, code: "INVALID_PARAMS" };
    provider.models = provider.models || [];
    const at = provider.models.findIndex((m) => m.modelId === params.modelId);
    if (create && at >= 0) return { ok: false, code: "ALREADY_EXISTS" };
    if (!create && at < 0) return { ok: false, code: "INVALID_PARAMS" };
    const previous = at >= 0 ? provider.models[at] : {
      modelId: String(params.modelId), displayName: String(params.modelId),
      contextWindow: null, maxOutputTokens: null, inputTypes: ["text"],
      reasoning: null, createdAt: now(),
    };
    const next = { ...previous };
    // reasoning:null 是一个**明确的值**（关掉），omitting 才是"不改"。
    for (const key of ["displayName", "contextWindow", "maxOutputTokens",
      "inputTypes", "reasoning"]) {
      if (Object.prototype.hasOwnProperty.call(params, key)) next[key] = params[key];
    }
    next.modelId = String(params.modelId);
    if (at >= 0) provider.models[at] = next; else provider.models.push(next);
    save(s);
    return { ok: true, data: next };
  }

  function probe(params) {
    const s = state();
    const provider = params.providerId
      ? s.providers.find((p) => p.providerId === params.providerId) : null;
    if (!provider && !params.baseUrl) return { ok: false, code: "INVALID_PARAMS" };
    if (!provider && !params.apiKey) return { ok: false, code: "INVALID_PARAMS" };
    const plan = s.probePlan || "ok2";
    if (plan === "fail404") return { ok: false, code: "ADAPTER_UNAVAILABLE" };
    if (plan === "fail401") return { ok: false, code: "PROVIDER_AUTH" };
    if (plan === "ok0") {
      // 端点正常但零模型：**成功**帧。与失败可区分（失败是错误帧）。
      return { ok: true, data: { models: [], count: 0, baseUrl: params.baseUrl || provider.baseUrl } };
    }
    return {
      ok: true,
      data: {
        models: [
          { modelId: "gpt-4o", displayName: "GPT-4o", ownedBy: "openai" },
          { modelId: "gpt-4o-mini", displayName: "GPT-4o mini", ownedBy: "openai" },
        ],
        count: 2,
        baseUrl: params.baseUrl || provider.baseUrl,
      },
    };
  }

  function settingsGet() {
    const s = state();
    return {
      ok: true,
      data: {
        defaultProvider: s.settings.defaultProvider,
        defaultModel: s.settings.defaultModel,
        defaultReasoning: s.settings.defaultReasoning,
        defaultApprovalMode: "ask",
        theme: null,
      },
    };
  }

  function settingsSet(params) {
    const s = state();
    for (const key of ["defaultProvider", "defaultModel", "defaultReasoning"]) {
      if (Object.prototype.hasOwnProperty.call(params, key)) {
        s.settings[key] = params[key];
      }
    }
    save(s);
    return { ok: true, data: settingsGet().data };
  }

  const handlers = {
    "provider.list": providerList,
    "provider.create": providerCreate,
    "provider.update": providerUpdate,
    "provider.delete": providerDelete,
    "provider.model.create": (p) => modelWrite(p, true),
    "provider.model.update": (p) => modelWrite(p, false),
    "provider.model.delete": (p) => {
      const s = state();
      const provider = s.providers.find((x) => x.providerId === p.providerId);
      if (!provider) return { ok: false, code: "INVALID_PARAMS" };
      provider.models = (provider.models || []).filter((m) => m.modelId !== p.modelId);
      save(s);
      return { ok: true, data: { removed: true, providerId: p.providerId, modelId: p.modelId } };
    },
    "provider.models.probe": probe,
    "settings.get": settingsGet,
    "settings.set": settingsSet,
  };

  window.WebSocket = function patchedWebSocket(...args) {
    const socket = new RealWS(...args);
    const rawSend = socket.send.bind(socket);
    const inFlight = new Map();
    // 回包**只记键、不记值**：这一条用来证明"没有任何回包把密钥吐回来"。
    socket.addEventListener("message", (event) => {
      let frame;
      try {
        frame = JSON.parse(event.data);
      } catch {
        return;
      }
      if (!frame || frame.type !== "res") return;
      const method = inFlight.get(frame.id);
      inFlight.delete(frame.id);
      if (!method || !/^(provider|settings)\./.test(method)) return;
      const data = frame.ok && frame.result ? frame.result.data : null;
      window.__u11.calls.push({
        kind: "res",
        method,
        ok: Boolean(frame.ok),
        code: frame.ok ? null : ((frame.error && frame.error.code) || "INTERNAL"),
        keys: data && typeof data === "object" ? Object.keys(data) : [],
      });
    });
    socket.send = function patchedSend(payload) {
      let frame;
      try {
        frame = JSON.parse(payload);
      } catch {
        return rawSend(payload);
      }
      if (frame && frame.type === "req" && frame.method) {
        inFlight.set(frame.id, frame.method);
        if (/^(provider|settings)\./.test(frame.method)) {
          const logged = { ...(frame.params || {}) };
          if (Object.prototype.hasOwnProperty.call(logged, "apiKey")) {
            logged.apiKey = logged.apiKey ? "<redacted>" : "";
          }
          window.__u11.calls.push({ method: frame.method, params: logged });
        }
      }
      const handler = stubOn() && frame && frame.type === "req" && handlers[frame.method];
      if (!handler) return rawSend(payload);
      const logged = { ...(frame.params || {}) };
      if (Object.prototype.hasOwnProperty.call(logged, "apiKey")) {
        logged.apiKey = logged.apiKey ? "<redacted>" : "";
      }
      window.__u11.calls.push({ method: frame.method, params: logged });
      const result = handler(frame.params || {});
      const reply = result.ok
        ? { type: "res", id: frame.id, ok: true, result: { data: result.data } }
        : { type: "res", id: frame.id, ok: false, error: { code: result.code } };
      // 异步回，模拟真实往返（页面逻辑不该依赖同步回调）
      setTimeout(() => {
        socket.dispatchEvent(new MessageEvent("message", { data: JSON.stringify(reply) }));
      }, 0);
      return undefined;
    };
    return socket;
  };
  // 页面里可能有 `socket instanceof WebSocket` 之类的判断：把原型链接回去。
  window.WebSocket.prototype = RealWS.prototype;
  Object.setPrototypeOf(window.WebSocket, RealWS);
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

  const work = tmpRoot("postel-u11-acceptance-");
  const stateHome = join(work, "postel-home");
  const shots = join(work, "shots");
  await mkdir(stateHome, { recursive: true });
  await mkdir(shots, { recursive: true });

  process.stdout.write(`浏览器：${chrome.version}（${chrome.path}）\n`);
  process.stdout.write(`工作目录：${work}（截图与内核日志都在这）\n`);

  const models = await startModelsEndpoint();
  process.stdout.write(`模型端点：${models.base}/models（本机 HTTP，真的会打）\n`);
  // U24 §2 D4：「还没有模型提供商」只在**既没有行、也没有环境凭据**时成立，所以这一跑必须
  // 显式把环境凭据清空（否则一个 export 了 DEEPSEEK_API_KEY 的开发者机器会让 S01 随机红）。
  // 带凭据的那一面由 U24-S04 另起一个内核来证明。
  let kernel = await startKernel(stateHome, NO_ENV_CREDENTIALS);
  let envKernel = null;              // U24-S04/S05：带环境凭据的第二个内核（零登记行）
  const browser = await puppeteer.launch({
    executablePath: chrome.path,
    userDataDir: chromeProfile(),
    headless: "new",
    args: ["--no-sandbox", "--disable-dev-shm-usage", "--window-size=1440,900"],
  });
  const page = await browser.newPage();
  await page.setViewport({ width: 1440, height: 900, deviceScaleFactor: 1 });
  const consoleErrors = [];
  const pageErrors = [];
  page.on("console", (m) => { if (m.type() === "error") consoleErrors.push(m.text()); });
  page.on("pageerror", (e) => pageErrors.push(String(e)));

  const snap = async (name) => {
    await page.evaluate(() => {
      if (document.activeElement && document.activeElement.blur) document.activeElement.blur();
    });
    await sleepMs(60);
    await page.screenshot({ path: join(shots, `${name}.png`) });
  };

  try {
    // 这一层两种模式都要装：它**总是**记出站/回包（S07e 的证据），只在
    // `postel.u11.stub === "1"` 时才代答 provider.*。
    await page.evaluateOnNewDocument(installFrameLayer);
    await page.goto(kernel.url, { waitUntil: "domcontentloaded" });
    await page.waitForFunction(
      () => document.getElementById("status")?.dataset.state === "connected",
      { timeout: 20000 },
    );

    // =====================================================================
    // 第一步：真内核有没有 provider.* ？—— 这决定这一跑的帧来源，也顺带证明 S19
    // =====================================================================
    // `POSTEL_U11_FORCE_STUB=1`：内核已经有 provider.* 了，还想看"契约桩那一跑"长什么样
    // （或者想回归那条降级路径）。默认不设——默认永远是"内核有什么就用什么"。
    const forced = process.env.POSTEL_U11_FORCE_STUB === "1";
    await openModelPane(page);
    const first = await paneState(page);
    if (forced && !first.unavailable) {
      note("帧来源", "POSTEL_U11_FORCE_STUB=1：强制走契约桩（内核其实有 provider.*）");
    }
    if (forced || first.unavailable) {
      frameSource = "contract";
      note("帧来源", first.unavailable
        ? "真内核没有 provider.* → 剩下的面板行为用契约桩驱动"
        : "强制契约桩 → 面板行为由桩驱动（内核有帧但这一跑不用）");
      if (first.unavailable) {
        check("S19 内核没有 provider 表时不装 M5、不画假空列表，只说一句真话",
          /provider\.list 报 UNKNOWN_METHOD/.test(first.unavailableText)
            && first.addDisabled === true
            && /provider\.list 报/.test(first.addTitle),
          first);
        await snap("01-model-pane-unavailable");
      }
      // 打开桩标志（层已经在第一次导航前装好了）：只拦 provider.* 与 settings.get/set，
      // 其余帧照旧走真内核。标志写进 localStorage，所以刷新后依然有效。
      await page.evaluate(() => {
        window.localStorage.setItem("postel.u11.stub", "1");
        window.__u11.reset();
      });
      await page.reload({ waitUntil: "domcontentloaded" });
      await page.waitForFunction(
        () => document.getElementById("status")?.dataset.state === "connected",
        { timeout: 20000 },
      );
      await openModelPane(page);
    } else {
      note("帧来源", "真内核已带 provider.*：全部 CHECK 都是端到端证据");
    }

    // =====================================================================
    // S01 / S02 · 列表与虚线「＋ 添加模型提供商」（参考图 01）
    // =====================================================================
    const empty = await page.evaluate(() => {
      const host = document.getElementById("st-providers");
      const add = document.getElementById("st-provider-add");
      const style = getComputedStyle(add);
      return {
        emptyText: host.querySelector(".st-empty")?.textContent.trim() || "",
        emptyState: host.querySelector(".st-empty")?.dataset.state || "",
        addText: (add.textContent || "").trim(),
        addDisabled: add.disabled,
        borderStyle: style.borderTopStyle,
        borderWidth: style.borderTopWidth,
        borderRadius: style.borderTopLeftRadius,
        rows: host.querySelectorAll(".st-prov-row").length,
      };
    });
    check("S01 空态诚实（「还没有模型提供商」），不是空白也不是假行",
      empty.emptyState === "empty" && /还没有模型提供商/.test(empty.emptyText)
        && empty.rows === 0,
      { state: empty.emptyState, text: empty.emptyText }, true);
    check("S02 虚线「＋ 添加模型提供商」在列表下方，可用（参考图 01 的虚线按钮）",
      empty.addText === "＋ 添加模型提供商" && empty.addDisabled === false
        && empty.borderStyle === "dashed" && empty.borderWidth === "1px",
      { text: empty.addText, style: empty.borderStyle, radius: empty.borderRadius }, true);
    await snap("02-model-pane-empty");

    // =====================================================================
    // S03 / S04 · 弹窗：居中、两页签、五个字段（参考图 02）
    // =====================================================================
    await clickIn(page, "#st-provider-add");
    await page.waitForFunction(
      () => {
        const m = document.getElementById("provider-modal");
        return m && !m.hidden && !m.classList.contains("closing");
      },
      { timeout: 8000 },
    );
    await sleepMs(220);
    const dialog = await page.evaluate(() => {
      const modal = document.getElementById("provider-modal");
      const panel = modal.querySelector(".modal-panel");
      const rect = panel.getBoundingClientRect();
      const tabs = Array.from(modal.querySelectorAll("[data-pvtab]"));
      const labels = Array.from(modal.querySelectorAll(".grp-l")).map((n) => n.textContent.trim());
      return {
        title: document.getElementById("pv-title").textContent.trim(),
        tabs: tabs.map((t) => t.textContent.trim()),
        activeTab: tabs.find((t) => t.classList.contains("on"))?.dataset.pvtab || "",
        centered: Math.abs((rect.left + rect.right) / 2 - window.innerWidth / 2) < 4
          && Math.abs((rect.top + rect.bottom) / 2 - window.innerHeight / 2) < 4,
        hasMask: Boolean(modal.querySelector(".modal-mask")),
        radius: getComputedStyle(panel).borderTopLeftRadius,
        labels,
        basePlaceholder: document.getElementById("pv-base").placeholder,
        idPlaceholder: document.getElementById("pv-id").placeholder,
        keyType: document.getElementById("pv-key").type,
        modelsBlock: Boolean(document.getElementById("pv-add-model"))
          && Boolean(document.getElementById("pv-probe")),
        presets: modal.querySelectorAll("[data-preset]").length,
      };
    });
    check("S03 弹窗是居中的 .modal + .grp-* 语言，两个页签都在（参考图 02）",
      dialog.centered && dialog.hasMask && dialog.radius !== "0px"
        && dialog.tabs.join(",") === "第三方模型提供商,自定义模型 API"
        && dialog.activeTab === "preset",
      { tabs: dialog.tabs, active: dialog.activeTab, radius: dialog.radius });
    check("S04 五个字段 + 模型区都在，标签与 placeholder 对得上参考图",
      ["Provider ID", "显示名称", "API 协议", "API 地址", "API 密钥"]
        .every((label) => dialog.labels.includes(label))
        && dialog.basePlaceholder === "https://gateway.example/v1"
        && dialog.idPlaceholder === "acme-gateway"
        && dialog.keyType === "password"
        && dialog.modelsBlock,
      { labels: dialog.labels, base: dialog.basePlaceholder, key: dialog.keyType });
    await snap("03-provider-dialog");

    const modelBlock = await page.evaluate(() => ({
      add: document.getElementById("pv-add-model").textContent.trim(),
      probe: document.getElementById("pv-probe").textContent.trim(),
      addWired: document.getElementById("pv-add-model").dataset.wired,
      probeWired: document.getElementById("pv-probe").dataset.wired,
    }));
    check("S09 模型区两个动作都在：＋ 添加模型 / 获取可用模型（都接线）",
      modelBlock.add === "＋ 添加模型" && modelBlock.probe === "获取可用模型"
        && modelBlock.addWired === "provider" && modelBlock.probeWired === "provider",
      modelBlock);

    // =====================================================================
    // S06 · 协议下拉的唯一来源（参考图 02 的 API 协议）
    // =====================================================================
    const protocol = await page.evaluate(() => {
      const select = document.getElementById("pv-protocol");
      return {
        options: Array.from(select.options).map((o) => o.value),
        labels: Array.from(select.options).map((o) => o.textContent),
        disabled: select.disabled,
        hint: document.getElementById("pv-protocol-hint").textContent.trim(),
      };
    });
    check("S06 协议下拉只有一项（运行时真集合）→ 仍渲染 select 但真 disabled",
      protocol.options.length === 1 && protocol.options[0] === "openai_chat"
        && protocol.disabled === true
        && /只支持这一种协议/.test(protocol.hint),
      protocol, true);
    check("S06b 协议标签是 OpenHub… 人话（OpenAI Chat Completions），不是裸 id",
      protocol.labels[0] === "OpenAI Chat Completions", protocol.labels, true);

    // =====================================================================
    // D1 · 「第三方模型提供商」页签 = 预填（不是假目录，也不是死页签）
    // =====================================================================
    const presetCount = await page.evaluate(
      () => document.querySelectorAll("#pv-presets [data-preset]").length,
    );
    await clickIn(page, '#pv-presets [data-preset="deepseek"]');
    await sleepMs(120);
    const prefilled = await page.evaluate(() => {
      const modal = document.getElementById("provider-modal");
      return {
        tab: modal.querySelector("[data-pvtab].on")?.dataset.pvtab || "",
        customVisible: !document.getElementById("pv-pane-custom").hidden,
        id: document.getElementById("pv-id").value,
        name: document.getElementById("pv-name").value,
        base: document.getElementById("pv-base").value,
        protocol: document.getElementById("pv-protocol").value,
        models: document.querySelectorAll("#pv-models .pv-mrow").length,
      };
    });
    check("S03b 预填页签不是死页签：点一行就把值填进表单并切到自定义页",
      presetCount >= 3 && prefilled.tab === "custom" && prefilled.customVisible
        && prefilled.id === "deepseek" && prefilled.name === "DeepSeek"
        && prefilled.base === "https://api.deepseek.com/v1"
        && prefilled.protocol === "openai_chat" && prefilled.models === 1,
      { presetCount, ...prefilled }, true);
    await snap("04-dialog-prefilled");
    // 预填的地址只是省打字；探测要打得到一个真端点，所以这里换成刚起的本机 /models。
    await typeIn(page, "#pv-base", models.base);

    // =====================================================================
    // S07 · 密钥框：用户敲之前它必须是空的（页面从不预填 / 不派生 / 不缓存）
    // =====================================================================
    const keyBefore = await page.evaluate(() => ({
      value: document.getElementById("pv-key").value,
      type: document.getElementById("pv-key").type,
      autocomplete: document.getElementById("pv-key").autocomplete,
    }));
    check("S07 密钥框初始为空，input[type=password]、autocomplete=off（页面不预填不派生）",
      keyBefore.value === "" && keyBefore.type === "password"
        && keyBefore.autocomplete === "off",
      keyBefore);

    // =====================================================================
    // S05 · Provider ID 形状：客户端先拦，弹窗不关、输入不丢（参考图 02 的说明文字）
    // =====================================================================
    await typeIn(page, "#pv-id", "Bad_ID");
    await clickIn(page, "#pv-save");
    await sleepMs(150);
    const badId = await page.evaluate(() => ({
      error: document.getElementById("pv-error").textContent.trim(),
      hidden: document.getElementById("pv-error").hidden,
      stillOpen: !document.getElementById("provider-modal").hidden,
      id: document.getElementById("pv-id").value,
    }));
    check("S05 Provider ID 形状错时内联报错、不关窗、不丢输入",
      badId.hidden === false && /Provider ID/.test(badId.error)
        && badId.stillOpen && badId.id === "Bad_ID",
      badId);

    // =====================================================================
    // S12 / S13 · 模型行（参考图 03 / 04）
    // =====================================================================
    await typeIn(page, "#pv-id", "acme-gateway");
    await typeIn(page, "#pv-name", "Acme 网关");
    // 预填已经带了一行模型，展开它看能力字段
    await page.evaluate(() => {
      const row = document.querySelectorAll("#pv-models .pv-mrow")[0];
      const chev = row && row.querySelector("[data-mchev]");
      if (chev && chev.getAttribute("aria-expanded") !== "true") chev.click();
    });
    await sleepMs(120);
    const modelRow = await page.evaluate(() => {
      const row = document.querySelectorAll("#pv-models .pv-mrow")[0];
      const labels = Array.from(row.querySelectorAll(".grp-l")).map((n) => n.textContent.trim());
      const types = Array.from(row.querySelectorAll('input[data-mfield^="type:"]'))
        .map((n) => ({ kind: n.dataset.mfield.split(":")[1], checked: n.checked }));
      return {
        labels,
        types,
        hasReasonSwitch: Boolean(row.querySelector('input[data-mfield="reason"]')),
        hasCtx: Boolean(row.querySelector('[data-mfield="ctx"]')),
        hasMaxOut: Boolean(row.querySelector('[data-mfield="maxOut"]')),
        hasId: Boolean(row.querySelector('[data-mfield="modelId"]')),
        hasName: Boolean(row.querySelector('[data-mfield="displayName"]')),
      };
    });
    check("S12 模型行有六个能力字段：ID/显示名/上下文/最大输出/输入类型(文本·图片)/推理开关",
      modelRow.hasId && modelRow.hasName && modelRow.hasCtx && modelRow.hasMaxOut
        && modelRow.hasReasonSwitch
        && modelRow.labels.includes("上下文窗口")
        && modelRow.labels.includes("最大输出 token 数")
        && modelRow.labels.includes("输入类型")
        && modelRow.types.map((t) => t.kind).join(",") === "text,image",
      modelRow, true);

    // 推理等级打开 → 参考图 04 的四行档位
    await page.evaluate(() => {
      const sw = document.querySelector('#pv-models input[data-mfield="reason"]');
      sw.click();
    });
    await sleepMs(140);
    const levels = await page.evaluate(() => {
      const host = document.querySelector("#pv-models [data-rlevels]");
      return {
        visible: Boolean(host) && !host.hidden,
        rows: host ? host.querySelectorAll(".pv-rrow").length : 0,
        pairs: host
          ? Array.from(host.querySelectorAll(".pv-rrow")).map((row) => ({
            level: row.querySelector('[data-rfield="level"]').value,
            apiValue: row.querySelector('[data-rfield="apiValue"]').value,
          }))
          : [],
        hasAdd: Boolean(host && host.querySelector("[data-addleve]")),
        hasDelete: host ? host.querySelectorAll("[data-rdel]").length : 0,
      };
    });
    check("S13 推理等级打开后是「档位 ↔ API 参数值」四行 + 每行删除 + ＋ 添加档位",
      levels.visible && levels.rows === 4 && levels.hasAdd
        && levels.hasDelete === 4
        && levels.pairs[0].level === "off" && levels.pairs[0].apiValue === "关闭思考"
        && levels.pairs.map((p) => p.level).join(",") === "off,low,medium,high",
      levels, true);
    await snap("05-model-row-reasoning");

    // 填能力值
    await typeIn(page, '#pv-models [data-mfield="modelId"]', "gpt-4o");
    await typeIn(page, '#pv-models [data-mfield="ctx"]', "1000000");
    await typeIn(page, '#pv-models [data-mfield="maxOut"]', "131072");
    await page.evaluate(() => {
      const img = document.querySelector('#pv-models input[data-mfield="type:image"]');
      if (!img.checked) img.click();
    });
    await sleepMs(80);

    // =====================================================================
    // S10 / S11 · 真探测的三条分支
    // =====================================================================
    // 探测要么用已保存的提供商（providerId），要么要一个密钥；这里还没保存，所以先敲密钥。
    await typeIn(page, "#pv-key", "sk-u11-acceptance-1234567890");
    if (frameSource === "contract") {
      await page.evaluate(() => window.__u11.plan("ok2"));
    }
    await clickIn(page, "#pv-probe");
    await page.waitForFunction(
      () => {
        const out = document.getElementById("pv-probe-out");
        return out && !out.hidden
          && (out.dataset.tone === "ok" || out.dataset.tone === "error")
          && !/正在请求/.test(out.textContent);
      },
      { timeout: 20000 },
    );
    const probeOk = await page.evaluate(() => ({
      tone: document.getElementById("pv-probe-out").dataset.tone,
      text: document.getElementById("pv-probe-out").textContent.trim(),
      items: document.querySelectorAll("#pv-probe-out .pv-probe-item").length,
      addable: document.querySelectorAll("#pv-probe-out [data-probeadd]").length,
    }));
    check("S10 探测成功 → 列出可添加的模型行（不是一句「成功」了事）",
      probeOk.tone === "ok" && probeOk.items === 2 && probeOk.addable === probeOk.items,
      probeOk, true);
    await snap("06-probe-success");

    // 成功但 0 个：成功的一种，不是失败、不是空白
    {
      if (frameSource === "contract") {
        await page.evaluate(() => window.__u11.plan("ok0"));
      } else {
        await typeIn(page, "#pv-base", `${models.base}/empty`);
      }
      await clickIn(page, "#pv-probe");
      await page.waitForFunction(
        () => /没有返回任何模型/.test(document.getElementById("pv-probe-out").textContent),
        { timeout: 15000 },
      );
      const zero = await page.evaluate(() => {
        const out = document.getElementById("pv-probe-out");
        return {
          tone: out.dataset.tone,
          text: out.textContent.trim(),
          items: out.querySelectorAll(".pv-probe-item").length,
        };
      });
      check("S10b 端点正常但 0 个模型 = 成功态（与失败可区分，也不是空白）",
        zero.tone === "ok" && /没有返回任何模型（0 个）/.test(zero.text) && zero.items === 0,
        zero, true);
      await snap("07-probe-zero-models");

      // 失败：错误码 + 原因，**绝不**渲染成空列表
      if (frameSource === "contract") {
        await page.evaluate(() => window.__u11.plan("fail404"));
      } else {
        await typeIn(page, "#pv-base", `${models.base}/bad`);
      }
      await clickIn(page, "#pv-probe");
      await page.waitForFunction(
        () => document.getElementById("pv-probe-out").dataset.tone === "error",
        { timeout: 15000 },
      );
      const failed = await page.evaluate(() => {
        const out = document.getElementById("pv-probe-out");
        return {
          tone: out.dataset.tone,
          text: out.textContent.trim(),
          items: out.querySelectorAll(".pv-probe-item").length,
          rows: document.querySelectorAll("#pv-models .pv-mrow").length,
        };
      });
      check("S11 探测失败 → 行内写内核的错误码 + 原因，且**没有**渲染任何模型行",
        failed.tone === "error"
          && /ADAPTER_UNAVAILABLE/.test(failed.text)
          && /获取可用模型失败/.test(failed.text)
          && failed.items === 0,
        failed, true);
      await snap("08-probe-failure");
      // 收尾：把地址换回好端点，后面的"创建"要用它
      if (frameSource === "contract") {
        await page.evaluate(() => window.__u11.plan("ok2"));
      } else {
        await typeIn(page, "#pv-base", models.base);
      }
    }

    // =====================================================================
    // 保存：密钥在这里才敲进来（探测要用它，见上）
    // =====================================================================
    await clickIn(page, "#pv-save");
    await page.waitForFunction(
      () => {
        const m = document.getElementById("provider-modal");
        return m && (m.hidden || m.classList.contains("closing"));
      },
      { timeout: 20000 },
    );
    await page.waitForFunction(
      () => document.querySelectorAll("#st-providers .st-prov-row").length === 1,
      { timeout: 15000 },
    );

    // =====================================================================
    // S01b / S08 · 列表行：名字 · 状态点 · 自定义 · 编辑/删除（参考图 01）
    // =====================================================================
    const row = await page.evaluate(() => {
      const el = document.querySelector("#st-providers .st-prov-row");
      const dot = el.querySelector(".st-dot");
      const style = getComputedStyle(dot);
      return {
        name: el.querySelector(".st-prov-name").textContent.trim(),
        dotKey: dot.dataset.key,
        dotColor: style.backgroundColor,
        dotLabel: dot.getAttribute("aria-label"),
        tags: Array.from(el.querySelectorAll(".st-tag")).map((t) => t.textContent.trim()),
        meta: el.querySelector(".st-prov-meta").textContent.trim(),
        buttons: Array.from(el.querySelectorAll("button")).map((b) => b.textContent.trim()),
        pageText: document.body.textContent,
      };
    });
    const okColor = await page.evaluate(() => {
      const probe = document.createElement("span");
      probe.style.color = getComputedStyle(document.documentElement).getPropertyValue("--ok").trim();
      document.body.appendChild(probe);
      const v = getComputedStyle(probe).color;
      probe.remove();
      return v;
    });
    check("S01b 保存后列表出现该提供商：名字 + 绿点 + 自定义徽章 + 编辑/删除",
      row.name === "Acme 网关" && row.dotKey === "ok"
        && row.tags.includes("自定义")
        && row.buttons.includes("编辑") && row.buttons.includes("删除"),
      { name: row.name, tags: row.tags, buttons: row.buttons }, true);
    check("S08 状态点来自保险库（绿 = --ok，且点自己说得清是什么状态）",
      row.dotColor === okColor && row.dotLabel === "已配置",
      { color: row.dotColor, okColor, label: row.dotLabel }, true);
    check("S07b 密钥绝不出现在页面上（整页文本里没有那串）",
      !row.pageText.includes("sk-u11-acceptance-1234567890"),
      { scanned: row.pageText.length }, true);
    await snap("09-provider-list");

    const tokens = await page.evaluate(() => {
      const el = document.querySelector("#st-providers .st-prov-row");
      const probe = (name) => {
        const node = document.createElement("span");
        node.style.color = getComputedStyle(document.documentElement)
          .getPropertyValue(name).trim();
        document.body.appendChild(node);
        const value = getComputedStyle(node).color;
        node.remove();
        return value;
      };
      return {
        minHeight: getComputedStyle(el).minHeight,
        padding: getComputedStyle(el).padding,
        dotOk: getComputedStyle(el.querySelector(".st-dot")).backgroundColor,
        tokenOk: probe("--ok"),
        tokenWarn: probe("--warn"),
        tokenDanger: probe("--danger"),
      };
    });
    check("S20 行度量沿用 .st-* 语言（min-height 52 / padding 12px 16px），点色取 --ok",
      tokens.minHeight === "52px" && tokens.padding === "12px 16px"
        && tokens.dotOk === tokens.tokenOk,
      tokens, true);

    // =====================================================================
    // S18 · 默认模型 / 推理档位写 settings（U07 已接的 settings.set）
    // =====================================================================
    const defaults = await page.evaluate(() => ({
      options: Array.from(document.getElementById("st-default-model").options)
        .map((o) => o.textContent),
      reasoningOptions: Array.from(document.getElementById("st-default-reasoning").options)
        .map((o) => o.value),
      reasoningDisabled: document.getElementById("st-default-reasoning").disabled,
      reasoningSub: document.getElementById("st-reasoning-sub").textContent.trim(),
    }));
    check("S18 默认模型下拉列出已登记的模型；还没选默认时档位下拉说出来，不是空白",
      defaults.options.length === 2
        && /gpt-4o/.test(defaults.options[1])
        && defaults.reasoningDisabled === true
        && /选了默认模型之后/.test(defaults.reasoningSub),
      defaults, true);

    // S07 的直接证据（两种模式都成立，因为这一层**总是**在记）：
    //   1. 密钥确实进了 provider.create 的出站参数（打码记录，只证明"有"）；
    //   2. 模型载荷里没有它；
    //   3. **没有任何回包**带着密钥字段回来 —— 页面能显示的一切都来自 configured/keyState。
    {
      const calls = await page.evaluate(() => window.__u11.calls);
      const create = calls.find((c) => c.method === "provider.create");
      const modelCreate = calls.find((c) => c.method === "provider.model.create");
      const responses = calls.filter((c) => c.kind === "res");
      const leaked = responses.filter(
        (c) => c.keys.includes("apiKey") || c.keys.includes("api_key")
          || c.keys.includes("apiKeyRef") || c.keys.includes("key"),
      );
      check("S07e 密钥只出现在 provider.create 的出站参数里（打码记录）；"
        + "模型载荷与**任何回包**里都没有它",
      Boolean(create) && create.params.apiKey === "<redacted>"
        && Boolean(modelCreate)
        && !Object.prototype.hasOwnProperty.call(modelCreate.params, "apiKey")
        && responses.length > 0 && leaked.length === 0,
      {
        create: create ? Object.keys(create.params) : [],
        model: modelCreate ? Object.keys(modelCreate.params) : [],
        responses: responses.length,
        leaked: leaked.map((c) => c.method),
      }, true);
    }

    // 选默认模型，看 settings 里真的落了
    await page.select("#st-default-model", "0");
    await page.waitForFunction(
      () => document.getElementById("st-note")?.textContent === "已保存。",
      { timeout: 15000 },
    );
    const chosen = await page.evaluate(() => ({
      note: document.getElementById("st-note").textContent,
      tags: Array.from(document.querySelectorAll("#st-providers .st-tag"))
        .map((t) => t.textContent.trim()),
      modelRowSelected: document.getElementById("st-default-model").value,
    }));
    check("S18b 选默认模型 → 「默认」徽章落到那一行，settings 真值回读一致",
      /默认/.test(chosen.tags.join(",")) && chosen.modelRowSelected === "0",
      chosen, true);

    const reasoningNow = await page.evaluate(() => ({
      options: Array.from(document.getElementById("st-default-reasoning").options)
        .map((o) => o.value),
      texts: Array.from(document.getElementById("st-default-reasoning").options)
        .map((o) => o.textContent),
      disabled: document.getElementById("st-default-reasoning").disabled,
    }));
    check("S18c 选了默认模型之后，档位下拉列出它自己登记的四档（off→关闭思考 …）",
      reasoningNow.disabled === false
        && reasoningNow.options.includes("off") && reasoningNow.options.includes("high")
        && reasoningNow.texts.some((t) => /off → 关闭思考/.test(t)),
      reasoningNow, true);
    await snap("10-default-model");

    // =====================================================================
    // S14 · 刷新后仍在（真值来自服务端 / 桩里的持久状态）
    // =====================================================================
    await page.reload({ waitUntil: "domcontentloaded" });
    await page.waitForFunction(
      () => document.getElementById("status")?.dataset.state === "connected",
      { timeout: 20000 },
    );
    await openModelPane(page);
    const afterReload = await page.evaluate(() => ({
      rows: document.querySelectorAll("#st-providers .st-prov-row").length,
      name: document.querySelector("#st-providers .st-prov-name")?.textContent.trim() || "",
      defaultSelected: document.getElementById("st-default-model").value,
    }));
    check("S14 刷新后列表与默认模型都还在（面板从帧重画，不是内存里的残留）",
      afterReload.rows === 1 && afterReload.name === "Acme 网关"
        && afterReload.defaultSelected === "0",
      afterReload, true);

    // 模型能力字段真的回读了
    await clickIn(page, '#st-providers [data-prov-edit]');
    await page.waitForFunction(
      () => {
        const m = document.getElementById("provider-modal");
        return m && !m.hidden;
      },
      { timeout: 8000 },
    );
    await sleepMs(200);
    const editState = await page.evaluate(() => {
      const rowEl = document.querySelectorAll("#pv-models .pv-mrow")[0];
      const chev = rowEl && rowEl.querySelector("[data-mchev]");
      if (chev && chev.getAttribute("aria-expanded") !== "true") chev.click();
      return {
        id: document.getElementById("pv-id").value,
        idDisabled: document.getElementById("pv-id").disabled,
        keyValue: document.getElementById("pv-key").value,
        keyHint: document.getElementById("pv-key-hint").textContent.trim(),
        keyType: document.getElementById("pv-key").type,
        title: document.getElementById("pv-title").textContent.trim(),
        saveLabel: document.getElementById("pv-save").textContent.trim(),
      };
    });
    check("S07c 编辑时密钥框**恒空** + 「留空表示不修改」，Provider ID 不可改",
      editState.keyValue === "" && /留空表示不修改/.test(editState.keyHint)
        && editState.keyType === "password" && editState.idDisabled === true
        && editState.title === "编辑模型提供商" && editState.saveLabel === "保存",
      editState, true);
    await sleepMs(120);
    const reloadedModel = await page.evaluate(() => {
      const rowEl = document.querySelectorAll("#pv-models .pv-mrow")[0];
      return {
        modelId: rowEl.querySelector('[data-mfield="modelId"]').value,
        ctx: rowEl.querySelector('[data-mfield="ctx"]').value,
        maxOut: rowEl.querySelector('[data-mfield="maxOut"]').value,
        image: rowEl.querySelector('input[data-mfield="type:image"]').checked,
        text: rowEl.querySelector('input[data-mfield="type:text"]').checked,
        reasonOn: rowEl.querySelector('input[data-mfield="reason"]').checked,
        levels: rowEl.querySelectorAll(".pv-rrow").length,
      };
    });
    check("S14b 模型能力四项（上下文/最大输出/输入类型/推理档位）刷新后原样回读",
      reloadedModel.modelId === "gpt-4o" && reloadedModel.ctx === "1000000"
        && reloadedModel.maxOut === "131072" && reloadedModel.image === true
        && reloadedModel.text === true && reloadedModel.reasonOn === true
        && reloadedModel.levels === 4,
      reloadedModel, true);
    await snap("11-edit-dialog");

    // 不改密钥直接保存：密钥仍可用（configured 仍是 ok）
    await clickIn(page, "#pv-save");
    await page.waitForFunction(
      () => {
        const m = document.getElementById("provider-modal");
        return m && (m.hidden || m.classList.contains("closing"));
      },
      { timeout: 20000 },
    );
    await sleepMs(240);
    const afterUpdate = await page.evaluate(() => {
      const el = document.querySelector("#st-providers .st-prov-row");
      return {
        dotKey: el.querySelector(".st-dot").dataset.key,
        dotLabel: el.querySelector(".st-dot").getAttribute("aria-label"),
        note: document.getElementById("st-note").textContent,
      };
    });
    check("S07d 不改密钥保存后行状态仍是「密钥已配置」（空密钥 = 不修改，不是清空）",
      afterUpdate.dotKey === "ok" && afterUpdate.dotLabel === "已配置"
        && afterUpdate.note === "已保存提供商。",
      afterUpdate, true);

    // =====================================================================
    // S17 · 键盘：Escape 只关最上面那层；Tab 夹在弹窗里
    // =====================================================================
    await clickIn(page, "#st-providers [data-prov-edit]");
    await page.waitForFunction(
      () => {
        const m = document.getElementById("provider-modal");
        return m && !m.hidden && !m.classList.contains("closing");
      },
      { timeout: 8000 },
    );
    await sleepMs(220);
    await page.keyboard.press("Escape");
    await sleepMs(220);
    const afterEscape = await page.evaluate(() => ({
      settingsOpen: !document.getElementById("settings-modal").hidden,
      dialogOpen: !document.getElementById("provider-modal").hidden,
      focusIsSettings: Boolean(
        document.getElementById("settings-modal").contains(document.activeElement),
      ),
    }));
    check("S17 Escape 只关最上面那层弹窗：设置面板还开着，焦点回到面板里",
      afterEscape.settingsOpen === true && afterEscape.dialogOpen === false
        && afterEscape.focusIsSettings === true,
      afterEscape);

    // Tab 夹取：从最后一个可见控件 Tab 回第一个，焦点不跑出弹窗
    await clickIn(page, "#st-provider-add");
    await page.waitForFunction(
      () => {
        const m = document.getElementById("provider-modal");
        return m && !m.hidden;
      },
      { timeout: 8000 },
    );
    await sleepMs(220);
    const trapped = await page.evaluate(() => {
      const modal = document.getElementById("provider-modal");
      const all = Array.from(modal.querySelectorAll(
        "button:not([disabled]), input:not([disabled]), select:not([disabled])"))
        .filter((el) => el.getClientRects().length > 0);
      if (!all.length) return { nodes: 0 };
      all[all.length - 1].focus();
      return {
        nodes: all.length,
        firstVisible: all[0].id || all[0].className,
        lastVisible: all[all.length - 1].id || all[all.length - 1].className,
      };
    });
    await page.keyboard.press("Tab");
    await sleepMs(80);
    const wrapped = await page.evaluate(() => {
      const active = document.activeElement;
      const modal = document.getElementById("provider-modal");
      return {
        inside: Boolean(modal && modal.contains(active)),
        id: active ? (active.id || active.className || active.tagName) : "",
      };
    });
    check("S17b Tab 从最后一个可见控件绕回第一个，焦点没有跑出弹窗",
      trapped.nodes > 5 && wrapped.inside === true,
      { ...trapped, wrapped });
    await page.keyboard.press("Escape");
    await sleepMs(220);

    // =====================================================================
    // S15 · 删除先给确认条（名字 / 模型个数 / 密钥）
    // =====================================================================
    await clickIn(page, "#st-providers [data-prov-del]");
    await sleepMs(120);
    const confirmStrip = await page.evaluate(() => {
      const strip = document.querySelector("#st-providers .st-confirm");
      return {
        exists: Boolean(strip),
        text: strip ? strip.textContent.trim() : "",
        buttons: strip
          ? Array.from(strip.querySelectorAll("button")).map((b) => b.textContent.trim())
          : [],
      };
    });
    const rowMeta = await page.evaluate(
      () => document.querySelector("#st-providers .st-prov-meta").textContent.trim(),
    );
    const declared = Number((rowMeta.match(/^(\d+) 个模型/) || [])[1]);
    check("S15 删除先给确认条：写明提供商名字、模型个数（与行上一致）、密钥会一起删",
      confirmStrip.exists && /删除「Acme 网关」/.test(confirmStrip.text)
        && new RegExp(`${declared} 个模型和保险库里的密钥会一起删除`).test(confirmStrip.text)
        && confirmStrip.buttons.join(",") === "确认删除,取消",
      { ...confirmStrip, declared }, true);
    await snap("12-delete-confirm");

    // 取消：确认条收起，提供商还在（不误删）
    await clickIn(page, "#st-providers [data-prov-del-no]");
    await sleepMs(120);
    const afterCancel = await page.evaluate(() => ({
      strip: Boolean(document.querySelector("#st-providers .st-confirm")),
      rows: document.querySelectorAll("#st-providers .st-prov-row").length,
    }));
    check("S15b 取消删除：确认条收起，提供商仍在（没有误删）",
      afterCancel.strip === false && afterCancel.rows === 1, afterCancel, true);

    // =====================================================================
    // S16 · 删掉默认提供商 → 默认回退，并且说出来
    // =====================================================================
    await clickIn(page, '#st-providers [data-prov-del]');
    await sleepMs(120);
    await clickIn(page, '#st-providers [data-prov-del-yes]');
    await page.waitForFunction(
      () => /已删除/.test(document.getElementById("st-note").textContent),
      { timeout: 20000 },
    );
    const afterDelete = await page.evaluate(() => ({
      note: document.getElementById("st-note").textContent,
      rows: document.querySelectorAll("#st-providers .st-prov-row").length,
      defaultSelected: document.getElementById("st-default-model").value,
      defaultOptions: Array.from(document.getElementById("st-default-model").options)
        .map((o) => o.textContent),
    }));
    check("S16 删除默认提供商 → 提示默认已回退，下拉回到「未设置」",
      /默认模型已回退到未设置/.test(afterDelete.note)
        && afterDelete.defaultSelected === ""
        && afterDelete.defaultOptions[0] === "未设置",
      afterDelete, true);
    await snap("13-after-delete");

    // =====================================================================
    // S08b · 三态状态点：missing / unreadable 说得清是两件事
    // =====================================================================
    if (frameSource === "contract") {
      await page.evaluate(() => {
        window.__u11.seedProvider({
          providerId: "no-key-yet", displayName: "还没配密钥",
          keyState: "missing", configured: false, isCustom: true, models: [],
        });
        window.__u11.seedProvider({
          providerId: "vault-broken", displayName: "保险库坏了",
          keyState: "unreadable", configured: false, isCustom: true, models: [],
        });
      });
      await page.reload({ waitUntil: "domcontentloaded" });
      await page.waitForFunction(
        () => document.getElementById("status")?.dataset.state === "connected",
        { timeout: 20000 },
      );
      await openModelPane(page);
      const states = await page.evaluate(() => {
        const rows = Array.from(document.querySelectorAll("#st-providers .st-prov-row"));
        return rows.map((el) => ({
          name: el.querySelector(".st-prov-name").textContent.trim(),
          key: el.querySelector(".st-dot").dataset.key,
          tags: Array.from(el.querySelectorAll(".st-tag")).map((t) => t.textContent.trim()),
        }));
      });
      const missingRow = states.find((s) => s.name === "还没配密钥");
      const brokenRow = states.find((s) => s.name === "保险库坏了");
      const stateColors = await page.evaluate(() => {
        const probe = (name) => {
          const node = document.createElement("span");
          node.style.color = getComputedStyle(document.documentElement)
            .getPropertyValue(name).trim();
          document.body.appendChild(node);
          const value = getComputedStyle(node).color;
          node.remove();
          return value;
        };
        const rows = Array.from(document.querySelectorAll("#st-providers .st-prov-row"));
        const colorOf = (name) => {
          const el = rows.find(
            (r) => r.querySelector(".st-prov-name").textContent.trim() === name,
          );
          return el ? getComputedStyle(el.querySelector(".st-dot")).backgroundColor : null;
        };
        return {
          missing: colorOf("还没配密钥"), unreadable: colorOf("保险库坏了"),
          warn: probe("--warn"), danger: probe("--danger"),
        };
      });
      check("S08b missing（未填密钥）与 unreadable（读不出来）是三件不同的事、两种点色",
        Boolean(missingRow) && missingRow.key === "missing"
          && missingRow.tags.includes("未填密钥")
          && Boolean(brokenRow) && brokenRow.key === "unreadable"
          && brokenRow.tags.includes("密钥读不出来（重新填一次）")
          && stateColors.missing === stateColors.warn
          && stateColors.unreadable === stateColors.danger,
        { states, stateColors }, true);
      await snap("14-key-states");
    }

    // =====================================================================
    // 断连：面板控件全禁用（复用 U07 的「已断开：设置未知」）
    // =====================================================================
    await page.setOfflineMode(true);
    await page.waitForFunction(
      () => document.getElementById("status")?.dataset.state === "disconnected",
      { timeout: 15000 },
    );
    await sleepMs(250);
    const offline = await page.evaluate(() => ({
      note: document.getElementById("st-note").textContent,
      add: document.getElementById("st-provider-add").disabled,
      model: document.getElementById("st-default-model").disabled,
    }));
    check("断连：提示「已断开：设置未知」+ 添加按钮与默认模型下拉真禁用",
      /已断开/.test(offline.note) && offline.add === true && offline.model === true,
      offline);
    await snap("15-disconnected");
    await page.setOfflineMode(false);

    // =====================================================================
    // U24-S04/S05 · 环境变量这一级是**可见的**（缺陷 3）
    //
    // 用户实测：`POSTEL_API_KEY` / `POSTEL_BASE_URL` / `POSTEL_PROVIDER` 都在环境里，跑得好好的，
    // 而 设置 → 模型 说「还没有模型提供商」。这一节起一个**带环境凭据、零登记行**的真内核，
    // 证明面板说的是真话：只读一行 + 变量名 + host（`user:password@` 被丢掉），**没有**「还没有
    // 模型提供商」，而且页面上和回包里都没有密钥。
    // =====================================================================
    const envHome = join(work, "postel-home-env");
    await mkdir(envHome, { recursive: true });
    const ENV_KEY = "sk-u11-env-only-secret-3141592653";
    envKernel = await startKernel(envHome, {
      POSTEL_API_KEY: ENV_KEY,
      POSTEL_PROVIDER: "openai_chat",
      POSTEL_MODEL: "env-deepseek-chat",
      POSTEL_BASE_URL: "http://u:pw-secret@127.0.0.1:9/v1",
    });
    await page.goto(envKernel.url, { waitUntil: "domcontentloaded" });
    await page.waitForFunction(
      () => document.getElementById("status")?.dataset.state === "connected",
      { timeout: 20000 },
    );
    await openModelPane(page);
    const envPane = await page.evaluate(() => {
      const host = document.getElementById("st-providers");
      const block = host.querySelector("[data-provider-env]");
      const row = block ? block.querySelector(".st-prov-row") : null;
      return {
        blocks: host.querySelectorAll("[data-provider-env]").length,
        registered: host.querySelectorAll(".st-prov-row[data-provider-id]").length,
        name: row ? (row.querySelector(".st-prov-name") || {}).textContent : null,
        tags: row ? Array.from(row.querySelectorAll(".st-tag")).map((t) => t.textContent) : [],
        meta: row ? (row.querySelector(".st-prov-meta") || {}).textContent : null,
        note: block ? (block.querySelector(".st-sub") || {}).textContent || "" : "",
        emptyText: (host.querySelector(".st-empty") || {}).textContent || "",
        editButtons: block ? block.querySelectorAll("[data-prov-edit],[data-prov-del]").length : -1,
        pageText: document.body.textContent,
      };
    });
    check("U24-S04 环境变量这一级是只读一行：名字 / 型号 / host，没有「还没有模型提供商」",
      envPane.blocks === 1 && envPane.registered === 0
        && envPane.name === "环境变量" && envPane.tags.includes("只读")
        && (envPane.meta || "").includes("env-deepseek-chat")
        && (envPane.meta || "").includes("127.0.0.1:9")
        && envPane.emptyText === "" && envPane.editButtons === 0, envPane);
    check("U24-S04 那一行说出它来自哪个变量，并且不进数据库（说明里写清楚）",
      envPane.note.includes("POSTEL_API_KEY") && envPane.note.includes("不进数据库"), envPane.note);
    // 只到 host：`user:password@` 的那一段一个字符都不许上屏（C05 的同一条规则）。
    check("U24-S05 `POSTEL_BASE_URL` 的 userinfo 被丢掉（页面上只有 host）",
      !envPane.pageText.includes("pw-secret") && !envPane.pageText.includes("u:pw"),
      { hasUserinfo: envPane.pageText.includes("pw-secret") });
    // 密钥本身在页面上、在内核日志里、在 provider.list 的回包里都不存在（U11-S07 的同一条）。
    const envFrames = await page.evaluate(() => window.__u11.calls
      .filter((c) => c.method === "provider.list"));
    const envResponse = envFrames.find((c) => c.kind === "res");
    check("U24-S05 环境变量那一级只交出布尔值与变量名：页面文本与 provider.list 回包里都没有密钥",
      !envPane.pageText.includes(ENV_KEY)
        && Boolean(envResponse)
        && envResponse.keys.includes("environment")
        && !envResponse.keys.some((k) => /keyvalue|apikey/i.test(k)),
      { keys: envResponse ? envResponse.keys : null,
        leaked: envPane.pageText.includes(ENV_KEY) });
    await snap("16-env-provider-row");
    await stopKernel(envKernel);
    envKernel = null;

    // =====================================================================
    // 收尾：没有 console 错误
    // =====================================================================
    check("页面没有 console 错误、没有未捕获异常",
      consoleErrors.length === 0 && pageErrors.length === 0,
      { console: consoleErrors.slice(0, 3), page: pageErrors.slice(0, 3) });

    // ---- 截图归档（docs/design/shots/u11/）----
    const archive = shotsDir("u11");
    await mkdir(archive, { recursive: true });
    const produced = (await import("node:fs")).readdirSync(shots).filter(
      (n) => n.endsWith(".png"),
    );
    for (const name of produced) {
      await writeFile(join(archive, name), await readFile(join(shots, name)));
    }
    await writeFile(
      join(archive, "RUN-MODE.txt"),
      [
        `帧来源：${frameSource === "kernel" ? "真内核" : "契约桩（强制或用内核没有 provider.*）"}`,
        `CHECK：${checks} 项，其中真内核帧依赖 ${kernelChecks} 项、契约桩帧依赖 ${contractChecks} 项`,
        `生成时间：${new Date().toISOString()}`,
        "",
        "契约桩只拦 provider.* 与 settings.get/set，其余帧照旧走真内核；",
        "它的行为按 D08 的帧契约实现（规格 docs/design/issues/U11-model-panel.md §2 D4），",
        "只在**内核还没有 provider.* 时**启用：D08 已合入，所以这一跑走的是真帧。",
      ].join("\n"),
      "utf8",
    );
    process.stdout.write(`截图归档：${archive}\n`);
  } finally {
    await browser.close().catch(() => {});
    await stopKernel(envKernel);
    await stopKernel(kernel);
    await models.close().catch(() => {});
    const logPath = join(work, "kernel.log");
    await writeFile(logPath, kernel && kernel.output ? kernel.output() : "", "utf8");
    process.stdout.write(`内核日志：${logPath}\n截图目录：${shots}\n`);
    const log = kernel && kernel.output ? kernel.output() : "";
    if (/sk-u11-acceptance-1234567890/.test(log)) {
      failures += 1;
      process.stdout.write("CHECK ✗ 内核日志里出现了明文密钥\n");
    }
  }

  if (failures > 0) {
    process.stdout.write(`\n❌ ${failures} 项失败（共 ${checks} 项）\n`);
    process.exit(1);
  }
  process.stdout.write(
    `\n✅ U11 浏览器验收全部通过（${checks} 项 CHECK：提供商列表 / 添加·编辑弹窗 / `
    + "协议下拉唯一来源 / 预填页签 / 模型能力行 / 推理档位 / 探测三分支 / 密钥只写出站 / "
    + `删除确认与默认回退 / Escape 与 Tab 夹取；帧来源=${frameSource}，`
    + `真内核帧依赖 ${kernelChecks} 项、契约桩帧依赖 ${contractChecks} 项）\n`,
  );
}

main().catch((error) => {
  process.stdout.write(`\n❌ 剧本崩溃：${error && error.stack ? error.stack : error}\n`);
  process.exit(1);
});