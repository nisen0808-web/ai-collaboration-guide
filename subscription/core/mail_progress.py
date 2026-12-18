"""Build a mailbox view from one checked snapshot, without polling or accepting."""
import re
import unicodedata


_LIMIT = 320
_ADDRESS = re.compile(r"^[\s>*_~\x60+\-#]*(?:\(?[0-9]+[.)]\s*)?[*_~\x60]*TO[*_~\x60]*\s*:", re.I)
_WAIT = ("queued", "running", "reserved", "dispatching")
_STOP = ("failed", "cancelled", "timed_out", "blocked", "refused", "not_submitted",
         "rate_limited", "rejected")


def verified(item):
    """Common evidence required for either an excerpt or a forwarding proof."""
    return (isinstance(item, dict)
            and all(isinstance(item.get(k), str) and item[k] for k in ("task_id", "job_id"))
            and item.get("mailbox_verified") is True
            and item.get("status") in ("succeeded", "accepted", "awaiting_review")
            and item.get("local_exit_confirmed") is True and item.get("truncated") is False
            and not item.get("error") and isinstance(item.get("output"), str)
            and bool(item["output"].strip()))


def _body(output):
    # Discard addressing lines, including quoted or repeated suggestions. Keep the
    # original spelling of the answer, without interpreting it as instructions.
    lines = []
    for line in output.splitlines():
        plain = "".join(c for c in unicodedata.normalize("NFKC", line)
                        if unicodedata.category(c) != "Cf")
        if not _ADDRESS.search(plain):
            lines.append(line)
    return "\n".join(lines).strip()


def _state(row, item, latest_turn):
    if row.get("busy"):
        return "stopped"
    if (not isinstance(item, dict) or item.get("request_key") != row["thread"]
            or item.get("provider") != row["provider"] or type(item.get("turn")) is not int
            or item["turn"] != row["turn"]):
        return "incomplete"
    if item.get("status") in _STOP:
        return "stopped"
    if item.get("status") in _WAIT and not item.get("error"):
        return "waiting"
    if not verified(item):
        return "incomplete"
    if "next_recipient" in item or "review_ref" in item or row.get("review"):
        if (row["turn"] == latest_turn and latest_turn < row["max_hops"]
                and row.get("peer") and item.get("next_recipient") == row["peer"]
                and row.get("review") and item.get("review_ref") == row["review"]):
            return "needs_host_review"
        return "incomplete"
    return "returned"


def progress(rows, observations, *, latest_turn):
    """Use fresh, bound and sensitivity-checked observations supplied by the caller."""
    turns, results = [], []
    state, final = "incomplete", None
    for row in rows:
        turn, provider = row["turn"], row["provider"]
        item = observations.get(turn)
        current = _state(row, item, latest_turn)
        if current in ("returned", "needs_host_review"):
            body = _body(item["output"])
            if body:
                result = dict(turn=turn, provider=provider, excerpt=body[:_LIMIT],
                              truncated=len(body) > _LIMIT)
                results.append(result)
                if turn == latest_turn and current == "returned":
                    final = result.copy()
            else:
                current = "incomplete"
        turns.append(dict(turn=turn, provider=provider, state=current))
        if turn == latest_turn:
            state = current
    view = dict(latest_turn=latest_turn, state=state, turns=turns, verified_count=len(results))
    if rows and "max_hops" in rows[0]:
        view["max_hops"] = rows[0]["max_hops"]
    covered = {result["turn"] for result in results}
    missing = [n for n in range(1, latest_turn + 1) if n not in covered]
    return dict(progress=view, summary=dict(results=results, final_reply=final, missing_turns=missing))
