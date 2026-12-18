"""Optional routing for a fresh, self-contained, equally authorized offline check."""
import json
import re

ELIGIBLE = {"type": "array", "minItems": 2, "maxItems": 2, "uniqueItems": True,
            "items": {"type": "string", "enum": ["claude", "grok"]},
            "description": "Only with provider=auto. Both must be authorized and equally suitable for this offline check."}


def material_size(context):
    try:
        return sum(len(item["content"].encode("utf-8")) for item in json.loads(context)["materials"]
                   if isinstance(item.get("content"), str))
    except (ValueError, KeyError, TypeError, AttributeError):
        return None


def eligible(args, *, local=False):
    fields = {"task", "request_key", "provider", "eligible_providers"}
    if local:
        fields |= {"objective", "acceptance_criteria"}
    if (set(args) != fields or args.get("provider") != "auto"
            or args["eligible_providers"] not in (["claude", "grok"], ["grok", "claude"])
            or not all(isinstance(args[k], str) and args[k].strip() for k in fields - {"eligible_providers"})):
        return False
    task = args["task"]
    text = "\n".join(args.get(k, "") for k in ("task", "objective", "acceptance_criteria"))
    # Conservative topic filter, not a substitute for host-side permission checks.
    return (bool(re.match(r"(?i)^\s*(?:check\b|verify\b|compare\b|calculate\b|核对|检查|核算|比对|计算|校验)", task))
            and not re.search(r"(?i)claude|grok|chatgpt|codex|muse|https?://|www\.|search|fetch|research|"
                              r"write|draft|translat|tweet|post\b|source|handoff|depend|discuss|online|"
                              r"阅读|查找|联网|查询|检索|推文|写|原文|原帖|起草|翻译|接力|讨论|授权|发给|依赖|"
                              r"提交|批准|两家|双家|三家|X\s*帖|检索|来源|引用|独立审查|[\[\]<>]", text))


def choose(providers, schedule):
    """Fail closed on missing capacity. A ranking is not evidence of login."""
    for provider in schedule["check_order"]:
        info = providers[provider]
        if info.get("configured") is not True and info.get("ok") is not True:
            continue
        slots = info.get("available_slots", info.get("local_available_slots"))
        if slots is not None:
            if type(slots) is int and slots > 0:
                return provider
            continue
        for busy, limit in (("local_active", "local_limit"), ("local_active_jobs", "local_max_concurrency")):
            n, maximum = info.get(busy), info.get(limit)
            if type(n) is int and type(maximum) is int and 0 <= n < maximum:
                return provider
    return None
