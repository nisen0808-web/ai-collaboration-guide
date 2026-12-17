"""Shared local and public discussion selection. No provider calls."""

import unittest

if __package__:
    from .discussion_route import wants_discussion
else:
    from discussion_route import wants_discussion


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
        ):
            with self.subTest(objective=objective):
                self.assertIs(wants_discussion(objective), False)
