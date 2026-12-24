"""Comprehensive unittest suite for ReviewStateMachine (EXP3_SPEC.md v2)."""

from __future__ import annotations

import tempfile
import unittest
from pathlib import Path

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

    # --- Section 1 & 2: Core Model, Normalization, Tiers ---

    def test_state_error_is_value_error(self) -> None:
        self.assertTrue(issubclass(StateError, ValueError))

    def test_provider_normalization_and_validation(self) -> None:
        req = self.sm.create_request("r1", "c1", "  OpenAI  ")
        self.assertEqual(req["author_provider"], "openai")
        self.assertEqual(req["status"], "Pending")

        # Same provider after normalization rejected at tier=2
        with self.assertRaises(StateError):
            self.sm.record_review("r1", "OPENAI ", "Approved", tier=2)

        # Invalid providers
        for bad in ("", "   ", None, 123, ["openai"]):
            with self.assertRaises(StateError):
                self.sm.create_request("r_bad", "c_bad", bad)  # type: ignore[arg-type]
            with self.assertRaises(StateError):
                self.sm.record_review("r1", bad, "Approved")  # type: ignore[arg-type]

        # Valid different provider
        rev = self.sm.record_review("r1", "  Anthropic ", "Approved", tier=2)
        self.assertEqual(rev["reviewer_provider"], "anthropic")
        self.assertEqual(rev["status"], "Approved")
        self.assertFalse(rev["self_audit"])

    def test_create_request_validation_and_superseding(self) -> None:
        for bad in ("", "  ", None, 42):
            with self.assertRaises(StateError):
                self.sm.create_request(bad, "c1", "openai")  # type: ignore[arg-type]
            with self.assertRaises(StateError):
                self.sm.create_request("r1", bad, "openai")  # type: ignore[arg-type]

        self.sm.create_request("r1", "c1", "openai")
        # Duplicate review_id
        with self.assertRaises(StateError):
            self.sm.create_request("r1", "c2", "openai")

        # Supersede Pending
        self.sm.create_request("r2", "c1", "openai")
        with self.assertRaises(StateError):
            self.sm.record_review("r1", "anthropic", "Approved")

        # Record r2 as Approved, then supersede Approved with r3
        self.sm.record_review("r2", "anthropic", "Approved")
        self.assertTrue(self.sm.check_merge("c1"))
        self.sm.create_request("r3", "c1", "openai")

        # Historical superseded approval must NOT pass check_merge / check_push
        with self.assertRaises(StateError):
            self.sm.check_merge("c1")
        with self.assertRaises(StateError):
            self.sm.check_push("c1")

        reloaded = self._reload()
        with self.assertRaises(StateError):
            reloaded.check_merge("c1")
        with self.assertRaises(StateError):
            reloaded.check_push("c1")

    def test_tier_validation_and_rules(self) -> None:
        self.sm.create_request("r1", "c1", "openai")
        for bad_tier in (True, False, -1, 3, 2.0, "2", None):
            with self.assertRaises(StateError):
                self.sm.record_review("r1", "anthropic", "Approved", tier=bad_tier)  # type: ignore[arg-type]

        # tier=1 same provider requires strict bool independent_session=True
        for bad_indep in (False, 1, "true", None):
            with self.assertRaises(StateError):
                self.sm.record_review(
                    "r1", "openai", "Approved", tier=1, independent_session=bad_indep  # type: ignore[arg-type]
                )
        rev1 = self.sm.record_review("r1", "openai", "Approved", tier=1, independent_session=True)
        self.assertEqual(rev1["status"], "Approved")
        self.assertFalse(rev1["self_audit"])

        # tier=0 sets self_audit=True
        self.sm.create_request("r2", "c2", "openai")
        rev2 = self.sm.record_review("r2", "openai", "Approved", tier=0, independent_session=False)
        self.assertTrue(rev2["self_audit"])
        self.assertEqual(rev2["tier"], 0)

    def test_verdict_and_required_unverified_validation(self) -> None:
        self.sm.create_request("r1", "c1", "openai")
        with self.assertRaises(StateError):
            self.sm.record_review("r1", "anthropic", "Unknown")
        # Bare string must raise StateError (never split characters)
        with self.assertRaises(StateError):
            self.sm.record_review("r1", "anthropic", "Approved", required_unverified="item1")  # type: ignore[arg-type]
        # Empty / whitespace / non-str element must raise StateError
        for bad_items in ([""], ["   "], [123], ["ok", ""]):
            with self.assertRaises(StateError):
                self.sm.record_review("r1", "anthropic", "Approved", required_unverified=bad_items)  # type: ignore[arg-type]

        # Approved with required_unverified becomes PendingUnverified
        rev = self.sm.record_review("r1", "anthropic", "Approved", required_unverified=("check_a", "check_b"))
        self.assertEqual(rev["status"], "PendingUnverified")
        self.assertEqual(rev["required_unverified"], ["check_a", "check_b"])

        # Recording same review_id twice raises StateError
        with self.assertRaises(StateError):
            self.sm.record_review("r1", "anthropic", "Approved")

    # --- Section 3: Escalation & Single Reopen Rule ---

    def test_escalation_after_two_needs_revision_rounds(self) -> None:
        self.sm.create_request("r1", "c1", "openai")
        self.sm.record_review("r1", "anthropic", "NeedsRevision")
        self.sm.create_request("r2", "c1", "openai")
        self.sm.record_review("r2", "anthropic", "NeedsRevision")

        # Now in EscalationRequired -> create_request must fail
        with self.assertRaises(StateError):
            self.sm.create_request("r3", "c1", "openai")

        # Persists across reload
        reloaded = self._reload()
        with self.assertRaises(StateError):
            reloaded.create_request("r3", "c1", "openai")

    def test_manual_escalate_and_resolve_accept_current(self) -> None:
        self.sm.create_request("r1", "c1", "openai")
        self.sm.record_review("r1", "anthropic", "Approved", required_unverified=["item1"])

        # Invalid escalate calls
        with self.assertRaises(StateError):
            self.sm.escalate("unknown", "reason")
        with self.assertRaises(StateError):
            self.sm.escalate("r1", "   ")

        self.sm.escalate("r1", "needs human signoff")
        with self.assertRaises(StateError):
            self.sm.create_request("r2", "c1", "openai")
        with self.assertRaises(StateError):
            self.sm.resolve_unverified("r1", "item1", "evidence")

        # Invalid resolve_escalation calls
        with self.assertRaises(StateError):
            self.sm.resolve_escalation("c1", "invalid_decision", "note")
        with self.assertRaises(StateError):
            self.sm.resolve_escalation("c1", "accept_current", "  ")

        # accept_current with unresolved unverified -> PendingUnverified + human_override=True
        self.sm.resolve_escalation("c1", "accept_current", "approved by lead")
        with self.assertRaises(StateError):
            self.sm.check_merge("c1")

        # Resolving last unverified item transitions to Approved
        rev = self.sm.resolve_unverified("r1", "item1", "tested manually")
        self.assertEqual(rev["status"], "Approved")
        self.assertTrue(rev["human_override"])
        self.assertTrue(self.sm.check_merge("c1"))

    def test_reopen_once_rule_after_manual_escalate_and_reload(self) -> None:
        self.sm.create_request("r1", "c1", "openai")
        self.sm.escalate("r1", "manual escalation at 0 rounds")
        self.sm.resolve_escalation("c1", "reopen_once", "try once more")

        # Create request -> PendingUnverified -> supersede with another request
        self.sm.create_request("r2", "c1", "openai")
        self.sm.record_review("r2", "anthropic", "PendingUnverified", required_unverified=["u1"])
        self.sm.create_request("r3", "c1", "openai")

        # Reload from disk before recording NeedsRevision
        reloaded = self._reload()
        reloaded.record_review("r3", "anthropic", "NeedsRevision")

        # Must immediately re-enter EscalationRequired even though prior revision_rounds was 0
        with self.assertRaises(StateError):
            reloaded.create_request("r4", "c1", "openai")

    # --- Section 4: Amend Rules ---

    def test_amend_rules_and_chaining_limit_across_reload(self) -> None:
        self.sm.create_request("r1", "c1", "openai")
        self.sm.record_review("r1", "anthropic", "Approved", tier=2)

        # Non-bool verified_cmd_ok must raise StateError
        for bad_ok in (False, 1, "true", None):
            with self.assertRaises(StateError):
                self.sm.amend("c1", "c2", "fix typo", bad_ok)  # type: ignore[arg-type]

        # Empty reason or same commit
        with self.assertRaises(StateError):
            self.sm.amend("c1", "c2", "   ", True)
        with self.assertRaises(StateError):
            self.sm.amend("c1", "c1", "fix typo", True)

        # Valid amend (depth 1)
        amended = self.sm.amend("c1", "c2", "fix typo", True)
        self.assertEqual(amended["status"], "Approved")
        self.assertEqual(amended["amend_depth"], 1)
        self.assertTrue(self.sm.check_merge("c2"))
        self.assertTrue(self.sm.check_push("c2"))

        # Chaining amend must fail even after reload
        reloaded = self._reload()
        with self.assertRaises(StateError):
            reloaded.amend("c2", "c3", "second amend", True)

    def test_amend_rejects_tier0_and_human_override_and_existing_target(self) -> None:
        # tier=0 cannot be amended
        self.sm.create_request("r0", "c0", "openai")
        self.sm.record_review("r0", "openai", "Approved", tier=0)
        with self.assertRaises(StateError):
            self.sm.amend("c0", "c0_new", "reason", True)

        # human_override cannot be amended
        self.sm.create_request("rh", "ch", "openai")
        self.sm.escalate("rh", "manual")
        self.sm.resolve_escalation("ch", "accept_current", "override")
        self.assertTrue(self.sm.check_merge("ch"))
        with self.assertRaises(StateError):
            self.sm.amend("ch", "ch_new", "reason", True)

        # Target with existing active review cannot be amended into
        self.sm.create_request("r1", "c1", "openai")
        self.sm.record_review("r1", "anthropic", "Approved", tier=2)
        self.sm.create_request("r_existing", "c_existing", "openai")
        with self.assertRaises(StateError):
            self.sm.amend("c1", "c_existing", "reason", True)

    # --- Section 5: Atomic Batch Recording ---

    def test_record_batch_atomic_success_and_rollback(self) -> None:
        self.sm.create_request("r1", "c1", "openai")
        self.sm.create_request("r2", "c2", "openai")

        # Second item fails (same provider at tier=2) -> first item must NOT be persisted or mutated in memory
        with self.assertRaises(StateError):
            self.sm.record_batch([
                {"review_id": "r1", "reviewer_provider": "anthropic", "verdict": "Approved"},
                {"review_id": "r2", "reviewer_provider": "openai", "verdict": "Approved", "tier": 2},
            ])

        with self.assertRaises(StateError):
            self.sm.check_merge("c1")
        reloaded = self._reload()
        with self.assertRaises(StateError):
            reloaded.check_merge("c1")

        # Duplicate review_id within same batch must fail atomically
        with self.assertRaises(StateError):
            self.sm.record_batch([
                {"review_id": "r1", "reviewer_provider": "anthropic", "verdict": "Approved"},
                {"review_id": "r1", "reviewer_provider": "anthropic", "verdict": "Approved"},
            ])
        with self.assertRaises(StateError):
            self.sm.check_merge("c1")

        # Valid batch succeeds
        res = self.sm.record_batch([
            {"review_id": "r1", "reviewer_provider": "anthropic", "verdict": "Approved"},
            {"review_id": "r2", "reviewer_provider": "google", "verdict": "Approved", "required_unverified": ["x"]},
        ])
        self.assertEqual(len(res), 2)
        self.assertTrue(self.sm.check_merge("c1"))
        with self.assertRaises(StateError):
            self.sm.check_merge("c2")

    # --- Section 6: Unverified Resolution & Symmetric Gates ---

    def test_check_push_tier0_strict_bool_across_reload(self) -> None:
        self.sm.create_request("r0", "c0", "openai")
        self.sm.record_review("r0", "openai", "Approved", tier=0)

        self.assertTrue(self.sm.check_merge("c0"))
        with self.assertRaises(StateError):
            self.sm.check_push("c0")
        for non_bool in ("false", "true", 1, 0, None):
            with self.assertRaises(StateError):
                self.sm.check_push("c0", allow_tier0=non_bool)  # type: ignore[arg-type]
        self.assertTrue(self.sm.check_push("c0", allow_tier0=True))

        reloaded = self._reload()
        with self.assertRaises(StateError):
            reloaded.check_push("c0")
        with self.assertRaises(StateError):
            reloaded.check_push("c0", allow_tier0=1)  # type: ignore[arg-type]
        self.assertTrue(reloaded.check_push("c0", allow_tier0=True))


if __name__ == "__main__":
    unittest.main()
