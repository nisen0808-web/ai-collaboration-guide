"""Local load hints and delta snapshots must not authorize or repeat work."""
import unittest

import test_work_options
import work_options
import mcp_stdio
from coordinator import InputError


class ReadOptions(unittest.TestCase):
    setUp = test_work_options.AutoCheck.setUp
    request = test_work_options.AutoCheck.request

    def test_auto_uses_previous_local_hint_once_only(self):
        self.adapters["claude"].status.return_value = {"local_active": 1, "local_limit": 1}
        self.adapters["grok"].status.return_value = {"local_available_slots": 1}
        self.c.status()
        self.request()
        for ad in self.adapters.values():
            ad.status.assert_called_once()
        self.adapters["grok"].submit.assert_called_once()
        self.c.status(routing_only=True)
        for ad in self.adapters.values():
            self.assertEqual(ad.status.call_count,2)

    def test_expired_hint_cannot_choose_busy_member(self):
        self.adapters["grok"].status.return_value = {"local_available_slots": 1}
        self.c.status()
        self.c._probe_starts["grok"] -= 2
        self.adapters["grok"].status.return_value = {"local_available_slots": 0}
        with self.assertRaises(InputError):
            self.request()
        self.adapters["grok"].submit.assert_not_called()

    def test_stored_reads_scope_and_change(self):
        def read(key, since):
            return mcp_stdio._tool_call(self.c,"collab_check",dict(request_key=key, since=since))
        key = "routing-test"
        first = read(key,"")
        self.assertEqual(first["status"], "not_found")
        self.assertEqual(read(key,first["cursor"]), {"cursor":first["cursor"],"unchanged":True})
        self.assertFalse(read("other",first["cursor"])["unchanged"])
        self.adapters["grok"].status.return_value = {"local_available_slots": 1}
        self.request()
        changed = read(key,first["cursor"])
        self.assertFalse(changed["unchanged"])
        self.assertIn("task_id", changed)
        self.assertTrue(read(key,changed["cursor"])["unchanged"])
        with self.assertRaises(InputError):
            read(key,"not-a-cursor")
        self.adapters["grok"].submit.assert_called_once()
        self.adapters["grok"].poll.assert_not_called()

    def test_never_shrink_expiry_or_truncated_snapshots(self):
        with self.assertRaises(InputError):
            mcp_stdio._tool_call(self.c, "collab_snapshot", dict(request_key="x", since="", after_expiry=True))
        for obj in (dict(tasks=[], truncated=True),dict(tasks=[], x_window={})):
            self.assertEqual(work_options.delta(obj,"","g")["cursor"],"")
