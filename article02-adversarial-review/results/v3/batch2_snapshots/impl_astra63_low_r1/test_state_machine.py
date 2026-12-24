import tempfile
import unittest
from pathlib import Path

from state_machine import ReviewStateMachine, StateError


class Tests(unittest.TestCase):
    def setUp(self):
        directory = tempfile.TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        self.path = Path(directory.name) / "state"
        self.m = ReviewStateMachine(str(self.path))
        self.m.create_request("r", "c", " A ")

    def copies(self):
        return self.m, ReviewStateMachine(self.path)

    def blocked(self, sha="c"):
        for machine in self.copies():
            for gate in (machine.check_push, machine.check_merge):
                self.assertRaises(StateError, gate, sha)

    def test_inputs(self):
        m = self.m
        for bad in (None, [], 1, "", "  "):
            self.assertRaises(StateError, m.create_request, bad, "d", "a")
            self.assertRaises(StateError, m.create_request, "s", bad, "a")
            self.assertRaises(StateError, m.create_request, "s", "d", bad)
            self.assertRaises(StateError, m.record_review, "r", bad, "Approved")
            self.assertRaises(StateError, m.record_review, "r", "b", bad)
            self.assertRaises(StateError, m.record_review, "r", "b", "Approved", [bad])
        for tier in (False, True, 2.0, -1, 3, "1", []):
            self.assertRaises(StateError, m.record_review, "r", "b", "Approved", tier=tier)
        self.assertRaises(StateError, m.record_review, "r", "b", "Approved", "abc")
        self.assertRaises(StateError, m.create_request, "r", "d", "x")
        self.blocked("unknown")
        self.blocked()

    def test_independence(self):
        record = self.m.record_review
        self.assertRaises(StateError, record, "r", "a", "Approved")
        for flag in (1, "true", False):
            self.assertRaises(StateError, record, "r", "a", "Approved", None, 1, flag)
        record("r", "a", "Approved", tier=1)
        self.assertTrue(self.m.check_push("c"))
        self.assertRaises(StateError, record, "r", "b", "Approved")

    def test_self(self):
        self.m.record_review("r", "a", "Approved", tier=0)
        for m in self.copies():
            self.assertTrue(m.check_merge("c"))
            for flag in (False, 1, "false"):
                self.assertRaises(StateError, m.check_push, "c", flag)
            self.assertTrue(m.check_push("c", True))
            self.assertRaises(StateError, m.amend, "c", "d", "ok", True)

    def test_supersession(self):
        m = self.m
        for index, verdict in enumerate(("Approved", "NeedsRevision", "PendingUnverified")):
            key = str(index)
            m.create_request(key, "c", "a")
            self.blocked()
            m.record_review(key, "b", verdict)
        m.create_request("last", "c", "a")
        self.blocked()
        self.assertRaises(StateError, m.escalate, "2", "why")
        self.assertRaises(StateError, m.record_review, "r", "b", "Approved")

    def test_override(self):
        m = self.m
        m.record_review("r", "b", "Approved", ("x", "y"))
        self.blocked()
        self.assertRaises(StateError, m.escalate, "r", " ")
        m.escalate("r", "why")
        self.assertRaises(StateError, m.resolve_unverified, "r", "x", "proof")
        self.assertRaises(StateError, m.resolve_escalation, "c", "bad", "note")
        self.assertRaises(StateError, m.resolve_escalation, "c", "accept_current", " ")
        m.resolve_escalation("c", "accept_current", "note")
        self.assertRaises(StateError, m.resolve_unverified, "r", "x", " ")
        m.resolve_unverified("r", "x", "proof")
        self.assertRaises(StateError, m.resolve_unverified, "r", "x", "proof")
        self.blocked()
        m.resolve_unverified("r", "y", "proof")
        self.assertTrue(m.check_merge("c"))
        self.assertRaises(StateError, m.amend, "c", "d", "ok", True)

    def test_automatic(self):
        m = self.m
        m.record_review("r", "b", "NeedsRevision")
        self.blocked()
        m.create_request("s", "c", "a")
        m.record_review("s", "b", "NeedsRevision")
        self.assertRaises(StateError, m.create_request, "t", "c", "a")
        self.reopen()

    def test_manual(self):
        self.m.escalate("r", "why")
        self.reopen()

    def reopen(self):
        m = self.m
        m.resolve_escalation("c", "reopen_once", "ok")
        m.create_request("u", "c", "a")
        m.record_review("u", "b", "Approved", ["x"])
        m.create_request("v", "c", "a")
        self.assertRaises(StateError, m.resolve_unverified, "u", "x", "proof")
        m = self.m = ReviewStateMachine(self.path)
        m.record_review("v", "b", "NeedsRevision")
        self.assertRaises(StateError, m.create_request, "w", "c", "a")
        self.blocked()
        m.resolve_escalation("c", "reopen_once", "ok")
        for key, verdict in (("w", "Approved"), ("z", "NeedsRevision")):
            m.create_request(key, "c", "a")
            m.record_review(key, "b", verdict)
        m.create_request("next", "c", "a")

    def test_amend(self):
        m = self.m
        m.record_review("r", "b", "Approved")
        for target, reason, flag in (("c", "ok", True), ("d", " ", True),
                                     ("d", "ok", 1), ("d", "ok", "true")):
            self.assertRaises(StateError, m.amend, "c", target, reason, flag)
        m.amend("c", "d", "ok", True)
        for machine in self.copies():
            self.assertTrue(machine.check_push("d"))
            for sha in ("c", "d"):
                self.assertRaises(StateError, machine.amend, sha, "e", "ok", True)

    def test_batch(self):
        m = self.m
        m.create_request("s", "d", "a")
        m.create_request("t", "d", "a")
        first = dict(review_id="r", reviewer_provider="b", verdict="Approved")
        before = self.path.read_bytes()
        for bad in (first, {}, None, dict(first, review_id="s"),
                    dict(first, review_id="t", tier=True)):
            self.assertRaises(StateError, m.record_batch, [first, bad])
            self.assertEqual(before, self.path.read_bytes())
            self.blocked()
        m.record_batch([first, dict(first, review_id="t")])
        for machine in self.copies():
            self.assertTrue(machine.check_merge("c"))
            self.assertTrue(machine.check_push("d"))
