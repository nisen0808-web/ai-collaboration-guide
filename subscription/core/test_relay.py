"""Local-only MCP tests. All provider calls use in-memory adapters."""
from concurrent.futures import ThreadPoolExecutor
import json
from pathlib import Path
import tempfile
import threading
import unittest
from unittest.mock import Mock, patch

import discussion
from pair_test_support import queued_pair
from coordinator import Coordinator, InputError
from mcp_stdio import handle, TOOLS


class RelayTests(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.path = Path(tmp.name) / "ledger.db"
        self.adapters = {name: Mock() for name in ("claude", "grok")}
        self.core = Coordinator(self.path, self.adapters)
        for name, adapter in self.adapters.items():
            adapter.status.return_value = {"configured": True}
            adapter.submit.side_effect = lambda **kw: dict(status="queued", job_id=kw["task_id"])
            adapter.poll.return_value = dict(status="succeeded", local_exit_confirmed=True, truncated=False,
                output=f"Unshared-{name}\n**Point:** {name}-estimate\n- EVIDENCE：{name}-count\nEvidence: {name}-rate")
        self.open = dict(topic="Count samples in a batch.", first_provider="grok",
                         next_task="Check the proposed estimate.", request_key="flow-1")

    def call(self, name, **kw):
        req = dict(jsonrpc="2.0", id=1, method="tools/call",
                   params=dict(name="collab_"+name, arguments=kw))
        return handle(self.core, req)["result"]["structuredContent"]

    def first(self, **changes):
        self.open.update(changes)
        self.assertEqual(self.call("chain", stage="open", **self.open)["status"], "queued")
        self.assertTrue(self.call("chain", stage="open", **self.open)["replayed"])
        answer = self.call("result", request_key=self.open["request_key"], provider=self.open["first_provider"])
        self.assertTrue(answer["point_available"])
        self.assertEqual(answer["evidence_count"], 2)
        return dict(**self.open, stage="handoff", approved=True, first_ref=answer["review_ref"], share_all=True)

    def pair(self):
        question = "重大决策，要不要扩容，权衡利弊"
        args = dict(request_key="round-1", topic=question,
                    assignment=self.call("plan", objective=question)["assignment"])
        start = self.call("discuss", stage="open", **args)
        approval = {}
        queued_pair(self.core, start["request_key"])
        for p, item in start["members"].items():
            result = self.call("result", request_key=item["request_key"], provider=p)
            approval[p+"_ref"] = result["review_ref"]
            approval[p+"_point"] = p+"-estimate"
            approval[p+"_evidence"] = [p+"-count", p+"-rate"]
        return dict(**args, **approval, approved=True, stage="exchange", codex_view="estimate")

    def test_expiry_finds_chain_without_repeating_handoff(self):
        approved = self.first()
        key = self.open["request_key"]
        before = self.call("snapshot", request_key=key, after_expiry=True)
        self.assertNotIn("successor", before)
        self.assertEqual(before["continuation"]["review"], ["grok"])
        self.assertNotIn(approved["first_ref"], str(before))
        accepted = self.call("chain", **approved)
        for adapter in self.adapters.values():
            adapter.reset_mock()
        recovered = self.call("snapshot", request_key=key, after_expiry=True)
        self.assertEqual(recovered["successor"]["request_key"], accepted["request_key"])
        self.assertEqual(recovered["successor"]["provider"], "claude")
        self.assertFalse(recovered["successor"]["resubmit"])
        self.assertEqual(self.call("resume", request_key=key, stage="inspect", after_expiry=True),
                         {"error": "invalid_assignment"})
        for adapter in self.adapters.values():
            self.assertFalse(adapter.mock_calls)

    def test_expiry_after_exchange_recovers_both_rounds_by_opening_key(self):
        approved = self.pair()
        exchange = self.call("discuss", **approved)
        queued_pair(self.core, exchange["request_key"])
        for adapter in self.adapters.values():
            adapter.reset_mock()
        root = self.call("snapshot", request_key=approved["request_key"], after_expiry=True)
        self.assertEqual(root["status"], "completed")
        child = root["successor"]
        self.assertEqual(child["request_key"], exchange["request_key"])
        self.assertEqual(set(child["continuation"]["track_original"]), set(self.adapters))
        self.assertNotIn("review_ref", str(root))
        with self.core._db() as conn:
            conn.execute("UPDATE requests SET reason='receipt_conflict' WHERE request_key=?",
                         (root["members"]["grok"]["request_key"],))
        late = self.call("snapshot", request_key=approved["request_key"], after_expiry=True)
        self.assertEqual(late["members"]["grok"]["decision"], "accepted")
        self.assertEqual(late["continuation"]["skip"], {"grok": "submission_uncertain"})
        self.assertEqual(late["successor"], child)
        for adapter in self.adapters.values():
            self.assertFalse(adapter.mock_calls)

    def test_restrictions_checked_at_submission_without_trusting_a_plan(self):
        p = self.call("plan", objective="多轮讨论扩容")
        for text in ("只交给 Claude", "让 Grok 回避", "严禁发送给外部", "only send to Claude",
                     "do not let Grok participate", "no third parties", "do not dispatch"):
            with self.subTest(text=text):
                q = "多轮讨论 " + text
                self.assertNotIn("discussion", self.call("plan", objective=q))
                self.assertIn("error", self.call("discuss", stage="open", request_key="veto",
                    assignment=p["assignment"], topic=q))
                self.assertIn("error", self.call("submit_pair", request_key="veto",
                    independent=True, claude_task="ok", grok_task=q))
        self.assertIn("error", self.call("submit", provider="grok", task="只交给 Claude", request_key="one"))
        self.assertEqual(self.core.get("veto")["status"], "not_found")
        for a in self.adapters.values():
            a.submit.assert_not_called()
        self.assertEqual(self.call("submit", provider="claude", task="只交给 Claude", request_key="one")["status"], "queued")

    def test_valid_parallel_plan_cannot_bypass_protected_work(self):
        plan = self.call("plan", objective="多轮讨论扩容")
        for topic in ("帮我写一篇X长文", "原文阅读", "先由 Grok 核实再交给 Claude", "original_reading"):
            with self.subTest(topic=topic):
                self.assertIn("error", self.call("discuss", stage="open", request_key="blocked",
                    assignment=plan["assignment"], topic=topic))
        for adapter in self.adapters.values():
            adapter.submit.assert_not_called()

    def test_chain_order_in_plain_requests_and_reversed_attempts(self):
        for topic, first in (("先核对这些数字，再让另一家检查结论", "grok"),
                             ("先让 Grok 核对数据，再交给 Claude 检查结论", "grok"),
                             ("先由 Claude 归纳，再由 Grok 核对依据", "claude")):
            self.assertEqual(self.call("plan", objective=topic)["chain"]["first_provider"], first)
        self.assertIn("error", self.call("chain", stage="open", **{**self.open, "topic": topic}))
        for a in self.adapters.values():
            a.submit.assert_not_called()

    def test_independent_order_guard(self):
        assignment = self.call("plan", objective="多轮讨论扩容")["assignment"]
        for topic in ("先让Grok检索，再交给Claude核对，不用太长", "先Grok后Claude分析",
                      "First Grok, then Claude", "Grok 先分析，Claude 再核对",
                      "先Ｇｒｏｋ后Ｃｌａｕｄｅ", "不要先让Grok检索，再交给Claude核对",
                      "Grok先。然后Claude", "原文\u200e阅读", "不许外\u200e发"):
            with self.subTest(topic=topic):
                self.assertIn("error", self.call("chain", stage="open",
                    **{**self.open, "topic": topic, "first_provider": "claude"}))
                self.assertIn("error", self.call("discuss", stage="open", request_key="order",
                    assignment=assignment, topic=topic))
        for adapter in self.adapters.values():
            adapter.submit.assert_not_called()

    def test_truncated_point_cannot_authorize_exchange(self):
        question = "多轮讨论扩容"
        start = self.call("discuss", stage="open", topic=question, request_key="cut",
                          assignment=self.call("plan", objective=question)["assignment"])
        self.adapters["grok"].poll.return_value["truncated"] = True
        result = self.call("result", request_key=start["members"]["grok"]["request_key"], provider="grok")
        self.assertEqual(result["status"], "incomplete")
        self.assertFalse(result.get("point_available"))
        self.assertFalse(result.get("review_ref"))

    def test_schema_and_fixed_reason_codes(self):
        self.assertTrue(next(t for t in TOOLS if t["name"]=="collab_chain")["annotations"]["openWorldHint"])
        for text, reason in [("多轮讨论，不可外发", "sharing_restricted"),
                             ("多轮讨论，只给 Grok", "provider_excluded"),
                             ("不要多轮讨论", "discussion_restricted"), ("起草周报", "writing")]:
            self.assertEqual(self.call("plan", objective=text, tier="discussion"), {"error": reason})
        self.assertIn("chain", self.call("plan", objective="先查找官方资料后整理摘要"))
        self.assertNotIn("chain", self.call("plan", objective="写文章", recent_posts=True))

    def test_handoff_defaults_to_no_dispatch_and_only_approved_bundle_moves(self):
        args = self.first()
        self.adapters["claude"].submit.assert_not_called()
        self.assertNotIn(self.open["next_task"], self.adapters["grok"].submit.call_args.kwargs["task"])
        self.core = Coordinator(self.path, self.adapters)
        out = self.call("chain", **args)
        self.assertEqual(out["provider"], "claude")
        self.assertNotEqual(out["request_key"], self.open["request_key"])
        poll_count = self.adapters["grok"].poll.call_count
        self.assertTrue(self.call("chain", **args)["replayed"])
        self.assertEqual(self.adapters["grok"].poll.call_count, poll_count)
        self.assertEqual(self.call("chain", **args)["request_key"], out["request_key"])
        second = self.adapters["claude"].submit.call_args.kwargs["task"]
        for s in ("grok-estimate", "grok-rate", "grok-count", self.open["next_task"]):
            self.assertIn(s, second)
        self.assertNotIn("Unshared", second)
        self.assertNotIn(self.open["topic"], second)
        for a in self.adapters.values():
            a.submit.assert_called_once()
        for s in ("grok-rate", "Unshared", "grok-estimate", *[self.open[k] for k in ("topic","next_task")]):
            self.assertNotIn(s.encode(), self.path.read_bytes())

    def test_point_only_reversed_direction(self):
        args = self.first(first_provider="claude")
        del args["share_all"]
        args["point"] = "claude-estimate"
        self.assertEqual(self.call("chain", **args)["provider"], "grok")
        text = self.adapters["grok"].submit.call_args.kwargs["task"]
        self.assertIn("claude-estimate", text)
        self.assertNotIn("claude-rate", text)

    def test_chain_cannot_be_upgraded_or_altered(self):
        args = self.first()
        manual = {k:v for k,v in args.items() if k!="share_all"}
        for changed in (dict(topic="different"), dict(next_task="another instruction"),
                        dict(approved=False),dict(first_ref="0"*32),dict(point="grok-estimate"),
                        dict(share_all=False),dict(stage="open"),dict(stage="extra")):
            self.assertIn("error",self.call("chain", **{**args, **changed}))
        for point, facts in [("wrong",[]), ("grok-estimate",["grok-rate"]), ("grok-estimate",["wrong"])]:
            self.assertIn("error",self.call("chain", **manual, point=point, evidence=facts))
        route = self.core.get("flow-1")["assignment"]
        with self.assertRaises(InputError):
            self.core.submit("claude","injected","different",assignment=route,
                             after_key="flow-1",after_ref=args["first_ref"])
        self.adapters["claude"].submit.assert_not_called()

    def test_new_read_and_changed_original_invalidate_handoff(self):
        poll = self.adapters["grok"].poll
        for index, changes in enumerate([
                dict(output="POINT: another"), dict(job_id="other"), dict(truncated=True),
                dict(content_status="refused"), dict(output_kind="partial"),
                dict(exit_code=1), dict(exit_code=False),
                dict(quality_verification={"client_evidence_status": "mismatch"})]):
            with self.subTest(changes=changes):
                key = f"changed-{index}"
                args = self.first(request_key=key)
                latest = self.core.result("grok", key)
                self.assertEqual(self.call("chain", **args).get("error"), "review_ref_stale")
                args["first_ref"] = latest["review_ref"]
                with patch.dict(poll.return_value, changes):
                    self.assertEqual(self.call("chain", **args).get("error"), "review_ref_stale")
                # A matching answer later must not restore the revoked ticket.
                count = poll.call_count
                self.assertEqual(self.call("chain", **args).get("error"), "review_ref_stale")
                saved = self.core.snapshot(key, after_expiry=True)
                self.assertTrue(saved["needs_fresh_read"])
                self.assertEqual(saved["continuation"]["review"], [])
                self.assertEqual(poll.call_count, count)
        self.adapters["claude"].submit.assert_not_called()

    def test_contradictory_handoff_revokes_only_its_own_ticket(self):
        for slow_mismatch in (False, True):
            key = "overlap-" + str(slow_mismatch)
            args = self.first(request_key=key)
            entered, release = threading.Event(), threading.Event()
            good = self.adapters["grok"].poll.return_value
            bad = dict(good, quality_verification={"client_evidence_status": "mismatch"})

            def delayed(job):
                entered.set()
                if not release.wait(10):
                    raise TimeoutError()
                return bad if slow_mismatch else good

            slow = Mock()
            slow.poll.side_effect = delayed
            other = Coordinator(self.path, dict(self.adapters, grok=slow))
            with ThreadPoolExecutor(max_workers=1) as pool:
                pending = pool.submit(other.chain, **args)
                try:
                    self.assertTrue(entered.wait(5))
                    if slow_mismatch:
                        fresh = self.core.result("grok", key)["review_ref"]
                    else:
                        with patch.object(self.adapters["grok"], "poll", return_value=bad):
                            self.assertEqual(self.call("chain", **args)["error"], "review_ref_stale")
                finally:
                    release.set()
                with self.assertRaises(InputError):
                    pending.result(timeout=10)
            self.adapters["claude"].submit.assert_not_called()
            if slow_mismatch:
                args["first_ref"] = fresh
                self.assertEqual(self.core.chain(**args)["status"], "queued")
        self.adapters["claude"].submit.assert_called_once()

    def test_incomplete_or_mismatched_opening_does_not_unlock_handoff(self):
        for n,changes in enumerate([dict(truncated=True),dict(status="submission_uncertain"),
                        dict(output="POINT: a\nPoint: b"),dict(local_exit_confirmed=False),dict(exit_code=1),
                        dict(quality_verification={"client_effort_matches_requested":False})]):
            key = f"invalid-{n}"
            self.call("chain",stage="open", **{**self.open,"request_key":key})
            with patch.dict(self.adapters["grok"].poll.return_value, changes):
                reply = self.core.result("grok",key)
                self.assertFalse(reply.get("point_available"))
                result=self.call("chain",**{**self.open,"request_key":key},stage="handoff",approved=True,
                                 share_all=True,first_ref=reply.get("review_ref","0"*32))
                self.assertIn("error",result)
        self.adapters["claude"].submit.assert_not_called()

    def test_chain_protected_steps_and_unsafe_inputs(self):
        for field, text in (("topic","严禁外发"),("next_task","起草周报"),("topic","阅读原文"),("topic","禁止接力"),
                            ("topic","只交给Claude"),("next_task","password=abc"),("topic","写推文")):
            self.assertIn("error",self.call("chain", stage="open",**{**self.open,field:text}))
        for a in self.adapters.values():
            a.submit.assert_not_called()

    def test_concurrent_handoffs_dispatch_once(self):
        args=self.first()
        with ThreadPoolExecutor(max_workers=4) as pool:
            receipts=list(pool.map(lambda _: self.call("chain",**args),range(4)))
        self.assertEqual(sum(r.get("replayed") is False for r in receipts),1)
        for a in self.adapters.values():
            a.submit.assert_called_once()

    def test_exchange_binds_evidence_to_author_ticket_and_order(self):
        args = self.pair()
        for field,value in [("grok_evidence", ["changed"]), ("grok_evidence", args["claude_evidence"]),
                            ("grok_evidence", args["grok_evidence"][::-1]), ("grok_evidence", None),
                            ("claude_evidence", ["password=x"]), ("codex_view","只给 Grok")]:
            self.assertIn("error",self.call("discuss",**{**args,field:value}))
        del args["claude_evidence"]
        self.assertFalse(self.call("discuss", **args)["replayed"])
        self.assertTrue(self.call("discuss", **args)["replayed"])
        for p,peer in (("claude","grok"),("grok","claude")):
            task = self.adapters[p].submit.call_args.kwargs["task"]
            self.assertIn(peer+"-estimate",task)
            self.assertNotIn(p+"-count",task)
            self.assertNotIn("Unshared",task)
            self.assertEqual(peer+"-rate" in task, p=="claude")

    def test_legacy_digests_only_allow_replay(self):
        with patch.object(discussion,"opening",discussion.legacy_opening):
            args = self.pair()
        base = {k:args[k] for k in ("topic","request_key","assignment")}
        self.assertTrue(self.call("discuss",stage="open",**base)["replayed"])
        args = {k:v for k,v in args.items() if not k.endswith("_evidence")}
        with patch.object(discussion,"exchange",discussion.legacy_exchange):
            self.assertFalse(self.call("discuss",**args)["replayed"])
        self.assertTrue(self.call("discuss",**args)["replayed"])
        for a in self.adapters.values():
            self.assertEqual(a.submit.call_count,2)
