import json
import os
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

    def approved(self, rid="r1", sha="c1", **kw):
        self.sm.create_request(rid, sha, "claude")
        self.sm.record_review(rid, "codex", "Approved", **kw)


class TestPersistence(Base):
    def test_persist_and_reload(self):
        self.approved()
        self.assertTrue(self.path.exists())
        self.assertTrue(self.reload().check_merge("c1"))

    def test_no_temp_files_left(self):
        self.approved()
        self.assertEqual(os.listdir(self.tmp.name), ["state.json"])

    def test_stateerror_is_valueerror(self):
        self.assertTrue(issubclass(StateError, ValueError))


class TestValidation(Base):
    def test_provider_normalization(self):
        self.sm.create_request("r1", "c1", "  Claude ")
        with self.assertRaises(StateError):
            self.sm.record_review("r1", "CLAUDE", "Approved")
        self.sm.record_review("r1", "codex", "Approved")

    def test_bad_providers(self):
        for bad in (None, 1, "", "   "):
            with self.assertRaises(StateError):
                self.sm.create_request("rx", "c1", bad)
        self.sm.create_request("r1", "c1", "a")
        for bad in (None, 3, "  "):
            with self.assertRaises(StateError):
                self.sm.record_review("r1", bad, "Approved")

    def test_bad_ids(self):
        for rid, sha in (("", "c"), (" ", "c"), ("r", ""), (None, "c"), ("r", 5)):
            with self.assertRaises(StateError):
                self.sm.create_request(rid, sha, "a")

    def test_duplicate_review_id(self):
        self.sm.create_request("r1", "c1", "a")
        with self.assertRaises(StateError):
            self.sm.create_request("r1", "c2", "a")

    def test_tier_validation(self):
        self.sm.create_request("r1", "c1", "a")
        for bad in (True, False, 3, -1, 1.0, "2", None):
            with self.assertRaises(StateError):
                self.sm.record_review("r1", "b", "Approved", tier=bad)

    def test_verdict_validation(self):
        self.sm.create_request("r1", "c1", "a")
        for bad in ("approved", "Superseded", "Pending", None):
            with self.assertRaises(StateError):
                self.sm.record_review("r1", "b", bad)

    def test_required_unverified_validation(self):
        self.sm.create_request("r1", "c1", "a")
        for bad in ("abc", ["ok", ""], ["  "], [1], {"x"}):
            with self.assertRaises(StateError):
                self.sm.record_review("r1", "b", "Approved", required_unverified=bad)
        self.assertEqual(self.sm.get_review("r1")["status"], "Pending")


class TestTiers(Base):
    def test_tier2_same_provider_rejected(self):
        self.sm.create_request("r1", "c1", "a")
        with self.assertRaises(StateError):
            self.sm.record_review("r1", "a", "Approved")

    def test_tier1(self):
        self.sm.create_request("r1", "c1", "a")
        for bad in (False, 1, "true", None):
            with self.assertRaises(StateError):
                self.sm.record_review("r1", "a", "Approved", tier=1, independent_session=bad)
        self.sm.record_review("r1", "a", "Approved", tier=1, independent_session=True)
        self.assertTrue(self.sm.check_push("c1"))

    def test_tier0_self_audit_push_gate(self):
        self.sm.create_request("r1", "c1", "a")
        self.sm.record_review("r1", "a", "Approved", tier=0)
        self.assertTrue(self.sm.get_review("r1")["self_audit"])
        self.assertTrue(self.sm.check_merge("c1"))
        for sm in (self.sm, self.reload()):
            for bad in (False, "false", 1, "true"):
                with self.assertRaises(StateError):
                    sm.check_push("c1", allow_tier0=bad)
            self.assertTrue(sm.check_push("c1", allow_tier0=True))


class TestRecordReview(Base):
    def test_approved_with_unverified_becomes_pending_unverified(self):
        self.approved(required_unverified=("x",))
        self.assertEqual(self.sm.get_review("r1")["status"], "PendingUnverified")
        with self.assertRaises(StateError):
            self.sm.check_merge("c1")

    def test_double_record_rejected(self):
        self.approved()
        with self.assertRaises(StateError):
            self.sm.record_review("r1", "codex", "Approved")

    def test_stale_rejected_and_superseded(self):
        self.approved()
        self.sm.create_request("r2", "c1", "claude")
        self.assertEqual(self.sm.get_review("r1")["status"], "Superseded")
        with self.assertRaises(StateError):
            self.sm.record_review("r1", "codex", "Approved")
        with self.assertRaises(StateError):
            self.sm.record_review("nope", "codex", "Approved")


class TestGates(Base):
    def test_rejections(self):
        with self.assertRaises(StateError):
            self.sm.check_merge("unknown")
        self.sm.create_request("r1", "c1", "a")
        with self.assertRaises(StateError):
            self.sm.check_merge("c1")
        with self.assertRaises(StateError):
            self.sm.check_push("c1")
        self.sm.record_review("r1", "b", "NeedsRevision")
        with self.assertRaises(StateError):
            self.sm.check_merge("c1")

    def test_only_active_review_counts(self):
        self.approved()
        self.sm.create_request("r2", "c1", "claude")
        for sm in (self.sm, self.reload()):
            with self.assertRaises(StateError):
                sm.check_merge("c1")
            with self.assertRaises(StateError):
                sm.check_push("c1")


class TestEscalation(Base):
    def test_two_revisions_escalate(self):
        self.sm.create_request("r1", "c1", "a")
        self.sm.record_review("r1", "b", "NeedsRevision")
        self.sm.create_request("r2", "c1", "a")
        self.sm.record_review("r2", "b", "NeedsRevision")
        self.assertTrue(self.sm.get_commit("c1")["escalated"])
        with self.assertRaises(StateError):
            self.sm.create_request("r3", "c1", "a")
        with self.assertRaises(StateError):
            self.sm.check_merge("c1")

    def test_escalate_validation(self):
        self.sm.create_request("r1", "c1", "a")
        with self.assertRaises(StateError):
            self.sm.escalate("r1", "  ")
        with self.assertRaises(StateError):
            self.sm.escalate("zz", "why")
        self.sm.create_request("r2", "c1", "a")
        with self.assertRaises(StateError):
            self.sm.escalate("r1", "why")
        self.sm.escalate("r2", "why")
        self.assertTrue(self.sm.get_commit("c1")["escalated"])

    def test_resolve_validation(self):
        self.sm.create_request("r1", "c1", "a")
        with self.assertRaises(StateError):
            self.sm.resolve_escalation("c1", "accept_current", "n")
        self.sm.escalate("r1", "why")
        with self.assertRaises(StateError):
            self.sm.resolve_escalation("c1", "accept_current", " ")
        with self.assertRaises(StateError):
            self.sm.resolve_escalation("c1", "bogus", "n")

    def test_accept_current(self):
        self.sm.create_request("r1", "c1", "a")
        self.sm.record_review("r1", "b", "NeedsRevision", required_unverified=["x"])
        self.sm.escalate("r1", "why")
        self.sm.resolve_escalation("c1", "accept_current", "ok")
        r = self.sm.get_review("r1")
        self.assertTrue(r["human_override"])
        self.assertEqual(r["status"], "PendingUnverified")
        self.sm.resolve_unverified("r1", "x", "evidence")
        self.assertTrue(self.sm.check_merge("c1"))
        with self.assertRaises(StateError):
            self.sm.amend("c1", "c2", "r", True)

    def test_reopen_once_after_manual_escalate_reload(self):
        self.sm.create_request("r1", "c1", "a")
        self.sm.escalate("r1", "why")
        self.sm.resolve_escalation("c1", "reopen_once", "one more")
        self.sm.create_request("r2", "c1", "a")
        self.sm.record_review("r2", "b", "Approved", required_unverified=["x"])
        self.sm.create_request("r3", "c1", "a")
        self.assertEqual(self.sm.get_review("r2")["status"], "Superseded")
        self.reload().record_review("r3", "b", "NeedsRevision")
        self.assertTrue(self.sm.get_commit("c1")["escalated"])

    def test_reopen_cleared_by_clean_approval(self):
        self.sm.create_request("r1", "c1", "a")
        self.sm.escalate("r1", "why")
        self.sm.resolve_escalation("c1", "reopen_once", "n")
        self.sm.create_request("r2", "c1", "a")
        self.sm.record_review("r2", "b", "Approved")
        self.assertFalse(self.sm.get_commit("c1")["reopened"])
        self.sm.create_request("r3", "c1", "a")
        self.sm.record_review("r3", "b", "NeedsRevision")
        self.assertFalse(self.sm.get_commit("c1")["escalated"])


class TestAmend(Base):
    def test_success_and_chain_blocked_after_reload(self):
        self.approved()
        self.sm.amend("c1", "c2", "rebase", True)
        self.assertTrue(self.sm.check_push("c2"))
        with self.assertRaises(StateError):
            self.reload().amend("c2", "c3", "again", True)

    def test_failures(self):
        self.approved()
        for args in (("c1", "c2", "r", 1), ("c1", "c2", "r", "true"),
                     ("c1", "c2", " ", True), ("c1", "c1", "r", True),
                     ("c1", "", "r", True), ("nope", "c2", "r", True)):
            with self.assertRaises(StateError):
                self.sm.amend(*args)
        self.sm.create_request("r9", "c9", "claude")
        with self.assertRaises(StateError):
            self.sm.amend("c1", "c9", "r", True)

    def test_tier0_and_unverified_blocked(self):
        self.sm.create_request("r1", "c1", "a")
        self.sm.record_review("r1", "a", "Approved", tier=0)
        with self.assertRaises(StateError):
            self.sm.amend("c1", "c2", "r", True)
        self.approved("r2", "c3", required_unverified=["x"])
        with self.assertRaises(StateError):
            self.sm.amend("c3", "c4", "r", True)


class TestBatch(Base):
    def test_atomic_failure(self):
        self.sm.create_request("r1", "c1", "a")
        self.sm.create_request("r2", "c2", "a")
        before = self.path.read_text()
        bad_batches = [
            [{"review_id": "r1", "reviewer_provider": "b", "verdict": "Approved"},
             {"review_id": "r1", "reviewer_provider": "b", "verdict": "Approved"}],
            [{"review_id": "r1", "reviewer_provider": "b", "verdict": "Approved"},
             {"review_id": "r2", "reviewer_provider": "b", "verdict": "Approved", "tier": True}],
            [{"review_id": "r1", "reviewer_provider": "b", "verdict": "Approved"},
             {"review_id": "r2", "verdict": "Approved"}],
        ]
        for batch in bad_batches:
            with self.assertRaises(StateError):
                self.sm.record_batch(batch)
            self.assertEqual(self.sm.get_review("r1")["status"], "Pending")
            self.assertEqual(self.path.read_text(), before)
            self.assertEqual(self.reload().get_review("r1")["status"], "Pending")

    def test_success(self):
        self.sm.create_request("r1", "c1", "a")
        self.sm.create_request("r2", "c2", "a")
        self.sm.record_batch([
            {"review_id": "r1", "reviewer_provider": "b", "verdict": "Approved"},
            {"review_id": "r2", "reviewer_provider": "a", "verdict": "Approved", "tier": 0},
        ])
        self.assertTrue(self.reload().check_merge("c1"))
        self.assertTrue(self.sm.check_merge("c2"))


class TestResolveUnverified(Base):
    def test_flow(self):
        self.approved(required_unverified=["x", "y"])
        for args in (("r1", "z", "e"), ("r1", "x", " "), ("nope", "x", "e")):
            with self.assertRaises(StateError):
                self.sm.resolve_unverified(*args)
        self.sm.resolve_unverified("r1", "x", "e")
        self.assertEqual(self.sm.get_review("r1")["status"], "PendingUnverified")
        self.sm.resolve_unverified("r1", "y", "e")
        self.assertTrue(self.sm.check_merge("c1"))

    def test_blocked_when_escalated(self):
        self.approved(required_unverified=["x"])
        self.sm.escalate("r1", "why")
        with self.assertRaises(StateError):
            self.sm.resolve_unverified("r1", "x", "e")


if __name__ == "__main__":
    unittest.main()
