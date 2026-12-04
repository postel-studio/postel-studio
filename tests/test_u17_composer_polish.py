"""U17 · what the user asked for after dogfooding: fewer approval clicks, and Markdown that renders.

Two complaints, one user session: 「审批太繁琐」 and 「他自己说的话居然没用 md 渲染」.

Both turned out to be *wiring* gaps rather than missing machinery:

* the kernel already supported `run.approve {scope: "run"}` — `run_allows` in the loop skips the ask
  for the rest of the run — but the card never sent it, so every `exec.run` cost a click;
* `bot.update {approvalMode}` already existed, but the Bot's detail showed the mode as a read-only
  row, so a Bot created as `ask` could never be moved to `auto`;
* and `u04RenderMarkdown` already existed for README, while chat bodies went through a plain-text
  path that only understood what the server had pre-split.

A third defect fell out of the restart check: a 待批 card whose run had been swept to `interrupted`
stayed on screen with live-looking buttons.
"""

from __future__ import annotations

from pathlib import Path

PAGE = Path(__file__).resolve().parents[1] / "src" / "postel_studio" / "web" / "assets.py"


def _page() -> str:
    return PAGE.read_text(encoding="utf-8")


# ---------------------------------------------------------------------------
# 1 · Markdown, for the Bot's words only
# ---------------------------------------------------------------------------


def test_assistant_text_is_rendered_as_markdown() -> None:
    """The final body of a streamed answer goes through the markdown renderer."""
    page = _page()
    assert (
        'renderBodyModel(body, msg.bodyModel, String(msg.body || ""), { markdown: true });' in page
    )
    assert "function renderChatMarkdown(host, text) {" in page
    assert 'host.dataset.md = "1";' in page, (
        "the mark must be on the host so the chat CSS can scope it — and so a user bubble can "
        "never be styled by it"
    )


def test_history_renders_markdown_for_the_bot_and_plain_text_for_the_user() -> None:
    """A user's `*asterisks*` must stay literal: their words are not a document."""
    page = _page()
    assert '{ markdown: String(row.role || "") === "assistant" });' in page


def test_markdown_shares_the_readme_rule_set_instead_of_a_second_one() -> None:
    """One markdown implementation: `renderChatMarkdown` delegates, it does not re-implement.

    U20 changed *where* it delegates to — a scratch node, because rendering straight into the host
    wiped every earlier part of the message — and renamed the argument accordingly.
    """
    page = _page()
    start = page.index("function renderChatMarkdown(host, text) {")
    body = page[start : start + 900]
    assert "u04RenderMarkdown(scratch, text);" in body


# ---------------------------------------------------------------------------
# 2 · The approval card offers the answer that stops the asking
# ---------------------------------------------------------------------------


def test_the_card_sends_the_run_scoped_scope() -> None:
    page = _page()
    assert 'always.textContent = "本回合不再问";' in page
    assert 'always.addEventListener("click", function () { decide("allow", "run"); });' in page
    assert "if (scope) { params.scope = scope; }" in page


def test_the_three_buttons_are_one_decision_site() -> None:
    """Allow / allow-for-the-run / deny must share one `decide()` so they cannot drift apart."""
    page = _page()
    start = page.index('always.textContent = "本回合不再问";')
    block = page[start : start + 1600]
    assert 'allow.addEventListener("click", function () { decide("allow"); });' in block
    assert 'deny.addEventListener("click", function () { decide("deny"); });' in block
    assert block.count("run.approve") == 1


# ---------------------------------------------------------------------------
# 3 · A Bot's approval mode is reachable
# ---------------------------------------------------------------------------


def test_the_bot_panel_lets_the_mode_be_changed() -> None:
    page = _page()
    assert "function botApprovalRow(host, bot) {" in page
    assert 'request("bot.update", { botId: String(bot.botId || ""), approvalMode: next },' in page
    assert "botApprovalRow(body, bot);" in page, (
        "the settings pane must call it — a helper nobody calls is the read-only row again"
    )


def test_the_mode_row_cycles_the_three_values_the_dialog_knows() -> None:
    page = _page()
    assert 'var BOT_APPROVAL_TEXT = { never: "从不询问", auto: "自动", ask: "询问" };' in page
    # the same three values the settings dialog's segmented control offers
    for value in ('data-approval="never"', 'data-approval="auto"', 'data-approval="ask"'):
        assert value in page


# ---------------------------------------------------------------------------
# 4 · A card cannot outlive its run
# ---------------------------------------------------------------------------


def test_a_finished_run_invalidates_its_approval_cards() -> None:
    page = _page()
    assert "function expireApprovalsForRun(surface, runId, reason) {" in page
    assert 'tag.textContent = "已失效";' in page
    assert 'expireApprovalsForRun(surface, String(data.runId || ""),' in page, (
        "the interrupted branch (a kernel restart) is the one the user hit"
    )


def test_replay_ends_by_sweeping_orphan_cards() -> None:
    """History replay must not leave a 待批 card for a run the boot sweep already ended."""
    page = _page()
    assert "function expireOrphanApprovals(surface) {" in page
    assert "expireOrphanApprovals(surface);" in page
    # it runs after the LAST replay page, not during: sweeping early would kill live cards
    start = page.index("function replayThreadEvents(surface) {")
    block = page[start : start + 1400]
    assert block.index("expireOrphanApprovals(surface);") > block.index("replayEntry(surface")


# ---------------------------------------------------------------------------
# 5 · A parked run stays approvable across a reload (U19)
# ---------------------------------------------------------------------------


def test_replay_asks_the_kernel_which_runs_are_still_alive() -> None:
    """The orphan sweep must not decide from the page's transient state.

    It used to compare against `surface.running`, which is empty on a fresh page — so a run that
    really was parked on an approval got marked 「已失效」 on every reload, and the user could no
    longer approve it. The authority is the run's **state**, so the sweep asks for it.
    """
    page = _page()
    start = page.index("function expireOrphanApprovals(surface) {")
    block = page[start : start + 1800]
    assert 'request("run.status", { runId: runId }' in block
    assert "RUN_ACTIVE_STATES[state]" in block, "an active run is adopted, not expired"
    # and it refuses to guess when the answer is missing
    assert "if (err || !data) { return; }" in block
