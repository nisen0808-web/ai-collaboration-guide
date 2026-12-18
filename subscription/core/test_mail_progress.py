"""Pure mailbox views need no database, provider or active polling."""
import unittest

from mail_progress import progress, verified


def row(turn, **changes):
    return {**dict(thread="private-key", turn=turn, max_hops=3, busy=0,
                   provider="grok" if turn % 2 else "claude",
                   peer="claude" if turn % 2 else "grok", review=None, proof="private-proof"),
            **changes}


def reply(turn=1, **changes):
    return {**dict(request_key="private-key", turn=turn, provider=row(turn)["provider"],
                   status="succeeded", task_id="private-task", job_id="private-job",
                   mailbox_verified=True, local_exit_confirmed=True, truncated=False,
                   output="TO: user\nTotal 13", quality_verification={"detail": "private-detail"}),
            **changes}


class ProgressTests(unittest.TestCase):
    def test_attributed_terminal_answer_does_not_imply_agreement_or_acceptance(self):
        items = {2: reply(2, status="awaiting_review", output="Actually 14"),
                 1: reply(status="accepted")}
        view = progress([row(1), row(2)], items, latest_turn=2)
        self.assertEqual(view["progress"], dict(
            latest_turn=2, max_hops=3, verified_count=2, state="returned",
            turns=[dict(turn=1, provider="grok", state="returned"),
                   dict(turn=2, provider="claude", state="returned")]))
        results = [dict(turn=1, provider="grok", excerpt="Total 13", truncated=False),
                   dict(turn=2, provider="claude", excerpt="Actually 14", truncated=False)]
        self.assertEqual(view["summary"], dict(results=results, final_reply=results[1], missing_turns=[]))
        self.assertEqual(view, progress([row(1), row(2)], items, latest_turn=2))
        self.assertNotIn("private", str(view))

    def test_only_a_live_forwarding_offer_needs_review_and_is_never_final(self):
        source = row(1, review="private-review")
        item = reply(next_recipient="claude", review_ref=source["review"], output="TO: claude\nCheck 13")
        view = progress([source], {1: item}, latest_turn=1)
        self.assertEqual(view["progress"]["state"], "needs_host_review")
        self.assertEqual(view["summary"]["results"][0]["excerpt"], "Check 13")
        self.assertIsNone(view["summary"]["final_reply"])
        self.assertNotIn("private", str(view))
        for changed in (dict(review_ref="expired"), dict(next_recipient=None), dict(next_recipient="grok")):
            view = progress([source], {1: {**item, **changed}}, latest_turn=1)
            self.assertEqual(view["progress"]["state"], "incomplete")
            self.assertEqual(view["summary"]["results"], [])

    def test_unobserved_or_waiting_turns_never_promote_an_earlier_answer(self):
        for status, expected in (("running", "waiting"), ("queued", "waiting"), ("failed", "stopped"),
                                 ("timed_out", "stopped"), ("submission_uncertain", "incomplete"),
                                 ("not_submitted", "stopped"), (None, "incomplete")):
            item = reply(2, status=status, output="private-pending") if status else None
            view = progress([row(1), row(2)], {1: reply(), 2: item}, latest_turn=2)
            self.assertEqual(view["progress"]["state"], expected)
            self.assertEqual(view["progress"]["verified_count"], 1)
            self.assertEqual(view["summary"]["missing_turns"], [2])
            self.assertIsNone(view["summary"]["final_reply"])
            self.assertNotIn("private", str(view))
        self.assertEqual(progress([row(1, busy=1)], {}, latest_turn=1)["progress"]["state"], "stopped")

    def test_missing_history_is_visible_even_when_latest_is_verified(self):
        view = progress([row(1), row(2), row(3)], {2: reply(2, mailbox_verified=False), 3: reply(3)},
                        latest_turn=3)
        self.assertEqual(view["summary"]["missing_turns"], [1, 2])
        self.assertEqual(view["summary"]["final_reply"]["turn"], 3)
        self.assertEqual(view["progress"]["verified_count"], 1)

    def test_missing_evidence_and_stale_observations_withhold_the_body(self):
        for change in (dict(request_key="another"), dict(provider="claude"), dict(turn=2),
                       dict(turn=True), dict(job_id=None), dict(task_id=""), dict(mailbox_verified=1),
                       dict(local_exit_confirmed=False), dict(truncated=None), dict(error="failure")):
            with self.subTest(change=change):
                item = {**reply(), **change}
                view = progress([row(1)], {1: item}, latest_turn=1)
                self.assertEqual(view["progress"]["state"], "incomplete")
                self.assertEqual(view["summary"], dict(results=[], final_reply=None, missing_turns=[1]))
        for field in ("task_id", "job_id", "output", "local_exit_confirmed", "truncated",
                      "mailbox_verified", "status"):
            item = reply()
            del item[field]
            self.assertFalse(verified(item))

    def test_control_lines_are_never_answers_and_excerpts_are_bounded(self):
        control = "TO: user\r\n> **TO**： none\n\u200bTO: grok\n"
        view = progress([row(1)], {1: reply(output=control)}, latest_turn=1)
        self.assertEqual(view["progress"]["state"], "incomplete")
        self.assertEqual(view["summary"]["results"], [])
        item = reply(output=control + "甲" * 320 + "tail")
        view = progress([row(1)], {1: item}, latest_turn=1)
        final = view["summary"]["final_reply"]
        self.assertEqual(final["excerpt"], "甲" * 320)
        self.assertTrue(final["truncated"])


if __name__ == "__main__":
    unittest.main()
