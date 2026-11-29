"""A01 的机械硬约束：运行路径里**不允许**再有 ACP。

A01 的验收句里最容易被"口头保证"掉的一条是「no ACP import remains in the runtime path」。
所以它在这里被拆成三条**可执行**断言：

1. `src/postel_studio/agent/` 这个包（ACP stdio 客户端 + 会话工厂 + 通道登记）真的不存在了；
2. 运行路径上的每个源文件**解析 AST**后没有 import 任何 ACP 模块（不是 grep 注释/文档）；
3. 在一个干净子进程里 import 内核的 app 之后，`sys.modules` 里没有 ACP 痕迹——这是"boot 不
   加载 ACP"的运行时证据，而不只是"源码看起来没有"。

第 2 条的源根来自**已加载的包**（`postel_studio.__file__`），因此反向注入改副本源码时本文件
也会读到被改坏的副本（`tests/test_reverse_checks.py` 的两条 A01 注入依赖这一点）。
"""

from __future__ import annotations

import ast
import subprocess
import sys
from pathlib import Path

import postel_studio

PACKAGE = Path(postel_studio.__file__).resolve().parent
REPO_ROOT = PACKAGE.parents[1]

#: 运行路径 = 把一次 Bot 任务派出去并执行的入口与装配层。
RUNTIME_PATH_FILES: tuple[str, ...] = (
    "orchestrator.py",
    "runner.py",
    "run_spec.py",
    "diagnostics.py",
    "api/app.py",
    "api/agents.py",
    "api/gateway.py",
    "api/server.py",
)
#: 被禁止的模块前缀（del 掉的包）与关键字（任何名字里带 acp 的模块）。
FORBIDDEN_PREFIXES: tuple[str, ...] = ("postel_studio.agent",)
FORBIDDEN_TOKEN = "acp"


def _imported_modules(path: Path) -> list[tuple[int, str]]:
    """`(行号, 模块名)`：`import x` 与 `from x import y` 都展开（gate-layers 同款口径）。"""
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


def _is_acp_import(module: str) -> bool:
    if module == FORBIDDEN_PREFIXES[0] or module.startswith(FORBIDDEN_PREFIXES[0] + "."):
        return True
    return any(FORBIDDEN_TOKEN in part.lower() for part in module.split("."))


def test_agent_package_is_gone() -> None:
    """`agent/` 包与其中三个文件（acp_client / gate / registry）都被删除。"""
    assert not (PACKAGE / "agent").exists(), "ACP 包还在：src/postel_studio/agent/"
    for name in ("acp_client.py", "gate.py", "registry.py"):
        assert not (PACKAGE / "agent" / name).exists()
    stragglers = [path for path in PACKAGE.rglob("*.py") if "acp" in path.name.lower()]
    assert stragglers == [], f"还有 ACP 命名源文件：{stragglers}"


def test_runtime_path_source_has_no_acp_imports() -> None:
    """运行路径上没有任何 ACP import（AST 级，不是 grep 注释）。"""
    for relative in RUNTIME_PATH_FILES:
        path = PACKAGE / relative
        assert path.is_file(), f"运行路径文件不见了：{relative}"
        bad = [(line, module) for line, module in _imported_modules(path) if _is_acp_import(module)]
        assert bad == [], f"{relative} 还在 import ACP：{bad}"


def test_whole_package_has_no_acp_imports() -> None:
    """更宽的口径：整个包都不许 import ACP（`acp-legacy` 只是历史**字符串值**）。"""
    problems: list[str] = []
    for path in sorted(PACKAGE.rglob("*.py")):
        for line, module in _imported_modules(path):
            if _is_acp_import(module):
                problems.append(f"{path.relative_to(PACKAGE)}:{line} → {module}")
    assert problems == [], "包内仍有 ACP import：\n" + "\n".join(problems)


def _boot_probe(tmp_path: Path, extra: str) -> subprocess.CompletedProcess[str]:
    """在干净子进程里 import 内核并执行 `extra`（POSTEL_HOME 指向 tmp）。"""
    import os

    env = dict(os.environ)
    env["POSTEL_HOME"] = str(tmp_path / "postel-home")
    for name in ("POSTEL_API_KEY", "DEEPSEEK_API_KEY", "OPENAI_API_KEY"):
        env.pop(name, None)
    code = f"from postel_studio.api.app import create_app\napp = create_app()\n{extra}\n"
    return subprocess.run(
        [sys.executable, "-c", code],
        cwd=REPO_ROOT,
        env=env,
        capture_output=True,
        text=True,
        check=False,
        timeout=120,
    )


def test_app_boot_loads_no_acp_module(tmp_path: Path) -> None:
    """boot 之后 `sys.modules` 里没有 ACP 模块（运行时不加载，而不只是源码没有）。"""
    result = _boot_probe(
        tmp_path,
        "import sys\n"
        "bad = sorted(m for m in sys.modules if 'acp' in m.lower() "
        "or m == 'postel_studio.agent')\n"
        "print('BAD', bad)",
    )
    assert result.returncode == 0, result.stderr[-2000:]
    assert "BAD []" in result.stdout, result.stdout[-1000:]


def test_app_boots_without_model_credentials(tmp_path: Path) -> None:
    """没有模型凭据也能 boot：`/api/health` 是 ok（凭据只在 run 时解析，A01-A2）。"""
    result = _boot_probe(
        tmp_path,
        "from fastapi.testclient import TestClient\n"
        "client = TestClient(app)\n"
        "response = client.get('/api/health')\n"
        "print('STATUS', response.status_code, response.json()['status'])",
    )
    assert result.returncode == 0, result.stderr[-2000:]
    assert "STATUS 200 ok" in result.stdout, result.stdout[-1000:]
