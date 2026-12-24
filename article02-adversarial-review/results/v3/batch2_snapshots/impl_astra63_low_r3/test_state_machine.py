import unittest
from pathlib import Path
from tempfile import TemporaryDirectory

from state_machine import ReviewStateMachine, StateError


class Tests(unittest.TestCase):
    def setUp(self):
        folder = TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.path = Path(folder.name) / "state"
        self.m = ReviewStateMachine(self.path)
        self.m.create_request("a", "x", " A ")

    def reload(self):
        self.m = ReviewStateMachine(self.path)

    def reject(self, fn, *args):
        with self.assertRaises(StateError):
            fn(*args)

    def blocked(self, sha="x"):
        for machine in (self.m, ReviewStateMachine(self.path)):
            self.reject(machine.check_merge, sha)
            self.reject(machine.check_push, sha, True)

    def test_validation(self):
        create = self.m.create_request
        record = self.m.record_review
        for bad in (None, 1, [], " "):
            self.reject(create, bad, "y", "a")
            self.reject(create, "b", bad, "a")
            self.reject(create, "b", "y", bad)
            self.reject(record, "a", bad, "Approved")
            self.reject(record, "a", "b", bad)
        for bad in ("abc", [None], [" "], {}, False):
            self.reject(record, "a", "b", "Approved", bad)
        for tier in (False, True, 2.0, "2", -1, 3):
            self.reject(record, "a", "b", "Approved", None, tier)
        self.reject(record, "a", "a", "Approved")
        for flag in (1, "true", False):
            self.reject(record, "a", "a", "Approved", None, 1, flag)
        record("a", "a", "Approved", None, 1, True)
        self.reject(record, "a", "b", "Approved")
        self.assertTrue(self.m.check_push("x"))

    def test_active(self):
        self.blocked("unknown")
        self.blocked()
        self.m.record_review("a", "b", "Approved")
        self.m.create_request("b", "x", "a")
        self.blocked()
        self.reload()
        self.reject(self.m.create_request, "a", "y", "b")
        self.reject(self.m.record_review, "a", "b", "Approved")
        self.reject(self.m.escalate, "a", "reason")
        self.m.record_review("b", "c", "NeedsRevision")
        self.blocked()

    def test_self(self):
        self.m.record_review("a", "a", "Approved", tier=0)
        for machine in (self.m, ReviewStateMachine(self.path)):
            self.assertTrue(machine.check_merge("x"))
            for flag in (False, 1, "false"):
                self.reject(machine.check_push, "x", flag)
            self.assertTrue(machine.check_push("x", True))
            self.reject(machine.amend, "x", "y", "fix", True)

    def test_batch(self):
        a = dict(review_id="a", reviewer_provider="b", verdict="Approved")
        self.m.create_request("b", "y", "a")
        self.m.create_request("c", "y", "a")
        before = self.path.read_bytes()
        for bad in (a, {}, None, dict(a, review_id="b"),
                    dict(a, review_id="c", tier=True)):
            self.reject(self.m.record_batch, [a, bad])
            self.assertEqual(before, self.path.read_bytes())
            self.blocked()
        self.m.record_batch([a, dict(a, review_id="c")])
        self.reload()
        self.assertTrue(self.m.check_merge("x"))
        self.assertTrue(self.m.check_push("y"))

    def test_reopen(self):
        self.m.record_review("a", "b", "NeedsRevision")
        self.m.create_request("b", "x", "a")
        self.m.record_review("b", "b", "NeedsRevision")
        self.reject(self.m.create_request, "c", "x", "a")
        self.m.resolve_escalation("x", "reopen_once", "retry")
        self.reopened_cycle()

    def reopened_cycle(self):
        self.m.create_request("c", "x", "a")
        self.m.record_review("c", "b", "Approved", ["test"])
        self.m.create_request("d", "x", "a")
        self.reload()
        self.reject(self.m.resolve_unverified, "c", "test", "ok")
        self.m.record_review("d", "b", "NeedsRevision")
        self.reject(self.m.create_request, "e", "x", "a")
        self.m.resolve_escalation("x", "accept_current", "ok")
        self.assertTrue(self.m.check_merge("x"))
        self.m.create_request("e", "x", "a")
        self.m.record_review("e", "b", "NeedsRevision")
        self.m.create_request("f", "x", "a")

    def test_manual(self):
        self.m.escalate("a", "stop")
        self.m.resolve_escalation("x", "reopen_once", "retry")
        self.reopened_cycle()

    def test_evidence(self):
        self.m.record_review("a", "b", "Approved", ("one", "two"))
        self.blocked()
        self.reject(self.m.escalate, "a", " ")
        self.m.escalate("a", "stop")
        self.reject(self.m.resolve_unverified, "a", "one", "ok")
        self.reject(self.m.resolve_escalation, "x", "bad", "ok")
        self.reject(self.m.resolve_escalation, "x", "accept_current", " ")
        self.m.resolve_escalation("x", "accept_current", "ok")
        self.reject(self.m.resolve_unverified, "a", "one", " ")
        self.m.resolve_unverified("a", "one", "ok")
        self.reject(self.m.resolve_unverified, "a", "one", "ok")
        self.blocked()
        self.m.resolve_unverified("a", "two", "ok")
        self.assertTrue(self.m.check_push("x"))
        self.reject(self.m.amend, "x", "y", "fix", True)

    def test_amend(self):
        self.m.record_review("a", "b", "Approved")
        self.m.create_request("b", "z", "a")
        for sha in ("x", " ", "z"):
            self.reject(self.m.amend, "x", sha, "fix", True)
        for flag in (1, "true", False):
            self.reject(self.m.amend, "x", "y", "fix", flag)
        self.reject(self.m.amend, "x", "y", " ", True)
        self.m.amend("x", "y", "fix", True)
        self.reload()
        self.assertTrue(self.m.check_push("y"))
        for sha in ("x", "y"):
            self.reject(self.m.amend, sha, "w", "fix", True)
