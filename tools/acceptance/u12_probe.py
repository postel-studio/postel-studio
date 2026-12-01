#!/usr/bin/env python3
"""u12_model_picker.mjs 的探针：读 settings.json / 把提供商全部删掉（空态的种子）。

两个动作都走**生产代码**：`settings.json` 直接读文件（它就是协议定义的那份 JSON），删除走
`ProviderService.delete` —— 与页面上的删除是同一个 service，所以 D08 D9 的
「删掉默认提供商时清掉 default 两键 + vault 条目」也是真的发生了。

用法：
  u12_probe.py <state_root> settings
  u12_probe.py <state_root> delete-providers
"""

from __future__ import annotations

import json
import sys
from pathlib import Path

from postel_studio.api.protocol_store import SettingsStore
from postel_studio.provider_service import ProviderService
from postel_studio.runner import ProviderConfig
from postel_studio.security.vault import Vault
from postel_studio.storage.db import ProviderStore
from postel_studio.storage.paths import vault_dir


def main() -> int:
    if len(sys.argv) < 3:
        print("usage: u12_probe.py <state_root> settings|delete-providers", file=sys.stderr)
        return 2
    state_root = Path(sys.argv[1])
    action = sys.argv[2]
    if action == "settings":
        path = state_root / "settings.json"
        try:
            print(json.dumps(json.loads(path.read_text(encoding="utf-8")), ensure_ascii=False))
        except FileNotFoundError:
            print("{}")
        return 0
    if action == "delete-providers":
        service = ProviderService(
            ProviderStore(),
            Vault(vault_dir()),
            SettingsStore(state_root / "settings.json"),
            env=ProviderConfig(provider="openai_chat", model="", base_url="", api_key=""),
        )
        removed: list[str] = []
        for row in service.list_providers()["providers"]:
            provider_id = str(row["providerId"])
            service.delete({"providerId": provider_id})
            removed.append(provider_id)
        print(json.dumps({"removed": removed}, ensure_ascii=False))
        return 0
    print(f"unknown action: {action}", file=sys.stderr)
    return 2


if __name__ == "__main__":
    sys.exit(main())
