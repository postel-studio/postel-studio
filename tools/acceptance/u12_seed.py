#!/usr/bin/env python3
"""u12_model_picker.mjs 的脚手架：造**真的** provider 注册表 + 真的 vault 状态。

只被浏览器验收脚本调用，而且走**生产代码的 service**（`ProviderService` + `Vault` +
`SettingsStore`）—— 不直接拼 SQL、不手写 settings JSON 的形状。验收要看的三态必须是真的：

| 提供商 | `keyState` | 怎么造出来的 |
|---|---|---|
| `deepseek-account` | `ok` | `provider.create` 写入真 vault 条目；两个模型（其中一个
  带 `reasoning` 档位映射） |
| `commandcode` | `missing` | 先建（有密钥）再 `provider.update {clearApiKey:true}` |
| `zbroken` | `unreadable` | 正常建完，最后把 vault 里那一条 ciphertext 改坏一个字符
  （GCM tag 校验失败）。
  provider id 刻意排在 `deepseek-account` **之后**：`Vault._open` 会解密 envelope 的**第一条**来
  验主密钥，改坏第一条会让整个 vault fail-closed（内核拒绝启动），那不是「某个提供商不可读」。
  `sort_keys=True` 的写入顺序让 `provider.zbroken.api_key` 排在最后，于是它坏而 vault 仍能打开。 |

`defaultReasoning` 留空（= `Default` 行），`defaultProvider/defaultModel` 指向
`deepseek-account` 的 `deepseek-v4.1-flash-1017` —— 对话框底行首帧就该显示这个名字。

用法（被 mjs 调用）：`u12_seed.py <state_root> <base_url>`
输出一行 `seeded bot=<botId> providers=...`。
"""

from __future__ import annotations

import base64
import json
import sys
import time
from pathlib import Path

from postel_studio.api.protocol_store import SettingsStore
from postel_studio.domain.models import Permission
from postel_studio.domain.protocol import Settings
from postel_studio.provider_service import ProviderService
from postel_studio.runner import ProviderConfig
from postel_studio.security.vault import VAULT_FILE, Vault
from postel_studio.storage.db import BotStore, ProviderStore
from postel_studio.storage.paths import vault_dir

#: The model the acceptance stub answers for; also the seeded default.
PRIMARY_MODEL: str = "deepseek-v4.1-flash-1017"
PRIMARY_DISPLAY: str = "DeepSeek V4.1 Flash"
SECOND_MODEL: str = "deepseek-reasoner"
MISSING_MODEL: str = "command-r-plus"
BROKEN_MODEL: str = "broken-model"


def _tamper_entry(state_root: Path, entry: str) -> None:
    """Make one vault entry undecryptable (a real GCM tag failure, not a deleted row)."""
    path = state_root / vault_dir() / VAULT_FILE
    payload = json.loads(path.read_text(encoding="utf-8"))
    blob = payload["entries"][entry]["ciphertext"]
    raw = bytearray(base64.b64decode(blob))
    raw[0] ^= 0xFF
    payload["entries"][entry]["ciphertext"] = base64.b64encode(bytes(raw)).decode("ascii")
    path.write_text(json.dumps(payload), encoding="utf-8")


def main() -> int:
    if len(sys.argv) < 3:
        print("usage: u12_seed.py <state_root> <base_url>", file=sys.stderr)
        return 2
    state_root = Path(sys.argv[1])
    base_url = sys.argv[2]
    db = state_root / "state.db"
    if not db.is_file():
        print(f"state.db 不存在：{db}", file=sys.stderr)
        return 2

    settings = SettingsStore(state_root / "settings.json")
    bots = BotStore(db)
    service = ProviderService(
        ProviderStore(),
        Vault(vault_dir()),
        settings,
        env=ProviderConfig(provider="openai_chat", model="", base_url="", api_key=""),
    )
    try:
        builder = bots.create("builder", permission=Permission.L1)

        service.create(
            {
                "providerId": "deepseek-account",
                "displayName": "DeepSeek 账号",
                "protocol": "openai_chat",
                "baseUrl": base_url,
                "apiKey": "sk-u12-acceptance-account",
            }
        )
        service.model_create(
            {
                "providerId": "deepseek-account",
                "modelId": PRIMARY_MODEL,
                "displayName": PRIMARY_DISPLAY,
                "contextWindow": 131072,
                "maxOutputTokens": 8192,
                # D08 D7：档位映射是「设了一个档位真的会发出去」的前提。
                "reasoning": [
                    {"level": "off", "apiValue": "none"},
                    {"level": "low", "apiValue": "low"},
                    {"level": "medium", "apiValue": "medium"},
                    {"level": "high", "apiValue": "high"},
                ],
            }
        )
        service.model_create(
            {
                "providerId": "deepseek-account",
                "modelId": SECOND_MODEL,
                "displayName": "DeepSeek Reasoner",
            }
        )

        service.create(
            {
                "providerId": "commandcode",
                "displayName": "commandcode",
                "protocol": "openai_chat",
                "baseUrl": "https://api.commandcode.example/v1",
                "apiKey": "sk-u12-acceptance-commandcode",
            }
        )
        service.model_create(
            {
                "providerId": "commandcode",
                "modelId": MISSING_MODEL,
                "displayName": "Command R+",
            }
        )
        # missing：行还在、密钥被清掉（D08 D3 的 keyState:"missing"）。
        service.update({"providerId": "commandcode", "clearApiKey": True})

        service.create(
            {
                "providerId": "zbroken",
                "displayName": "Broken 账号",
                "protocol": "openai_chat",
                "baseUrl": "http://127.0.0.1:9/v1",
                "apiKey": "sk-u12-acceptance-broken",
            }
        )
        service.model_create(
            {"providerId": "zbroken", "modelId": BROKEN_MODEL, "displayName": "Broken Model"}
        )

        settings.write(Settings(default_provider="deepseek-account", default_model=PRIMARY_MODEL))

        # unreadable：vault 条目在、但解不开（GCM tag 失败）。放在最后，因为这一行之后
        # 再造数据也不会再碰这个条目。
        _tamper_entry(state_root, "provider.zbroken.api_key")

        print(
            "seeded"
            + f" bot={builder.bot_id}"
            + f" model={PRIMARY_MODEL}"
            + f" second={SECOND_MODEL}"
            + " providers=deepseek-account,commandcode,zbroken"
            + f" at={time.time():.0f}"
        )
        return 0
    finally:
        bots.close()


if __name__ == "__main__":
    sys.exit(main())
