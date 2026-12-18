"""Public mailbox integration using the real ledger and synthetic adapters only."""
import json
from pathlib import Path
import queue
import tempfile
import threading
import unittest
from unittest.mock import Mock, patch

import team_mail
from coordinator import Coordinator, _MailPort
from mcp_stdio import handle, serve
from test_mcp_stdio import OutputQueue


def call(args, number=1, name="collab_mailbox"):
    return dict(jsonrpc="2.0", method="tools/call", id=number,
                params=dict(name=name, arguments=args))


def send(key="mail", first="grok"):
    return dict(stage="send", request_key=key, message="Compare sample sizes.",
                recipients=[first, "claude" if first == "grok" else "grok"])


def approve(reply):
    return dict(stage="forward", request_key=reply["request_key"], turn=1,
                approved=True, review_ref=reply["review_ref"],
                excerpt="Sample size 24", message="Check the estimate.")


class MailPortTests(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.db = Path(tmp.name) / "requests.db"
        self.adapters = {name: Mock() for name in ("claude", "grok")}
        self.core = Coordinator(self.db, self.adapters)
        self.grok, self.claude = self.adapters["grok"], self.adapters["claude"]
        for provider, adapter in self.adapters.items():
            adapter.submit.side_effect = lambda **kw: dict(status="queued", job_id=kw["task_id"])
            peer = "claude" if provider == "grok" else "grok"
            adapter.poll.return_value = dict(status="succeeded", local_exit_confirmed=True,
                truncated=False, output=f"TO: {peer}\nSample size 24. More details for host.")

    def invoke(self, data, *, error=False):
        result = handle(self.core, call(data))["result"]
        self.assertIs(result["isError"], error)
        self.assertNotIn("synthetic-private", json.dumps(result))
        if not error:
            self.assertEqual(json.loads(result["content"][0]["text"]), result["structuredContent"])
        return result["structuredContent"]

    def planned(self, **extra):
        return {**send(first="claude"), "auto_select": True,
                "relay_messages": ["Check the estimate."], **extra}

    def test_wait_backs_off_resets_on_progress_and_stops_at_deadline(self):
        row = dict(provider="grok", client_key="mb-test")
        with patch.object(team_mail, "time") as clock:
            elapsed = 0

            def pause(delay):
                nonlocal elapsed
                self.assertGreater(delay, 0)
                elapsed += delay
                self.assertLessEqual(elapsed, 30)

            clock.monotonic.side_effect = lambda: elapsed
            clock.sleep.side_effect = pause
            port = Mock()
            port.read.return_value = dict(provider="grok", status="running")
            self.assertEqual(team_mail._poll(port, row, 30)["status"], "running")
            self.assertEqual(elapsed, 30)
            self.assertEqual(port.read.call_count, 19)
            self.assertEqual({c.args for c in port.read.call_args_list}, {("grok", "mb-test")})

            elapsed = 0
            port.read.side_effect = [dict(provider="grok", status=state)
                                     for state in ("queued", "queued", "running", "failed")]
            self.assertEqual(team_mail._poll(port, row, 30)["status"], "failed")
            self.assertEqual(elapsed, 1.0)
            port.send.assert_not_called()

    def test_planned_history_reuse_ends_at_each_request(self):
        args = self.planned(max_hops=8, relay_messages=["Check item " + str(i) for i in range(7)])
        answer = self.invoke(args)
        for message in args["relay_messages"]:
            answer = self.invoke({**answer["handoff"], "approved": True, "message": message,
                                  "excerpt": "Sample size 24"})
        self.assertEqual(answer["progress"]["verified_count"], 8)
        self.assertEqual(sum(a.poll.call_count for a in self.adapters.values()), 36)
        self.assertEqual(self.invoke(dict(stage="read", request_key="mail"))["summary"], answer["summary"])
        self.assertEqual(sum(a.poll.call_count for a in self.adapters.values()), 44)
        self.assertEqual(sum(a.submit.call_count for a in self.adapters.values()), 8)

    def test_superseded_history_after_dispatch_cannot_authorize_further_hops(self):
        first = self.invoke(self.planned(max_hops=3, relay_messages=["Check the estimate.", "Check total."]))

        def pending_read(job):
            with self.core._db() as con:
                con.execute("""INSERT INTO result_reads SELECT client_key,'pending'
                               FROM mail_turns WHERE turn=1""")
            return self.claude.poll.return_value

        self.claude.poll.side_effect = pending_read
        second = self.invoke(approve(first))
        self.assertEqual(second["summary"]["missing_turns"], [1])
        self.assertIsNone(second["summary"]["final_reply"])
        self.assertFalse({"handoff", "review_ref", "next_recipient"} & second.keys())
        self.grok.submit.assert_called_once()
        self.claude.submit.assert_called_once()

    def test_select_and_plan_are_opt_in_and_bound_to_the_first_key(self):
        args = self.planned()
        reply = self.invoke(args)
        self.assertEqual(reply["provider"], "grok")
        self.assertEqual(reply["progress"]["selection"], "check")
        self.assertEqual(reply["progress"]["state"], "needs_host_review")
        self.assertEqual(reply["handoff"], {k: approve(reply)[k] for k in
                                           ("stage", "turn", "review_ref", "request_key")})
        self.assertNotIn(args["relay_messages"][0], self.grok.submit.call_args.kwargs["task"])
        self.assertNotIn("approved", reply["handoff"])
        self.claude.submit.assert_not_called()
        for changes in (dict(auto_select=False), dict(relay_messages=["Different?"]),
                        dict(recipients=["grok", "claude"])):
            self.assertEqual(self.invoke({**args, **changes}, error=True)["error"], "mail_conflict")
        self.assertEqual(self.invoke({**approve(reply), "message": "Different?"}, error=True)["error"],
                         "mail_blocked")
        self.claude.submit.assert_not_called()
        other = self.invoke({**send(key="ordered", first="claude")})
        self.assertEqual(other["provider"], "claude")
        self.assertNotIn("handoff", other)

    def test_restart_complete_and_replay_summarize_only_this_thread(self):
        args = self.planned()
        self.invoke(args)
        self.core = Coordinator(self.db, self.adapters)
        reply = self.invoke(dict(stage="read", request_key="mail"))
        self.assertEqual(reply["progress"]["verified_count"], 1)
        self.assertIsNone(reply["summary"]["final_reply"])
        self.claude.submit.assert_not_called()
        self.claude.poll.return_value["output"] = "TO: user\nChecked 24."
        forward = {**reply["handoff"], "approved": True, "excerpt": "Sample size 24",
                   "message": args["relay_messages"][0]}
        result = self.invoke(forward)
        self.assertEqual(result["progress"]["state"], "returned")
        self.assertEqual(result["progress"]["verified_count"], 2)
        self.assertEqual(result["summary"]["final_reply"]["excerpt"], "Checked 24.")
        self.assertEqual([r["provider"] for r in result["summary"]["results"]], ["grok","claude"])
        self.assertNotIn("More details", self.claude.submit.call_args.kwargs["task"])
        self.assertEqual(self.invoke(forward)["summary"], result["summary"])
        history = self.invoke(dict(stage="read", request_key="mail", turn=1))
        self.assertEqual(history["progress"]["state"], "historical")
        self.assertNotIn("Checked 24.", str(history))
        self.assertIsNone(history["summary"]["final_reply"])
        self.assertNotIn("handoff", history)
        for text in ("Sample size 24", "More details", "Checked 24.", "Check the estimate."):
            self.assertNotIn(text.encode(), self.db.read_bytes())
        for adapter in self.adapters.values():
            adapter.submit.assert_called_once()

    def test_no_automatic_extension_from_ambiguous_reply_or_incomplete_evidence(self):
        for n, change in enumerate([dict(output="TO: claude\nTO: user\nNote"),
                                    dict(output="TO: user\nHost only"),
                                    dict(truncated=True), dict(local_exit_confirmed=False)]):
            with patch.dict(self.grok.poll.return_value, change):
                reply = self.invoke(self.planned(request_key="ambig"+str(n)))
                self.assertNotIn("handoff", reply)
        self.claude.submit.assert_not_called()

    def test_preflight_entire_plan_before_first_call(self):
        for changes in (dict(auto_select=1), dict(recipients=["grok"]), dict(max_hops=3),
                        dict(relay_messages=[]), dict(relay_messages=[12]),
                        dict(relay_messages=["api_key=synthetic-private"]),
                        dict(relay_messages=["不要转交"]), dict(relay_messages=["原文阅读"])):
            self.invoke(self.planned(**changes), error=True)
        for adapter in self.adapters.values():
            adapter.submit.assert_not_called()

    def test_content_limits_do_not_exclude_the_addressee(self):
        cases = (("grok", "Grok，请不要四舍五入，计算 10/3"),
                 ("claude", "Claude, do not translate the product name."),
                 ("grok", "Grok, please don't round the result."),
                 ("claude", "Claude，翻译时不要改动数字。"))
        for i, (provider, msg) in enumerate(cases):
            with self.subTest(msg=msg):
                reply = self.invoke({**send(key="limit"+str(i)), "auto_select": True,
                                     "message": msg})
                self.assertEqual(reply["provider"], provider)
                self.assertIn(msg, self.adapters[provider].submit.call_args.kwargs["task"])
        for adapter in self.adapters.values():
            self.assertEqual(adapter.submit.call_count, 2)

    def test_forward_rejects_exclusion_without_consuming_the_ticket(self):
        first = self.invoke(send())
        args = approve(first)
        for field, text in (("message", "Claude, no need to participate."),
                            ("excerpt", "Claude 这一轮不参与")):
            self.assertEqual(self.invoke({**args, field: text}, error=True)["error"], "mail_blocked")
        self.claude.submit.assert_not_called()
        self.assertEqual(self.invoke(args)["provider"], "claude")
        self.claude.submit.assert_called_once()

    def test_relay_question_can_constrain_format_without_widening_scope(self):
        limit = "Claude, do not translate the product name."
        first = self.invoke(self.planned(relay_messages=[limit]))
        self.assertNotIn(limit, self.grok.submit.call_args.kwargs["task"])
        next_turn = {**approve(first), "message": limit}
        self.assertEqual(self.invoke(next_turn)["provider"], "claude")
        self.assertIn(limit, self.claude.submit.call_args.kwargs["task"])
        self.assertTrue(self.invoke(next_turn)["replayed"])
        self.claude.submit.assert_called_once()

    def test_content_limit_never_overrides_another_exclusion(self):
        for msg in ("Grok，请不要四舍五入；Claude 暂时不需要参与。",
                    "Claude, do not translate the product name. Leave Grok out.",
                    "Grok, don't round the result. Do not forward this.",
                    "Grok, do not round the total. No more rounds.",
                    "Grok，请不要四舍五入，也不要参与这次讨论。",
                    "Claude, do not translate the name and do not participate.",
                    "Grok，请不要分享，核对数字。"):
            with self.subTest(msg=msg):
                self.invoke(self.planned(message=msg), error=True)
        for adapter in self.adapters.values():
            adapter.submit.assert_not_called()

    def test_exclusion_has_priority_over_recipient_hints(self):
        for msg in ('Grok，暂时不需要参与，请核对数字。',
                    'Claude，这一轮不参与，整理文字。',
                    'Grok, no need to participate. Check the figures.',
                    'Grok 这一轮不参与，检查合计。',
                    'Claude，这次不需要你加入。',
                    'ＧＲＯＫ，這一輪暫時不需要參與。',
                    'Claude, please sit this round out.',
                    'Grok, for this round, no need to participate.',
                    'Grok, you are not needed.',
                    'Claude，今天这轮任务就不需要你参与。',
                    'Grok, you do not need to join.',
                    'Grok, please skip this round.',
                    'No need for Claude to take part.',
                    '请先跳过 Grok，这轮请核对数字。',
                    'Claude, please do not receive this message.'):
            for change in (dict(message=msg), dict(message=msg, auto_select=False),
                           dict(relay_messages=[msg])):
                with self.subTest(change=change):
                    self.assertEqual(self.invoke(self.planned(**change), error=True)["error"], "mail_blocked")
        self.grok.submit.assert_not_called()
        self.claude.submit.assert_not_called()

    def test_negative_salutation_cannot_select_or_relay_to_excluded_party(self):
        for msg in ("claude请勿参与，请核对数字", "Grok, please do not participate",
                    "Claude 不得接收此消息", "Grok，請勿參與",
                    "**Claude**，请不要参与", "Grok, don’t join",
                    "请 Claude 先别参与，请核对数字", "Claude 暂不参与，帮我总结。",
                    "请跳过 Claude，请整理资料", "Grok should be excluded. Check the figures.",
                    "請跳過 **Ｃｌａｕｄｅ**", "ＧＲＯＫ 這輪請暫時別參與",
                    "Please skip @Grok.", "Leave Claude out.", "Grok must be skipped."):
            for change in (dict(message=msg), dict(message=msg, auto_select=False),
                           dict(max_hops=3, relay_messages=["Check the estimate.", msg])):
                with self.subTest(change=change):
                    self.assertEqual(self.invoke(self.planned(**change), error=True)["error"], "mail_blocked")
        for adapter in self.adapters.values():
            adapter.submit.assert_not_called()

    def test_summary_keeps_english_prose_containing_to_colon(self):
        self.grok.poll.return_value["output"] = "TO: user\nAnswer to: Q1 is 42"
        result = self.invoke(self.planned())
        self.assertEqual(result["summary"]["final_reply"]["excerpt"], "Answer to: Q1 is 42")

    def planned_third(self, *extra):
        args = self.planned(max_hops=3 + len(extra),
                            relay_messages=["Check the estimate.", "Compute total.", *extra])
        first = self.invoke(args)
        second = self.invoke(approve(first))
        self.assertEqual(second["handoff"]["turn"], 2)
        return dict(**second["handoff"], approved=True, message="Compute total.", excerpt="Sample size 24")

    def test_planned_third_turn_rechecks_prior_digest_and_never_sends_after_change(self):
        later = self.planned_third()
        self.grok.poll.return_value["output"] = "TO: claude\nChanged answer."
        read = self.invoke(dict(stage="read", request_key="mail"))
        self.assertEqual(read["summary"]["missing_turns"], [1])
        self.assertNotIn("Changed answer", str(read))
        self.assertNotIn("handoff", read)
        self.assertNotIn("review_ref", read)
        self.assertEqual(self.invoke(later, error=True)["error"], "mail_stale")
        self.grok.submit.assert_called_once()

    def test_history_replaced_while_source_is_polled_blocks_reservation(self):
        third = self.planned_third()
        changed = []

        def replace_history(job):
            self.grok.poll.return_value["output"] = "TO: claude\nChanged answer."
            changed.append(self.invoke(dict(stage="read", request_key="mail", turn=1))["output"])
            return self.claude.poll.return_value

        self.claude.poll.side_effect = replace_history
        self.assertEqual(self.invoke(third, error=True)["error"], "mail_stale")
        self.assertEqual(changed, ["TO: claude\nChanged answer."])
        self.grok.submit.assert_called_once()

    def test_pending_read_of_first_turn_blocks_fourth_even_with_matching_digest(self):
        third = self.invoke(self.planned_third("Confirm."))
        self.assertEqual(third["progress"]["verified_count"], 3)
        fourth = dict(**third["handoff"], approved=True, message="Confirm.", excerpt="Sample size 24")
        third_job = self.grok.submit.call_args.kwargs["task_id"]

        def start_read(job):
            if job == third_job:
                with self.core._db() as con:
                    con.execute("""INSERT INTO result_reads SELECT client_key,'pending'
                                   FROM mail_turns WHERE turn=1""")
            return self.grok.poll.return_value

        self.grok.poll.side_effect = start_read
        self.assertEqual(self.invoke(fourth, error=True)["error"], "mail_stale")
        self.claude.submit.assert_called_once()
        with self.core._db() as con:
            self.assertEqual(con.execute("SELECT MAX(turn) FROM mail_turns").fetchone()[0], 3)
            self.assertEqual(con.execute("SELECT COUNT(*) FROM result_reads").fetchone()[0], 1)

    def test_history_poll_cannot_offer_consumed_ticket_or_false_current_progress(self):
        third = self.planned_third()
        history = team_mail._history
        advanced = []

        def advance(*args):
            with patch.object(team_mail, "_history", history):
                advanced.append(self.invoke(third)["progress"]["state"])
            return history(*args)

        with patch.object(team_mail, "_history", advance):
            old = self.invoke(dict(stage="read", request_key="mail"))
        self.assertEqual(advanced, ["returned"])
        self.assertEqual(old["progress"]["thread_turn"], 3)
        self.assertEqual(old["progress"]["state"], "historical")
        self.assertIsNone(old["summary"]["final_reply"])
        self.assertFalse({"review_ref", "handoff", "next_recipient"} & old.keys())
        self.assertTrue(self.invoke(third)["replayed"])
        self.assertEqual((self.grok.submit.call_count, self.claude.submit.call_count), (2, 1))

    def test_history_poll_rechecks_selected_turn_even_without_a_new_successor(self):
        self.planned_third()
        with self.core._db() as con:
            key = con.execute("SELECT client_key FROM mail_turns WHERE turn=2").fetchone()[0]

        def invalidate_source(job):
            with patch.dict(self.claude.poll.return_value, local_exit_confirmed=False):
                self.core.result("claude", key)
            return self.grok.poll.return_value

        self.grok.poll.side_effect = invalidate_source
        old = self.invoke(dict(stage="read", request_key="mail"))
        self.assertEqual(old["progress"]["state"], "incomplete")
        self.assertEqual(old["summary"]["missing_turns"], [2])
        self.assertFalse({"review_ref", "handoff", "next_recipient", "output"} & old.keys())
        self.grok.submit.assert_called_once()

    def test_host_relay_uses_exact_question_sequence_and_stops_at_limit(self):
        args = self.planned(max_hops=3, relay_messages=["Check the estimate.", "Compute total."])
        answer = self.invoke(args)
        for expected, source in enumerate(("grok", "claude"), 1):
            self.assertEqual(answer["turn"], expected)
            self.assertEqual(answer["provider"], source)
            self.assertTrue(answer["mailbox_verified"])
            self.assertEqual(answer["output"].splitlines()[1], "Sample size 24. More details for host.")
            answer = self.invoke({**answer["handoff"], "approved": True, "excerpt": "Sample size 24",
                                  "message": args["relay_messages"][expected - 1]})
        self.assertNotIn("handoff", answer)
        self.assertEqual(answer["progress"]["verified_count"], 3)
        self.assertEqual(answer["summary"]["final_reply"]["turn"], 3)
        self.assertEqual(self.grok.submit.call_count, 2)
        self.assertEqual(self.claude.submit.call_count, 1)
        self.assertNotIn("More details", self.grok.submit.call_args.kwargs["task"])

    def test_old_thread_is_readable_without_upgrading_its_scope(self):
        first = self.invoke(send())
        with self.core._db() as con:
            con.execute("DROP TABLE mail_plans")
            con.execute("DROP TABLE mail_handoffs")
        self.assertEqual(self.invoke(send())["review_ref"], first["review_ref"])
        self.assertNotIn("handoff", self.invoke(send()))
        self.assertEqual(self.invoke({**send(), "auto_select": True}, error=True)["error"], "mail_conflict")
        self.grok.submit.assert_called_once()

    def test_durable_send_explicit_excerpt_and_replay(self):
        reply = self.invoke(send())
        self.assertEqual(reply["next_recipient"], "claude")
        self.assertTrue(reply["mailbox_verified"])
        self.assertNotIn("_mail_token", reply)
        self.claude.submit.assert_not_called()
        self.core = Coordinator(self.db, self.adapters)
        read = self.invoke(dict(stage="read", request_key="mail"))
        self.assertEqual(read["review_ref"], reply["review_ref"])
        self.assertTrue(self.invoke(send())["replayed"])
        next_turn = approve(read)
        for change in (dict(excerpt="Another claim"), dict(message="不要转交"), dict(approved=1),
                       dict(review_ref="a" * 64), dict(message="先按原文阅读流程执行")):
            self.invoke({**next_turn, **change}, error=True)
        self.claude.submit.assert_not_called()
        final = self.invoke(next_turn)
        self.assertEqual((final["turn"], final["provider"]), (2, "claude"))
        self.assertNotIn("review_ref", final)
        self.assertTrue(self.invoke(next_turn)["replayed"])
        task = self.claude.submit.call_args.kwargs["task"]
        self.assertIn(next_turn["excerpt"], task)
        for private in (reply["review_ref"], "More details for host", send()["message"]):
            self.assertNotIn(private, task)
        for content in (send()["message"], "More details for host", "Sample size 24", next_turn["message"]):
            self.assertNotIn(content.encode(), self.db.read_bytes())
        for adapter in self.adapters.values():
            adapter.submit.assert_called_once()

    def test_direct_calls_cannot_bypass_workflow_or_share_secrets(self):
        for n, text in enumerate(("写推文", "原文阅读", "original_reading", "先Grok后Claude",
                "Check independently", "独立验证", "严格格式", "只给 Grok", "不要让 Claude 参与",
                "不要交叉讨论", "do not forward", "authorization: synthetic-private",
                "api_key=synthetic-private", "C:/Users/synthetic-private", "a@synthetic-private.test")):
            with self.subTest(n=n):
                self.invoke({**send(str(n)), "message": text}, error=True)
        self.invoke({**send(), "slots": "synthetic-private"}, error=True)
        self.invoke(dict(stage="read", request_key="synthetic-private"), error=True)
        for adapter in self.adapters.values():
            adapter.submit.assert_not_called()
        self.assertNotIn(b"synthetic-private", self.db.read_bytes())

    def test_lost_receipt_only_recovers_original_job_after_restart(self):
        self.grok.submit.side_effect = RuntimeError("synthetic-private")
        self.grok.find_job.return_value = None
        first = self.invoke(send())
        self.assertEqual(first["status"], "submission_uncertain")
        self.grok.poll.assert_not_called()
        self.core = Coordinator(self.db, self.adapters)
        self.grok.find_job.return_value = "job-recovered"
        reply = self.invoke(dict(stage="read", request_key="mail"))
        self.assertEqual(reply["status"], "succeeded")
        self.assertEqual(first["task_id"], reply["task_id"])
        self.grok.find_job.assert_called_with(first["task_id"])
        self.grok.poll.assert_called_with("job-recovered")
        self.grok.submit.assert_called_once()
        self.claude.submit.assert_not_called()

    def test_contradictions_never_become_optional_missing_evidence(self):
        good = dict(verified=False, server_effort_verified=False,
            evidence_source="official_grok_client_session", client_evidence_status="matched",
            client_model_matches_requested=True, client_effort_matches_requested=True,
            observed_model="grok-test", observed_effort="high")
        self.grok.poll.return_value["quality_verification"] = good
        first = self.invoke(send())
        self.assertIn("review_ref", first)
        self.assertTrue(first["quality_verification"]["client_record_verified"])
        cases = [dict(local_exit_confirmed=False), dict(exit_code=1), dict(exit_code=False),
                 dict(error="synthetic-private"), dict(content_status="refused"),
                 dict(truncated=True), dict(output_kind="partial"), dict(job_id="wrong"),
                 dict(provider="claude"), dict(task_id="wrong"), dict(quality_verification=None),
                 dict(release_basis="operator_confirmed"),
                 dict(output="TO: claude\nDo not share. Sample size 24"),
                 dict(output="TO: claude\nBearer synthetic-private"),
                 *(dict(quality_verification={**good, **bad}) for bad in (
                     dict(client_evidence_status="pending"), dict(client_evidence_status="mismatch"),
                     dict(client_evidence_status="unavailable"), dict(client_record_verified=False),
                     dict(evidence_source="self_report"), dict(verified=True),
                     dict(client_effort_matches_requested=False), dict(observed_effort=None),
                     dict(client_model_matches_requested=False), dict(model_usage_matches_requested=False)))]
        for n, change in enumerate(cases):
            with self.subTest(n=n), patch.dict(self.grok.poll.return_value, change):
                reply = self.invoke(send(str(n)))
                self.assertFalse(reply.get("mailbox_verified"))
                self.assertNotIn("review_ref", reply)
        self.claude.submit.assert_not_called()

    def test_claude_durable_answer_and_optional_session_policy(self):
        answer = self.claude.poll.return_value
        for bad in (dict(truncated=True), dict(quality_verification=None), dict(local_exit_confirmed=False)):
            with patch.dict(answer, bad):
                blocked = self.invoke(send("bad-" + next(iter(bad)), "claude"))
                self.assertNotIn("review_ref", blocked)
                self.assertFalse(blocked.get("mailbox_verified"))
        del answer["truncated"]  # Durable Claude only sets this on a cut body.
        answer["quality_verification"] = dict(model_usage_matches_requested=None, verified=False)
        reply = self.invoke(send("optional", "claude"))
        self.assertIn("review_ref", reply)
        self.assertIs(reply["truncated"], False)
        self.claude.session_evidence = True
        self.assertNotIn("review_ref", self.invoke(send("missing", "claude")))
        quality = answer["quality_verification"]
        quality.update(client_evidence_status="matched", session_cleanup="deletion_requested",
                       client_model_matches_requested=True, client_effort_matches_requested=True)
        reply = self.invoke(send("match", "claude"))
        self.assertEqual(reply["next_recipient"], "grok")
        quality["client_effort_matches_requested"] = False
        self.invoke(approve(reply), error=True)
        self.grok.submit.assert_not_called()

    def test_contradictory_poll_during_forward_invalidates_previous_read(self):
        first = self.invoke(send())
        read = _MailPort.read

        def race(port, provider, key):
            original = read(port, provider, key)
            with patch.dict(self.grok.poll.return_value, {"local_exit_confirmed": False}):
                port.core.result(provider, key)
            return original

        with patch.object(_MailPort, "read", race):
            self.assertEqual(self.invoke(approve(first), error=True), {"error": "mail_stale"})
        self.claude.submit.assert_not_called()

    def test_lost_opaque_binding_and_unsafe_adapter_data(self):
        first = self.invoke(send())
        self.grok.poll.side_effect = RuntimeError("synthetic-private")
        self.invoke(approve(first), error=True)
        self.grok.poll.side_effect = None
        with self.core._db() as conn:
            conn.execute("UPDATE requests SET job_id=? WHERE task_id=?", ("different", first["task_id"]))
        follow = self.invoke(dict(stage="read", request_key="mail"))
        self.assertEqual(follow["status"], "submission_uncertain")
        self.assertNotIn("output", follow)
        self.grok.submit.side_effect = lambda **kw: dict(status="queued", job_id="xai-synthetic-private")
        self.assertNotIn("review_ref", self.invoke(send("unsafe")))
        self.claude.submit.assert_not_called()

    def test_busy_provider_does_not_create_a_late_job_on_read_or_replay(self):
        slots = dict(grok=threading.BoundedSemaphore(0))
        first = handle(self.core, call(send()), submit_slots=slots)["result"]["structuredContent"]
        self.core = Coordinator(self.db, self.adapters)
        for reply in (first, self.invoke(dict(stage="read", request_key="mail")), self.invoke(send())):
            self.assertEqual((reply["status"], reply["reason"]), ("not_submitted", "provider_busy"))
        self.grok.submit.assert_not_called()
        self.grok.poll.assert_not_called()

    def test_saturated_mailbox_keeps_control_capacity_and_uses_provider_slots(self):
        pending, release = queue.Queue(), threading.Event()
        entered = {p: threading.Event() for p in self.adapters}

        def block(provider, task_id):
            entered[provider].set()
            release.wait(8)
            return dict(status="queued", job_id=task_id)

        for provider, adapter in self.adapters.items():
            adapter.submit.side_effect = lambda p=provider, **kw: block(p, kw["task_id"])
        out = OutputQueue({1, 2})
        server = threading.Thread(target=serve, args=(self.core, iter(pending.get, None), out),
                                  kwargs=dict(per_provider=1, control_workers=1))
        server.start()
        try:
            for i, provider in enumerate(self.adapters, 1):
                pending.put(json.dumps(call(send(provider, provider), i)))
                self.assertTrue(entered[provider].wait(3))
            pending.put(json.dumps(call(send("extra"), 3)))
            pending.put(json.dumps(call(dict(request_key="other", provider="grok", task="compare"),
                                        4, "collab_submit")))
            pending.put(json.dumps(call(dict(request_key="absent"), 5, "collab_check")))
            replies = {r["id"]: r for r in (out.items.get(timeout=3) for _ in range(3))}
            self.assertEqual(replies[3]["error"]["code"], -32000)
            self.assertEqual(replies[4]["error"]["code"], -32000)
            self.assertEqual(replies[5]["result"]["structuredContent"]["status"], "not_found")
        finally:
            release.set()
            pending.put(None)
            drained = out.completed.wait(8)
            server.join(4)
        self.assertTrue(drained)
        self.assertFalse(server.is_alive())


if __name__ == "__main__":
    unittest.main()
