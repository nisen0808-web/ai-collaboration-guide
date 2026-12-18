"""Offline hints for the first turn only. The caller validates scope and workflow."""

import re

if __package__:
    from . import discussion_route
else:
    import discussion_route


_NAME = r"(?<![a-z0-9_])(claude|grok)(?![a-z0-9_])"
_VETO = re.compile(
    _NAME + r"[\s,、:!。-]*(?:[请請]\s*)?(?:勿|别|別|不要|禁止|不得|不能|不许|不可|无需|不用|不必|不准|"
    r"不参与|不參與|不接收|不加入|回避|除外|退出|"
    r"(?:please\s+)?(?:(?:do|must|should|can)\s+not|don['’]?t|mustn['’]?t|shouldn['’]?t|cannot|never|stay out|is excluded)\b)",
    re.I,
)


def vetoed(text):
    # A negative salutation must not be interpreted as an invitation.
    # Treat a conflict with the declared scope as a stop, never a reroute.
    plain = discussion_route.detection_text(text)
    return bool(_VETO.search(re.sub(r"[*_~\x60]", "", plain)))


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
