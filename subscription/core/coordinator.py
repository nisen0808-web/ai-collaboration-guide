"""Coordinate Claude and Grok jobs through caller-supplied adapters.

The SQLite ledger tracks reservations, receipts and review decisions.
Adapters handle client authentication, execution and output retention.
"""

from __future__ import annotations

import hashlib
import json
import re
import sqlite3
import sys
import threading
import time
import uuid
from concurrent.futures import Future
from contextlib import contextmanager
from pathlib import Path
from typing import Any

if __package__:
    from . import collab_perf, continuation, discussion, discussion_route, lanes, resource_roles, team_mail
    from .routing import _INDEPENDENT, file_roles, preview_plan, resource_plan
else:
    import collab_perf
    import continuation
    import discussion
    import discussion_route
    import lanes
    import resource_roles
    import team_mail
    from routing import _INDEPENDENT, file_roles, preview_plan, resource_plan

if not __package__:
    sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
if __package__ and "." in __package__:
    from .. import completion, resource_inventory
    from ..ledger_privacy import checked_database
else:
    import completion
    import resource_inventory
    from ledger_privacy import checked_database


class _Performance:
    """Fixed-size per-process totals. No request data or per-user history."""
    def __init__(self):
        self.lock = threading.Lock()
        self.groups = {}
        self.adapters = {}
        self.collected = self.stopped = self.wait_ns = self.timeouts = 0

    def observe(self, name, start, result):
        if name in ("collab_submit", "collab_submit_pair", "collab_develop", "collab_assign"):
            group = "dispatch"
        elif name in ("collab_review_and_finish", "collab_review", "collab_finish"):
            group = "review"
        elif name in ("collab_mailbox", "collab_chain", "collab_discuss", "collab_resume"):
            group = "relay"
        elif name in ("collab_wait", "collab_check", "collab_result", "collab_snapshot"):
            group = "receive"
        else:
            return
        elapsed = max(0, time.monotonic_ns() - start)
        ok = isinstance(result, dict) and not result.get("error") and result.get("ok") is not False
        with self.lock:
            row = self.groups.setdefault(group, [0, 0, 0, 0])
            row[0] += 1
            row[1] += elapsed
            row[2] = max(row[2], elapsed)
            row[3] += int(not ok)
            if isinstance(result, dict):
                self.collected += int(bool(result.get("early_results")))
                self.stopped += int(result.get("stop_reason") in ("identical_arguments", "reviewed_equivalence"))
                self.timeouts += int(result.get("timed_out") is True or
                                     result.get("collection") == "timed_out")

    def send(self, provider, task, operation):
        """Count only adapter attempts. No prompt, IDs or result data retained."""
        started = time.monotonic_ns()
        try:
            return operation()
        finally:
            elapsed = max(0, time.monotonic_ns() - started)
            if provider in ("claude", "grok") and isinstance(task, str):
                size = len(str.encode(task, "utf-8", "replace"))
                with self.lock:
                    row = self.adapters.setdefault(provider, [0, 0, 0])
                    row[0] += 1
                    row[1] += elapsed
                    row[2] += size

    def waited(self, start):
        with self.lock:
            self.wait_ns += max(0, time.monotonic_ns() - start)

    def snapshot(self):
        with self.lock:
            return {"scope": "process", "provider_tokens": None,
                    "adapter_calls": {p: {"attempts": n, "mean_submit_ms": round(ns / n / 1e6, 3),
                                          "task_bytes": size}
                                      for p, (n, ns, size) in self.adapters.items()},
                    "calls_with_inline_results": self.collected, "early_stops": self.stopped,
                    "wait_timeouts": self.timeouts, "inline_wait_ms": round(self.wait_ns / 1e6, 3),
                    "groups": {key: {"calls": n, "errors": errors, "total_ms": round(total / 1e6, 3),
                                     "max_ms": round(peak / 1e6, 3), "mean_ms": round(total / n / 1e6, 3)}
                               for key, (n, total, peak, errors) in self.groups.items()}}


_PERF = _Performance()


class InputError(ValueError):
    def __init__(self, message: str, *, code: str = "invalid_arguments"):
        super().__init__(message)
        # The transport maps only known codes to public, fixed messages.
        self.code = code


# Shared limit for newly submitted Claude and Grok tasks. Existing requests
# created under the former character-based limit remain replayable.
MAX_TASK_UTF8_BYTES = 100_000
MAX_REQUEST_KEY_CHARS = 200
_TOKEN_IN_MODEL = re.compile(
    r"(?:sk-(?:ant|proj)-[A-Za-z0-9_-]{10,}|xai-[A-Za-z0-9_-]{10,}|gh[pousr]_[A-Za-z0-9]{15,}|github_pat_[A-Za-z0-9_]{10,})",
    re.I,
)
PAIR_PROVIDERS = ("claude", "grok")
# Coordinator-only reason. A contradictory receipt is not a lost receipt:
# neither a later lookup nor a legacy poll can prove which job was submitted.
_RECEIPT_CONFLICT = "receipt_conflict"
REVIEWABLE = frozenset({"succeeded", "failed", "cancelled", "timed_out", "blocked",
                        "incomplete", "refused", "not_submitted", "rate_limited"})


# Adapter diagnostics are selected from fixed public machine-readable codes.
# Never forward arbitrary CLI stderr or exception strings, which may contain
# user data, filesystem paths, credentials, or authentication information.
SUBMIT_REASONS = frozenset({
    "adapter_unavailable", "adapter_error", "login_required", "billing_unverified",
    "provider_unavailable", "status_unavailable",
    "provider_busy", "invalid_task", "invalid_task_id", "cli_or_profile_unavailable",
    "task_id_conflict", "worker_unavailable", "already_submitted",
    "state_unavailable", "state_write_failed", "dispatch_interrupted", "session_evidence_unavailable",
    "session_evidence_model_invalid", "worker_start_unconfirmed", "rate_limited", "quota_exceeded",
})
POLL_ERRORS = frozenset({
    "login_required", "provider_busy", "provider_error", "adapter_error", "timed_out",
    "cancelled", "process_exit_unconfirmed", "invalid_model", "result_unavailable",
    "subscription_unavailable", "unknown_job", "subscription_login_unavailable",
    "claude_version_unavailable", "claude_version_too_old", "claude_print_mode_unverified",
    "preflight_error", "provider_process_failed", "invalid_provider_response",
    "provider_reported_error", "provider_permission_error", "provider_slow", "provider_result_unavailable",
    "inspection_unavailable", "unexpected_or_unknown_extensions", "process_still_running",
    "cli_failed", "empty_result", "execution_unverified", "job_state_unavailable",
    "worker_error", "worker_unavailable", "worker_setup_failed", "input_too_large",
    "session_evidence_unavailable",
    "worker_identity_unconfirmed", "worker_start_unconfirmed",
    "worker_request_invalid", "dispatch_interrupted", "state_write_failed",
    "operator_released", "rate_limited", "quota_exceeded",
})
# Errors that say a local client exit was NOT observed. The ledgers keep their
# own copies because each must run standalone; test_shared_constants.py fails
# when any copy drifts from this one.
EXIT_UNCONFIRMED = frozenset({
    "process_exit_unconfirmed", "process_still_running",
    "worker_identity_unconfirmed", "operator_released",
})
# Startup diagnostics supplied by the trusted entry point, never by a provider.
SETUP_ISSUES = frozenset({
    "cli_not_found", "invalid_configuration", "local_state_unavailable",
    "session_evidence_model_invalid", "unsafe_ledger_permissions",
})
INSPECTION_REASONS = frozenset({
    "inspection_format_unknown", "extensions_present_or_unknown",
    "skills_present_or_unknown", "agents_present_or_unknown",
    "subagents_disable_unverified", "agent_state_conflict_or_unknown",
    "metadata_format_unknown", "unknown_nonempty_container",
})


def validate_request_key(key: object) -> None:
    if not isinstance(key, str) or not key.strip():
        raise InputError("invalid request_key")
    if len(key) > MAX_REQUEST_KEY_CHARS:
        raise InputError("request_key too long", code="request_key_too_long")
    try:
        key.encode("utf-8")
    except UnicodeError:
        raise InputError("invalid request_key") from None


def task_size(task: object, *, allow_historical: bool = False) -> int:
    if not isinstance(task, str) or not task.strip():
        raise InputError("invalid task")
    if len(task) > MAX_TASK_UTF8_BYTES:
        raise InputError("task exceeds character limit", code="input_too_large")
    try:
        size = len(task.encode("utf-8"))
    except UnicodeError:
        raise InputError("invalid task") from None
    if not allow_historical and size > MAX_TASK_UTF8_BYTES:
        raise InputError("task exceeds UTF-8 byte limit", code="input_too_large")
    return size


def _canonical(value: dict) -> str:
    return json.dumps(value, ensure_ascii=False, sort_keys=True, separators=(",", ":"))


def plan_work(objective: str, *, resources="auto", recent_posts=False, **options) -> dict:
    """Plan locally. No ledger write, adapter probe, dispatch or echoed objective."""
    if type(recent_posts) is not bool or resources not in ("auto", "off"):
        raise InputError("invalid resource selection", code="invalid_assignment")
    try:
        if recent_posts:
            if (options.get("sequence", "auto") not in ("auto", "grok_first")
                    or options.get("tier", "auto") not in ("auto", "team")
                    or options.get("specialist", "auto") != "auto"):
                raise ValueError("post reading needs a sequential team")
            options["sequence"] = "grok_first"
        explicit = options.get("tier") == "discussion"
        request = explicit or (not recent_posts and options.get("tier", "auto") == "auto"
                               and options.get("specialist", "auto") == "auto"
                               and options.get("sequence", "auto") in ("auto", "parallel")
                               and discussion_route.wants_discussion(objective))
        if request:
            route, pending, matched = preview_plan(objective, **{**options, "tier": "team"})
            reason = discussion_route.ineligible_reason(objective)
            if reason or pending or route["sequence"] != "parallel":
                if explicit:
                    raise InputError("ineligible discussion", code=reason or "ordered_work")
                request = False
        if not request:
            route, pending, matched = preview_plan(objective, **options)
    except InputError:
        raise
    except ValueError:
        raise InputError("invalid plan", code="invalid_assignment") from None
    roles = route.pop("roles")
    scope = {"direct": "none", "single": next(iter(route["providers"]), "none")}
    if not matched and route["tier"] == "direct" and options.get("tier", "auto") == "auto":
        roles["codex"] = ("No rule matched. Assess the task, permissions and dependencies locally. "
                          "If collaboration is needed, request a new plan with explicit choices before dispatch.")
    plan = {"assignment": route, "roles": roles, "rule_matched": matched,
            "scope": scope.get(route["sequence"], "team"), "dispatched": False}
    if request:
        plan.update(tier=4, discussion=discussion.preview(),
                    rule_matched=matched or discussion_route.wants_discussion(objective))
    if recent_posts:
        if __package__:
            from .recent_posts import LIMIT, TARGET
        else:
            from recent_posts import LIMIT, TARGET
        plan["recent_posts"] = {
            "target": TARGET, "page_limit": LIMIT, "source_required": True,
            "x_search_enabled": False, "reading_verified": False, "latest_verified": False,
            "instructions": ("Use an authorized source and check pages with core/recent_posts.py. "
                             "Send only approved text to Grok. Verify coverage and reading evidence. "
                             "Wait for a user topic and acceptance before any dependent draft. "
                             "On gaps, continue independent work with authorized verified facts."),
        }
    if pending:
        plan["follow_up"] = pending
    if not request:
        recipients = route["providers"]
        issue = discussion_route.preview_restriction(
            objective, recipients[0] if len(recipients) == 1 else "pair")
        if issue:
            # An objective is not kept by the service. Never hand a conflicting
            # assignment to the host, even when an explicit tier was requested.
            if options.get("tier", "auto") != "auto" or options.get("specialist", "auto") != "auto":
                raise InputError("restricted assignment", code=issue)
            return {"assignment": {"tier": "direct", "lead": "codex", "providers": [], "sequence": "direct"},
                    "roles": {"codex": "Restricted: resolve locally. Do not dispatch."},
                    "scope": "none", "rule_matched": True, "restriction": issue, "dispatched": False}
        if (not recent_posts and not pending and route["sequence"] in ("grok_first", "claude_first")
                and not _protected_chain(objective)
                and not discussion_route.restriction(objective, "chain")):
            plan["chain"] = {"tool": "collab_chain", "first_provider": recipients[0],
                             "requires_review": True, "max_provider_calls": 2}
    if resources == "auto":
        recommendation = resource_plan(objective, route["providers"], resource_inventory.inventory,
                                       resource_inventory.role_available)
        if recommendation:
            plan["resource_plan"] = recommendation
            if recommendation["roles"].keys() == roles.keys():
                route["profile"] = recommendation["category"]
    return plan


def _roles(assignment: dict) -> dict:
    """Rebuild trusted instructions from fixed choices, never from a caller's role text."""
    if isinstance(assignment, dict):
        providers = assignment.get("providers")
        if isinstance(providers, list) and len(providers) in (1, 2):
            route = plan_work("Work", tier=assignment.get("tier"), lead=assignment.get("lead"),
                              specialist=providers[0] if len(providers) == 1 else "auto",
                              sequence=assignment.get("sequence") if len(providers) == 2 else "auto")
            if "profile" in assignment:
                profile = assignment["profile"]
                if not isinstance(profile, str) or profile not in resource_roles.PROFILES:
                    raise InputError("invalid profile", code="invalid_assignment")
                route["assignment"]["profile"] = profile
            if route["assignment"] == assignment:
                return route["roles"]
    raise InputError("invalid assignment", code="invalid_assignment")


def _assigned_text(provider: str, role: str, task: str, profile=None) -> str:
    text = f"{provider.title()} role: {role}\nRespect the requested output format.\n\nTask:\n{task}"
    task_size(text)
    # Drop the optional perspective before it can crowd out approved material.
    cue = resource_roles.hint(profile, provider, task)
    return cue + text if len((cue + text).encode("utf-8")) <= MAX_TASK_UTF8_BYTES else text


def _routed_digest(digest, assignment, after_key=None, after_ref=None):
    # Preserve old receipts and bind new keys to both the assignment and any
    # approved handoff. The generated wording may change between releases.
    if assignment is None:
        return digest
    inputs = dict(digest=digest, assignment=assignment, after_key=after_key, after_ref=after_ref)
    return hashlib.sha256(_canonical(inputs).encode()).hexdigest()


def _point_digest(ticket, point):
    # A later poll replaces the ticket, even when the answer is unchanged.
    return hashlib.sha256(ticket.encode("ascii") + point.encode("utf-8")).hexdigest()


def _fingerprint(data):
    return hashlib.sha256(_canonical(data).encode("utf-8")).hexdigest()


def _protected_chain(text):
    text = discussion_route.detection_text(text)
    return (discussion_route.writing_request(text)
            or bool(re.search(r"原文阅读|阅读原文|先读后写|\boriginal_reading\b", text, re.I)))


def _recipient(text, recipient):
    issue = discussion_route.restriction(text, recipient)
    if issue:
        raise InputError("recipient restriction", code=issue)


def _bundle(ticket, point, evidence):
    return _fingerprint([ticket, point, evidence])


def _compatible_success_exit(response):
    # Claude's durable reader can omit this field. An explicit bool is not an exit code.
    code = response.get("exit_code", 0)
    return type(code) is int and code == 0


def _handoff_issue(response):
    # Evidence is optional in public deployments. Never promote an explicit
    # mismatch or forward a point while client evidence is still pending.
    if (not _compatible_success_exit(response) or response.get("content_status") is not None
            or response.get("output_kind", "final") != "final"):
        return "evidence_mismatch"
    quality = response.get("quality_verification", {})
    fields = ("client_model_matches_requested", "client_effort_matches_requested")
    if (not isinstance(quality, dict)
            or ("client_evidence_status" in quality and quality["client_evidence_status"] not in
                ("pending", "matched", "unavailable", "disabled"))
            or any(quality.get(k) is not None and quality[k] is not True
                   for k in (*fields, "model_usage_matches_requested"))
            or (quality.get("client_evidence_status") == "matched" and
                not all(quality.get(k) is True for k in fields))):
        return "evidence_mismatch"
    if quality.get("client_evidence_status") == "pending":
        return "evidence_pending"


def _opening_point(ticket, response):
    if _handoff_issue(response):
        return None
    try:
        return _point_digest(ticket, discussion.point(response["output"]))
    except discussion.Invalid:
        return None  # The answer itself is still available for local review.


def _proved_prelaunch_abort(provider, adapter, task_id, job_id, reason) -> bool:
    """Use only an exact built-in adapter and the original, unclaimed reservation."""
    try:
        if provider == "grok" and reason in ("state_write_failed", "worker_unavailable"):
            if __package__ and "." in __package__:
                from ..grok.durable_grok import DurableGrokAdapter
            else:
                from grok.durable_grok import DurableGrokAdapter
            return (type(adapter) is DurableGrokAdapter and
                    DurableGrokAdapter.proves_prelaunch_aborted(adapter, task_id, job_id, reason=reason) is True)
        if provider == "claude" and reason == "worker_unavailable":
            if __package__ and "." in __package__:
                from ..claude.durable_claude import DurableClaudeAdapter
            else:
                from claude.durable_claude import DurableClaudeAdapter
            return (type(adapter) is DurableClaudeAdapter and
                    DurableClaudeAdapter.proves_setup_aborted(adapter, task_id, job_id) is True)
    except (ImportError, OSError, sqlite3.Error, ValueError, TypeError):
        pass
    return False


def _result_unavailable(current: dict, reason: str) -> dict:
    """Distinguish a lost successful result from unknown execution."""
    if current.get("status") == "succeeded" or current.get("execution_status") == "succeeded":
        return {**current, "status": "result_unavailable", "execution_status": "succeeded", "poll_error": reason}
    return {**current, "status": "submission_uncertain", "poll_error": reason}


def _valid_job_id(value: object) -> bool:
    if not isinstance(value, str) or not 0 < len(value) <= 256 or not value.strip():
        return False
    try:
        value.encode("utf-8")
    except UnicodeError:
        return False
    return True


def _matches_request(response, provider, task_id, request_key):
    # Legacy adapters may omit echoes. A contradictory echo cannot identify
    # this reservation, even when it claims a pre-dispatch refusal.
    expected = {"provider": provider, "task_id": task_id, "receipt_for": task_id,
                "request_key": request_key}
    return all(response.get(key, value) == value for key, value in expected.items())


def _job_taken(conn, provider, job_id, task_id):
    return conn.execute("SELECT 1 FROM requests WHERE provider=? AND job_id=? AND task_id<>?",
                        (provider, job_id, task_id)).fetchone() is not None


def _owns_job(conn, key, provider, expected=None, *, completed_replay=False):
    """Check the reservation and any supplied identity in the caller's transaction."""
    row = conn.execute("SELECT task_id,job_id,reason FROM requests WHERE request_key=? AND provider=?",
                       (key, provider)).fetchone()
    return (row is not None and _valid_job_id(row["job_id"])
            and (completed_replay or row["reason"] != _RECEIPT_CONFLICT)
            and (expected is None or (expected["task_id"] == row["task_id"]
                                      and expected["job_id"] == row["job_id"]))
            and not _job_taken(conn, provider, row["job_id"], row["task_id"]))


def _revoke_review(conn, key):
    """Invalidate unspent references, never completed decisions."""
    conn.execute("UPDATE pair_members SET review_ref=NULL WHERE request_key=? "
                 "AND decision IS NULL AND review_ref IS NOT NULL", (key,))
    conn.execute("UPDATE work_assignments SET review_ref=NULL WHERE request_key=? "
                 "AND review_ref IS NOT NULL", (key,))
    conn.execute("UPDATE resume_guards SET reviewed_digest=NULL WHERE request_key=?", (key,))


def _check_late_receipt(conn, key, provider, task_id, job_id, *, conflict=False):
    """Compare submit and recovery in either arrival order under the write lock."""
    # Preserve the existing handle and any completed decision, but invalidate
    # unread results and unspent references in the same transaction.
    changed = conn.execute("""UPDATE requests SET reason=?,
            status=CASE WHEN EXISTS (SELECT 1 FROM pair_members
                WHERE request_key=? AND decision IS NOT NULL)
                THEN status ELSE 'submission_uncertain' END
        WHERE request_key=? AND task_id=? AND provider=?
        AND (? OR job_id<>?)""",
        (_RECEIPT_CONFLICT, key, key, task_id, provider, conflict, job_id)).rowcount
    if changed:
        _revoke_review(conn, key)


def _grok_client_quality_projection(quality: dict, *, complete_success: bool) -> dict:
    """Expose only consistent client-record evidence, never infer server attestation.

    This is an adapter-reported projection, not independent verification by
    the coordinator. A missing, contradictory or unsafe observation must not
    promote a task's quality or leak arbitrary metadata.
    """
    safe = {"verified": False, "server_effort_verified": False, "client_record_verified": False,
            "client_evidence_status": "unavailable", "evidence_source": "not_verified",
            "client_model_matches_requested": None, "client_effort_matches_requested": None}
    if not complete_success or quality.get("verified") is not False or quality.get("server_effort_verified") is not False:
        return safe
    if quality.get("evidence_source") != "official_grok_client_session":
        return safe
    status = quality.get("client_evidence_status")
    if status == "pending":
        pending_fields = ("client_model_matches_requested", "client_effort_matches_requested",
                          "observed_model", "observed_effort")
        if all(key in quality and quality[key] is None for key in pending_fields):
            safe.update(client_evidence_status="pending", evidence_source="official_grok_client_session",
                        observed_model=None, observed_effort=None)
        return safe
    model_match = quality.get("client_model_matches_requested")
    effort_match = quality.get("client_effort_matches_requested")
    model = quality.get("observed_model")
    effort = quality.get("observed_effort")
    safe_model = (isinstance(model, str) and
                  re.fullmatch(r"grok-[A-Za-z0-9][A-Za-z0-9._-]{0,89}", model) is not None)
    # A mismatched model's name may deliberately be withheld to prevent
    # leaking arbitrary untrusted metadata. A claimed match still requires a
    # safe observed name, including when only effort mismatched.
    withheld_mismatch = status == "mismatch" and model_match is False and model is None
    if (status not in ("matched", "mismatch") or type(model_match) is not bool or
            type(effort_match) is not bool or not (safe_model or withheld_mismatch) or
            effort not in ("none", "minimal", "low", "medium", "high", "xhigh", "max")):
        return safe
    # A valid-looking model string still must not contain a recognized token
    # format. Raw session data, paths and diagnostics are never projected.
    if model is not None and _TOKEN_IN_MODEL.search(model):
        return safe
    if ((status == "matched" and not (model_match and effort_match)) or
            (status == "mismatch" and model_match and effort_match)):
        return safe
    safe.update(client_evidence_status=status, client_record_verified=status == "matched",
                evidence_source="official_grok_client_session",
                client_model_matches_requested=model_match, client_effort_matches_requested=effort_match,
                observed_model=model, observed_effort=effort)
    return safe


def _resume_recipient(task):
    """Only a veto. Permission to send the next task still comes from the host."""
    return (not discussion_route.restriction(task, "claude")
            and not discussion_route.prohibits_sharing(task)
            and discussion_route.ordered_first(task) != "claude")


def _resume_digest(key, first, ref, response):
    """Bind this ticket to the actual complete answer and matched client record."""
    if (not isinstance(response, dict) or response.get("status") != "succeeded"
            or response.get("local_exit_confirmed") is not True
            or type(response.get("exit_code")) is not int or response.get("exit_code") != 0
            or response.get("release_basis") == "operator_confirmed"
            or response.get("error") not in (None, "") or response.get("truncated") is not False
            or response.get("content_status") is not None or response.get("output_kind") != "final"
            or not isinstance(response.get("output"), str) or not response["output"].strip()
            or not _matches_request(response, "grok", first["task_id"], key)
            or response.get("job_id") != first["job_id"]):
        return None
    quality = response.get("quality_verification")
    if (not isinstance(quality, dict) or quality.get("client_record_verified", True) is not True
            or quality.get("model_usage_matches_requested", True) is not True):
        return None
    safe = _grok_client_quality_projection(quality, complete_success=True)
    if safe["client_record_verified"]:
        return _fingerprint(["resume-v1", key, first["task_id"], first["job_id"], ref,
                             response["output"], safe["observed_model"], safe["observed_effort"]])


def _mail_eligible(provider, adapter, response):
    """Check the raw poll before redaction can turn a contradiction into missing evidence."""
    if (_handoff_issue(response)
            or response.get("truncated", provider == "grok") is not False
            or discussion_route.restriction(response["output"], "team")):
        return False
    quality = response.get("quality_verification", {})
    if any(quality.get(key, False) is not False for key in
           ("verified", "server_effort_verified", "effort_verified")):
        return False
    if quality.get("model_usage_matches_requested") is True:
        model = quality.get("recorded_model")
        if (provider != "claude" or quality.get("evidence_source") != "cli_result_model_usage"
                or not isinstance(model, str) or not re.fullmatch(r"claude-[A-Za-z0-9][A-Za-z0-9._-]{0,89}", model)
                or _TOKEN_IN_MODEL.search(model)):
            return False
    if quality.get("client_evidence_status") != "matched":
        # Optional evidence can be unavailable. A positive observation cannot
        # coexist with an unavailable record.
        return (getattr(adapter, "session_evidence", False) is not True
                and quality.get("client_record_verified", False) is False
                and all(quality.get(k) is None for k in ("observed_model", "observed_effort",
                         "client_model_matches_requested", "client_effort_matches_requested")))
    if quality.get("client_record_verified", True) is not True:
        return False
    if provider == "claude":
        return quality.get("session_cleanup") == "deletion_requested"
    return _grok_client_quality_projection(
        quality, complete_success=response.get("truncated") is False)["client_record_verified"]


def _expiry_item(conn, provider, key):
    """One local observation in the caller's read transaction. No adapter or ticket."""
    row = conn.execute("""SELECT task_id,job_id,status,reason,
            EXISTS(SELECT 1 FROM result_reads WHERE request_key=r.request_key) AS pending
        FROM requests r WHERE request_key=? AND provider=?""", (key, provider)).fetchone()
    if not row:
        return None
    status, reason = row["status"], row["reason"]
    # A confirmed prelaunch abort keeps the original local job ID. The
    # coordinator already verified this before storing not_submitted.
    prelaunch = reason == "worker_unavailable" or (provider == "grok" and reason == "state_write_failed")
    handle_required = status != "not_submitted" or row["job_id"] is not None
    if (status not in REVIEWABLE | {"queued", "running", "submission_uncertain"}
            or reason in (_RECEIPT_CONFLICT, "already_submitted")
            or (status == "not_submitted" and handle_required and not prelaunch)
            or (handle_required and not _owns_job(conn, key, provider))):
        status = "submission_uncertain"
    return dict(provider=provider, request_key=key, task_id=row["task_id"], job_id=row["job_id"],
                status=status, read_pending=bool(row["pending"]),
                reason=reason if reason in SUBMIT_REASONS | POLL_ERRORS | {"truncated_output"} else None)


class _MailPort:
    """Bridge host-reviewed turns to the existing single-job ledger."""

    def __init__(self, core, slots):
        self.core = core
        self.slots = slots
        self.db = core._db
        self.read_db = core._read_db
        # A single host request can recheck several distinct turns. Keep
        # each observation tied to the exact item returned by this read.
        self.observations = {}

    @staticmethod
    def snapshot(provider, key, conn):
        return _expiry_item(conn, provider, key)

    @staticmethod
    def validate(text, recipients):
        # Apply team restrictions even when only the initial recipient is named.
        _recipient(text, "team")
        try:
            discussion.validate_text(text, MAX_TASK_UTF8_BYTES)
        except discussion.Invalid:
            raise team_mail.Invalid("mail_blocked") from None
        issue = discussion_route.protected_topic(text)
        if issue or _protected_chain(text):
            raise InputError("protected workflow", code=issue or "writing")
        plain = " ".join(discussion_route.detection_text(text).casefold().split())
        if _INDEPENDENT.search(plain) or resource_roles._STRICT.search(plain):
            raise team_mail.Invalid("mail_blocked")

    def send(self, provider, key, prompt):
        slot = self.slots[provider]
        if not slot.acquire(blocking=False):
            return dict(provider=provider, status="not_submitted", reason="provider_busy")
        try:
            return self.core.submit(provider, prompt, key)
        finally:
            slot.release()

    def read(self, provider, key):
        item = self.core.result(provider, key, _mailbox=True)
        token = item.pop("_mail_token", None)
        self.observations[key] = (item, token)
        item.setdefault("provider", provider)
        job = item.get("job_id")
        if job is not None and (not re.fullmatch(r"[A-Za-z0-9_.:-]{1,256}", job)
                                or discussion._SECRET.search(job)):
            return dict(provider=provider, status="submission_uncertain", mailbox_verified=False)
        if "output" in item and discussion._SECRET.search(discussion_route.detection_text(item["output"])):
            item.pop("output")
            item.update(status="blocked", error="mail_secret", mailbox_verified=False)
            return item
        item["mailbox_verified"] = token is not None
        if item["mailbox_verified"]:
            # The durable Claude reader sets truncated only for cut answers.
            item["truncated"] = False
        return item

    def current(self, provider, key, item, conn):
        # Both ticket issuance and the host-approved successor reservation
        # must be backed by the most recent, uncontested observation.
        observed, token = self.observations.get(key, (None, None))
        return (observed is item and token is not None
                and item.get("mailbox_verified") is True and item.get("status") == "succeeded"
                and item.get("provider") == provider and _owns_job(conn, key, provider, item)
                and conn.execute("""SELECT 1 FROM mailbox_checks JOIN requests USING(request_key)
                    WHERE request_key=? AND token=? AND status='succeeded'
                    AND NOT EXISTS (SELECT 1 FROM result_reads WHERE request_key=?)""",
                    (key, token, key)).fetchone() is not None)

    accept = current


class Coordinator:
    """At-most-once dispatch, with conservative recovery from unknown outcomes.

    A reservation is committed before calling the adapter. A crash or exception
    after that commit can leave an unknown outcome; replay never calls submit.
    The adapter must not signal not_submitted if it might have sent a request.
    """

    def __init__(self, db_path: str | Path, adapters: dict[str, Any] | None = None, *, status_timeout: float = 1.5,
                 unconfigured_providers: tuple[str, ...] = (),
                 setup_issues: dict[str, str] | None = None):
        self.path = str(checked_database(Path(db_path), create=True))
        self.adapters = dict(adapters or {})
        self.status_timeout = max(0.0, min(float(status_timeout), 5.0))
        # Trusted startup configuration, not a live provider observation.
        # In particular, a read-only historical ledger must remain visibly
        # disabled even if its status probe blocks on an existing DB lock.
        self._unconfigured_providers = frozenset(unconfigured_providers) & {"claude", "grok"}
        # Why a provider did not start: one fixed code each, set at startup.
        self._setup_issues = {name: code for name, code in dict(setup_issues or {}).items()
                              if name in ("claude", "grok") and isinstance(code, str) and code in SETUP_ISSUES}
        self._probe_lock = threading.Lock()
        self._probes = {}
        self._probe_starts = {}
        self._pair_slots = {name: threading.BoundedSemaphore(2) for name in PAIR_PROVIDERS}
        self._initialise()

    def _connect(self) -> sqlite3.Connection:
        db = checked_database(Path(self.path))
        conn = sqlite3.connect(db.as_uri() + "?mode=rw", uri=True, timeout=10)
        conn.row_factory = sqlite3.Row
        return conn

    @contextmanager
    def _db(self):
        conn = self._connect()
        try:
            with conn:
                yield conn
        finally:
            conn.close()

    @contextmanager
    def _read_db(self, *, timeout: int):
        # A missing database must not be recreated by a passive lookup.
        uri = checked_database(Path(self.path)).as_uri() + "?mode=ro"
        conn = sqlite3.connect(uri, uri=True, timeout=timeout)
        try:
            conn.row_factory = sqlite3.Row
            conn.execute("PRAGMA query_only=ON")
            conn.execute("BEGIN")
            yield conn
        finally:
            conn.close()

    def _initialise(self) -> None:
        with self._db() as conn:
            conn.execute("""CREATE TABLE IF NOT EXISTS requests (
                request_key TEXT PRIMARY KEY,
                digest TEXT NOT NULL,
                task_id TEXT NOT NULL UNIQUE,
                provider TEXT NOT NULL,
                status TEXT NOT NULL,
                job_id TEXT,
                reason TEXT
            )""")
            # Older ledgers can already contain collisions. Keep them readable
            # and check ownership under the write lock instead of failing setup.
            conn.execute("CREATE INDEX IF NOT EXISTS requests_by_job ON requests(provider,job_id)")
            # Leave the original requests schema intact for existing clients.
            # References are opaque random receipts, not hashes of answers.
            conn.execute("""CREATE TABLE IF NOT EXISTS pair_members (
                batch_id TEXT NOT NULL, provider TEXT NOT NULL,
                request_key TEXT NOT NULL UNIQUE, review_ref TEXT, decision TEXT,
                PRIMARY KEY(batch_id, provider)
            )""")
            conn.execute("""CREATE TABLE IF NOT EXISTS work_assignments (
                request_key TEXT PRIMARY KEY, assignment TEXT NOT NULL,
                after_key TEXT UNIQUE, review_ref TEXT
            )""")
            # A legacy root has no recipient check. Verify its original task
            # against requests.digest before permitting the new continuation.
            conn.execute("""CREATE TABLE IF NOT EXISTS resume_guards (
                request_key TEXT PRIMARY KEY, recipient_ok INTEGER, reviewed_digest TEXT
            )""")
            # Only an opening pair can issue discussion points. Never store
            # the topic, answers or the text authorized for the other party.
            conn.execute("""CREATE TABLE IF NOT EXISTS discussion_points (
                request_key TEXT PRIMARY KEY, topic_digest TEXT NOT NULL, point_digest TEXT
            )""")
            # Only opaque digests. An old point-only ticket cannot approve evidence.
            conn.execute("""CREATE TABLE IF NOT EXISTS relay_receipts (
                request_key TEXT PRIMARY KEY, chain_plan TEXT, bundle TEXT, original TEXT
            )""")
            # Multiple hosts may read one job concurrently. Keep only the most
            # recent poll in flight, never a lock across an adapter call.
            conn.execute("""CREATE TABLE IF NOT EXISTS result_reads (
                request_key TEXT PRIMARY KEY, token TEXT NOT NULL
            )""")
            # Last eligible mailbox read. Neither messages nor answers are stored.
            conn.execute("""CREATE TABLE IF NOT EXISTS mailbox_checks (
                request_key TEXT PRIMARY KEY, token TEXT NOT NULL
            )""")
            conn.execute("""CREATE TABLE IF NOT EXISTS execution_modes (
                task_id TEXT PRIMARY KEY, mode TEXT NOT NULL
            )""")
            # Only opt-in development pairs have file paths. A digest is
            # usable only with the same receipt that saw the complete file.
            conn.execute("""CREATE TABLE IF NOT EXISTS development_files (
                task_id TEXT PRIMARY KEY, relative_path TEXT NOT NULL,
                sha256 TEXT, review_ref TEXT
            )""")

    def _probe(self, name, *, routing_only=False):
        # Explicit checks always refresh. Only a one-shot load comparison may
        # reuse a recent observation. The adapter must still authorize submission.
        with self._probe_lock:
            prior = self._probes.get(name)
            if prior is not None and not prior.done():
                return prior
            now = time.monotonic()
            started = self._probe_starts.pop(name, None)
            if routing_only and started is not None and 0 <= now - started <= 1 and prior is not None:
                if not prior.cancelled() and prior.done() and not prior.result().get("probe_failed"):
                    return prior
            pending = self._probes[name] = Future()
            if not routing_only:
                self._probe_starts[name] = now

        def run():
            safe = {"probe_failed": True}
            try:
                # A status attribute may itself be a blocking property. Legacy
                # adapters without a probe still enforce their own submit checks.
                probe = getattr(self.adapters.get(name), "status", None)
                safe = continuation.observation(probe()) if probe is not None else {}
            except Exception:
                pass
            finally:
                # Even a worker that exits early must release its observers.
                pending.set_result(safe)

        try:
            threading.Thread(target=run, daemon=True).start()
        except (RuntimeError, OSError):
            pending.set_result({"probe_failed": True})
        return pending

    def status(self, scope="team", *, routing_only=False) -> dict:
        if scope not in ("claude", "grok", "team"):
            raise InputError("invalid scope")
        selected = PAIR_PROVIDERS if scope == "team" else (scope,)
        # Status is separately bounded per provider; a hung provider cannot
        # prevent a different provider or the coordinator from proceeding.
        values = {name: {"configured": name in self.adapters and name not in self._unconfigured_providers,
                         "ready": None if name in self.adapters and name not in self._unconfigured_providers else False,
                         "verification": "not_verified"}
                  for name in selected}
        for name, code in self._setup_issues.items():
            if name in values:
                values[name]["setup_issue"] = code
        probes = {name: self._probe(name, routing_only=routing_only) for name in selected if name in self.adapters}
        deadline = time.monotonic() + self.status_timeout
        for name, pending in probes.items():
            try:
                values[name].update(pending.result(timeout=max(0.0, deadline - time.monotonic())))
            except TimeoutError:
                values[name]["probe_failed"] = True
            if name in self._unconfigured_providers:
                values[name]["configured"] = False
                values[name]["ready"] = False
                values[name].pop("loggedIn", None)
        reply = {"providers": values}
        return {**reply, **continuation.guidance(reply)}

    @staticmethod
    def _assignment(conn, key):
        # The pair parent owns the assignment. Child receipts can recover it
        # after a restart without storing another copy of the plan.
        row = conn.execute("""SELECT assignment FROM work_assignments
            WHERE request_key=? OR request_key=(
                SELECT parent.request_key FROM pair_members m JOIN requests parent
                ON parent.task_id=m.batch_id WHERE m.request_key=? AND parent.provider='pair'
            )""", (key, key)).fetchone()
        if not row:
            return {}
        assignment = json.loads(row["assignment"])
        _roles(assignment)
        return {"assignment": assignment}

    def get(self, request_key: str) -> dict:
        validate_request_key(request_key)
        with self._read_db(timeout=10) as conn:
            return self._get_from(conn, request_key)

    def _get_from(self, conn, request_key):
        row = conn.execute("SELECT task_id, provider, status, job_id, reason FROM requests WHERE request_key = ?", (request_key,)).fetchone()
        if row is None:
            return {"status": "not_found"}
        result = {**dict(row), **self._assignment(conn, request_key)}
        self._attach_mode(conn, result)
        if result.get("status") == "incomplete" and result.get("reason") == "truncated_output":
            result.update(execution_status="succeeded", truncated=True)
        # 'dispatching' could be a live dispatch or a dead process. Either way,
        # it must not be retried automatically or represented as not_submitted.
        if result["status"] == "dispatching":
            result["status"] = "submission_uncertain"
        return result

    @staticmethod
    def _attach_mode(conn, item):
        if item.get("reason") == _RECEIPT_CONFLICT:
            return
        mode = conn.execute("SELECT mode FROM execution_modes WHERE task_id=?", (item["task_id"],)).fetchone()
        if mode and mode["mode"] in ("independent", "attached", "unconfirmed"):
            item["execution"] = mode["mode"]

    @staticmethod
    def _validate(provider: str, task: str, request_key: str, *, allow_historical: bool = False) -> tuple[int, str]:
        if provider not in ("claude", "grok"):
            raise InputError("unsupported provider")
        validate_request_key(request_key)
        size = task_size(task, allow_historical=allow_historical)
        digest = hashlib.sha256(_canonical({"provider": provider, "task": task}).encode("utf-8")).hexdigest()
        return size, digest

    def submit(self, provider: str, task: str, request_key: str, *, assignment=None,
               after_key=None, after_ref=None) -> dict:
        return self._submit(provider, task, request_key, assignment=assignment,
                            after_key=after_key, after_ref=after_ref)

    def _submit(self, provider, task, request_key, *, assignment, after_key=None,
                after_ref=None, chain=None, resume_digest=None):
        size, digest = self._validate(provider, task, request_key, allow_historical=True)
        second = False
        if assignment is not None:
            roles = _roles(assignment)
            if assignment["sequence"] == "parallel" or provider not in assignment["providers"]:
                raise InputError("wrong assignee", code="invalid_assignment")
            second = provider != assignment["providers"][0]
        if second:
            validate_request_key(after_key)
            if not isinstance(after_ref, str) or not re.fullmatch(r"[0-9a-f]{32}", after_ref):
                raise InputError("handoff needs review", code="review_ref_invalid")
        elif after_key is not None or after_ref is not None:
            raise InputError("unexpected handoff", code="invalid_assignment")
        digest = _routed_digest(digest, assignment, after_key, after_ref)
        if chain:
            digest = chain["digest"]
        task_id = uuid.uuid4().hex
        with self._db() as conn:
            conn.execute("BEGIN IMMEDIATE")
            old = conn.execute("SELECT * FROM requests WHERE request_key = ?", (request_key,)).fetchone()
            if old:
                if old["provider"] != provider or old["digest"] != digest:
                    raise InputError("request_key already used for different input", code="request_key_conflict")
                replay = dict(old)
                replay.pop("digest", None)
                replay.update(self._assignment(conn, request_key))
                self._attach_mode(conn, replay)
                replay["replayed"] = True
                if replay["status"] == "dispatching":
                    replay["status"] = "submission_uncertain"
                return replay
            # The shared byte limit is checked only after matching an existing
            # request key, so previously accepted long UTF-8 tasks can still
            # replay their original receipt without starting new work.
            if size > MAX_TASK_UTF8_BYTES:
                raise InputError("task exceeds UTF-8 byte limit", code="input_too_large")
            if not chain:
                _recipient(task, provider)
            elif not second:
                conn.execute("INSERT INTO relay_receipts(request_key,chain_plan) VALUES (?,?)",
                             (request_key, chain["plan"]))
            if assignment is not None:
                if not chain and not second and assignment["sequence"] == "grok_first":
                    conn.execute("INSERT INTO resume_guards(request_key,recipient_ok) VALUES (?,?)",
                                 (request_key, _resume_recipient(task)))
                if chain:
                    task = discussion.compact_prompt(task)
                task = _assigned_text(provider, roles[provider], task, assignment.get("profile"))
                if second:
                    # Check and consume the reviewed first result in the same
                    # transaction as the second reservation. A chain must not be
                    # advanced through ordinary submit or while refreshing a result.
                    row = conn.execute("SELECT chain_plan,original FROM relay_receipts WHERE request_key=?",
                                       (after_key,)).fetchone()
                    if (bool(row) != bool(chain)
                            or (chain and tuple(row) != (chain["plan"], chain["original"]))
                            or conn.execute("SELECT 1 FROM result_reads WHERE request_key=?", (after_key,)).fetchone()):
                        raise InputError("review first stage", code="review_ref_stale")
                    guard = conn.execute("SELECT * FROM resume_guards WHERE request_key=?", (after_key,)).fetchone()
                    if guard and guard["recipient_ok"] == 0:
                        raise InputError("recipient restricted", code="provider_excluded")
                    if resume_digest and (not guard or guard["reviewed_digest"] != resume_digest):
                        raise InputError("verification changed", code="review_ref_stale")
                    consumed = conn.execute("""UPDATE work_assignments SET review_ref=NULL
                        WHERE request_key=? AND review_ref=? AND assignment=? AND after_key IS NULL
                        AND NOT EXISTS (SELECT 1 FROM work_assignments WHERE after_key=?)
                        AND EXISTS (SELECT 1 FROM requests WHERE request_key=?
                                    AND provider=? AND status='succeeded')""",
                        (after_key, after_ref, _canonical(assignment), after_key, after_key, assignment["providers"][0]))
                    if not consumed.rowcount or not _owns_job(conn, after_key, assignment["providers"][0]):
                        raise InputError("review first stage", code="review_ref_stale")
                conn.execute("INSERT INTO work_assignments(request_key,assignment,after_key) VALUES (?,?,?)",
                             (request_key, _canonical(assignment), after_key))
            conn.execute("INSERT INTO requests VALUES (?, ?, ?, ?, 'dispatching', NULL, NULL)",
                         (request_key, digest, task_id, provider))
            collab_perf.mark(conn, provider, task_id, "start", task=task, context="")
        receipt = self._dispatch(provider, task, request_key, task_id)
        if assignment is not None:
            receipt["assignment"] = assignment
        return receipt

    def _dispatch(self, provider: str, task: str, request_key: str, task_id: str) -> dict:
        with self._probe_lock:
            self._probe_starts.clear()
        adapter = self.adapters.get(provider)
        conflict = False
        if adapter is None:
            result = {"status": "not_submitted", "reason": "adapter_unavailable"}
        else:
            try:
                # The adapter is called only after the reservation commits.
                submit = getattr(adapter, "submit", adapter)
                result = _PERF.send(provider, task, lambda: submit(task=task, task_id=task_id))
                if isinstance(result, dict) and not _matches_request(result, provider, task_id, request_key):
                    conflict = True
                    raise ValueError("mismatched receipt")
                if not isinstance(result, dict) or result.get("status") not in ("queued", "running", "not_submitted", "submission_uncertain"):
                    raise ValueError("unrecognized adapter response")
                needs_job = result["status"] in ("queued", "running") or result.get("job_id") is not None
                if needs_job and not _valid_job_id(result.get("job_id")):
                    raise ValueError("invalid adapter job id")
            except Exception:
                # Do not persist exception text: it could contain credentials.
                result = {"status": "submission_uncertain", "reason": "adapter_error"}
        status = result["status"]
        if status == "not_submitted" and (result.get("job_id") or result.get("reason") == "already_submitted"):
            # Some adapters report that this local attempt did not start
            # because an existing job already owns its ID. That does not prove
            # the earlier request was never submitted. Keep the handle and
            # ask only about the original job; do not automatically re-run it.
            status = "submission_uncertain"
        # Even an uncertain submission may carry a legitimate job handle;
        # keep it for read-only reconciliation, never for automatic resubmission.
        job_id = result.get("job_id") if status in ("queued", "running", "submission_uncertain") else None
        # Limit stored adapter messages to fixed machine-readable categories.
        reason = result.get("reason")
        if not isinstance(reason, str) or reason not in SUBMIT_REASONS:
            reason = None
        with self._db() as conn:
            conn.execute("BEGIN IMMEDIATE")
            if conflict or (job_id is not None and _job_taken(conn, provider, job_id, task_id)):
                status, job_id, reason = "submission_uncertain", None, _RECEIPT_CONFLICT
            written = conn.execute("UPDATE requests SET status = ?, job_id = ?, reason = ? WHERE request_key = ? "
                                   "AND task_id = ? AND provider = ? AND status = 'dispatching'",
                                   (status, job_id, reason, request_key, task_id, provider)).rowcount
            if written and job_id and status in ("queued", "running"):
                collab_perf.mark(conn, provider, task_id, "dispatched")
                collab_perf.mark(conn, provider, task_id, status)
            if written and status == "not_submitted":
                collab_perf.mark(conn, provider, task_id, "finish", outcome=collab_perf.outcome(status, reason))
            if not written:
                # A definite rejection contradicts an already recovered success.
                # A missing receipt (uncertain, no job ID) does not.
                denied = status == "not_submitted" and conn.execute(
                    "SELECT 1 FROM requests WHERE request_key=? AND status='succeeded'",
                    (request_key,)).fetchone() is not None
                _check_late_receipt(conn, request_key, provider, task_id, job_id,
                                    conflict=denied or reason == _RECEIPT_CONFLICT)
            mode = result.get("execution")
            # Recovery can bind this exact worker before the original receipt arrives.
            if (job_id and mode in ("independent", "attached", "unconfirmed")
                    and _owns_job(conn, request_key, provider, {"task_id": task_id, "job_id": job_id})):
                conn.execute("INSERT INTO execution_modes VALUES (?,?)", (task_id, mode))
            else:
                mode = None
        if not written:
            # A concurrent recovery can already have found the worker and
            # saved its final result while submit was awaiting a receipt.
            current = self.get(request_key)
            if (status == "not_submitted" and current["status"] == "submission_uncertain"
                    and current["job_id"] and current["reason"] != _RECEIPT_CONFLICT
                    and _proved_prelaunch_abort(provider, adapter, task_id, current["job_id"], reason)):
                # An early result lookup bound the handle. Retain that ID and
                # settle only the exact unclaimed reservation, even on replay.
                with self._db() as conn:
                    conn.execute("BEGIN IMMEDIATE")
                    if _owns_job(conn, request_key, provider, current):
                        conn.execute("UPDATE requests SET status='not_submitted', reason=? "
                                     "WHERE request_key=? AND status='submission_uncertain'",
                                     (reason, request_key))
                current = self.get(request_key)
            return {**current, "replayed": False}
        return {"task_id": task_id, "provider": provider, "status": status, "job_id": job_id,
                "reason": reason, "replayed": False, **({"execution": mode} if mode else {})}

    def submit_pair(self, claude_task: str, grok_task: str, request_key: str,
                    independent: bool, *, slots=None, assignment=None) -> dict:
        return self._pair(claude_task, grok_task, request_key, independent, slots, assignment)

    def _resume_record(self, key):
        """Look up one ordinary Grok-first root and its actual successor, if any."""
        with self._read_db(timeout=10) as conn:
            row = conn.execute("""SELECT r.*,w.assignment,w.after_key,w.review_ref,
                    g.recipient_ok,g.reviewed_digest,
                    EXISTS (SELECT 1 FROM result_reads WHERE request_key=r.request_key) AS reading,
                    EXISTS (SELECT 1 FROM relay_receipts WHERE request_key=r.request_key) AS relay,
                    EXISTS (SELECT 1 FROM pair_members WHERE request_key=r.request_key) AS member
                FROM requests r LEFT JOIN work_assignments w USING(request_key)
                LEFT JOIN resume_guards g USING(request_key) WHERE r.request_key=?""", (key,)).fetchone()
            if not row:
                return None, None
            first = dict(row)
            if (first["provider"] != "grok" or not first["assignment"] or first["after_key"] is not None
                    or first["relay"] or first["member"]):
                raise InputError("not an ordinary ordered root", code="invalid_assignment")
            assignment = json.loads(first["assignment"])
            _roles(assignment)
            if assignment["sequence"] != "grok_first":
                raise InputError("wrong sequence", code="invalid_assignment")
            child = conn.execute("""SELECT w.request_key,w.assignment,r.digest,r.provider
                FROM work_assignments w LEFT JOIN requests r USING(request_key) WHERE w.after_key=?""",
                (key,)).fetchone()
            if child and (child["provider"] != "claude" or child["assignment"] != first["assignment"]):
                raise InputError("inconsistent child", code="invalid_assignment")
            first["assignment"] = assignment
            first["owned"] = _owns_job(conn, key, "grok")
            return first, child

    def resume(self, *, request_key, stage, **extra):
        """Recover a single ordered workflow. Inspection never dispatches or accepts."""
        validate_request_key(request_key)
        inspect = stage == "inspect"
        if inspect and extra.keys() == {"after_expiry"} and extra["after_expiry"] is True:
            return self._expiry_snapshot(request_key, ordered=True)
        required = {"approved", "first_ref", "next_task"}
        if not (inspect and not extra):
            if (stage != "continue" or not required <= extra.keys() <= required | {"original_task"}
                    or extra["approved"] is not True):
                raise InputError("invalid continuation")
            ref = extra["first_ref"]
            if not isinstance(ref, str) or not re.fullmatch("[0-9a-f]{32}", ref):
                raise InputError("invalid reference", code="review_ref_invalid")
            task = extra["next_task"]
            _, task_digest = self._validate("claude", task, request_key)
        first, child = self._resume_record(request_key)
        if first is None:
            if inspect:
                return {"state": "not_found", "status": "not_found"}
            raise InputError("unknown root", code="request_not_found")
        poll = {}
        if (inspect and not child and not first["reading"] and first["reason"] != _RECEIPT_CONFLICT
                and first["status"] in ("queued", "running", "dispatching", "submission_uncertain")):
            poll = self.result("grok", request_key, _recover_only=True)
            first, child = self._resume_record(request_key)
        assignment = first["assignment"]
        if child:
            # Even a failed, dispatching or uncertain child permanently owns the
            # one available slot. A legacy child may have a host-selected key.
            if not inspect and child["digest"] != _routed_digest(task_digest, assignment, request_key, ref):
                raise InputError("different continuation", code="request_key_conflict")
            key = child["request_key"]
            return {**self.get(key), "request_key": key, "first_key": request_key,
                    "state": "second_exists", "replayed": True}
        eligible = (first["status"] == "succeeded" and first["owned"] and not first["reading"]
                    and first["recipient_ok"] != 0)
        if inspect:
            status = "submission_uncertain" if first["status"] == "dispatching" else first["status"]
            state = "blocked"
            if status in ("queued", "running") and not poll.get("poll_error") and not poll.get("error"):
                state = "waiting"
            if eligible and first["review_ref"] and first["reviewed_digest"]:
                state = "review_required"
            return {"state": state, "provider": "grok", "request_key": request_key, "status": status,
                    "reason": first["reason"], "read_pending": bool(first["reading"]),
                    "needs_original_task": first["recipient_ok"] is None,
                    "needs_fresh_read": bool(eligible and not (first["review_ref"] and first["reviewed_digest"])),
                    "recipient_restricted": first["recipient_ok"] == 0,
                    "matched_record": bool(eligible and first["review_ref"] and first["reviewed_digest"]),
                    **{k: poll[k] for k in ("poll_error", "error") if k in poll}}
        if not eligible or ref != first["review_ref"] or not first["reviewed_digest"]:
            raise InputError("review the original result", code="review_ref_stale")
        if first["recipient_ok"] is None or "original_task" in extra:
            source = extra.get("original_task")
            _, original = self._validate("grok", source, request_key, allow_historical=True)
            if _routed_digest(original, assignment) != first["digest"] or not _resume_recipient(source):
                raise InputError("original request not confirmed", code="invalid_assignment")
        _recipient(task, "claude")
        # Poll only the same job. Do not mint a fresh ticket or hold the ledger
        # lock while verifying that the host-approved result is still intact.
        try:
            response = self.adapters["grok"].poll(first["job_id"])
            digest = _resume_digest(request_key, first, ref, response)
        except Exception:
            digest = None
        if not digest or digest != first["reviewed_digest"]:
            # A rejected verification cannot leave a reusable reference on the
            # ordinary handoff path. Never disturb a concurrent newer result.
            with self._db() as conn:
                if conn.execute("""UPDATE work_assignments SET review_ref=NULL
                        WHERE request_key=? AND review_ref=? AND EXISTS
                        (SELECT 1 FROM resume_guards WHERE request_key=? AND reviewed_digest=?)""",
                        (request_key, ref, request_key, first["reviewed_digest"])).rowcount:
                    conn.execute("UPDATE resume_guards SET reviewed_digest=NULL WHERE request_key=?", (request_key,))
            raise InputError("original result changed", code="review_ref_stale")
        key = "resume-" + hashlib.sha256(request_key.encode()).hexdigest()
        receipt = self._submit("claude", task, key, assignment=assignment, after_key=request_key,
                               after_ref=ref, resume_digest=digest)
        return {**receipt, "request_key": key, "first_key": request_key, "state": "second_exists"}

    def mailbox(self, *, slots=None, **arguments):
        """One explicit send, read or host-approved forward, never an automatic exchange."""
        try:
            return team_mail.run(_MailPort(self, slots or self._pair_slots), **arguments)
        except team_mail.Invalid as exc:
            raise InputError("invalid mailbox request", code=exc.code) from None

    def chain(self, *, request_key, topic, next_task, first_provider, stage, assignment=None, **extra):
        """One ordered pair. The host checks the result before approving a bounded handoff."""
        validate_request_key(request_key)
        if not isinstance(first_provider, str) or first_provider not in PAIR_PROVIDERS or stage not in ("open", "handoff"):
            raise InputError("invalid chain", code="invalid_chain")
        other = "grok" if first_provider == "claude" else "claude"
        if assignment is None:
            assignment = plan_work("Work", tier="team", sequence=first_provider + "_first",
                                   resources="off")["assignment"]
        _roles(assignment)
        if assignment["sequence"] != first_provider + "_first":
            raise InputError("invalid order", code="invalid_assignment")
        try:
            first_task = discussion.chain_opening(topic)
            discussion.validate_text(next_task, 4000)
            for text in (topic, next_task):
                _recipient(text, "chain")
                if _protected_chain(text):
                    raise InputError("protected workflow", code="writing")
                if discussion_route.ordered_first(text) not in (None, first_provider):
                    raise InputError("conflicting order", code="invalid_assignment")
            plan = _fingerprint(["chain-v1", request_key, assignment, topic, next_task])
            if stage == "open" and not extra:
                receipt = self._submit(first_provider, first_task, request_key, assignment=assignment,
                                       chain={"plan": plan, "digest": plan})
                return {**receipt, "stage": stage, "request_key": request_key}
            allowed = {"first_ref", "approved"}
            automatic = extra.get("share_all") is True
            allowed |= {"share_all"} if automatic else {"point"}
            if not automatic and "evidence" in extra:
                allowed.add("evidence")
            if (stage != "handoff" or extra.keys() != allowed or extra.get("approved") is not True
                    or not isinstance(extra["first_ref"], str)
                    or not re.fullmatch("[0-9a-f]{32}", extra["first_ref"])):
                raise InputError("invalid chain", code="invalid_chain")
            ref = extra["first_ref"]
            key = "handoff-" + hashlib.sha256(request_key.encode()).hexdigest()[:40]
            if not automatic:
                discussion.chain_task(next_task, extra["point"], extra.get("evidence"))
            digest = _fingerprint(["handoff-v1", plan, extra])
            with self._db() as conn:
                old = conn.execute("SELECT digest FROM requests WHERE request_key=?", (key,)).fetchone()
                if old:
                    if old["digest"] != digest:
                        raise InputError("different handoff", code="request_key_conflict")
                    return {**self.get(key), "request_key": key, "stage": stage, "replayed": True}
                row = conn.execute("""SELECT r.task_id,r.job_id,s.original FROM requests r
                    JOIN relay_receipts s USING(request_key) JOIN work_assignments w USING(request_key)
                    WHERE r.request_key=? AND r.provider=? AND r.status='succeeded'
                    AND s.chain_plan=? AND s.original IS NOT NULL AND w.review_ref=?
                    AND NOT EXISTS(SELECT 1 FROM result_reads WHERE request_key=?)""",
                    (request_key, first_provider, plan, ref, request_key)).fetchone()
                if not row or not _owns_job(conn, request_key, first_provider):
                    raise InputError("missing review", code="review_ref_stale")
            # Read the original job without refreshing the host's ticket. Never
            # keep plaintext in this ledger or hold a lock across adapter I/O.
            try:
                result = self.adapters[first_provider].poll(row["job_id"])
                valid = (isinstance(result, dict) and result.get("status") == "succeeded"
                         and result.get("local_exit_confirmed") is True and result.get("error") in (None, "")
                         and result.get("truncated", False) is False
                         and result.get("release_basis") != "operator_confirmed"
                         and _matches_request(result, first_provider, row["task_id"], request_key)
                         and result.get("job_id", row["job_id"]) == row["job_id"]
                         and _opening_point(ref, result) is not None
                         and row["original"] == _fingerprint([ref, result["output"]]))
            except Exception:
                valid = False
            if not valid:
                # A concurrent verifier may still return success for this same
                # ticket. Revoke its binding atomically, leaving a newer read
                # or an already consumed handoff untouched.
                with self._db() as conn:
                    if conn.execute("""UPDATE work_assignments SET review_ref=NULL
                            WHERE request_key=? AND review_ref=? AND EXISTS
                            (SELECT 1 FROM relay_receipts WHERE request_key=? AND chain_plan=? AND original=?)""",
                            (request_key, ref, request_key, plan, row["original"])).rowcount:
                        conn.execute("UPDATE relay_receipts SET original=NULL WHERE request_key=?", (request_key,))
                raise InputError("result not confirmed", code="review_ref_stale")
            point = discussion.point(result["output"])
            facts = discussion.evidence(result["output"])
            if not automatic:
                if extra["point"] != point or ("evidence" in extra and extra["evidence"] != facts):
                    raise InputError("unapproved excerpt", code="review_ref_stale")
                if "evidence" not in extra:
                    facts = []
            task = discussion.chain_task(next_task, point, facts)
            receipt = self._submit(other, task, key, assignment=assignment, after_key=request_key,
                                   after_ref=ref, chain=dict(plan=plan, digest=digest, original=row["original"]))
            return {**receipt, "stage": stage, "request_key": key}
        except discussion.Invalid as exc:
            raise InputError("invalid chain", code=exc.code) from None

    def discuss(self, *, request_key, topic, assignment, stage, slots=None, **extra) -> dict:
        """Reserve an independent opening or its one approved cross-review."""
        validate_request_key(request_key)
        if not isinstance(assignment, dict) or assignment.get("tier") != "team" or assignment.get("sequence") != "parallel":
            raise InputError("parallel team required", code="invalid_assignment")
        task_size(topic)
        key = request_key
        if "require_exchange" in extra and (stage != "exchange" or extra["require_exchange"] is not True):
            raise InputError("invalid exchange preference", code="invalid_discussion")
        if "equivalent_after_review" in extra and (stage != "exchange" or extra["equivalent_after_review"] is not True):
            raise InputError("invalid review flag", code="invalid_discussion")
        equivalent = extra.pop("equivalent_after_review", False)
        require_exchange = extra.pop("require_exchange", False)
        legacy = None
        try:
            if stage == "open" and not extra:
                left = right = discussion.opening(topic)
                legacy = dict.fromkeys(PAIR_PROVIDERS, discussion.legacy_opening(topic))
            elif (stage == "exchange" and set(extra) - {"claude_evidence", "grok_evidence"} == {"approved", "codex_view", "claude_point", "grok_point",
                                                         "claude_ref", "grok_ref"} and extra["approved"] is True):
                for p in PAIR_PROVIDERS:
                    ref = extra[p + "_ref"]
                    if not isinstance(ref, str) or not re.fullmatch(r"[0-9a-f]{32}", ref):
                        raise InputError("invalid review reference", code="review_ref_invalid")
                excerpts = {k: v for k, v in extra.items() if k.endswith("_evidence")}
                if any(not isinstance(value, list) for value in excerpts.values()):
                    raise InputError("invalid evidence", code="invalid_discussion")
                args = (topic, extra["codex_view"], extra["claude_point"], extra["grok_point"])
                prompts = discussion.exchange(*args, **excerpts)
                if not excerpts:
                    legacy = discussion.legacy_exchange(*args)
                left, right = prompts["claude"], prompts["grok"]
                key = discussion.exchange_key(request_key)
            else:
                raise InputError("invalid discussion", code="invalid_discussion")
        except discussion.Invalid as exc:
            raise InputError("invalid discussion", code=exc.code) from None
        except UnicodeError:
            raise InputError("invalid discussion", code="invalid_discussion") from None
        step = (request_key, hashlib.sha256(topic.encode()).hexdigest(), extra)
        result = self._pair(left, right, key, True, slots, assignment, discussion_step=step,
                            legacy=legacy, require_exchange=require_exchange, equivalent=equivalent)
        if result.get("stop_reason"):
            return {**result, "request_key": request_key, "stage": "stopped", "tier": 4}
        return {**result, "request_key": key, "stage": stage, "tier": 4}

    def _accept_opening(self, conn, assignment, opening_key, topic_digest, approval, require_exchange, equivalent):
        """Check and consume both references under the successor's reservation lock."""
        state, members = self._batch_rows(conn, opening_key)
        if (state != "pair_registered" or not conn.execute("""
                SELECT 1 FROM work_assignments WHERE request_key=? AND assignment=? AND after_key IS NULL
                AND NOT EXISTS (SELECT 1 FROM work_assignments WHERE after_key=?)""",
                (opening_key, _canonical(assignment), opening_key)).fetchone()):
            raise InputError("unavailable opening", code="review_ref_stale")
        for provider, item in members.items():
            key = item["request_key"]
            ticket = approval[provider + "_ref"]
            if provider + "_evidence" in approval:
                bundle = _bundle(ticket, approval[provider + "_point"], approval[provider + "_evidence"])
                if not conn.execute("SELECT 1 FROM relay_receipts WHERE request_key=? AND bundle=?",
                                    (key, bundle)).fetchone():
                    raise InputError("unapproved evidence", code="review_ref_stale")
            if (item["status"] != "succeeded" or item["decision"] is not None or ticket != item["review_ref"]
                    or not _owns_job(conn, key, provider)
                    or not conn.execute("""SELECT 1 FROM discussion_points
                        WHERE request_key=? AND topic_digest=? AND point_digest=?
                        AND NOT EXISTS (SELECT 1 FROM result_reads WHERE request_key=?)""",
                        (key, topic_digest, _point_digest(ticket, approval[provider + "_point"]), key)).fetchone()):
                raise InputError("check both opening results", code="review_ref_stale")
        # Only consider convergence after both original tickets, points and
        # complete ordered evidence lists have passed their normal checks.
        reason = discussion.stop_reason(approval["codex_view"], approval["claude_point"],
                                        approval["grok_point"], approval.get("claude_evidence"),
                                        approval.get("grok_evidence"))
        if not reason and equivalent:
            reason = discussion.reviewed_agreement(
                approval["codex_view"], approval["claude_point"], approval["grok_point"],
                approval.get("claude_evidence"), approval.get("grok_evidence"))
        if reason and not require_exchange:
            return reason
        for member in members.values():
            collab_perf.mark(conn, member["provider"], member["task_id"], "review")
            conn.execute("UPDATE pair_members SET decision='accepted' WHERE request_key=?", (member["request_key"],))
        conn.execute("UPDATE requests SET status='completed' WHERE request_key=?", (opening_key,))

    def develop(self, claude_task, grok_task, request_key, independent, claude_path, grok_path,
                *, slots=None, assignment=None):
        """Commit both file destinations with their jobs before adapter calls."""
        task_size(claude_task)
        task_size(grok_task)
        try:
            lanes.validate(claude_path, grok_path)
        except ValueError:
            raise InputError("invalid destinations", code="invalid_paths") from None
        return self._pair(claude_task, grok_task, request_key, independent, slots, assignment,
                          {"claude": claude_path, "grok": grok_path})

    def _pair(self, claude_task, grok_task, request_key, independent, slots, assignment, paths=None, *,
              discussion_step=None, legacy=None, require_exchange=False, equivalent=False):
        """Commit both reservations together. Only the creator may start either leg."""
        if independent is not True:
            raise InputError("independent tasks required")
        tasks = {"claude": claude_task, "grok": grok_task}
        validated = {p: self._validate(p, tasks[p], request_key) for p in PAIR_PROVIDERS}
        digest = hashlib.sha256(_canonical({p: validated[p][1] for p in PAIR_PROVIDERS}).encode()).hexdigest()
        if assignment is not None:
            roles = _roles(assignment)
            if assignment["sequence"] != "parallel":
                raise InputError("independent team required", code="invalid_assignment")
            if paths:
                roles = file_roles(assignment["lead"])
            digest = _routed_digest(digest, assignment)
        if paths:
            digest = hashlib.sha256(_canonical({"development": paths, "pair": digest}).encode()).hexdigest()
        after_key = None
        if discussion_step is not None:
            root, topic_digest, approval = discussion_step
            after_key = root if approval else None
            # Keep ordinary pairs, openings and exchanges separate even when
            # their generated prompts match. Replays also bind both tickets.
            digest = hashlib.sha256(_canonical({"discussion": discussion_step, "pair": digest}).encode()).hexdigest()
        jobs = {}
        with self._db() as conn:
            conn.execute("BEGIN IMMEDIATE")
            old = conn.execute("SELECT digest,provider FROM requests WHERE request_key=?", (request_key,)).fetchone()
            if old:
                if old["provider"] != "pair":
                    raise InputError("request_key conflict", code="request_key_conflict")
                if old["digest"] != digest:
                    if not legacy:
                        raise InputError("request_key conflict", code="request_key_conflict")
                    prior = _fingerprint({p: self._validate(p, legacy[p], request_key)[1] for p in PAIR_PROVIDERS})
                    prior = _fingerprint({"discussion": discussion_step, "pair": _routed_digest(prior, assignment)})
                    if old["digest"] != prior:
                        raise InputError("request_key conflict", code="request_key_conflict")
            else:
                if discussion_step is None:
                    for text in tasks.values():
                        _recipient(text, "pair")
                # The parent occupies the ordinary request namespace too. A
                # previous single-submit client cannot spend the same key again.
                if after_key is not None:
                    reason = self._accept_opening(conn, assignment, after_key, topic_digest, approval, require_exchange, equivalent)
                    if reason:
                        return {"stop_reason": reason, "dispatched": False, "review_required": True}
                batch = uuid.uuid4().hex
                if paths:
                    tasks = {p: lanes.prompt(paths[p], tasks[p]) for p in PAIR_PROVIDERS}
                    for text in tasks.values():
                        task_size(text)
                if assignment is not None:
                    # An exact file format takes precedence over a general perspective.
                    profile = None if paths else assignment.get("profile")
                    if discussion_step is not None:
                        tasks = {p: discussion.compact_prompt(t) for p, t in tasks.items()}
                    tasks = {p: _assigned_text(p, roles[p], tasks[p], profile) for p in PAIR_PROVIDERS}
                    conn.execute("INSERT INTO work_assignments(request_key,assignment,after_key) VALUES (?,?,?)",
                                 (request_key, _canonical(assignment), after_key))
                conn.execute("INSERT INTO requests VALUES (?,?,?,'pair','pair_registered',NULL,NULL)",
                             (request_key, digest, batch))
                for p in PAIR_PROVIDERS:
                    key, ident = f"pair-{batch}-{p}", uuid.uuid4().hex
                    conn.execute("INSERT INTO requests VALUES (?,?,?,?,'dispatching',NULL,NULL)",
                                 (key, _routed_digest(validated[p][1], assignment), ident, p))
                    conn.execute("INSERT INTO pair_members(batch_id,provider,request_key) VALUES(?,?,?)",
                                 (batch, p, key))
                    if discussion_step is not None and after_key is None:
                        conn.execute("INSERT INTO discussion_points(request_key,topic_digest) VALUES (?,?)",
                                     (key, topic_digest))
                    if paths:
                        conn.execute("INSERT INTO development_files(task_id,relative_path) VALUES (?,?)",
                                     (ident, paths[p]))
                    collab_perf.mark(conn, p, ident, "start", task=tasks[p], context="")
                    jobs[p] = (key, ident)
        if jobs:
            self._start_pair(tasks, jobs, self._pair_slots if slots is None else slots)
        return {**self.snapshot(request_key), "replayed": old is not None}

    def _start_pair(self, tasks, jobs, slots):
        def run(provider, key, ident, slot):
            try:
                # Capacity can change since planning. Check only this leg, after
                # reservation, outside the ledger lock and off the peer's path.
                local = self.status(provider)["providers"][provider]
                reason = continuation.unavailable(local)
                if reason:
                    with self._db() as conn:
                        conn.execute("UPDATE requests SET status='not_submitted', reason=? "
                                     "WHERE request_key=? AND task_id=? AND status='dispatching'",
                                     (reason, key, ident))
                        collab_perf.mark(conn, provider, ident, "finish",
                                         outcome=collab_perf.outcome("not_submitted", reason))
                    return
                self._dispatch(provider, tasks[provider], key, ident)
            except Exception:
                # A lost receipt is uncertain. Never infer a local refusal.
                pass
            finally:
                slot.release()

        workers = []
        busy = []
        for provider, (key, ident) in jobs.items():
            slot = slots[provider]
            if not slot.acquire(blocking=False):
                busy.append((key, ident))
                continue
            try:
                worker = threading.Thread(target=run, args=(provider, key, ident, slot), daemon=True)
                worker.start()
            except Exception:
                slot.release()
                # Do not retry this reservation, even if no receipt is available.
                continue
            workers.append(worker)
        if busy:
            with self._db() as conn:
                conn.executemany("UPDATE requests SET status='not_submitted', reason='provider_busy' "
                                 "WHERE request_key=? AND task_id=? AND status='dispatching'", busy)
                for p, job in jobs.items():
                    if job in busy:
                        collab_perf.mark(conn, p, job[1], "finish", outcome="limited")
        # Leave time for the stdio server to flush a partial receipt at EOF.
        # A slow adapter retains its own slot and is not cancelled.
        deadline = time.monotonic() + 0.5
        for worker in workers:
            worker.join(max(0.0, deadline - time.monotonic()))

    @staticmethod
    def _batch_rows(conn, request_key):
        validate_request_key(request_key)
        parent = conn.execute("SELECT task_id,status FROM requests WHERE provider='pair' AND request_key=?",
                              (request_key,)).fetchone()
        if not parent:
            raise InputError("unknown pair", code="pair_not_found")
        rows = conn.execute("""SELECT r.request_key,r.task_id,r.provider,r.status,r.reason,
                                      m.review_ref,m.decision
                               FROM pair_members m JOIN requests r ON m.request_key=r.request_key
                               AND m.provider=r.provider WHERE m.batch_id=?""", (parent["task_id"],)).fetchall()
        members = {r["provider"]: dict(r) for r in rows}
        if set(members) != set(PAIR_PROVIDERS):
            raise InputError("invalid pair")
        return parent["status"], members

    @staticmethod
    def _expiry_stage(conn, row, *, ordered_first=False):
        """Expose only original request keys and receipt state, never bodies or review references."""
        key, provider = row["request_key"], row["provider"]

        def member(name, original):
            item = _expiry_item(conn, name, original)
            if not item:
                return dict(provider=name, status="submission_uncertain")
            return {k: v for k, v in item.items() if k not in ("task_id", "job_id")}

        if provider in PAIR_PROVIDERS:
            reply = member(provider, key)
            if ordered_first and reply["status"] == "succeeded" and not reply["read_pending"]:
                # A successful process receipt can outlive the evidence used
                # for a handoff. Do not expose tickets, digests or answer text.
                ready = bool(row["review_ref"])
                if row["chain_plan"] is not None:
                    ready = ready and bool(row["original"])
                elif provider == "grok":
                    ready = ready and bool(row["reviewed_digest"])
                if row["recipient_ok"] == 0 or not ready:
                    reply.update(state="blocked", needs_fresh_read=row["recipient_ok"] != 0)
        elif provider == "pair" and row["status"] in ("pair_registered", "completed"):
            batch = row["task_id"]
            members = {}
            for name in PAIR_PROVIDERS:
                link = conn.execute("""SELECT request_key,decision FROM pair_members
                    WHERE batch_id=? AND provider=?""", (batch, name)).fetchone()
                if not link or link["request_key"] != f"pair-{batch}-{name}":
                    members[name] = dict(provider=name, status="submission_uncertain")
                    continue
                item = member(name, link["request_key"])
                # Historical decisions still bind an existing exchange. A later
                # receipt conflict blocks reuse, not recovery of that exchange.
                if row["status"] == "completed" and link["decision"] in ("accepted", "rejected"):
                    item["decision"] = link["decision"]
                members[name] = item
            reply = dict(status=row["status"], request_key=key, members=members)
        else:
            raise InputError("unknown receipt", code="request_key_conflict")
        return {**reply, **continuation.guidance(reply, after_expiry=True)}

    def _expiry_snapshot(self, key, *, ordered=False):
        """Follow at most one registered successor, within a single read-only snapshot."""
        validate_request_key(key)
        with self._read_db(timeout=2) as conn:
            def record(original):
                return conn.execute("""SELECT r.request_key,r.provider,r.task_id,r.status,
                        w.assignment,w.after_key,w.review_ref,t.chain_plan,t.original,
                        g.recipient_ok,g.reviewed_digest
                    FROM requests r LEFT JOIN work_assignments w USING(request_key)
                    LEFT JOIN relay_receipts t USING(request_key)
                    LEFT JOIN resume_guards g USING(request_key)
                    WHERE r.request_key=?""", (original,)).fetchone()

            root = record(key)
            if not root:
                reply = {"status": "not_found"}
                return {**reply, **continuation.guidance(reply, after_expiry=True)}
            # Mail has its own binding and redaction rules. A pair member is
            # never treated as an independent workflow.
            if (conn.execute("SELECT 1 FROM pair_members WHERE request_key=?", (key,)).fetchone()
                    or (conn.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name='mail_turns'").fetchone()
                        and conn.execute("SELECT 1 FROM mail_turns WHERE client_key=?", (key,)).fetchone())):
                raise InputError("use original workflow", code="invalid_assignment")
            assignment = json.loads(root["assignment"]) if root["assignment"] else None
            if assignment is not None:
                _roles(assignment)
            if ordered and (not assignment or assignment["sequence"] != "grok_first"
                            or root["provider"] != "grok" or root["after_key"] is not None
                            or root["chain_plan"] is not None):
                raise InputError("not an ordinary ordered root", code="invalid_assignment")
            link = conn.execute("SELECT request_key FROM work_assignments WHERE after_key=?", (key,)).fetchone()
            first = (not link and root["after_key"] is None and assignment is not None
                     and assignment["sequence"] == root["provider"] + "_first")
            reply = self._expiry_stage(conn, root, ordered_first=first)
            if not link:
                return reply
            # A later stage exists only by a durable link. Do not guess its
            # key or look for a recent task with similar text.
            child = record(link["request_key"])
            valid = (root["after_key"] is None and child and assignment
                     and root["assignment"] == child["assignment"] and child["after_key"] == key)
            if valid and root["provider"] == "pair":
                valid = (root["status"] == "completed" and child["provider"] == "pair"
                         and child["request_key"] == discussion.exchange_key(key)
                         and all(m.get("decision") == "accepted" and m.get("request_key") and conn.execute(
                             "SELECT 1 FROM discussion_points WHERE request_key=?", (m["request_key"],)
                         ).fetchone() for m in reply["members"].values()))
            elif valid:
                valid = (assignment["providers"] == [root["provider"], child["provider"]]
                         and (root["chain_plan"] is None or child["request_key"] ==
                              "handoff-" + hashlib.sha256(key.encode()).hexdigest()[:40]))
            if valid:
                reply["successor"] = self._expiry_stage(conn, child)
            else:
                reply["successor"] = {"status": "submission_uncertain", "resubmit": False}
            # This stage was already used. Do not suggest reviewing it for
            # a second handoff, even if the successor record is damaged.
            reply["continuation"]["review"] = []
            return reply

    def snapshot(self, request_key: str, *, after_expiry: bool = False) -> dict:
        """Read only the last saved receipts, without adapter calls or output."""
        if type(after_expiry) is not bool:
            raise InputError("invalid expiry mode")
        if after_expiry:
            return self._expiry_snapshot(request_key)
        with self._read_db(timeout=2) as conn:
            state, members = self._batch_rows(conn, request_key)
            assignment = self._assignment(conn, request_key)
            for member in members.values():
                self._attach_mode(conn, member)
        for item in members.values():
            item.pop("review_ref")
            if item["status"] == "dispatching":
                item["status"] = "submission_uncertain"
        reply = {"status": state, "members": members, "refreshed": False, **assignment}
        return {**reply, **continuation.guidance(reply)}

    def review_and_finish(self, request_key: str, claude_decision: str, grok_decision: str,
                          claude_ref=None, grok_ref=None) -> dict:
        """Record the caller's explicit content decisions, not a provider attestation."""
        reviews = {"claude": (claude_decision, claude_ref), "grok": (grok_decision, grok_ref)}
        with self._db() as conn:
            conn.execute("BEGIN IMMEDIATE")
            state, members = self._batch_rows(conn, request_key)
            if claude_decision == grok_decision == "rejected":
                raise InputError("no accepted content", code="no_accepted_content")
            for provider, (decision, ref) in reviews.items():
                item = members[provider]
                if decision not in ("accepted", "rejected"):
                    raise InputError("invalid review")
                if item["status"] not in REVIEWABLE:
                    raise InputError("unfinished review", code="pair_unsettled")
                if state == "completed" and item["decision"] != decision:
                    raise InputError("conflicting review", code="review_conflict")
                if decision == "accepted":
                    if item["status"] != "succeeded":
                        raise InputError("member did not succeed", code="review_ineligible")
                    if not isinstance(ref, str) or not ref:
                        raise InputError("missing result reference", code="review_ref_invalid")
                    if state != "completed" and conn.execute(
                            "SELECT 1 FROM result_reads WHERE request_key=?", (item["request_key"],)).fetchone():
                        raise InputError("pending result read", code="review_ref_stale")
                    if ref != item["review_ref"] or not _owns_job(
                            conn, item["request_key"], provider, completed_replay=state == "completed"):
                        raise InputError("stale result reference", code="review_ref_stale")
                    plan = conn.execute("SELECT review_ref FROM development_files WHERE task_id=?",
                                        (item["task_id"],)).fetchone()
                    if plan is not None and plan["review_ref"] != ref:
                        raise InputError("file not staged", code="review_ineligible")
                elif ref is not None:
                    raise InputError("unexpected result reference", code="review_ref_invalid")
            if state == "pair_registered":
                for p, (decision, _) in reviews.items():
                    collab_perf.mark(conn, p, members[p]["task_id"], "review")
                    conn.execute("UPDATE pair_members SET decision=? WHERE request_key=?",
                                 (decision, members[p]["request_key"]))
                conn.execute("UPDATE requests SET status='completed' WHERE request_key=?", (request_key,))
            elif state != "completed":
                raise InputError("invalid pair")
        return {"status": "completed", "replayed": state == "completed", "scope": "content_only",
                "decisions": {p: decision for p, (decision, _) in reviews.items()}}

    def result(self, provider: str, request_key: str, *, _recover_only=False, _mailbox=False) -> dict:
        """Query the original job without resubmitting and return available text.

        Provider adapters must retain output and never dispatch from poll(job_id).
        Polling can reconcile local records. This method updates job state and
        may replace a review reference, but never stores output text.
        """
        if provider not in ("claude", "grok"):
            raise InputError("unsupported provider")
        token = uuid.uuid4().hex

        def register_read(conn):
            conn.execute("INSERT OR REPLACE INTO result_reads VALUES (?, ?)", (request_key, token))
            conn.execute("DELETE FROM mailbox_checks WHERE request_key=?", (request_key,))
            return _owns_job(conn, request_key, provider, current)

        bound = None
        if _mailbox and not _recover_only:
            # Revalidate every prior message, but look up its binding and claim
            # the observation together. Never keep this lock during a poll.
            validate_request_key(request_key)
            with self._db() as conn:
                conn.execute("BEGIN IMMEDIATE")
                current = self._get_from(conn, request_key)
                if (current.get("provider") == provider and current.get("job_id")
                        and current.get("status") != "not_submitted"
                        and current.get("reason") != _RECEIPT_CONFLICT):
                    bound = register_read(conn)
        else:
            current = self.get(request_key)
        if current.get("status") == "not_found":
            return current
        if current.get("provider") != provider:
            raise InputError("provider does not match request", code="provider_mismatch")
        if current.get("status") == "not_submitted":
            return current
        if current.get("reason") == _RECEIPT_CONFLICT:
            return _result_unavailable(current, "provider_state_inconsistent")
        adapter = self.adapters.get(provider)
        if not current.get("job_id") and current.get("status") == "submission_uncertain":
            # An adapter can have durably recorded an original job after the
            # coordinator reserved task_id but before it received job_id.
            # Resolve only through the adapter's read-only lookup; never call
            # submit or infer that a missing record means no dispatch occurred.
            find_job = getattr(adapter, "find_job", None) if adapter is not None else None
            if callable(find_job):
                try:
                    recovered = find_job(current["task_id"])
                except Exception:
                    recovered = None
                if _valid_job_id(recovered):
                    with self._db() as conn:
                        conn.execute("BEGIN IMMEDIATE")
                        conflict = _job_taken(conn, provider, recovered, current["task_id"])
                        if conflict or not conn.execute(
                                "UPDATE requests SET job_id = ?, status = 'submission_uncertain' "
                                "WHERE request_key = ? AND provider = ? AND task_id = ? AND job_id IS NULL "
                                "AND status IN ('dispatching', 'submission_uncertain') AND reason IS NOT ?",
                                (recovered, request_key, provider, current["task_id"], _RECEIPT_CONFLICT)).rowcount:
                            _check_late_receipt(conn, request_key, provider, current["task_id"], recovered,
                                                conflict=conflict)
                    # A concurrent submit/poll may have updated the record;
                    # use the ledger's actual value, never overwrite it here.
                    current = self.get(request_key)
        if current["status"] == "not_submitted" or (
                current.get("job_id") is None and current["status"] == "submission_uncertain"):
            return current

        # Register before polling. A new read replaces a crashed reader too.
        # Claim the token in the same transaction as recording the result or
        # invalidating a receipt, so late responses can do neither.
        if bound is None:
            with self._db() as conn:
                if _recover_only:
                    # An inspection must not replace a live read, rotate a review
                    # already obtained by the host or read behind an existing child.
                    conn.execute("BEGIN IMMEDIATE")
                    if not conn.execute("""SELECT 1 FROM requests WHERE request_key=?
                            AND status IN ('queued','running','submission_uncertain')
                            AND NOT EXISTS (SELECT 1 FROM result_reads WHERE request_key=?)
                            AND NOT EXISTS (SELECT 1 FROM work_assignments WHERE after_key=?)""",
                            (request_key, request_key, request_key)).fetchone():
                        return current
                bound = register_read(conn)

        def claim_read(conn):
            return conn.execute("DELETE FROM result_reads WHERE request_key=? AND token=?",
                                (request_key, token)).rowcount == 1

        def superseded(conn):
            row = conn.execute("SELECT status,reason FROM requests WHERE request_key=?",
                               (request_key,)).fetchone()
            latest = {**current, **dict(row)}
            if latest["status"] in REVIEWABLE - {"succeeded"}:
                return {**latest, "poll_error": "provider_state_inconsistent"}
            return _result_unavailable(latest, "provider_state_inconsistent")

        def unavailable(reason):
            with self._db() as conn:
                if not claim_read(conn):
                    return superseded(conn)
                _revoke_review(conn, request_key)
            return _result_unavailable(current, reason)

        if not bound:
            return unavailable("provider_state_inconsistent")
        poll = getattr(adapter, "poll", None) if adapter is not None else None
        if not callable(poll):
            return unavailable("adapter_unavailable")
        reason = "adapter_error"
        try:
            read_start = time.perf_counter_ns()
            response = poll(current["job_id"])
            read_ms = (time.perf_counter_ns() - read_start) // 1_000_000
            valid = REVIEWABLE | {"queued", "running", "submission_uncertain"}
            if not isinstance(response, dict) or response.get("status") not in valid:
                raise ValueError("invalid response")
            # Some legacy adapters do not echo the ID. An explicit ID must
            # match the original job before we accept any text or evidence.
            if (not _matches_request(response, provider, current["task_id"], request_key)
                    or response.get("job_id", current["job_id"]) != current["job_id"]):
                reason = "provider_state_inconsistent"
                raise ValueError("mismatched job")
            observed = response["status"]
            # A generic later not-submitted response cannot prove that the
            # original receipt did not represent a real provider request.
            abort_reason = None
            if observed == "not_submitted" and provider == "grok":
                candidate = response.get("reason")
            elif (provider == "claude" and observed == "failed"
                  and response.get("error") == "worker_setup_failed"):
                candidate = "worker_unavailable"
            else:
                candidate = None
            if candidate and _proved_prelaunch_abort(provider, adapter, current["task_id"], current["job_id"], candidate):
                observed, abort_reason = "not_submitted", candidate
            elif observed == "not_submitted":
                observed = "submission_uncertain"
            if observed == "succeeded" and not isinstance(response.get("output"), str):
                reason = "incomplete_result"
                raise ValueError("missing output")
            if "output" in response:
                if not isinstance(response["output"], str):
                    raise ValueError("invalid output")
                # JSON escape sequences can produce isolated surrogate code
                # points even after the wire bytes were decoded strictly.
                response["output"].encode("utf-8")
            if "truncated" in response and type(response["truncated"]) is not bool:
                raise ValueError("invalid truncation flag")
            if response.get("error") is not None and not isinstance(response["error"], str):
                raise ValueError("invalid error code")
            truncated_success = observed == "succeeded" and response.get("truncated") is True
            if truncated_success:
                # The process may have completed, but its body was truncated;
                # record it as incomplete and never present it as final.
                observed = "incomplete"
            elif observed == "succeeded":
                # A successful local process can still have no usable answer.
                content = response.get("content_status")
                if content in ("incomplete", "refused"):
                    observed = content
                elif (content is not None or not response["output"].strip()
                      or response.get("output_kind", "final") != "final"
                      or not _compatible_success_exit(response)):
                    observed = "incomplete"
        except Exception:
            # Never expose exception text (which might contain credentials).
            return unavailable(reason)
        # Policy scans can inspect the complete response. Never keep a write
        # transaction open while scanning or consulting adapter configuration.
        mail_candidate = _mailbox and observed == "succeeded" and _mail_eligible(provider, adapter, response)
        terminals = REVIEWABLE
        with self._db() as conn:
            if not claim_read(conn):
                return superseded(conn)
            if not _owns_job(conn, request_key, provider, current):
                _revoke_review(conn, request_key)
                return _result_unavailable(current, "provider_state_inconsistent")
            # A late stale poll must not overwrite any terminal result.
            conn.execute("UPDATE requests SET status = ?, reason = CASE WHEN ? THEN 'truncated_output' "
                         "WHEN ? THEN ? WHEN ? THEN NULL ELSE reason END "
                         "WHERE request_key = ? AND provider = ? AND task_id = ? AND job_id = ? "
                         "AND status IN ('queued', 'running', 'submission_uncertain')",
                         (observed, truncated_success, observed == "not_submitted", abort_reason,
                          observed == "succeeded", request_key, provider, current["task_id"], current["job_id"]))
            persisted = conn.execute("SELECT status, reason FROM requests WHERE request_key = ?", (request_key,)).fetchone()
            actual = persisted["status"]
            collab_perf.mark(conn, provider, current["task_id"], "read")
            if actual == observed and actual in ("queued", "running"):
                collab_perf.mark(conn, provider, current["task_id"], actual)
            usage = {}
            if actual == observed and actual in terminals:
                if (actual == "succeeded" and response.get("job_id") == current["job_id"]
                        and response.get("local_exit_confirmed") is True
                        and response.get("error") in (None, "")
                        and response.get("release_basis") != "operator_confirmed"):
                    usage = collab_perf.clean_usage(response.get("token_usage"))
                if current.get("status") != actual or usage:
                    collab_perf.mark(conn, provider, current["task_id"], "finish",
                                     outcome=collab_perf.outcome(observed, response.get("error")), usage=usage,
                                     output=response.get("output") if actual == "succeeded" else None,
                                     fetch_ms=read_ms if actual == "succeeded" else None)
            flags = (collab_perf.warnings(conn, provider, current["task_id"])
                     if actual == observed == "succeeded" else [])
            current["reason"] = persisted["reason"]
            was_truncated = actual == "incomplete" and persisted["reason"] == "truncated_output"
            # Only a fresh complete result can mint a content-review reference.
            # Never expose the reference in submission or snapshot responses.
            review_ref = None
            point_available = None
            handoff_issue = None
            mail_ready = False
            if (actual == observed == "succeeded" and response["output"].strip()
                    and response.get("local_exit_confirmed") is True
                    and response.get("error") in (None, "") and response.get("release_basis") != "operator_confirmed"):
                ticket = uuid.uuid4().hex
                if mail_candidate:
                    conn.execute("INSERT INTO mailbox_checks VALUES (?,?)", (request_key, token))
                    mail_ready = True
                if conn.execute("UPDATE pair_members SET review_ref=? WHERE request_key=? AND decision IS NULL",
                                (ticket, request_key)).rowcount:
                    review_ref = ticket
                    if conn.execute("SELECT 1 FROM discussion_points WHERE request_key=?", (request_key,)).fetchone():
                        point = _opening_point(ticket, response)
                        point_available = point is not None
                        conn.execute("UPDATE discussion_points SET point_digest=? WHERE request_key=?",
                                     (point, request_key))
                        if point_available:
                            bundle = _bundle(ticket, discussion.point(response["output"]),
                                             discussion.evidence(response["output"]))
                            conn.execute("INSERT OR REPLACE INTO relay_receipts(request_key,bundle) VALUES (?,?)",
                                         (request_key, bundle))
                route = current.get("assignment", {})
                ordered_first = route.get("sequence") == provider + "_first"
                if ordered_first:
                    handoff_issue = _handoff_issue(response)
                if handoff_issue:
                    # A later contradictory read invalidates the older ticket
                    # for both ordinary after_ref and automatic continuation.
                    _revoke_review(conn, request_key)
                elif (ordered_first and
                        conn.execute("""UPDATE work_assignments SET review_ref=? WHERE request_key=?
                            AND NOT EXISTS (SELECT 1 FROM work_assignments WHERE after_key=?)""",
                                     (ticket, request_key, request_key)).rowcount):
                    review_ref = ticket
                    if conn.execute("SELECT 1 FROM relay_receipts WHERE request_key=? AND chain_plan IS NOT NULL",
                                    (request_key,)).fetchone():
                        point_available = _opening_point(ticket, response) is not None
                        original = _fingerprint([ticket, response["output"]]) if point_available else None
                        conn.execute("UPDATE relay_receipts SET original=? WHERE request_key=?", (original, request_key))
                    elif provider == "grok":
                        digest = _resume_digest(request_key, current, ticket, response)
                        conn.execute("INSERT OR IGNORE INTO resume_guards(request_key) VALUES (?)", (request_key,))
                        conn.execute("UPDATE resume_guards SET reviewed_digest=? WHERE request_key=?",
                                     (digest, request_key))
            elif actual == "succeeded":
                _revoke_review(conn, request_key)
        if actual != observed and actual in terminals:
            if actual == "succeeded":
                return _result_unavailable({**current, "status": actual}, "provider_state_inconsistent")
            if was_truncated:
                return _result_unavailable({**current, "status": actual, "execution_status": "succeeded", "truncated": True}, "provider_state_inconsistent")
            return {**current, "status": actual, "poll_error": "provider_state_inconsistent"}
        result = {**current, "status": actual}
        if flags:
            result["performance_warnings"] = flags
        if usage:
            result["token_usage"] = usage
        if mail_ready:
            result["_mail_token"] = token
        if handoff_issue:
            result["handoff_issue"] = handoff_issue
        if review_ref is not None:
            result["review_ref"] = review_ref
        if point_available is not None:
            result["point_available"] = point_available
            if point_available:
                result["evidence_count"] = len(discussion.evidence(response["output"]))
        if was_truncated:
            result.update(reason="truncated_output", execution_status="succeeded", truncated=True)
        elif response.get("truncated") is True:
            result["truncated"] = True
        if "output" in response:
            result["output"] = response["output"]
            result["output_kind"] = "final" if actual == "succeeded" else "partial"
        if type(response.get("local_exit_confirmed")) is bool:
            # Local exit is not proof of the remote result or non-submission.
            result["local_exit_confirmed"] = (response["local_exit_confirmed"] and
                response.get("error") not in EXIT_UNCONFIRMED and
                response.get("release_basis") != "operator_confirmed")
        if response.get("error") == "operator_released" and response.get("release_basis") == "operator_confirmed":
            # A user assertion must not be represented as observed process exit.
            result["release_basis"] = "operator_confirmed"
        if type(response.get("inspection_metadata_unverified")) is bool:
            result["inspection_metadata_unverified"] = response["inspection_metadata_unverified"]
        error = response.get("error")
        # Only accept known fixed codes, never arbitrary provider diagnostics.
        if isinstance(error, str) and error in POLL_ERRORS:
            result["error"] = error
        inspection_reason = response.get("inspection_reason")
        if (provider == "grok" and actual == "failed" and
                error == "unexpected_or_unknown_extensions" and
                isinstance(inspection_reason, str) and inspection_reason in INSPECTION_REASONS):
            result["inspection_reason"] = inspection_reason
        # Raw provider metadata can contain paths or credentials. Return a
        # deliberately small set of primitive verification fields only.
        quality = response.get("quality_verification")
        if isinstance(quality, dict):
            # Legacy successes may lack an exit field. An explicitly
            # contradicted exit or incomplete body cannot attest a match.
            complete = (actual == "succeeded" and bool(response["output"].strip())
                        and response.get("error") in (None, "")
                        and response.get("local_exit_confirmed", True) is True
                        and response.get("release_basis") != "operator_confirmed")
            safe = {}
            if provider == "grok":
                safe = _grok_client_quality_projection(
                    quality, complete_success=complete and response.get("truncated") is False)
            if provider == "claude":
                # The current CLI JSON does not attest the effort used for
                # the response; adapter claims cannot promote it to verified.
                safe["verified"] = False
                safe["effort_verified"] = False
                safe["model_usage_matches_requested"] = None
                # Never pass through an untrusted or contradictory source.
                safe["evidence_source"] = "not_verified"
                client_status = quality.get("client_evidence_status")
                cleanup = quality.get("session_cleanup")
                if client_status in ("matched", "unavailable", "disabled", "pending") and cleanup in ("deletion_requested", "retained", "not_attempted", "unconfirmed"):
                    if client_status == "matched" and (not complete or quality.get("client_model_matches_requested") is not True
                                                       or quality.get("client_effort_matches_requested") is not True
                                                       or cleanup != "deletion_requested"):
                        client_status = "unavailable"
                    safe["client_evidence_status"] = client_status
                    safe["session_cleanup"] = cleanup
                    for key in ("client_model_matches_requested", "client_effort_matches_requested"):
                        safe[key] = True if client_status == "matched" and quality.get(key) is True else None
                    safe["server_effort_verified"] = False
            if provider == "claude" and "model_usage_matches_requested" in quality:
                model = quality.get("recorded_model")
                valid_model_evidence = (complete and quality["model_usage_matches_requested"] is True
                        and quality.get("evidence_source") == "cli_result_model_usage"
                        and isinstance(model, str) and bool(re.fullmatch(r"claude-[A-Za-z0-9][A-Za-z0-9._-]{0,89}", model))
                        and not _TOKEN_IN_MODEL.search(model))
                safe["model_usage_matches_requested"] = True if valid_model_evidence else None
                if valid_model_evidence:
                    safe["recorded_model"] = model
                    safe["evidence_source"] = "cli_result_model_usage"
            safe["reported_by_adapter"] = True
            safe["independently_verified_by_coordinator"] = False
            result["quality_verification"] = safe
        elif actual == "succeeded":
            result["quality_verification"] = {"verified": False, "evidence_source": "not_verified"}
            if provider == "claude":
                result["quality_verification"].update(model_usage_matches_requested=None,
                                                       effort_verified=False)
        if review_ref:
            try:
                staged = self._stage_result(result)
                if staged is not None:
                    result["file"] = staged
            except Exception:
                # A preview can fail independently of the original receipt.
                result["file"] = {"ok": False, "error": "staging_unavailable"}
            if "file" in result and not result["file"]["ok"]:
                result.pop("review_ref", None)
        return result

    def _stage_result(self, result):
        # No filename ever comes from model output. Keep plaintext out of the
        # coordinator DB, and never derive a file from partial output.
        tid, provider, ticket = result["task_id"], result["provider"], result["review_ref"]
        with self._read_db(timeout=2) as conn:
            plan = conn.execute("SELECT relative_path FROM development_files WHERE task_id=?", (tid,)).fetchone()
        if plan is None:
            return None
        if not result.get("local_exit_confirmed") or result.get("output_kind") != "final":
            return {"ok": False, "error": "incomplete_result"}
        try:
            fingerprint = lanes.fingerprint(result["output"])
        except ValueError:
            return {"ok": False, "error": "invalid_file_block"}
        # Bind immutable bytes under the current ticket before publication.
        # A crash is recoverable by reading the same result. A different
        # answer for an already bound task must never displace its file.
        guard = """ WHERE task_id=? AND relative_path=? AND EXISTS
                     (SELECT 1 FROM pair_members m JOIN requests r USING(request_key)
                      WHERE r.task_id=? AND r.status='succeeded' AND m.review_ref=? AND m.decision IS NULL)"""
        binding = (tid, plan[0], tid, ticket, fingerprint)
        with self._db() as conn:
            if not conn.execute("UPDATE development_files SET sha256=?, review_ref=NULL" + guard
                                + " AND (sha256 IS NULL OR sha256=?)", (fingerprint, *binding)).rowcount:
                return {"ok": False, "error": "stale_or_conflicting_result"}
        staged = lanes.stage(Path(self.path).parent, tid, provider, plan[0], result["output"])
        if staged["ok"]:
            with self._db() as conn:
                if staged["sha256"] != fingerprint or not conn.execute(
                        "UPDATE development_files SET review_ref=?" + guard + " AND sha256=?",
                        (ticket, *binding)).rowcount:
                    return {"ok": False, "error": "review_ref_stale"}
        return staged

    def workspace(self, request_key):
        """Recheck existing staged files only. Never rotate a review receipt."""
        plan = self._workspace_plan(request_key)
        if plan is not None:
            batch, files, _ = plan
            preview = lanes.assemble(Path(self.path).parent, batch, files)
            if not preview["ok"] or plan == self._workspace_plan(request_key):
                return preview
        return {"ok": False, "error": "files_not_ready"}

    def _workspace_plan(self, request_key):
        with self._read_db(timeout=2) as conn:
            _, members = self._batch_rows(conn, request_key)
            batch = conn.execute("SELECT task_id FROM requests WHERE request_key=?", (request_key,)).fetchone()[0]
            files = []
            for provider in PAIR_PROVIDERS:
                item = members[provider]
                plan = conn.execute("SELECT * FROM development_files WHERE task_id=?", (item["task_id"],)).fetchone()
                if plan is None:
                    raise InputError("not a file pair", code="not_development")
                if (item["status"] != "succeeded" or item["decision"] == "rejected"
                        or not item["review_ref"] or item["review_ref"] != plan["review_ref"]
                        or not _owns_job(conn, item["request_key"], provider)):
                    return None
                files.append(dict(ok=True, task_id=item["task_id"], provider=provider,
                                  location=f"dev/{item['task_id']}/{provider}/{plan['relative_path']}",
                                  relative_path=plan["relative_path"], sha256=plan["sha256"]))
        return batch, files, [members[p]["review_ref"] for p in PAIR_PROVIDERS]

    def _event_jobs(self, key):
        """Return verified member bindings and whether any receipt is unresolved."""
        validate_request_key(key)
        with self._read_db(timeout=2) as conn:
            parent = conn.execute("SELECT provider FROM requests WHERE request_key=?", (key,)).fetchone()
            if not parent:
                raise InputError("unknown request", code="request_not_found")
            if parent["provider"] == "pair":
                _, members = self._batch_rows(conn, key)
                keys = [item["request_key"] for item in members.values()]
            else:
                keys = [key]
            bindings = {}
            pending = False
            for member in keys:
                item = conn.execute("SELECT * FROM requests WHERE request_key=?", (member,)).fetchone()
                if item["status"] == "not_submitted":
                    continue
                p = item["provider"]
                if p not in PAIR_PROVIDERS or not _owns_job(conn, member, p, item):
                    pending = True
                    continue
                bindings[p] = (member, item["task_id"], item["job_id"])
            return bindings, pending

    def wait(self, request_key, after=0, seconds=0):
        if (type(after) is not int or not 0 <= after < 2**63 or
                type(seconds) is not int or not 0 <= seconds <= 45):
            raise InputError("invalid cursor or timeout")
        bindings, pending = self._event_jobs(request_key)
        empty = {"events": [], "cursor": after, "timed_out": False}
        unresolved = {**empty, "error": "receipt_pending"}
        if not bindings:
            return unresolved if pending else {**empty, "error": "not_submitted"}
        jobs = {p: job for p, (_, _, job) in bindings.items()}
        try:
            hints = {}
            if seconds and not pending:
                try:
                    with self._read_db(timeout=0.05) as db:
                        estimates = []
                        for p, (_, ident, _) in bindings.items():
                            row = db.execute("SELECT kind, started FROM collab_timing_v1 WHERE stamp=?",
                                             (collab_perf._stamp(p, ident),)).fetchone()
                            if not row:
                                break
                            age = (collab_perf._ms() - row[1]) / 1000
                            estimate = collab_perf.estimate(db, p, row[0])
                            if not estimate or age < 0:
                                break
                            estimates.append(estimate / 1000 - age)
                        else:
                            target = min(estimates)
                            hints["cadence"] = lambda elapsed: collab_perf.cadence(target - elapsed, 0.5)
                except (OSError, sqlite3.Error, TypeError, ValueError):
                    pass
            response = completion.events(Path(self.path).parent, jobs, after, 0 if pending else seconds, **hints)
        except Exception:
            return unresolved if pending else {**empty, "error": "notification_unavailable"}
        if self._event_jobs(request_key) != (bindings, pending):
            return unresolved
        if pending:
            # The missing receipt may own an earlier event. Preview the peer
            # without consuming either notice from the ordered pair stream.
            if response["events"]:
                unresolved["partial_events"] = response["events"]
            return unresolved
        return response
