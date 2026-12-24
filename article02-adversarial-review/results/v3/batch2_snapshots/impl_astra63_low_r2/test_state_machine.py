import tempfile
import unittest
from pathlib import Path

from state_machine import ReviewStateMachine, StateError


class Reviews(unittest.TestCase):
    def setUp(self):
        directory = tempfile.TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        self.path = Path(directory.name) / "state"
        self.m = ReviewStateMachine(self.path)
        self.new("r")

    def new(self, rid, sha="c"):
        self.m.create_request(rid, sha, " A ")

    def fail_call(self, method, *args):
        with self.assertRaises(StateError):
            method(*args)

    def blocked(self, sha="c"):
        for m in (self.m, ReviewStateMachine(self.path)):
            self.fail_call(m.check_push, sha, True)
            self.fail_call(m.check_merge, sha)

    def test_validation(self):
        m = self.m
        self.blocked("missing")
        self.blocked()
        self.fail_call(self.new, "r")
        for bad in (" ", None, 1):
            self.fail_call(self.new, bad)
            self.fail_call(self.new, "s", bad)
            self.fail_call(m.create_request, "s", "c", bad)
            self.fail_call(m.record_review, "r", bad, "Approved")
        for bad in (True, False, 2.0, -1, 3, "2"):
            self.fail_call(m.record_review, "r", "b", "Approved", None, bad)
        for bad in ("abc", [" "], [1], {}, False):
            self.fail_call(m.record_review, "r", "b", "Approved", bad)
        self.fail_call(m.record_review, "r", "b", [])
        self.fail_call(m.record_review, "r", "a", "Approved")
        for bad in (False, 1, "true"):
            self.fail_call(m.record_review, "r", "a", "Approved", None, 1, bad)
        m.record_review("r", "a", "Approved", tier=1)
        self.fail_call(m.record_review, "r", "b", "Approved")
        self.new("s")
        self.blocked()
        self.fail_call(m.escalate, "r", "why")
        self.fail_call(m.record_review, "r", "b", "Approved")

    def test_self(self):
        self.m.record_review("r", "a", "Approved", tier=0)
        for m in (self.m, ReviewStateMachine(self.path)):
            self.assertTrue(m.check_merge("c"))
            for bad in (False, 1, "false"):
                self.fail_call(m.check_push, "c", bad)
            self.assertTrue(m.check_push("c", True))
            self.fail_call(m.amend, "c", "d", "ok", True)

    def test_override(self):
        m = self.m
        m.record_review("r", "b", "Approved", ("x", "y"))
        self.blocked()
        self.fail_call(m.escalate, "r", " ")
        m.escalate("r", "why")
        self.fail_call(m.resolve_unverified, "r", "x", "ok")
        self.fail_call(m.resolve_escalation, "c", "bad", "ok")
        self.fail_call(m.resolve_escalation, "c", "accept_current", " ")
        m.resolve_escalation("c", "accept_current", "ok")
        self.fail_call(m.resolve_unverified, "r", "x", " ")
        m.resolve_unverified("r", "x", "ok")
        self.fail_call(m.resolve_unverified, "r", "x", "ok")
        self.blocked()
        m.resolve_unverified("r", "y", "ok")
        self.assertTrue(m.check_push("c"))
        self.fail_call(m.amend, "c", "d", "ok", True)

    def test_reopen(self):
        self.m.escalate("r", "manual")
        for index in range(2):
            self.fail_call(self.new, "blocked")
            self.m.resolve_escalation("c", "reopen_once", "ok")
            self.new("p"+str(index))
            self.m.record_review("p"+str(index), "b", "PendingUnverified", ["x"])
            self.new("n"+str(index))
            self.m = ReviewStateMachine(self.path)
            self.m.record_review("n"+str(index), "b", "NeedsRevision")
        self.fail_call(self.new, "blocked")
        self.m.resolve_escalation("c", "reopen_once", "ok")
        self.new("a")
        self.m.record_review("a", "b", "Approved", ["x"])
        self.m.resolve_unverified("a", "x", "done")
        for rid in ("one", "two"):
            self.new(rid)
            self.m.record_review(rid, "b", "NeedsRevision")
            self.blocked()
        self.fail_call(self.new, "three")

    def test_batch(self):
        self.new("s", "d")
        self.new("t", "d")
        row = dict(review_id="r", reviewer_provider="b", verdict="Approved")
        before = self.path.read_bytes()
        for bad in (row, {}, None, dict(row, review_id="s"), dict(row, review_id="t", tier=True)):
            self.fail_call(self.m.record_batch, [row, bad])
            self.assertEqual(before, self.path.read_bytes())
            self.blocked()
        self.m.record_batch([row, dict(row, review_id="t")])
        self.assertTrue(ReviewStateMachine(self.path).check_merge("d"))

    def test_amend(self):
        m = self.m
        self.fail_call(m.amend, "c", "d", "ok", True)
        m.record_review("r", "b", "Approved")
        self.new("s", "taken")
        for target in (" ", "c", "taken"):
            self.fail_call(m.amend, "c", target, "ok", True)
        for bad in (1, "true", False):
            self.fail_call(m.amend, "c", "d", "ok", bad)
        self.fail_call(m.amend, "c", "d", " ", True)
        m.amend("c", "d", "ok", True)
        m = ReviewStateMachine(self.path)
        self.assertTrue(m.check_push("d"))
        for sha in ("c", "d"):
            self.fail_call(m.amend, sha, "e", "ok", True)
