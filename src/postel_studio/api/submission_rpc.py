"""D04b handler group 2: `submission.*`, `review.*` and `submission.integrate` over V04 + V05.

Same layer and discipline as every other `api/*.py` handler module: `dict in → dict/list out`, no
FastAPI, no gateway/app import, errors are `frames.FrameError` with an **already registered** 07
§1.3 code. The three services own the rules; this module owns *what to call*, *what the payload is*
and *which registered code a typed refusal becomes*.

Two decisions shape it (D04b §4 D8/D9):

1. **`review.decide` goes through V04's flow service, never `ReviewStore`.** A frame that closes a
   round but leaves the submission in `in_review` would make U05's page disagree with the decision
   it just recorded (V04 Q2's exact warning). `SubmissionService.decide` closes the round **and**
   moves the submission in one transaction; its `ReviewStore`-only sibling keeps its own D04
   contract and is unreachable from here.
2. **An integration refusal is a result, not an error frame.** 07 §1.2's error envelope is
   `{code, message}` with no data slot, so an error frame would drop the `blockers`/`matchedPaths`/
   `nextStep` that make the refusal actionable (doc 19 §5). A gate refusal therefore returns
   `integrated:false` with `refusalCode:"INTEGRATION_BLOCKED"` and the data; only "the world is not
   what it must be" (unknown submission, unusable repo, git missing, unprovable rollback) raises.

The payload builders live here rather than in `protocol_payload.py` because they are **D04b's**
rows (V04/V05 value types), not D04's `protocol_store` rows: the payload file's docstring promises
it only knows the store's dataclasses, and keeping that promise is worth one more module.
"""

from __future__ import annotations

from typing import Final

from postel_studio.api import frames
from postel_studio.api.protocol_errors import guarded
from postel_studio.domain import protocol
from postel_studio.domain.integration import IntegrationRecord
from postel_studio.domain.submissions import (
    SUBMISSION_STATES,
    AutoAcceptance,
    CommentRecord,
    RoundRecord,
    SubmissionRecord,
    SubmissionStats,
)
from postel_studio.integration_service import (
    IntegrateRequest,
    IntegrationOutcome,
    IntegrationService,
    IntegrationServiceError,
)
from postel_studio.submission_service import (
    SubmissionDetail,
    SubmissionDiff,
    SubmissionService,
    SubmissionServiceError,
    SubmitRequest,
)

INVALID_PARAMS: Final = frames.INVALID_PARAMS
INTERNAL: Final = frames.INTERNAL
REPO_NOT_BOUND: Final = "REPO_NOT_BOUND"
INTEGRATION_BLOCKED: Final = "INTEGRATION_BLOCKED"
WORKTREE_CONFLICT: Final = "WORKTREE_CONFLICT"

MSG_REPO_ID_INVALID: Final = "repoId 参数缺失或不是合法 id"
MSG_SUBMISSION_ID_INVALID: Final = "submissionId 参数缺失或不是合法 id"
MSG_STATE_INVALID: Final = "state 不在文档的七个状态里"
MSG_DECISION_INVALID: Final = "decision 必须是 accepted、changes_requested 或 rejected"
MSG_DECIDED_BY_INVALID: Final = "decidedBy 不能为空"
MSG_INTEGRATED_BY_INVALID: Final = "integratedBy 不能为空"
MSG_DIFF_BYTES_INVALID: Final = "maxBytes 必须是正整数"

#: `submission.list`'s optional state filter, in doc 19 §3 order (the counts object uses the same).
STATE_FILTERS: Final[frozenset[str]] = frozenset(SUBMISSION_STATES)

#: The integration refusal code carried **inside** an ok result (D9); the blockers stay data.
REFUSAL_CODE: Final = INTEGRATION_BLOCKED


def _fail(code: str, message: str) -> frames.FrameError:
    return frames.FrameError(code, message)


@guarded
class SubmissionRpc:
    """`submission.list/get/create/diff` + `review.start/comment/decide` (D04b D8)."""

    def __init__(self, service: SubmissionService, integrations: IntegrationService) -> None:
        self._service = service
        # V05's recorded ledger, read-only here: `submission.get` answers "was this integrated,
        # when and to which sha" in the same call, so U05's checks card never needs a second frame.
        self._integrations = integrations

    # -- reads ---------------------------------------------------------------
    def list(self, params: dict[str, object]) -> dict[str, object]:
        """`submission.list {repoId, state?, limit?}` → `{submissions, counts}` (D8).

        `counts` is computed over the repo's **whole** set, before the filter, so U06-S04's four
        numbers can never disagree with the rows they summarise. An unknown `state` is
        `INVALID_PARAMS` (not an empty page: a typo must not look like "zero submissions").
        """
        repo_id = protocol.require_id(params, "repoId")
        wanted = params.get("state")
        if wanted is not None and (not isinstance(wanted, str) or wanted not in STATE_FILTERS):
            raise _fail(INVALID_PARAMS, MSG_STATE_INVALID)
        limit = protocol.page_size(params)
        try:
            records = self._service.list_for_repo(repo_id)
        except SubmissionServiceError as exc:
            raise _fail(exc.code, exc.message) from None
        counts: dict[str, int] = {state: 0 for state in SUBMISSION_STATES}
        for record in records:
            counts[record.state] = counts.get(record.state, 0) + 1
        selected = records if wanted is None else [r for r in records if r.state == wanted]
        return {
            "submissions": [submission_payload(record) for record in selected[:limit]],
            "counts": counts,
        }

    def get(self, params: dict[str, object]) -> dict[str, object]:
        """`submission.get {submissionId}`: the submission page's whole first read (U05)."""
        submission_id = protocol.require_id(params, "submissionId")
        try:
            detail = self._service.detail(submission_id)
        except SubmissionServiceError as exc:
            raise _fail(exc.code, exc.message) from None
        return submission_detail_with_integration(detail, self._integrations.get(submission_id))

    def diff(self, params: dict[str, object]) -> dict[str, object]:
        """`submission.diff {submissionId, roundNo?, maxBytes?}`: full diff or one round's delta."""
        submission_id = protocol.require_id(params, "submissionId")
        round_no = params.get("roundNo")
        if round_no is not None and (
            isinstance(round_no, bool) or not isinstance(round_no, int) or round_no < 1
        ):
            raise _fail(INVALID_PARAMS, "roundNo 必须是 >= 1 的整数")
        max_bytes = params.get("maxBytes")
        if max_bytes is not None and (
            isinstance(max_bytes, bool) or not isinstance(max_bytes, int) or max_bytes < 1
        ):
            raise _fail(INVALID_PARAMS, MSG_DIFF_BYTES_INVALID)
        try:
            result = self._service.diff(
                submission_id,
                round_no=round_no,
                **({} if max_bytes is None else {"max_bytes": max_bytes}),
            )
        except SubmissionServiceError as exc:
            raise _fail(exc.code, exc.message) from None
        return diff_payload(result)

    # -- writes --------------------------------------------------------------
    def create(self, params: dict[str, object]) -> dict[str, object]:
        """`submission.create {workstreamId, title, body?}`: squash, then open round 1 (V04)."""
        request = SubmitRequest(
            workstream_id=protocol.require_id(params, "workstreamId"),
            title=protocol.require_text(params, "title", max_chars=200),
            body=protocol.optional_text(params, "body", max_chars=10_000),
        )
        try:
            result = self._service.submit(request)
        except SubmissionServiceError as exc:
            raise _fail(exc.code, exc.message) from None
        payload = submission_payload(result.submission)
        payload["round"] = round_payload(result.round)
        payload["stat"] = stat_payload(result.stat)
        payload["squashed"] = result.squashed
        return payload

    def start(self, params: dict[str, object]) -> dict[str, object]:
        """`review.start {submissionId, reviewerBotId?}`: `open → in_review`, idempotent."""
        submission_id = protocol.require_id(params, "submissionId")
        reviewer = protocol.optional_id(params, "reviewerBotId")
        try:
            record = self._service.start_review(submission_id, reviewer_bot_id=reviewer)
        except SubmissionServiceError as exc:
            raise _fail(exc.code, exc.message) from None
        return submission_payload(record)

    def comment(self, params: dict[str, object]) -> dict[str, object]:
        """`review.comment {submissionId, body, authorKind, ...}`: V04 validates every field."""
        submission_id = protocol.require_id(params, "submissionId")
        body = params.get("body")
        author_kind = params.get("authorKind")
        severity = protocol.optional_text(params, "severity", max_chars=32)
        path = protocol.optional_text(params, "path", max_chars=4096)
        line = params.get("line")
        if line is not None and (isinstance(line, bool) or not isinstance(line, int)):
            raise _fail(INVALID_PARAMS, "line 必须是 >= 1 的整数")
        bot_id = protocol.optional_id(params, "botId")
        round_no = params.get("roundNo")
        if round_no is not None and (
            isinstance(round_no, bool) or not isinstance(round_no, int) or round_no < 1
        ):
            raise _fail(INVALID_PARAMS, "roundNo 必须是 >= 1 的整数")
        try:
            result = self._service.comment(
                submission_id,
                body,
                author_kind=author_kind,
                round_no=round_no,
                path=path,
                line=line,
                bot_id=bot_id,
                severity=severity,
            )
        except SubmissionServiceError as exc:
            raise _fail(exc.code, exc.message) from None
        payload = comment_payload(result.comment)
        payload["roundNo"] = result.round_no
        return payload

    def decide(self, params: dict[str, object]) -> dict[str, object]:
        """`review.decide {submissionId, decision, decidedBy, body?}`: V04's flow (D8).

        The service closes the open round and moves the submission in **one transaction**. A
        round-only store would leave the submission where it was, which is exactly what V04 Q2
        warns about — so this handler never touches `ReviewStore`.
        """
        submission_id = protocol.require_id(params, "submissionId")
        decision = params.get("decision")
        if not isinstance(decision, str) or not decision:
            raise _fail(INVALID_PARAMS, MSG_DECISION_INVALID)
        decided_by = params.get("decidedBy")
        if not isinstance(decided_by, str) or not decided_by.strip():
            raise _fail(INVALID_PARAMS, MSG_DECIDED_BY_INVALID)
        body = protocol.optional_text(params, "body", max_chars=10_000)
        try:
            result = self._service.decide(submission_id, decision, decided_by=decided_by, body=body)
        except SubmissionServiceError as exc:
            raise _fail(exc.code, exc.message) from None
        payload = submission_payload(result.submission)
        payload["round"] = round_payload(result.round)
        payload["decision"] = result.decision
        payload["decidedBy"] = result.decided_by
        return payload


@guarded
class IntegrationRpc:
    """`submission.integrate` over V05 (D04b D9)."""

    def __init__(self, service: IntegrationService) -> None:
        self._service = service

    def integrate(self, params: dict[str, object]) -> dict[str, object]:
        """`submission.integrate {submissionId, integratedBy, expectedMainSha?}`."""
        submission_id = protocol.require_id(params, "submissionId")
        integrated_by = params.get("integratedBy")
        if not isinstance(integrated_by, str) or not integrated_by.strip():
            raise _fail(INVALID_PARAMS, MSG_INTEGRATED_BY_INVALID)
        expected = protocol.optional_text(params, "expectedMainSha", max_chars=64)
        try:
            outcome = self._service.integrate(
                IntegrateRequest(
                    submission_id=submission_id,
                    integrated_by=integrated_by.strip(),
                    expected_main_sha=expected,
                )
            )
        except IntegrationServiceError as exc:
            raise _fail(exc.code, exc.message) from None
        return outcome_payload(outcome)


class NoMaintainerRoster:
    """The M4 production answer to V04's `ReviewerSource` seam: this repo has no maintainer Bot.

    M4 has no reviewer-assignment field (doc 19 §9's open question), so the honest answer is "none":
    the policy record reports `NO_REVIEWER` and forces `effective:"manual"` — the human integrates.
    It never guesses a reviewer from the roster (picking "the second Bot" would fabricate an
    authority nobody granted), and `auto` is therefore never reported as available while no Bot
    holds review. A later slice that adds the assignment injects the real roster into the same seam.
    """

    def reviewer_for(self, repo_id: str, worker_bot_id: str) -> tuple[str, bool] | None:
        return None


# ---------------------------------------------------------------------------
# Payloads (camelCase at the boundary; the rows stay snake_case)
# ---------------------------------------------------------------------------


def stat_payload(stats: SubmissionStats | None) -> dict[str, object] | None:
    if stats is None:
        return None
    return {
        "filesChanged": stats.files_changed,
        "insertions": stats.insertions,
        "deletions": stats.deletions,
    }


def submission_payload(record: SubmissionRecord) -> dict[str, object]:
    return {
        "submissionId": record.submission_id,
        "repoId": record.repo_id,
        "workstreamId": record.workstream_id,
        "botId": record.bot_id,
        "title": record.title,
        "body": record.body,
        "state": record.state,
        "headSha": record.head_sha,
        "baseSha": record.base_sha,
        "createdAt": record.created_at,
        "updatedAt": record.updated_at,
    }


def round_payload(record: RoundRecord) -> dict[str, object]:
    return {
        "roundId": record.round_id,
        "roundNo": record.round_no,
        "state": record.state,
        "reviewerBotId": record.reviewer_bot_id,
        "startedAt": record.started_at,
        "finishedAt": record.finished_at,
        "decision": record.decision,
        "headSha": record.head_sha,
        "baseSha": record.base_sha,
    }


def comment_payload(record: CommentRecord) -> dict[str, object]:
    return {
        "commentId": record.comment_id,
        "roundId": record.round_id,
        "path": record.path,
        "line": record.line,
        "body": record.body,
        "authorKind": record.author_kind,
        "botId": record.bot_id,
        "severity": record.severity,
        "createdAt": record.created_at,
    }


def policy_payload(policy: AutoAcceptance) -> dict[str, object]:
    """V04's review-policy verdict as data (U05's policy line + checks card)."""
    return {
        "configured": policy.configured,
        "effective": policy.effective,
        "autoAllowed": policy.auto_allowed,
        "reviewerBotId": policy.reviewer_bot_id,
        "gates": [
            {"name": gate.name, "ok": gate.ok, "detail": gate.detail} for gate in policy.gates
        ],
        "blockers": [
            {"code": blocker.code, "detail": blocker.detail} for blocker in policy.blockers
        ],
    }


def integration_payload(record: IntegrationRecord | None) -> dict[str, object] | None:
    if record is None:
        return None
    return {
        "submissionId": record.submission_id,
        "repoId": record.repo_id,
        "workstreamId": record.workstream_id,
        "integrationSha": record.integration_sha,
        "mainBefore": record.main_before,
        "mainAfter": record.main_after,
        "integratedBy": record.integrated_by,
        "createdAt": record.created_at,
    }


def detail_payload(detail: SubmissionDetail) -> dict[str, object]:
    return {
        "submission": submission_payload(detail.submission),
        "rounds": [round_payload(record) for record in detail.rounds],
        "comments": [
            {"roundNo": round_no, "comments": [comment_payload(c) for c in comments]}
            for round_no, comments in detail.comments
        ],
        "stat": stat_payload(detail.stat),
        "policy": policy_payload(detail.policy),
    }


def diff_payload(diff: SubmissionDiff) -> dict[str, object]:
    return {
        "submissionId": diff.submission_id,
        "roundNo": diff.round_no,
        "baseSha": diff.base_sha,
        "headSha": diff.head_sha,
        "stat": stat_payload(diff.stat),
        "patch": diff.patch,
        "truncated": diff.truncated,
        "available": diff.available,
        "reason": diff.reason,
    }


def outcome_payload(outcome: IntegrationOutcome) -> dict[str, object]:
    """V05's frozen outcome + the refusal code, so a refusal is readable **and** actionable."""
    return {
        "integrated": outcome.integrated,
        "submissionId": outcome.submission_id,
        "repoId": outcome.repo_id,
        "workstreamId": outcome.workstream_id,
        "integrationSha": outcome.integration_sha,
        "mainBefore": outcome.main_before,
        "mainAfter": outcome.main_after,
        "blockers": [
            {"code": blocker.code, "detail": blocker.detail} for blocker in outcome.blockers
        ],
        "matchedPaths": list(outcome.matched_paths),
        "nextStep": outcome.next_step,
        "refusalCode": outcome.refusal_code,
        "reconciled": outcome.reconciled,
        "worktreeReleased": outcome.worktree_released,
        "worktreeDirty": outcome.worktree_dirty,
        "gates": [
            {"name": gate.name, "ok": gate.ok, "detail": gate.detail} for gate in outcome.gates
        ],
    }


def submission_detail_with_integration(
    detail: SubmissionDetail, integration: IntegrationRecord | None
) -> dict[str, object]:
    """`submission.get` + the recorded integration, so U05 renders the checks card in one call."""
    payload = detail_payload(detail)
    payload["integration"] = integration_payload(integration)
    return payload


__all__ = [
    "INTEGRATION_BLOCKED",
    "REFUSAL_CODE",
    "STATE_FILTERS",
    "IntegrationRpc",
    "NoMaintainerRoster",
    "SubmissionRpc",
    "comment_payload",
    "detail_payload",
    "diff_payload",
    "integration_payload",
    "outcome_payload",
    "policy_payload",
    "round_payload",
    "stat_payload",
    "submission_detail_with_integration",
    "submission_payload",
]
