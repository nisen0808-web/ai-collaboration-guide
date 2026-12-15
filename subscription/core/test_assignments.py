"""Offline assignment tests through the in-process MCP handler and a temporary ledger."""

import json
from concurrent.futures import ThreadPoolExecutor
from threading import Barrier
import tempfile
import unittest
from pathlib import Path
from unittest.mock import Mock, patch

from coordinator import Coordinator, InputError
from mcp_stdio import handle


SINGLE = dict(provider="grok", request_key="single", task="payload-A")
PAIR = dict(request_key="pair", independent=True, claude_task="payload-B", grok_task="payload-C")
FINAL = dict(status="succeeded", output="prior-output", local_exit_confirmed=True)


class AssignmentTests(unittest.TestCase):
    def setUp(self):
        directory = tempfile.TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        self.db = Path(directory.name) / "ledger.db"
        self.adapters = {"claude": Mock(), "grok": Mock()}
        for name, adapter in self.adapters.items():
            adapter.status.return_value = {"ready": True}
            adapter.submit.return_value = {"status": "queued", "job_id": name}
            adapter.poll.return_value = FINAL.copy()
        self.core = Coordinator(self.db, self.adapters)

    def invoke(self, tool, reject=False, **args):
        request = {"jsonrpc": "2.0", "id": 1, "method": "tools/call",
                   "params": {"name": "collab_" + tool, "arguments": args}}
        result = handle(self.core, request)["result"]
        self.assertIs(result["isError"], reject, result)
        data = result["structuredContent"]
        if reject:
            self.assertIn("error", data)
        return data

    def plan(self, tier, **options):
        return self.invoke("plan", objective="synthetic-goal", tier=tier, **options)["assignment"]

    def assert_unreserved(self, tool, args):
        self.invoke(tool, reject=True, **args)
        self.assertEqual(self.core.get(args["request_key"]), {"status": "not_found"})

    def assert_prefixed(self, provider, payload, excluded):
        submit = self.adapters[provider].submit
        submit.assert_called_once()
        sent = submit.call_args.kwargs["task"]
        self.assertTrue(sent.endswith(payload))
        self.assertIn(provider, sent[:-len(payload)].lower())
        self.assertNotIn(excluded, repr(submit.call_args))
        self.assertNotIn("synthetic-goal", sent)

    def test_discovery_distinguishes_planning_from_submission(self):
        tools = handle(self.core, {"jsonrpc": "2.0", "id": 1, "method": "tools/list"})["result"]["tools"]
        specs = {item["name"]: item for item in tools}
        plan = specs["collab_plan"]
        self.assertTrue(plan["annotations"]["readOnlyHint"])
        self.assertFalse(plan["annotations"]["openWorldHint"])
        self.assertEqual(plan["inputSchema"]["required"], ["objective"])
        for name, options in (("status", {"scope"}), ("submit", {"assignment", "after_key", "after_ref"}),
                              ("submit_pair", {"assignment"})):
            schema = specs["collab_" + name]["inputSchema"]
            self.assertTrue(options <= schema["properties"].keys())
            self.assertTrue(options.isdisjoint(schema.get("required", [])))

    def test_plan_is_local_and_returns_resolved_assignments_only(self):
        with patch("sqlite3.connect") as connect:
            for tier, options, sequence, providers, scope in (
                ("direct", {}, "direct", [], "none"),
                ("specialist", {"specialist": "claude"}, "single", ["claude"], "claude"),
                ("team", {"sequence": "parallel"}, "parallel", ["claude", "grok"], "team"),
            ):
                data = self.invoke("plan", objective="synthetic-goal", tier=tier, lead="codex", **options)
                self.assertEqual(data["assignment"], dict(tier=tier, lead="codex", sequence=sequence,
                                                          providers=providers))
                self.assertEqual(data["scope"], scope)
                self.assertIs(data["dispatched"], False)
                for name in ["codex", *providers]:
                    self.assertTrue(data["roles"][name])
                self.assertNotIn("synthetic-goal", json.dumps(data))
            auto = self.invoke("plan", objective="Review a short example")
            self.assertNotIn("auto", auto["assignment"].values())
            for bad in ({}, {"objective": " "}, {"objective": "test", "task": "extra"},
                        *({"objective": "test", key: "unknown"} for key in
                          ("tier", "lead", "specialist", "sequence"))):
                self.invoke("plan", reject=True, **bad)
            connect.assert_not_called()
        for adapter in self.adapters.values():
            self.assertFalse(adapter.mock_calls)

    def test_status_probes_only_requested_providers(self):
        self.invoke("status", reject=True, scope="invalid")
        for options in ({"scope": "claude"}, {"scope": "grok"}, {"scope": "team"}, {}):
            scope = options.get("scope", "team")
            selected = set(self.adapters) if scope == "team" else {scope}
            self.assertEqual(set(self.invoke("status", **options)["providers"]), selected)
            for name, adapter in self.adapters.items():
                self.assertEqual(adapter.status.call_count, int(name in selected))
                adapter.reset_mock()

    def test_assigned_single_and_pair_survive_restart_and_reject_changed_lead(self):
        for tool, read, args, options in (
            ("submit", "check", SINGLE, dict(tier="specialist", specialist="grok")),
            ("submit_pair", "snapshot", PAIR, dict(tier="team", sequence="parallel")),
        ):
            assignment = self.plan(**options, lead="codex")
            receipt = self.invoke(tool, **args, assignment=assignment)
            self.assertEqual(receipt["assignment"], assignment)
            self.core = Coordinator(self.db, self.adapters)
            saved = self.invoke(read, request_key=args["request_key"])
            self.assertEqual(saved["assignment"], assignment)
            replay = self.invoke(tool, **args, assignment=assignment)
            self.assertTrue(replay["replayed"])
            self.assertEqual(replay["assignment"], assignment)
            changed = self.plan(**options, lead="grok")
            error = self.invoke(tool, reject=True, **args, assignment=changed)
            self.assertEqual(error["error"], "request_key_conflict")
            if tool == "submit":
                self.assert_prefixed("grok", args["task"], "payload-B")
                self.adapters["claude"].submit.assert_not_called()
            else:
                self.assert_prefixed("claude", args["claude_task"], args["grok_task"])
                self.assert_prefixed("grok", args["grok_task"], args["claude_task"])
            for adapter in self.adapters.values():
                adapter.reset_mock()

    def test_reject_bad_assignments_and_check_byte_limit_after_prefix(self):
        direct = self.plan("direct")
        single = self.plan("specialist", specialist="grok")
        pair = self.plan("team", sequence="parallel")
        limit = "字" * 33333 + "a"
        for assignment in (direct, pair, None, {}, dict(single, extra="field"),
                           dict(single, providers=["unknown"]), dict(single, providers=["claude"]),
                           dict(single, providers=["grok", "grok"]), dict(single, lead="unknown")):
            self.assert_unreserved("submit", dict(SINGLE, assignment=assignment))
        self.assert_unreserved("submit", dict(SINGLE, assignment=single, task=limit))
        self.assert_unreserved("submit", dict(SINGLE, assignment=single, after_key="key", after_ref="a" * 32))
        for assignment in (direct, single, self.plan("team", sequence="claude_first"),
                           dict(pair, providers=["claude"]), dict(pair, providers=["grok", "grok"])):
            self.assert_unreserved("submit_pair", dict(PAIR, assignment=assignment))
        for field in ("claude_task", "grok_task"):
            self.assert_unreserved("submit_pair", {**PAIR, "assignment": pair, field: limit})
        for adapter in self.adapters.values():
            self.assertFalse(adapter.mock_calls)

    def test_grok_first(self):
        self.check_sequence("grok", "claude")

    def test_claude_first(self):
        self.check_sequence("claude", "grok")

    def check_sequence(self, first, second):
        assignment = self.plan("team", sequence=first + "_first", lead="codex")
        source = dict(provider=first, request_key="first")
        target = dict(provider=second, request_key="second", task="payload-D", assignment=assignment)
        self.assert_unreserved("submit", target)
        self.invoke("submit", **source, task="payload-E", assignment=assignment)
        self.assert_unreserved("submit", dict(target, after_key="first", after_ref="a" * 32))
        stale = self.invoke("result", **source)["review_ref"]
        current = self.invoke("result", **source)["review_ref"]
        self.assertNotEqual(current, stale)
        ready = dict(target, after_key="first", after_ref=current)
        for bad in (target, dict(target, after_key="first"), dict(target, after_ref=current),
                    dict(ready, after_key="unknown"), dict(ready, after_ref=stale),
                    dict(ready, provider=first), dict(ready, after_ref="invalid"),
                    dict(ready, assignment=dict(assignment, lead=first))):
            self.assert_unreserved("submit", bad)
        self.adapters[second].submit.assert_not_called()
        receipt = self.invoke("submit", **ready)
        self.assertEqual(receipt["assignment"], assignment)
        self.assertNotIn(current, json.dumps(receipt))
        self.core = Coordinator(self.db, self.adapters)
        after = self.invoke("result", **source)
        self.assertTrue(self.invoke("submit", **ready)["replayed"])
        self.assert_unreserved("submit", dict(ready, request_key="third", after_ref=after.get("review_ref", current)))
        self.assert_prefixed(second, target["task"], "prior-output")
        self.assertNotIn(current, repr(self.adapters[second].submit.call_args))
        self.assert_prefixed(first, "payload-E", target["task"])

    def test_bad_read_invalidates_unspent_reference(self):
        assignment = self.plan("team", sequence="grok_first")
        self.invoke("submit", **SINGLE, assignment=assignment)
        source = dict(provider="grok", request_key="single")
        prior = self.invoke("result", **source)["review_ref"]
        self.adapters["grok"].poll.side_effect = RuntimeError("synthetic failure")
        self.assertNotIn("review_ref", self.invoke("result", **source))
        self.assert_unreserved("submit", dict(provider="claude", request_key="next", task="payload-F",
                                              assignment=assignment, after_key="single", after_ref=prior))
        self.adapters["claude"].submit.assert_not_called()

    def test_assigned_pair_children_cannot_replay_as_plain_tasks(self):
        assignment = self.plan("team", sequence="parallel", lead="claude")
        receipt = self.invoke("submit_pair", **PAIR, assignment=assignment)
        self.core = Coordinator(self.db, self.adapters)
        for name, record in receipt["members"].items():
            key = record["request_key"]
            self.assertEqual(self.invoke("check", request_key=key)["assignment"], assignment)
            conflict = self.invoke("submit", request_key=key, provider=name, task=PAIR[name+"_task"], reject=True)
            self.assertEqual(conflict["error"], "request_key_conflict")
            self.adapters[name].submit.assert_called_once()

    def test_concurrent_handoffs_can_only_consume_one_reference(self):
        plan = self.invoke("plan", objective="Research then draft a report")
        assignment = plan["assignment"]
        self.assertEqual(assignment["sequence"], "grok_first")
        self.invoke("submit", **SINGLE, assignment=assignment)
        ref = self.invoke("result", provider="grok", request_key="single")["review_ref"]
        barrier = Barrier(2)

        def consume(index):
            core = Coordinator(self.db, self.adapters)
            barrier.wait(timeout=10)
            try:
                return core.submit("claude", "approved summary", f"next-{index}",
                                   assignment=assignment, after_key="single", after_ref=ref)["status"]
            except InputError as exc:
                return exc.code

        with ThreadPoolExecutor(max_workers=2) as pool:
            self.assertCountEqual(pool.map(consume, range(2)), ["queued", "review_ref_stale"])
        self.adapters["claude"].submit.assert_called_once()

    def test_refused_or_unconfirmed_first_stage_cannot_authorize_handoff(self):
        assignment = self.plan("team", sequence="grok_first")
        for i, override in enumerate((dict(content_status="refused"), dict(truncated=True),
                                      dict(local_exit_confirmed=False), dict(output=""))):
            source = dict(request_key=f"source-{i}", provider="grok")
            self.invoke("submit", **source, task="source", assignment=assignment)
            self.adapters["grok"].poll.return_value = {**FINAL, **override}
            self.assertNotIn("review_ref", self.invoke("result", **source))
            self.assert_unreserved("submit", dict(provider="claude", request_key=f"next-{i}",
                assignment=assignment, task="second", after_key=source["request_key"], after_ref="c" * 32))
        self.adapters["claude"].submit.assert_not_called()

    def test_unassigned_submit_keeps_original_payload(self):
        self.invoke("submit", **SINGLE)
        self.assertTrue(self.invoke("submit", **SINGLE)["replayed"])
        submit = self.adapters["grok"].submit
        submit.assert_called_once()
        self.assertEqual(submit.call_args.kwargs["task"], SINGLE["task"])


if __name__ == "__main__":
    unittest.main()
