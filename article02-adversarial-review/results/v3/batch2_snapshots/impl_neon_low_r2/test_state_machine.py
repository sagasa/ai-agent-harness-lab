"""Comprehensive unittest suite for ReviewStateMachine (EXP3_SPEC.md)."""

from __future__ import annotations

from pathlib import Path
import tempfile
import unittest

from state_machine import ReviewStateMachine, StateError


class TestReviewStateMachine(unittest.TestCase):
    def setUp(self) -> None:
        self._tmpdir = tempfile.TemporaryDirectory()
        self.state_path = Path(self._tmpdir.name) / "state.json"
        self.sm = ReviewStateMachine(self.state_path)

    def tearDown(self) -> None:
        self._tmpdir.cleanup()

    def _reload(self) -> ReviewStateMachine:
        return ReviewStateMachine(self.state_path)

    # --- Section 1 & 2: Core Model, Normalization & Tiers ---

    def test_state_error_is_value_error(self) -> None:
        self.assertTrue(issubclass(StateError, ValueError))

    def test_provider_normalization_and_validation(self) -> None:
        self.sm.create_request("r1", "sha1", "  Alice ")
        # Same provider after normalization rejected at tier=2
        with self.assertRaises(StateError):
            self.sm.record_review("r1", "alice", "Approved", tier=2)
        with self.assertRaises(StateError):
            self.sm.record_review("r1", "  ALICE\t", "Approved", tier=2)

        # Invalid providers
        for bad in ("", "   ", None, 123, ["alice"]):
            with self.assertRaises(StateError):
                self.sm.create_request("r_bad", "sha_bad", bad)  # type: ignore[arg-type]
            with self.assertRaises(StateError):
                self.sm.record_review("r1", bad, "Approved", tier=2)  # type: ignore[arg-type]

        # Valid different provider
        rev = self.sm.record_review("r1", "  Bob ", "Approved", tier=2)
        self.assertEqual(rev["author_provider"], "alice")
        self.assertEqual(rev["reviewer_provider"], "bob")
        self.assertTrue(self.sm.check_merge("sha1"))
        self.assertTrue(self._reload().check_merge("sha1"))

    def test_tier_validation_and_rules(self) -> None:
        self.sm.create_request("r1", "sha1", "alice")
        for bad_tier in (True, False, -1, 3, 2.0, "2", None):
            with self.assertRaises(StateError):
                self.sm.record_review("r1", "bob", "Approved", tier=bad_tier)  # type: ignore[arg-type]

        # tier=1 same provider requires strict bool True
        for bad_indep in (False, 1, "true", None):
            with self.assertRaises(StateError):
                self.sm.record_review(
                    "r1", "alice", "Approved", tier=1, independent_session=bad_indep  # type: ignore[arg-type]
                )

        rev = self.sm.record_review("r1", "alice", "Approved", tier=1, independent_session=True)
        self.assertFalse(rev["self_audit"])
        self.assertTrue(self.sm.check_push("sha1"))

        # tier=0 self-audit
        self.sm.create_request("r2", "sha2", "alice")
        rev0 = self.sm.record_review("r2", "alice", "Approved", tier=0, independent_session=False)
        self.assertTrue(rev0["self_audit"])
        self.assertTrue(self.sm.check_merge("sha2"))

    def test_create_request_validation_duplicate_and_supersede(self) -> None:
        for bad in ("", "   ", None, 42):
            with self.assertRaises(StateError):
                self.sm.create_request(bad, "sha1", "alice")  # type: ignore[arg-type]
            with self.assertRaises(StateError):
                self.sm.create_request("r1", bad, "alice")  # type: ignore[arg-type]

        self.sm.create_request("r1", "sha1", "alice")
        with self.assertRaises(StateError):
            self.sm.create_request("r1", "sha2", "alice")

        self.sm.record_review("r1", "bob", "Approved")
        self.assertTrue(self.sm.check_merge("sha1"))

        # Supersede approved request with a new pending request
        self.sm.create_request("r2", "sha1", "alice")
        # Stale review_id rejected
        with self.assertRaises(StateError):
            self.sm.record_review("r1", "carol", "Approved")
        # Gate must evaluate ONLY active request (now Pending), not superseded Approved
        with self.assertRaises(StateError):
            self.sm.check_merge("sha1")
        with self.assertRaises(StateError):
            self._reload().check_merge("sha1")

    def test_record_review_verdict_unverified_and_double_record(self) -> None:
        self.sm.create_request("r1", "sha1", "alice")
        with self.assertRaises(StateError):
            self.sm.record_review("r1", "bob", "InvalidVerdict")

        # Bare string or empty/whitespace element in required_unverified must fail
        for bad_unv in ("item1", [""], ["  "], ["ok", ""], [123], {"a": 1}):
            with self.assertRaises(StateError):
                self.sm.record_review(
                    "r1", "bob", "Approved", required_unverified=bad_unv  # type: ignore[arg-type]
                )

        # Approved with required_unverified becomes PendingUnverified
        rev = self.sm.record_review("r1", "bob", "Approved", required_unverified=("check_a", "check_b"))
        self.assertEqual(rev["status"], "PendingUnverified")

        # Recording same review_id twice must fail
        with self.assertRaises(StateError):
            self.sm.record_review("r1", "carol", "Approved")

    # --- Section 3: Escalation & Single Reopen Rule ---

    def test_escalation_after_two_needs_revision(self) -> None:
        self.sm.create_request("r1", "sha1", "alice")
        self.sm.record_review("r1", "bob", "NeedsRevision")
        # Round 1: not escalated yet
        self.sm.create_request("r2", "sha1", "alice")
        self.sm.record_review("r2", "bob", "NeedsRevision")
        # Round 2: escalated!
        with self.assertRaises(StateError):
            self.sm.create_request("r3", "sha1", "alice")
        with self.assertRaises(StateError):
            self.sm.check_merge("sha1")

    def test_manual_escalate_and_resolve_accept_current(self) -> None:
        self.sm.create_request("r1", "sha1", "alice")
        self.sm.record_review("r1", "bob", "Approved", required_unverified=["u1"])

        # Unknown/empty reason rejected
        with self.assertRaises(StateError):
            self.sm.escalate("unknown", "reason")
        with self.assertRaises(StateError):
            self.sm.escalate("r1", "   ")

        self.sm.escalate("r1", "security concern")
        with self.assertRaises(StateError):
            self.sm.create_request("r2", "sha1", "alice")
        with self.assertRaises(StateError):
            self.sm.resolve_unverified("r1", "u1", "done")

        # Invalid resolve_escalation args
        with self.assertRaises(StateError):
            self.sm.resolve_escalation("sha1", "accept_current", "   ")
        with self.assertRaises(StateError):
            self.sm.resolve_escalation("sha1", "invalid_decision", "ok")

        # accept_current with unresolved items -> PendingUnverified + human_override=True
        self.sm.resolve_escalation("sha1", "accept_current", "human accepted")
        with self.assertRaises(StateError):
            self.sm.check_merge("sha1")

        # Resolving last item transitions to Approved
        rev = self.sm.resolve_unverified("r1", "u1", "verified log")
        self.assertEqual(rev["status"], "Approved")
        self.assertTrue(rev["human_override"])
        self.assertTrue(self.sm.check_merge("sha1"))

    def test_reopen_once_persists_across_supersede_and_reload(self) -> None:
        # Manual escalate when revision_rounds == 0
        self.sm.create_request("r1", "sha1", "alice")
        self.sm.escalate("r1", "manual escalation")
        self.sm.resolve_escalation("sha1", "reopen_once", "one more try")

        # Create request -> PendingUnverified -> supersede with another request
        self.sm.create_request("r2", "sha1", "alice")
        self.sm.record_review("r2", "bob", "PendingUnverified", required_unverified=["u1"])
        self.sm.create_request("r3", "sha1", "alice")

        # Reload from disk and record NeedsRevision -> must immediately re-enter EscalationRequired
        reloaded = self._reload()
        reloaded.record_review("r3", "bob", "NeedsRevision")
        with self.assertRaises(StateError):
            reloaded.create_request("r4", "sha1", "alice")

        # Reopen once again, this time reach Approved with zero unverified -> clears restriction
        reloaded.resolve_escalation("sha1", "reopen_once", "try again")
        reloaded.create_request("r4", "sha1", "alice")
        reloaded.record_review("r4", "bob", "Approved")
        self.assertTrue(reloaded.check_merge("sha1"))

        # Now a new NeedsRevision should NOT immediately escalate (revision_rounds reset to 0)
        reloaded.create_request("r5", "sha1", "alice")
        reloaded.record_review("r5", "bob", "NeedsRevision")
        reloaded.create_request("r6", "sha1", "alice")  # Should succeed

    # --- Section 4: Amend Rules ---

    def test_amend_rules_and_no_chaining_across_reload(self) -> None:
        self.sm.create_request("r1", "sha1", "alice")
        self.sm.record_review("r1", "bob", "Approved", tier=2)

        # Strict bool check on verified_cmd_ok
        for bad_ok in (False, 1, "true", None):
            with self.assertRaises(StateError):
                self.sm.amend("sha1", "sha2", "typo fix", bad_ok)  # type: ignore[arg-type]

        # Empty reason or same sha rejected
        with self.assertRaises(StateError):
            self.sm.amend("sha1", "sha2", "  ", True)
        with self.assertRaises(StateError):
            self.sm.amend("sha1", "sha1", "typo fix", True)

        # Valid amend
        amended = self.sm.amend("sha1", "sha2", "fix comment", True)
        self.assertEqual(amended["amend_depth"], 1)
        self.assertTrue(self.sm.check_merge("sha2"))
        self.assertTrue(self.sm.check_push("sha2"))

        # Chaining amend after reload MUST fail
        reloaded = self._reload()
        with self.assertRaises(StateError):
            reloaded.amend("sha2", "sha3", "another tweak", True)

    def test_amend_rejects_tier0_human_override_and_existing_target(self) -> None:
        # tier=0 cannot be amended
        self.sm.create_request("r0", "sha0", "alice")
        self.sm.record_review("r0", "alice", "Approved", tier=0)
        with self.assertRaises(StateError):
            self.sm.amend("sha0", "sha0_new", "fix", True)

        # human_override cannot be amended
        self.sm.create_request("rh", "shah", "alice")
        self.sm.escalate("rh", "need human")
        self.sm.resolve_escalation("shah", "accept_current", "approved by human")
        with self.assertRaises(StateError):
            self.sm.amend("shah", "shah_new", "fix", True)

        # target already has active review
        self.sm.create_request("r1", "sha1", "alice")
        self.sm.record_review("r1", "bob", "Approved", tier=2)
        self.sm.create_request("r2", "sha2", "alice")
        with self.assertRaises(StateError):
            self.sm.amend("sha1", "sha2", "fix", True)

    # --- Section 5: Atomic Batch Recording ---

    def test_record_batch_success_and_atomic_rollback(self) -> None:
        self.sm.create_request("r1", "sha1", "alice")
        self.sm.create_request("r2", "sha2", "alice")

        # Second item fails (same provider at tier=2) -> first item MUST NOT persist
        with self.assertRaises(StateError):
            self.sm.record_batch([
                {"review_id": "r1", "reviewer_provider": "bob", "verdict": "Approved"},
                {"review_id": "r2", "reviewer_provider": "alice", "verdict": "Approved", "tier": 2},
            ])

        # Verify neither in-memory nor disk reflects partial mutation
        with self.assertRaises(StateError):
            self.sm.check_merge("sha1")
        with self.assertRaises(StateError):
            self._reload().check_merge("sha1")

        # Duplicate review_id within same batch fails atomically
        with self.assertRaises(StateError):
            self.sm.record_batch([
                {"review_id": "r1", "reviewer_provider": "bob", "verdict": "Approved"},
                {"review_id": "r1", "reviewer_provider": "carol", "verdict": "Approved"},
            ])
        with self.assertRaises(StateError):
            self.sm.check_merge("sha1")

        # Valid batch succeeds atomically
        res = self.sm.record_batch([
            {"review_id": "r1", "reviewer_provider": "bob", "verdict": "Approved"},
            {"review_id": "r2", "reviewer_provider": "carol", "verdict": "Approved", "tier": 1},
        ])
        self.assertEqual(len(res), 2)
        self.assertTrue(self.sm.check_merge("sha1"))
        self.assertTrue(self._reload().check_merge("sha2"))

    # --- Section 6: Unverified Resolution & Symmetric Gates ---

    def test_check_push_tier0_strict_bool_across_reload(self) -> None:
        self.sm.create_request("r0", "sha0", "alice")
        self.sm.record_review("r0", "alice", "Approved", tier=0)

        for sm_inst in (self.sm, self._reload()):
            self.assertTrue(sm_inst.check_merge("sha0"))
            with self.assertRaises(StateError):
                sm_inst.check_push("sha0")
            for bad_allow in (1, "false", "true", None):
                with self.assertRaises(StateError):
                    sm_inst.check_push("sha0", allow_tier0=bad_allow)  # type: ignore[arg-type]
            self.assertTrue(sm_inst.check_push("sha0", allow_tier0=True))

    def test_resolve_unverified_errors_and_transition(self) -> None:
        self.sm.create_request("r1", "sha1", "alice")
        self.sm.record_review("r1", "bob", "Approved", required_unverified=["i1", "i2"])

        with self.assertRaises(StateError):
            self.sm.resolve_unverified("r1", "missing", "proof")
        with self.assertRaises(StateError):
            self.sm.resolve_unverified("r1", "i1", "   ")

        self.sm.resolve_unverified("r1", "i1", "proof 1")
        with self.assertRaises(StateError):
            self.sm.check_merge("sha1")
        self.sm.resolve_unverified("r1", "i2", "proof 2")
        self.assertTrue(self.sm.check_merge("sha1"))
        self.assertTrue(self._reload().check_push("sha1"))


if __name__ == "__main__":
    unittest.main()
