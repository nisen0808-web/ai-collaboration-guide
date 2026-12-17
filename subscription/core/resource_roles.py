"""Fixed perspectives and host-only tool choices. No prompts from external files."""
from __future__ import annotations

import re

# Agency Agents identifiers, relative references and our own short checklists.
ROLES = {
    "software-architect": ("engineering/engineering-software-architect", "Define module boundaries and recovery paths."),
    "code-reviewer": ("engineering/engineering-code-reviewer", "Check errors, concurrent access and compatibility."),
    "frontend-developer": ("engineering/engineering-frontend-developer", "Check state, layout and component lifetimes."),
    "ui-designer": ("design/design-ui-designer", "Check visual hierarchy, alignment and interactive states."),
    "visual-storyteller": ("design/design-visual-storyteller", "Check sequence, pacing and clarity."),
    "short-video-editing-coach": ("marketing/marketing-short-video-editing-coach", "Check timing, caption breaks and safe areas."),
    "game-designer": ("game-development/game-designer", "Check feedback, progression and balance."),
    "data-visualization-engineer": ("engineering/engineering-data-visualization-engineer", "Check units, scales and marks."),
    "research-synthesist": ("research/research-synthesist", "Separate evidence, inference and gaps."),
    "technical-writer": ("engineering/engineering-technical-writer", "Check prerequisites, terminology and examples."),
    "accessibility-auditor": ("testing/testing-accessibility-auditor", "Check keyboard access, contrast and reduced motion."),
    "evidence-collector": ("testing/testing-evidence-collector", "Check reproducible evidence, timing and untested cases."),
    "reality-checker": ("testing/testing-reality-checker", "Challenge assumptions against the acceptance criteria."),
}
PROFILES = {
    "software": ("software-architect", "code-reviewer", "reality-checker"),
    "web": ("frontend-developer", "ui-designer", "accessibility-auditor"),
    "animation": ("frontend-developer", "visual-storyteller", "accessibility-auditor"),
    "video": ("short-video-editing-coach", "visual-storyteller", "evidence-collector"),
    "captions": ("short-video-editing-coach", "technical-writer", "evidence-collector"),
    "game": ("game-designer", "ui-designer", "reality-checker"),
    "data": ("data-visualization-engineer", "research-synthesist", "reality-checker"),
    "research": ("research-synthesist", "technical-writer", "evidence-collector"),
    "documentation": ("technical-writer", "technical-writer", "reality-checker"),
}
_MEMBERS = ("codex", "claude", "grok")
_MANUAL = re.compile(
    r"指定角色|扮演|担任|作为.{0,10}(?:专家|设计师|工程师)|手动分工|"
    r"(?:别|不要|不使用|不用|无需|禁用|禁止|不分配).{0,12}(?:角色|分工|agency|工具)|"
    r"\b(?:act as|your role is|no roles|without roles|no tools|without tools)\b", re.I | re.ASCII)
_STRICT = re.compile(
    r"严格格式|固定格式|原样返回|(?:只|仅)(?:能)?(?:输出|回复|返回|提供|给出)|"
    r"\b(?:json|yaml|csv|only|verbatim|exactly)\b", re.I | re.ASCII)
_CREATE = re.compile(
    r"制作|生成|渲染|导出|做成|做个?|设计|合成|实现|增加|添加|加上?|剪辑|开发|创建|搭建|压制|"
    r"\b(?:build|make|create|render|export|produce|implement|add|design|compose|edit|animate)\b", re.ASCII)
_DENY = r"不要|不许|禁用|禁止|无需|不用|不使用|不需要|别用|不加|不做|不导出|不渲染|\b(?:avoid|without|no|skip|never|not|don['’]t|disable)\b"
_TOOL = r"\b(?:agency[ -]agents|gsap|hyperframes)\b"
# A bare comma can start a new instruction with the opposite preference.
_JOIN = r"\s*(?:和|或|与|及|、|,? *(?:and|or)\b|[/&+])\s*"
_TOOL_LIST = rf"{_TOOL}(?:{_JOIN}{_TOOL}){{0,2}}"
_EXCLUSIONS = re.compile(
    rf"(?:{_DENY})\s*(?:(?:再|启用|调用|使用|用|安装|依赖|using|use|install|enable|the)\s*){{0,4}}"
    rf"(?P<before>{_TOOL_LIST})|(?P<after>{_TOOL_LIST})\s*(?:就|先|暂时)?(?:都|均)?"
    r"(?:不要用|不要使用|禁用|不使用|不用|别用|不需要(?=$|[，,。.!！;；])|"
    r"(?:is|are) (?:forbidden|disabled|not allowed)\b)", re.ASCII)


def _denied(text):
    # Propagate a denial only through a list of known names, never a new action.
    return {name.replace(" ", "-") for match in _EXCLUSIONS.finditer(text)
            for name in re.findall(_TOOL, match["before"] or match["after"], re.ASCII)}


def _has(text, regex):
    return re.search(regex, text, re.ASCII) is not None


def classify(text):
    """Use the planner's cleaned objective. Never inspect source material or peer text."""
    def has(pattern):
        return _has(text, pattern)
    if has(r"是什么|什么意思|怎么用|如何使用|有什么用|解释一下|^(?:what is|how (?:do|does|to)|explain)\b"):
        return None
    if has(r"^(?:请|帮我|请帮我)?(?:翻译|校对|润色|总结|概括)|^(?:translate|proofread|summarize)\b|"
           r"(?:更新|编写|撰写|修改).{0,12}(?:文档|readme)|\b(?:write|update|edit) (?:the )?(?:readme|docs)\b"):
        return "documentation"
    if has(r"(?:排查|修复|调试).{0,20}(?:卡顿|报错|错误|故障|问题|崩溃)|"
           r"(?:写|开发|修复|制作|实现|建立|调试).{0,16}(?:程序|工具|插件|编辑器|播放器|脚本|软件)|"
           r"(?:修复|安装|配置|调试|接入).{0,12}(?:gsap|hyperframes)|"
           r"\b(?:build|fix|debug|develop|create)\b.{0,30}\b(?:software|script|tool|editor|player|plugin)\b"):
        return "software"
    if has(r"^(?:请|帮我|请帮我)?(?:核实|核查|查找|检索|搜索|调研|查询)|^(?:research|find|look up)\b") and not _CREATE.search(text):
        return "research"
    if has(r"只(?:要|需|做|输出|交付).{0,8}(?:srt|字幕文件)|\bsrt only\b"):
        return "captions"
    captions = has(r"字幕|\b(?:srt|subtitles?|captions?)\b")
    web = has(r"网页|网站|前端|首页|落地页|按钮|\b(?:website|web|landing page|react|vue|svelte)\b")
    motion = has(r"动效|动画|转场|视差|滚动|\b(?:gsap|animat\w*|motion|scrolltrigger|parallax)\b")
    if has(r"(?:制作|做成|生成|输出|渲染|导出|剪辑|合成|创建|做).{0,24}(?:视频|短片|影片|mp4)|"
           r"视频剪辑|动画短片|视频动效|hyperframes|\b(?:make|create|render|produce|export|edit)\b.{0,38}\b(?:video|film|mp4)\b") or (
            motion and not web and has(r"视频|短片|mp4|\bvideo\b")):
        return "video"
    if has(r"游戏|玩法|关卡|\b(?:game|unity|godot|unreal)\b") and not web:
        return "game"
    if captions and not web:
        return "captions"
    if motion and not has(r"静态|无动效|纯\s*css|只用\s*css|\b(?:static|css.only)\b"):
        return "animation"
    if web:
        return "web"
    if has(r"图表|可视化|柱状图|折线图|数据分析|\b(?:chart|graph|data analysis)\b"):
        return "data"
    if has(r"开发|编程|修复|重构|代码|架构|调试|仓库|程序|排错|单元测试|审查.{0,6}pr|pr.{0,10}审查|"
           r"\b(?:implement|debug|refactor|fix|code|software|pr|repository)\b"):
        return "software"
    if has(r"研究|调研|来源|检索|核实|核查|查找|溯源|\b(?:research|sources?|verify|fact.check)\b"):
        return "research"
    if has(r"文档|使用说明|readme|\b(?:documentation|translate|summarize|translation)\b"):
        return "documentation"
    return None


def production(text):
    return bool(_CREATE.search(text) and classify(text) in
                ("game", "web", "data", "animation", "video", "captions"))


def perspective(profile, member):
    role = PROFILES[profile][_MEMBERS.index(member)]
    return role, ROLES[role][1]


def hint(profile, member, task):
    if not profile or _MANUAL.search(task) or _STRICT.search(task):
        return ""
    role, focus = perspective(profile, member)
    return f"Optional focus ({role}): {focus} Follow the original task and output contract. "


def recommend(raw, cleaned, members, inventory, role_available):
    """A reference can be missing independently of media packages."""
    if _MANUAL.search(raw):
        return None
    category = classify(cleaned)
    if not category:
        return None
    wanted = ["agency-agents"]
    if category == "video":
        wanted.append("hyperframes")
    if category == "animation" or (category == "video" and _has(cleaned, r"动画|动效|转场|gsap|motion|animat")):
        wanted.append("gsap")
    denied = _denied(raw)
    wanted = [name for name in wanted if name not in denied]
    if _has(raw, r"纯\s*css|只用\s*css|\bcss.only\b") and "gsap" in wanted:
        wanted.remove("gsap")
    found = inventory()
    plan = dict(category=category, operator="codex", executed=False, roles={},
                available=[name for name in wanted if found[name]],
                missing=[name for name in wanted if not found[name]])
    if "agency-agents" in plan["available"]:
        for member in ("codex", *members):
            role, focus = perspective(category, member)
            reference = ROLES[role][0] + ".md"
            if not role_available(reference):
                if role not in plan["missing"]:
                    plan["missing"].append(role)
                continue
            plan["roles"][member] = dict(role=role, reference=reference, focus=focus)
    return plan
