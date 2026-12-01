# D08 · Schema v11 — provider/model persistence, vault-held keys, and the run resolution order

- **Milestone** M4 · **Slice** D08 · **Timeline** tree `tree-92eb356242ea5b26`, task `task-66`
- **Branch** `feat/d08-provider-models` · **Base** `main` `1ad632514` (rebased onto the U11
  reference commit `a846db57a` before the first push)
- **Issue**: [#124](https://github.com/postel-studio/postel-studio/issues/124) — the settings →
  模型 panel is decorative today because there is nowhere to save a provider.
- **Upstream**: [07-api-contract](../07-api-contract.md) §1.2 (envelope), §1.3 (closed error-code
  table), §4.14 (the shipped method groups, payload conventions and caps this slice extends),
  [18-schema-v8](../18-schema-v8.md) §6.1 (append-only: D01=v8, D02=v9, D03=v10, **this slice =
  v11**), [05-security](../05-security.md) (vault, red lines), [D01](D01-schema-v8.md) /
  [D02](D02-repo-schema.md) / [D03](D03-bots-remote-schema.md) (the migration discipline copied
  step for step), [D04a](D04a-state-normalization.md) D4 (Bot provider columns), [U07](U07-settings.md)
  (the panel this slice makes real), U11 (the frame consumer; its spec lands with that branch).
- **Downstream consumers**: U11 (the 模型 pane). `src/postel_studio/web/` is **not** touched here.

## 0. Why this slice exists

A user who installs `postel-studio` cannot configure a model in the UI. Measured on
`1ad632514` (the facts the brief lists, verified rather than re-derived):

| Fact | Where | Consequence |
|---|---|---|
| `SETTINGS_KEYS = {defaultProvider, defaultModel, defaultApprovalMode, theme}` | `domain/protocol.py` | A settings key is not a provider: there is no row to hold a base URL, a protocol or a key reference |
| `ProviderConfig.from_env()` reads `POSTEL_API_KEY` / `DEEPSEEK_API_KEY` / `OPENAI_API_KEY` | `runner.py` | The only way to answer a model request is an environment variable |
| `SUPPORTED_PROVIDERS = {"openai_chat"}` | `runner.py` | Exactly one protocol the runtime can speak; the UI protocol dropdown may not invent a second |
| no `providers` table in `_MIGRATIONS` (v1–v10) | `storage/db.py` | `provider.list` cannot exist, so 「已登记」 is a permanent empty state and 「添加模型提供商」 is an `M5` placeholder |

The slice adds the **persistence**, the **frames** and the **run-time consumer**. The panel itself
is U11's; this document is the contract U11 builds against.

## 1. What "the run resolves a provider" means today (measured)

The brief calls the current order "env-first". Measured, it is **two different orders on two
paths**, and credentials are env-only on both:

| Path | Provider/model | Credentials / base URL |
|---|---|---|
| Bot task (`orchestrator` → `NativeSessionFactory` → `NativeSession`) | Bot columns → `ProviderConfig.from_env()` (`NativeSession._drive` calls `ProviderConfig.model_for_new_run`, whose `configured_*` arguments are the env values) | `ProviderConfig` (env) |
| Chat run (`RunsService._spec_for` → `NativeRunFactory.build`) | Bot columns → **settings** `defaultProvider/defaultModel` → (a `ValueError` becomes `ADAPTER_UNAVAILABLE`) | `ProviderConfig.from_env()` in `NativeRunFactory` |

So `settings.defaultProvider/defaultModel` already win over env **on the chat path only**, while the
task path ignores them; and even when the model is "selected in the settings dialog", the endpoint
and the key still come from the environment. That inconsistency — not a single env-first ordering —
is the gap this slice closes.

## 2. Decisions (contract; implementation shape may change, these names may not)

### D1 — v11 is appended; the shipped v1–v10 steps are history

`_MIGRATIONS[10]` is `_migrate_to_v11(conn)`; `SCHEMA_VERSION = 11`. No earlier step or constant is
edited (their reverse-injection anchors match exact source snippets). A fresh install is created
directly at v11 with **no** backup file; a real v10 database is snapshotted to
`<state.db>.v10.bak` before the first v11 DDL.

### D2 — Two tables, exactly the columns the slice needs

```sql
CREATE TABLE providers (
    provider_id  TEXT PRIMARY KEY,
    display_name TEXT NOT NULL,
    protocol     TEXT NOT NULL,
    base_url     TEXT NOT NULL,
    api_key_ref  TEXT NOT NULL,     -- vault entry name, never the secret (D3)
    created_at   REAL NOT NULL,
    updated_at   REAL NOT NULL
);

CREATE TABLE provider_models (
    provider_id       TEXT NOT NULL REFERENCES providers(provider_id) ON DELETE CASCADE,
    model_id          TEXT NOT NULL,
    display_name      TEXT,
    context_window    INTEGER,
    max_output_tokens INTEGER,
    input_types       TEXT NOT NULL DEFAULT '["text"]',   -- JSON array, subset of text|image
    reasoning         TEXT,                                -- JSON [{level,apiValue}] or NULL
    created_at        REAL NOT NULL,
    PRIMARY KEY (provider_id, model_id)
);
```

- **No plaintext key column exists.** The column-name scan asserts there is no `api_key`, `secret`,
  `password`, `access_token` or `token` column on either table; `api_key_ref` is the only
  secret-adjacent name, and it is a **reference** (same treatment as `remote_accounts.token_ref`).
- `provider_models` is keyed `(provider_id, model_id)`: a model id is unique **inside** a provider
  (two providers may both offer `gpt-4o`). The composite PK is the only index the access paths need
  (`provider.list` reads models grouped by provider), so v11 declares **no extra index** and the
  migration report says `indices: []` rather than inventing one.
- `ON DELETE CASCADE` is the delete cleanup **in the database**, not a loop in a handler: deleting a
  provider row cannot leave orphan models behind even if a later caller forgets.
- `input_types` / `reasoning` are JSON **text** (standard-library `json`), not extra tables: they
  are small ordered value lists that are always read and written with their model row, and SQLite's
  JSON1 extension is not assumed. They are validated in `domain/providers.py`, not by a DB `CHECK`
  (a JSON `CHECK` would need JSON1 and would duplicate the validator).

### D3 — The key lives in the vault, under a ref derived from the provider id

`api_key_ref = provider.<provider_id>.api_key` (the exact same discipline as G02's
`github.access_token`: the database stores an entry **name**, `security/vault.py` stores the
ciphertext). The id pattern is `^[a-z][a-z0-9._-]{0,46}$`, which bounds the derived name at 63
characters — one below the vault's 64-character limit, so a legal provider id can never produce an
unaddressable entry.

- `provider.create` writes the row first, then the vault entry; if the vault write fails, the row is
  removed again (nothing half-created). A crash between the two leaves a visible
  `keyState:"missing"` row, which is honest and fixable.
- `provider.delete` deletes the vault entry **and** the row; the result reports `vaultCleared`.
- `provider.update {apiKey}` overwrites the entry; `{clearApiKey:true}` deletes it.
- The "configured" badge is decided by **"can the vault resolve this ref"**, never by "the row has a
  string". `provider.list` reports `keyState ∈ {ok, missing, unreadable}`:
  - `missing` — the row exists, the vault has no such entry (never configured / explicitly cleared);
  - `unreadable` — the entry exists but `Vault.get` raised `VaultError` (wrong master key, corrupt
    envelope, tampered ciphertext). This is the state D6 requires to be distinguishable from
    "nothing configured", and the action is "re-enter the key", not "connect something".
- No frame, log, `repr` or page ever receives the value, a mask, a prefix or the ref itself. The
  accepted key only travels params → `Vault.put`; it is `repr=False` on every dataclass it touches.

### D4 — The protocol dropdown lists only what the runtime can speak

`SUPPORTED_PROVIDERS` is `{"openai_chat"}` and this slice does **not** add a second wire adapter
(that would need `runtime/openai_chat.py`'s sibling plus its own conformance proof, which is a
different slice). The registry therefore validates `protocol ∈ PROVIDER_PROTOCOLS` and
`provider.list` returns the **server-side** set as `protocols: ["openai_chat"]`. The page renders the
dropdown from that array; a hardcoded copy in the page is exactly the drift this field prevents.

A registered provider whose protocol is not supported cannot be created (`NOT_SUPPORTED`), and a
row written by a future kernel that this one cannot speak is refused at run time with
`ADAPTER_UNAVAILABLE` — never silently retried with another protocol.

### D5 — The run resolution order is Bot → default → environment, on **both** paths, once

Documented order, applied identically by `api/runs.py` (chat) and `NativeSession` (Bot task):

1. **Bot columns** (`bots.provider` / `bots.model`, D04a D4). A value is a *hint*: if it names a
   registered provider, that provider wins. `acp-legacy` and `NULL` are not hints (history).
2. **The user's selected default** (`settings.defaultProvider` / `settings.defaultModel`, the same
   two keys U07 already writes).
3. **The environment** (`POSTEL_PROVIDER` / `POSTEL_MODEL` / `POSTEL_BASE_URL` / `POSTEL_API_KEY` +
   the DeepSeek/OpenAI key fallbacks).

For the winning hint the endpoint resolves as:

- a **registered provider id** → `protocol`/`base_url` from the row, key from the vault; the model
  id is the hint's model (a model row is **not** required to exist: the probe is optional and an
  OpenAI-compatible endpoint may serve ids that `/models` does not list; the model row is what
  carries context window / max output / input types / reasoning);
- a **supported protocol name** (today only the legacy `openai_chat` spelling that older settings
  files and `POSTEL_PROVIDER` contain) → env `base_url`/`api_key`;
- a hint that resolves to neither **falls through to the next level** (a Bot pinned to a deleted
  provider uses the default, then env), and the run row records the level that actually won through
  its `provider`/`model` columns. If nothing resolves, the run fails **before** any network call
  with `ADAPTER_UNAVAILABLE` and a message that says which of the three states was hit
  (nothing configured / registered but key unreadable / registered but no model).

Why the change: a user who configures a provider in the panel and selects it as default must get
*that* endpoint with *that* key. Without this, the panel saves rows that only decorate the page
(the exact Q13 failure). The order keeps the documented Bot override (D04a D4) first, so pinned
Bots are not silently re-pointed by a settings change, and it keeps env as the zero-config fallback
so a developer with `export DEEPSEEK_API_KEY=` still works without touching the UI.

### D6 — `provider.list` and `doctor` distinguish "nothing configured" from "configured but unreadable"

`provider.list` reports per-provider `configured` + `keyState` + `keyDetail` (D3). The kernel-level
answer is `provider.list` with an empty `providers` array (nothing exists) versus a non-empty array
whose every row is `configured:false, keyState:"missing"|"unreadable"` (configured but unusable).

`doctor`'s `agent` check reads the same registry and prints three distinct lines:

| State | Severity | Message shape |
|---|---|---|
| a provider/role resolves | `OK` | `<provider>/<model>（<redacted base URL>）凭据已配置` |
| rows exist, no key resolves | `WARN` | `N 个模型提供商已登记，但密钥读不出来（missing/unreadable）` + "重新填一次密钥" |
| nothing registered, env empty | `WARN` | `未配置模型凭据` + the env names (today's line) |

`doctor` stays **read-only**: it opens `state.db` read-only, never migrates, and on a pre-v11
database (no `providers` table) it answers exactly as today.

### D7 — Reasoning levels have a real consumer: `reasoning_effort`

The mapping is stored on the model row (`reasoning`: ordered `{level, apiValue}` pairs, defaults
`off/low/medium/high`). A level is **selected** by the new settings key
`defaultReasoning: "off"|"low"|"medium"|"high"|null` (the fifth `SETTINGS_KEYS` entry; `settings.set`
already exists, U07 renders it if it wants a control). At run time:

1. the resolved model row's `reasoning` array maps `defaultReasoning` → `apiValue`;
2. that value is put on the outbound Chat Completions body as `reasoning_effort`;
3. no `defaultReasoning`, no mapping, or a level absent from the mapping → the parameter is
   **omitted** (never a guessed level).

The wire is proven by a test with a stub HTTP server that captures the request body (see §8). This
is an **additive** extension of R02's `ProviderRequest` seam: one optional field, defaulted to
`None`, so every existing provider/fake and every existing test keeps its current body byte for
byte when no level is selected.

Why not M5: the issue's acceptance configures 推理档位; a toggle whose value goes nowhere is what
Q13 forbids. The seam extension is three optional fields on the runtime contract plus one wire key,
which is smaller than the "M5-disabled + a stored mapping nobody consumes" alternative.

### D8 — Probe is a real request; failure is an error, empty is a success

`provider.models.probe` performs `GET {base_url}/models` with `Authorization: Bearer <key>` through
the standard library (no new dependency; a 10-second budget). It accepts either a saved provider
(`{providerId}` — stored base URL + vault key) or unsaved dialog fields
(`{baseUrl, apiKey}`, and `{providerId, baseUrl, apiKey}` to override both).

| Outcome | Frame |
|---|---|
| endpoint answers with a model list (including `[]`) | `ok` + `{models, count, baseUrl}` — **an empty list is a success, not an error** |
| 401 / 403, or the vaulted key cannot be read | error `PROVIDER_AUTH` (new registered code, §4) |
| DNS / TLS / connection refused / non-JSON / 4xx≠401/403 / 5xx | error `ADAPTER_UNAVAILABLE` with the real reason |
| the 10 s budget expires | error `ADAPTER_TIMEOUT` |
| protocol cannot probe / no target / unknown provider | `NOT_SUPPORTED` / `INVALID_PARAMS` |

The response body is never echoed; the message carries the status and a short sanitised reason, and
`api/errors.message_safe` runs over it like every other frame message. A probe never writes a row.

### D9 — Delete cleans three things, and only those

`provider.delete` removes (a) the provider row, (b) its models (FK cascade), (c) its vault entry. If
`settings.defaultProvider` (or `defaultModel`, when the deleted provider owns that model id) pointed
at the deleted provider, both default keys are cleared — the documented "default falls back" — and
the result reports `defaultCleared`. Bots are **not** rewritten: a Bot's `provider`/`model` columns
are user configuration and history; D5's fall-through makes such a Bot use the default instead of
failing, and the run row records what actually ran.

### D10 — One new error code, with two real producers

`PROVIDER_AUTH` (401-class, "the model provider rejected the credential") is added to `07 §1.3` and
`api/errors.ERROR_TEXT` in this PR. Producers: `provider.models.probe` (401/403, or the vaulted key
is unreadable) and `runner._outcome_from_terminal` (the runtime's normalised `provider_auth` becomes
this code instead of the generic `INTERNAL`/`ADAPTER_UNAVAILABLE`). No other code is added; every
other path uses an already-registered code.

### D11 — New modules are registered; the wire adapter is the only runtime edit

`domain/providers.py` (pure: id/URL/JSON validators, vault-ref derivation, the resolved value type,
the reasoning lookup) and `provider_service.py` (L2: store + vault + settings orchestration, probe,
resolution) are new and are registered in `scripts/gate-layers.py`. `api/provider_rpc.py` is the
thin frame handler (params ↔ service, payloads). The only `runtime/` edits are the three optional
`reasoning_effort` fields D7 needs (`contract.py`, `providers.py`, `loop.py`, `openai_chat.py`);
`runtime/fake.py` and every existing provider ignore them. `run_spec.py` is untouched.

### D12 — Settings gains exactly one key

`defaultReasoning` (D7). `settings_from_mapping` is fail-soft (an unknown level degrades to `None`),
`merge_settings` is strict (a bad value is `INVALID_PARAMS`). This is the same treatment `theme`
received from D04b: a key ships only with its consumer.

## 3. Schema (authoritative DDL)

Executed inside the v11 transaction (the step owns `BEGIN IMMEDIATE` / `COMMIT` / `ROLLBACK`; a
failure leaves the database at v10 and re-raises).

```sql
CREATE TABLE providers (
    provider_id  TEXT PRIMARY KEY,
    display_name TEXT NOT NULL,
    protocol     TEXT NOT NULL,
    base_url     TEXT NOT NULL,
    api_key_ref  TEXT NOT NULL,
    created_at   REAL NOT NULL,
    updated_at   REAL NOT NULL
);

CREATE TABLE provider_models (
    provider_id       TEXT NOT NULL REFERENCES providers(provider_id) ON DELETE CASCADE,
    model_id          TEXT NOT NULL,
    display_name      TEXT,
    context_window    INTEGER,
    max_output_tokens INTEGER,
    input_types       TEXT NOT NULL DEFAULT '["text"]',
    reasoning         TEXT,
    created_at        REAL NOT NULL,
    PRIMARY KEY (provider_id, model_id)
);
```

## 4. RPC contract (additive to 07; §4.15 of the contract document)

All eight methods are registered in `api/gateway.py` and answer with the `{data, seq}` envelope.

| Method | Params | Result |
|---|---|---|
| `provider.list` | — | `{providers: provider[], protocols: string[]}` |
| `provider.create` | `providerId, displayName, protocol, baseUrl, apiKey` | `provider` |
| `provider.update` | `providerId` + optional `displayName/protocol/baseUrl/apiKey/clearApiKey` | `provider` |
| `provider.delete` | `providerId` | `{removed, providerId, modelsRemoved, vaultCleared, defaultCleared}` |
| `provider.model.create` | `providerId, modelId, displayName?, contextWindow?, maxOutputTokens?, inputTypes?, reasoning?` | `providerModel` |
| `provider.model.update` | `providerId, modelId` + the same optional fields (`reasoning:null` clears) | `providerModel` |
| `provider.model.delete` | `providerId, modelId` | `{removed, providerId, modelId}` |
| `provider.models.probe` | `providerId?` and/or `baseUrl?, apiKey?` | `{models: [{modelId, displayName, ownedBy}], count, baseUrl}` |

`provider` = `{providerId, displayName, protocol, baseUrl, configured, keyState, keyDetail,
isCustom, isDefault, defaultModel, modelCount, models, createdAt, updatedAt}`.
`providerModel` = `{modelId, displayName, contextWindow, maxOutputTokens, inputTypes, reasoning,
createdAt}` where `reasoning` is `null` or an ordered `[{level, apiValue}]`.

Error codes: `INVALID_PARAMS` (shape/unknown id/bad value), `ALREADY_EXISTS` (duplicate provider id or
`(providerId, modelId)`), `NOT_SUPPORTED` (protocol not in `protocols`), `PROVIDER_AUTH`,
`ADAPTER_UNAVAILABLE`, `ADAPTER_TIMEOUT`, `INTERNAL` (vault/store IO failure).

## 5. Boundary matrix

| Entity / machine | Boundary | What must happen |
|---|---|---|
| migration | v10 database with user data | upgrades to v11, `.v10.bak` written first, rows untouched, one `audit_log` report |
| migration | fresh install | v11 directly, `backup: null`, no `.bak` file |
| migration | re-open a v11 database | no-op: version 11, no second report |
| migration | step fails mid-way | rolls back to v10; no v11 table exists; the error propagates |
| migration | SIGKILL after COMMIT, before version write | re-enters, postcondition met, advances version, does not re-create |
| migration | `user_version = 12` | `doctor` fail, file untouched |
| provider | duplicate `providerId` | `ALREADY_EXISTS` |
| provider | id not matching `[a-z][a-z0-9._-]{0,46}` | `INVALID_PARAMS` |
| provider | protocol not in `protocols` | `NOT_SUPPORTED` |
| provider | `baseUrl` not absolute http(s), or carries `user:pass@` | `INVALID_PARAMS` |
| provider | create with an empty/missing key | `INVALID_PARAMS` (a provider without a key is not creatable) |
| provider | update with `apiKey:""` | keeps the existing key (the panel's "leave blank to keep") |
| provider | update `clearApiKey:true` | vault entry deleted; `keyState:"missing"` afterwards |
| provider | vault entry missing | `configured:false, keyState:"missing"` |
| provider | vault entry unreadable (wrong key/corrupt) | `configured:false, keyState:"unreadable"`, `keyDetail` names the error class |
| provider | delete the default provider | default settings cleared, `defaultCleared:true` |
| provider | delete | its models and vault entry are gone; a second delete is `INVALID_PARAMS` |
| model | duplicate `(providerId, modelId)` | `ALREADY_EXISTS` |
| model | `contextWindow`/`maxOutputTokens` negative, bool, string | `INVALID_PARAMS` |
| model | `inputTypes` not a subset of `text|image`, empty | `INVALID_PARAMS` |
| model | `reasoning` level duplicated / empty `apiValue` / >16 rows | `INVALID_PARAMS` |
| model | `reasoning:null` on update | toggle off (column NULL) |
| probe | 401/403 | `PROVIDER_AUTH`, real status in the message |
| probe | 404/500/DNS/TLS | `ADAPTER_UNAVAILABLE`, real reason |
| probe | endpoint returns `{"data":[]}` | `ok` + `models:[]`, `count:0` |
| probe | endpoint returns non-JSON | `ADAPTER_UNAVAILABLE` (never an empty ok list) |
| probe | saved provider, vault unreadable | `PROVIDER_AUTH` ("re-enter the key") |
| resolution | Bot names a registered provider | that provider's protocol/base_url/key |
| resolution | Bot empty, settings default registered | the default provider |
| resolution | Bot names a deleted provider | falls through to the default, then env |
| resolution | Bot `acp-legacy` | history: treated as "not a hint" (D04a D4) |
| resolution | nothing anywhere | `ADAPTER_UNAVAILABLE` before any network call |
| resolution | registered provider, key unreadable | `ADAPTER_UNAVAILABLE` naming the unreadable key, not "nothing configured" |
| reasoning | mapping has the selected level | `reasoning_effort` == that level's `apiValue` on the outbound body |
| reasoning | no selected level / no mapping | no `reasoning_effort` key at all |
| secrets | `state.db`, logs, page HTML, every provider frame | the key string appears **zero** times |

## 6. Acceptance → test mapping

| Acceptance | Test |
|---|---|
| v10 → v11 keeps every row, writes `.v10.bak`, reports `schema.migrate.v11` | `tests/test_schema_v11.py::test_v10_database_upgrades_to_v11_and_keeps_every_row` |
| fresh install is v11 with no backup | `tests/test_schema_v11.py::test_fresh_database_is_created_at_v11_without_a_backup` |
| re-open is a no-op | `tests/test_schema_v11.py::test_reopening_a_v11_database_is_a_no_op` |
| failed step rolls back | `tests/test_schema_v11.py::test_failed_v11_step_leaves_the_v10_database_unchanged` |
| crash-point reentrancy | `tests/test_schema_v11.py::test_crash_between_v11_commit_and_version_write_is_reentrant` |
| no plaintext key column / no secret required | `tests/test_schema_v11.py::test_provider_tables_need_no_secret_material` |
| FK cascade + constraints | `tests/test_schema_v11.py::test_provider_models_are_constrained_and_cascade` |
| CRUD + vault state | `tests/test_provider_rpc.py::test_create_provider_stores_the_key_only_in_the_vault` |
| configured vs missing vs unreadable | `tests/test_provider_rpc.py::test_provider_list_distinguishes_missing_from_unreadable_keys` |
| default cleanup on delete | `tests/test_provider_rpc.py::test_deleting_the_default_provider_clears_settings_and_the_vault` |
| probe really calls `/models` | `tests/test_provider_rpc.py::test_probe_really_calls_the_models_endpoint` |
| probe failure is an error, never an empty list | `tests/test_provider_rpc.py::test_probe_surfaces_the_real_code_and_reason` |
| probe success with zero models | `tests/test_provider_rpc.py::test_probe_accepts_an_empty_model_list_as_success` |
| resolution: Bot → default → env | `tests/test_provider_resolution.py::test_resolution_order_bot_then_default_then_environment` |
| a real run succeeds with the environment empty | `tests/test_provider_resolution.py::test_a_real_run_succeeds_from_a_vaulted_provider_with_empty_env` |
| reasoning reaches the outbound request | `tests/test_provider_resolution.py::test_selected_reasoning_level_reaches_the_wire` |
| key never echoed | `tests/test_provider_rpc.py::test_the_key_appears_in_no_frame_database_log_or_page` |
| `doctor` distinguishes the three states | `tests/test_provider_rpc.py::test_doctor_reports_nothing_configured_and_unreadable_differently` |
| conformance coverage | `tests/test_protocol_conformance.py` (eight new cases + refusals) |

## 7. Recovery / rollback

No down-migration (D01 D9). To return to the v10 kernel, stop it and restore the snapshot (D05 owns
the tooling; this slice guarantees the file is an openable v10 database):

```bash
mv ~/.postel/state.db ~/.postel/state.db.v11-kept
cp ~/.postel/state.db.v10.bak ~/.postel/state.db
rm -f ~/.postel/state.db-wal ~/.postel/state.db-shm
```

## 8. Executable evidence

The runnable set is `scripts/evidence/d08.toml`. Tails below are pasted from the commands on this
branch (09 §3.4 — numbers copied from the command, never from memory).

```bash
# 1. The slice's own acceptance tests (real SQLite, real vault, real loopback HTTP, real LoopRuntime).
$ uv run pytest tests/test_schema_v11.py tests/test_provider_rpc.py tests/test_provider_resolution.py
32 passed in 3.82s

# 2. D06 conformance: the eight provider methods + the `PROVIDER_AUTH` producer.
$ uv run pytest tests/test_protocol_conformance.py
22 passed in 4.64s

# 3. Reverse locks: each injected defect turns its named test red for an assertion reason.
$ uv run pytest tests/test_reverse_checks.py -k D08
3 passed, 223 deselected in 2.30s

# 4. The tests the settings/provider resolution retargeted.
$ uv run pytest tests/test_u07_settings.py tests/test_runner.py tests/test_u02_chat.py
72 passed in 3.87s

# 5. The mechanical key scan is part of test 1:
#    `test_the_key_appears_in_no_frame_database_log_or_page` greps the key in every provider frame,
#    `state.db` (plus its `-wal`), the vault file, the captured log records and the rendered error
#    text — zero hits.

$ bash scripts/check.sh fast
✅ lint / format / types / docs / layers / codemap / secrets
```

## 9. DoD

- [ ] Spec is the branch's **first commit** (`docs(d08): …`).
- [ ] v11 migration proven on a **v10 root**; `.v10.bak` openable; reentrant; failure rolls back.
- [ ] No plaintext key in the schema, a frame, a log, a `repr`, or the page.
- [ ] Eight RPC methods + `PROVIDER_AUTH` registered in `07`; conformance cases extended.
- [ ] Resolution order documented and consumed identically by chat and Bot-task paths.
- [ ] `defaultReasoning` reaches `reasoning_effort` on the wire (test with a captured body).
- [ ] `doctor` and `provider.list` distinguish nothing / unreadable.
- [ ] `check.sh fast` while iterating; `check.sh all` once; code map updated.
- [ ] One PR, issue #124 referenced, **never merged**.

## 10. Open questions / notes

1. **Model rows are optional at run time.** The resolved model id need not exist in
   `provider_models`; the row only carries the capability metadata (context window, max output,
   input types, reasoning). A strict "model must be registered" rule would block OpenAI-compatible
   endpoints that serve ids `/models` does not list; recorded as a deliberate choice, not an
   oversight.
2. **`protocol` is the adapter, the provider id is the user's identity.** `runs.provider` /
   `bots.provider` keep the provider id (what the user configured); `ModelRef.provider` is the
   protocol (what the runtime speaks). The two are equal today because there is one protocol; a
   second adapter (an appended slice) makes the distinction observable.
3. **`reasoning_effort` is the one wire parameter.** Providers that use another name (e.g. a
   `thinking: {type: ...}` object) cannot be expressed yet; the mapping stores the *value*, the
   parameter name is fixed. A per-provider parameter-name column is a future appended step.
4. **The family "第三方模型提供商" tab (issue §1.2)** is a preset list of the same OpenAI-compatible
   protocol. It is U11's presentation choice; D08 ships no preset table and no second protocol, so
   a preset can only fill `baseUrl`/`protocol`, never invent a wire format.
5. **`defaultProvider` accepts any string.** A settings value that names no registered provider and
   no supported protocol is not rejected at `settings.set` time (settings stays a free file,
   D17); resolution falls through to env and the run error names the dead value. Making
   `settings.set` registry-aware is a later slice's call.
6. **`provider.list` returns every model inline.** The count is small (a hand-configured list); a
   paged `provider.model.list` can be added additively if a user registers hundreds of models.
