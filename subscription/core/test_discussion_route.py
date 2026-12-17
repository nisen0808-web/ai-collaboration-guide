"""Shared local and public discussion selection. No provider calls."""

import unittest

if __package__:
    from .discussion_route import (
        eligible, ineligible_reason, preview_restriction, restriction, wants_discussion, writing_request,
    )
else:
    from discussion_route import (
        eligible, ineligible_reason, preview_restriction, restriction, wants_discussion, writing_request,
    )


class DiscussionRouting(unittest.TestCase):
    def test_explicit_or_complex_disagreement(self):
        for objective in (
            "四级讨论", "开启第四级多轮讨论", "请三家相互质疑一下这个结论",
            "先独立分析，再互相反驳，最后汇总", "请做复杂研究，核实两份证据的矛盾",
            "分析这个有争议的判断，分别做多空论证", "重大决策，权衡两种方案的利弊",
            "评估大型项目架构方案的取舍", "深入调研两份互相冲突的证据",
            "Have a multi-round debate on the hypotheses", "Use Tier 4 discussion",
            "Independently analyze, then challenge each other",
            "Complex research with conflicting evidence",
            "Compare architecture options for this large-scale project",
            "Weigh the tradeoffs for a high-stakes decision",
            "Analyze both sides of a controversial claim",
            "重大决策：要不要把服务迁到云上，权衡利弊",
            "需不需要引入 Kafka？重大决策，权衡利弊",
            "用不用微服务？大型项目，方案对比",
            "多轮讨论：只用公开数据，比较方案A和方案B",
            "多轮讨论：仅用公开数据，比较方案A和方案B",
            "重大决策，只看近一年数据，权衡利弊",
            "重大决策，无需停机，权衡利弊",
            "major decision: migrate to Kubernetes without downtime, weigh trade-offs",
            "major decision: whether or not to adopt Rust, weigh trade-offs",
            "Major decision: only use public data, compare options without downtime",
            "多轮讨论这个周报的结论", "三家轮流辩论这篇长推的观点是否成立",
            "Have a multi-round debate on the argument in this article",
            "下周偏多还是偏空，正反两方面论证",
            "看空还是看多，请分别论证",
            "重大决策，比较数据库的读写方案取舍", "多轮讨论，不要调用外部工具",
        ):
            with self.subTest(objective=objective):
                self.assertIs(wants_discussion(objective), True)

    def test_normal_routing_and_protected_steps(self):
        for objective in (
            "重大决策的取舍，不能发给任何第三方", "重大决策的取舍，只在本机分析",
            "多轮讨论，仅由GPT完成", "重大决策的取舍，不向外发送",
            "发一条 X 帖讨论大型项目方案的取舍", "写博文讨论重大决策的利弊",
            "Weigh a major decision, keep it private",
            "深度分析方案取舍，请‘不要’外发", "重大决策的利弊：不“交换”观点",
            "重大决策，权衡两种方案。这次各自独立分析，不交换观点",
            "多轮讨论，不互相转发", "评估大型项目架构方案的取舍，不共享观点",
            "独立复核大型项目架构方案的取舍", "Independent review of tradeoffs for a major decision",
            None, "", "多轮讨论" * 501, "Relay", "四级", "多源调研", "重大决策", "比较两份价格",
            "复杂项目", "计算高风险项目的支出", "独立复核这份结果", "修复并发问题",
            "核实一个公开来源", "翻译这段多轮讨论", "写一篇关于多空论证的长推",
            "先让 Grok 核对再交给 Claude，进行多轮讨论", "检查“多轮讨论”这四个字",
            "《多轮讨论》", "解释什么是第四级讨论", "四级讨论是什么意思？", "多轮讨论有用嘛？",
            "上次多轮讨论的结论呢", "多轮讨论支持哪些选项", "多轮讨论，Claude 不参与",
            "多轮讨论，只 GPT", "我不是要多轮讨论", "请查看四级讨论记录",
            "把 Relay 的自动接力机制整合到现有协作中枢里，增加第四级多轮讨论模式，根据任务自动启用",
            "多轮讨论，但禁止派单", "不要多轮讨论", "别让三家相互质疑",
            "重大决策的利弊，只需独立分析", "只让 Grok 对比大型项目的架构方案",
            "What is a multi-round debate?", "Implement tier-4 discussion",
            "Review the PR", "Review 'tier 4 discussion'", "No multi-round debate",
            "Recap our previous multi-round debate", "Review the PR for a tier-4 discussion",
            "Do not dispatch. Weigh tradeoffs for this critical decision.",
            "Consider alternative designs for a large project independently only",
            "Compare conflicting evidence for complex research using one source",
            "Draft an article about a controversial claim and both sides",
            "Use Grok first, then Claude, for a multi-round discussion",
            "要不要多轮讨论？", "要不要迁云？重大决策，权衡利弊，但不要三家讨论",
            "重大决策，权衡利弊，要不要让 Grok 参与？",
            "多轮讨论这个周报的结论，然后改写周报", "多轮讨论这篇文章的观点，最后起草",
            "三家轮流辩论这篇长推的观点，再写一篇", "Draft an article then have a multi-round debate on the claim",
            "解释一下两种架构的取舍", "Multi-round debate, no further rounds",
            "Multi-round debate, avoid exchanging ideas", "多轮讨论，禁止接力",
        ):
            with self.subTest(objective=objective):
                self.assertIs(wants_discussion(objective), False)

    def test_recipient_is_checked_for_each_send(self):
        for text in (
            "多轮讨论，只交给 Claude", "多轮讨论，只用 Claude", "只发送给 Claude，评估大型项目方案的取舍",
            "多轮讨论，只给 Claude", "多轮讨论，只请 Claude", "多轮讨论，让 Grok 回避",
            "多轮讨论，只把任务交给 Claude", "多轮讨论，Grok 不用参与",
            "多轮讨论，请 Claude 独自分析", "多轮讨论，不要叫 Grok 参与", "多轮讨论，Grok 不参加",
            "Multi-round debate, only send to Claude", "Multi-round debate, Claude only",
            "Multi-round debate, only send the question to Claude",
            "Multi-round debate, do not let Grok participate", "Multi-round debate without involving Grok",
            "Multi-round debate, don't ask Grok", "Multi-round debate, exclude Grok",
        ):
            with self.subTest(text=text):
                self.assertFalse(wants_discussion(text))
                self.assertIsNone(restriction(text, "claude"))
                for recipient in ("grok", "pair", "team", "chain"):
                    self.assertEqual(restriction(text, recipient), "provider_excluded")
        for text in ("只让 Grok 分析", "只请 Grok", "Claude 不参与", "Only Grok", "without Claude"):
            with self.subTest(text=text):
                self.assertIsNone(restriction(text, "grok"))
                self.assertEqual(restriction(text, "claude"), "provider_excluded")

    def test_nonsharing_and_no_dispatch_win(self):
        for text in (
            "三方讨论，严禁发送给外部", "只交给 Claude，但不能发给任何第三方",
            "多轮讨论，禁止派单", "多轮讨论，不要分派任务", "请‘不要’外发",
            "重大决策，要不要迁云？不要发给第三方", "多轮讨论，严禁外传",
            "多轮讨论，只在本机分析", "多轮讨论，只有你能看", "多轮讨论，只 GPT",
            "Do not dispatch", "Multi-round debate, no third parties",
            "Multi-round debate, no external participants", "Multi-round debate, do NOT share",
            "Multi-round debate, don't send this outside", "多轮讨论，禁止\u200b外发",
            "多轮讨论，禁止使用 AI", "多轮讨论，不要和别人讨论", "Multi-round debate, don't ask anyone else",
            "重大决策，要不要让 Grok 参与？", "重大决策，是否让 Claude 参与？",
        ):
            with self.subTest(text=text):
                self.assertFalse(eligible(text))
                for recipient in ("grok", "claude", "pair", "team", "chain"):
                    self.assertIsNotNone(restriction(text, recipient))
        self.assertEqual(restriction("a" * 4000 + "不能发给任何第三方"), "sharing_restricted")

    def test_short_translation_preview_is_not_authorization(self):
        text = '翻译一句话“不要派单”然后写代码'
        self.assertIsNone(preview_restriction(text, "pair"))
        self.assertEqual(restriction(text, "pair"), "sharing_restricted")
        for other in (text + "，不要派单", "这次“不要派单”", "翻译一句话“测试”然后只用 Claude"):
            self.assertIsNotNone(preview_restriction(other, "pair"))

    def test_chain_does_not_lose_secondary_restrictions(self):
        for text in ("不要接力", "禁止自动转交", "No automatic handoffs", "Do not use a relay",
                     "各自独立分析，不要让三方交换意见"):
            self.assertEqual(restriction(text, "chain"), "discussion_restricted", text)
            self.assertIsNone(restriction(text, "pair"), text)
        for text in ("先让 Grok 核对再交给 Claude 起草", "先查再写周报，最后独立复核",
                     "多轮讨论文章观点，再整理成稿件", "Draft an article, then review it independently"):
            self.assertTrue(writing_request(text), text)
        self.assertFalse(writing_request("多轮讨论周报的结论"))
        self.assertFalse(writing_request("先查来源再整理摘要"))

    def test_normal_work_needs_no_discussion_eligibility(self):
        for text in ("独立复核，禁止多轮讨论", "No multi-round debate", "independent review",
                     "各自独立分析，不交换观点"):
            with self.subTest(text=text):
                self.assertEqual(restriction(text), "discussion_restricted")
                self.assertIsNone(restriction(text, "pair"))
        self.assertEqual(ineligible_reason("起草周报"), "writing")
        self.assertEqual(ineligible_reason("先让 Grok 核对再交给 Claude"), "ordered_work")
        self.assertEqual(ineligible_reason("翻译这段多轮讨论"), "other")
        for text in ("只用公开数据", "只看一年内的数据", "without downtime", "起草周报",
                     "Claude 先归纳，Grok 再检查", "No commands or external actions", "do not run any tools"):
            for recipient in ("team", "pair", "claude", "grok"):
                self.assertIsNone(restriction(text, recipient), text)
