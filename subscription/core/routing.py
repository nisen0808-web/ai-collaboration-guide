"""Offline planning hints. Only structured arguments can override the heuristics."""

import re

if __package__:
    from . import discussion_route, resource_roles
else:
    import discussion_route
    import resource_roles


_EXTERNAL = ("claude", "grok")
_SEQUENCES = ("parallel", "claude_first", "grok_first")
_INDEPENDENT = re.compile(
    r"(?P<review>\bindependent(?:ly)? (?:review|verif|check|audit|test|validat)|"
    r"\b(?:review|verify|check|audit|validate|test)\b[^,.;，。；]{0,48}?\bindependently\b|"
    r"(?:独立地?|交叉)(?:审|复核|复查|核|验|检|测试|校核|校验|比对))|"
    r"(?P<calculation>\bindependent (?:calculations?|computations?)\b|"
    r"\bindependently (?:calculate|compute|calculating|computing)\b|"
    r"\b(?:calculate|compute|calculating|computing)\b[^,.;，。；]{0,48}?\bindependently\b|"
    r"独立地?(?:计算(?!机|器)|复算|算出))|\bindependently\b"
)
_TEAM = re.compile(
    r"\b(?:high[- ]risk|multi[- ]source|(?:multiple|several|two|three|[2-9]) (?:\w+ )?sources|"
    r"cross[- ]check|in[- ]depth|(?:medical|financial|legal) advice|all three (?:agents|models))\b|"
    r"高风险|多源|[多两三四五2-9][个家]?(?:公开|不同)?来源|交叉比对|深入调研|三家(?:协作|协同|一起)"
)
_COMPLEX = re.compile(r"\bcomplex\b|复杂")

# First action in each clause distinguishes a subject from the requested work.
# The last substantive action normally identifies the final deliverable.
_QUOTED = re.compile(r'''"[^"]*"|“[^”]*”|(?<![a-z0-9])'[^']*'(?![a-z0-9])|‘[^’]*’|「[^」]*」|『[^』]*』|`[^`]*`''')
_NUMBERED_STEPS = re.compile(r"(?:第[一1]步|\bstep 1\b).+?(?:第[二2]步|\bstep 2\b).+")
_FINAL_STEP = re.compile(r"\b(?:finally|step 3)\b|第[三3]步|最后")
_ORDERED = re.compile(
    r"\b(?:then|followed by|step [12])\b|第[一二12]步|然后|接着|随后|"
    r"后(?=写|起草|撰写|核|改写|翻译|整理|总结|校对|查|根据|依据|开发|编写|修复|实现|构建|修改|调试)|"
    r"(?<![不没未别勿])(?<!(?:不要|无需|无须|不用|无法|没法|不能|不可))再(?!现|次出现)|" + _FINAL_STEP.pattern
)
_CLAUSES = re.compile(r"[,;，；。]|\.(?=\s)|\band\b|(?<!合)并(?!发|行)|" + _ORDERED.pattern)
_VERIFY = re.compile(
    r"[\s,:，：]*(?:\b(?:review|verify|check|audit|validate|fact-check)\b|"
    r"核对|核查|核实|查证|复核|审核|审查|检验|验证|检查|校核)"
)
_USING = re.compile(
    r"(?:(?:根据|依据|参照|基于|使用|利用|结合|将|把|^\s*(?:请)?用)"
    r"(?:(?:我|用户|你)?(?:已?提供|给定)|附件[中里]?|上述|已有|之前|刚才|这些|现有)?的?|"
    r"^\s*(?:上述|已有|现有|提供|给定)的?|"
    r"\b(?:use|using|based on)(?: the| these| our)?(?: existing| provided| attached| previous)?)\s*$"
)
_MATERIAL = re.compile(
    r"(?:到|过|所得)?的?(?:结果|结论|数据|信息|资料|材料|内容|记录)| (?:results?|findings?|notes|data)\b"
)
# Bind a review verb to a change request, not to e.g. a PR description.
# ASCII guards allow "这个PR" without matching PRD or an English word.
_PR = r"(?:(?<![a-z0-9_])(?:pr|pull[ -]request)(?![a-z0-9_])|合并请求|拉取请求)"
_REVIEW = r"(?:审查|评审|复核|审核|检查|(?<![a-z0-9_])review(?![a-z0-9_]))"
_PR_REVIEW = (
    _REVIEW + r"(?:一下|一遍)?\s*(?:(?:这个|这份|该|这条|这次|the |this |my |our |a )\s*)?" + _PR
    + r"(?!\s*(?:的)?(?:稿|公关|标题|描述|文案|说明|description\b|title\b))"
    + r"|" + _PR + r"(?:\s*#?\d+)?\s*(?:(?:请|麻烦)?帮我|请|的)?\s*" + _REVIEW
)
# Checking what needs updating in the codebase differs from looking up news.
_REPO_AUDIT = (
    r"(?:看看|查看|检查|查查|看一下|查一下|审查|审计|复查|核查)(?:一下|一遍)?\s*"
    r"(?:这个|当前|这份|该|整个)?\s*(?:代码仓库|仓库|代码库|项目仓库|repo(?![a-z]))"
    r"(?![^,.;，。；！？]{0,20}(?:库存|货物|货架|物流|出入库))"
    r"[^,.;，。；！？]{0,26}?(?:需要|要|应该|可以|值得|需|该)\s*(?:做哪些|做什么|做|进行)?更新|"
    r"\b(?:check|inspect|review|audit) (?:(?:this|the|our|my) )?(?:repo|repository|codebase)\b"
    r"[^,.;!?]{0,42}?\b(?:for (?:needed |pending )?updates|needs? updating|to update)\b"
)
_PUBLICATION = r"(?:文章|报告|推文串?|帖子|长文|长推|推特串|周报)"
# A script that creates a report is still a programming deliverable.
_PROGRAM = r"(?:程序|代码|脚本|软件|应用|工具|插件|功能|接口|模块|函数)"
_TOPIC = r"(?:(?!不要|不必|无需|不用|别再|禁止)[^,.;，。；！？]){0,96}?"
_FILE_BUILD = (
    r"各自?(?:生成|编写|创建|写出|写)(?:一个|一份)(?:独立的?|互不依赖的?)?文件|"
    r"(?:并行|分别)(?:生成|编写|创建|写出|写)(?:两个|两份|2个|2份)(?:独立的?|互不依赖的?)?文件|"
    r"(?:生成|编写|创建|写出|写)(?:两个|两份|2个|2份)(?:独立的?|互不依赖的?)文件|"
    r"(?:^|(?<=[,;，；。！？.!?]))\s*(?:请你?|帮我|please )?(?:使用|调用|用|use )\s*collab_develop(?![a-z0-9_])|"
    r"\b(?:generate|create|write|build) (?:two|2) independent files\b"
)
_ACTION = re.compile(
    r"(?P<direct>\b(?:what is|what's|how (?:does|do|to)|define|explain|calculate|compute)\b|"
    r"什么是|解释|说明一下|计算|算一下|(?:如何|怎么)\s*(?:写|撰写|起草|审查|评审|review)|\bshort[- ]sentence translation\b|"
    r"\btranslate\b.{0,16}(?:\b(?:sentence|phrase|word)\b|[“\"'])|"
    r"翻译.{0,6}(?:短句|一句|句话|单词|[“\"'])|短句翻译)|"
    r"(?P<pr>" + _PR_REVIEW + r")|"
    r"(?P<code>" + _FILE_BUILD + r"|" + _REPO_AUDIT + r"|"
    r"\b(?:refactor|debug|programming|code changes?|code review|bug fix|data analysis)\b|"
    r"\b(?:run (?:the )?(?:project |unit |integration )?tests?|review (?:the )?code)\b|"
    r"\bwrite (?:python|javascript|typescript|powershell|sql) to\b|"
    r"\b(?:build|create|develop|implement|write|add|edit|modify|update|fix|patch|change)\b"
    r"(?:(?!\b(?:articles?|reports?|posts?|tweets?|essays?|summary|documentation)\b).){0,50}?"
    r"\b(?:code|software|scripts?|apps?|applications?|tools?|programs?|modules?|features?|functions?|"
    r"websites?|engines?|libraries|library|algorithms?|"
    r"plugins?|clients?|servers?|bugs?|tests?|apis?|endpoints?|cli)\b|"
    r"开发|编程|调试|重构|代码(?:审查|复核|修改|变更)|(?:复核|审查)代码|分析数据|数据分析|本机操作|"
    r"(?:跑|运行|执行)(?:一下|一遍|完|全部)?(?:项目|单元|集成|回归|自动化)?测试|"
    r"(?:修复|修正|改动|改写|修改|实现|新增|添加|编写|写|生成|构建|搭建|优化)"
    r"(?:一份.{0,32}?" + _PUBLICATION + r"的?" + _PROGRAM + r"|"
    r"一份(?:脚本|程序)(?!的|开发)|"
    r"(?!(?:一篇|一份|一条|关于)" + _TOPIC + _PUBLICATION + r").{0,16}"
    r"(?:" + _PROGRAM + r"|测试|漏洞|缺陷|错误|并发问题|bug)))|"
    r"(?P<writing>\b(?:write|draft|compose|rewrite|edit|polish|revise)\b.{0,40}?"
    r"\b(?:articles?|reports?|posts?|tweets?|essays?)\b|"
    r"(?:写|起草|撰写|润色|改写|修改|编辑|整理成|改成|改为|生成)" + _TOPIC + _PUBLICATION + r"|"
    + _PUBLICATION + r"\s*(?:请|帮我|给我)?(?:润色|改写|重写|修改|编辑))|"
    r"(?P<text>\b(?:translate|translation|organize|summari[sz]e|edit|polish|proofread|"
    r"rewrite|rephrase|draft|format|write|outline|plan a project)\b|翻译|整理|梳理|归纳|润色|校对|"
    r"编辑|改写|起草|总结|摘要|策划|提纲|设计方案|方案设计|制定方案|(?:给出?|提供)(?:个|一份|一个)?方案|"
    r"(?:列|提出|罗列).{0,8}假设|\blist (?:the )?(?:assumptions|hypotheses)\b)|"
    r"(?P<research>\b(?:research|investigate)\b|调研|研究|调查)|"
    r"(?P<lookup>\b(?:look up|lookup|search|find|consult|verify|fact[- ]check|"
    r"(?:single|one) public source|gather sources)\b|"
    r"\b(?:check|compare|test)\b.{0,40}(?:assumptions|hypotheses)|"
    r"(?:检查|检验|验证).{0,8}(?:假设|是否成立)|(?:检验|验证)\s*$|"
    r"\b(?:check|compare)\b.{0,40}(?:source|public|official|page|website|https?://)|"
    r"检索|查找|查阅|查询|查证|搜寻|搜索|核实|查资料|(?<!审)查一下|查官网|核对|比对|核查|单[一个]公开来源)"
)


def _actions(text):
    actions = []
    for clause in _CLAUSES.split(text):
        for match in _ACTION.finditer(clause):
            # "Using search results" describes input, not a new search.
            if (match.lastgroup in ("lookup", "research") and _MATERIAL.match(clause, match.end())
                    and _USING.search(clause, 0, match.start())):
                continue
            action = match.lastgroup
            if action == "pr":
                tail = clause[match.end():].lstrip()
                if tail.startswith(("不用做", "不需要", "取消", "先不做", "不用了")):
                    continue
                action = "direct" if tail.startswith(("是什么", "是啥", "什么意思", "是指什么")) else "code"
            actions.append(action)
            break
    return actions


def _handoff(actions):
    return ("code" not in actions
            and any(a in ("research", "lookup") for a in actions)
            and any(a in ("writing", "text") for a in actions))


def _after_production(prefix):
    if _ORDERED.search(prefix) and _handoff(_actions(prefix)):
        return True
    # Numbered steps can describe two tasks even when their verbs are
    # unknown. Allow a host override without guessing either provider.
    final = _FINAL_STEP.search(prefix)
    return bool(final and _NUMBERED_STEPS.search(prefix, 0, final.start()))


def _split_stages(text):
    """Keep later checks out of the two-party handoff, without losing them."""
    independent = _INDEPENDENT.search(text)
    end = independent.start() if independent else len(text)
    prefix = text[:end]
    # A trailing bare adverb can qualify the current action ("write it
    # independently"). Only defer a distinct review or calculation.
    if independent and (not independent.lastgroup or not _after_production(prefix)):
        return text, [], True
    pending = []
    # A third verification step must not reverse an already ordered pair.
    for marker in _ORDERED.finditer(prefix):
        if _VERIFY.match(prefix, marker.end()) and _after_production(prefix[:marker.end()]):
            prefix = prefix[:marker.start()]
            pending.append("verification")
            break
    for match in _INDEPENDENT.finditer(text, end):
        kind = "independent_" + (match.lastgroup or "work")
        if kind not in pending:
            pending.append(kind)
    return prefix, pending, False


# Ignore a separate negative instruction when proposing work. Limit the
# match to one clause so that a subsequent positive request survives.
_EXCLUDED = re.compile(
    r"(?:^|(?<=[,.;:!?，。；：！？])|(?<=并且)|(?<=而且)|(?<=但是)|(?<=但)|"
    r"(?<=并)(?<!合并)(?<!归并)(?<!兼并)|(?<=\band )|(?<=\bbut ))\s*"
    r"(?:(?:但|也|并|然后|接着|随后)?(?:这次|本次|本周|今天|暂时|现在)?"
    r"(?:(?:这[条份篇个]?|该)?" + _PUBLICATION + r"\s*)?"
    r"(?:请)?(?:不要|不想|不需要|不用|无需|无须|不必(?!要)|勿|禁止|不允许|不许|不得|不(?=写|审查|评审|复核|改写|润色)|"
    r"别(?=再|直接|去|替我|帮我|搜|查|看|审|评|review|核|检|复核|独立|翻译|整理|改|修|写|执行|派单|联[网络]))"
    r"(?!只|仅|的)(?:\s*(?:再\s*)?直接)?|"
    r"(?:(?:and|but) )?(?:please )?(?:do not|don['’]t|never|no need to|skip)\b(?! (?:only|just)\b))"
    r"[^,.;:!?，。；：！？]*?(?=[,.;:!?，。；：！？]|$|只需|只要|直接|改为|但请|\binstead\b)"
)


def _planning_text(text):
    return _EXCLUDED.sub("", _QUOTED.sub('""', text))


_LOCAL_ONLY = re.compile(
    r"(?:不要|不需要|不用|不许|禁止|别|无需|不允许)(?:再)?派单(?=$|[\s，。；！？,;.!?])|"
    r"\b(?:do not|don't|never) dispatch(?=$|[.,;!?])"
)


def _suggest(text):
    if _LOCAL_ONLY.search(_QUOTED.sub('""', text)):
        return "direct", "codex", "parallel", False, [], True
    objective = _planning_text(text)
    text, pending, parallel_required = _split_stages(objective)
    if pending and "code" in _actions(objective[len(text):]):
        pending.append("implementation")
    actions = _actions(text)
    if not actions and (resource_roles.production(text) or re.search(
            r"(?:排查|修复|调试).{0,18}(?:卡顿|崩溃|故障|报错)|建立.{0,12}(?:程序|软件|编辑器)", text)):
        actions.append("code")
    if not actions and re.search(r"(?:更新|修改|编写|撰写).{0,6}(?:readme|文档)|\b(?:edit|update) (?:the )?(?:readme|docs)\b", text):
        actions.append("text")
    work = [a for a in actions if a != "direct"]
    last = work[-1] if work else None
    if last == "lookup" and "code" in work:
        last = "code"  # Checking a patch is part of delivering it.
    lead = ("claude" if last in ("writing", "text") else
            "grok" if last in ("lookup", "research") else "codex")
    sequence = "parallel"
    first = discussion_route.ordered_first(text, work) if not parallel_required and "code" not in work else None
    if first:
        sequence = first + "_first"
        lead = "claude" if first == "grok" else "grok"
    elif not parallel_required and _handoff(work):
        sequence = "grok_first" if lead == "claude" else "claude_first"
    direct_only = bool(actions) and not work
    if (parallel_required or pending or _TEAM.search(objective)
            or (not direct_only and _COMPLEX.search(objective)) or sequence != "parallel"
            or any(a in ("code", "writing", "research") for a in work)):
        tier = "team"
    else:
        tier = "specialist" if work else "direct"
    return tier, lead, sequence, parallel_required, pending, bool(actions) or tier != "direct"


def resource_plan(objective, providers, inventory, role_available):
    raw = _QUOTED.sub('""', " ".join(objective.casefold().split()))
    cleaned = _planning_text(raw)
    actions = _actions(cleaned)
    if not providers or _LOCAL_ONLY.search(raw) or "writing" in actions or (
            "direct" in actions and len(set(actions)) == 1):
        return None
    return resource_roles.recommend(raw, cleaned, providers, inventory, role_available)


def file_roles(lead):
    """A development pair produces two files, with no cross-member context."""
    roles = {"codex": "Confirm the shared interface, dispatch separate files, check both and review the preview."}
    for provider in _EXTERNAL:
        roles[provider] = ("Independently implement and check your assigned file. "
                           "Return only the requested file block without a review or commentary.")
    roles[lead] = ("Lead planning within the agreed interface. " if lead == "codex" else
                   "Plan your implementation internally within the agreed interface. ") + roles[lead]
    return roles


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


def make_plan(objective, **options):
    """Keep the original first-stage interface for direct library callers."""
    return plan_with_follow_up(objective, **options)[0]


def plan_with_follow_up(objective, **options):
    """Preserve the two-value interface for callers that do not use matching hints."""
    plan, pending, _ = preview_plan(objective, **options)
    return plan, pending


def preview_plan(objective, *, tier="auto", lead="auto", specialist="auto", sequence="auto"):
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

    text = " ".join(objective.casefold().split())
    level, owner, order, parallel_required, pending, matched = _suggest(text)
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
        if parallel_required and sequence != "parallel":
            raise ValueError("independent checks require parallel review")
        providers = list(_EXTERNAL)
        if sequence == "grok_first":
            providers.reverse()
    if lead == "auto":
        lead = owner
    if lead != "codex" and lead not in providers:
        raise ValueError("lead must participate")
    roles = _roles(lead, providers, sequence)
    if sequence == "parallel" and level == "team":
        # A code review may describe file generation as the subject of the
        # review. Only recommend author roles for a production request.
        action = _planning_text(text)
        files = re.search(_FILE_BUILD, action)
        if files:
            before = _CLAUSES.split(action[:files.start()])[-1]
            after = _CLAUSES.split(action[files.end():])[0]
            if not _VERIFY.search(before) and not _VERIFY.search(after):
                roles = file_roles(lead)
    return {"tier": tier, "lead": lead, "providers": providers,
            "roles": roles, "sequence": sequence}, pending, matched
