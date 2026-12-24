import json
import tempfile
import unittest
from pathlib import Path

from state_machine import ReviewStateMachine, StateError


class Base(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.path = Path(self.tmp.name) / "state.json"
        self.sm = ReviewStateMachine(self.path)

    def tearDown(self):
        self.tmp.cleanup()

    def reload(self):
        self.sm = ReviewStateMachine(self.path)
        return self.sm

    def approved(self, rid="r1", sha="c1", tier=2):
        self.sm.create_request(rid, sha, "claude")
        self.sm.record_review(rid, "codex" if tier else "claude", "Approved", tier=tier)


class TestPersistence(Base):
    def test_persist_and_reload(self):
        self.approved()
        self.assertTrue(self.path.exists())
        json.loads(self.path.read_text())
        self.assertTrue(self.reload().check_merge("c1"))

    def test_stateerror_is_valueerror(self):
        self.assertTrue(issubclass(StateError, ValueError))


class TestProviders(Base):
    def test_normalization_tier2_same_provider_rejected(self):
        self.sm.create_request("r1", "c1", "  Claude ")
        with self.assertRaises(StateError):
            self.sm.record_review("r1", "CLAUDE", "Approved")

    def test_invalid_providers(self):
        for bad in (None, 3, "", "   "):
            with self.assertRaises(StateError):
                self.sm.create_request("rx", "cx", bad)

    def test_invalid_tiers(self):
        self.sm.create_request("r1", "c1", "a")
        for bad in (True, False, 3, -1, 1.0, "2"):
            with self.assertRaises(StateError):
                self.sm.record_review("r1", "b", "Approved", tier=bad)

    def test_invalid_ids(self):
        for rid, sha in (("", "c"), ("r", " "), (None, "c"), ("r", 5)):
            with self.assertRaises(StateError):
                self.sm.create_request(rid, sha, "a")

    def test_duplicate_review_id(self):
        self.sm.create_request("r1", "c1", "a")
        with self.assertRaises(StateError):
            self.sm.create_request("r1", "c2", "a")

    def test_supersede(self):
        self.approved()
        self.sm.create_request("r2", "c1", "claude")
        self.assertEqual(self.sm.get_review("r1")["status"], "Superseded")
        with self.assertRaises(StateError):
            self.sm.check_merge("c1")
        with self.assertRaises(StateError):
            self.reload().check_push("c1")

    def test_invalid_verdict_and_unverified(self):
        self.sm.create_request("r1", "c1", "a")
        with self.assertRaises(StateError):
            self.sm.record_review("r1", "b", "approved")
        for bad in ("abc", ["x", " "], [1], {"x"}):
            with self.assertRaises(StateError):
                self.sm.record_review("r1", "b", "Approved", required_unverified=bad)

    def test_stale_and_double_record(self):
        self.sm.create_request("r1", "c1", "a")
        self.sm.create_request("r2", "c1", "a")
        with self.assertRaises(StateError):
            self.sm.record_review("r1", "b", "Approved")
        self.sm.record_review("r2", "b", "Approved")
        with self.assertRaises(StateError):
            self.sm.record_review("r2", "b", "Approved")

    def test_tier1(self):
        self.sm.create_request("r1", "c1", "a")
        for bad in (False, 1, "yes"):
            with self.assertRaises(StateError):
                self.sm.record_review("r1", "a", "Approved", tier=1, independent_session=bad)
        self.sm.record_review("r1", "a", "Approved", tier=1, independent_session=True)
        self.assertTrue(self.sm.check_push("c1"))

    def test_tier0_and_push(self):
        self.approved(tier=0)
        self.assertTrue(self.sm.get_review("r1")["self_audit"])
        self.assertTrue(self.sm.check_merge("c1"))
        for v in (False, "false", 1, "True"):
            with self.assertRaises(StateError):
                self.sm.check_push("c1", allow_tier0=v)
        self.assertTrue(self.sm.check_push("c1", allow_tier0=True))
        with self.assertRaises(StateError):
            self.reload().check_push("c1", allow_tier0=1)

    def test_approved_with_unverified(self):
        self.sm.create_request("r1", "c1", "a")
        self.sm.record_review("r1", "b", "Approved", required_unverified=("u1", "u2"))
        self.assertEqual(self.sm.status("c1"), "PendingUnverified")
        with self.assertRaises(StateError):
            self.sm.check_merge("c1")
        with self.assertRaises(StateError):
            self.sm.resolve_unverified("r1", "u1", " ")
        with self.assertRaises(StateError):
            self.sm.resolve_unverified("r1", "zz", "ok")
        self.sm.resolve_unverified("r1", "u1", "ok")
        self.assertEqual(self.sm.status("c1"), "PendingUnverified")
        self.reload().resolve_unverified("r1", "u2", "ok")
        self.assertTrue(self.sm.check_merge("c1"))
        self.assertTrue(self.sm.check_push("c1"))


class TestEscalation(Base):
    def needs_rev_twice(self):
        self.sm.create_request("r1", "c1", "a")
        self.sm.record_review("r1", "b", "NeedsRevision")
        self.sm.create_request("r2", "c1", "a")
        self.sm.record_review("r2", "b", "NeedsRevision")

    def test_two_rounds_escalate(self):
        self.needs_rev_twice()
        self.assertEqual(self.sm.status("c1"), "EscalationRequired")
        with self.assertRaises(StateError):
            self.sm.create_request("r3", "c1", "a")
        with self.assertRaises(StateError):
            self.sm.check_merge("c1")

    def test_escalate_validation(self):
        self.sm.create_request("r1", "c1", "a")
        with self.assertRaises(StateError):
            self.sm.escalate("r1", "  ")
        with self.assertRaises(StateError):
            self.sm.escalate("nope", "x")
        self.sm.create_request("r2", "c1", "a")
        with self.assertRaises(StateError):
            self.sm.escalate("r1", "x")
        self.sm.escalate("r2", "x")
        self.assertEqual(self.sm.status("c1"), "EscalationRequired")

    def test_resolve_validation(self):
        self.sm.create_request("r1", "c1", "a")
        with self.assertRaises(StateError):
            self.sm.resolve_escalation("c1", "accept_current", "n")
        self.sm.escalate("r1", "x")
        with self.assertRaises(StateError):
            self.sm.resolve_escalation("c1", "accept_current", " ")
        with self.assertRaises(StateError):
            self.sm.resolve_escalation("c1", "bogus", "n")

    def test_accept_current(self):
        self.sm.create_request("r1", "c1", "a")
        self.sm.record_review("r1", "b", "Approved", required_unverified=["u"])
        self.sm.escalate("r1", "x")
        with self.assertRaises(StateError):
            self.sm.resolve_unverified("r1", "u", "e")
        self.sm.resolve_escalation("c1", "accept_current", "ok")
        self.assertTrue(self.sm.get_review("r1")["human_override"])
        self.assertEqual(self.sm.status("c1"), "PendingUnverified")
        self.sm.resolve_unverified("r1", "u", "e")
        self.assertTrue(self.sm.check_merge("c1"))

    def test_reopen_once_after_manual_escalate_with_reload(self):
        self.sm.create_request("r1", "c1", "a")
        self.sm.escalate("r1", "x")
        self.sm.resolve_escalation("c1", "reopen_once", "n")
        self.sm.create_request("r2", "c1", "a")
        self.sm.record_review("r2", "b", "PendingUnverified")
        self.sm.create_request("r3", "c1", "a")
        self.reload().record_review("r3", "b", "NeedsRevision")
        self.assertEqual(self.sm.status("c1"), "EscalationRequired")

    def test_reopen_cleared_by_approved(self):
        self.needs_rev_twice()
        self.sm.resolve_escalation("c1", "reopen_once", "n")
        self.sm.create_request("r3", "c1", "a")
        self.sm.record_review("r3", "b", "Approved")
        self.assertTrue(self.sm.check_merge("c1"))
        self.sm.create_request("r4", "c1", "a")
        self.sm.record_review("r4", "b", "NeedsRevision")
        self.assertEqual(self.sm.status("c1"), "NeedsRevision")


class TestAmend(Base):
    def test_amend_ok_and_no_chain_after_reload(self):
        self.approved()
        self.sm.amend("c1", "c2", "rebase", True)
        self.assertTrue(self.sm.check_merge("c2"))
        with self.assertRaises(StateError):
            self.reload().amend("c2", "c3", "again", True)

    def test_amend_failures(self):
        self.approved()
        for args in (("c1", "c2", "r", 1), ("c1", "c2", "r", "true"),
                     ("c1", "c2", " ", True), ("c1", "c1", "r", True),
                     ("c1", "", "r", True), ("zz", "c2", "r", True)):
            with self.assertRaises(StateError):
                self.sm.amend(*args)
        self.sm.create_request("o", "c9", "a")
        with self.assertRaises(StateError):
            self.sm.amend("c1", "c9", "r", True)

    def test_amend_tier0_and_override_rejected(self):
        self.approved("r1", "c1", tier=0)
        with self.assertRaises(StateError):
            self.sm.amend("c1", "c2", "r", True)
        self.sm.create_request("r2", "c3", "a")
        self.sm.record_review("r2", "b", "Approved")
        self.sm.escalate("r2", "x")
        self.sm.resolve_escalation("c3", "accept_current", "n")
        with self.assertRaises(StateError):
            self.sm.amend("c3", "c4", "r", True)

    def test_amend_unverified_rejected(self):
        self.sm.create_request("r1", "c1", "a")
        self.sm.record_review("r1", "b", "Approved", required_unverified=["u"])
        with self.assertRaises(StateError):
            self.sm.amend("c1", "c2", "r", True)


class TestBatch(Base):
    def test_batch_ok(self):
        self.sm.create_request("r1", "c1", "a")
        self.sm.create_request("r2", "c2", "a")
        self.sm.record_batch([
            {"review_id": "r1", "reviewer_provider": "b", "verdict": "Approved"},
            {"review_id": "r2", "reviewer_provider": "a", "verdict": "Approved", "tier": 0},
        ])
        self.assertTrue(self.reload().check_merge("c1"))
        self.assertTrue(self.sm.check_merge("c2"))

    def test_batch_atomic(self):
        self.sm.create_request("r1", "c1", "a")
        self.sm.create_request("r2", "c2", "a")
        before = self.path.read_text()
        bad_batches = [
            [{"review_id": "r1", "reviewer_provider": "b", "verdict": "Approved"},
             {"review_id": "r1", "reviewer_provider": "b", "verdict": "Approved"}],
            [{"review_id": "r1", "reviewer_provider": "b", "verdict": "Approved"},
             {"review_id": "r2", "reviewer_provider": "b", "verdict": "Bad"}],
            [{"review_id": "r1", "reviewer_provider": "b", "verdict": "Approved"},
             {"review_id": "r2", "verdict": "Approved"}],
        ]
        for batch in bad_batches:
            with self.assertRaises(StateError):
                self.sm.record_batch(batch)
            self.assertEqual(self.sm.status("c1"), "Pending")
            self.assertEqual(self.path.read_text(), before)
            self.assertEqual(self.reload().status("c1"), "Pending")

    def test_batch_stale(self):
        self.sm.create_request("r1", "c1", "a")
        self.sm.create_request("r2", "c1", "a")
        with self.assertRaises(StateError):
            self.sm.record_batch([
                {"review_id": "r2", "reviewer_provider": "b", "verdict": "Approved"},
                {"review_id": "r1", "reviewer_provider": "b", "verdict": "Approved"}])
        self.assertEqual(self.reload().status("c1"), "Pending")


class TestGates(Base):
    def test_gate_rejections(self):
        with self.assertRaises(StateError):
            self.sm.check_merge("unknown")
        self.sm.create_request("r1", "c1", "a")
        for fn in (self.sm.check_merge, self.sm.check_push):
            with self.assertRaises(StateError):
                fn("c1")
        self.sm.record_review("r1", "b", "NeedsRevision")
        with self.assertRaises(StateError):
            self.sm.check_push("c1")


if __name__ == "__main__":
    unittest.main()
