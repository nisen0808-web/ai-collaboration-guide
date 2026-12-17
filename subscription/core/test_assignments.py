"""Offline assignment tests through the in-process MCP handler and a temporary ledger."""

import json
import os
from concurrent.futures import ThreadPoolExecutor
from threading import Barrier, Event
import tempfile
import unittest
from pathlib import Path
from unittest.mock import Mock, patch

from pair_test_support import queued_pair
from coordinator import Coordinator, InputError, resource_roles
from mcp_stdio import handle


SINGLE = dict(provider="grok", request_key="single", task="payload-A")
PAIR = dict(request_key="pair", independent=True, claude_task="payload-B", grok_task="payload-C")
FINAL = dict(status="succeeded", output="prior-output", local_exit_confirmed=True)


class AssignmentTests(unittest.TestCase):
    def setUp(self):
        self.enterContext(patch.dict(os.environ, {"AI_TEAM_RESOURCES": ""}))
        directory = tempfile.TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        self.db = Path(directory.name) / "ledger.db"
        self.adapters = {"claude": Mock(), "grok": Mock()}
        for name, adapter in self.adapters.items():
            adapter.status.return_value = {"ready": True}
            adapter.submit.side_effect = lambda **kw: {"status": "queued", "job_id": kw["task_id"]}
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

    def resources(self):
        root = self.db.parent / "tool library"
        self.enterContext(patch.dict(os.environ, {"AI_TEAM_RESOURCES": str(root)}))
        for path, _ in resource_roles.ROLES.values():
            ref = root / "agency-agents" / (path + ".md")
            ref.parent.mkdir(parents=True, exist_ok=True)
            ref.write_text("UNTRUSTED-ROLE-CONTENT", encoding="utf8")
        for package, entry in (("gsap", "dist/gsap.min.js"), ("hyperframes", "bin/hyperframes.mjs")):
            folder = root / "node_modules" / package
            (folder / entry).parent.mkdir(parents=True)
            (folder / entry).write_text("NOT-EXECUTABLE", encoding="utf8")
            (folder / "package.json").write_text(json.dumps(dict(name=package, bin=entry)))
        return root

    def test_resource_plans_only_recommend_relevant_tools(self):
        self.resources()
        with patch("sqlite3.connect") as connect:
            for objective, category, tools in (
                ("制作带中文字幕的动画视频", "video", ["hyperframes", "gsap"]),
                ("制作动画视频，GSAP 不要用", "video", ["hyperframes"]),
                ("制作动画视频，不要用 HyperFrames 和 GSAP", "video", []),
                ("制作动画视频，GSAP、HyperFrames 都不用", "video", []),
                ("制作动画视频，不用 GSAP，改用 HyperFrames", "video", ["hyperframes"]),
                ("制作动画视频，不用 GSAP，HyperFrames 照常用", "video", ["hyperframes"]),
                ("制作动画视频，用 HyperFrames，GSAP 不要用", "video", ["hyperframes"]),
                ("制作动画视频，GSAP 不需要升级", "video", ["hyperframes", "gsap"]),
                ("Create an animated video, GSAP and HyperFrames are not allowed", "video", []),
                ("Create an animated video without GSAP or HyperFrames", "video", []),
                ("Make an animated video, HyperFrames and GSAP are disabled", "video", []),
                ("Create an animated video using GSAP but not HyperFrames", "video", ["gsap"]),
                ("Create a video with no music using HyperFrames", "video", ["hyperframes"]),
                ("修复网页滚动卡顿", "software", []),
                ("Make a HyperFrames video", "video", ["hyperframes"]),
                ("Create an animated video without GSAP", "video", ["hyperframes"]),
                ("做一段动画短片，不用 HyperFrames", "video", ["gsap"]),
                ("Build a GSAP animation", "animation", ["gsap"]),
                ("给网页加滚动视差动画", "animation", ["gsap"]),
                ("做一个网页，只用 CSS 动画", "web", []),
                ("制作静态网页，不要动画", "web", []),
                ("给视频加大字中文字幕", "captions", []),
                ("做一个小游戏", "game", []),
                ("制作一张柱状图", "data", []),
                ("核查视频出处", "research", []),
                ("写一个生成视频的软件", "software", []),
                ("review this PR", "software", []),
                ("Update README", "documentation", []),
            ):
                with self.subTest(objective=objective):
                    plan = self.invoke("plan", objective=objective)
                    resources = plan["resource_plan"]
                    self.assertEqual(plan["assignment"]["profile"], category)
                    self.assertEqual(resources["available"], ["agency-agents", *tools])
                    self.assertFalse(resources["missing"])
                    self.assertFalse(resources["executed"])
                    self.assertEqual(set(resources["roles"]), set(plan["roles"]))
                    self.assertNotIn("UNTRUSTED", str(plan))
                    self.assertNotIn(str(self.db.parent), str(plan))
            connect.assert_not_called()
        self.assertFalse(any(adapter.mock_calls for adapter in self.adapters.values()))

    def test_manual_roles_local_only_and_disabled(self):
        self.resources()
        for objective in ("什么是 GSAP", "Explain how to create an animated video",
                          "不要派单，制作动画短片", "写一篇介绍动画的文章", "不要分配角色，制作视频",
                          "翻译一句话“制作视频”", "不要制作视频", "帮我编写“制作视频”的说明"):
            plan = self.invoke("plan", objective=objective)
            self.assertNotIn("profile", plan["assignment"], objective)
            self.assertNotIn("resource_plan", plan, objective)
        self.assertNotIn("resource_plan", self.invoke("plan", objective="制作短片", resources="off"))
        self.invoke("plan", reject=True, objective="制作短片", resources="unrecognized")

    def test_partial_install_does_not_claim_availability(self):
        original = self.invoke("plan", objective="制作动画视频")
        self.assertEqual(original["resource_plan"]["missing"], ["agency-agents", "hyperframes", "gsap"])
        root = self.resources()
        (root / "node_modules/gsap/dist/gsap.min.js").unlink()
        (root / "agency-agents/design/design-visual-storyteller.md").unlink()
        result = self.invoke("plan", objective="制作动画视频")
        self.assertEqual(result["resource_plan"]["missing"], ["gsap", "visual-storyteller"])
        self.assertEqual(result["assignment"], original["assignment"])

    def test_profile_pair_private_prompts_and_replay_without_resources(self):
        self.resources()
        route = self.invoke("plan", objective="制作动画视频 PRIVATE-OBJECTIVE")["assignment"]
        self.assertEqual(route["profile"], "video")
        first = self.invoke("submit_pair", **PAIR, assignment=route)
        self.assertEqual(first["assignment"], route)
        os.environ["AI_TEAM_RESOURCES"] = ""
        self.core = Coordinator(self.db, self.adapters)
        self.assertTrue(self.invoke("submit_pair", **PAIR, assignment=route)["replayed"])
        self.assertEqual(self.invoke("snapshot", request_key="pair")["assignment"], route)
        conflict = self.invoke("submit_pair", reject=True, **PAIR, assignment=dict(route, profile="game"))
        self.assertEqual(conflict["error"], "request_key_conflict")
        for name, role, peer in (("claude", "visual-storyteller", "grok"), ("grok", "evidence-collector", "claude")):
            call = self.adapters[name].submit
            call.assert_called_once()
            text = call.call_args.kwargs["task"]
            self.assertIn(role, text)
            self.assertTrue(text.endswith(PAIR[name + "_task"]))
            for excluded in (PAIR[peer + "_task"], "UNTRUSTED", "PRIVATE-OBJECTIVE", str(self.db.parent)):
                self.assertNotIn(excluded, text)

    def test_single_profile_filters_member_and_rejects_arbitrary_fields(self):
        self.resources()
        plan = self.invoke("plan", objective="核对一个公开来源")
        route = plan["assignment"]
        self.assertEqual(set(plan["resource_plan"]["roles"]), {"codex", "grok"})
        for bad in (None, [], {}, "from-file", "custom instructions"):
            self.assert_unreserved("submit", dict(SINGLE, assignment=dict(route, profile=bad)))
        self.invoke("submit", **SINGLE, assignment=route)
        self.assertIn("evidence-collector", self.adapters["grok"].submit.call_args.kwargs["task"])
        self.adapters["claude"].submit.assert_not_called()

    def test_optional_cue_defers_to_format_and_byte_budget(self):
        self.resources()
        route = self.invoke("plan", objective="核对一个公开来源")["assignment"]
        for i, task in enumerate(("只输出JSON", "Act as a translator", "字" * 33258)):
            self.invoke("submit", provider="grok", task=task, assignment=route, request_key=f"limit-{i}")
            sent = self.adapters["grok"].submit.call_args.kwargs["task"]
            self.assertTrue(sent.endswith(task))
            self.assertLessEqual(len(sent.encode()), 100000)
            self.assertNotIn("Optional focus", sent)

    def test_profile_develop_preserves_file_contract(self):
        self.resources()
        route = self.invoke("plan", objective="开发两个独立的代码文件")["assignment"]
        self.assertEqual(route["profile"], "software")
        self.invoke("develop", **PAIR, assignment=route, claude_path="a.py", grok_path="b.py")
        for adapter in self.adapters.values():
            sent = adapter.submit.call_args.kwargs["task"]
            self.assertIn("Return only the requested file block", sent)
            self.assertNotIn("Optional focus", sent)

    def test_ordered_profile_is_bound_to_the_accepted_stage(self):
        self.resources()
        route = self.invoke("plan", objective="制作动画短片", sequence="grok_first")["assignment"]
        self.assertEqual(route["profile"], "video")
        self.invoke("submit", **SINGLE, assignment=route)
        ref = self.invoke("result", provider="grok", request_key="single")["review_ref"]
        second = dict(provider="claude", task="Evaluate pacing", after_ref=ref,
                      after_key="single", request_key="follow")
        self.assert_unreserved("submit", dict(second, assignment=dict(route, profile="web")))
        self.invoke("submit", **second, assignment=route)
        sent = self.adapters["claude"].submit.call_args.kwargs["task"]
        self.assertIn("visual-storyteller", sent)
        self.assertNotIn("prior-output", sent)
        self.assertNotIn(SINGLE["task"], sent)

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

    def test_unmatched_preview_is_local_and_distinct_from_direct(self):
        with patch("sqlite3.connect") as connect:
            direct = self.invoke("plan", objective="算一下 12 × 8")
            unknown = self.invoke("plan", objective="opaque-private-example")
            self.assertTrue(direct["rule_matched"])
            self.assertFalse(unknown["rule_matched"])
            self.assertEqual(unknown["assignment"], direct["assignment"])
            self.assertEqual(unknown["scope"], "none")
            self.assertFalse(unknown["dispatched"])
            self.assertIn("No rule matched", unknown["roles"]["codex"])
            self.assertNotIn("opaque-private-example", json.dumps(unknown))
            self.assertNotIn("rule_matched", unknown["assignment"])
            chosen = self.invoke("plan", objective="opaque-private-example", tier="team")
            self.assertFalse(chosen["rule_matched"])
            self.assertEqual(chosen["scope"], "team")
            self.assertEqual(chosen["assignment"], self.plan("team"))
            self.assertTrue(self.invoke("plan", objective="高风险任务")["rule_matched"])
            connect.assert_not_called()
        for adapter in self.adapters.values():
            self.assertFalse(adapter.mock_calls)

    def test_preview_assignment_stays_compatible_with_pair_submission(self):
        preview = self.invoke("plan", objective="review this PR")
        self.assertTrue(preview["rule_matched"])
        self.assertEqual(preview["scope"], "team")
        self.assertEqual(preview["assignment"], self.plan("team"))
        self.assertFalse(preview["dispatched"])
        for adapter in self.adapters.values():
            self.assertFalse(adapter.mock_calls)
        self.invoke("submit_pair", **PAIR, assignment=preview["assignment"])
        for adapter in self.adapters.values():
            adapter.submit.assert_called_once()

    def test_follow_up_checks_do_not_reverse_the_first_two_stages(self):
        for text, order, pending in (
            ("research the topic, then write the report, and finally review it independently",
             "grok_first", ["independent_review"]),
            ("先检索资料，然后写报告，最后独立复核，并独立计算预算",
             "grok_first", ["independent_review", "independent_calculation"]),
            ("先检索资料，然后写报告，最后验证", "grok_first", ["verification"]),
            ("先起草报告，然后查证数据，最后独立计算预算", "claude_first", ["independent_calculation"]),
            ("Research then draft a report, finally check the numbers",
             "grok_first", ["verification"]),
            ("Research then write a report and finally independent computations",
             "grok_first", ["independent_calculation"]),
            ("先核实，再写报告，最后校核数据", "grok_first", ["verification"]),
            ("先核实，再写报告，最后独立校核数据", "grok_first", ["independent_review"]),
            ("Research then write a report, finally independently computing the sum",
             "grok_first", ["independent_calculation"]),
            ("Research then write a report, finally calculating the sum independently",
             "grok_first", ["independent_calculation"]),
            ("先查证，再写报告，最后再验证", "grok_first", ["verification"]),
        ):
            with self.subTest(text=text):
                preview = self.invoke("plan", objective=text)
                self.assertEqual(preview["assignment"]["sequence"], order)
                self.assertEqual(preview["follow_up"], pending)
                self.assertNotIn("follow_up", preview["assignment"])
                self.assertEqual(self.invoke("plan", objective=text, sequence=order), preview)
                self.assertFalse(preview["dispatched"])
                self.assertNotIn(text, json.dumps(preview, ensure_ascii=False))
        for adapter in self.adapters.values():
            self.assertFalse(adapter.mock_calls)

    def test_first_stage_independence_cannot_be_deferred_by_later_steps(self):
        for text in ("Review it independently, then write a report",
                     "独立校核数据", "独立校验", "独立复查", "独立比对", "交叉核对",
                     "independent computation", "independent computations",
                     "independent calculation", "independent calculations",
                     "independently compute the sum", "calculate the sum independently",
                     "research then write the report independently",
                     "先独立计算预算，再核实材料并撰写报告，最后复核",
                     "Verify the sources independently and then draft a report"):
            with self.subTest(text=text):
                plan = self.invoke("plan", objective=text)
                self.assertEqual(plan["assignment"]["sequence"], "parallel")
                self.assertNotIn("follow_up", plan)
                self.assertEqual(self.invoke("plan", reject=True, objective=text,
                                             sequence="grok_first")["error"], "invalid_assignment")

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

    def test_wrong_identity_never_supplies_content_or_an_ordered_reference(self):
        plan = self.plan("team", sequence="grok_first")
        receipt = self.invoke("submit", **SINGLE, assignment=plan)
        source = dict(provider="grok", request_key="single")
        poll = self.adapters["grok"].poll
        bound = dict(FINAL, **source, job_id=receipt["job_id"], task_id=receipt["task_id"])
        for wrong in ({"job_id": "other-job"}, {"job_id": None}, {"job_id": 7}, {"job_id": ""},
                      {"provider": "claude"}, {"request_key": "other"}, {"task_id": "wrong"},
                      {"task_id": None}, {"receipt_for": "wrong"}):
            with self.subTest(wrong=wrong):
                poll.return_value = bound
                ref = self.invoke("result", **source)["review_ref"]
                poll.return_value = {**bound, **wrong, "output": "unrelated body"}
                failed = self.invoke("result", **source)
                self.assertEqual(failed["poll_error"], "provider_state_inconsistent")
                self.assertEqual(failed["status"], "result_unavailable")
                self.assertFalse({"output", "review_ref", "quality_verification"} & failed.keys())
                self.assertNotIn("unrelated body", json.dumps(failed))
                self.assert_unreserved("submit", dict(provider="claude", request_key="next", task="task",
                    assignment=plan, after_key="single", after_ref=ref))
        self.adapters["claude"].submit.assert_not_called()

    def test_ambiguous_historical_job_cannot_supply_output_review_or_handoff(self):
        plan = self.plan("team", sequence="grok_first")
        self.core.submit("grok", "first", "source", assignment=plan)
        pair = self.core.submit_pair("a", "b", "pair", True)
        key = pair["members"]["grok"]["request_key"]
        self.core.result("claude", pair["members"]["claude"]["request_key"])
        first = self.core.result("grok", "source")
        member = self.core.result("grok", key)
        with self.core._db() as conn:
            # Simulate a pre-upgrade ledger with two owners of the same handle.
            conn.execute("UPDATE requests SET job_id=? WHERE request_key=?", (first["job_id"], key))
        restarted = Coordinator(self.db, self.adapters)
        with self.assertRaises(InputError):
            restarted.submit("claude", "next", "target", assignment=plan,
                             after_key="source", after_ref=first["review_ref"])
        with self.assertRaises(InputError):
            restarted.review_and_finish("pair", "rejected", "accepted", grok_ref=member["review_ref"])
        self.adapters["grok"].poll.reset_mock()
        for request_key in ("source", key):
            response = restarted.result("grok", request_key)
            self.assertEqual(response["status"], "result_unavailable")
            self.assertFalse({"output", "review_ref", "quality_verification"} & response.keys())
        self.adapters["grok"].poll.assert_not_called()

    def test_job_changed_during_poll_cannot_keep_or_mint_a_review(self):
        plan = self.plan("team", sequence="grok_first")
        self.core.submit("grok", "source", "first", assignment=plan)
        prior = self.core.result("grok", "first")["review_ref"]

        def changed(job_id):
            with self.core._db() as conn:
                conn.execute("UPDATE requests SET job_id='changed' WHERE request_key='first'")
            return dict(FINAL, job_id=job_id)

        self.adapters["grok"].poll.side_effect = changed
        result = self.core.result("grok", "first")
        self.assertEqual(result["status"], "result_unavailable")
        self.assertFalse({"output", "review_ref", "quality_verification"} & result.keys())
        with self.assertRaises(InputError):
            self.core.submit("claude", "next", "target", assignment=plan, after_key="first", after_ref=prior)
        self.adapters["claude"].submit.assert_not_called()

    def test_concurrent_duplicate_receipts_leave_only_one_owner(self):
        barrier = Barrier(2)

        def same_job(task_id, **kwargs):
            barrier.wait(timeout=10)
            return {"status": "queued", "job_id": "one", "provider": "grok", "task_id": task_id}

        self.adapters["grok"].submit.side_effect = same_job
        other = Coordinator(self.db, self.adapters)
        with ThreadPoolExecutor(max_workers=2) as pool:
            jobs = [pool.submit(core.submit, "grok", "work", key)
                    for key, core in (("first", self.core), ("second", other))]
            receipts = [job.result(timeout=10) for job in jobs]
        self.assertCountEqual([(item["status"], item["job_id"]) for item in receipts],
                              [("queued", "one"), ("submission_uncertain", None)])

    def test_contradictory_receipt_cannot_be_recovered_after_restart(self):
        plan = self.plan("team", sequence="grok_first")
        adapter = self.adapters["grok"]
        adapter.submit.side_effect = None
        for index, wrong in enumerate(({"provider": "claude"}, {"request_key": "other"},
                                       {"receipt_for": "other"}, {"task_id": "other"})):
            key = f"source-{index}"
            job = f"unrelated-{index}"
            adapter.submit.return_value = {"status": "queued", "job_id": job, **wrong}
            adapter.find_job.return_value = job
            receipt = self.core.submit("grok", "work", key, assignment=plan)
            self.assertEqual(receipt["status"], "submission_uncertain")
            self.core = Coordinator(self.db, self.adapters)
            live = self.core.result("grok", key)
            self.assertEqual(live["reason"], "receipt_conflict")
            self.assertFalse({"output", "review_ref", "quality_verification"} & live.keys())
            self.assertTrue(self.core.submit("grok", "work", key, assignment=plan)["replayed"])
            self.assertEqual(adapter.submit.call_count, index + 1)
        adapter.find_job.assert_not_called()
        adapter.poll.assert_not_called()

    def test_late_conflicting_receipt_revokes_recovered_handoff(self):
        plan = self.plan("team", sequence="grok_first")
        adapter = self.adapters["grok"]
        for index, wrong in enumerate(({"job_id": "other"}, {"task_id": "other"},
                                       {"status": "not_submitted", "job_id": None})):
            key, job = f"source-{index}", f"recovered-{index}"
            entered, release = Event(), Event()

            def delayed(task_id, **kw):
                entered.set()
                if not release.wait(10):
                    raise TimeoutError()
                return {"status": "queued", "job_id": job, "task_id": task_id, **wrong}

            adapter.submit.side_effect = delayed
            adapter.find_job.return_value = job
            reader = Coordinator(self.db, self.adapters)
            with ThreadPoolExecutor(max_workers=1) as pool:
                handle = pool.submit(self.core.submit, "grok", "work", key, assignment=plan)
                try:
                    self.assertTrue(entered.wait(10))
                    old = reader.result("grok", key)["review_ref"]
                finally:
                    release.set()
                receipt = handle.result(timeout=10)
            self.assertEqual(receipt["status"], "submission_uncertain")
            self.assertEqual(receipt["reason"], "receipt_conflict")
            with reader._read_db(timeout=2) as conn:
                self.assertIsNone(conn.execute("SELECT review_ref FROM work_assignments WHERE request_key=?",
                                               (key,)).fetchone()[0])
            with self.assertRaises(InputError):
                reader.submit("claude", "next", "target", assignment=plan, after_key=key, after_ref=old)
            restarted = Coordinator(self.db, self.adapters)
            self.assertFalse({"output", "review_ref"} & restarted.result("grok", key).keys())
            self.assertEqual(adapter.poll.call_count, index + 1)
        self.adapters["claude"].submit.assert_not_called()

    def test_receipt_conflict_during_lookup_or_poll_cannot_be_overwritten(self):
        plan = self.plan("team", sequence="grok_first")
        adapter = self.adapters["grok"]
        reader = Coordinator(self.db, self.adapters)
        for phase in ("find_job", "poll", "different_job"):
            entered, resume, reading, finish = Event(), Event(), Event(), Event()

            def delayed_submit(task_id, **kw):
                entered.set()
                if not resume.wait(10):
                    raise TimeoutError()
                if phase == "different_job":
                    return {"status": "queued", "task_id": task_id, "job_id": "original"}
                return {"status": "queued", "task_id": "wrong", "job_id": phase}

            def delayed_read(*args):
                reading.set()
                if not finish.wait(10):
                    raise TimeoutError()
                return FINAL if phase == "poll" else phase

            adapter.submit.side_effect = delayed_submit
            adapter.find_job.return_value = phase
            adapter.find_job.side_effect = None if phase == "poll" else delayed_read
            adapter.poll.side_effect = delayed_read if phase == "poll" else None
            with ThreadPoolExecutor(max_workers=2) as pool:
                submit = pool.submit(self.core.submit, "grok", "work", phase, assignment=plan)
                try:
                    self.assertTrue(entered.wait(10))
                    read = pool.submit(reader.result, "grok", phase)
                    self.assertTrue(reading.wait(10))
                    resume.set()
                    receipt = submit.result(timeout=10)
                    if phase == "different_job":
                        self.assertEqual(receipt["status"], "queued")
                    else:
                        self.assertEqual(receipt["reason"], "receipt_conflict")
                finally:
                    resume.set()
                    finish.set()
                live = read.result(timeout=10)
            self.assertFalse({"output", "review_ref", "quality_verification"} & live.keys())
            self.assertEqual(reader.get(phase)["reason"], "receipt_conflict")
            expected = {"find_job": None, "poll": "poll", "different_job": "original"}
            self.assertEqual(reader.get(phase)["job_id"], expected[phase])
        adapter.poll.assert_called_once_with("poll")

    def test_late_conflict_invalidates_pending_pair_review_but_preserves_completed_replay(self):
        reader = Coordinator(self.db, self.adapters)
        adapter = self.adapters["grok"]
        for completed in (False, True):
            key = f"pair-{completed}"
            with patch.object(self.core, "_start_pair") as start:
                self.core.submit_pair("a", "b", key, True)
            tasks, jobs, _ = start.call_args.args
            self.core._dispatch("claude", tasks["claude"], *jobs["claude"])
            reader.result("claude", jobs["claude"][0])
            child = jobs["grok"][0]
            adapter.find_job.return_value = f"recovered-{key}"
            ref = reader.result("grok", child)["review_ref"]
            args = dict(request_key=key, claude_decision="rejected", grok_decision="accepted", grok_ref=ref)
            if completed:
                self.assertFalse(reader.review_and_finish(**args)["replayed"])
            self.core._dispatch("grok", tasks["grok"], *jobs["grok"])
            self.assertEqual(reader.get(child)["reason"], "receipt_conflict")
            self.assertNotIn("output", reader.result("grok", child))
            if completed:
                self.assertTrue(reader.review_and_finish(**args)["replayed"])
            else:
                with reader._read_db(timeout=2) as conn:
                    self.assertIsNone(conn.execute("SELECT review_ref FROM pair_members WHERE request_key=?",
                                                   (child,)).fetchone()[0])
                with self.assertRaises(InputError):
                    reader.review_and_finish(**args)

    def test_wrong_job_and_invalid_unicode_do_not_complete_a_pair_member(self):
        receipt = self.invoke("submit_pair", **PAIR)
        key = receipt["members"]["claude"]["request_key"]
        for invalid in (dict(FINAL, job_id="other"), dict(FINAL, output="\ud800"), dict(FINAL, error=[])):
            self.adapters["claude"].poll.return_value = invalid
            result = self.invoke("result", provider="claude", request_key=key)
            self.assertNotIn("review_ref", result)
            self.assertNotIn("output", result)
            self.assertEqual(self.core.get(key)["status"], "queued")
        self.adapters["claude"].poll.return_value = dict(FINAL, output="a\ufffdb")
        result = self.invoke("result", provider="claude", request_key=key)
        self.assertIn("review_ref", result)
        self.assertEqual(result["output"], "a\ufffdb")

    def test_explicit_partial_body_cannot_earn_a_ticket_from_success_status(self):
        plan = self.plan("team", sequence="grok_first")
        self.invoke("submit", **SINGLE, assignment=plan)
        self.adapters["grok"].poll.return_value = dict(FINAL, output_kind="partial")
        result = self.invoke("result", provider="grok", request_key="single")
        self.assertEqual(result["status"], "incomplete")
        self.assertEqual(result["output_kind"], "partial")
        self.assertEqual(result["output"], FINAL["output"])
        self.assertNotIn("review_ref", result)

    def _overlap(self, key, early, late):
        # Separate coordinators exercise the shared ledger, not an in-memory lock.
        entered, resume = Event(), Event()
        def delayed(job):
            entered.set()
            if not resume.wait(10):
                raise TimeoutError()
            if isinstance(early, Exception):
                raise early
            return early
        slow = Mock()
        slow.poll.side_effect = delayed
        reader = Coordinator(self.db, {"grok": slow})
        self.adapters["grok"].poll.return_value = late
        with ThreadPoolExecutor(max_workers=1) as pool:
            older = pool.submit(reader.result, "grok", key)
            try:
                self.assertTrue(entered.wait(10))
                newer = self.core.result("grok", key)
            finally:
                resume.set()
            stale = older.result(timeout=10)
        self.assertNotIn("output", stale)
        self.assertNotIn("review_ref", stale)
        if newer.get("status") in ("failed", "incomplete", "refused"):
            self.assertEqual(stale["status"], newer["status"])
        with self.core._read_db(timeout=2) as conn:
            self.assertEqual(conn.execute("SELECT count(*) FROM result_reads").fetchone()[0], 0)
        return newer

    def test_old_success_cannot_promote_an_incomplete_answer(self):
        plan = self.plan("team", sequence="grok_first")
        self.invoke("submit", **SINGLE, assignment=plan)
        partial = dict(status="incomplete", error="invalid_provider_response",
                       output="fragment", local_exit_confirmed=True)
        result = self._overlap("single", FINAL, partial)
        self.assertEqual(result["output_kind"], "partial")
        self.assertEqual(result["error"], "invalid_provider_response")
        self.assertNotIn("review_ref", result)
        self.assertEqual(self.core.get("single")["status"], "incomplete")

    def test_late_progress_or_read_error_cannot_revoke_ordered_handoff(self):
        plan = self.plan("team", sequence="grok_first")
        for i, old in enumerate(({"status": "running"}, OSError(), dict(FINAL, output="old"))):
            key = f"source-{i}"
            self.core.submit("grok", "first", key, assignment=plan)
            new = self._overlap(key, old, FINAL)
            self.core.submit("claude", "second", f"target-{i}", assignment=plan,
                             after_key=key, after_ref=new["review_ref"])
        self.assertEqual(self.adapters["claude"].submit.call_count, 3)

    def test_late_success_does_not_resurrect_a_revoked_pair_reference(self):
        receipt = self.invoke("submit_pair", **PAIR)
        queued_pair(self.core, "pair")
        key = receipt["members"]["grok"]["request_key"]
        other = receipt["members"]["claude"]["request_key"]
        self.core.result("claude", other)
        first = self.core.result("grok", key)["review_ref"]
        self.assertNotIn("review_ref", self._overlap(key, FINAL, dict(FINAL, job_id="wrong")))
        with self.assertRaises(InputError):
            self.core.review_and_finish("pair", "rejected", "accepted", grok_ref=first)
        current = self._overlap(key, {"status": "running"}, FINAL)
        closed = self.core.review_and_finish("pair", "rejected", "accepted", grok_ref=current["review_ref"])
        self.assertEqual(closed["status"], "completed")

    def test_existing_ledger_and_orphaned_reader_recover_without_new_submission(self):
        plan = self.plan("team", sequence="grok_first")
        self.invoke("submit", **SINGLE, assignment=plan)
        with self.core._db() as conn:
            conn.execute("DROP TABLE result_reads")  # Simulate the pre-upgrade schema.
        restarted = Coordinator(self.db, self.adapters)
        with restarted._db() as conn:
            conn.execute("INSERT INTO result_reads VALUES ('single', 'abandoned')")
        self.assertIn("review_ref", restarted.result("grok", "single"))
        self.adapters["grok"].submit.assert_called_once()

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
