"""Offline mailbox transaction and stale-ticket boundaries."""
import sqlite3
import unittest
from unittest.mock import patch

import team_mail
import test_mailport as fixture


class MailTransactions(unittest.TestCase):
    setUp = fixture.MailPortTests.setUp
    invoke = fixture.MailPortTests.invoke
    planned = fixture.MailPortTests.planned

    def test_one_report_transaction_after_each_new_reply(self):
        with patch.object(team_mail, "_tx", wraps=team_mail._tx) as transactions:
            args = self.planned(max_hops=4, relay_messages=["Check item " + str(i) for i in range(3)])
            reply = self.invoke(args)
            for message in args["relay_messages"]:
                reply = self.invoke({**reply["handoff"], "approved": True,
                                     "message": message, "excerpt": "Sample size 24"})
        # Per hop: preflight, reservation, ticket + report. Never skip a
        # client poll to achieve the reduction in mailbox transactions.
        self.assertEqual(transactions.call_count, 12)
        self.assertEqual(sum(a.poll.call_count for a in self.adapters.values()), 10)
        self.assertEqual(sum(a.submit.call_count for a in self.adapters.values()), 4)
        self.assertEqual(reply["progress"]["verified_count"], 4)
        self.assertEqual(reply["summary"]["final_reply"]["turn"], 4)

    def test_refresh_revokes_ticket_even_if_history_fails(self):
        first = self.invoke(self.planned(max_hops=3, relay_messages=["Check the estimate.", "Total."]))
        second = self.invoke(fixture.approve(first))
        with (patch.dict(self.claude.poll.return_value, local_exit_confirmed=False),
              patch.object(team_mail, "_history", side_effect=sqlite3.OperationalError("unavailable"))):
            failed = self.invoke(dict(stage="read", request_key="mail"))
        self.assertEqual(failed["status"], "submission_uncertain")
        self.assertNotIn("handoff", failed)
        stale = self.invoke({**second["handoff"], "approved": True, "message": "Total.",
                             "excerpt": "Sample size 24"}, error=True)
        self.assertEqual(stale["error"], "mail_stale")
        self.assertEqual(sum(a.submit.call_count for a in self.adapters.values()), 2)

    def test_replay_still_reads_changed_history(self):
        first = self.invoke(self.planned())
        forward = fixture.approve(first)
        self.invoke(forward)
        self.grok.poll.return_value["output"] = "TO: claude\nChanged evidence."
        replay = self.invoke(forward)
        self.assertTrue(replay["replayed"])
        self.assertEqual(replay["summary"]["missing_turns"], [1])
        self.assertIsNone(replay["summary"]["final_reply"])
        self.assertNotIn("Changed evidence.", str(replay))
        self.assertEqual(sum(a.submit.call_count for a in self.adapters.values()), 2)
