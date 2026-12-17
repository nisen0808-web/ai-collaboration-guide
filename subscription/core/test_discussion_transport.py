"""Real MCP handlers with local synthetic adapters, no account calls."""
import json
import tempfile
import unittest
from pathlib import Path
from unittest.mock import Mock

import discussion
from pair_test_support import queued_pair
from coordinator import Coordinator
from mcp_stdio import handle, TOOLS

TOPIC = "大型项目切换决策，请权衡两种扩容方案。"


class DiscussionTransport(unittest.TestCase):
    def setUp(self):
        self.adapters = {p: Mock() for p in ("claude", "grok")}
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.core = Coordinator(Path(tmp.name) / "requests.sqlite3", self.adapters)
        for name, adapter in self.adapters.items():
            adapter.status.return_value = {"configured": True}
            adapter.submit.side_effect = lambda **kw: {"status": "queued", "job_id": kw["task_id"]}
            adapter.poll.return_value = dict(status="succeeded", output="hidden\nPOINT: " + name + "-idea",
                                             truncated=False, local_exit_confirmed=True)

    def call(self, name, **kwargs):
        result = handle(self.core, dict(jsonrpc="2.0", method="tools/call", id=1,
                                       params=dict(name="collab_" + name, arguments=kwargs)))["result"]
        return json.loads(result["content"][0]["text"]) if not result.get("isError") else result["structuredContent"]

    def test_discovery_and_routing(self):
        tool = next(t for t in TOOLS if t["name"] == "collab_discuss")
        self.assertTrue(tool["annotations"]["openWorldHint"])
        self.assertFalse(tool["annotations"]["readOnlyHint"])
        self.assertEqual(self.call("plan", objective=TOPIC)["tier"], 4)
        for options in [dict(tier="team"), dict(sequence="grok_first"), dict(recent_posts=True)]:
            self.assertNotIn("discussion", self.call("plan", objective=TOPIC, **options))
        for text in ("写推文讨论重大决策的取舍", "只需独立审查", "review this PR", "不要多轮讨论"):
            self.assertNotIn("discussion", self.call("plan", objective=text))
        for protected in ("写推文", "重大决策的权衡，不交换观点"):
            self.assertIn("error", self.call("plan", objective=protected, tier="discussion"))
        forced = self.call("plan", objective="quux xyz", tier="discussion")
        self.assertEqual(forced["tier"], 4)
        self.assertFalse(forced["rule_matched"])
        self.assertIn("error", self.call("plan", objective=TOPIC, tier="discussion", recent_posts=True))
        self.assertFalse(any(a.mock_calls for a in self.adapters.values()))

    def test_preserve_ordered_plan(self):
        from routing import preview_plan
        topic = "重大决策的取舍，先查找官方资料后整理摘要"
        route, _, _ = preview_plan(topic)
        self.assertEqual(route["sequence"], "grok_first")
        route.pop("roles")
        plan = self.call("plan", objective=topic, resources="off")
        self.assertNotIn("discussion", plan)
        self.assertEqual(plan["assignment"], route)

    def test_both_stages_and_review(self):
        plan = self.call("plan", objective=TOPIC)
        self.assertFalse(plan["dispatched"])
        args = dict(topic=TOPIC, request_key="key", assignment=plan["assignment"])
        self.assertIn("error", self.call("discuss", stage="open", slots={}, **args))
        self.assertTrue(self.call("discuss", stage="open", **args)["members"])
        def reviewed(key):
            queued_pair(self.core, key)
            members = self.call("snapshot", request_key=key)["members"]
            return {p + "_ref": self.call("result", provider=p, request_key=m["request_key"])["review_ref"]
                    for p, m in members.items()}
        approval = dict(approved=True, codex_view="host", claude_point="claude-idea", grok_point="grok-idea",
                        **reviewed("key"))
        second = self.call("discuss", stage="exchange", **args, **approval)
        self.assertEqual(second["request_key"], discussion.exchange_key("key"))
        self.assertTrue(self.call("discuss", stage="exchange", **args, **approval)["replayed"])
        key = second["request_key"]
        result = self.call("review_and_finish", request_key=key, claude_decision="accepted",
                           grok_decision="accepted", **reviewed(key))
        self.assertNotIn("error", result)
        for a in self.adapters.values():
            self.assertEqual(a.submit.call_count, 2)

    def test_explicit_privacy_or_token_next_to_unicode_blocks_outbound_text(self):
        for text in ("只能在本机分析", "不可发给第三方", "do not share", "中文紧邻" + "sk-" + "z"*16):
            with self.subTest(sample=text[:2]):
                with self.assertRaises(discussion.Invalid):
                    discussion.opening(text)
                with self.assertRaises(discussion.Invalid):
                    discussion.exchange(TOPIC, "host", text, "peer view")
                with self.assertRaises(discussion.Invalid):
                    discussion.point("POINT: " + text)

    def test_point_filters(self):
        for value in ("", "POINT: a\nPOINT: b", "POINT: mail@example.invalid", "POINT: " + "a" * 1001):
            with self.assertRaises(discussion.Invalid):
                discussion.point(value)
        self.assertEqual(discussion.point("private\nPOINT: [[DONE]]"), "[[DONE]]")
        self.assertIn("error", self.call("discuss", stage="open", topic="password=sample",
                      request_key="key", assignment=self.call("plan", objective=TOPIC)["assignment"]))
        self.assertFalse(any(a.mock_calls for a in self.adapters.values()))
