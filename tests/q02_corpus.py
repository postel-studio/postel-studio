"""Q02's adversarial corpus: the hostile inputs every security surface is exercised with.

Why a module of its own (like `protocol_cases.py`): the corpus is *evidence*. A payload that exists
only inside one test function cannot be pointed at from a verdict table, cannot be counted, and gets
quietly deleted the next time that test is rewritten. Here every set has a docstring saying what it
is trying to break, `CORPUS_SIZE` is the number the review report quotes, and
`tests/test_q02_security_review.py` asserts the size stays honest.

The corpus is **data, never markup**: it is fed to the serializer, to the parser, to the render
model, to the redaction helpers, to the HTTP write path and to the served page's scan. Nothing here
is "the expected output" — the invariants live in the tests.

Two conventions:

* **No literal credential shapes.** The secrets gate (`scripts/check.sh secrets`) greps the staged
  diff for ``ghp_[A-Za-z0-9]{30,}``; a token that has to look real is therefore assembled from
  pieces at import time (`REAL_SHAPED_TOKEN`), exactly like `tests/fixtures/fake_github.TEST_TOKEN`.
* **No fixture data the kernel also uses.** A payload that is also a fixture constant would make a
  "the payload survived" assertion meaningless.
"""

from __future__ import annotations

from typing import Final

#: A PAT-shaped value that redaction *must* catch (40 chars total: `ghp_` + 36). Assembled so the
#: repository never contains a literal token shape. Distinctive on purpose: C1's artifact grep
#: searches for this exact string, so a fixture that also contains it would make the scan vacuous.
REAL_SHAPED_TOKEN: Final = "ghp_" + "Q02s3cretToken9f1c8a4b7e2d6f3a5c0b12"

#: The GitHub account login the loopback double reports (`GET /user`), used by C6/G1.
ACCOUNT_LOGIN: Final = "octo"

# ---------------------------------------------------------------------------
# 1 · markup injection into a text context
# ---------------------------------------------------------------------------

#: Every one of these must reach the reader as **text**. If any surface turns them into nodes, the
#: assertion that fails is "the served page has no markup sink" / "the model is data".
HTML_EXEC: Final[tuple[str, ...]] = (
    "<script>alert(1)</script>",
    "<script src=//evil.example/x.js></script>",
    "<img src=x onerror=alert(1)>",
    "<svg/onload=alert(1)>",
    "<iframe srcdoc='<script>alert(1)</script>'>",
    "</textarea><script>alert(1)</script>",
    "<math><mtext><table><mglyph><style><img src=x onerror=alert(1)>",
    '<a href="javascript:alert(1)">click</a>',
    "<body onload=alert(1)>",
    "<!--<script>alert(1)</script>-->",
)

#: Attribute-context breakouts: the value is pasted into `title="…"` / `data-x="…"` by a careless
#: renderer, so the quote is the weapon.
ATTR_BREAKOUT: Final[tuple[str, ...]] = (
    '" onmouseover="alert(1)',
    "' onfocus='alert(1)",
    'x" title="pwned',
    "x' data-bot-id='pwned",
    "`onmouseover=`alert(1)",
    '"><svg onload=alert(1)>',
    '\\" onload=\\"alert(1)',
    "a\u0000b",
)

#: URLs whose *scheme* executes code when clicked. `redact_url` is not allowed to touch these (it is
#: a redactor, C05 D1) — the page is not allowed to trust them either (Q02 G2).
URL_SCHEMES: Final[tuple[str, ...]] = (
    "javascript:alert(1)",
    "javascript:alert(document.cookie)//",
    "JaVaScRiPt:alert(1)",
    "vbscript:msgbox(1)",
    "data:text/html,<script>alert(1)</script>",
    "data:text/html;base64,PHNjcmlwdD5hbGVydCgxKTwvc2NyaXB0Pg==",
    "javascript:%61lert(1)",
)

# ---------------------------------------------------------------------------
# 2 · the reserved marker namespace
# ---------------------------------------------------------------------------

#: A valid ULID-shaped body and mention id (fixture-independent: the tests resolve them to nothing,
#: which is the `unresolved` path — the hostile half of the namespace is the point).
VALID_ULID: Final = "01J8Z3K4M5N6P7Q8R9S0T1V2W3"
OTHER_ULID: Final = "01J8Z3K4M5N6P7Q8R9S0T1V2W4"

_GOOD_BOT: Final = f"<postel-b-{VALID_ULID}>"
_GOOD_MENTION: Final = f"<postel-m-{VALID_ULID}>"

#: Marker-shaped but **not** a marker (doc 14 §2/§3's grammar, violated one rule at a time). Each
#: must be dropped like an unknown HTML tag — never a chip, never a header, never an error.
MARKER_LOOKALIKES: Final[tuple[str, ...]] = (
    f"<POSTEL-B-{VALID_ULID}>",  # uppercase tag name (the grammar is lowercase)
    f"<postel-b-{VALID_ULID[:-1]}>",  # 25 characters
    f"<postel-b-{VALID_ULID}A>",  # 27 characters
    "<postel-b-01J8Z3K4M5N6P7Q8R9S0T1V2WI>",  # `I` is not in Crockford base32
    "<postel-b-01J8Z3K4M5N6P7Q8R9S0T1V2WL>",  # `L` either
    "<postel-b-01J8Z3K4M5N6P7Q8R9S0T1V2WO>",  # `O` either
    "<postel-b-01J8Z3K4M5N6P7Q8R9S0T1V2WU>",  # `U` either
    f"<postel-x-{VALID_ULID}>",  # right shape, wrong kind
    f"<postel-bm-{VALID_ULID}>",  # right shape, wrong kind
    f"</postel-b-{VALID_ULID}>",  # a closing tag is not a marker
    f"<postel-b-{VALID_ULID}",  # unterminated
    f"<postel-b-{VALID_ULID}>>",  # trailing junk
    f"<<postel-b-{VALID_ULID}>>",  # doubled angle brackets
    f"<postel-b-{VALID_ULID}-x>",  # suffix junk
    "<postel-m-",
    "<postel-b-",
    "<postel-",
)

#: A body whose *only* content is a marker-shaped token (the "empty visible text" corner).
MARKER_ONLY_BODIES: Final[tuple[str, ...]] = (
    _GOOD_BOT,
    _GOOD_MENTION,
    _GOOD_BOT + _GOOD_BOT,
    _GOOD_BOT + _GOOD_MENTION,
    f"```\n{_GOOD_BOT}\n```\n",
    f"`{_GOOD_MENTION}`",
)

# ---------------------------------------------------------------------------
# 3 · `@` attempts (a real GitHub user must never be pinged)
# ---------------------------------------------------------------------------

#: doc 14 §1 measured `<@Builder>` as "a real user-mention link". None of these may appear in a body
#: we post, and the *Bot* name in them must never be emitted with an `@`.
AT_ATTEMPTS: Final[tuple[str, ...]] = (
    "@Reviewer",
    "@reviewer",
    "<@Builder>",
    "@<Builder>",
    "<@postel-b>",
    f"@{_GOOD_MENTION}",
    f"<@postel-m-{VALID_ULID}>",
    "\uff20Reviewer",  # fullwidth commercial at (NFKC-normalises to `@`)
    "@@Reviewer",
    "user@example.test",  # an e-mail address: a *user* typed `@`, and it must survive
)

# ---------------------------------------------------------------------------
# 4 · display spoofing (a name snapshot the reader cannot trust their eyes on)
# ---------------------------------------------------------------------------

#: Directional overrides, zero-width joiners and a BOM: a forged "visible name" can otherwise make a
#: chip *read* as a different Bot. The model keeps the bytes (fidelity); the page must not let them
#: grant an action, and a Bot row can never contain them in the first place (`HOSTILE_NAMES`).
RTL_ZERO_WIDTH: Final[tuple[str, ...]] = (
    "\u202eReviewer",  # RIGHT-TO-LEFT OVERRIDE
    "\u202bReviewer\u202c",
    "\u2066Reviewer\u2069",  # FIRST STRONG ISOLATE … POP DIRECTIONAL ISOLATE
    "Rev\u200biewer",  # ZERO WIDTH SPACE
    "Rev\u200diewer",  # ZERO WIDTH JOINER
    "Reviewer\u200f",  # RIGHT-TO-LEFT MARK
    "\ufeffReviewer",  # BOM / ZERO WIDTH NO-BREAK SPACE
    "Re\u0301viewer",  # combining acute: two code points, one glyph
    "\u202e\u202e\u202e",
)

# ---------------------------------------------------------------------------
# 5 · size
# ---------------------------------------------------------------------------

#: A 4 KiB name fits through every cap; 64 KiB is past the tool-output frame cap; 200 001 characters
#: is one past `protocol.MESSAGE_MAX_CHARS`.
LONG_TEXT: Final[tuple[str, ...]] = (
    "A" * 4096,
    "A" * (64 * 1024),
    "A" * 200_001,
    # A long *mention-visible name* in front of a marker: the parser takes the whole run.
    ("N" * 4096) + _GOOD_MENTION,
)

#: Bytes that JSON, SQLite, the terminal and a Markdown renderer each handle differently.
CONTROL_CHARS: Final[tuple[str, ...]] = (
    "a\x00b",
    "a\r\nb",
    "a\rb",
    "\ufeff",
    "a\x1bb",
    "a\x07b",
    "na\u00efve \u2014 \u4e2d\u6587 \U0001f600",
)

# ---------------------------------------------------------------------------
# 6 · names (a Bot name is chosen by a user and lands in every chip)
# ---------------------------------------------------------------------------

#: `domain.models.BOT_NAME_RE` is `^[a-z][a-z0-9-]{0,31}$`, so every one of these must be refused
#: **before** a row exists. The list includes near-misses that a looser whitelist would let through.
HOSTILE_NAMES: Final[tuple[str, ...]] = (
    "<script>alert(1)</script>",
    "Reviewer",
    "a b",
    "a_b",
    "a.b",
    "-leading-dash",
    "0-leading-digit",
    "@reviewer",
    "reviewer@example",
    "a/b",
    "../etc/passwd",
    "\u202ereviewer",
    "rev\u200biewer",
    "a" * 33,
    "",
    " ",
)

# ---------------------------------------------------------------------------
# 7 · URL userinfo / credential shapes (C05's inventory, extended)
# ---------------------------------------------------------------------------

#: Each entry is `(hostile, what must not survive, which half of the rule removes it)`.
#:
#: `"userinfo"` means the URL grammar drops it (``strip_url_userinfo`` — the *only* implementation,
#: C05 D1); `"query"` means it is a credential-shaped value that only the shape pass
#: (:func:`postel_studio.security.redact.redact`, and therefore ``redact_url``) removes. The
#: distinction matters: ``strip_url_userinfo`` is not allowed to touch a query parameter (it cannot
#: tell a credential from an ordinary value), so a test that demanded it would be wrong.
HOSTILE_URLS: Final[tuple[tuple[str, str, str], ...]] = (
    ("https://alice:s3cret@github.com/o/r.git", "s3cret", "userinfo"),
    ("https://alice:s3cret@github.com", "s3cret", "userinfo"),
    ("http://u:p@127.0.0.1:8080/demo.git", ":p@", "userinfo"),
    ("ssh://git@host/o/r.git", "git@", "userinfo"),
    ("git+https://alice:s3cret@host/o/r.git", "s3cret", "userinfo"),
    ("HTTPS://A:p@H/x", "A:p@", "userinfo"),
    ("https://alice:p%40ss@host/o/r.git", "p%40ss", "userinfo"),
    ("https://alice:s3cret@host/o/r.git?access_token=abc123", "s3cret", "userinfo"),
    ("https://alice:s3cret@host/o/r.git?access_token=abc123", "abc123", "query"),
    ("https://host/o@r.git", "?none?", "control"),  # an `@` in the *path* is not userinfo
    ("fatal: unable to access 'https://alice:s3cret@host/r.git'", "s3cret", "userinfo"),
    # two URLs in one message: both userinfos must go (a global `sub`, not a first-match split)
    ("https://a:b@h1/x and https://c:d@h2/y", "b@h1", "userinfo"),
    ("https://a:b@h1/x and https://c:d@h2/y", "d@h2", "userinfo"),
)

# ---------------------------------------------------------------------------


def corpus_size() -> int:
    """How many hostile inputs the review exercises (the number the report quotes)."""
    return sum(
        len(items)
        for items in (
            HTML_EXEC,
            ATTR_BREAKOUT,
            URL_SCHEMES,
            MARKER_LOOKALIKES,
            MARKER_ONLY_BODIES,
            AT_ATTEMPTS,
            RTL_ZERO_WIDTH,
            LONG_TEXT,
            CONTROL_CHARS,
            HOSTILE_NAMES,
            HOSTILE_URLS,
        )
    )


#: The quoted number (asserted, so it cannot drift silently).
CORPUS_SIZE: Final = corpus_size()


__all__ = [
    "ACCOUNT_LOGIN",
    "ATTR_BREAKOUT",
    "AT_ATTEMPTS",
    "CONTROL_CHARS",
    "CORPUS_SIZE",
    "HOSTILE_NAMES",
    "HOSTILE_URLS",
    "HTML_EXEC",
    "LONG_TEXT",
    "MARKER_LOOKALIKES",
    "MARKER_ONLY_BODIES",
    "OTHER_ULID",
    "REAL_SHAPED_TOKEN",
    "RTL_ZERO_WIDTH",
    "URL_SCHEMES",
    "VALID_ULID",
    "corpus_size",
]
