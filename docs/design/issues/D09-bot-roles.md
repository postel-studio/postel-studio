# D09 · Bot roles — `manager` / `worker` beside the L0–L2+ ladder

- **Milestone** M4 · **Slice** D09 · **Timeline** tree `tree-92eb356242ea5b26`, task `task-69`
- **Branch** `feat/d09-bot-roles` · **Base** `main` `f99913ac1`
- **Issue**: [#128](https://github.com/postel-studio/postel-studio/issues/128) — 「这个创建界面的权限管理换成两种：一种是 **manager**，可以创建修改管理删除 bot、群聊、仓库，包括成员；一种是 **worker**，没有 manager 刚刚说的权限，是干活的。」
- **Upstream**: [05-security](../05-security.md) §2 (the L0–L4 ladder, 失败即收紧), [18-schema-v8](../18-schema-v8.md) §6.1 (append-only: D01 = v8, D02 = v9, D03 = v10, D08 = v11, **this slice = v12**), [07-api-contract](../07-api-contract.md) §4.14.1, [D03](D03-bots-remote-schema.md) / [D08](D08-provider-models.md) (the migration discipline copied step for step), [U01b](U01b-shell-motion.md) (the dialog this slice changes), [U11](U11-model-panel.md) / [U12](U12-model-picker.md) (the "render options from a framed list" precedent).
- **Downstream**: V09 (issue #127) takes schema **v13**; this slice must not touch `worktree*` / `workspace*` and must leave the migration chain append-only.

## 0. Why this slice exists

Measured on `f99913ac1` (facts, not summaries):

| Fact | Where | Consequence |
|---|---|---|
| `permission ∈ {L0, L1, L2, L2+}` is the **only** authority field on a Bot | `domain/models.py::Permission` | 「能不能管人」与「能不能改文件」被压在同一根尺子上 |
| `permission` is consumed by the execution sandbox | `runner.py::policy_for` → R05 `ApprovalPolicy` | 任何改动这一列的语义都会改变文件系统/git 的允许范围 |
| the create dialog offers three ladder values (`L1 / L2 / L2+`) | `web/assets.py` `#newbot-modal` `#nb-perm` | 用户必须自己把「管理员」翻译成一个权限级别，而这个翻译**不存在**：L2 最接近管理岗，却仍然不能管 Bot |
| no administrative frame checks who is calling | `api/protocol_rpc.py`, `api/repo_rpc.py`, `api/bots.py` | 今天只有本地人调用这些帧，所以没有身份判断；一旦 Bot 能派发管理动作，就没有拦截点 |
| `bots` has 12 columns and none of them is a role | `storage/db.py` v10 shape | 数据库里没有地方存「这个 Bot 是管理岗还是干活的」 |

The issue asks for two **roles** on the create surface. The design must answer three questions
before any code: what a role is relative to `permission`, who the caller is, and what a refusal
does. §1–§3 answer them; the rest is the contract.

## 1. D1 — Two orthogonal axes, not one enum

The slice adds a **second axis** and leaves the first one byte-for-byte alone.

| Axis | Question it answers | Values | Stored in | Consumed by |
|---|---|---|---|---|
| `permission` | **what a Bot may do to the filesystem and git** | `L0 < L1 < L2 < L2+` | `bots.permission` | `runner.policy_for()` → R05 `ApprovalPolicy` |
| `role` | **what a Bot may do to the workbench's own entities** | `manager` \| `worker` | `bots.role` (new, v12) | the `require_manager(actor)` seam (§8) |

The two axes are independent by construction: both values exist for both roles.

- A `manager` with `L0` is a perfectly answerable cell: it can create and delete Bots, groups and
  repo bindings, but it may not write a byte into a worktree. That is exactly an **administrator
  account** whose own edits are read-only.
- A `worker` with `L2+` is equally answerable: it does the work and may open a PR in its own repo,
  but it cannot bind a new repo or delete a group.

Folding the two into one enum would produce cells nobody can answer. A single ladder would need
`L0m`, `L1m`, `L2m`, `L2+m` (or `manager-L0`…), i.e. **eight** values, and `permission_covers`
(“持有 `L2` 是否满足 `L1`”) would start comparing administrative capability with write capability.
The existing ladder's `失败即收紧` rule would also become ambiguous: what does “manager covers L1”
mean? Nothing.

### Rejected alternatives (D1)

| Alternative | Why rejected |
|---|---|
| Add `manager` / `worker` to `Permission` | `permission_covers` / `Permission.rank` / `runner.policy_for` all assume a totally ordered ladder. A non-ladder member either breaks `rank` or silently ranks somewhere, and R05 would receive `"manager"` as an approval level. |
| Derive the role from `permission` (e.g. `L2+` ⇒ manager) | L2+ means “may open a PR **in this repo**” (05 §2 / 01 §4), not “may administer the workbench”, and a worker still needs L2 to push. The derivation would make the two questions one again. |
| One `role` enum replacing `permission` | Destroys the execution ladder. A manager still needs a filesystem level; the runner would have to invent one. |

## 2. D2 — Two presets on the create surface, one advanced field on the Bot detail

The create dialog offers **exactly two** choices. Each is a named bundle, expanded by the **server**:

| Preset id | `role` | `permission` | Label (dialog) | Hint (one line) |
|---|---|---|---|---|
| `manager` | `manager` | `L2` | `Manager · 管理` | 可管理 Bot、群聊、仓库与成员 · 展开为 L2（推分支） |
| `worker` | `worker` | `L1` | `Worker · 干活` | 只干活，不管人 · 展开为 L1（改工作区） |

- The expansion lives in **one place**: `domain/models.py` (`MANAGER_PRESET` / `WORKER_PRESET` →
  `BOT_PRESETS`). The frame validator and the page both read it; the page hardcodes neither the
  mapping nor which preset is the default (the payload carries `default`). This is the same lesson
  as D08's `protocols`: a dropdown that owns its own copy of the options drifts from the kernel.
- **The raw `permission` stays editable on the Bot detail.** Reasons, in order:
  1. The dialog has **two** combinations; the ladder has **four** values. Hiding the raw field
     would make `L0` (read-only manager) and `L2+` (worker who may open PRs) unreachable.
  2. The two axes are independent (§1). Promoting a worker to `L2+` must not require re-creating it
     as a manager.
  3. 05 §2.3 makes the level a human-only decision; keeping it as an explicit advanced field is
     honest about that.
  The advance field is `#charter-permission` / `PATCH`-style `bot.set_permission` — unchanged this
  slice.
- `bot.create` accepts `role?` **and** `permission?`. When both are present the explicit
  `permission` wins (compatibility for scripts and existing tests); when only `role` is present the
  preset expands it; when neither is present the default is the `worker` preset, which keeps the
  pre-slice default (`L1`) byte-identical.
- `bot.update {role}` changes **only** the role. It does not re-apply the preset's permission: a
  preset is a **create-time bundle**, not a mode. `bot.update {permission}` changes only the level.
  Stated because “change to manager” could be misread as “and give it L2”.

## 3. D3 — The caller identity, and its honest limitation

The product is a single-user loopback app (05 §0, §1.1). **No user model is invented**: there is no
`users` table, no login, no per-user role. The ruling is:

- `actor = None` means **“the local human”** — always a manager.
- `actor = <botId>` means **“that Bot initiated this”** — its `role` decides.
- The actor is a **call-site argument**, never a frame field. A frame cannot claim to be someone
  else; the eventual dispatcher supplies the id from the run it is executing, not from `params`.

### The limitation, plainly

Today **no administrative frame is reachable by a Bot**. Bots act through runs and tools
(`runtime/tools/`); they cannot call `bot.create`, `repo.bind`, `folder.delete` or `group.delete`.
So D09 ships:

1. the **data** (`bots.role`, v12);
2. a **seam** — `require_manager(actor)` — called by every administrative operation (§8);
3. **tests** that a `worker` actor is refused and a `manager`/human actor is allowed.

This guards a path that **does not exist yet**. It is not a sandbox, and it is not a security
boundary against a process that can already write `state.db` (05 §0 excludes the same-user shell
attacker from the threat model). Its value is that **the day a Bot can dispatch admin work, the
enforcement point is already there** and the tests already pin its behaviour. It would be dishonest
to describe D09 as “Bot 权限隔离已完成”; it is “两轴数据 + 一个将来会被接上的拒绝点”.

Not gated (deliberately): reads (`bot.list/get`, `bot.presets`, `thread.*`, `run.*`), and message
sending. Being able to read the roster is not an administrative act.

## 4. D4 — Defaults and migration

- **New Bots default `worker`** (`BOT_ROLE_DEFAULT`). 「Bot 是来干活的」; a manager is an explicit
  promotion by the human. The dialog's preselected option is the preset the server marks
  `default: true` (today `worker`), so the dialog and the frame default agree without a second copy.
- **Existing Bots migrate to `worker`**, and the migration proves it: the new column is
  `NOT NULL DEFAULT 'worker'`, so every pre-v12 row reads back `worker` after the `ALTER`, and the
  migration test asserts it row by row through a real v11 database.
- `bot.create {role}` with no role, and `worker` explicitly, produce the same row. A manager is
  never a default.

## 5. Vocabulary and the single source of truth

`domain/models.py` (next to `Permission`, so a reader sees both axes together):

```python
class BotRole(StrEnum):
    MANAGER = "manager"
    WORKER = "worker"

@dataclass(frozen=True, slots=True)
class RolePreset:
    role: BotRole
    permission: Permission
    label: str          # 弹窗的选项文字
    hint: str           # 弹窗的一行说明
    default: bool = False

MANAGER_PRESET = RolePreset(BotRole.MANAGER, Permission.L2, "Manager · 管理", …)
WORKER_PRESET  = RolePreset(BotRole.WORKER,  Permission.L1, "Worker · 干活", …, default=True)
BOT_PRESETS: Final = (MANAGER_PRESET, WORKER_PRESET)
BOT_ROLE_DEFAULT: Final = WORKER_PRESET.role

def bot_role_parse(value: object) -> BotRole | None: ...   # pure, no raise
def preset_for_role(role: object) -> RolePreset | None: ...
def role_permits_manager(role: object) -> bool: ...        # 失败即收紧
```

Why `StrEnum`: the value is stored, sent in frames and rendered in badges as a string; the enum is
the one list of “roles this kernel knows”, exactly like `Permission`.

Why the presets carry the labels: the page must not own the mapping (§2). The strings are Chinese
because the UI is; they are **server data**, not a translation table.

## 6. Schema v12

### 6.1 The step

```sql
ALTER TABLE bots ADD COLUMN role TEXT NOT NULL DEFAULT 'worker'
    CHECK (role IN ('manager', 'worker'))
```

- **Append-only** (D01 Q2 / 18 §6.1): `SCHEMA_VERSION = 12`; `_MIGRATIONS[11] = _migrate_to_v12`;
  no earlier step or DDL string is edited. A fresh install is created at v12 directly; a real v11
  database is snapshotted to `<state.db>.v11.bak` **before** the first DDL.
- **Why `ALTER` instead of a D03-style rebuild**: the rebuild was needed in v10 because the column
  set, the keys and the uniqueness changed. Here the change is one additive column with a constant
  default, and SQLite accepts a `CHECK` on `ADD COLUMN`. A rebuild would suspend foreign keys and
  re-prove every child table (12 of them) for no data movement — more risk, no benefit.
- **Closed set**: the `CHECK` is real, not documentation — a test inserts `'boss'` and expects
  `sqlite3.IntegrityError`, and the migration test reads the constraint back from `sqlite_master`.
- **Backfill**: the `DEFAULT` fills every existing row with `'worker'`. The migration report records
  the bot count; the test asserts `SELECT COUNT(*) WHERE role='worker'` equals the pre-upgrade rows.
- **Discipline copied from v11** (D03/D08): own `BEGIN IMMEDIATE` / `COMMIT` / `ROLLBACK`, a
  re-entrant postcondition (the `role` column exists ⇒ done), a `.v11.bak` that is first-run-wins,
  atomic and `0600`, `PRAGMA foreign_key_check` clean, and exactly one `audit_log` report
  (`schema.migrate.v12`, subject `v11->v12`) with `{from_version, to_version, tables, columns,
  bots, backup}`.

### 6.2 Store surface

- `BotIdentity.role: str = "worker"` and `_GLOBAL_BOT_COLUMNS` gain `role`; `_row_to_identity`
  maps it.
- `BotStore.create(…, role=…)` and `BotStore.insert(…, role=…)` write it; an unknown role is
  `StateError(INVALID_PARAMS)` at the storage boundary (same discipline as
  `require_permission`), so no second write path can store a value the domain does not know.
- `ProtocolStore.update_bot_profile` accepts `role` (it is the one profile write boundary, D04a);
  `bot.update` validates the value before it gets there.
- The M3 `Bot` entity is **not** changed. Role is not an M3 concept; the M3 write path takes it as
  an extra `insert` argument and keeps the frozen 8-field payload (§7).

## 7. Frames

### 7.1 `bot.create` / `bot.update`

| Method | New input | Expansion |
|---|---|---|
| `bot.create` | `role?` (`manager`/`worker`) | absent → `worker`; permission absent → the preset's level; explicit `permission` wins |
| `bot.update` | `role?` | changes only the role; no preset re-expansion |
| `bot.set_permission` | unchanged | advanced raw level (D2) |

An unknown role is `INVALID_PARAMS` (it is not a known value; there is no `NOT_SUPPORTED` story
here). A non-string role is the same code. Nothing echoes the value in `message` (05 §4.2).

### 7.2 The `bot` payload gains a 13th field

`role` is appended **after `createdAt`** — the established additive discipline (U08 appended
`bodyModel` as the 10th message field; the contract tests assert exact membership and order). The
v10 payload becomes:

```
botId, name, permission, color, avatarSeed, provider, model, approvalMode,
folderId, originRepoId, deletedAt, createdAt, role
```

The **M3 repo-scoped** `bot` payload (`bot.list {repoId}`) stays at its frozen **8 fields**. It is a
separate, frozen contract (§4.7) and its consumer is the legacy repo panel. Role is not lost: the
row stores it and the global `bot.list` / `bot.get` carry it.

### 7.3 Where the presets are exposed: `bot.presets`

A **new sibling frame**, `bot.presets` → `{presets: [{role, label, hint, permission, default}]}`.

| Candidate | Why not |
|---|---|
| a field on `bot.list` | `bot.list` returns a **bare array** (`bot[]`). Adding a sibling key changes the array into an object and breaks every existing consumer, or adds the same object to every element. |
| a field on `settings.get` | Settings are user preferences (U07/D08); the preset table is Bot-domain data, and `settings.set` would then have a meaningless shape. |
| hardcode the two options in the page | The exact drift D08's `protocols` ruling forbids: the page would claim a mapping the kernel may have changed. |
| a constant in the page's boot HTML | Same drift, one layer earlier. |

`bot.presets` is read-only, cheap, and mirrors the `provider.list.protocols` precedent: **the page
renders options from a framed list**. If the frame fails, the dialog shows the error and disables
创建 (no silent fallback to a hardcoded pair).

## 8. The seam

```python
# api/roles.py
def require_manager(actor: str | None, *, bots: BotRoleLookup) -> None:
    """`actor=None`（本地人）→ 放行；`actor=<botId>` → 该 Bot 的 role 决定。
    未知 actor / 非 manager → ProtocolError(PERMISSION_DENIED)；失败即收紧。"""
```

- It raises the **registered** `PERMISSION_DENIED` (05 §2 / 07 §1.3). No new code (D5).
- The services are `@guarded`, so the `ProtocolError` leaves the frame as `ok:false` with that code.
- Call sites (all gain a keyword-only `actor: str | None = None`; the gateway keeps calling with one
  positional argument, so the human path is unchanged):

| Service | Gated methods |
|---|---|
| `BotsService` (`api/protocol_rpc.py`) | `create`, `update`, `delete` |
| `BotService` (`api/bots.py`) | `set_permission` (05 §2.3: a Bot never rewrites its own level) |
| `FoldersService` | `create`, `rename`, `delete` |
| `GroupsService` | `create`, `update`, `delete`, `add_members`, `remove_members` |
| `RepoRpc` (`api/repo_rpc.py`) | `bind`, `unbind` |

The gated set is a superset of the brief's “bot create/update/delete, repo bind/unbind, folder and
group create/delete”: “修改” and “包括成员” in the issue's own words are administrative acts, so
rename and membership ride the same seam. Extra gating is stricter, never looser; the human path is
still `actor=None`.

- `bots` is the lookup (`BotStore.get_global`, which includes tombstones). Missing lookup or missing
  actor row ⇒ **deny** (fail closed). A service constructed without a lookup therefore still refuses
  a Bot actor instead of silently allowing it.
- The seam does **not** read `params["actor"]` (self-report is not identity). Tests call the service
  method with `actor=` directly, which is exactly how a future dispatcher will.

## 9. Boundary matrix (as implemented)

| Operation | human (`actor=None`) | `worker` actor | `manager` actor |
|---|---|---|---|
| `bot.list` / `bot.get` / `bot.presets` | allow | allow | allow |
| `bot.create` / `bot.update` / `bot.delete` | allow | **PERMISSION_DENIED** | allow |
| `bot.set_permission` | allow | **PERMISSION_DENIED** | allow |
| `repo.bind` / `repo.unbind` | allow | **PERMISSION_DENIED** | allow |
| `folder.create` / `folder.rename` / `folder.delete` | allow | **PERMISSION_DENIED** | allow |
| `group.create` / `group.update` / `group.delete` | allow | **PERMISSION_DENIED** | allow |
| `group.members.add` / `group.members.remove` | allow | **PERMISSION_DENIED** | allow |
| `thread.*` / `run.*` / `message` sending | allow | allow | allow |
| `runner.policy_for` (filesystem/git) | unchanged | unchanged | unchanged |

“allow” is not “bypasses the other rules”: a manager still needs a sufficient `permission` for the
**execution** axis, and every pre-existing validation (name shape, `L3/L4` refusal, tombstones,
group-with-threads) still runs. The two axes compose; neither substitutes for the other.

## 10. UI

- `#newbot-modal` `#nb-perm` becomes the **role** select: two options, labels/hints from
  `bot.presets`, preselection from `default`. The hint line under it shows what the choice expands
  to. The page sends `role` only; the server expands the permission (the mapping has one owner).
- The rail Bot row gets a visible **role badge** (`manager` / `worker`); the Bot detail panel’s
  “工作区” card gets a `角色` row next to the existing `权限` row. The badge text is the role id —
  the user’s own vocabulary.
- `#charter-permission` (the advanced raw level) is unchanged. The `data-wired` / `M5` contract of
  the settings pane is untouched.
- The legacy S8 repo-scoped inline form (`#bot-create-form`, its own `#bot-create-permission`
  select) is **out of scope**: the issue names the create dialog (U01b), and that panel is the M3
  repo view. It still speaks raw levels, which is consistent with D1/D2 (permission remains a
  first-class writable field). Retiring it belongs to the shell-cleanup slice; recorded in §12.

## 11. Acceptance → test map

| # | Acceptance | Test |
|---|---|---|
| AC1 | v11 database upgrades to v12, every row preserved, `role='worker'` for every existing Bot | `tests/test_schema_v12.py::test_v11_database_upgrades_to_v12_and_backfills_worker` |
| AC2 | `.v11.bak` is a genuine openable v11 database, first-run-wins, checksum reported | `…::test_upgrade_leaves_a_restorable_v11_backup_with_a_checksum_report` |
| AC3 | fresh install is v12 with no backup | `…::test_fresh_database_is_created_at_v12_without_a_backup` |
| AC4 | reopening is a no-op (no second report) | `…::test_reopening_a_v12_database_is_a_no_op` |
| AC5 | a failed v12 step leaves v11 unchanged, backup already written; repaired DB upgrades | `…::test_failed_v12_step_leaves_the_v11_database_unchanged` |
| AC6 | crash between COMMIT and version write is re-entrant | `…::test_crash_between_v12_commit_and_version_write_is_reentrant` |
| AC7 | the column is `NOT NULL`, default `worker`, and the closed set refuses `'boss'` | `…::test_role_column_is_not_null_defaulted_and_closed` |
| AC8 | presets are the single source: ids/expansion/label/hint/default | `tests/test_bot_roles.py::test_presets_expand_to_the_documented_pairs` |
| AC9 | `bot.create` accepts `role`, defaults worker, explicit permission wins | `tests/test_bot_roles.py::test_create_expands_role_and_defaults_to_worker` |
| AC10 | `bot.update {role}` changes only role; bad role → `INVALID_PARAMS` | `tests/test_bot_roles.py::test_update_role_is_orthogonal_to_permission` |
| AC11 | global payload carries `role` (13th field); M3 payload stays 8 | `tests/test_bot_roles.py::test_payload_carries_role_and_presets_frame_is_the_server_table` + `::test_legacy_repo_scoped_create_also_carries_role` + `tests/test_domain_protocol.py` |
| AC12 | `bot.presets` returns exactly the server table | `tests/test_bot_roles.py::test_payload_carries_role_and_presets_frame_is_the_server_table` + conformance `tests/protocol_cases.py` |
| AC13 | worker actor refused on bot delete; manager/human allowed | `tests/test_bot_roles.py::test_require_manager_gate_on_bot_delete` |
| AC14 | worker actor refused on repo bind/unbind before the service is touched | `tests/test_bot_roles.py::test_worker_cannot_bind_a_repo` / `::test_worker_cannot_unbind_a_repo` |
| AC15 | folder/group admin ops refused for a worker actor | `tests/test_bot_roles.py::test_folder_and_group_admin_ops_are_gated` |
| AC16 | the page renders the two presets from the frame; no hardcoded pair; badge present | `tests/test_bot_roles.py::test_page_renders_presets_from_the_frame` + parity `u01b_shell.mjs` |
| AC17 | 05-security explains the two axes; 07 lists the fields; 18 records v12 | doc gates (`tests/test_gate_docs.py` / review) |
| AC18 | `check.sh fast`, `all`, parity | CI + local |

## 12. Open questions / non-goals

1. **The legacy repo-scoped create form** (§10) still offers ladder values. It is not contradictory
   (permission is still a real axis), but it is a second create surface. Follow-up: retire it or
   give it the same presets when the workbench shell is cleaned up.
2. **`role` is not inherited by anything.** It is a property of one Bot row; groups do not have a
   role, and a manager Bot is not automatically a member of anything.
3. **No user model.** A future multi-user build must re-open D3: `actor=None` means *the local
   human*, which is only sound while there is exactly one human.
4. **A future dispatcher must pass the actor.** Until then the seam's Bot branches are only
   exercised by tests. This is stated in §3 rather than hidden.
5. **The badge label** uses the role id (`manager` / `worker`), not the dialog label
   (`Manager · 管理`), so the row stays narrow. The dialog label comes from the frame; the badge
   does not need to.