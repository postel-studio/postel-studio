"""D06: the conformance case registry — one entry per method `07` documents, with its evidence.

Every entry names the contract section that *documents* what it asserts, so a reviewer can check a
case against the spec instead of against the implementation. The point of the file is the one thing
a hand-written "smoke suite" cannot do: the list is **finite and enumerated**, so
`tests/test_protocol_conformance.py` can compare it with the routing table and fail when a method
ships without a case.

Structure (the driver in `tests/test_protocol_conformance.py` runs them in this order):

* :data:`BEFORE_RUN` — the ordered *valid* requests that set the world up and exercise every group
  that does not involve a model run. Later params refer to ids the earlier responses captured
  (`"$repoId"`), so the sequence is a realistic lifecycle rather than isolated calls.
* :data:`RUN_CASES` / :data:`TASK_CASES` — the two phases whose *timing* is the point (a parked
  approval, a cancel of a live run, a worker holding a workstream). The driver walks them with
  explicit waits between; they are still ordinary cases as far as the shape check is concerned.
* :data:`AFTER_RUN` — candidates, remote, and the deletes.
* :data:`REFUSALS` — the documented *invalid* requests: `07`'s per-section error tables plus the
  caps in §4.14.1/§4.14.3, each with the registered code the contract promises. Never a code the
  suite invented.

Field lists are transcribed from `07` (§4.1–4.13 for M3, §4.14.1/§4.14.3 for D04/D04b). ``exact``
is only set where the contract freezes the key set ("恰好 N 个字段", or a closed union of fields) —
§5 allows additive fields, so an unfrozen payload only has to contain its documented ones.
"""

from __future__ import annotations

from typing import Final

from tests.protocol_contract import (
    Array,
    Capture,
    Case,
    Effect,
    Payload,
    Refusal,
)

# ---------------------------------------------------------------------------
# Payload shapes (all field names transcribed from 07)
# ---------------------------------------------------------------------------

HEALTH = Payload(("status", "version", "apiVersion", "stateRoot"))
REPO_LIST_ITEM = Payload(("repoId", "name", "path", "originUrl", "defaultBranch"))
REPO_BOUND = Payload(("repoId", "name", "path", "originUrl", "defaultBranch"))
# 07 §4.14.1: `repo`（v10）lists sixteen fields.
REPO_V10 = Payload(
    (
        "repoId",
        "name",
        "path",
        "originUrl",
        "defaultBranch",
        "remoteKind",
        "remoteOwner",
        "remoteName",
        "remoteId",
        "defaultRemoteBranch",
        "defaultRef",
        "reviewPolicy",
        "protectedPaths",
        "capabilities",
        "addedAt",
        "updatedAt",
    ),
    exact=True,
)
TREE_ENTRY = Payload(("path", "type", "sha", "size"), exact=True)
README = Payload(("path", "text", "truncated"), exact=True)
COMMIT = Payload(("sha", "message", "author", "date", "parents"), exact=True)
BRANCH = Payload(("name", "sha", "isCurrent", "upstream"), exact=True)
# D07 §4.14.4: `fileView` — exactly the eight documented fields.
FILE_VIEW = Payload(
    ("path", "ref", "size", "text", "bytes", "truncated", "binary", "encoding"), exact=True
)
# D07 §4.14.4: `stats`. `window` and the four `*Truncated` flags are part of the contract: a
# number derived from a bounded walk must not be able to look like a global one.
STATS_WINDOW = Payload(("commits", "truncated"), exact=True)
WEEK = Payload(("week", "commits"), exact=True)
FILE_CHANGES = Payload(("path", "changes", "insertions", "deletions"), exact=True)
LANGUAGE = Payload(("name", "files", "bytes"), exact=True)
STATS = Payload(
    (
        "ref",
        "commits",
        "contributors",
        "firstCommitAt",
        "lastCommitAt",
        "window",
        "activity",
        "files",
        "filesTruncated",
        "lastTouched",
        "lastTouchedTruncated",
        "languages",
        "languagesTruncated",
    ),
    exact=True,
    nested={
        "window": STATS_WINDOW,
        "activity": Array(WEEK),
        "files": Array(FILE_CHANGES),
        "languages": Array(LANGUAGE),
    },
)
# D07 §4.14.4: `issue` — six fields; `author` is the login, like `pr.author`.
ISSUE = Payload(("number", "title", "body", "state", "labels", "author"), exact=True)
ISSUE_LIST = Payload(("issues", "nextCursor"), exact=True, nested={"issues": Array(ISSUE)})
# U04-S44 §4.14.5: a `fork` row is G08's `ForkSummary` in camelCase — five fields, no GitHub
# payload. `capability` is always present and is `null` when the binding does not declare
# `forks_read` (that is the whole "unsupported vs empty" answer, so the key cannot be optional).
FORK = Payload(("id", "owner", "name", "url", "createdAt"), exact=True)
FORK_LIST = Payload(
    ("forks", "nextCursor", "capability"), exact=True, nested={"forks": Array(FORK)}
)
# D07 §4.14.4: a `task.list` row is the `task` payload plus `repoId` / `durationMs`. Every field is
# present (null when there is nothing to say): a row whose key set shrinks would break the table.
TASK_ROW = Payload(
    (
        "taskId",
        "repoId",
        "botId",
        "state",
        "prompt",
        "baseRef",
        "createdAt",
        "startedAt",
        "endedAt",
        "durationMs",
        "errorCode",
        "candidateId",
    ),
    exact=True,
)
TASK_LIST = Payload(("tasks", "nextCursor"), exact=True, nested={"tasks": Array(TASK_ROW)})
DIFF = Payload(
    ("stat", "patch", "truncated"),
    exact=True,
    nested={"stat": Payload(("filesChanged", "insertions", "deletions"), exact=True)},
)
# 07 §4.7: the M3 bot payload is **exactly** eight fields (S6 D1).
BOT_M3 = Payload(
    (
        "botId",
        "repoId",
        "name",
        "permission",
        "agentKind",
        "charterRev",
        "charterSummary",
        "memoryPath",
    ),
    exact=True,
)
# 07 §4.14.1: `bot`（v10）is exactly thirteen fields — D09 appends `role` after `createdAt`.
BOT_V10 = Payload(
    (
        "botId",
        "name",
        "permission",
        "color",
        "avatarSeed",
        "provider",
        "model",
        "approvalMode",
        "folderId",
        "originRepoId",
        "deletedAt",
        "createdAt",
        "role",
    ),
    exact=True,
)
# 07 §4.14.1 (D09): `bot.presets` — the server's role table the create dialog renders.
ROLE_PRESET = Payload(("role", "label", "hint", "permission", "default"), exact=True)
# 07 §4.14.1 (U22): `bot.import.inspect` — exactly the ten keys the dialog renders.
IMPORT_PREVIEW = Payload(
    (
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
    ),
    exact=True,
)
BOT_PRESETS = Payload(("presets",), exact=True, nested={"presets": Array(ROLE_PRESET)})
FOLDER = Payload(("folderId", "name", "position", "createdAt"), exact=True)
GROUP = Payload(("groupId", "name", "memberIds", "createdAt", "updatedAt"), exact=True)
THREAD = Payload(
    (
        "threadId",
        "kind",
        "botId",
        "groupId",
        "repoId",
        "title",
        "createdAt",
        "updatedAt",
        "lastMessageAt",
        "lastSeq",
    ),
    exact=True,
)
MESSAGE = Payload(
    (
        "messageId",
        "threadId",
        "seq",
        "role",
        "authorKind",
        "botId",
        "body",
        "content",
        "bodyModel",
        "createdAt",
    ),
    exact=True,
)
THREAD_MESSAGES = Payload(
    ("messages", "hasMore", "nextBefore"),
    exact=True,
    nested={"messages": Array(MESSAGE)},
)
THREAD_READ = Payload(
    ("messages", "hasMore", "nextAfter"),
    exact=True,
    nested={"messages": Array(MESSAGE)},
)
EVENT_ENTRY = Payload(
    ("seq", "type", "runId", "topic", "payload", "frame", "createdAt"), exact=True
)
THREAD_EVENTS = Payload(
    ("events", "hasMore", "nextAfter"),
    exact=True,
    nested={"events": Array(EVENT_ENTRY)},
)
RUN = Payload(
    ("runId", "threadId", "botId", "state", "origin", "provider", "model", "createdAt"),
    optional=("errorCode", "startedAt", "finishedAt", "usage"),
)
# U21a §4.16: a trajectory row has exactly these twelve fields (nulls are values, not omissions).
TRAJECTORY_RUN = Payload(
    (
        "runId",
        "threadId",
        "threadKind",
        "state",
        "startedAt",
        "provider",
        "model",
        "promptTokens",
        "completionTokens",
        "cachedTokens",
        "stepCount",
    ),
    exact=True,
)
TRAJECTORY_PAGE = Payload(
    ("runs", "nextCursor"),
    exact=True,
    nested={"runs": Array(TRAJECTORY_RUN)},
)
# A step is either a persisted event (`seq` is an int) or one of the two synthetic kinds
# (`synthetic: true`, `seq: null`). `payload` is the row's own JSON object — not frozen here.
# U21b §4: an `ask` step with an `approval_id` also carries the recorded decision as a step-level
# `approval` (absent when the ask predates R05, hence `optional`).
TRAJECTORY_APPROVAL = Payload(
    ("approvalId", "decision", "decidedAt", "decidedBy"),
    exact=True,
)
TRAJECTORY_STEP = Payload(
    ("seq", "at", "type", "payload"),
    optional=("synthetic", "approval"),
    exact=True,
    nested={"approval": TRAJECTORY_APPROVAL},
)
TRAJECTORY_DETAIL = Payload(
    ("runId", "botId", "threadId", "state", "input", "steps"),
    exact=True,
    nested={"steps": Array(TRAJECTORY_STEP)},
)
# U21b §5.1: the export is JSONL **text** plus its accounting. `omitted.runs` is `null` when more
# runs exist but were not counted, so it is documented as a nullable int — the shape checker only
# asserts presence and the absence of extra keys.
TRAJECTORY_EXPORT_PAYLOAD = Payload(
    ("jsonl", "runs", "bytes", "truncated", "omitted"),
    exact=True,
    nested={"omitted": Payload(("runs", "steps"), exact=True)},
)
SESSION = Payload(
    (
        "sessionId",
        "threadId",
        "botId",
        "state",
        "transcriptPath",
        "lastCheckpoint",
        "createdAt",
        "updatedAt",
    ),
    exact=True,
)
# D08 adds `defaultReasoning`: the fifth settings key, consumed as `reasoning_effort`.
# U07-S19 adds the four keys the M4 dialog hard-disabled (`density`, `locale`, `timezone`, and the
# nested `chatPreferences` object with its two real switches). U29 (issue #167) grows the nested
# object to four switches (`streamReplies`, `autoLoadImages`) — the top-level key set is unchanged.
# U28 adds `approvalRules` (always an array; `[]` by default). `approvalRulesError` is read-only and
# only present while the stored value is invalid, so it is the one optional field.
# U27 adds `localIdentity` (one object with exactly `name` and `color`, settings.json only) and
# `checkoutLimit` (the global live-checkout cap read by worktree allocation, 1–64, default 8).
SETTINGS = Payload(
    (
        "defaultProvider",
        "defaultModel",
        "defaultApprovalMode",
        "theme",
        "defaultReasoning",
        "density",
        "locale",
        "timezone",
        "chatPreferences",
        "approvalRules",
        "localIdentity",
        "checkoutLimit",
    ),
    optional=("approvalRulesError",),
    exact=True,
)
# 07 §4.14.7 (U25): `app.pair` answers exactly three fields — a gateway path, a single-use code and
# its lifetime. No peer name, no token, no URL: the page composes the origin from `location`.
APP_PAIR = Payload(("wsPath", "pairingCode", "ttlSeconds"), exact=True)
# 07 §4.14.8 (U30): `app.update.check` answers exactly five fields in every state — the state
# (`update-available` / `up-to-date` / `unknown`), the running version, the published version,
# the upgrade command (only when available) and the unknown reason (only when unknown).
APP_UPDATE_CHECK = Payload(
    ("state", "currentVersion", "latestVersion", "upgradeCommand", "reason"), exact=True
)
# 07 §4.14.11 (U26): a payload file in a bundle manifest (`files[]`). Same three fields as D05.
BUNDLE_FILE = Payload(("path", "size", "sha256"), exact=True)
# U26: `bundle.export` answers the written bundle + the D05 manifest facts (exact field set).
BUNDLE_EXPORT = Payload(
    (
        "path",
        "bytes",
        "sha256",
        "format",
        "formatVersion",
        "schemaVersion",
        "appVersion",
        "createdAt",
        "files",
        "vaultRefs",
        "omitted",
    ),
    exact=True,
    nested={"files": Array(BUNDLE_FILE)},
)
# U26: `bundle.import.inspect` is data even when invalid (`valid:false` + `code` + `reason`).
BUNDLE_INSPECT = Payload(
    (
        "valid",
        "code",
        "reason",
        "schemaVersion",
        "appVersion",
        "createdAt",
        "files",
        "vaultRefs",
        "omitted",
        "conflicts",
        "kernelRunning",
        "needsConfirm",
    ),
    exact=True,
    nested={"files": Array(BUNDLE_FILE)},
)
# U26: `bundle.import` stages a D05 backup directory and returns the existing restore command.
BUNDLE_IMPORTED = Payload(
    ("path", "schemaVersion", "files", "vaultRefs", "conflicts", "kernelRunning", "nextCommand"),
    exact=True,
    nested={"files": Array(BUNDLE_FILE)},
)
# D08 §4.15: the provider/model payloads. `models` is inline, so the whole list is one frame.
PROVIDER_MODEL = Payload(
    (
        "modelId",
        "displayName",
        "contextWindow",
        "maxOutputTokens",
        "inputTypes",
        "reasoning",
        "createdAt",
    ),
    exact=True,
)
PROVIDER = Payload(
    (
        "providerId",
        "displayName",
        "protocol",
        "baseUrl",
        "configured",
        "keyState",
        "keyDetail",
        "isCustom",
        "isDefault",
        "defaultModel",
        "modelCount",
        "models",
        "createdAt",
        "updatedAt",
    ),
    exact=True,
    nested={"models": Array(PROVIDER_MODEL)},
)
# U24 §2 D4: the env level of D08 D5 is a **read-only projection** on the same frame. `host` is
# `host[:port]` only and the key is a boolean plus the winning variable's *name* — never a value.
PROVIDER_ENVIRONMENT = Payload(
    (
        "configured",
        "provider",
        "model",
        "host",
        "keyPresent",
        "keySource",
        "names",
        "fallbacks",
    ),
    exact=True,
)
PROVIDER_LIST = Payload(
    ("providers", "protocols", "environment"),
    exact=True,
    nested={"providers": Array(PROVIDER), "environment": PROVIDER_ENVIRONMENT},
)
PROBE_MODEL = Payload(("modelId", "displayName", "ownedBy"), exact=True)
PROBE = Payload(("models", "count", "baseUrl"), exact=True, nested={"models": Array(PROBE_MODEL)})
MODEL = Payload(
    (
        "provider",
        "modelId",
        "maxContext",
        "tools",
        "parallelToolCalls",
        "reasoning",
        "images",
        "streaming",
    ),
    optional=("cost",),
    exact=True,
)
AGENT_ITEM = Payload(("agentKind", "available"))
AGENT_CAPABILITIES = Payload(("flags", "unsupported"))
# 07 §2.8: the S7 `worktree` payload is exactly seven fields (six for list entries, no `reused`).
# V09 (issue #127): the payload gained the additive `worktreeId` (07 §5) — with N checkouts per
# Bot the seven frozen fields no longer identify which row was acquired.
WORKTREE_ACQUIRED = Payload(
    ("repoId", "botId", "botName", "path", "branch", "headSha", "reused", "worktreeId"),
    exact=True,
)
#: V09 §4: `worktree.create` = `worktree.acquire`'s payload + `created` (no pointer move).
WORKTREE_CREATED = Payload(
    (
        "repoId",
        "botId",
        "botName",
        "path",
        "branch",
        "headSha",
        "reused",
        "worktreeId",
        "created",
    ),
    exact=True,
)
#: V09 §4: the pointer read. `kind:"memory"` is the pre-V09 root (no row = memory).
WORKSPACE_CURRENT = Payload(
    ("botId", "worktreeId", "repoId", "path", "branch", "kind", "grant"), exact=True
)
#: V09 §4: every checkout the Bot owns, across repos.
WORKSPACE_ENTRY = Payload(
    (
        "worktreeId",
        "repoId",
        "branch",
        "path",
        "state",
        "dirty",
        "leased",
        "current",
        "grant",
    ),
    exact=True,
)
#: V09 §4: what a move did, including the three-way checkpoint answer.
WORKSPACE_MOVED = Payload(
    (
        "botId",
        "moved",
        "reason",
        "from",
        "to",
        "checkpoint",
        "effectivePermission",
        "grant",
    ),
    exact=True,
)
#: V09 §4: the per-`(bot, repo)` ceiling (human surface only).
WORKSPACE_GRANTED = Payload(
    ("botId", "repoId", "maxPermission", "grantedAt", "grantedBy"),
    exact=True,
)
WORKTREE_ITEM = Payload(("repoId", "botId", "botName", "path", "branch", "headSha"), exact=True)
# 07 §4.14.3: `worktreeDetail` and its `checkouts` entries.
CHECKOUT = Payload(("path", "branch", "headSha", "tracked", "name", "worktreeId"), exact=True)
WORKTREE_DETAIL = Payload(
    (
        "repoId",
        "botId",
        "worktreeId",
        "path",
        "branch",
        "baseSha",
        "state",
        "leaseRunId",
        "createdAt",
        "updatedAt",
        "dirty",
        "checkouts",
    ),
    exact=True,
    nested={"checkouts": Array(CHECKOUT)},
)
WORKTREE_RESET = Payload(
    ("repoId", "botId", "reset", "discardedFiles", "discardedDiffSha256", "wipCommit"),
    exact=True,
)
# V09: the fix checkout now has a `worktrees` row too (D7.3), so the payload names it.
WORKTREE_FIX = Payload(
    ("repoId", "botId", "purpose", "path", "branch", "baseSha", "index", "worktreeId"),
    exact=True,
)
FRESHNESS = Payload(
    ("defaultBranch", "headSha", "mainMoved", "mainAdvanced", "checked"), exact=True
)
WORKSTREAM = Payload(
    (
        "workstreamId",
        "repoId",
        "botId",
        "branch",
        "baseSha",
        "state",
        "createdAt",
        "updatedAt",
        "freshness",
    ),
    exact=True,
    nested={"freshness": FRESHNESS},
)
WORKSTREAM_ALLOCATED = Payload(
    (*WORKSTREAM.fields, "created", "branchExisted"), exact=True, nested={"freshness": FRESHNESS}
)
WORKSTREAM_ABANDONED = Payload(
    (*WORKSTREAM.fields, "changed"), exact=True, nested={"freshness": FRESHNESS}
)
SUBMISSION = Payload(
    (
        "submissionId",
        "repoId",
        "workstreamId",
        "botId",
        "title",
        "body",
        "state",
        "headSha",
        "baseSha",
        "createdAt",
        "updatedAt",
    ),
    exact=True,
)
ROUND = Payload(
    (
        "roundId",
        "roundNo",
        "state",
        "reviewerBotId",
        "startedAt",
        "finishedAt",
        "decision",
        "headSha",
        "baseSha",
    ),
    exact=True,
)
COMMENT = Payload(
    (
        "commentId",
        "roundId",
        "path",
        "line",
        "body",
        "authorKind",
        "botId",
        "severity",
        "createdAt",
    ),
    exact=True,
)
COMMENT_WITH_ROUND = Payload((*COMMENT.fields, "roundNo"), exact=True)
STAT = Payload(("filesChanged", "insertions", "deletions"), exact=True)
POLICY = Payload(
    ("configured", "effective", "autoAllowed", "reviewerBotId", "gates", "blockers"), exact=True
)
INTEGRATION = Payload(
    (
        "submissionId",
        "repoId",
        "workstreamId",
        "integrationSha",
        "mainBefore",
        "mainAfter",
        "integratedBy",
        "createdAt",
    ),
    exact=True,
)
SUBMISSION_DETAIL = Payload(
    ("submission", "rounds", "comments", "stat", "policy", "integration"),
    exact=True,
    nested={"submission": SUBMISSION, "stat": STAT, "policy": POLICY},
)
SUBMISSION_LIST = Payload(("submissions", "counts"), exact=True)
SUBMISSION_CREATED = Payload(
    (*SUBMISSION.fields, "round", "stat", "squashed"),
    exact=True,
    nested={"round": ROUND, "stat": STAT},
)
SUBMISSION_DECIDED = Payload(
    (*SUBMISSION.fields, "round", "decision", "decidedBy"), exact=True, nested={"round": ROUND}
)
SUBMISSION_DIFF = Payload(
    (
        "submissionId",
        "roundNo",
        "baseSha",
        "headSha",
        "stat",
        "patch",
        "truncated",
        "available",
        "reason",
    ),
    exact=True,
    nested={"stat": STAT},
)
# 07 §4.14.3 `integrationOutcome`: fifteen fields; a refusal is still an `ok` answer.
INTEGRATION_OUTCOME = Payload(
    (
        "integrated",
        "submissionId",
        "repoId",
        "workstreamId",
        "integrationSha",
        "mainBefore",
        "mainAfter",
        "blockers",
        "matchedPaths",
        "nextStep",
        "refusalCode",
        "reconciled",
        "worktreeReleased",
        "worktreeDirty",
        "gates",
    ),
    exact=True,
)
TASK_QUEUED = Payload(("taskId", "state", "botId"), exact=True)
TASK = Payload(
    ("taskId", "botId", "state", "prompt", "baseRef", "createdAt"),
    optional=("startedAt", "endedAt", "errorCode", "candidateId"),
)
# D07 D5: the stored row verbatim + `seq` (its 1-based line in `audit.jsonl`, the paging cursor).
# NOT `exact`: `runner.RunAudit` writes five more fields (`tool`, `callId`, `argsHash`,
# `resultBytes`, `durationMs`) and the frame passes them through on purpose.
AUDIT_ROW = Payload(("at", "botId", "permission", "action", "resource", "effect", "source", "seq"))
CANDIDATE = Payload(
    (
        "candidateId",
        "taskId",
        "botName",
        "branch",
        "baseSha",
        "headSha",
        "filesChanged",
        "insertions",
        "deletions",
        "reviewState",
        "remote",
        "target",
        "createdAt",
        "rejectReason",
    ),
    exact=True,
)
CHARTER = Payload(("content", "rev"), exact=True)
PREVIEW_SOURCE = Payload(("path", "level", "bytes", "truncated", "injectedBytes"), exact=True)
PREVIEW = Payload(
    ("sources", "totalBytes", "omittedBytes", "conflict"),
    exact=True,
    nested={"sources": Array(PREVIEW_SOURCE)},
)
# 07 §4.14.1: `pr` and `account` (the account payload never carries a token).
PR = Payload(
    (
        "repoId",
        "number",
        "title",
        "body",
        "state",
        "draft",
        "head",
        "base",
        "author",
        "createdAt",
        "updatedAt",
    ),
    exact=True,
)
PR_LIST = Payload(("pullRequests", "nextCursor"), exact=True, nested={"pullRequests": Array(PR)})
ACCOUNT = Payload(
    (
        "accountId",
        "platform",
        "login",
        "displayName",
        "avatarUrl",
        "scopes",
        "connected",
        "connectedAt",
        "lastUsedAt",
    ),
    exact=True,
)
REMOTE_COMMENT = Payload(("commentId", "number", "author", "body", "createdAt"), exact=True)
# U31 §4.14.5: `review` — the normalised Review plus the request key, exactly seven fields (no
# `url`: PRP's Review has none and U31 does not invent one).
REVIEW_SUBMITTED = Payload(
    ("repoId", "number", "reviewId", "state", "author", "body", "submittedAt"), exact=True
)
REMOVED = Payload(("removed",), optional=("repoId", "botId", "folderId", "groupId", "path"))
DELETED_BOT = Payload(("removed", "botId", "deletedAt", "cancelledTaskIds"), exact=True)
SUBSCRIBE_RESULT = Payload(("topics",), exact=True)
THREAD_SUBSCRIBE_RESULT = Payload(("threadId", "topics"), exact=True)
# U18: `runs` is the additive field (one entry per Bot the message went to). `run` stays for
# older clients; `exact=True` means this list is the whole documented shape.
SEND_RESULT = Payload(
    ("message", "run", "runs"), exact=True, nested={"message": MESSAGE, "run": RUN}
)
RETRY_RESULT = Payload(("run",), exact=True, nested={"run": RUN})
INTERRUPT_RESULT = Payload(("threadId", "runId", "interrupted"), exact=True)
APPROVAL_DECISION = Payload(
    ("approvalId", "runId", "threadId", "decision", "scope", "decidedAt", "decidedBy"), exact=True
)
REPO_BOUND_GROUP = Payload(("removed", "repoId"), exact=True)
FOLDER_DELETED = Payload(("removed", "folderId"), exact=True)
GROUP_DELETED = Payload(("removed", "groupId"), exact=True)
REMOTE_DISCONNECT = Payload(("connected", "disconnected"), exact=True)


# ---------------------------------------------------------------------------
# Side effects (test-process writes between two cases; not frame calls)
# ---------------------------------------------------------------------------


def _git(checkout: str, *args: str) -> None:
    import subprocess

    result = subprocess.run(
        ["git", "-C", checkout, *args], check=False, capture_output=True, text=True
    )
    assert result.returncode == 0, result.stderr


def _commit(checkout: str, name: str) -> None:
    import pathlib

    path = pathlib.Path(checkout)
    (path / name).write_text(f"{name} contents\n", encoding="utf-8")
    _git(checkout, "add", name)
    _git(
        checkout,
        "-c",
        "user.name=D06 Test",
        "-c",
        "user.email=d06@example.test",
        "commit",
        "-q",
        "-m",
        f"work: {name}",
    )


def _commit_on_the_branch(world: dict[str, object]) -> None:
    """One real commit on the workstream's branch — what `submission.create` squashes."""
    _commit(str(world["checkoutPath"]), "feature.txt")


def _write_uncommitted_file(world: dict[str, object]) -> None:
    """A worker edit that has not been committed: the state `WORKTREE_DIRTY` describes.

    This is a *test-process* write (the worker is a text editor, not the kernel); the kernel only
    ever reads it. V07's spec §5 names this effect as one of the three codes' producers.
    """
    import pathlib

    (pathlib.Path(str(world["checkoutPath"])) / "uncommitted.txt").write_text(
        "work in progress\n", encoding="utf-8"
    )


def _write_conflicting_charter(world: dict[str, object]) -> None:
    """The state a user can only reach by hand: `memory.charter.set` is not implemented (§2.6)."""
    from postel_studio.storage import paths

    directory = paths.bot_memory_dir(str(world["conflictRepoId"]), "conflicted")
    directory.mkdir(parents=True, exist_ok=True)
    (directory / paths.CHARTER_FILE).write_text("# conflicted\n权限: L2\n", encoding="utf-8")


def _bundle_tamper(world: dict[str, object]) -> None:
    """Copy the exported bundle and truncate its state.db payload: a BUNDLE_CORRUPT producer."""
    import pathlib
    import zipfile

    source = pathlib.Path(str(world["bundlePath"]))
    target = source.with_name("corrupt.postelbundle")
    with zipfile.ZipFile(source) as archive:
        items = {info.filename: archive.read(info) for info in archive.infolist()}
    items["state.db"] = items["state.db"][:100]
    with zipfile.ZipFile(target, "w", zipfile.ZIP_DEFLATED) as archive:
        for name, data in items.items():
            archive.writestr(name, data)
    world["corruptBundlePath"] = str(target)


def _bundle_newer_format(world: dict[str, object]) -> None:
    """Copy the exported bundle and bump manifest.format_version: BUNDLE_INCOMPATIBLE."""
    import json
    import pathlib
    import zipfile

    source = pathlib.Path(str(world["bundlePath"]))
    target = source.with_name("newer-format.postelbundle")
    with zipfile.ZipFile(source) as archive:
        items = {info.filename: archive.read(info) for info in archive.infolist()}
    manifest = json.loads(items["manifest.json"])
    manifest["format_version"] = int(manifest["format_version"]) + 1
    items["manifest.json"] = json.dumps(manifest).encode("utf-8")
    with zipfile.ZipFile(target, "w", zipfile.ZIP_DEFLATED) as archive:
        for name, data in items.items():
            archive.writestr(name, data)
    world["newerBundlePath"] = str(target)


# ---------------------------------------------------------------------------
# Phase 1: everything that does not involve a model run
# ---------------------------------------------------------------------------

BEFORE_RUN: Final[tuple[Case | Effect | Refusal, ...]] = (
    # -- system: the channel self-checks -------------------------------------
    Case(
        "system.echo",
        {"hello": "world"},
        "§2.1",
        Payload(("hello",), exact=True),
        note="echo returns params verbatim (07 §2.1; codemap C7)",
    ),
    Case("system.health", {}, "§2.1", HEALTH),
    Case("repo.list", {}, "§2.2", Array(REPO_LIST_ITEM)),
    Case("subscribe", {"topics": ["task.updated"]}, "§2.1 / §4.3", SUBSCRIBE_RESULT),
    # -- repos ---------------------------------------------------------------
    Case(
        "repo.bind",
        {"path": "$repoPath"},
        "§4.1",
        REPO_BOUND,
        save=(Capture("repoId", "repoId"),),
    ),
    Case("repo.get", {"repoId": "$repoId"}, "§4.14.1", REPO_V10),
    # U15: the dialog's two reads. `inspect` answers "not a repo" as data (a path being typed is
    # not a failure) and `pick` is exercised with an injected chooser, so a path comes back.
    Case(
        "repo.inspect",
        {"path": "$repoPath"},
        "§4.14.1",
        Payload(
            (
                "exists",
                "isRepo",
                "root",
                "name",
                "originUrl",
                "defaultBranch",
                "alreadyBound",
                "reason",
            ),
            exact=True,
        ),
    ),
    Case("repo.pick", {}, "§4.14.1", Payload(("path", "cancelled"), exact=True)),
    Case(
        "repo.tree",
        {"repoId": "$repoId"},
        "§4.14.1",
        Payload(("entries", "truncated"), exact=True, nested={"entries": Array(TREE_ENTRY)}),
    ),
    Case("repo.readme", {"repoId": "$repoId"}, "§4.14.1", README),
    Case(
        "repo.commits",
        {"repoId": "$repoId"},
        "§4.14.1",
        Payload(("commits", "nextCursor"), exact=True, nested={"commits": Array(COMMIT)}),
    ),
    # U04-S44: a local checkout declares no `forks_read`. The frame answers `capability: null`
    # without calling the adapter — `forks: []` here is *not* "this repo has no forks".
    Case(
        "repo.forks",
        {"repoId": "$repoId"},
        "§4.14.5",
        FORK_LIST,
        note="local binding: capability null, and the adapter is never asked",
    ),
    Case("repo.branches", {"repoId": "$repoId"}, "§4.5", Array(BRANCH)),
    # -- D07: the read frames the repo views lacked --------------------------
    Case(
        "repo.file",
        {"repoId": "$repoId", "path": "README.md", "ref": "main"},
        "§4.14.4",
        FILE_VIEW,
        note="the Code tab's file view: text at a ref, size and `bytes` both reported",
    ),
    Case("repo.stats", {"repoId": "$repoId", "ref": "main"}, "§4.14.4", STATS),
    # A local checkout has no issue tracker: an empty page, not an error (G06 D11).
    Case("remote.issue.list", {"repoId": "$repoId"}, "§4.14.4", ISSUE_LIST),
    # `task.list` before any task ran: the honest empty page an unused repo answers.
    Case("task.list", {"repoId": "$repoId"}, "§4.14.4", TASK_LIST),
    Case("repo.diff", {"repoId": "$repoId", "base": "main", "head": "main"}, "§4.6", DIFF),
    Case("repo.list", {}, "§2.2", Array(REPO_LIST_ITEM)),
    Case("repo.update", {"repoId": "$repoId", "reviewPolicy": "manual"}, "§4.14.1", REPO_V10),
    Case("remote.account.list", {}, "§4.14.1", Array(ACCOUNT)),
    Case(
        "remote.account.connect",
        {"token": "$githubToken"},
        "§4.14.1",
        ACCOUNT,
        save=(Capture("accountId", "accountId"),),
    ),
    Case(
        "repo.bind",
        {"path": "$remoteRepoPath", "remoteKind": "github"},
        "§4.14.1",
        REPO_V10,
        save=(Capture("remoteRepoId", "repoId"),),
    ),
    # D07: the Issues tab's read, against the real loopback fake server (2 issues per page).
    Case(
        "remote.issue.list",
        {"repoId": "$remoteRepoId"},
        "§4.14.4",
        ISSUE_LIST,
        save=(Capture("issueCursor", "nextCursor"),),
    ),
    Case(
        "remote.issue.list",
        {"repoId": "$remoteRepoId", "cursor": "$issueCursor"},
        "§4.14.4",
        ISSUE_LIST,
        note="page 2 of the same query: the cursor is opaque and page-bound",
    ),
    # U04-S44: the forks read. The GitHub binding declares `forks_read`, so the frame really reads
    # (three deterministic forks from the loopback server) and names the capability that let it.
    Case(
        "repo.forks",
        {"repoId": "$remoteRepoId"},
        "§4.14.5",
        FORK_LIST,
        note="capability:'forks_read' + the adapter's real fork page (G08 D1)",
    ),
    Case(
        "repo.bind",
        {"path": "$conflictRepoPath"},
        "§4.1",
        REPO_BOUND,
        save=(Capture("conflictRepoId", "repoId"),),
    ),
    # A second GitHub binding that no case unbinds: `repo.stats`'s GitHub refusal (D07 D2) has to
    # run while the binding still exists, and the first one is removed by the deletes in phase 4.
    Case(
        "repo.bind",
        {"path": "$statsRemoteRepoPath", "remoteKind": "github"},
        "§4.14.1",
        REPO_V10,
        save=(Capture("statsRemoteRepoId", "repoId"),),
    ),
    # -- bots ----------------------------------------------------------------
    Case("bot.presets", {}, "§4.14.1", BOT_PRESETS),
    Case("bot.create", {"name": "builder"}, "§4.14.1", BOT_V10, save=(Capture("botId", "botId"),)),
    Case("bot.list", {}, "§4.14.1", Array(BOT_V10)),
    Case("bot.get", {"botId": "$botId"}, "§4.14.1", BOT_V10),
    Case("bot.update", {"botId": "$botId", "color": "#123456"}, "§4.14.1", BOT_V10),
    # U22: the import pair. `inspect` is the preflight read the dialog renders; `import` writes
    # and answers the same v10 `bot` payload `bot.create` does.
    Case("bot.import.inspect", {"path": "$importPath"}, "§4.14.1", IMPORT_PREVIEW),
    Case(
        "bot.import",
        {"path": "$importPath"},
        "§4.14.1",
        BOT_V10,
        save=(Capture("importedBotId", "botId"),),
    ),
    Case(
        "bot.create",
        {"repoId": "$repoId", "name": "worker"},
        "§4.10",
        BOT_M3,
        save=(Capture("workerBotId", "botId"),),
    ),
    Case(
        "bot.create",
        {"repoId": "$repoId", "name": "blocked"},
        "§4.10",
        BOT_M3,
        save=(Capture("blockedBotId", "botId"),),
    ),
    Case(
        "bot.create",
        {"repoId": "$repoId", "name": "maker", "approvalMode": "auto"},
        "§4.10",
        BOT_M3,
        save=(Capture("makerBotId", "botId"),),
    ),
    Case(
        "bot.create",
        {"repoId": "$repoId", "name": "spare"},
        "§4.10",
        BOT_M3,
        save=(Capture("spareBotId", "botId"),),
    ),
    Case(
        "bot.create",
        {"repoId": "$conflictRepoId", "name": "conflicted"},
        "§4.10",
        BOT_M3,
        save=(Capture("conflictedBotId", "botId"),),
    ),
    Effect("conflicting-charter", _write_conflicting_charter),
    Case("bot.list", {"repoId": "$repoId"}, "§4.7", Array(BOT_M3)),
    Case(
        "bot.set_permission", {"botId": "$workerBotId", "permission": "L1"}, "§4.10 / §2.3", BOT_M3
    ),
    Case("memory.charter.get", {"botId": "$workerBotId"}, "§4.8", CHARTER),
    Case("memory.context.preview", {"botId": "$workerBotId"}, "§2.6", PREVIEW),
    # -- folders / groups ----------------------------------------------------
    Case(
        "folder.create",
        {"name": "inbox"},
        "§4.14.1",
        FOLDER,
        save=(Capture("folderId", "folderId"),),
    ),
    Case("folder.list", {}, "§4.14.1", Array(FOLDER)),
    Case("folder.rename", {"folderId": "$folderId", "name": "inbox2"}, "§4.14.1", FOLDER),
    Case("group.create", {"name": "crew"}, "§4.14.1", GROUP, save=(Capture("groupId", "groupId"),)),
    Case("group.get", {"groupId": "$groupId"}, "§4.14.1", GROUP),
    Case("group.list", {}, "§4.14.1", Array(GROUP)),
    Case("group.update", {"groupId": "$groupId", "name": "crew2"}, "§4.14.1", GROUP),
    Case("group.members.add", {"groupId": "$groupId", "botIds": ["$botId"]}, "§4.14.1", GROUP),
    Case("group.members.remove", {"groupId": "$groupId", "botIds": ["$botId"]}, "§4.14.1", GROUP),
    # -- threads -------------------------------------------------------------
    Case(
        "thread.create",
        {"kind": "bot", "botId": "$botId"},
        "§4.14.1",
        THREAD,
        save=(Capture("threadId", "threadId"),),
    ),
    Case("thread.list", {}, "§4.14.1", Array(THREAD)),
    Case("thread.get", {"threadId": "$threadId"}, "§4.14.1", THREAD),
    Case("thread.messages", {"threadId": "$threadId"}, "§4.14.1", THREAD_MESSAGES),
    Case("thread.read", {"threadId": "$threadId"}, "§4.14.1", THREAD_READ),
    Case("thread.events", {"threadId": "$threadId"}, "§4.14.3", THREAD_EVENTS),
    Case("thread.subscribe", {"threadId": "$threadId"}, "§4.14.1", THREAD_SUBSCRIBE_RESULT),
    # The last `subscribe` before the run covers **every** whitelisted topic, so the live-event
    # check in the driver can only be satisfied by a real emission (07 §3 + §4.14.2).
    Case("subscribe", {"topics": "$allTopics"}, "§2.1 / §4.3", SUBSCRIBE_RESULT),
    # -- settings / models / channels ---------------------------------------
    # U25：「连接应用」——每次调用签一张新票；应答里没有对端、没有密钥。
    Case("app.pair", {}, "§4.14.7", APP_PAIR),
    # U30：「检查更新」—— the conformance kernel injects a deterministic fetcher (returning the
    # running version), so no test reaches PyPI. One call, one answer, five fields.
    Case("app.update.check", {}, "§4.14.8", APP_UPDATE_CHECK),
    # U26：导出 → 预检 → 导入（暂存）。当前状态根一定有 state.db，所以冲突确认是必须的；
    # 导出应答里的 `path` 捕获给后两个用例用（import 的输入是同一个包文件）。
    Case(
        "bundle.export",
        {},
        "§4.14.11",
        BUNDLE_EXPORT,
        save=(Capture("bundlePath", "path"),),
    ),
    Case("bundle.import.inspect", {"path": "$bundlePath"}, "§4.14.11", BUNDLE_INSPECT),
    Case(
        "bundle.import",
        {"path": "$bundlePath", "confirm": True},
        "§4.14.11",
        BUNDLE_IMPORTED,
    ),
    # U26's other two codes need a bad bundle: real tampered / newer-format copies of the export.
    Effect("tamper-exported-bundle", _bundle_tamper),
    Effect("bump-exported-bundle-format", _bundle_newer_format),
    Case("settings.get", {}, "§4.14.3", SETTINGS),
    Case(
        "settings.set",
        {"defaultProvider": "openai_chat", "defaultModel": "test-model"},
        "§4.14.3",
        SETTINGS,
    ),
    Case("model.list", {}, "§4.14.1", Array(MODEL)),
    Case("agent.list", {}, "§4.11", Array(AGENT_ITEM)),
    Case("agent.capabilities", {"agentKind": "native"}, "§4.11", AGENT_CAPABILITIES),
    # -- D08 (issue #124): the provider registry over the real HTTP probe ------
    # The base URL points at the fixture's loopback `/models` server, so `provider.models.probe`
    # is a genuine GET (the dedicated suite proves the failure paths).
    Case("provider.list", {}, "§4.15", PROVIDER_LIST),
    Case(
        "provider.create",
        {
            "providerId": "conformance",
            "displayName": "Conformance Gateway",
            "protocol": "openai_chat",
            "baseUrl": "$probeBaseUrl",
            "apiKey": "d08-conformance-placeholder",
        },
        "§4.15",
        PROVIDER,
    ),
    Case(
        "provider.update",
        {"providerId": "conformance", "displayName": "Conformance Gateway 2"},
        "§4.15",
        PROVIDER,
    ),
    Case(
        "provider.model.create",
        {
            "providerId": "conformance",
            "modelId": "conformance-model",
            "displayName": "Conformance Model",
            "contextWindow": 128_000,
            "maxOutputTokens": 8_192,
            "inputTypes": ["text"],
            "reasoning": [
                {"level": "off", "apiValue": "none"},
                {"level": "low", "apiValue": "low"},
            ],
        },
        "§4.15",
        PROVIDER_MODEL,
    ),
    Case(
        "provider.model.update",
        {"providerId": "conformance", "modelId": "conformance-model", "maxOutputTokens": 4096},
        "§4.15",
        PROVIDER_MODEL,
    ),
    Case("provider.models.probe", {"providerId": "conformance"}, "§4.15", PROBE),
    Case("provider.list", {}, "§4.15", PROVIDER_LIST),
    Case(
        "provider.model.delete",
        {"providerId": "conformance", "modelId": "conformance-model"},
        "§4.15",
        Payload(("removed", "providerId", "modelId"), exact=True),
    ),
    Case(
        "provider.delete",
        {"providerId": "conformance"},
        "§4.15",
        Payload(
            ("removed", "providerId", "modelsRemoved", "vaultCleared", "defaultCleared"),
            exact=True,
        ),
    ),
    # -- workstreams (V03) + the M4 lifecycle the submission path needs ------
    # The workstream is the branch's owner, so it comes first: V07 made `worktree.acquire` route
    # through V02's provider on that branch (D04b D6 amended), which is what makes the nine
    # submission-path methods below reachable at all (D06 §6 F2).
    Case(
        "workstream.allocate",
        {"repoId": "$repoId", "botId": "$workerBotId"},
        "§4.14.3",
        WORKSTREAM_ALLOCATED,
        save=(Capture("workstreamId", "workstreamId"),),
    ),
    Case(
        "worktree.acquire",
        {"repoId": "$repoId", "botId": "$workerBotId"},
        "§4.9 / §2.8 / §4.14.3",
        WORKTREE_ACQUIRED,
        save=(Capture("checkoutPath", "path"), Capture("worktreeId", "worktreeId")),
    ),
    # ---- V09 (issue #127): one more checkout, one moving workspace. ----
    # `worktree.create` reuses the branch's checkout (the workstream is already on that branch), so
    # it answers `created:false` here; the second-checkout path is exercised in
    # `tests/test_v09_workspace.py` with two live workstreams. This row only pins the payload.
    Case(
        "worktree.create",
        {"repoId": "$repoId", "botId": "$workerBotId"},
        "§4.16 / §2.8",
        WORKTREE_CREATED,
    ),
    Case("workspace.get", {"botId": "$workerBotId"}, "§4.16", WORKSPACE_CURRENT),
    Case("workspace.list", {"botId": "$workerBotId"}, "§4.16", Array(WORKSPACE_ENTRY)),
    # The acquire above already moved the pointer here (D8: acquire = create + use), so this is the
    # idempotent case (B3): `moved:false`, no checkpoint, no move row, no event.
    Case(
        "workspace.use",
        {"botId": "$workerBotId", "worktreeId": "$worktreeId"},
        "§4.16",
        WORKSPACE_MOVED,
    ),
    Case(
        "workspace.grant",
        {"botId": "$workerBotId", "repoId": "$repoId", "maxPermission": "L2"},
        "§4.16 / §2.3",
        WORKSPACE_GRANTED,
    ),
    # The M4 row exists now and is `ready` on the workstream's branch (V07); `checkouts` reports
    # the same directory from git, which is the two-question split D04b's D4 exists for.
    Case(
        "worktree.get", {"repoId": "$repoId", "botId": "$workerBotId"}, "§4.14.3", WORKTREE_DETAIL
    ),
    Case("worktree.list", {"repoId": "$repoId"}, "§2.8", Array(WORKTREE_ITEM)),
    Case(
        "worktree.reset",
        {"repoId": "$repoId", "botId": "$workerBotId", "confirm": True},
        "§4.14.3",
        WORKTREE_RESET,
    ),
    # The three doc-19 codes, each from a real flow: a dirty reset without `confirm` is
    # WORKTREE_DIRTY (bytes kept), and the same call with `confirm` checkpoints then resets.
    Effect("write-an-uncommitted-file", _write_uncommitted_file),
    # V09: a dirty acquisition is what emits `workspace.dirty` (the provider's V02 event, finally
    # with a sink). Re-acquiring here reuses the checkout and reports the truth about it.
    Case(
        "worktree.acquire",
        {"repoId": "$repoId", "botId": "$workerBotId"},
        "§4.9 / §4.14.3",
        WORKTREE_ACQUIRED,
    ),
    Refusal(
        "worktree.reset",
        {"repoId": "$repoId", "botId": "$workerBotId"},
        "WORKTREE_DIRTY",
        "§4.14.3 (doc 19 §1: discarding needs `confirm:true`)",
    ),
    Case(
        "worktree.reset",
        {"repoId": "$repoId", "botId": "$workerBotId", "confirm": True},
        "§4.14.3",
        WORKTREE_RESET,
    ),
    # A clean checkout without `confirm` is a parameter mistake, not data loss (07 §4.14.3).
    Refusal(
        "worktree.reset",
        {"repoId": "$repoId", "botId": "$workerBotId"},
        "INVALID_PARAMS",
        "§4.14.3 (clean checkout, no confirm)",
    ),
    Case(
        "worktree.acquire",
        {"repoId": "$repoId", "botId": "$workerBotId", "purpose": "fix"},
        "§4.14.3",
        WORKTREE_FIX,
    ),
    Refusal(
        "worktree.acquire",
        {"repoId": "$repoId", "botId": "$workerBotId", "purpose": "fix"},
        "WORKTREE_LIMIT",
        "§4.14.3 (doc 19 §1's cap: one fix checkout per workstream)",
    ),
    Case("workstream.get", {"workstreamId": "$workstreamId"}, "§4.14.3", WORKSTREAM),
    Case("workstream.list", {"repoId": "$repoId"}, "§4.14.3", Array(WORKSTREAM)),
    Effect("commit-on-the-workstream-branch", _commit_on_the_branch),
    # -- submissions / review / integration (V04/V05) -----------------------
    Case(
        "submission.create",
        {"workstreamId": "$workstreamId", "title": "Add the feature"},
        "§4.14.3",
        SUBMISSION_CREATED,
        save=(Capture("submissionId", "submissionId"),),
    ),
    Case("submission.list", {"repoId": "$repoId"}, "§4.14.3", SUBMISSION_LIST),
    Case("submission.get", {"submissionId": "$submissionId"}, "§4.14.3", SUBMISSION_DETAIL),
    Case("submission.diff", {"submissionId": "$submissionId"}, "§4.14.3", SUBMISSION_DIFF),
    Case("review.start", {"submissionId": "$submissionId"}, "§4.14.3", SUBMISSION),
    Case(
        "review.comment",
        {"submissionId": "$submissionId", "body": "looks good", "authorKind": "user"},
        "§4.14.3",
        COMMENT_WITH_ROUND,
    ),
    Case(
        "review.decide",
        {"submissionId": "$submissionId", "decision": "accepted", "decidedBy": "human:reviewer"},
        "§4.14.3",
        SUBMISSION_DECIDED,
    ),
    Case(
        "submission.integrate",
        {"submissionId": "$submissionId", "integratedBy": "human:maintainer"},
        "§4.14.3",
        INTEGRATION_OUTCOME,
    ),
    Case(
        "submission.integrate",
        {"submissionId": "$submissionId", "integratedBy": "human:maintainer"},
        "§4.14.3",
        INTEGRATION_OUTCOME,
        note="second click: still an ok answer, integrated:false + refusalCode INTEGRATION_BLOCKED",
    ),
    Case("worktree.release", {"repoId": "$repoId", "botId": "$workerBotId"}, "§2.8", REMOVED),
    # A workstream nobody submitted to: `abandon` is a bookkeeping transition, not a merge step.
    Case(
        "workstream.allocate",
        {"repoId": "$repoId", "botId": "$spareBotId"},
        "§4.14.3",
        WORKSTREAM_ALLOCATED,
        save=(Capture("spareWorkstreamId", "workstreamId"),),
    ),
    Case(
        "workstream.abandon",
        {"workstreamId": "$spareWorkstreamId"},
        "§4.14.3",
        WORKSTREAM_ABANDONED,
    ),
)


# ---------------------------------------------------------------------------
# Phase 2: the chat run (a real LoopRuntime, real tools, a real approval park)
# ---------------------------------------------------------------------------

#: The first send starts a run whose scripted tool call needs an approval (mode `ask`, permission
#: L1): `approval.requested` is what makes `run.approve` a real case rather than a happy-path call.
CHAT_SEND = Case(
    "thread.send",
    {"threadId": "$threadId", "body": "read the charter"},
    "§4.14.1",
    SEND_RESULT,
    save=(Capture("runId", "run.runId"),),
)
APPROVAL = Case(
    "run.approve",
    {"runId": "$runId", "approvalId": "$approvalId", "decision": "allow"},
    "§4.14.1",
    APPROVAL_DECISION,
)
RUN_STATUS = Case("run.status", {"runId": "$runId"}, "§4.14.1", RUN)
SESSION_GET = Case("session.get", {"threadId": "$threadId", "botId": "$botId"}, "§4.14.1", SESSION)
MESSAGES_AFTER_RUN = Case("thread.messages", {"threadId": "$threadId"}, "§4.14.1", THREAD_MESSAGES)
READ_AFTER_RUN = Case("thread.read", {"threadId": "$threadId"}, "§4.14.1", THREAD_READ)
EVENTS_AFTER_RUN = Case("thread.events", {"threadId": "$threadId"}, "§4.14.3", THREAD_EVENTS)

#: Second send: parked on the provider, so a second send is `RUN_BUSY` and the run can be cancelled.
SECOND_SEND = Case(
    "thread.send",
    {"threadId": "$threadId", "body": "one more"},
    "§4.14.1",
    SEND_RESULT,
    save=(Capture("secondRunId", "run.runId"),),
)
RUN_BUSY_SEND: Final[Refusal] = Refusal(
    "thread.send",
    {"threadId": "$threadId", "body": "while the last one is answering"},
    "RUN_BUSY",
    "§4.14.1 / §1.3",
)
RUN_STATUS_SECOND = Case("run.status", {"runId": "$secondRunId"}, "§4.14.1", RUN)
INTERRUPT = Case("thread.interrupt", {"threadId": "$threadId"}, "§4.14.1", INTERRUPT_RESULT)

#: Third run (a retry of the first): parked again so `run.cancel` has a live run to act on.
RETRY = Case(
    "run.retry",
    {"runId": "$runId"},
    "§4.14.1",
    RETRY_RESULT,
    save=(Capture("retryRunId", "run.runId"),),
)
CANCEL = Case("run.cancel", {"runId": "$retryRunId"}, "§4.14.1", RUN)

# U21a (§4.16): the trajectory read frames. By this point the Bot has several real runs (the first
# one done, one cancelled), so `limit: 1` genuinely produces a cursor to continue from.
TRAJECTORY_LIST = Case(
    "trajectory.list",
    {"botId": "$botId", "limit": 1},
    "§4.16",
    TRAJECTORY_PAGE,
    save=(Capture("trajectoryCursor", "nextCursor"),),
)
TRAJECTORY_LIST_PAGE = Case(
    "trajectory.list",
    {"botId": "$botId", "limit": 1, "cursor": "$trajectoryCursor"},
    "§4.16",
    TRAJECTORY_PAGE,
)
TRAJECTORY_GET = Case("trajectory.get", {"runId": "$runId"}, "§4.16", TRAJECTORY_DETAIL)
# U21b (§4.16): the same steps as bounded JSONL text. `limit: 2` keeps the answer small while
# still exercising the accounting fields; the body is checked for parseability by
# `tests/test_u21b_trajectory.py` (this suite owns the frame shape).
TRAJECTORY_EXPORT = Case(
    "trajectory.export",
    {"botId": "$botId", "limit": 2},
    "§4.16",
    TRAJECTORY_EXPORT_PAYLOAD,
)

#: V07's `WORKTREE_BUSY`, produced by a **real** lease: while the gated second run is live, it
#: leases the worker Bot's workspace (`worktree.acquire {runId}`); the two calls after it must
#: refuse — once for an acquire, once for the destructive reset — without touching a byte.
WORKTREE_LEASE = Case(
    "worktree.acquire",
    {"repoId": "$repoId", "botId": "$workerBotId", "runId": "$secondRunId"},
    "§4.14.3",
    WORKTREE_ACQUIRED,
)
WORKTREE_LEASED_DETAIL = Case(
    "worktree.get", {"repoId": "$repoId", "botId": "$workerBotId"}, "§4.14.3", WORKTREE_DETAIL
)
BUSY_ACQUIRE: Final[Refusal] = Refusal(
    "worktree.acquire",
    {"repoId": "$repoId", "botId": "$workerBotId"},
    "WORKTREE_BUSY",
    "§4.14.3 (doc 19 §1: a run holds the lease)",
)
BUSY_RESET: Final[Refusal] = Refusal(
    "worktree.reset",
    {"repoId": "$repoId", "botId": "$workerBotId", "confirm": True},
    "WORKTREE_BUSY",
    "§4.14.3 (doc 19 §1: reset needs the lease free)",
)
#: Doc 19 §1's `release`: clearing the lease keeps every byte on disk (`removed:false`).
WORKTREE_LEASE_RELEASE = Case(
    "worktree.release", {"repoId": "$repoId", "botId": "$workerBotId"}, "§2.8 / §4.14.3", REMOVED
)

RUN_CASES: Final[tuple[Case | Refusal, ...]] = (
    CHAT_SEND,
    APPROVAL,
    RUN_STATUS,
    SESSION_GET,
    MESSAGES_AFTER_RUN,
    READ_AFTER_RUN,
    EVENTS_AFTER_RUN,
    SECOND_SEND,
    RUN_BUSY_SEND,
    RUN_STATUS_SECOND,
    INTERRUPT,
    RETRY,
    CANCEL,
    TRAJECTORY_LIST,
    TRAJECTORY_LIST_PAGE,
    TRAJECTORY_GET,
    TRAJECTORY_EXPORT,
)


# ---------------------------------------------------------------------------
# Phase 3: the M3 task surface (a real worker thread holding a real workstream)
# ---------------------------------------------------------------------------

TASK_DISPATCH = Case(
    "task.dispatch",
    {"botId": "$makerBotId", "prompt": "make a change"},
    "§4.3",
    TASK_QUEUED,
    save=(Capture("taskId", "taskId"),),
)
BLOCKING_TASK = Case(
    "task.dispatch",
    {"botId": "$blockedBotId", "prompt": "hold the workstream"},
    "§4.3",
    TASK_QUEUED,
    save=(Capture("blockedTaskId", "taskId"),),
)
BUSY_DISPATCH: Final[Refusal] = Refusal(
    "task.dispatch", {"botId": "$blockedBotId", "prompt": "second one"}, "BUSY", "§4.3"
)
CONTEXT_CONFLICT_TASK = Case(
    "task.dispatch",
    {"botId": "$conflictedBotId", "prompt": "run into the charter conflict"},
    "§4.3",
    TASK_QUEUED,
    save=(Capture("conflictTaskId", "taskId"),),
)
TASK_STATUS = Case("task.status", {"taskId": "$taskId"}, "§4.3", TASK)
TASK_LATEST = Case("task.latest", {"botId": "$makerBotId"}, "§2.4", TASK)
# D07: the Actions tab's read — real runs of this repo, newest first, with the paged cursor.
TASK_LIST_BY_REPO = Case(
    "task.list",
    {"repoId": "$repoId"},
    "§4.14.4",
    TASK_LIST,
    save=(Capture("taskCursor", "nextCursor"),),
)
TASK_LIST_BY_BOT = Case(
    "task.list", {"botId": "$makerBotId", "state": "succeeded"}, "§4.14.4", TASK_LIST
)
#: `task.cancel` needs a *live* task: cancelling a terminal one is INVALID_PARAMS by contract
#: (§4.3), and that is the refusal below. The valid case runs against the parked worker.
TASK_CANCEL = Case("task.cancel", {"taskId": "$blockedTaskId"}, "§4.3", TASK)
AUDIT = Case("audit.list", {"botId": "$makerBotId"}, "§2.6", Array(AUDIT_ROW))
# D07 D5: the repo-scoped read the Security tab uses (one call, not the page's `bot.list` join),
# and the paged continuation with an `afterSeq` cursor taken from the row that just arrived.
AUDIT_BY_REPO = Case(
    "audit.list",
    {"repoId": "$repoId", "limit": 2},
    "§2.6 / §4.14.4",
    Array(AUDIT_ROW),
    save=(Capture("auditSeq", "0.seq"),),
)
AUDIT_AFTER_SEQ = Case(
    "audit.list",
    {"repoId": "$repoId", "afterSeq": "$auditSeq", "limit": 1},
    "§2.6 / §4.14.4",
    Array(AUDIT_ROW),
)
CONFLICT_STATUS = Case("task.status", {"taskId": "$conflictTaskId"}, "§4.3", TASK)
TERMINAL_CANCEL: Final[Refusal] = Refusal(
    "task.cancel", {"taskId": "$taskId"}, "INVALID_PARAMS", "§4.3 (terminal task)"
)

TASK_CASES: Final[tuple[Case | Refusal, ...]] = (
    TASK_DISPATCH,
    TASK_STATUS,
    TASK_LATEST,
    TERMINAL_CANCEL,
    AUDIT,
    AUDIT_BY_REPO,
    AUDIT_AFTER_SEQ,
    TASK_LIST_BY_REPO,
    TASK_LIST_BY_BOT,
    BLOCKING_TASK,
    BUSY_DISPATCH,
    TASK_CANCEL,
    CONTEXT_CONFLICT_TASK,
    CONFLICT_STATUS,
)


# ---------------------------------------------------------------------------
# Phase 4: candidates (rows from a real orchestrator run) and the remote surface
# ---------------------------------------------------------------------------

AFTER_RUN: Final[tuple[Case | Effect | Refusal, ...]] = (
    Case(
        "candidate.list",
        {"repoId": "$repoId"},
        "§4.12",
        Array(CANDIDATE),
        save=(
            Capture("candidateId", "0.candidateId"),
            Capture("secondCandidateId", "1.candidateId"),
        ),
    ),
    Case("candidate.approve", {"candidateId": "$candidateId"}, "§4.13", CANDIDATE),
    Case(
        "candidate.reject",
        {"candidateId": "$secondCandidateId", "reason": "not needed"},
        "§4.13",
        CANDIDATE,
    ),
    Case("remote.pr.list", {"repoId": "$remoteRepoId"}, "§4.14.1", PR_LIST),
    Case("remote.pr.get", {"repoId": "$remoteRepoId", "number": 1}, "§4.14.1", PR),
    Case(
        "remote.pr.create",
        {"repoId": "$remoteRepoId", "head": "test", "base": "main", "title": "Add x"},
        "§4.14.1",
        PR,
    ),
    Case(
        "remote.comment.post",
        {"repoId": "$remoteRepoId", "number": 1, "body": "a real comment"},
        "§4.14.1",
        REMOTE_COMMENT,
    ),
    # U31: the real review write over the loopback server; the body is echoed unchanged (G08 D6).
    Case(
        "repo.review.submit",
        {"repoId": "$remoteRepoId", "number": 1, "event": "approve", "body": "ship it"},
        "§4.14.5",
        REVIEW_SUBMITTED,
    ),
    Case("remote.account.disconnect", {}, "§4.14.1", REMOTE_DISCONNECT),
    Refusal(
        "remote.pr.list",
        {"repoId": "$remoteRepoId"},
        "REMOTE_AUTH",
        "§4.14.1 caps: the account was disconnected, so a remote read has no credential",
    ),
    # -- the deletes are cases too: their payloads are documented ------------
    Case("folder.delete", {"folderId": "$folderId"}, "§4.14.1", FOLDER_DELETED),
    Case("group.delete", {"groupId": "$groupId"}, "§4.14.1", GROUP_DELETED),
    Case("bot.delete", {"botId": "$botId"}, "§4.14.1", DELETED_BOT),
    Case("repo.unbind", {"repoId": "$remoteRepoId"}, "§4.14.1", REPO_BOUND_GROUP),
)


# ---------------------------------------------------------------------------
# The refusals: documented invalid input → documented registered code
# ---------------------------------------------------------------------------

REFUSALS: Final[tuple[Refusal, ...]] = (
    # -- §4.14.3's own error table ------------------------------------------
    Refusal(
        "thread.events", {"afterSeq": -1, "threadId": "$threadId"}, "INVALID_PARAMS", "§4.14.3"
    ),
    Refusal("thread.events", {"threadId": "$threadId", "limit": 101}, "INVALID_PARAMS", "§4.14.3"),
    Refusal("thread.events", {"threadId": "$threadId", "limit": 0}, "INVALID_PARAMS", "§4.14.3"),
    Refusal("thread.events", {}, "INVALID_PARAMS", "§4.14.3"),
    Refusal("worktree.get", {"botId": "$workerBotId"}, "INVALID_PARAMS", "§4.14.3"),
    Refusal(
        "worktree.get",
        {"repoId": "$unknownRepoId", "botId": "$workerBotId"},
        "REPO_NOT_BOUND",
        "§4.14.3",
    ),
    Refusal("worktree.get", {"repoId": "$repoId"}, "INVALID_PARAMS", "§4.14.3"),
    Refusal(
        "worktree.get", {"repoId": "$repoId", "botId": "$unknownBotId"}, "INVALID_PARAMS", "§4.14.3"
    ),
    Refusal(
        "worktree.reset",
        {"repoId": "$repoId", "botId": "$workerBotId", "confirm": "yes"},
        "INVALID_PARAMS",
        "§4.14.3",
    ),
    Refusal(
        "worktree.acquire",
        {"repoId": "$repoId", "botId": "$workerBotId", "purpose": "bogus"},
        "INVALID_PARAMS",
        "§4.14.3",
    ),
    # No active workstream → a fix checkout has no branch or base to stand on. The Bot here must be
    # one that never worked: since V07 (D5) a dispatched task allocates the workstream, so the
    # maker/blocked Bots *do* have one by the time this list runs.
    Refusal(
        "worktree.acquire",
        {"repoId": "$repoId", "botId": "$botId", "purpose": "fix"},
        "INVALID_PARAMS",
        "§4.14.3",
    ),
    Refusal(
        "workstream.list",
        {"repoId": "$repoId", "botId": "$workerBotId"},
        "INVALID_PARAMS",
        "§4.14.3",
    ),
    Refusal("workstream.list", {}, "INVALID_PARAMS", "§4.14.3"),
    Refusal(
        "workstream.abandon",
        {"workstreamId": "$workstreamId"},
        "WORKTREE_CONFLICT",
        "§4.14.3 (V03's state machine forwarded: the workstream is merged, not active)",
    ),
    Refusal(
        "workstream.get", {"workstreamId": "$unknownWorkstreamId"}, "INVALID_PARAMS", "§4.14.3"
    ),
    Refusal(
        "submission.list", {"repoId": "$repoId", "state": "banana"}, "INVALID_PARAMS", "§4.14.3"
    ),
    Refusal(
        "submission.get", {"submissionId": "$unknownSubmissionId"}, "INVALID_PARAMS", "§4.14.3"
    ),
    Refusal(
        "submission.diff",
        {"submissionId": "$submissionId", "maxBytes": 0},
        "INVALID_PARAMS",
        "§4.14.3",
    ),
    Refusal(
        "review.decide",
        {"submissionId": "$submissionId", "decision": "banana", "decidedBy": "human:x"},
        "INVALID_PARAMS",
        "§4.14.3",
    ),
    Refusal(
        "review.decide",
        {"submissionId": "$submissionId", "decision": "accepted", "decidedBy": "  "},
        "INVALID_PARAMS",
        "§4.14.3",
    ),
    Refusal(
        "review.comment",
        {"submissionId": "$submissionId", "body": "x", "authorKind": "human", "line": 0},
        "INVALID_PARAMS",
        "§4.14.3",
    ),
    Refusal("submission.integrate", {"submissionId": "$submissionId"}, "INVALID_PARAMS", "§4.14.3"),
    # -- §4.14.1's method rules ---------------------------------------------
    Refusal("thread.messages", {"threadId": "$unknownThreadId"}, "INVALID_PARAMS", "§4.14.1"),
    Refusal(
        "thread.send",
        {"threadId": "$threadId", "body": "$oversizeBody"},
        "INVALID_PARAMS",
        "§4.14.1 cap: body ≤ 200 000 chars",
    ),
    Refusal(
        "thread.send",
        {"threadId": "$threadId", "body": "hi", "mentions": "$tooManyMentions"},
        "INVALID_PARAMS",
        "§4.14.1 cap: mentions ≤ 10",
    ),
    Refusal("bot.get", {"botId": "$unknownBotId"}, "INVALID_PARAMS", "§4.14.1"),
    Refusal("bot.create", {"name": "builder"}, "ALREADY_EXISTS", "§1.3"),
    # U22: the import refusals. `plainDirPath` is a real directory with no charter/AGENTS; the
    # unknown path does not exist. Both are INVALID_PARAMS (07 has no NOT_FOUND code).
    Refusal("bot.import", {"path": "$plainDirPath"}, "INVALID_PARAMS", "§4.14.1"),
    Refusal("bot.import.inspect", {"path": "$unknownImportPath"}, "INVALID_PARAMS", "§4.14.1"),
    Refusal("bot.create", {"name": "l3bot", "permission": "L3"}, "NOT_SUPPORTED", "§4.10 / §1.3"),
    Refusal("bot.create", {"name": "l4bot", "permission": "L4"}, "NOT_SUPPORTED", "§4.10 / §1.3"),
    Refusal(
        "folder.rename", {"folderId": "$unknownFolderId", "name": "x"}, "INVALID_PARAMS", "§4.14.1"
    ),
    Refusal("group.get", {"groupId": "$unknownGroupId"}, "INVALID_PARAMS", "§4.14.1"),
    Refusal("settings.set", {"unknownKey": 1}, "INVALID_PARAMS", "§4.14.3"),
    Refusal("settings.set", {"theme": "purple"}, "INVALID_PARAMS", "§4.14.3"),
    # U27 §4.14.10: the two new keys are validated on the write path, never clamped.
    Refusal("settings.set", {"checkoutLimit": 65}, "INVALID_PARAMS", "§4.14.10"),
    Refusal(
        "settings.set",
        {"localIdentity": {"name": "", "color": "#3ec5a8"}},
        "INVALID_PARAMS",
        "§4.14.10",
    ),
    # U29 §4.14.12: `chatPreferences` is one four-key object; an old two/three-key object is refused.
    Refusal(
        "settings.set",
        {"chatPreferences": {"enterToSend": True, "showToolActivity": True, "streamReplies": True}},
        "INVALID_PARAMS",
        "§4.14.12",
    ),
    # D08 §4.15: the provider refusals. `PROVIDER_AUTH` is produced here for real (the fixture's
    # 401 endpoint), so the registered-code coverage check does not need an exemption for it.
    Refusal(
        "provider.create",
        {
            "providerId": "BadId",
            "displayName": "Bad",
            "protocol": "openai_chat",
            "baseUrl": "https://example.invalid/v1",
            "apiKey": "placeholder",
        },
        "INVALID_PARAMS",
        "§4.15",
    ),
    Refusal(
        "provider.create",
        {
            "providerId": "unsupported",
            "displayName": "Unsupported",
            "protocol": "anthropic_messages",
            "baseUrl": "https://example.invalid/v1",
            "apiKey": "placeholder",
        },
        "NOT_SUPPORTED",
        "§4.15",
    ),
    Refusal(
        "provider.model.create",
        {"providerId": "nope", "modelId": "m1", "displayName": "M1"},
        "INVALID_PARAMS",
        "§4.15",
    ),
    Refusal("provider.models.probe", {"providerId": "nope"}, "INVALID_PARAMS", "§4.15"),
    Refusal(
        "provider.models.probe",
        {"baseUrl": "$unauthorizedProbeBaseUrl", "apiKey": "placeholder"},
        "PROVIDER_AUTH",
        "§4.15",
    ),
    Refusal("run.status", {"runId": "$unknownRunId"}, "INVALID_PARAMS", "§4.14.1"),
    # U21a §4.16: unknown ids are `INVALID_PARAMS`, and a cursor from another Bot is not a page.
    Refusal("trajectory.get", {"runId": "$unknownRunId"}, "INVALID_PARAMS", "§4.16"),
    Refusal("trajectory.list", {"botId": "$unknownBotId"}, "INVALID_PARAMS", "§4.16"),
    Refusal(
        "trajectory.list",
        {"botId": "$botId", "cursor": "not-a-cursor"},
        "INVALID_PARAMS",
        "§4.16（cursor 不是本帧产出的）",
    ),
    Refusal(
        "run.approve",
        {"runId": "$runId", "approvalId": "$unknownApprovalId", "decision": "allow"},
        "INVALID_PARAMS",
        "§4.14.1",
    ),
    Refusal(
        "run.approve",
        {"runId": "$runId", "approvalId": "$approvalId", "decision": "maybe"},
        "INVALID_PARAMS",
        "§4.14.1",
    ),
    Refusal("repo.get", {"repoId": "$unknownRepoId"}, "REPO_NOT_BOUND", "§4.14.1"),
    # C11 / D06 F5: same rule for the unbind frame (the service keeps V01 D6's idempotent
    # `removed=false`; the frame does not call an unknown repo "nothing to remove").
    Refusal("repo.unbind", {"repoId": "$unknownRepoId"}, "REPO_NOT_BOUND", "§1.2 / §4.14.1"),
    Refusal("repo.tree", {"repoId": "$unknownRepoId"}, "REPO_NOT_BOUND", "§4.14.1"),
    Refusal("repo.readme", {"repoId": "$unknownRepoId"}, "REPO_NOT_BOUND", "§4.14.1"),
    Refusal("repo.commits", {"repoId": "$unknownRepoId"}, "REPO_NOT_BOUND", "§4.14.1"),
    Refusal(
        "repo.update", {"repoId": "$repoId", "reviewPolicy": "banana"}, "INVALID_PARAMS", "§4.14.1"
    ),
    Refusal(
        "remote.pr.get", {"repoId": "$unknownRepoId", "number": 1}, "REPO_NOT_BOUND", "§4.14.1"
    ),
    Refusal("remote.pr.get", {"repoId": "$remoteRepoId", "number": 0}, "INVALID_PARAMS", "§4.14.1"),
    Refusal(
        "remote.comment.post", {"repoId": "$remoteRepoId", "number": 1}, "INVALID_PARAMS", "§4.14.1"
    ),
    Refusal("remote.account.connect", {"token": ""}, "INVALID_PARAMS", "§4.14.1"),
    Refusal(
        "remote.pr.create",
        {"repoId": "$repoId", "head": "x", "base": "main", "title": "t"},
        "PERMISSION_DENIED",
        "§4.14.1 caps: a local repository has no PR write",
    ),
    # -- U31 (§4.14.5): the review write's documented refusals -------------------
    Refusal(
        "repo.review.submit",
        {"repoId": "$repoId", "number": 1, "event": "approve"},
        "PERMISSION_DENIED",
        "§4.14.5 caps: a local repository has no remote review",
    ),
    Refusal(
        "repo.review.submit",
        {"repoId": "$repoId", "number": 1, "event": "request_changes"},
        "INVALID_PARAMS",
        "§4.14.5: request_changes needs a body",
    ),
    Refusal(
        "repo.review.submit",
        {"repoId": "$repoId", "number": 1, "event": "comment", "body": "   "},
        "INVALID_PARAMS",
        "§4.14.5 caps: a whitespace-only body is not text",
    ),
    Refusal(
        "repo.review.submit",
        {"repoId": "$repoId", "number": 0, "event": "approve"},
        "INVALID_PARAMS",
        "§4.14.5 caps: number is a positive integer",
    ),
    Refusal(
        "repo.review.submit",
        {"repoId": "$repoId", "number": 1, "event": "banana"},
        "INVALID_PARAMS",
        "§4.14.5 caps: event is a closed set",
    ),
    # -- M3 method rules (§4.1–§4.13) --------------------------------------
    Refusal("repo.bind", {"path": "relative/path"}, "BAD_CWD", "§4.1 / §1.3"),
    Refusal("repo.bind", {"path": "$plainDirPath"}, "NOT_A_REPO", "§4.1 / §1.3"),
    Refusal("repo.bind", {}, "INVALID_PARAMS", "§4.1"),
    Refusal("repo.branches", {"repoId": "$unknownRepoId"}, "REPO_NOT_BOUND", "§4.5"),
    Refusal("repo.branches", {}, "INVALID_PARAMS", "§4.5"),
    Refusal(
        "repo.diff", {"repoId": "$repoId", "base": "main", "head": "no-such-ref"}, "BAD_REF", "§4.6"
    ),
    Refusal("repo.diff", {"repoId": "$repoId", "base": "main"}, "INVALID_PARAMS", "§4.6"),
    Refusal("bot.list", {"repoId": "$unknownRepoId"}, "REPO_NOT_BOUND", "§4.7"),
    Refusal("memory.charter.get", {"botId": "$unknownBotId"}, "INVALID_PARAMS", "§4.8"),
    Refusal("memory.context.preview", {"botId": "$unknownBotId"}, "INVALID_PARAMS", "§2.6"),
    Refusal(
        "worktree.acquire",
        {"repoId": "$repoId", "botId": "$workerBotId", "baseRef": "-x"},
        "INVALID_PARAMS",
        "§4.9 / S5 D3.1 ref shape",
    ),
    Refusal(
        "worktree.acquire",
        {"repoId": "$repoId", "botId": "$workerBotId", "baseRef": "no-such-branch"},
        "BAD_BASE_REF",
        "§4.9 / §1.3",
    ),
    Refusal(
        "worktree.release",
        {"repoId": "$repoId", "botId": "$unknownBotId"},
        "INVALID_PARAMS",
        "§4.9",
    ),
    Refusal(
        "agent.capabilities", {"agentKind": "native", "target": "/tmp/x"}, "NOT_SUPPORTED", "§4.11"
    ),
    Refusal("agent.capabilities", {"agentKind": "no-such-channel"}, "INVALID_PARAMS", "§4.11"),
    Refusal("task.dispatch", {"botId": "$unknownBotId", "prompt": "x"}, "INVALID_PARAMS", "§4.3"),
    Refusal("task.dispatch", {"botId": "$makerBotId", "prompt": ""}, "INVALID_PARAMS", "§4.3"),
    Refusal("task.status", {"taskId": "$unknownTaskId"}, "INVALID_PARAMS", "§4.3"),
    Refusal("candidate.list", {}, "INVALID_PARAMS", "§4.12"),
    Refusal("candidate.list", {"repoId": "$unknownRepoId"}, "REPO_NOT_BOUND", "§4.12"),
    Refusal("candidate.approve", {"candidateId": "$unknownCandidateId"}, "INVALID_PARAMS", "§4.13"),
    Refusal("candidate.reject", {"candidateId": "$unknownCandidateId"}, "INVALID_PARAMS", "§4.13"),
    Refusal("thread.create", {"kind": "banana", "botId": "$botId"}, "INVALID_PARAMS", "§4.14.1"),
    Refusal("thread.get", {"threadId": "$unknownThreadId"}, "INVALID_PARAMS", "§4.14.1"),
    # C11 / D06 F5: 07 §1.2's unknown-id rule. A named id nobody created answers the module's
    # registered not-found code, not `ok` + null/false. A **known** thread without a session row
    # still answers `null` (`SESSION_GET` above) — that is a state, not an unknown id.
    Refusal("session.get", {"threadId": "$unknownThreadId"}, "INVALID_PARAMS", "§1.2 / §4.14.1"),
    # -- D07 §4.14.4: the read frames' own rules ---------------------------
    Refusal("repo.file", {"repoId": "$repoId"}, "INVALID_PARAMS", "§4.14.4（缺 path）"),
    Refusal(
        "repo.file",
        {"repoId": "$repoId", "path": "src/../../etc/passwd"},
        "INVALID_PARAMS",
        "§4.14.4（路径必须是仓库相对、不含 `..`）",
    ),
    Refusal(
        "repo.file",
        {"repoId": "$repoId", "path": "no-such-file.txt"},
        "INVALID_PARAMS",
        "§4.14.4（该 ref 上不存在这个路径）",
    ),
    Refusal(
        "repo.file",
        {"repoId": "$repoId", "path": "README.md", "ref": "no-such-ref"},
        "BAD_REF",
        "§4.14.4 / §1.3",
    ),
    Refusal(
        "repo.file", {"repoId": "$unknownRepoId", "path": "README.md"}, "REPO_NOT_BOUND", "§4.14.4"
    ),
    Refusal("repo.stats", {"repoId": "$unknownRepoId"}, "REPO_NOT_BOUND", "§4.14.4"),
    Refusal("repo.stats", {"repoId": "$repoId", "ref": "no-such-ref"}, "BAD_REF", "§4.14.4"),
    # A GitHub binding's numbers are a different question (D2): refuse rather than answer with the
    # checkout's git.
    Refusal(
        "repo.stats", {"repoId": "$statsRemoteRepoId"}, "NOT_SUPPORTED", "§4.14.4（只读本地 git）"
    ),
    Refusal(
        "remote.issue.list",
        {"repoId": "$remoteRepoId", "state": "banana"},
        "INVALID_PARAMS",
        "§4.14.4（state 闭集 open/closed）",
    ),
    Refusal("remote.issue.list", {"repoId": "$unknownRepoId"}, "REPO_NOT_BOUND", "§4.14.4"),
    Refusal("task.list", {}, "INVALID_PARAMS", "§4.14.4（repoId/botId 恰好一个）"),
    Refusal(
        "task.list",
        {"repoId": "$repoId", "botId": "$makerBotId"},
        "INVALID_PARAMS",
        "§4.14.4（两个作用域都给）",
    ),
    Refusal("task.list", {"repoId": "$repoId", "state": "banana"}, "INVALID_PARAMS", "§4.14.4"),
    Refusal("task.list", {"repoId": "$repoId", "limit": 101}, "INVALID_PARAMS", "§4.14.4"),
    Refusal("task.list", {"repoId": "$repoId", "limit": 0}, "INVALID_PARAMS", "§4.14.4"),
    Refusal("task.list", {"botId": "$unknownBotId"}, "INVALID_PARAMS", "§4.14.4"),
    Refusal("task.list", {"repoId": "$unknownRepoId"}, "REPO_NOT_BOUND", "§4.14.4"),
    Refusal("audit.list", {"repoId": "$unknownRepoId"}, "REPO_NOT_BOUND", "§4.14.4"),
    Refusal("audit.list", {"afterSeq": -1}, "INVALID_PARAMS", "§4.14.4"),
    Refusal("audit.list", {"afterSeq": True}, "INVALID_PARAMS", "§4.14.4"),
    Refusal("audit.list", {"limit": 101}, "INVALID_PARAMS", "§4.14.4"),
    Refusal("audit.list", {"botId": 7}, "INVALID_PARAMS", "§4.14.4"),
    # -- documented but not implemented: an honest UNKNOWN_METHOD ----------
    Refusal(
        "permission.check", {"botId": "$botId", "need": "write"}, "UNKNOWN_METHOD", "§2.7 (未实现)"
    ),
    Refusal(
        "memory.charter.set",
        {"botId": "$botId", "content": "x", "expectedRev": 0},
        "UNKNOWN_METHOD",
        "§2.6 (未实现)",
    ),
    Refusal("candidate.push", {"candidateId": "$candidateId"}, "UNKNOWN_METHOD", "§2.5 (未实现)"),
    Refusal(
        "candidate.open_pr", {"candidateId": "$candidateId"}, "UNKNOWN_METHOD", "§2.5 (未实现)"
    ),
    Refusal("no.such.method", {}, "UNKNOWN_METHOD", "§1.3"),
    # -- U26 §4.14.11: the bundle's own codes
    #    (conflict / unreadable / unsafe path / missing param) --
    Refusal("bundle.import", {"path": "$bundlePath"}, "BUNDLE_CONFLICT", "§4.14.11（冲突未确认）"),
    Refusal(
        "bundle.import", {"path": "$unknownBundlePath"}, "BUNDLE_INVALID", "§4.14.11（包不存在）"
    ),
    Refusal(
        "bundle.import",
        {"path": "$corruptBundlePath", "confirm": True},
        "BUNDLE_CORRUPT",
        "§4.14.11（载荷被截断，manifest 的 size/sha256 不符）",
    ),
    Refusal(
        "bundle.import",
        {"path": "$newerBundlePath", "confirm": True},
        "BUNDLE_INCOMPATIBLE",
        "§4.14.11（format_version 比内核新）",
    ),
    Refusal("bundle.import.inspect", {"path": 7}, "INVALID_PARAMS", "§4.14.11（path 类型）"),
    Refusal(
        "bundle.export",
        {"path": "relative.postelbundle"},
        "BUNDLE_INVALID",
        "§4.14.11（必须绝对路径）",
    ),
    Refusal("bundle.export", {"path": "$bundlePath"}, "BUNDLE_CONFLICT", "§4.14.11（目标已存在）"),
)

#: A provider that raises something the runtime does not recognise: the executor fails the run with
#: `INTERNAL` (§4.3's table), which is the only public way to observe that code.
CRASH_SEND = Case(
    "thread.send",
    {"threadId": "$threadId", "body": "this run will crash"},
    "§4.14.1",
    SEND_RESULT,
    save=(Capture("crashRunId", "run.runId"),),
)
CRASH_STATUS = Case("run.status", {"runId": "$crashRunId"}, "§4.14.1", RUN)
