"""Offline planning hints. Only structured arguments can override the heuristics."""

import re


_EXTERNAL = ("claude", "grok")
_SEQUENCES = ("parallel", "claude_first", "grok_first")
_INDEPENDENT = re.compile(
    r"\bindependent(?:ly)? (?:review|verif|check|audit|test|validat)|\bindependently\b|"
    r"独立(?:审|复核|核|验|检|测试)|交叉(?:核|验|检)"
)
_TEAM = re.compile(
    r"\b(?:high[- ]risk|multi[- ]source|(?:multiple|several|two|three|[2-9]) (?:\w+ )?sources|"
    r"cross[- ]check|in[- ]depth|(?:medical|financial|legal) advice|all three (?:agents|models))\b|"
    r"高风险|多源|[多两三四五2-9][个家]?(?:公开|不同)?来源|交叉比对|深入调研|三家(?:协作|协同|一起)"
)
_COMPLEX = re.compile(r"\bcomplex\b|复杂")

# First action in each clause distinguishes a subject from the requested work.
# The last substantive action normally identifies the final deliverable.
_QUOTED = re.compile(r'''"[^"]*"|“[^”]*”|(?<!\w)'[^']*'(?!\w)|‘[^’]*’''')
_ORDERED = re.compile(r"\b(?:then|followed by)\b|然后|接着|随后|后(?=写|起草|撰写|核|改写|翻译|整理|总结|校对|查)|再")
_CLAUSES = re.compile(r"[,;，；。]|\b(?:and|finally)\b|最后|并|" + _ORDERED.pattern)
_ACTION = re.compile(
    r"(?P<direct>\b(?:what is|what's|how (?:does|do|to)|define|explain|calculate|compute)\b|"
    r"什么是|解释|说明一下|计算|算一下|\bshort[- ]sentence translation\b|"
    r"\btranslate\b.{0,16}(?:\b(?:sentence|phrase|word)\b|[“\"'])|"
    r"翻译.{0,6}(?:短句|一句|句话|单词|[“\"'])|短句翻译)|"
    r"(?P<code>\b(?:refactor|debug|programming|code changes?|code review|bug fix|data analysis)\b|"
    r"\b(?:build|develop|implement|write|add|edit|modify|update|fix|patch|change)\b"
    r"(?:(?!\b(?:article|report|post|essay|summary)\b).){0,50}?"
    r"\b(?:code|software|scripts?|apps?|tools?|programs?|modules?|features?|functions?|"
    r"plugins?|clients?|servers?|bugs?|tests?|apis?|endpoints?|cli)\b|"
    r"开发|编程|调试|重构|代码(?:审查|修改|变更)|分析数据|数据分析|本机操作|"
    r"(?:修复|修正|改动|改写|修改|实现|新增|添加|编写|写|构建|搭建|优化)"
    r"(?!(?:一篇|一份|关于).{0,24}(?:文章|报告)).{0,16}"
    r"(?:程序|代码|脚本|软件|应用|工具|插件|功能|接口|模块|函数|测试|漏洞|缺陷|错误|bug))|"
    r"(?P<writing>\b(?:write|draft|compose|rewrite|edit|polish|revise)\b.{0,40}?"
    r"\b(?:articles?|reports?|posts?|tweets?|essays?)\b|"
    r"(?:写|起草|撰写|润色|改写|修改|编辑).{0,10}(?:文章|报告|推文|帖子|长文))|"
    r"(?P<text>\b(?:translate|translation|organize|summari[sz]e|edit|polish|proofread|"
    r"rewrite|rephrase|draft|format|write|outline|plan a project)\b|翻译|整理|梳理|归纳|润色|校对|"
    r"编辑|改写|起草|总结|摘要|策划|提纲|设计方案|方案设计|制定方案)|"
    r"(?P<research>\b(?:research|investigate)\b|调研|研究|调查)|"
    r"(?P<lookup>\b(?:look up|lookup|search|find|consult|verify|fact[- ]check|"
    r"(?:single|one) public source|gather sources)\b|"
    r"\b(?:check|compare)\b.{0,40}(?:source|public|official|page|website|https?://)|"
    r"检索|查找|查阅|查询|查证|搜寻|搜索|核实|查资料|查一下|查官网|核对|比对|核查|单[一个]公开来源)"
)


def _suggest(text):
    text = _QUOTED.sub('""', text)
    actions = [match.lastgroup for clause in _CLAUSES.split(text)
               if (match := _ACTION.search(clause))]
    work = [a for a in actions if a != "direct"]
    last = work[-1] if work else None
    if last == "lookup" and "code" in work:
        last = "code"  # Checking a patch is part of delivering it.
    lead = ("claude" if last in ("writing", "text") else
            "grok" if last in ("lookup", "research") else "codex")
    independent = bool(_INDEPENDENT.search(text))
    sources = any(a in ("research", "lookup") for a in work)
    drafting = any(a in ("writing", "text") for a in work)
    sequence = "parallel"
    # A later independent review cannot replace an explicitly ordered first
    # phase. The host can plan the review separately once the draft exists.
    if sources and drafting and "code" not in work and (not independent or _ORDERED.search(text)):
        sequence = "grok_first" if lead == "claude" else "claude_first"
    direct_only = bool(actions) and not work
    if (independent or _TEAM.search(text) or (not direct_only and _COMPLEX.search(text)) or sequence != "parallel"
            or any(a in ("code", "writing", "research") for a in work)):
        tier = "team"
    else:
        tier = "specialist" if work else "direct"
    return tier, lead, sequence, independent


def _roles(lead, providers, sequence):
    if not providers:
        return {"codex": "Plan and execute locally, verify the result and deliver it without dispatch."}
    roles = {"codex": "Handle all dispatch and local execution, verify evidence, decide acceptance "
                      "and deliver the final result."}
    assignments = {
        "claude": "Organize the material, prepare the requested text and flag gaps.",
        "grok": "Check the available sources and claims. Report evidence and any limits on access.",
    }
    if sequence == "parallel":
        assignments = {
            "claude": "Independently assess the deliverable, reasoning, coverage and edge cases.",
            "grok": "Independently check claims, assumptions and evidence and report gaps.",
        }
        roles["codex"] += " Give both reviewers the same scope without sharing their conclusions."
    elif sequence in ("claude_first", "grok_first"):
        roles["codex"] += (" Verify and accept the first result before dispatching the second task."
                           " Plan any later independent review separately.")
        assignments[providers[1]] += " Use only accepted work from the first stage."
    roles.update((p, assignments[p]) for p in providers)
    roles[lead] = ("Lead planning, set priorities and acceptance criteria and own the main deliverable. "
                   + roles[lead])
    return roles


def make_plan(objective, *, tier="auto", lead="auto", specialist="auto", sequence="auto"):
    """Suggest a plan without dispatching work, changing permissions or retaining input."""
    if (not isinstance(objective, str) or not 1 <= len(objective) <= 2000
            or not objective.strip() or re.search(r"[\ud800-\udfff]", objective)):
        raise ValueError("invalid objective")
    for name, value, choices in (
        ("tier", tier, ("direct", "specialist", "team")),
        ("lead", lead, ("codex", *_EXTERNAL)),
        ("specialist", specialist, _EXTERNAL),
        ("sequence", sequence, _SEQUENCES),
    ):
        if not isinstance(value, str) or value not in ("auto", *choices):
            raise ValueError("invalid " + name)

    level, owner, order, independent = _suggest(" ".join(objective.casefold().split()))
    if tier == "auto":
        if specialist != "auto" or (level == "direct" and lead in _EXTERNAL and sequence == "auto"):
            tier = "specialist"
        else:
            tier = "team" if sequence != "auto" else level
    if specialist != "auto" and tier != "specialist":
        raise ValueError("specialist requires the specialist tier")
    if sequence != "auto" and tier != "team":
        raise ValueError("sequence requires the team tier")

    if tier == "direct":
        providers, owner, sequence = [], "codex", "direct"
    elif tier == "specialist":
        if specialist == "auto":
            specialist = lead if lead in _EXTERNAL else owner
        if specialist not in _EXTERNAL:
            raise ValueError("select a specialist")
        providers, owner, sequence = [specialist], specialist, "single"
    else:
        sequence = order if sequence == "auto" else sequence
        if independent and order == "parallel" and sequence != "parallel":
            raise ValueError("independent checks require parallel review")
        providers = list(_EXTERNAL)
        if sequence == "grok_first":
            providers.reverse()
    if lead == "auto":
        lead = owner
    if lead != "codex" and lead not in providers:
        raise ValueError("lead must participate")
    return {"tier": tier, "lead": lead, "providers": providers,
            "roles": _roles(lead, providers, sequence), "sequence": sequence}
