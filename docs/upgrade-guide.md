# Backup, upgrade, restore and rollback

This page is the user-facing procedure for keeping your Postel Studio state safe across a version
upgrade. It is written against the **real command output** of the shipped CLI (the transcripts below
were pasted from an actual run on a fresh state root) — if a command's output does not match what
you see, that is a documentation bug and the state root is still yours to inspect.

The kernel keeps its state in one directory, the **state root** (`$POSTEL_HOME`, default
`~/.postel`). Everything below is about that directory.

**This tree is `0.5.0` and speaks schema v14.** It upgrades a state root written by `0.2.0`
(M3, schema **v7**) or by `0.3.0` (schema **v10**) in place on first boot, leaving one snapshot per
step (`.v7.bak` … `.v13.bak`). Check what you have before and after with:

```bash
postel-studio --version     # the package you installed (0.5.0)
postel-studio doctor        # the schema the state root is at (v14 after the first boot)
```

`0.4.0` adds three steps over `0.3.0`: **v11** model providers and their models, **v12** Bot roles
(`manager` / `worker`, existing Bots become `worker`), **v13** workspaces — a Bot may own several
checkouts, its workspace is a pointer, and per-`(bot, repo)` grants cap its authority. The v13 step
also backfills a grant for every repository a Bot's history already proves, so nothing that worked
before stops working. **v14** adds the trajectory substrate: one `run_inputs` row per run records
what that run **saw** (system prompt, history size, tool list, resolved endpoint, limits, approval
policy, workspace, Bot identity). It is one new table with no backfill — historical runs simply
answer "no snapshot" — so it needs no action from you.

That upgrade path is not a paragraph, it is a command: `scripts/accept_q05.py` builds this
wheel, installs it into a clean environment, and boots it on state roots seeded at **v7, v8 and
v9** — asserting the snapshots appear and every row (repo, bot, thread, run, submission) is still
readable, plus the `.v9.bak` rollback in [§4](#4-roll-back-a-bad-upgrade). Re-run it with
`uv run python scripts/evidence.py q05`.

The **commands on this page** are executed too, not just quoted: `tests/test_upgrade_guide.py` boots
the CLI on a state root seeded at v7 with the shipped migration chain, runs `doctor`, `backup`,
`restore --check` and the rollback of `state.db.v9.bak`, and asserts this page still names every
step and every irreversible fact. Re-run that half with `uv run python scripts/evidence.py q04`.

| What | Where | In a backup? |
|---|---|---|
| Kernel database (bindings, bots, threads, transcripts index, submissions, remote refs) | `<state-root>/state.db` | **yes** (consistent SQLite snapshot) |
| Message transcripts (append-only JSONL) | `<state-root>/transcripts/*.jsonl` | **yes** |
| GitHub account metadata (token-free) | `<state-root>/github/account.json` | **yes** |
| Migration snapshots | `<state-root>/state.db.vN.bak` | **no** (see [retention](#the-vnbak-retention-rule)) |
| Vault + master key (your stored tokens) | `<state-root>/vault/` | **no, never** |
| Session token, kernel lock, `server.json`, logs, `audit.jsonl` | `<state-root>/*` | **no** |

**A backup is not a secret store.** It contains your chats and repository bindings, so it is as
sensitive as the state root itself: files are `0600` inside a `0700` directory, and there is no
encryption on top. The vault (where GitHub tokens live) is deliberately **not** copied: a backup is
something you may copy to another machine or hand to someone for debugging, and a token is a
capability. If you restore on a fresh machine you will reauthorise GitHub — the account row is
restored, the secret is not.

## 1. Back up before you upgrade

```bash
postel-studio backup
```

```text
postel-studio backup
state root: /home/you/.postel
schema: v10
backup: /home/you/.postel.backups/20261130T060000Z
  state.db  364544 B  sha256 86bb01aff3068b62...
  transcripts/01J8Z3K4M5N6P7Q8R9S0T1V2W3.jsonl  240 B  sha256 4bd5b6dec10a4817...
  vault entries referenced (names only): (none)
  omitted: vault/, master.key, token, kernel.lock, server.json, logs/, audit.jsonl, state.db.vN.bak, state.db-wal, state.db-shm

the backup does not contain secrets: copy vault/ and master.key yourself if you need the stored tokens back
Snapshots are never deleted by this tool. A .vN.bak is the only way back from an upgrade: keep the newest one until the new version has booted once and a verified backup exists.
  (no .vN.bak snapshots in the state root)
```

What this guarantees:

- **It works while the kernel is running.** The database copy uses SQLite's backup API, so it is one
  consistent snapshot of the last committed state (including commits still sitting in the write-ahead
  log) and it does not disturb the running kernel or the file it is writing.
- **It is verified before it is finished.** The database copy is checked with
  `PRAGMA integrity_check`, the size and `sha256` of every payload file are recorded in
  `manifest.json`, and the manifest is written last — its presence means "this backup is complete".
- **It never overwrites an earlier backup.** The default destination is a **sibling** of the state
  root, `<state-root>.backups/<UTC timestamp>`; a second backup in the same second becomes
  `…-2`. `--out` refuses a directory that already exists.
- **It cannot be put inside the state root.** A backup there would be destroyed by the very restore
  it protects: `BACKUP_INSIDE_STATE_ROOT`.

Options:

| Command | Effect |
|---|---|
| `postel-studio backup` | default destination, sibling of the state root |
| `postel-studio backup --out /mnt/usb/postel-2026-11-30` | your own (must not exist) |
| `postel-studio backup --home /path/to/state-root` | back up a state root you moved here |

If there is no database yet (`BACKUP_EMPTY_STATE`) there is nothing worth backing up — a fresh
install is recreated by starting the kernel once.

## 2. Upgrade

Upgrading the package and upgrading the **database schema** are two different things, and both are
safe as long as you have a backup:

```bash
postel-studio backup                              # 1. snapshot (see above)
uv tool install --upgrade postel-studio           # 2. new package (or your usual upgrade command)
postel-studio --version                           # 3. which release did I just get?
postel-studio doctor                              # 4. look before you start (schema is still the OLD one here)
postel-studio serve                               # 5. the first boot migrates the database
```

The first boot of a newer kernel **migrates** `state.db` to the current schema. Before the first
schema change it writes a snapshot of the previous version next to the database
(`state.db.vN.bak`), so the upgrade always leaves its own way back:

| Step | Snapshot written | When | Covered by |
|---|---|---|---|
| v7 → v8 | `state.db.v7.bak` | first open of a v7 database that has user data | `CHECK upgrade-v7` |
| v8 → v9 | `state.db.v8.bak` | first open of a v8 database that has user data | `CHECK upgrade-v7`, `CHECK upgrade-v8` |
| v9 → v10 | `state.db.v9.bak` | first open of a v9 database that has user data | `CHECK upgrade-v9` |

"Covered by" means the command in `scripts/accept_q05.py` (evidence slice Q05) booted the **built
wheel** on a state root at that step and asserted the snapshot file appeared.

A fresh install creates `state.db` directly at the current version and writes **no** snapshot
(nothing to preserve). The migration is one transaction per step: if it fails, the database stays at
the previous version, no half-built tables remain, and the snapshot is already on disk — that is the
case [§4](#4-roll-back-a-bad-upgrade) is for.

### What migrates at each step

Three steps run on first boot, in this order. Each opens one transaction and writes its snapshot
first; a failure anywhere leaves the database at the previous step.

| Step | Snapshot written | What the step adds | What happens to your existing data |
|---|---|---|---|
| v7 → v8 | `state.db.v7.bak` | the **chat/runtime tables** (threads, messages, runs, events, approvals, tool calls, sessions, usage, audit log, plus bot folders and chat groups) + `tasks.thread_id` | repos, bots, tasks, leases and candidates are copied forward untouched; the new chat/run tables start empty |
| v8 → v9 | `state.db.v8.bak` | the **repo domain** (worktrees, workstreams, submissions, review rounds/comments/decisions) + eight `repos` columns + the **candidates → submissions** copy | every historical candidate becomes exactly one submission (`legacy_candidate_id`); the old `candidate` rows stay where they are — the copy is additive |
| v9 → v10 | `state.db.v9.bak` | the **bots rebuild** (global identity, `deleted_at` tombstone column) + `remote_accounts` / `remote_comment_refs` | bots keep their history and get a global id; the old repo is kept as an `origin_repo_id` hint. Duplicate names across repos are renamed and the report says which. Tombstones apply to future deletes — bots deleted before the upgrade were already hard-deleted and cannot be resurrected |

Everything else in `state.db` is carried forward by SQLite itself; **transcripts are files, not
rows** (`transcripts/<thread>.jsonl`), and a GitHub account's token-free metadata is mirrored into
`remote_accounts` on the first start (the token stays in the vault and is never in the database).

### What is not reversible

Read this before you upgrade; each line is a one-way door, not a caveat.

1. **There is no down-migration.** A kernel older than the database refuses to open it with
   `SCHEMA_TOO_NEW` (exit code 1) instead of writing a newer format downwards. The only way back is
   the snapshot plus the matching older package ([§4](#4-roll-back-a-bad-upgrade)).
2. **The vault key is machine-bound.** The vault encrypts entries with a master key derived from a
   keyring secret or `vault/master.key`, and the key derivation includes **this machine's id**. Copy
   `vault/` + `master.key` to another machine and the vault fails closed: it will not decrypt. Move
   the state root, then reauthorise GitHub and store the token again on the new machine.
3. **A backup never contains the secret.** `postel-studio backup` deliberately omits `vault/`,
   `master.key`, the session token and the migration snapshots (its manifest lists them as
   `omitted`). A restore brings the account **row** back, never the token; the account stays in its
   fail-closed `needs_reauth` state until you reauthorise.
4. **A `.vN.bak` is a one-way door and is written once.** The first upgrade that needs it writes it;
   a later upgrade never overwrites it ("first run wins"), and this project never deletes it for
   you. If you delete it, that step back is gone — a backup cannot stand in for it, because
   snapshots are not part of a backup.
5. **The candidate → submission copy cannot be "un-copied" without a snapshot.** It is additive
   (old candidates remain), but once the new kernel has written v9/v10-shaped rows, no shipped
   command turns them back into the v7 shape; only restoring `state.db.v7.bak` does.
6. **Rows an older kernel deleted stay deleted.** v10 adds tombstones for *future* deletes; it does
   not resurrect history the old schema had already removed. That is a property of the old data,
   not something a migration can repair.

**Do not downgrade by deleting `state.db`.** That is just point 1 above, seen from the terminal: an
old build writing to a new schema would be silent data corruption, so it refuses instead. `doctor`
also reports it, read-only:

```text
  ✗ fail · 数据库 — schema v99 比这个内核认识的 v10 新
```

The way back is restoring `state.db.vN.bak` and the matching older package (§4).

## 3. Restore

Restore is for "I want my state back": a new machine, a wiped directory, a broken upgrade. It works
from **two** kinds of source:

1. a backup directory made by `postel-studio backup` (verified file by file against the manifest);
2. a raw migration snapshot (`state.db.vN.bak`), verified by opening it, `integrity_check`, the
   presence of the `repos` table and a schema version this kernel can migrate.

Check first, without writing anything:

```bash
postel-studio restore --check ~/.postel.backups/20261130T060000Z
```

```text
postel-studio restore --check
source: /home/you/.postel.backups/20261130T060000Z  (directory backup, schema v10)
ok: the backup verifies and nothing blocks a restore
```

If something would block the restore it says so and exits non-zero, still writing nothing:

```text
postel-studio restore --check
source: /home/you/.postel.backups/20261130T060000Z  (directory backup, schema v10)
blocked: the state root already has state (state.db, transcripts/01J8Z3K4M5N6P7Q8R9S0T1V2W3.jsonl); pass --force to move it aside (nothing is deleted)
```

Then restore (this replaces the state root's contents):

```bash
postel-studio restore ~/.postel.backups/20261130T060000Z
```

```text
postel-studio restore
state root: /home/you/.postel
source: /home/you/.postel.backups/20261130T060000Z  (directory backup, schema v10)
verified: 2 payload file(s) match the manifest checksums; database integrity ok
restored: state.db
restored: transcripts/01J8Z3K4M5N6P7Q8R9S0T1V2W3.jsonl
next: run `postel-studio doctor`, then `postel-studio serve` (an older schema is migrated on the next start and writes a new .vN.bak)
```

Restoring **over an existing state** needs `--force`. It does not delete anything: the files it
replaces are renamed next to themselves with a `.pre-restore-<timestamp>` suffix, and the command
tells you where they went:

```text
moved aside: state.db -> state.db.pre-restore-20261129T223813Z (nothing was deleted)
moved aside: 01J8Z3K4M5N6P7Q8R9S0T1V2W3.jsonl -> 01J8Z3K4M5N6P7Q8R9S0T1V2W3.jsonl.pre-restore-20261129T223813Z (nothing was deleted)
```

The old database's `-wal`/`-shm` files move aside **with** it: a stale write-ahead log next to a
restored database is silent corruption, not a leftover.

### What restore refuses

Every one of these is checked **before** the state root is touched; the directory is left exactly
as it was:

| Situation | Error code |
|---|---|
| `manifest.json` missing, not JSON, or not a Postel backup | `BACKUP_INVALID` |
| a manifest path is absolute, contains `..`, a backslash, or is a duplicate | `BACKUP_INVALID` |
| a payload file is missing from the backup directory | `BACKUP_CORRUPT` |
| a payload file's size or `sha256` does not match the manifest | `BACKUP_CORRUPT` |
| the database is truncated or fails `PRAGMA integrity_check` | `BACKUP_CORRUPT` |
| the backup's format or schema version is **newer** than this kernel | `BACKUP_INCOMPATIBLE` |
| the file is not a SQLite database, or not a Postel database | `BACKUP_INVALID` |
| the kernel is running (live pid in `kernel.lock`) | `KERNEL_ALREADY_RUNNING` |
| the state root already has state and `--force` was not given | `RESTORE_TARGET_EXISTS` |

Example of the checksum refusal (a transcript edited after the backup, same length):

```text
BACKUP_CORRUPT: transcripts/01J8Z3K4M5N6P7Q8R9S0T1V2W3.jsonl does not match the manifest checksum
```

**Stop the kernel before restoring.** A running kernel holds the database open; `restore` refuses
while `kernel.lock` names a live process.

### After a restore

```bash
postel-studio doctor     # no fail items expected
postel-studio serve
```

`doctor` will tell you the schema version it sees. If you restored an **older** backup, the next
start migrates it up and writes a fresh `.vN.bak` — so a restore does not cost you the way forward.

If the backup referenced vault entries (it prints the names, e.g. `github.access_token`), and those
entries are not in this machine's vault, the command says so:

```text
vault entries referenced: github.access_token
vault entries missing locally: github.access_token
```

That is expected after restoring on a different machine. The account row is back; reauthorise the
account to store the token again. Until you do, the account stays in its fail-closed
`needs_reauth` state — it never pretends to be connected.

## 4. Roll back a bad upgrade

Rolling back is restoring the snapshot the upgrade wrote, plus the package that matches it:

```bash
# 1. stop the kernel (Ctrl+C). Never copy or replace a live database.
# 2. keep the current state for forensics — `restore` also does this, but a backup is cheap:
postel-studio backup --out ~/postel-forensics-v10
# 3. restore the snapshot the upgrade wrote
postel-studio restore ~/.postel/state.db.v9.bak --force
# 4. install the package that speaks that schema
uv tool install 'postel-studio==<the version you upgraded from>'
# 5. verify, then start
postel-studio doctor
postel-studio serve
```

Real output of step 3 on a v7 snapshot (the same command, a different version):

```text
postel-studio restore
state root: /home/you/.postel
source: /home/you/.postel/state.db.v7.bak  (raw backup, schema v7)
verified: database header, integrity_check and schema version
restored: state.db
next: run `postel-studio doctor`, then `postel-studio serve` (an older schema is migrated on the next start and writes a new .vN.bak)
```

A raw snapshot has no manifest, so its verification is its integrity check and its schema version.
It is still refused if it is not a real Postel database or if it is **newer** than the running
kernel.

If the upgrade **failed** (the kernel refused to boot, or you see a traceback in the terminal), the
database is still at the previous version and the snapshot is next to it. There is nothing to fix
by hand: repair the condition and start again, or restore the snapshot as above. A failed step
leaves no partial tables behind.

## The `.vN.bak` retention rule

A `.vN.bak` is a database snapshot the migration wrote **before** changing anything. It is the only
way back from an upgrade, and this project never deletes it for you.

| File | Written when | Keep until | Safe to delete? |
|---|---|---|---|
| `state.db.vN.bak` (newest) | the first boot of a newer kernel | the new version has booted normally **and** you have a verified `postel-studio backup` | yes, after that — but keeping it costs one database's size and buys back the upgrade |
| `state.db.vN.bak` (older ones) | earlier upgrades | — | yes, once the newest one exists and a backup does too |
| `state.db.vN.bak.tmp` | a crash while writing a snapshot | — | yes, immediately: a `.tmp` was never a complete snapshot |

`postel-studio backup` reports what it finds, with the reason, and never touches the files:

```text
  state.db.v7.bak               94208 B  (v7)
      keep until the new version has booted once and a verified backup exists (it is the only way back from an upgrade)
```

To delete the ones the rule allows (this is a manual choice, there is no `--prune` on purpose):

```bash
rm ~/.postel/state.db.v7.bak        # only once a newer verified backup exists
rm ~/.postel/state.db.v8.bak.tmp    # always safe: an unfinished snapshot
```

Snapshots are **not** part of a backup: they are history of upgrades, not current state. Keep the
newest one next to the database, where a rollback expects it.

## 5. Uninstall and clean up

Nothing is deleted for you on uninstall: removing the package (`uv tool uninstall postel-studio`)
leaves the state root alone, including the vault. That is deliberate — an uninstall is not a
"delete my data" command.

If you want to remove the state root, do it explicitly, after a backup:

```bash
postel-studio backup --out ~/postel-final      # keep what you want to keep
rm -rf ~/.postel ~/.postel.backups             # this is your data; only you should delete it
```

`~/.postel/vault` holds your GitHub tokens encrypted with a machine-bound key (or your system
keyring). Deleting it disconnects the account; it does not revoke the token on GitHub — revoke that
in your GitHub settings if the machine is going away.

## See also

- [D05 spec](design/issues/D05-backup-restore.md) — the contract this page documents (acceptance
  criteria, boundary matrix, error codes, retention ruling).
- [Q05 spec](design/issues/Q05-packaging-release.md) — the wheel-level harness (`scripts/accept_q05.py`)
  that boots the built artefact on v7/v8/v9 roots and proves the rollback.
- [Q04 spec](design/issues/Q04-docs-sync.md) — this page's executable half
  (`tests/test_upgrade_guide.py`) and the evidence command that runs both.
- [18 §6](design/18-schema-v8.md#6-migration-plan-v7--v8) — the migration plan and the append-only
  ruling for schema steps.
- [Code map: storage-backup](codemap/03-modules/storage-backup.md) — what the code actually does and
  why (including the two file-consistency rules a backup has to satisfy).
