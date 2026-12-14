#!/usr/bin/env node
/*
 * u30_update_probe.mjs — U30: execute the REAL `settings.UPDATE_SCRIPT` under a stub DOM.
 *
 * usage: node u30_update_probe.mjs <settings-update-script.js>
 * output: one JSON line — the initial snapshot and, for each scripted step, the snapshot right
 *         after the click(s) and right after the scripted frame reply.
 *
 * Why not a browser: U30's page contract is "which frame is sent, when, and what the result
 * element says". A tiny DOM stub runs the shipped source in milliseconds; layout/pixels and the
 * real click are proven separately by tools/acceptance/u07_settings.mjs (real Chrome).
 */

import { readFileSync } from "node:fs";
import vm from "node:vm";

function makeEl(id, initialText, initialState) {
  return {
    id,
    textContent: initialText || "",
    hidden: false,
    disabled: false,
    dataset: initialState ? { state: initialState } : {},
    attrs: {},
    handlers: {},
    setAttribute(name, value) { this.attrs[name] = String(value); },
    removeAttribute(name) { delete this.attrs[name]; },
    addEventListener(type, handler) {
      if (!this.handlers[type]) { this.handlers[type] = []; }
      this.handlers[type].push(handler);
    },
    click() {
      // A disabled button does not dispatch click in a real DOM — mirror that here.
      if (this.disabled) { return; }
      for (const handler of this.handlers.click || []) { handler({ target: this }); }
    },
  };
}

const button = makeEl("st-update-check");
const result = makeEl("st-update-result",
  "点「检查更新」时才会联网查一次；不后台轮询，也不自动安装。", "idle");
const command = makeEl("st-update-command");
command.hidden = true;
const byId = {
  "st-update-check": button,
  "st-update-result": result,
  "st-update-command": command,
};
const documentStub = {
  getElementById(id) { return Object.prototype.hasOwnProperty.call(byId, id) ? byId[id] : null; },
};

const frames = [];
let pending = null;
let nextId = 0;
let disconnected = false;

const context = {
  document: documentStub,
  settingsErrorText(code) { return "错误文案[" + String(code) + "]"; },
  request(method, params, done) {
    if (disconnected) { return null; }
    frames.push({ method, params: JSON.parse(JSON.stringify(params)) });
    pending = done;
    nextId += 1;
    return "c" + nextId;
  },
};
context.globalThis = context;
vm.createContext(context);
vm.runInContext(readFileSync(process.argv[2], "utf8"), context, { filename: "settings-update.js" });

function snapshot(label) {
  return {
    label,
    frames: frames.length,
    lastMethod: frames.length ? frames[frames.length - 1].method : "",
    lastParams: frames.length ? frames[frames.length - 1].params : null,
    text: String(result.textContent),
    state: String(result.dataset.state || ""),
    command: String(command.textContent),
    commandHidden: command.hidden === true,
    disabled: button.disabled === true,
    busy: button.attrs["aria-busy"] || "",
  };
}

function settle(reply) {
  const done = pending;
  pending = null;
  if (!done) { throw new Error("no pending request to settle"); }
  if (Object.prototype.hasOwnProperty.call(reply, "error")) {
    done(String(reply.error), null);
  } else {
    done(null, reply.data);
  }
}

const available = {
  state: "update-available",
  currentVersion: "0.5.0",
  latestVersion: "0.6.0",
  upgradeCommand: "uv tool install --upgrade postel-studio",
  reason: null,
};
const current = {
  state: "up-to-date",
  currentVersion: "0.5.0",
  latestVersion: "0.5.0",
  upgradeCommand: null,
  reason: null,
};
const offline = {
  state: "unknown",
  currentVersion: "0.5.0",
  latestVersion: null,
  upgradeCommand: null,
  reason: "offline",
};
const blocked = {
  state: "unknown",
  currentVersion: "0.5.0",
  latestVersion: null,
  upgradeCommand: null,
  reason: "blocked",
};

/** Each step: click the button (optionally call the handler directly, bypassing disabled),
 *  then settle the pending request with the reply, if any. */
const steps = [
  { label: "available", click: true, guard: true, reply: { data: available } },
  { label: "up-to-date", click: true, reply: { data: current } },
  {
    label: "up-to-date-without-version",
    click: true,
    reply: { data: { state: "up-to-date", currentVersion: "0.5.0", latestVersion: "" } },
  },
  { label: "unknown-offline", click: true, reply: { data: offline } },
  { label: "unknown-blocked", click: true, reply: { data: blocked } },
  { label: "frame-error", click: true, reply: { error: "INTERNAL" } },
  { label: "unknown-state", click: true, reply: { data: { state: "weird" } } },
  {
    label: "missing-command",
    click: true,
    reply: { data: { state: "update-available", latestVersion: "0.6.0", upgradeCommand: "" } },
  },
  {
    label: "missing-latest",
    click: true,
    reply: { data: { state: "update-available", upgradeCommand: "uv tool install --upgrade x" } },
  },
  {
    label: "unknown-reason",
    click: true,
    reply: { data: { state: "unknown", reason: "cosmic-ray" } },
  },
  { label: "not-ready", click: true, disconnected: true },
  { label: "recovers", click: true, reply: { data: available } },
];

const report = { initial: snapshot("initial"), steps: [] };
for (const step of steps) {
  if (step.disconnected) { disconnected = true; }
  const entry = {
    label: step.label,
    afterClick: null,
    afterReply: null,
  };
  if (step.click) { button.click(); }
  if (step.guard) {
    // Bypass the disabled attribute: the module's own in-flight flag must also drop the call.
    vm.runInContext("checkForUpdate()", context);
  }
  entry.afterClick = snapshot(step.label + ":after-click");
  if (step.reply) {
    settle(step.reply);
    entry.afterReply = snapshot(step.label + ":after-reply");
  }
  report.steps.push(entry);
  if (step.disconnected) { disconnected = false; }
}

process.stdout.write(JSON.stringify(report) + "\n");
