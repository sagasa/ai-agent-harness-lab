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
        return ReviewStateMachine(self.path)

    def approve(self, rid="r1", sha="c1", **kw):
        self.sm.create_request(rid, sha, "claude")
        self.sm.record_review(rid, "codex", "Approved", **kw)


class TestPersistence(Base):
    def test_persist_and_reload(self):
        self.approve()
        self.assertTrue(self.path.exists())
        json.loads(self.path.read_text())
        self.assertEqual(self.reload().status("c1"), "Approved")
        self.assertEqual(list(Path(self.tmp.name).glob(".tmp-*")), [])

    def test_state_error_is_value_error(self):
        self.assertTrue(issubclass(StateError, ValueError))


class TestProviders(Base):
    def test_normalization(self):
        self.sm.create_request("r1", "c1", "  Claude ")
        with self.assertRaises(StateError):
            self.sm.record_review("r1", "CLAUDE", "Approved")
        self.sm.record_review("r1", " Codex", "Approved")
        self.assertEqual(self.sm.get_review("r1")["reviewer_provider"], "codex")

    def test_bad_providers(self):
        for bad in ("", "   ", None, 3):
            with self.assertRaises(StateError):
                self.sm.create_request("rx", "c1", bad)
        self.sm.create_request("r1", "c1", "a")
        for bad in ("", " ", None, 1):
            with self.assertRaises(StateError):
                self.sm.record_review("r1", bad, "Approved")

    def test_bad_ids(self):
        for rid, sha in (("", "c"), ("r", " "), (None, "c"), ("r", 5)):
            with self.assertRaises(StateError):
                self.sm.create_request(rid, sha, "a")

    def test_tier_validation(self):
        self.sm.create_request("r1", "c1", "a")
        for bad in (True, False, 3, -1, 1.0, "2", None):
            with self.assertRaises(StateError):
                self.sm.record_review("r1", "b", "Approved", tier=bad)
        self.assertEqual(self.sm.status("c1"), "Pending")

    def test_tier1_rules(self):
        self.sm.create_request("r1", "c1", "a")
        for bad in (1, "yes", None, False):
            with self.assertRaises(StateError):
                self.sm.record_review("r1", "a", "Approved", tier=1, independent_session=bad)
        self.sm.record_review("r1", "a", "Approved", tier=1, independent_session=True)
        self.assertEqual(self.sm.status("c1"), "Approved")

    def test_tier0_self_audit(self):
        self.sm.create_request("r1", "c1", "a")
        self.sm.record_review("r1", "a", "Approved", tier=0)
        self.assertTrue(self.sm.get_review("r1")["self_audit"])

    def test_invalid_verdict(self):
        self.sm.create_request("r1", "c1", "a")
        for bad in ("approved", "Superseded", "Pending", None):
            with self.assertRaises(StateError):
                self.sm.record_review("r1", "b", bad)

    def test_required_unverified_validation(self):
        self.sm.create_request("r1", "c1", "a")
        for bad in ("abc", ["ok", ""], ["  "], [1], {"a"}):
            with self.assertRaises(StateError):
                self.sm.record_review("r1", "b", "Approved", required_unverified=bad)
        self.sm.record_review("r1", "b", "Approved", required_unverified=("x",))
        self.assertEqual(self.sm.status("c1"), "PendingUnverified")

    def test_supersede_and_stale(self):
        self.sm.create_request("r1", "c1", "a")
        self.sm.create_request("r2", "c1", "a")
        self.assertEqual(self.sm.get_review("r1")["status"], "Superseded")
        with self.assertRaises(StateError):
            self.sm.record_review("r1", "b", "Approved")
        with self.assertRaises(StateError):
            self.sm.create_request("r2", "c2", "a")
        self.sm.record_review("r2", "b", "Approved")
        with self.assertRaises(StateError):
            self.sm.record_review("r2", "b", "Approved")


class TestEscalation(Base):
    def test_two_rounds_escalate(self):
        self.sm.create_request("r1", "c1", "a")
        self.sm.record_review("r1", "b", "NeedsRevision")
        self.sm.create_request("r2", "c1", "a")
        self.sm.record_review("r2", "b", "NeedsRevision")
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
        self.sm.escalate("r2", "why")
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
        self.sm.record_review("r1", "b", "Approved", required_unverified=["t"])
        self.sm.escalate("r1", "x")
        self.sm.resolve_escalation("c1", "accept_current", "ok")
        self.assertEqual(self.sm.status("c1"), "PendingUnverified")
        self.assertTrue(self.sm.get_review("r1")["human_override"])
        self.sm.resolve_unverified("r1", "t", "evidence")
        self.assertTrue(self.sm.check_merge("c1"))

    def test_reopen_once_after_manual_escalate_with_reload(self):
        self.sm.create_request("r1", "c1", "a")
        self.sm.escalate("r1", "x")
        self.sm.resolve_escalation("c1", "reopen_once", "go")
        self.sm.create_request("r2", "c1", "a")
        self.sm.record_review("r2", "b", "PendingUnverified")
        self.sm.create_request("r3", "c1", "a")
        sm = self.reload()
        sm.record_review("r3", "b", "NeedsRevision")
        self.assertEqual(sm.status("c1"), "EscalationRequired")
        self.assertEqual(self.reload().status("c1"), "EscalationRequired")

    def test_reopen_cleared_by_clean_approval(self):
        self.sm.create_request("r1", "c1", "a")
        self.sm.escalate("r1", "x")
        self.sm.resolve_escalation("c1", "reopen_once", "go")
        self.sm.create_request("r2", "c1", "a")
        self.sm.record_review("r2", "b", "Approved")
        self.sm.create_request("r3", "c1", "a")
        self.sm.record_review("r3", "b", "NeedsRevision")
        self.assertEqual(self.sm.status("c1"), "NeedsRevision")


class TestAmend(Base):
    def test_amend_success_and_no_chain_after_reload(self):
        self.approve()
        self.sm.amend("c1", "c2", "rebase", True)
        self.assertTrue(self.sm.check_merge("c2"))
        sm = self.reload()
        with self.assertRaises(StateError):
            sm.amend("c2", "c3", "again", True)

    def test_amend_rejections(self):
        self.approve()
        for args in (("c1", "c2", "r", 1), ("c1", "c2", "r", "true"),
                     ("c1", "c2", " ", True), ("c1", "c1", "r", True),
                     ("c1", "", "r", True), ("nope", "c2", "r", True)):
            with self.assertRaises(StateError):
                self.sm.amend(*args)
        self.sm.create_request("r9", "c9", "a")
        with self.assertRaises(StateError):
            self.sm.amend("c1", "c9", "r", True)

    def test_amend_tier0_and_override_and_unverified(self):
        self.sm.create_request("r1", "c1", "a")
        self.sm.record_review("r1", "a", "Approved", tier=0)
        with self.assertRaises(StateError):
            self.sm.amend("c1", "c2", "r", True)
        self.sm.create_request("r2", "c3", "a")
        self.sm.record_review("r2", "b", "Approved")
        self.sm.escalate("r2", "x")
        self.sm.resolve_escalation("c3", "accept_current", "ok")
        with self.assertRaises(StateError):
            self.sm.amend("c3", "c4", "r", True)
        self.approve("r5", "c5", required_unverified=["t"])
        with self.assertRaises(StateError):
            self.sm.amend("c5", "c6", "r", True)


class TestBatch(Base):
    def test_batch_success(self):
        self.sm.create_request("r1", "c1", "a")
        self.sm.create_request("r2", "c2", "a")
        self.sm.record_batch([
            {"review_id": "r1", "reviewer_provider": "b", "verdict": "Approved"},
            {"review_id": "r2", "reviewer_provider": "a", "verdict": "Approved", "tier": 0},
        ])
        self.assertEqual(self.reload().status("c2"), "Approved")

    def test_batch_atomic(self):
        self.sm.create_request("r1", "c1", "a")
        self.sm.create_request("r2", "c2", "a")
        before = self.path.read_text()
        bad_batches = [
            [{"review_id": "r1", "reviewer_provider": "b", "verdict": "Approved"},
             {"review_id": "r1", "reviewer_provider": "b", "verdict": "Approved"}],
            [{"review_id": "r1", "reviewer_provider": "b", "verdict": "Approved"},
             {"review_id": "r2", "reviewer_provider": "b", "verdict": "Nope"}],
            [{"review_id": "r1", "reviewer_provider": "b", "verdict": "Approved"},
             {"review_id": "r2", "verdict": "Approved"}],
        ]
        for batch in bad_batches:
            with self.assertRaises(StateError):
                self.sm.record_batch(batch)
            self.assertEqual(self.sm.status("c1"), "Pending")
            self.assertEqual(self.path.read_text(), before)
            self.assertEqual(self.reload().status("c1"), "Pending")


class TestGates(Base):
    def test_rejections(self):
        for fn in (self.sm.check_merge, self.sm.check_push):
            with self.assertRaises(StateError):
                fn("unknown")
        self.sm.create_request("r1", "c1", "a")
        with self.assertRaises(StateError):
            self.sm.check_merge("c1")
        self.sm.record_review("r1", "b", "Approved", required_unverified=["t"])
        with self.assertRaises(StateError):
            self.sm.check_push("c1")
        with self.assertRaises(StateError):
            self.sm.resolve_unverified("r1", "zz", "e")
        with self.assertRaises(StateError):
            self.sm.resolve_unverified("r1", "t", " ")
        self.sm.resolve_unverified("r1", "t", "e")
        self.assertTrue(self.sm.check_push("c1"))

    def test_only_active_review_counts(self):
        self.approve()
        self.sm.create_request("r2", "c1", "a")
        for sm in (self.sm, self.reload()):
            with self.assertRaises(StateError):
                sm.check_merge("c1")
            with self.assertRaises(StateError):
                sm.check_push("c1")

    def test_tier0_push(self):
        self.sm.create_request("r1", "c1", "a")
        self.sm.record_review("r1", "a", "Approved", tier=0)
        for sm in (self.sm, self.reload()):
            self.assertTrue(sm.check_merge("c1"))
            for bad in (False, "false", 1, "true"):
                with self.assertRaises(StateError):
                    sm.check_push("c1", allow_tier0=bad)
            self.assertTrue(sm.check_push("c1", allow_tier0=True))


if __name__ == "__main__":
    unittest.main()
