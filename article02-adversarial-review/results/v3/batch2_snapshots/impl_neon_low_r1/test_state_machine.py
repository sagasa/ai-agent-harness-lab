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

    def test_provider_normalization_and_validation(self) -> None:
        self.sm.create_request("r1", "c1", "  OpenAI ")
        # Same provider after normalization fails for tier=2
        with self.assertRaises(StateError):
            self.sm.record_review("r1", "openai", "Approved", tier=2)
        # Different provider succeeds
        rev = self.sm.record_review("r1", "  Anthropic ", "Approved", tier=2)
        self.assertEqual(rev["author_provider"], "openai")
        self.assertEqual(rev["reviewer_provider"], "anthropic")

        # Non-string or empty providers
        for bad in ("", "   ", None, 123):
            with self.assertRaises(StateError):
                self.sm.create_request("r_bad", "c2", bad)  # type: ignore[arg-type]

        self.sm.create_request("r2", "c2", "openai")
        for bad in ("", "   ", None, 123):
            with self.assertRaises(StateError):
                self.sm.record_review("r2", bad, "Approved")  # type: ignore[arg-type]

    def test_create_request_validation_and_supersede(self) -> None:
        for bad in ("", "   ", None, 42):
            with self.assertRaises(StateError):
                self.sm.create_request(bad, "c1", "openai")  # type: ignore[arg-type]
            with self.assertRaises(StateError):
                self.sm.create_request("r1", bad, "openai")  # type: ignore[arg-type]

        self.sm.create_request("r1", "c1", "openai")
        with self.assertRaises(StateError):
            self.sm.create_request("r1", "c2", "openai")

        self.sm.record_review("r1", "anthropic", "Approved")
        self.assertTrue(self.sm.check_merge("c1"))

        # Supersede approved request with a new Pending request
        self.sm.create_request("r2", "c1", "openai")
        # Stale r1 cannot be recorded or resolved
        with self.assertRaises(StateError):
            self.sm.record_review("r1", "anthropic", "Approved")
        # Historical superseded approval must NOT pass merge/push gates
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
        for bad_tier in (True, False, -1, 3, 1.0, "2", None):
            with self.assertRaises(StateError):
                self.sm.record_review("r1", "anthropic", "Approved", tier=bad_tier)  # type: ignore[arg-type]

        # tier=1 with same provider requires strict boolean True
        for bad_ind in (False, 1, "true", None):
            with self.assertRaises(StateError):
                self.sm.record_review(
                    "r1", "openai", "Approved", tier=1, independent_session=bad_ind  # type: ignore[arg-type]
                )
        rev1 = self.sm.record_review("r1", "openai", "Approved", tier=1, independent_session=True)
        self.assertFalse(rev1["self_audit"])
        self.assertTrue(self.sm.check_push("c1"))

        # tier=0 sets self_audit=True and check_push requires allow_tier0 is True
        self.sm.create_request("r2", "c2", "openai")
        rev0 = self.sm.record_review("r2", "openai", "Approved", tier=0)
        self.assertTrue(rev0["self_audit"])
        self.assertTrue(self.sm.check_merge("c2"))
        for bad_allow in (False, 1, "false", "true", None):
            with self.assertRaises(StateError):
                self.sm.check_push("c2", allow_tier0=bad_allow)  # type: ignore[arg-type]
        self.assertTrue(self.sm.check_push("c2", allow_tier0=True))

        reloaded = self._reload()
        with self.assertRaises(StateError):
            reloaded.check_push("c2", allow_tier0=1)  # type: ignore[arg-type]
        with self.assertRaises(StateError):
            reloaded.check_push("c2", allow_tier0="false")  # type: ignore[arg-type]
        self.assertTrue(reloaded.check_push("c2", allow_tier0=True))

    def test_verdict_and_required_unverified_validation(self) -> None:
        self.sm.create_request("r1", "c1", "openai")
        with self.assertRaises(StateError):
            self.sm.record_review("r1", "anthropic", "InvalidVerdict")
        # Bare string must raise StateError, never split characters
        with self.assertRaises(StateError):
            self.sm.record_review("r1", "anthropic", "Approved", required_unverified="check1")  # type: ignore[arg-type]
        with self.assertRaises(StateError):
            self.sm.record_review("r1", "anthropic", "Approved", required_unverified=["", "ok"])
        with self.assertRaises(StateError):
            self.sm.record_review("r1", "anthropic", "Approved", required_unverified=["  "])

        # Approved with required_unverified becomes PendingUnverified
        rev = self.sm.record_review("r1", "anthropic", "Approved", required_unverified=["item1", "item2"])
        self.assertEqual(rev["status"], "PendingUnverified")
        # Cannot record same review_id twice
        with self.assertRaises(StateError):
            self.sm.record_review("r1", "anthropic", "Approved")

        # Gates reject PendingUnverified
        with self.assertRaises(StateError):
            self.sm.check_merge("c1")
        with self.assertRaises(StateError):
            self.sm.check_push("c1")

        # Resolve unverified items
        with self.assertRaises(StateError):
            self.sm.resolve_unverified("r1", "unknown_item", "evidence")
        with self.assertRaises(StateError):
            self.sm.resolve_unverified("r1", "item1", "   ")

        self.sm.resolve_unverified("r1", "item1", "ran test 1")
        with self.assertRaises(StateError):
            self.sm.check_merge("c1")
        rev = self.sm.resolve_unverified("r1", "item2", "ran test 2")
        self.assertEqual(rev["status"], "Approved")
        self.assertTrue(self.sm.check_merge("c1"))
        self.assertTrue(self.sm.check_push("c1"))

    def test_escalation_two_rounds_and_accept_current(self) -> None:
        self.sm.create_request("r1", "c1", "openai")
        self.sm.record_review("r1", "anthropic", "NeedsRevision")
        self.sm.create_request("r2", "c1", "openai")
        self.sm.record_review("r2", "anthropic", "NeedsRevision", required_unverified=["u1"])

        # Now in EscalationRequired
        with self.assertRaises(StateError):
            self.sm.create_request("r3", "c1", "openai")
        with self.assertRaises(StateError):
            self.sm.resolve_unverified("r2", "u1", "proof")
        with self.assertRaises(StateError):
            self.sm.resolve_escalation("c1", "accept_current", "   ")
        with self.assertRaises(StateError):
            self.sm.resolve_escalation("c1", "invalid_decision", "ok")

        # accept_current with unresolved items -> PendingUnverified + human_override=True
        self.sm.resolve_escalation("c1", "accept_current", "human accepts")
        with self.assertRaises(StateError):
            self.sm.check_merge("c1")
        self.sm.resolve_unverified("r2", "u1", "verified")
        self.assertTrue(self.sm.check_merge("c1"))
        # human_override cannot be amended
        with self.assertRaises(StateError):
            self.sm.amend("c1", "c2", "minor fix", True)

    def test_manual_escalate_and_reopen_once_across_reload(self) -> None:
        self.sm.create_request("r1", "c1", "openai")
        with self.assertRaises(StateError):
            self.sm.escalate("r1", "   ")
        with self.assertRaises(StateError):
            self.sm.escalate("unknown", "reason")

        # Manual escalate when revision_rounds == 0
        self.sm.escalate("r1", "needs human look")
        with self.assertRaises(StateError):
            self.sm.create_request("r2", "c1", "openai")

        self.sm.resolve_escalation("c1", "reopen_once", "try one more time")
        self.sm.create_request("r2", "c1", "openai")
        self.sm.record_review("r2", "anthropic", "PendingUnverified", required_unverified=["u1"])
        # Superseding PendingUnverified during reopened cycle keeps single-reopen restriction
        self.sm.create_request("r3", "c1", "openai")

        # Reload from disk before recording NeedsRevision
        reloaded = self._reload()
        reloaded.record_review("r3", "anthropic", "NeedsRevision")
        # Must immediately re-enter EscalationRequired even though prior revision_rounds was 0
        with self.assertRaises(StateError):
            reloaded.create_request("r4", "c1", "openai")

    def test_amend_rules_and_no_chaining_after_reload(self) -> None:
        self.sm.create_request("r1", "c1", "openai")
        self.sm.record_review("r1", "anthropic", "Approved")

        # Strict boolean check on verified_cmd_ok
        for bad_ok in (False, 1, "true", None):
            with self.assertRaises(StateError):
                self.sm.amend("c1", "c2", "typo fix", bad_ok)  # type: ignore[arg-type]
        # Empty reason or same commit sha
        with self.assertRaises(StateError):
            self.sm.amend("c1", "c2", "  ", True)
        with self.assertRaises(StateError):
            self.sm.amend("c1", "c1", "typo fix", True)

        # Valid amend
        self.sm.amend("c1", "c2", "typo fix", True)
        self.assertTrue(self.sm.check_merge("c2"))
        self.assertTrue(self.sm.check_push("c2"))

        # Chaining amends must fail even after reload
        reloaded = self._reload()
        with self.assertRaises(StateError):
            reloaded.amend("c2", "c3", "second amend", True)

        # Cannot amend into a commit that already has an active review
        reloaded.create_request("r3", "c3", "openai")
        with self.assertRaises(StateError):
            reloaded.amend("c1", "c3", "conflict", True)

        # Cannot amend tier=0
        reloaded.create_request("r4", "c4", "openai")
        reloaded.record_review("r4", "openai", "Approved", tier=0)
        with self.assertRaises(StateError):
            reloaded.amend("c4", "c5", "self audit amend", True)

    def test_atomic_record_batch(self) -> None:
        self.sm.create_request("r1", "c1", "openai")
        self.sm.create_request("r2", "c2", "openai")

        # Batch where second item fails (duplicate review_id in same batch)
        with self.assertRaises(StateError):
            self.sm.record_batch(
                [
                    {"review_id": "r1", "reviewer_provider": "anthropic", "verdict": "Approved"},
                    {"review_id": "r1", "reviewer_provider": "anthropic", "verdict": "Approved"},
                ]
            )
        # Neither in-memory nor disk state should reflect r1 as Approved
        with self.assertRaises(StateError):
            self.sm.check_merge("c1")
        reloaded = self._reload()
        with self.assertRaises(StateError):
            reloaded.check_merge("c1")

        # Valid batch succeeds atomically
        reloaded.record_batch(
            [
                {"review_id": "r1", "reviewer_provider": "anthropic", "verdict": "Approved"},
                {
                    "review_id": "r2",
                    "reviewer_provider": "openai",
                    "verdict": "Approved",
                    "tier": 1,
                    "independent_session": True,
                },
            ]
        )
        self.assertTrue(reloaded.check_merge("c1"))
        self.assertTrue(reloaded.check_merge("c2"))


if __name__ == "__main__":
    unittest.main()
