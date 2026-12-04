"""Shared anchors for the reverse-injection family modules.

`_target_test` and `_RUNTIME_VERSION_LITERAL` used to live at the top of
`tests/test_reverse_checks.py`; entries in several families need them, so they moved
here (and the runner imports them from here too) when C06 split the tuple.
"""

from __future__ import annotations


def _current_runtime_version() -> str:
    """The version this tree claims — read, never written down.

    Q05 #2 injects a disagreement between the runtime number and the wheel's. Pinning the anchor
    to a literal (`0.3.0`) made the injection silently vanish on the next release: the anchor
    matched nothing and the harness reported "0 hits". Reading the value keeps the injection alive
    across bumps, which is what it is for.
    """
    import postel_studio

    return postel_studio.__version__


_RUNTIME_VERSION_LITERAL = f'__version__ = "{_current_runtime_version()}"'


def _target_test(name: str, *, file: str = "test_bind") -> str:
    """被测测试的节点 id。

    缺省在 `tests/test_bind.py`（S3 的验收文件）；S4 的分支列表注入指向
    `tests/test_branches.py`，S7 的工作区注入指向 `tests/test_worktree.py`。
    """
    return f"tests/{file}.py::{name}"
