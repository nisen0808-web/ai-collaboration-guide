"""Minimal stdio MCP front end for the portable ledger.

The standalone entry point has no provider adapters. The main ai_team.py
entry point supplies them and uses a separate local state directory.
"""

from __future__ import annotations

import argparse
import json
import re
import sys
import threading
import time

from coordinator import MAX_TASK_UTF8_BYTES, PAIR_PROVIDERS, Coordinator, InputError


# A single task byte may occupy six JSON characters as a Unicode escape.
# Leave room for the key, JSON-RPC envelope and line terminator.
MAX_LINE_BYTES = 2 * 6 * MAX_TASK_UTF8_BYTES + 8192
_PAIR_KEY = {"type": "string", "minLength": 1, "maxLength": 200,
             "description": "Stable key for the pair. Do not include secrets or task text."}
_PAIR_TASK = {"type": "string", "minLength": 1, "maxLength": MAX_TASK_UTF8_BYTES,
              "description": "Independent, nonblank task text up to 100000 UTF-8 bytes."}
_DECISION = {"type": "string", "enum": ["accepted", "rejected"]}
_REF = {"type": "string", "pattern": "^[0-9a-f]{32}$",
        "description": ("Required for accepted only. Copy review_ref from this member's final collab_result. "
                        "Issuing a reference requires an observed local client exit.")}

TOOLS = [
    {"name": "collab_status", "description": "Show adapter configuration; not proof of login or billing.",
     "inputSchema": {"type": "object", "properties": {}, "additionalProperties": False}},
    {"name": "collab_submit", "description": "Reserve a request and ask its adapter to submit it once.",
     "inputSchema": {"type": "object", "properties": {
         "provider": {"type": "string", "enum": ["claude", "grok"]},
         "task": {"type": "string", "minLength": 1, "maxLength": 100000,
                  "description": "New tasks for either provider must also fit 100000 UTF-8 bytes; an existing matching request key can still replay its prior receipt."},
         "request_key": {"type": "string", "minLength": 1, "maxLength": 200}},
         "required": ["provider", "task", "request_key"], "additionalProperties": False}},
    {"name": "collab_submit_pair",
     "description": ("Submit two independent tasks once. Claude receives only claude_task and Grok only "
                     "grok_task. Matching replays read existing members. Inspect each member separately "
                     "and never resubmit an uncertain request."),
     "annotations": {"readOnlyHint": False, "destructiveHint": False, "idempotentHint": True, "openWorldHint": True},
     "inputSchema": {"type": "object", "properties": {
         "claude_task": _PAIR_TASK, "grok_task": _PAIR_TASK, "request_key": _PAIR_KEY,
         "independent": {"type": "boolean", "const": True}},
         "required": ["claude_task", "grok_task", "request_key", "independent"], "additionalProperties": False}},
    {"name": "collab_snapshot",
     "description": ("Read stored pair status without polling providers. It may be stale. Use each "
                     "member's provider and request_key with collab_result for current output."),
     "annotations": {"readOnlyHint": True, "openWorldHint": False},
     "inputSchema": {"type": "object", "properties": {"request_key": _PAIR_KEY},
                     "required": ["request_key"], "additionalProperties": False}},
    {"name": "collab_check", "description": "Read an existing request; never submit it again.",
     "inputSchema": {"type": "object", "properties": {"request_key": {"type": "string"}},
                     "required": ["request_key"], "additionalProperties": False}},
    {"name": "collab_result", "description": "Query the existing provider job and return available output without re-submitting.",
     "inputSchema": {"type": "object", "properties": {"provider": {"type": "string", "enum": ["claude", "grok"]},
         "request_key": {"type": "string"}}, "required": ["provider", "request_key"], "additionalProperties": False}},
    {"name": "collab_review_and_finish",
     "description": ("Finish a settled pair by recording both content decisions locally. At least one "
                     "member must be accepted. For each acceptance, supply the review_ref from the latest "
                     "final collab_result you reviewed. Omit refs for rejected members. Decisions do not "
                     "attest model identity, reasoning effort or billing."),
     "annotations": {"readOnlyHint": False, "destructiveHint": False, "idempotentHint": True, "openWorldHint": False},
     "inputSchema": {"type": "object", "properties": {
         "request_key": _PAIR_KEY, "claude_decision": _DECISION, "grok_decision": _DECISION,
         "claude_ref": _REF, "grok_ref": _REF},
         "required": ["request_key", "claude_decision", "grok_decision"], "additionalProperties": False}},
]


def _validate_pair_text(value: object, *, max_chars: int, max_bytes: int | None = None) -> None:
    if not isinstance(value, str) or not value.strip() or len(value) > max_chars:
        raise InputError("invalid pair text")
    try:
        size = len(value.encode("utf-8"))
    except UnicodeError:
        raise InputError("invalid pair text") from None
    if max_bytes is not None and size > max_bytes:
        raise InputError("task exceeds UTF-8 byte limit")


def _tool_call(core: Coordinator, name: str, arguments: dict, *, submit_slots=None) -> dict:
    if not isinstance(arguments, dict):
        raise InputError("arguments must be an object")
    if name == "collab_status" and not arguments:
        return core.status()
    if name == "collab_submit" and set(arguments) == {"provider", "task", "request_key"}:
        return core.submit(**arguments)
    if name in ("collab_submit_pair", "collab_snapshot", "collab_review_and_finish"):
        _validate_pair_text(arguments.get("request_key"), max_chars=200)
    if name == "collab_submit_pair" and set(arguments) == {"claude_task", "grok_task", "request_key", "independent"}:
        if arguments["independent"] is not True:
            raise InputError("pair tasks must be independent")
        for provider in PAIR_PROVIDERS:
            _validate_pair_text(arguments[f"{provider}_task"], max_chars=MAX_TASK_UTF8_BYTES,
                                max_bytes=MAX_TASK_UTF8_BYTES)
        return core.submit_pair(**arguments, slots=submit_slots)
    if name == "collab_snapshot" and set(arguments) == {"request_key"}:
        return core.snapshot(**arguments)
    if name == "collab_review_and_finish":
        expected = {"request_key", "claude_decision", "grok_decision"}
        for provider in PAIR_PROVIDERS:
            decision = arguments.get(f"{provider}_decision")
            if decision == "accepted":
                field = f"{provider}_ref"
                expected.add(field)
                ref = arguments.get(field)
                if not isinstance(ref, str) or not re.fullmatch(r"[0-9a-f]{32}", ref):
                    raise InputError("invalid review reference")
            elif decision != "rejected":
                raise InputError("invalid decision")
        if set(arguments) == expected and "accepted" in (arguments["claude_decision"], arguments["grok_decision"]):
            return core.review_and_finish(**arguments)
    if name == "collab_check" and set(arguments) == {"request_key"}:
        return core.get(**arguments)
    if name == "collab_result" and set(arguments) == {"provider", "request_key"}:
        return core.result(**arguments)
    raise InputError("unknown tool or invalid arguments")


def _valid_request(message: object) -> bool:
    return (isinstance(message, dict) and message.get("jsonrpc") == "2.0"
            and isinstance(message.get("method"), str)
            and ("id" not in message or type(message["id"]) in (str, int)))


def handle(core: Coordinator, message: object, *, submit_slots=None) -> dict | None:
    if not _valid_request(message):
        return {"jsonrpc": "2.0", "id": None, "error": {"code": -32600, "message": "Invalid Request"}}
    method = message["method"]
    if "id" not in message:
        return None
    request_id = message["id"]
    params = message.get("params", {})
    if not isinstance(params, dict):
        return {"jsonrpc": "2.0", "id": request_id, "error": {"code": -32602, "message": "Invalid params"}}
    try:
        if method == "initialize":
            requested = params.get("protocolVersion")
            supported = ("2024-11-05", "2025-03-26", "2025-06-18", "2025-11-25")
            result = {"protocolVersion": requested if requested in supported else "2025-03-26",
                      "capabilities": {"tools": {}},
                      "serverInfo": {"name": "local-collaboration", "version": "0.2.1"},
                      "instructions": ("Coordinate the user's task: perform substantive work yourself, "
                          "assign suitable independent work or verification to Claude and Grok, and retrieve "
                          "and assess their actual results. Share only task-relevant information, use a unique "
                          "request key for each task, and never automatically resubmit uncertain requests. "
                          "Use collab_submit_pair only for independent tasks. Read collab_snapshot with the "
                          "pair key and collab_result with each member key. Review actual final output before "
                          "accepting it via collab_review_and_finish. "
                          "If a provider is unavailable, continue feasible work and report the missing "
                          "collaboration; do not treat login, configuration, or a queued job as a verified result. "
                          "The user manages provider accounts and billing. Do not claim a particular model, "
                          "reasoning strength, billing channel, or execution unless supported by evidence.")}
        elif method == "ping":
            result = {}
        elif method == "tools/list":
            result = {"tools": TOOLS}
        elif method == "tools/call":
            output = _tool_call(core, params.get("name"), params.get("arguments", {}), submit_slots=submit_slots)
            result = {"content": [{"type": "text", "text": json.dumps(output, ensure_ascii=True)}],
                      "structuredContent": output, "isError": False}
        else:
            return {"jsonrpc": "2.0", "id": request_id, "error": {"code": -32601, "message": "Method not found"}}
    except InputError:
        result = {"content": [{"type": "text", "text": "Invalid request or conflicting request key."}], "isError": True}
    except Exception:
        # Never echo unknown exceptions, tasks, or local paths to the client.
        result = {"content": [{"type": "text", "text": "Operation failed; submission status may be uncertain."}], "isError": True}
    return {"jsonrpc": "2.0", "id": request_id, "result": result}


def _frames(stream):
    """Bound reads on the wire. Discard an oversized frame through its LF."""
    source = getattr(stream, "buffer", stream)
    if not hasattr(source, "readline"):
        yield from source  # In-process callers can supply pre-framed input.
        return
    while line := source.readline(MAX_LINE_BYTES + 1):
        if len(line) > MAX_LINE_BYTES:
            newline = b"\n" if isinstance(line, bytes) else "\n"
            while line and not line.endswith(newline):
                line = source.readline(MAX_LINE_BYTES + 1)
            yield None
        else:
            yield line


def _unique_fields(pairs):
    fields = {}
    for key, value in pairs:
        if key in fields:
            raise ValueError("Duplicate JSON field")
        fields[key] = value
    return fields


def _invalid_constant(_):
    raise ValueError("Invalid JSON number")


def serve(core: Coordinator, stdin, stdout, *, per_provider: int = 2, control_workers: int = 2) -> None:
    """Handle tool calls concurrently so one slow adapter cannot block status.

    Workers are bounded, in-process and daemonized, not durable provider jobs.
    On process death an existing dispatch reservation stays uncertain. This
    preview does not cancel or resubmit it. No worker may report receipt before
    its adapter actually provides a valid receipt.
    """
    # A saturated provider must not consume another provider's dispatch slots
    # or the independent status/check capacity.
    submit_slots = {name: threading.BoundedSemaphore(per_provider) for name in PAIR_PROVIDERS}
    result_slots = {name: threading.BoundedSemaphore(per_provider) for name in PAIR_PROVIDERS}
    # Bound pair orchestration separately. The coordinator acquires the same
    # provider slots as single submits, independently for each new member.
    pair_slots = threading.BoundedSemaphore(per_provider)
    control_slots = threading.BoundedSemaphore(control_workers)
    output_lock = threading.Lock()
    workers = []

    def write(response):
        if response is not None:
            with output_lock:
                stdout.write(json.dumps(response, ensure_ascii=True, separators=(",", ":")) + "\n")
                stdout.flush()

    def work(message, slots):
        try:
            write(handle(core, message, submit_slots=submit_slots))
        finally:
            slots.release()

    for line in _frames(stdin):
        if line is None or len(line) > MAX_LINE_BYTES or (isinstance(line, str) and len(line.encode("utf-8", "surrogatepass")) > MAX_LINE_BYTES):
            response = {"jsonrpc": "2.0", "id": None, "error": {"code": -32600, "message": "Request too large"}}
        else:
            try:
                if isinstance(line, bytes):
                    line = line.decode("utf-8", "strict")
                message = json.loads(line, object_pairs_hook=_unique_fields, parse_constant=_invalid_constant)
                if (_valid_request(message) and message["method"] == "tools/call"
                        and "id" in message):
                    params = message.get("params", {})
                    arguments = params.get("arguments", {}) if isinstance(params, dict) else {}
                    provider = arguments.get("provider") if isinstance(arguments, dict) else None
                    tool_name = params.get("name") if isinstance(params, dict) else None
                    if tool_name == "collab_submit_pair":
                        slots = pair_slots
                    elif isinstance(provider, str) and provider in submit_slots and tool_name == "collab_submit":
                        slots = submit_slots[provider]
                    elif isinstance(provider, str) and provider in result_slots and tool_name == "collab_result":
                        slots = result_slots[provider]
                    else:
                        slots = control_slots
                    if not slots.acquire(blocking=False):
                        response = {"jsonrpc": "2.0", "id": message["id"], "error": {
                            "code": -32000, "message": "Server busy; this call was not processed."}}
                    else:
                        try:
                            worker = threading.Thread(target=work, args=(message, slots), daemon=True)
                            worker.start()
                        except Exception:
                            slots.release()
                            response = {"jsonrpc": "2.0", "id": message["id"], "error": {
                                "code": -32000, "message": "Worker unavailable; this call was not processed."}}
                        else:
                            workers = [item for item in workers if item.is_alive()]
                            workers.append(worker)
                            continue
                else:
                    response = handle(core, message)
            except (ValueError, TypeError, RecursionError):
                response = {"jsonrpc": "2.0", "id": None, "error": {"code": -32700, "message": "Parse error"}}
        write(response)
    # stdin can close while worker calls are still in flight. Allow quick
    # replies to flush, then exit without assuming that slow submits failed.
    deadline = time.monotonic() + 1
    for worker in workers:
        worker.join(max(0.0, deadline - time.monotonic()))


def main() -> None:
    parser = argparse.ArgumentParser(description="Offline collaboration MCP preview; no provider adapters are included.")
    parser.add_argument("--db", required=True, help="Path for the local SQLite request ledger")
    args = parser.parse_args()
    core = Coordinator(args.db)
    # MCP stdio is UTF-8 even when Windows uses a different console codepage.
    for stream in (sys.stdin, sys.stdout):
        if hasattr(stream, "reconfigure"):
            stream.reconfigure(encoding="utf-8", errors="strict")
    serve(core, sys.stdin, sys.stdout)


if __name__ == "__main__":
    main()
