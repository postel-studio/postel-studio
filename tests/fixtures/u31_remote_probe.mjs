#!/usr/bin/env node
/*
 * u31_remote_probe.mjs — U31：在**真源码**上跑页面模块（不是复制一份逻辑）。
 *
 * 用法：node u31_remote_probe.mjs <submission-script.js> '<scenario-json>'
 *
 * 为什么不用浏览器：U31 的断言全部是「模块在给定数据下建了什么、发了哪些帧」，
 * 不涉及布局/像素；一个 ~100 行的 DOM 桩就够，而且跑得快（真浏览器留给 U05 的验收）。
 * 脚本把 `web/assets/submission.py` 的 SCRIPT **原文**放进 vm 上下文，然后：
 *   1. 用 scenario 决定 repo.get 的两个字段（remoteKind / capabilities）；
 *   2. 调 `u05RenderRemote()`，读回远端块与三个按钮的 enabled/disabled 与原因；
 *   3. 点一次（或两次同步点）某个动作，记录 `request` 收到的帧；
 *   4. 用 `reply` / `error` 结束在途请求，读回状态行与 textarea（草稿是否保留）。
 * 输出一行 JSON。任何异常都以非零退出并把栈打在 stderr。
 */

import { readFileSync } from "node:fs";
import vm from "node:vm";

function makeEl(tag) {
  const el = {
    tagName: String(tag || "div").toUpperCase(),
    children: [],
    parentNode: null,
    className: "",
    textContent: "",
    hidden: false,
    disabled: false,
    title: "",
    value: "",
    type: "",
    min: "",
    step: "",
    rows: 0,
    placeholder: "",
    dataset: {},
    style: {},
    attrs: {},
    handlers: {},
    setAttribute(name, value) { this.attrs[name] = String(value); },
    getAttribute(name) {
      return Object.prototype.hasOwnProperty.call(this.attrs, name) ? this.attrs[name] : null;
    },
    appendChild(child) { child.parentNode = this; this.children.push(child); return child; },
    insertBefore(child, ref) {
      child.parentNode = this;
      const index = this.children.indexOf(ref);
      if (index < 0) { this.children.push(child); } else { this.children.splice(index, 0, child); }
      return child;
    },
    removeChild(child) {
      const index = this.children.indexOf(child);
      if (index >= 0) { this.children.splice(index, 1); }
      child.parentNode = null;
      return child;
    },
    addEventListener(type, handler) {
      if (!this.handlers[type]) { this.handlers[type] = []; }
      this.handlers[type].push(handler);
    },
    click() {
      const list = this.handlers.click || [];
      for (const handler of list) { handler({ target: this }); }
    },
    classList: { add() {}, remove() {}, contains() { return false; } },
    closest() { return null; },
    querySelector() { return null; },
  };
  return el;
}

function fail(message, code = 1) {
  process.stderr.write(String(message) + "\n");
  process.exit(code);
}

const [scriptPath, scenarioJson] = process.argv.slice(2);
if (!scriptPath || !scenarioJson) {
  fail("usage: u31_remote_probe.mjs <script.js> '<scenario-json>'", 2);
}
const scenario = JSON.parse(scenarioJson);

const container = makeEl("div");
const refusal = makeEl("div");
container.appendChild(refusal);
const byId = { "sub-refusal": refusal };

const documentStub = {
  getElementById(id) { return Object.prototype.hasOwnProperty.call(byId, id) ? byId[id] : null; },
  createElement(tag) { return makeEl(tag); },
  createTextNode(text) { return { textContent: String(text) }; },
  querySelector() { return null; },
};

const frames = [];
let pending = null;
const context = {
  document: documentStub,
  console,
  setTimeout,
  clearTimeout,
  isFinite,
  Number,
  String,
  Array,
  Math,
  JSON,
  // 页面里由别的模块声明/提供的全局（repo.py / shell.py / motion.py 的对应物）
  u04Repo: null,
  selectedRepoId: "repo_1",
  u04Number(value) { const n = Number(value); return Number.isFinite(n) ? n : 0; },
  u04Redact(value) { return String(value); },
  u04Initial(name) { return String(name || "?").slice(0, 1).toUpperCase(); },
  toast() {},
  applyRepoTab() {},
  errorText(code) {
    const text = {
      INVALID_PARAMS: "参数不合法，检查一下再试",
      PERMISSION_DENIED: "没有权限",
      REPO_NOT_BOUND: "仓库或 PR 不存在",
      ALREADY_EXISTS: "这个对象已经存在",
      BUSY: "服务端忙，稍后再试",
      ADAPTER_UNAVAILABLE: "内核找不到 Git 或 Agent 命令",
      REMOTE_AUTH: "远程账号需要重新授权（令牌缺失、过期或无效）",
      INTERNAL: "内核内部错误",
    };
    return text[String(code)] || "未登记的错误码";
  },
  request(method, params, done) {
    frames.push({ method, params: JSON.parse(JSON.stringify(params)) });
    pending = done;
    return "c1";
  },
};
context.globalThis = context;
vm.createContext(context);
vm.runInContext(readFileSync(scriptPath, "utf8"), context, { filename: "submission.js" });

context.u04Repo = {
  remoteKind: scenario.remoteKind || "local",
  capabilities: scenario.capabilities || [],
  defaultBranch: "main",
  reviewPolicy: "manual",
};
context.selectedRepoId = "repo_1";
context.u05.detail = {
  submission: { submissionId: "sub_1", repoId: "repo_1", botId: "bot_1", state: "in_review" },
  rounds: [], comments: [], policy: {},
};

context.u05RenderRemote();

const box = container.children.find((child) => child.className === "remote-review") || null;
const report = {
  block: box ? "present" : "absent",
  buttons: [],
  disabled: [],
  reason: "",
  status: "",
  draft: "",
  frames,
};
if (box) {
  const buttons = box.children.filter(
    (child) => String(child.className).split(/\s+/).includes("btn"),
  );
  report.buttons = buttons.map((button) => String(button.textContent));
  report.disabled = buttons.map((button) => button.disabled === true);
  const reason = box.children.find((child) => child.className === "reason");
  report.reason = reason && !reason.hidden ? String(reason.textContent) : "";
  const status = box.children.find(
    (child) => child.getAttribute("data-source") === "repo.review.submit",
  );
  const textarea = box.children.find((child) => child.tagName === "TEXTAREA");
  const number = box.children.find((child) => child.tagName === "INPUT");

  if (scenario.number !== undefined && number) { number.value = String(scenario.number); }
  if (scenario.body !== undefined && textarea) { textarea.value = String(scenario.body); }

  const labels = { approve: "批准", request_changes: "请求修改", comment: "评论" };
  const target = scenario.click
    ? buttons.find((button) => String(button.textContent) === labels[scenario.click])
    : null;
  if (target) {
    target.click();
    if (scenario.twice) { target.click(); }
  }

  if (scenario.reply !== undefined && pending) {
    const done = pending;
    pending = null;
    done(null, scenario.reply);
  }
  if (scenario.error !== undefined && pending) {
    const done = pending;
    pending = null;
    done(String(scenario.error), null);
  }

  report.status = status ? String(status.textContent) : "";
  report.draft = textarea ? String(textarea.value) : "";
}

process.stdout.write(JSON.stringify(report) + "\n");