"""R08-A8 · the scheduler's layer discipline is mechanical, not a comment.

Two claims are asserted by parsing the actual source (the same shape as `scripts/gate-layers.py`,
but a second independent lock, because a gate that is never exercised is a gate that rots):

* ``scheduler/`` does not import ``sqlite3``/``subprocess`` or any upper layer — SQL lives in
  ``storage/run_queue.py`` and the runtime is reached only through `domain`/`runtime.contract`
  types;
* ``storage/run_queue.py`` stays at the storage layer: it may import ``storage.db``,
  ``storage.paths`` and pure ``domain`` modules, and nothing above (runtime/api/web/gitops/...).

The real import graph is also checked by `scripts/gate-layers.py` in `check.sh`; this test fails
with a readable message when someone "just" adds an import to make a test pass.
"""

from __future__ import annotations

import ast
from pathlib import Path

import pytest

PACKAGE = Path(__file__).resolve().parents[1] / "src" / "postel_studio"
SCHEDULER_FILES = (PACKAGE / "scheduler" / "__init__.py", PACKAGE / "scheduler" / "runs.py")
RUN_QUEUE = PACKAGE / "storage" / "run_queue.py"

_SCHEDULER_FORBIDDEN = (
    "sqlite3",
    "subprocess",
    "postel_studio.api",
    "postel_studio.web",
    "postel_studio.gitops",
    "postel_studio.agent",
    "postel_studio.orchestrator",
    "postel_studio.candidates",
    "postel_studio.diagnostics",
    "postel_studio.memory",
    "postel_studio.remote",
    "postel_studio.security",
)
_RUN_QUEUE_FORBIDDEN = (
    "postel_studio.api",
    "postel_studio.web",
    "postel_studio.gitops",
    "postel_studio.runtime",
    "postel_studio.agent",
    "postel_studio.orchestrator",
    "postel_studio.candidates",
    "postel_studio.diagnostics",
    "postel_studio.memory",
    "postel_studio.remote",
    "postel_studio.security",
    "subprocess",
)


def _imports(path: Path) -> list[tuple[int, str]]:
    """Expand `from x import y` to `x.y` just like the layer gate does (T14's one-level form)."""
    tree = ast.parse(path.read_text(encoding="utf-8"), filename=str(path))
    found: list[tuple[int, str]] = []
    for node in ast.walk(tree):
        if isinstance(node, ast.ImportFrom) and node.module:
            found.append((node.lineno, node.module))
            found.extend(
                (node.lineno, f"{node.module}.{alias.name}")
                for alias in node.names
                if alias.name != "*"
            )
        elif isinstance(node, ast.Import):
            found.extend((node.lineno, alias.name) for alias in node.names)
    return found


@pytest.mark.parametrize("path", SCHEDULER_FILES, ids=lambda path: path.name)
def test_scheduler_does_not_import_sqlite_or_upper_layers(path: Path) -> None:
    violations = [
        f"{path.name}:{lineno} imports {module}"
        for lineno, module in _imports(path)
        for prefix in _SCHEDULER_FORBIDDEN
        if module == prefix or module.startswith(prefix + ".")
    ]
    assert violations == []


def test_run_queue_stays_at_the_storage_layer() -> None:
    violations = [
        f"run_queue.py:{lineno} imports {module}"
        for lineno, module in _imports(RUN_QUEUE)
        for prefix in _RUN_QUEUE_FORBIDDEN
        if module == prefix or module.startswith(prefix + ".")
    ]
    assert violations == []


def test_scheduler_owns_no_sql_strings() -> None:
    """The policy module must not smuggle SQL back in through a string constant."""
    source = (PACKAGE / "scheduler" / "runs.py").read_text(encoding="utf-8")
    for keyword in ("SELECT ", "INSERT INTO", "UPDATE runs", "DELETE FROM"):
        assert keyword not in source
