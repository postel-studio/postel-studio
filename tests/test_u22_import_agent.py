"""U22 · 导入智能体（`bot.import.inspect` / `bot.import`）：纯规则 + 真状态根 + 真文件。

三层证据，和规格 `docs/design/issues/U22-import-agent.md` §3 一一对应：

1. **纯部分**（不碰状态根）：名字推导/收边/32 字符、撞名后缀（大小写不敏感、含墓碑）、
   文件探测（`charter.md` 优先于 `AGENTS.md`）、256 KiB 上限、UTF-8 拒绝、预览截断。
2. **帧**（真 `state.db` + 真记忆目录 + 真 `atomic_write`）：`bot.import` 建出的 Bot 的 charter
   与源文件**逐字节相同**、身份固定 worker/L1、`defaultApprovalMode` 继承设置；第二次导入
   得到 `name-2`。
3. **拒绝与回滚**：四种坏输入一律 `INVALID_PARAMS` 且盘上零字节；charter 写失败 / 落库失败
   都把刚建的目录树删掉，`bots` 表里没有行。
"""

from __future__ import annotations

from pathlib import Path

import pytest

from postel_studio.api import frames
from postel_studio.api.import_rpc import ImportRpc
from postel_studio.api.protocol_store import SettingsStore
from postel_studio.domain.protocol import Settings
from postel_studio.domain.state import StateError
from postel_studio.importer import (
    MAX_CHARTER_BYTES,
    ImportRefusedError,
    inspect_payload,
    plan_import,
    preview_of,
    read_source,
    sanitize_name,
    unique_name,
)
from postel_studio.storage import db as state_db
from postel_studio.storage import paths
from postel_studio.storage.db import BotStore

# ---------------------------------------------------------------------------
# 纯部分
# ---------------------------------------------------------------------------


def test_sanitize_name_slugs_the_directory_basename() -> None:
    assert sanitize_name("My Agent") == "my-agent"
    assert sanitize_name("  Postel__Builder  ") == "postel-builder"
    assert sanitize_name("agent.v2") == "agent-v2"
    # 数字开头的目录名补 `bot-`：BOT_NAME_RE 要求首字符是字母。
    assert sanitize_name("2026-agent") == "bot-2026-agent"
    # 纯中文 / 纯符号塌成空：不发明音译，交给拒绝路径。
    assert sanitize_name("智能体") is None
    assert sanitize_name("---") is None
    assert sanitize_name(None) is None


def test_sanitize_name_truncates_to_32_and_keeps_the_rule() -> None:
    long_name = "a" * 40
    assert sanitize_name(long_name) == "a" * 32
    # 截断后末尾的 `-` 要去掉，否则名字不合法。
    assert sanitize_name("a" * 31 + "-b") == "a" * 31


def test_unique_name_appends_suffixes_case_insensitively() -> None:
    assert unique_name("agent", []) == ("agent", False)
    assert unique_name("agent", ["Agent"]) == ("agent-2", True)
    assert unique_name("agent", ["agent", "AGENT-2", "agent-3"]) == ("agent-4", True)
    # 32 字符上限：后缀要挤进整名，而不是让结果超长。
    base = "b" * 32
    # 32 字符的 base 加后缀时必须先截 base：结果 = "b"*30 + "-3"。
    name, collided = unique_name(base, [base, ("b" * 30) + "-2"])
    assert collided is True
    assert len(name) <= 32
    assert name == ("b" * 30) + "-3"


def _make_source(root: Path, dirname: str = "agent", text: str = "# agent\n") -> Path:
    directory = root / dirname
    directory.mkdir(parents=True)
    (directory / "charter.md").write_text(text, encoding="utf-8")
    return directory


def test_read_source_prefers_charter_and_falls_back_to_agents(tmp_path: Path) -> None:
    both = _make_source(tmp_path, "both", "# charter wins\n")
    (both / "AGENTS.md").write_text("# fallback\n", encoding="utf-8")
    source = read_source(str(both))
    assert source.file == "charter.md"
    assert source.content == "# charter wins\n"

    fallback = tmp_path / "fallback"
    fallback.mkdir()
    (fallback / "AGENTS.md").write_text("# from AGENTS\n", encoding="utf-8")
    source = read_source(str(fallback))
    assert source.file == "AGENTS.md"
    assert source.content == "# from AGENTS\n"


def test_read_source_refusals_are_readable_and_typed(tmp_path: Path) -> None:
    cases: list[tuple[Path, str]] = []
    plain = tmp_path / "plain"
    plain.mkdir()
    cases.append((plain, "这个文件夹里没有 charter.md 或 AGENTS.md"))
    not_dir = tmp_path / "a-file"
    not_dir.write_text("x", encoding="utf-8")
    cases.append((not_dir, "这个路径不是文件夹"))
    cases.append((tmp_path / "missing", "找不到这个文件夹"))
    oversize = _make_source(tmp_path, "oversize")
    (oversize / "charter.md").write_bytes(b"x" * (MAX_CHARTER_BYTES + 1))
    cases.append((oversize, "256 KiB"))
    binary = _make_source(tmp_path, "binary")
    (binary / "charter.md").write_bytes(b"\xff\xfe\x00")
    cases.append((binary, "UTF-8"))
    empty = _make_source(tmp_path, "empty", "   \n")
    cases.append((empty, "空的"))
    for directory, needle in cases:
        with pytest.raises(ImportRefusedError) as caught:
            read_source(str(directory))
        assert caught.value.code == "INVALID_PARAMS"
        assert needle in caught.value.message


def test_read_source_accepts_a_file_exactly_at_the_cap(tmp_path: Path) -> None:
    directory = _make_source(tmp_path, "at-cap")
    (directory / "charter.md").write_bytes(b"#" + b"x" * (MAX_CHARTER_BYTES - 1))
    assert read_source(str(directory)).size_bytes == MAX_CHARTER_BYTES


def test_preview_of_caps_at_240_chars() -> None:
    short = "# a\n"
    assert preview_of(short) == short
    long = "x" * 500
    assert preview_of(long) == "x" * 240 + "…"


def test_plan_import_refuses_a_name_that_cannot_be_derived(tmp_path: Path) -> None:
    directory = _make_source(tmp_path, "智能体")
    with pytest.raises(ImportRefusedError) as caught:
        plan_import(str(directory), [])
    assert caught.value.code == "INVALID_PARAMS"
    assert "Bot 名" in caught.value.message


def test_inspect_payload_has_the_documented_ten_keys(tmp_path: Path) -> None:
    source = _make_source(tmp_path, "agent")
    payload = inspect_payload(plan_import(str(source), []))
    assert set(payload) == {
        "path",
        "file",
        "name",
        "nameBase",
        "collision",
        "charterBytes",
        "preview",
        "permission",
        "role",
        "maxCharterBytes",
    }
    assert payload["name"] == "agent"
    assert payload["permission"] == "L1"
    assert payload["role"] == "worker"


# ---------------------------------------------------------------------------
# 帧：真 state.db + 真记忆目录
# ---------------------------------------------------------------------------


def _memory_dirs() -> list[Path]:
    root = paths.bots_root()
    if not root.is_dir():
        return []
    return [item for item in root.iterdir() if item.is_dir()]


@pytest.fixture
def rpc(state_home: Path):
    bots = BotStore()
    try:
        yield ImportRpc(bots, SettingsStore()), bots
    finally:
        bots.close()


def _refused(code: str, call) -> frames.FrameError:
    with pytest.raises(frames.FrameError) as caught:
        call()
    assert caught.value.code == code
    return caught.value


def test_import_creates_a_bot_whose_charter_is_the_file(
    rpc: tuple[ImportRpc, BotStore], tmp_path: Path
) -> None:
    agent, bots = rpc
    text = "# imported\n\n## 身份\n\n一个被导入的智能体。\n"
    directory = _make_source(tmp_path, "imported-agent", text)

    preview = agent.inspect({"path": str(directory)})
    assert preview["file"] == "charter.md"
    assert preview["name"] == "imported-agent"
    assert preview["collision"] is False
    assert _memory_dirs() == [], "inspect 不许建目录"

    payload = agent.create({"path": str(directory)})
    bot_id = str(payload["botId"])
    assert payload["name"] == "imported-agent"
    assert payload["permission"] == "L1"
    assert payload["role"] == "worker"
    assert payload["approvalMode"] == "ask"
    assert payload["deletedAt"] is None

    charter = paths.bot_memory_dir_for_id(bot_id) / paths.CHARTER_FILE
    assert charter.read_text(encoding="utf-8") == text

    identities = bots.list_global(include_deleted=True)
    assert [row.name for row in identities] == ["imported-agent"]
    assert identities[0].permission == "L1"
    assert identities[0].role == "worker"


def test_import_inherits_the_default_approval_mode(
    rpc: tuple[ImportRpc, BotStore], tmp_path: Path
) -> None:
    agent, _ = rpc
    SettingsStore().write(Settings(default_approval_mode="auto"))
    directory = _make_source(tmp_path, "auto-agent")
    payload = agent.create({"path": str(directory)})
    assert payload["approvalMode"] == "auto"


def test_second_import_of_the_same_folder_gets_name_2(
    rpc: tuple[ImportRpc, BotStore], tmp_path: Path
) -> None:
    agent, _ = rpc
    directory = _make_source(tmp_path, "agent")
    first = agent.create({"path": str(directory)})
    second = agent.create({"path": str(directory)})
    third_preview = agent.inspect({"path": str(directory)})
    assert first["name"] == "agent"
    assert second["name"] == "agent-2"
    assert third_preview["name"] == "agent-3"
    assert third_preview["nameBase"] == "agent"
    assert third_preview["collision"] is True


def test_a_tombstoned_bot_still_reserves_its_name(
    rpc: tuple[ImportRpc, BotStore], tmp_path: Path
) -> None:
    agent, bots = rpc
    directory = _make_source(tmp_path, "agent")
    first = agent.create({"path": str(directory)})
    bots.tombstone(str(first["botId"]))
    second = agent.create({"path": str(directory)})
    assert second["name"] == "agent-2"


def test_the_four_bad_inputs_create_nothing(
    rpc: tuple[ImportRpc, BotStore], tmp_path: Path
) -> None:
    agent, bots = rpc
    plain = tmp_path / "plain"
    plain.mkdir()
    oversize = _make_source(tmp_path, "oversize")
    (oversize / "charter.md").write_bytes(b"x" * (MAX_CHARTER_BYTES + 1))
    binary = _make_source(tmp_path, "binary")
    (binary / "charter.md").write_bytes(b"\xff\xfe\x00")
    chinese = _make_source(tmp_path, "智能体")

    for params in (
        {"path": ""},
        {"path": str(tmp_path / "missing")},
        {"path": str(plain)},
        {"path": str(oversize)},
        {"path": str(binary)},
        {"path": str(chinese)},
    ):
        _refused("INVALID_PARAMS", lambda params=params: agent.create(params))
        assert bots.list_global(include_deleted=True) == []
        assert _memory_dirs() == [], "拒绝发生在任何写之前"

    # inspect 走同一套判定：拒绝不产生行，也不要求先建点什么。
    _refused("INVALID_PARAMS", lambda: agent.inspect({"path": str(plain)}))


def test_a_charter_write_failure_rolls_everything_back(
    rpc: tuple[ImportRpc, BotStore], tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    agent, bots = rpc
    directory = _make_source(tmp_path, "agent")

    def explode(path: Path, data: bytes) -> None:
        raise OSError("disk full")

    monkeypatch.setattr("postel_studio.api.import_rpc.atomic_write", explode)
    _refused("INTERNAL", lambda: agent.create({"path": str(directory)}))
    assert bots.list_global(include_deleted=True) == []
    assert _memory_dirs() == []


def test_a_row_failure_rolls_everything_back(
    rpc: tuple[ImportRpc, BotStore], tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    agent, bots = rpc
    directory = _make_source(tmp_path, "agent")

    def explode(*args: object, **kwargs: object) -> None:
        raise StateError(state_db.INTERNAL, "constraint")

    monkeypatch.setattr("postel_studio.api.import_rpc.insert_global_bot", explode)
    _refused("INTERNAL", lambda: agent.create({"path": str(directory)}))
    assert _memory_dirs() == []
    assert bots.list_global(include_deleted=True) == []


def test_a_name_race_is_already_exists_and_cleans_up(
    rpc: tuple[ImportRpc, BotStore], tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    agent, _bots = rpc
    directory = _make_source(tmp_path, "agent")

    def explode(*args: object, **kwargs: object) -> None:
        raise StateError("ALREADY_EXISTS", "taken")

    monkeypatch.setattr("postel_studio.api.import_rpc.insert_global_bot", explode)
    _refused("ALREADY_EXISTS", lambda: agent.create({"path": str(directory)}))
    assert _memory_dirs() == []
