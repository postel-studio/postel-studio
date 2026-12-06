"""U21b · the 轨迹 pane's **source shape** (issue #145, spec §2/§3/§7).

These assertions read the page module's text on purpose: the thing worth pinning is that the
dispatcher has **no** "unknown kind → drop it" path and that every step kind the kernel can send is
declared. A browser run would prove the rows look right; only the source shape can prove no kind
can silently disappear (the `thinking.delta` accident: 1 304 rows, never rendered).
"""

from __future__ import annotations

import re

from postel_studio.runtime.events import EVENT_TYPES
from postel_studio.web.assets import trace

#: The two synthesised kinds (U21a §4.2). Everything else in a step list is a persisted event.
SYNTHETIC_KINDS = frozenset({"model.request", "model.response"})


def _declared_kinds() -> set[str]:
    """`TRACE_STEP_KINDS` out of the page module (a JS literal, parsed, not imported)."""
    text = trace.SCRIPT
    start = text.index("var TRACE_STEP_KINDS = [")
    body = text[start : text.index("];", start)]
    return set(item.group(1) for item in re.finditer(r'"([^"]+)"', body))


def test_the_pane_declares_every_step_kind_the_kernel_can_send() -> None:
    """A new runtime event must make the page say something about it (spec §3).

    This is the reverse of "silently skip what you do not know": the list here is compared with
    the kernel's **closed** registry, so adding `EVENT_TYPES[kind]` without touching the page turns
    this red instead of shipping an invisible step kind (the `thinking.delta` accident, 1 304 rows).
    """
    declared = _declared_kinds()
    kernel = set(EVENT_TYPES)
    missing = (kernel | SYNTHETIC_KINDS) - declared
    assert not missing, f"页面没有登记这些步骤种类：{sorted(missing)}"
    assert set(declared) == kernel | SYNTHETIC_KINDS


def test_the_step_dispatcher_always_falls_back_to_a_generic_row() -> None:
    """No branch may drop a step: the dispatcher's last statement is the generic renderer."""
    text = trace.SCRIPT
    start = text.index("function trStepRow(step) {")
    end = text.index("\n  }", start)
    body = text[start:end]
    statements = [
        line.strip()
        for line in body.split("\n")[1:]
        if line.strip() and not line.strip().startswith("//")
    ]
    assert statements[-1].startswith("return trGenericRow("), statements[-1]
    # And nothing in the dispatcher is allowed to "skip" a step.
    assert "return null" not in body
    assert "continue" not in body


def test_the_generic_row_renders_the_type_name_itself() -> None:
    """An unknown kind is titled with its own `type` (spec §3), not with a translation."""
    text = trace.SCRIPT
    start = text.index("function trGenericRow(step, gloss, payload) {")
    body = text[start : text.index("\n  }", start)]
    assert "String((step && step.type) || " in body
    assert "trDetailRow(kind, kind," in body
    assert "未登记" in text  # unregistered kinds are labelled as such in the row meta


def test_the_page_never_builds_html_out_of_model_output() -> None:
    """Answers, thinking and tool output are untrusted text: `textContent` only (U02's rule)."""
    assert ".innerHTML" not in trace.SCRIPT
    assert ".outerHTML" not in trace.SCRIPT
    assert "insertAdjacentHTML" not in trace.SCRIPT


def test_the_honest_states_are_written_down() -> None:
    """Every state in spec §7 has its sentence in the page (no blank panel anywhere)."""
    for sentence in (
        "这个 Bot 还没有回合",
        "这次运行没有输入快照（v14 之前的运行）",
        "这次运行没有留下步骤",
        "读不到轨迹",
        "读不到这次运行的步骤",
        "内核未连接",
        "导出被截断",
        "还没有决定",
    ):
        assert sentence in trace.SCRIPT, sentence


def test_the_export_reaches_the_page_as_a_blob_download() -> None:
    """Spec §5.4: the frame returns text, the page hands it to the browser's download."""
    assert 'request("trajectory.export"' in trace.SCRIPT
    assert "new Blob(" in trace.SCRIPT
    assert "link.download = filename" in trace.SCRIPT
    assert "URL.createObjectURL" in trace.SCRIPT
    assert "URL.revokeObjectURL" in trace.SCRIPT
    assert '"trajectory-" + trSlug(' in trace.SCRIPT
    # No filesystem language: the page never names a directory for the export.
    for forbidden in ("~/.postel", "/exports", "exportPath", "filePath"):
        assert forbidden not in trace.SCRIPT, forbidden


def test_the_pane_is_wired_into_the_bot_panel() -> None:
    """One tab, one empty pane, one `case` — nothing else in chat.py (write-scope discipline)."""
    from tests.page_source import page_source

    page = page_source()
    assert 'data-rtab="trace"' in page
    assert 'data-rpane="trace"' in page
    assert 'id="rp-trace"' in page
    assert 'if (which === "trace") { renderTracePane(surface, bot, pane); return; }' in page
    assert "function renderTracePane(" in page
    # The style block is assembled into the page (it lives in trace.py, not in shell.py).
    from postel_studio.web.assets.sections import SECTIONS

    assert trace.STYLE in SECTIONS
    assert trace.SCRIPT in SECTIONS
    # Style goes right after the head (the HTML parser files an "after head" `<style>` into the
    # head), i.e. before the single `<body>` open tag.
    from postel_studio.web.assets import shell

    assert SECTIONS[0] is shell.HEAD
    assert SECTIONS[1] is trace.STYLE
    assert "<body" not in trace.STYLE and "</head>" not in trace.STYLE
    assert SECTIONS.index(trace.SCRIPT) > SECTIONS.index(shell.SCRIPT)


def test_the_thinking_row_is_its_own_collapsed_row() -> None:
    """Spec §2: reasoning is a *different* row and it starts closed — the first time it is shown.

    1 304 `thinking.delta` rows existed in one real thread and the product never displayed a
    single one; the row must therefore be visible in the timeline (not folded into the answer)
    and closed by default (reasoning is long, and the answer is what the reader came for).
    """
    text = trace.SCRIPT
    # The answer row starts closed too, but with a peek: the first TRACE_ANSWER_CHARS characters.
    assert "var TRACE_ANSWER_CHARS = 200;" in text
    answer_start = text.index("function trAnswerRow(buffer) {")
    answer_body = text[answer_start : text.index("\n  }", answer_start)]
    assert 'text.slice(0, TRACE_ANSWER_CHARS) + "…"' in answer_body
    # Thinking: its own renderer, and it is created **closed** (`false` is the `open` argument).
    thinking_start = text.index("function trThinkingRow(buffer) {")
    thinking_body = text[thinking_start : text.index("\n  }", thinking_start)]
    assert 'trDetailRow("thinking.delta", "思考"' in thinking_body
    assert "text, false)" in thinking_body
    # …and it looks different on purpose: its own selector, not a colour on a shared row.
    assert '.tr-step[data-step-type="thinking.delta"]' in trace.STYLE


def test_the_pane_style_uses_tokens_not_hardcoded_colours() -> None:
    """Parity §20/§21's rule: colours come from `:root` tokens, in both themes."""
    import re

    literals = re.findall(r"#[0-9a-fA-F]{3,8}\b|rgb\([^)]*\)|hsl\([^)]*\)", trace.STYLE)
    assert literals == [], f"样式里出现了硬编码色值：{literals}"
    for line in trace.STYLE.split("\n"):
        stripped = line.strip()
        if not stripped.startswith((".tr-", "}", "/*")):
            continue
        for declaration in (
            "color:",
            "background:",
            "border-color:",
            "border-top:",
            "border-left:",
            "border-right:",
            "border-bottom:",
        ):
            if declaration not in stripped or "var(--" in stripped:
                continue
            # `border-top: 0` / `border-top: 1px solid var(--…)` — a bare width is not a colour.
            value = stripped.split(declaration, 1)[1].strip()
            if not re.search(r"(?:solid|dashed|dotted|double)", value):
                continue
            raise AssertionError(f"没有取 token 的声明：{stripped}")
