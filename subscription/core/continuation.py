"""Derive next steps from local observations. No permissions, jobs or review decisions."""

from __future__ import annotations


def observation(value: object) -> dict:
    """Allowlist local adapter observations, never infer authentication or execution."""
    if not isinstance(value, dict):
        return {"probe_failed": True}
    safe = {}
    for key in ("configured", "ready", "loggedIn"):
        if type(value.get(key)) is bool:
            safe[key] = value[key]
        elif key in value and not (key == "ready" and value[key] is None):
            return {"probe_failed": True}
    method = value.get("authMethod")
    if method in ("oauth", "claude.ai", "subscription", "cached_token", "api_key", "unknown"):
        safe["authMethod"] = method
    for key in ("local_active", "local_limit", "local_active_jobs", "local_max_concurrency",
                "local_available_slots", "local_observed_inflight", "local_uncertain", "local_finished_unresolved"):
        count = value.get(key)
        if type(count) is int and 0 <= count <= 1000:
            safe[key] = count
        elif key == "local_finished_unresolved" and type(count) is int and count > 1000:
            # An unbounded lifetime counter is not an occupied slot. Keep the
            # public count limit and still validate all actual capacity fields.
            continue
        elif key in value:
            return {"probe_failed": True}
    if value.get("official_quota_verified") is False:
        safe["official_quota_verified"] = False
    safe["reported_by_adapter"] = True
    return safe


def unavailable(observation: dict) -> str | None:
    """Local capacity is useful even when login and quota are unknown."""
    if observation.get("configured") is False or observation.get("setup_issue"):
        return "adapter_unavailable"
    if observation.get("loggedIn") is False:
        return "login_required"
    if observation.get("ready") is False:
        return "provider_unavailable"
    if observation.get("probe_failed"):
        return "status_unavailable"
    if observation.get("local_available_slots") == 0:
        return "provider_busy"
    for used, limit in (("local_active", "local_limit"), ("local_active_jobs", "local_max_concurrency")):
        if used in observation and limit in observation and observation[used] >= observation[limit]:
            return "provider_busy"
    return None


def _limitation(item: dict) -> str | None:
    status = item.get("status")
    if item.get("decision") == "rejected":
        return "rejected"
    if status in ("submission_uncertain", "result_unavailable", "not_found",
                  "failed", "not_submitted", "timed_out", "blocked", "cancelled",
                  "rate_limited", "incomplete", "refused"):
        # Specific diagnostics are on the original receipt. Never copy user or adapter strings.
        return status
    if item.get("poll_error") or item.get("error"):
        return "check_original"
    if status == "succeeded":
        if item.get("handoff_issue") in ("evidence_mismatch", "evidence_pending"):
            return item["handoff_issue"]
        if item.get("state") == "blocked" or item.get("point_available") is False:
            return "handoff_blocked"
        if item.get("local_exit_confirmed") is False or item.get("truncated"):
            return "incomplete"
        if item.get("file", {}).get("ok") is False:
            return "file_unavailable"
        if item.get("quality_verification", {}).get("client_evidence_status") == "mismatch":
            return "evidence_mismatch"
    return None


def guidance(reply: dict, *, after_expiry=False) -> dict:
    """Only provider labels and fixed codes. A skipped uncertain job still needs tracking."""
    skip, track, review = {}, [], []
    hint = {"host_action": "continue_independent", "skip": skip, "track_original": track,
            "review": review}
    if "providers" in reply:
        for name, observation in reply["providers"].items():
            if reason := unavailable(observation):
                skip[name] = reason
        hint["remaining"] = [name for name in reply["providers"] if name not in skip]
    elif reply.get("status") != "completed" or after_expiry:
        for name, item in reply.get("members", {reply.get("provider"): reply}).items():
            if name not in ("claude", "grok"):
                continue
            status = item.get("status")
            if after_expiry and reply.get("status") == "completed" and not (
                    item.get("read_pending") or item.get("status") == "submission_uncertain"):
                continue
            if after_expiry and item.get("read_pending"):
                skip[name] = "read_pending"
            elif reason := _limitation(item):
                skip[name] = reason
            elif status == "succeeded" and not item.get("decision"):
                review.append(name)
            if (status in ("queued", "running", "submission_uncertain", "result_unavailable")
                    or item.get("handoff_issue") == "evidence_pending"
                    or item.get("needs_fresh_read") or item.get("read_pending")):
                track.append(name)
    if after_expiry:
        # A host approval is external to the ledger. Even an absent receipt
        # is not evidence that a previous submission can safely be repeated.
        return {"after_expiry": True, "source": "ledger_only", "refreshed": False, "resubmit": False,
                "continue_independent": True, "continuation": hint}
    return {"continuation": hint} if skip else {}
