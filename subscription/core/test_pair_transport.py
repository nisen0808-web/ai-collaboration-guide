"""Offline MCP pair tests with synthetic tasks and in-process adapters."""

import io
import json
import queue
import tempfile
import threading
import unittest
from pathlib import Path
from unittest.mock import Mock

from coordinator import Coordinator
from mcp_stdio import MAX_LINE_BYTES, handle, serve


PAIR = {"request_key": "batch", "independent": True, "claude_task": "left", "grok_task": "right"}


def call(name, arguments, number=1):
    return {"jsonrpc": "2.0", "method": "tools/call", "id": number,
            "params": {"name": name, "arguments": arguments}}


class PairTransportTests(unittest.TestCase):
    def test_discovery_describes_effects_and_required_arguments(self):
        core = Mock()
        request = {"jsonrpc": "2.0", "id": 1, "method": "initialize"}
        self.assertEqual(handle(core, request)["result"]["serverInfo"]["version"], "0.2.0")
        request["method"] = "tools/list"
        tools = {item["name"]: item for item in handle(core, request)["result"]["tools"]}
        for name, readonly, external, required in (
            ("collab_submit_pair", False, True, set(PAIR)),
            ("collab_snapshot", True, False, {"request_key"}),
            ("collab_review_and_finish", False, False, {"request_key", "claude_decision", "grok_decision"}),
        ):
            tool = tools[name]
            self.assertIs(tool["annotations"]["readOnlyHint"], readonly)
            self.assertIs(tool["annotations"]["openWorldHint"], external)
            self.assertEqual(set(tool["inputSchema"]["required"]), required)
            self.assertFalse(tool["inputSchema"]["additionalProperties"])
        self.assertIs(tools["collab_submit_pair"]["inputSchema"]["properties"]["independent"]["const"], True)
        self.assertFalse(core.mock_calls)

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
            self.assertTrue(handle(core, call("collab_review_and_finish", wrong))["result"]["isError"])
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
