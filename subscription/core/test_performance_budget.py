"""Deterministic v0.8.6 ceilings. No network, tokenizer, or timing thresholds."""
from contextlib import contextmanager
from time import perf_counter_ns
import unittest

import discussion
import test_discussion_ledger
import test_mailport
import test_pairs


# UTF-8 bytes of the delivered template, not tokens or the stored receipt.
TEMPLATE_LIMITS = dict(opening=397, claude=424, grok=427, chain_open=281, chain_next=177)
READ_LIMITS = {2: 3, 4: 10, 8: 36}


@contextmanager
def fixture(kind):
    case = kind()
    try:
        case.setUp()
        yield case
    finally:
        case.doCleanups()


def template_sizes():
    prompts = {
        "opening": discussion.opening("Any?"),
        **discussion.exchange("Any?", "host", "left", "right", ["a"], ["b"]),
        "chain_open": discussion.chain_opening("Any?"),
        "chain_next": discussion.chain_task("Verify", "left", ["a"]),
    }
    return {k: len(discussion.compact_prompt(v).encode("utf-8")) for k, v in prompts.items()}


def discussion_submits(*, agree, force=False):
    """Check both providers and wait for the real ledger's mock dispatchers."""
    with fixture(test_discussion_ledger.DiscussionLedgerTests) as case:
        point = "Choose a queue for bursts."
        fact = "Peak input exceeds capacity."
        points = dict(claude=point, grok=point if agree else "Provision more parallel workers.")
        for name, adapter in case.adapters.items():
            adapter.poll.return_value["output"] = f"POINT: {points[name]}\nEVIDENCE: {fact}"
        case.send()
        args = dict(stage="exchange", approved=True, codex_view=point,
                    claude_point=points["claude"], grok_point=points["grok"],
                    claude_evidence=[fact], grok_evidence=[fact],
                    **{name + "_ref": r["review_ref"] for name, r in case.results().items()})
        if force:
            args["require_exchange"] = True
        stopped = agree and not force
        for _ in range(2):  # A repeat must not cause another submission.
            reply = case.send(**args)
            case.wait_receipts()
            case.assertEqual(reply["stage"], "stopped" if stopped else "exchange")
        counts = [a.submit.call_count for a in case.adapters.values()]
        case.assertEqual(counts, [1, 1] if stopped else [2, 2])
        return sum(counts)


def mail_sample(hops):
    """One fresh ledger per sample. Time the calls only, excluding fixture setup."""
    with fixture(test_mailport.MailPortTests) as case:
        questions = [f"Check item {i}." for i in range(1, hops)]
        args = case.planned(max_hops=hops, relay_messages=questions)
        start = perf_counter_ns()
        reply = case.invoke(args)
        first = reply["provider"]
        for question in questions:
            reply = case.invoke({**reply["handoff"], "approved": True, "message": question,
                                 "excerpt": "Sample size 24"})
        elapsed_ms = (perf_counter_ns() - start) / 1e6
        case.assertEqual(first, "grok")
        case.assertEqual(reply["progress"]["verified_count"], hops)
        case.assertEqual(reply["progress"]["state"], "returned")
        case.assertEqual(reply["summary"]["missing_turns"], [])
        case.assertEqual(reply["summary"]["final_reply"]["turn"], hops)
        sent = sum(a.submit.call_count for a in case.adapters.values())
        reads = sum(a.poll.call_count for a in case.adapters.values())
        case.assertEqual(sent, hops)
        case.assertLessEqual(reads, READ_LIMITS[hops])
        return dict(ms=elapsed_ms, reads=reads, sent=sent)


class PerformanceBudget(unittest.TestCase):
    def test_five_template_byte_ceilings(self):
        sizes = template_sizes()
        self.assertEqual(sizes.keys(), TEMPLATE_LIMITS.keys())
        for name, limit in TEMPLATE_LIMITS.items():
            with self.subTest(template=name):
                self.assertGreater(sizes[name], 0)
                self.assertLessEqual(sizes[name], limit)

    def test_pair_replay_has_no_extra_submissions(self):
        with fixture(test_pairs.PairTests) as case:
            case.send(wait_for_receipts=True)
            self.assertTrue(case.send(wait_for_receipts=True)["replayed"])
            for adapter in case.adapters.values():
                adapter.submit.assert_called_once()

    def test_discussion_submission_budget(self):
        self.assertEqual(discussion_submits(agree=True), 2)
        self.assertEqual(discussion_submits(agree=False), 4)
        self.assertEqual(discussion_submits(agree=True, force=True), 4)

    def test_mail_read_and_submission_budget(self):
        for hops in READ_LIMITS:
            with self.subTest(hops=hops):
                mail_sample(hops)
