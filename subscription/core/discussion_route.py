"""Conservative discussion suggestions for a user objective. No authorization or dispatch."""

import re


_QUOTED = re.compile(
    r'''"[^"]*"|“[^”]*”|‘[^’]*’|「[^」]*」|『[^』]*』|《[^》]*》|'''
    r"(?<![a-z0-9])'[^']*'(?![a-z0-9])|\x60[^\x60]*\x60"
)

_NO_SHARING = re.compile(
    r"(?:不(?:可以|能|可|准|许|得|要|允许)?|勿|别|禁止|拒绝|避免).{0,8}"
    r"(?:外发|外传|发送|转发|传给|发给|交给|分享|共享|披露|泄露给|对外|向外|交换观点|传递给|上传)|"
    r"(?:只|仅)(?:限|能|允许)?(?:留|保留|放|保存在|在|由)?(?:本机|本地|内部)|"
    r"\b(?:(?:do not|dont|never|cannot|must not) (?:share|forward|send|disclose|distribute|upload)|"
    r"(?:internal|local)[- ]only|keep (?:this |it )?(?:private|local))\b"
)


def prohibits_sharing(text):
    plain = re.sub(r"[“”‘’「」『』《》\x60\x22\x27]", "", " ".join(text.casefold().split()))
    return bool(_NO_SHARING.search(plain) or _NO_SHARING.search(plain.replace(" ", "")))


# A restriction anywhere in the request wins over an apparent invitation to debate.
# Use the original objective here, before other planners discard negative clauses.
_RESTRICTED = re.compile(
    r"不要|不必|不用|不需|不想|不允许|不许|不准|不得|不是要|无需|无须|禁止|拒绝|取消|跳过|关闭|停用|"
    r"别再|请勿|[不别勿]\s*(?:让|用|派|叫|找|发|开|启|转|分享|讨论|辩论|交叉|多轮|接力|四级)|"
    r"仅限|仅用|仅(?:由|让|需|请|在|允许)|只(?:在|用|让|找|要|需|做|看|查|限|请|由|给|派|允许|本地|独立)|"
    r"(?:仅|只|不|别)\s*(?:grok|claude|codex|chatgpt|gpt)|(?:grok|claude|codex|chatgpt|gpt)\s*(?:单独|不参与|不参加)|"
    r"(?:不|勿|别|不得|避免|谢绝|无需|禁止)\s*(?:再|互相|相互|自动|对外|交叉){0,2}(?:交换|接力|转发|传递|共享|互通|透露|外传|外发|联网|调用|互看|互传|公开|发给)|"
    r"(?:各自|分别)(?:保持)?独立.{0,8}(?:就好|就行|为止)|独立(?:审查|复核|验收)|"
    r"独立.{0,12}即可|(?:单一|一个|一家|单个)(?:公开|官方)?来源|单家|本地处理|"
    r"\b(?:no|not|only|never|without|skip|disable|avoid|cancel|don['’]t|just|"
    r"independent (?:review|verification)|single[- ](?:public )?source|one (?:public )?source|local[- ]only)\b"
)
_OTHER_WORK = re.compile(
    r"什么是|什么意思|是什么|怎么用|如何使用|有用吗|有用嘛|介绍|解释|说明一下|原理|"
    r"(?:多轮讨论|四级讨论)(?:模式)?(?:功能|的?记录|如何|怎么|支持|有何|有什么|结束|结果|历史)|"
    r"(?:上次|刚才|之前|回顾|复盘|总结|整理|已经|做过|进行过).{0,12}(?:多轮讨论|四级讨论)|"
    r"翻译|推文|长推|文章|周报|博文|串文|发帖|帖子|x\s*(?:帖|贴|长文)|起草|撰写|润色|改写|写作|写稿|写报告|"
    r"(?:实现|集成|整合|新增|添加|增加|安装|更新|测试|开发|修复|修改|审查|检查).{0,36}"
    r"(?:四级|接力|讨论|relay|功能|代码|程序|模块|脚本|工具|插件)|"
    r"(?:先|由).{0,14}(?:grok|claude).{0,32}(?:交给|再|然后|后由).{0,12}(?:claude|grok)|"
    r"\b(?:explain|define|what is|how (?:do|does|to)|translat\w*|tweets?|articles?|(?:blog|x|social media) posts?|"
    r"(?:previous|prior|recap|summari[zs]e)\b.{0,22}(?:multi[- ]round|tier[- ]4)|"
    r"code review|review (?:the |this )?(?:pr|code)|"
    r"draft|write|rewrite|polish|implement|integrate|install|debug|refactor|fix|"
    r"add (?:a |the )?(?:tier|level|multi|relay)|(?:grok|claude) first)\b"
)
_EXPLICIT = re.compile(
    r"第?[四4]级(?:多轮)?(?:讨论|辩论|接力)|多轮(?:讨论|辩论|交锋|质疑|接力)|"
    r"(?:互相|相互|交叉)(?:质疑|反驳|辩论|挑战)|(?:三家|三方)(?:轮流|轮番)?(?:辩论|讨论)|"
    r"\b(?:(?:tier|level)[ -](?:4|four)(?: multi[- ]round)?|multi[- ]round|three[- ]way) "
    r"(?:discussion|debate|relay)\b|\b(?:challenge|rebut|critique) each other\b"
)
_SCOPE = re.compile(
    r"(?:复杂|深入|深度|多源|多来源)(?:的)?(?:研究|调研|分析)|争议|多空|"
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


def eligible(objective: str) -> bool:
    """Keep protected flows out of both automatic and host-selected discussion plans."""
    if not isinstance(objective, str) or not 1 <= len(objective) <= 2000:
        return False
    text = " ".join(objective.casefold().split())
    # Quoted requests must not opt in. Quotation marks must not hide a refusal either.
    restrictions = re.sub(r"[“”‘’「」『』《》\x60\x22\x27]", "", text)
    return not (prohibits_sharing(text) or _RESTRICTED.search(text) or _RESTRICTED.search(restrictions)
                or _OTHER_WORK.search(_QUOTED.sub(" ", text)))


def wants_discussion(objective: str) -> bool:
    """Suggest a fourth tier on an explicit request or a substantive trade-off."""
    if not eligible(objective):
        return False
    text = _QUOTED.sub(" ", " ".join(objective.casefold().split()))
    return bool(_EXPLICIT.search(text) or (_SCOPE.search(text) and _TRADEOFF.search(text)))
