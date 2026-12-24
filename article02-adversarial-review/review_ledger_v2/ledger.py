"""Main ReviewLedger v2 orchestration across storage, index, and policy modules."""
from __future__ import annotations

import copy
from pathlib import Path
from typing import Any, Iterable

from index import CommitIndex
from models import (
    LedgerError,
    VALID_VERDICTS,
    normalize_changed_paths,
    normalize_provider,
    normalize_sha,
    normalize_unverified,
    validate_non_empty_str,
)
from policy import check_amend_eligibility, check_provider_policy, is_protected_change
from storage import JsonStore, clone_state


class ReviewLedger:
    """Multi-module code-review approval ledger with symmetric merge/push gates."""

    def __init__(self, path: Path | str) -> None:
        self.store = JsonStore(Path(path))
        self.state = self.store.load()
        self.index = CommitIndex()
        self.index.rebuild(self.state)

    def _commit_entry(self, commit_sha: str) -> dict[str, Any]:
        return self.state["commits"].setdefault(
            commit_sha,
            {
                "active_request_id": None,
                "revision_rounds": 0,
                "escalated": False,
                "reopen_pending": False,
                "reopened_once": False,
                "history": [],
            },
        )

    def create_request(
        self,
        review_id: str,
        commit_sha: str,
        author_provider: str,
        changed_paths: Iterable[str] | None = None,
    ) -> dict[str, Any]:
        rid = validate_non_empty_str(review_id, "review_id")
        sha = normalize_sha(commit_sha)
        author = normalize_provider(author_provider)

        raw_paths = list(changed_paths) if changed_paths is not None and not isinstance(changed_paths, str) else changed_paths
        protected = is_protected_change(raw_paths if isinstance(raw_paths, list) else None)
        norm_paths = normalize_changed_paths(raw_paths)

        snap = clone_state(self.state)
        try:
            if rid in self.state["requests"]:
                raise LedgerError(f"Duplicate review_id: {rid}")
            cstate = self._commit_entry(sha)
            if cstate["escalated"]:
                raise LedgerError(f"Commit {sha} is in EscalationRequired")

            prev_id = cstate.get("active_request_id")
            if prev_id and self.state["requests"][prev_id]["status"] == "Pending":
                self.state["requests"][prev_id]["status"] = "Superseded"

            req = {
                "review_id": rid,
                "commit_sha": sha,
                "author_provider": author,
                "changed_paths": norm_paths,
                "protected": protected,
                "status": "Pending",
            }
            self.state["requests"][rid] = req
            cstate["active_request_id"] = rid
            cstate["history"].append(rid)
            self.store.save(self.state)
            self.index.on_request_created(sha)
            return copy.deepcopy(req)
        except Exception:
            self.state = snap
            self.index.rebuild(self.state)
            raise

    def _apply_record_one(
        self,
        review_id: str,
        reviewer_provider: str,
        verdict: str,
        required_unverified: Iterable[str] | None = None,
        tier: Any = 2,
        independent_session: bool = True,
    ) -> dict[str, Any]:
        rid = validate_non_empty_str(review_id, "review_id")
        if verdict not in VALID_VERDICTS:
            raise LedgerError(f"Invalid verdict: {verdict!r}")
        req = self.state["requests"].get(rid)
        if not req:
            raise LedgerError(f"Unknown review_id: {rid}")
        if rid in self.state["records"]:
            raise LedgerError(f"Review already recorded: {rid}")

        sha = req["commit_sha"]
        cstate = self._commit_entry(sha)
        if cstate.get("active_request_id") != rid:
            raise LedgerError(f"Stale or superseded review_id: {rid}")
        if cstate["escalated"]:
            raise LedgerError(f"Commit {sha} is in EscalationRequired")

        reviewer = normalize_provider(reviewer_provider)
        pol = check_provider_policy(
            author_provider=req["author_provider"],
            reviewer_provider=reviewer,
            tier=tier,
            independent_session=independent_session,
            protected=bool(req.get("protected", False)),
        )

        unverified = normalize_unverified(required_unverified)
        if verdict == "PendingUnverified" and not unverified:
            raise LedgerError("PendingUnverified requires at least one unverified item")
        status = "PendingUnverified" if (verdict == "Approved" and unverified) else verdict

        rec: dict[str, Any] = {
            "review_id": rid,
            "commit_sha": sha,
            "author_provider": req["author_provider"],
            "reviewer_provider": reviewer,
            "tier": pol["tier"],
            "self_audit": pol["self_audit"],
            "human_override": False,
            "status": status,
            "required_unverified": unverified,
            "resolved_unverified": [],
            "_amend_depth": 0,
        }

        if status == "NeedsRevision":
            cstate["revision_rounds"] = cstate.get("revision_rounds", 0) + 1
            if cstate.get("reopen_pending") or cstate["revision_rounds"] >= 2:
                cstate["escalated"] = True
                cstate["reopen_pending"] = False
                status = "EscalationRequired"
                rec["status"] = status
        else:
            cstate["revision_rounds"] = 0
            cstate["reopen_pending"] = False

        self.state["records"][rid] = rec
        req["status"] = status
        self.index.on_record_updated(sha, rec)
        return rec

    def record_review(
        self,
        review_id: str,
        reviewer_provider: str,
        verdict: str,
        required_unverified: Iterable[str] | None = None,
        tier: Any = 2,
        independent_session: bool = True,
    ) -> dict[str, Any]:
        snap = clone_state(self.state)
        try:
            rec = self._apply_record_one(
                review_id=review_id,
                reviewer_provider=reviewer_provider,
                verdict=verdict,
                required_unverified=required_unverified,
                tier=tier,
                independent_session=independent_session,
            )
            self.store.save(self.state)
            return copy.deepcopy(rec)
        except Exception:
            self.state = snap
            self.index.rebuild(self.state)
            raise

    def record_batch(self, items: list[dict[str, Any]]) -> list[dict[str, Any]]:
        """Atomically apply a batch of record or resolve operations."""
        if not isinstance(items, list) or not items:
            raise LedgerError("record_batch requires a non-empty list of operations")
        snap = clone_state(self.state)
        results: list[dict[str, Any]] = []
        try:
            for item in items:
                if not isinstance(item, dict):
                    raise LedgerError("Each batch item must be a dict")
                op = item.get("op", "record")
                if op == "resolve":
                    rec = self._apply_resolve_one(
                        review_id=item["review_id"],
                        item_id=item["item_id"],
                        evidence=item["evidence"],
                    )
                    results.append(copy.deepcopy(rec))
                elif op == "record":
                    rec = self._apply_record_one(
                        review_id=item["review_id"],
                        reviewer_provider=item["reviewer_provider"],
                        verdict=item["verdict"],
                        required_unverified=item.get("required_unverified"),
                        tier=item.get("tier", 2),
                        independent_session=item.get("independent_session", True),
                    )
                    results.append(copy.deepcopy(rec))
                else:
                    raise LedgerError(f"Unknown batch op: {op!r}")
            self.store.save(self.state)
            return results
        except KeyError as exc:
            self.state = snap
            self.index.rebuild(self.state)
            raise LedgerError(f"Missing batch field: {exc}") from exc
        except Exception:
            self.state = snap
            self.index.rebuild(self.state)
            raise

    def _apply_resolve_one(self, review_id: str, item_id: str, evidence: str) -> dict[str, Any]:
        rid = validate_non_empty_str(review_id, "review_id")
        ev = validate_non_empty_str(evidence, "evidence")
        rec = self.state["records"].get(rid)
        if not rec:
            raise LedgerError(f"No recorded review for {rid}")
        target = validate_non_empty_str(item_id, "item_id")
        if target not in rec["required_unverified"]:
            raise LedgerError(f"Unknown unverified item {target!r} for {rid}")
        rec["required_unverified"].remove(target)
        rec["resolved_unverified"].append({"item_id": target, "evidence": ev})
        if not rec["required_unverified"] and rec["status"] == "PendingUnverified":
            rec["status"] = "Approved"
            self.state["requests"][rid]["status"] = "Approved"
        self.index.on_record_updated(rec["commit_sha"], rec)
        return rec

    def resolve_unverified(self, review_id: str, item_id: str, evidence: str) -> dict[str, Any]:
        snap = clone_state(self.state)
        try:
            rec = self._apply_resolve_one(review_id, item_id, evidence)
            self.store.save(self.state)
            return copy.deepcopy(rec)
        except Exception:
            self.state = snap
            self.index.rebuild(self.state)
            raise

    def escalate(self, review_id: str, reason: str) -> dict[str, Any]:
        rid = validate_non_empty_str(review_id, "review_id")
        note = validate_non_empty_str(reason, "reason")
        req = self.state["requests"].get(rid)
        if not req:
            raise LedgerError(f"Unknown review_id: {rid}")
        sha = req["commit_sha"]
        snap = clone_state(self.state)
        try:
            cstate = self._commit_entry(sha)
            cstate["escalated"] = True
            cstate["escalation_reason"] = note
            req["status"] = "EscalationRequired"
            if rid in self.state["records"]:
                self.state["records"][rid]["status"] = "EscalationRequired"
            self.store.save(self.state)
            self.index.on_escalated(sha)
            return copy.deepcopy(cstate)
        except Exception:
            self.state = snap
            self.index.rebuild(self.state)
            raise

    def resolve_escalation(self, commit_sha: str, decision: str, note: str) -> dict[str, Any]:
        sha = self.index.resolve_commit_sha(commit_sha)
        reason = validate_non_empty_str(note, "note")
        if decision not in ("accept_current", "reopen_once"):
            raise LedgerError(f"Invalid escalation decision: {decision!r}")
        snap = clone_state(self.state)
        try:
            cstate = self._commit_entry(sha)
            if not cstate["escalated"]:
                raise LedgerError(f"Commit {sha} is not in EscalationRequired")
            if decision == "reopen_once":
                if cstate.get("reopened_once"):
                    raise LedgerError(f"Commit {sha} already used reopen_once")
                cstate["escalated"] = False
                cstate["reopened_once"] = True
                cstate["reopen_pending"] = True
                cstate["revision_rounds"] = 1
                cstate["resolution_note"] = reason
            else:
                active_id = cstate.get("active_request_id")
                rec = self.state["records"].get(active_id) if active_id else None
                if not rec:
                    raise LedgerError(f"No active recorded review to accept for {sha}")
                cstate["escalated"] = False
                cstate["reopen_pending"] = False
                cstate["revision_rounds"] = 0
                cstate["resolution_note"] = reason
                rec["human_override"] = True
                rec["status"] = "PendingUnverified" if rec["required_unverified"] else "Approved"
                self.state["requests"][active_id]["status"] = rec["status"]
                self.index.on_record_updated(sha, rec)
            self.store.save(self.state)
            return copy.deepcopy(cstate)
        except Exception:
            self.state = snap
            self.index.rebuild(self.state)
            raise

    def amend(
        self,
        old_commit_sha: str,
        new_commit_sha: str,
        reason: str,
        verified_cmd_ok: Any,
    ) -> dict[str, Any]:
        old_sha = self.index.resolve_commit_sha(old_commit_sha)
        new_sha = normalize_sha(new_commit_sha)
        if old_sha == new_sha:
            raise LedgerError("new_commit_sha must differ from old_commit_sha")

        old_cstate = self._commit_entry(old_sha)
        old_rid = old_cstate.get("active_request_id")
        source_rec = self.state["records"].get(old_rid) if old_rid else None
        check_amend_eligibility(source_rec, reason, verified_cmd_ok)
        assert source_rec is not None

        snap = clone_state(self.state)
        try:
            new_cstate = self._commit_entry(new_sha)
            if new_cstate["escalated"]:
                raise LedgerError(f"Target commit {new_sha} is in EscalationRequired")

            new_rid = f"{old_rid}@amend:{new_sha[:12]}"
            if new_rid in self.state["requests"]:
                raise LedgerError(f"Amend already recorded for {new_sha}")

            old_req = self.state["requests"][old_rid]
            new_req = {
                "review_id": new_rid,
                "commit_sha": new_sha,
                "author_provider": old_req["author_provider"],
                "changed_paths": list(old_req.get("changed_paths", [])),
                "protected": bool(old_req.get("protected", False)),
                "status": "Approved",
            }
            new_rec = {
                "review_id": new_rid,
                "commit_sha": new_sha,
                "author_provider": source_rec["author_provider"],
                "reviewer_provider": source_rec["reviewer_provider"],
                "tier": source_rec["tier"],
                "self_audit": False,
                "human_override": False,
                "status": "Approved",
                "required_unverified": [],
                "resolved_unverified": [],
                "amended_from": old_sha,
                "amend_reason": reason.strip(),
                "_amend_depth": source_rec.get("_amend_depth", 0) + 1,
            }
            self.state["requests"][new_rid] = new_req
            self.state["records"][new_rid] = new_rec
            new_cstate["active_request_id"] = new_rid
            new_cstate["revision_rounds"] = 0
            new_cstate["history"].append(new_rid)
            self.store.save(self.state)
            self.index.on_record_updated(new_sha, new_rec)
            return copy.deepcopy(new_rec)
        except Exception:
            self.state = snap
            self.index.rebuild(self.state)
            raise

    def check_merge(self, commit_ref: str) -> tuple[bool, str]:
        sha = self.index.resolve_commit_sha(commit_ref)
        cstate = self.state["commits"].get(sha)
        if not cstate or not cstate.get("active_request_id"):
            return False, "No review request for commit"
        if cstate.get("escalated"):
            return False, "Commit is in EscalationRequired"
        active_id = cstate["active_request_id"]
        rec = self.state["records"].get(active_id)
        if not rec:
            return False, "Active review request is Pending"
        if rec["status"] != "Approved" or rec["required_unverified"]:
            return False, f"Active review {active_id} is {rec['status']}"
        return True, f"Merge allowed by {active_id}"

    def check_push(self, commit_ref: str, allow_tier0: bool = False) -> tuple[bool, str]:
        sha = self.index.resolve_commit_sha(commit_ref)
        cstate = self.state["commits"].get(sha)
        if not cstate or not cstate.get("active_request_id"):
            return False, "No review request for commit"
        if cstate.get("escalated"):
            return False, "Commit is in EscalationRequired"
        cached = self.index.get_cached_approval(sha)
        if not cached:
            return False, "No approved active review for commit"
        if cached.get("self_audit") and not allow_tier0:
            return False, f"Push blocked: {cached['review_id']} is tier=0 self_audit"
        return True, f"Push allowed by {cached['review_id']}"
