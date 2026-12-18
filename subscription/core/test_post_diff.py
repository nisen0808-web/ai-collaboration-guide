"""Synthetic manifests only. No X connection or account information."""

import hashlib
import json
import unittest
from copy import deepcopy

from post_diff import post_diff


def manifest():
    cutoff = 1750000000000
    params = dict(author="example", scope="scope-A")
    rows = [[str((cutoff-n-1288834974657) << 22), hashlib.sha256(str(n).encode()).hexdigest()]
            for n in range(10, 40)]
    return dict(**params, cutoff_ms=cutoff, same_scope_authorized=True, timeline_verified=True,
                current=rows, prior=dict(**params, cutoff_ms=cutoff-5, rows=deepcopy(rows)))


class DiffTests(unittest.TestCase):
    def test_equal_means_reuse_text_but_not_reading(self):
        plan = manifest()
        expected = deepcopy(plan)
        result = post_diff(plan)
        self.assertEqual(plan, expected)
        self.assertEqual(result["state"], "preview")
        self.assertEqual(result["reusable_ids"], [pair[0] for pair in plan["current"]])
        self.assertEqual(result["detail_batches"], [])
        self.assertEqual([len(group) for group in result["reading_batches"]], [10, 10, 10])
        self.assertFalse(result["reading_verified"] or result["latest_verified"])
        for value in (plan["scope"], plan["author"], plan["current"][0][1]):
            self.assertNotIn(value, json.dumps(result))

    def test_single_change_new_id_and_unknowns(self):
        plan = manifest()
        plan["current"][7][1] = "f"*64
        self.assertEqual(post_diff(plan)["detail_ids"], [plan["current"][7][0]])
        del plan["prior"]["rows"][0]
        for pair in plan["current"][10:20]:
            pair[1] = None
        plan["prior"]["rows"][20][1] = None
        result = post_diff(plan)
        self.assertEqual(result["detail_ids"], [plan["current"][i][0]
                                                for i in [0, 7, *range(10, 20), 21]])
        self.assertEqual([len(group) for group in result["detail_batches"]], [10, 3])
        self.assertEqual(result["reading_batches"], [])

    def test_scope_freshness_and_row_integrity(self):
        for mutation in (
            lambda x: x.update(timeline_verified=False),
            lambda x: x.update(same_scope_authorized=1),
            lambda x: x.update(author="other"),
            lambda x: x["prior"].update(scope="scope-B"),
            lambda x: x["prior"].update(cutoff_ms=x["cutoff_ms"]+1),
            lambda x: x["prior"].update(cutoff_ms=True),
            lambda x: x.update(content="unwanted"),
            lambda x: x["current"].pop(),
            lambda x: x["current"].reverse(),
            lambda x: x["prior"]["rows"].reverse(),
            lambda x: x["current"].__setitem__(2, x["current"][1]),
            lambda x: x["current"][2].__setitem__(1, "not a digest"),
            lambda x: x["current"][0].__setitem__(0, str((x["cutoff_ms"]-1288834974657)<<22)),
        ):
            plan = manifest()
            mutation(plan)
            self.assertEqual(post_diff(plan)["state"], "unavailable")
        for plan in (False, None, "", [], {}, {"prior": None}):
            self.assertEqual(post_diff(plan)["state"], "unavailable")
