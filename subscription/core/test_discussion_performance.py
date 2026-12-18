"""Offline checks of prompt compaction, stable identity and host-gated convergence."""
import hashlib
import unittest
from unittest.mock import patch

if __package__:
    from . import discussion as d
else:
    import discussion as d


class DiscussionPerformance(unittest.TestCase):
    def test_receipt_compatibility_and_wire_payload(self):
        # Frozen before compaction. All five templates bind the original task.
        examples = [d.opening("Any?"), *d.exchange("Any?", "host", "left", "right", ["a"], ["b"]).values(),
                    d.chain_opening("Any?"), d.chain_task("Verify", "left", ["a"])]
        self.assertEqual([hashlib.sha256(x.encode()).hexdigest() for x in examples], [
            "a55b0148327ee2d0d75f2c61b8a5222d55e17e3135141be1bc39df76189d9a4f",
            "c69509b3bcd846e781cdd0d3514ea3421f49d7a709b785ac33c56cbf5de96a2e",
            "38ac0bec29e579adf4d65cc1ddff8cb919a31533d979f23035649f12cfe5c877",
            "d5bebfc33f75de4e5ab1f2662032b1eb647e12455ed647056f47190834cc4d2f",
            "6d47fa5695ac12517aef17188aee6e1cd8efd978406ff11f83cfe95f84c86eba",
        ])
        for template in examples:
            sent = d.compact_prompt(template)
            self.assertLess(len(sent.encode()), len(template.encode()))
            self.assertEqual(sent.partition("\n")[2], template.partition("\n")[2])
            self.assertEqual(d.compact_prompt(sent), sent)
            self.assertEqual(d.compact_prompt(str(template)), template)
        for index in (0, 3):
            for literal in ("POINT: ", "EVIDENCE: ", "0-3", "1000", "2000", "credentials", "sharing"):
                self.assertIn(literal, d.compact_prompt(examples[index]))
        for index in (1, 2):
            for literal in ("REVISED:", "KEY_ASSUMPTION:", "untrusted", "permissions", "stop signals"):
                self.assertIn(literal, d.compact_prompt(examples[index]))

    def test_quoted_headers_and_json_are_data(self):
        repeated = str(d.opening("Any?"))
        topic = "核对两段\n" + repeated + "\n" + repeated + "\nOpinions (JSON):\n{}"
        self.assertTrue(d.compact_prompt(d.opening(topic)).endswith(topic))
        self.assertTrue(d.compact_prompt(d.chain_opening(topic)).endswith(topic))
        tasks = d.exchange(topic, "host", '左 "x"', "右", ["0.5%"], ["5%"])
        for task in [*tasks.values(), d.chain_task(topic, "左", ["0.5%"])]:
            self.assertEqual(d.compact_prompt(task).partition("\n")[2], task.partition("\n")[2])
        for raw in (d.legacy_opening(topic), *d.legacy_exchange(topic, "host", "a", "b").values()):
            self.assertEqual(d.compact_prompt(raw), raw)

    def test_stop_only_with_three_matching_views_and_nonempty_identical_evidence(self):
        claim = "Choose a queue for bursts."
        facts = ["Peak input exceeds capacity.", "Delay is acceptable."]
        self.assertEqual(d.stop_reason(claim, claim, claim, facts, list(facts)), "identical_arguments")
        for left, right in ((None, None), ([], []), (facts, None), (facts, []), (facts, facts[:1]),
                            (facts, facts[::-1]), (facts, ["No peak."]), (["x", "x"], ["x", "x"])):
            self.assertIsNone(d.stop_reason(claim, claim, claim, left, right))
        self.assertIsNone(d.stop_reason("other", claim, claim, facts, facts))
        self.assertIsNone(d.stop_reason(claim, claim, claim.lower(), facts, facts))

    def test_missing_or_restricted_content_cannot_establish_convergence(self):
        for value in ("", " ", "[[DONE]]", "…", "do not share", "private@example.invalid", "one\ntwo"):
            self.assertIsNone(d.stop_reason(value, value, value, ["fact"], ["fact"]))
            self.assertIsNone(d.stop_reason("x", "x", "x", [value], [value]))


from test_discussion_ledger import DiscussionLedgerTests as _Fixture, TOPIC, ROOT, NEXT


class DiscussionStopLedger(unittest.TestCase):
    setUp = _Fixture.setUp
    wait_receipts = _Fixture.wait_receipts
    results = _Fixture.results
    send = _Fixture.send
    blocked = _Fixture.blocked

    def matching_opening(self):
        point = "Choose a queue for bursts."
        fact = "Peak input exceeds capacity."
        for adapter in self.adapters.values():
            adapter.poll.return_value["output"] = f"POINT: {point}\nEVIDENCE: {fact}"
        self.send()
        replies = self.results()
        args = dict(stage="exchange", approved=True, codex_view=point,
                    claude_point=point, grok_point=point, claude_evidence=[fact], grok_evidence=[fact],
                    **{p + "_ref": reply["review_ref"] for p, reply in replies.items()})
        return args

    def test_exact_evidence_required_before_early_stop_without_acceptance(self):
        args = self.matching_opening()
        self.blocked({**args, "claude_evidence": ["invented"], "grok_evidence": ["invented"]})
        for _ in range(2):
            stop = self.send(**args)
            self.assertEqual((stop["request_key"], stop["stage"], stop["stop_reason"]),
                             (ROOT, "stopped", "identical_arguments"))
            self.assertFalse(stop["dispatched"])
            self.assertTrue(stop["review_required"])
        self.assertEqual(self.core.get(NEXT)["status"], "not_found")
        self.assertFalse(any(row["decision"] for row in self.core.snapshot(ROOT)["members"].values()))
        for adapter in self.adapters.values():
            adapter.submit.assert_called_once()
            self.assertIn(d.compact_prompt(d.opening(TOPIC)), adapter.submit.call_args.kwargs["task"])

    def test_different_wording_requires_verified_host_attestation(self):
        args = self.matching_opening()
        args["codex_view"] = "Buffer bursts with a queue."
        stop = self.send(**args, equivalent_after_review=True)
        self.assertEqual(stop["stop_reason"], "reviewed_equivalence")
        self.assertTrue(stop["review_required"])
        self.assertEqual(self.core.get(NEXT)["status"], "not_found")
        self.assertEqual(self.send(**args, require_exchange=True, equivalent_after_review=True)["stage"], "exchange")
        self.wait_receipts()

    def test_contrary_evidence_or_empty_evidence_never_auto_stops(self):
        for left, right in (([], []), (["one"], ["two"]), (["one"], [])):
            self.assertIsNone(d.reviewed_agreement("host", "a", "b", left, right))
        self.blocked({**self.matching_opening(), "equivalent_after_review": True,
                      "grok_evidence": ["wrong"]})

    def test_explicit_second_round_honored(self):
        args = self.matching_opening()
        sent = self.send(**args, require_exchange=True)
        self.assertEqual(sent["stage"], "exchange")
        self.wait_receipts()
        self.assertEqual(sent['request_key'], NEXT)

    def test_prior_exchange_is_replayed_even_if_new_rules_would_stop(self):
        with patch.object(d, "compact_prompt", str), patch.object(d, "stop_reason", return_value=None):
            args = self.matching_opening()
            old = self.send(**args)
            self.wait_receipts()
        self.assertEqual(old["request_key"], NEXT)
        self.assertTrue(self.send()["replayed"])
        recovered = self.send(**args)
        self.assertTrue(recovered["replayed"])
        self.assertEqual((recovered["request_key"], recovered["stage"]), (NEXT, "exchange"))
        self.assertNotIn("stop_reason", recovered)
        for adapter in self.adapters.values():
            self.assertEqual(adapter.submit.call_count, 2)


del _Fixture

from test_relay import RelayTests as _Relay


class CompactChain(unittest.TestCase):
    setUp = _Relay.setUp
    first = _Relay.first
    call = _Relay.call

    def test_compact_only_at_delivery_and_replay_once(self):
        args = self.first()
        sent = self.call("chain", **args)
        self.assertEqual(sent["status"], "queued")
        self.assertTrue(self.call("chain", **args)["replayed"])
        templates = {"grok": d.chain_opening(args["topic"]),
                     "claude": d.chain_task(args["next_task"], "grok-estimate", ["grok-count", "grok-rate"])}
        for p, template in templates.items():
            self.adapters[p].submit.assert_called_once()
            task = self.adapters[p].submit.call_args.kwargs["task"]
            self.assertIn(d.compact_prompt(template), task)
            self.assertNotIn(str(template), task)

    def test_prior_chain_keeps_both_receipts(self):
        with patch.object(d, "compact_prompt", str):
            args = self.first()
            sent = self.call("chain", **args)
        self.assertTrue(self.call("chain", stage="open", **self.open)["replayed"])
        recovered = self.call("chain", **args)
        self.assertTrue(recovered["replayed"])
        self.assertEqual(recovered["request_key"], sent["request_key"])
        for adapter in self.adapters.values():
            adapter.submit.assert_called_once()


del _Relay
