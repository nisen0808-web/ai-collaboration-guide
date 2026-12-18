"""Offline hints for the first turn only. The caller validates scope and workflow."""

import re

if __package__:
    from . import discussion_route
else:
    import discussion_route


_NAME = r"(?<![a-z0-9_])(claude|grok)(?![a-z0-9_])"
_SKIP = re.compile(
    r"(?:跳[过過]|略[过過]|[绕繞][过過]|排除|避[开開]|忽略|"
    r"(?:勿|别|別|不要|禁止|无需|無需|不用|不必|不准|不需要)\s*(?:再\s*)?(?:[让讓请請问問找用]|邀[请請])?|"
    r"(?<![a-z0-9_])(?:skip|omit|exclude|excluding|except|without|bypass|leave\s+out|no\s+need\s+for)\b)"
    r"[\s:、-]*@?" + _NAME
    + r"|(?<![a-z0-9_])(?:leave|keep)\s+@?" + _NAME + r"\s+out\b", re.I,
)
# A negative address can be an instruction about the answer. Recognize only
# specific content operations; ambiguous requests still stop before dispatch.
_ADDRESS = (_NAME + r"[\s,、:!。-]*(?:(?:[请請先就]|[暂暫][时時]?|[这這本]一?[次轮輪回]|"
            r"目前|今天|此[轮輪]|任[务務]|for\s+(?:now|this\s+round))[\s,]*){0,4}")
_ZH_NEG = r"(?:勿|别|別|不要|禁止|不得|不能|不[许許]|不可|[无無]需|不用|不必|不准|不需要|不[须須])"
_EN_NEG = (r"(?:no\s+need\s+to|need\s+not|(?:do|does|must|should|can|will|shall)\s+not|"
           r"don['’]?t|mustn['’]?t|shouldn['’]?t|won['’]?t|cannot|never)\b")
_VETO = re.compile(
    _ADDRESS + r"(?:不(?:参与|參與|参加|參加|接收|加入|介入)|回避|除外|退出|被排除|"
    r"(?:please\s+)?(?:you\s+)?(?:(?:is|are)\s+not\s+(?:needed|required|invited)|"
    r"no\s+need\s+for\s+you\s+to|sit\s+(?:(?:this|the)\s+(?:one|round)\s+)?out|"
    r"skip\s+(?:this|the)\s+(?:one|round)|stay\s+out|"
    r"(?:is|was|(?:should|must|can|shall|will|needs\s+to|is\s+to)\s+be|has\s+been)\s+"
    r"(?:temporarily\s+)?(?:excluded|skipped|omitted|left\s+out|not\s+included))\b)",
    re.I,
)
_NEGATIVE = re.compile(
    _ADDRESS + r"(?:" + _ZH_NEG + r"|(?:please\s+)?(?:you\s+)?" + _EN_NEG + r")", re.I,
)
_CONTENT = re.compile(
    r"\s*(?:四[舍捨]五入|取整|翻[译譯]|[删刪]除|改[动動写寫]|省略|截[断斷]|"
    r"(?:round|truncate|translate|rewrite|omit|reformat|paraphrase|abbreviate)\b)", re.I,
)
# A second clause can withdraw permission without repeating the name.
_NO_PARTICIPATION = re.compile(
    r"(?:" + _ZH_NEG + r"|不)\s*(?:你|再)?\s*(?:参与|參與|参加|參加|接收|加入|介入)|"
    + _EN_NEG + r"\s+(?:participate|join|take\s+part|receive|be\s+involved)\b", re.I,
)


def vetoed(text):
    # Check the entire message, including quotations, before choosing a recipient.
    plain = discussion_route.detection_text(text)
    clean = re.sub(r'[*_~\x60"“”「」『』]', "", plain)
    clean = " ".join(clean.split())
    if _VETO.search(clean) or _SKIP.search(clean) or _NO_PARTICIPATION.search(clean):
        return True
    return any(not _CONTENT.match(clean, m.end()) for m in _NEGATIVE.finditer(clean))


_ADDRESSED = re.compile(
    r"(?:(?:请\s*)?(?:先\s*)?(?:问问?|请|让|由|发给|交给)\s*|"
    r"(?:please )?(?:first )?(?:ask|consult|send to) )" + _NAME
    + r"|" + _NAME + r"\s*(?:[:,]|先|请|first\b|$)"
)
_TEXT = re.compile(
    r"措辞|表述|语气|用词|文字|翻译|译成|整理|梳理|总结|归纳|摘要|提纲|策划|规划|计划|设计方案|"
    r"\b(?:wording|phrasing|tone|rephrase|translate|translation|summari[sz]e|summary|"
    r"organi[sz]e|outline|plan|planning)\b"
)
_CHECK = re.compile(
    r"核对|核实|核查|查证|复核|验证|检查|比较|比对|对比|差异|算一下|计算|复算|"
    r"数字|数值|数量|总计|合计|一共|比例|多少|平均|"
    r"\b(?:check|verify|validate|compare|comparison|differences?|calculate|compute|"
    r"numbers?|figures?|average|total|sum|percentage|ratio|subtract|multiply|divide)\b|"
    r"\badd\s+\d|\d(?:\s*[+×*÷−]\s*|\s+[-/]\s+)\d"
)


def choose(message: str, recipients: list[str]) -> tuple[str, str]:
    """Return one allowed recipient and a fixed reason. Ties keep the caller's order."""
    if (not isinstance(recipients, list) or not 1 <= len(recipients) <= 2
            or any(p not in ("claude", "grok") for p in recipients)
            or len(set(recipients)) != len(recipients)):
        raise ValueError("invalid recipients")
    first = recipients[0]
    if vetoed(message):
        raise ValueError("recipient excluded")
    if len(recipients) == 1:
        return first, "single"

    # Mask quotations before selecting the opening line so even a quote
    # spanning multiple lines cannot supply hints or promote a later line.
    plain = discussion_route.detection_text(message).strip().casefold()
    plain = discussion_route._QUOTED.sub(
        lambda match: "\n" if len(match[0].splitlines()) > 1 else " ", plain)
    line = (plain.splitlines() or [""])[0]
    if line.startswith(">"):
        return first, "order"
    text = re.split(r"(?<![a-z0-9_])to[*_~\x60]*\s*:", line, maxsplit=1)[0]
    names = set(re.findall(_NAME, text))
    if len(names) > 1:
        return first, "order"
    if names and _ADDRESSED.match(text):
        return names.pop(), "named"

    wording, check = bool(_TEXT.search(text)), bool(_CHECK.search(text))
    if wording == check:
        return first, "order"
    return ("claude", "text") if wording else ("grok", "check")
