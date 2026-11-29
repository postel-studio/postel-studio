"""R02 · purity of the runtime package and its single IO boundary (R02-A7/D8).

R01 declared the package pure in prose and registered it in ``scripts/gate-layers.py``. R02 adds a
wire adapter, so the property has to stay *true* rather than get weaker:

* the pure modules still import no IO / network / upper layer;
* ``openai_chat.py`` is the **only** runtime file that imports the network stack, and it is
  registered separately in the layer gate (network allowed only there, upper layers still banned);
* importing ``postel_studio.runtime`` does not drag the wire adapter (and with it the HTTP stack)
  into a process that only wanted the contracts.
"""

from __future__ import annotations

import ast
import importlib.util
import subprocess
import sys
from collections.abc import Iterable
from pathlib import Path
from typing import cast

REPO_ROOT = Path(__file__).resolve().parents[1]
RUNTIME_DIR = REPO_ROOT / "src" / "postel_studio" / "runtime"
TOOLS_DIR = RUNTIME_DIR / "tools"
TOOLS_MODULES = frozenset(
    {
        "__init__.py",
        "types.py",
        "schema.py",
        "workspace.py",
        "process.py",
        "fs.py",
        "exec.py",
        "git.py",
        "registry.py",
    }
)
TOOLS_PACKAGE = "postel_studio.runtime.tools"
GATE_LAYERS = REPO_ROOT / "scripts" / "gate-layers.py"

# R02 D8: the runtime files that must stay pure, and the one file allowed to speak HTTP.
# R05 adds `approvals.py` (gate + parking channel): it decides and it parks, but it must not touch
# storage, the network, a process or the tools package — the store, the resolver and the clock are
# injected. That is what keeps `import postel_studio.runtime` capability-free.
PURE_MODULES = frozenset(
    {
        "__init__.py",
        "contract.py",
        "events.py",
        "stub.py",
        "providers.py",
        "registry.py",
        "fake.py",
        "loop.py",
        "approvals.py",
        # R06: the store seam, the transcript codec, the compaction planner and the session
        # orchestration. The only IO binding of the slice is `storage/run_store.py`.
        "store.py",
        "transcript.py",
        "compaction.py",
        "session.py",
        "retry.py",
    }
)
IO_MODULES = frozenset({"openai_chat.py"})

NETWORK_MODULES: tuple[str, ...] = (
    "socket",
    "ssl",
    "http",
    "urllib",
    "urllib3",
    "requests",
    "httpx",
    "aiohttp",
    "websockets",
)
FORBIDDEN_IO: tuple[str, ...] = (
    *NETWORK_MODULES,
    "os",
    "pathlib",
    "shutil",
    "sqlite3",
    "subprocess",
    "tempfile",
)
FORBIDDEN_UPPER: tuple[str, ...] = (
    "postel_studio.api",
    "postel_studio.web",
    "postel_studio.storage",
    "postel_studio.gitops",
    "postel_studio.agent",
    "postel_studio.orchestrator",
    "postel_studio.candidates",
    "postel_studio.diagnostics",
    "fastapi",
    "starlette",
    "uvicorn",
)
WIRE_ADAPTER_MODULE = "postel_studio.runtime.openai_chat"


def _runtime_files() -> set[str]:
    return {path.name for path in RUNTIME_DIR.glob("*.py")}


def _imported_modules(path: Path) -> list[tuple[int, str]]:
    """Every imported module path, with ``from x import y`` expanded to ``x.y`` like the gate."""
    tree = ast.parse(path.read_text(encoding="utf-8"), filename=str(path))
    out: list[tuple[int, str]] = []
    for node in ast.walk(tree):
        if isinstance(node, ast.ImportFrom) and node.module:
            out.append((node.lineno, node.module))
            out.extend(
                (node.lineno, f"{node.module}.{alias.name}")
                for alias in node.names
                if alias.name != "*"
            )
        elif isinstance(node, ast.Import):
            out.extend((node.lineno, alias.name) for alias in node.names)
    return out


def _match(module: str, prefixes: Iterable[str]) -> str | None:
    for prefix in prefixes:
        if module == prefix or module.startswith(prefix + "."):
            return prefix
    return None


def _tools_files() -> set[str]:
    return {path.name for path in TOOLS_DIR.glob("*.py")}


def test_every_runtime_file_is_classified() -> None:
    """A new runtime file must be classified here: silence is how an IO file would escape."""
    assert _runtime_files() == set(PURE_MODULES | IO_MODULES)
    # R04: the tools subpackage is the second IO boundary and is classified file by file.
    assert _tools_files() == set(TOOLS_MODULES)


def test_pure_modules_import_no_io() -> None:
    """R02-A7: contract/events/stub/providers/registry/fake import no IO, network or upper layer."""
    problems: list[str] = []
    for name in sorted(PURE_MODULES):
        for lineno, module in _imported_modules(RUNTIME_DIR / name):
            match = _match(module, FORBIDDEN_IO)
            if match is not None:
                problems.append(f"{name}:{lineno} imports IO module {module} (matched {match})")
            match = _match(module, FORBIDDEN_UPPER)
            if match is not None:
                problems.append(f"{name}:{lineno} imports upper layer {module} (matched {match})")
            if _match(module, (WIRE_ADAPTER_MODULE,)) is not None:
                problems.append(f"{name}:{lineno} imports the wire adapter {module}")
    assert problems == []


def test_openai_chat_is_the_only_network_capable_runtime_file() -> None:
    """R02-A7/D8: network capability exists in exactly one registered runtime file."""
    network_capable = {
        name
        for name in _runtime_files()
        if any(
            _match(module, NETWORK_MODULES) for _, module in _imported_modules(RUNTIME_DIR / name)
        )
    }
    assert network_capable == set(IO_MODULES)
    # Non-vacuous: the adapter really does import the HTTP stack (not just "some file").
    adapter_imports = {module for _, module in _imported_modules(RUNTIME_DIR / "openai_chat.py")}
    assert "urllib.request" in adapter_imports
    assert "http.client" in adapter_imports


def test_adapter_imports_no_upper_layer() -> None:
    """The wire adapter is IO, not architecture: it still may not import api/web/storage/etc."""
    problems = [
        f"openai_chat.py:{lineno} imports {module}"
        for lineno, module in _imported_modules(RUNTIME_DIR / "openai_chat.py")
        if _match(module, FORBIDDEN_UPPER) is not None
    ]
    assert problems == []


def test_package_import_does_not_load_the_wire_adapter() -> None:
    """D8: `import postel_studio.runtime` must not pull the HTTP stack via the adapter."""
    probe = (
        "import sys\n"
        "import postel_studio.runtime  # noqa: F401\n"
        f"print({WIRE_ADAPTER_MODULE!r} in sys.modules)\n"
    )
    result = subprocess.run(
        [sys.executable, "-c", probe],
        cwd=REPO_ROOT,
        capture_output=True,
        text=True,
        check=False,
        timeout=60,
    )
    assert result.returncode == 0, result.stderr
    assert result.stdout.strip() == "False", result.stdout
    # Positive control: an explicit import does load it (so the probe is not vacuous).
    probe_adapter = (
        "import sys\n"
        f"import {WIRE_ADAPTER_MODULE}\n"
        "print('http.client' in sys.modules and 'urllib.request' in sys.modules)\n"
    )
    loaded = subprocess.run(
        [sys.executable, "-c", probe_adapter],
        cwd=REPO_ROOT,
        capture_output=True,
        text=True,
        check=False,
        timeout=60,
    )
    assert loaded.returncode == 0, loaded.stderr
    assert loaded.stdout.strip() == "True", loaded.stdout


def _tools_imports() -> dict[str, list[tuple[int, str]]]:
    return {name: _imported_modules(TOOLS_DIR / name) for name in sorted(TOOLS_MODULES)}


def test_tools_package_is_the_second_io_boundary() -> None:
    """R04-A10/D1: fs + process capability exists only in the registered tools files.

    * no tools file imports the network stack, an upper layer, sqlite or the wire adapter;
    * the **only** file that imports ``subprocess`` is ``process.py`` (the one shell);
    * ``schema.py`` is pure: it imports neither ``pathlib``/``os``/``subprocess`` nor IO at all.
    """
    problems: list[str] = []
    subprocess_importers: list[str] = []
    for name, imports in _tools_imports().items():
        for lineno, module in imports:
            if _match(module, FORBIDDEN_UPPER) is not None:
                problems.append(f"tools/{name}:{lineno} imports upper layer {module}")
            if _match(module, NETWORK_MODULES) is not None:
                problems.append(f"tools/{name}:{lineno} imports network module {module}")
            if _match(module, ("sqlite3",)) is not None:
                problems.append(f"tools/{name}:{lineno} imports sqlite3")
            if _match(module, (WIRE_ADAPTER_MODULE,)) is not None:
                problems.append(f"tools/{name}:{lineno} imports the wire adapter")
            if _match(module, ("subprocess",)) is not None:
                subprocess_importers.append(name)
    assert problems == []
    assert subprocess_importers == ["process.py"]
    schema_imports = [module for _, module in _tools_imports()["schema.py"]]
    for forbidden in ("pathlib", "os", "subprocess", "tempfile", "socket"):
        assert not any(_match(module, (forbidden,)) for module in schema_imports), forbidden
    # Positive control: the process shell really does own the subprocess capability.
    process_imports = [module for _, module in _tools_imports()["process.py"]]
    assert "subprocess" in process_imports


def test_package_import_does_not_load_the_tools_package() -> None:
    """R04-A10/D1: ``import postel_studio.runtime`` must not pull fs/process capability in."""
    probe = (
        "import sys\n"
        "import postel_studio.runtime  # noqa: F401\n"
        f"print({TOOLS_PACKAGE!r} in sys.modules)\n"
    )
    result = subprocess.run(
        [sys.executable, "-c", probe],
        cwd=REPO_ROOT,
        capture_output=True,
        text=True,
        check=False,
        timeout=60,
    )
    assert result.returncode == 0, result.stderr
    assert result.stdout.strip() == "False", result.stdout
    probe_tools = (
        "import sys\n"
        f"import {TOOLS_PACKAGE}\n"
        "print('pathlib' in sys.modules and 'subprocess' in sys.modules)\n"
    )
    loaded = subprocess.run(
        [sys.executable, "-c", probe_tools],
        cwd=REPO_ROOT,
        capture_output=True,
        text=True,
        check=False,
        timeout=60,
    )
    assert loaded.returncode == 0, loaded.stderr
    assert loaded.stdout.strip() == "True", loaded.stdout


def _gate_layers_dict() -> dict[str, tuple[str, ...]]:
    spec = importlib.util.spec_from_file_location("r02_gate_layers", GATE_LAYERS)
    assert spec is not None and spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return cast(dict[str, tuple[str, ...]], module.LAYERS)


def test_gate_layer_registration_covers_every_runtime_file() -> None:
    """R02-A7: every runtime file is registered; the adapter is registered *as* the IO exception."""
    layers = _gate_layers_dict()
    for name in sorted(_runtime_files()):
        rel = f"runtime/{name}"
        assert rel in layers, f"{rel} is not registered in scripts/gate-layers.py"
    # The adapter may import network modules but still may not import any upper layer.
    adapter_forbidden = layers["runtime/openai_chat.py"]
    assert _match("urllib.request", adapter_forbidden) is None
    assert _match("postel_studio.api", adapter_forbidden) is not None
    # Pure runtime files forbid the network stack in the gate too (defence in depth, D8).
    for name in sorted(PURE_MODULES):
        forbidden = layers[f"runtime/{name}"]
        assert _match("urllib.request", forbidden) is not None
        assert _match(WIRE_ADAPTER_MODULE, forbidden) is not None
    # R04: every tools file is registered, and the boundary is expressed in the gate as well.
    for name in sorted(TOOLS_MODULES):
        rel = f"runtime/tools/{name}"
        assert rel in layers, f"{rel} is not registered in scripts/gate-layers.py"
        forbidden = layers[rel]
        assert _match("postel_studio.api", forbidden) is not None
        assert _match("urllib.request", forbidden) is not None
        assert _match(WIRE_ADAPTER_MODULE, forbidden) is not None
    assert _match("subprocess", layers["runtime/tools/process.py"]) is None
    assert _match("subprocess", layers["runtime/tools/schema.py"]) is not None
