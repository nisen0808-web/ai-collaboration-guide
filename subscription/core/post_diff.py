"""Preview which same-scope texts may be reused. No content, IO or authority."""

import re

import cost_review
from recent_posts import LIMIT, TARGET


_SCOPE = {
    "scope": {"type": "string", "pattern": "^[a-zA-Z0-9_-]{1,64}$"},
    "author": {"type": "string", "pattern": "^[a-zA-Z0-9_]{1,15}$"},
    "cutoff_ms": {"type": "integer", "minimum": 1288834974658, "maximum": 9999999999999},
}
_ROWS = {"type": "array", "minItems": 1, "maxItems": TARGET,
         "items": {"type": "array", "minItems": 2, "maxItems": 2,
                   "items": {"type": ["string", "null"], "maxLength": 64}}}


def _object(fields):
    return {"type": "object", "additionalProperties": False, "properties": fields,
            "required": list(fields)}


POST_DIFF_SCHEMA = _object({
    **_SCOPE, "same_scope_authorized": {"type": "boolean"}, "timeline_verified": {"type": "boolean"},
    "prior": _object({**_SCOPE, "rows": _ROWS}),
    "current": {**_ROWS, "minItems": TARGET},
})
POST_DIFF_SCHEMA["properties"]["cost_hint"] = {
    "type": "object", "additionalProperties": False, "required": ["item_bytes", "overhead_bytes"],
    "properties": {"item_bytes": {"type": "integer", "minimum": 1, "maximum": 1000000000},
                   "overhead_bytes": {"type": "integer", "minimum": 0, "maximum": 1000000000}},
    "description": "Estimated bytes per detail and total extra bytes including manifest. Advice only.",
}
POST_DIFF_SCHEMA["description"] = (
    "仅比较同一授权范围的公开帖子。scope 填匿名范围编号，author 不带 @，cutoff_ms 为截止时间。"
    "先独立核对本次完整时间线。current 和 prior.rows 都按新到旧列 [十进制ID字符串,全文UTF8的SHA256小写]，"
    "无可靠全文指纹填 null。不得用旧指纹冒充当前核验。仅返回计划，不保存、不派发。")


def _snapshot(meta, rows):
    if not isinstance(meta, dict):
        return None
    cutoff = meta.get("cutoff_ms")
    if not (type(cutoff) is int and 1288834974657 < cutoff <= 9999999999999
            and isinstance(rows, list) and 1 <= len(rows) <= TARGET):
        return None
    previous, output = 2**63, {}
    for pair in rows:
        if not isinstance(pair, list) or len(pair) != 2:
            return None
        ident, digest = pair
        if not (isinstance(ident, str) and re.fullmatch(r"[1-9][0-9]{0,18}", ident)
                and int(ident) < previous and (int(ident) >> 22) + 1288834974657 < cutoff
                and (digest is None or (isinstance(digest, str) and re.fullmatch("[0-9a-f]{64}", digest)))):
            return None
        previous = int(ident)
        output[ident] = digest
    return output


def _batches(ids):
    return [ids[n:n+LIMIT] for n in range(0, len(ids), LIMIT)]


def post_diff(plan):
    """Compare independently supplied manifests, never infer freshness from matching IDs."""
    blocked = {"state": "unavailable", "reading_verified": False, "latest_verified": False}
    if not (isinstance(plan, dict) and plan.keys() - {"cost_hint"} == set(POST_DIFF_SCHEMA["required"])
            and ("cost_hint" not in plan or cost_review.valid_hint(plan["cost_hint"]))
            and plan["same_scope_authorized"] is True and plan["timeline_verified"] is True):
        return blocked
    prior = plan["prior"]
    if not (isinstance(prior, dict) and prior.keys() == {*_SCOPE, "rows"}
            and isinstance(plan["scope"], str) and re.fullmatch("[a-zA-Z0-9_-]{1,64}", plan["scope"])
            and prior["scope"] == plan["scope"]
            and isinstance(plan["author"], str) and re.fullmatch("[a-zA-Z0-9_]{1,15}", plan["author"])
            and prior["author"] == plan["author"]):
        return blocked
    before = _snapshot(prior, prior["rows"])
    current = _snapshot(plan, plan["current"])
    if not (before and current and len(current) == TARGET and prior["cutoff_ms"] <= plan["cutoff_ms"]):
        return blocked
    reusable, missing = [], []
    for ident, digest in current.items():
        if digest is not None and digest == before.get(ident):
            reusable.append(ident)
        else:
            missing.append(ident)
    result = {**blocked, "state": "preview", "reusable_ids": reusable,
              "detail_ids": missing, "detail_batches": _batches(missing),
              # Once details are resolved, every post still requires a fresh reading.
              "reading_batches": _batches(list(current)) if not missing else []}
    if "cost_hint" in plan:
        result["cost_hint"] = cost_review.timeline_cost(plan["cost_hint"], len(reusable), len(missing))
    return result
