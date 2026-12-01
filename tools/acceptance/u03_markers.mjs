#!/usr/bin/env node
/*
 * U03 的 marker 层验收：`u03_mentions.mjs` 证明浏览器里「点出来的字」，这里证明**字节**——
 * 以及「这些字节到 GitHub 上什么也不会发生」。
 *
 * 为什么单独一份：清单里 U03-S03/S04/S06/S07 的 Proof 写的是 `run:u03_markers.mjs#…`，
 * 它们不是 DOM 断言（页面根本不参与），而是 Python marker 层与一份**录下来的 GitHub
 * Markdown API 响应**。浏览器脚本跑不了它们，pytest 里也不该起 node——所以这一份只做四件事：
 *
 *   CHECK serialize    一条提及 = `可见名字 + <postel-m-ULID>`，逐字节，且没有 `@`
 *   CHECK bot-prefix   Bot 正文以**恰好一个** `<postel-b-ULID>` 开头；不在 0 位就不是头
 *   CHECK github-noop  同一串字节过 GitHub 的 GFM：没有 user-mention 链接、没有可见 marker
 *                      （`fixtures/gfm_postel_markers.json`，2026-12-01 从真 API 录的）
 *   CHECK trust        README 形状的不可信正文里的 marker 是惰性的（G05 的 parse_comment）
 *
 * 不进项目依赖：只需要本机有 node + 仓库自己的 .venv（没有就 SKIP 并 exit 0，跳过不是通过）。
 * 用法：node tools/acceptance/u03_markers.mjs
 * 退出码：0 = 四条全过或环境不具备而跳过；1 = 有断言失败（`CHECK ✗`）。
 */

import { execFile, execFileSync } from "node:child_process";
import { existsSync, readFileSync } from "node:fs";
import { dirname, join, resolve } from "node:path";
import { fileURLToPath } from "node:url";
import { promisify } from "node:util";

const execFileP = promisify(execFile);
const HERE = dirname(fileURLToPath(import.meta.url));
const REPO_ROOT = resolve(HERE, "..", "..");
const PYTHON = join(REPO_ROOT, ".venv", "bin", "python");
const FIXTURE = join(HERE, "fixtures", "gfm_postel_markers.json");

// 与规格 §2 D1 相同的 ULID / Bot id（写死的字面量，不是从被测代码算出来的）
const ULID = "01J8Z3K4M5N6P7Q8R9S0T1V2W3";
const BOT_ID = `bot_${ULID}`;
const EXPECTED_MENTION_BODY = `请 Reviewer<postel-m-${ULID}> 看一下这个提交。`;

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

function skip(reason) {
  process.stdout.write(`SKIP marker 验收未运行：${reason}\n`);
  process.stdout.write("      这不是失败——本脚本只在本机有 node + 仓库 .venv 时运行。\n");
  process.exit(0);
}

/** Run one Python snippet in the repo venv; returns its JSON stdout. */
async function pythonJson(script, args = []) {
  const { stdout } = await execFileP(PYTHON, ["-c", script, ...args], {
    cwd: REPO_ROOT,
    timeout: 60000,
  });
  return JSON.parse(stdout);
}

async function main() {
  if (!existsSync(PYTHON)) skip(`找不到 ${PYTHON}（先在仓库里跑一次 \`uv sync\`）`);
  try {
    execFileSync(PYTHON, ["-c", "print('ok')"], { cwd: REPO_ROOT, timeout: 20000 });
  } catch {
    skip(`仓库的 .venv 起不来：${PYTHON}`);
  }
  if (!existsSync(FIXTURE)) skip(`缺少录制的 GitHub fixture：${FIXTURE}`);

  // -------------------------------------------------------------------------
  // #serialize —— U03-S03：一条提及的字节
  // -------------------------------------------------------------------------
  const serialize = await pythonJson(`
import json
from postel_studio.markers import CodePart, MentionPart, MessageDoc, TextPart, serialize
body = serialize(MessageDoc(parts=(
    TextPart("请 "), MentionPart(${JSON.stringify(ULID)}, "Reviewer"), TextPart(" 看一下这个提交。"),
)))
print(json.dumps({"body": body, "atCount": body.count("@")}, ensure_ascii=False))
`);
  check("U03-S03 serialize：一条提及 = 可见名字 + `<postel-m-ULID>`，逐字节且无 `@`",
    serialize.body === EXPECTED_MENTION_BODY && serialize.atCount === 0,
    { got: serialize.body, expected: EXPECTED_MENTION_BODY, at: serialize.atCount });

  // 序列化器拒绝「紧贴文本」的提及（否则解析出来的可见名字会变成「请Reviewer」）
  const glued = await pythonJson(`
import json
from postel_studio.markers import MentionPart, MessageDoc, TextPart, serialize
try:
    serialize(MessageDoc(parts=(TextPart("请"), MentionPart(${JSON.stringify(ULID)}, "Reviewer"))))
    print(json.dumps({"raised": False}))
except ValueError as exc:
    print(json.dumps({"raised": True, "message": str(exc)[:120]}, ensure_ascii=False))
`);
  check("U03-S03 serialize（分隔）：拒绝紧贴文字的提及（分隔空格是语义，不是排版）", glued.raised === true, glued);

  // 围栏里的 marker 是字面量：解析器不产生 mention
  const fenced = await pythonJson(`
import json
from postel_studio.markers import MentionSegment, parse_body
body = "看这段：\\n\\\`\\\`\\\`\\nReviewer<postel-m-${ULID}>\\n\\\`\\\`\\\`\\n就这样。"
parsed = parse_body(body, honoured=True)
print(json.dumps({
  "mentions": len([s for s in parsed.segments if isinstance(s, MentionSegment)]),
  "visibleIsBody": parsed.visible_text() == body,
}, ensure_ascii=False))
`);
  check("U03-S05 code-span：围栏内的 marker 不解析，正文逐字保留", fenced.mentions === 0 && fenced.visibleIsBody === true, fenced);

  // -------------------------------------------------------------------------
  // #bot-prefix —— U03-S04：Bot 正文的标记就是首字节
  // -------------------------------------------------------------------------
  const botPrefix = await pythonJson(`
import json
from postel_studio.markers import MentionPart, MessageDoc, TextPart, bot_marker, parse_body, serialize
marker = bot_marker(${JSON.stringify(ULID)})
body = serialize(MessageDoc(bot_id=${JSON.stringify(ULID)}, parts=(TextPart("收到，开始改。"),)))
parsed = parse_body(body, honoured=True)
user_body = serialize(MessageDoc(parts=(TextPart("no marker at all"),)))
misplaced = parse_body("x" + marker + "y", honoured=True)
print(json.dumps({
  "marker": marker,
  "body": body,
  "startsWith": body.startswith(marker),
  "count": body.count(marker),
  "parsedBot": None if parsed.bot is None else parsed.bot.bot_id,
  "parsedBotStart": None if parsed.bot is None else parsed.bot.marker_start,
  "userHasBot": parse_body(user_body, honoured=True).bot is not None,
  "misplacedIsHeader": misplaced.bot is not None,
}, ensure_ascii=False))
`);
  check("U03-S04 bot-prefix：Bot 正文以**恰好一个** `<postel-b-ULID>` 开头（偏移 0）",
    botPrefix.startsWith === true && botPrefix.count === 1
      && botPrefix.parsedBot === ULID && botPrefix.parsedBotStart === 0, botPrefix);
  check("U03-S04 bot-prefix（0 位）：没有头 = 用户消息；头不在 0 位就不是头（doc 14 §3）",
    botPrefix.userHasBot === false && botPrefix.misplacedIsHeader === false, botPrefix);

  // -------------------------------------------------------------------------
  // #github-noop —— U03-S06：同一串字节过 GFM，什么也不会发生
  // -------------------------------------------------------------------------
  const fixture = JSON.parse(readFileSync(FIXTURE, "utf8"));
  const samples = fixture.samples;
  const mention = samples.mention_visible_name_plus_marker;
  const atCase = samples.at_before_marker_would_be_wrong;
  const control = samples.plain_user_mention_control;
  check("U03-S06 github-noop：fixture 是本条提及的**真**字节（不是手写的样例）",
    mention.input === EXPECTED_MENTION_BODY, { input: mention.input });
  check("U03-S06 github-noop（无链接）：提及渲染成纯名字：没有 user-mention 链接、没有可见 marker",
    mention.html.indexOf("user-mention") < 0
      && mention.html.indexOf("<postel-") < 0
      && mention.html.indexOf("Reviewer") >= 0
      && mention.html.indexOf("@") < 0, { html: mention.html });
  // 对照：`@Reviewer<marker>` 这种形状**会**在 GitHub 上 ping 一个真人 —— 所以 @ 绝不出现
  check("U03-S06 github-noop（对照）：`@Name<marker>` 会造出 user-mention 链接（这就是不许发 @ 的原因）",
    atCase.html.indexOf("user-mention") >= 0 && control.html.indexOf("user-mention") >= 0,
    { atCase: atCase.html.slice(0, 80) });
  check("U03-S06 github-noop（Bot 头）：在 GitHub 上是不可见的（doc 14 §1）",
    samples.bot_body_header.html === "<p>收到，开始改。</p>", samples.bot_body_header);
  check("U03-S06 github-noop（围栏）：围栏内的 marker 在 GitHub 上原样显示（所以那边也不能当提及）",
    samples.marker_inside_fenced_code.html.indexOf("postel-m-") >= 0,
    { html: samples.marker_inside_fenced_code.html.slice(0, 90) });

  // -------------------------------------------------------------------------
  // #trust —— U03-S07：不可信正文里的 marker 是惰性的
  // -------------------------------------------------------------------------
  const trust = await pythonJson(`
import json
from postel_studio.markers import CommentRef, MentionSegment, parse_comment

class Lookup:
    def __init__(self, trusted): self.trusted = trusted
    def is_trusted(self, *, account_id, platform_comment_id):
        return self.trusted.get((account_id, platform_comment_id), False)

body = "请 Reviewer<postel-m-${ULID}> 看一下。"
trusted = CommentRef(account_id="acc_1", platform_comment_id="c_1")
untrusted = CommentRef(account_id="acc_1", platform_comment_id="c_readme")
lookup = Lookup({("acc_1", "c_1"): True})
def mentions(parsed):
    return [s.bot_id for s in parsed.segments if isinstance(s, MentionSegment)]
ok = parse_comment(lookup, trusted, body)
foreign = parse_comment(lookup, untrusted, body)
print(json.dumps({
  "trusted": mentions(ok),
  "untrusted": mentions(foreign),
  "untrustedVisible": foreign.visible_text(),
  "untrustedMarkerGone": "<postel-" not in foreign.visible_text(),
}, ensure_ascii=False))
`);
  check("U03-S07 trust（可信）：我们记录过的评论：marker 是提及",
    Array.isArray(trust.trusted) && trust.trusted.length === 1 && trust.trusted[0] === ULID, trust);
  check("U03-S07 trust（不可信）：README / 别人粘贴的正文：marker 像未知 HTML 一样消失，不留 chip",
    Array.isArray(trust.untrusted) && trust.untrusted.length === 0
      && trust.untrustedMarkerGone === true, trust);

  if (failures > 0) {
    process.stdout.write(`\n❌ U03 marker 验收：${checks - failures}/${checks} 通过\n`);
    process.exit(1);
  }
  process.stdout.write(`\n✅ U03 marker 验收全部通过（${checks} 条 CHECK）\n`);
}

main().catch((error) => {
  process.stdout.write(`\n💥 验收脚本自身出错：${error && error.stack ? error.stack : error}\n`);
  process.exit(1);
});