# U26 · 导出 / 导入：一个可校验的状态包

- **Milestone** M5 · **Slice** U26 (issue
  [#167](https://github.com/postel-studio/postel-studio/issues/167), the closing sweep of the last
  `M5` dead controls)
- **Depends on** D05 (the backup manifest, per-file sha256 and `verify_backup` facts), U07 (the
  settings dialog), U22 (a local path → preflight → explicit write flow in a dialog)
- **Timeline**: tree `tree-0d4b93099bf6f5f3`, task `u26-bundle`
- **Baseline**: Settings → 通用 → 数据 is one row: `导出 / 导入` with the copy
  `本地数据打包与恢复，M5 落地。` and a `M5` tag — no control, no frame, no behaviour.
- **User path**: Settings → 通用 → 数据 → 「导出数据」 writes a single verifiable
  `.postelbundle` file (manifest + every payload file's sha256; no vault, no keys, no logs).
  Pick that file on the same or another installation → 「导入数据」 first **preflights** it
  (version, schema, checksum, conflict) and reports whatever is wrong **without writing a
  byte**; after a pass the verified data is staged into a restorable backup directory next to the
  state root, and the page shows the one existing command that swaps it in
  (`postel-studio restore <staged> --force`, run with the kernel stopped).

## 1. What this answers

`postel-studio backup` / `restore` (D05) already define the facts: a `manifest.json` with
`files[{path,size,sha256}]`, `format`/`format_version`, `schema_version`, `vault_refs` (names
only) and `omitted`; a SQLite snapshot taken with the backup API; verification before any write;
old state moved aside, never deleted. What is missing is a **single exportable file** and a UI
that talks about those same facts instead of inventing a second story.

Two constraints decide the shape of the slice:

1. **D05 D1 still holds.** Restore must run while the kernel is stopped (a live kernel holds WAL
   handles and rewrites `state.db`), and `restore_backup` refuses a live state root
   (`KERNEL_ALREADY_RUNNING`). An RPC handler only exists while the kernel is running, so an
   import frame **must not hot-swap `state.db`**. It verifies, stages a real D05 backup directory
   outside the state root, and hands the user the unchanged `postel-studio restore` command.
2. **One set of facts, not two.** Export is `storage.backup.create_backup` (same snapshot, same
   manifest, same checksums, same `omitted` list). Import preflight ends in
   `storage.backup.verify_backup` (same manifest envelope, same size+sha256 checks, same
   `PRAGMA integrity_check`, same schema gate). The zip container is transport only.

## 2. Scope

**In scope**

- `src/postel_studio/api/bundle.py` (new, L3): the `BundleService` over `storage.backup`, the
  `.postelbundle` container (write + safe read), the three frames below.
- `src/postel_studio/storage/backup.py`: one extracted public helper
  (`safe_payload_path`) so archive-entry validation and manifest validation share the same shape
  rule; **no** change to CLI behaviour, manifest fields, error codes or restore order.
- `src/postel_studio/api/gateway.py` + `src/postel_studio/api/app.py`: three providers, wired to
  the service (same `Providers` injection pattern as every other frame).
- `src/postel_studio/web/assets/settings.py`: the 数据 section gets two path inputs, two real
  buttons (`data-wired="bundle"`), an inline status line, and the JS for all outcomes.
- `docs/design/07-api-contract.md` §1.3 (four frame codes) and §4.14.11 (three methods).
- `docs/design/22-ui-parity-checklist.md`: amended `U07-S08` / `U07-S24`, a new U26 section.
- Tests, reverse injections, codemap pages, layer registration.

**Out of scope (deliberately)**

| Not done | Why |
|---|---|
| Shipping `vault/`, `master.key`, tokens or provider keys in the bundle | D05 D4 is the threat model: a bundle is a file the user may send to someone. A restored account with a dangling `vault_ref` is the state the runtime already handles fail-closed (`needs_reauth`) |
| Hot restore / swapping `state.db` from the RPC while the kernel runs | D05 D1 + the live-kernel check. Import stages a verified backup and names the existing CLI command; it does not invent a second restore path |
| Browser file download / upload, a new HTTP route, or a system file chooser | local-first: the kernel and the file are on the same machine. Path inputs are the established pattern (`bot.import`, `repo.bind`); adding a fourth HTTP route for bytes would be a second IO surface |
| Encrypting the bundle | same ruling as D05 Q2: the bundle is as sensitive as the state root. Keep it `0600` (dirs `0700`) and say plainly that it has no vault |
| A new backup format / manifest version / schema change | the manifest inside the `.postelbundle` **is** `postel-state-backup` v1. Nothing added to `state.db` |
| Automatic restore-on-next-boot, scheduled exports, cloud targets | each is a new durable mechanism with its own failure modes; not this slice |

## 3. Contract — the `.postelbundle` container

A ZIP archive with **exactly** these entries and nothing else:

```
manifest.json            # the D05 manifest, byte-for-byte the shape backup.create_backup writes
state.db                 # the SQLite snapshot (self-contained, journal_mode=DELETE)
transcripts/<id>.jsonl   # only the files that exist
github/account.json      # only when present
```

- `manifest.json` is the D05 manifest: `format = "postel-state-backup"`, `format_version = 1`,
  `files[{path,size,sha256}]`, `schema_version`, `vault_refs`, `omitted`, `created_at`,
  `app_version`, `state_root_name`. Export does not add a key to it.
- The container adds no envelope file and no exit code: its compatibility gate is the manifest's
  `format_version` and `schema_version` (same as a backup directory).
- Export writes `state.db` with `ZIP_STORED` and the text payloads with `ZIP_DEFLATED`; import
  accepts either compression method for any entry.
- Default file name: `<UTC stamp>.postelbundle`; default directory: the **sibling**
  `<state-root>.bundles/` (never inside the state root — D05 D3's reasoning). An existing name
  gets `-2`, `-3`, …; an explicit destination that exists is refused, never overwritten.
- Staged imports live in the sibling `<state-root>.imports/<UTC stamp>/` (suffix on collision),
  a directory in the exact D05 backup layout. The state root is never touched by import.

## 4. Decisions (D1…D10)

### D1 — Export = the D05 backup, zipped; the manifest and checksums are not re-implemented

`bundle.export` calls `backup.create_backup(state_root, out=<private temp dir>)` and then writes
`manifest.json` + every `manifest.files[i].path` into the zip. Because the set of files comes
from that manifest, the vault, `master.key`, `token`, `kernel.lock`, `server.json`, `logs/`,
`audit.jsonl`, `.vN.bak` and `state.db-wal/-shm` cannot enter the bundle; the manifest's
`vault_refs` remain names-only with the existing `<invalid reference>` guard. The DB snapshot is
the backup API's consistent snapshot (committed WAL content included), so export is safe while a
writer holds an uncommitted transaction and leaves the state root byte-identical.

### D2 — Import preflights with the same verifier as restore, then writes

The order is fixed: (1) path + bundle-size gate; (2) archive structure gate; (3) size caps;
(4) safe extraction into a private temp dir (outside the state root and outside the staging
area); (5) `backup.verify_backup(tempdir)` — manifest envelope, format version, every declared
file's size+sha256, DB `integrity_check`, schema equality and `<= SCHEMA_VERSION`, `repos` table;
(6) exact entry set check; (7) conflict computation. Only when all pass does `bundle.import`
create `<state-root>.imports/<stamp>/`, write the payloads, and write `manifest.json` **last**.
Any preflight failure raises and leaves state root and staging area **unchanged**; the only
writes of preflight are inside a private temp directory that is removed on every exit path.
A failed staging write removes the staging directory it created (never an earlier one).

### D3 — Archive safety is an allow-list, not a best-effort extraction

Every zip entry must be `manifest.json` or one of the three D05 payload shapes
(`state.db`, `github/account.json`, `transcripts/<one>.jsonl`). Refused as
`BUNDLE_INVALID`, before any byte reaches the staging area: absolute paths, `..`/`.`
components, backslashes, NUL, duplicate entry names, directory entries, symlink entries
(mode bits), any non-regular file type, encrypted entries, and any entry the manifest does not
declare. `manifest.json` is capped at 1 MiB. Sizes are capped from the central directory
**and** again while streaming: per entry ≤ 256 MiB, total ≤ 512 MiB, entries ≤ 4096, bundle
file ≤ 512 MiB, and an entry larger than 8 MiB must not have a compression ratio over 50× (the
bundle stores `state.db` uncompressed, so a legitimate export never trips this). A lying
header is stopped at the cap; a CRC mismatch is `BUNDLE_CORRUPT`. Nothing is ever passed to
`ZipFile.extract` / `extractall`.

### D4 — Import stages; it does not swap live state

`bundle.import` writes the verified backup directory to `<state-root>.imports/<stamp>/` and
returns the absolute path plus `nextCommand`:
`postel-studio restore "<staged>" --force` (the `--force` is present exactly when there were
conflicts). The response also carries `kernelRunning` and the page says to stop the kernel
first. The existing `restore` then moves the old payload files aside
(`<name>.pre-restore-<stamp>`) and never deletes them. This is D05's one restore path — the UI
adds no second one, and a bundle staged by import is byte-for-byte a backup directory.

### D5 — Conflict is a preflight result and needs an explicit `confirm: true`

`conflicts` is the sorted set of: every payload path of the bundle that already exists under the
state root, plus `state.db-wal` / `state.db-shm` when present — the exact files a restore would
move aside. `bundle.import.inspect` reports it as data (`conflicts`, `needsConfirm`);
`bundle.import` without `confirm: true` raises `BUNDLE_CONFLICT` and writes **nothing**
(no staging directory). With `confirm: true` the same preflight runs again and then stages.
`confirm` is a strict boolean (`0`/`1` are `INVALID_PARAMS`). The page's first click on a
conflicting import shows the list and asks for a second click; the second click sends
`confirm: true`.

### D6 — Export never overwrites and never writes inside the state root

An explicit `path` must be absolute; a relative path or `~`-expanded relative result is
`BUNDLE_INVALID`. A destination inside the state root is `BUNDLE_INVALID` (D05 D3). An
existing path or a dangling symlink at the destination is `BUNDLE_CONFLICT`; the page says so.
The zip is written to a private temp file in the destination directory and moved into place with
`os.replace` only after it is complete, so a reader never sees a half bundle and a failed export
leaves no file. The destination directory is created `0700`; the file is `0600`.

### D7 — Secrets: the bundle is the backup's content and nothing more

No `vault/`, `master.key`, `token`, `kernel.lock`, `server.json`, `logs/`, `audit.jsonl`,
`.vN.bak`, `state.db-wal`, `state.db-shm`; the manifest's `omitted` list (D05 D4) says so in
every bundle. `vault_refs` are entry names only. Export logs nothing about payload contents or
vault values; import reports a validated code plus a short reason, never file contents or
absolute paths in the reason. Error frames go through the existing `message_safe` funnel.

### D8 — The UI: real controls, inline honest states, no toast

The 数据 section replaces the tag with: `#st-data-export-path` (optional destination),
`#st-data-export` (导出数据), `#st-data-import-path`, `#st-data-import` (导入数据), and an
inline `#st-data-note[role=status]`. Every control carries `data-wired="bundle"`. The settings
module does **not** use `toast` (U07's rule); outcomes are sentences in `#st-data-note` with a
`data-state` (`exported` / `conflict` / `staged` / `refused` / `error` / `busy`) and, on
success, `data-path` for testability. All outcomes have a sentence: export success (path, file
count, bytes, sha256 prefix, "不含 vault、密钥、日志与锁"), export failure (code-mapped text,
"没有生成文件"), import preflight refusal (the server's short reason + "没有写入任何文件"),
conflict (the list + "再点一次「导入数据」确认"), import success (staged path, schema, file
count, and the exact `postel-studio restore …` command, stop-the-kernel-first), and
disconnected (`request` returning null). Buttons are disabled while a frame is in flight and
re-enabled on every callback. The old copy `本地数据打包与恢复，M5 落地。` and the data row's
`M5` tag are removed; the `st.m5` count drops by one (6 → 5 in the settings module).

### D9 — Four new frame codes, registered in 07 §1.3 and `errors.ERROR_TEXT`

| Code | When |
|---|---|
| `BUNDLE_INVALID` | not a readable bundle / bad manifest / unsafe archive path, extra or unknown entry / a cap exceeded / relative or inside-state-root export path / empty state root on export |
| `BUNDLE_CORRUPT` | declared payload missing, size or sha256 mismatch, CRC failure, database `integrity_check` failed / not readable |
| `BUNDLE_INCOMPATIBLE` | manifest `format_version` newer than supported, or database `user_version` newer than `SCHEMA_VERSION` |
| `BUNDLE_CONFLICT` | import over existing state without `confirm: true`; export destination already exists |

`INVALID_PARAMS` stays for a missing/blank/non-string/over-long `path`, a non-boolean
`confirm`, and unknown param types. Older-schema databases are accepted (as in restore; the next
start migrates and writes a `.vN.bak`). No CLI code moves into `ERROR_TEXT` and no new
non-frame code is added.

### D10 — The restore path and the UI's language come from the existing facts

`nextCommand` is rendered from the staged path and whether conflicts existed; the page does not
compute a path or invent flags. The kernel checks `backup.kernel_running(state_root)` for the
report rather than assuming it is running (a test can call the service directly), and never
claims that a running kernel can be restored.

## 5. Frames (07 §4.14.11)

### 5.1 `bundle.export {path?}`

| field | type | meaning |
|---|---|---|
| `path` | string, optional | absolute destination file; absent → `<state-root>.bundles/<UTC stamp>.postelbundle` with `-2`, `-3`… on collision |

Response (exact key set):

```
{path, bytes, sha256, format, formatVersion, schemaVersion, appVersion, createdAt,
 files: [{path,size,sha256}], vaultRefs: [name], omitted: [name]}
```

`sha256`/`bytes` are of the written `.postelbundle` file; `files` are the manifest's payload
entries (not the zip entries). `format` is `"postel-state-backup"`, `formatVersion` is the
manifest's `format_version`.

### 5.2 `bundle.import.inspect {path}`

Pure preflight, no persistent writes. `path` must be a non-empty absolute string.
The frame answers `ok:true` even when the bundle is invalid — the refusal is **data**:

```
{valid: bool, code: string|null, reason: string, schemaVersion: int|null,
 appVersion: string|null, createdAt: number|null,
 files: [{path,size,sha256}], vaultRefs: [name], omitted: [name],
 conflicts: [payload path], kernelRunning: bool, needsConfirm: bool}
```

On `valid:false`, `code` ∈ {`BUNDLE_INVALID`, `BUNDLE_CORRUPT`, `BUNDLE_INCOMPATIBLE`}, `reason`
is the short human sentence (`""` when valid), and `files`/`vaultRefs`/`omitted`/`conflicts`
are empty and `needsConfirm` is false. `needsConfirm = valid && conflicts.length > 0`.
Missing/blank/non-string/over-long `path` is `INVALID_PARAMS`, not a report.

### 5.3 `bundle.import {path, confirm?}`

Re-runs the full preflight (it never trusts a previous inspect). `confirm` is an optional
boolean, default false.

- preflight invalid → `FrameError(code, reason)` from §5.2's code set; **zero bytes written** to
  the state root or staging area.
- valid and `conflicts` non-empty and `confirm` is not true → `BUNDLE_CONFLICT`; nothing written.
- otherwise writes `<state-root>.imports/<UTC stamp>/` and answers (exact key set):

```
{path: staged directory, schemaVersion: int, files: [{path,size,sha256}],
 vaultRefs: [name], conflicts: [payload path], kernelRunning: bool, nextCommand: string}
```

`nextCommand` = `postel-studio restore "<staged>"` plus ` --force` exactly when `conflicts` is
non-empty. The service writes nothing to the state root; the state-root bytes are identical
before and after both a successful and a refused import.

## 6. Boundary matrix

| Situation | Must happen |
|---|---|
| export, writer holds an uncommitted transaction | succeeds; snapshot has every committed row and none of the uncommitted one; source `state.db` byte-identical |
| export, empty state root (no `state.db`) | `BUNDLE_INVALID`, no file written |
| export, `state.db` schema newer than `SCHEMA_VERSION` | `BUNDLE_INCOMPATIBLE`, no file written |
| export, destination omitted | sibling `.bundles/<UTC stamp>.postelbundle`; second call same stamp gets `-2` |
| export, destination file/dangling symlink exists | `BUNDLE_CONFLICT`, existing file untouched |
| export, relative path | `BUNDLE_INVALID`, nothing written |
| export, destination inside state root | `BUNDLE_INVALID`, nothing written |
| export, state root has vault + master.key + token + lock + server.json + logs + audit.jsonl + `.vN.bak` | none of them in the zip; `omitted` lists them; vault value bytes appear nowhere in the zip |
| export, `remote_accounts.token_ref` is token-shaped | manifest + response show `<invalid reference>`, never the value |
| export, 0600/0700 permissions | zip `0600`, its directory `0700` on POSIX |
| inspect, path missing / not a file / not a zip | `valid:false`, `BUNDLE_INVALID`, no write |
| inspect, zip entry `../escape`, `/abs`, `a\\b`, NUL, duplicate, directory, symlink, encrypted | `valid:false`, `BUNDLE_INVALID`; no file outside the temp dir exists; state root + staging unchanged |
| inspect, entry not in the manifest (even a payload-shaped `transcripts/x.jsonl`) | `valid:false`, `BUNDLE_INVALID` (extra entry) |
| inspect, manifest lists a file that is missing | `valid:false`, `BUNDLE_CORRUPT` |
| inspect, payload edited at the same length | `valid:false`, `BUNDLE_CORRUPT` (sha256) |
| inspect, truncated / corrupt `state.db` | `valid:false`, `BUNDLE_CORRUPT` (or `BUNDLE_INVALID` if not a zip/DB header) |
| inspect, manifest `format` wrong / malformed JSON / missing | `valid:false`, `BUNDLE_INVALID` |
| inspect, manifest `format_version` newer | `valid:false`, `BUNDLE_INCOMPATIBLE` |
| inspect, DB `user_version` newer than `SCHEMA_VERSION` | `valid:false`, `BUNDLE_INCOMPATIBLE` |
| inspect, DB `user_version` older (e.g. v9) | `valid:true`; restore accepts it, next start migrates |
| inspect, declared entry > 256 MiB / total > 512 MiB / > 4096 entries / > 512 MiB file | `valid:false`, `BUNDLE_INVALID`, entry never decompressed past the cap |
| inspect, entry > 8 MiB with compression ratio > 50× | `valid:false`, `BUNDLE_INVALID` (zip-bomb guard) |
| inspect, valid bundle, empty state root | `valid:true`, `conflicts:[]`, `needsConfirm:false` |
| inspect, valid bundle, state root has `state.db` (+ `-wal`/`-shm`) | `valid:true`, `conflicts` lists them, `needsConfirm:true`, `kernelRunning:true` when a live lock pid exists |
| import without confirm over existing state | `BUNDLE_CONFLICT`; state root + `.imports` unchanged |
| import with confirm over existing state | staged dir created with manifest + payloads; returned `nextCommand` has `--force`; state root still byte-identical |
| import with confirm, no conflicts | staged dir created; `nextCommand` has no `--force` |
| import, staging collision (same UTC stamp) | `-2`, `-3`… suffix; earlier staging never overwritten |
| import, preflight fails at any check | zero new bytes in state root and in `.imports`; temp dir removed |
| import, unknown extra `path`/`confirm` types | `INVALID_PARAMS` |
| staged dir → `postel-studio restore <staged> --force` | restores row-for-row (D05 path unchanged) |
| `bundle.export`/`bundle.import` from the settings page | real frames, real files on disk, no toast, no dead control |

## 7. Acceptance criteria → tests

| # | Acceptance | Test |
|---|---|---|
| AC1 | export writes one `.postelbundle` (zip) containing exactly `manifest.json` + the D05 payload set; manifest has `size`/`sha256` for every payload; `sha256`/`bytes` in the response are the file's | `tests/test_u26_data_bundle.py::test_export_writes_a_verifiable_bundle_with_a_manifest` |
| AC2 | export bundle contains no vault / master.key / token / logs / `.vN.bak`; a secret value planted in the vault and a token-shaped `token_ref` never appear in the zip; `vault_refs`/`omitted` are names only | `tests/test_u26_data_bundle.py::test_export_never_carries_the_vault_or_a_secret` |
| AC3 | export works while a writer holds an uncommitted transaction; snapshot has committed rows only; state root byte-identical | `tests/test_u26_data_bundle.py::test_export_while_a_writer_holds_an_uncommitted_transaction` |
| AC4 | export default destination is the sibling `.bundles` (`-2` on collision, never overwrites); explicit existing path / dangling symlink → `BUNDLE_CONFLICT`; relative path, inside-state-root, empty state root → `BUNDLE_INVALID`; no file written on refusal | `tests/test_u26_data_bundle.py::test_export_destination_rules`; `::test_export_of_an_empty_state_root_is_refused_and_writes_nothing` |
| AC5 | inspect returns structured preflight data; valid bundle has schema/files/vaultRefs/conflicts/kernelRunning/needsConfirm; invalid path/format/checksum/schema returns valid:false + the right code; nothing is written to state root or staging | `tests/test_u26_data_bundle.py::test_inspect_reports_a_valid_bundle_and_conflicts`; `::test_inspect_reports_invalid_bundles_as_data` |
| AC6 | tampered payload (same length), missing payload, truncated/corrupt DB → `valid:false` `BUNDLE_CORRUPT`; wrong manifest format → `BUNDLE_INVALID`; newer format/schema → `BUNDLE_INCOMPATIBLE`; older schema accepted | `tests/test_u26_data_bundle.py::test_checksum_and_integrity_refusals`; `::test_incompatible_versions_are_refused_and_older_schema_is_accepted` |
| AC7 | archive attacks refused before any persistent write: `../`, absolute, backslash, NUL, duplicate, directory, symlink, encrypted, extra undeclared entry; no file outside temp dir; state root + staging unchanged | `tests/test_u26_data_bundle.py::test_archive_attacks_are_refused_before_anything_is_written`; `::test_an_extra_undeclared_entry_is_refused` |
| AC8 | size caps: declared entry over per-entry cap, total over cap, too many entries, compression-ratio bomb → `BUNDLE_INVALID` without decompressing past the cap (a cap-bomb zip is not extracted) | `tests/test_u26_data_bundle.py::test_zip_bomb_and_size_caps_are_refused` |
| AC9 | import without confirm over existing state → `BUNDLE_CONFLICT` with state root and `.imports` unchanged; with confirm stages a byte-identical backup directory, returns `nextCommand` with `--force`, state root still byte-identical; the unchanged `restore_backup` applies the staged dir and moves old files aside | `tests/test_u26_data_bundle.py::test_import_requires_confirmation_and_stages_a_restorable_backup`; `::test_a_staged_import_restores_through_the_unchanged_cli_path` |
| AC10 | every preflight failure writes zero bytes (state root snapshot identical, `.imports` absent); staging collisions get `-2`; `import` re-runs preflight | `tests/test_u26_data_bundle.py::test_a_refused_import_writes_zero_bytes`; `::test_staging_collisions_get_a_suffix` |
| AC11 | the three frames are routed through `Providers`, documented in 07 §4.14.11, have protocol cases and refusals; new codes are in 07 §1.3 + `ERROR_TEXT`; reverse injections turn the named tests red | `tests/test_protocol_conformance.py`; `tests/test_u26_data_bundle.py::test_frames_are_registered_and_documented`; `tests/test_reverse_checks.py` U26 entries |
| AC12 | the settings page's 数据 section has real controls wired to the three frames (no `M5` tag, old copy gone), every outcome has a sentence, no toast; checklist rows + page hashes updated; `u00_coverage.mjs` 8/8; `bash scripts/check.sh all` green | `tests/test_u26_data_bundle.py::test_the_settings_data_section_is_wired_to_the_frames`; `tests/test_u26_data_bundle.py::test_every_ui_outcome_has_a_sentence`; `tools/acceptance/u07_settings.mjs#U26-S01…S05` |

## 8. Reverse injections (appended to `tests/reverse_checks/protocol.py`)

| # | Injected defect | Must turn red |
|---|---|---|
| U26 #1 | `bundle.import` stops requiring `confirm: true` for a conflict (the conflict branch is disabled) | `test_import_requires_confirmation_and_stages_a_restorable_backup` |
| U26 #2 | the archive allows an entry the manifest does not declare (the exact-entry-set check is disabled) | `test_an_extra_undeclared_entry_is_refused` |
| U26 #3 | archive entry names are no longer validated against the payload allow-list (zip-slip can escape the temp dir) | `test_archive_attacks_are_refused_before_anything_is_written` |
| U26 #4 | the shared `_verify_files` stops comparing the manifest's `sha256` with the payload (U26's preflight reuses the D05 verifier, so a tampered transcript would pass as a valid bundle) | `test_checksum_and_integrity_refusals` |

Each injected defect is run in a `PYTHONPATH` copy against exactly its named test node; the test
must fail on an assertion (or `DID NOT RAISE`), never on an import/type error.

## 9. Limits (written here, not hidden)

- **Import does not hot-swap a live state root.** It stages a verified backup and returns the
  `postel-studio restore` command; the user stops the kernel and runs it. A one-click
  import-and-restart would need restore-on-next-boot (a new durable mechanism) and is not here.
- **A bundle is plaintext.** It has no vault/keys, but its payload is the user's state (chat
  transcripts included). The UI says it is "不含 vault、密钥、日志与锁", not "safe to post".
- **No file chooser for bundles.** The two paths are typed/pasted (absolute), like the
  `bot.import` source and `repo.bind` paths. A bundle path with spaces is fine in the frame and
  quoted in `nextCommand`; no shell is involved anywhere.
- **Conflict granularity is payload-file level**, not row level: an existing transcript file
  that the bundle also contains is a conflict even if the contents are identical.
- **A bundle exported by a newer kernel is refused, not partially read** (same rule as D05).
- **`restore --check` is not run by import**; the preflight is the same verifier, and the page
  tells the user to stop the kernel before the command.
- Export waits for a consistent SQLite snapshot via the backup API just like `postel-studio
  backup`; it does not cancel in-flight runs or freeze writers.
