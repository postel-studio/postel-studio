# R04 — Tool registry and worktree-confined native tools

**Slice:** R04 (doc [15](../15-build-plan-70.md) §4, E1 — native runtime), lane A/runtime.
**Depends on:** R03 (turn loop with the injected `ToolExecutor` / `ApprovalGate` seam, merged in
`76bb89e`; design [16 §3, §5, §8, §10](../16-runtime-design.md)).
**Branch:** `feat/r04-tools`.
**Write scope:** `src/postel_studio/runtime/`, `tests/`, `docs/design/issues/R04-*`,
`docs/codemap/`, `scripts/gate-layers.py`.
**Not in scope:** approval rule matching and `ask` parking (R05), MCP bridge tools (doc 17),
transcript/session persistence (R06), interrupt/retry/usage accounting (R07), scheduler/DB audit
wiring (R08), conformance suite (R09), and any change to `storage/`, `remote/`, `web/`.

## 1. User-visible acceptance

R04 is the slice where `LoopRuntime` stops taking a throw-away in-test executor and gets a **real
tool surface**: the model can read, write and patch files inside a Bot's worktree, run a literal
command there, and ask read-only git questions — every path resolved under
`RunRequest.workspace.path`, every rejection a typed error result instead of a crash, every handled
call leaving one audit record for the future `audit_log` row.

Nothing is clickable yet (the UI arrives with U02), so the observable proof is the event stream of
`LoopRuntime` with a real `ToolRegistry` executor inside a real temporary worktree:

> A `RunRequest` whose `tools` are the registry's descriptors is run through `LoopRuntime` with a
> scripted fake provider; the model calls `fs.read`, the loop emits `tool.started` / `tool.done(ok)`,
> the file content is fed back as the `tool` message and the next round's `ProviderRequest` carries
> it; a second call whose path escapes the worktree comes back as `tool.done(error)` and the run
> still ends with exactly one `run.done`; the injected `AuditSink` saw one record per handled call.

| # | Acceptance criterion |
|---|---|
| R04-A1 | **Registry and descriptors.** `ToolRegistry` owns six native tools (`fs.read`, `fs.write`, `fs.patch`, `exec.run`, `git.status`, `git.diff`) with the doc 16 §5 descriptor metadata (`category`, `risk`, `idempotent`, `timeout_ms`, `max_output_bytes`, `source="native"`), returns them in a stable order for `RunRequest.tools`, and looks descriptors up by name. An unknown tool name is an `error` `ToolResult`, never an exception. |
| R04-A2 | **`fs.read`.** Reads a text file under the worktree root; a missing file, a directory, a binary file (NUL byte) and invalid UTF-8 are `error` results; the returned text is capped at the effective byte limit (descriptor, registry and `RunRequest.limits.max_tool_output_bytes` — the smallest wins) and a capped read says so. |
| R04-A3 | **`fs.write`.** Creates or overwrites a text file under the root (parent directories created), writes atomically (a failed write leaves the previous file intact), refuses to overwrite a binary file and refuses content above the effective cap. |
| R04-A4 | **`fs.patch` is exact replacement, not a unified diff.** `{path, old, new}`; `old` must be non-empty and occur **exactly once**; `old == new` is refused; a 0-occurrence and a >1-occurrence match are distinct `error` results (`patch_mismatch` / `patch_ambiguous`) and leave the file byte-identical. |
| R04-A5 | **`exec.run`.** `argv` is a literal array (no shell string, no interpolation), `cwd` resolves under the root, `shell=False` always, a real timeout kills the process, output is capped honestly (process killed at the cap, `truncated` reported), the child environment is a hardened allow-list (no `HOME`, no app secrets, no provider keys), a non-zero exit is an `error` result, and a small documented deny-list refuses privilege/host-level executables. |
| R04-A6 | **`git.status` / `git.diff` are read-only.** They run nothing but `git status` / `git diff` with pinned output flags, `GIT_TERMINAL_PROMPT=0`, `GIT_CONFIG_NOSYSTEM=1` and a `GIT_CEILING_DIRECTORIES` fence, never write, never push, never touch the network; a clean worktree, a dirty one, a repository with no commits and a plain non-repository directory all have deterministic results (last one is an `error` result). |
| R04-A7 | **Worktree confinement.** Every file/exec/cwd path is resolved against `RunRequest.workspace.path` (via `ToolRegistry.from_request`) and rejected when it is absolute, contains `..`, contains a NUL byte, or resolves outside the root **through a symlink** (`realpath`). Rejection is a typed `error` result with a static message (the offending path is never echoed); the loop keeps running. |
| R04-A8 | **Bounded output is truncated honestly.** Oversize tool content keeps the `\n[truncated]` marker (the loop's `TRUNCATION_MARKER`), is UTF-8 safe, and the effective ceiling is `min(tool descriptor, registry, run limit)`; the `tool.done.result` mapping reports the truncation instead of hiding it. |
| R04-A9 | **Audit seam.** Exactly one `AuditEntry` per handled call (`kind`, `tool`, `call_id`, `args_hash` = SHA-256 of canonical JSON, `state`, `result_bytes`, `truncated`, `duration_ms`) through an injected `AuditSink`; the raw arguments, file contents, paths and secret-shaped values are never stored. Calls rejected before execution (unknown tool, schema violation, path escape) are audited too, because an escape attempt that leaves no trace is exactly what an audit trail exists to prevent. A sink that raises becomes an `error` result, never a crash. |
| R04-A10 | **Real round trip through the R03 loop in a real worktree + purity.** A real temporary worktree (real `git init`, real files), a scripted `FakeProvider` and the real registry: `tool.started` / `tool.done(ok)` for a real read, the content replayed into the second `ProviderRequest`, an escape call answered with `tool.done(error)`, exactly one terminal event, and the audit sink satisfied. `runtime/tools/` is registered as the runtime's second explicit IO boundary (`subprocess` / `pathlib` / `os` allowed only there); `import postel_studio.runtime` does **not** import the tools package, and `contract/events/providers/registry/fake/loop/stub` stay pure. |

## 2. Key rulings (frozen by this slice)

**D1 — `runtime/tools/` is a subpackage and the runtime's second explicit IO boundary.**
Layout: `__init__.py` (public re-exports), `types.py` (shared dataclasses + `ToolError`, pure),
`schema.py` (JSON-Schema subset validator, pure), `workspace.py` (realpath confinement + capped
text read/atomic write, `pathlib`/`os`), `process.py` (the single `subprocess` shell, hardened env),
`fs.py`, `exec.py`, `git.py` (the six handlers), `registry.py` (`ToolRegistry`, `AuditEntry`,
`AuditSink`). Rule chosen (mirrors R02 D8 for `openai_chat.py`): **IO capability lives only in the
registered `runtime/tools/` files**; `scripts/gate-layers.py` registers each file with a new
`_RUNTIME_TOOLS_FORBIDDEN` tuple (upper layers, framework, `sqlite3` and the network stack banned;
`subprocess`/`pathlib`/`os` allowed), and `runtime/__init__.py` must **not** import the tools
package — the composition root imports `postel_studio.runtime.tools` explicitly. This keeps
`import postel_studio.runtime` free of filesystem and process capabilities even though tools are
part of the package tree.

**D2 — The registry is bound to one run's worktree; the executor carries no request.**
`ToolExecutor.execute(call)` (R03 D4) receives only the call, so the confinement root must be
constructor state:
`ToolRegistry(workspace: str | Path, *, audit: AuditSink, max_output_bytes: int = 65536)`.
`ToolRegistry.from_request(request, *, audit)` binds `request.workspace.path` and
`request.limits.max_tool_output_bytes` — that classmethod is the seam R05/R08 compose with, and it
is what makes "resolved under `RunRequest.workspace.path`" mechanical instead of a comment. A
missing/non-directory workspace root is a constructor `ValueError` (a caller bug, not a tool call).

**D3 — Descriptor metadata is static, per tool, and ships with the registry.**

| name | category | risk | idempotent | timeout_ms | max_output_bytes |
|---|---|---|---|---|---|
| `fs.read` | `fs` | `low` | `true` | 5000 | 65536 |
| `fs.write` | `fs` | `medium` | `true` | 5000 | 262144 |
| `fs.patch` | `fs` | `medium` | `false` | 5000 | 262144 |
| `exec.run` | `exec` | `high` | `false` | 30000 | 65536 |
| `git.status` | `git` | `low` | `true` | 5000 | 65536 |
| `git.diff` | `git` | `low` | `true` | 10000 | 262144 |

`source` is always `"native"` (MCP bridge tools are doc 17's `git.*` namespace and are not this
slice). For read-only tools `max_output_bytes` is a result cap; for the two mutating file tools it
is also the maximum payload they may consume or write. R05 consumes these fields for rule matching
and shows `risk`; nothing in this slice interprets them beyond the caps.

**D4 — Input validation is a declared JSON-Schema subset, enforced at registration.**
The runtime validator supports exactly: `type` (`object|string|integer|number|boolean|array`),
`properties`, `required`, `additionalProperties` (bool), `enum`, `minLength`, `maxLength`,
`minimum`, `maximum`, `items`. A descriptor using any other keyword, a `required` name missing from
`properties`, or a non-object root is rejected at registry construction (`ToolSchemaError`), so the
model can never be offered a schema the runtime does not enforce. Unknown arguments are rejected
(`additionalProperties: false` on every native tool) instead of being silently ignored. Violation
messages name the **field path and expected type**, never the value (a write payload is not a
secret, but tool arguments may embed file contents; the model already knows what it sent).

**D5 — Confinement: reject early, then `realpath`, then contain.**
`resolve_workspace_path(root, raw)` refuses a non-string, empty, NUL-containing, absolute path, or
any path with a `..` segment (syntactic check, before touching the filesystem); then
`candidate.resolve()` follows symlinks and normalises, and the resolved path must be
`is_relative_to(root.resolve())`. The returned pair is `(resolved absolute path, relative posix
path)`; the relative form is what result payloads report. Escape is a `ToolError` with code
`path_outside_workspace` and the static message "path is outside the worktree" — the offending path
is not echoed (05 §4.2 discipline) and never written to the audit. **Named gap:** this is
`realpath`-based, so a same-user process racing between resolve and open is out of scope
(TOCTOU); closing it needs `O_NOFOLLOW`/`dir_fd`—reviewed in a later slice, with R05's approval gate
as the current mitigation.

**D6 — Tool semantics (the executable contract).**

| Tool | Arguments (schema subset) | Success content | Success `result` | Error codes |
|---|---|---|---|---|
| `fs.read` | `{path: string, max_bytes?: integer>=1}` | file text (capped) | `{path, bytes, truncated}` | `path_outside_workspace`, `not_found`, `is_directory`, `binary_file`, `invalid_arguments`, `tool_failed` |
| `fs.write` | `{path: string, content: string}` | `wrote <n> bytes to <rel>` | `{path, bytes_written}` | `path_outside_workspace`, `binary_file`, `output_too_large`, `invalid_arguments`, `tool_failed` |
| `fs.patch` | `{path: string, old: string, new: string}` | `patched <rel> (1 replacement)` | `{path, replacements}` | `path_outside_workspace`, `not_found`, `is_directory`, `binary_file`, `patch_mismatch`, `patch_ambiguous`, `output_too_large`, `invalid_arguments`, `tool_failed` |
| `exec.run` | `{argv: string[], cwd?: string, timeout_ms?: integer>=1}` | `exit_code: <n>` + output | `{exit_code, truncated, timed_out}` | `path_outside_workspace`, `command_denied`, `command_not_found`, `timeout`, `invalid_arguments`, `tool_failed` |
| `git.status` | `{}` | porcelain text (`""` when clean) | `{exit_code, truncated}` | `path_outside_workspace`, `git_failed`, `tool_failed` |
| `git.diff` | `{staged?: boolean, path?: string}` | unified patch text (`""` when none) | `{exit_code, truncated}` | `path_outside_workspace`, `git_failed`, `tool_failed` |

`fs.write` and `fs.patch` write through a temporary file in the target directory and `os.replace`,
so a failure never leaves a half-written file. `exec.run`'s effective timeout is
`min(arguments.timeout_ms ?? descriptor.timeout_ms, descriptor.timeout_ms)` — the argument can only
shorten, never extend, the tool's ceiling. `git.status` runs
`git status --porcelain=v1 --branch`; `git.diff` runs
`git -c core.quotePath=false diff [--cached] --no-color --no-ext-diff --no-textconv --no-renames
--unified=3 [-- <path>]` (the same flags the kernel's own diff pins, so user git config cannot
change the answer), with `--` before the path so it cannot be read as an option.

**D7 — `fs.patch` is exact replacement (decided, and this is why).**
Unified diffs need context matching and fuzz to apply; a fuzzy apply is a silent edit at the wrong
place, and a strict apply needs an external `patch` binary (a new dependency and another process
boundary). Exact replacement can be checked with one sentence — *"`old` must occur exactly once"* —
has no ambiguity, no fuzz, no dependency, and its failure modes are explicit (`patch_mismatch`,
`patch_ambiguous`). The cost is that the model must send enough context to be unambiguous; the
error message says so. This is the format R05's approval rules and the M1 UI show.

**D8 — Process discipline: one shell, literal argv, hardened env.**
`process.run_process` is the only function in the runtime that spawns a process. It takes a
`Sequence[str]` (no shell string exists in the API), always passes `shell=False` explicitly, copies
the command into a literal list, runs with `cwd` inside the worktree, `stdin=DEVNULL`,
`stderr=STDOUT` (for `exec.run`) or `DEVNULL` (for git, whose localised errors must not leak into
content), and enforces a timeout with `threading.Timer` that kills the process. Output is read in
64 KiB chunks and the process is killed once `max_bytes` is exceeded (bounded memory, honest
`truncated`). The child environment is an allow-list — `PATH`, `LANG`, `LC_ALL`, `LC_CTYPE`, `TZ`
and the four `GIT_AUTHOR_*` / `GIT_COMMITTER_*` identity variables — plus forced
`GIT_TERMINAL_PROMPT=0`, `GIT_CONFIG_NOSYSTEM=1`, `GIT_OPTIONAL_LOCKS=0` and
`GIT_CEILING_DIRECTORIES=<root.parent>`. **`HOME` is not passed**: the child cannot read
`~/.gitconfig`, `~/.ssh` or credential helpers, and app secrets (`POSTEL_*`, provider keys) are not
inherited. `exec.run` additionally refuses a documented executable deny-list
(`sudo`, `su`, `doas`, `pkexec`, `mount`, `umount`, `mkfs`, `shutdown`, `reboot`, `halt`, `poweroff`,
`systemctl`, `service`, `modprobe`, `insmod`, `chroot`, `nsenter`) as a backstop; the real boundary
is R05's approval policy.

**D9 — Truncation has one marker and three ceilings.**
The effective ceiling for a call is `min(descriptor.max_output_bytes, registry.max_output_bytes)`
where the registry cap comes from `RunRequest.limits.max_tool_output_bytes`; the R03 loop applies
the same run limit again to the fed-back message. All three use `TRUNCATION_MARKER`
(`"\n[truncated]"`, imported from `loop.py` so there is one marker). Truncation cuts on a UTF-8
boundary (`decode(errors="ignore")` after slicing bytes is **not** used — the bytes are decoded
first, then the string is truncated to the limit, which cannot split a character) and is reported
in `result.truncated`, never silently.

**D10 — Audit is a seam, not a table.**
`AuditEntry(kind="tool_call", tool, call_id, args_hash, state, result_bytes, truncated,
duration_ms)`; `args_hash` is `sha256` of the canonical JSON of the parsed arguments
(`sort_keys=True, separators=(",", ":"), ensure_ascii=True`). `AuditSink.record(entry)` is async
(the DB writer arrives in R06/R08 and must not block the loop in this slice). One record per
**handled** call — including calls rejected before execution — and none for calls the loop denied
(R05) because those never reach the executor. The entry carries no raw arguments, no file
content, no path and no free-form message. The sink is injected, so a test's recording sink is
the proof that R06/R08 can wire `audit_log` without touching the registry. A sink failure is an
`error` result (`audit_unavailable`); the registry never lets an audit exception escape.

**D11 — Tool failures are typed results in a closed vocabulary.**
The error tokens are `unknown_tool`, `invalid_arguments`, `path_outside_workspace`, `not_found`,
`is_directory`, `binary_file`, `patch_mismatch`, `patch_ambiguous`, `output_too_large`,
`command_denied`, `command_not_found`, `timeout`, `git_failed`, `tool_failed`, `audit_unavailable`.
They are **tool-result tokens, not 07 §1.3 frame error codes** (no WS frame exists in this slice;
09 §2.2 is respected because no API-contract table changes). `ToolResult.state` stays R03's
`ok | error`; `result` is either tool-specific data or `{"error": <token>}`. The registry catches
every handler exception and maps it to `tool_failed` — the R03 loop's own guard is a second belt,
not the plan.

**D12 — Tests use real directories, real git and real processes.**
No tool is mocked: every test writes real files under `tmp_path`, runs a real `git init` for the
git tools, and spawns real `/usr/bin/printf`-class commands (`python -c`, `sleep`, `env`) for
`exec.run`. The only fakes are the R02 scripted `FakeProvider` (already a real implementation, not a
mock) and a recording `AuditSink` (the seam's other side). Timing tests use generous margins and
the tool's own timeout, never a sleep-and-hope race.

## 3. Boundary matrix

Enumerated from the tool data model (path, file content, process, git, audit) — not from the happy
path.

| Surface | States that must be covered | Covered by |
|---|---|---|
| Path | inside / nested / `..` escape / absolute / symlink-out / symlink-in / NUL byte / empty / non-string / missing root | `test_parent_directory_escape_is_rejected`, `test_absolute_path_is_rejected`, `test_symlink_escape_is_rejected`, `test_symlink_inside_the_worktree_is_allowed`, `test_path_with_a_nul_byte_is_rejected`, `test_workspace_root_must_exist` |
| `fs.read` | text / empty file / missing / directory / binary / invalid UTF-8 / at cap / over cap / `max_bytes` argument | `test_fs_read_returns_worktree_file_text`, `test_fs_read_missing_file_is_an_error_result`, `test_fs_read_directory_is_an_error_result`, `test_fs_read_binary_file_is_refused`, `test_fs_read_invalid_utf8_is_refused`, `test_fs_read_is_capped_and_marks_truncation` |
| `fs.write` | new / overwrite / nested dirs / atomicity on failure / binary overwrite / over cap | `test_fs_write_creates_a_file_under_the_worktree`, `test_fs_write_overwrites_and_creates_parent_directories`, `test_fs_write_leaves_the_previous_file_on_failure`, `test_fs_write_refuses_binary_overwrite`, `test_fs_write_rejects_content_over_the_cap` |
| `fs.patch` | single match / 0 matches / >1 matches / `old == new` / empty `old` / binary / file untouched on mismatch | `test_fs_patch_replaces_the_single_occurrence`, `test_fs_patch_mismatch_is_an_error_result`, `test_fs_patch_ambiguous_occurrence_is_refused`, `test_fs_patch_identical_old_and_new_is_refused`, `test_fs_patch_empty_old_is_refused`, `test_fs_patch_leaves_the_file_untouched_on_mismatch` |
| `exec.run` | exit 0 / non-zero / timeout / output overflow / missing command / denied command / bad argv / shell metacharacters / cwd escape / key env present / secret env set | `test_exec_run_returns_stdout_and_exit_code`, `test_exec_run_non_zero_exit_is_an_error_result`, `test_exec_run_timeout_kills_the_process`, `test_exec_run_output_is_capped_and_killed_at_the_limit`, `test_exec_run_missing_command_is_an_error_result`, `test_exec_run_denies_a_privilege_command`, `test_exec_run_rejects_a_bad_argv`, `test_exec_run_passes_argv_literally_without_a_shell`, `test_exec_run_cwd_escape_is_rejected`, `test_exec_run_scrubs_the_environment` |
| `git.status` / `git.diff` | clean / dirty / staged / no changes / empty repo (no commits) / non-repository / path filter / no write side effect | `test_git_status_reports_a_clean_worktree`, `test_git_status_reports_dirty_files`, `test_git_status_on_an_empty_repository_is_not_an_error`, `test_git_diff_shows_unstaged_changes`, `test_git_diff_staged_shows_index_changes`, `test_git_diff_with_no_changes_is_empty`, `test_git_tools_on_a_non_repository_are_error_results`, `test_git_tools_do_not_change_the_worktree` |
| Registry | known / unknown tool / offered-vs-registered mismatch / handler exception / not-an-object input | `test_unknown_tool_is_an_error_result_not_a_crash`, `test_handler_exception_becomes_a_tool_failed_result`, `test_registry_rejects_a_non_object_input` |
| Schema | valid / missing required / wrong type / unknown argument / enum / bounds / unsupported keyword at registration | `test_schema_violation_names_the_field_not_the_value`, `test_unknown_argument_is_rejected`, `test_unsupported_schema_keyword_is_rejected_at_registration` |
| Output cap | at cap / over cap / multibyte / descriptor smaller than run limit | `test_output_over_the_run_limit_is_truncated_with_the_marker`, `test_multibyte_text_is_truncated_on_a_character_boundary`, `test_descriptor_cap_smaller_than_the_run_limit_wins` |
| Audit | one record per handled call / rejected call audited / no raw arguments / sink raises / no record when the loop never calls the executor | `test_each_handled_call_emits_exactly_one_audit_record`, `test_rejected_calls_are_audited_too`, `test_audit_record_hashes_the_arguments_and_never_stores_their_text`, `test_audit_sink_failure_is_an_error_result_not_a_crash` |
| Loop round trip | real worktree read / escape rejected mid-run / exactly one terminal / audit after two turns | `test_tool_round_trip_in_a_real_worktree_through_the_loop`, `test_outside_path_is_rejected_end_to_end_and_the_loop_continues`, `test_audit_records_survive_a_two_turn_round_trip` |
| Purity / layers | tools registered / pure modules untouched / package import does not load tools / no network import in tools | `tests/test_runtime_purity.py::test_tools_package_is_the_second_io_boundary`, `::test_package_import_does_not_load_the_tools_package`, `::test_every_runtime_file_is_classified`, `::test_gate_layer_registration_covers_every_runtime_file` |

## 4. Acceptance → test map

| Acceptance | Test |
|---|---|
| R04-A1 | `tests/test_runtime_tools.py::test_registry_exposes_metadata_for_every_native_tool`, `::test_descriptor_lookup_is_stable`, `::test_unknown_tool_is_an_error_result_not_a_crash` |
| R04-A2 | `tests/test_runtime_tools.py::test_fs_read_returns_worktree_file_text`, `::test_fs_read_missing_file_is_an_error_result`, `::test_fs_read_directory_is_an_error_result`, `::test_fs_read_binary_file_is_refused`, `::test_fs_read_invalid_utf8_is_refused`, `::test_fs_read_is_capped_and_marks_truncation` |
| R04-A3 | `tests/test_runtime_tools.py::test_fs_write_creates_a_file_under_the_worktree`, `::test_fs_write_overwrites_and_creates_parent_directories`, `::test_fs_write_leaves_the_previous_file_on_failure`, `::test_fs_write_refuses_binary_overwrite`, `::test_fs_write_rejects_content_over_the_cap` |
| R04-A4 | `tests/test_runtime_tools.py::test_fs_patch_replaces_the_single_occurrence`, `::test_fs_patch_mismatch_is_an_error_result`, `::test_fs_patch_ambiguous_occurrence_is_refused`, `::test_fs_patch_identical_old_and_new_is_refused`, `::test_fs_patch_empty_old_is_refused`, `::test_fs_patch_leaves_the_file_untouched_on_mismatch` |
| R04-A5 | `tests/test_runtime_tools_process.py::test_exec_run_returns_stdout_and_exit_code`, `::test_exec_run_non_zero_exit_is_an_error_result`, `::test_exec_run_timeout_kills_the_process`, `::test_exec_run_output_is_capped_and_killed_at_the_limit`, `::test_exec_run_scrubs_the_environment`, `::test_exec_run_denies_a_privilege_command`, `::test_exec_run_missing_command_is_an_error_result`, `::test_exec_run_rejects_a_bad_argv`, `::test_exec_run_passes_argv_literally_without_a_shell`, `::test_exec_run_cwd_escape_is_rejected` |
| R04-A6 | `tests/test_runtime_tools_process.py::test_git_status_reports_a_clean_worktree`, `::test_git_status_reports_dirty_files`, `::test_git_status_on_an_empty_repository_is_not_an_error`, `::test_git_diff_shows_unstaged_changes`, `::test_git_diff_staged_shows_index_changes`, `::test_git_diff_with_no_changes_is_empty`, `::test_git_tools_on_a_non_repository_are_error_results`, `::test_git_tools_do_not_change_the_worktree` |
| R04-A7 | `tests/test_runtime_tools.py::test_parent_directory_escape_is_rejected`, `::test_absolute_path_is_rejected`, `::test_symlink_escape_is_rejected`, `::test_symlink_inside_the_worktree_is_allowed`, `::test_path_with_a_nul_byte_is_rejected`, `::test_workspace_root_must_exist`; `tests/test_runtime_tools_loop.py::test_outside_path_is_rejected_end_to_end_and_the_loop_continues` |
| R04-A8 | `tests/test_runtime_tools.py::test_output_over_the_run_limit_is_truncated_with_the_marker`, `::test_multibyte_text_is_truncated_on_a_character_boundary`, `::test_descriptor_cap_smaller_than_the_run_limit_wins` |
| R04-A9 | `tests/test_runtime_tools.py::test_each_handled_call_emits_exactly_one_audit_record`, `::test_rejected_calls_are_audited_too`, `::test_audit_record_hashes_the_arguments_and_never_stores_their_text`, `::test_audit_sink_failure_is_an_error_result_not_a_crash`; `tests/test_runtime_tools_loop.py::test_audit_records_survive_a_two_turn_round_trip` |
| R04-A10 | `tests/test_runtime_tools_loop.py::test_tool_round_trip_in_a_real_worktree_through_the_loop`, `::test_outside_path_is_rejected_end_to_end_and_the_loop_continues`; `tests/test_runtime_purity.py::test_tools_package_is_the_second_io_boundary`, `::test_package_import_does_not_load_the_tools_package` |
| type-checked at build time | `mypy --strict`: `assert_type` on `ToolRegistry.descriptors` / `execute`, `runtime: ToolExecutor = registry`, `AsyncIterator` free async tests are driven with `asyncio.run` |
| reverse checks (09 §2.1) | `tests/test_reverse_checks.py` `R04 #1–#2` (§6) |

## 5. Executed evidence

The first commit of this branch is this spec (§1–§4, §6–§8). The blocks below are the real commands
and their real output on the branch tip (09 §3.4: numbers pasted, not remembered). G04 merged into
`main` while this slice was in flight, so the branch was rebased onto `bd35edf` and **every block
below was re-run on the rebased tree** — these are the numbers this PR ships.

### 5.1 Tool tests

```bash
uv run pytest tests/test_runtime_tools.py tests/test_runtime_tools_process.py -q --no-cov -o addopts="--strict-markers --strict-config"
```
```text
68 passed in 0.73s
```

Coverage of the tools package from the full gate run: `registry.py` 98%, `process.py` 92%,
`workspace.py` 95%, `git.py` 95%, `fs.py` 88%, `schema.py` 84%, `types.py` / `exec.py` /
`__init__.py` 100%.

### 5.2 Live round trip through the R03 loop in a real worktree

```bash
PYTHONPATH=".:src" uv run python - <<'PY'
"""Executable evidence for the R04 spec §5 (run from the worktree)."""
from __future__ import annotations

import asyncio
import json
import tempfile
import time
from pathlib import Path

from postel_studio.runtime.contract import ApprovalEffect, ApprovalPolicy
from postel_studio.runtime.fake import canonical_script, tool_call_script
from postel_studio.runtime.loop import LoopRuntime, ToolCall, ToolExecutor
from postel_studio.runtime.tools import TOOL_ERROR_CODES, ToolRegistry
from tests.runtime_tools_util import (
    RecordingSink,
    ScriptedProvider,
    git_worktree,
    make_tool_request,
)


class Allow:
    async def check(self, call: ToolCall, policy: ApprovalPolicy) -> ApprovalEffect:
        return "always_allow"


async def collect(runtime: LoopRuntime, request):
    return [event async for event in runtime.run(request)]


def tool_json(arguments: dict[str, object]) -> str:
    return json.dumps(arguments)


async def main() -> None:
    with tempfile.TemporaryDirectory() as temporary:
        root = git_worktree(Path(temporary)).resolve()
        sink = RecordingSink()
        registry = ToolRegistry(root, audit=sink, max_output_bytes=4096)
        print("tools:", [descriptor.name for descriptor in registry.descriptors()])
        print("error tokens:", len(TOOL_ERROR_CODES), sorted(TOOL_ERROR_CODES)[:3], "...")

        # 1) two-turn round trip: fs.read then fs.write, through the real R03 loop
        provider = ScriptedProvider(
            [
                tool_call_script(
                    call_id="c1", name="fs.read", arguments=tool_json({"path": "README.md"})
                ),
                tool_call_script(
                    call_id="c2",
                    name="fs.write",
                    arguments=tool_json({"path": "out.txt", "content": "written\n"}),
                ),
                canonical_script(),
            ]
        )
        request = make_tool_request(root, registry, max_tool_output_bytes=4096)
        events = await collect(LoopRuntime(provider, executor=registry, gate=Allow()), request)
        print("round trip events:", [event.type for event in events])
        print(
            "tool.done:",
            [(event.name, event.state) for event in events if event.type == "tool.done"],
        )
        print("second request tool message:", provider.requests[1].messages[-1].content.strip())
        print("file written on disk:", (root / "out.txt").read_text().strip())
        print("audit:", [(entry.tool, entry.state, entry.result_bytes) for entry in sink.entries])
        print("audit entry has no raw args:", "written" not in repr(sink.entries[1]))

        # 2) escape attempts: outside path + symlink escape, rejected, loop continues
        (Path(temporary) / "outside.txt").write_text("outside secret\n", encoding="utf-8")
        (root / "escape").symlink_to(Path(temporary) / "outside.txt")
        escape_sink = RecordingSink()
        escape_registry = ToolRegistry(root, audit=escape_sink, max_output_bytes=4096)
        escape_provider = ScriptedProvider(
            [
                tool_call_script(
                    call_id="e1",
                    name="fs.read",
                    arguments=tool_json({"path": "../outside.txt"}),
                ),
                tool_call_script(
                    call_id="e2", name="fs.read", arguments=tool_json({"path": "escape"})
                ),
                canonical_script(),
            ]
        )
        escape_request = make_tool_request(root, escape_registry)
        escape_events = await collect(
            LoopRuntime(escape_provider, executor=escape_registry, gate=Allow()),
            escape_request,
        )
        print(
            "escape tool.done:",
            [
                (event.name, event.state, event.result)
                for event in escape_events
                if event.type == "tool.done"
            ],
        )
        print("escape ended with:", escape_events[-1].type, escape_events[-1].reason)
        print("escape attempts audited:", [entry.state for entry in escape_sink.entries])

        # 3) honest truncation through the registry (cap 16 -> marker)
        (root / "long.txt").write_text("abcdefghijklmnopqrstuvwxyz\n", encoding="utf-8")
        long_registry = ToolRegistry(root, audit=RecordingSink(), max_output_bytes=16)
        long_result = await long_registry.execute(
            ToolCall(call_id="t1", name="fs.read", arguments="{}", input={"path": "long.txt"})
        )
        print("truncated content:", repr(long_result.content), long_result.result)

        # 4) exec.run: scrubbed env + literal argv + real timeout
        executed = await registry.execute(
            ToolCall(
                call_id="x1",
                name="exec.run",
                arguments="{}",
                input={"argv": ["python3", "-c", "import os; print('HOME' in os.environ)"]},
            )
        )
        print("exec env has no HOME:", repr(executed.content.split("\n")[1]))
        literal = await registry.execute(
            ToolCall(
                call_id="x2",
                name="exec.run",
                arguments="{}",
                input={"argv": ["python3", "-c", "import sys; print(sys.argv[1:])", "a; rm -rf /"]},
            )
        )
        print("literal argv, no shell:", repr(literal.content.split("\n")[1]))
        started = time.monotonic()
        timed_out = await registry.execute(
            ToolCall(
                call_id="x3",
                name="exec.run",
                arguments="{}",
                input={"argv": ["python3", "-c", "import time; time.sleep(30)"], "timeout_ms": 150},
            )
        )
        print("timeout:", timed_out.result, "elapsed < 10s:", time.monotonic() - started < 10)

        # 5) read-only git facts on the real repository
        (root / "README.md").write_text("hello\nworld\n", encoding="utf-8")
        status = await registry.execute(
            ToolCall(call_id="g1", name="git.status", arguments="{}", input={})
        )
        diff = await registry.execute(
            ToolCall(call_id="g2", name="git.diff", arguments="{}", input={})
        )
        print("git.status:", status.state, repr(status.content))
        print("git.diff:", diff.state, repr(diff.content))

        # 6) the executor seam is structural
        executor: ToolExecutor = registry
        print("registry is a ToolExecutor:", callable(executor.execute))


asyncio.run(main())
PY
```
```text
tools: ['fs.read', 'fs.write', 'fs.patch', 'exec.run', 'git.status', 'git.diff']
error tokens: 15 ['audit_unavailable', 'binary_file', 'command_denied'] ...
round trip events: ['run.started', 'turn.started', 'text.done', 'turn.done', 'tool.started', 'tool.done', 'turn.started', 'text.done', 'turn.done', 'tool.started', 'tool.done', 'turn.started', 'thinking.delta', 'text.delta', 'text.delta', 'text.done', 'usage', 'turn.done', 'run.done']
tool.done: [('fs.read', 'ok'), ('fs.write', 'ok')]
second request tool message: hello
file written on disk: written
audit: [('fs.read', 'ok', 6), ('fs.write', 'ok', 24)]
audit entry has no raw args: True
escape tool.done: [('fs.read', 'error', {'error': 'path_outside_workspace'}), ('fs.read', 'error', {'error': 'path_outside_workspace'})]
escape ended with: run.done stop
escape attempts audited: ['error', 'error']
truncated content: 'abcdefghijklmnop\n[truncated]' {'path': 'long.txt', 'bytes': 16, 'truncated': True}
exec env has no HOME: 'False'
literal argv, no shell: "['a; rm -rf /']"
timeout: {'error': 'timeout'} elapsed < 10s: True
git.status: ok '## main\n M README.md\n?? escape\n?? long.txt\n?? out.txt\n'
git.diff: ok 'diff --git a/README.md b/README.md\nindex ce01362..94954ab 100644\n--- a/README.md\n+++ b/README.md\n@@ -1 +1,2 @@\n hello\n+world\n'
registry is a ToolExecutor: True
```

```bash
uv run pytest tests/test_runtime_tools_loop.py -q --no-cov -o addopts="--strict-markers --strict-config"
```
```text
5 passed in 0.07s
```

### 5.3 Reverse checks

```bash
uv run pytest tests/test_reverse_checks.py -q --no-cov -o addopts="--strict-markers --strict-config" -k "R04"
uv run pytest tests/test_reverse_checks.py -q --no-cov -o addopts="--strict-markers --strict-config"
```
```text
2 passed, 128 deselected in 0.42s
130 passed in 46.63s
```
Each of the two injected defects (see §6) turns its named test red; every earlier entry in
`INJECTIONS` is untouched (append-only — the file grew from 128 to 130 tests, the other 128 are
R01–R03's and G04's).

### 5.4 Full gate (`bash scripts/check.sh all`)

```text
=== lint ===
All checks passed!
✅ lint
=== format ===
✅ format
=== types ===
Success: no issues found in 139 source files
✅ types
=== test ===
Required test coverage of 60.0% reached. Total coverage: 90.13%
1563 passed, 1 skipped in 258.35s (0:04:18)
✅ test
=== docs ===
✅ 文档门禁通过（md 文件 91 / 内联行号 94 / 模块符号行 805 / 模块符号跳过 133 / 符号行 15 / 行数表 57 / 链接 490 / 页面 id 1）
✅ docs
=== layers ===
✅ 层依赖门禁通过（68 个模块，68 条登记）
✅ layers
=== codemap ===
✅ 代码与代码地图同时改动
✅ codemap
=== secrets ===
未发现凭据
✅ secrets
质量门禁全部通过
```

### 5.5 Spec-first guard and packaging smoke (`build` is not part of `all`)

```bash
uv run python scripts/check-spec-first.py
```
```text
first commit: 0ba3696647 docs(r04): spec for the tool registry and worktree-confined tools
spec files in first commit: ['docs/design/issues/R04-tools.md']
✅ 09 §1.1 spec-first OK
```
```bash
bash scripts/check.sh build
```
```text
0.2.0
✅ build

质量门禁全部通过
```

## 6. Reverse checks (09 §2.1)

Two injected defects in `tests/test_reverse_checks.py` `INJECTIONS`; each must turn exactly the
named test red. All earlier entries stay untouched (append-only; 123 entries before this slice).

| # | Injected defect | Must turn red |
|---|---|---|
| R04 #1 | `workspace.resolve_workspace_path` no longer checks containment after `resolve()` (symlink/`..` escape silently allowed) | `tests/test_runtime_tools.py::test_symlink_escape_is_rejected` |
| R04 #2 | `ToolRegistry.execute` stops calling `AuditSink.record` on the success path (calls leave no audit trail) | `tests/test_runtime_tools.py::test_each_handled_call_emits_exactly_one_audit_record` |

## 7. Decisions, named gaps and open questions

- **Named gap: `fs.list` and `git.log`.** Doc 16 §5's M1 native table also lists `fs.list` and
  `git.log`; they add no new confinement/audit mechanism (same resolver, same runner) and are left
  to the M1 tool-surface completion slice so this PR stays inside the lead's declared surface
  (`fs.read`, `fs.write`, `fs.patch`, `exec.run`, `git.status`, `git.diff`). The registry is built
  so registering them is one table entry plus one handler.
- **Named gap: `tool.updated` streaming.** R03 deferred progress frames to R04; the registry still
  returns one `ToolResult` per call and the loop emits no `tool.updated`. Streaming progress needs
  an executor→loop channel that R07's in-flight cancellation will define, so it is not invented
  here.
- **Named gap: approval enforcement is R05.** `exec.run` is `risk: high` and
  `fs.write`/`fs.patch` are `risk: medium`, but nothing in this slice blocks them: the executor
  runs whatever the loop approved. The deny-list is a documented backstop, not the boundary. The
  registry exposes metadata precisely so R05 can match on it.
- **Named gap: TOCTOU.** Confinement is `realpath`-checked at resolve time; a racing rename/symlink
  swap between resolve and open is out of scope (see D5). R05's approvals are the current
  mitigation; `O_NOFOLLOW`/`dir_fd` opens are the future fix.
- **Named gap: `exec.run` network egress.** "Network unless allowed" (doc 16 §5) is an approval
  rule (R05) and a sandbox concern, not something a literal-argv runner can enforce. The child env
  is scrubbed and the worktree is fenced, but a command that dials out is only stopped by policy.
- **Named gap: audit persistence.** `AuditSink` has no storage wiring in this slice (R06/R08 own
  `audit_log`); the seam and its fields are frozen here.
- **Named gap: MCP bridge tools.** Doc 16 §5's `git.*` MCP namespace (doc 17) is not implemented;
  the registry's `source` field is `"native"` and stays that way until that slice.
- **No new HTTP route, WS frame or 07 §1.3 error code**, so `07-api-contract.md`,
  `01-overview.md` and `04-capabilities.md` are unchanged; the runtime still has no caller outside
  tests.
- **`tests/test_bind.py` and `tests/test_runtime_purity.py` are extended, not weakened**: the new
  process file is added to the project-wide "only these files spawn processes" whitelist together
  with an equivalent-strength AST guard (the timeout now comes from the descriptor, so the guard
  demands a `threading.Timer` with a non-literal interval instead of a module constant), and the
  runtime purity test gains the tools package as a classified second IO boundary.

## 8. Not done / not verified

- Not done: approval rule matching / `ask` parking (R05); MCP bridge tools (doc 17); sessions and
  transcript persistence (R06); retries / in-flight cancellation / usage accounting (R07);
  scheduler and DB audit wiring (R08); conformance suite (R09); `fs.list` / `git.log` / `tool.updated`
  (named gaps above).
- Not verified: no UI-facing surface exists in this slice, so no `tools/acceptance/*.mjs` run applies
  (09 §3.2 is n/a — `web/` untouched); `exec.run` network egress and TOCTOU are not tested because
  they are not enforced (named gaps, not silent omissions).
- `conftest.py`, CI workflow and dependencies (`pyproject.toml` / `uv.lock`) are unchanged
  (09 §2.3): the tools package uses the standard library only.
