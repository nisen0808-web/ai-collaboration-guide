"""Integrated checks using temporary state, with no client, network or project."""
import json
from pathlib import Path
import queue
import tempfile
import threading
import unittest
from unittest.mock import Mock, patch

from coordinator import Coordinator, InputError, completion, lanes
from mcp_stdio import handle, serve


PAIR = dict(claude_task="make left", grok_task="make right", independent=True, request_key="private-key")
DEVELOP = dict(**PAIR, claude_path="lib/left.py", grok_path="lib/right.py")


def call(name, args):
    return dict(jsonrpc="2.0", id=1, method="tools/call", params=dict(name=name, arguments=args))


class Development(unittest.TestCase):
    def setUp(self):
        self.root = Path(self.enterContext(tempfile.TemporaryDirectory()))
        self.adapters = dict(claude=Mock(), grok=Mock())
        for provider, adapter in self.adapters.items():
            adapter.status.return_value = {"configured": True}
            adapter.submit.side_effect = lambda **kw: dict(status="queued", job_id=kw["task_id"],
                                                         execution="independent")
            adapter.poll.return_value = dict(status="succeeded", local_exit_confirmed=True,
                output=f"<<<COLLAB_FILE_BEGIN>>>\nvalue = '{provider}'\n<<<COLLAB_FILE_END>>>")
        self.core = Coordinator(self.root / "db", self.adapters)

    def send(self):
        slots = {p: threading.BoundedSemaphore(1) for p in self.adapters}
        self.assertFalse(self.core.develop(**DEVELOP, slots=slots)["replayed"])
        for slot in slots.values():
            self.assertTrue(slot.acquire(timeout=5))
            slot.release()
        self.key = DEVELOP["request_key"]
        self.members = self.core.snapshot(self.key)["members"]

    def read(self, p):
        return self.core.result(p, self.members[p]["request_key"])

    def test_path_conflicts_and_budget_rejected_before_commit(self):
        for bad in (dict(grok_path="../right.py"), dict(claude_path="lib/RIGHT.py"),
                    dict(independent=False), dict(claude_task="中" * 33333)):
            reply = handle(self.core, call("collab_develop", {**DEVELOP, **bad}))["result"]
            self.assertTrue(reply["isError"])
            self.assertNotIn("private-key", json.dumps(reply))
            self.assertEqual(self.core.get(PAIR["request_key"])["status"], "not_found")
        for a in self.adapters.values():
            a.submit.assert_not_called()

    def test_paths_bound_to_replay_and_isolated(self):
        self.send()
        self.assertTrue(self.core.develop(**DEVELOP)["replayed"])
        with self.assertRaises(InputError):
            self.core.develop(**{**DEVELOP, "grok_path": "other.py"})
        with self.assertRaises(InputError):
            self.core.submit_pair(**PAIR)
        for p, a in self.adapters.items():
            a.submit.assert_called_once()
            task = a.submit.call_args.kwargs["task"]
            self.assertIn(DEVELOP[p + "_path"], task)
            self.assertNotIn(DEVELOP[("grok" if p == "claude" else "claude") + "_path"], task)
            self.assertEqual(self.members[p]["execution"], "independent")

    def test_development_assigns_file_authors_not_reviewers(self):
        from coordinator import plan_work
        for objective in ("为一个小型 Python 库并行生成两个独立文件", "写两个独立文件",
                          "请使用 collab_develop", "Write two independent files",
                          "Use collab_develop to generate two independent files in parallel"):
            plan = plan_work(objective)
            self.assertEqual(plan["assignment"]["sequence"], "parallel")
            self.assertNotIn("reviewers", plan["roles"]["codex"])
            for provider in self.adapters:
                self.assertIn("your assigned file", plan["roles"][provider])
                lead = plan_work(objective, lead=provider)
                self.assertEqual(lead["assignment"]["lead"], provider)
                self.assertIn("Return only the requested file block", lead["roles"][provider])
        slots = {p: threading.BoundedSemaphore(1) for p in self.adapters}
        self.core.develop(**DEVELOP, slots=slots, assignment=plan["assignment"])
        for p, slot in slots.items():
            self.assertTrue(slot.acquire(timeout=5))
            slot.release()
            prompt = self.adapters[p].submit.call_args.kwargs["task"]
            self.assertIn("your assigned file", prompt)
            self.assertNotIn("assess the deliverable", prompt)
            self.assertNotIn("check claims", prompt)
        self.assertIn("reviewers", plan_work("review the code", tier="team")["roles"]["codex"])
        self.assertEqual(plan_work("只翻译并行开发说明")["assignment"]["tier"], "specialist")
        for text in ("解释如何使用 collab_develop", "不要用 collab_develop", "Do not use collab_develop",
                     "禁用 collab_develop", "停用 collab_develop", "不使用 collab_develop",
                     "不允许使用 collab_develop", "不允许写两个独立文件", "Never write two independent files"):
            self.assertEqual(plan_work(text)["assignment"]["tier"], "direct")
        for text in ("Review the code. Do not use collab_develop",
                     "请独立审查并行生成两个文件的代码", "独立检查并行写两个文件时的故障",
                     "Review this PR about how to write two independent files",
                     "Review the code to generate two independent files"):
            self.assertIn("reviewers", plan_work(text)["roles"]["codex"], text)

    def test_file_plans_respect_review_order_and_local_only_requests(self):
        from coordinator import plan_work
        for text in ("并行生成两个文件的代码请审查", "并行生成两个文件的方案帮我检查一下"):
            self.assertIn("reviewers", plan_work(text)["roles"]["codex"], text)
        for text in ("先检查接口再并行生成两个独立文件", "我需要各写一个独立文件"):
            plan = plan_work(text)
            self.assertEqual(plan["assignment"]["tier"], "team", text)
            self.assertIn("your assigned file", plan["roles"]["claude"], text)
        for text in ("不想写两个独立文件", "不要派单，帮我写两个独立文件",
                     "并行生成两个文件，但不要派单", "Do not dispatch, write two independent files",
                     "解释如何写两个独立文件"):
            plan = plan_work(text)
            self.assertEqual(plan["assignment"]["tier"], "direct", text)
            self.assertFalse(plan["dispatched"])
        self.assertEqual(plan_work('翻译一句话“不要派单”然后写代码')["assignment"]["tier"], "team")

    def test_preview_neither_consumes_refs_nor_polls(self):
        self.send()
        left = self.read("claude")
        self.assertFalse(self.core.workspace(self.key)["ok"])
        right = self.read("grok")
        preview = self.core.workspace(self.key)
        self.assertTrue(preview["ok"])
        self.assertEqual(self.core.workspace(self.key), preview)
        for a in self.adapters.values():
            a.poll.assert_called_once()
        self.assertEqual(self.core.review_and_finish(self.key, "accepted", "accepted",
                         left["review_ref"], right["review_ref"])["status"], "completed")
        self.assertEqual(self.core.workspace(self.key), preview)

    def test_superseded_receipt_does_not_publish_an_old_file(self):
        self.send()
        with patch.object(lanes, "stage", side_effect=OSError("interrupted")):
            self.assertFalse(self.read("claude")["file"]["ok"])
        self.assertFalse((self.root / "dev").exists())
        fresh = self.read("claude")
        self.assertTrue(fresh["file"]["ok"])
        self.adapters["claude"].poll.return_value["output"] = (
            "<<<COLLAB_FILE_BEGIN>>>\nreplacement\n<<<COLLAB_FILE_END>>>")
        self.assertFalse(self.read("claude")["file"]["ok"])
        self.assertIn("claude", (self.root / fresh["file"]["location"]).read_text())

    def test_replaced_reference_during_assembly_invalidates_preview(self):
        self.send()
        self.read("claude")
        self.read("grok")
        assemble = lanes.assemble

        def rotate(*args):
            self.read("grok")
            return assemble(*args)

        with patch.object(lanes, "assemble", side_effect=rotate):
            self.assertFalse(self.core.workspace(self.key)["ok"])
        self.assertTrue(self.core.workspace(self.key)["ok"])

    def test_late_handoff_receipt_after_lookup_remains_visible(self):
        def dispatch(**kw):
            self.adapters["claude"].find_job.return_value = kw["task_id"]
            self.assertEqual(self.core.result("claude", "late")["status"], "succeeded")
            return dict(status="queued", job_id=kw["task_id"], execution="independent")

        self.adapters["claude"].submit.side_effect = dispatch
        receipt = self.core.submit("claude", "calculate", "late")
        self.assertEqual(receipt["status"], "succeeded")
        self.assertEqual(self.core.get("late")["execution"], "independent")
        self.adapters["claude"].submit.assert_called_once()

    def test_invalid_file_preserves_answer_and_cannot_be_accepted(self):
        self.send()
        self.adapters["claude"].poll.return_value["output"] = "no block"
        result = self.read("claude")
        self.assertFalse(result["file"]["ok"])
        self.assertEqual(result["output"], "no block")
        self.assertNotIn("review_ref", result)
        self.read("grok")
        self.assertFalse(self.core.workspace(self.key)["ok"])

    def test_changed_lane_fails_closed(self):
        self.send()
        lane = self.root / self.read("claude")["file"]["location"]
        self.read("grok")
        lane.write_bytes(b"unreviewed")
        self.assertFalse(self.core.workspace(self.key)["ok"])
        self.assertNotIn("review_ref", self.read("claude"))
        self.assertFalse(self.core.workspace(self.key)["ok"])

    def test_unconfirmed_exit_never_stages(self):
        self.send()
        self.adapters["grok"].poll.return_value["local_exit_confirmed"] = False
        self.assertNotIn("file", self.read("grok"))
        self.assertFalse((self.root / "dev").exists())

    def test_events_bound_to_selected_jobs_and_key(self):
        self.send()
        completion.worker_done("grok", self.root, "another", "failed")
        self.assertEqual(self.core.wait(self.key)["events"], [])
        completion.worker_done("grok", self.root, self.members["grok"]["task_id"], "succeeded")
        batch = self.core.wait(self.key)
        self.assertEqual(len(batch["events"]), 1)
        self.assertEqual(self.core.wait(self.members["grok"]["request_key"]), batch)
        self.assertEqual(self.core.wait(self.members["claude"]["request_key"])["events"], [])
        self.assertEqual(self.core.wait(self.key, after=batch["cursor"])["events"], [])
        for p in self.adapters.values():
            p.poll.assert_not_called()
        for bad in (dict(seconds=True), dict(seconds=46), dict(after=-1), dict(after=2**63)):
            with self.assertRaises(InputError):
                self.core.wait(self.key, **bad)

    def test_push_on_open_connection_has_no_task_text_or_key(self):
        replies = queue.Queue()
        writer = Mock()
        writer.write.side_effect = lambda line: replies.put(json.loads(line))

        def incoming():
            yield json.dumps(call("collab_submit", dict(provider="grok", task="private text",
                                                        request_key="private-key")))
            reply = replies.get(timeout=5)["result"]["structuredContent"]
            self.assertTrue(completion.worker_done("grok", self.root, reply["job_id"], "succeeded"))
            notice = replies.get(timeout=6)
            self.assertEqual(notice["method"], "notifications/message")
            self.assertNotIn("private", json.dumps(notice))
            self.assertNotIn(reply["task_id"], json.dumps(notice))
            self.assertEqual(notice["params"]["data"], dict(provider="grok",
                             status="succeeded", notice_id=reply["notice_id"]))

        serve(self.core, incoming(), writer)

    def test_push_of_one_member_does_not_wait_for_missing_receipt(self):
        self.adapters["claude"].submit.side_effect = TimeoutError()
        replies = queue.Queue()
        writer = Mock()
        writer.write.side_effect = lambda line: replies.put(json.loads(line))

        def incoming():
            yield json.dumps(call("collab_submit_pair", PAIR))
            reply = replies.get(timeout=5)["result"]["structuredContent"]
            grok = reply["members"]["grok"]
            self.assertTrue(completion.worker_done("grok", self.root, grok["task_id"], "failed"))
            notice = replies.get(timeout=6)
            self.assertEqual(notice["params"]["data"], dict(provider="grok",
                             status="failed", notice_id=reply["notice_id"]))

        serve(self.core, incoming(), writer)

    def test_tools_and_log_levels(self):
        msg = dict(jsonrpc="2.0", id=1, method="tools/list")
        tools = {t["name"]: t["annotations"] for t in handle(self.core, msg)["result"]["tools"]}
        for name in ("collab_workspace", "collab_develop", "collab_wait"):
            self.assertEqual(tools[name]["readOnlyHint"], name == "collab_wait")
            self.assertEqual(tools[name]["openWorldHint"], name == "collab_develop")
        msg.update(method="logging/setLevel", params=dict(level="warning"))
        self.assertEqual(handle(self.core, msg)["result"], {})
        msg["params"]["level"] = "invalid"
        self.assertIn("error", handle(self.core, msg))
