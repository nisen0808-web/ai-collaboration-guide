"""Choose a smaller local review request. No persistence, dispatch or proof of reuse."""
from __future__ import annotations

import json

import collab_perf


REVIEW_SCHEMA = {
    **collab_perf.REVIEW_SCHEMA,
    "properties": {
        **collab_perf.REVIEW_SCHEMA["properties"],
        "optimize": {"type": "boolean", "description":
                     "With full texts and an eligible baseline, compare compact UTF-8 request bytes. "
                     "Local planning only. Does not authorize sharing or replace required originals."},
    },
}


def choose(full_bytes, changed_bytes, overhead_bytes):
    """Strict savings only. Unknown or invalid sizes never favor a delta."""
    sizes = full_bytes, changed_bytes, overhead_bytes
    return (all(type(n) is int and n >= 0 for n in sizes)
            and changed_bytes + overhead_bytes < full_bytes)


def choose_timeline(total_count, changed_count, item_bytes, overhead_bytes):
    """Preflight estimate using a caller-supplied per-item cost and total extra overhead."""
    if (any(type(n) is not int for n in (total_count, changed_count, item_bytes))
            or not 0 <= changed_count < total_count or item_bytes <= 0):
        return False
    return choose(total_count * item_bytes, changed_count * item_bytes, overhead_bytes)


def valid_hint(hint):
    return (isinstance(hint, dict) and hint.keys() == {"item_bytes", "overhead_bytes"}
            and type(hint["item_bytes"]) is int and 1 <= hint["item_bytes"] <= 1_000_000_000
            and type(hint["overhead_bytes"]) is int and 0 <= hint["overhead_bytes"] <= 1_000_000_000)


def timeline_cost(hint, reusable_count, changed_count):
    """Estimate only the outstanding detail work. Do not change any fetch or reading plan."""
    total = reusable_count + changed_count
    item, overhead = hint["item_bytes"], hint["overhead_bytes"]
    smaller = choose_timeline(total, changed_count, item, overhead)
    return {"choice": "incremental" if smaller else "full", "advisory_only": True,
            "estimated_full_bytes": total * item,
            "estimated_incremental_bytes": changed_count * item + overhead}


def _size(obj):
    return len(json.dumps(obj, ensure_ascii=False, separators=(",", ":")).encode("utf-8"))


def _plan(data):
    if not isinstance(data, dict) or type(data.get("optimize", False)) is not bool:
        raise ValueError
    supplied = dict(data)
    optimize = supplied.pop("optimize", False)
    review = collab_perf.review_pack(supplied)
    if not optimize or any("text" not in u for u in supplied["units"]):
        # The full request cost is unknowable from a digest. In particular
        # never invent originals or issue a new manifest for missing sources.
        return supplied, review

    full = {"scope": supplied["scope"], "units": supplied["units"]}
    if review["mode"] == "full":
        return full, review
    if review["mode"] != "incremental":
        # Unchanged content needs no new review. Do not turn it into one.
        return supplied, review

    # review_pack has checked the scope, graph, mandatory flags, acceptance
    # and exact hashes. Keep every selected source, including duplicate bodies.
    selected = {u["id"] for u in review["units"]}
    old = supplied["baseline"]
    delta_units, refs = [], []
    for unit in full["units"]:
        key = unit["id"]
        if key not in selected:
            ref = {k: v for k, v in unit.items() if k != "text"}
            ref["sha256"] = old["units"][key]
            if _size(ref) < _size(unit):
                refs.append(key)
                unit = ref
        delta_units.append(unit)
    # Only include baseline fields consumed by review_pack, never caller extras.
    delta = {**supplied, "units": delta_units,
             "baseline": {"layout": old["layout"], "units": old["units"]}}
    full_size = _size({"review_pack": full})
    delta_size = _size({"review_pack": delta})
    use_delta = choose(full_size, delta_size, 0)
    if not use_delta:
        review = collab_perf.review_pack(full)
    review["cost"] = {"choice": review["mode"], "full_bytes": full_size,
                      "incremental_bytes": delta_size, "saved_bytes": max(0, full_size - delta_size),
                      "reference_ids": refs if use_delta else []}
    return (delta if use_delta else full), review


def prepare(data):
    """Build ordinary review_pack input locally, before transmitting a manifest."""
    return _plan(data)[0]


def preview(data):
    """Preview the selected request. Costs exclude the common protocol envelope and response."""
    return _plan(data)[1]
