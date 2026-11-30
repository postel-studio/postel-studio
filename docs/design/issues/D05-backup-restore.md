# D05 · State backup/restore, migration safety and the upgrade guide

- **Milestone** M4 · **Deps** D01 (schema v8, merged), D02 (schema v9, merged), D03 (schema v10,
  merged — final M4 schema) · **Priority** P0
- **User path**: a user who runs Postel Studio on a real installation can take **one verifiable
  backup** of everything the kernel owns (`state.db`, the JSONL transcripts, the token-free GitHub
  account file) **before** upgrading, wipe the state root, restore that backup and get the *same*
  database content and a working kernel back. A backup that is truncated, edited or produced by a
  **newer** kernel is refused *before* a single byte is written to the state root. A migration that
  fails at any step (v8/v9/v10) leaves the previous schema intact and its `.vN.bak` on disk, and
  that `.vN.bak` is restorable with the same command. The `.vN.bak` retention rule is written down
  and reported by the tool, so "what may I delete?" has one answer instead of folklore. Every one
  of those paths has a page in [`docs/upgrade-guide.md`](../../upgrade-guide.md) quoting the real
  command output.

This document is the contract for the slice. Flags, file names, manifest keys, error codes and the
migration-safety semantics below are fixed once this commit lands (09 §1.1). Open questions are in
§13.

## 1. Background

Three facts shape this slice, and none of them is "add a `cp` command":

1. **The kernel's state is two kinds of file with different consistency rules.** `state.db` is
   SQLite in WAL mode (`storage/db.py:_connect`) — a filesystem copy of a *running* kernel's
   `state.db` can miss committed pages still in `-wal`, and a copy of a *stopped* one can still be
   torn unless the copy is atomic. The transcripts are append-only JSONL files
   (`<state_root>/transcripts/<thread_id>.jsonl`, R06 D4), written before their index row, so a
   backup that takes the DB and the transcripts at different instants can restore an index that is
   ahead of (or behind) its own evidence. The backup must therefore use the **SQLite backup API**
   (one consistent DB snapshot, including committed WAL content, without stopping the kernel) and
   copy the transcripts, then record checksums so a restore can prove what it received.
2. **There is no down-migration** (D01 D9, doc 06 §7: only additive steps). The only honest way
   back from a bad upgrade is restoring the snapshot the migration wrote first. D01/D02/D03 each
   proved their `.vN.bak` is *openable*; none of them proved it is **restorable through a shipped
   command**, and none of them told the user when it is safe to delete. That is this slice.
3. **A newer schema is currently only diagnosed, not refused by the kernel.** `doctor` reports
   `fail` for `user_version > SCHEMA_VERSION` (`diagnostics.py:287`), but `open_state_db` happily
   opens such a database and every store writes to it — a downgrade attempt that silently corrupts
   a future schema. Measured on the merged tree before this slice:

   ```text
   $ uv run python /tmp/probe_newer.py
   opened a newer-schema db WITHOUT refusal
   byte-identical: True size 364544
   ```

   So D05 closes the other half: the kernel refuses, `doctor` still diagnoses, and both leave the
   file byte-identical.

Secrets are the third rail: `remote_accounts.token_ref` is a **vault entry name**
(doc [18 §3.3](../18-schema-v8.md#33-remote--identity), amended by D04a), and the vault lives at
`<state_root>/vault/` with its master key at `vault/master.key` (or keyring/`POSTEL_VAULT_KEYRING`).
A backup of the state root must therefore be **explicitly partial**: it must not copy the vault,
the master key, the session token, the kernel lock, `server.json` or the logs, and it must not
*require* the secret to be restorable — a restored account row with no vault entry is a state the
runtime already handles fail-closed (`needs_reauth`), and the user is told which entry is missing.

## 2. Acceptance criteria

Each criterion is behaviour a user (or the next kernel boot) can observe. Test names map in §9.

| # | Acceptance |
|---|---|
| AC1 | `postel-studio backup` writes a **verified backup** of the state root: the SQLite snapshot (taken with `Connection.backup`, not `copyfile`), every `transcripts/*.jsonl`, and `github/account.json` when present. Payload files are `0600`, directories `0700`; the database copy is a **single self-contained file** (`journal_mode=DELETE`, no `-wal`/`-shm` beside it) with `PRAGMA integrity_check=ok` and the recorded schema version; every payload file's `size` and `sha256` land in `manifest.json` (written atomically). The manifest also records the **names** of the vault entries the database references (`remote_accounts.token_ref`) and the exact list of paths that were *not* copied. |
| AC2 | The backup contains **no secret material**: no `vault/`, no `master.key`, no `token`, no `kernel.lock`, no `server.json`, no `logs/`, no `audit.jsonl`, no `.vN.bak`. The manifest holds **entry names only** — a `token_ref` that fails the entry-name shape **or** the credential-shape scan (`security.redact.contains_secret`, so `ghp_<36>` is caught even though it matches `[a-z0-9._-]`) is reported as `<invalid reference>` and never echoed; no vault value appears in the manifest or in the command output. The database payload is the user's own data copied verbatim — a malformed pointer column is reported, not rewritten by the backup tool. |
| AC3 | `backup` on a state root without `state.db` refuses with `BACKUP_EMPTY_STATE` and writes **nothing** (no backup directory, no file). |
| AC4 | `backup` is safe **while the kernel is running**: with a second connection holding an uncommitted write transaction the command still succeeds, the snapshot contains every committed row and **none** of the uncommitted one, `integrity_check` is `ok`, and the state root's `state.db` is byte-identical afterwards (the backup does not mutate the state it copies). |
| AC5 | **Round-trip**: `backup` → wipe the whole state root → `restore <dir>` → every table has identical rows and the schema signature is identical, every transcript file is byte-identical, `github/account.json` is back, `integrity_check=ok`, and the kernel works: `doctor` reports no `fail`, and `RepoStore` / `BotStore` / `SQLiteRunStore` read the restored state (repos listed, bots listed, transcript reload consistent with the index). |
| AC6 | `restore` **refuses a corrupt or incomplete backup before writing anything**: truncated database, tampered transcript, missing payload file, unreadable/malformed manifest, a manifest path that escapes the backup directory (`../…` / absolute), and a checksum mismatch are each refused with `BACKUP_CORRUPT` or `BACKUP_INVALID`, and the state root is byte-identical and file-for-file unchanged afterwards. |
| AC7 | `restore` refuses an **incompatible** backup with `BACKUP_INCOMPATIBLE`: a manifest whose `format_version` is newer than this kernel supports, and a database whose `user_version` is newer than `SCHEMA_VERSION`. A backup from an **older** schema is accepted; the next start migrates it and writes the corresponding `.vN.bak`. |
| AC8 | Restoring over an **existing state** is refused with `RESTORE_TARGET_EXISTS` unless `--force` is given. With `--force` the previous `state.db` (and its `-wal`/`-shm`) and every conflicting payload file are **moved aside** to `<name>.pre-restore-<stamp>` (`0600`) — never deleted — and the command reports where they went. |
| AC9 | `restore` refuses while the kernel is running (`KERNEL_ALREADY_RUNNING`, the lock's pid is alive). `restore --check <dir>` verifies the backup and reports the blockers (kernel running, existing state) **without writing anything**, so "is this backup good?" can be answered before a rollback is attempted. |
| AC10 | A **raw migration snapshot** (`state.db.vN.bak`) is restorable with the same command (the source may be a file): accepted only when it is a real SQLite database, `integrity_check=ok`, contains the `repos` table and has `user_version <= SCHEMA_VERSION`; anything else is refused with `BACKUP_INVALID`/`BACKUP_CORRUPT`. |
| AC11 | **Migration safety across v8/v9/v10**: when the step at any of the three versions fails, `user_version` stays at the previous version, no object of the failed step exists, every pre-existing row is intact, the previous version's `.vN.bak` is on disk — and the shipped `restore` accepts that `.vN.bak` and produces a database at the previous version with the pre-upgrade rows. |
| AC12 | **Newer schema is refused, not just diagnosed**: `doctor` reports `fail` and the file is byte-identical; `open_state_db` now raises `SCHEMA_TOO_NEW` (and the CLI prints the code, exit 1) instead of opening a future schema read-write; `backup` and `restore` refuse such a database with `BACKUP_INCOMPATIBLE`. |
| AC13 | **Retention is written down and reported**: `backup` lists every `.vN.bak` present (version, size, and `.tmp` leftovers flagged as incomplete) and **never deletes** them; the rule and the exact delete command live in `docs/upgrade-guide.md` and doc 18 §6.2; the backup payload never contains a `.vN.bak`. |
| AC14 | `bash scripts/check.sh all` is green, the code map gains the new module page plus the change-impact row, `docs/design/18-schema-v8.md` §6.2 records the retention split, `tests/test_reverse_checks.py` gains three D05 injections (append-only), and this spec is the branch's **first commit**. |

## 3. Scope

**In scope**

- `src/postel_studio/storage/backup.py` (new, L0): backup format, snapshot, manifest, verification,
  restore, `.vN.bak` retention report. Documented API + CLI.
- `src/postel_studio/__init__.py`: `backup` / `restore` subcommands (lazy imports, like `doctor`).
- `src/postel_studio/storage/db.py`: the `SCHEMA_TOO_NEW` guard in `migrate()` (plus the exception
  type). **No schema change** — v10 stays final, `_MIGRATIONS` is untouched.
- `docs/upgrade-guide.md` (new, English, user-facing), `docs/design/18-schema-v8.md` §6.2,
  `docs/design/07-api-contract.md` §1.3 (non-frame codes only), this spec.
- `tests/test_backup_restore.py` (new); extensions in `tests/test_schema_v10.py`
  (newer-schema refusal: kernel side) and `tests/test_reverse_checks.py` (D05 #1–#3).
- `docs/codemap/` (new module page, index rows, change-impact row, one pitfall entry,
  `scripts/gate-layers.py` registration for the new module).

**Out of scope (owned by other slices)**

| Behaviour | Owner |
|---|---|
| Any schema change / new table / new column | none — v10 is the final M4 schema |
| Backup *scheduling* (routines) | out of the 70–80% scope (doc 15 §1.2) |
| Shipping the vault (secrets) inside a backup; vault export/rotate | G02 (`security/vault.py`) |
| A GUI button for backup/restore | U-series (this slice is CLI + kernel API) |
| `postel-studio uninstall` / state-root deletion command | Q05 / packaging (doc 15 §1.1) |
| Remote/off-machine backup targets (S3, rsync) | not scheduled |

## 4. Key rulings (D1…D12, fixed by this commit)

### D1 — The command path is the CLI (`backup` / `restore`), not a kernel RPC

Restore must happen **while the kernel is stopped** (a live kernel holds WAL handles and rewrites
`state.db`), and backup must work **before the kernel has ever started** (a user who wants a
snapshot of an old installation). Both are incompatible with a WS RPC that only exists while the
kernel is up. The CLI already has `serve` / `doctor` / `version` as the user-facing surface
(`__init__.py`), so the new command is `postel-studio backup` / `postel-studio restore <source>`.
`postel_studio.storage.backup` is also a documented kernel API for embedders/tests; the CLI is a
thin renderer over it (no business logic in `__init__.py`, per `03-modules/entry.md`).

### D2 — The backup is a directory with a `manifest.json` (no new dependency, no tar)

A single-file archive would need `tarfile`'s filter caveats (extraction safety) or a zip of a
SQLite file with the same problem; a directory plus a checksummed manifest is inspectable with
plain `ls`/`sha256sum`, needs no dependency, and lets `restore` verify **each** file before writing
**any** of them. Extraction-path attacks are handled by refusing manifest paths that are absolute
or contain `..` (§4.6).

```
<backup-dir>/
  manifest.json          # format, format_version, created_at, app_version, schema_version,
                         # state_root_name, files[{path,size,sha256}], vault_refs[], omitted[]
  state.db               # the SQLite snapshot (journal_mode=DELETE, self-contained, 0600)
  transcripts/<id>.jsonl # only the files that exist; 0600
  github/account.json    # only when present; token-free by contract (G02 D7)
```

### D3 — The default destination is **outside** the state root

`backup` defaults to `<state-root>.backups/<UTC stamp>/` — a **sibling** of the state root
(`~/.postel-backups/20261130T060000Z`). Wiping the state root is the whole point of a restore, so a
backup inside it would be destroyed by the very step it protects against; an explicit `--out`
pointing inside the state root is refused with `BACKUP_INSIDE_STATE_ROOT`. The stamp is
`%Y%m%dT%H%M%SZ` (UTC); an existing directory gets `-2`, `-3`, … — never overwritten.

### D4 — Payload is exactly "the state that matters", and secrets are never in it

Copied: `state.db`, `<state-root>/transcripts/*.jsonl`, `<state-root>/github/account.json`.
**Not** copied (and listed in the manifest's `omitted`): `vault/`, `master.key`, `token`,
`kernel.lock`, `server.json`, `logs/`, `audit.jsonl`, `state.db.vN.bak` / `.tmp`,
`state.db-wal`/`-shm` (the snapshot already contains committed WAL content). `audit.jsonl` is
omitted because it is a local permission log, not kernel state; the guide says so and tells the
user to copy it by hand if they want it. `github/account.json` **is** copied: it is token-free by
contract (no credential, no prefix of one, no auth header — G02 D7), and a restore that forgot who
was connected would silently disconnect the user.

### D5 — The snapshot uses the backup API, from a read-only session, and is published atomically

`Connection.backup` copies a consistent database including committed-but-not-checkpointed WAL
content, and does not block writers (`storage/db.py:_write_v*_backup` already uses it for the
migration snapshots). The source connection is opened read-write and immediately put in
`PRAGMA query_only=ON`: opening a **WAL** database with `mode=ro` still creates `-wal`/`-shm` in
the state root, while `query_only` gives a session that cannot write a row and leaves the
directory layout alone (measured: `state.db` sha256 unchanged, no side files). The copy is then
switched to `journal_mode=DELETE` so the backup is one self-contained file (a `-wal` next to a
backup would be an easy thing to lose when copying it to another machine), verified with
`PRAGMA integrity_check`, written as `<name>.tmp` → `0600` → rename, and `-wal`/`-shm` leftovers of
the staging connection are removed.

### D6 — The manifest is the checksum authority; verification precedes every write

`restore` **first** verifies: manifest readable and `format`/`format_version` understood; every
declared file exists, matches `size` and `sha256`; no path escapes the backup directory; the
database opens, `integrity_check=ok`, `user_version` equals the manifest's `schema_version` and is
`<= SCHEMA_VERSION`; a raw `.vN.bak` is checked for the SQLite header, `integrity_check`, the
`repos` table and its own `user_version`. Only then does it touch the state root. After writing it
re-hashes the restored `state.db` and re-runs `integrity_check`; a mismatch is
`RESTORE_VERIFY_FAILED` (the pre-restore copy is still on disk). A backup nobody can verify is
decoration — same rule as the migration reports (D01 D8).

### D7 — Restore moves the previous state aside; it never deletes user data

With `--force`, the conflicting `state.db` **and its `-wal`/`-shm`** are renamed to
`state.db.pre-restore-<stamp>` before the new file is written (an old `-wal` beside a new database
is silent corruption, so it goes with the database). Conflicting payload files
(`transcripts/<id>.jsonl`, `github/account.json`) are moved the same way. Nothing is ever deleted;
`09 §5`/'never auto-delete user files' applies to backup tooling hardest of all. Each write is
`<name>.tmp` + `os.replace`, and every directory created is `0700`.

### D8 — A raw `.vN.bak` is a first-class restore source

There is no down-migration (D01 D9), so rolling back a schema means restoring the snapshot the
migration wrote *first*. Rather than documenting `cp` by hand, `restore` accepts a **file**: a
`.vN.bak` is verified (`integrity_check`, `repos` table, `user_version <= SCHEMA_VERSION`) and then
copied with the same move-aside + atomic-write discipline. The difference from a manifest backup is
explicit in the report: a raw snapshot carries no checksum manifest, so its integrity check *is*
its verification; a manifest backup is verified file by file.

### D9 — `.vN.bak` retention: one generation per version, reported, never auto-deleted

The rule (also in `docs/upgrade-guide.md` §6 and doc 18 §6.2):

| File | Written when | Keep until | May the user delete it? |
|---|---|---|---|
| `state.db.v7.bak` | first v8 open of a database with user data | the v8 kernel has booted successfully **once** | yes, once the tool has confirmed it is not needed (it is never needed again after a successful boot) |
| `state.db.v8.bak` | first v9 open | the v9 kernel has booted once | yes (same rule) |
| `state.db.v9.bak` | first v10 open | the v10 kernel has booted once **and** a `postel-studio backup` has been taken and verified (`restore --check`) | yes — but this is the file that rolls back the M4 upgrade, so keep it until the new install is proven |
| `state.db.vN.bak.tmp` | a crash while writing a snapshot | — | yes, immediately: a `.tmp` was never a valid snapshot |

Nothing in the kernel or the CLI deletes a `.vN.bak` automatically. `backup` **reports** them
(version, size, `.tmp` flagged incomplete) and prints the delete command for the ones the policy
says are disposable. That is the whole "implementation": a rule the tool states, plus tests that
prove it states it and does not act on it.

### D10 — The kernel refuses a newer schema (`SCHEMA_TOO_NEW`)

`migrate()` reads `user_version` first and raises `SchemaTooNewError` when it is greater than
`SCHEMA_VERSION`, **before** any chmod/DDL, and `open_state_db` closes the connection and re-raises.
The CLI's `serve` branch prints `SCHEMA_TOO_NEW: …` to stderr and returns 1 (same shape as
`KERNEL_ALREADY_RUNNING`). `doctor` keeps its read-only `fail` (S19 D2) — diagnosis and refusal are
two different jobs and the file stays byte-identical under both. This is a behaviour change to a
documented "版本够高就什么都不做": the docstring, the code map and `07 §1.3` change with it, and
`tests/test_schema_v10.py` extends its newer-schema test instead of duplicating it.

### D11 — New error codes go in the **non-frame** table of `07 §1.3`

Backup/restore errors never travel as WS frames; they are CLI stderr codes with exit codes, exactly
like `KERNEL_ALREADY_RUNNING` / `LISTEN_FAILED`. They are added to a new subsection of
`07 §1.3` ("备份 / 恢复与 schema 版本错误码（非协议帧）") and **not** to `api/errors.ERROR_TEXT`
(which is the frame-code → user-text map; adding CLI codes there would make
`tests/test_states.py::test_no_undocumented_code_has_text` fail). No protocol surface changes.

### D12 — The new command speaks English

`docs/LANGUAGE.md` (rule 3: new documents are English) is about documents; the new CLI text is
part of the same new user surface (the guide quotes it), so it is English while the existing
commands keep their Chinese output. No bilingual duplicate: the guide quotes the English output
verbatim. When the older commands are translated, `backup`/`restore` need no change.

## 5. The backup format (authoritative)

```json
{
  "format": "postel-state-backup",
  "format_version": 1,
  "created_at": 1796104800.0,
  "app_version": "0.2.0",
  "schema_version": 10,
  "state_root_name": ".postel",
  "files": [
    {"path": "state.db", "size": 364544, "sha256": "3f2a…"},
    {"path": "transcripts/01J8Z.jsonl", "size": 1204, "sha256": "9c1b…"},
    {"path": "github/account.json", "size": 302, "sha256": "7d0e…"}
  ],
  "vault_refs": ["github.access_token"],
  "omitted": ["vault/", "master.key", "token", "kernel.lock", "server.json", "logs/",
              "audit.jsonl", "state.db.vN.bak"]
}
```

- `format` must be `postel-state-backup`; `format_version` is the only compatibility gate at the
  envelope level (a newer `format_version` is `BACKUP_INCOMPATIBLE`, not "best effort").
- `files[].path` is **relative**, POSIX separators, no `..`, no absolute path, no duplicate entry;
  `restore` refuses anything else (`BACKUP_INVALID`) before touching the state root.
- `schema_version` is the `PRAGMA user_version` of the snapshot, read back from the copy.
- `vault_refs` are entry **names** matching the vault's entry-name shape; a value that does not
  look like one is reported as `"<invalid reference>"` (never echoed) — a token accidentally
  written into `token_ref` must not be copied into a file the user might send to someone.
- `omitted` is the documented list from D4, written into the manifest so a backup is self-describing
  about what it does *not* contain.

## 6. Boundary matrix (enumerated from the state model, not from the happy path)

| Entity / situation | Boundary | What must happen |
|---|---|---|
| backup | kernel running (WAL, active writer) | succeeds; snapshot = last committed state; source `state.db` byte-identical |
| backup | writer holds an **uncommitted** transaction | snapshot excludes the uncommitted row; no error; writer unaffected |
| backup | empty state root (no `state.db`) | `BACKUP_EMPTY_STATE`, nothing written |
| backup | state root has `transcripts/` but the dir is empty | backup succeeds, no transcript entries |
| backup | `github/account.json` present / absent | copied / absent from manifest, both fine |
| backup | `--out` inside the state root | `BACKUP_INSIDE_STATE_ROOT`, nothing written |
| backup | destination already exists (same second) | `-2` / `-3` suffix; never overwritten |
| backup | vault + master key + token + lock + logs + `.vN.bak` + `audit.jsonl` present | none of them copied; all listed in `omitted`; no vault value in the tree |
| backup | `remote_accounts.token_ref` is a token-shaped value (data bug) | reported as `<invalid reference>`; the value appears nowhere in the manifest |
| restore | clean state root (nothing there) | full restore, then kernel works |
| restore | existing state root (db/transcripts/account) | `RESTORE_TARGET_EXISTS` without `--force`; with `--force` every conflict moved to `.pre-restore-<stamp>` |
| restore | stale `state.db-wal`/`-shm` next to the target | moved aside with the old database (never left beside the new one) |
| restore | kernel running (live pid in `kernel.lock`) | `KERNEL_ALREADY_RUNNING`, nothing written |
| restore | `--check` with blockers | report lists blockers, exit 1, nothing written |
| restore | truncated database file | `BACKUP_CORRUPT`, state root unchanged |
| restore | transcript edited after the backup | `BACKUP_CORRUPT` (checksum), state root unchanged |
| restore | payload file deleted | `BACKUP_CORRUPT` |
| restore | `manifest.json` missing / not JSON / wrong `format` | `BACKUP_INVALID` |
| restore | manifest path `../escape` / absolute path / duplicate | `BACKUP_INVALID` |
| restore | `format_version` newer than supported | `BACKUP_INCOMPATIBLE` |
| restore | db `user_version` newer than `SCHEMA_VERSION` | `BACKUP_INCOMPATIBLE` |
| restore | db `user_version` older (v9 backup) | accepted; next start migrates up and writes `.v9.bak` |
| restore | raw `.vN.bak` (file source) | accepted when it is a real Postel database (`repos` table, integrity ok, version in range) |
| restore | raw file that is not SQLite / not a Postel DB | `BACKUP_INVALID` |
| restore | backup taken on a different state-root path | accepted (`state_root_name` is informational; paths in the manifest are relative) |
| restore | vault missing after restore (`master.key`/keyring gone) | restore succeeds; the account row survives with a dangling `token_ref`; the command lists the missing entries and the runtime stays fail-closed (`needs_reauth`) |
| restore | `--force` while the previous state has a `.pre-restore-*` collision | suffix `-2`/`-3`; nothing overwritten |
| migration | v8/v9/v10 step fails | previous version, no partial object, rows intact, `.vN.bak` present |
| migration | `.vN.bak` restored through the tool | previous version + pre-upgrade rows; next start migrates up |
| migration | `user_version > SCHEMA_VERSION` | `doctor` fail + byte-identical; kernel `SCHEMA_TOO_NEW`; backup/restore `BACKUP_INCOMPATIBLE` |

## 7. Recovery / rollback (documented, not automated)

After a bad upgrade the order is always: **stop the kernel** → verify the snapshot → restore it →
`doctor` → start. Rollback from the M4 upgrade (v10 → v9) additionally needs the **older package**:

```bash
postel-studio backup --out ~/postel-before-rollback   # keep the v10 state for forensics
postel-studio restore ~/.postel/state.db.v9.bak --force
uv tool install 'postel-studio==<previous version>'   # the v9 kernel
postel-studio doctor && postel-studio serve
```

The exact commands, with the real output, are in [`docs/upgrade-guide.md`](../../upgrade-guide.md).
`restore` never deletes the state it replaced: the v10 database is at
`state.db.pre-restore-<stamp>`, so a wrong rollback is itself reversible.

## 8. Retention policy (authoritative table)

See D9. The user-facing statement is: **"a `.vN.bak` is the one file that can roll the upgrade
back; keep the newest one until the new version has booted and you have a verified backup, then
delete the older ones. `.bak.tmp` files are always garbage. Nothing is ever deleted for you."**

## 9. Acceptance → test mapping

All tests use real SQLite files and real directories under `tmp_path`; nothing is mocked. The v9
fixture is built by replaying the shipped migration code, like `tests/test_schema_v10.py`.

| Acceptance | Test |
|---|---|
| AC1 | `tests/test_backup_restore.py::test_backup_is_a_verified_self_contained_snapshot` |
| AC2 | `tests/test_backup_restore.py::test_backup_contains_no_secret_material` |
| AC3 | `tests/test_backup_restore.py::test_backup_of_an_empty_state_root_is_refused_and_writes_nothing` |
| AC4 | `tests/test_backup_restore.py::test_backup_while_a_writer_holds_an_uncommitted_transaction` |
| AC5 | `tests/test_backup_restore.py::test_backup_then_wipe_then_restore_round_trips_every_row` |
| AC6 | `tests/test_backup_restore.py::test_restore_refuses_a_corrupt_backup_before_writing` … `::test_restore_refuses_a_manifest_path_that_escapes_the_backup` |
| AC7 | `tests/test_backup_restore.py::test_restore_refuses_an_incompatible_backup` and `::test_restore_accepts_an_older_schema_backup_and_the_next_start_migrates_it` |
| AC8 | `tests/test_backup_restore.py::test_restore_over_an_existing_state_requires_force_and_keeps_the_old_one` |
| AC9 | `tests/test_backup_restore.py::test_restore_refuses_while_the_kernel_is_running` and `::test_restore_check_reports_blockers_without_writing` |
| AC10 | `tests/test_backup_restore.py::test_a_raw_migration_snapshot_is_restorable` |
| AC11 | `tests/test_backup_restore.py::test_a_failed_migration_at_any_version_leaves_a_restorable_snapshot` |
| AC12 | `tests/test_schema_v10.py::test_newer_schema_is_refused_by_doctor_and_left_untouched` (extended: kernel refusal) and `tests/test_backup_restore.py::test_a_newer_schema_is_refused_by_backup_restore_and_the_kernel` |
| AC13 | `tests/test_backup_restore.py::test_backup_reports_retention_and_never_deletes_a_snapshot` |
| AC14 | `bash scripts/check.sh all`; `tests/test_reverse_checks.py` injections `D05 #1..#3` (both re-runnable via `uv run python scripts/evidence.py d05`); `uv run python scripts/check-spec-first.py` |

## 10. Reverse injections (09 §2.1)

| # | Injected defect | Must turn red |
|---|---|---|
| D05 #1 | `restore` stops comparing the manifest's `sha256` with the payload | `test_restore_refuses_a_corrupt_backup_before_writing` (the tampered-transcript case) |
| D05 #2 | the v9 migration snapshot is written under the wrong name (`_V9_BACKUP_SUFFIX`) | `test_a_failed_migration_at_any_version_leaves_a_restorable_snapshot` |
| D05 #3 | `restore` stops checking whether the kernel is running | `test_restore_refuses_while_the_kernel_is_running` |

Each injection must fail with an **assertion** (or `DID NOT RAISE`), never on a
`TypeError`/`NameError` — the harness enforces that.

## 11. Executable evidence

09 §3.4 (C07 D8): **通过的计数不贴，贴命令**；注入失败的原始输出仍然贴（那是被修掉的那个失败，
没有回退就没法再生成）。The state root used for the CLI blocks was a real one
(`docs/codemap/03-modules/storage-backup.md` explains why each of these is the interesting one).

### 11.1 The slice's own tests (real SQLite files and real directories)

```bash
$ uv run python scripts/evidence.py d05
```

```text
evidence · d05 — backup / restore round-trips state and refuses what it cannot verify
spec: docs/design/issues/D05-backup-restore.md
registry: scripts/evidence/d05.toml

[1/2] slice-tests — PASS
      67 passed in <t>
[2/2] reverse-injection — PASS
      3 passed in <t>

digest sha256:65abd44e9bcf9595 · commands 2 · failed 0
```

`slice-tests` = `tests/test_backup_restore.py` + `test_schema_v10.py` + `test_schema_v8.py` +
`test_schema_v9.py` (AC1–AC13 live there); `reverse-injection` = the three D05 locks in §11.7.
Any failing command makes `evidence.py` exit non-zero.

### 11.2 backup → wipe → restore → the kernel works

```text
$ postel-studio backup
postel-studio backup
state root: /tmp/d05demo/home
schema: v10
backup: /tmp/d05demo/evidence
  state.db  364544 B  sha256 3284138bb8164191...
  transcripts/01J8Z3K4M5N6P7Q8R9S0T1V2W3.jsonl  240 B  sha256 4bd5b6dec10a4817...
  vault entries referenced (names only): (none)
  omitted: vault/, master.key, token, kernel.lock, server.json, logs/, audit.jsonl, state.db.vN.bak, state.db-wal, state.db-shm

the backup does not contain secrets: copy vault/ and master.key yourself if you need the stored tokens back
Snapshots are never deleted by this tool. A .vN.bak is the only way back from an upgrade: keep the newest one until the new version has booted once and a verified backup exists.
  state.db.v7.bak               94208 B  (v7)

$ postel-studio restore --check /tmp/d05demo/evidence --home /tmp/d05demo/evidence-target
postel-studio restore --check
source: /tmp/d05demo/evidence  (directory backup, schema v10)
ok: the backup verifies and nothing blocks a restore

$ rm -rf /tmp/d05demo/home && postel-studio restore /tmp/d05demo/evidence --home /tmp/d05demo/home2
postel-studio restore
state root: /tmp/d05demo/home2
source: /tmp/d05demo/evidence  (directory backup, schema v10)
verified: 2 payload file(s) match the manifest checksums; database integrity ok
restored: state.db
restored: transcripts/01J8Z3K4M5N6P7Q8R9S0T1V2W3.jsonl
next: run `postel-studio doctor`, then `postel-studio serve` (an older schema is migrated on the next start and writes a new .vN.bak)
```

Content equality of the restored database (row-for-row, schema signature included) and the working
kernel on it are asserted in `test_backup_then_wipe_then_restore_round_trips_every_row`; the same
check run by hand on the CLI demo printed:

```text
tables: 25 identical rows: True identical schema: True
```

and the kernel read the restored state:

```text
$ postel-studio doctor      # on the restored root
  ✓ ok   · 数据库 — state.db schema v10，可写
...
4 项 ok · 5 项 warn · 0 项 fail
$ python -c "…SQLiteRunStore().reload_transcript(thread)…"
messages: ['review PR 12']
consistent: True anomalies: ()
```

### 11.3 A corrupt backup is refused, and the target is untouched

```text
$ postel-studio restore /tmp/d05demo/badbackup --home /tmp/d05demo/other
BACKUP_CORRUPT: transcripts/01J8Z3K4M5N6P7Q8R9S0T1V2W3.jsonl does not match the manifest checksum
rc=1
$ ls /tmp/d05demo/other
ls: cannot access '/tmp/d05demo/other': No such file or directory

$ postel-studio restore /tmp/d05demo/trunc --home /tmp/d05demo/other
BACKUP_CORRUPT: state.db is 1000 bytes but the manifest says 364544
rc=1
```

The tampered transcript was edited **in place at the same length**, so only the manifest checksum
can catch it — that is exactly what reverse injection `D05 #1` breaks and
`test_restore_refuses_a_tampered_transcript` catches.

### 11.4 Restoring over existing state moves it aside (never deletes it)

```text
$ postel-studio restore /tmp/d05demo/backup --force
postel-studio restore
state root: /tmp/d05demo/home
source: /tmp/d05demo/backup  (directory backup, schema v10)
verified: 2 payload file(s) match the manifest checksums; database integrity ok
restored: state.db
restored: transcripts/01J8Z3K4M5N6P7Q8R9S0T1V2W3.jsonl
moved aside: state.db -> state.db.pre-restore-20261129T223813Z (nothing was deleted)
moved aside: 01J8Z3K4M5N6P7Q8R9S0T1V2W3.jsonl -> 01J8Z3K4M5N6P7Q8R9S0T1V2W3.jsonl.pre-restore-20261129T223813Z (nothing was deleted)
next: run `postel-studio doctor`, then `postel-studio serve` (an older schema is migrated on the next start and writes a new .vN.bak)
```

### 11.5 A failed migration leaves the previous version and a restorable snapshot

```text
$ # v7 fixture + a hand-made `threads` table → the v8 step cannot run
$ python -c "db.open_state_db()"
open refused: OperationalError table threads already exists

$ sqlite3 … "PRAGMA user_version"          # still the previous version
after failed step, user_version: 7
v8 objects present: []

$ ls ~/state-root
state.db  state.db.v7.bak

$ postel-studio restore ~/state-root/state.db.v7.bak --home /tmp/restored
postel-studio restore
source: /tmp/d05demo/rollback/home/state.db.v7.bak  (raw backup, schema v7)
verified: database header, integrity_check and schema version
restored: state.db
restored user_version: 7
repos rows: [('deadbeefcafe', '/tmp/d05demo/rollback/home/repo')]
```

### 11.6 A newer schema is refused by `doctor` **and** by the kernel, file untouched

```text
$ postel-studio doctor            # POSTEL_HOME = a v99 database
  ✗ fail · 数据库 — schema v99 比这个内核认识的 v10 新
2 项 ok · 6 项 warn · 1 项 fail
doctor rc=1

$ python -c "db.open_state_db()"
kernel refused: SchemaTooNewError | code: SCHEMA_TOO_NEW
sha before: 30e6a213fe78fae1
sha after:  30e6a213fe78fae1 files: ['logs', 'state.db']
```

### 11.7 The reverse locks (09 §2.1)

Part of `python scripts/evidence.py d05` (`reverse-injection`, §11.1). Each injected defect turns
its named test red for an assertion reason: the checksum comparison removed (`D05 #1`), the v9
snapshot written under a different name (`D05 #2`), the kernel-running check removed (`D05 #3`).

### 11.8 Quality gates

Run `bash scripts/check.sh all` (C07: `fast` + `test`); it must end with `质量门禁全部通过`. The
counts / coverage percentage / timings are deliberately not pasted (C07 D8) — re-run it. The
uncovered lines in `src/postel_studio/storage/backup.py` are the crash-window branches
(`pragma: no cover` neighbours) and the CLI render paths exercised by hand in §11, which is why
that file sits below the project average; the project floor (60%) is what the gate enforces.

## 12. DoD checklist (09)

- [ ] Spec is the **first commit** of `feat/d05-backup-restore` (`docs(d05): …`), one PR.
- [ ] `bash scripts/check.sh all` green; tail quoted in the PR body.
- [ ] Code map: new module page, index rows, change-impact row, pitfall entry.
- [ ] Three reverse injections, appended to `tests/test_reverse_checks.py` (nothing removed).
- [ ] Evidence tail pasted from the commands.
- [ ] No schema change, no new dependency, no protocol surface.

## 13. Open questions

- **Q1** Should `backup` also copy `audit.jsonl`? Ruled **no** for now (D4): it is a local permission
  log, not kernel state, and copying it doubles the places a bot's command line can end up. If a
  later slice needs an auditable export, it should be its own command with its own retention rule.
- **Q2** Should a backup be encrypted at rest? Ruled **out of scope**: the tree is `0600` inside a
  `0700` directory, the same protection the state root already has (doc 05 §4.1), and inventing a
  second key hierarchy inside D05 would duplicate the vault's threat model without its key
  management. The guide says plainly that a backup is as sensitive as the state root.
- **Q3** Should `restore` refuse to run when the backup and the target have the **same** schema?
  No: restoring a same-version backup is the ordinary "I broke something" path.
