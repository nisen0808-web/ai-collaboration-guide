"""Only synthetic inputs. No account, client or network access."""
import hashlib
import json
import unittest

if __package__:
    from . import discussion as d
else:
    import discussion as d


class DiscussionContent(unittest.TestCase):
    def test_format_variants_preserve_payload(self):
        for prefix in ("POINT: ", "Point:", "POINT：", "- POINT: ", "* **Point:** ",
                       "**POINT**：", "__POINT：__ ", "- __POINT__: "):
            with self.subTest(prefix=prefix):
                answer = "Internal analysis\n" + prefix + "  **Keep this.**  "
                self.assertEqual(d.point(answer), "**Keep this.**")
                self.assertEqual(d.evidence(answer), [])

    def test_reject_ambiguous_candidates(self):
        for answer in ("POINT: a\nPoint: b", "POINT:\nPOINT: b", "**POINT:**", "POINT: ",
                       "POINT: a\n- POINT：", "> POINT: quoted", "POINT: a\n> Point: b",
                       "~~~\nPOINT: sample\n~~~", "POINT: a\n**POINT: partial",
                       "EVIDENCE: first\nPOINT: a", "POINT: a\nEVIDENCE:",
                       "POINT: a\nEVIDENCE: same\nEvidence: same",
                       "POINT: a\nEVIDENCE: a", "POINT: a\n" + "".join(
                           f"EVIDENCE: {i}\n" for i in range(4))):
            with self.subTest(answer=answer):
                for extract in (d.point, d.evidence):
                    with self.assertRaises(d.Invalid):
                        extract(answer)

    def test_exact_order_and_size(self):
        answer = "POINT: x\n- **EVIDENCE:** 证据 1\nEvidence：two\n__EVIDENCE__: 3"
        self.assertEqual(d.evidence(answer), ["证据 1", "two", "3"])
        limit = "POINT: " + "x"*1000 + "\nEVIDENCE: " + "y"*1000
        self.assertEqual(d.evidence(limit), ["y"*1000])
        with self.assertRaises(d.Invalid):
            d.point(limit + "\nEVIDENCE: z")
        with self.assertRaises(d.Invalid):
            d.point("POINT: a\nEVIDENCE: " + "y"*1001)

    def test_legacy_prose_headings_never_enter_excerpts(self):
        for heading in ("Evidence:", "**Evidence:**"):
            output = heading + " before\nPOINT: decision\nEVIDENCE: after"
            self.assertEqual(d.point(output), "decision")
            self.assertEqual(d.evidence(output), ["after"])

    def test_confidentiality_protects_questions_and_facts(self):
        for value in ("严格保密", "保\u2060密", "机\u00ad密", "机密", "仅供内部使用", "请勿泄露", "不要公开",
                      "for internal use only", "do not leak", "confidential"):
            with self.subTest(value=value):
                self.assertTrue(d.prohibits_sharing(value))
                self.assertEqual(d.discussion_route.restriction(value, "claude"), "sharing_restricted")
                with self.assertRaises(d.Invalid):
                    d.evidence("POINT: x\nEVIDENCE: " + value)

    def test_technical_topics_preserved(self):
        for text in ("REST 接口 /users/{id} 应该怎么设计分页", "用 bearer authentication 还是 mTLS？",
                     "API key: 放环境变量还是密钥管理服务？", "API key：配置文件还是环境变量？"):
            with self.subTest(text=text):
                self.assertIn(text, d.opening(text))
                self.assertEqual(d.point("POINT: " + text), text)

    def test_normalization_only_for_privacy_detection(self):
        for value in ("ｐａｓｓｗｏｒｄ＝ｘ", "pass\u200cword=x", "access\ufeff_token=9",
                      "author＠example.invalid", "Ｃ：＼Ｕｓｅｒｓ＼sample", "ｂｅａｒｅｒ secret"):
            with self.subTest(value=value), self.assertRaises(d.Invalid):
                d.point("POINT: " + value)
        self.assertEqual(d.point("POINT: ＡＢＣ ∼ ①"), "ＡＢＣ ∼ ①")

    def test_technical_exception_does_not_mask_other_private_fields(self):
        for value in ("password=x", "password=样例", "API key: 变量值", "access_token=1",
                      "Bearer " + "x"*24, "Bearer short", "Bearer authenticationPlus",
                      "Authorization: Bearer authentication", "我在/home/示例/x",
                      r"C:\Users\example", "C:/users/{id}", "/Users/示例/docs",
                      "REST /users/{id} and /users/private", "Bearer sample /users/{id}",
                      "/home/example API key: 放环境变量还是密钥管理服务？", "只能在本机分析"):
            with self.subTest(value=value):
                for check in (d.opening, d.chain_opening, lambda text: d.chain_task("verify", "a", [text]),
                              lambda text: d.evidence("POINT: x\nEVIDENCE: " + text),
                              lambda text: d.exchange("Q", "host", "a", "b", grok_evidence=[text])):
                    with self.assertRaises(d.Invalid) as result:
                        check(value)
                    self.assertNotIn(value, str(result.exception))

    def test_recheck_topic_at_send(self):
        for value in ("多轮讨论，只交给 Claude", "三方讨论，严禁发送给外部", "多轮讨论，让 Grok 回避",
                      "不要多轮讨论", "Multi-round debate, only send to Claude"):
            with self.subTest(value=value):
                with self.assertRaises(d.Invalid):
                    d.opening(value)
                with self.assertRaises(d.Invalid):
                    d.exchange(value, "host", "left", "right")

    def test_exchange_only_explicit_peer_evidence(self):
        tasks = d.exchange("Q", "host", "A", "B", claude_evidence=["a1", "a2"])
        self.assertEqual(json.loads(tasks["claude"].splitlines()[-1]), {"codex": "host", "grok": "B"})
        self.assertEqual(json.loads(tasks["grok"].splitlines()[-1]), {
            "codex": "host", "claude": "A", "claude_evidence": ["a1", "a2"]})
        for text in tasks.values():
            self.assertIn("REVISED:", text)
            self.assertIn("KEY_ASSUMPTION:", text)

    def test_chain_only_selected_excerpts(self):
        body = "private notes\nPOINT: conclusion\nEVIDENCE: supporting fact"
        self.assertIn("POINT:", d.chain_opening("Question"))
        task = d.chain_task("Assess", d.point(body), d.evidence(body))
        self.assertNotIn("private notes", task)
        self.assertEqual(json.loads(task.splitlines()[-1]),
                         {"point": "conclusion", "evidence": ["supporting fact"]})
        self.assertEqual(json.loads(d.chain_task("Assess", d.point(body)).splitlines()[-1]),
                         {"point": "conclusion"})

    def test_handoff_and_exchange_reject_unsafe_or_inexact_items(self):
        for items in ("fact", (), {}, False, [1], [""], [" a"], ["b\n"], ["a\nb"], ["a", "a"],
                      ["a", "b", "c", "d"], ["a"*1001], ["a"*1000, "b"*1000]):
            with self.subTest(items=items):
                with self.assertRaises(d.Invalid):
                    d.exchange("Q", "host", "point", "other", claude_evidence=items)
                with self.assertRaises(d.Invalid):
                    d.chain_task("Verify", "point", items)

    def test_legacy_replay_prompts(self):
        # Digests from 0.6.0. A wording change can invalidate a replay.
        old = (d.legacy_opening("Any?"), str(d.legacy_exchange("Any?", "host", "left", "right")))
        self.assertEqual([hashlib.sha256(text.encode()).hexdigest() for text in old], [
            "299a1fca6ffb637d7c4cc1c51efa19c99cd4f1aef2d34a338a361783805c397a",
            "172d4634093f092c6aee749a6e532c775fb080b1b398fb188881b1be84f56e63",
        ])
