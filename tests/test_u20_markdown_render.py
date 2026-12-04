"""U20 · the P0: a Markdown answer that contains inline code lost everything but its last part.

`renderChatMarkdown` used to hand the host straight to `u04RenderMarkdown`, whose first statement is
`host.textContent = ""`. `body_model` splits a body not only on fenced blocks but on **inline** code
too — a real answer of 2 156 chars came back as **243 parts** — so rendering part by part wiped the
bubble 242 times and left `结构。` on screen. The database was always correct; only the page lied.

Measured on a real thread (bot `dd`, thread `…D82VDY`): seq 12 body 2156 chars / 243 parts rendered
as 3 chars; seq 14 body 1957 chars / 173 parts rendered as 5.
"""

from __future__ import annotations

from pathlib import Path

PAGE = Path(__file__).resolve().parents[1] / "src" / "postel_studio" / "web" / "assets.py"


def _js() -> str:
    return PAGE.read_text(encoding="utf-8")


def test_render_chat_markdown_never_clears_its_host() -> None:
    """The renderer appends; it must not be able to wipe what is already in the bubble."""
    js = _js()
    start = js.index("function renderChatMarkdown(host, text) {")
    body = js[start : start + 900]
    assert 'var scratch = document.createElement("div");' in body
    assert "u04RenderMarkdown(scratch, text);" in body, (
        "rendering must target a scratch node — rendering into the host clears it"
    )
    assert "host.appendChild(scratch.firstChild)" in body


def test_a_body_without_mention_chips_is_rendered_once_as_a_whole() -> None:
    """No chips to place ⇒ one pass over the whole body, not one pass per part.

    Per-part rendering is also visually wrong for inline code: every text fragment became its own
    block, so a sentence containing `` `code` `` was broken into three paragraphs.
    """
    js = _js()
    start = js.index("function renderBodyModel(host, model, raw, options) {")
    body = js[start : start + 1800]
    assert "var hasMention = false;" in body
    assert "if (markdown && !hasMention) {" in body
    assert "renderChatMarkdown(host, dropMarkerText(raw));" in body


def test_the_marker_chip_path_still_exists() -> None:
    """U03/D27: a Bot's body may carry mentions, and those must stay chips, not text."""
    js = _js()
    start = js.index("function renderBodyModel(host, model, raw, options) {")
    body = js[start : start + 2600]
    assert (
        'if (part.kind === "mention") { host.appendChild(mentionChipFor(part)); continue; }' in body
    )
