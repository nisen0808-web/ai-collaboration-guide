"""Conservative discussion suggestions for a user objective. No authorization or dispatch."""

import re
import unicodedata


_QUOTED = re.compile(
    r'''"[^"]*"|“[^”]*”|‘[^’]*’|「[^」]*」|『[^』]*』|《[^》]*》|'''
    r"(?<![a-z0-9])'[^']*'(?![a-z0-9])|\x60[^\x60]*\x60"
)


# Keep text inside quotes for vetoes. Ignore quoted requests to start a
# discussion. A plan is never permission to send.
def detection_text(text):
    """Ignore invisible formatting only in the detection copy."""
    return unicodedata.normalize("NFKC", "".join(ch for ch in text if unicodedata.category(ch) != "Cf"))


def _plain(text):
    text = detection_text(text).casefold()
    text = re.sub(r"[“”‘’「」『』《》\x60\x22\x27*_]", "", text)
    return " ".join(text.split())


_DENY = r"(?:不(?:可以|允许|需要|能|可|准|许|得|要|必|需|想|用)?|勿|别|严禁|禁止|拒绝|避免|谢绝|无[需须])"
_EN_DENY = r"\b(?:no|not|never|cannot|cant|dont|without|avoid|cancel|skip|disable)"
_NO_SHARING = re.compile(
    _DENY + r"[^，。；,;.!?！？]{0,10}(?:外发|外传|外泄|发送|转发|传给|发给|交给|分享|共享|披露|泄[露漏]|公开|对外|向外|传递给|上传)|"
    r"(?:只|仅)(?:限|能|允许)?(?:留|保留|放|保存在|在|由|供)?(?:本机|本地|内部)|"
    r"保密|机密|\b(?:confidential|(?:for )?internal use only)\b|"
    r"(?:仅|只)(?:有|限|让|给|由)?你(?:能看|自己|可见|一个人|单独|独自)|(?:仅|只)留给自己|"
    + _EN_DENY + r" (?:ever |any )?(?:shar(?:e|ing)|leak\w*|forward\w*|send\w*|disclos\w*|distribut\w*|upload\w*|"
    r"third[- ]part(?:y|ies)|external (?:recipients?|participants?|models?|agents?))\b|"
    r"\b(?:(?:internal|local)[- ]only|keep (?:this |it )?(?:private|local|confidential)|"
    r"(?:this|it) is confidential)\b"
)
_NO_DISPATCH = re.compile(
    _DENY + r"(?:再|自动|向外)?(?:派单|派发|分派|分发|委派|提交任务|委托|"
    r"(?:使用|调用)(?:外部|其他)?(?:模型|ai)|(?:派给|和|让)(?:其他人|别人))|"
    + _EN_DENY + r" (?:dispatch\w*|delegat\w*|assign(?:ing)? tasks?|"
    r"(?:involve|ask|call|use) (?:anyone else|others|(?:any |other )?(?:models?|providers?)))\b"
)

_NAME = r"(?<![a-z0-9])(claude|grok|codex|chatgpt|gpt)(?![a-z0-9])"
_ASK_PARTICIPATION = re.compile(
    r"(?:要不要|需不需要|用不用|是否|能不能|可不可以)\s*(?:请|让|用|找|邀请|交给|发给|派给)\s*" + _NAME
    + r"|\bshould (?:we|i) (?:ask|use|include|involve) " + _NAME
)
# Match the participant, not arbitrary uses of "only", "without" or "只用".
_ONLY = re.compile(
    r"(?:(?:只|仅)(?:能|允许|限)?\s*(?:[把将][^，。；,;.!?！？]{1,18}?)?"
    r"(?:使用|用|要|需|请|由|找|给|让|交给|发给|发送给|派给|指派给|分配给|调用)?\s*|"
    r"\b(?:only|just) (?:(?:use|ask|involve|consult|include|(?:send|forward|assign|give|dispatch|delegate) "
    r"(?:[\w-]+ ){0,4}to) )?)" + _NAME + r"|"
    + _NAME + r"\s*(?:单独|独自|一[个家]人?|only\b|alone\b)"
)
_EXCLUDE = re.compile(
    r"(?:" + _DENY + r"\s*(?:再|自动)?(?:使用|让|用|交给|给|叫|找|请|带|调用|派给|发给|邀请)?\s*|排除\s*|"
    r"\b(?:except|exclude|excluding|omit) |" + _EN_DENY + r" (?:(?:ask|use|let|call|consult|involv|includ|invite)\w* )?)"
    + _NAME + r"|" + _NAME + r"\s*(?:请?回避|除外|退出|" + _DENY + r"(?:参与|参加|介入|加入)|"
    r"(?:must |should |does )?not (?:participate|join|be involved)\b)"
)
_NO_EXCHANGE = re.compile(
    _DENY + r"(?:让|三方|三家|再|互相|相互|自动|交叉){0,4}(?:交换|互通|互看|互传|传递观点)|"
    + _EN_DENY + r" (?:any )?(?:exchang\w*|cross[- ]review\w*)\b"
)
_NO_CHAIN = re.compile(
    _DENY + r"(?:再|自动|进行|开启){0,3}(?:接力|串联|串行|传递|转交|先(?:让|由|请)?\s*(?:grok|claude))|"
    + _EN_DENY + r" (?:(?:an?|the|any|automatic|use) ){0,3}(?:relay|chain|handoff|hand-off)s?\b"
)
_NO_DISCUSSION = re.compile(
    r"(?:" + _DENY + r"|不是要|取消|跳过|关闭|停用|是否|要不要|用不用|需不需要)"
    r"(?:再|自动|开启|启动|启用|进行|开|让|请|三方|三家|互相|相互){0,4}"
    r"(?:讨论|辩论|交叉|质疑|反驳|多轮|接力|第?[四4]级|联网)|"
    r"(?:各自|分别)(?:保持)?独立.{0,8}(?:就好|就行|为止)|独立(?:审查|复核|验收)|"
    r"独立.{0,12}即可|(?:只|仅)(?:需|要|做)?独立|(?:单一|一个|一家|单个)(?:公开|官方)?来源|单家|本地处理|"
    + _EN_DENY + r" (?:(?:an?|the|any|further|more|use|have|start|run) ){0,3}"
    # "Don't round the result" concerns arithmetic. Still block "no more rounds".
    r"(?:multi[- ]round|three[- ]way|debate|discussion|relay|"
    r"round(?! (?:(?:the|these|this|your|any|all) )?(?:results?|amounts?|numbers?|values?|"
    r"percentages?|totals?|figures?|prices?|answers?|decimals?)\b)|tier[- ]?4|tier[- ]four)\w*\b|"
    r"\b(?:independent (?:review|verification)|single[- ](?:public )?source|one (?:public )?source|"
    r"independently only|(?:only|just) independent\w*)\b"
)


def prohibits_sharing(text):
    plain = _plain(text)
    return bool(_NO_SHARING.search(plain) or _NO_SHARING.search(plain.replace(" ", ""))
                or _NO_EXCHANGE.search(plain))


def restriction(text: str, recipient: str = "team") -> str | None:
    """Check the outgoing text, not a prior plan. None is not proof of permission."""
    plain = _plain(text)
    tight = plain.replace(" ", "")
    if (_NO_SHARING.search(plain) or _NO_SHARING.search(tight)
            or _NO_DISPATCH.search(plain) or _NO_DISPATCH.search(tight)):
        return "sharing_restricted"
    if recipient not in ("team", "chain", "pair", "claude", "grok") or _ASK_PARTICIPATION.search(plain):
        return "provider_excluded"
    for match in _ONLY.finditer(plain):
        if (match[1] or match[2]) != recipient:
            return "provider_excluded"
    for match in _EXCLUDE.finditer(plain):
        if recipient in ("team", "chain", "pair") or (match[1] or match[2]) == recipient:
            return "provider_excluded"
    # A ban on debate need not exclude ordinary, independent reviews.
    if recipient in ("team", "chain") and any(
        pattern.search(plain) or pattern.search(tight)
        for pattern in (_NO_CHAIN, _NO_EXCHANGE, _NO_DISCUSSION)
    ):
        return "discussion_restricted"
    return None


_TRANSLATE_LITERAL = re.compile(
    r'^\s*(?:请)?翻译一句话\s*[:：]?\s*(?:“[^“”\r\n]{1,80}”|"[^"\r\n]{1,80}")(?=\s*(?:然后|再|$))'
)


def preview_restriction(text: str, recipient: str = "team") -> str | None:
    """An ordinary preview can parse an initial short translation as data.

    Never use this exception for discussion selection or actual submissions.
    """
    return restriction(_TRANSLATE_LITERAL.sub(" ", text, count=1), recipient)


_ORDERED = re.compile(
    r"(?:先|由).{0,14}(?:grok|claude).{0,32}(?:交给|再|然后|后由).{0,12}(?:claude|grok)|"
    r"(?:grok|claude)\s*先.{0,32}(?:claude|grok)\s*再|\b(?:grok|claude) first\b"
)
_NAMED_ORDER = re.compile(
    r"(?:先(?:请|让|由|交给)?\s*(claude|grok)\s*|(?<![a-z0-9])(claude|grok)\s*先)"
    r".{0,44}?(?:再|然后|交给|后由|后)[^。！？!?]{0,8}?(claude|grok)(?![a-z0-9])|"
    r"\b(?:(claude|grok) first|first (?:ask |use )?(claude|grok))\b.{0,44}?\bthen (?:ask |use )?(claude|grok)\b|"
    r"(?<![a-z0-9])(claude|grok)\s*先.{0,38}?(claude|grok)\s*再"
)


def ordered_first(objective, actions=()):
    """Respect an explicit order even if both verbs describe the same specialty."""
    text = _QUOTED.sub(" ", " ".join(detection_text(objective).casefold().split()))
    if restriction(text, "chain"):
        return None
    match = _NAMED_ORDER.search(text)
    if match:
        first, last = (part for part in match.groups() if part)
        if first != last:
            return first
    if actions and re.search(r"先.{1,36}再(?:请|让|由|交给)另一家", text):
        if actions[0] in ("lookup", "research"):
            return "grok"
        if actions[0] == "text":
            return "claude"
    return None


_WRITING = re.compile(
    r"(?<!读)写(?!入|盘|锁|操作|请求)|起草|润色|撰稿|发帖|编辑|改稿|精简|翻译成稿|"
    r"\b(?:draft|write|rewrite|polish|compose|edit|publish|revise)\b"
)
_PUBLICATION = re.compile(
    r"推文|长推|文章|周报|博文|串文|帖子|文稿|稿件|x\s*(?:帖|贴|长文)|"
    r"\b(?:tweets?|articles?|essays?|(?:blog|x|social media) posts?|weekly reports?)\b"
)
_CLAIM = re.compile(r"结论|观点|论点|判断|主张|\b(?:conclusions?|arguments?|claims?|theses)\b")
_OTHER_WORK = re.compile(
    r"什么是|什么意思|是什么|怎么用|如何使用|有用吗|有用嘛|介绍|解释|说明一下|原理|翻译|"
    r"(?:多轮讨论|四级讨论)(?:模式)?(?:功能|的?记录|如何|怎么|支持|有何|有什么|结束|结果|历史)|"
    r"(?:上次|刚才|之前|回顾|复盘|总结|整理|已经|做过|进行过).{0,12}(?:多轮讨论|四级讨论)|"
    r"(?:实现|集成|整合|新增|添加|增加|安装|更新|测试|开发|修复|修改|审查|检查).{0,36}"
    r"(?:四级|接力|讨论|relay|功能|代码|程序|模块|脚本|工具|插件)|"
    r"\b(?:explain|define|what is|how (?:do|does|to)|translat\w*|"
    r"(?:previous|prior|recap|summari[zs]e)\b.{0,22}(?:multi[- ]round|tier[- ]4)|"
    r"code review|review (?:the |this )?(?:pr|code)|implement|integrate|install|debug|refactor|fix|"
    r"add (?:a |the )?(?:tier|level|multi|relay))\b"
)
_EXPLICIT = re.compile(
    r"第?[四4]级(?:多轮)?(?:讨论|辩论|接力)|多轮(?:讨论|辩论|交锋|质疑|接力)|"
    r"(?:互相|相互|交叉)(?:质疑|反驳|辩论|挑战)|(?:三家|三方)(?:轮流|轮番)?(?:辩论|讨论)|"
    r"\b(?:(?:tier|level)[ -](?:4|four)(?: multi[- ]round)?|multi[- ]round|three[- ]way) "
    r"(?:discussion|debate|relay)\b|\b(?:challenge|rebut|critique) each other\b"
)
_SCOPE = re.compile(
    r"(?:复杂|深入|深度|多源|多来源)(?:的)?(?:研究|调研|分析)|争议|多空|行情分歧|走势判断|宏观判断|"
    r"(?:看|偏)多.{0,10}(?:看|偏)空|(?:看|偏)空.{0,10}(?:看|偏)多|"
    r"(?:重要|重大|高风险|关键)(?:的)?决策|大型(?:软件|系统|工程)?项目|"
    r"\b(?:(?:complex|in[- ]depth|deep|multi[- ]source) (?:research|analysis)|"
    r"controvers\w*|(?:major|critical|high[- ]stakes) decisions?|large(?:[- ]scale)? projects?)\b"
)
_TRADEOFF = re.compile(
    r"取舍|权衡|利弊|选型|选择|二选一|方案对比|对比.{0,12}方案|"
    r"分歧|矛盾|冲突|反例|反方|正反|论证|辩论|多空双方|"
    r"\b(?:trade[- ]?offs?|pros and cons|weigh|choose|compare|alternatives?|"
    r"conflicting|contradictory|counterarguments?|both sides|opposing|competing)\b"
)


def writing_request(objective: str) -> bool:
    """Keep drafting dependencies even where a second rule also matches."""
    text = " ".join(detection_text(objective).casefold().split())
    if _WRITING.search(text):
        return True
    if not _PUBLICATION.search(text):
        return False
    action = _QUOTED.sub(" ", text)
    return not (_EXPLICIT.search(action) and _CLAIM.search(action)
                and not re.search(r"修改|生成|整理成|翻译|\b(?:create|translat\w*)\b", text))


def protected_topic(objective: str) -> str | None:
    """Direct discussion calls must also respect ordered work and writing prerequisites."""
    text = " ".join(detection_text(objective).casefold().split())
    action = _QUOTED.sub(" ", text)
    if (_ORDERED.search(action) or ordered_first(text)
            or re.search(r"先.{1,36}再(?:请|让|由|交给)另一家", action)):
        return "ordered_work"
    if writing_request(objective) or re.search(r"原文阅读|阅读原文|先读后写|\boriginal_reading\b|\[x(?:100|count|full)", text):
        return "writing"
    return None


def ineligible_reason(objective: str) -> str | None:
    """Distinguish protected flows without echoing the objective."""
    if not isinstance(objective, str) or not objective.strip() or len(objective) > 2000:
        return "other"
    veto = restriction(objective)
    if veto:
        return veto
    text = _QUOTED.sub(" ", " ".join(objective.casefold().split()))
    protected = protected_topic(objective)
    if protected:
        return protected
    if _OTHER_WORK.search(text):
        return "other"
    return None


def eligible(objective: str) -> bool:
    return ineligible_reason(objective) is None


def wants_discussion(objective: str) -> bool:
    """Suggest a fourth tier on an explicit request or a substantive trade-off."""
    if not eligible(objective):
        return False
    text = _QUOTED.sub(" ", " ".join(objective.casefold().split()))
    return bool(_EXPLICIT.search(text) or (_SCOPE.search(text) and _TRADEOFF.search(text)))
