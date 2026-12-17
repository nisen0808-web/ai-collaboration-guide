"""Wait only for local fixture receipts, never poll or resubmit provider jobs."""

import time


def queued_pair(core, key):
    # A partial receipt may be returned after 0.5s on a busy Windows runner.
    deadline = time.monotonic() + 10
    while True:
        members = core.snapshot(key)["members"]
        if all(row["status"] == "queued" for row in members.values()):
            return members
        if time.monotonic() >= deadline:
            raise AssertionError("Both synthetic jobs must be queued before reading results")
        time.sleep(0.025)
