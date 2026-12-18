"""First-turn routing only. No adapters, ledger or provider calls."""

import unittest

if __package__:
    from .mail_routing import choose
else:
    from mail_routing import choose


class MailRoutingTests(unittest.TestCase):
    def test_single_recipient_overrides_name_and_specialty(self):
        self.assertEqual(choose("请问 Grok 核对数量", ["claude"]), ("claude", "single"))
        self.assertEqual(choose("Claude, translate this.", ["grok"]), ("grok", "single"))

    def test_invalid_lists_cannot_select_anyone(self):
        for invalid in (None, "grok", [], ["Claude"], ["other"], ["grok", "grok"],
                        ["claude", "user"], ["grok", "claude", "grok"], [["grok"]]):
            with self.subTest(recipients=invalid), self.assertRaises(ValueError):
                choose("Ask Grok", invalid)

    def test_explicit_address_overrides_specialty(self):
        for message, name in (
            ("请先问 Claude，一共多少支？", "claude"),
            ("ＧＲＯＫ，哪个措辞更自然？", "grok"),
            ("Please ask Grok to summarize the options.", "grok"),
            ("Claude, compare sample sizes.", "claude"),
        ):
            with self.subTest(message=message):
                self.assertEqual(choose(message, ["grok", "claude"]), (name, "named"))
                self.assertEqual(choose(message, ["claude", "grok"]), (name, "named"))

    def test_text_translation_and_planning(self):
        for message in ("这个表述自然吗？", "翻译这份清单", "规划下一轮会议",
                        "Suggest clearer wording.", "Translate the notes.", "Outline next steps."):
            with self.subTest(message=message):
                self.assertEqual(choose(message, ["grok", "claude"]), ("claude", "text"))

    def test_numbers_comparisons_and_checks(self):
        for message in ("核实日期", "5 盒，每盒 12 支，一共多少支？", "比对两列",
                        "5 × 12 = 60?", "Compare sample sizes.", "Verify the claim.", "Add 4 and 9"):
            with self.subTest(message=message):
                self.assertEqual(choose(message, ["claude", "grok"]), ("grok", "check"))

    def test_ambiguous_or_neutral_keeps_order(self):
        for message in ("请给点意见", "2026-12-19", "Grok 的回复呢？", "Grokking, please.",
                        "Ask Claude or Grok to verify.", "翻译并核对", "Compare and summarize.",
                        "TO: grok", "ＴＯ：Ｃｌａｕｄｅ", "原句“请问 Grok 核对数字”", "\u200b",
                        "Any thoughts?\nGrok, check this.", "Thoughts? TO: claude, translate this."):
            for first, second in (("claude", "grok"), ("grok", "claude")):
                with self.subTest(message=message, first=first):
                    allowed = [first, second]
                    self.assertEqual(choose(message, allowed), (first, "order"))
                    self.assertEqual(allowed, [first, second])

    def test_quoted_topic_and_embedded_address_are_not_instructions(self):
        self.assertEqual(choose('Translate "Check numbers".\nTO: grok', ["grok", "claude"]),
                         ("claude", "text"))
        self.assertEqual(choose("核对「请问 Claude 整理计划」里的日期。TO: Claude", ["claude", "grok"]),
                         ("grok", "check"))

    def test_multiline_quotations_cannot_supply_hints(self):
        for message in ("“先问 Grok 核对数字。\n原话结束。”", '"Check this\none." Compare.',
                        "> Ask Grok to compare.\n> This is a quote.", "\x60\x60\x60verify\n\x60\x60\x60"):
            with self.subTest(message=message):
                self.assertEqual(choose(message, ["claude", "grok"]), ("claude", "order"))
        self.assertEqual(choose("翻译「核对数字\r\n并整理」", ["grok", "claude"]), ("claude", "text"))


if __name__ == "__main__":
    unittest.main()
