"""U04-S44 · the Forks subpage: three states keyed on the frame's `capability` string.

The frame half lives in `tests/test_u04s44_forks.py`; this module owns the served page bytes — the
exact copy of each state, the "not forked yet" sentence only after a real zero-fork answer, and
the fork link that never takes a hostile `url` into `href`.

Spec: `docs/design/issues/U04s44-forks.md` §2.
"""

from __future__ import annotations

from postel_studio.api import errors
from postel_studio.web import assets


def _page() -> str:
    return assets.render_index(
        version="0.5.0",
        api_version="1",
        state_root="/tmp/state",
        handshake_ticket="t" * 64,
        ws_path="/gateway/x",
        error_text=errors.ERROR_TEXT,
        unknown_code_text=errors.UNKNOWN_CODE_TEXT,
    )


def _js(page: str) -> str:
    start = page.index("<script>\n(function () {")
    end = page.index("</script>", start)
    return page[start:end]


# ---------------------------------------------------------------------------
# 2 · The page: three states, one source of truth
# ---------------------------------------------------------------------------


def test_the_page_has_the_three_state_nodes_and_the_exact_copy() -> None:
    page = _page()
    assert 'id="ins-forks"' in page
    assert 'id="forks-box"' in page and 'data-source="repo.forks"' in page
    assert 'id="forks-unsupported"' in page
    assert 'id="forks-empty"' in page
    # unsupported: the copy G10/ruled-deviation rows pinned, now naming the real owner
    assert "这个适配器不暴露 fork 列表" in page
    assert "G08" in page and "forks_read" in page and "listForks" in page
    # supported + zero: the reference sentence is allowed **only** as a read result
    assert "该仓库还没有被 fork。" in page
    assert "这是平台的答案，不是缺帧" in page
    # a retry-able error state (the fourth, not one of the three claims)
    assert 'id="forks-error"' in page


def test_the_three_states_are_keyed_on_capability_alone() -> None:
    """No second boolean: `supported` comes from `capability`; the empty copy waits for it."""
    js = _js(_page())
    assert 'u04Forks.supported = u04Forks.capability === "forks_read";' in js
    assert 'request("repo.forks", { repoId: repoId }' in js
    # the "not forked yet" node can only be opened when the read happened AND returned nothing
    assert 'u04Set("forks-empty", !(supported && rows === 0));' in js
    # the unsupported node is the negative of the same flag
    assert 'u04Set("forks-unsupported", supported);' in js
    # and the page survives a failed read without pretending either claim
    assert 'u04Error("forks", err, u04LoadForks);' in js


def test_fork_rows_render_owner_name_relative_time_and_a_safe_link() -> None:
    page = _page()
    js = _js(page)
    assert 'title.textContent = String(fork.owner || "—") + "/" + String(fork.name || "—");' in js
    assert 'meta.textContent = "fork 于 " + u04Relative(fork.createdAt);' in js
    # the link is built from the *safe* helper, never from the raw URL
    assert "function u04ForkHref(url)" in js
    assert "u04SafeOriginHref(url)" in js
    assert "open.href = href;" in js
    assert "open.href = String(fork.url" not in js


def test_a_hostile_fork_url_never_reaches_href() -> None:
    """`javascript:`, `data:` and `ssh:` are not openable pages; the row falls back to text."""
    page = _page()
    js = _js(page)
    # only web URLs survive the helper (`javascript:` is already refused by u04SafeOriginHref)
    assert 'return /^https?:\\/\\//i.test(safe) ? safe : "";' in js
    # and the fallback really omits the attribute
    assert 'var open = document.createElement(href ? "a" : "span");' in js
    assert 'open.textContent = "地址不可打开";' in js


def test_the_next_page_is_offered_only_when_the_frame_says_so() -> None:
    page = _page()
    js = _js(page)
    assert 'id="forks-more-btn"' in page
    assert 'u04Set("forks-more", !(supported && !!u04Forks.nextCursor));' in js
    assert 'request("repo.forks", { repoId: repoId, cursor: cursor }' in js
    # a continuation appends; it never replaces what the first page already showed
    assert "u04Forks.rows = u04Forks.rows.concat(payload.forks);" in js
