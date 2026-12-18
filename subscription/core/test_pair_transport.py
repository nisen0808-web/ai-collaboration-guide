"""Offline MCP pair tests with synthetic tasks and in-process adapters."""

import io
import json
import queue
import tempfile
import threading
import unittest
from pathlib import Path
from unittest.mock import Mock

from coordinator import Coordinator, InputError
from mcp_stdio import MAX_LINE_BYTES, handle, serve


PAIR = {"request_key": "batch", "independent": True, "claude_task": "left", "grok_task": "right"}


def call(name, arguments, number=1):
    return {"jsonrpc": "2.0", "method": "tools/call", "id": number,
            "params": {"name": name, "arguments": arguments}}


class PairTransportTests(unittest.TestCase):
    def test_optional_recent_posts_plan_has_no_side_effects(self):
        core = Mock()
        args = {"objective": "写推文", "resources": "off"}
        def preview(**options):
            result = handle(core, call("collab_plan", {**args, **options}))["result"]
            return json.loads(result["content"][0]["text"])
        self.assertNotIn("recent_posts", preview())
        self.assertEqual(preview(), preview(recent_posts=False))
        plan = preview(recent_posts=True)
        self.assertEqual(plan["assignment"]["sequence"], "grok_first")
        self.assertEqual(plan["assignment"]["providers"], ["grok", "claude"])
        self.assertFalse(plan["dispatched"])
        hints = plan["recent_posts"]
        self.assertEqual((hints["target"], hints["page_limit"]), (30, 10))
        self.assertTrue(hints["source_required"])
        for field in ("latest_verified", "reading_verified", "x_search_enabled"):
            self.assertFalse(hints[field])
        for conflict in ({"tier": "direct"}, {"sequence": "parallel"}, {"tier": "specialist"},
                         {"sequence": "claude_first"}, {"specialist": "grok"},
                         {"recent_posts": 1}, {"recent_posts": "true"}):
            result = handle(core, call("collab_plan", {**args, "recent_posts": True, **conflict}))
            self.assertTrue(result["result"]["isError"])
        self.assertEqual(core.mock_calls, [])

    def test_discovery_describes_effects_and_required_arguments(self):
        core = Mock()
        request = {"jsonrpc": "2.0", "id": 1, "method": "initialize"}
        self.assertEqual(handle(core, request)["result"]["serverInfo"]["version"], "0.9.2")
        request["method"] = "tools/list"
        tools = {item["name"]: item for item in handle(core, request)["result"]["tools"]}
        for name, readonly, external, required in (
            ("collab_plan", True, False, {"objective"}),
            ("collab_status", False, True, set()),
            ("collab_mailbox", False, True, {"stage", "request_key"}),
            ("collab_submit", False, True, {"provider", "task", "request_key"}),
            ("collab_submit_pair", False, True, set(PAIR)),
            ("collab_snapshot", True, False, {"request_key"}),
            ("collab_check", True, False, {"request_key"}),
            ("collab_result", False, True, {"provider"}),
            ("collab_review_and_finish", False, False, {"request_key", "claude_decision", "grok_decision"}),
        ):
            tool = tools[name]
            self.assertIs(tool["annotations"]["readOnlyHint"], readonly)
            self.assertIs(tool["annotations"]["openWorldHint"], external)
            self.assertEqual(set(tool["inputSchema"].get("required", [])), required)
            self.assertFalse(tool["inputSchema"]["additionalProperties"])
        self.assertIs(tools["collab_result"]["annotations"]["idempotentHint"], False)
        self.assertEqual(tools["collab_result"]["inputSchema"]["oneOf"],
                         [{"required": ["request_key"]}, {"required": ["request_keys"]}])
        self.assertIs(tools["collab_submit_pair"]["inputSchema"]["properties"]["independent"]["const"], True)
        self.assertFalse(core.mock_calls)

    def assert_tool_error(self, core, name, args, code):
        result = handle(core, call(name, args))["result"]
        self.assertTrue(result["isError"])
        self.assertEqual(result["structuredContent"], {"error": code})
        self.assertTrue(result["content"][0]["text"])
        self.assertNotIn("synthetic-private", json.dumps(result))
        for key in ("claude_ref", "grok_ref"):
            if args.get(key):
                self.assertNotIn(args[key], json.dumps(result))

    def test_input_diagnostics_do_not_echo_private_data_or_dispatch(self):
        adapter = Mock()
        with tempfile.TemporaryDirectory() as tmp:
            core = Coordinator(Path(tmp) / "db", {"claude": adapter, "grok": adapter})
            key = {"request_key": "synthetic-private-key"}
            single = {**key, "provider": "claude", "task": "synthetic-private-task"}
            for task in ("synthetic-private" + "x" * 100000, "synthetic-private" + "汉" * 33334):
                self.assert_tool_error(core, "collab_submit", {**single, "task": task}, "input_too_large")
                for field in ("claude_task", "grok_task"):
                    self.assert_tool_error(core, "collab_submit_pair", {**PAIR, **key, field: task}, "input_too_large")
            for name, args in (("collab_submit", single), ("collab_submit_pair", PAIR),
                               ("collab_check", key), ("collab_snapshot", key)):
                self.assert_tool_error(core, name, {**args, "request_key": "synthetic-private" * 20},
                                       "request_key_too_long")
            self.assert_tool_error(core, "collab_snapshot", key, "pair_not_found")
            review = {**key, "claude_decision": "accepted", "claude_ref": "a" * 32, "grok_decision": "rejected"}
            self.assert_tool_error(core, "collab_review_and_finish", review, "pair_not_found")
            self.assertEqual(core.get(key["request_key"]), {"status": "not_found"})
            self.assertFalse(adapter.mock_calls)

    def test_unknown_exceptions_and_diagnostic_codes_stay_private(self):
        core = Mock()
        for code in ("synthetic-private-code", "pair_not_found"):
            core.snapshot.side_effect = InputError("synthetic-private-message", code=code)
            self.assert_tool_error(core, "collab_snapshot", {"request_key": "x"},
                                   "invalid_arguments" if code.startswith("synthetic") else code)
        core.snapshot.side_effect = RuntimeError("synthetic-private-message")
        result = handle(core, call("collab_snapshot", {"request_key": "x"}))["result"]
        self.assertTrue(result["isError"])
        self.assertNotIn("synthetic-private", json.dumps(result))

    def test_conflicting_keys_do_not_start_or_replace_either_job(self):
        adapter = Mock()
        adapter.submit.return_value = {"status": "queued", "job_id": "job"}
        with tempfile.TemporaryDirectory() as tmp:
            core = Coordinator(Path(tmp) / "db", {"claude": adapter, "grok": adapter})
            single = {"provider": "claude", "task": "original", "request_key": "synthetic-private-key"}
            core.submit(**single)
            self.assert_tool_error(core, "collab_submit", {**single, "task": "synthetic-private-change"},
                                   "request_key_conflict")
            self.assert_tool_error(core, "collab_submit_pair", {**PAIR, "request_key": single["request_key"]},
                                   "request_key_conflict")
            self.assert_tool_error(core, "collab_result", {"provider": "grok", "request_key": single["request_key"]},
                                   "provider_mismatch")
            self.assertTrue(core.submit(**single)["replayed"])
            adapter.submit.assert_called_once()
            adapter.poll.assert_not_called()

    def test_invalid_arguments_do_not_reach_coordinator(self):
        core = Mock()
        review = {"request_key": "batch", "claude_decision": "accepted", "grok_decision": "rejected"}
        bad = [
            ("collab_submit_pair", {**PAIR, **change}) for change in
            ({"independent": 1}, {"independent": False}, {"independent": "true"}, {"slots": {}},
             {"request_key": " "}, {"grok_task": None}, {"claude_task": "\ud800"},
             {"grok_task": "🌐" * 25001}, {"claude_task": " "})
        ] + [
            ("collab_submit_pair", {k: v for k, v in PAIR.items() if k != "independent"}),
            ("collab_snapshot", {"request_key": "batch", "refresh": True}),
            ("collab_snapshot", {"request_key": "x" * 201}),
            ("collab_snapshot", []),
            ("collab_review_and_finish", review),
            ("collab_review_and_finish", {**review, "claude_ref": "invalid"}),
            ("collab_review_and_finish", {**review, "claude_ref": "a" * 32, "grok_ref": None}),
            ("collab_review_and_finish", {**review, "claude_decision": "rejected"}),
            ("collab_review_and_finish", {**review, "claude_ref": "a" * 32, "grok_decision": "maybe"}),
            ("collab_review_and_finish", {**review, "claude_ref": "a" * 32, "verified": True}),
        ]
        for index, (name, args) in enumerate(bad):
            with self.subTest(index=index):
                self.assertTrue(handle(core, call(name, args))["result"]["isError"])
        self.assertFalse(core.mock_calls)

    def test_pair_to_final_review_uses_existing_member_result_tool(self):
        adapters = {"claude": Mock(), "grok": Mock()}
        for provider, adapter in adapters.items():
            adapter.status.return_value = {"configured": True}
            adapter.submit.return_value = {"status": "queued", "job_id": provider}
            adapter.poll.return_value = {"status": "succeeded", "output": "answer", "local_exit_confirmed": True}
        with tempfile.TemporaryDirectory() as tmp:
            core = Coordinator(Path(tmp) / "db", adapters)

            def invoke(name, args):
                result = handle(core, call(name, args))["result"]
                self.assertFalse(result["isError"], result)
                return result["structuredContent"]

            self.assertFalse(invoke("collab_submit_pair", PAIR)["replayed"])
            self.assertTrue(invoke("collab_submit_pair", PAIR)["replayed"])
            snapshot = invoke("collab_snapshot", {"request_key": "batch"})
            self.assertFalse(snapshot["refreshed"])
            review = {"request_key": "batch", "claude_decision": "accepted", "grok_decision": "accepted"}
            for provider, adapter in adapters.items():
                adapter.submit.assert_called_once()
                self.assertEqual(adapter.submit.call_args.kwargs["task"], PAIR[f"{provider}_task"])
                adapter.poll.assert_not_called()
                member = snapshot["members"][provider]
                final = invoke("collab_result", {"provider": provider, "request_key": member["request_key"]})
                self.assertEqual(final["output_kind"], "final")
                review[f"{provider}_ref"] = final["review_ref"]
            saved = invoke("collab_snapshot", {"request_key": "batch"})
            for member in saved["members"].values():
                self.assertNotIn("review_ref", member)
                self.assertNotIn("output", member)
            wrong = {**review, "grok_ref": review["claude_ref"]}
            self.assert_tool_error(core, "collab_review_and_finish", wrong, "review_ref_stale")
            self.assertEqual(invoke("collab_review_and_finish", review)["scope"], "content_only")
            self.assertTrue(invoke("collab_review_and_finish", review)["replayed"])
            for adapter in adapters.values():
                adapter.poll.assert_called_once()

    def test_finite_input_flushes_partial_receipt_while_one_submit_blocks(self):
        release = threading.Event()
        done = threading.Event()

        class ObservedCoordinator(Coordinator):
            def _dispatch(self, provider, *args):
                try:
                    return super()._dispatch(provider, *args)
                finally:
                    if provider == "claude":
                        done.set()

        def blocked(**kwargs):
            release.wait(5)
            return {"status": "queued", "job_id": "slow"}

        fast = Mock()
        fast.status.return_value = {"configured": True}
        fast.submit.return_value = {"status": "queued", "job_id": "fast"}
        with tempfile.TemporaryDirectory() as tmp:
            core = ObservedCoordinator(Path(tmp) / "db", {"claude": blocked, "grok": fast})
            out = io.StringIO()
            try:
                serve(core, [json.dumps(call("collab_submit_pair", PAIR)) + "\n"], out)
                members = json.loads(out.getvalue())["result"]["structuredContent"]["members"]
                self.assertEqual(members["claude"]["status"], "submission_uncertain")
                self.assertEqual(members["grok"]["status"], "queued")
            finally:
                release.set()
                # Wait for the late receipt before the temporary ledger is removed.
                self.assertTrue(done.wait(4))

    def test_review_failures_are_specific_and_leave_decisions_unchanged(self):
        adapters = {"claude": Mock(), "grok": Mock()}
        for provider, adapter in adapters.items():
            adapter.status.return_value = {"configured": True}
            adapter.submit.return_value = {"status": "queued", "job_id": provider}
        adapters["claude"].poll.return_value = {"status": "succeeded", "output": "synthetic-private-answer",
                                                "local_exit_confirmed": True}
        adapters["grok"].poll.return_value = {"status": "refused"}
        with tempfile.TemporaryDirectory() as tmp:
            core = Coordinator(Path(tmp) / "db", adapters)
            key, tool = "synthetic-private-key", "collab_review_and_finish"
            members = core.submit_pair(**{**PAIR, "request_key": key})["members"]
            claude = members["claude"]["request_key"]
            old = core.result("claude", claude)["review_ref"]
            ref = core.result("claude", claude)["review_ref"]
            self.assertNotEqual(old, ref)
            neither = {"request_key": key, "claude_decision": "rejected", "grok_decision": "rejected"}
            review = {**neither, "claude_decision": "accepted", "claude_ref": ref}
            self.assert_tool_error(core, tool, review, "pair_unsettled")
            core.result("grok", members["grok"]["request_key"])
            self.assert_tool_error(core, tool, neither, "no_accepted_content")
            self.assert_tool_error(core, tool, {**review, "claude_ref": old}, "review_ref_stale")
            self.assert_tool_error(core, tool, {**review, "claude_ref": "synthetic-private"}, "review_ref_invalid")
            other = {**neither, "grok_decision": "accepted", "grok_ref": "f" * 32}
            self.assert_tool_error(core, tool, other, "review_ineligible")
            saved = core.snapshot(key)
            self.assertEqual(saved["status"], "pair_registered")
            self.assertTrue(all(m["decision"] is None for m in saved["members"].values()))
            self.assertEqual(core.review_and_finish(**review)["status"], "completed")
            self.assert_tool_error(core, tool, other, "review_conflict")
            self.assertTrue(core.review_and_finish(**review)["replayed"])
            for adapter in adapters.values():
                adapter.submit.assert_called_once()

    def test_two_fully_escaped_tasks_fit_but_oversized_lines_are_rejected(self):
        core = Mock()
        core.submit_pair.return_value = {"members": {}}
        task = "\u0001" * 100000
        args = {**PAIR, "request_key": "🌐" * 200, "claude_task": task, "grok_task": task}
        out = io.StringIO()
        lines = ["x" * (MAX_LINE_BYTES + 1), "🌐" * (MAX_LINE_BYTES // 4 + 1),
                 json.dumps(call("collab_submit_pair", args)) + "\n"]
        serve(core, lines, out)
        responses = [json.loads(line) for line in out.getvalue().splitlines()]
        for response in responses[:2]:
            self.assertEqual(response["error"]["code"], -32600)
        self.assertFalse(responses[2]["result"]["isError"])
        core.submit_pair.assert_called_once()

    def test_pair_workers_are_bounded_and_share_only_provider_submit_slots(self):
        class Output:
            def __init__(self):
                self.items = queue.Queue()

            def write(self, data):
                self.items.put(json.loads(data))

            def flush(self):
                pass

        entered, release = threading.Event(), threading.Event()

        def hold_claude(*, slots, **kwargs):
            if not slots["claude"].acquire(blocking=False):
                raise RuntimeError("slot already occupied")
            try:
                entered.set()
                if not release.wait(5):
                    raise TimeoutError()
                return {"members": {}}
            finally:
                slots["claude"].release()

        core = Mock()
        core.submit_pair.side_effect = hold_claude
        core.snapshot.return_value = {"refreshed": False}
        core.submit.return_value = {"status": "queued"}
        out = Output()

        def lines():
            try:
                yield json.dumps(call("collab_submit_pair", PAIR))
                self.assertTrue(entered.wait(3))
                yield json.dumps(call("collab_submit_pair", {**PAIR, "request_key": "other"}, 2))
                yield json.dumps(call("collab_snapshot", {"request_key": "batch"}, 3))
                for number, provider in ((4, "claude"), (5, "grok")):
                    args = {"provider": provider, "task": "single", "request_key": provider}
                    yield json.dumps(call("collab_submit", args, number))
                responses = {r["id"]: r for r in (out.items.get(timeout=3) for _ in range(4))}
                for number in (2, 4):
                    self.assertEqual(responses[number]["error"]["code"], -32000)
                for number in (3, 5):
                    self.assertFalse(responses[number]["result"]["isError"])
            finally:
                release.set()

        serve(core, lines(), out, per_provider=1, control_workers=1)
        self.assertFalse(out.items.get(timeout=3)["result"]["isError"])
        core.submit_pair.assert_called_once()
        core.submit.assert_called_once_with(provider="grok", task="single", request_key="grok")


if __name__ == "__main__":
    unittest.main()
