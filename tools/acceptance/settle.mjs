/*
 * settle.mjs — "等状态落定再取样"的两个共用等待（U09b / T117–T120 那一族）。
 *
 * 为什么需要它：老的 `s*` 验收脚本在**握手完成**时就开始断言面板文案：
 *
 *     await page.waitForFunction(() => repos.dataset.state === "ready");   // ← 只是 WS 连上了
 *     const initial = await snapshot(page);                                 // ← 各面板还写着「正在连接内核…」
 *
 * `#repos[data-state=ready]` 由连接状态直接置上，而面板文案要等第一轮 `repo.list` /
 * `repo.get` 回来才换。机器一忙（D29 扫描里 27 个脚本连着跑、或 CI 共享 runner），取样就落在
 * 两者之间——那是**脚本的竞态**，不是产品没渲染（06-pitfalls T118/T119，U09b 规格 §2.4）。
 *
 * 纪律：这里只等"信号真的落地"，**不替断言判断正确文案**。等超时仍然是红：产品真的不渲染，
 * 这些 waiter 就会抛 `TimeoutError`，脚本照样红——只是红得诚实（"一直没落定"而不是"我抢在中间看了一眼"）。
 */

/** 面板里「连接中」的两种文案（产品 assets.py 的 reset* 系列）。 */
const PENDING = ["正在连接内核", "正在加载"];

/**
 * 等这些 `#<id>` 状态节点的文案不再是「连接中/加载中」。
 * 只用于**该脚本马上要断言的**面板；不传 id 就什么也不等。
 */
export async function waitStateSettled(page, ids, { timeout = 15000 } = {}) {
  await page.waitForFunction((wanted) => {
    const nodes = wanted.map((id) => document.getElementById(id)).filter(Boolean);
    return nodes.length === wanted.length && nodes.every((node) => {
      const text = node.textContent || "";
      return text.trim().length > 0 && !text.includes("正在连接内核") && !text.includes("正在加载");
    });
  }, { timeout }, ids);
}

/**
 * 等"连接后的第一轮 `renderRepos` 完成"。空列表的完成信号是 `#repo-empty` 从 hidden 变可见
 * （产品 `repoEmpty.hidden = list.length !== 0` 是渲染的最后一步）；非空列表的完成信号是左栏
 * 真的有行。两种都覆盖，所以绑定前/绑定后都能用。
 */
export async function waitReposRendered(page, { timeout = 15000 } = {}) {
  await page.waitForFunction(() => {
    const repos = document.getElementById("repos");
    if (!repos || repos.dataset.state !== "ready") return false;
    const empty = document.getElementById("repo-empty");
    const rows = document.querySelectorAll("#repo-list li[data-repo-id]");
    return (empty && empty.hidden === false) || rows.length > 0;
  }, { timeout });
}

/**
 * 等左栏 Bot 列表里真的出现这个 Bot 行。
 *
 * 新建 Bot 的请求被接受时表单就收起了，但列表要等 `bot.list` 回来才重画（产品的表单提交
 * 另发一次 `loadBots()`）。旧写法「表单收起 → 立刻 find 行」于是会在机器忙时抛
 * `找不到 <name> 行`（U09b 里 s17/s18 就这么红过）。
 */
export async function waitBotRow(page, name, { timeout = 15000 } = {}) {
  await page.waitForFunction((wanted) => {
    const panel = document.getElementById("bots");
    if (!panel || panel.dataset.state !== "ready") return false;
    return Array.from(document.querySelectorAll("#bot-list li")).some(
      (node) => ((node.textContent || "").includes(wanted)),
    );
  }, { timeout }, name);
}
