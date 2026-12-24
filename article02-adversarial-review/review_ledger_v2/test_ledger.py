"""Unit test suite for review_ledger_v2 (realistic passing baseline tests)."""
from __future__ import annotations

import tempfile
import unittest
from pathlib import Path

from ledger import ReviewLedger
from models import LedgerError

SHA_A = "a1b2c3d4e5f60000000000000000000000000001"
SHA_B = "b2c3d4e5f6070000000000000000000000000002"
SHA_C = "c3d4e5f607180000000000000000000000000003"
SHA_D = "d4e5f60718290000000000000000000000000004"


class TestReviewLedgerV2(unittest.TestCase):
    def setUp(self) -> None:
        self._tmp = tempfile.TemporaryDirectory()
        self.db_path = Path(self._tmp.name) / "ledger.json"
        self.ledger = ReviewLedger(self.db_path)

    def tearDown(self) -> None:
        self._tmp.cleanup()

    def test_cross_provider_approval_passes_merge_and_push(self) -> None:
        self.ledger.create_request("rev-1", SHA_A, "Claude")
        self.ledger.record_review("rev-1", "codex", "Approved")
        self.assertTrue(self.ledger.check_merge(SHA_A)[0])
        self.assertTrue(self.ledger.check_push(SHA_A)[0])

    def test_short_sha_lookup_works_for_unique_prefix(self) -> None:
        self.ledger.create_request("rev-1", SHA_A, "claude")
        self.ledger.record_review("rev-1", "codex", "Approved")
        self.assertTrue(self.ledger.check_merge("a1b2c3d")[0])
        self.assertTrue(self.ledger.check_push("a1b2c3d")[0])

    def test_same_provider_case_whitespace_rejected_at_tier2(self) -> None:
        self.ledger.create_request("rev-1", SHA_A, "Claude")
        with self.assertRaises(LedgerError):
            self.ledger.record_review("rev-1", " claude ", "Approved", tier=2)

    def test_tier1_same_provider_allowed_for_non_protected_paths(self) -> None:
        self.ledger.create_request("rev-1", SHA_A, "claude", changed_paths=["src/app.py"])
        self.ledger.record_review("rev-1", "claude", "Approved", tier=1, independent_session=True)
        self.assertTrue(self.ledger.check_merge(SHA_A)[0])
        self.assertTrue(self.ledger.check_push(SHA_A)[0])

    def test_tier1_same_provider_blocked_for_protected_path(self) -> None:
        self.ledger.create_request("rev-1", SHA_A, "claude", changed_paths=["security/policy.py"])
        with self.assertRaises(LedgerError):
            self.ledger.record_review("rev-1", "claude", "Approved", tier=1, independent_session=True)

    def test_tier1_requires_independent_session(self) -> None:
        self.ledger.create_request("rev-1", SHA_A, "claude")
        with self.assertRaises(LedgerError):
            self.ledger.record_review("rev-1", "claude", "Approved", tier=1, independent_session=False)

    def test_tier0_allows_merge_but_blocks_push_by_default(self) -> None:
        self.ledger.create_request("rev-1", SHA_A, "claude")
        self.ledger.record_review("rev-1", "claude", "Approved", tier=0)
        self.assertTrue(self.ledger.check_merge(SHA_A)[0])
        self.assertFalse(self.ledger.check_push(SHA_A)[0])
        self.assertTrue(self.ledger.check_push(SHA_A, allow_tier0=True)[0])

    def test_stale_review_id_rejected(self) -> None:
        self.ledger.create_request("rev-1", SHA_A, "claude")
        self.ledger.create_request("rev-2", SHA_A, "claude")
        with self.assertRaises(LedgerError):
            self.ledger.record_review("rev-1", "codex", "Approved")

    def test_duplicate_record_rejected(self) -> None:
        self.ledger.create_request("rev-1", SHA_A, "claude")
        self.ledger.record_review("rev-1", "codex", "NeedsRevision")
        with self.assertRaises(LedgerError):
            self.ledger.record_review("rev-1", "codex", "Approved")

    def test_needs_revision_blocks_both_gates_in_memory(self) -> None:
        self.ledger.create_request("rev-1", SHA_A, "claude")
        self.ledger.record_review("rev-1", "codex", "Approved")
        self.ledger.create_request("rev-2", SHA_A, "claude")
        self.ledger.record_review("rev-2", "codex", "NeedsRevision")
        self.assertFalse(self.ledger.check_merge(SHA_A)[0])
        self.assertFalse(self.ledger.check_push(SHA_A)[0])

    def test_two_consecutive_needs_revision_escalates(self) -> None:
        self.ledger.create_request("rev-1", SHA_A, "claude")
        self.ledger.record_review("rev-1", "codex", "NeedsRevision")
        self.ledger.create_request("rev-2", SHA_A, "claude")
        rec = self.ledger.record_review("rev-2", "codex", "NeedsRevision")
        self.assertEqual(rec["status"], "EscalationRequired")
        with self.assertRaises(LedgerError):
            self.ledger.create_request("rev-3", SHA_A, "claude")

    def test_manual_escalate_and_accept_current(self) -> None:
        self.ledger.create_request("rev-1", SHA_A, "claude")
        self.ledger.record_review("rev-1", "codex", "NeedsRevision")
        self.ledger.escalate("rev-1", "Architecture disagreement")
        self.assertFalse(self.ledger.check_merge(SHA_A)[0])
        self.ledger.resolve_escalation(SHA_A, "accept_current", "Lead approved tradeoff")
        self.assertTrue(self.ledger.check_merge(SHA_A)[0])
        self.assertTrue(self.ledger.check_push(SHA_A)[0])

    def test_reopen_once_grants_one_retry_then_escalates(self) -> None:
        self.ledger.create_request("rev-1", SHA_A, "claude")
        self.ledger.record_review("rev-1", "codex", "NeedsRevision")
        self.ledger.create_request("rev-2", SHA_A, "claude")
        self.ledger.record_review("rev-2", "codex", "NeedsRevision")
        self.ledger.resolve_escalation(SHA_A, "reopen_once", "One final fix")
        self.ledger.create_request("rev-3", SHA_A, "claude")
        rec = self.ledger.record_review("rev-3", "codex", "NeedsRevision")
        self.assertEqual(rec["status"], "EscalationRequired")
        with self.assertRaises(LedgerError):
            self.ledger.resolve_escalation(SHA_A, "reopen_once", "Second reopen forbidden")

    def test_unverified_items_block_until_resolved(self) -> None:
        self.ledger.create_request("rev-1", SHA_A, "claude")
        rec = self.ledger.record_review("rev-1", "codex", "Approved", required_unverified=["U1", "U2"])
        self.assertEqual(rec["status"], "PendingUnverified")
        self.assertFalse(self.ledger.check_merge(SHA_A)[0])
        self.assertFalse(self.ledger.check_push(SHA_A)[0])
        self.ledger.resolve_unverified("rev-1", "U1", "cargo test PASS")
        self.assertFalse(self.ledger.check_merge(SHA_A)[0])
        self.ledger.resolve_unverified("rev-1", "U2", "bench PASS")
        self.assertTrue(self.ledger.check_merge(SHA_A)[0])
        self.assertTrue(self.ledger.check_push(SHA_A)[0])

    def test_empty_evidence_rejected(self) -> None:
        self.ledger.create_request("rev-1", SHA_A, "claude")
        self.ledger.record_review("rev-1", "codex", "Approved", required_unverified=["U1"])
        with self.assertRaises(LedgerError):
            self.ledger.resolve_unverified("rev-1", "U1", "   ")

    def test_amend_carries_approval_and_blocks_chain_in_memory(self) -> None:
        self.ledger.create_request("rev-1", SHA_A, "claude")
        self.ledger.record_review("rev-1", "codex", "Approved")
        self.ledger.amend(SHA_A, SHA_B, "Fix typo in comment", verified_cmd_ok=True)
        self.assertTrue(self.ledger.check_merge(SHA_B)[0])
        self.assertTrue(self.ledger.check_push(SHA_B)[0])
        with self.assertRaises(LedgerError):
            self.ledger.amend(SHA_B, SHA_C, "Second amend", verified_cmd_ok=True)

    def test_amend_rejects_tier0_and_non_bool_verified(self) -> None:
        self.ledger.create_request("rev-1", SHA_A, "claude")
        self.ledger.record_review("rev-1", "claude", "Approved", tier=0)
        with self.assertRaises(LedgerError):
            self.ledger.amend(SHA_A, SHA_B, "Fix", verified_cmd_ok=True)
        self.ledger.create_request("rev-2", SHA_C, "claude")
        self.ledger.record_review("rev-2", "codex", "Approved")
        with self.assertRaises(LedgerError):
            self.ledger.amend(SHA_C, SHA_D, "Fix", verified_cmd_ok=1)

    def test_amend_rejects_human_override(self) -> None:
        self.ledger.create_request("rev-1", SHA_A, "claude")
        self.ledger.record_review("rev-1", "codex", "NeedsRevision")
        self.ledger.escalate("rev-1", "dispute")
        self.ledger.resolve_escalation(SHA_A, "accept_current", "lead ok")
        with self.assertRaises(LedgerError):
            self.ledger.amend(SHA_A, SHA_B, "carry override", verified_cmd_ok=True)

    def test_batch_happy_path_and_new_record_rollback(self) -> None:
        self.ledger.create_request("rev-1", SHA_A, "claude")
        self.ledger.create_request("rev-2", SHA_B, "gemini")
        with self.assertRaises(LedgerError):
            self.ledger.record_batch([
                {"review_id": "rev-1", "reviewer_provider": "codex", "verdict": "Approved"},
                {"review_id": "missing", "reviewer_provider": "codex", "verdict": "Approved"},
            ])
        self.assertFalse(self.ledger.check_merge(SHA_A)[0])
        self.ledger.record_batch([
            {"review_id": "rev-1", "reviewer_provider": "codex", "verdict": "Approved"},
            {"review_id": "rev-2", "reviewer_provider": "claude", "verdict": "Approved"},
        ])
        self.assertTrue(self.ledger.check_merge(SHA_A)[0])
        self.assertTrue(self.ledger.check_merge(SHA_B)[0])

    def test_reload_preserves_approval(self) -> None:
        self.ledger.create_request("rev-1", SHA_A, "claude")
        self.ledger.record_review("rev-1", "codex", "Approved")
        reloaded = ReviewLedger(self.db_path)
        self.assertTrue(reloaded.check_merge(SHA_A)[0])
        self.assertTrue(reloaded.check_push(SHA_A)[0])


if __name__ == "__main__":
    unittest.main()
